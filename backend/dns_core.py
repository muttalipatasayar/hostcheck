"""DNS çekirdeği — router'ların paylaştığı resolver fabrikaları ve async yol.

Kural (CLAUDE.md): DNS sorguları sistem resolver'ını atlar ve açık timeout ile
public resolver'lara gider — panel DNS teşhis aracı olduğundan yerel makinenin
önbelleğini/resolver'ını miras almamalıdır.

Async yol (`make_async_resolver` / `resolve_async`) çok sayıda eşzamanlı sorgu
açan araçlar içindir (DNS yayılma, RBL): senkron `resolve()` +
`run_in_executor(None, ...)` varsayılan thread havuzunu doldurup diğer
araçları bloklar; async resolver hiç thread tüketmez.
"""
import dns.asyncresolver
import dns.exception
import dns.rcode
import dns.resolver

# Sıra bilinçlidir. Bu kurulumun ağında 8.8.8.8'e giden UDP/53 sorguların
# ~%90'ında yanıtsız kalıyor (ölçüldü: 10 denemede 1 başarılı). Liste onunla
# başlarken HER sorgu önce onun zaman aşımını bekliyordu — medyan 1674 ms;
# 1.1.1.1 başa alınınca 2.4 ms. 8.8.8.8 listeden ÇIKARILMADI, yedeğe alındı:
# engel kalkarsa kendiliğinden tekrar sıraya girer.
#
# Not: bu yalnızca bir hızlandırmadır. Doğruluğu sağlayan şey resolver'ın
# gerçekten yedeğe geçebilmesidir — bkz. dns_core.sure_paylastir.
DEFAULT_NAMESERVERS = ['1.1.1.1', '9.9.9.9', '8.8.8.8']
DEFAULT_TIMEOUT = 3.0  # saniye


# `timeout` argümanı TOPLAM bütçedir (dnspython'da `lifetime`), tek sunucuya
# ayrılan süre değil — her çağrı yeri onu zaten dış `asyncio.wait_for` ile
# eşleştirdiği için tek anlamlı okuma bu.
#
# Neden ayrı: dnspython'da `timeout` bir sunucuya yapılan TEK denemenin,
# `lifetime` ise sorgunun TAMAMININ bütçesidir. İkisi eşitken listedeki İLK
# sunucu bütçenin hepsini yiyor ve dnspython ikinciye geçemeden
# `LifetimeTimeout` fırlatıyordu: PUBLIC_DNS listeleri yedeklilik sağlıyor
# görünüp aslında ölü koddu. 8.8.8.8'e giden UDP/53 bu ağda filtrelendiğinde
# panelin TÜM DNS teşhisi ("NS yanıt vermiyor", "Çözümlenemiyor") sessizce
# yanlış cevap üretti — oysa 1.1.1.1 ve 9.9.9.9 anında yanıtlıyordu.
#
# Bölüşüm eşit: toplam bütçe değişmez, dolayısıyla hiçbir uç bugünkünden daha
# uzun sürmez; tek sunucu verildiğinde (DNS yayılma) davranış birebir aynıdır.

def sure_paylastir(nameservers: list[str], timeout) -> tuple[float, float]:
    """(tek_deneme_suresi, toplam_butce) — toplam bütçe korunur."""
    t = DEFAULT_TIMEOUT if timeout is None else float(timeout)
    return t / max(1, len(nameservers)), t


def make_resolver(nameservers=None, timeout=None) -> dns.resolver.Resolver:
    """Senkron resolver — run_in_executor içinde kullanılır."""
    r = dns.resolver.Resolver(configure=False)
    r.nameservers = list(nameservers or DEFAULT_NAMESERVERS)
    r.timeout, r.lifetime = sure_paylastir(r.nameservers, timeout)
    return r


def make_async_resolver(nameservers=None, timeout=None) -> dns.asyncresolver.Resolver:
    r = dns.asyncresolver.Resolver(configure=False)
    r.nameservers = list(nameservers or DEFAULT_NAMESERVERS)
    r.timeout, r.lifetime = sure_paylastir(r.nameservers, timeout)
    return r


def classify_dns_error(exc: Exception) -> tuple[str, str]:
    """Tek tip istisna haritası: (durum_kodu, Türkçe mesaj).

    Durum kodları: nxdomain | no_answer | servfail | refused | no_nameservers
    | timeout | error

    `servfail` ile `refused` ayrıdır ve anlamları zıttır: SERVFAIL veren
    resolver alan adını ÇÖZEMEDİ (DNSSEC hatası, yanıt vermeyen ad sunucusu —
    o resolver'ın kullanıcıları siteyi açamaz); REFUSED veren resolver BİZE
    hizmet vermiyor (yalnızca kendi abonelerine yanıt veren ISP resolver'ı) —
    alan adı hakkında hiçbir şey söylemez.
    """
    if isinstance(exc, dns.resolver.NXDOMAIN):
        return 'nxdomain', 'Alan adı bulunamadı (NXDOMAIN)'
    if isinstance(exc, dns.resolver.NoAnswer):
        return 'no_answer', 'Bu kayıt tipi için yanıt yok'
    if isinstance(exc, dns.resolver.NoNameservers):
        kodlar = set()
        for hata in (getattr(exc, 'kwargs', {}) or {}).get('errors') or []:
            yanit = hata[4] if len(hata) > 4 else None
            if yanit is not None:
                kodlar.add(yanit.rcode())
        if dns.rcode.SERVFAIL in kodlar:
            return 'servfail', 'Resolver alan adını çözemedi (SERVFAIL)'
        if kodlar and kodlar <= {dns.rcode.REFUSED}:
            return 'refused', 'Resolver bu ağdan gelen sorgulara yanıt vermiyor (REFUSED)'
        return 'no_nameservers', 'Ad sunucuları yanıt vermedi'
    if isinstance(exc, dns.exception.Timeout):
        return 'timeout', 'DNS sorgusu zaman aşımına uğradı'
    return 'error', f'DNS hatası: {exc}'


def txt_birlestir(rdata) -> str:
    """TXT kaydının karakter dizgilerini BOŞLUKSUZ birleştirir.

    Tek dizgi en fazla 255 bayttır; uzun SPF/DKIM kayıtları parçalara bölünür
    ve RFC 7208 §3.3 / RFC 6376 §3.6.2.2 parçaların ARALARINA BOŞLUK
    KONMADAN birleştirilmesini ister. Eskiden boşlukla birleştiriliyordu:
    `"...include:_spf.mailgun.o" "rg ~all"` → `mailgun.o rg` gibi alıcı
    sunucunun ASLA görmediği bir kayıt gösteriliyordu (ya da tersine, gerçekte
    bozuk olan kayıt sağlam görünüyordu).
    """
    return ''.join(p.decode('utf-8', errors='replace') for p in rdata.strings)


def _format_rdata(rdata, rtype: str) -> str:
    if rtype == 'TXT':
        return txt_birlestir(rdata)
    if rtype == 'MX':
        return f'{rdata.preference} {str(rdata.exchange).rstrip(".")}'
    return str(rdata).rstrip('.')


async def resolve_async(domain: str, rtype: str, *,
                        nameservers=None, timeout=None, semaphore=None) -> dict:
    """Tek async sorgu. İstisna FIRLATMAZ; sonucu sözlük olarak döner:

    { 'status': 'found' | classify_dns_error kodu,
      'records': list[str], 'ttl': int|None, 'error': str|None }
    """
    resolver = make_async_resolver(nameservers, timeout)

    async def _do():
        answers = await resolver.resolve(domain, rtype)
        records = sorted(_format_rdata(r, rtype) for r in answers)
        ttl = answers.rrset.ttl if answers.rrset else None
        return {'status': 'found', 'records': records, 'ttl': ttl, 'error': None}

    try:
        if semaphore is not None:
            async with semaphore:
                return await _do()
        return await _do()
    except Exception as exc:
        status, msg = classify_dns_error(exc)
        return {'status': status, 'records': [], 'ttl': None, 'error': msg}


# ── Kayıt alan adı (kaba eTLD+1) ─────────────────────────────────────────────
#
# Neden gerekli: destek çağrıları neredeyse her zaman "www.musteri.com" diye
# gelir. Alt alan adını apex gibi sorgulamak yanlış alarm üretir — www'nin
# kendi NS'i, WHOIS kaydı, SPF/DMARC'ı YOKTUR ve olmaması normaldir. Ölçüldü:
# www.wikipedia.org "3 başlıkta sorun" derken wikipedia.org "1 sorun" diyordu.
#
# Kayıt/e-posta politikası apex'e, sertifika ve HTTP ise TAM HOSTA aittir;
# çağıran taraf hangisini kullanacağına buna göre karar verir.
#
# Tam Public Suffix List taşınmıyor — listeyi güncel tutmanın bakım maliyeti
# bu araca değmez. Türkiye'de ve genelde yaygın iki seviyeli uzantılar elle
# listelendi; kaçırılan bir uzantıda sonuç "bir seviye fazla geniş" olur,
# sessizce yanlış olmaz.
_IKINCI_SEVIYE = {
    "com", "net", "org", "gov", "edu", "co", "biz", "info", "name",
    "tv", "web", "gen", "k12", "av", "bel", "pol", "tsk", "bbs", "nom",
    "ac", "sch", "mil", "int",
}


def kayit_alan_adi(host: str) -> str:
    """`www.ornek.com.tr` → `ornek.com.tr`, `ornek.com` → `ornek.com`."""
    parcalar = (host or "").lower().strip(".").split(".")
    if len(parcalar) <= 2:
        return ".".join(parcalar)
    # İki seviyeli uzantılar (com.tr, co.uk, gen.tr) YALNIZCA ülke kodlu
    # TLD'lerde vardır. Bu koşul yokken `www.name.com` ve `www.info.com`
    # "name.com"/"info.com" yerine olduğu gibi dönüyordu; Hızlı Kontrol
    # WHOIS'i alt alan adına sorup "Kayıtlı değil" diyordu.
    if (len(parcalar[-1]) == 2 and parcalar[-2] in _IKINCI_SEVIYE
            and len(parcalar) >= 3):
        return ".".join(parcalar[-3:])
    return ".".join(parcalar[-2:])
