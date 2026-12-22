"""SSH terminali — tarayıcıdaki xterm ↔ WebSocket ↔ paramiko kanalı.

Çerçeve sözleşmesi (frontend SSHAccess.jsx buna dayanır):
  * İkili (bytes) çerçeve = uzak kabuğun HAM çıktısı. Frontend bunu yorumlamaz,
    doğrudan xterm'e verir (UTF-8'i xterm akışlı çözer).
  * Metin çerçeve = panelin DURUM mesajı. Hatalar her zaman "Hata:" ile başlar,
    başarı "Bağlantı kuruldu" içerir. Uzak çıktı ASLA metin çerçeveyle gitmez —
    eskiden frontend kabuk çıktısında "başarısız" arıyordu ve Türkçe bir
    `systemctl status` satırı oturumu "hata" durumuna düşürüyordu.
"""
import asyncio
import json
import logging
import socket

import paramiko
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError

from net_validation import yonetici_hedefini_coz
from ws_utils import check_origin, safe_send

router = APIRouter(prefix="/api/ssh", tags=["ssh"])
logger = logging.getLogger(__name__)

# Uzak kanal veri kabul etmiyorsa (pencere dolu) bir gönderimin en fazla
# bekleyeceği süre. Aşılırsa oturum açık bir mesajla kapanır.
_GONDERIM_SURESI = 30.0
_OKUMA_PARCASI = 32 * 1024
_TUR_BASINA_AZAMI = 512 * 1024      # bir okuma turunda en fazla — WS'i boğmasın


class BaslangicMesaji(BaseModel):
    """İlk WebSocket mesajı. Eskiden `dict.get` + `int()` ile okunuyordu:
    liste gönderilince AttributeError, `port: "abc"` gönderilince ValueError
    yakalanmadan 1011 ile kapanıyor ve journal'a traceback düşüyordu."""
    host: str = Field(..., min_length=1, max_length=255)
    port: int = Field(22, ge=1, le=65535)
    username: str = Field(..., min_length=1, max_length=255)
    password: str = Field("", max_length=512)


async def _kanala_yaz(channel: paramiko.Channel, veri: bytes) -> None:
    """`veri`nin TAMAMINI gönderir.

    `channel.send()` gönderebildiği kadarını yollar ve sayısını döndürür
    (paramiko: en fazla paket boyu ~32 KB ve pencere kadar). Dönüş değerine
    bakılmıyordu: 40 KB'lık bir sertifika zinciri yapıştırılınca dosya HATA
    VERMEDEN kesik yazılıyordu. Kanal bloklamasız olduğundan pencere doluyken
    `socket.timeout` yükselir — o da `asyncio.TimeoutError` ile aynı sınıf
    olduğu için oturum "zaman aşımı" diye kapanıyordu.
    """
    loop = asyncio.get_running_loop()
    son = loop.time() + _GONDERIM_SURESI
    kalan = memoryview(veri)
    while kalan:
        try:
            n = channel.send(bytes(kalan[:_OKUMA_PARCASI]))
        except socket.timeout:
            n = 0
        if n:
            kalan = kalan[n:]
            continue
        if channel.closed:
            raise ConnectionError("SSH kanalı kapandı")
        if loop.time() > son:
            raise ConnectionError("Uzak sunucu veri kabul etmiyor")
        await asyncio.sleep(0.01)


@router.websocket("/ws")
async def ssh_terminal(websocket: WebSocket):
    # CSWSH koruması — accept()'ten ÖNCE. WS el sıkışması Same-Origin
    # Policy'ye tabi değildir ve CORSMiddleware WS'i görmez; Basic Auth ise
    # tarayıcı tarafından cross-origin el sıkışmaya da otomatik eklenir.
    if not await check_origin(websocket):
        return
    await websocket.accept()
    ssh = None
    channel = None

    try:
        # İlk mesaj bağlantı parametrelerini içerir
        try:
            ham = await asyncio.wait_for(websocket.receive_json(), timeout=15.0)
        except asyncio.TimeoutError:
            await websocket.send_text("\r\nHata: Bağlantı parametreleri alınamadı (zaman aşımı)\r\n")
            return
        except (ValueError, KeyError):
            await websocket.send_text("\r\nHata: Bağlantı parametreleri okunamadı.\r\n")
            return
        try:
            ilk = BaslangicMesaji.model_validate(ham)
        except ValidationError:
            await websocket.send_text(
                "\r\nHata: Host ve kullanıcı adı zorunludur; port 1-65535 arasında olmalı.\r\n")
            return
        host, port, username = ilk.host.strip(), ilk.port, ilk.username.strip()
        if not host or not username:
            await websocket.send_text("\r\nHata: Host ve kullanıcı adı zorunludur.\r\n")
            return

        # Hedef kapısı: panelin kendisine (loopback, kendi genel IP'si,
        # konteyner köprüleri, metadata) bağlanılamaz. Bu makinede sshd root
        # parolasını kabul ediyor ve fail2ban 127.0.0.1'i muaf tutuyor —
        # kapı olmadan bu uç sınırsız bir root kaba kuvvet aracıydı.
        # Bağlantı doğrulanan IP'ye kurulur (rebinding).
        try:
            hedef_ip = await yonetici_hedefini_coz(host, port)
        except HTTPException as e:
            await websocket.send_text(f"\r\nHata: {e.detail}\r\n")
            return

        await websocket.send_text(f"\r\nBağlanıyor: {username}@{host}:{port} ...\r\n")

        ssh = paramiko.SSHClient()
        # AutoAddPolicy MITM saldırılarına açıktır; WarningPolicy bilinmeyen
        # anahtarları loglar ama bağlantıyı yine de kurar (dahili araç için yeterli).
        # Üretim ortamında RejectPolicy + known_hosts dosyası tercih edilmeli.
        ssh.set_missing_host_key_policy(paramiko.WarningPolicy())

        loop = asyncio.get_running_loop()
        parola = ilk.password
        try:
            await loop.run_in_executor(
                None,
                lambda: ssh.connect(
                    hedef_ip,
                    port=port,
                    username=username,
                    password=parola,
                    timeout=15,
                    allow_agent=False,
                    look_for_keys=False,
                ),
            )
        finally:
            # Parola oturum boyunca (saatlerce) bellekte durmasın
            parola = None
            ilk.password = ""
            ham = None

        channel = ssh.invoke_shell(term="xterm-256color", width=220, height=50)
        channel.setblocking(False)

        # ANSI renkli bağlantı mesajı — yeşil onay işareti
        success_msg = (
            f"\r\n\x1b[38;2;168;213;162m✓ Bağlantı kuruldu\x1b[0m"
            f" \x1b[38;2;66;71;84m—\x1b[0m"
            f" \x1b[38;2;173;198;255m{username}@{host}\x1b[0m\r\n\r\n"
        )
        await websocket.send_text(success_msg)

        # SSH çıktısını WebSocket'e yönlendiren arka plan görevi. Turda
        # bekleyen her şey okunur — eskiden 20 ms'de tek 4 KB (~200 KB/sn).
        async def forward_output():
            while True:
                try:
                    await asyncio.sleep(0.02)
                    okunan = 0
                    while channel.recv_ready() and okunan < _TUR_BASINA_AZAMI:
                        data = channel.recv(_OKUMA_PARCASI)
                        if not data:
                            break
                        okunan += len(data)
                        await websocket.send_bytes(data)
                    if channel.exit_status_ready() or channel.closed:
                        await safe_send(websocket, "\r\n\r\nBağlantı kapatıldı.\r\n")
                        # Uzak kabuk bitti: WebSocket'i de kapat, ön uç form'a dönsün
                        try:
                            await websocket.close()
                        except Exception:
                            pass
                        break
                except Exception:
                    break

        output_task = asyncio.create_task(forward_output())

        try:
            while True:
                msg = await websocket.receive()

                if msg.get("type") == "websocket.disconnect":
                    break

                if msg.get("bytes"):
                    await _kanala_yaz(channel, msg["bytes"])
                elif msg.get("text"):
                    text = msg["text"]
                    try:
                        parsed = json.loads(text)
                    except json.JSONDecodeError:
                        parsed = None
                    if isinstance(parsed, dict) and parsed.get("type") == "resize":
                        try:
                            # Aralık kelepçesi — uçsuz değerler uzak pty'ye iletilmesin
                            cols = max(20, min(int(parsed.get("cols", 220)), 500))
                            rows = max(5, min(int(parsed.get("rows", 50)), 200))
                            channel.resize_pty(width=cols, height=rows)
                        except (TypeError, ValueError):
                            pass
                    else:
                        await _kanala_yaz(channel, text.encode())
        finally:
            output_task.cancel()
            try:
                await output_task
            except asyncio.CancelledError:
                pass

    except paramiko.AuthenticationException:
        await safe_send(websocket, "\r\nHata: Kimlik doğrulama başarısız. Kullanıcı adı veya şifre hatalı.\r\n")
    except (socket.timeout, asyncio.TimeoutError):
        await safe_send(websocket, "\r\nHata: SSH bağlantısı zaman aşımına uğradı.\r\n")
    except paramiko.SSHException as exc:
        await safe_send(websocket, f"\r\nHata: SSH — {exc}\r\n")
    except ConnectionError as exc:
        await safe_send(websocket, f"\r\nHata: {exc}\r\n")
    except OSError as exc:
        await safe_send(websocket, f"\r\nHata: Bağlantı kurulamadı — {exc.strerror or exc}\r\n")
    except WebSocketDisconnect:
        pass
    finally:
        if channel:
            try:
                channel.close()
            except Exception:
                pass
        if ssh:
            try:
                ssh.close()
            except Exception:
                pass
