"""DoS sınırları — tek auth'suz istekle paneli düşüren/kilitleyen yollar.

Tek worker + tek event loop: bellek tüketen ya da süresiz bekleyen tek bir
istek bütün paneli (SSH/RDP/FTP oturumları dahil) etkiler. Bu dosya 22 Ara
2026 incelemesinin 4. maddesini sabitler.

Ağ gerekmez: yerel sunucular + çözümleme monkeypatch'i.
"""
import asyncio
import time

import httpx
import pytest

from routers import quick_check as qc


@pytest.fixture(autouse=True)
def _loopback_test_sunuculari(monkeypatch):
    """Test sunucuları 127.0.0.1'de; vekile `sabit` olarak o verilir. Kendi
    IP port kuralı (egress_proxy → kendi_ip_portu_yasak) loopback'i "panelin
    kendisi" sayar — üretimde sabit IP her zaman doğrulanmış GENEL bir
    adrestir. Kural yalnızca 127.0.0.1 için gevşetilir; başka her IP gerçek
    kuraldan geçer."""
    import egress_proxy
    asil = egress_proxy.kendi_ip_portu_yasak
    monkeypatch.setattr(egress_proxy, "kendi_ip_portu_yasak",
                        lambda ip, port: False if str(ip) == "127.0.0.1" else asil(ip, port))


async def _sunucu(isle):
    srv = await asyncio.start_server(isle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


@pytest.fixture
def yerel(monkeypatch):
    """Her ad 127.0.0.1'e 'doğrulanır' — testin bağlantı hedefini bilmesi için."""
    async def coz(host, port=0):
        return ["127.0.0.1"]
    monkeypatch.setattr(qc, "resolve_public_ips_async", coz)


# ── Hızlı Kontrol erişim satırı ──────────────────────────────────────────────

def test_govde_okunmaz(yerel):
    """Başlıktan sonra gövde hiç gelmese (ya da gzip bombası olsa) bile
    erişim kontrolü başlıklarla biter. Eskiden client.get() gövdenin
    tamamını bekliyor ve belleğe açıyordu."""
    async def isle(okuyucu, yazici):
        await okuyucu.readuntil(b"\r\n\r\n")
        yazici.write(b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n"
                     b"Content-Length: 10000000000\r\n\r\n")
        await yazici.drain()
        # Gövde asla gelmez. İstemci gövdeyi okumadan bağlantıyı kapatmalı:
        # read() o kapanışta EOF ile döner (kapatmazsa test zaman aşımına düşer).
        await asyncio.wait_for(okuyucu.read(), 10)
        yazici.close()

    async def senaryo():
        srv, port = await _sunucu(isle)
        async with srv:
            t = time.monotonic()
            async with httpx.AsyncClient(timeout=8, follow_redirects=False) as c:
                r = await qc._safe_get(c, f"http://ornek.test:{port}/")
            return r.status_code, time.monotonic() - t

    durum, sure = asyncio.run(senaryo())
    assert durum == 200
    assert sure < 3, f"gövde beklendi: {sure:.1f} sn"


def test_dogrulanan_ipye_baglanir_host_basligi_korunur(yerel):
    """Rebinding: ad bir kez çözülür, bağlantı O IP'ye kurulur. Eskiden
    client.get(url) adı ikinci kez çözüyordu. 'ornek.test' sistemde
    çözülmez; bağlantının kurulabilmesi IP'ye gidildiğinin kanıtıdır."""
    gorulen = {}

    async def isle(okuyucu, yazici):
        bas = (await okuyucu.readuntil(b"\r\n\r\n")).decode()
        gorulen["host"] = [s for s in bas.split("\r\n") if s.lower().startswith("host:")][0]
        yazici.write(b"HTTP/1.1 204 No Content\r\n\r\n")
        await yazici.drain()
        yazici.close()

    async def senaryo():
        srv, port = await _sunucu(isle)
        async with srv:
            async with httpx.AsyncClient(timeout=8, follow_redirects=False) as c:
                return await qc._safe_get(c, f"http://ornek.test:{port}/yol"), port

    r, port = asyncio.run(senaryo())
    assert r.status_code == 204
    assert gorulen["host"] == f"Host: ornek.test:{port}"
    assert r.url == f"http://ornek.test:{port}/yol"           # IP değil, ad


def test_yonlendirme_her_adimda_dogrulanir(monkeypatch):
    cozulen = []

    async def coz(host, port=0):
        cozulen.append(host)
        if host == "ic.test":
            from fastapi import HTTPException
            raise HTTPException(400, "özel adres")
        return ["127.0.0.1"]

    monkeypatch.setattr(qc, "resolve_public_ips_async", coz)

    async def isle(okuyucu, yazici):
        await okuyucu.readuntil(b"\r\n\r\n")
        yazici.write(b"HTTP/1.1 302 Found\r\nLocation: http://ic.test:6379/\r\n\r\n")
        await yazici.drain()
        yazici.close()

    async def senaryo():
        srv, port = await _sunucu(isle)
        async with srv:
            async with httpx.AsyncClient(timeout=8, follow_redirects=False) as c:
                await qc._safe_get(c, f"http://ornek.test:{port}/")

    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        asyncio.run(senaryo())
    assert cozulen == ["ornek.test", "ic.test"]


def test_ipv6_hedef_koseli_parantezle_kurulur():
    u = httpx.URL("https://ornek.test:8443/a?b=1").copy_with(host="2001:db8::1")
    assert str(u) == "https://[2001:db8::1]:8443/a?b=1"


def test_erisim_kontrolunun_toplam_suresi_var(monkeypatch):
    """Başlıkları damla damla gönderen sunucu: httpx'in adım başına zaman
    aşımı tetiklenmez; toplam sınır yoksa istek ve kelepçe yuvası takılı kalır."""
    async def yavas(client, url):
        await asyncio.sleep(30)

    monkeypatch.setattr(qc, "_safe_get", yavas)
    monkeypatch.setattr(qc, "_HTTP_TOPLAM_SURE", 0.5)
    t = time.monotonic()
    item, kod = asyncio.run(qc.do_http("ornek.com"))
    assert time.monotonic() - t < 3
    assert (item.status, item.value, kod) == ("error", "Zaman aşımı", None)


# ── Site Hızı ────────────────────────────────────────────────────────────────

from routers import site_speed as ss                       # noqa: E402
from routers.site_speed import engine, timing               # noqa: E402


def test_bas_damlatan_sunucu_olcumu_tutamaz(monkeypatch):
    async def isle(okuyucu, yazici):
        await okuyucu.readuntil(b"\r\n\r\n")
        try:
            for _ in range(100):
                yazici.write(b"H")                  # saniyede bir bayt başlık
                await yazici.drain()
                await asyncio.sleep(1)
        except ConnectionError:
            pass

    monkeypatch.setattr(timing, "_RUN_TOPLAM", 1.0)

    async def senaryo():
        srv, port = await _sunucu(isle)
        async with srv:
            t = time.monotonic()
            r = await timing._single_run("ornek.test", "127.0.0.1", "/", port, use_tls=False)
            return r, time.monotonic() - t

    r, sure = asyncio.run(senaryo())
    assert r["status"] == 0
    assert sure < 3


def test_strateji_tekrari_ve_uzunlugu(istemci, monkeypatch):
    cagri = {}

    async def coz(host, port=0):
        return ["192.0.2.1"]

    async def calistir(is_id, domain, stratejiler):
        cagri["stratejiler"] = stratejiler

    monkeypatch.setattr(ss, "resolve_public_ips_async", coz)
    monkeypatch.setattr(ss, "_calistir", calistir)
    ss._ISLER.clear()

    r = istemci.post("/api/site-speed/run",
                     json={"domain": "ornek.com", "stratejiler": ["mobile"] * 1000})
    assert r.status_code == 422                     # en fazla 2 öğe

    r = istemci.post("/api/site-speed/run",
                     json={"domain": "ornek.com", "stratejiler": ["mobile", "mobile"]})
    assert r.status_code == 200
    assert cagri["stratejiler"] == ["mobile"]
    ss._ISLER.clear()


def test_supurucu_calisan_isi_silmez(monkeypatch):
    ss._ISLER.clear()
    eski = time.time() - ss._IS_TTL - 10
    ss._ISLER["calisan"] = {"durum": "calisiyor", "olusturma": eski}
    ss._ISLER["biten"] = {"durum": "bitti", "olusturma": eski}
    ss._supur()
    assert "calisan" in ss._ISLER and "biten" not in ss._ISLER
    ss._ISLER.clear()


def test_isin_toplam_omru_var(monkeypatch):
    async def asla_bitmez(is_id, domain, stratejiler):
        await asyncio.sleep(60)

    monkeypatch.setattr(ss, "_calistir_ic", asla_bitmez)
    monkeypatch.setattr(ss, "_IS_AZAMI_SURE", 0.3)
    ss._ISLER.clear()
    ss._ISLER["x"] = {"durum": "calisiyor", "ilerleme": 0, "adim": "", "domain": "d",
                      "hata": None, "sonuc": None, "olusturma": time.time()}
    asyncio.run(ss._calistir("x", "d", ["mobile"]))
    assert ss._ISLER["x"]["durum"] == "hata"
    ss._ISLER.clear()


def _chromium_var() -> bool:
    try:
        import os
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            return os.path.exists(p.chromium.executable_path)
    except Exception:
        return False


@pytest.mark.tarayici
@pytest.mark.skipif(not _chromium_var(), reason="Chromium kurulu değil")
def test_donan_sayfa_olcum_thread_ini_kilitleyemez():
    """`for(;;){}` çalıştıran sayfa: evaluate hiç dönmez. Eskiden tek
    worker'lı havuz sunucu yeniden başlayana kadar kilitli kalıyordu."""
    import http.server
    import socketserver
    import threading

    class Isleyici(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/don":
                govde = (b"<title>don</title><script>document.addEventListener("
                         b"'DOMContentLoaded',()=>setTimeout(()=>{for(;;){}},50))</script>")
            else:
                govde = b"<title>normal</title><p>merhaba</p>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(govde)))
            self.end_headers()
            self.wfile.write(govde)

        def log_message(self, *a):
            pass

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Isleyici)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    taban = f"http://izinli.test:{srv.server_address[1]}"

    async def senaryo():
        t = time.monotonic()
        with pytest.raises(asyncio.TimeoutError):
            await engine._sinirli_olc(taban + "/don", "izinli.test", "127.0.0.1", "desktop", 12)
        donma = time.monotonic() - t
        # Havuz serbest kalmış olmalı: sıradaki ölçüm normal sürede biter
        t = time.monotonic()
        sonuc = await engine._sinirli_olc(taban + "/", "izinli.test", "127.0.0.1", "desktop", 60)
        return donma, time.monotonic() - t, sonuc

    try:
        donma, sonraki, sonuc = asyncio.run(senaryo())
    finally:
        srv.shutdown()
        srv.server_close()
    assert donma < 12 + 16, donma
    assert sonuc["baslik"] == "normal"
    assert sonraki < 40, sonraki


# ── DKIM keşif kuyruğu ───────────────────────────────────────────────────────

def test_dkim_kesif_kuyrugunun_tavani_var(monkeypatch):
    """Yanıt vermeyen nameserver'lı alan adlarıyla kuyruk sınırsız büyüyordu."""
    import routers.dns_toolbox as dt

    def yavas(domain, sel):
        time.sleep(0.5)
        return None

    monkeypatch.setattr(dt, "_try_dkim_selector", yavas)

    async def senaryo():
        gorevler = [asyncio.create_task(dt._dkim_auto_discover(f"x{i}.test"))
                    for i in range(dt._KESIF_KUYRUK_SINIRI)]
        await asyncio.sleep(0.05)
        with pytest.raises(dt.KesifMesgul):
            await dt._dkim_auto_discover("fazla.test")
        for g in gorevler:
            g.cancel()
        await asyncio.gather(*gorevler, return_exceptions=True)
        assert dt._kesif_bekleyen == 0, "iptal edilen keşif sayaçtan düşmedi"

    asyncio.run(senaryo())


@pytest.mark.network        # MX/SPF/DMARC genel DNS'e sorulur
def test_mail_sagligi_kesif_mesgulse_dkim_bilinmiyor_der(istemci, monkeypatch):
    import routers.mail_health as mh

    async def mesgul(domain):
        raise mh.KesifMesgul()

    monkeypatch.setattr(mh, "_dkim_auto_discover", mesgul)
    r = istemci.post("/api/mail-health/check", json={"domain": "example.com"})
    assert r.status_code == 200, r.text
    dkim = [c for c in r.json()["checks"] if c["label"] == "DKIM"][0]
    assert (dkim["status"], dkim["value"]) == ("info", "Kontrol edilemedi")


def test_genel_bakis_hizli_kontrol_kelepcesini_alir(istemci, monkeypatch):
    """Aynı havuzu paylaşan iki uç; Genel Bakış kelepçesiz çağırınca havuz
    boyutu varsayımı bozuluyordu."""
    from routers import genel_bakis as gb
    from routers.quick_check import CheckItem
    gorulen = []

    async def kontrol(domain):
        gorulen.append(qc._QC_KELEPCE._value)
        return CheckItem(label="x", status="healthy")

    async def http_(domain):
        return CheckItem(label="HTTP Erişim", status="healthy"), 200

    async def kart(domain):
        return gb.Kart(id="k", baslik="k", durum="healthy")

    async def coz(host, port=0):
        return ["192.0.2.1"]

    for ad in ("do_whois", "do_dns_ns", "do_dns_a", "do_dns_mx", "do_ssl"):
        monkeypatch.setattr(gb, ad, kontrol)
    monkeypatch.setattr(gb, "do_http", http_)
    monkeypatch.setattr(gb, "_eposta_karti", kart)
    monkeypatch.setattr(gb, "_blacklist_karti", kart)
    monkeypatch.setattr(qc, "resolve_public_ips_async", coz)

    once = qc._QC_KELEPCE._value
    r = istemci.post("/api/genel-bakis/", json={"domain": "ornek.com"})
    assert r.status_code == 200, r.text
    assert gorulen and all(v == once - 1 for v in gorulen), (once, gorulen)
    assert qc._QC_KELEPCE._value == once           # geri bırakıldı
