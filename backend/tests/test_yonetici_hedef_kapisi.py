"""SSH / RDP hedef kapısı ve SSH kanal yazımı (22 Ara 2026 incelemesi, 5. madde).

* SSH ve RDP panelin KENDİSİNE bağlanabiliyordu. Bu makinede sshd root
  parolasını kabul ediyor ve fail2ban 127.0.0.1'i muaf tutuyor: Basic Auth'u
  ele geçiren biri /api/ssh/ws üzerinden sınırsız root parola denemesi
  yapabiliyordu. FTP'nin kapısı ortaklaştırıldı (net_validation).
* SSH `channel.send()` dönüş değerine bakmıyordu: büyük yapıştırma sessizce
  kesiliyor ya da pencere dolunca oturum "zaman aşımı" ile düşüyordu.
* Genel araçların kapısı CGNAT'ı ve sunucunun kendi genel IP'sini (standart
  dışı portlarda) geçiriyordu.

Ağ gerekmez: hiçbir uzak sunucuya bağlanılmaz.
"""
import ipaddress
import socket

import pytest
from fastapi import HTTPException

import net_validation as nv

ORIGIN = {"origin": "http://testserver"}


# ── Genel araç kapısı ────────────────────────────────────────────────────────

@pytest.mark.parametrize("ip,genel", [
    ("8.8.8.8", True),
    ("2606:4700:4700::1111", True),
    ("100.64.0.1", False),            # CGNAT
    ("100.100.100.200", False),       # Alibaba metadata (CGNAT içinde)
    ("168.63.129.16", False),         # Azure WireServer
    ("fec0::1", False),               # eski IPv6 site-local
    ("::ffff:100.64.0.1", False),     # eşlenmiş gösterimle gizleme
])
def test_is_public_ip_sikilastirildi(ip, genel):
    assert nv.is_public_ip(ip) is genel


def test_kendi_genel_ip_standart_disi_portta_reddedilir(monkeypatch):
    """lo üzerinden ufw'nin DIŞARIYA kapadığı portlara ulaşılıyordu."""
    kendi = "93.184.216.34"
    monkeypatch.setattr(nv, "yerel_adres_mi", lambda ip: str(ip) == kendi)
    with pytest.raises(HTTPException):
        nv.resolve_public_ips(kendi, 3048)
    # Bu sunucudaki siteler kontrol edilebilmeli
    assert nv.resolve_public_ips(kendi, 443) == [kendi]
    assert nv.resolve_public_ips(kendi, 993) == [kendi]


# ── Yönetici hedef kapısı (SSH/RDP/FTP ortak) ────────────────────────────────

@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "169.254.169.254",
                                  "0.0.0.0", "168.63.129.16"])
def test_yonetici_kapisi_paneli_reddeder(host):
    import asyncio
    with pytest.raises(HTTPException) as e:
        asyncio.run(nv.yonetici_hedefini_coz(host, 22))
    assert e.value.status_code == 400


def test_yonetici_kapisi_ozel_agi_serbest_birakir():
    """Teknisyenler iç ağdaki hosting sunucularına da bağlanıyor."""
    import asyncio
    assert asyncio.run(nv.yonetici_hedefini_coz("10.20.30.40", 22)) == "10.20.30.40"


def test_kendi_genel_ip_yonetici_kapisinda_reddedilir():
    """Kendi adresini çekirdeğe sor: UDP connect kaynak olarak hedefin kendisini seçer."""
    import asyncio
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))            # paket gitmez, yalnızca rota seçilir
        kendi = s.getsockname()[0]
    if ipaddress.ip_address(kendi).is_loopback:
        pytest.skip("varsayılan rota yok")
    with pytest.raises(HTTPException):
        asyncio.run(nv.yonetici_hedefini_coz(kendi, 22))


# ── SSH ──────────────────────────────────────────────────────────────────────

@pytest.fixture
def ssh_baglantisi_yasak(monkeypatch):
    """Kapı geçilirse test BAŞARISIZ olsun — hiçbir yere bağlanılmamalı."""
    import paramiko
    denemeler = []

    def connect(self, hostname, *a, **kw):
        denemeler.append(hostname)
        raise paramiko.AuthenticationException("test")

    monkeypatch.setattr(paramiko.SSHClient, "connect", connect)
    return denemeler


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "169.254.169.254"])
def test_ssh_paneli_hedefleyemez(istemci, ssh_baglantisi_yasak, host):
    with istemci.websocket_connect("/api/ssh/ws", headers=ORIGIN) as ws:
        ws.send_json({"host": host, "port": 22, "username": "root", "password": "x"})
        mesaj = ws.receive_text()
    assert mesaj.strip().startswith("Hata:")
    assert "panel sunucusunun kendisine" in mesaj
    assert ssh_baglantisi_yasak == []


def test_ssh_dogrulanan_ipye_baglanir(istemci, ssh_baglantisi_yasak):
    with istemci.websocket_connect("/api/ssh/ws", headers=ORIGIN) as ws:
        ws.send_json({"host": "10.20.30.40", "username": "u", "password": "x"})
        ws.receive_text()                       # "Bağlanıyor…"
        hata = ws.receive_text()
    assert ssh_baglantisi_yasak == ["10.20.30.40"]
    assert "Kimlik doğrulama başarısız" in hata


@pytest.mark.parametrize("ilk", [[1, 2], {"host": "h", "username": "u", "port": "abc"},
                                 {"host": "h", "username": "u", "port": 70000}])
def test_ssh_bozuk_ilk_mesaj_temiz_hata_verir(istemci, ssh_baglantisi_yasak, ilk):
    """Eskiden AttributeError/ValueError yakalanmadan 1011 ile kapanıyordu."""
    with istemci.websocket_connect("/api/ssh/ws", headers=ORIGIN) as ws:
        ws.send_json(ilk)
        assert ws.receive_text().strip().startswith("Hata:")


class _SahteKanal:
    """paramiko gibi: tek çağrıda en fazla `azami` bayt; ara ara pencere dolu."""

    def __init__(self, azami=1000, dolu_her=3):
        self.alinan = bytearray()
        self.closed = False
        self._azami, self._dolu_her, self._n = azami, dolu_her, 0

    def send(self, veri):
        self._n += 1
        if self._n % self._dolu_her == 0:
            raise socket.timeout()
        parca = bytes(veri[:self._azami])
        self.alinan.extend(parca)
        return len(parca)


def test_ssh_buyuk_yapistirma_eksiksiz_gider():
    import asyncio
    from routers.ssh import _kanala_yaz
    veri = bytes(range(256)) * 200                      # 51 KB
    k = _SahteKanal()
    asyncio.run(_kanala_yaz(k, veri))
    assert bytes(k.alinan) == veri


def test_ssh_kapanan_kanalda_takilmaz():
    import asyncio
    from routers.ssh import _kanala_yaz

    class Kapali(_SahteKanal):
        def send(self, veri):
            raise socket.timeout()

    k = Kapali()
    k.closed = True
    with pytest.raises(ConnectionError):
        asyncio.run(_kanala_yaz(k, b"x" * 10))


# ── RDP ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "169.254.169.254"])
def test_rdp_paneli_hedefleyemez(istemci, host):
    r = istemci.post("/api/rdp/session", json={"hostname": host, "username": "u"})
    assert r.status_code == 400


def test_rdp_bileti_dogrulanmis_ipyi_tasir(istemci):
    from routers import rdp
    r = istemci.post("/api/rdp/session", json={"hostname": "10.20.30.40", "username": "u",
                                               "password": "p"})
    assert r.status_code == 200, r.text
    params = rdp._tickets.redeem(r.json()["ticket"])
    assert params["hostname"] == "10.20.30.40"
