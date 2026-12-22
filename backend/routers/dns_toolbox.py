import asyncio
import concurrent.futures
import re
import time
from typing import Optional

import dns.dnssec
import dns.exception
import dns.flags
import dns.rdataclass
import dns.rdatatype
import dns.resolver
import dns.reversename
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
    if parsed['policy'] is None and parsed['redirects']:
        result = f"↪ Politika {parsed['redirects'][0]} kaydına devredilmiş (redirect=)"
    else:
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

    if not parsed['anahtar_cozuldu']:
        return (f"❌ Selector '{selector}' — p= değeri geçerli bir {parsed['algorithm']} anahtarı "
                "değil; alıcı sunucular imzayı doğrulayamaz")

    key_bits = parsed['key_bits']
    if parsed['ed25519']:
        health = ("✅ DKIM geçerli — Ed25519 anahtarı (RFC 8463, güçlü). Bazı alıcılar Ed25519'u "
                  "henüz doğrulamadığı için yanında bir RSA imzası da önerilir")
    elif key_bits >= 2048:
        health = f"✅ DKIM geçerli ve sağlıklı — güçlü anahtar ({key_bits} bit)"
    elif key_bits >= 1024:
        health = f"⚠ DKIM geçerli fakat anahtar boyutu küçük ({key_bits} bit, önerilen: 2048+)"
    else:
        health = f"❌ DKIM anahtar boyutu çok küçük ({key_bits} bit) — güvenlik riski"

    service = parsed['service']
    svc_str = f" | Servis: {service}" if service and service != '*' else ''
    return f"{health} | Selector: {selector} | Versiyon: {parsed['version']} | Algoritma: {parsed['algorithm']}{svc_str}"


def analyze_mx(records: list[DNSRecord]) -> str:
    if not records:
        return 'MX kaydı yok — bu alan adına e-posta gönderilemez'
    if all(r.value == '.' for r in records):
        return 'Null MX (RFC 7505) — alan adı e-posta KABUL ETMEDİĞİNİ açıkça bildiriyor'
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
                value=str(rdata.exchange).rstrip('.') or '.',     # Null MX: "0 ."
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
            records.append(DNSRecord(value=dns_core.txt_birlestir(rdata), ttl=ttl))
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


# ── DNSSEC analizi ────────────────────────────────────────────────────────────
#
# Eskiden DS, DNSKEY ve RRSIG'den HERHANGİ biri varsa "DNSSEC etkin" deniyordu.
# En tehlikeli durum tam tersini gösteriyordu: üst bölgede DS duruyor ama
# DNSKEY yok ya da uyuşmuyor (DNS sağlayıcısı değişti, DS silinmedi). O zaman
# 1.1.1.1, 8.8.8.8, 9.9.9.9 gibi DOĞRULAYAN resolver'lar alan adını HİÇ
# çözmez (SERVFAIL) — site bu kullanıcıların çoğu için kapalıdır. Üstelik
# sorgular doğrulayan resolver'a CD bayrağı olmadan gidiyordu: kırık alan
# adında DNSKEY sorgusu SERVFAIL olup "DNSKEY yok" diye okunuyordu.
#
# Şimdi: ham veri CD (doğrulama kapalı) + DO ile alınır, DS↔DNSKEY eşleşmesi
# ve imza süreleri yerelde hesaplanır, sonuç doğrulayan bir resolver'ın
# gerçek davranışıyla (AD bayrağı ya da SERVFAIL) teyit edilir.

_DNSSEC_DURUM = {
    'dogrulaniyor': 'found',
    'kapali': 'not_found',
    'zincir_yok': 'not_found',
    'kirik': 'error',
    'dogrulanamadi': 'error',
}
_ALGORITMA = {5: 'RSASHA1', 7: 'RSASHA1-NSEC3', 8: 'RSASHA256', 10: 'RSASHA512',
              13: 'ECDSAP256SHA256', 14: 'ECDSAP384SHA384', 15: 'ED25519', 16: 'ED448'}


# Analiz 6-8 SENKRON sorgu yapar ve _DNS_EXECUTOR'da (8 thread) koşar. Ad
# sunucusu yanıt vermeyen bir alan adıyla tek istek bir thread'i ~30 sn tutar;
# sınırsız bırakılırsa dakikada 30 istek havuzu doldurur ve DNS Toolbox ile
# Mail Sağlığı'nın DKIM keşfi zaman aşımına düşüp "kayıt yok" derdi (3b'nin
# düzelttiği hata sınıfı). DKIM keşfiyle aynı düzen: süreç geneli kelepçe,
# bekleme dış `wait_for` penceresinin DIŞINDA, kuyruk tavanı aşılınca hızlı 503.
_DNSSEC_KELEPCE = asyncio.Semaphore(2)
_DNSSEC_KUYRUK_SINIRI = 4
_dnssec_bekleyen = 0
_DNSSEC_SORGU_OMRU = 3.0
_DNSSEC_SURESI = 20.0


async def _dnssec_calistir(domain: str) -> dict:
    """Kelepçe thread GERÇEKTEN bitene kadar tutulur — zaman aşımında değil.

    `wait_for` dolduğunda yalnızca bekleyen bırakılır; thread sorgularını
    bitirene dek (en kötü ~9 × 3 sn) havuz yuvasını tutmaya devam eder.
    Kelepçe orada bırakılsaydı tavan yalnızca kâğıt üstünde kalırdı.
    """
    await _DNSSEC_KELEPCE.acquire()
    fut = asyncio.get_running_loop().run_in_executor(_DNS_EXECUTOR, dnssec_analizi, domain)

    def bitti(f):
        _DNSSEC_KELEPCE.release()
        if not f.cancelled():
            f.exception()                # "never retrieved" uyarısı olmasın

    fut.add_done_callback(bitti)
    return await asyncio.wait_for(asyncio.shield(fut), _DNSSEC_SURESI)


def _dnssec_resolver(cd: bool) -> dns.resolver.Resolver:
    r = dns_core.make_resolver(PUBLIC_DNS, _DNSSEC_SORGU_OMRU)
    r.use_edns(0, dns.flags.DO, 1232)
    r.flags = dns.flags.RD | (dns.flags.CD if cd else 0)
    return r


def _rrset_veya_bos(r, ad, tip):
    """(rrset | None, yanıt mesajı | None, hata kodu | None). Ağ hatasını yutmaz."""
    try:
        a = r.resolve(ad, tip, raise_on_no_answer=False)
        return a.rrset, a.response, None
    except dns.resolver.NXDOMAIN:
        return None, None, 'nxdomain'


def dnssec_analizi(domain: str) -> dict:
    """Senkron — _DNS_EXECUTOR içinde. Ağ hatası 'dogrulanamadi' döner."""
    bas = time.monotonic()
    ham = _dnssec_resolver(cd=True)
    analiz: list[str] = []
    kayitlar: list[DNSRecord] = []

    def bitir(durum, mesaj, bolge):
        return {'durum': durum, 'mesaj': mesaj, 'analiz': analiz, 'kayitlar': kayitlar,
                'bolge': bolge, 'ms': round((time.monotonic() - bas) * 1000, 1)}

    try:
        # Önce adın kendisi: `zone_for_name` var olmayan adda yukarı tırmanır
        # ve `com` bölgesini bulur — "DNSSEC etkin" derdi.
        _, _, kod = _rrset_veya_bos(ham, domain, 'SOA')
        if kod == 'nxdomain':
            analiz.append('❌ Alan adı bulunamadı (NXDOMAIN)')
            return bitir('kapali', 'Alan adı bulunamadı', domain)
        bolge = dns.resolver.zone_for_name(domain, resolver=ham)
        bolge_adi = bolge.to_text().rstrip('.')
        if bolge_adi != domain:
            analiz.append(f'ℹ DNSSEC bölge düzeyindedir — {domain} için {bolge_adi} bölgesi incelendi')
        ds, _, kod = _rrset_veya_bos(ham, bolge, 'DS')
        if kod == 'nxdomain':
            analiz.append('❌ Alan adı bulunamadı (NXDOMAIN)')
            return bitir('kapali', 'Alan adı bulunamadı', bolge_adi)
        anahtarlar, _, _ = _rrset_veya_bos(ham, bolge, 'DNSKEY')
        soa, soa_yanit, _ = _rrset_veya_bos(ham, bolge, 'SOA')
    except dns.exception.DNSException as e:
        analiz.append(f'⏱ DNSSEC verisi alınamadı ({type(e).__name__})')
        return bitir('dogrulanamadi', 'DNSSEC durumu doğrulanamadı — ad sunucuları yanıt vermedi', domain)

    for d in ds or []:
        kayitlar.append(DNSRecord(value=d.to_text(), ttl=ds.ttl, extra='DS — üst bölgedeki güven bağı'))
    for k in anahtarlar or []:
        tur = 'KSK' if k.flags & 0x0001 else 'ZSK'
        kayitlar.append(DNSRecord(
            value=f'{tur} · etiket {dns.dnssec.key_id(k)} · {_ALGORITMA.get(k.algorithm, k.algorithm)}',
            ttl=anahtarlar.ttl, extra='DNSKEY — bölge anahtarı'))

    # İmzalar: SOA'nın RRSIG'i (her imzalı bölgede bulunur)
    imzalar = []
    if soa_yanit is not None:
        try:
            imzalar = list(soa_yanit.find_rrset(soa_yanit.answer, bolge, dns.rdataclass.IN,
                                                dns.rdatatype.RRSIG, dns.rdatatype.SOA))
        except KeyError:
            imzalar = []
    simdi = time.time()
    suresi_dolmus = [i for i in imzalar if i.expiration < simdi]

    # DS ↔ DNSKEY eşleşmesi — üst bölgedeki bağ gerçekten bu anahtarı mı gösteriyor
    eslesen = 0
    for d in ds or []:
        for k in anahtarlar or []:
            try:
                if dns.dnssec.make_ds(bolge, k, d.digest_type) == d:
                    eslesen += 1
                    break
            except Exception:           # desteklenmeyen özet türü
                continue

    # Doğrulayan resolver gerçekte ne diyor (CD yok)
    dogrulama = None                # 'ad' | 'servfail' | 'insecure' | None
    try:
        a = _dnssec_resolver(cd=False).resolve(bolge, 'SOA')
        dogrulama = 'ad' if a.response.flags & dns.flags.AD else 'insecure'
    except dns.resolver.NoNameservers as e:
        kod, _ = dns_core.classify_dns_error(e)
        dogrulama = 'servfail' if kod == 'servfail' else None
    except dns.exception.DNSException:
        dogrulama = None

    if ds:
        analiz.append(f'{"✅" if eslesen else "❌"} DS kaydı: {len(ds)} adet, '
                      f'{eslesen} tanesi bölgenin anahtarıyla eşleşiyor')
    else:
        analiz.append('— Üst bölgede DS kaydı yok')
    analiz.append(f'{"✅" if anahtarlar else "—"} DNSKEY: {len(anahtarlar or [])} anahtar')
    if imzalar:
        analiz.append(f'{"❌" if suresi_dolmus else "✅"} RRSIG: {len(imzalar)} imza'
                      + (f', {len(suresi_dolmus)} tanesinin süresi DOLMUŞ' if suresi_dolmus else ''))
    elif anahtarlar:
        analiz.append('❌ Bölge kayıtları imzalı değil (RRSIG yok)')

    if not ds:
        if anahtarlar:
            analiz.append('⚠ Bölge imzalı ama üst bölgede DS yok: DNSSEC ETKİN DEĞİL. '
                          'Etkinleştirmek için DNS sağlayıcısının verdiği DS kaydı kayıt firmasına eklenmeli.')
            return bitir('zincir_yok', 'Bölge imzalı ama DNSSEC zinciri kurulmamış (DS yok)', bolge_adi)
        analiz.append('ℹ DNSSEC kapalı — alan adı imzalanmamış. Yaygın bir durumdur, erişimi etkilemez.')
        return bitir('kapali', 'DNSSEC kapalı', bolge_adi)

    kirik_nedeni = None
    if not anahtarlar:
        kirik_nedeni = 'üst bölgede DS var ama bölge DNSKEY yayınlamıyor'
    elif not eslesen:
        kirik_nedeni = "DS kaydı bölgenin hiçbir anahtarıyla eşleşmiyor (DNS sağlayıcısı değişmiş, eski DS kalmış olabilir)"
    elif not imzalar:
        kirik_nedeni = 'bölge kayıtları imzasız'
    elif suresi_dolmus:
        kirik_nedeni = 'imzaların süresi dolmuş'
    if dogrulama == 'servfail' or kirik_nedeni:
        analiz.insert(0, '❌ DNSSEC KIRIK — doğrulayan resolver\'lar (1.1.1.1, 8.8.8.8, 9.9.9.9…) '
                         'alan adını ÇÖZEMİYOR; site bu kullanıcılar için kapalı'
                      + (f': {kirik_nedeni}.' if kirik_nedeni else '.')
                      + ' Çözüm: DS kaydını kayıt firmasından kaldırın ya da yeni DNS sağlayıcısının DS kaydıyla değiştirin.')
        return bitir('kirik', 'DNSSEC KIRIK — doğrulayan resolver\'lar alan adını çözemiyor', bolge_adi)
    if dogrulama == 'ad':
        analiz.insert(0, '✅ DNSSEC etkin ve doğrulanıyor — zincir sağlam')
        return bitir('dogrulaniyor', 'DNSSEC etkin ve doğrulanıyor', bolge_adi)
    analiz.insert(0, 'ℹ Yapılandırma doğru görünüyor ama doğrulayan resolver\'ın sonucu alınamadı')
    return bitir('dogrulanamadi', 'DNSSEC doğrulama sonucu alınamadı', bolge_adi)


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
        global _dnssec_bekleyen
        if _dnssec_bekleyen >= _DNSSEC_KUYRUK_SINIRI:
            raise HTTPException(503, "DNSSEC analizi şu anda yoğun. Birkaç saniye sonra tekrar deneyin.")
        _dnssec_bekleyen += 1
        try:
            sonuc = await _dnssec_calistir(domain)
        except asyncio.TimeoutError:
            sonuc = {'durum': 'dogrulanamadi', 'kayitlar': [], 'bolge': domain, 'ms': None,
                     'mesaj': 'DNSSEC durumu doğrulanamadı — sorgular zaman aşımına uğradı',
                     'analiz': ['⏱ Sorgular 20 sn içinde tamamlanmadı']}
        finally:
            _dnssec_bekleyen -= 1
        return DNSQueryResponse(
            domain=domain, queried_domain=sonuc['bolge'], record_type='DNSSEC',
            records=sonuc['kayitlar'], status=_DNSSEC_DURUM[sonuc['durum']],
            message=sonuc['mesaj'], nameservers=PUBLIC_DNS, query_ms=sonuc['ms'],
            analysis=' | '.join(sonuc['analiz']),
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
