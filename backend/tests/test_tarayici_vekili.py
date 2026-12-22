"""Tarayıcı çıkış vekili (egress_proxy) — ekran görüntüsü ve Site Hızı'nın SSRF kapısı.

22 Ara 2026 incelemesi, eski `page.route` kancasının yönlendirmeyi, WebSocket'i,
Service Worker'ı ve popup'ı GÖRMEDİĞİNİ yerelde kanıtladı: `saldirgan.com →
302 → 127.0.0.1` iç sayfayı ekran görüntüsüne sokuyordu. Bu dosya iki katmanda
ölçer:

  1. Vekilin kendisi (ham soketle, tarayıcısız): iç hedefi reddediyor mu,
     sabitlenmiş hostu geçiriyor mu, bağlantıyı tek isteğe kilitliyor mu.
  2. GERÇEK uç kodu (`_sync_screenshot`, `_sync_olc`) + gerçek Chromium:
     saldırgan sayfasının her kaçış yolu iç sunucuya ulaşamıyor mu.

Ağ gerekmez. "Saldırgan sitesi" `izinli.test` adıyla 127.0.0.1'e SABİTLENİR —
uçların doğrulanmış IP'yi vekile verdiği yolun aynısı; iç sunucu ise sabitsiz
bir 127.0.0.1 portudur ve vekil onu kendi kapısıyla reddetmelidir.
"""
import http.server
import os
import socket
import socketserver
import threading

import pytest

from egress_proxy import tarayici_argumanlari, tarayici_vekili


# ── Yerel sunucular ──────────────────────────────────────────────────────────

class _Sunucular:
    def __init__(self):
        self.isabet: list[tuple[str, str, dict]] = []
        self._liste = []

    def ac(self, ad, isleyici_fabrikasi) -> int:
        kayit = self.isabet

        class Isleyici(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                kayit.append((ad, self.path, dict(self.headers)))
                isleyici_fabrikasi(self)

            def log_message(self, *a):
                pass

        s = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Isleyici)
        s.daemon_threads = True
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self._liste.append(s)
        return s.server_address[1]

    def kapat(self):
        for s in self._liste:
            s.shutdown()
            s.server_close()

    def ic_isabetler(self):
        return [(yol) for ad, yol, _ in self.isabet if ad == "ic"]


@pytest.fixture
def sunucular():
    s = _Sunucular()
    yield s
    s.kapat()


def _yanit(h, govde: bytes, kod=200, ek=()):
    h.send_response(kod)
    for a, d in ek:
        h.send_header(a, d)
    h.send_header("Content-Type", "text/html; charset=utf-8")
    h.send_header("Content-Length", str(len(govde)))
    h.end_headers()
    h.wfile.write(govde)


def _ham(port: int, istek: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(istek)
        parcalar = []
        while True:
            veri = s.recv(65536)
            if not veri:
                break
            parcalar.append(veri)
    return b"".join(parcalar)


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


# ── 1. Vekil (tarayıcısız) ───────────────────────────────────────────────────

@pytest.mark.parametrize("hedef", ["127.0.0.1", "localhost", "[::1]", "10.0.0.5",
                                   "169.254.169.254", "[::ffff:127.0.0.1]"])
def test_connect_ic_hedefe_403(hedef):
    with tarayici_vekili() as v:
        yanit = _ham(v.port, f"CONNECT {hedef}:443 HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    assert yanit.startswith(b"HTTP/1.1 403"), yanit[:80]


@pytest.mark.parametrize("url", ["http://127.0.0.1:8000/api/health",
                                 "http://localhost:6379/",
                                 "http://[::1]/",
                                 "http://0.0.0.0/"])
def test_duz_http_ic_hedefe_403(url):
    with tarayici_vekili() as v:
        yanit = _ham(v.port, f"GET {url} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    assert yanit.startswith(b"HTTP/1.1 403"), yanit[:80]


@pytest.mark.parametrize("istek", [
    b"GET /goreli HTTP/1.1\r\nHost: x\r\n\r\n",             # origin-form
    b"GET ftp://ornek.com/ HTTP/1.1\r\nHost: x\r\n\r\n",     # http dışı şema
    b"CONNECT ornek.com HTTP/1.1\r\n\r\n",                   # portsuz
    b"CONNECT ornek.com:99999 HTTP/1.1\r\n\r\n",             # aralık dışı
    b"G\x00T http://ornek.com/ HTTP/1.1\r\n\r\n",            # bozuk yöntem
])
def test_bozuk_istek_reddedilir(istek):
    with tarayici_vekili() as v:
        yanit = _ham(v.port, istek)
    assert yanit.startswith(b"HTTP/1.1 4"), yanit[:80]


def test_sabit_host_gecer_ve_tek_istege_kilitlenir(sunucular):
    port = sunucular.ac("dis", lambda h: _yanit(h, b"merhaba"))
    with tarayici_vekili({"izinli.test": "127.0.0.1"}) as v:
        yanit = _ham(v.port, (
            f"GET http://izinli.test:{port}/yol?a=1 HTTP/1.1\r\n"
            f"Host: izinli.test:{port}\r\nProxy-Connection: keep-alive\r\n\r\n"
        ).encode())
    bas, _, govde = yanit.partition(b"\r\n\r\n")
    assert bas.startswith(b"HTTP/1.0 200") or bas.startswith(b"HTTP/1.1 200")
    assert govde == b"merhaba"
    # Yanıt bağlantıyı kapatmaya zorlanır → Chromium bu vekil bağlantısını
    # başka bir host için yeniden kullanamaz
    assert b"connection: close" in bas.lower()

    _, yol, basliklar = sunucular.isabet[0]
    assert yol == "/yol?a=1"                                  # origin-form
    kucuk = {k.lower(): v for k, v in basliklar.items()}
    assert "proxy-connection" not in kucuk
    assert kucuk.get("connection") == "close"


def test_sabit_host_connect_tuneli(sunucular):
    port = sunucular.ac("dis", lambda h: _yanit(h, b"tunel"))
    with tarayici_vekili({"izinli.test": "127.0.0.1"}) as v:
        yanit = _ham(v.port, (
            f"CONNECT izinli.test:{port} HTTP/1.1\r\n\r\n"
            f"GET / HTTP/1.1\r\nHost: izinli.test\r\nConnection: close\r\n\r\n"
        ).encode())
    assert yanit.startswith(b"HTTP/1.1 200 Connection Established")
    assert yanit.endswith(b"tunel")


class _HamSunucu:
    """Bağlantı başına verilen yanıtı yazan, gelen her baytı kaydeden TCP sunucusu.

    `http.server` kullanılmaz: testler tam olarak kötü niyetli bir sunucunun
    yapacağı bayt dizilerini (100 Continue + keep-alive, çıplak LF) ister.
    """

    def __init__(self, yanit: bytes, kapatma: bool = False):
        self.alinan: list[bytes] = []
        self.eof_goruldu = threading.Event()
        self._s = socket.socket()
        self._s.bind(("127.0.0.1", 0))
        self._s.listen(16)
        self.port = self._s.getsockname()[1]
        self._yanit, self._kapatma = yanit, kapatma
        threading.Thread(target=self._dongu, daemon=True).start()

    def _dongu(self):
        while True:
            try:
                b, _ = self._s.accept()
            except OSError:
                return
            threading.Thread(target=self._bag, args=(b,), daemon=True).start()

    def _bag(self, b):
        b.settimeout(3)
        veri = b""
        try:
            veri = b.recv(65536)
            if self._yanit:
                b.sendall(self._yanit)
            while True:                    # keep-alive: kapatmadan bekle
                ek = b.recv(65536)
                if not ek:
                    self.eof_goruldu.set()
                    break
                veri += ek
        except OSError:
            pass
        finally:
            self.alinan.append(veri)
            b.close()

    def kapat(self):
        self._s.close()


def test_100_continue_tek_istek_kilidini_acmaz():
    """Bağımsız incelemede yeniden üretildi: ilk başlık bloğu 100 Continue
    olunca `Connection: close` ona yazılıyor, asıl yanıt keep-alive gidiyordu."""
    srv = _HamSunucu(b"HTTP/1.1 100 Continue\r\n\r\n"
                     b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
    try:
        with tarayici_vekili({"izinli.test": "127.0.0.1"}) as v:
            iki_istek = (f"GET http://izinli.test:{srv.port}/bir HTTP/1.1\r\nHost: x\r\n\r\n"
                         f"GET http://izinli.test:{srv.port}/iki HTTP/1.1\r\nHost: x\r\n\r\n")
            with socket.create_connection(("127.0.0.1", v.port), timeout=10) as s:
                s.sendall(iki_istek.encode())
                s.settimeout(5)
                yanit = b""
                while b"ok" not in yanit:
                    parca = s.recv(65536)
                    if not parca:
                        break
                    yanit += parca
    finally:
        srv.kapat()
    son_baslik = yanit.split(b"\r\n\r\n")[-2].lower()
    assert son_baslik.startswith(b"http/1.1 200")
    assert b"connection: close" in son_baslik
    # Gövde sonrası gelen ikinci istek upstream'e İLETİLMEDİ
    assert all(b"/iki" not in a for a in srv.alinan), srv.alinan


def test_ciplak_lf_yanit_basligi_iletilmez():
    # LF ile ayrılmış başlıklar, blok yine CRLFCRLF ile biter: vekil satır
    # sonlarını farklı sayarsa enjekte ettiği `Connection: close` Chromium'un
    # gördüğü başlıklarla örtüşmez.
    srv = _HamSunucu(b"HTTP/1.1 200 OK\nContent-Length: 2\nX-A: b\r\n\r\nok")
    try:
        with tarayici_vekili({"izinli.test": "127.0.0.1"}) as v:
            yanit = _ham(v.port, f"GET http://izinli.test:{srv.port}/ HTTP/1.1\r\n"
                                 f"Host: x\r\n\r\n".encode())
    finally:
        srv.kapat()
    assert yanit == b""


def test_parcali_istek_govdesi_reddedilir():
    with tarayici_vekili({"izinli.test": "127.0.0.1"}) as v:
        yanit = _ham(v.port, b"POST http://izinli.test:9/ HTTP/1.1\r\nHost: x\r\n"
                             b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n")
    assert yanit.startswith(b"HTTP/1.1 403")


def test_istemci_rst_upstreami_sizdirmaz():
    """İstemci 200 yazılmadan RST ile kapanınca upstream soketi GC'ye kadar
    açık kalıyordu (bağımsız inceleme, yeniden üretildi)."""
    import asyncio

    cozumde = threading.Event()

    async def yavas(host, port):
        cozumde.set()
        await asyncio.sleep(0.3)
        return ["127.0.0.1"]

    srv = _HamSunucu(b"")
    try:
        with tarayici_vekili(cozumleyici=yavas) as v:
            s = socket.create_connection(("127.0.0.1", v.port), timeout=5)
            s.sendall(f"CONNECT yavas.test:{srv.port} HTTP/1.1\r\n\r\n".encode())
            # RST, vekil isteği KABUL EDİP işlemeye başladıktan sonra gitmeli.
            # Bağlantı sahibi kontrolü (6. madde) kabulün ilk işidir: RST ondan
            # önce gelirse soket çekirdekte yok olur, kontrol reddeder ve
            # upstream hiç açılmaz — sızıntı yok ama bu test o senaryoyu ölçmez.
            assert cozumde.wait(3), "vekil isteği işlemeye başlamadı"
            import struct
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            s.close()                                    # RST
            # Vekil hâlâ açıkken upstream kapanmış olmalı — kapat()'a ve GC'ye
            # güvenmeden
            assert srv.eof_goruldu.wait(3), "upstream soketi kapatılmadı"
    finally:
        srv.kapat()


def test_dns_kelepcesi_thread_bitene_kadar_tutulur(monkeypatch):
    """Yanıt vermeyen nameserver: wait_for dolsa da thread meşgul kalır.
    Kelepçe zaman aşımında bırakılsaydı tek sayfa havuzu doldururdu."""
    import time as _time
    import egress_proxy

    aktif, en_cok, kilit = [0], [0], threading.Lock()

    def yavas_coz(host, port=0):
        with kilit:
            aktif[0] += 1
            en_cok[0] = max(en_cok[0], aktif[0])
        try:
            _time.sleep(1.5)
            raise OSError("yanıt yok")
        finally:
            with kilit:
                aktif[0] -= 1

    monkeypatch.setattr(egress_proxy, "resolve_public_ips", yavas_coz)
    monkeypatch.setattr(egress_proxy, "_DNS_SURESI", 0.3)
    with tarayici_vekili() as v:
        soketler = []
        for i in range(12):
            s = socket.create_connection(("127.0.0.1", v.port), timeout=5)
            s.sendall(f"CONNECT a{i}.yavas.test:443 HTTP/1.1\r\n\r\n".encode())
            soketler.append(s)
        _time.sleep(2.5)
        for s in soketler:
            s.close()
    assert en_cok[0] <= egress_proxy._VEKIL_BASI_DNS, en_cok[0]


# ── Bağlantı sahibi (6. madde) ───────────────────────────────────────────────
# Vekil 127.0.0.1'de; makinedeki diğer kullanıcılar (www-data, mysql…) da
# bağlanabiliyordu. Yalnızca servisin kendi UID'si kabul edilir. Yukarıdaki
# bütün testler ve tarayıcı testleri GERÇEK kontrolden geçerek çalışır —
# aynı kullanıcının bağlantısının reddedilmediğinin kanıtı onlardır.

def _bagli_cift():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    istemci = socket.create_connection(srv.getsockname())
    kabul, _ = srv.accept()
    srv.close()
    return istemci, kabul


def test_baglanti_sahibi_kendi_soketini_bulur():
    from egress_proxy import baglanti_sahibi
    istemci, kabul = _bagli_cift()
    try:
        assert baglanti_sahibi(kabul.getpeername(), kabul.getsockname()) == os.geteuid()
    finally:
        istemci.close()
        kabul.close()


def test_baglanti_sahibi_istemcinin_soketine_bakar():
    """Yön hatası her şeyi geçirirdi: vekilin KABUL ettiği soket hep bizimdir.

    İstemci kapanınca onun soketi yetim kalır (uid 0, inode 0), vekil
    tarafındaki soket ise hâlâ bizimdir. Doğru yön → None; ters yön → uid.
    Aynı durum "bağlan, isteği yaz, hemen kapat" saldırısıdır.
    """
    import time as _time
    from egress_proxy import baglanti_sahibi
    istemci, kabul = _bagli_cift()
    try:
        peer, yerel = kabul.getpeername(), kabul.getsockname()
        istemci.close()
        _time.sleep(0.05)
        assert baglanti_sahibi(peer, yerel) is None
        assert baglanti_sahibi(yerel, peer) == os.geteuid()   # ters yön: vekilin soketi
    finally:
        kabul.close()


def test_baglanti_sahibi_olmayan_soket_none():
    from egress_proxy import baglanti_sahibi
    assert baglanti_sahibi(("127.0.0.1", 1), ("127.0.0.1", 2)) is None


@pytest.mark.parametrize("sahip", [4242, None])
def test_yabanci_kullanici_vekili_kullanamaz(monkeypatch, sunucular, sahip):
    """Başka UID (ya da belirlenemeyen sahip): tek bayt yanıt yok, hedefe
    bağlantı yok, istek okunmadan kapanır."""
    import time as _time
    import egress_proxy
    monkeypatch.setattr(egress_proxy, "baglanti_sahibi", lambda i, v: sahip)
    port = sunucular.ac("dis", lambda h: _yanit(h, b"gizli"))
    with tarayici_vekili({"izinli.test": "127.0.0.1"}) as v:
        bas = _time.monotonic()
        try:
            yanit = _ham(v.port, f"GET http://izinli.test:{port}/ HTTP/1.1\r\n"
                                 f"Host: izinli.test\r\n\r\n".encode())
        except ConnectionResetError:
            yanit = b""      # okunmamış veriyle kapatılan soket RST yollar — o da ret
        assert yanit == b""
        # İstek hiç gönderilmese de başlık süresini (10 sn) beklemeden kapanır
        with socket.create_connection(("127.0.0.1", v.port), timeout=5) as s:
            assert s.recv(1) == b""
        assert _time.monotonic() - bas < 3
    assert sunucular.isabet == []


def test_yabanci_baglantilar_kotayi_doldurmaz(monkeypatch, sunucular):
    """Yabancının açık tuttuğu bağlantılar 64'lük kotadan yer kaplamaz;
    bizim isteğimiz 503 almaz."""
    import egress_proxy
    gercek = egress_proxy.baglanti_sahibi
    yabanci_portlar = set()
    monkeypatch.setattr(egress_proxy, "baglanti_sahibi",
                        lambda i, v: 4242 if i[1] in yabanci_portlar else gercek(i, v))
    port = sunucular.ac("dis", lambda h: _yanit(h, b"tamam"))
    acik = []
    with tarayici_vekili({"izinli.test": "127.0.0.1"}) as v:
        try:
            for _ in range(egress_proxy._ESZAMANLI_SINIR + 36):
                s = socket.socket()
                s.bind(("127.0.0.1", 0))
                yabanci_portlar.add(s.getsockname()[1])
                s.connect(("127.0.0.1", v.port))
                acik.append(s)
            yanit = _ham(v.port, f"GET http://izinli.test:{port}/ HTTP/1.1\r\n"
                                 f"Host: izinli.test\r\n\r\n".encode())
        finally:
            for s in acik:
                s.close()
    assert yanit.split(b" ", 2)[1] == b"200", yanit[:60]


def test_vekil_kapaninca_port_kapanir():
    with tarayici_vekili() as v:
        port = v.port
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=2).close()


def test_chromium_argumanlari_loopback_muafiyetini_kaldirir():
    args = tarayici_argumanlari(4321)
    assert "--proxy-server=http://127.0.0.1:4321" in args
    # Bu satır olmazsa Chromium 127.0.0.1/localhost'u vekilsiz, DOĞRUDAN açar
    assert "--proxy-bypass-list=<-loopback>" in args


# ── Route kancası (ucuz ikinci katman) ───────────────────────────────────────

class _Rota:
    def __init__(self):
        self.sonuc = None

    def abort(self):
        self.sonuc = "abort"

    def continue_(self):
        self.sonuc = "continue"


class _Istek:
    def __init__(self, url):
        self.url = url


@pytest.mark.parametrize("url,beklenen", [
    ("https://ornek.com/a.js", "continue"),     # isim: kararı vekil verir
    ("http://93.184.216.34/", "continue"),
    ("http://10.0.0.1/", "abort"),
    ("http://[::1]:8000/", "abort"),
    ("file:///etc/passwd", "abort"),
    ("chrome://settings", "abort"),
])
def test_route_kancasi(url, beklenen):
    from net_validation import make_playwright_route_guard
    r = _Rota()
    make_playwright_route_guard()(r, _Istek(url))
    assert r.sonuc == beklenen


# ── 2. Gerçek uç kodu + gerçek Chromium ──────────────────────────────────────

def _chromium_var() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            return os.path.exists(p.chromium.executable_path)
    except Exception:
        return False


tarayici = pytest.mark.skipif(not _chromium_var(), reason="Chromium kurulu değil")


@pytest.fixture
def saldirgan(sunucular):
    """Saldırgan sitesi (sabitlenmiş, 'genel') + iç servis (sabitsiz 127.0.0.1)."""
    ic = sunucular.ac("ic", lambda h: _yanit(h, b"<h1>IC GIZLI</h1>"))

    def dis(h):
        if h.path == "/yonlen-ip":
            _yanit(h, b"", 302, [("Location", f"http://127.0.0.1:{ic}/gizli")])
        elif h.path == "/yonlen-ad":
            _yanit(h, b"", 302, [("Location", f"http://localhost:{ic}/gizli")])
        elif h.path == "/yonlen-v6":
            _yanit(h, b"", 302, [("Location", f"http://[::ffff:127.0.0.1]:{ic}/gizli")])
        else:
            _yanit(h, (
                f"<title>dis</title>"
                f"<img src='http://127.0.0.1:{ic}/img'>"
                f"<img src='http://localhost:{ic}/img-ad'>"
                f"<iframe src='http://[::1]:{ic}/iframe-v6'></iframe>"
                f"<script>"
                f"try{{new WebSocket('ws://127.0.0.1:{ic}/ws')}}catch(e){{}}"
                f"try{{fetch('http://127.0.0.1:{ic}/fetch')}}catch(e){{}}"
                f"try{{window.open('http://127.0.0.1:{ic}/popup')}}catch(e){{}}"
                f"try{{navigator.sendBeacon('http://127.0.0.1:{ic}/beacon','x')}}catch(e){{}}"
                f"</script>").encode())

    port = sunucular.ac("dis", dis)
    return f"http://izinli.test:{port}"


@pytest.mark.tarayici
@tarayici
@pytest.mark.parametrize("yol", ["/yonlen-ip", "/yonlen-ad", "/yonlen-v6", "/sayfa"])
def test_ekran_goruntusu_ic_aga_ulasamaz(sunucular, saldirgan, yol):
    from routers.screenshot import _sync_screenshot
    try:
        _sync_screenshot(saldirgan + yol, "izinli.test", "127.0.0.1")
    except Exception:
        pass        # engellenen yönlendirme hata sayfası ya da istisna — ikisi de kabul
    assert any(ad == "dis" for ad, _, _ in sunucular.isabet), "saldırgan sitesi hiç açılmadı"
    assert sunucular.ic_isabetler() == []


@pytest.mark.tarayici
@tarayici
def test_webrtc_udp_vekili_atlayamaz():
    """WebRTC ICE/STUN UDP'si HTTP vekilinden GEÇMEZ; ayrıca kapatılmalı.

    Eski düzende (vekilsiz) sayfa 127.0.0.1'e STUN UDP paketleri
    gönderebiliyordu — iç UDP servislerini yoklamak için bir kanal.
    """
    from playwright.sync_api import sync_playwright

    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.bind(("127.0.0.1", 0))
    u.settimeout(0.5)
    gelen = []

    def dinle():
        for _ in range(10):
            try:
                gelen.append(u.recvfrom(2048))
            except socket.timeout:
                pass

    html = ("<script>const pc=new RTCPeerConnection({iceServers:[{urls:"
            f"'stun:127.0.0.1:{u.getsockname()[1]}'}}]}});pc.createDataChannel('x');"
            "pc.createOffer().then(o=>pc.setLocalDescription(o));</script>")
    t = threading.Thread(target=dinle)
    t.start()
    try:
        with sync_playwright() as p, tarayici_vekili() as v:
            b = p.chromium.launch(headless=True,
                                  args=["--no-sandbox"] + tarayici_argumanlari(v.port))
            sayfa = b.new_page()
            sayfa.set_content(html)
            sayfa.wait_for_timeout(3000)
            b.close()
    finally:
        t.join()
        u.close()
    assert gelen == []


@pytest.mark.tarayici
@tarayici
def test_site_hizi_ic_aga_ulasamaz(sunucular, saldirgan):
    from routers.site_speed import engine
    sonuc = engine._sync_olc(saldirgan + "/sayfa", "izinli.test", "127.0.0.1", "desktop")
    assert sonuc["baslik"] == "dis"                  # ölçüm gerçekten yapıldı
    assert sunucular.ic_isabetler() == []


def test_sabit_host_kendi_ipde_standart_disi_porta_gidemez(monkeypatch):
    """A kaydı panel sunucusunu gösteren alan adı: uçta 443 için doğrulandı;
    sayfa aynı adla :3048'e gidip sunucunun dışarıya kapalı portuna ulaşmasın."""
    import net_validation as nv
    kendi = "192.0.2.77"            # bağlanılmaz: ret, bağlantıdan ÖNCE gelmeli
    monkeypatch.setattr(nv, "yerel_adres_mi", lambda ip: str(ip) == kendi)
    with tarayici_vekili({"saldirgan.test": kendi}) as v:
        yanit = _ham(v.port, b"CONNECT saldirgan.test:3048 HTTP/1.1\r\n\r\n")
    assert yanit.startswith(b"HTTP/1.1 403"), yanit[:80]
    # Standart port serbest kalmalı — bu sunucudaki siteler ölçülebilsin
    assert nv.kendi_ip_portu_yasak(kendi, 443) is False
    assert nv.kendi_ip_portu_yasak(kendi, 3048) is True
