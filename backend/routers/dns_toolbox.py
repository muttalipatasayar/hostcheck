import asyncio
import concurrent.futures
import re
import time
from typing import Optional

import dns.resolver
import dns.reversename
import dns.rdatatype
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

import dns_core
from mail_analysis import parse_dkim, parse_dmarc, parse_spf
from rate_limiter import limiter

router = APIRouter(prefix="/api/dns-toolbox", tags=["dns-toolbox"])

# Sıra bilinçlidir. Bu kurulumun ağında 8.8.8.8'e giden UDP/53 sorguların
# ~%90'ında yanıtsız kalıyor (ölçüldü: 10 denemede 1 başarılı). Liste onunla
# başlarken HER sorgu önce onun zaman aşımını bekliyordu — medyan 1674 ms;
# 1.1.1.1 başa alınınca 2.4 ms. 8.8.8.8 listeden ÇIKARILMADI, yedeğe alındı:
# engel kalkarsa kendiliğinden tekrar sıraya girer.
#
# Not: bu yalnızca bir hızlandırmadır. Doğruluğu sağlayan şey resolver'ın
# gerçekten yedeğe geçebilmesidir — bkz. dns_core.sure_paylastir.
PUBLIC_DNS = ['1.1.1.1', '9.9.9.9', '8.8.8.8']
DNS_TIMEOUT = 5.0

# ── Ayrılmış thread havuzu (ssl_chain_core.CHAIN_EXECUTOR deseni) ────────────
#
# `run_in_executor(None, …)` KULLANILMAZ. Varsayılan havuz bu makinede 10
# thread ve onu `net_validation.resolve_public_ips_async` (SSRF kapısı),
# whois, SSL el sıkışmaları ve `mailer` paylaşıyor.
#
# Ölçüldü: DKIM otomatik keşfi batch başına 5 bloklayan sorgu açıyor ve
# `wait_for` süresi dolduğunda thread İPTAL EDİLEMİYOR (run_in_executor
# future'ı iptal edilse de thread resolver bütçesi bitene kadar çalışır).
# İKİ eşzamanlı otomatik keşif — auth'suz bir uçta, tek IP'den, rate limitin
# çok altında — varsayılan havuzun tamamını tutuyordu: alakasız bir işin
# kuyrukta bekleme süresi 0.001s'den 0.704s'ye çıktı. Yani SSRF doğrulaması
# ve üyelik e-postaları DNS Toolbox yüzünden gecikiyordu.
#
# Boyut, keşif batch'inden (5) geniş seçildi: keşif çalışırken sıradan tek
# sorgulara EN AZ 3 thread kalır, böylece kuyrukta bekleyen bir sorgu dış
# `wait_for` bütçesini aşıp sessizce "kayıt yok" demez.
_DNS_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=8, thread_name_prefix="dns-toolbox")

# Otomatik keşif (19 selector, 4 batch) süreç genelinde TEK çalışır.
# Rate limit IP başına sayar ve süreç geneli bir tavanı yoktur; farklı
# IP'lerden gelen eşzamanlı keşifler havuzu yine doldururdu. Bekleme dış
# `wait_for` PENCERESİNİN DIŞINDA olur — sırasını bekleyen istek yavaşlar,
# yanlış cevap almaz.
_KESIF_KELEPCE = asyncio.Semaphore(1)
# Kuyruk TAVANI. Kelepçe tek başına sırayı sınırlar ama kuyruğun uzunluğunu
# sınırlamıyordu: paket düşüren nameserver'lı bir alan adıyla tek keşif ~16 sn
# sürer (4 batch × 4 sn); dakikada 30 istek kuyruğu dakikada ~8 dakika
# büyütüyor, DNS Toolbox ve Mail Sağlığı'nın DKIM keşfi herkes için
# kilitleniyordu. Tavan doluysa hızlı ve açık bir cevap verilir.
_KESIF_KUYRUK_SINIRI = 3
_kesif_bekleyen = 0


class KesifMesgul(Exception):
    """DKIM otomatik keşif kuyruğu dolu."""


def make_resolver() -> dns.resolver.Resolver:
    return dns_core.make_resolver(PUBLIC_DNS, DNS_TIMEOUT)


# ── Schemas ───────────────────────────────────────────────────────────────────

class DNSRecord(BaseModel):
    value: str
    ttl: Optional[int] = None
    priority: Optional[int] = None   # MX
    extra: Optional[str] = None      # ek bilgi (SOA alanları vb.)


class DNSQueryRequest(BaseModel):
    domain: str
    record_type: str        # A AAAA CNAME MX NS TXT SOA PTR SPF DMARC DKIM
    selector: Optional[str] = None   # Sadece DKIM için


class DNSQueryResponse(BaseModel):
    domain: str
    queried_domain: str            # _dmarc.x, arpa vb. olabilir
    record_type: str
    records: list[DNSRecord]
    status: str                    # found | not_found | error
    message: str
    nameservers: list[str]
    query_ms: Optional[float] = None
    analysis: Optional[str] = None


# ── Analiz fonksiyonları ──────────────────────────────────────────────────────

# Formatlayıcılar — yapısal ayrıştırma mail_analysis'te, metin burada.
# Çağrı yerleri (DKIM/SPF/DMARC/MX analiz satırları) byte-identik çalışmaya
# devam eder; tek bilinçli fark parse_spf'teki '-ALL' normalizasyon düzeltmesi.

def analyze_spf(txt: str) -> str:
    parsed = parse_spf(txt)
    policy_map = {
        '-all': '❌ Sıkı (Fail) — yetkisiz sunuculardan gelen e-postalar reddedilir',
        '~all': '⚠ Yumuşak (SoftFail) — yetkisiz e-postalar spam olarak işaretlenir',
        '+all': '🔓 Açık (Pass) — tüm sunuculardan gönderime izin verilir (zayıf ayar)',
        '?all': 'ℹ Nötr — politika belirtilmemiş',
    }
    result = policy_map.get(parsed['policy'], 'Politika mekanizması bulunamadı')
    details = []
    if parsed['includes']:
        details.append(f"İzin verilen servisler: {', '.join(parsed['includes'])}")
    if parsed['ips']:
        details.append(f"İzin verilen IP'ler: {', '.join(parsed['ips'])}")
    if parsed['redirects']:
        details.append(f"Yönlendirme: {parsed['redirects'][0]}")
    return result + (' | ' + ' | '.join(details) if details else '')


def analyze_dmarc(txt: str) -> str:
    parsed = parse_dmarc(txt)
    policy_map = {
        'none':       '👁 İzleme (none) — başarısız e-postalar yine de iletilir, sadece rapor alınır',
        'quarantine': '📦 Karantina — başarısız e-postalar spam klasörüne gönderilir',
        'reject':     '🚫 Ret (reject) — başarısız e-postalar tamamen reddedilir',
    }
    lines = [policy_map.get(parsed['policy'], f"Politika: {parsed['policy']}")]
    if parsed['subdomain_policy']:
        lines.append(f"Alt alan politikası: {parsed['subdomain_policy']}")
    if parsed['pct'] != '100':
        lines.append(f"Uygulama oranı: %{parsed['pct']}")
    if parsed['rua']:
        lines.append(f"Toplam rapor adresi: {parsed['rua']}")
    return ' | '.join(lines)


def analyze_dkim(txt: str, selector: str) -> str:
    parsed = parse_dkim(txt)

    if not parsed['valid']:
        return f"❌ Selector '{selector}' geçersiz — public key (p=) eksik veya anahtar iptal edilmiş"

    key_bits = parsed['key_bits']
    if key_bits >= 2048:
        health = f"✅ DKIM geçerli ve sağlıklı — güçlü anahtar (~{key_bits} bit)"
    elif key_bits >= 1024:
        health = f"⚠ DKIM geçerli fakat anahtar boyutu küçük (~{key_bits} bit, önerilen: 2048+)"
    else:
        health = f"❌ DKIM anahtar boyutu çok küçük (~{key_bits} bit) — güvenlik riski"

    service = parsed['service']
    svc_str = f" | Servis: {service}" if service and service != '*' else ''
    return f"{health} | Selector: {selector} | Versiyon: {parsed['version']} | Algoritma: {parsed['algorithm']}{svc_str}"


def analyze_mx(records: list[DNSRecord]) -> str:
    if not records:
        return 'MX kaydı yok — bu alan adına e-posta gönderilemez'
    providers = []
    for r in records:
        v = r.value.lower()
        if 'google' in v or 'googlemail' in v:
            providers.append('Google Workspace')
        elif 'outlook' in v or 'microsoft' in v or 'protection.outlook' in v:
            providers.append('Microsoft 365 / Exchange')
        elif 'yandex' in v:
            providers.append('Yandex Mail')
        elif 'zoho' in v:
            providers.append('Zoho Mail')
        elif 'mimecast' in v:
            providers.append('Mimecast')
        elif 'pphosted' in v or 'proofpoint' in v:
            providers.append('Proofpoint')
    if providers:
        unique = list(dict.fromkeys(providers))
        return f"E-posta sağlayıcısı: {', '.join(unique)}"
    return f"{len(records)} MX kaydı bulundu"


# ── Sorgu mantığı ─────────────────────────────────────────────────────────────

def _query_sync(queried_domain: str, rtype: str) -> tuple[list[DNSRecord], int]:
    """Senkron DNS sorgusu — run_in_executor içinde çağrılır."""
    resolver = make_resolver()
    start = time.monotonic()

    answers = resolver.resolve(queried_domain, rtype)
    elapsed = round((time.monotonic() - start) * 1000, 1)

    records: list[DNSRecord] = []
    ttl = answers.rrset.ttl if answers.rrset else None

    for rdata in answers:
        if rtype == 'MX':
            records.append(DNSRecord(
                value=str(rdata.exchange).rstrip('.'),
                ttl=ttl,
                priority=rdata.preference,
            ))
        elif rtype == 'SOA':
            records.append(DNSRecord(
                value=str(rdata.mname).rstrip('.'),
                ttl=ttl,
                extra=(
                    f"Sorumlu: {str(rdata.rname).rstrip('.')} | "
                    f"Seri: {rdata.serial} | "
                    f"Yenile: {rdata.refresh}s | "
                    f"Yeniden Dene: {rdata.retry}s | "
                    f"Sona Erme: {rdata.expire}s | "
                    f"Min TTL: {rdata.minimum}s"
                ),
            ))
        elif rtype == 'TXT':
            records.append(DNSRecord(
                value=' '.join(p.decode('utf-8', errors='replace') for p in rdata.strings),
                ttl=ttl,
            ))
        elif rtype in ('PTR', 'CNAME', 'NS'):
            records.append(DNSRecord(value=str(rdata.target).rstrip('.'), ttl=ttl))
        else:
            records.append(DNSRecord(value=str(rdata), ttl=ttl))

    if rtype == 'MX':
        records.sort(key=lambda r: r.priority or 0)

    return records, elapsed


async def _run_query(queried_domain: str, rtype: str):
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_DNS_EXECUTOR, _query_sync, queried_domain, rtype)


# ── Endpoint ──────────────────────────────────────────────────────────────────

SUPPORTED = {'A', 'AAAA', 'CNAME', 'MX', 'NS', 'TXT', 'SOA', 'PTR', 'SPF', 'DMARC', 'DKIM', 'DNSSEC'}

# Selector bulunamazsa sırayla denenir
COMMON_SELECTORS = [
    'default', 'google', 'mail', 'dkim', 'k1', 'k2',
    's1', 's2', 'selector1', 'selector2',
    'mandrill', 'mailchimp', 'mg', 'sendgrid',
    'pm', 'smtp', 'email', 'key1', 'sig1',
]


def _try_dkim_selector(domain: str, selector: str) -> tuple[list[DNSRecord], int] | None:
    """Tek bir selector dener. Bulunamazsa None döner."""
    queried = f'{selector}._domainkey.{domain}'
    try:
        records, ms = _query_sync(queried, 'TXT')
        if records:
            return records, ms
    except Exception:
        pass
    return None


async def _dkim_auto_discover(domain: str) -> tuple[list[DNSRecord], str, int] | None:
    """Yaygın selectorları paralel dener, ilk bulunanı döner.

    Kelepçe (`_KESIF_KELEPCE`) TÜM fan-out'u sarar: sıra beklemek dış
    `wait_for` penceresinin dışında kalsın, aksi halde kuyrukta bekleyen bir
    selector zaman aşımına düşüp "bu selector yok" gibi görünürdü.
    """
    loop = asyncio.get_event_loop()

    async def try_one(sel):
        try:
            result = await asyncio.wait_for(
                loop.run_in_executor(_DNS_EXECUTOR, _try_dkim_selector, domain, sel),
                timeout=4.0,
            )
            if result:
                return sel, result
        except Exception:
            pass
        return None

    global _kesif_bekleyen
    if _kesif_bekleyen >= _KESIF_KUYRUK_SINIRI:
        raise KesifMesgul()
    _kesif_bekleyen += 1
    try:
        # 5'er batch halinde dene — hepsini aynı anda açmak yerine
        async with _KESIF_KELEPCE:
            for i in range(0, len(COMMON_SELECTORS), 5):
                batch = COMMON_SELECTORS[i:i+5]
                tasks = [try_one(s) for s in batch]
                results = await asyncio.gather(*tasks)
                for res in results:
                    if res:
                        sel, (recs, ms) = res
                        return recs, sel, ms
        return None
    finally:
        _kesif_bekleyen -= 1


# DKIM otomatik keşfi tek istekte 20 selector sorgular; uç auth'suz olduğu
# için limitsiz bırakmak DNS amplifikasyonu demekti (panelin çıkış IP'si
# public resolver'larca hız sınırına takılır ve araç sessizce yanlış
# "kayıt yok" üretmeye başlar).
@router.post("/query", response_model=DNSQueryResponse)
@limiter.limit("30/minute")
async def dns_query(request: Request, payload: DNSQueryRequest):
    domain = payload.domain.strip().lower()
    domain = re.sub(r'^https?://', '', domain).split('/')[0].split('?')[0]
    rtype = payload.record_type.upper()

    if rtype not in SUPPORTED:
        raise HTTPException(status_code=400, detail=f"Desteklenmeyen kayıt tipi: {rtype}")
    if not domain:
        raise HTTPException(status_code=400, detail="Domain boş olamaz")
    if len(domain) > 253:
        raise HTTPException(status_code=400, detail="Domain çok uzun")
    if '\x00' in domain or '..' in domain:
        raise HTTPException(status_code=400, detail="Geçersiz domain")

    # ── DKIM — özel akış ──────────────────────────────────────────────────────
    if rtype == 'DKIM':
        selector = (payload.selector or '').strip().lower()[:63]
        if selector and not re.match(r'^[a-z0-9._-]+$', selector):
            raise HTTPException(status_code=400, detail="Geçersiz DKIM selector formatı")

        if selector:
            # Belirli selector sorgusu
            queried_domain = f'{selector}._domainkey.{domain}'
            try:
                records, query_ms = await asyncio.wait_for(
                    _run_query(queried_domain, 'TXT'),
                    timeout=8.0,
                )
            except asyncio.TimeoutError:
                return DNSQueryResponse(
                    domain=domain, queried_domain=queried_domain, record_type=rtype,
                    records=[], status='error', message='Zaman aşımı',
                    nameservers=PUBLIC_DNS,
                )
            except Exception:
                return DNSQueryResponse(
                    domain=domain, queried_domain=queried_domain, record_type=rtype,
                    records=[], status='not_found',
                    message=f"'{selector}' selector'ı için DKIM kaydı bulunamadı",
                    nameservers=PUBLIC_DNS,
                )
            analysis = analyze_dkim(records[0].value, selector) if records else None
            return DNSQueryResponse(
                domain=domain, queried_domain=queried_domain, record_type=rtype,
                records=records,
                status='found' if records else 'not_found',
                message=f'{len(records)} kayıt bulundu' if records else 'Kayıt yok',
                nameservers=PUBLIC_DNS, query_ms=query_ms, analysis=analysis,
            )
        else:
            # Auto-discovery
            try:
                result = await _dkim_auto_discover(domain)
            except KesifMesgul:
                raise HTTPException(
                    503, "DKIM otomatik keşfi şu anda yoğun. Birkaç saniye sonra tekrar "
                         "deneyin ya da selector'ı biliyorsanız elle girin.")
            if result:
                records, found_sel, query_ms = result
                queried_domain = f'{found_sel}._domainkey.{domain}'
                analysis = analyze_dkim(records[0].value, found_sel) if records else None
                return DNSQueryResponse(
                    domain=domain, queried_domain=queried_domain, record_type=rtype,
                    records=records, status='found',
                    message=f"'{found_sel}' selector'ı ile DKIM kaydı bulundu",
                    nameservers=PUBLIC_DNS, query_ms=query_ms, analysis=analysis,
                )
            return DNSQueryResponse(
                domain=domain, queried_domain=f'*._domainkey.{domain}', record_type=rtype,
                records=[], status='not_found',
                message='Yaygın DKIM selector\'ları denendi, kayıt bulunamadı. Selector\'ı manuel girin.',
                nameservers=PUBLIC_DNS,
            )

    # ── DNSSEC ────────────────────────────────────────────────────────────────
    if rtype == 'DNSSEC':
        queried_domain = domain
        records = []
        analysis_parts = []
        total_ms = 0

        # DS kaydı — üst zone'da imza referansı
        try:
            ds_recs, ms = await asyncio.wait_for(
                _run_query(domain, 'DS'), timeout=6.0)
            total_ms += ms
            for r in ds_recs:
                records.append(DNSRecord(value=r.value, ttl=r.ttl, extra='DS — Delegation Signer'))
            analysis_parts.append(f'✅ DS kaydı mevcut ({len(ds_recs)} adet) — üst zone imzası var')
        except asyncio.TimeoutError:
            analysis_parts.append('⏱ DS sorgusu zaman aşımı')
        except Exception:
            analysis_parts.append('❌ DS kaydı yok — DNSSEC üst zonede etkin değil ya da delegasyon yok')

        # DNSKEY — zone imzalama anahtarları
        try:
            key_recs, ms = await asyncio.wait_for(
                _run_query(domain, 'DNSKEY'), timeout=6.0)
            total_ms += ms
            for r in key_recs:
                records.append(DNSRecord(value=r.value[:80] + '…' if len(r.value) > 80 else r.value,
                                         ttl=r.ttl, extra='DNSKEY — Zone İmzalama Anahtarı'))
            analysis_parts.append(f'✅ DNSKEY mevcut ({len(key_recs)} anahtar) — zone imzalanmış')
        except asyncio.TimeoutError:
            analysis_parts.append('⏱ DNSKEY sorgusu zaman aşımı')
        except Exception:
            analysis_parts.append('❌ DNSKEY yok — zone imzalanmamış')

        # RRSIG — imza kaydı (A üzerinden kontrol)
        try:
            rrsig_recs, ms = await asyncio.wait_for(
                _run_query(domain, 'RRSIG'), timeout=6.0)
            total_ms += ms
            for r in rrsig_recs:
                records.append(DNSRecord(value=r.value[:80] + '…' if len(r.value) > 80 else r.value,
                                         ttl=r.ttl, extra='RRSIG — Kayıt İmzası'))
            analysis_parts.append(f'✅ RRSIG imzası mevcut ({len(rrsig_recs)} adet)')
        except asyncio.TimeoutError:
            analysis_parts.append('⏱ RRSIG sorgusu zaman aşımı')
        except Exception:
            analysis_parts.append('❌ RRSIG yok — kayıtlar imzalanmamış')

        dnssec_active = any('✅' in p for p in analysis_parts)
        status = 'found' if dnssec_active else 'not_found'
        msg = 'DNSSEC etkin — zone imzalanmış' if dnssec_active else 'DNSSEC etkin değil veya eksik yapılandırılmış'

        return DNSQueryResponse(
            domain=domain, queried_domain=domain, record_type='DNSSEC',
            records=records, status=status, message=msg,
            nameservers=PUBLIC_DNS,
            query_ms=round(total_ms, 1),
            analysis=' | '.join(analysis_parts),
        )

    # ── Diğer tipler ──────────────────────────────────────────────────────────
    queried_domain = domain
    dns_rtype = rtype

    if rtype == 'SPF':
        dns_rtype = 'TXT'
    elif rtype == 'DMARC':
        dns_rtype = 'TXT'
        queried_domain = f'_dmarc.{domain}'
    elif rtype == 'PTR':
        try:
            queried_domain = str(dns.reversename.from_address(domain))
        except Exception:
            raise HTTPException(status_code=400, detail="PTR için geçerli bir IP adresi girin")

    try:
        records, query_ms = await asyncio.wait_for(
            _run_query(queried_domain, dns_rtype),
            timeout=10.0,
        )
    except asyncio.TimeoutError:
        return DNSQueryResponse(
            domain=domain, queried_domain=queried_domain, record_type=rtype,
            records=[], status='error', message='DNS sorgusu zaman aşımına uğradı (10s)',
            nameservers=PUBLIC_DNS,
        )
    except dns.resolver.NXDOMAIN:
        return DNSQueryResponse(
            domain=domain, queried_domain=queried_domain, record_type=rtype,
            records=[], status='not_found',
            message=f'{queried_domain} için {rtype} kaydı bulunamadı',
            nameservers=PUBLIC_DNS,
        )
    except dns.resolver.NoAnswer:
        return DNSQueryResponse(
            domain=domain, queried_domain=queried_domain, record_type=rtype,
            records=[], status='not_found',
            message=f'{domain} için {rtype} kaydı tanımlanmamış',
            nameservers=PUBLIC_DNS,
        )
    except Exception as e:
        return DNSQueryResponse(
            domain=domain, queried_domain=queried_domain, record_type=rtype,
            records=[], status='error',
            message=f'Sorgu hatası: {type(e).__name__}',
            nameservers=PUBLIC_DNS,
        )

    if rtype == 'SPF':
        records = [r for r in records if r.value.lower().startswith('v=spf1')]
        if not records:
            return DNSQueryResponse(
                domain=domain, queried_domain=queried_domain, record_type=rtype,
                records=[], status='not_found',
                message=f'{domain} için SPF kaydı (v=spf1) bulunamadı',
                nameservers=PUBLIC_DNS, query_ms=query_ms,
            )

    analysis = None
    if rtype == 'SPF' and records:
        analysis = analyze_spf(records[0].value)
    elif rtype == 'DMARC' and records:
        analysis = analyze_dmarc(records[0].value)
    elif rtype == 'MX':
        analysis = analyze_mx(records)

    return DNSQueryResponse(
        domain=domain, queried_domain=queried_domain, record_type=rtype,
        records=records, status='found',
        message=f'{len(records)} kayıt bulundu',
        nameservers=PUBLIC_DNS, query_ms=query_ms, analysis=analysis,
    )
