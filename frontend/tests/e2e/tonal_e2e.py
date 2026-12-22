"""HostCheck Tonal — uçtan uca tarayıcı testi.

Derlenmiş arayüzü gerçek Chromium'da açar; tüm /api çağrılarını TAKLİT eder
(üretim backend'ine istek gitmez). Gelistirici-Teslimi.md kontrol listesini
ve tasarımın erişilebilirlik kurallarını ölçerek doğrular.

Çalıştırma (frontend/ içinden):
    npm run build && npx vite preview --port 4173 --strictPort --host 127.0.0.1 &
    ../backend/venv/bin/python tests/e2e/tonal_e2e.py [http://127.0.0.1:4173] [ekran-goruntusu-dizini]

Çıkış kodu 0 = tüm kontroller geçti.
"""
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright, expect

TABAN = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:4173"
CIKTI = Path(sys.argv[2] if len(sys.argv) > 2 else "/tmp/hostcheck-e2e")
CIKTI.mkdir(parents=True, exist_ok=True)

GENISLIKLER = {"masaustu": (1440, 900), "tablet": (834, 1112), "mobil": (360, 780)}

# Gerçek backend yanıtından (example.com) türetilmiş; DNS bilerek bozuk.
def kartlar(dns="error", ssl="healthy", blacklist="healthy"):
    return [
        {"id": "alan-adi", "baslik": "Alan Adı", "durum": "healthy", "deger": "249 gün kaldı",
         "detay": "Bitiş: 13.08.2027 | Kayıt: RESERVED-Internet Assigned Numbers Authority", "arac": "dns-history", "oncelik": 5},
        {"id": "ssl", "baslik": "SSL", "durum": ssl, "deger": "78 gün" if ssl == "healthy" else "21 gün kaldı",
         "detay": "Geçerli | 78 gün kaldı | Bitiş: 22.02.2027" if ssl == "healthy" else "Sertifika 30 günden kısa sürede bitiyor.",
         "arac": "ssl-tools", "oncelik": 5 if ssl == "healthy" else 2},
        {"id": "dns", "baslik": "DNS", "durum": dns, "deger": "MX kaydı yok" if dns == "error" else "Kayıtlar uyumlu",
         "detay": "MX kaydı alınamadı. Alan adına e-posta yönlendirilemiyor olabilir." if dns == "error" else "2 NS kaydı bulundu",
         "arac": "dns-toolbox", "oncelik": 2 if dns == "error" else 5},
        {"id": "http", "baslik": "HTTP Erişim", "durum": "healthy", "deger": "200 OK",
         "detay": "Site erişilebilir | Son URL: https://example.com", "arac": "quick-check", "oncelik": 5},
        {"id": "eposta", "baslik": "E-posta", "durum": "healthy", "deger": "SPF + DMARC var",
         "detay": "Temel e-posta kimlik doğrulama kayıtları yerinde.", "arac": "mail-health", "oncelik": 5},
        {"id": "blacklist", "baslik": "Blacklist", "durum": blacklist, "deger": "Temiz" if blacklist == "healthy" else "Kontrol edilemedi",
         "detay": "104.20.23.154 yaygın 8 listede görünmüyor." if blacklist == "healthy" else None,
         "arac": "blacklist", "oncelik": 5},
    ]


def yanit(domain, **kw):
    return {"domain": domain, "kayit_alan_adi": domain, "alt_alan_mi": False, "genel_durum": "error",
            "ozet": "", "kartlar": kartlar(**kw), "checks": [], "http_status": 200,
            "sonraki_adim": "dns-toolbox", "sure_ms": 397}


HATALAR = []
def dns_yaniti(govde):
    tip, d = govde["record_type"], govde["domain"]
    kayit = ({"value": "mx.ornek.com", "ttl": 300, "priority": 10} if tip == "MX"
             else {"value": "192.0.2.1", "ttl": 300})
    return {"domain": d, "queried_domain": d, "record_type": tip, "records": [kayit],
            "status": "found", "message": "1 kayıt bulundu", "nameservers": ["1.1.1.1"],
            "query_ms": 1.0, "analysis": None}


def kontrol(kosul, mesaj):
    if not kosul:
        HATALAR.append(mesaj)
        print(f"  ✗ {mesaj}")
    return kosul


class Sahte:
    """Tüm /api uçlarını taklit eder; istekleri kaydeder."""
    def __init__(self):
        self.istekler = []
        self.tut = set()              # bu alan adlarının yanıtı birak() çağrılana dek bekletilir
        self.bekleyen = {}
        self.gb_yanit = {}            # domain → (kod, gövde)
        self.dis_istekler = []
        self.dns_tut = set()          # DNS Toolbox: bu kayıt tiplerinin yanıtı bekletilir
        self.dns_bekleyen = {}

    def birak(self, domain):
        # Senkron Playwright'ta işleyici içinde uyumak tüm sayfayı kilitler;
        # gecikmeyi "isteği tut, testten bırak" diye kurmak deterministik.
        route = self.bekleyen.pop(domain)
        kod, g = self.gb_yanit.get(domain, (200, yanit(domain)))
        route.fulfill(status=kod, json=g)

    def dns_birak(self, tip):
        route, govde = self.dns_bekleyen.pop(tip)
        route.fulfill(json=dns_yaniti(govde))

    def bagla(self, page):
        page.route("**/*", self._yonlendir)

    def _yonlendir(self, route):
        req = route.request
        u = urlparse(req.url)
        if u.hostname not in ("127.0.0.1", "localhost"):
            self.dis_istekler.append(req.url)
            return route.abort()
        if not u.path.startswith("/api/"):
            return route.continue_()
        govde = None
        if req.post_data:
            try:
                govde = json.loads(req.post_data)
            except ValueError:
                govde = req.post_data
        self.istekler.append((req.method, u.path, govde))
        if u.path == "/api/health":
            return route.fulfill(json={"status": "ok"})
        if u.path == "/api/genel-bakis/":
            d = (govde or {}).get("domain", "")
            if d in self.tut:
                self.bekleyen[d] = route
                return
            kod, g = self.gb_yanit.get(d, (200, yanit(d)))
            return route.fulfill(status=kod, json=g)
        if u.path == "/api/dns-toolbox/query":
            if govde.get("record_type") in self.dns_tut:
                self.dns_bekleyen[govde["record_type"]] = (route, govde)
                return
            return route.fulfill(json=dns_yaniti(govde))
        if u.path == "/api/site-speed/durum":
            return route.fulfill(json={"google_etkin": False})
        if u.path == "/api/site-speed/run":
            return route.fulfill(json={"is_id": "test-is"})
        if u.path.startswith("/api/site-speed/job/"):
            return route.fulfill(json={"durum": "calisiyor", "ilerleme": 20, "adim": "Mobil ölçülüyor…"})
        if u.path.startswith("/api/hazir-yanitlar"):
            return route.fulfill(json=[])
        return route.fulfill(status=404, json={"detail": "Test: uç taklit edilmedi"})


# ── Tarayıcı içi ölçümler ────────────────────────────────────────────────

KONTRAST_JS = r"""
() => {
  const lum = (r, g, b) => {
    const f = c => { c /= 255; return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4) }
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)
  }
  const parse = s => { const m = s.match(/rgba?\(([^)]+)\)/); if (!m) return null
    const p = m[1].split(',').map(x => parseFloat(x)); return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 } }
  const zemin = el => {
    for (let e = el; e; e = e.parentElement) {
      const c = parse(getComputedStyle(e).backgroundColor)
      if (c && c.a > 0.5) return c
      if (getComputedStyle(e).backgroundImage.includes('gradient')) return null   // halka — ölçülemez
    }
    return { r: 255, g: 255, b: 255, a: 1 }
  }
  const sonuc = []
  const yuruyen = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
  const goruldu = new Set()
  while (yuruyen.nextNode()) {
    const t = yuruyen.currentNode
    if (!t.textContent.trim()) continue
    const el = t.parentElement
    if (!el || goruldu.has(el)) continue
    goruldu.add(el)
    const cs = getComputedStyle(el)
    const r = el.getBoundingClientRect()
    if (r.width === 0 || r.height === 0 || cs.visibility === 'hidden' || +cs.opacity === 0) continue
    if (el.closest('[aria-hidden="true"], .hc-visually-hidden, .hc-canli:not(:has(> .hc-alert)), .hc-search__btn-etiket')) continue
    if (el.closest('button:disabled, [aria-disabled="true"]')) continue   // pasif öğe muaf (WCAG 1.4.3)
    const fg = parse(cs.color), bg = zemin(el)
    if (!fg || !bg) continue
    const L1 = lum(fg.r, fg.g, fg.b), L2 = lum(bg.r, bg.g, bg.b)
    const oran = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05)
    const px = parseFloat(cs.fontSize), kalin = +cs.fontWeight >= 700
    const buyuk = px >= 24 || (kalin && px >= 18.66)
    const esik = buyuk ? 3 : 4.5
    if (oran < esik) sonuc.push(`${oran.toFixed(2)}:1 < ${esik} "${t.textContent.trim().slice(0, 40)}" (${cs.color} / ${px}px)`)
  }
  return sonuc
}
"""

DOKUNMA_JS = r"""
(muaf) => {
  const kotu = []
  for (const el of document.querySelectorAll('.hc-shell button, .hc-shell a[href], .hc-shell input, dialog button')) {
    const r = el.getBoundingClientRect()
    if (!r.width || !r.height) continue
    if (getComputedStyle(el).visibility === 'hidden') continue
    if (el.matches('.hc-atla')) continue
    if (muaf && el.matches(muaf)) continue
    if (el.matches('.hc-search__input')) continue   // arama kutusu: hap 52–60px, girdi içinde
    if (r.height < 44 || r.width < 44) kotu.push(`${Math.round(r.width)}×${Math.round(r.height)} ${el.className || el.tagName} "${(el.textContent || el.getAttribute('aria-label') || '').trim().slice(0, 30)}"`)
  }
  return kotu
}
"""

TASMA_JS = r"""
() => {
  const kotu = []
  const de = document.documentElement
  if (de.scrollWidth > window.innerWidth) kotu.push(`sayfa ${de.scrollWidth} > ${window.innerWidth}`)
  // Kabuk 100dvh ve içten kayar: belge DİKEYDE de taşmamalı, yoksa sayfa
  // bütün olarak kayar ve alt menü / ray yerinden oynar.
  if (de.scrollHeight > window.innerHeight + 1) kotu.push(`sayfa dikey ${de.scrollHeight} > ${window.innerHeight}`)
  for (const el of document.querySelectorAll('.hc-shell *')) {
    const cs = getComputedStyle(el)
    if (!['auto', 'scroll'].includes(cs.overflowX)) continue
    if (el.closest('.overflow-x-auto, table, pre, .xterm')) continue   // bilerek kayan tablolar/terminal
    if (el.scrollWidth > el.clientWidth + 1) kotu.push(`${el.className} ${el.scrollWidth} > ${el.clientWidth}`)
  }
  return kotu
}
"""


def odak_turu(page, adim=25):
    """Tab ile gez; her odakta görünür bir halka (outline ya da box-shadow) olmalı."""
    page.locator("body").focus()
    eksik = []
    for _ in range(adim):
        page.keyboard.press("Tab")
        bilgi = page.evaluate("""() => {
          const el = document.activeElement
          if (!el || el === document.body) return null
          const cs = getComputedStyle(el)
          const halka = (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0) || cs.boxShadow !== 'none'
          const kap = el.closest('.hc-search')
          const kapHalka = kap ? getComputedStyle(kap).boxShadow !== 'none' : false
          return { ad: (el.className || el.tagName) + ' ' + (el.textContent || el.getAttribute('aria-label') || '').trim().slice(0, 25), halka: halka || kapHalka }
        }""")
        if bilgi and not bilgi["halka"]:
            eksik.append(bilgi["ad"])
    return eksik


def tam_goruntu(page, yol):
    """Kabuk 100dvh ve içten kaydığı için full_page yetmez; görüntü için
    geçici olarak kabuğu doğal yüksekliğine açar."""
    tag = page.add_style_tag(content=".hc-shell,.hc-shell__main,.hc-shell__scroll{height:auto!important;overflow:visible!important}"
                                     ".hc-shell-rail{height:auto!important}")
    page.screenshot(path=str(yol), full_page=True)
    tag.evaluate("e => e.remove()")


def kontrolu_calistir(page, domain):
    girdi = page.locator("#target-bar-input")
    girdi.fill(domain)
    girdi.press("Enter")


def gorunur_nav(page):
    return page.locator("nav[aria-label='Ana menü']:visible")


# ── Senaryolar ───────────────────────────────────────────────────────────

def senaryo_duzen(pw, ad, boyut):
    print(f"\n[{ad} {boyut[0]}×{boyut[1]}] düzen, erişilebilirlik")
    tarayici = pw.chromium.launch()
    ctx = tarayici.new_context(viewport={"width": boyut[0], "height": boyut[1]},
                               has_touch=(ad == "mobil"), is_mobile=(ad == "mobil"), locale="tr-TR")
    page = ctx.new_page()
    hatalar = []
    page.on("pageerror", lambda e: hatalar.append(str(e)))
    page.on("console", lambda m: m.type == "error" and hatalar.append(m.text))
    sahte = Sahte(); sahte.bagla(page)
    page.goto(TABAN)

    # Boş durum
    expect(page.locator(".hc-empty__title")).to_have_text("Alan adı girin")
    kontrol(page.locator("h1").count() == 1, f"{ad}: sayfada tek h1 olmalı")
    page.screenshot(path=str(CIKTI / f"{ad}-1-bos.png"), full_page=True)

    kontrolu_calistir(page, "ornek.com.tr")
    expect(page.locator(".hc-summary__domain")).to_have_text("ornek.com.tr")

    # Navigasyon: pencere sınıfına göre doğru menü, aktif öğe işaretli
    navlar = gorunur_nav(page)
    kontrol(navlar.count() == 1, f"{ad}: tam olarak bir görünür ana menü olmalı ({navlar.count()})")
    beklenen_sinif = {"masaustu": "hc-shell-rail--genis", "tablet": "hc-shell-rail--dar", "mobil": "hc-bottom-nav"}[ad]
    kontrol(beklenen_sinif in (navlar.first.get_attribute("class") or ""), f"{ad}: görünür menü {beklenen_sinif} olmalı")
    aktif = navlar.first.locator("[aria-current='page']")
    kontrol(aktif.count() == 1 and "Genel" in aktif.inner_text(), f"{ad}: Genel Bakış aria-current=page olmalı")
    kontrol(page.locator(".hc-appbar").is_visible() == (ad == "mobil"), f"{ad}: TopAppBar yalnız mobilde")
    if ad != "mobil":
        # Arama + durum + Yönetici Girişi tek satır (girdinin doğal genişliği
        # satır kırmayı bozuyordu; tablette Yönetici Girişi alta düşüyordu)
        satirlar = page.evaluate("() => new Set([...document.querySelectorAll('.hc-topbar > *')].map(e => Math.round(e.getBoundingClientRect().top / 20))).size")
        kontrol(satirlar == 1, f"{ad}: üst çubuk {satirlar} satıra bölündü")

    # ResultSummary
    halka = page.locator(".hc-ring")
    kontrol(halka.get_attribute("aria-label") == "6 başlıktan 5'i sağlıklı", f"{ad}: halka aria-label")
    kontrol(halka.get_attribute("role") == "img", f"{ad}: halka role=img")
    kontrol("--value: 83" in (halka.get_attribute("style") or ""), f"{ad}: halka --value 83")
    kontrol(page.locator(".hc-summary__text").inner_text() == "6 başlıktan 5'i sağlıklı. 1 başlıkta sorun var: DNS.",
            f"{ad}: özet cümlesi: {page.locator('.hc-summary__text').inner_text()!r}")
    meta = page.locator(".hc-summary__meta").inner_text()
    kontrol(meta == "SON KONTROL · 6 BAŞLIK · 397 ms", f"{ad}: üst etiket {meta!r}")
    kontrol(page.locator("h2#gb-alan").count() == 1, f"{ad}: alan adı h2")

    # AlertBanner + canlı bölge
    bant = page.locator(".hc-alert")
    kontrol(bant.count() == 1 and bant.is_visible(), f"{ad}: AlertBanner görünür")
    kontrol(page.locator(".hc-alert__title").inner_text() == "DNS — MX kaydı yok", f"{ad}: bant başlığı")
    kontrol(page.locator(".hc-alert .hc-btn--danger").inner_text().strip() == "DNS Toolbox'a git", f"{ad}: bant düğmesi")
    canli = page.locator("[role='status'].hc-canli")
    kontrol(canli.count() == 1 and "Kontrol tamamlandı" in canli.text_content(), f"{ad}: canlı bölge duyurusu")

    # Kartlar / liste
    if ad == "mobil":
        kontrol(page.locator(".hc-gb-liste .hc-list__item:visible").count() == 6, "mobil: 6 liste satırı")
        kontrol(page.locator(".hc-gb-izgara:visible").count() == 0, "mobil: kart ızgarası gizli")
        kontrol(page.locator(".hc-list__item--error:visible").count() == 1, "mobil: 1 sorunlu satır")
    else:
        kartlar_ = page.locator(".hc-gb-izgara .hc-card:visible")
        kontrol(kartlar_.count() == 6, f"{ad}: 6 kart")
        kolon = page.evaluate("() => getComputedStyle(document.querySelector('.hc-gb-izgara')).gridTemplateColumns.split(' ').length")
        kontrol(kolon == (3 if ad == "masaustu" else 2), f"{ad}: {kolon} sütun")
        basliklar = page.locator(".hc-gb-izgara .hc-card__title").all_inner_texts()
        kontrol(basliklar == ["Alan Adı", "SSL", "DNS", "HTTP Erişim", "E-posta", "Blacklist"], f"{ad}: kart sırası {basliklar}")
        kontrol(page.locator(".hc-card--error").count() == 1, f"{ad}: tek sorunlu kart")
        rozetler = page.locator(".hc-gb-izgara .hc-chip").all_inner_texts()
        kontrol(rozetler == ["Sağlıklı", "Geçerli", "Sorun", "Erişilebilir", "Sağlıklı", "Temiz"], f"{ad}: rozet kelimeleri {rozetler}")
        kontrol(page.locator(".hc-gb-izgara .hc-chip svg").count() == 6, f"{ad}: her rozette ikon")

    # Teslim kontrol listesi: taşma, dokunma hedefi, kontrast, odak
    tasma = page.evaluate(TASMA_JS)
    kontrol(not tasma, f"{ad}: yatay taşma {tasma}")
    muaf = None if ad == "mobil" else ".hc-chip-link"     # 40px chip yalnız fare/dokunmasız ekranda (README)
    dokunma = page.evaluate(DOKUNMA_JS, muaf)
    kontrol(not dokunma, f"{ad}: 44px altı dokunma hedefi {dokunma}")
    kontrast = page.evaluate(KONTRAST_JS)
    kontrol(not kontrast, f"{ad}: kontrast {kontrast}")
    if ad != "mobil":
        eksik = odak_turu(page)
        kontrol(not eksik, f"{ad}: odak halkası görünmeyen öğeler {eksik}")

    # Yazı tipi yerel ve gerçekten yüklendi; üçüncü taraf istek yok
    font = page.evaluate("async () => { await document.fonts.ready; return document.fonts.check('600 18px \"Roboto Flex\"') && [...document.fonts].some(f => f.family.includes('Roboto Flex') && f.status === 'loaded') }")
    kontrol(font, f"{ad}: Roboto Flex yüklenmedi")
    kontrol(not sahte.dis_istekler, f"{ad}: üçüncü taraf istek {sahte.dis_istekler}")

    tam_goruntu(page, CIKTI / f"{ad}-2-sonuc.png")

    # Uzun alan adı taşmamalı
    uzun = "bu-cok-uzun-bir-alt-alan-adi-etiketi-altmis-uc-karakter-sinirina-yakin.ornek-musteri-sirketi.com.tr"
    kontrolu_calistir(page, uzun)
    expect(page.locator(".hc-summary__domain")).to_have_text(uzun)
    tasma = page.evaluate(TASMA_JS)
    kontrol(not tasma, f"{ad}: uzun alan adında taşma {tasma}")
    page.screenshot(path=str(CIKTI / f"{ad}-3-uzun-alan.png"), full_page=False)

    kontrol(not hatalar, f"{ad}: konsol/sayfa hatası {hatalar}")
    tarayici.close()


def senaryo_etkilesim(pw):
    print("\n[etkileşim] gezinme, yükleniyor, yarış, hata, site hızı niyeti")
    tarayici = pw.chromium.launch()
    page = tarayici.new_page(viewport={"width": 1440, "height": 900})
    sahte = Sahte(); sahte.bagla(page)
    page.goto(TABAN)

    # Yükleniyor: düğme pasif ve "Kontrol ediliyor…", kartların yerinde iskelet
    sahte.tut.add("yavas.com")
    kontrolu_calistir(page, "yavas.com")
    dugme = page.locator(".hc-search__btn")
    expect(dugme).to_be_disabled()
    expect(dugme).to_contain_text("Kontrol ediliyor…")
    kontrol(page.locator(".hc-iskelet--kart").count() == 6, "yükleniyor: 6 iskelet kart")
    kontrol("Kontrol ediliyor" in page.locator(".hc-canli").text_content(), "yükleniyor: canlı bölge")
    sahte.birak("yavas.com")
    expect(page.locator(".hc-summary__domain")).to_have_text("yavas.com")
    expect(dugme).to_be_enabled()
    expect(dugme).to_contain_text("Kontrol et")

    # Meşgulken ikinci gönderim engelli: Enter yeni istek atmaz, ekran ilk
    # hedefin sonucunu gösterir (geç gelen yanıtın yenisini ezmesine karşı
    # ikinci savunma GenelBakis'teki istek kimliği).
    sahte.tut.add("a-yavas.com")
    kontrolu_calistir(page, "a-yavas.com")
    expect(dugme).to_be_disabled()
    page.locator("#target-bar-input").fill("b-hizli.com")
    page.locator("#target-bar-input").press("Enter")
    page.wait_for_timeout(300)
    b_istek = [g for (m, p, g) in sahte.istekler if p == "/api/genel-bakis/" and (g or {}).get("domain") == "b-hizli.com"]
    kontrol(not b_istek, "meşgulken Enter ikinci isteği göndermemeli")
    sahte.birak("a-yavas.com")
    expect(page.locator(".hc-summary__domain")).to_have_text("a-yavas.com")

    # Hata: sayfada kalan bant + yeniden dene
    sahte.gb_yanit["olmayan.invalid"] = (400, {"detail": "Alan adı çözümlenemedi."})
    kontrolu_calistir(page, "olmayan.invalid")
    expect(page.locator(".hc-alert__title")).to_have_text("Alan adı çözümlenemedi.")
    once = len(sahte.istekler)
    page.get_by_role("button", name="Yeniden dene").click()
    page.wait_for_timeout(300)
    kontrol(len(sahte.istekler) > once, "Yeniden dene yeni istek göndermeli")

    # Yalnız dikkat → turuncu bant, dolu düğme
    sahte.gb_yanit["dikkat.com"] = (200, yanit("dikkat.com", dns="healthy", ssl="warning"))
    kontrolu_calistir(page, "dikkat.com")
    expect(page.locator(".hc-alert--warning")).to_be_visible()
    kontrol(page.locator(".hc-alert--warning .hc-btn--filled").inner_text().strip() == "SSL Araçları'na git", "dikkat bandı düğmesi")
    kontrol(page.locator(".hc-alert__eyebrow").inner_text() == "DİKKAT", "dikkat üst etiketi (lang=tr büyük harf)")
    tam_goruntu(page, CIKTI / "etkilesim-dikkat.png")

    # Hepsi sağlıklı → bant yok, cümle
    sahte.gb_yanit["temiz.com"] = (200, {**yanit("temiz.com", dns="healthy"), "genel_durum": "healthy"})
    kontrolu_calistir(page, "temiz.com")
    expect(page.locator(".hc-summary__text")).to_have_text("6 başlığın tamamı sağlıklı.")
    kontrol(page.locator(".hc-alert").count() == 0, "sağlıklıda bant olmamalı")
    kontrol(page.locator(".hc-canli").bounding_box()["height"] <= 1, "bant yokken canlı bölge yer kaplamamalı")

    # Ölçülmedi rozeti nötr
    sahte.gb_yanit["olcum.com"] = (200, yanit("olcum.com", dns="healthy", blacklist="info"))
    kontrolu_calistir(page, "olcum.com")
    expect(page.locator(".hc-gb-izgara .hc-chip--neutral")).to_have_text("Ölçülmedi")

    # Site hızı: cihaz seçimi backend'e gider
    kontrolu_calistir(page, "ornek.com.tr")
    expect(page.locator(".hc-summary__domain")).to_have_text("ornek.com.tr")
    seg = page.get_by_role("group", name="Ölçüm cihazı")
    seg.get_by_role("button", name="Masaüstü").click()
    kontrol(seg.get_by_role("button", name="Masaüstü").get_attribute("aria-pressed") == "true", "segment aria-pressed")
    kontrol(seg.get_by_role("button", name="Her ikisi").get_attribute("aria-pressed") == "false", "segment tekil seçim")
    page.get_by_role("button", name="Ölçümü başlat").click()
    page.wait_for_timeout(500)
    run = [g for (m, p, g) in sahte.istekler if p == "/api/site-speed/run"]
    kontrol(len(run) == 1, f"site hızı tek ölçüm başlatmalı ({len(run)})")
    kontrol(run and run[0] == {"domain": "ornek.com.tr", "stratejiler": ["desktop"]}, f"site hızı gövdesi {run}")
    aktif = gorunur_nav(page).locator("[aria-current='page']")
    kontrol("Site Hızı" in aktif.inner_text(), "site hızına geçilmeli")

    # Kart bağlantısı araca götürür
    page.get_by_role("button", name="Genel Bakış", exact=True).click()
    kontrolu_calistir(page, "ornek.com.tr")
    page.locator(".hc-card--error .hc-card__link").click()
    aktif = gorunur_nav(page).locator("[aria-current='page']")
    kontrol("DNS Toolbox" in aktif.inner_text(), "kart bağlantısı DNS Toolbox'a gitmeli")

    # Siteyi aç bağlantısı güvenli
    page.get_by_role("button", name="Genel Bakış", exact=True).click()
    kontrolu_calistir(page, "ornek.com.tr")
    a = page.locator("a.hc-btn--outlined", has_text="Siteyi aç")
    kontrol(a.get_attribute("href") == "https://ornek.com.tr/" and a.get_attribute("rel") == "noopener noreferrer"
            and a.get_attribute("target") == "_blank", "Siteyi aç bağlantısı")

    # Müşteri Raporu Esc ile kapanır
    page.get_by_role("button", name="Müşteri Raporu").click()
    expect(page.get_by_role("button", name="Raporu kapat")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("button", name="Raporu kapat")).to_be_hidden()

    # "İçeriğe geç" belge sırasında ilk odaklanabilir öğe; Enter içeriğe atlar
    ilk = page.evaluate("""() => {
      const f = [...document.querySelectorAll('a[href], button, input, [tabindex]:not([tabindex="-1"])')]
        .filter(e => !e.disabled && e.getClientRects().length)
      return f[0]?.className
    }""")
    kontrol(ilk == "hc-atla", f"ilk odaklanabilir öğe İçeriğe geç olmalı ({ilk})")
    atla = page.locator(".hc-atla")
    atla.focus()
    kutu = atla.bounding_box()
    kontrol(kutu and kutu["y"] >= 0, "İçeriğe geç odakta görünür olmalı")
    page.keyboard.press("Enter")
    kontrol(page.evaluate("() => document.activeElement?.id") == "icerik", "İçeriğe geç main'e odaklamalı")
    tarayici.close()


def senaryo_mobil_menu(pw):
    print("\n[mobil menü] Tümü diyaloğu, Escape, odak dönüşü, grup göstergesi")
    tarayici = pw.chromium.launch()
    ctx = tarayici.new_context(viewport={"width": 360, "height": 780}, has_touch=True, is_mobile=True)
    page = ctx.new_page()
    sahte = Sahte(); sahte.bagla(page)
    page.goto(TABAN)
    tumu = page.locator(".hc-bottom-nav").get_by_role("button", name="Tümü")
    tumu.click()
    dialog = page.get_by_role("dialog", name="Tüm araçlar")
    expect(dialog).to_be_visible()
    kontrol(page.evaluate("() => document.querySelector('dialog.hc-sheet').open"), "dialog açık")
    kontrol(tumu.get_attribute("aria-expanded") == "true", "Tümü aria-expanded=true")
    kontrol(dialog.get_by_role("button").count() == 15, "14 araç + kapat düğmesi")
    page.screenshot(path=str(CIKTI / "mobil-4-tumu.png"))
    tasma = page.evaluate(TASMA_JS)
    dokunma = page.evaluate(DOKUNMA_JS, None)
    kontrol(not dokunma, f"Tümü menüsü dokunma hedefi {dokunma}")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    kontrol(tumu.evaluate("e => e === document.activeElement"), "Escape sonrası odak Tümü'ye dönmeli")

    tumu.click()
    page.get_by_role("dialog").get_by_role("button", name="DNS History").click()
    expect(page.get_by_role("dialog")).to_be_hidden()
    dns = page.locator(".hc-bottom-nav").get_by_role("button", name="DNS")
    kontrol(dns.get_attribute("aria-current") == "true", "DNS History'de DNS öğesi aria-current=true")
    tumu.click()
    kontrol(page.get_by_role("dialog").get_by_role("button", name="DNS History").get_attribute("aria-current") == "page", "menüde aktif araç işaretli")
    page.keyboard.press("Escape")

    # Mobilde arama düğmesi yalnız ikon ama erişilebilir adı korunur
    page.locator(".hc-bottom-nav").get_by_role("button", name="Genel").click()
    btn = page.locator(".hc-search__btn")
    kontrol(page.get_by_role("button", name="Kontrol et").count() == 1, "mobil arama düğmesinin adı 'Kontrol et'")
    bb = btn.bounding_box()
    kontrol(bb["width"] >= 44 and bb["height"] >= 44, f"mobil arama düğmesi {bb}")
    tarayici.close()


def senaryo_eski_araclar(pw):
    """Eski 13 araç yeni kabukta: konsol hatası yok, yatay taşma yok, kontrast."""
    print("\n[eski araçlar] kabuk içinde açılış")
    from collections import OrderedDict
    araclar = OrderedDict([
        ("quick-check", "Hızlı Kontrol"), ("site-speed", "Site Hızı"), ("ssl-tools", "SSL Araçları"),
        ("dns-toolbox", "DNS Toolbox"), ("dns-history", "DNS History"), ("dns-propagation", "DNS Yayılma"),
        ("blacklist", "Blacklist / RBL"), ("mail-health", "Mail Sağlığı"), ("ssh-access", "SSH Erişimi"),
        ("rdp-access", "RDP Erişimi"), ("ftp", "FTP Dosyaları"), ("ip-lookup", "IP Sorgulama"),
        ("hazir-yanitlar", "Hazır Yanıtlar"),
    ])
    rapor = {}
    for ad, boyut in (("masaustu", (1440, 900)), ("mobil", (360, 780))):
        tarayici = pw.chromium.launch()
        ctx = tarayici.new_context(viewport={"width": boyut[0], "height": boyut[1]}, has_touch=(ad == "mobil"))
        page = ctx.new_page()
        hatalar = []
        page.on("pageerror", lambda e: hatalar.append(str(e)))
        sahte = Sahte(); sahte.bagla(page)
        page.goto(TABAN)
        for kimlik, etiket in araclar.items():
            if ad == "masaustu":
                page.locator(".hc-shell-rail--genis").get_by_role("button", name=etiket, exact=True).click()
            else:
                page.locator(".hc-bottom-nav").get_by_role("button", name="Tümü").click()
                page.get_by_role("dialog").get_by_role("button", name=etiket, exact=True).click()
            page.wait_for_timeout(250)
            tasma = page.evaluate(TASMA_JS)
            kontrast = page.evaluate(KONTRAST_JS)
            rapor[f"{ad}:{kimlik}"] = {"tasma": tasma, "kontrast": len(kontrast), "ornek": kontrast[:3]}
            page.screenshot(path=str(CIKTI / f"eski-{ad}-{kimlik}.png"))
        kontrol(not hatalar, f"eski araçlar {ad}: sayfa hatası {hatalar}")
        tarayici.close()
    (CIKTI / "eski-araclar.json").write_text(json.dumps(rapor, ensure_ascii=False, indent=1))
    for k, v in rapor.items():
        kontrol(not v["tasma"], f"{k}: yatay taşma {v['tasma']}")
        kontrol(not v["kontrast"], f"{k}: {v['kontrast']} kontrast ihlali {v['ornek']}")
    return rapor


def senaryo_eski_yanit_yarisi(pw):
    """A sorgusu sürerken MX'e geçilir; A'nın GEÇ gelen yanıtı MX'in üstüne yazılmamalı.

    Eskiden (3b'den önce) ekranda "MX" düğmesi seçiliyken A kayıtları
    görünüyordu: teknisyen yanlış kaydın teşhisiyle müşteriye dönüyordu.
    """
    print("\n[yarış] DNS Toolbox: geç gelen eski yanıt")
    tarayici = pw.chromium.launch()
    page = tarayici.new_page(viewport={"width": 1440, "height": 900})
    sahte = Sahte(); sahte.bagla(page)
    page.goto(TABAN)
    page.locator(".hc-shell-rail--genis").get_by_role("button", name="DNS Toolbox", exact=True).click()
    sahte.dns_tut.add("A")
    kontrolu_calistir(page, "ornek.com")                # A sorgusu — tutuluyor
    for _ in range(50):
        if "A" in sahte.dns_bekleyen:
            break
        page.wait_for_timeout(50)
    kontrol("A" in sahte.dns_bekleyen, "yarış: A sorgusu gönderilmedi")
    page.get_by_role("button", name="MX", exact=True).click()   # MX hemen yanıtlanır
    expect(page.get_by_text("mx.ornek.com")).to_be_visible()
    sahte.dns_birak("A")                                # eski yanıt ŞİMDİ geliyor
    page.wait_for_timeout(400)
    kontrol(page.get_by_text("mx.ornek.com").count() == 1, "yarış: MX sonucu ezildi")
    kontrol(page.get_by_text("192.0.2.1").count() == 0, "yarış: geç gelen A yanıtı MX'in üstüne yazıldı")
    tarayici.close()


if __name__ == "__main__":
    yalniz = set(a for a in sys.argv[3:]) if len(sys.argv) > 3 else None
    with sync_playwright() as pw:
        for ad, boyut in GENISLIKLER.items():
            if not yalniz or "duzen" in yalniz:
                senaryo_duzen(pw, ad, boyut)
        if not yalniz or "etkilesim" in yalniz:
            senaryo_etkilesim(pw)
        if not yalniz or "yaris" in yalniz:
            senaryo_eski_yanit_yarisi(pw)
        if not yalniz or "menu" in yalniz:
            senaryo_mobil_menu(pw)
        if not yalniz or "eski" in yalniz:
            rapor = senaryo_eski_araclar(pw)
            toplam = sum(v["kontrast"] for v in rapor.values())
            print(f"\n  eski araçlarda kontrast ihlali: {toplam}")
    print(f"\nEkran görüntüleri: {CIKTI}")
    if HATALAR:
        print(f"\n{len(HATALAR)} KONTROL BAŞARISIZ")
        sys.exit(1)
    print("\nTÜM KONTROLLER GEÇTİ")
