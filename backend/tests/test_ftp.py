"""FTP dosya yöneticisi — yalnızca düz FTP; kötü niyetli sunucuya ve
protokol kaymasına karşı kapılar.

Sunucu tarafı pyftpdlib ile, aynı süreçte, 127.0.0.1 üzerinde kurulur;
dış ağ GEREKMEZ (network işareti yok). Loopback normalde SSRF kapısında
yasaklı olduğu için entegrasyon testleri `loopback_izni` ile o kapıyı
yalnızca loopback için gevşetir; kapının kendisi ayrıca test edilir.

Neden bu testler var — her biri sessizce yanlış sonuç üretebilecek bir yer:
- Protokol kayması: okunmamış tek yanıt sonraki tüm komutları kaydırır
  (DELE'nin sonucu RNFR'ye). Yarıda kesilen indirme ve eşzamanlı istekler.
- Linke girilen özyinelemeli silme: pyftpdlib MLSD'de dizin linkini 'dir'
  gösterir ve PWD'de mantıksal yolu söyler — tek işaretle kör kalınırdı.
- PASV yanıtındaki IP'ye güvenmek: sunucu paneli iç ağa bağlatabilirdi.
- CR/LF enjeksiyonu: yol üzerinden ikinci FTP komutu.
"""
import asyncio
import ftplib
import ipaddress
import logging
import os
import socket
import threading
import time

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler, TLS_FTPHandler
from pyftpdlib.servers import FTPServer
from starlette.requests import Request

import main
from routers.ftp import session as oturum
from routers.ftp.backends import ftp_backend as fb
from routers.ftp.backends.base import FtpBaglantiKoptu, FtpGecersizGirdi, FtpKotaDoldu
from routers.ftp.paths import safe_join

KULLANICI = "teknisyen"
SIFRE = "Gizli-Şifre1"   # ASCII dışı karakter: kimlik bilgisi de UTF-8 gitmeli

logging.getLogger("pyftpdlib").setLevel(logging.CRITICAL)


# ── Altyapı ──────────────────────────────────────────────────────────────────

class _SunucuThread(threading.Thread):
    def __init__(self, srv):
        super().__init__(daemon=True)
        self.srv = srv
        self.dur = threading.Event()

    def run(self):
        while not self.dur.is_set():
            self.srv.serve_forever(timeout=0.01, blocking=False, handle_exit=False)
        self.srv.close_all()


@pytest.fixture
def ftp_sunucu(tmp_path):
    """pyftpdlib sunucusu fabrikası → (port, kök_dizin). Handler ayarları kwargs."""
    calisan = []

    def baslat(handler=FTPHandler, **ayarlar):
        kok = tmp_path / f"kok{len(calisan)}"
        kok.mkdir()
        auth = DummyAuthorizer()
        auth.add_user(KULLANICI, SIFRE, str(kok), perm="elradfmwMT")
        sinif = type("TestHandler", (handler,), {"authorizer": auth, **ayarlar})
        srv = FTPServer(("127.0.0.1", 0), sinif)
        t = _SunucuThread(srv)
        t.start()
        calisan.append(t)
        return srv.socket.getsockname()[1], kok

    yield baslat
    for t in calisan:
        t.dur.set()
        t.join(timeout=5)


class _SahteSunucu:
    """Tek bağlantılık TCP sunucusu; davranış bir fonksiyonla verilir."""

    def __init__(self, davranis):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self._t = threading.Thread(target=self._calis, args=(davranis,), daemon=True)
        self._t.start()

    def _calis(self, davranis):
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        with conn:
            try:
                davranis(conn)
            except OSError:
                pass

    def kapat(self):
        self.sock.close()


@pytest.fixture
def loopback_izni(monkeypatch):
    """SSRF kapısını YALNIZCA loopback için gevşetir (test sunucusu 127.0.0.1)."""
    # Kapı net_validation'da (SSH/RDP/FTP ortak) — yama oraya yapılır
    import net_validation as nv
    asil = nv.yasakli_adres
    asil_yerel = nv.yerel_ag_hedefi_mi
    monkeypatch.setattr(nv, "yasakli_adres", lambda ip: False if ip.is_loopback else asil(ip))
    monkeypatch.setattr(nv, "yerel_ag_hedefi_mi", lambda ip: False if ip.is_loopback else asil_yerel(ip))


@pytest.fixture(scope="module")
def istemci():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _oturumlari_temizle():
    yield
    for s in list(oturum._SESSIONS.values()):
        try:
            s.backend.kill()
            s.backend.close(False)
        except Exception:
            pass
    oturum._SESSIONS.clear()
    oturum._sweeper_task = None


def _baglan(istemci, port, **fazla):
    govde = {"protocol": "ftp", "host": "127.0.0.1", "port": port,
             "username": KULLANICI, "password": SIFRE, **fazla}
    return istemci.post("/api/ftp/session", json=govde)


def _oturum_basligi(istemci, port):
    r = _baglan(istemci, port)
    assert r.status_code == 200, r.text
    return {"X-FTP-Session": r.json()["session_id"]}


def _yukle(istemci, h, dizin, ad, icerik):
    """Yükleme sözleşmesi: ham gövde + yüzde kodlamalı dizin/ad başlıkları."""
    from urllib.parse import quote
    return istemci.post("/api/ftp/upload", content=icerik, headers={
        **h, "Content-Type": "application/octet-stream",
        "X-FTP-Dizin": quote(dizin), "X-FTP-Dosya": quote(ad)})


def _govde_istegi(govde: bytes, parca: int = 64 * 1024):
    """Uç fonksiyonu doğrudan çağıran testler için: gövdeyi parça parça veren istek."""
    parcalar = [govde[i:i + parca] for i in range(0, len(govde), parca)] or [b""]

    async def receive():
        if parcalar:
            p = parcalar.pop(0)
            return {"type": "http.request", "body": p, "more_body": bool(parcalar)}
        return {"type": "http.disconnect"}

    return Request({"type": "http", "method": "POST", "path": "/api/ftp/upload",
                    "headers": [(b"content-type", b"application/octet-stream")],
                    "query_string": b"", "client": ("127.0.0.1", 1), "app": main.app}, receive)


def _backend(port) -> fb.DuzFtpBackend:
    b = fb.DuzFtpBackend("127.0.0.1", port, KULLANICI, zaman_asimi=5)
    b.baglan(SIFRE)
    return b


# ── Ayrıştırıcılar (ağsız) ───────────────────────────────────────────────────

@pytest.mark.parametrize("satir,ad,tip,boyut,octal", [
    ("-rw-r--r--    1 user     group        1234 Jan 15 10:30 index.php", "index.php", "file", 1234, "644"),
    ("drwxr-xr-x    2 user     group        4096 Jan 15  2024 public_html", "public_html", "dir", 4096, "755"),
    ("lrwxrwxrwx    1 user     group          11 Mar  3 09:00 www -> public_html", "www", "link", 11, "777"),
    ("-rw-r--r--    1 user         1234 Jan 15 10:30 grupsuz.txt", "grupsuz.txt", "file", 1234, "644"),
    ("-rwsr-xr-t    1 0        0              10 Dec  1 00:00 adı boşluklu dosya.txt",
     "adı boşluklu dosya.txt", "file", 10, "5755"),
    ("01-15-24  10:30AM       <DIR>          klasor", "klasor", "dir", 0, None),
    ("01-15-24  02:05PM                 5120 rapor.pdf", "rapor.pdf", "file", 5120, None),
])
def test_list_satiri_ayristirilir(satir, ad, tip, boyut, octal):
    g = fb.list_satiri_ayristir(fb.tele(satir))
    assert (g["name"], g["type"], g["size"], g["perm_octal"]) == (ad, tip, boyut, octal)


@pytest.mark.parametrize("ad", ["..", ".", "a/../../etc", "x\x07y"])
def test_list_tehlikeli_adlar_atilir(ad):
    """Kötü niyetli ya da yanlış ayrıştırılmış ad özyinelemeli silmeyi ağaç dışına taşımasın."""
    satir = f"-rw-r--r--    1 u g 1 Jan 15 10:30 {ad}".encode("utf-8").decode("latin-1")
    assert fb.list_satiri_ayristir(satir) is None


def test_mlsx_satiri_ayristirilir():
    g = fb.mlsx_satiri_ayristir("type=file;size=17;modify=20240115103000;unix.mode=0644; .htaccess")
    assert (g["name"], g["type"], g["size"], g["perm_octal"], g["perms"]) == (
        ".htaccess", "file", 17, "644", "-rw-r--r--")
    assert g["mtime"] == 1705314600
    # pyftpdlib Python biçimi + ProFTPD link biçimi
    assert fb.mlsx_satiri_ayristir("type=dir;unix.mode=0o755; a")["perm_octal"] == "755"
    assert fb.mlsx_satiri_ayristir("type=OS.unix=slink:/etc;size=4; disari")["type"] == "link"
    assert fb.mlsx_satiri_ayristir("type=cdir; .") is None
    assert fb.mlsx_satiri_ayristir("type=cdir; /home/u", mlst=True)["type"] == "dir"


def test_kodlama_tel_seviyesinde_bayt_seffaf():
    ad = "türkçe-ĞÜŞİÖÇ ığüşöç.txt"
    assert fb.telden(fb.tele(ad)) == ad
    # UTF-8 olmayan eski ad (cp1254 'ş' = 0xFE): listeleme ÇÖKMEMELİ
    assert fb.telden(b"eski-\xfe.txt".decode("latin-1")) == "eski-ş.txt"


@pytest.mark.parametrize("kotu", ["a\r\nDELE b", "a\nb", "a\rb", "a\x00b", "a\tb", "a\x7fb"])
def test_kontrol_karakteri_sunucuya_gitmez(kotu):
    with pytest.raises(FtpGecersizGirdi):
        fb.tele(kotu)
    with pytest.raises(HTTPException) as e:
        safe_join("/home/u", "/" + kotu)
    assert e.value.status_code == 400


@pytest.mark.parametrize("kok,yol,beklenen", [
    ("/", "/", "/"),                       # normpath "//"yi KORUR — kök eşitliği bozulurdu
    ("/", "//", "/"),
    ("/", "//etc//passwd", "/etc/passwd"),
    ("/", "/../../etc", "/etc"),
    ("/home/u", "/", "/home/u"),
    ("/home/u", "/../../../etc", "/home/u/etc"),
    ("/home/u", "public_html/a", "/home/u/public_html/a"),
    ("/home/u", "/rapor.pdf ", "/home/u/rapor.pdf "),   # sondaki boşluk BAŞKA dosyadır
    ("/home/u", "/ boşlukla", "/home/u/ boşlukla"),
])
def test_safe_join_normalizasyonu(kok, yol, beklenen):
    assert safe_join(kok, yol) == beklenen


def test_pasv_ip_adresine_guvenilmez():
    assert fb._GuvenliFTP.trust_server_pasv_ipv4_address is False


@pytest.mark.parametrize("ip,yasak", [
    ("127.0.0.1", True), ("127.8.8.8", True), ("::1", True), ("::ffff:127.0.0.1", True),
    ("169.254.169.254", True), ("0.0.0.0", True), ("0.1.2.3", True), ("224.0.0.1", True),
    ("fe80::1", True), ("240.0.0.1", True),
    # Özel ağlar bilerek serbest (iç ağdaki hosting sunucuları) — SSH/RDP ile aynı model
    ("10.0.0.5", False), ("192.168.1.10", False), ("172.16.0.1", False), ("8.8.8.8", False),
])
def test_yasakli_adresler(ip, yasak):
    assert oturum._yasakli_adres(ipaddress.ip_address(ip)) is yasak


@pytest.mark.parametrize("hata,tip", [
    (ftplib.error_perm("550 No such file or directory"), FileNotFoundError),
    (ftplib.error_perm("550 Permission denied."), PermissionError),
    (ftplib.error_perm("550 x: File exists"), FileExistsError),
    (ftplib.error_perm("552 Disk quota exceeded"), FtpKotaDoldu),
    (ftplib.error_temp("452 Insufficient storage space"), FtpKotaDoldu),
])
def test_hata_cevirisi(hata, tip):
    assert isinstance(fb._ceviri(hata, "İşlem"), tip)


@pytest.mark.parametrize("hata", [
    ftplib.error_temp("421 Timeout."), EOFError(), TimeoutError(), ConnectionResetError(),
    ftplib.error_proto("SSH-2.0"), ftplib.Error("got more than 8192 bytes"),
    ftplib.error_reply("150 3 damla"),   # 2xx yerine 1xx: başka komutun yanıtı okundu
])
def test_kopma_siniflandirmasi(hata):
    assert fb._kopma_mi(hata) is True


def test_gecici_hata_kopma_sayilmaz():
    assert fb._kopma_mi(ftplib.error_temp("450 File busy")) is False
    assert fb._kopma_mi(FileNotFoundError()) is False


# ── Protokol ve hedef kapıları ───────────────────────────────────────────────

@pytest.mark.parametrize("protokol", ["sftp", "ftps", "SFTP", "ftpes", ""])
def test_ftp_disi_protokol_reddedilir(istemci, protokol):
    r = _baglan(istemci, 21, protocol=protokol)
    assert r.status_code == 400
    assert "yalnızca düz FTP" in r.json()["detail"]


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]", "169.254.169.254", "0.0.0.0"])
def test_loopback_ve_metadata_hedefleri_reddedilir(istemci, host):
    r = _baglan(istemci, 21, host=host)
    assert r.status_code == 400, r.text
    assert "bağlanılamaz" in r.json()["detail"]


_ROTA_V4 = (
    "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
    "ens192\t00000000\t017100CB\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"     # varsayılan rota
    "ens192\t007100CB\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n"     # 203.0.113.0/24 (TEST-NET-3)
    "docker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"    # 172.17.0.0/16
    "br-1a2b3c4d5e6f\t000013AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"  # 172.19.0.0/16
)


@pytest.mark.parametrize("ip,arayuz", [
    ("172.17.0.2", "docker0"), ("172.19.5.5", "br-1a2b3c4d5e6f"),
    ("203.0.113.9", "ens192"), ("8.8.8.8", "ens192"), ("172.16.0.1", "ens192"),
])
def test_cikis_arayuzu_en_uzun_onek(ip, arayuz):
    assert oturum._cikis_arayuzu(ipaddress.ip_address(ip), v4_tablo=_ROTA_V4) == arayuz


@pytest.mark.parametrize("ad,sanal", [
    ("docker0", True), ("br-1a2b3c4d5e6f", True), ("veth1a2b3c", True), ("virbr0", True),
    ("ens192", False), ("eth0", False), ("tun0", False), ("wg0", False), ("br0", False),
])
def test_sanal_arayuz_deseni(ad, sanal):
    """VPN (tun/wg) arkasındaki iç ağ hosting sunucuları meşru hedeftir."""
    assert bool(oturum._SANAL_ARAYUZ.match(ad)) is sanal


def test_sunucunun_kendi_adresi_reddedilir(istemci):
    """127.0.0.1 kapalıyken aynı servislere makinenin genel/LAN IP'sinden
    ulaşılabiliyordu. Bu makinenin birincil adresi hedef olamaz."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))      # TEST-NET; paket gönderilmez
        except OSError:
            pytest.skip("varsayılan rota yok")
        kendi = s.getsockname()[0]
    assert oturum._yerel_adres_mi(ipaddress.ip_address(kendi))
    r = _baglan(istemci, 21, host=kendi)
    assert r.status_code == 400 and "bağlanılamaz" in r.json()["detail"]


@pytest.mark.parametrize("host", ["ftp://ornek.com", "ornek.com/yol", "a b.com", "x\r\ny.com"])
def test_gecersiz_host_reddedilir(istemci, host):
    assert _baglan(istemci, 21, host=host).status_code == 400


@pytest.mark.parametrize("alan", ["username", "password"])
def test_kimlik_bilgisinde_crlf_reddedilir(istemci, alan):
    r = _baglan(istemci, 21, **{alan: "x\r\nDELE index.php"})
    assert r.status_code == 400


def test_oturumsuz_istek_410(istemci):
    assert istemci.get("/api/ftp/list", params={"path": "/"}).status_code == 410


# ── Uçtan uca (pyftpdlib) ────────────────────────────────────────────────────

def test_baglanti_ve_listeleme(istemci, ftp_sunucu, loopback_izni):
    port, kok = ftp_sunucu()
    (kok / "public_html").mkdir()
    (kok / ".htaccess").write_text("RewriteEngine On\n")
    (kok / "türkçe-ğüşıöç.txt").write_text("merhaba")
    r = _baglan(istemci, port)
    assert r.status_code == 200, r.text
    assert r.json()["features"] == ["chmod"]
    assert r.json()["protocol"] == "ftp"
    h = {"X-FTP-Session": r.json()["session_id"]}

    r = istemci.get("/api/ftp/list", params={"path": "/"}, headers=h)
    assert r.status_code == 200, r.text
    adlar = [e["name"] for e in r.json()["entries"]]
    assert adlar[0] == "public_html"                       # dizinler önce
    assert ".htaccess" in adlar                            # nokta-dosyaları GİZLENMEZ
    assert "türkçe-ğüşıöç.txt" in adlar


def test_yanlis_sifre_401(istemci, ftp_sunucu, loopback_izni):
    port, _ = ftp_sunucu()
    r = _baglan(istemci, port, password="yanlis")
    assert r.status_code == 401
    assert "Kimlik doğrulama" in r.json()["detail"]


def test_dosya_yasam_dongusu(istemci, ftp_sunucu, loopback_izni):
    port, kok = ftp_sunucu()
    h = _oturum_basligi(istemci, port)

    assert istemci.post("/api/ftp/mkdir", json={"path": "/site"}, headers=h).status_code == 200
    icerik = os.urandom(300_000)
    r = _yukle(istemci, h, "/site", "veri ğ.bin", icerik)
    assert r.status_code == 200, r.text
    assert (kok / "site" / "veri ğ.bin").read_bytes() == icerik

    r = istemci.put("/api/ftp/file", json={"path": "/site/not.txt", "content": "çalışıyor\n"}, headers=h)
    assert r.status_code == 200, r.text
    r = istemci.get("/api/ftp/file", params={"path": "/site/not.txt"}, headers=h)
    assert r.json()["content"] == "çalışıyor\n"

    r = istemci.post("/api/ftp/rename", json={"src": "/site/not.txt", "dst": "/site/yeni.txt"}, headers=h)
    assert r.status_code == 200, r.text
    assert (kok / "site" / "yeni.txt").exists() and not (kok / "site" / "not.txt").exists()

    r = istemci.post("/api/ftp/chmod", json={"path": "/site/yeni.txt", "mode": "600"}, headers=h)
    assert r.status_code == 200, r.text
    assert oct((kok / "site" / "yeni.txt").stat().st_mode & 0o777) == "0o600"

    bilet = istemci.post("/api/ftp/download-ticket", json={"path": "/site/veri ğ.bin"}, headers=h).json()["ticket"]
    r = istemci.get("/api/ftp/download", params={"ticket": bilet})
    assert r.status_code == 200 and r.content == icerik
    assert istemci.get("/api/ftp/download", params={"ticket": bilet}).status_code == 410  # tek kullanımlık

    r = istemci.post("/api/ftp/delete", json={"path": "/site/yeni.txt"}, headers=h)
    assert r.status_code == 200 and not (kok / "site" / "yeni.txt").exists()

    # Oturum hâlâ senkron: her şeyden sonra listeleme doğru
    adlar = [e["name"] for e in istemci.get("/api/ftp/list", params={"path": "/site"}, headers=h).json()["entries"]]
    assert adlar == ["veri ğ.bin"]


def test_kok_silinemez_ve_tasinamaz(istemci, ftp_sunucu, loopback_izni):
    port, _ = ftp_sunucu()
    h = _oturum_basligi(istemci, port)
    r = istemci.post("/api/ftp/delete", json={"path": "/", "recursive": True}, headers=h)
    assert r.status_code == 400 and "Kök" in r.json()["detail"]
    r = istemci.post("/api/ftp/rename", json={"src": "/", "dst": "/x"}, headers=h)
    assert r.status_code == 400 and "Kök" in r.json()["detail"]


def test_crlf_enjeksiyonu_ikinci_komut_calistirmaz(istemci, ftp_sunucu, loopback_izni):
    port, kok = ftp_sunucu()
    (kok / "index.php").write_text("<?php")
    h = _oturum_basligi(istemci, port)
    for uc, govde in [
        ("/api/ftp/mkdir", {"path": "/a\r\nDELE /index.php"}),
        ("/api/ftp/rename", {"src": "/index.php", "dst": "/b\r\nDELE /index.php"}),
        ("/api/ftp/delete", {"path": "/x\nDELE /index.php"}),
    ]:
        assert istemci.post(uc, json=govde, headers=h).status_code == 400
    assert (kok / "index.php").exists()


def test_yol_gecisi_kokun_disina_cikamaz(istemci, ftp_sunucu, loopback_izni):
    port, kok = ftp_sunucu()
    (kok / "icerde.txt").write_text("x")
    h = _oturum_basligi(istemci, port)
    r = istemci.get("/api/ftp/list", params={"path": "/../../../"}, headers=h)
    assert r.status_code == 200
    assert [e["name"] for e in r.json()["entries"]] == ["icerde.txt"]   # kök, dışarısı değil


def test_ozyinelemeli_silme_linke_girmez(istemci, ftp_sunucu, loopback_izni):
    """pyftpdlib MLSD'de dizin linkini 'dir' gösterir VE PWD mantıksal yoldur:
    tek işaretle linkin içine girilir ve HEDEFİN içeriği silinirdi."""
    port, kok = ftp_sunucu()
    (kok / "hedef").mkdir()
    (kok / "hedef" / "korunmali.txt").write_text("silinmemeli")
    (kok / "site" / "alt").mkdir(parents=True)
    (kok / "site" / "alt" / "a.txt").write_text("x")
    (kok / "site" / ".gizli").write_text("x")
    os.symlink(kok / "hedef", kok / "site" / "link")
    os.symlink(kok / "hedef", kok / "dogrudan-link")
    h = _oturum_basligi(istemci, port)

    r = istemci.post("/api/ftp/delete", json={"path": "/site", "recursive": True}, headers=h)
    assert r.status_code == 200, r.text
    assert not (kok / "site").exists()
    assert (kok / "hedef" / "korunmali.txt").read_text() == "silinmemeli"

    # Linkin kendisi seçilip silinince yalnızca link gider (arayüz onu 'dir' görse bile)
    r = istemci.post("/api/ftp/delete", json={"path": "/dogrudan-link", "recursive": True}, headers=h)
    assert r.status_code == 200, r.text
    assert not os.path.lexists(kok / "dogrudan-link")
    assert (kok / "hedef" / "korunmali.txt").exists()


def test_pasv_yanitindaki_ic_ag_ipsi_yok_sayilir(istemci, ftp_sunucu, loopback_izni):
    """Sunucu PASV'de 10.255.255.1 der; istemci ona DEĞİL kontrol bağlantısının
    eşine (127.0.0.1) bağlanmalı. Güvenseydi listeleme zaman aşımına düşerdi."""
    port, kok = ftp_sunucu(masquerade_address="10.255.255.1")
    (kok / "x.txt").write_text("x")
    h = _oturum_basligi(istemci, port)
    r = istemci.get("/api/ftp/list", params={"path": "/"}, headers=h)
    assert r.status_code == 200, r.text
    assert [e["name"] for e in r.json()["entries"]] == ["x.txt"]


def test_yukleme_siniri_sunucuya_dokunmadan(istemci, ftp_sunucu, loopback_izni, monkeypatch):
    port, kok = ftp_sunucu()
    h = _oturum_basligi(istemci, port)
    monkeypatch.setattr(oturum, "MAX_UPLOAD_BYTES", 1000)
    r = _yukle(istemci, h, "/", "buyuk.bin", b"x" * 5000)
    assert r.status_code == 413
    assert not (kok / "buyuk.bin").exists()


@pytest.mark.parametrize("ad", ["..", "."])
def test_yukleme_nokta_adlari_reddedilir(istemci, ftp_sunucu, loopback_izni, ad):
    port, _ = ftp_sunucu()
    h = _oturum_basligi(istemci, port)
    r = _yukle(istemci, h, "/", ad, b"x")
    assert r.status_code == 400


def test_akista_sinir_asilirsa_yarim_dosya_silinir(ftp_sunucu, loopback_izni, monkeypatch):
    """Boyutu önceden bilinmeyen gövde akış sırasında sınırı aşarsa sunucuda
    yarım dosya KALMAMALI ve oturum kullanılabilir kalmalı."""
    port, kok = ftp_sunucu()
    monkeypatch.setattr(oturum, "MAX_UPLOAD_BYTES", 100_000)
    istek = Request({"type": "http", "method": "POST", "path": "/api/ftp/upload", "headers": [],
                     "query_string": b"", "client": ("127.0.0.1", 1), "app": main.app})

    async def senaryo():
        yanit = await oturum.create_session(istek, oturum.SessionRequest(
            host="127.0.0.1", port=port, username=KULLANICI, password=SIFRE))
        with pytest.raises(HTTPException) as e:
            await oturum.upload(_govde_istegi(b"y" * 300_000), yanit.session_id, "/", "yarim.bin")
        assert e.value.status_code == 413
        sonuc = await oturum.list_dir(istek, "/", yanit.session_id)
        return sonuc

    sonuc = asyncio.run(senaryo())
    assert not (kok / "yarim.bin").exists()
    assert sonuc["entries"] == []


def test_basarisiz_yukleme_mevcut_dosyayi_silmez(ftp_sunucu, loopback_izni, monkeypatch):
    """Atomik yükleme yapan sunucularda (ProFTPD HiddenStores, Pure-FTPd
    NoTruncate) orijinal hata sonrasında sağlamdır; panel ona DELE göndermemeli.
    (pyftpdlib kırpar — burada sınanan, panelin silmeyi denememesi.)"""
    port, kok = ftp_sunucu()
    (kok / "wp-config.php").write_bytes(b"<?php // canli ayarlar")
    monkeypatch.setattr(oturum, "MAX_UPLOAD_BYTES", 100_000)
    istek = Request({"type": "http", "method": "POST", "path": "/api/ftp/upload", "headers": [],
                     "query_string": b"", "client": ("127.0.0.1", 1), "app": main.app})

    async def senaryo():
        yanit = await oturum.create_session(istek, oturum.SessionRequest(
            host="127.0.0.1", port=port, username=KULLANICI, password=SIFRE))
        with pytest.raises(HTTPException) as e:
            await oturum.upload(_govde_istegi(b"y" * 300_000), yanit.session_id, "/", "wp-config.php")
        return e.value

    hata = asyncio.run(senaryo())
    assert hata.status_code == 413
    assert "yarım kalmış olabilir" in hata.detail
    assert (kok / "wp-config.php").exists()          # SİLİNMEDİ


def test_utf8_olmayan_dosya_duzenleyicide_acilmaz(istemci, ftp_sunucu, loopback_izni):
    """errors='replace' ile açılıp kaydedilseydi tüm Türkçe karakterler U+FFFD olurdu."""
    port, kok = ftp_sunucu()
    (kok / "eski.php").write_bytes("<?php echo 'şöğüçı';".encode("cp1254"))
    (kok / "yeni.php").write_bytes("<?php echo 'şöğüçı';".encode("utf-8"))
    h = _oturum_basligi(istemci, port)
    r = istemci.get("/api/ftp/file", params={"path": "/eski.php"}, headers=h)
    assert r.status_code == 415 and "UTF-8" in r.json()["detail"]
    r = istemci.get("/api/ftp/file", params={"path": "/yeni.php"}, headers=h)
    assert r.status_code == 200 and "şöğüçı" in r.json()["content"]


def test_temizlik_zaman_asiminda_oturum_sert_duser(ftp_sunucu, loopback_izni, monkeypatch):
    """Temizlik adımı zaman aşımına uğrarsa thread kontrol soketinde kalmış
    olabilir; kilit bırakılmadan oturum düşmeli ve soketler kesilmeli —
    yoksa sonraki istek başka komutun yanıtını alır."""
    port, _ = ftp_sunucu()
    monkeypatch.setattr(oturum, "TEMIZLIK_ZAMAN_ASIMI", 0.2)
    b = _backend(port)
    sess = oturum.FtpSession(sid="test-sid", backend=b, root="/", server_label="t")
    oturum._SESSIONS["test-sid"] = sess

    async def senaryo():
        await oturum._temizle(sess, time.sleep, 1.0)

    asyncio.run(senaryo())
    assert "test-sid" not in oturum._SESSIONS
    assert b.kirik


def test_eszamanli_istekler_yanit_karistirmaz(ftp_sunucu, loopback_izni):
    """Tek kontrol bağlantısı: kilit dışında konuşan tek bir adım (eski
    `_resolve`) yanıtları karıştırırdı — d3'ün listesi d7'ye dönerdi."""
    port, kok = ftp_sunucu()
    for i in range(12):
        (kok / f"d{i}").mkdir()
        (kok / f"d{i}" / f"dosya-{i}.txt").write_text(str(i))

    async def senaryo():
        tasima = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=tasima, base_url="http://testserver") as c:
            r = await c.post("/api/ftp/session", json={
                "protocol": "ftp", "host": "127.0.0.1", "port": port,
                "username": KULLANICI, "password": SIFRE})
            h = {"X-FTP-Session": r.json()["session_id"]}
            listeler = [c.get("/api/ftp/list", params={"path": f"/d{i}"}, headers=h) for i in range(12)]
            biletler = [c.post("/api/ftp/download-ticket", json={"path": f"/d{i}/dosya-{i}.txt"}, headers=h)
                        for i in range(12)]
            return await asyncio.gather(*listeler), await asyncio.gather(*biletler)

    listeler, biletler = asyncio.run(senaryo())
    for i, r in enumerate(listeler):
        assert r.status_code == 200, r.text
        assert [e["name"] for e in r.json()["entries"]] == [f"dosya-{i}.txt"]
    for r in biletler:
        assert r.status_code == 200, r.text


# ── Backend: senkron, kopma, nabız ───────────────────────────────────────────

def test_yarida_kesilen_indirme_kontrol_kanalini_kaydirmaz(ftp_sunucu):
    port, kok = ftp_sunucu()
    (kok / "buyuk.bin").write_bytes(os.urandom(4 * 1024 * 1024))
    (kok / "kucuk.txt").write_text("tam")
    b = _backend(port)
    try:
        h = b.open_read("/buyuk.bin")
        assert len(h.read(65536)) > 0
        h.close()                                   # EOF'a varmadan — iptal
        assert not b.kirik
        # Okunmamış 426/226 kalsaydı aşağıdaki yanıtlar bir adım kayardı
        b.mkdir("/yeni")
        girdiler, _ = b.listdir("/")
        assert sorted(g["name"] for g in girdiler) == ["buyuk.bin", "kucuk.txt", "yeni"]
        assert b.read_bytes("/kucuk.txt", 100) == b"tam"
        assert b.stat("/kucuk.txt")["size"] == 3
    finally:
        b.close()


def test_kapatilmamis_aktarim_sonraki_komuttan_once_senkronlanir(ftp_sunucu):
    port, kok = ftp_sunucu()
    (kok / "buyuk.bin").write_bytes(os.urandom(2 * 1024 * 1024))
    b = _backend(port)
    try:
        h = b.open_read("/buyuk.bin")
        h.read(1024)
        # close() UNUTULDU — backend kendisi kapatıp son yanıtı tüketmeli
        girdiler, _ = b.listdir("/")
        assert [g["name"] for g in girdiler] == ["buyuk.bin"]
    finally:
        b.close()


def test_listeleme_siniri_fazlasini_cekmez(ftp_sunucu):
    port, kok = ftp_sunucu()
    for i in range(50):
        (kok / f"f{i:02}").write_text("x")
    b = _backend(port)
    try:
        girdiler, kesildi = b.listdir("/", 10)
        assert len(girdiler) == 10 and kesildi
        girdiler, kesildi = b.listdir("/")       # sınırsız çağrı hâlâ senkron
        assert len(girdiler) == 50 and not kesildi
    finally:
        b.close()


def test_list_geri_donusu_nokta_dosyalarini_gosterir(ftp_sunucu):
    """MLSD olmayan sunucularda (vsftpd) LIST -a kullanılmalı."""
    port, kok = ftp_sunucu()
    (kok / ".htaccess").write_text("x")
    (kok / "a.txt").write_text("x")
    b = _backend(port)
    try:
        b._mlst = False
        girdiler, _ = b.listdir("/")
        assert sorted(g["name"] for g in girdiler) == [".htaccess", "a.txt"]
        assert b.stat("/a.txt")["type"] == "file"   # MLST'siz stat: SIZE yolu
        assert b.stat("/")["type"] == "dir"
    finally:
        b.close()


def test_sunucu_boşta_kapatinca_410_ve_oturum_duser(istemci, ftp_sunucu, loopback_izni):
    port, _ = ftp_sunucu(timeout=1)
    h = _oturum_basligi(istemci, port)
    time.sleep(1.6)                                   # sunucu 421 gönderip kapatır
    r = istemci.get("/api/ftp/list", params={"path": "/"}, headers=h)
    assert r.status_code == 410
    assert "yeniden bağlanın" in r.json()["detail"]
    assert h["X-FTP-Session"] not in oturum._SESSIONS
    assert istemci.get("/api/ftp/list", params={"path": "/"}, headers=h).status_code == 410


def test_nabiz_boştaki_oturumu_canli_tutar(ftp_sunucu):
    port, _ = ftp_sunucu(timeout=1.5)
    b = _backend(port)
    try:
        for _ in range(3):
            time.sleep(0.8)
            b.keepalive()
        girdiler, _ = b.listdir("/")
        assert girdiler == [] and not b.kirik
    finally:
        b.close()


class _PureFtpdBenzeri:
    """Pure-FTPd'nin pyftpdlib'de OLMAYAN iki davranışını taklit eden sunucu
    (Aralık 2026'da gerçek Pure-FTPd ile ölçüldü):

    1. NOOP'a "500 Unknown command" der (kısıtlı derlemeler) — NOOP tabanlı
       nabız ve senkron işaretçisi bu sunucuda oturumu düşürürdü.
    2. İstemci veri bağlantısını yarıda kapatınca HİÇ yanıt vermez; ancak ABOR
       gelince standart dışı bir "150 …" satırı ve 226 gönderir. Sabit sayıda
       yanıt bekleyen kapanış asılı kalırdı.
    """

    def __init__(self, abor_damla: bool = False):
        self.abor_damla = abor_damla   # ABOR'a sonsuza dek, yavaşça satır damlat
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._calis, daemon=True).start()

    def _calis(self):
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        f = conn.makefile("rb")
        yaz = lambda s: conn.sendall(s.encode() + b"\r\n")
        veri_dinleyici = None
        yaz("220 Hos geldiniz")
        try:
            for ham in f:
                komut = ham.decode().strip()
                ad = komut.split(" ", 1)[0].upper()
                if ad == "USER":
                    yaz("331 Sifre?")
                elif ad == "PASS":
                    yaz("230 Tamam")
                elif ad == "FEAT":
                    conn.sendall(b"211-Extensions supported:\r\n UTF8\r\n SIZE\r\n211 End.\r\n")
                elif ad == "TYPE":
                    yaz("200 TYPE is now 8-bit binary")
                elif ad == "PWD":
                    yaz('257 "/" is your current location')
                elif ad == "CWD":
                    yaz("250 OK")
                elif ad == "PASV":
                    veri_dinleyici = socket.socket()
                    veri_dinleyici.bind(("127.0.0.1", 0))
                    veri_dinleyici.listen(1)
                    p = veri_dinleyici.getsockname()[1]
                    yaz(f"227 Entering Passive Mode (127,0,0,1,{p >> 8},{p & 255})")
                elif ad == "RETR":
                    conn.sendall(b"150-Accepted data connection\r\n150 4096.0 kbytes to download\r\n")
                    veri, _ = veri_dinleyici.accept()
                    try:
                        while True:
                            veri.sendall(b"x" * 65536)
                    except OSError:
                        pass          # istemci kesti — ABOR gelene kadar SUS
                    veri.close()
                elif ad == "ABOR" and self.abor_damla:
                    while True:
                        conn.sendall(b"150 damla\r\n")
                        time.sleep(0.3)
                elif ad == "ABOR":
                    conn.sendall(b"150 0.501 seconds (measured here), 0.75 Mbytes per second\r\n"
                                 b"226 Since you see this ABOR must've succeeded\r\n")
                elif ad == "LIST":
                    yaz("150 Accepted data connection")
                    veri, _ = veri_dinleyici.accept()
                    veri.sendall(b"-rw-r--r-- 1 u g 3 Jan 01 10:00 a.txt\r\n")
                    veri.close()
                    yaz("226 Options: -a -l")
                else:
                    yaz("500 Unknown command")     # NOOP dahil
        except OSError:
            pass

    def kapat(self):
        self.sock.close()


def test_noop_desteklemeyen_sunucuda_nabiz_oturumu_dusurmez():
    s = _PureFtpdBenzeri()
    try:
        b = fb.DuzFtpBackend("127.0.0.1", s.port, KULLANICI, zaman_asimi=3)
        b.baglan(SIFRE)
        b.keepalive()
        b.keepalive()
        assert not b.kirik
        b.close()
    finally:
        s.kapat()


def test_abor_bekleyen_sunucuda_iptal_senkronu():
    s = _PureFtpdBenzeri()
    try:
        b = fb.DuzFtpBackend("127.0.0.1", s.port, KULLANICI, zaman_asimi=3)
        b.baglan(SIFRE)
        h = b.open_read("/buyuk.bin")
        assert h.read(65536)
        t0 = time.monotonic()
        h.close()                              # iptal → ABOR → işaretçi
        assert time.monotonic() - t0 < 2      # zaman aşımını BEKLEMEDİ
        assert not b.kirik
        girdiler, _ = b.listdir("/")           # kanal senkron: LIST'in yanıtları doğru eşleşir
        assert [g["name"] for g in girdiler] == ["a.txt"]
        b.close()
    finally:
        s.kapat()


def test_iptal_senkronu_toplam_sureyle_sinirli(monkeypatch):
    """Satırları zaman aşımının hemen altında damlatan sunucu, satır başına
    zaman aşımıyla thread'i dakikalarca tutardı; toplam süre sınırı keser ve
    bağlantı kırık işaretlenir (kanal belirsiz → oturum düşer)."""
    monkeypatch.setattr(fb, "IPTAL_YANIT_BEKLEME", 1.0)
    s = _PureFtpdBenzeri(abor_damla=True)
    try:
        b = fb.DuzFtpBackend("127.0.0.1", s.port, KULLANICI, zaman_asimi=3)
        b.baglan(SIFRE)
        h = b.open_read("/buyuk.bin")
        h.read(65536)
        t0 = time.monotonic()
        with pytest.raises(FtpBaglantiKoptu):
            h.close()
        assert time.monotonic() - t0 < 3
        assert b.kirik
        b.kill()
        b.close(False)
    finally:
        s.kapat()


def test_kirik_backend_komut_gondermez(ftp_sunucu):
    port, _ = ftp_sunucu()
    b = _backend(port)
    b.kill()
    with pytest.raises(FtpBaglantiKoptu):
        b.listdir("/")
    b.close()


# ── Kötü niyetli / yanlış servis ─────────────────────────────────────────────

def _sahte_ile_baglan(istemci, davranis):
    s = _SahteSunucu(davranis)
    try:
        return _baglan(istemci, s.port)
    finally:
        s.kapat()


def test_ssh_portu_anlasilir_hata(istemci, loopback_izni):
    def ssh(conn):
        conn.sendall(b"SSH-2.0-OpenSSH_9.6p1 Ubuntu-3ubuntu13\r\n")
        conn.recv(100)
    r = _sahte_ile_baglan(istemci, ssh)
    assert r.status_code == 400
    assert "SSH/SFTP" in r.json()["detail"] and "21" in r.json()["detail"]


def test_sonsuz_cok_satirli_karsilama_bellegi_tuketmez(istemci, loopback_izni):
    def sel(conn):
        while True:
            conn.sendall(b"220-" + b"x" * 60 + b"\r\n")
    t0 = time.monotonic()
    r = _sahte_ile_baglan(istemci, sel)
    assert r.status_code == 400
    assert time.monotonic() - t0 < 10


def test_asiri_uzun_yanit_satiri(istemci, loopback_izni):
    def uzun(conn):
        conn.sendall(b"220 " + b"A" * 20000 + b"\r\n")
        conn.recv(100)
    assert _sahte_ile_baglan(istemci, uzun).status_code == 400


def test_sessiz_sunucu_zaman_asimi_thread_tutmaz(istemci, loopback_izni, monkeypatch):
    monkeypatch.setattr(oturum, "SOKET_ZAMAN_ASIMI", 0.5)
    monkeypatch.setattr(oturum, "BAGLANTI_ZAMAN_ASIMI", 1.5)
    t0 = time.monotonic()
    r = _sahte_ile_baglan(istemci, lambda conn: conn.recv(100))
    assert r.status_code == 504
    assert "karşılama" in r.json()["detail"]
    assert time.monotonic() - t0 < 5


def test_tls_zorunlu_sunucu_acik_mesaj(istemci, ftp_sunucu, loopback_izni, tmp_path):
    """Yalnızca FTPS kabul eden sunucu: FTPS'e SESSİZCE geçilmez, neden söylenir."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    import datetime

    anahtar = ec.generate_private_key(ec.SECP256R1())
    ad = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    simdi = datetime.datetime.now(datetime.timezone.utc)
    sertifika = (x509.CertificateBuilder().subject_name(ad).issuer_name(ad)
                 .public_key(anahtar.public_key()).serial_number(1)
                 .not_valid_before(simdi).not_valid_after(simdi + datetime.timedelta(days=1))
                 .sign(anahtar, hashes.SHA256()))
    pem = tmp_path / "test.pem"
    pem.write_bytes(
        anahtar.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption())
        + sertifika.public_bytes(serialization.Encoding.PEM))

    port, _ = ftp_sunucu(handler=TLS_FTPHandler, certfile=str(pem), tls_control_required=True)
    r = _baglan(istemci, port)
    assert r.status_code == 400
    assert "FTPS" in r.json()["detail"]
