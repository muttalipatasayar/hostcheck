"""Kalan DoS yolları (22 Ara 2026 incelemesi, 4b).

* FTP yüklemesi: FastAPI `UploadFile` gövdenin tamamını uç çağrılmadan önce
  okuyordu; oturum / ad / boyut / rate limit 550 MB DİSKE İNDİKTEN sonra
  kontrol ediliyordu. Artık gövde akışla FTP'ye gider ve her kontrol tek bayt
  okunmadan yapılır — testler bunu OKUNAN PARÇA SAYISIYLA kanıtlar.
* Gövde sınırı: nginx 550 MB'ı sunucu düzeyinde kabul ediyordu; kimlik
  doğrulamasız JSON uçları gövdeyi belleğe tamamen alıyordu (100 MB → +300 MB).
* PFX dönüştürme: ayrıştırma ana döngüdeydi; RSA-16384 anahtarın yüklenmesi
  50 sn CPU (tüm panel donuk). Ayrıca yanlış anahtarla çalışmayan PFX üretiyordu.

Ağ gerekmez; FTP sunucusu test_ftp'nin süreç içi pyftpdlib fikstürüdür.
"""
import asyncio
import datetime
import json
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from fastapi import HTTPException
from starlette.requests import Request

import main
from routers.ftp import session as oturum
from tests.test_ftp import KULLANICI, SIFRE, ftp_sunucu, loopback_izni  # noqa: F401 — fikstürler


# ── Ham ASGI çağrısı: gövdeden kaç parça okunduğunu sayar ────────────────────

def _asgi(yol, basliklar, govde_parcalari, yontem="POST"):
    """(durum, json, okunan_parca_sayisi). Gövde parçaları sırayla verilir."""
    okunan = [0]
    kalan = list(govde_parcalari)

    async def receive():
        if kalan:
            okunan[0] += 1
            p = kalan.pop(0)
            return {"type": "http.request", "body": p, "more_body": bool(kalan)}
        return {"type": "http.disconnect"}

    giden = []

    async def send(m):
        giden.append(m)

    kapsam = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
              "method": yontem, "scheme": "http", "path": yol, "raw_path": yol.encode(),
              "query_string": b"", "root_path": "", "server": ("testserver", 80),
              "client": ("127.0.0.1", 1),
              "headers": [(k.lower().encode(), v.encode()) for k, v in basliklar.items()]}
    return kapsam, receive, send, giden, okunan


async def _cagir(yol, basliklar, govde_parcalari, yontem="POST"):
    kapsam, receive, send, giden, okunan = _asgi(yol, basliklar, govde_parcalari, yontem)
    await main.app(kapsam, receive, send)
    bas = next(m for m in giden if m["type"] == "http.response.start")
    govde = b"".join(m.get("body", b"") for m in giden if m["type"] == "http.response.body")
    try:
        icerik = json.loads(govde)
    except ValueError:
        icerik = govde
    return bas["status"], icerik, okunan[0]


MB = 1024 * 1024
BUYUK = [b"x" * (64 * 1024)] * 64            # 4 MB, 64 parça


# ── FTP yüklemesi ────────────────────────────────────────────────────────────

def _oturum_ac(port):
    istek = Request({"type": "http", "method": "POST", "path": "/api/ftp/session", "headers": [],
                     "query_string": b"", "client": ("127.0.0.1", 1), "app": main.app})
    return oturum.create_session(istek, oturum.SessionRequest(
        host="127.0.0.1", port=port, username=KULLANICI, password=SIFRE))


def test_gecersiz_oturumda_govde_hic_okunmaz():
    durum, _, okunan = asyncio.run(_cagir("/api/ftp/upload", {
        "Content-Type": "application/octet-stream", "X-FTP-Session": "yok",
        "X-FTP-Dosya": "a.bin", "Content-Length": str(4 * MB)}, BUYUK))
    assert durum == 410                     # oturum yok → frontend bağlantı ekranına döner
    assert okunan == 0, f"oturum kontrolünden önce {okunan} parça okundu"


def test_yukleme_kontrolleri_govdeden_once(ftp_sunucu, loopback_izni):
    port, kok = ftp_sunucu()

    async def senaryo():
        sid = (await _oturum_ac(port)).session_id
        temel = {"X-FTP-Session": sid, "X-FTP-Dosya": "a.bin"}
        sonuclar = {}
        # Eski sekme multipart gönderiyor → açık mesaj, gövde okunmaz
        sonuclar["multipart"] = await _cagir("/api/ftp/upload", {
            **temel, "Content-Type": "multipart/form-data; boundary=x"}, BUYUK)
        # Beyan edilen boy sınırı aşıyor → sunucuya dokunulmaz
        oturum_sinir = oturum.MAX_UPLOAD_BYTES
        oturum.MAX_UPLOAD_BYTES = MB
        try:
            sonuclar["buyuk"] = await _cagir("/api/ftp/upload", {
                **temel, "Content-Type": "application/octet-stream",
                "Content-Length": str(4 * MB)}, BUYUK)
        finally:
            oturum.MAX_UPLOAD_BYTES = oturum_sinir
        sonuclar["ad"] = await _cagir("/api/ftp/upload", {
            **temel, "X-FTP-Dosya": "%2E%2E", "Content-Type": "application/octet-stream"}, BUYUK)
        return sonuclar

    s = asyncio.run(senaryo())
    assert s["multipart"][0] == 415 and "yenileyip" in s["multipart"][1]["detail"]
    assert s["buyuk"][0] == 413
    assert s["ad"][0] == 400
    assert all(okunan == 0 for _, _, okunan in s.values()), s
    assert not (kok / "a.bin").exists()


def test_yukleme_diske_almadan_akar(ftp_sunucu, loopback_izni, monkeypatch):
    """Gövde parça parça okunurken FTP'ye yazılır: ilk yazma, son parça
    okunmadan ÖNCE olmalı (önce hepsini toplayıp sonra yazmıyor)."""
    from routers.ftp.backends import ftp_backend as fb
    port, kok = ftp_sunucu()
    olaylar = []
    asil_ac = fb.DuzFtpBackend.open_write

    def izleyen_ac(self, yol):
        tutamac = asil_ac(self, yol)
        asil_yaz = tutamac.write

        def yaz(veri):
            olaylar.append("yaz")
            return asil_yaz(veri)

        tutamac.write = yaz
        return tutamac

    monkeypatch.setattr(fb.DuzFtpBackend, "open_write", izleyen_ac)

    async def senaryo():
        sid = (await _oturum_ac(port)).session_id
        kapsam, receive, send, giden, _ = _asgi("/api/ftp/upload", {
            "X-FTP-Session": sid, "X-FTP-Dosya": "akis.bin",
            "Content-Type": "application/octet-stream"}, [b"a" * 1000, b"b" * 1000, b"c" * 1000])

        async def izleyen_receive():
            olaylar.append("oku")
            return await receive()

        await main.app(kapsam, izleyen_receive, send)
        return next(m for m in giden if m["type"] == "http.response.start")["status"]

    assert asyncio.run(senaryo()) == 200
    assert (kok / "akis.bin").read_bytes() == b"a" * 1000 + b"b" * 1000 + b"c" * 1000
    son_okuma = max(i for i, o in enumerate(olaylar) if o == "oku")
    assert olaylar.index("yaz") < son_okuma, olaylar


def test_veri_gondermeyen_istemci_oturumu_kilitlemez(ftp_sunucu, loopback_izni, monkeypatch):
    """Yükleme süresince oturum kilidi tutulur; susan istemci sonsuza dek tutmasın."""
    port, kok = ftp_sunucu()
    monkeypatch.setattr(oturum, "_YUKLEME_BOSTA", 0.3)

    async def senaryo():
        sid = (await _oturum_ac(port)).session_id
        verildi = [False]

        async def receive():
            if not verildi[0]:
                verildi[0] = True
                return {"type": "http.request", "body": b"z" * 100, "more_body": True}
            await asyncio.sleep(3600)                      # istemci susuyor

        istek = Request({"type": "http", "method": "POST", "path": "/api/ftp/upload",
                         "headers": [(b"content-type", b"application/octet-stream")],
                         "query_string": b"", "client": ("127.0.0.1", 1), "app": main.app}, receive)
        with pytest.raises(HTTPException) as e:
            await asyncio.wait_for(oturum.upload(istek, sid, "/", "suskun.bin"), 10)
        liste = await oturum.list_dir(istek, "/", sid)     # oturum kullanılabilir
        return e.value.status_code, liste

    kod, liste = asyncio.run(senaryo())
    assert kod == 408
    assert not (kok / "suskun.bin").exists()                # yarım dosya silindi
    assert liste["entries"] == []


# ── Gövde sınırı ─────────────────────────────────────────────────────────────

def test_json_ucu_buyuk_govdeyi_okumadan_reddeder():
    durum, icerik, okunan = asyncio.run(_cagir("/api/ssl/pfx-convert", {
        "Content-Type": "application/json", "Content-Length": str(4 * MB)}, BUYUK))
    assert durum == 413 and okunan == 0
    assert "KB" in icerik["detail"]


def test_parcali_gonderimde_sinir_asilinca_durur():
    """Content-Length yok: gövde okunurken sayılır, sınırda kesilir."""
    durum, _, okunan = asyncio.run(_cagir("/api/ssl/pfx-convert", {
        "Content-Type": "application/json"}, BUYUK))
    assert durum == 413
    assert okunan <= 2 * MB // (64 * 1024) + 1, f"{okunan} parça okundu"


def test_kucuk_govde_gecer():
    durum, _, _ = asyncio.run(_cagir("/api/ssl/pfx-convert", {
        "Content-Type": "application/json"}, [json.dumps({"cert_pem": "x", "key_pem": "y"}).encode()]))
    assert durum == 400                                     # sınır değil, içerik hatası


# ── PFX dönüştürme ───────────────────────────────────────────────────────────

def _sertifika(anahtar):
    ad = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ornek.com")])
    simdi = datetime.datetime.now(datetime.timezone.utc)
    return (x509.CertificateBuilder().subject_name(ad).issuer_name(ad)
            .public_key(anahtar.public_key()).serial_number(1)
            .not_valid_before(simdi).not_valid_after(simdi + datetime.timedelta(days=1))
            .sign(anahtar, hashes.SHA256()))


def _pem(sertifika=None, anahtar=None, parola=None):
    if sertifika is not None:
        return sertifika.public_bytes(serialization.Encoding.PEM).decode()
    sif = (serialization.BestAvailableEncryption(parola) if parola else serialization.NoEncryption())
    return anahtar.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                 sif).decode()


@pytest.fixture(scope="module")
def ec_cifti():
    k = ec.generate_private_key(ec.SECP256R1())
    return k, _sertifika(k)


def test_pfx_dogru_anahtarla_olusur(istemci, ec_cifti):
    k, c = ec_cifti
    r = istemci.post("/api/ssl/pfx-convert", json={"cert_pem": _pem(c), "key_pem": _pem(anahtar=k),
                                                    "password": "gizli"})
    assert r.status_code == 200, r.text
    anahtar, sertifika, _ = pkcs12.load_key_and_certificates(r.content, b"gizli")
    assert sertifika == c


def test_pfx_yanlis_anahtari_reddeder(istemci, ec_cifti):
    """Eskiden çalışmayan PFX hatasız indiriliyordu."""
    _, c = ec_cifti
    baska = ec.generate_private_key(ec.SECP256R1())
    r = istemci.post("/api/ssl/pfx-convert", json={"cert_pem": _pem(c), "key_pem": _pem(anahtar=baska)})
    assert r.status_code == 400 and "ait değil" in r.json()["detail"]


def test_pfx_sifreli_anahtar_acik_mesaj(istemci, ec_cifti):
    k, c = ec_cifti
    r = istemci.post("/api/ssl/pfx-convert", json={"cert_pem": _pem(c),
                                                    "key_pem": _pem(anahtar=k, parola=b"p")})
    assert r.status_code == 400 and "parolayla" in r.json()["detail"]


def test_pfx_buyuk_rsa_reddedilir(istemci, monkeypatch):
    """RSA-16384 yüklemesi 50 sn CPU idi. Test hızı için tavan düşürülür."""
    from routers import ssl_tools
    monkeypatch.setattr(ssl_tools, "_RSA_AZAMI_BIT", 1024)
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    r = istemci.post("/api/ssl/pfx-convert", json={"cert_pem": _pem(_sertifika(k)),
                                                    "key_pem": _pem(anahtar=k)})
    assert r.status_code == 400 and "en fazla 1024 bit" in r.json()["detail"]


def test_pfx_ana_dongude_ayristirmaz(istemci, ec_cifti, monkeypatch):
    from routers import ssl_tools
    asil = ssl_tools._pfx_olustur
    is_parcacigi = []

    def izle(*a):
        is_parcacigi.append(threading.current_thread().name)
        return asil(*a)

    monkeypatch.setattr(ssl_tools, "_pfx_olustur", izle)
    k, c = ec_cifti
    assert istemci.post("/api/ssl/pfx-convert", json={"cert_pem": _pem(c),
                                                       "key_pem": _pem(anahtar=k)}).status_code == 200
    assert is_parcacigi and is_parcacigi[0].startswith("ssl-crypto")


def test_pfx_rsa_dogrulamasi_atlanir_ama_imza_sinanir(monkeypatch):
    """Pahalı RSA tutarlılık kontrolü atlanır; bozuk özel anahtar imza turunda yakalanır."""
    from routers import ssl_tools
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    c = _sertifika(k)
    cagrilar = []
    asil = serialization.load_pem_private_key

    def izle(veri, password=None, **kw):
        cagrilar.append(kw)
        return asil(veri, password, **kw)

    monkeypatch.setattr(ssl_tools.serialization, "load_pem_private_key", izle)
    assert ssl_tools._pfx_olustur(_pem(c), _pem(anahtar=k), None, "")
    assert cagrilar[0].get("unsafe_skip_rsa_key_validation") is True
    monkeypatch.setattr(ssl_tools, "_imza_turu", lambda a, b: False)
    with pytest.raises(ssl_tools._PfxHatasi, match="bozuk"):
        ssl_tools._pfx_olustur(_pem(c), _pem(anahtar=k), None, "")


def test_pfx_ca_sayisi_sinirli(istemci, ec_cifti):
    k, c = ec_cifti
    r = istemci.post("/api/ssl/pfx-convert", json={"cert_pem": _pem(c), "key_pem": _pem(anahtar=k),
                                                    "ca_pem": _pem(c) * 21})
    assert r.status_code == 400 and "en fazla 20" in r.json()["detail"]


def test_pfx_alan_boyu_sinirli(istemci):
    r = istemci.post("/api/ssl/pfx-convert", json={"cert_pem": "A" * (64 * 1024 + 1), "key_pem": "x"})
    assert r.status_code == 422


# ── Son güvenlik kontrolünde bulunanlar ──────────────────────────────────────

def _der_tamsayi(x):
    b = x.to_bytes((x.bit_length() + 8) // 8, "big") or b"\0"
    return b"\x02" + _der_uzunluk(len(b)) + b


def _der_uzunluk(n):
    if n < 128:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _sahte_rsa_pem(gercek):
    """n gerçek (2048 bit, tavanı geçer) ama p 60000 bit. Python kurucusu bunu
    reddeder; saldırgan PEM'i elle kurar ve OpenSSL doğrulamasız yükler."""
    import base64
    g = gercek.private_numbers()
    buyuk = (1 << 60000) + 1
    alanlar = [0, g.public_numbers.n, g.public_numbers.e, g.d, buyuk, g.q, buyuk - 3, g.dmq1, buyuk - 5]
    govde = b"".join(_der_tamsayi(x) for x in alanlar)
    der = b"\x30" + _der_uzunluk(len(govde)) + govde
    return ("-----BEGIN RSA PRIVATE KEY-----\n" + base64.encodebytes(der).decode()
            + "-----END RSA PRIVATE KEY-----\n")


def test_pfx_tutarsiz_rsa_bilesenleri_imzadan_once_reddedilir():
    """Ölçüldü: bu PEM ile TEK imza 168 sn CPU — kripto havuzu kilitlenirdi."""
    import time
    from routers import ssl_tools
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = _sahte_rsa_pem(k)
    assert len(pem) < ssl_tools._PFX_ALAN_SINIRI          # alan sınırına takılmıyor
    bas = time.monotonic()
    with pytest.raises(ssl_tools._PfxHatasi, match="tutarsız"):
        ssl_tools._pfx_olustur(_pem(_sertifika(k)), pem, None, "")
    assert time.monotonic() - bas < 2


def test_pfx_buyuk_dsa_reddedilir(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric import dsa
    from routers import ssl_tools
    monkeypatch.setattr(ssl_tools, "_DSA_AZAMI_BIT", 1024)
    k = dsa.generate_private_key(key_size=2048)
    with pytest.raises(ssl_tools._PfxHatasi, match="DSA"):
        ssl_tools._pfx_olustur(_pem(_sertifika(k)), _pem(anahtar=k), None, "")


def test_govde_siniri_muafiyeti_tam_eslesme():
    import govde_siniri as gs
    assert gs.sinir_bul("/api/ftp/upload") is None
    assert gs.sinir_bul("/api/ftp/upload-toplu") == 8 * 1024 * 1024
    assert gs.sinir_bul("/api/ssl/pfx-convert") == gs.VARSAYILAN_SINIR
