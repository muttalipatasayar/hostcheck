"""Teşhis doğruluğu — panelin teknisyene SESSİZCE yanlış cevap verdiği yerler.

22 Ara 2026 incelemesinde bulunan ve bu dosyanın sabitlediği hatalar:
  * Genel Bakış'ın Blacklist kartı var olmayan bir `listed` alanını okuyordu;
    listeli IP de yanıt vermeyen bölge de "Temiz" görünüyordu. Bu kart
    açılış ekranında ve müşteriye giden raporda.
  * Hızlı Kontrol `www.ornek.com` için WHOIS'i alt alan adına sorup
    "Kayıtlı değil — süresi dolmuş olabilir" diyordu.
  * Sertifika doğrulama hatası "Siteye ulaşılamıyor" olarak raporlanıyordu.
  * Çözülemeyen (süresi dolmuş/askıdaki) alan adında Hızlı Kontrol ve Genel
    Bakış 400 dönüyordu — WHOIS/NS hiç gösterilmiyordu.

Ağ gerekmez: kontroller monkeypatch ile taklit edilir.
"""
import asyncio
import ssl

import httpx
import pytest
from fastapi import HTTPException

from dns_core import kayit_alan_adi
from net_validation import CozumlenemediHatasi
from routers import blacklist as bl
from routers import genel_bakis as gb
from routers import quick_check as qc
from routers.quick_check import CheckItem


# ── Blacklist kartı ──────────────────────────────────────────────────────────

def _kart(monkeypatch, durumlar):
    """Hızlı RBL taramasını verilen bölge durumlarıyla taklit eder."""
    async def ipler(_):
        return ["192.0.2.10"]

    sayac = iter(durumlar)

    async def bolge(_r, _ip, z, _sem):
        d = next(sayac)
        if isinstance(d, Exception):
            raise d
        return bl.ZoneResult(zone=z["zone"], name=z["name"], status=d, detail="")

    monkeypatch.setattr(bl, "_resolve_target_ips", ipler)
    monkeypatch.setattr(bl, "_check_zone", bolge)
    monkeypatch.setattr(gb, "_HIZLI_RBL_SAYISI", len(durumlar))
    return asyncio.run(gb._blacklist_karti("ornek.com"))


def test_listeli_ip_temiz_gorunmez(monkeypatch):
    k = _kart(monkeypatch, ["healthy", "error", "healthy"])
    assert k.durum == "error"
    assert k.deger == "1 listede"


def test_hepsi_temizse_temiz(monkeypatch):
    k = _kart(monkeypatch, ["healthy"] * 4)
    assert (k.durum, k.deger) == ("healthy", "Temiz")


def test_yanit_vermeyen_bolge_temiz_sayilmaz(monkeypatch):
    k = _kart(monkeypatch, ["healthy", "warning", RuntimeError("x"), "healthy"])
    assert k.durum == "warning"
    assert "2 liste yanıt vermedi" in k.detay


def test_hicbiri_yanit_vermezse_kontrol_edilemedi(monkeypatch):
    k = _kart(monkeypatch, ["warning", "warning"])
    assert (k.durum, k.deger) == ("info", "Kontrol edilemedi")


# ── Apex (kayıt alan adı) ────────────────────────────────────────────────────

@pytest.mark.parametrize("host,apex", [
    ("ornek.com", "ornek.com"),
    ("www.ornek.com", "ornek.com"),
    ("a.b.ornek.com.tr", "ornek.com.tr"),
    ("www.ornek.gen.tr", "ornek.gen.tr"),
    ("www.ornek.co.uk", "ornek.co.uk"),
    # İki seviyeli uzantı yalnızca ülke kodlu TLD'de vardır
    ("www.name.com", "name.com"),
    ("www.info.com", "info.com"),
    ("mail.web.app", "web.app"),
])
def test_kayit_alan_adi(host, apex):
    assert kayit_alan_adi(host) == apex


# ── Sertifika hatası ≠ ulaşılamıyor ──────────────────────────────────────────

def test_sertifika_hatasi_ayirt_edilir():
    hata = httpx.ConnectError("x")
    hata.__cause__ = ssl.SSLCertVerificationError(1, "certificate verify failed")
    assert qc._sertifika_hatasi_mi(hata)


def test_baglanti_reddi_sertifika_hatasi_sayilmaz():
    hata = httpx.ConnectError("[Errno 111] Connection refused")
    hata.__cause__ = ConnectionRefusedError(111, "refused")
    assert not qc._sertifika_hatasi_mi(hata)


def test_sertifika_hatasinda_site_yanit_veriyorsa_uyari(monkeypatch):
    class Istemci(httpx.AsyncClient):
        def __init__(self, *a, verify=True, **kw):
            super().__init__(*a, verify=verify, **kw)
            self.dogrula = verify

    monkeypatch.setattr(qc.httpx, "AsyncClient", Istemci)

    async def safe_get(client, url):
        if client.dogrula is not False:
            hata = httpx.ConnectError("doğrulama")
            hata.__cause__ = ssl.SSLCertVerificationError(1, "verify failed")
            raise hata
        return httpx.Response(200, request=httpx.Request("GET", url))

    monkeypatch.setattr(qc, "_safe_get", safe_get)
    item, kod = asyncio.run(qc.do_http("ornek.com"))
    assert item.status == "warning"
    assert "sertifika" in item.value.lower()
    assert "SSL satırına" in item.detail
    assert kod == 200


# ── Uçlar: apex ve çözülemeyen hedef ─────────────────────────────────────────

def _sahte_kontroller(monkeypatch, modul, cagrilar):
    def yap(ad, etiket):
        async def f(domain):
            cagrilar.append((ad, domain))
            return CheckItem(label=etiket, status="healthy", value="ok")
        return f

    monkeypatch.setattr(modul, "do_whois", yap("whois", "WHOIS / Alan Adı"))
    monkeypatch.setattr(modul, "do_dns_ns", yap("ns", "DNS / NS Kayıtları"))
    monkeypatch.setattr(modul, "do_dns_a", yap("a", "DNS / A Kaydı"))
    monkeypatch.setattr(modul, "do_dns_mx", yap("mx", "DNS / MX Kaydı"))

    async def ssl_(domain):
        cagrilar.append(("ssl", domain))
        return CheckItem(label="SSL Sertifika", status="healthy", value="ok")

    async def http_(domain):
        cagrilar.append(("http", domain))
        return CheckItem(label="HTTP Erişim", status="healthy", value="200 OK"), 200

    monkeypatch.setattr(modul, "do_ssl", ssl_)
    monkeypatch.setattr(modul, "do_http", http_)


def _cozum(monkeypatch, davranis):
    async def coz(host, port=0):
        if davranis == "genel":
            return ["192.0.2.1"]
        if davranis == "cozulemedi":
            raise CozumlenemediHatasi(400, f"Alan adı çözümlenemedi: {host}")
        raise HTTPException(400, "Hedef özel / yerel bir adrese çözümleniyor")
    monkeypatch.setattr(qc, "resolve_public_ips_async", coz)


def test_hizli_kontrol_www_icin_kaydi_apexe_sorar(istemci, monkeypatch):
    cagrilar = []
    _sahte_kontroller(monkeypatch, qc, cagrilar)
    _cozum(monkeypatch, "genel")
    r = istemci.post("/api/quick-check/", json={"domain": "www.ornek.com"})
    assert r.status_code == 200
    d = dict(cagrilar)
    assert d["whois"] == d["ns"] == d["mx"] == "ornek.com"
    assert d["a"] == d["ssl"] == d["http"] == "www.ornek.com"


def test_hizli_kontrol_cozulemeyen_alan_adinda_whois_gosterir(istemci, monkeypatch):
    cagrilar = []
    _sahte_kontroller(monkeypatch, qc, cagrilar)
    _cozum(monkeypatch, "cozulemedi")
    r = istemci.post("/api/quick-check/", json={"domain": "suresi-dolmus.com"})
    assert r.status_code == 200, r.text
    etiketler = {c["label"]: c for c in r.json()["checks"]}
    assert etiketler["WHOIS / Alan Adı"]["value"] == "ok"
    assert etiketler["HTTP Erişim"]["status"] == "error"
    assert etiketler["HTTP Erişim"]["value"] == "Alan adı çözülemiyor"
    assert etiketler["SSL Sertifika"]["status"] == "info"
    # Dışarı bağlanan kontroller hiç başlatılmadı
    assert not {"ssl", "http"} & {ad for ad, _ in cagrilar}


def test_hizli_kontrol_ozel_adres_hala_400(istemci, monkeypatch):
    _sahte_kontroller(monkeypatch, qc, [])
    _cozum(monkeypatch, "ozel")
    r = istemci.post("/api/quick-check/", json={"domain": "ic.ornek.com"})
    assert r.status_code == 400


def test_genel_bakis_cozulemeyen_alan_adinda_kart_doner(istemci, monkeypatch):
    cagrilar = []
    _sahte_kontroller(monkeypatch, gb, cagrilar)
    _cozum(monkeypatch, "cozulemedi")

    async def eposta(domain):
        return gb.Kart(id="eposta", baslik="E-posta", durum="healthy")
    monkeypatch.setattr(gb, "_eposta_karti", eposta)

    r = istemci.post("/api/genel-bakis/", json={"domain": "suresi-dolmus.com"})
    assert r.status_code == 200, r.text
    kartlar = {k["id"]: k for k in r.json()["kartlar"]}
    assert kartlar["http"]["durum"] == "error"
    assert kartlar["blacklist"]["durum"] == "info"
    assert not {"ssl", "http"} & {ad for ad, _ in cagrilar}
