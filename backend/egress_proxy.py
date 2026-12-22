"""Tarayıcı çıkış vekili — Playwright tabanlı uçların AĞ SEVİYESİNDEKİ SSRF kapısı.

Neden bir vekil (proxy)?
------------------------
Eskiden tek kapı `page.route` kancasıydı. 22 Ara 2026 incelemesinde yerelde
kanıtlandı ki kanca tarayıcının her isteğini GÖRMEZ:

  * Yönlendirme: kanca yalnızca zincirin İLK isteğini görür (Playwright
    belgesi: "handler will only be called for the first url if the response
    is a redirect"). `saldirgan.com → 302 → http://127.0.0.1:8000/...` iç
    sayfayı ekran görüntüsüne sokuyordu.
  * WebSocket, Service Worker ve popup istekleri kancaya hiç düşmez.
  * Kanca adı kendisi çözüp `continue_()` der, Chromium AYNI adı ikinci kez
    çözer → alt kaynaklarda DNS rebinding penceresi.
  * `--host-resolver-rules=MAP host IPv6` köşeli parantez olmadan sessizce
    yok sayılıyordu; çift yığınlı sitelerde ana host pini de yoktu.

Vekil bunların hepsini tek yerde kapatır: Chromium `--proxy-server` ile
BÜTÜN trafiğini (`<-loopback>` ile loopback dahil) buraya yollar; vekil her
bağlantıda hedefi BİR KEZ çözer, genel değilse reddeder ve doğrulanmış IP'ye
bağlanır. Chromium kendisi hiç DNS çözmez, dolayısıyla rebinding penceresi
de yoktur.

Kapsam
------
* HTTPS ve ws/wss: `CONNECT host:port` → doğrula → IP'ye tünel.
* Düz HTTP: `GET http://host/yol` → doğrula → IP'ye bağlan, istek satırını
  origin-form'a çevir. Bağlantı başına TEK istek (`Connection: close` iki
  yönde de zorlanır): Chromium aynı vekil bağlantısını başka bir host için
  yeniden kullanamasın.
* WebRTC UDP'si vekilden geçmez — `tarayici_argumanlari` onu kapatır.
* Vekile yalnızca servisin kendi kullanıcısının soketleri bağlanabilir
  (`baglanti_sahibi`): loopback makinedeki diğer kullanıcılara da açıktır.

`sabit` sözlüğü
---------------
Uç, ana hostu zaten `resolve_public_ips_async` ile doğruladı. O IP vekile
`sabit={host: ip}` olarak verilir ve o host için YENİDEN çözümleme yapılmaz:
tarayıcı, ölçümün ve zamanlama fazlarının kullandığı aynı adrese gider.
Bu girdiler doğrulanmış kabul edilir — buraya yalnızca kapıdan geçmiş IP
konmalıdır.

İş parçacığı modeli
-------------------
Playwright senkron API'si ayrı thread'lerde koşar (ekran görüntüsü 2, Site
Hızı 1 worker). Vekil sunucuları paylaşılan TEK bir arka plan event
loop'unda çalışır; her tarayıcı açılışı kendi sunucusunu (kendi portu, kendi
`sabit`'i) alır ve tarayıcı kapanınca sunucu da kapanır. Ana uygulamanın
event loop'u bu trafiği hiç taşımaz.
"""
import asyncio
import concurrent.futures
import contextlib
import logging
import os
import signal
import socket
import struct
import threading
import urllib.parse
from typing import Awaitable, Callable, Optional

from net_validation import kendi_ip_portu_yasak, resolve_public_ips

logger = logging.getLogger(__name__)

# ── DNS: vekillere AYRILMIŞ havuz ────────────────────────────────────────────
# `getaddrinfo` iptal edilemez: `wait_for` dolsa da thread, işletim sisteminin
# resolver zaman aşımı boyunca meşgul kalır. Saldırganın nameserver'ı yanıt
# vermezse tek bir sayfa onlarca alt kaynakla havuzu doldurup EŞZAMANLI diğer
# ölçümlerin bütün çözümlemelerini düşürebiliyordu (bağımsız inceleme,
# 22 Ara 2026, yeniden üretildi).
#
# İki önlem: (1) vekil başına kelepçe — thread GERÇEKTEN bitene kadar tutulur,
# zaman aşımında bırakılmaz; (2) toplam havuz, aynı anda en fazla 3 tarayıcı
# (ekran görüntüsü 2 + Site Hızı 1) × kelepçe kadar thread'i kuyruksuz taşır.
_VEKIL_BASI_DNS = 4
_DNS_HAVUZU = concurrent.futures.ThreadPoolExecutor(
    max_workers=16, thread_name_prefix="vekil-dns")
_DNS_SURESI = 5.0

_BASLIK_SINIRI = 64 * 1024        # istek/yanıt başlığı en fazla
_BASLIK_SURESI = 10.0             # istemci başlığını bu sürede göndermeli
_BAGLANTI_SURESI = 10.0           # hedefe TCP bağlantısı
_BOSTA_SURESI = 60.0              # iki yönde de veri yoksa tünel kapanır
_AZAMI_OMUR = 300.0               # tek bir bağlantının toplam ömrü
_ESZAMANLI_SINIR = 64             # tarayıcı başına açık bağlantı
_OKUMA = 64 * 1024

# Hop-by-hop başlıklar — vekil bunları iletmez, kendisi yazar
_ATILACAK_ISTEK = {"proxy-connection", "proxy-authorization", "connection",
                   "keep-alive"}
_ATILACAK_YANIT = {"connection", "keep-alive", "proxy-connection"}

Cozumleyici = Callable[[str, int], Awaitable[list[str]]]


class Reddedildi(Exception):
    """Hedef genel olmayan bir adrese çıkıyor ya da istek bozuk."""


def _host_port_ayir(hedef: str) -> tuple[str, int]:
    """CONNECT hedefi: `host:port` veya `[v6]:port`."""
    if hedef.startswith("["):
        kapanis = hedef.find("]")
        if kapanis < 0 or hedef[kapanis + 1:kapanis + 2] != ":":
            raise Reddedildi("bozuk CONNECT hedefi")
        host, port = hedef[1:kapanis], hedef[kapanis + 2:]
    else:
        host, _, port = hedef.rpartition(":")
    if not host or not port.isdigit() or not (1 <= int(port) <= 65535):
        raise Reddedildi("bozuk CONNECT hedefi")
    return host.lower(), int(port)


def _baslik_ayir(blok: bytes) -> tuple[str, list[tuple[str, str]]]:
    # Çıplak LF / CR: bazı ayrıştırıcılar satır sonu sayar, biz saymayız — iki
    # taraf başlık sınırında anlaşamasın diye (smuggling) reddedilir.
    if b"\n" in blok.replace(b"\r\n", b"") or b"\r" in blok.replace(b"\r\n", b""):
        raise Reddedildi("bozuk satır sonu")
    satirlar = blok.decode("latin-1").split("\r\n")
    ilk = satirlar[0]
    basliklar = []
    for s in satirlar[1:]:
        if not s:
            continue
        ad, ayrac, deger = s.partition(":")
        if not ayrac or not ad or ad != ad.strip():
            raise Reddedildi("bozuk başlık")
        basliklar.append((ad, deger.strip()))
    return ilk, basliklar


def _govde_boyu(basliklar: list[tuple[str, str]]) -> int:
    """İstek gövdesinin boyu. Parçalı gövde ve çelişkili uzunluk reddedilir.

    Chromium HTTP/1.1 üzerinden parçalı (chunked) istek gövdesi göndermez;
    kabul etmemek, gövdenin nerede bittiğini vekilin kesin bilmesini sağlar.
    """
    if any(a.lower() == "transfer-encoding" for a, _ in basliklar):
        raise Reddedildi("parçalı istek gövdesi desteklenmiyor")
    degerler = {d for a, d in basliklar if a.lower() == "content-length"}
    if not degerler:
        return 0
    if len(degerler) != 1 or not next(iter(degerler)).isdigit():
        raise Reddedildi("geçersiz Content-Length")
    return int(next(iter(degerler)))


# ── Bağlantı sahibi: vekile yalnızca bu sürecin kullanıcısı bağlanabilir ─────
# Vekil 127.0.0.1'de dinler; loopback makinedeki HERKESE açıktır. Bu sunucuda
# www-data (WordPress/PHP siteleri), mysql, redis gibi başka kullanıcılar da
# koşuyor. Ele geçirilmiş bir eklenti, bir ölçüm sürerken porta bağlanıp
# hostcheck kimliğiyle dışarı istek atabiliyor ya da 64 bağlantı açıp vekili
# 503'e kilitleyerek ölçümü bozabiliyordu (22 Ara 2026 incelemesi, 6. madde).
#
# Chromium vekil kimlik bilgisini `--proxy-server` bayrağında kabul etmez;
# Playwright'ın vekil kimlik doğrulaması CDP üzerinden sayfa hedeflerine
# bağlıdır. Onun yerine çekirdeğe sorulur: bağlanan soketin SAHİBİ kim?
# Aynı UID'deki bir süreç zaten bu kullanıcının yapabildiği her şeyi
# yapabildiği için doğru güven sınırı budur.
#
# Neden netlink (sock_diag), /proc/net/tcp değil: /proc okuması çekirdekte
# bütün bağlantı hash tablosunu gezer — bu makinede 7 ms; Site Hızı'nın
# ölçtüğü her yeni bağlantıya binerdi. sock_diag TAM 4'lü ile tek soketi
# bulur (`ss` aynı yolu kullanır): ~0,05 ms. Unit'te AF_NETLINK bu yüzden açık.
_NETLINK_SOCK_DIAG = 4
_SOCK_DIAG_BY_FAMILY = 20
_NLMSG_ERROR = 2
_NLM_F_REQUEST = 1
_INET_DIAG_NOCOOKIE = 0xFFFFFFFF
_NLMSG_BASLIK = struct.Struct("=IHHII")
_DIAG_ISTEK = struct.Struct("=BBBBI")
_DIAG_YANIT_BOYU = 72              # inet_diag_msg


def _sockid(kaynak: tuple, hedef: tuple) -> bytes:
    """inet_diag_sockid (IPv4): portlar ağ sırasında, adresler 16 bayt."""
    return (struct.pack("!HH", kaynak[1], hedef[1])
            + socket.inet_aton(kaynak[0]) + bytes(12)
            + socket.inet_aton(hedef[0]) + bytes(12)
            + struct.pack("=III", 0, _INET_DIAG_NOCOOKIE, _INET_DIAG_NOCOOKIE))


def baglanti_sahibi(istemci: tuple, vekil: tuple) -> Optional[int]:
    """Vekile bağlanan TCP soketinin sahibinin UID'si; belirlenemezse None.

    `istemci` = vekil tarafındaki soketin peername'i, `vekil` = sockname.
    Sorgu İSTEMCİNİN soketini arar (kaynak=istemci, hedef=vekil). Ters yön
    vekilin kendi kabul ettiği soketi bulur — o her zaman bizimdir ve kontrol
    her şeyi geçirirdi; test bunu kapanmış istemciyle ayırt eder.

    Sahibini kapatmış (yetim) soketin çekirdekteki uid'i 0, inode'u 0'dır:
    inode 0 ise sahip yok sayılır — yoksa servis root koşsaydı "bağlan, yaz,
    hemen kapat" geçerdi. Bulunamayan, IPv4-eşlenmiş IPv6 soketten gelen ya da
    netlink'i açılamayan her durum None: çağıran REDDEDER.
    """
    try:
        istek = _DIAG_ISTEK.pack(socket.AF_INET, socket.IPPROTO_TCP, 0, 0,
                                 0xFFFFFFFF) + _sockid(istemci, vekil)
        nl = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, _NETLINK_SOCK_DIAG)
    except (OSError, AttributeError, ValueError):
        return None
    try:
        nl.settimeout(1.0)
        nl.send(_NLMSG_BASLIK.pack(_NLMSG_BASLIK.size + len(istek),
                                   _SOCK_DIAG_BY_FAMILY, _NLM_F_REQUEST, 1, 0) + istek)
        yanit = nl.recv(8192)
    except OSError:
        return None
    finally:
        nl.close()
    if len(yanit) < _NLMSG_BASLIK.size + _DIAG_YANIT_BOYU:
        return None
    _, tur, _, _, _ = _NLMSG_BASLIK.unpack_from(yanit)
    if tur != _SOCK_DIAG_BY_FAMILY:
        return None
    govde = yanit[_NLMSG_BASLIK.size:]
    # Çekirdeğin döndürdüğü soket sorduğumuz soket mi (portlar + adresler;
    # arayüz indeksi SO_BINDTODEVICE ile dolu gelebilir, karşılaştırılmaz)
    if govde[4:4 + 36] != _sockid(istemci, vekil)[:36]:
        return None
    uid, inode = struct.unpack_from("=II", govde, 64)
    return uid if inode else None


async def _iptal(gorevler) -> None:
    for g in gorevler:
        g.cancel()
    await asyncio.gather(*gorevler, return_exceptions=True)


def _baslik_yaz(ilk: str, basliklar: list[tuple[str, str]]) -> bytes:
    govde = "".join(f"{ad}: {deger}\r\n" for ad, deger in basliklar)
    return f"{ilk}\r\n{govde}\r\n".encode("latin-1")


class Vekil:
    """Tek bir tarayıcı açılışına ait vekil sunucu."""

    def __init__(self, sabit: Optional[dict[str, str]] = None,
                 cozumleyici: Optional[Cozumleyici] = None):
        self.sabit = {k.lower().rstrip("."): v for k, v in (sabit or {}).items()}
        # Testler için kanca; üretimde None → `_coz_varsayilan`
        self._coz_kanca = cozumleyici
        self._sunucu: Optional[asyncio.AbstractServer] = None
        self._gorevler: set[asyncio.Task] = set()
        self._kelepce: Optional[asyncio.Semaphore] = None
        self._dns_kelepce: Optional[asyncio.Semaphore] = None
        self.port = 0
        # Vekile yalnızca bu kullanıcı bağlanabilir (bkz. baglanti_sahibi)
        self._uid = os.geteuid()
        self._yabanci_loglandi = False
        # Teşhis için: reddedilen hedefler (sınırlı)
        self.engellenen: list[str] = []

    async def _coz(self, host: str, port: int) -> list[str]:
        if self._coz_kanca is not None:
            return await self._coz_kanca(host, port)
        await self._dns_kelepce.acquire()
        loop = asyncio.get_running_loop()
        fut = loop.run_in_executor(_DNS_HAVUZU, resolve_public_ips, host, port)

        def bitti(f):
            # Kelepçe thread bitince bırakılır — zaman aşımında DEĞİL.
            self._dns_kelepce.release()
            if not f.cancelled():
                f.exception()            # "never retrieved" uyarısı olmasın

        fut.add_done_callback(bitti)
        return await asyncio.wait_for(asyncio.shield(fut), _DNS_SURESI)

    # ── yaşam döngüsü ────────────────────────────────────────────────────────
    async def baslat(self) -> None:
        self._kelepce = asyncio.Semaphore(_ESZAMANLI_SINIR)
        self._dns_kelepce = asyncio.Semaphore(_VEKIL_BASI_DNS)
        self._sunucu = await asyncio.start_server(
            self._karsila, "127.0.0.1", 0, limit=_BASLIK_SINIRI)
        self.port = self._sunucu.sockets[0].getsockname()[1]

    async def kapat(self) -> None:
        if self._sunucu is not None:
            self._sunucu.close()
        for g in list(self._gorevler):
            g.cancel()
        if self._gorevler:
            await asyncio.gather(*self._gorevler, return_exceptions=True)

    # ── bağlantı ─────────────────────────────────────────────────────────────
    async def _karsila(self, okuyucu, yazici) -> None:
        gorev = asyncio.current_task()
        self._gorevler.add(gorev)
        try:
            # İLK iş: tek bayt okunmadan, kotadan yer ayrılmadan. Yabancıya
            # yanıt yazılmaz — portun ne olduğunu bile öğrenmesin.
            if not self._sahibi_biz_miyiz(yazici):
                return
            if self._kelepce.locked():
                await self._hata(yazici, 503, "Çok fazla eşzamanlı bağlantı")
                return
            async with self._kelepce:
                await asyncio.wait_for(self._isle(okuyucu, yazici), _AZAMI_OMUR)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError,
                asyncio.LimitOverrunError, ConnectionError, OSError):
            pass
        except asyncio.CancelledError:
            pass
        finally:
            self._gorevler.discard(gorev)
            with contextlib.suppress(Exception):
                yazici.close()

    def _sahibi_biz_miyiz(self, yazici) -> bool:
        istemci = yazici.get_extra_info("peername")
        yerel = yazici.get_extra_info("sockname")
        sahip = None
        if istemci and yerel:
            sahip = baglanti_sahibi(istemci[:2], yerel[:2])
        if sahip == self._uid:
            return True
        if not self._yabanci_loglandi:
            self._yabanci_loglandi = True
            # None hep dönüyorsa büyük olasılıkla unit'te AF_NETLINK yok:
            # o zaman ekran görüntüsü / Site Hızı da hiç çalışmaz.
            logger.warning("Tarayıcı vekili: sahibi doğrulanamayan bağlantı "
                           "reddedildi (uid=%s, beklenen %s)", sahip, self._uid)
        return False

    async def _hata(self, yazici, kod: int, mesaj: str) -> None:
        govde = f"HostCheck vekili: {mesaj}\n".encode()
        yazici.write(
            f"HTTP/1.1 {kod} {'Forbidden' if kod == 403 else 'Error'}\r\n"
            f"Content-Type: text/plain; charset=utf-8\r\n"
            f"Content-Length: {len(govde)}\r\nConnection: close\r\n\r\n".encode()
            + govde)
        with contextlib.suppress(Exception):
            await yazici.drain()

    async def _hedef_ac(self, host: str, port: int):
        """Hostu doğrular ve doğrulanmış IP'ye bağlanır. Asla hostname'e bağlanmaz."""
        host = host.lower().rstrip(".")
        if host in self.sabit:
            adresler = [self.sabit[host]]
            # Sabit IP uçta 443 için doğrulandı. A kaydı bu sunucuyu gösteren
            # bir alan adı, sayfadan `http://kendi-adi:3048/` isteyerek
            # sunucunun dışarıya kapalı portuna ulaşmasın.
            if kendi_ip_portu_yasak(adresler[0], port):
                if len(self.engellenen) < 50:
                    self.engellenen.append(f"{host}:{port}")
                raise Reddedildi(f"{host}:{port} panel sunucusunun kendisi — bu port kapalı")
        else:
            try:
                adresler = await self._coz(host, port)
            except Exception:
                # resolve_public_ips: özel adres / çözülemedi → HTTPException,
                # 5 sn zaman aşımı → TimeoutError. Hepsi aynı sonuca varır: geçirilmez.
                if len(self.engellenen) < 50:
                    self.engellenen.append(f"{host}:{port}")
                raise Reddedildi(f"{host} genel bir adrese çözümlenmiyor")
        son_hata: Optional[Exception] = None
        for ip in adresler[:4]:
            try:
                return await asyncio.wait_for(
                    asyncio.open_connection(ip, port, limit=_BASLIK_SINIRI),
                    _BAGLANTI_SURESI)
            except (OSError, asyncio.TimeoutError) as e:
                son_hata = e
        raise ConnectionError(f"{host}:{port} bağlanılamadı: {son_hata}")

    async def _baglan_veya_hata(self, yazici, host: str, port: int):
        """Doğrulayıp bağlanır; olmazsa istemciye 403/502 yazar ve None döner."""
        try:
            return await self._hedef_ac(host, port)
        except Reddedildi as e:
            await self._hata(yazici, 403, str(e))
        except ConnectionError:
            await self._hata(yazici, 502, "hedefe bağlanılamadı")
        return None

    async def _isle(self, okuyucu, yazici) -> None:
        blok = await asyncio.wait_for(okuyucu.readuntil(b"\r\n\r\n"), _BASLIK_SURESI)
        try:
            ilk, basliklar = _baslik_ayir(blok[:-4])
            parcalar = ilk.split(" ")
            if len(parcalar) != 3 or not parcalar[0].isalpha():
                raise Reddedildi("bozuk istek satırı")
            yontem, hedef, surum = parcalar

            if yontem.upper() == "CONNECT":
                host, port = _host_port_ayir(hedef)
            else:
                u = urllib.parse.urlsplit(hedef)
                if u.scheme != "http" or not u.hostname:
                    raise Reddedildi("yalnızca http:// mutlak adres kabul edilir")
                host, port = u.hostname, u.port or 80
                yol = urllib.parse.urlunsplit(("", "", u.path or "/", u.query, ""))
                govde_boyu = _govde_boyu(basliklar)
        except (Reddedildi, ValueError) as e:
            await self._hata(yazici, 403 if isinstance(e, Reddedildi) else 400, str(e))
            return

        baglanti = await self._baglan_veya_hata(yazici, host, port)
        if baglanti is None:
            return
        u_okuyucu, u_yazici = baglanti
        # Bağlantı açıldığı andan itibaren HER çıkış yolu upstream'i kapatır.
        # Eskiden 200/istek yazımı bu bloğun dışındaydı: istemci RST ile
        # kapanınca drain() fırlatıyor ve upstream soketi GC'ye kadar sızıyordu.
        try:
            if yontem.upper() == "CONNECT":
                yazici.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await yazici.drain()
                await self._tunel(okuyucu, yazici, u_okuyucu, u_yazici)
            else:
                yeni = [(a, d) for a, d in basliklar if a.lower() not in _ATILACAK_ISTEK]
                yeni.append(("Connection", "close"))
                u_yazici.write(_baslik_yaz(f"{yontem} {yol} {surum}", yeni))
                await u_yazici.drain()
                await self._http_aktar(okuyucu, yazici, u_okuyucu, u_yazici, govde_boyu)
        finally:
            with contextlib.suppress(Exception):
                u_yazici.close()

    async def _tunel(self, okuyucu, yazici, u_okuyucu, u_yazici) -> None:
        """CONNECT tüneli: iki yönde ham bayt; hangisi önce biterse kapanır."""
        son = [asyncio.get_running_loop().time()]
        gorevler = [
            asyncio.ensure_future(self._aktar(okuyucu, u_yazici, son)),
            asyncio.ensure_future(self._aktar(u_okuyucu, yazici, son)),
        ]
        try:
            await asyncio.wait(gorevler, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await _iptal(gorevler)

    async def _http_aktar(self, okuyucu, yazici, u_okuyucu, u_yazici,
                          govde_boyu: int) -> None:
        """Düz HTTP: TEK istek, TEK yanıt.

        "Bağlantı başına tek istek" kilidi vekil tarafından UYGULANIR, Chromium'un
        havuz davranışına bırakılmaz:
          * İstemciden upstream'e yalnızca `Content-Length` kadar gövde gider;
            sonrasında gelen her bayt (ikinci bir istek) iletilmez.
          * `Connection: close` NİHAİ yanıta yazılır — 1xx ara yanıtlar
            atlanır. (Eskiden yalnızca ilk başlık bloğu yeniden yazılıyordu;
            sunucu önce `100 Continue` gönderince asıl yanıt keep-alive
            gidiyor ve Chromium soketi yeniden kullanıyordu.)
        """
        son = [asyncio.get_running_loop().time()]
        istek = asyncio.ensure_future(self._govde_ilet(okuyucu, u_yazici, govde_boyu, son))
        try:
            for _ in range(5):                       # en fazla 4 ara yanıt
                blok = await self._bekle(u_okuyucu.readuntil(b"\r\n\r\n"), son)
                if blok is None:
                    return
                ilk, basliklar = _baslik_ayir(blok[:-4])
                kod = ilk.split(" ", 2)[1] if ilk.count(" ") >= 1 else ""
                ara = len(kod) == 3 and kod.startswith("1") and kod != "101"
                yeni = [(a, d) for a, d in basliklar if a.lower() not in _ATILACAK_YANIT]
                if not ara:
                    yeni.append(("Connection", "close"))
                yazici.write(_baslik_yaz(ilk, yeni))
                await yazici.drain()
                if not ara:
                    break
            else:
                return
            await self._aktar(u_okuyucu, yazici, son)
        except (ConnectionError, OSError, asyncio.IncompleteReadError,
                asyncio.LimitOverrunError, Reddedildi):
            return
        finally:
            await _iptal([istek])

    async def _govde_ilet(self, okuyucu, u_yazici, kalan: int, son: list) -> None:
        loop = asyncio.get_running_loop()
        try:
            while kalan > 0:
                veri = await self._bekle(okuyucu.read(min(kalan, _OKUMA)), son)
                if not veri:
                    return
                kalan -= len(veri)
                son[0] = loop.time()
                u_yazici.write(veri)
                await u_yazici.drain()
        except (ConnectionError, OSError):
            return

    async def _aktar(self, kaynak, hedef, son: list) -> None:
        loop = asyncio.get_running_loop()
        try:
            while True:
                veri = await self._bekle(kaynak.read(_OKUMA), son)
                if not veri:
                    return
                son[0] = loop.time()
                hedef.write(veri)
                await hedef.drain()
        except (ConnectionError, OSError):
            return

    @staticmethod
    async def _bekle(coro, son: list):
        """Okumayı bekler; İKİ yönde birden boşta kalma süresi dolunca None.

        Tek yönlü zaman aşımı uzun bir indirmeyi keserdi (istemci yönü indirme
        boyunca hiç veri göndermez). Ortak `son` damgası iki yönün de
        etkinliğini sayar.
        """
        gorev = asyncio.ensure_future(coro)
        loop = asyncio.get_running_loop()
        try:
            while True:
                done, _ = await asyncio.wait({gorev}, timeout=5.0)
                if done:
                    return gorev.result()
                if loop.time() - son[0] > _BOSTA_SURESI:
                    return None
        finally:
            if not gorev.done():
                gorev.cancel()
                with contextlib.suppress(BaseException):
                    await gorev


# ── Paylaşılan arka plan döngüsü ─────────────────────────────────────────────
_dongu: Optional[asyncio.AbstractEventLoop] = None
_dongu_kilidi = threading.Lock()


def _dongu_al() -> asyncio.AbstractEventLoop:
    global _dongu
    with _dongu_kilidi:
        if _dongu is None or _dongu.is_closed():
            loop = asyncio.new_event_loop()
            threading.Thread(target=loop.run_forever, name="tarayici-vekili",
                             daemon=True).start()
            _dongu = loop
        return _dongu


@contextlib.contextmanager
def tarayici_vekili(sabit: Optional[dict[str, str]] = None,
                    cozumleyici: Optional[Cozumleyici] = None):
    """Senkron bağlam yöneticisi — Playwright thread'inden çağrılır.

        with tarayici_vekili({host: dogrulanmis_ip}) as vekil:
            browser = p.chromium.launch(args=... + tarayici_argumanlari(vekil.port))
            ...
            browser.close()      # vekil KAPANMADAN önce
    """
    loop = _dongu_al()
    vekil = Vekil(sabit, cozumleyici)
    asyncio.run_coroutine_threadsafe(vekil.baslat(), loop).result(10)
    try:
        yield vekil
    finally:
        asyncio.run_coroutine_threadsafe(vekil.kapat(), loop).result(10)


def tarayici_argumanlari(port: int) -> list[str]:
    """Chromium'u vekile kilitleyen argümanlar.

    `<-loopback>`: Chromium varsayılan olarak localhost/127.0.0.1'i vekilden
    MUAF tutar; bu kural o muafiyeti kaldırır, loopback da vekile gider (ve
    reddedilir).

    `MAP * ~NOTFOUND`: Chromium'un kendi çözümleyicisi hiçbir ismi çözemez.
    Vekil kullanılırken zaten çözmez; bu satır, bir gün bir trafik türü
    vekili atlarsa sessizce iç ağa İSİMLE gitmesin, DNS hatasıyla düşsün diye.
    Sınırı: IP literalleri çözücüden geçmez, bu kural onları KORUMAZ — literal
    trafiğin tek kapısı vekildir. `EXCLUDE 127.0.0.1` ŞART: o olmadan Chromium
    vekilin kendi adresine bağlanamıyor (ERR_PROXY_CONNECTION_FAILED, denendi).

    WebRTC: ICE/STUN UDP'si HTTP vekilinden geçmez; vekilsiz UDP kapatılır.
    """
    return [
        f"--proxy-server=http://127.0.0.1:{port}",
        "--proxy-bypass-list=<-loopback>",
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--disable-quic",
    ]


def tarayiciyi_oldur(port: int) -> int:
    """Bu vekile bağlı Chromium'u (ve süreç grubunu) SIGKILL ile öldürür.

    Neden gerekli: senkron Playwright çağrıları iptal edilemez ve
    `page.evaluate`'in zaman aşımı yoktur. `for(;;){}` çalıştıran bir sayfa
    ölçüm thread'ini KALICI olarak kilitliyordu; `asyncio.wait_for` yalnızca
    bekleyeni bırakır, thread'i değil — tek worker'lı Site Hızı havuzu
    sunucu yeniden başlayana kadar ölüyordu (bağımsız incelemede yerelde
    kanıtlandı). Tarayıcı ölünce bekleyen çağrı "Target closed" ile döner ve
    thread kendi `finally`'sinden çıkar.

    Hangi süreç: her açılışın vekil portu benzersizdir ve Chromium'un ana
    sürecinin komut satırında `--proxy-server=http://127.0.0.1:<port>` olarak
    durur (Chromium süreç başlığını yeniden yazar, argümanlar boşlukla
    birleşmiş tek dizgidir). Playwright tarayıcıyı ayrı süreç grubunda
    başlatır; zygote/gpu/ağ süreçleri o gruptadır. Dönen değer öldürülen
    grup sayısıdır.
    """
    isaret = f"--proxy-server=http://127.0.0.1:{port}".encode()
    oldurulen = 0
    for ad in os.listdir("/proc"):
        if not ad.isdigit():
            continue
        try:
            with open(f"/proc/{ad}/cmdline", "rb") as f:
                ham = f.read()
        except OSError:
            continue
        i = ham.find(isaret)
        if i < 0:
            continue
        sonraki = ham[i + len(isaret):i + len(isaret) + 1]
        if sonraki not in (b"", b" ", b"\0"):      # :3368 ≠ :33689
            continue
        pid = int(ad)
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
            oldurulen += 1
        except OSError:
            pass
    return oldurulen
