"""Mail sağlık paneli — bir alan adının e-posta altyapısını altı bölümde puanlar.

Ağırlıklar (toplam 100): MX 25, SPF 20, DKIM 20, DMARC 20, SMTP 10, PTR 5.

Dürüstlük uyarısı: giden 25 portu çoğu ISP tarafından kapalıdır. "Port 25
kapalı" sonucu müşterinin sunucusunu değil PANELİN AĞINI yansıtıyor olabilir;
bu yüzden panelin çıkış IP'si sonucun yanında gösterilir ve başarısız SMTP
denemesi puan kırar ama 'error' sayılmaz.
"""
import asyncio
from typing import Optional

import dns.resolver
import dns.reversename
import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel

import dns_core
from error_analysis import get_error_by_key
from mail_analysis import parse_dkim, parse_dmarc, parse_spf
from net_validation import resolve_public_ips_async
from rate_limiter import limiter
from routers.quick_check import ErrorAnalysis, validate_domain
from routers.dns_toolbox import KesifMesgul, _dkim_auto_discover, _run_query, analyze_mx

router = APIRouter(prefix="/api/mail-health", tags=["mail-health"])

SMTP_TIMEOUT = 6.0

# Bölüm ağırlıkları — toplamı 100 olmalı (testte doğrulanır)
WEIGHTS = {"MX": 25, "SPF": 20, "DKIM": 20, "DMARC": 20, "SMTP": 10, "PTR": 5}
assert sum(WEIGHTS.values()) == 100


class MailHealthRequest(BaseModel):
    domain: str
    dkim_selector: Optional[str] = None   # boşsa yaygın selector'lar denenir


class MailCheckItem(BaseModel):
    label: str
    status: str          # healthy | warning | error | info
    value: Optional[str] = None
    detail: Optional[str] = None
    score: int
    max_score: int


class MailHealthResponse(BaseModel):
    domain: str
    score: int           # 0-100
    checks: list[MailCheckItem]
    overall: str         # healthy | warning | error
    summary: str
    egress_ip: Optional[str] = None
    error_analysis: Optional[ErrorAnalysis] = None


# ── Yardımcılar ───────────────────────────────────────────────────────────────

async def _get_egress_ip() -> Optional[str]:
    """Panelin dışarıya çıktığı IP — SMTP sonucunun dürüst yorumu için."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get("http://ip-api.com/json/?fields=query")
            return resp.json().get("query")
    except Exception:
        return None


async def _smtp_banner(host: str) -> Optional[str]:
    """25 portuna bağlanıp SMTP karşılama satırını okur; olmazsa None.

    SSRF kapısı: `host` kullanıcının verdiği alan adı DEĞİL, o alan adının
    MX KAYDIDIR — yani alan adının sahibi tarafından belirlenir.
    `saldirgan.com MX 10 127.0.0.1.nip.io` yayınlayan biri, paneli iç 25
    portuna bağlatıp okunan banner'ı yanıtta geri alabiliyordu. DNS
    yanıtından türeyen her hedef kullanıcı girdisi sayılmalıdır.
    """
    try:
        ips = await resolve_public_ips_async(host, 25)
    except Exception:
        return None
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(ips[0], 25), timeout=SMTP_TIMEOUT)
        banner = await asyncio.wait_for(reader.readline(), timeout=SMTP_TIMEOUT)
        writer.close()
        return banner.decode("utf-8", errors="replace").strip() or None
    except Exception:
        return None


# "Bakılamadı" ile "yok" AYRI şeylerdir. Eskiden her DNS hatası (zaman aşımı,
# SERVFAIL) "MX kaydı yok" / "SPF kaydı yok" diye raporlanıyor, puan kırılıyor
# ve müşteriye "e-posta altyapınızda ciddi eksik var" deniyordu.
_KESIN = ("found", "no_answer", "nxdomain")


async def _find_spf(domain: str) -> tuple[Optional[str], int, str]:
    """(ilk_spf, spf_sayısı, dns_durumu). dns_durumu _KESIN dışındaysa bakılamadı."""
    res = await dns_core.resolve_async(domain, "TXT", timeout=5.0)
    # Boşluk: RFC 7208 §4.5 — "v=spf1" ya tek başına ya da boşlukla devam eder
    spfs = [r for r in res["records"]
            if r.lower() == "v=spf1" or r.lower().startswith("v=spf1 ")]
    return (spfs[0] if spfs else None), len(spfs), res["status"]


_REDIRECT_DERINLIK = 5


async def _spf_yonlendirme(hedef: str, derinlik: int = 0) -> tuple[Optional[str], list[str], Optional[str]]:
    """`redirect=` zincirini izler: (politika, izlenen_hedefler, sorun).

    sorun: None | 'permerror' (hedefte SPF yok / döngü) | 'dogrulanamadi' |
    'makro' (%{d} gibi makrolar — gönderen IP'ye bağlı, panel çözemez).
    """
    if "%" in hedef:
        return None, [hedef], "makro"
    if derinlik >= _REDIRECT_DERINLIK:
        return None, [hedef], "permerror"
    spf, _n, durum = await _find_spf(hedef)
    if durum not in _KESIN:
        return None, [hedef], "dogrulanamadi"
    if spf is None:
        return None, [hedef], "permerror"
    parsed = parse_spf(spf)
    if parsed["policy"] is not None or not parsed["redirects"]:
        return parsed["policy"], [hedef], None
    politika, zincir, sorun = await _spf_yonlendirme(parsed["redirects"][0], derinlik + 1)
    return politika, [hedef] + zincir, sorun


def _bakilamadi(label: str, detay: str) -> "MailCheckItem":
    """Ölçülemeyen bölüm puan KAYBETTİRMEZ (max_score=0) ve 'info' olur."""
    return MailCheckItem(label=label, status="info", value="Kontrol edilemedi",
                         detail=detay, score=0, max_score=0)


# ── Endpoint ──────────────────────────────────────────────────────────────────

@router.post("/check", response_model=MailHealthResponse)
@limiter.limit("10/minute")
async def check_mail_health(request: Request, payload: MailHealthRequest):
    domain = validate_domain(payload.domain)
    checks: list[MailCheckItem] = []
    error_analysis = None

    # ── MX (25) ──────────────────────────────────────────────────────────────
    mx_records = []
    try:
        mx_records, _ms = await _run_query(domain, "MX")
        mx_durum = "found"
    except dns.resolver.NXDOMAIN:
        mx_durum = "nxdomain"
    except dns.resolver.NoAnswer:
        mx_durum = "no_answer"
    except Exception:
        mx_durum = "dogrulanamadi"          # zaman aşımı / SERVFAIL — bakılamadı
    # RFC 7505 Null MX: "0 ." — alan adı e-posta ALMADIĞINI açıkça bildirir
    null_mx = bool(mx_records) and all(r.value in ("", ".") for r in mx_records)
    if null_mx:
        mx_records = []

    if null_mx:
        checks.append(MailCheckItem(
            label="MX Kayıtları", status="info", value="Null MX (0 .)",
            detail=("Alan adı e-posta KABUL ETMEDİĞİNİ açıkça bildiriyor (RFC 7505). "
                    "Bilinçli değilse MX kaydı yanlış girilmiş."),
            score=0, max_score=0,
        ))
    elif mx_durum == "dogrulanamadi":
        checks.append(_bakilamadi(
            "MX Kayıtları",
            "MX sorgusu yanıt alamadı (zaman aşımı ya da SERVFAIL). Bu 'MX yok' demek değildir — "
            "birkaç dakika sonra tekrar deneyin ya da DNS Toolbox'tan bakın."))
    elif mx_durum == "nxdomain":
        checks.append(MailCheckItem(
            label="MX Kayıtları", status="error", value="Alan adı bulunamadı (NXDOMAIN)",
            detail="Alan adı DNS'te yok — e-posta da web sitesi de çalışmaz.",
            score=0, max_score=WEIGHTS["MX"],
        ))
        entry = get_error_by_key("dns_ns")
        if entry:
            error_analysis = ErrorAnalysis(**entry)
    elif mx_records:
        checks.append(MailCheckItem(
            label="MX Kayıtları", status="healthy",
            value=", ".join(f"{r.priority} {r.value}" for r in mx_records[:4]),
            detail=analyze_mx(mx_records),
            score=WEIGHTS["MX"], max_score=WEIGHTS["MX"],
        ))
    else:
        checks.append(MailCheckItem(
            label="MX Kayıtları", status="error",
            value="MX kaydı yok",
            detail=("Alan adının MX kaydı tanımlı değil. Bazı gönderen sunucular A kaydına düşer "
                    "(RFC 5321 örtük MX) ama buna güvenilemez — e-posta teslimi büyük olasılıkla başarısız olur."),
            score=0, max_score=WEIGHTS["MX"],
        ))
        entry = get_error_by_key("mail_mx")
        if entry:
            error_analysis = ErrorAnalysis(**entry)

    # ── SPF (20) ─────────────────────────────────────────────────────────────
    spf_txt, spf_count, spf_durum = await _find_spf(domain)
    if spf_durum not in _KESIN:
        checks.append(_bakilamadi(
            "SPF", "TXT sorgusu yanıt alamadı (zaman aşımı ya da SERVFAIL) — 'SPF yok' demek değildir."))
    elif spf_txt is None:
        checks.append(MailCheckItem(
            label="SPF", status="error", value="SPF kaydı yok",
            detail="Alıcı sunucular gönderenin yetkisini doğrulayamaz — sahtecilik ve spam klasörü riski.",
            score=0, max_score=WEIGHTS["SPF"],
        ))
    else:
        parsed = parse_spf(spf_txt)
        policy = parsed["policy"]
        yonlendirme, sorun = None, None
        if policy is None and parsed["redirects"]:
            # Politika başka kayda devredilmiş (RFC 7208 §6.1) — eskiden
            # "politika bulunamadı, kayıt eksik" deniyordu.
            policy, zincir, sorun = await _spf_yonlendirme(parsed["redirects"][0])
            yonlendirme = " → ".join(zincir)
        score_map = {"-all": 20, "~all": 16, "?all": 10, "+all": 5}
        spf_score = score_map.get(policy, 8)
        status = "healthy" if spf_score >= 16 else "warning"
        detail_map = {
            "-all": "Sıkı politika (-all) — önerilen ayar.",
            "~all": "Yumuşak politika (~all) — kabul edilebilir; -all daha güçlü.",
            "?all": "Nötr politika (?all) — koruma sağlamaz.",
            "+all": "Açık politika (+all) — herkes bu alan adıyla mail gönderebilir!",
        }
        detail = detail_map.get(policy, "Politika mekanizması (all) bulunamadı — kayıt eksik görünüyor.")
        if yonlendirme and policy:
            detail = f"Politika redirect={yonlendirme} kaydından geliyor. " + detail
        if sorun == "permerror":
            spf_score, status = 0, "error"
            detail = (f"redirect={yonlendirme} hedefinde geçerli SPF kaydı yok — SPF PermError: "
                      "alıcı sunucular SPF'i başarısız sayar.")
        elif sorun in ("dogrulanamadi", "makro"):
            checks.append(_bakilamadi(
                "SPF", f"Politika redirect={yonlendirme} kaydına devredilmiş ve "
                       + ("o kayıt sorgulanamadı." if sorun == "dogrulanamadi"
                          else "makro içeriyor (gönderen IP'ye göre değişir) — panel çözemez.")))
            spf_count = -1          # aşağıdaki ekleme atlansın
        if spf_count > 1:
            spf_score = spf_score // 2
            status = "warning"
            detail += f" DİKKAT: {spf_count} ayrı SPF kaydı var — RFC'ye aykırı, doğrulama başarısız sayılabilir."
        if spf_count != -1:
            checks.append(MailCheckItem(
                label="SPF", status=status, value=spf_txt[:120],
                detail=detail, score=spf_score, max_score=WEIGHTS["SPF"],
            ))

    # ── DKIM (20) ────────────────────────────────────────────────────────────
    dkim_item = None
    kesif_mesgul = dkim_bakilamadi = False
    selector = (payload.dkim_selector or "").strip()
    if selector:
        try:
            recs, _ms = await _run_query(f"{selector}._domainkey.{domain}", "TXT")
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            recs = []
        except Exception:
            recs, dkim_bakilamadi = [], True
        if recs:
            dkim_item = (recs[0].value, selector)
    else:
        try:
            found = await _dkim_auto_discover(domain)
        except KesifMesgul:
            found, kesif_mesgul = None, True
        if found:
            recs, sel, _ms = found
            dkim_item = (recs[0].value, sel)

    if dkim_item:
        txt, sel = dkim_item
        parsed = parse_dkim(txt)
        if not parsed["valid"] and null_mx:
            checks.append(MailCheckItem(
                label="DKIM", status="info", value=f"selector: {sel} · anahtar boş",
                detail="E-posta kullanmayan alan adında anahtarın boş bırakılması doğru yapılandırmadır.",
                score=0, max_score=0,
            ))
        elif not parsed["valid"]:
            checks.append(MailCheckItem(
                label="DKIM", status="warning", value=f"selector: {sel}",
                detail="Kayıt var ama public key (p=) boş — anahtar iptal edilmiş olabilir.",
                score=5, max_score=WEIGHTS["DKIM"],
            ))
        elif not parsed["anahtar_cozuldu"]:
            checks.append(MailCheckItem(
                label="DKIM", status="warning", value=f"selector: {sel}",
                detail=(f"p= değeri geçerli bir {parsed['algorithm']} anahtarı değil — alıcı sunucular "
                        "imzayı doğrulayamaz. Kayıt kopyalanırken bozulmuş olabilir."),
                score=0, max_score=WEIGHTS["DKIM"],
            ))
        elif parsed["ed25519"]:
            checks.append(MailCheckItem(
                label="DKIM", status="healthy", value=f"selector: {sel} · Ed25519",
                detail=("Ed25519 anahtarı (RFC 8463) — güçlü. Bazı alıcılar henüz doğrulamadığı için "
                        "yanında bir RSA imzası da önerilir."),
                score=WEIGHTS["DKIM"], max_score=WEIGHTS["DKIM"],
            ))
        elif parsed["key_bits"] >= 1024:
            strong = parsed["key_bits"] >= 2048
            checks.append(MailCheckItem(
                label="DKIM", status="healthy" if strong else "warning",
                value=f"selector: {sel} · {parsed['key_bits']} bit {parsed['algorithm']}",
                detail="Güçlü anahtar." if strong else "Anahtar 1024 bit — 2048+ önerilir.",
                score=WEIGHTS["DKIM"] if strong else 14, max_score=WEIGHTS["DKIM"],
            ))
        else:
            checks.append(MailCheckItem(
                label="DKIM", status="warning",
                value=f"selector: {sel} · {parsed['key_bits']} bit",
                detail="Anahtar boyutu çok küçük — güvenlik riski.",
                score=8, max_score=WEIGHTS["DKIM"],
            ))
    elif dkim_bakilamadi:
        checks.append(_bakilamadi(
            "DKIM", f"'{selector}' selector'ı sorgulanamadı (zaman aşımı ya da SERVFAIL) — "
                    "'DKIM yok' demek değildir."))
    elif kesif_mesgul:
        # "Bulunamadı" DEME: bakılamadı. Puan da kesilmez, satır bilgi olur.
        checks.append(MailCheckItem(
            label="DKIM", status="info", value="Kontrol edilemedi",
            detail=("DKIM otomatik keşfi şu anda yoğun. Birkaç saniye sonra tekrar "
                    "deneyin ya da selector'ı biliyorsanız elle girin."),
            score=0, max_score=0,
        ))
    else:
        checks.append(MailCheckItem(
            label="DKIM", status="warning", value="Bulunamadı",
            detail=("Yaygın selector'lar denendi, DKIM kaydı bulunamadı. Kayıt farklı bir "
                    "selector'da olabilir — biliyorsanız panelden selector girin."),
            score=0, max_score=WEIGHTS["DKIM"],
        ))

    # ── DMARC (20) ───────────────────────────────────────────────────────────
    dmarc_res = await dns_core.resolve_async(f"_dmarc.{domain}", "TXT", timeout=5.0)
    dmarc_txts = [r for r in dmarc_res["records"] if r.lower().startswith("v=dmarc1")]
    if dmarc_res["status"] not in _KESIN:
        checks.append(_bakilamadi(
            "DMARC", "_dmarc sorgusu yanıt alamadı (zaman aşımı ya da SERVFAIL) — 'DMARC yok' demek değildir."))
    elif len(dmarc_txts) > 1:
        checks.append(MailCheckItem(
            label="DMARC", status="warning", value=f"{len(dmarc_txts)} ayrı DMARC kaydı",
            detail=("Birden fazla DMARC kaydı var — RFC 7489 §6.6.3 gereği alıcılar bu durumda "
                    "DMARC'ı HİÇ uygulamaz. Kayıtlar tek kayıtta birleştirilmeli."),
            score=0, max_score=WEIGHTS["DMARC"],
        ))
    elif not dmarc_txts:
        checks.append(MailCheckItem(
            label="DMARC", status="warning", value="DMARC kaydı yok",
            detail="SPF/DKIM başarısızlığında ne yapılacağı tanımsız — sahte mailler engellenmez.",
            score=0, max_score=WEIGHTS["DMARC"],
        ))
    else:
        parsed = parse_dmarc(dmarc_txts[0])
        policy = parsed["policy"].lower()
        score_map = {"reject": 20, "quarantine": 16, "none": 10}
        dmarc_score = score_map.get(policy, 8)
        detail_map = {
            "reject": "Ret politikası (reject) — en güçlü koruma.",
            "quarantine": "Karantina politikası — iyi; reject daha güçlü.",
            "none": "Yalnızca izleme (none) — rapor toplar, sahte maili engellemez.",
        }
        checks.append(MailCheckItem(
            label="DMARC", status="healthy" if dmarc_score >= 16 else "warning",
            value=dmarc_txts[0][:120],
            detail=detail_map.get(policy, f"Politika: {policy}"),
            score=dmarc_score, max_score=WEIGHTS["DMARC"],
        ))

    # ── SMTP (10) + PTR (5) — ilk MX üzerinden ───────────────────────────────
    egress_ip = await _get_egress_ip()

    if mx_records:
        first_mx = mx_records[0].value
        banner = await _smtp_banner(first_mx)
        if banner:
            checks.append(MailCheckItem(
                label="SMTP (Port 25)", status="healthy",
                value=banner[:100],
                detail=f"{first_mx} 25 portundan yanıt verdi.",
                score=WEIGHTS["SMTP"], max_score=WEIGHTS["SMTP"],
            ))
        else:
            checks.append(MailCheckItem(
                label="SMTP (Port 25)", status="warning",
                value=f"{first_mx}:25 yanıt vermedi",
                detail=(f"DİKKAT: Bu sonuç panelin ağını yansıtıyor olabilir — çoğu ISP giden 25 portunu "
                        f"kapatır. Panelin çıkış IP'si: {egress_ip or 'belirlenemedi'}. "
                        "Sunucu tarafında doğrulamadan arıza kaydı açmayın."),
                score=0, max_score=WEIGHTS["SMTP"],
            ))

        # PTR: ilk MX'in A kaydı → ters DNS
        # Varsayılan "bakılamadı": eskiden 'warning' + puan kaybıydı — MX'in A
        # kaydı zaman aşımına uğrayınca "PTR eksik" ile aynı görünüyordu.
        ptr_score, ptr_max = 0, 0
        ptr_status, ptr_value = "info", "Kontrol edilemedi"
        ptr_detail = "MX sunucusunun adresi ya da ters DNS'i sorgulanamadı."
        a_res = await dns_core.resolve_async(first_mx, "A", timeout=5.0)
        if a_res["records"]:
            mx_ip = a_res["records"][0]
            rev_name = str(dns.reversename.from_address(mx_ip)).rstrip(".")
            ptr_res = await dns_core.resolve_async(rev_name, "PTR", timeout=5.0)
            if ptr_res["status"] not in _KESIN:
                pass                                        # bakılamadı
            elif ptr_res["records"]:
                ptr_max = WEIGHTS["PTR"]
                ptr_score = WEIGHTS["PTR"]
                ptr_status = "healthy"
                ptr_value = f"{mx_ip} → {ptr_res['records'][0]}"
                ptr_detail = "Ters DNS tanımlı — birçok alıcı sunucu bunu şart koşar."
            else:
                ptr_max, ptr_status = WEIGHTS["PTR"], "warning"
                ptr_value = f"{mx_ip} için PTR yok"
                ptr_detail = "Ters DNS eksik — bazı alıcılar maili reddedebilir. Sunucu sağlayıcısından istenir."
        checks.append(MailCheckItem(
            label="PTR (Ters DNS)", status=ptr_status, value=ptr_value,
            detail=ptr_detail, score=ptr_score, max_score=ptr_max,
        ))
    else:
        # MX bilinmiyorsa (bakılamadı / Null MX) bu iki bölüm puan kaybettirmez;
        # MX GERÇEKTEN yoksa kaybettirir (posta zaten teslim edilemez).
        neden = ("MX kaydı olmadığından test edilemedi." if mx_durum in ("no_answer", "nxdomain")
                 and not null_mx else "MX sunucusu belirlenemediğinden test edilemedi.")
        kayip = mx_durum in ("no_answer", "nxdomain") and not null_mx
        checks.append(MailCheckItem(
            label="SMTP (Port 25)", status="info", value="Atlandı", detail=neden,
            score=0, max_score=WEIGHTS["SMTP"] if kayip else 0))
        checks.append(MailCheckItem(
            label="PTR (Ters DNS)", status="info", value="Atlandı", detail=neden,
            score=0, max_score=WEIGHTS["PTR"] if kayip else 0))

    # ── Toplam skor + özet ───────────────────────────────────────────────────
    score = sum(c.score for c in checks)
    # Ölçülemeyen bölüm (max_score=0, ör. DKIM keşfi meşgul) puan KAYBETTİRMEZ:
    # skor ölçülebilen bölümlerin ağırlığına göre 100'e ölçeklenir.
    olasi = sum(c.max_score for c in checks)
    if 0 < olasi < 100:
        score = round(score * 100 / olasi)
    if any(c.status == "error" for c in checks):
        overall = "error"
    elif any(c.status == "warning" for c in checks):
        overall = "warning"
    else:
        overall = "healthy"

    if null_mx:
        # E-posta KULLANMAYAN alan adı: puan "teslim edilebilirlik" ölçer ve
        # burada anlamsızdır; asıl soru sahte gönderime kapalı mı.
        spf_kapali = any(c.label == "SPF" and (c.value or "").lower().split()[-1:] == ["-all"]
                         for c in checks)
        dmarc_ret = any(c.label == "DMARC" and "reject" in (c.detail or "").lower() for c in checks)
        if any(c.status == "error" for c in checks):
            overall = "error"
        else:
            overall = "healthy" if spf_kapali and dmarc_ret else "warning"
        summary = f"{domain} e-posta kullanmıyor (Null MX)."
        if spf_kapali and dmarc_ret:
            summary += " Sahte gönderime karşı doğru yapılandırılmış (SPF -all, DMARC reject)."
        else:
            summary += (" Bu alan adı adına sahte e-posta gönderilmesini engellemek için SPF "
                        "'v=spf1 -all' ve DMARC 'p=reject' önerilir.")
    bakilamayan = [c.label for c in checks if c.status == "info" and c.max_score == 0
                   and c.value == "Kontrol edilemedi"]
    if null_mx:
        pass
    elif olasi == 0:
        summary = f"{domain} için e-posta altyapısı değerlendirilemedi."
    elif score >= 85:
        summary = f"{domain} e-posta altyapısı sağlıklı görünüyor ({score}/100)."
    elif score >= 55:
        summary = f"{domain} e-posta altyapısında iyileştirilebilir noktalar var ({score}/100)."
    else:
        summary = f"{domain} e-posta altyapısında ciddi eksikler var ({score}/100) — teslim edilebilirlik risk altında."

    if bakilamayan:
        # "Sağlıklı" denirken doğrulanamayan satır sessizce geçmesin (CLAUDE.md)
        summary += f" Doğrulanamayan: {', '.join(bakilamayan)}."

    return MailHealthResponse(
        domain=domain, score=score, checks=checks,
        overall=overall, summary=summary, egress_ip=egress_ip,
        error_analysis=error_analysis,
    )
