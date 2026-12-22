import asyncio
import concurrent.futures
import ipaddress
import socket
import ssl
import time
import re
from datetime import datetime, timezone
from typing import Optional

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from error_analysis import analyze_error, get_error_by_key, sunucu_platformu
from net_validation import (
    CozumlenemediHatasi, assert_public_target, resolve_public_ips_async,
)
from rate_limiter import limiter
import ssl_chain_core

try:
    import dns.resolver
    DNS_AVAILABLE = True
except ImportError:
    DNS_AVAILABLE = False

import dns_core
from dns_core import kayit_alan_adi

# Hızlı public DNS resolver — sistem DNS'ini bypass et
# Sıra bilinçlidir. Bu kurulumun ağında 8.8.8.8'e giden UDP/53 sorguların
# ~%90'ında yanıtsız kalıyor (ölçüldü: 10 denemede 1 başarılı). Liste onunla
# başlarken HER sorgu önce onun zaman aşımını bekliyordu — medyan 1674 ms;
# 1.1.1.1 başa alınınca 2.4 ms. 8.8.8.8 listeden ÇIKARILMADI, yedeğe alındı:
# engel kalkarsa kendiliğinden tekrar sıraya girer.
#
# Not: bu yalnızca bir hızlandırmadır. Doğruluğu sağlayan şey resolver'ın
# gerçekten yedeğe geçebilmesidir — bkz. dns_core.sure_paylastir.
PUBLIC_DNS = ['1.1.1.1', '9.9.9.9', '8.8.8.8']
DNS_TIMEOUT = 3.0  # saniye

# ── Ayrılmış thread havuzu ve eşzamanlılık kelepçesi ─────────────────────────
#
# Hızlı Kontrol tek istekte WHOIS, NS, A (+gethostbyname), MX ve SSL el
# sıkışmasını `asyncio.gather` ile AYNI ANDA açıyor — yani istek başına ~6
# bloklayan thread. Varsayılan havuz bu makinede 10 thread ve onu SSRF kapısı
# (`net_validation.resolve_public_ips_async`), `mailer` ve diğer araçlar
# paylaşıyor: İKİ eşzamanlı Hızlı Kontrol havuzu doldurup alakasız uçları
# düşürüyordu. (SSRF kapısı zaman aşımında 504 verir — yani sonuç hizmet
# kesintisi, doğrulama atlatma DEĞİL.)
#
# Havuz istek başına maliyet × kelepçe kadar: kelepçeyi geçen her istek
# kendi 6 thread'ini kuyruğa girmeden bulur. Kuyruk bilerek YOK — thread
# beklerken kontrolün kendi `wait_for` bütçesi işlerdi ve araç sağlıklı bir
# sunucu için "zaman aşımı" derdi; bu panelde yavaş cevap kabul edilebilir,
# YANLIŞ cevap değildir.
_QC_ISTEK_BASINA_THREAD = 6
_QC_ESZAMANLI_ISTEK = 4

_QC_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=_QC_ISTEK_BASINA_THREAD * _QC_ESZAMANLI_ISTEK,
    thread_name_prefix="quick-check")

# Kelepçe uç seviyesindedir: sıra beklemek kontrollerin `wait_for`
# PENCERESİNİN DIŞINDA kalsın. slowapi IP başına sayar, süreç geneli tavanı
# yoktur — farklı IP'lerden gelen istekler havuzu yine doldururdu.
_QC_KELEPCE = asyncio.Semaphore(_QC_ESZAMANLI_ISTEK)


def make_resolver() -> 'dns.resolver.Resolver':
    return dns_core.make_resolver(PUBLIC_DNS, DNS_TIMEOUT)

router = APIRouter(prefix="/api/quick-check", tags=["quick-check"])


# ── Schemas ──────────────────────────────────────────────────────────────────

class QuickCheckRequest(BaseModel):
    domain: str


class CheckItem(BaseModel):
    label: str
    status: str        # healthy | warning | error | info
    value: Optional[str] = None
    detail: Optional[str] = None
    latency_ms: Optional[float] = None
    domain_statuses: list[str] = []   # EPP status kodları (sadece WHOIS satırında dolu)
    # Makinece okunur alt neden. Aynı `status` farklı durumları kapsar (WHOIS
    # error = süresi dolmuş YA DA askıda YA DA kayıtsız); müşteriye giden metin
    # durumu değil nedeni anlatmalı. Bkz. frontend MusteriRaporu.
    neden: Optional[str] = None
    # HTTP satırı: yanıt başlıklarından çıkarılan sunucu platformu
    # ("Windows/IIS" | "Linux" | None = gizli). Hata analizi buna göre seçilir.
    sunucu: Optional[str] = None


class ErrorAnalysis(BaseModel):
    title: str
    platform: str
    causes: list[str]
    tech_steps: list[str]
    customer_action: bool
    draft: str


class QuickCheckResponse(BaseModel):
    domain: str
    checks: list[CheckItem]
    overall: str           # healthy | warning | error
    summary: str
    error_analysis: Optional[ErrorAnalysis] = None
    http_status: Optional[int] = None


# ── Domain validation ─────────────────────────────────────────────────────────

# RFC 1035 uyumlu domain formatı (küçük harf, sayı, tire)
_DOMAIN_RE = re.compile(r'^([a-z0-9]([a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$')
_MAX_DOMAIN_LEN = 253
_BLOCKED_KEYWORDS = {'localhost', '::1', '0.0.0.0'}


def clean_domain(domain: str) -> str:
    domain = domain.strip().lower()
    # Null byte temizle
    domain = domain.replace('\x00', '')
    domain = re.sub(r'^https?://', '', domain)
    domain = domain.split('/')[0].split('?')[0].split('#')[0]
    return domain


def validate_domain(raw: str) -> str:
    """SSRF + format koruması. Geçersizse HTTPException(400) fırlatır."""
    if not raw or '\x00' in raw:
        raise HTTPException(status_code=400, detail="Geçersiz domain")

    domain = clean_domain(raw)

    if not domain:
        raise HTTPException(status_code=400, detail="Domain boş olamaz")

    if len(domain) > _MAX_DOMAIN_LEN:
        raise HTTPException(status_code=400, detail=f"Domain en fazla {_MAX_DOMAIN_LEN} karakter olabilir")

    if domain in _BLOCKED_KEYWORDS:
        raise HTTPException(status_code=400, detail="Bu domain sorgulanamaz")

    # IP adresi mi? (hem IPv4 hem IPv6)
    try:
        ip = ipaddress.ip_address(domain)
        # Private, loopback, link-local, reserved, multicast → reddet
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            raise HTTPException(status_code=400, detail="Özel/dahili IP adresleri sorgulanamaz")
        raise HTTPException(status_code=400, detail="IP adresi yerine domain adı girin")
    except ValueError:
        pass  # IP değil — domain formatı kontrolüne geç

    if not _DOMAIN_RE.match(domain):
        raise HTTPException(status_code=400, detail="Geçersiz domain formatı (örnek: example.com)")

    return domain


# ── Individual checks ─────────────────────────────────────────────────────────

def _is_tr_domain(domain: str) -> bool:
    """Alan adı .tr uzantılı mı?"""
    tr_tlds = ('.com.tr', '.net.tr', '.org.tr', '.av.tr', '.biz.tr',
               '.info.tr', '.tv.tr', '.tel.tr', '.name.tr', '.gov.tr',
               '.edu.tr', '.mil.tr', '.k12.tr', '.pol.tr', '.web.tr', '.tr')
    return any(domain.endswith(t) for t in tr_tlds)


# Tek bir WHOIS yanıtından okunacak en fazla bayt. Sunucu sabit haritadan
# ya da IANA'dan geldiği için saldırgan kontrolünde değildir; yine de arızalı
# veya ele geçirilmiş bir registry sunucusu sınırsız veri göndererek belleği
# doldurabilirdi.
_MAX_WHOIS_BYTES = 1024 * 1024


def _raw_whois(server: str, query: str, timeout: float = 8.0) -> str:
    """Port 43 üzerinden ham WHOIS sorgusu yap"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect((server, 43))
        s.sendall((query + "\r\n").encode())
        chunks = []
        total = 0
        while total < _MAX_WHOIS_BYTES:
            data = s.recv(4096)
            if not data:
                break
            chunks.append(data)
            total += len(data)
    return b"".join(chunks).decode(errors='ignore')


def _get_whois_server_from_iana(tld: str, timeout: float = 5.0) -> str | None:
    """IANA'dan TLD için yetkili WHOIS sunucusunu bul"""
    try:
        resp = _raw_whois("whois.iana.org", tld, timeout)
        for line in resp.splitlines():
            if line.lower().startswith("whois:"):
                server = line.split(":", 1)[1].strip()
                return server if server else None
    except Exception:
        pass
    return None


# Yaygın TLD → WHOIS sunucu haritası (IANA'ya gitmeden hızlı çözüm)
WHOIS_SERVERS = {
    'com': 'whois.verisign-grs.com',
    'net': 'whois.verisign-grs.com',
    'org': 'whois.pir.org',
    'io':  'whois.nic.io',
    'co':  'whois.nic.co',
    'info':'whois.afilias.net',
    'biz': 'whois.biz',
    'online': 'whois.nic.online',
    'site': 'whois.nic.site',
    'store': 'whois.nic.store',
    'app':  'whois.nic.google',
    'dev':  'whois.nic.google',
    'xyz':  'whois.nic.xyz',
    'club': 'whois.nic.club',
    'shop': 'whois.nic.shop',
    'tech': 'whois.nic.tech',
    'eu':   'whois.eu',
    'de':   'whois.denic.de',
    'fr':   'whois.nic.fr',
    'nl':   'whois.domain-registry.nl',
    'uk':   'whois.nic.uk',
    'com.tr': 'whois.trabis.gov.tr',
    'net.tr': 'whois.trabis.gov.tr',
    'org.tr': 'whois.trabis.gov.tr',
    'gov.tr': 'whois.trabis.gov.tr',
    'edu.tr': 'whois.trabis.gov.tr',
    'av.tr':  'whois.trabis.gov.tr',
    'biz.tr': 'whois.trabis.gov.tr',
    'tr':     'whois.trabis.gov.tr',
}

# Tarih formatları (WHOIS yanıtlarında farklı formatlar var)
EXPIRY_PATTERNS = [
    # Trabis formatı: "Expires on..............: 2027-Jan-13."
    (re.compile(r'Expires on[.\s]*:\s*(\d{4}-\w{3}-\d{2})\.?', re.I), '%Y-%b-%d'),
    # Standart ISO
    (re.compile(r'(?:Registry Expiry Date|Expiry Date|Expiration Date|paid-till|renewal-date|Valid Until):\s*(\d{4}-\d{2}-\d{2})', re.I), '%Y-%m-%d'),
    # ISO datetime
    (re.compile(r'(?:Registry Expiry Date|Expiry Date|Expiration Date):\s*(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})', re.I), '%Y-%m-%dT%H:%M:%S'),
    # DD-Mon-YYYY
    (re.compile(r'(?:Expiration Date|expires):\s*(\d{2}-\w{3}-\d{4})', re.I), '%d-%b-%Y'),
    # DD/MM/YYYY
    (re.compile(r'(?:Expiration Date|Expiry):\s*(\d{2}/\d{2}/\d{4})', re.I), '%d/%m/%Y'),
    # DD.MM.YYYY
    (re.compile(r'(?:Expiration Date|Expiry):\s*(\d{2}\.\d{2}\.\d{4})', re.I), '%d.%m.%Y'),
]

REGISTRAR_PATTERNS = [
    re.compile(r'Sponsoring Registrar:\s*(.+)', re.I),
    re.compile(r'registrar-name:\s*(.+)', re.I),
    # Trabis formatı: "Organization Name	: Çizgi Telekomünikasyon A.Ş."
    re.compile(r'Organization Name\s*:\s*(.+)', re.I),
    re.compile(r'Registrar:\s*(.+\S)', re.I),
]


def _parse_whois_statuses(raw: str) -> list[str]:
    """WHOIS metninden EPP domain status kodlarını çıkar.

    Desteklenen formatlar:
      - Standart: "Domain Status: clientTransferProhibited https://..."
      - Trabis:   "Status              : Active"
    """
    statuses: list[str] = []

    # Standart ICANN WHOIS: "Domain Status: clientTransferProhibited"
    for m in re.finditer(r'^Domain\s+Status\s*:\s*([a-zA-Z]+)', raw, re.I | re.M):
        s = m.group(1).strip()
        if s and s not in statuses:
            statuses.append(s)

    # Trabis / DENIC gibi sitelerde sadece "Status: Active"
    if not statuses:
        for m in re.finditer(r'^Status\s*:\s*([a-zA-Z]+)', raw, re.I | re.M):
            s = m.group(1).strip()
            if s and s not in statuses:
                statuses.append(s)

    return statuses


# EPP status kodlarının Türkçe karşılıkları ve önem derecesi
# (detail metnine eklenir, frontend de ayrıca badge olarak gösterir)
_EPP_LABELS: dict[str, str] = {
    'ok':                       'Aktif',
    'active':                   'Aktif',
    'clienttransferprohibited': 'Transfer Kilitli',
    'servertransferprohibited': 'Transfer Kilitli (Kayıt Kuruluşu)',
    'clienthold':               'Askıda — DNS yayını yok!',
    'serverhold':               'Askıda — Sunucu Engeli',
    'pendingtransfer':          'Transfer Bekliyor',
    'pendingdelete':            'Silinme Bekliyor',
    'redemptionperiod':         'Kurtarma Sürecinde',
    'clientdeleteprohibited':   'Silme Kilitli',
    'serverdeleteprohibited':   'Silme Kilitli (Kayıt Kuruluşu)',
    'clientupdateprohibited':   'Güncelleme Kilitli',
    'clientrenewprohibited':    'Yenileme Kilitli',
    'addperiod':                'Yeni Kayıt (Koruma Süresi)',
}

# Bu statüsler varsa WHOIS satırını "error" yap
_CRITICAL_STATUSES = {'clienthold', 'serverhold', 'pendingdelete', 'redemptionperiod'}


def _parse_whois_expiry(raw: str) -> tuple[datetime | None, str]:
    """WHOIS metninden son geçerlilik tarihi ve kayıt kuruluşunu çıkar"""
    exp_date = None
    for pattern, fmt in EXPIRY_PATTERNS:
        m = pattern.search(raw)
        if m:
            date_str = m.group(1).strip()[:19]
            try:
                exp_date = datetime.strptime(date_str, fmt).replace(tzinfo=timezone.utc)
                break
            except ValueError:
                continue

    registrar = ""
    for pattern in REGISTRAR_PATTERNS:
        m = pattern.search(raw)
        if m:
            registrar = m.group(1).strip()[:60]
            break

    return exp_date, registrar


def _whois_result_to_check(
    exp_date: datetime | None,
    registrar: str,
    domain: str,
    statuses: list[str] | None = None,
) -> CheckItem:
    """Tarih + EPP status bilgisinden CheckItem oluştur"""
    now = datetime.now(timezone.utc)
    statuses = statuses or []
    statuses_lower = [s.lower() for s in statuses]

    # Kritik EPP durumu var mı?
    has_critical = any(s in _CRITICAL_STATUSES for s in statuses_lower)

    # Status satırına Türkçe karşılıkları ekle (detail için)
    status_notes = [
        _EPP_LABELS.get(s, s)
        for s in statuses_lower
        if s not in ('ok', 'active')   # bunlar zaten "normal" — gürültü yaratmayalım
    ]

    if exp_date is None:
        status_suffix = (f" | {', '.join(status_notes)}" if status_notes else "")
        return CheckItem(
            label="WHOIS / Alan Adı",
            status="error" if has_critical else "info",
            neden="askida" if has_critical else "dogrulanamadi",
            value="Tarih alınamadı",
            detail=f"WHOIS yanıtı alındı ancak bitiş tarihi ayrıştırılamadı"
                   f"{(' | Kayıt: ' + registrar) if registrar else ''}{status_suffix}",
            domain_statuses=statuses,
        )

    days_left = (exp_date - now).days
    exp_str = exp_date.strftime('%d.%m.%Y')
    reg_str = f" | Kayıt: {registrar}" if registrar else ""
    status_str = f" | {', '.join(status_notes)}" if status_notes else ""

    if has_critical:
        item_status, neden = "error", "askida"
        note = f" | ⚠ {', '.join(status_notes)}" if status_notes else ""
        value = "Askıda / Kilitli"
        detail = f"Bitiş: {exp_str} — Domain aktif değil!{reg_str}{note}"
    elif days_left < 0:
        item_status, neden = "error", "sure_doldu"
        value = "Süresi dolmuş"
        detail = f"Alan adı {abs(days_left)} gün önce sona erdi! ({exp_str}){reg_str}{status_str}"
    elif days_left < 15:
        item_status, neden = "error", "sure_doluyor"
        value = f"{days_left} gün kaldı"
        detail = f"Bitiş: {exp_str} — ACİL yenilenmeli!{reg_str}{status_str}"
    elif days_left < 30:
        item_status, neden = "warning", "sure_doluyor"
        value = f"{days_left} gün kaldı"
        detail = f"Bitiş: {exp_str} — Yakında yenilenecek{reg_str}{status_str}"
    else:
        item_status, neden = "healthy", None
        value = f"{days_left} gün kaldı"
        detail = f"Bitiş: {exp_str}{reg_str}{status_str}"

    return CheckItem(
        label="WHOIS / Alan Adı",
        status=item_status,
        value=value,
        detail=detail,
        domain_statuses=statuses,
        neden=neden,
    )


async def do_whois(domain: str) -> CheckItem:
    """WHOIS — port 43 protokolü ile direkt sorgulama"""
    loop = asyncio.get_event_loop()

    def _query_whois() -> CheckItem:
        # WHOIS sunucusunu belirle
        if _is_tr_domain(domain):
            server = 'whois.trabis.gov.tr'
        else:
            # Uzantıya göre bilinen sunucu listesinden bak
            parts = domain.split('.')
            # Önce çift uzantı (com.tr gibi)
            if len(parts) >= 3:
                double_ext = '.'.join(parts[-2:])
                server = WHOIS_SERVERS.get(double_ext)
            else:
                server = None

            if not server:
                tld = parts[-1]
                server = WHOIS_SERVERS.get(tld)

            if not server:
                # IANA'dan bul
                tld = parts[-1]
                server = _get_whois_server_from_iana(tld, timeout=4.0)

            if not server:
                return CheckItem(
                    label="WHOIS / Alan Adı",
                    status="info", neden="dogrulanamadi",
                    value="Sunucu bulunamadı",
                    detail=f"Bu TLD için WHOIS sunucusu tespit edilemedi"
                )

        try:
            raw = _raw_whois(server, domain, timeout=8.0)
        except Exception as e:
            return CheckItem(
                label="WHOIS / Alan Adı",
                status="info", neden="dogrulanamadi",
                value="Bağlantı hatası",
                detail=f"WHOIS sunucusuna ({server}) bağlanılamadı: {str(e)[:60]}"
            )

        if not raw or len(raw) < 30:
            return CheckItem(
                label="WHOIS / Alan Adı",
                status="info", neden="dogrulanamadi",
                value="Yanıt alınamadı",
                detail=f"WHOIS sunucusu ({server}) boş yanıt döndü"
            )

        # "No match" / "NOT FOUND" kontrolü
        lower = raw.lower()
        if any(x in lower for x in ['no match', 'not found', 'no entries', 'no data found', 'object does not exist']):
            return CheckItem(
                label="WHOIS / Alan Adı",
                status="error", neden="kayitsiz",
                value="Kayıtlı değil",
                detail=f"Alan adı WHOIS'te bulunamadı — süresi dolmuş veya hiç kayıt edilmemiş olabilir"
            )

        exp_date, registrar = _parse_whois_expiry(raw)
        statuses = _parse_whois_statuses(raw)
        return _whois_result_to_check(exp_date, registrar, domain, statuses)

    try:
        return await asyncio.wait_for(
            loop.run_in_executor(_QC_EXECUTOR, _query_whois),
            timeout=12.0
        )
    except asyncio.TimeoutError:
        return CheckItem(
            label="WHOIS / Alan Adı",
            status="info", neden="dogrulanamadi",
            value="Zaman aşımı",
            detail="WHOIS sorgusu 12 saniyede tamamlanamadı"
        )
    except Exception as e:
        return CheckItem(
            label="WHOIS / Alan Adı",
            status="info", neden="dogrulanamadi",
            value="Hata",
            detail=f"WHOIS sorgusu başarısız: {str(e)[:80]}"
        )


async def do_dns_ns(domain: str) -> CheckItem:
    """NS kaydı kontrolü"""
    start = time.monotonic()
    try:
        if DNS_AVAILABLE:
            resolver = make_resolver()
            loop = asyncio.get_event_loop()
            answers = await loop.run_in_executor(_QC_EXECUTOR, lambda: resolver.resolve(domain, 'NS'))
            ns_list = [str(r).rstrip('.') for r in answers]
            latency = (time.monotonic() - start) * 1000
            return CheckItem(
                label="DNS / NS Kayıtları",
                status="healthy",
                value=", ".join(ns_list[:3]),
                detail=f"{len(ns_list)} NS kaydı bulundu",
                latency_ms=round(latency, 1)
            )
        else:
            raise Exception("dnspython yok")
    except Exception as e:
        latency = (time.monotonic() - start) * 1000
        err_short = str(e).split(':')[0][:60]
        return CheckItem(
            label="DNS / NS Kayıtları",
            status="error",
            value="NS yanıt vermiyor",
            detail=f"NS sorgusu başarısız: {err_short}",
            latency_ms=round(latency, 1)
        )


async def do_dns_a(domain: str) -> CheckItem:
    """A kaydı kontrolü"""
    start = time.monotonic()
    try:
        if DNS_AVAILABLE:
            resolver = make_resolver()
            loop = asyncio.get_event_loop()
            answers = await loop.run_in_executor(_QC_EXECUTOR, lambda: resolver.resolve(domain, 'A'))
            ips = [str(r) for r in answers]
            latency = (time.monotonic() - start) * 1000
            return CheckItem(
                label="DNS / A Kaydı",
                status="healthy",
                value=", ".join(ips),
                detail=f"Alan adı {', '.join(ips)} adresine yönleniyor",
                latency_ms=round(latency, 1)
            )
        else:
            loop = asyncio.get_event_loop()
            ip = await loop.run_in_executor(_QC_EXECUTOR, socket.gethostbyname, domain)
            latency = (time.monotonic() - start) * 1000
            return CheckItem(
                label="DNS / A Kaydı",
                status="healthy",
                value=ip,
                detail=f"Alan adı {ip} adresine yönleniyor",
                latency_ms=round(latency, 1)
            )
    except Exception:
        latency = (time.monotonic() - start) * 1000
        return CheckItem(
            label="DNS / A Kaydı",
            status="error",
            value="Çözümlenemiyor",
            detail="A kaydı bulunamadı veya DNS yanıt vermiyor",
            latency_ms=round(latency, 1)
        )


async def do_dns_mx(domain: str) -> CheckItem:
    """MX kaydı kontrolü"""
    try:
        if DNS_AVAILABLE:
            resolver = make_resolver()
            loop = asyncio.get_event_loop()
            answers = await loop.run_in_executor(_QC_EXECUTOR, lambda: resolver.resolve(domain, 'MX'))
            mx_list = [(r.preference, str(r.exchange).rstrip('.')) for r in answers]
            mx_list.sort()
            mx_str = ", ".join([f"{pref} {exc}" for pref, exc in mx_list[:3]])
            return CheckItem(
                label="DNS / MX Kaydı",
                status="healthy",
                value=mx_str,
                detail=f"{len(mx_list)} MX kaydı bulundu"
            )
    except dns.resolver.NXDOMAIN:
        return CheckItem(label="DNS / MX Kaydı", status="error", value="Kayıt yok", detail="MX kaydı tanımlanmamış — mail hizmeti çalışmayabilir")
    except Exception:
        pass

    return CheckItem(
        label="DNS / MX Kaydı",
        status="warning",
        value="Sorgulanamadı",
        detail="MX kaydı alınamadı"
    )


def _ssl_failure_reason(domain: str, target_ip: str) -> tuple[str, str]:
    """SSL doğrulaması neden başarısız oldu? (value, detail) döner.

    Eskiden bu fonksiyon yoktu ve `except Exception` her şeyi
    "HTTPS yok — sitenin HTTPS'i olmayabilir" diye raporluyordu. Sahadaki EN
    YAYGIN vaka olan "sunucu ara sertifikayı göndermiyor" tam olarak oraya
    düşüyordu: site HTTPS konuşuyor, sertifika geçerli, ama Python'ın ssl
    modülü (Android gibi) AIA çekmediği için doğrulayamıyor. Teknisyene
    "HTTPS yok" demek onu yanlış yere bakmaya gönderiyordu.

    Burada AIA ÇEKİLMEZ — bu hızlı kontrol; derin teşhis Zincir Doğrulama
    sekmesinin işi. Tek ek el sıkışmayla sebebi adlandırıp oraya yönlendirir.
    """
    ipucu = " Ayrıntı: SSL Araçları → Zincir Doğrulama."
    hs = ssl_chain_core.fetch_chain_sync(domain, target_ip, 443)
    if not hs.certs:
        return "Sertifika alınamadı", "Sunucu TLS el sıkışmasında sertifika göndermedi."

    leaf = hs.certs[0]
    now = datetime.now(timezone.utc)

    if ssl_chain_core._not_after(leaf) < now:
        bitis = ssl_chain_core._not_after(leaf).strftime("%d.%m.%Y")
        return "Süresi dolmuş", f"Sertifikanın süresi {bitis} tarihinde dolmuş."

    san = ssl_chain_core._san_dns(leaf)
    if not san:
        return "SAN alanı yok", (
            "Sertifikada Subject Alternative Name yok; modern tarayıcıların "
            "hiçbiri Common Name alanına bakmaz." + ipucu
        )
    if not any(ssl_chain_core._host_matches(pat, domain) for pat in san):
        return "Alan adı eşleşmiyor", (
            f"Sertifika '{domain}' için geçerli değil. Kapsadığı adlar: "
            + ", ".join(san[:5]) + ("…" if len(san) > 5 else "")
        )

    yol, sonuc = ssl_chain_core.build_own_path(leaf, hs.certs)

    if sonuc == "eksik_halka":
        return "Zincir eksik", (
            "Sunucu ara sertifikayı GÖNDERMİYOR. Masaüstü tarayıcılar eksik "
            "halkayı kendileri indirip onarır, Android cihazlar onaramaz — "
            "o cihazlarda 'güvenli değil' uyarısı çıkar." + ipucu
        )
    if sonuc == "kendinden_imzali" and len(yol) == 1:
        return "Kendinden imzalı", (
            "Sertifika kendi kendini imzalamış; hiçbir tarayıcı güvenmez." + ipucu
        )
    if sonuc == "kendinden_imzali":
        return "Kök güvenilmiyor", (
            f"Zincir '{ssl_chain_core._short_name(yol[-1])}' kökünde bitiyor; bu kök "
            "hiçbir tarayıcının güven deposunda yok." + ipucu
        )
    if sonuc == "imza_dogrulanamadi":
        return "Zincir hatalı", (
            "Gönderilen ara sertifika bu sertifikayı imzalamamış — büyük "
            "ihtimalle başka bir sitenin bundle'ı kurulmuş." + ipucu
        )

    doldu = [c for c in yol[1:] if ssl_chain_core._not_after(c) < now]
    if doldu:
        return "Ara sertifika süresi dolmuş", (
            f"'{ssl_chain_core._short_name(doldu[0])}' ara sertifikasının süresi "
            "dolmuş; zincir bu yüzden doğrulanamıyor." + ipucu
        )

    return "Doğrulanamadı", (
        "Zincir kurulabiliyor ama doğrulama başarısız — sertifika profili "
        "tarayıcı kurallarına uymuyor olabilir." + ipucu
    )


async def _ssl_diagnose(domain: str, target_ip: str, latency: float):
    """Teşhisi executor'da çalıştırır. Motor yoksa None döner (eski davranış)."""
    if not ssl_chain_core.CHAIN_AVAILABLE or not target_ip:
        return None
    try:
        loop = asyncio.get_event_loop()
        # PAYLAŞILAN varsayılan havuz DEĞİL: teşhis tam bir TLS el sıkışması
        # yapıyor ve 10 sn'ye kadar thread tutuyor. Varsayılan havuzu whois ve
        # dnspython ile paylaştığı için doyduğunda ALÂKASIZ kontroller zaman
        # aşımına düşerdi.
        value, detail = await asyncio.wait_for(
            loop.run_in_executor(
                ssl_chain_core.CHAIN_EXECUTOR, _ssl_failure_reason, domain, target_ip),
            timeout=12.0,
        )
        return CheckItem(
            label="SSL Sertifika", status="error",
            value=value, detail=detail, latency_ms=round(latency, 1),
        )
    except Exception:
        return None


async def do_ssl(domain: str) -> CheckItem:
    """SSL sertifika kontrolü"""
    start = time.monotonic()
    target_ip = ""
    try:
        # SSRF kapısı: hedefi çöz, genel olduğunu doğrula ve BAĞLANTIYI O IP'ye
        # pinle. Hostname'e bağlanmak işletim sistemine ikinci bir çözümleme
        # yaptırır ve arada DNS rebinding penceresi açılır.
        target_ip = await assert_public_target(domain, 443)

        context = ssl.create_default_context()
        loop = asyncio.get_event_loop()

        def _handshake():
            raw = socket.create_connection((target_ip, 443), timeout=5)
            # server_hostname domain kalır → SNI ve sertifika doğrulaması
            # alan adına göre yapılır, IP'ye göre değil
            with context.wrap_socket(raw, server_hostname=domain) as tls:
                return tls.getpeercert()

        cert = await loop.run_in_executor(_QC_EXECUTOR, _handshake)
        latency = (time.monotonic() - start) * 1000

        not_after_str = cert.get("notAfter", "")
        if not_after_str:
            exp = datetime.strptime(not_after_str, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
            days_left = (exp - datetime.now(timezone.utc)).days
            exp_formatted = exp.strftime("%d.%m.%Y")

            if days_left < 0:
                status, detail = "error", f"Sertifika süresi dolmuş! ({exp_formatted})"
            elif days_left < 15:
                status, detail = "error", f"Sertifika {days_left} gün içinde bitiyor — ACİL yenilenecek ({exp_formatted})"
            elif days_left < 30:
                status, detail = "warning", f"Sertifika {days_left} gün içinde bitiyor ({exp_formatted})"
            else:
                status, detail = "healthy", f"Geçerli | {days_left} gün kaldı | Bitiş: {exp_formatted}"

            return CheckItem(
                label="SSL Sertifika",
                status=status,
                value=f"{days_left} gün" if days_left > 0 else "Süresi dolmuş",
                detail=detail,
                latency_ms=round(latency, 1)
            )
    except ssl.SSLCertVerificationError:
        latency = (time.monotonic() - start) * 1000
        # Ham İngilizce OpenSSL metni yerine sebebi adlandır.
        teshis = await _ssl_diagnose(domain, target_ip, latency)
        if teshis:
            return teshis
        return CheckItem(
            label="SSL Sertifika",
            status="error",
            value="Geçersiz sertifika",
            detail="Sertifika doğrulanamadı — SSL Araçları → Zincir Doğrulama'ya bakın",
            latency_ms=round(latency, 1)
        )
    except Exception:
        latency = (time.monotonic() - start) * 1000
        # "HTTPS yok" çoğu zaman YANLIŞTI: sitenin HTTPS'i vardı, zinciri
        # eksikti. Önce gerçek sebebi bulmayı dene.
        teshis = await _ssl_diagnose(domain, target_ip, latency)
        if teshis:
            return teshis
        return CheckItem(
            label="SSL Sertifika",
            status="warning",
            value="HTTPS yok",
            detail="SSL bağlantısı kurulamadı — sitenin HTTPS'i olmayabilir",
            latency_ms=round(latency, 1)
        )


# Yönlendirme zincirinde izlenecek en fazla adım
_MAX_REDIRECTS = 5


class _Yanit:
    """`_safe_get` sonucu: durum, başlıklar ve son URL — GÖVDE YOK."""
    __slots__ = ("status_code", "headers", "url")

    def __init__(self, status_code: int, headers, url: str):
        self.status_code, self.headers, self.url = status_code, headers, url


async def _safe_get(client: httpx.AsyncClient, url: str) -> _Yanit:
    """Yönlendirmeleri ELLE takip eder, HER adımı doğrular ve doğrulanmış IP'ye bağlanır.

    Üç ayrı açık burada kapanıyor:

    * SSRF (yönlendirme): `follow_redirects=True` yalnızca ilk URL'i
      doğruluyordu; 302 ile http://127.0.0.1:8000/ gösterilebiliyordu.
    * DNS rebinding: eskiden host doğrulanıyor ama `client.get(url)` adı
      İKİNCİ kez çözüyordu (TTL=0 ile önce genel IP, sonra 127.0.0.1). Artık
      bağlantı doğrulanan IP'ye kurulur; `Host` başlığı ve TLS için SNI +
      sertifika doğrulaması (`sni_hostname`) gerçek host adıyla yapılır.
    * Bellek tüketimi: `client.get()` gövdenin TAMAMINI belleğe alıyor ve
      gzip'i açıyordu — 10 MB'lık bir gzip bombası (~10 GB) tek auth'suz
      istekle süreci OOM'a götürüp bütün SSH/RDP/FTP oturumlarını
      düşürüyordu. Erişim kontrolü yalnızca durum ve başlık ister; gövde
      hiç okunmaz (`stream` + okumadan kapatma).
    """
    for _ in range(_MAX_REDIRECTS + 1):
        u = httpx.URL(url)
        if u.scheme not in ("http", "https") or not u.host:
            raise HTTPException(400, "Desteklenmeyen yönlendirme hedefi")
        port = u.port or (443 if u.scheme == "https" else 80)
        ip = (await resolve_public_ips_async(u.host, port))[0]   # geçersizse HTTPException
        host_basligi = u.host if u.port is None else f"{u.host}:{u.port}"
        uzanti = {"sni_hostname": u.host} if u.scheme == "https" else {}
        async with client.stream("GET", u.copy_with(host=ip),
                                 headers={"Host": host_basligi},
                                 extensions=uzanti) as r:
            durum, basliklar = r.status_code, r.headers
        if durum not in (301, 302, 303, 307, 308):
            return _Yanit(durum, basliklar, url)
        location = basliklar.get("location")
        if not location:
            return _Yanit(durum, basliklar, url)
        url = str(u.join(location))
    raise httpx.TooManyRedirects("Çok fazla yönlendirme", request=None)


def _sertifika_hatasi_mi(exc: BaseException) -> bool:
    """httpx sertifika doğrulama hatasını da `ConnectError` olarak fırlatır.

    Ayırt edilmezse eksik ara sertifikalı ya da süresi dolmuş site — kodun
    kendi yorumlarında "sahadaki en yaygın vaka" — HTTP'ye düşülüp (çoğu
    site HTTP'yi HTTPS'e yönlendirdiği için o da düşer) "Siteye
    ulaşılamıyor" diye raporlanıyordu. Oysa site ayakta; sorun sertifikada.
    """
    e: Optional[BaseException] = exc
    for _ in range(6):
        if e is None:
            break
        if isinstance(e, ssl.SSLCertVerificationError):
            return True
        e = e.__cause__ or e.__context__
    return "CERTIFICATE_VERIFY_FAILED" in str(exc)


async def _http_sertifikasiz(domain: str, start: float) -> tuple[CheckItem, int | None]:
    """Sertifika doğrulanamadı: site yanıt veriyor mu, doğrulamasız bak.

    Erişim satırının sorusu "site ayakta mı"dır; sertifikanın geçerliliği SSL
    satırının işidir. Yanıt gelirse satır UYARI olur ve teknisyeni SSL
    satırına yönlendirir.
    """
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False,
                                     verify=False) as client:
            r = await _safe_get(client, f"https://{domain}")
        latency = (time.monotonic() - start) * 1000
        return CheckItem(
            label="HTTP Erişim",
            status="warning", neden="sertifika",
            value=f"{r.status_code} — sertifika hatalı",
            detail=("Site yanıt veriyor ama sertifikası doğrulanamıyor: ziyaretçi "
                    "tarayıcıda güvenlik uyarısı görür. Ayrıntı için SSL satırına bakın."),
            latency_ms=round(latency, 1),
            sunucu=sunucu_platformu(r.headers),
        ), r.status_code
    except Exception:
        latency = (time.monotonic() - start) * 1000
        return CheckItem(
            label="HTTP Erişim",
            status="error", neden="sertifika",
            value="Sertifika hatalı",
            detail=("HTTPS sertifikası doğrulanamıyor ve sayfa da alınamadı. "
                    "Ayrıntı için SSL satırına bakın."),
            latency_ms=round(latency, 1),
        ), None


# Erişim kontrolünün TOPLAM süresi. httpx `timeout` her okuma/yazma adımına
# ayrı uygulanır: başlıkları 7 sn'de bir bayt damlatan bir sunucu isteği
# sonsuza dek tutar ve `_QC_KELEPCE` yuvası hiç boşalmazdı (4 istek Hızlı
# Kontrol'ü herkes için kilitlerdi).
_HTTP_TOPLAM_SURE = 25.0


async def do_http(domain: str) -> tuple[CheckItem, int | None]:
    """HTTP durum kodu kontrolü — kodu da döndür (analiz için)."""
    try:
        return await asyncio.wait_for(_do_http(domain), _HTTP_TOPLAM_SURE)
    except asyncio.TimeoutError:
        return CheckItem(
            label="HTTP Erişim",
            status="error",
            value="Zaman aşımı",
            detail=f"Site {int(_HTTP_TOPLAM_SURE)} saniyede yanıtını tamamlamadı",
        ), None


async def _do_http(domain: str) -> tuple[CheckItem, int | None]:
    url = f"https://{domain}"
    start = time.monotonic()
    status_code = None

    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
            r = await _safe_get(client, url)
            status_code = r.status_code
            latency = (time.monotonic() - start) * 1000
            platform = sunucu_platformu(r.headers)

            if status_code == 403 and r.headers.get("cf-mitigated"):
                # İstek siteye hiç ulaşmadı: Cloudflare'in bot/WAF denetimi
                # panelin sunucusunu durdurdu. Ziyaretçiler siteyi görebilir.
                item = CheckItem(
                    label="HTTP Erişim",
                    status="warning",
                    value="403 — Cloudflare denetimi",
                    detail=("İstek Cloudflare'in bot/güvenlik denetiminde durdu, siteye ulaşmadı. "
                            "Site ziyaretçilere açık olabilir — tarayıcıdan kontrol edin."),
                    latency_ms=round(latency, 1),
                )
                return item, None
            if status_code < 400:
                item = CheckItem(
                    label="HTTP Erişim",
                    status="healthy",
                    value=f"{status_code} OK",
                    detail=f"Site erişilebilir | Son URL: {str(r.url)[:60]}",
                    latency_ms=round(latency, 1)
                )
            elif status_code == 403:
                item = CheckItem(
                    label="HTTP Erişim",
                    status="warning",
                    value=f"{status_code} Forbidden",
                    detail="Erişim engellendi — izin veya konfigürasyon sorunu",
                    latency_ms=round(latency, 1)
                )
            elif status_code == 404:
                item = CheckItem(
                    label="HTTP Erişim",
                    status="warning",
                    value=f"{status_code} Not Found",
                    detail="Sayfa bulunamadı — dosya yok veya .htaccess sorunu",
                    latency_ms=round(latency, 1)
                )
            elif status_code >= 500:
                item = CheckItem(
                    label="HTTP Erişim",
                    status="error",
                    value=f"{status_code} Server Error",
                    detail="Sunucu hatası — uygulama çalışmıyor olabilir",
                    latency_ms=round(latency, 1)
                )
            else:
                item = CheckItem(
                    label="HTTP Erişim",
                    status="warning",
                    value=str(status_code),
                    detail=f"HTTP {status_code} yanıtı alındı",
                    latency_ms=round(latency, 1)
                )
            item.sunucu = platform
            return item, status_code

    except httpx.ConnectError as e:
        if _sertifika_hatasi_mi(e):
            return await _http_sertifikasiz(domain, start)
        # HTTPS bağlanamadı, HTTP dene
        try:
            async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
                r = await _safe_get(client, f"http://{domain}")
                status_code = r.status_code
                latency = (time.monotonic() - start) * 1000
                return CheckItem(
                    label="HTTP Erişim",
                    status="warning",
                    value=f"HTTP {status_code}",
                    detail="HTTPS bağlantısı yok, HTTP üzerinden erişildi",
                    latency_ms=round(latency, 1),
                    sunucu=sunucu_platformu(r.headers),
                ), status_code
        except Exception:
            pass
        latency = (time.monotonic() - start) * 1000
        return CheckItem(
            label="HTTP Erişim",
            status="error",
            value="Bağlantı kurulamadı",
            detail="Siteye HTTP/HTTPS üzerinden ulaşılamıyor",
            latency_ms=round(latency, 1)
        ), None

    except Exception as e:
        latency = (time.monotonic() - start) * 1000
        return CheckItem(
            label="HTTP Erişim",
            status="error",
            value="Hata",
            detail=f"Bağlantı hatası: {str(e)[:80]}",
            latency_ms=round(latency, 1)
        ), None


# ── Çözülemeyen hedef ─────────────────────────────────────────────────────────

async def hedef_cozulemiyor_mu(domain: str) -> bool:
    """True: hedef hiç çözülemedi (teşhis). Özel adres ise 400 YÜKSELİR (güvenlik)."""
    try:
        await resolve_public_ips_async(domain, 443)
        return False
    except CozumlenemediHatasi:
        return True


def cozulemedi_http() -> "CheckItem":
    return CheckItem(
        label="HTTP Erişim",
        status="error", neden="cozulemiyor",
        value="Alan adı çözülemiyor",
        detail=("Alan adının IP adresi yok (A/AAAA kaydı bulunamadı) — site açılmaz. "
                "Alan adının süresi dolmuş ya da askıya alınmış olabilir; WHOIS ve NS "
                "satırlarına bakın."),
    )


def cozulemedi_ssl() -> "CheckItem":
    return CheckItem(
        label="SSL Sertifika",
        status="info", neden="dogrulanamadi",
        value="Kontrol edilemedi",
        detail="Alan adı çözülemediği için sunucuya bağlanılamadı.",
    )


async def _hazir(deger):
    return deger


# ── Main endpoint ─────────────────────────────────────────────────────────────

@router.post("/", response_model=QuickCheckResponse)
@limiter.limit("20/minute")
async def quick_check(request: Request, payload: QuickCheckRequest):
    domain = validate_domain(payload.domain)
    # SSRF kapısı — uç seviyesinde tek karar noktası. `validate_domain`
    # yalnızca string doğrular; "127.0.0.1.nip.io" gibi isimler onu geçip
    # iç adrese çözülüyordu. Özel adrese çözülen hedef burada 400 alır;
    # ayrıca do_ssl/do_http kendi içlerinde de doğrular (derinlemesine savunma).
    #
    # HİÇ çözülemeyen hedef ise reddedilmez: süresi dolmuş/askıdaki alan
    # adında teknisyenin görmesi gereken tam olarak WHOIS ve NS'tir. Dışarı
    # bağlanan iki kontrol (SSL, HTTP) atlanır, DNS ve WHOIS çalışır.
    cozulemedi = await hedef_cozulemiyor_mu(domain)

    # Kayıt ve e-posta politikası APEX'e aittir: www.X'in kendi WHOIS kaydı,
    # NS'i ve MX'i yoktur ve olmaması normaldir. Eskiden "www.ornek.com"
    # "Kayıtlı değil — süresi dolmuş olabilir" diye kırmızı yanıyordu; aynı
    # girdiye Genel Bakış (apex'e soran) yeşil diyordu.
    apex = kayit_alan_adi(domain)

    # Tüm kontrolleri paralel çalıştır
    whois_task = do_whois(apex)
    ns_task = do_dns_ns(apex)
    a_task = do_dns_a(domain)
    mx_task = do_dns_mx(apex)
    ssl_task = _hazir(cozulemedi_ssl()) if cozulemedi else do_ssl(domain)
    http_task = _hazir((cozulemedi_http(), None)) if cozulemedi else do_http(domain)

    async with _QC_KELEPCE:
        whois_r, ns_r, a_r, mx_r, ssl_r, (http_r, http_code) = await asyncio.gather(
            whois_task, ns_task, a_task, mx_task, ssl_task, http_task
        )

    checks = [whois_r, ns_r, a_r, mx_r, ssl_r, http_r]

    # HTTP ve SSL sağlıklıysa, DNS hataları gerçek sorun değil
    # (sunucunun bulunduğu ağdan DNS çözümlenemiyor olabilir ama site çalışıyor)
    http_healthy = http_r.status == "healthy"
    ssl_healthy = ssl_r.status in ("healthy", "warning")
    site_reachable = http_healthy and ssl_healthy

    # DNS hatalarını site erişilebilirse uyarıya indir
    if site_reachable:
        for c in [ns_r, a_r, mx_r]:
            if c.status == "error":
                c.status = "warning"
                c.detail = (c.detail or "") + " (site erişilebilir — bu sunucudan DNS çözümlenemedi)"

    statuses = [c.status for c in checks]
    if "error" in statuses:
        overall = "error"
    elif "warning" in statuses:
        overall = "warning"
    else:
        overall = "healthy"

    # Özet metin
    errors = [c.label for c in checks if c.status == "error"]
    warnings = [c.label for c in checks if c.status == "warning"]
    if errors:
        summary = f"Kritik sorun: {', '.join(errors)}"
    elif warnings and site_reachable:
        summary = f"Site erişilebilir — bazı DNS sorgularında uyarı var: {', '.join(warnings)}"
    elif warnings:
        summary = f"Dikkat: {', '.join(warnings)}"
    elif any(c.status == "info" for c in checks):
        # Doğrulanamayan satır sağlıklı değil, BİLİNMİYOR — "tümü başarılı" denmez
        summary = ("Kontrol edilebilen her şey sağlıklı; doğrulanamayan: "
                   + ", ".join(c.label for c in checks if c.status == "info"))
    else:
        summary = "Tüm kontroller başarılı — sistem sağlıklı görünüyor"

    # Hata analizi
    error_analysis = None
    if http_code and http_code >= 400:
        raw = analyze_error(http_code, http_r.sunucu)
        if raw:
            error_analysis = ErrorAnalysis(**raw)

    return QuickCheckResponse(
        domain=domain,
        checks=checks,
        overall=overall,
        summary=summary,
        error_analysis=error_analysis,
        http_status=http_code,
    )
