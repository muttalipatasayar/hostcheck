"""Yanlış teşhisler, 2. tur (22 Ara 2026 incelemesi, 3b).

Her test, eski kodun SESSİZCE YANLIŞ verdiği bir cevabı sabitler:

* DNS Yayılma: referans "çoğunluk"tu — kayıt yeni değişince yeni IP'yi gören
  resolver'lar "eski önbellek" sayılıyordu; ulaşılamayan resolver yüzdeyi
  düşürdüğü için araç hiçbir alan adında "tamamlandı" diyemiyordu; her yerde
  NoAnswer "ad sunucuları yanıt vermiyor" hatasıydı; CDN "yayılma sürüyor".
* DNSSEC: DS/DNSKEY/RRSIG'den biri varsa "etkin" — kırık zincir (site
  doğrulayan resolver'larda kapalı) "etkin" görünüyordu.
* Mail Sağlığı: DNS zaman aşımı = "MX/SPF/DMARC yok"; TXT parçaları boşlukla;
  SPF redirect= "politika yok"; Ed25519 DKIM "güvenlik riski".
* Hata analizi: platform yok sayılıyordu (nginx'teki 403'e IIS adımları).

Ağ gerektirenler `network` ile işaretli; geri kalanı tamamen ağsız.
"""
import asyncio
import base64
import time

import dns.dnssec
import dns.flags
import dns.message
import dns.name
import dns.rcode
import dns.rdata
import dns.rdataclass
import dns.rdatatype
import dns.resolver
import dns.rrset
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

import dns_core
from error_analysis import analyze_error, sunucu_platformu
from mail_analysis import parse_dkim, parse_spf
from routers import dns_propagation as dp


# ── DNS Yayılma — saf değerlendirme ──────────────────────────────────────────

def _r(ad, durum="found", kayitlar=(), ttl=300, hata=None):
    return {"status": durum, "records": list(kayitlar), "ttl": ttl if durum == "found" else None,
            "error": hata, "latency_ms": 1.0,
            "resolver": {"name": ad, "ip": "192.0.2.1", "location": "x"}}


def _yetkili(kayitlar, durum="found", kumeler=None):
    return {"status": durum, "records": list(kayitlar), "ns": "ns1.ornek.com",
            "kumeler": kumeler or [list(kayitlar)]}


def test_ulasilamayan_resolver_yayilmayi_eksik_gostermez():
    """Superonline bu ağdan hiç yanıt vermiyor: eskiden HER alan adı %92'de takılıyordu."""
    raw = [_r(f"r{i}", kayitlar=["1.1.1.1"]) for i in range(12)]
    raw.append(_r("Superonline", "timeout", hata="DNS sorgusu zaman aşımına uğradı"))
    s = dp.degerlendir("ornek.com", "A", raw, _yetkili(["1.1.1.1"]))
    assert s.overall == "healthy"
    assert s.propagated_pct == 100
    assert next(r for r in s.results if r.name == "Superonline").neden == "ulasilamadi"


def test_kayit_yeni_degisince_guncel_olanlar_eski_sayilmaz():
    """Çoğunluk ESKİ IP'yi tutarken referans çoğunluk olunca sonuç tersine dönüyordu."""
    raw = [_r(f"eski{i}", kayitlar=["10.9.9.9".replace("10.", "198.")], ttl=1800) for i in range(9)]
    raw += [_r(f"yeni{i}", kayitlar=["203.0.113.7"]) for i in range(3)]
    s = dp.degerlendir("ornek.com", "A", raw, _yetkili(["203.0.113.7"]))
    assert s.overall == "warning"
    assert all(r.status == "healthy" for r in s.results if r.name.startswith("yeni"))
    assert all(r.neden == "eski" for r in s.results if r.name.startswith("eski"))
    assert s.consensus == ["203.0.113.7"]
    assert s.propagated_pct == 25
    assert "30 dk" in s.summary                     # kalan önbellek süresi söylenir


def test_her_yerde_kayit_tanimsizsa_hata_degil_bilgi():
    """AAAA'sı olmayan alan adı: eskiden 'ad sunucuları yanıt vermiyor' hatası."""
    raw = [_r(f"r{i}", "no_answer", hata="Bu kayıt tipi için yanıt yok") for i in range(13)]
    s = dp.degerlendir("ornek.com", "AAAA", raw, _yetkili([], "no_answer"))
    assert s.overall == "info"
    assert "tanımlı değil" in s.summary
    assert s.error_analysis is None or "NS" not in s.error_analysis.title


def test_yetkiliye_ulasilamasa_da_noanswer_hata_degil():
    raw = [_r(f"r{i}", "no_answer", hata="yok") for i in range(13)]
    s = dp.degerlendir("ornek.com", "AAAA", raw, None)
    assert s.overall == "info"


def test_cdn_cografi_yanit_yayilma_sorunu_sayilmaz():
    raw = [_r(f"r{i}", kayitlar=[f"2001:db8::{i}"]) for i in range(12)]
    s = dp.degerlendir("ornek.com", "AAAA", raw, _yetkili(["2001:db8::0"]))
    assert s.overall == "info"
    assert s.propagated_pct is None
    assert "coğrafi" in s.summary.lower()


def test_donusumlu_yetkili_yanit_eski_sayilmaz():
    """www.github.com her sorguda .3 ya da .4 döndürüyor (ölçüldü)."""
    raw = [_r(f"r{i}", kayitlar=["140.82.121.3" if i % 2 else "140.82.121.4"]) for i in range(12)]
    s = dp.degerlendir("www.github.com", "A", raw,
                       _yetkili(["140.82.121.3"], kumeler=[["140.82.121.3"], ["140.82.121.4"]]))
    assert s.overall == "healthy", s.summary
    assert s.propagated_pct == 100


def test_servfail_ulasilamadi_degil_sorundur():
    raw = [_r(f"r{i}", kayitlar=["1.1.1.1"]) for i in range(6)]
    raw += [_r(f"s{i}", "servfail", hata="SERVFAIL") for i in range(6)]
    s = dp.degerlendir("ornek.com", "A", raw, None)
    assert s.overall == "warning"
    assert all(r.neden == "servfail" and r.status == "warning"
               for r in s.results if r.name.startswith("s"))
    assert "SERVFAIL" in s.summary


def test_yeni_eklenen_kaydin_yoklugu_onbellekte():
    raw = [_r(f"r{i}", kayitlar=["1.1.1.1"]) for i in range(10)]
    raw += [_r(f"n{i}", "nxdomain", hata="NXDOMAIN") for i in range(3)]
    s = dp.degerlendir("yeni.ornek.com", "A", raw, _yetkili(["1.1.1.1"]))
    assert s.overall == "warning"
    assert all(r.neden == "negatif_onbellek" for r in s.results if r.name.startswith("n"))


def test_yetkili_ad_sunucusu_ic_aga_sorgulanmaz(monkeypatch):
    """NS IP'leri DNS yanıtından gelir — alan adı sahibi 10.x / 127.x verebilir."""
    gonderilen = []

    class Cevap(list):
        pass

    class Ns:
        target = dns.name.from_text("ns1.saldirgan.com.")

    class SahteResolver:
        async def resolve(self, ad, tip):
            if tip == "NS":
                return [Ns()]
            return [type("A", (), {"address": ip}) for ip in ("10.0.0.53", "127.0.0.1")]

    async def zone_for_name(ad, resolver=None):
        return dns.name.from_text("saldirgan.com.")

    async def udp(q, ip, timeout=None):
        gonderilen.append(ip)
        raise OSError("gönderilmemeliydi")

    monkeypatch.setattr(dp, "make_async_resolver", lambda timeout=None: SahteResolver())
    monkeypatch.setattr(dp.dns.asyncresolver, "zone_for_name", zone_for_name)
    monkeypatch.setattr(dp.dns.asyncquery, "udp", udp)
    assert asyncio.run(dp._yetkili_yanit("saldirgan.com", "A")) is None
    assert gonderilen == []


# ── dns_core ─────────────────────────────────────────────────────────────────

def _noservers(rcode):
    q = dns.message.make_query("ornek.com", "A")
    yanit = dns.message.make_response(q)
    yanit.set_rcode(rcode)
    return dns.resolver.NoNameservers(request=q, errors=[("Do53:1.1.1.1@53", False, 53,
                                                           dns.rcode.to_text(rcode), yanit)])


def test_servfail_ve_refused_ayrilir():
    """SERVFAIL = alan adı çözülemiyor (gerçek sorun); REFUSED = resolver bize kapalı."""
    assert dns_core.classify_dns_error(_noservers(dns.rcode.SERVFAIL))[0] == "servfail"
    assert dns_core.classify_dns_error(_noservers(dns.rcode.REFUSED))[0] == "refused"


def test_txt_parcalari_bosluksuz_birlesir():
    rd = dns.rdata.from_text("IN", "TXT", '"v=spf1 include:_spf.mailgun.o" "rg ~all"')
    assert dns_core.txt_birlestir(rd) == "v=spf1 include:_spf.mailgun.org ~all"
    assert dns_core._format_rdata(rd, "TXT") == "v=spf1 include:_spf.mailgun.org ~all"


# ── SPF / DKIM ayrıştırma ────────────────────────────────────────────────────

@pytest.mark.parametrize("kayit,politika", [
    ("v=spf1 a:mail.firewall ~all", "~all"),       # 'firewall' 'all' ile bitiyor
    ("v=spf1 a:mail.firewall", None),
    ("v=spf1 mx -ALL", "-all"),
    ("v=spf1 mx all", "+all"),                      # niteleyicisiz = Pass
])
def test_spf_politika_jetonu(kayit, politika):
    assert parse_spf(kayit)["policy"] == politika


def test_spf_redirect_buyuk_harf():
    assert parse_spf("v=spf1 Redirect=_spf.ornek.com")["redirects"] == ["_spf.ornek.com"]


def _spki_b64(anahtar):
    return base64.b64encode(anahtar.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()


@pytest.mark.parametrize("bit", [1024, 2048])
def test_dkim_rsa_boyu_anahtardan_okunur(bit):
    """Eski tahmin SPKI sarmalayıcısını da sayıyordu: 1024 → ~1296, 2048 → ~2352."""
    k = rsa.generate_private_key(public_exponent=65537, key_size=bit).public_key()
    b64 = _spki_b64(k)
    # DNS'te 255'lik parçalara bölünüp boşlukla yazılmış gibi
    bolunmus = " ".join(b64[i:i + 100] for i in range(0, len(b64), 100))
    p = parse_dkim(f"v=DKIM1; k=rsa; p={bolunmus}")
    assert p["key_bits"] == bit and p["anahtar_cozuldu"]


def test_dkim_ed25519_kucuk_anahtar_sayilmaz():
    ham = ed25519.Ed25519PrivateKey.generate().public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    p = parse_dkim(f"v=DKIM1; k=ed25519; p={base64.b64encode(ham).decode()}")
    assert p["ed25519"] and p["anahtar_cozuldu"] and p["key_bits"] == 256


def test_dkim_bozuk_anahtar_fark_edilir():
    assert not parse_dkim("v=DKIM1; k=rsa; p=QUJDREVGRw==")["anahtar_cozuldu"]


# ── Mail Sağlığı uç noktası (DNS taklit) ─────────────────────────────────────

class _Kayit:
    def __init__(self, value, priority=None):
        self.value, self.priority = value, priority


@pytest.fixture
def sahte_dns(monkeypatch):
    """{(ad, tip): sonuç}. sonuç: liste | 'nxdomain' | 'no_answer' | 'timeout'."""
    from routers import mail_health as mh
    tablo = {}

    async def run_query(ad, tip):
        v = tablo.get((ad, tip), "no_answer")
        if v == "nxdomain":
            raise dns.resolver.NXDOMAIN()
        if v == "no_answer":
            raise dns.resolver.NoAnswer()
        if v == "timeout":
            raise dns.resolver.LifetimeTimeout(timeout=5.0, errors=[])
        return [_Kayit(x, p) for x, p in v], 1.0

    async def resolve_async(ad, tip, **_):
        v = tablo.get((ad, tip), "no_answer")
        if isinstance(v, str):
            return {"status": v, "records": [], "ttl": None, "error": v}
        return {"status": "found", "records": [x for x, _ in v], "ttl": 60, "error": None}

    async def dkim_yok(domain):
        return None

    async def bos(*a, **k):
        return None

    monkeypatch.setattr(mh, "_run_query", run_query)
    monkeypatch.setattr(dns_core, "resolve_async", resolve_async)
    monkeypatch.setattr(mh, "_dkim_auto_discover", dkim_yok)
    monkeypatch.setattr(mh, "_get_egress_ip", bos)
    monkeypatch.setattr(mh, "_smtp_banner", bos)
    return tablo


def _satir(yanit, etiket):
    return next(c for c in yanit["checks"] if c["label"] == etiket)


def test_mx_zaman_asimi_mx_yok_denmez(istemci, sahte_dns):
    sahte_dns[("ornek.com", "MX")] = "timeout"
    sahte_dns[("ornek.com", "TXT")] = "timeout"
    sahte_dns[("_dmarc.ornek.com", "TXT")] = "timeout"
    y = istemci.post("/api/mail-health/check", json={"domain": "ornek.com"}).json()
    for etiket in ("MX Kayıtları", "SPF", "DMARC"):
        s = _satir(y, etiket)
        assert s["status"] == "info" and s["max_score"] == 0, (etiket, s)
    assert y["overall"] != "error"
    assert "Doğrulanamayan" in y["summary"]


def test_gercekten_mx_yoksa_hata(istemci, sahte_dns):
    y = istemci.post("/api/mail-health/check", json={"domain": "ornek.com"}).json()
    assert _satir(y, "MX Kayıtları")["status"] == "error"


def test_null_mx_eposta_kullanmayan_alan_adi(istemci, sahte_dns):
    sahte_dns[("ornek.com", "MX")] = [(".", 0)]
    sahte_dns[("ornek.com", "TXT")] = [("v=spf1 -all", None)]
    sahte_dns[("_dmarc.ornek.com", "TXT")] = [("v=DMARC1; p=reject", None)]
    y = istemci.post("/api/mail-health/check", json={"domain": "ornek.com"}).json()
    assert _satir(y, "MX Kayıtları")["value"].startswith("Null MX")
    assert y["overall"] == "healthy"
    assert "Null MX" in y["summary"]


def test_spf_redirect_izlenir(istemci, sahte_dns):
    sahte_dns[("ornek.com", "MX")] = [("mx.ornek.com", 10)]
    sahte_dns[("ornek.com", "TXT")] = [("v=spf1 redirect=_spf.saglayici.com", None)]
    sahte_dns[("_spf.saglayici.com", "TXT")] = [("v=spf1 ip4:192.0.2.0/24 -all", None)]
    s = _satir(istemci.post("/api/mail-health/check", json={"domain": "ornek.com"}).json(), "SPF")
    assert s["status"] == "healthy" and s["score"] == 20, s
    assert "_spf.saglayici.com" in s["detail"]


def test_spf_redirect_hedefi_yoksa_permerror(istemci, sahte_dns):
    sahte_dns[("ornek.com", "TXT")] = [("v=spf1 redirect=_spf.yok.com", None)]
    s = _satir(istemci.post("/api/mail-health/check", json={"domain": "ornek.com"}).json(), "SPF")
    assert s["status"] == "error" and "PermError" in s["detail"]


def test_birden_fazla_dmarc_uyari(istemci, sahte_dns):
    sahte_dns[("_dmarc.ornek.com", "TXT")] = [("v=DMARC1; p=reject", None),
                                              ("v=DMARC1; p=none", None)]
    s = _satir(istemci.post("/api/mail-health/check", json={"domain": "ornek.com"}).json(), "DMARC")
    assert s["status"] == "warning" and s["score"] == 0


def test_mx_ip_cozulemezse_ptr_bakilamadi(istemci, sahte_dns):
    sahte_dns[("ornek.com", "MX")] = [("mx.ornek.com", 10)]
    sahte_dns[("mx.ornek.com", "A")] = "timeout"
    s = _satir(istemci.post("/api/mail-health/check", json={"domain": "ornek.com"}).json(),
               "PTR (Ters DNS)")
    assert s["status"] == "info" and s["max_score"] == 0


# ── DNSSEC ───────────────────────────────────────────────────────────────────

BOLGE = dns.name.from_text("ornek.com.")


def _anahtar():
    ozel = ec.generate_private_key(ec.SECP256R1())
    return ozel, dns.dnssec.make_dnskey(ozel.public_key(), dns.dnssec.Algorithm.ECDSAP256SHA256,
                                        flags=257)


def _rrset(tip, *rdatalar, ttl=300):
    rr = dns.rrset.RRset(BOLGE, dns.rdataclass.IN, dns.rdatatype.from_text(tip))
    for rd in rdatalar:
        rr.add(rd, ttl)
    return rr


class _Cevap:
    def __init__(self, rrset=None, ek=(), ad=False):
        self.rrset = rrset
        self.response = dns.message.Message()
        # Bölüm elle atanınca dnspython'un rrset dizini boş kalır ve
        # find_rrset doğrusal aramaya düşmez — dizin kapatılır.
        self.response.index = None
        if ad:
            self.response.flags |= dns.flags.AD
        self.response.answer = ([rrset] if rrset is not None else []) + list(ek)


@pytest.fixture
def sahte_dnssec(monkeypatch):
    """Sahte veriyle dnssec_analizi. `ayar`: ds, dnskey, rrsig, dogrulama."""
    from routers import dns_toolbox as tb
    ayar = {"nxdomain": False, "ds": None, "dnskey": None, "rrsig": None, "dogrulama": "insecure"}

    class Ham:
        def resolve(self, ad, tip, raise_on_no_answer=True):
            # Yalnızca sorulan ADIN kendisi yok; üst bölge (gerçekteki `com`)
            # var ve sağlam imzalı — zone_for_name oraya tırmanır.
            if ayar["nxdomain"] and str(ad).rstrip(".") == ayar["nxdomain"]:
                raise dns.resolver.NXDOMAIN()
            if tip == "DS":
                return _Cevap(ayar["ds"])
            if tip == "DNSKEY":
                return _Cevap(ayar["dnskey"])
            soa = _rrset("SOA", dns.rdata.from_text("IN", "SOA", "ns. h. 1 2 3 4 5"))
            return _Cevap(soa, ek=[ayar["rrsig"]] if ayar["rrsig"] is not None else [])

    class Dogrulayan:
        def resolve(self, ad, tip):
            if ayar["dogrulama"] == "servfail":
                raise _noservers(dns.rcode.SERVFAIL)
            return _Cevap(ad=ayar["dogrulama"] == "ad")

    monkeypatch.setattr(tb, "_dnssec_resolver", lambda cd: Ham() if cd else Dogrulayan())
    monkeypatch.setattr(dns.resolver, "zone_for_name", lambda d, resolver=None: BOLGE)
    return ayar


def _rrsig(ozel, dnskey, sure_gecti=False):
    soa = _rrset("SOA", dns.rdata.from_text("IN", "SOA", "ns. h. 1 2 3 4 5"))
    simdi = time.time()
    imza = dns.dnssec.sign(soa, ozel, BOLGE, dnskey,
                           inception=simdi - 7200,
                           expiration=simdi - 3600 if sure_gecti else simdi + 86400)
    rr = dns.rrset.RRset(BOLGE, dns.rdataclass.IN, dns.rdatatype.RRSIG, dns.rdatatype.SOA)
    rr.add(imza, 300)
    return rr


def test_dnssec_ds_uyusmuyorsa_kirik_etkin_denmez(sahte_dnssec):
    from routers.dns_toolbox import dnssec_analizi
    ozel, k = _anahtar()
    _, baska = _anahtar()
    sahte_dnssec.update(ds=_rrset("DS", dns.dnssec.make_ds(BOLGE, baska, "SHA256")),
                        dnskey=_rrset("DNSKEY", k), rrsig=_rrsig(ozel, k), dogrulama="servfail")
    s = dnssec_analizi("ornek.com")
    assert s["durum"] == "kirik"
    assert "eşleşmiyor" in s["analiz"][0]


def test_dnssec_ds_var_dnskey_yok_kirik(sahte_dnssec):
    """Eski kod: DS ✅ → 'DNSSEC etkin'. Gerçekte doğrulayan resolver'lar SERVFAIL."""
    from routers.dns_toolbox import dnssec_analizi
    _, k = _anahtar()
    sahte_dnssec.update(ds=_rrset("DS", dns.dnssec.make_ds(BOLGE, k, "SHA256")),
                        dogrulama=None)
    assert dnssec_analizi("ornek.com")["durum"] == "kirik"


def test_dnssec_suresi_dolmus_imza_kirik(sahte_dnssec):
    from routers.dns_toolbox import dnssec_analizi
    ozel, k = _anahtar()
    sahte_dnssec.update(ds=_rrset("DS", dns.dnssec.make_ds(BOLGE, k, "SHA256")),
                        dnskey=_rrset("DNSKEY", k), rrsig=_rrsig(ozel, k, sure_gecti=True))
    s = dnssec_analizi("ornek.com")
    assert s["durum"] == "kirik" and "süresi dolmuş" in s["analiz"][0]


def test_dnssec_saglam_zincir(sahte_dnssec):
    from routers.dns_toolbox import dnssec_analizi
    ozel, k = _anahtar()
    sahte_dnssec.update(ds=_rrset("DS", dns.dnssec.make_ds(BOLGE, k, "SHA256")),
                        dnskey=_rrset("DNSKEY", k), rrsig=_rrsig(ozel, k), dogrulama="ad")
    assert dnssec_analizi("ornek.com")["durum"] == "dogrulaniyor"


def test_dnssec_imzali_ama_ds_yok_etkin_degil(sahte_dnssec):
    from routers.dns_toolbox import dnssec_analizi
    ozel, k = _anahtar()
    sahte_dnssec.update(dnskey=_rrset("DNSKEY", k), rrsig=_rrsig(ozel, k))
    assert dnssec_analizi("ornek.com")["durum"] == "zincir_yok"


def test_dnssec_olmayan_alan_adi_ust_bolgeyi_incelemez(sahte_dnssec):
    from routers.dns_toolbox import dnssec_analizi
    ozel, k = _anahtar()
    sahte_dnssec.update(nxdomain="yok-boyle-bir-sey.com",
                        ds=_rrset("DS", dns.dnssec.make_ds(BOLGE, k, "SHA256")),
                        dnskey=_rrset("DNSKEY", k), rrsig=_rrsig(ozel, k), dogrulama="ad")
    s = dnssec_analizi("yok-boyle-bir-sey.com")
    assert s["durum"] == "kapali" and "bulunamadı" in s["mesaj"]


@pytest.mark.network
def test_dnssec_canli_kirik_alan_adi():
    """dnssec-failed.org bilerek kırık tutulan bir test alan adıdır."""
    from routers.dns_toolbox import dnssec_analizi
    assert dnssec_analizi("dnssec-failed.org")["durum"] == "kirik"


# ── Hata analizi: platform ───────────────────────────────────────────────────

@pytest.mark.parametrize("basliklar,platform", [
    ({"server": "nginx/1.24"}, "Linux"),
    ({"server": "Microsoft-IIS/10.0"}, "Windows/IIS"),
    ({"server": "cloudflare", "x-powered-by": "PHP/8.2"}, "Linux"),
    ({"server": "cloudflare", "x-powered-by": "ASP.NET"}, "Windows/IIS"),
    ({"server": "cloudflare"}, None),
])
def test_sunucu_platformu(basliklar, platform):
    assert sunucu_platformu(basliklar) == platform


def test_nginx_403_icin_iis_adimlari_verilmez():
    assert analyze_error(403, "Linux")["platform"] == "Linux"
    assert analyze_error(403, "Windows/IIS")["platform"] == "Windows/IIS"
    assert analyze_error(403, None) is None


def test_hizli_kontrol_analizi_platforma_gore_secer(istemci, monkeypatch):
    from routers import quick_check as qc
    from routers.quick_check import CheckItem

    async def tamam(domain):
        return CheckItem(label="x", status="healthy", value="ok")

    for ad in ("do_whois", "do_dns_ns", "do_dns_a", "do_dns_mx", "do_ssl"):
        monkeypatch.setattr(qc, ad, tamam)

    async def http_(domain):
        return CheckItem(label="HTTP Erişim", status="warning", value="403",
                         sunucu="Linux"), 403

    async def coz(host, port=0):
        return ["192.0.2.1"]

    monkeypatch.setattr(qc, "do_http", http_)
    monkeypatch.setattr(qc, "resolve_public_ips_async", coz)
    y = istemci.post("/api/quick-check/", json={"domain": "ornek.com"}).json()
    assert y["error_analysis"]["platform"] == "Linux"


def test_dnssec_kelepcesi_thread_bitene_kadar_tutulur(monkeypatch):
    """Yanıtsız ad sunuculu alan adı: analiz thread'i zaman aşımından sonra da
    sürer. Kelepçe orada bırakılsaydı dakikada 30 istek _DNS_EXECUTOR'ı
    doldurur, DKIM keşfi zaman aşımına düşüp "kayıt yok" derdi."""
    import threading
    from fastapi import HTTPException
    from routers import dns_toolbox as tb

    serbest = threading.Event()
    baslayan = []

    def takilan(domain):
        baslayan.append(domain)
        serbest.wait(5)
        return {"durum": "kapali", "mesaj": "", "analiz": [], "kayitlar": [], "bolge": domain, "ms": 1}

    monkeypatch.setattr(tb, "dnssec_analizi", takilan)
    monkeypatch.setattr(tb, "_DNSSEC_SURESI", 0.2)
    monkeypatch.setattr(tb, "_DNSSEC_KELEPCE", asyncio.Semaphore(2))
    monkeypatch.setattr(tb, "_dnssec_bekleyen", 0)
    istek = tb.DNSQueryRequest(domain="ornek.com", record_type="DNSSEC")

    async def senaryo():
        sorgu = tb.dns_query.__wrapped__
        ilk = await asyncio.gather(sorgu(None, istek), sorgu(None, istek))
        assert all(r.status == "error" for r in ilk)            # zaman aşımı → doğrulanamadı
        ucuncu = asyncio.ensure_future(sorgu(None, istek))
        await asyncio.sleep(0.3)
        assert len(baslayan) == 2, "takılı thread'ler sürerken yeni analiz başladı"
        # Kuyruk tavanı: bekleyen istekler sınırı aşınca hızlı ve açık 503
        bekleyenler = [asyncio.ensure_future(sorgu(None, istek)) for _ in range(3)]
        await asyncio.sleep(0.05)
        with pytest.raises(HTTPException) as e:
            await sorgu(None, istek)
        assert e.value.status_code == 503
        serbest.set()
        await asyncio.gather(ucuncu, *bekleyenler, return_exceptions=True)

    asyncio.run(senaryo())
