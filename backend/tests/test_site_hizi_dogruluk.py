"""Site Hızı ölçüm doğruluğu — teknisyene yanlış teşhis gösteren yerler.

22 Ara 2026 incelemesi:
  * Boş/beyaz sayfa 100 puan alıyordu (FCP yok → yalnız TBT=0 kalıyordu).
  * "Sunucu yanıt süresi" yönlendirmeyi değil 301'in kendisini ölçüyordu;
    `ornek.com → 301 → www.ornek.com` sitesinde 5 ms'lik nginx yanıtı.
  * Eksik ara sertifikalı site doğrulayan TLS bağlamında düşüyor, ölçüm düz
    HTTP'ye iniyordu (tarayıcı aynı siteyi açarken).

Ağ gerekmez: yerel sunucular + çözümleme monkeypatch'i.
"""
import asyncio
import datetime
import ssl

import pytest
from fastapi import HTTPException

from routers.site_speed import scoring, timing


# ── Skor ─────────────────────────────────────────────────────────────────────

def test_fcp_yoksa_skor_yok():
    # Boş sayfa: FCP/LCP/CLS yok, uzun görev yok → TBT=0
    skor = scoring.performance_score({
        "first-contentful-paint": None, "largest-contentful-paint": None,
        "total-blocking-time": 0.0, "cumulative-layout-shift": None,
    }, "mobile")
    assert skor is None
    assert scoring.score_status(skor) == "info"


def test_normal_sayfa_skorlanir():
    skor = scoring.performance_score({
        "first-contentful-paint": 1800, "largest-contentful-paint": 2500,
        "total-blocking-time": 200, "cumulative-layout-shift": 0.1,
    }, "mobile")
    assert isinstance(skor, int) and 0 < skor <= 100


# ── Yerel sunucular ──────────────────────────────────────────────────────────

async def _sunucu(yanit: bytes, ssl_ctx=None):
    async def isle(okuyucu, yazici):
        try:
            await okuyucu.readuntil(b"\r\n\r\n")
            yazici.write(yanit)
            await yazici.drain()
        finally:
            yazici.close()

    srv = await asyncio.start_server(isle, "127.0.0.1", 0, ssl=ssl_ctx)
    return srv, srv.sockets[0].getsockname()[1]


@pytest.fixture
def yerel_cozum(monkeypatch):
    """*.test → 127.0.0.1; 'ic.test' özel adrese çözülüyormuş gibi reddedilir."""
    async def coz(host, port=0):
        if host == "ic.test":
            raise HTTPException(400, "Hedef özel / yerel bir adrese çözümleniyor")
        return ["127.0.0.1"]
    monkeypatch.setattr(timing, "resolve_public_ips_async", coz)


def test_yonlendirme_izlenir_ve_son_sayfa_olculur(yerel_cozum):
    async def senaryo():
        hedef, p_hedef = await _sunucu(
            b"HTTP/1.1 200 OK\r\nServer: Apache\r\nX-Powered-By: PHP/8.1.2\r\n"
            b"Content-Length: 0\r\n\r\n")
        yonlen, p_yon = await _sunucu(
            f"HTTP/1.1 301 Moved\r\nServer: nginx\r\n"
            f"Location: http://www.ornek.test:{p_hedef}/anasayfa\r\n"
            f"Content-Length: 0\r\n\r\n".encode())
        async with hedef, yonlen:
            return await timing._zinciri_izle(f"http://ornek.test:{p_yon}/")

    adimlar, son = asyncio.run(senaryo())
    assert [a["status"] for a in adimlar] == [301]
    host, ip, port, yol, tls = son
    assert (host, yol, tls) == ("www.ornek.test", "/anasayfa", False)


def test_ic_adrese_yonlendirme_izlenmez(yerel_cozum):
    async def senaryo():
        yonlen, p = await _sunucu(
            b"HTTP/1.1 302 Found\r\nLocation: http://ic.test:6379/\r\n"
            b"Content-Length: 0\r\n\r\n")
        async with yonlen:
            return await timing._zinciri_izle(f"http://ornek.test:{p}/")

    adimlar, son = asyncio.run(senaryo())
    assert son is None
    assert adimlar[-1] == {"url": "http://ic.test:6379/", "status": 0, "engellendi": True}


def _kendinden_imzali(tmp_path) -> ssl.SSLContext:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    anahtar = ec.generate_private_key(ec.SECP256R1())
    ad = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ornek.test")])
    simdi = datetime.datetime.now(datetime.timezone.utc)
    sert = (x509.CertificateBuilder().subject_name(ad).issuer_name(ad)
            .public_key(anahtar.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(simdi - datetime.timedelta(days=1))
            .not_valid_after(simdi + datetime.timedelta(days=30))
            .sign(anahtar, hashes.SHA256()))
    (tmp_path / "s.pem").write_bytes(sert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "k.pem").write_bytes(anahtar.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(tmp_path / "s.pem", tmp_path / "k.pem")
    return ctx


def test_dogrulanamayan_sertifikada_da_olcum_yapilir(tmp_path):
    """Eksik ara sertifika vakasının vekili: zincir doğrulanamıyor ama site ayakta."""
    async def senaryo():
        srv, p = await _sunucu(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n",
                               ssl_ctx=_kendinden_imzali(tmp_path))
        async with srv:
            return await timing._single_run("ornek.test", "127.0.0.1", "/", p, use_tls=True)

    r = asyncio.run(senaryo())
    assert r["status"] == 200
    assert r["tls_ms"] > 0
