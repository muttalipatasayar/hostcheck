"""FTP dosya yöneticisi — oturum yaşam döngüsü + dosya işlemleri.

Bu araç YALNIZCA düz FTP konuşur (RFC 959, pasif mod). SFTP ve FTPS
bilinçli olarak yoktur; FTP şifresizdir — arayüz bunu teknisyene söyler.
Protokol ayrıntıları ve kötü niyetli sunucuya karşı savunmalar:
backends/ftp_backend.py.

Oturum modeli RDP biletinin TERSİDİR: RDP bileti tek kullanımlık ve 60
saniyeliktir; burada canlı bir FTP kontrol bağlantısı oturum boyunca yaşar.

- `session_id` URL'de DEĞİL, `X-FTP-Session` header'ında taşınır (URL'ler
  access log'a yazılır). Tek istisna indirme: native Save dialog için
  <a href> gerektiğinden ws_utils.TicketStore'dan tek kullanımlık kısa
  ömürlü bilet verilir — rdp.py'deki desenin ikinci tüketicisi.
- FTP'nin TEK kontrol bağlantısı vardır; iki komut aynı anda gönderilirse
  yanıtlar karışır ve biri ötekinin sonucunu alır (DELE'nin cevabı RNFR'ye).
  Bu yüzden YOL ÇÖZÜMLEME DAHİL her sunucu konuşması oturum kilidi altındadır
  (`_islem`). Çift tıklama paralel istek üretir; kilit onları sıraya sokar.
- Bloklayan tüm çağrılar AYRILMIŞ ThreadPoolExecutor'da ve adım başına
  zaman aşımıyla çalışır. Asılı (ya da kasıtlı yavaş) bir sunucu thread'i
  sonsuza kadar tutamaz: süre dolunca soket sert kapatılır, oturum düşer.
- Kontrol bağlantısı koparsa (sunucu boşta kalma zaman aşımı, ağ) oturum
  düşürülür ve 410 döner; arayüz bağlantı ekranına geri döner. Şifre bellekte
  tutulmadığı için sessiz yeniden bağlanma YOKTUR — bunun yerine süpürücü
  boştaki oturumlara nabız (TYPE I) gönderir.
- Idle TTL 15 dk, mutlak TTL 2 saat, arka plan süpürme, açık DELETE,
  MAX_SESSIONS=10 (tek operatörlük araç; sızıntı makineyi tüketemesin).
"""
import asyncio
import ipaddress
import os
import posixpath
import re
import secrets
import socket
import struct
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Optional

import anyio
from fastapi import APIRouter, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from rate_limiter import limiter
from ws_utils import TicketStore

from .backends.base import (
    FtpBackend,
    FtpBaglantiKoptu,
    FtpDesteklenmiyor,
    FtpGecersizGirdi,
    FtpHatasi,
    FtpKimlikHatasi,
    FtpKotaDoldu,
    FtpProtokolUyumsuz,
    FtpTlsZorunlu,
)
from .backends.ftp_backend import DuzFtpBackend
from .paths import safe_join

router = APIRouter(prefix="/api/ftp", tags=["ftp"])

# ── Limitler (.env) ───────────────────────────────────────────────────────────
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(512 * 1024 * 1024)))
MAX_LIST_ENTRIES = int(os.getenv("MAX_LIST_ENTRIES", "5000"))
MAX_INLINE_EDIT_BYTES = int(os.getenv("MAX_INLINE_EDIT_BYTES", str(1024 * 1024)))

MAX_SESSIONS = 10
IDLE_TTL = 15 * 60          # saniye
ABSOLUTE_TTL = 2 * 60 * 60  # saniye
CHUNK = 64 * 1024

VARSAYILAN_PORT = 21
SOKET_ZAMAN_ASIMI = 20.0     # ftplib soket zaman aşımı (her recv/send)
BAGLANTI_ZAMAN_ASIMI = 30.0  # DNS hariç: TCP + karşılama + oturum açma + FEAT + PWD
ADIM_ZAMAN_ASIMI = 60.0      # tek bir bloklayan adımın mutlak üst sınırı
DNS_ZAMAN_ASIMI = 5.0
NABIZ_ARALIGI = 90.0         # sn — boştaki oturuma nabız (sunucuların idle'ı genelde ≥300 sn)
SUPURME_ARALIGI = 30.0
KAPATMA_KILIT_BEKLEME = 10.0
TEMIZLIK_ZAMAN_ASIMI = 25.0  # yarım aktarımı kapatma/silme — backend'in 10 sn iptal senkronundan uzun
MAX_SILME_DERINLIGI = 32

# Ayrılmış executor — screenshot.py deseni
FTP_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ftp")

_download_tickets = TicketStore(ttl=60.0)


async def run_ftp(fn, *args, zaman_asimi: float = ADIM_ZAMAN_ASIMI):
    """Bloklayan çağrıyı FTP havuzunda, mutlak süre sınırıyla çalıştırır.

    Süre dolarsa TimeoutError yükselir; thread hâlâ soket bekliyor olabilir —
    çağıran (`_islem`) backend'i `kill()` ile serbest bırakır.
    """
    loop = asyncio.get_running_loop()
    return await asyncio.wait_for(loop.run_in_executor(FTP_EXECUTOR, fn, *args), zaman_asimi)


# ── Oturum deposu ─────────────────────────────────────────────────────────────

@dataclass
class FtpSession:
    sid: str
    backend: FtpBackend
    root: str                      # jail kökü (sunucudaki gerçek ev dizini)
    server_label: str              # "user@host:port" (breadcrumb için)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    created: float = field(default_factory=time.monotonic)
    last_used: float = field(default_factory=time.monotonic)
    last_io: float = field(default_factory=time.monotonic)   # son sunucu konuşması (nabız dahil)
    kapaniyor: bool = False


_SESSIONS: dict[str, FtpSession] = {}
_sweeper_task: Optional[asyncio.Task] = None
_ARKA_PLAN: set[asyncio.Task] = set()   # referanssız görev GC'ye gidebilir


def _arka_planda(coro) -> None:
    gorev = asyncio.get_running_loop().create_task(coro)
    _ARKA_PLAN.add(gorev)
    gorev.add_done_callback(_ARKA_PLAN.discard)


async def _kapat(sess: FtpSession, nazik: bool = True) -> None:
    """Backend'i kilit altında kapatır; kilit alınamazsa (uzun aktarım) sert kapatır."""
    kilit_alindi = False
    try:
        await asyncio.wait_for(sess.lock.acquire(), KAPATMA_KILIT_BEKLEME)
        kilit_alindi = True
    except TimeoutError:
        sess.backend.kill()
        nazik = False
    try:
        await run_ftp(sess.backend.close, nazik, zaman_asimi=15.0)
    except Exception:
        sess.backend.kill()
    finally:
        if kilit_alindi:
            sess.lock.release()


def _oturumu_dusur(sess: FtpSession, *, sert: bool = False) -> None:
    """Oturumu depodan hemen çıkarır; kapanış arka planda yapılır.

    sert=True: bir thread soket bekliyor olabilir — önce soketler kesilir.
    """
    if _SESSIONS.get(sess.sid) is sess:
        _SESSIONS.pop(sess.sid, None)
    if sess.kapaniyor:
        return
    sess.kapaniyor = True
    if sert:
        sess.backend.kill()
    _arka_planda(_kapat(sess, nazik=not sert))


async def _temizle(sess: FtpSession, fn, *args) -> None:
    """Hata/iptal sonrası temizlik adımı (yarım aktarımı kapat, yarım dosyayı sil).

    Kendi hatasını YUTAR — asıl hata zaten yükselmekte — ama kanalı belirsiz
    bırakan sonuçlarda oturumu düşürür. Zaman aşımında executor thread'i hâlâ
    kontrol soketini okuyor olabilir: çağıran kilidi bırakmadan ÖNCE soketler
    kesilmeli, yoksa sonraki istek aynı kanalda konuşur ve yanıtlar kayar.
    """
    try:
        await run_ftp(fn, *args, zaman_asimi=TEMIZLIK_ZAMAN_ASIMI)
    except TimeoutError:
        _oturumu_dusur(sess, sert=True)
    except Exception:
        if sess.backend.kirik:
            _oturumu_dusur(sess)


async def _nabiz(sess: FtpSession) -> None:
    if sess.lock.locked() or sess.kapaniyor:
        return  # meşgul oturum zaten konuşuyor
    async with sess.lock:
        try:
            await run_ftp(sess.backend.keepalive, zaman_asimi=SOKET_ZAMAN_ASIMI + 5)
            sess.last_io = time.monotonic()
        except TimeoutError:
            _oturumu_dusur(sess, sert=True)
        except Exception:
            _oturumu_dusur(sess)


async def _sweeper():
    while True:
        await asyncio.sleep(SUPURME_ARALIGI)
        now = time.monotonic()
        for sess in list(_SESSIONS.values()):
            try:
                # Uzun bir indirme/yükleme kilidi tutar: meşgul oturum boşta sayılmaz
                mesgul = sess.lock.locked()
                if now - sess.created > ABSOLUTE_TTL or (not mesgul and now - sess.last_used > IDLE_TTL):
                    _oturumu_dusur(sess)
                elif not mesgul and now - sess.last_io > NABIZ_ARALIGI:
                    _arka_planda(_nabiz(sess))
            except Exception:
                _SESSIONS.pop(sess.sid, None)  # süpürücü tek oturum yüzünden ölmesin


def _ensure_sweeper():
    global _sweeper_task
    if _sweeper_task is None or _sweeper_task.done():
        _sweeper_task = asyncio.get_running_loop().create_task(_sweeper())


def get_session(x_ftp_session: Optional[str] = Header(default=None)) -> FtpSession:
    sess = _SESSIONS.get(x_ftp_session or "")
    if sess is None:
        raise HTTPException(410, "FTP oturumu bulunamadı veya süresi doldu — yeniden bağlanın")
    # TTL süpürücüyü beklemeden de uygulanır — süresi dolmuş oturum kullanılamaz
    now = time.monotonic()
    if now - sess.last_used > IDLE_TTL or now - sess.created > ABSOLUTE_TTL:
        _oturumu_dusur(sess)
        raise HTTPException(410, "FTP oturumunun süresi doldu (boşta kalma) — yeniden bağlanın")
    sess.last_used = now
    return sess


def _map_ftp_error(exc: Exception) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, FileNotFoundError):
        return HTTPException(404, str(exc) or "Dosya veya dizin bulunamadı")
    if isinstance(exc, PermissionError):
        return HTTPException(403, str(exc) or "İzin reddedildi — sunucudaki dosya izinlerini kontrol edin")
    if isinstance(exc, FileExistsError):
        return HTTPException(409, str(exc) or "Aynı ada sahip bir dosya/dizin zaten var")
    if isinstance(exc, FtpGecersizGirdi):
        return HTTPException(400, str(exc))
    if isinstance(exc, FtpDesteklenmiyor):
        return HTTPException(501, str(exc))
    if isinstance(exc, FtpKotaDoldu):
        return HTTPException(507, str(exc))
    if isinstance(exc, FtpHatasi):
        return HTTPException(502, str(exc))
    return HTTPException(502, f"FTP hatası: {type(exc).__name__}")


@asynccontextmanager
async def _islem(sess: FtpSession):
    """Bir uç noktanın TÜM sunucu konuşmasını kapsar: kilit + hata çevirisi.

    Bloğun içinde istisnalar HTTPException'a ÇEVRİLMEZ — burada çevrilir ki
    kopan bağlantı (FtpBaglantiKoptu / zaman aşımı) oturumu düşürebilsin.
    """
    async with sess.lock:
        try:
            yield
        except asyncio.CancelledError:
            # İstek iptal edildi (istemci koptu) ama executor thread'i komutun
            # ortasında olabilir. Kilit bırakılınca bir sonraki istek AYNI kontrol
            # bağlantısında konuşur ve yanıtlar karışır — oturum feda edilir.
            _oturumu_dusur(sess, sert=True)
            raise
        except TimeoutError:
            _oturumu_dusur(sess, sert=True)
            raise HTTPException(
                410, "FTP sunucusu zamanında yanıt vermedi — oturum güvenlik için kapatıldı, yeniden bağlanın")
        except FtpBaglantiKoptu as exc:
            _oturumu_dusur(sess)
            raise HTTPException(410, str(exc))
        except HTTPException:
            raise
        except Exception as exc:
            raise _map_ftp_error(exc)
        finally:
            sess.last_io = time.monotonic()
            if sess.backend.kirik:
                _oturumu_dusur(sess)


async def _resolve(sess: FtpSession, user_path: str, *, must_exist: bool = True) -> str:
    """Jail doğrulaması: string jail (safe_join) + sunucunun kendi çözümlemesi.

    YALNIZCA `_islem` içinde çağrılır (kontrol bağlantısını kullanır).

    Uzak symlink saf string mantığını yener: /home/u/dis -> /etc gibi bir
    dizin linki, string olarak kök içinde görünür. Bu yüzden EYLEMDEN ÖNCE
    sunucunun kanonik yolu (CWD + PWD) ile doğrulanır. must_exist=False:
    hedef yok (upload/mkdir) ya da hedefin KENDİSİ üzerinde işlem yapılacak
    (silme/taşıma bir linki izlemez) — yalnızca üst dizin doğrulanır.
    """
    real = safe_join(sess.root, user_path)
    # Kökün üst dizini jail dışıdır — kök için kökün kendisi doğrulanır
    probe = real if (must_exist or real == sess.root) else (posixpath.dirname(real) or "/")
    resolved = await run_ftp(sess.backend.realpath, probe)
    root_stripped = sess.root.rstrip("/")  # kök '/' ise '' — '//' prefix'i üretme
    if resolved != (root_stripped or "/") and not resolved.startswith(root_stripped + "/"):
        raise HTTPException(400, "Yol kök dizinin dışına çıkıyor (symlink algılandı)")
    return real


# ── Hedef doğrulama (bağlanmadan önce) ───────────────────────────────────────

_HOST_RE = re.compile(r"^[A-Za-z0-9._:-]+$")


def _yasakli_adres(ip: ipaddress._BaseAddress) -> bool:
    """Panelin KENDİSİNE ya da ağ altyapısına işaret eden adresler.

    Özel ağlar (10/8, 192.168/16 …) bilerek SERBEST: araç yönetici katmanında
    (Nginx Basic Auth) ve teknisyenler iç ağdaki hosting sunucularına da
    bağlanıyor — SSH/RDP uçlarıyla aynı model. Ama loopback'e bağlanmanın
    meşru bir kullanımı yok: panelin kendi servislerini (guacd 4822, backend
    8000, veritabanları) tarayan bir port tarayıcıya dönüşürdü. Bulut
    metadata servisi (169.254.169.254) link-local olarak burada kapanır.

    Bu yalnızca adres SINIFIDIR. Aynı servislere makinenin genel IP'sinden ve
    konteyner köprülerinden de ulaşılır — onları `_yerel_ag_hedefi_mi` kapatır.
    """
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("0.0.0.0/8"):
        return True
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved


# Konteyner / sanal makine köprüleri: bunların arkasındaki adresler panel
# sunucusunun KENDİ servisleridir (Docker 127.0.0.1'e yayınlasa bile köprü
# IP'sinden doğrudan erişilir). tun/tap BİLEREK yok — VPN ile bağlanılan iç
# ağlardaki hosting sunucuları meşru hedeftir.
_SANAL_ARAYUZ = re.compile(
    r"^(docker\d*|br-[0-9a-f]{12}|veth|virbr\d*|lxcbr\d*|lxdbr\d*|cni|podman|flannel|cali|weave|kube-bridge)")


def _cikis_arayuzu(ip: ipaddress._BaseAddress, v4_tablo: Optional[str] = None,
                   v6_tablo: Optional[str] = None) -> Optional[str]:
    """Çekirdeğin yönlendirme tablosuna göre `ip`'ye giden arayüzün adı.

    En uzun önek eşleşmesi; /proc yoksa (Linux dışı geliştirme) None.
    Tablolar test için dışarıdan verilebilir.
    """
    en_iyi: Optional[tuple[int, str]] = None
    try:
        if ip.version == 4:
            metin = v4_tablo if v4_tablo is not None else open("/proc/net/route").read()
            for satir in metin.splitlines()[1:]:
                p = satir.split()
                if len(p) < 8:
                    continue
                hedef = ipaddress.IPv4Address(struct.pack("<L", int(p[1], 16)))
                maske = ipaddress.IPv4Address(struct.pack("<L", int(p[7], 16)))
                ag = ipaddress.IPv4Network((hedef, str(maske)), strict=False)
                if ip in ag and (en_iyi is None or ag.prefixlen > en_iyi[0]):
                    en_iyi = (ag.prefixlen, p[0])
        else:
            metin = v6_tablo if v6_tablo is not None else open("/proc/net/ipv6_route").read()
            for satir in metin.splitlines():
                p = satir.split()
                if len(p) < 10:
                    continue
                ag = ipaddress.IPv6Network(
                    (ipaddress.IPv6Address(bytes.fromhex(p[0])), int(p[1], 16)), strict=False)
                if ip in ag and (en_iyi is None or ag.prefixlen > en_iyi[0]):
                    en_iyi = (ag.prefixlen, p[9])
    except (OSError, ValueError):
        return None
    return en_iyi[1] if en_iyi else None


def _yerel_adres_mi(ip: ipaddress._BaseAddress) -> bool:
    """`ip` bu makinenin kendi adreslerinden biri mi (genel IP ve köprü ağ
    geçitleri dahil)? UDP connect paket GÖNDERMEZ, yalnızca rota seçtirir:
    hedef yerelse çekirdek kaynak adres olarak hedefin kendisini seçer."""
    aile = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    try:
        with socket.socket(aile, socket.SOCK_DGRAM) as s:
            s.connect((str(ip), 9))
            return ipaddress.ip_address(s.getsockname()[0].split("%", 1)[0]) == ip
    except OSError:
        return False


def _yerel_ag_hedefi_mi(ip: ipaddress._BaseAddress) -> bool:
    """Panel sunucusunun kendisi ya da üzerindeki konteyner ağı mı?

    `_yasakli_adres` adres SINIFINA bakar (loopback, link-local…); bu ise
    makineye özgüdür: 127.0.0.1 kapalıyken aynı servislere sunucunun genel
    IP'sinden ya da Docker köprüsündeki konteyner IP'sinden ulaşılabiliyordu
    (Aralık 2026 incelemesi: guacd 127.0.0.1'e yayınlı, 172.17.0.x:4822'den açık).
    """
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if _yerel_adres_mi(ip):
        return True
    arayuz = _cikis_arayuzu(ip)
    return bool(arayuz and _SANAL_ARAYUZ.match(arayuz))


def _host_temizle(ham: str) -> str:
    host = ham.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        host = host.encode("idna").decode("ascii") if not host.isascii() else host
    except UnicodeError:
        raise HTTPException(400, "Geçersiz sunucu adresi")
    if not host or len(host) > 253 or not _HOST_RE.match(host):
        raise HTTPException(400, "Geçersiz sunucu adresi — alan adı veya IP girin (protokol ve yol olmadan)")
    return host


async def _hedefi_coz(host: str, port: int) -> str:
    """Hostu BİR KEZ çözer, yasaklı adresleri reddeder, bağlanılacak IP'yi döndürür.

    Bağlantı bu IP'ye yapılır (hostname'e değil): işletim sistemi ikinci kez
    çözseydi doğrulama ile bağlantı arasında DNS rebinding penceresi açılırdı.
    Tek bir adres bile yasaklıysa tamamı reddedilir (round-robin hilesi).
    """
    try:
        adresler = [ipaddress.ip_address(host)]
    except ValueError:
        loop = asyncio.get_running_loop()
        try:
            bilgiler = await asyncio.wait_for(
                loop.run_in_executor(
                    FTP_EXECUTOR, lambda: socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)),
                DNS_ZAMAN_ASIMI,
            )
        except TimeoutError:
            raise HTTPException(504, f"Alan adı çözümlemesi zaman aşımına uğradı: {host}")
        except OSError:
            raise HTTPException(400, f"Alan adı çözümlenemedi: {host}")
        adresler = []
        for bilgi in bilgiler:
            ip = ipaddress.ip_address(bilgi[4][0].split("%", 1)[0])
            if ip not in adresler:
                adresler.append(ip)
        if not adresler:
            raise HTTPException(400, f"Alan adı çözümlenemedi: {host}")
    for ip in adresler:
        if _yasakli_adres(ip):
            raise HTTPException(
                400, "Bu adres panel sunucusunun kendisine ya da ağ altyapısına işaret ediyor "
                     "(loopback / link-local / rezerve) — bağlanılamaz")
        if _yerel_ag_hedefi_mi(ip):
            raise HTTPException(
                400, "Bu adres panel sunucusunun kendisine ya da üzerindeki konteyner ağına "
                     "işaret ediyor — bağlanılamaz")
    return str(adresler[0])


# ── Modeller ──────────────────────────────────────────────────────────────────

class SessionRequest(BaseModel):
    protocol: str = Field("ftp", max_length=16)
    host: str = Field(..., min_length=1, max_length=255)
    port: int = Field(VARSAYILAN_PORT, ge=1, le=65535)
    username: str = Field(..., min_length=1, max_length=255)
    password: str = Field("", max_length=512)


class SessionResponse(BaseModel):
    session_id: str
    cwd: str
    home: str
    features: list[str]
    server: str
    protocol: str = "ftp"


class PathBody(BaseModel):
    path: str = Field(..., max_length=4096)


class RenameBody(BaseModel):
    src: str = Field(..., max_length=4096)
    dst: str = Field(..., max_length=4096)


class DeleteBody(BaseModel):
    path: str = Field(..., max_length=4096)
    recursive: bool = False


class ChmodBody(BaseModel):
    path: str = Field(..., max_length=4096)
    mode: str = Field(..., pattern=r"^[0-7]{3,4}$")


class WriteBody(BaseModel):
    path: str = Field(..., max_length=4096)
    # Karakter sınırı; bayt sınırı (UTF-8) uçta ayrıca uygulanır
    content: str = Field(..., max_length=MAX_INLINE_EDIT_BYTES)


# ── Oturum uçları ─────────────────────────────────────────────────────────────

def _zaman_asimi_mesaji(port: int) -> str:
    ek = ""
    if port == 990:
        ek = " 990 örtük FTPS portudur; bu araç yalnızca düz FTP destekler (genellikle port 21)."
    elif port == 22:
        ek = " 22 SSH/SFTP portudur; FTP genellikle 21'dedir."
    return f"FTP bağlantısı zaman aşımına uğradı — sunucu karşılama mesajı göndermedi.{ek}"


@router.post("/session", response_model=SessionResponse)
@limiter.limit("10/minute")
async def create_session(request: Request, payload: SessionRequest):
    if payload.protocol.strip().lower() != "ftp":
        raise HTTPException(400, "Bu araç yalnızca düz FTP ile bağlanır — SFTP ve FTPS desteklenmez")
    if len(_SESSIONS) >= MAX_SESSIONS:
        raise HTTPException(429, f"En fazla {MAX_SESSIONS} eşzamanlı FTP oturumu açılabilir — kullanılmayanları kapatın")

    username = payload.username.strip()
    if not username:
        raise HTTPException(400, "Kullanıcı adı zorunludur")
    for alan, deger in (("Kullanıcı adı", username), ("Şifre", payload.password)):
        if re.search(r"[\x00-\x1f\x7f]", deger):
            raise HTTPException(400, f"{alan} satır sonu veya kontrol karakteri içeremez")

    host = _host_temizle(payload.host)
    ip = await _hedefi_coz(host, payload.port)

    backend = DuzFtpBackend(ip, payload.port, username, zaman_asimi=SOKET_ZAMAN_ASIMI)
    try:
        await run_ftp(backend.baglan, payload.password, zaman_asimi=BAGLANTI_ZAMAN_ASIMI)
    except TimeoutError:
        backend.kill()
        _arka_planda(run_ftp(backend.close, False, zaman_asimi=10.0))
        raise HTTPException(504, _zaman_asimi_mesaji(payload.port))
    except BaseException as exc:
        if not isinstance(exc, Exception):
            backend.kill()   # iptal: bağlanan thread hâlâ soket bekliyor olabilir
        _arka_planda(run_ftp(backend.close, False, zaman_asimi=10.0))
        if isinstance(exc, FtpKimlikHatasi):
            raise HTTPException(401, str(exc))
        if isinstance(exc, (FtpTlsZorunlu, FtpProtokolUyumsuz, FtpGecersizGirdi)):
            raise HTTPException(400, str(exc))
        if isinstance(exc, FtpHatasi):
            raise HTTPException(502, str(exc))
        if isinstance(exc, ConnectionRefusedError):
            raise HTTPException(502, f"Sunucu {payload.port} numaralı portta bağlantıyı reddetti — FTP servisi çalışıyor mu?")
        if isinstance(exc, (OSError, EOFError)):
            raise HTTPException(502, f"Sunucuya ulaşılamadı: {str(exc)[:120] or type(exc).__name__}")
        if isinstance(exc, Exception):
            raise HTTPException(502, f"FTP bağlantı hatası: {type(exc).__name__}")
        raise

    # Eşzamanlı bağlantılar sınırı aşmış olabilir — kayıttan ÖNCE yeniden kontrol
    if len(_SESSIONS) >= MAX_SESSIONS:
        _arka_planda(run_ftp(backend.close, True, zaman_asimi=10.0))
        raise HTTPException(429, f"En fazla {MAX_SESSIONS} eşzamanlı FTP oturumu açılabilir — kullanılmayanları kapatın")

    session_id = secrets.token_urlsafe(32)
    _SESSIONS[session_id] = FtpSession(
        sid=session_id, backend=backend, root=backend.home(),
        server_label=f"{username}@{host}:{payload.port}",
    )
    _ensure_sweeper()

    return SessionResponse(
        session_id=session_id, cwd="/", home="/",
        features=sorted(backend.capabilities), server=_SESSIONS[session_id].server_label,
    )


@router.delete("/session")
@limiter.limit("30/minute")
async def close_session(request: Request, x_ftp_session: Optional[str] = Header(default=None)):
    sess = _SESSIONS.get(x_ftp_session or "")
    if sess:
        _oturumu_dusur(sess)
    return {"detail": "Oturum kapatıldı"}


# ── Dosya işlemleri ───────────────────────────────────────────────────────────

@router.get("/list")
@limiter.limit("120/minute")
async def list_dir(request: Request, path: str = "/", x_ftp_session: Optional[str] = Header(default=None)):
    sess = get_session(x_ftp_session)
    async with _islem(sess):
        real = await _resolve(sess, path)
        entries, truncated = await run_ftp(sess.backend.listdir, real, MAX_LIST_ENTRIES)
    # Dizinler önce, ada göre sırala
    entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
    return {"path": path, "entries": entries, "truncated": truncated}


@router.post("/mkdir")
@limiter.limit("60/minute")
async def make_dir(request: Request, body: PathBody, x_ftp_session: Optional[str] = Header(default=None)):
    sess = get_session(x_ftp_session)
    async with _islem(sess):
        real = await _resolve(sess, body.path, must_exist=False)
        await run_ftp(sess.backend.mkdir, real)
    return {"detail": "Dizin oluşturuldu"}


@router.post("/rename")
@limiter.limit("60/minute")
async def rename(request: Request, body: RenameBody, x_ftp_session: Optional[str] = Header(default=None)):
    sess = get_session(x_ftp_session)
    async with _islem(sess):
        # Taşıma linkin KENDİSİNİ taşır, hedefini izlemez → üst dizin doğrulanır
        real_src = await _resolve(sess, body.src, must_exist=False)
        real_dst = await _resolve(sess, body.dst, must_exist=False)
        if real_src == sess.root:
            raise HTTPException(400, "Kök dizin yeniden adlandırılamaz")
        await run_ftp(sess.backend.rename, real_src, real_dst)
    return {"detail": "Yeniden adlandırıldı"}


async def _dizin_link_mi(sess: FtpSession, real: str) -> tuple[bool, str]:
    """Silinecek ÜST SEVİYE dizin aslında bir link mi? → (link_mi, beklenen_kanonik_yol)

    Yolun ARA bileşenleri link olabilir (kullanıcı bir linkin içinde geziyor);
    bu yüzden ölçüt "kanonik üst dizin + ad"dır, ham yol değil. Listeleme
    işareti üst dizinin link duyarlı listesinden alınır.
    """
    ust = await run_ftp(sess.backend.realpath, posixpath.dirname(real) or "/")
    ad = posixpath.basename(real)
    ust_girdileri, _ = await run_ftp(sess.backend.listdir, ust, None, True)
    if any(g["name"] == ad and g["type"] == "link" for g in ust_girdileri):
        return True, posixpath.join(ust, ad)
    return False, posixpath.join(ust, ad)


async def _sil_ozyinelemeli(sess: FtpSession, real: str, beklenen: str, derinlik: int = 0) -> None:
    """Derinlik öncelikli silme; her sunucu komutu ayrı bir zaman aşımlı adım.

    LİNKLERE GİRMEZ: dışarıyı (ya da ağacın başka bir dalını) gösteren bir
    link üzerinden içerik silinmesin. Bağımsız işaretler kullanılır, çünkü
    sunucular farklı davranır (pyftpdlib MLSD'de linki 'dir' gösterir VE
    PWD'de mantıksal yolu söyler — tek işaretle kör kalınır):
      1. MLSD girdiyi link bildirir (OS.unix=slink),
      2. LIST girdiyi 'l' bildirir (Unix sunucularda lstat semantiği) —
         link duyarlı listeleme 1 ile 2'yi çapraz doğrular,
      3. dizine girince sunucunun bildirdiği kanonik yol (PWD) `beklenen`
         değildir (fiziksel PWD döndüren sunucular).
    Bir dizin, işaretlerden biri bile link diyorsa link sayılır: yalnızca
    linkin kendisi silinir (DELE).
    """
    if derinlik > MAX_SILME_DERINLIGI:
        raise HTTPException(400, "Dizin ağacı çok derin — silme durduruldu")
    kanonik = await run_ftp(sess.backend.realpath, real)
    if kanonik != beklenen:
        await run_ftp(sess.backend.delete_file, real)   # linkin KENDİSİ
        return
    taban = kanonik.rstrip("/")
    for _ in range(1000):  # büyük dizin: parça parça listele-sil
        girdiler, kesildi = await run_ftp(sess.backend.listdir, kanonik, MAX_LIST_ENTRIES, True)
        for girdi in girdiler:
            cocuk = taban + "/" + girdi["name"]
            if posixpath.dirname(cocuk) != (taban or "/"):
                raise HTTPException(502, "Sunucu geçersiz bir dosya adı bildirdi — silme durduruldu")
            if girdi["type"] == "dir":
                await _sil_ozyinelemeli(sess, cocuk, beklenen=cocuk, derinlik=derinlik + 1)
            else:
                await run_ftp(sess.backend.delete_file, cocuk)   # dosya VE link
        if not kesildi:
            break
    await run_ftp(sess.backend.rmdir, kanonik)


@router.post("/delete")
@limiter.limit("60/minute")
async def delete(request: Request, body: DeleteBody, x_ftp_session: Optional[str] = Header(default=None)):
    sess = get_session(x_ftp_session)
    async with _islem(sess):
        # Silme linki izlemez → yalnızca üst dizin doğrulanır; link dışarıyı
        # gösterse bile linkin KENDİSİ silinebilmeli.
        real = await _resolve(sess, body.path, must_exist=False)
        if real == sess.root:
            raise HTTPException(400, "Kök dizin silinemez")
        st = await run_ftp(sess.backend.stat, real)
        if st["type"] == "dir":
            # Önce link mi? MLST linki izleyip 'dir' diyebilir; link ise
            # "recursive gerekli" demek yanıltıcı olurdu — yalnızca link silinir.
            link_mi, beklenen = await _dizin_link_mi(sess, real)
            if link_mi:
                await run_ftp(sess.backend.delete_file, real)
            elif not body.recursive:
                raise HTTPException(409, "Dizin boş değilse recursive=true gerekir")
            else:
                await _sil_ozyinelemeli(sess, real, beklenen)
        else:
            await run_ftp(sess.backend.delete_file, real)   # dosya VE link
    return {"detail": "Silindi"}


@router.post("/chmod")
@limiter.limit("60/minute")
async def chmod(request: Request, body: ChmodBody, x_ftp_session: Optional[str] = Header(default=None)):
    sess = get_session(x_ftp_session)
    if "chmod" not in sess.backend.capabilities:
        raise HTTPException(400, "Bu protokol chmod desteklemiyor")
    async with _islem(sess):
        real = await _resolve(sess, body.path)
        await run_ftp(sess.backend.chmod, real, int(body.mode, 8))
    return {"detail": f"İzinler {body.mode} olarak ayarlandı"}


# ── Satır içi düzenleme ───────────────────────────────────────────────────────

@router.get("/file")
@limiter.limit("60/minute")
async def read_file(request: Request, path: str, x_ftp_session: Optional[str] = Header(default=None)):
    sess = get_session(x_ftp_session)
    async with _islem(sess):
        real = await _resolve(sess, path)
        st = await run_ftp(sess.backend.stat, real)
        if st["type"] == "dir":
            raise HTTPException(400, "Dizin düzenlenemez — bir dosya seçin")
        if st["size"] > MAX_INLINE_EDIT_BYTES:
            raise HTTPException(
                413,
                f"Dosya {st['size']} bayt — satır içi düzenleyici sınırı "
                f"{MAX_INLINE_EDIT_BYTES // 1024} KB. Dosyayı indirin.",
            )
        data = await run_ftp(sess.backend.read_bytes, real, MAX_INLINE_EDIT_BYTES + 1)
    if len(data) > MAX_INLINE_EDIT_BYTES:
        raise HTTPException(413, "Dosya satır içi düzenleyici sınırını aşıyor — dosyayı indirin")
    # errors="replace" ile açmak, kaydedince geri dönüşsüz bozmak demekti:
    # cp1254 bir PHP dosyasında tek satır değişse tüm Türkçe karakterler U+FFFD
    # olurdu. UTF-8 değilse düzenleyici hiç açılmaz.
    try:
        icerik = data.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(
            415, "Dosya UTF-8 metin değil (ikili ya da farklı kodlama, ör. Windows-1254) — "
                 "satır içi düzenleyici kaydederken içeriği bozardı. Dosyayı indirip düzenleyin.")
    return {"path": path, "size": len(data), "content": icerik}


@router.put("/file")
@limiter.limit("60/minute")
async def write_file(request: Request, body: WriteBody, x_ftp_session: Optional[str] = Header(default=None)):
    sess = get_session(x_ftp_session)
    data = body.content.encode("utf-8")
    if len(data) > MAX_INLINE_EDIT_BYTES:
        raise HTTPException(413, "İçerik satır içi düzenleyici sınırını aşıyor")
    async with _islem(sess):
        real = await _resolve(sess, body.path, must_exist=False)
        await run_ftp(sess.backend.write_bytes, real, data)
    return {"detail": "Kaydedildi", "size": len(data)}


# ── Yükleme ───────────────────────────────────────────────────────────────────

@router.post("/upload")
@limiter.limit("60/minute")
async def upload(
    request: Request,
    file: UploadFile,
    path: str = Form("/"),
    x_ftp_session: Optional[str] = Header(default=None),
):
    sess = get_session(x_ftp_session)
    filename = (file.filename or "dosya").replace("\\", "/").rsplit("/", 1)[-1]
    if not filename or filename in (".", "..") or re.search(r"[\x00-\x1f\x7f]", filename):
        raise HTTPException(400, "Geçersiz dosya adı")
    # Sunucuya dokunmadan önce: Starlette gövdeyi zaten diske almış, boyut belli
    if file.size is not None and file.size > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"Dosya {MAX_UPLOAD_BYTES // (1024*1024)} MB yükleme sınırını aşıyor")
    target_user_path = path.rstrip("/") + "/" + filename

    written = 0
    async with _islem(sess):
        real = await _resolve(sess, target_user_path, must_exist=False)
        # Hedef ÖNCEDEN var mıydı? Başarısız yüklemede yalnızca BU yüklemenin
        # yarattığı yarım dosya silinir. Mevcut dosyaya DELE gönderilmez:
        # atomik yükleme yapan sunucularda (ProFTPD HiddenStores, Pure-FTPd
        # NoTruncate) orijinal hata sonrasında sağlamdır — silmek, örneğin
        # kota dolduğu için yarıda kalan bir wp-config.php güncellemesini
        # siteyi düşüren bir silmeye çevirirdi.
        try:
            await run_ftp(sess.backend.stat, real)
            onceden_vardi = True
        except FileNotFoundError:
            onceden_vardi = False
        except (FtpBaglantiKoptu, TimeoutError):
            raise
        except Exception:
            onceden_vardi = True   # bilinemiyor → güvenli taraf: silme yapılmaz
        handle = await run_ftp(sess.backend.open_write, real)
        tamam = False
        try:
            while True:
                chunk = await file.read(CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        413, f"Dosya {MAX_UPLOAD_BYTES // (1024*1024)} MB yükleme sınırını aşıyor")
                await run_ftp(handle.write, chunk)
                sess.last_used = time.monotonic()
            await run_ftp(handle.close)   # 552 kota vb. burada yükselir
            tamam = True
        except Exception as exc:
            if onceden_vardi and not isinstance(exc, (FtpBaglantiKoptu, TimeoutError)):
                hata = _map_ftp_error(exc)
                raise HTTPException(
                    hata.status_code,
                    f"{hata.detail} — DİKKAT: sunucudaki mevcut '{filename}' yarım kalmış "
                    "olabilir (sunucuya göre); dosyayı kontrol edin.",
                ) from exc
            raise
        finally:
            if not tamam:
                # İstemci koparsa görev iptal edilir — temizlik iptalden korunur
                with anyio.CancelScope(shield=True):
                    await _temizle(sess, handle.close, True)
                    if not onceden_vardi and not sess.kapaniyor:
                        await _temizle(sess, sess.backend.delete_file, real)

    return {"detail": "Yüklendi", "name": filename, "size": written}


# ── İndirme (tek kullanımlık bilet) ──────────────────────────────────────────

@router.post("/download-ticket")
@limiter.limit("60/minute")
async def download_ticket(request: Request, body: PathBody, x_ftp_session: Optional[str] = Header(default=None)):
    sess = get_session(x_ftp_session)
    async with _islem(sess):
        real = await _resolve(sess, body.path)
        st = await run_ftp(sess.backend.stat, real)
    if st["type"] == "dir":
        raise HTTPException(400, "Dizin indirilemez — dosya seçin")
    ticket = _download_tickets.issue({
        "session_id": sess.sid,
        "real": real,
        "filename": posixpath.basename(real),
        "size": st["size"],
    })
    return {"ticket": ticket, "expires_in": 60}


@router.get("/download")
@limiter.limit("60/minute")
async def download(request: Request, ticket: str):
    params = _download_tickets.redeem(ticket.strip())
    if params is None:
        raise HTTPException(410, "İndirme bileti geçersiz veya süresi dolmuş — yeniden deneyin")
    sess = _SESSIONS.get(params["session_id"] or "")
    if sess is None:
        raise HTTPException(410, "FTP oturumu kapanmış — yeniden bağlanın")
    sess.last_used = time.monotonic()
    beyan = int(params["size"])

    async def streamer():
        # Gövde gönderilmeye başladıktan sonra HTTP hatası dönülemez: hata
        # olursa akış kesilir (tarayıcı eksik Content-Length'i hata sayar).
        async with sess.lock:
            handle = None
            try:
                handle = await run_ftp(sess.backend.open_read, params["real"])
                gonderilen = 0
                while True:
                    kalan = beyan - gonderilen
                    # Beyan edilen boyuta ulaşınca 1 baytlık YOKLAMA okuması:
                    # EOF görülürse aktarım normal kapanır. Görülmezse kapanış
                    # "iptal" sayılır ve sunucuyla ABOR senkronu gerekir —
                    # tam indirilmiş dosya için gereksiz ve yavaş bir yol.
                    chunk = await run_ftp(handle.read, min(CHUNK, kalan) if kalan > 0 else 1)
                    if not chunk or kalan <= 0:
                        break   # EOF ya da dosya büyümüş: beyanı AŞMA (Content-Length ihlali)
                    gonderilen += len(chunk)
                    sess.last_used = sess.last_io = time.monotonic()
                    yield chunk
            except TimeoutError:
                _oturumu_dusur(sess, sert=True)
            except Exception:
                pass
            finally:
                # İstemci indirmeyi yarıda keserse bu blok iptal edilmiş bir
                # görevde çalışır; kalkan olmadan close() hiç çalışmaz, sunucunun
                # 426/226 yanıtı okunmadan kalır ve SONRAKİ HER KOMUT bir yanıt kayar.
                with anyio.CancelScope(shield=True):
                    if handle is not None:
                        await _temizle(sess, handle.close)
                    if sess.backend.kirik:
                        _oturumu_dusur(sess)

    quoted = urllib.parse.quote(params["filename"])
    return StreamingResponse(
        streamer(),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quoted}",
            "Content-Length": str(beyan),
            "X-Content-Type-Options": "nosniff",
        },
    )
