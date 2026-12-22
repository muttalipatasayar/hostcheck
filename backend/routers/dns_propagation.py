"""DNS yayılma kontrolü — bir kaydın dünyadaki resolver'larda görünürlüğü.

Asıl değer TR resolver'ları (Türk Telekom, Superonline): destek çağrılarının
çoğu "müşterinin evinden site açılmıyor" şeklindedir ve global resolver'lar
yayılmış görünürken TR ISP önbelleği eski kaydı tutuyor olabilir.

Sorgular async resolver ile çıkar (dns_core.resolve_async) — 13 eşzamanlı
sorgu thread havuzunu doldurmaz, Hızlı Kontrol/DNS Toolbox bloklanmaz.
"""
import asyncio
import time
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

import dns.asyncquery
import dns.asyncresolver
import dns.flags
import dns.message
import dns.name
import dns.rcode
import dns.rdataclass
import dns.rdatatype

from dns_core import _format_rdata, make_async_resolver, resolve_async
from error_analysis import get_error_by_key
from net_validation import is_public_ip, kendi_ip_portu_yasak
from rate_limiter import limiter
from routers.quick_check import ErrorAnalysis, validate_domain

router = APIRouter(prefix="/api/dns-propagation", tags=["dns-propagation"])

QUERY_TIMEOUT = 5.0    # resolver başına; 13 sorgu paralel gittiğinden toplam <12s
MAX_CONCURRENCY = 10   # nazik davran: aynı anda en fazla 10 sorgu (istek başına)
# Not: Semaphore modül seviyesinde OLUŞTURULMAZ — ilk kullanıldığı event
# loop'a bağlanır ve başka loop'tan kullanımda patlar. İstek başına oluşturulur.

# 13 resolver — TR olanlar işin asıl değeri
RESOLVERS = [
    {"name": "Türk Telekom",  "ip": "195.175.39.39",  "location": "Türkiye"},
    {"name": "Superonline",   "ip": "195.114.66.100", "location": "Türkiye"},
    {"name": "Google",        "ip": "8.8.8.8",        "location": "Global"},
    {"name": "Cloudflare",    "ip": "1.1.1.1",        "location": "Global"},
    {"name": "Quad9",         "ip": "9.9.9.9",        "location": "İsviçre"},
    {"name": "OpenDNS",       "ip": "208.67.222.222", "location": "ABD"},
    {"name": "AdGuard",       "ip": "94.140.14.14",   "location": "Kıbrıs"},
    {"name": "CleanBrowsing", "ip": "185.228.168.9",  "location": "ABD"},
    {"name": "Level3",        "ip": "4.2.2.1",        "location": "ABD"},
    {"name": "Neustar",       "ip": "64.6.64.6",      "location": "ABD"},
    {"name": "Comodo",        "ip": "8.26.56.26",     "location": "ABD"},
    {"name": "DNS.WATCH",     "ip": "84.200.69.80",   "location": "Almanya"},
    {"name": "Yandex",        "ip": "77.88.8.8",      "location": "Rusya"},
]

SUPPORTED_TYPES = {"A", "AAAA", "CNAME", "MX", "NS", "TXT"}


class PropagationRequest(BaseModel):
    domain: str
    record_type: str = "A"


class ResolverResult(BaseModel):
    name: str
    ip: str
    location: str
    status: str                     # healthy | warning | error | info
    records: list[str] = []
    ttl: Optional[int] = None
    latency_ms: Optional[float] = None
    detail: Optional[str] = None
    # Makinece okunur alt neden — aynı durum birden çok anlam taşır (info =
    # kayıt yok / ulaşılamadı / coğrafi yanıt). Arayüz rozeti buna göre seçer.
    # guncel | eski | negatif_onbellek | servfail | cografi | kayit_yok | ulasilamadi
    neden: Optional[str] = None


class PropagationResponse(BaseModel):
    domain: str
    record_type: str
    results: list[ResolverResult]
    consensus: list[str]            # referans kayıt kümesi (bkz. `referans`)
    # Referans nereden: 'yetkili' = alan adının kendi ad sunucusu (doğru
    # cevap), 'cogunluk' = yetkiliye ulaşılamadı, resolver çoğunluğu, 'yok'.
    referans: str = "yok"
    yetkili_ns: Optional[str] = None
    # Referansı gören resolver yüzdesi — YANIT VEREN resolver'lar üzerinden.
    # Coğrafi/CDN DNS'te anlamsızdır → None.
    propagated_pct: Optional[int]
    overall: str                    # healthy | warning | error | info
    summary: str
    error_analysis: Optional[ErrorAnalysis] = None


async def _query_one(resolver: dict, domain: str, rtype: str, sem: asyncio.Semaphore) -> dict:
    start = time.monotonic()
    res = await resolve_async(
        domain, rtype,
        nameservers=[resolver["ip"]], timeout=QUERY_TIMEOUT, semaphore=sem,
    )
    res["latency_ms"] = round((time.monotonic() - start) * 1000, 1)
    res["resolver"] = resolver
    return res


# ── Referans: yetkili ad sunucusunun ŞU ANKİ yanıtı ──────────────────────────
#
# Eskiden referans resolver'ların ÇOĞUNLUĞUYDU. Aracın asıl kullanımında bu
# tersine döner: kayıt yeni değiştirildiğinde resolver'ların çoğu ESKİ IP'yi
# önbellekte tutar, çoğunluk eski IP olur ve yeni IP'yi gören resolver'lar
# "eski önbellek" diye işaretlenirdi. Doğru cevabı yalnızca alan adının kendi
# ad sunucusu bilir; ona özyinelemesiz (RD=0) sorulur, AA bayrağı aranır.
#
# Ad sunucusu IP'leri DNS yanıtından gelir — alan adının sahibi belirler.
# `ns1.saldirgan.com A 10.0.0.5` ile panel iç ağa UDP/53 gönderip yanıtı
# ekrana basmasın diye her IP genel adres kapısından geçer (CLAUDE.md:
# DNS yanıtından türeyen hedef kullanıcı girdisidir).
YETKILI_SURE = 8.0
_CNAME_SINIRI = 4
# Yetkili sunucu her sorguda farklı küme verebilir (dönüşümlü / round-robin:
# www.github.com her sorguda .3 ya da .4 döndürüyor — ölçüldü). Tek örnekle
# diğerini gören resolver'lar "eski önbellek" sayılıyordu. Birkaç örnek alınır.
_YETKILI_ORNEK = 4


async def _yetkili_yanit(domain: str, rtype: str) -> Optional[dict]:
    """{'status': found|nxdomain|no_answer, 'records': [...], 'kumeler':
    [[...], ...], 'ns': ad} ya da None (yetkili sunucuya ulaşılamadı / yanıt
    yetkili değil). `kumeler`: örneklerde görülen bütün kayıt kümeleri."""
    r = make_async_resolver(timeout=4.0)
    ad = dns.name.from_text(domain)
    tip = dns.rdatatype.from_text(rtype)
    for _ in range(_CNAME_SINIRI):
        try:
            zone = await dns.asyncresolver.zone_for_name(ad, resolver=r)
            ns_adlari = sorted(str(x.target) for x in await r.resolve(zone, "NS"))[:4]
        except Exception:
            return None
        yanit = None
        for ns_adi in ns_adlari:
            try:
                ipler = [a.address for a in await r.resolve(ns_adi, "A")][:2]
            except Exception:
                continue
            for ip in ipler:
                if not is_public_ip(ip) or kendi_ip_portu_yasak(ip, 53):
                    continue
                q = dns.message.make_query(ad, tip)
                q.flags &= ~dns.flags.RD
                try:
                    y = await dns.asyncquery.udp(q, ip, timeout=2.0)
                    if y.flags & dns.flags.TC:
                        y = await dns.asyncquery.tcp(q, ip, timeout=3.0)
                except Exception:
                    continue
                if y.flags & dns.flags.AA:          # lame delegasyon değil
                    yanit = (y, ns_adi.rstrip("."), ip, q)
                    break
            if yanit:
                break
        if yanit is None:
            return None
        y, ns_adi, ns_ip, q = yanit
        if y.rcode() == dns.rcode.NXDOMAIN:
            return {"status": "nxdomain", "records": [], "ns": ns_adi}
        if y.rcode() != dns.rcode.NOERROR:
            return None
        try:
            rr = y.find_rrset(y.answer, ad, dns.rdataclass.IN, tip)
        except KeyError:
            rr = None
        if rr is not None:
            ilk = sorted(_format_rdata(x, rtype) for x in rr)
            kumeler = [ilk]
            for _ in range(_YETKILI_ORNEK - 1):
                try:
                    ek = await dns.asyncquery.udp(q, ns_ip, timeout=2.0)
                    k = sorted(_format_rdata(x, rtype)
                               for x in ek.find_rrset(ek.answer, ad, dns.rdataclass.IN, tip))
                except Exception:
                    continue
                if k not in kumeler:
                    kumeler.append(k)
            return {"status": "found", "ns": ns_adi, "records": ilk, "kumeler": kumeler}
        try:
            cname = y.find_rrset(y.answer, ad, dns.rdataclass.IN, dns.rdatatype.CNAME)
        except KeyError:
            return {"status": "no_answer", "records": [], "ns": ns_adi}
        if rtype == "CNAME":
            return {"status": "found", "ns": ns_adi,
                    "records": sorted(_format_rdata(x, rtype) for x in cname)}
        ad = cname[0].target            # zincir: hedef başka bir zonda olabilir
    return None


def _sure_metni(sn: Optional[int]) -> str:
    if sn is None:
        return "TTL dolunca"
    if sn < 90:
        return f"~{sn} sn içinde"
    if sn < 5400:
        return f"~{round(sn / 60)} dk içinde"
    return f"~{round(sn / 3600)} saat içinde"


_YOK = ("nxdomain", "no_answer")
_ULASILAMADI = ("timeout", "refused", "no_nameservers", "error")


@router.post("/check", response_model=PropagationResponse)
@limiter.limit("15/minute")
async def check_propagation(request: Request, payload: PropagationRequest):
    domain = validate_domain(payload.domain)
    rtype = payload.record_type.strip().upper()
    if rtype not in SUPPORTED_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Desteklenmeyen kayıt tipi: {rtype} (desteklenen: {', '.join(sorted(SUPPORTED_TYPES))})",
        )

    sem = asyncio.Semaphore(MAX_CONCURRENCY)

    async def yetkili():
        try:
            return await asyncio.wait_for(_yetkili_yanit(domain, rtype), YETKILI_SURE)
        except Exception:
            return None

    yetkili_r, *raw = await asyncio.gather(
        yetkili(), *(_query_one(r, domain, rtype, sem) for r in RESOLVERS))
    return degerlendir(domain, rtype, raw, yetkili_r)


def degerlendir(domain: str, rtype: str, raw: list[dict],
                yetkili_r: Optional[dict]) -> PropagationResponse:
    """Saf değerlendirme — ağsız test edilir."""
    found = [r for r in raw if r["status"] == "found"]
    yanit_veren = [r for r in raw if r["status"] not in _ULASILAMADI]
    ulasilamayan = [r for r in raw if r["status"] in _ULASILAMADI]

    # ── Referans ─────────────────────────────────────────────────────────────
    ref_kumeler: list[tuple] = []
    if yetkili_r is not None:
        referans, ref_durum, ref = "yetkili", yetkili_r["status"], yetkili_r["records"]
        ref_kumeler = [tuple(k) for k in yetkili_r.get("kumeler") or [ref]]
    elif found:
        counts: dict[tuple, int] = {}
        for r in found:
            counts[tuple(r["records"])] = counts.get(tuple(r["records"]), 0) + 1
        referans, ref_durum, ref = "cogunluk", "found", list(max(counts, key=counts.get))
    elif yanit_veren:
        durumlar = [r["status"] for r in yanit_veren if r["status"] in _YOK]
        referans = "cogunluk"
        ref_durum = max(set(durumlar), key=durumlar.count) if durumlar else "servfail"
        ref = []
    else:
        referans, ref_durum, ref = "yok", None, []

    # Coğrafi / CDN DNS: referanstan farklı BİRDEN FAZLA küme. Yayılmada tipik
    # olarak iki küme vardır (eski ve yeni); konuma göre yanıt veren DNS'te
    # neredeyse her resolver farklı bir küme görür. Sınır: iki bölgeli
    # coğrafi DNS "eski önbellek" görünebilir — kalan süre bu yüzden yazılır;
    # o süre geçince fark sürüyorsa önbellek değil, coğrafi yanıttır.
    if not ref_kumeler:
        ref_kumeler = [tuple(ref)]
    donusumlu = len(ref_kumeler) > 1
    ref_birlesim = {k for kume in ref_kumeler for k in kume}

    def guncel_mi(kayitlar: list[str]) -> bool:
        if tuple(kayitlar) in ref_kumeler:
            return True
        # Dönüşümlü yanıtta örneklemde görülmemiş bir alt küme de güncel olabilir
        return donusumlu and bool(kayitlar) and set(kayitlar) <= ref_birlesim

    farkli_kumeler = {tuple(r["records"]) for r in found if not guncel_mi(r["records"])}
    cografi = ref_durum == "found" and len(farkli_kumeler) >= 2

    results: list[ResolverResult] = []
    guncel = eski = servfail = 0
    en_uzun_ttl: Optional[int] = None
    for r in raw:
        info = r["resolver"]
        st, detail, neden = "info", None, None
        if r["status"] == "found":
            if ref_durum == "found" and guncel_mi(r["records"]):
                st, guncel, neden = "healthy", guncel + 1, "guncel"
            elif cografi:
                st, neden = "info", "cografi"
                detail = "Bu konumdan farklı adres görünüyor — CDN/coğrafi DNS; yayılma sorunu değil"
            else:
                st, eski, neden = "warning", eski + 1, "eski"
                en_uzun_ttl = max(en_uzun_ttl or 0, r["ttl"] or 0) if r["ttl"] is not None else en_uzun_ttl
                detail = (f"Ad sunucusunun yanıtından farklı. Eski önbellekse {_sure_metni(r['ttl'])} "
                          "yenilenir; sonra da sürüyorsa bu konuma özel (coğrafi) yanıttır"
                          if referans == "yetkili" else
                          "Çoğunluktan farklı yanıt — eski önbellek ya da yayılma sürüyor olabilir")
        elif r["status"] in _YOK:
            if ref_durum in _YOK:
                st, guncel, neden = "info", guncel + 1, "kayit_yok"
                detail = r["error"]
            else:
                st, eski, neden = "warning", eski + 1, "negatif_onbellek"
                detail = (f"{r['error']} — kaydın YOKLUĞU önbellekte (negatif önbellek); "
                          "ad sunucusunda kayıt var")
        elif r["status"] == "servfail":
            st, servfail, neden = "warning", servfail + 1, "servfail"
            detail = ("Bu resolver alan adını çözemedi (SERVFAIL) — kullanıcıları siteye "
                      "ulaşamaz. DNSSEC hatası ya da yanıt vermeyen ad sunucusu olabilir.")
        else:
            st, neden = "info", "ulasilamadi"
            detail = f"Bu ağdan ulaşılamadı — {r['error']}"
        results.append(ResolverResult(
            name=info["name"], ip=info["ip"], location=info["location"],
            status=st, records=r["records"], ttl=r["ttl"],
            latency_ms=r["latency_ms"], detail=detail, neden=neden,
        ))

    pct = None if cografi or not yanit_veren else round(100 * guncel / len(yanit_veren))

    # ── Genel durum + Türkçe özet ────────────────────────────────────────────
    error_analysis = None
    ek = ""
    if ulasilamayan:
        ek = f" ({len(ulasilamayan)} resolver'a bu ağdan ulaşılamadı; hesaba katılmadı.)"
    if referans == "cogunluk":
        ek += " Alan adının ad sunucusuna ulaşılamadı; çoğunluğun yanıtı referans alındı."

    if not yanit_veren:
        overall = "error"
        summary = ("Hiçbir resolver'dan yanıt alınamadı — ad sunucuları yanıt vermiyor ya da "
                   "panelin DNS çıkışı engelli.")
        error_analysis = get_error_by_key("dns_ns")
    elif cografi:
        overall = "info"
        summary = (f"{rtype} yanıtı konuma göre değişiyor (CDN/coğrafi DNS): resolver'lar farklı "
                   "adresler görüyor. Bu bir yayılma sorunu değildir; yayılmayı ölçmek için "
                   "yetkili sunucunun yanıtıyla aynı olanlara bakın.") + ek
    elif eski or servfail:
        overall = "warning"
        parcalar = [f"Yanıt veren resolver'ların %{pct}'i güncel kaydı görüyor."]
        if eski:
            parcalar.append(f"{eski} resolver ad sunucusundan farklı yanıt veriyor"
                            + (f" — eski önbellekse en geç {_sure_metni(en_uzun_ttl)} yenilenir"
                               if en_uzun_ttl else "")
                            + ("; o süreden sonra da sürüyorsa bu konumlara özel (coğrafi) yanıttır."
                               if referans == "yetkili" else "."))
        if servfail:
            parcalar.append(f"{servfail} resolver alan adını çözemiyor (SERVFAIL).")
        summary = " ".join(parcalar) + ek
        if servfail > eski:
            error_analysis = get_error_by_key("dns_ns")
        elif rtype == "A":
            error_analysis = get_error_by_key("dns_a")
    elif ref_durum == "found":
        overall = "healthy"
        summary = f"{rtype} kaydı yanıt veren tüm resolver'larda güncel — yayılma tamamlanmış." + ek
        if donusumlu:
            summary += " Ad sunucusu her sorguda farklı adres veriyor (dönüşümlü yanıt) — farklı IP'ler normaldir."
    elif ref_durum == "nxdomain":
        overall = "info"
        summary = (f"{domain} bulunamadı (NXDOMAIN) — alan adı kayıtlı değil ya da DNS bölgesi "
                   "yayında değil.") + ek
        error_analysis = get_error_by_key("dns_ns")
    else:
        overall = "info"
        summary = f"{domain} var ama {rtype} kaydı tanımlı değil." + ek
        if rtype == "A":
            error_analysis = get_error_by_key("dns_a")

    return PropagationResponse(
        domain=domain, record_type=rtype, results=results,
        consensus=sorted(ref_birlesim) if donusumlu else ref, referans=referans,
        yetkili_ns=(yetkili_r or {}).get("ns"),
        propagated_pct=pct, overall=overall, summary=summary,
        error_analysis=ErrorAnalysis(**error_analysis) if error_analysis else None,
    )
