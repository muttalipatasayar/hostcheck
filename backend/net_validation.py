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


class CozumlenemediHatasi(HTTPException):
    """Hedef HİÇ çözülemedi (NXDOMAIN, kayıt yok, zaman aşımı).

    "Özel adrese çözülüyor"dan AYRI bir tür: o bir güvenlik reddidir ve her
    zaman 400 kalmalıdır; bu ise bir TEŞHİS sonucudur. Süresi dolmuş ya da
    askıya alınmış bir alan adında Hızlı Kontrol 400 dönüp duruyordu —
    teknisyenin tam da görmek istediği WHOIS/NS bilgisi hiç gösterilmiyordu.
    HTTPException'dan türediği için onu yakalamayan uçlarda davranış aynıdır.
    """


def is_public_ip(ip) -> bool:
    """Adres panelin dışarı çıkabileceği bir genel adres mi?

    IPv4-mapped IPv6 (::ffff:127.0.0.1) sarmalı açılarak kontrol edilir —
    aksi hâlde loopback bu gösterimle gizlenebilir.
    """
    if isinstance(ip, str):
        ip = ipaddress.ip_address(ip)
    mapped = getattr(ip, 'ipv4_mapped', None)
    if mapped is not None:
        ip = mapped
    return not (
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
