"""Ağ girdisi doğrulama — IP adresi veya hostname kabul eden uçların ortak kapısı.

`ip_lookup._validate_and_clean`'in eksiklerini kapatır: uzunluk sınırı (≤253),
null-byte reddi, IPv6'da `is_reserved`/`is_multicast` kontrolü.
"""
import ipaddress
import re
import urllib.parse

from fastapi import HTTPException

_DOMAIN_RE = re.compile(r'^([a-z0-9]([a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$')
_MAX_HOST_LEN = 253


def validate_host(raw: str, *, allow_ip: bool = True, allow_private: bool = False) -> str:
    """Girdiyi doğrular ve temizlenmiş halini döndürür; geçersizse HTTPException(400).

    allow_ip=False      → yalnızca alan adı kabul edilir
    allow_private=False → özel/loopback/link-local/rezerve/multicast IP'ler reddedilir
    """
    if raw is None or '\x00' in raw:
        raise HTTPException(400, "Geçersiz girdi")

    q = raw.strip().lower()
    q = re.sub(r'^https?://', '', q)
    q = q.split('/')[0].split('?')[0].split('#')[0]
    # köşeli parantezli IPv6 gösterimi: [::1]
    q = q.strip('[]')

    if not q:
        raise HTTPException(400, "IP adresi veya alan adı zorunludur")

    if len(q) > _MAX_HOST_LEN:
        raise HTTPException(400, f"Girdi en fazla {_MAX_HOST_LEN} karakter olabilir")

    # IP adresi mi? (IPv4 + IPv6)
    try:
        ip = ipaddress.ip_address(q)
    except ValueError:
        ip = None

    if ip is not None:
        if not allow_ip:
            raise HTTPException(400, "IP adresi yerine alan adı girin")
        if not allow_private and (
            ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_reserved or ip.is_multicast or ip.is_unspecified
        ):
            raise HTTPException(400, "Özel / yerel / rezerve IP adresleri sorgulanamaz")
        return str(ip)

    if _DOMAIN_RE.match(q):
        return q

    raise HTTPException(400, "Geçersiz IP adresi veya alan adı formatı")


# ── Çözümleme sonrası IP doğrulaması (SSRF kapısı) ────────────────────────────
#
# `validate_host` / `validate_domain` yalnızca STRING doğrular: IP
# literallerini reddeder ama alan adının hangi IP'ye çözüldüğüne bakmaz.
# "127.0.0.1.nip.io" ve "localtest.me" gibi isimler bu kontrolden geçip
# 127.0.0.1'e çözülür — panel iç ağa yönlendirilebilir.
#
# Bu yüzden DIŞARI BAĞLANAN her uç, hedefi burada çözüp dönen IP'ye
# BAĞLANMALIDIR. IP'ye pinlemek, doğrulama ile bağlantı arasındaki DNS
# rebinding penceresini de kapatır (aksi hâlde işletim sistemi ikinci kez
# çözer ve arada kayıt değişebilir).

import asyncio
import socket

_RESOLVE_TIMEOUT = 5.0

# Panel sunucusunun KENDİ genel IP'sine yalnızca bu portlarda gidilebilir.
#
# Neden: bu makinedeki siteler de kontrol edilebilmeli (aynı sunucuda başka
# vhost'lar var), ama kendi genel IP'ye giden trafik `lo` üzerinden akar ve
# ufw'nin dışarıya KAPADIĞI portlara (bu makinede 0.0.0.0'a bağlı 3048,
# 3060, 32817 …) ulaşır. Saldırganın sayfası Site Hızı vekili üzerinden
# `http://<sunucu-ip>:3048/`'i okuyabiliyordu. Standart web/posta/FTP
# portları zaten dışarıya açık servislerdir. 0 = "port bilinmiyor".
_KENDI_IP_IZINLI_PORTLAR = frozenset({0, 80, 443, 8443, 21, 990, 25, 465, 587,
                                      993, 995, 110, 143, 636, 5061})


class CozumlenemediHatasi(HTTPException):
    """Hedef HİÇ çözülemedi (NXDOMAIN, kayıt yok, zaman aşımı).

    "Özel adrese çözülüyor"dan AYRI bir tür: o bir güvenlik reddidir ve her
    zaman 400 kalmalıdır; bu ise bir TEŞHİS sonucudur. Süresi dolmuş ya da
    askıya alınmış bir alan adında Hızlı Kontrol 400 dönüp duruyordu —
    teknisyenin tam da görmek istediği WHOIS/NS bilgisi hiç gösterilmiyordu.
    HTTPException'dan türediği için onu yakalamayan uçlarda davranış aynıdır.
    """


# Küresel yönlendirilebilir görünen ama altyapıya ait adresler.
#   168.63.129.16 — Azure WireServer (VM ajanı, DNS, sağlık sondası)
_ALTYAPI_ADRESLERI = {ipaddress.ip_address("168.63.129.16")}


def kendi_ip_portu_yasak(ip, port: int) -> bool:
    """Hedef panelin KENDİ genel IP'si ve port standart servis portu değil mi?

    Önceden doğrulanmış bir IP'yi başka bir porta yeniden kullanan her yol
    (tarayıcı vekilinin `sabit` girdisi gibi) bunu ayrıca sormalı: uçtaki
    doğrulama 443 içindi.
    """
    if isinstance(ip, str):
        ip = ipaddress.ip_address(ip)
    return port not in _KENDI_IP_IZINLI_PORTLAR and yerel_adres_mi(ip)


def is_public_ip(ip) -> bool:
    """Adres panelin dışarı çıkabileceği bir genel adres mi?

    IPv4-mapped IPv6 (::ffff:127.0.0.1) sarmalı açılarak kontrol edilir —
    aksi hâlde loopback bu gösterimle gizlenebilir.

    `is_global` şartı (22 Ara 2026): yalnızca is_private/loopback/… bakmak
    100.64.0.0/10'u (CGNAT — Alibaba metadata 100.100.100.200 burada) ve
    eski IPv6 site-local fec0::/10'u genel sayıyordu.
    """
    if isinstance(ip, str):
        ip = ipaddress.ip_address(ip)
    mapped = getattr(ip, 'ipv4_mapped', None)
    if mapped is not None:
        ip = mapped
    if ip in _ALTYAPI_ADRESLERI:
        return False
    if getattr(ip, "is_site_local", False):
        return False
    return ip.is_global and not (
        ip.is_private or ip.is_loopback or ip.is_link_local
        or ip.is_reserved or ip.is_multicast or ip.is_unspecified
    )


def resolve_public_ips(host: str, port: int = 0) -> list[str]:
    """Hostu çözer ve TÜM adreslerinin genel olduğunu doğrular.

    Tek bir adres bile özel/yerel ise tamamı reddedilir: bir isim hem genel
    hem yerel adres yayınlayarak (DNS round-robin) kontrolü atlatamasın.

    Dönen liste bağlantı için kullanılmalıdır — hostu yeniden çözmeyin.
    Bloklayıcıdır; `resolve_public_ips_async` üzerinden çağırın.
    """
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        if not is_public_ip(literal):
            raise HTTPException(400, "Özel / yerel / rezerve adresler sorgulanamaz")
        if kendi_ip_portu_yasak(literal, port):
            raise HTTPException(
                400, "Hedef panel sunucusunun kendi adresi — bu port sorgulanamaz")
        return [str(literal)]

    try:
        infos = socket.getaddrinfo(host, port or None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise CozumlenemediHatasi(400, f"Alan adı çözümlenemedi: {host}")
    except OSError:
        raise CozumlenemediHatasi(400, f"Alan adı çözümlenemedi: {host}")

    ips: list[str] = []
    for info in infos:
        addr = info[4][0]
        if addr not in ips:
            ips.append(addr)

    if not ips:
        raise CozumlenemediHatasi(400, f"Alan adı çözümlenemedi: {host}")

    for addr in ips:
        if not is_public_ip(addr):
            raise HTTPException(
                400,
                "Hedef özel / yerel bir adrese çözümleniyor — bu adresler sorgulanamaz",
            )
        if kendi_ip_portu_yasak(addr, port):
            raise HTTPException(
                400,
                "Hedef panel sunucusunun kendi adresine çözümleniyor — bu port sorgulanamaz",
            )
    return ips


async def resolve_public_ips_async(host: str, port: int = 0) -> list[str]:
    """`resolve_public_ips`'in event loop'u bloklamayan sarmalı."""
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(None, resolve_public_ips, host, port),
            timeout=_RESOLVE_TIMEOUT,
        )
    except asyncio.TimeoutError:
        raise CozumlenemediHatasi(504, f"Alan adı çözümlemesi zaman aşımına uğradı: {host}")


async def assert_public_target(host: str, port: int = 0) -> str:
    """Hedefi doğrular ve bağlanılacak İLK genel IP'yi döndürür."""
    return (await resolve_public_ips_async(host, port))[0]


# ── Tarayıcı tabanlı uçların SSRF kapısı ──────────────────────────────────────
#
# ASIL KAPI `egress_proxy.py`'dir: Chromium bütün trafiğini oradan geçirir,
# vekil her bağlantıda hedefi çözüp doğrular ve doğrulanmış IP'ye bağlanır.
# Yönlendirme, WebSocket, Service Worker, popup ve rebinding'i yalnızca o
# kapatır — `page.route` kancası bunların hiçbirini görmüyordu (22 Ara 2026,
# yerelde kanıtlandı).
#
# Aşağıdaki kanca ikinci, UCUZ bir katmandır: DNS çözmez (eskiden çözüyordu
# ve Playwright'ın tek dağıtım thread'ini her yeni hostta blokluyordu),
# yalnızca http(s) dışı şemaları ve iç adres literallerini erkenden keser.
#
# `screenshot.py` ve `routers/site_speed/engine.py` ikisi de
# `guvenli_tarayici_baglami()` üzerinden ikisini birden kurar. İki ayrı kopya
# tutulsaydı biri yamalanıp diğeri unutulduğunda sessiz bir SSRF açığı kalırdı.

_IZINLI_SEMALAR = {"http", "https"}


def make_playwright_route_guard():
    """http(s) dışı şemaları ve genel olmayan IP literallerini iptal eden kanca."""

    def guard(route, request):
        try:
            u = urllib.parse.urlsplit(request.url)
            if u.scheme not in _IZINLI_SEMALAR or not u.hostname:
                route.abort()
                return
            try:
                literal = ipaddress.ip_address(u.hostname)
            except ValueError:
                literal = None
            if literal is not None and not is_public_ip(literal):
                route.abort()
                return
            route.continue_()
        except Exception:
            # Şüphe hâlinde reddet
            route.abort()

    return guard


# Context seçenekleri — iki tarayıcı ucu da aynı değerleri kullanır.
#   service_workers="block": SW istekleri vekilden geçse de ölçüme kalıcı
#   durum (önbellek) sokar ve popup/arka plan isteği üretebilir; kapalı tutulur.
TARAYICI_BAGLAM_SECENEKLERI = {"service_workers": "block"}


def guvenli_tarayici_baglami(context) -> None:
    """Kancayı CONTEXT seviyesinde kurar — popup'lar da kapsansın.

    `page.route` yalnızca o sayfayı kapsar; `window.open` ile açılan sayfa
    ayrı bir Page'dir ve kancasız kalırdı.
    """
    context.route("**/*", make_playwright_route_guard())


# ── Yönetici araçlarının hedef kapısı (SSH / RDP / FTP) ──────────────────────
#
# Genel araçlardan FARKLI politika: özel ağlar (10/8, 192.168/16 …) SERBEST —
# bu uçlar Nginx Basic Auth arkasında ve teknisyenler iç ağdaki hosting
# sunucularına da bağlanıyor. Ama panelin KENDİSİNE bağlanmanın meşru bir
# kullanımı yok. Aralık 2026 incelemesinde SSH/RDP bu kapıdan geçmiyordu:
# bu makinede sshd `PermitRootLogin yes` + parola açık, fail2ban 127.0.0.1'i
# muaf tutuyor — Basic Auth'u ele geçiren biri /api/ssh/ws üzerinden
# 127.0.0.1:22'ye sınırsız root parola denemesi yapabiliyordu.
#
# Bu kod ilk olarak routers/ftp/session.py içinde yazıldı; üç araç aynı
# kapıyı paylaşsın diye buraya taşındı (iki kopya = biri yamalanınca öteki
# unutulur).

import re as _re
import struct as _struct
from concurrent.futures import Executor
from typing import Optional


def yasakli_adres(ip) -> bool:
    """Panelin KENDİSİNE ya da ağ altyapısına işaret eden adres SINIFLARI.

    Loopback, link-local (bulut metadata 169.254.169.254 dahil), 0/8,
    multicast, rezerve. Makineye özgü adresleri `yerel_ag_hedefi_mi` kapatır.
    """
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("0.0.0.0/8"):
        return True
    if ip in _ALTYAPI_ADRESLERI:
        return True
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved


# Konteyner / sanal makine köprüleri: bunların arkasındaki adresler panel
# sunucusunun KENDİ servisleridir (Docker 127.0.0.1'e yayınlasa bile köprü
# IP'sinden doğrudan erişilir — guacd 172.17.0.x:4822). tun/tap BİLEREK yok:
# VPN ile bağlanılan iç ağlardaki hosting sunucuları meşru hedeftir.
SANAL_ARAYUZ = _re.compile(
    r"^(docker\d*|br-[0-9a-f]{12}|veth|virbr\d*|lxcbr\d*|lxdbr\d*|cni|podman|flannel|cali|weave|kube-bridge)")


def cikis_arayuzu(ip, v4_tablo: Optional[str] = None,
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
                hedef = ipaddress.IPv4Address(_struct.pack("<L", int(p[1], 16)))
                maske = ipaddress.IPv4Address(_struct.pack("<L", int(p[7], 16)))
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


def yerel_adres_mi(ip) -> bool:
    """`ip` bu makinenin kendi adreslerinden biri mi (genel IP ve köprü ağ
    geçitleri dahil)? UDP connect paket GÖNDERMEZ, yalnızca rota seçtirir:
    hedef yerelse çekirdek kaynak adres olarak hedefin kendisini seçer."""
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    aile = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    try:
        with socket.socket(aile, socket.SOCK_DGRAM) as s:
            s.connect((str(ip), 9))
            return ipaddress.ip_address(s.getsockname()[0].split("%", 1)[0]) == ip
    except OSError:
        return False


def yerel_ag_hedefi_mi(ip) -> bool:
    """Panel sunucusunun kendisi ya da üzerindeki konteyner ağı mı?"""
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if yerel_adres_mi(ip):
        return True
    arayuz = cikis_arayuzu(ip)
    return bool(arayuz and SANAL_ARAYUZ.match(arayuz))


async def yonetici_hedefini_coz(host: str, port: int,
                                executor: Optional[Executor] = None,
                                zaman_asimi: float = _RESOLVE_TIMEOUT) -> str:
    """Hostu BİR KEZ çözer, yasaklı adresleri reddeder, bağlanılacak IP'yi döndürür.

    Bağlantı bu IP'ye yapılmalıdır (hostname'e değil): işletim sistemi ikinci
    kez çözseydi doğrulama ile bağlantı arasında DNS rebinding penceresi
    açılırdı. Tek bir adres bile yasaklıysa tamamı reddedilir (round-robin).
    """
    try:
        adresler = [ipaddress.ip_address(host.strip("[]"))]
    except ValueError:
        loop = asyncio.get_running_loop()
        try:
            bilgiler = await asyncio.wait_for(
                loop.run_in_executor(
                    executor, lambda: socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)),
                zaman_asimi,
            )
        except (asyncio.TimeoutError, TimeoutError):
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
        if yasakli_adres(ip):
            raise HTTPException(
                400, "Bu adres panel sunucusunun kendisine ya da ağ altyapısına işaret ediyor "
                     "(loopback / link-local / rezerve) — bağlanılamaz")
        if yerel_ag_hedefi_mi(ip):
            raise HTTPException(
                400, "Bu adres panel sunucusunun kendisine ya da üzerindeki konteyner ağına "
                     "işaret ediyor — bağlanılamaz")
    return str(adresler[0])
