"""WebSocket kapıları: CSWSH (Origin) ve tek kullanımlık bilet.

Neden ayrı bir dosya: `check_origin` düzeltmesi aylarca YALNIZCA /opt'ta
yaşadı, depodaki ssh.py/rdp.py onu içermiyordu (22 Ara 2026 incelemesi).
Depodan canlıya kopyalayan herhangi bir dağıtım YÜKSEK şiddetli CSWSH'ı
sessizce geri getirirdi. Bu testler o geri dönüşü kırmızıya çevirir.

Ağ gerekmez: Origin reddi accept()'ten ÖNCE olur, hiçbir uzak sunucuya
bağlanılmaz.
"""
import time

import pytest
from starlette.websockets import WebSocketDisconnect

from ws_utils import TicketStore

KOTU_ORIGIN = {"origin": "https://saldirgan.example"}


@pytest.mark.parametrize("yol", ["/api/ssh/ws", "/api/rdp/ws?ticket=yok"])
def test_yabanci_origin_accept_oncesi_reddedilir(istemci, yol):
    with pytest.raises(WebSocketDisconnect) as hata:
        with istemci.websocket_connect(yol, headers=KOTU_ORIGIN):
            pass
    assert hata.value.code == 1008


def test_ayni_origin_ssh_kabul_edilir(istemci):
    """Kapı fazla sıkı olmasın: panelin kendi origin'i geçmeli."""
    with istemci.websocket_connect(
            "/api/ssh/ws", headers={"origin": "http://testserver"}) as ws:
        # İlk mesaj bağlantı parametresi bekleniyor; boş nesne → doğrulama
        # metni döner, yani soket kabul edilmiş ve hiçbir yere bağlanılmamıştır.
        ws.send_json({})
        assert "zorunlu" in ws.receive_text()


def test_bilet_tek_kullanimlik():
    depo = TicketStore(ttl=60)
    bilet = depo.issue({"host": "ornek.com"})
    assert depo.redeem(bilet) == {"host": "ornek.com"}
    assert depo.redeem(bilet) is None          # tekrar oynatma


def test_bilet_suresi_dolar(monkeypatch):
    depo = TicketStore(ttl=60)
    simdi = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: simdi)
    bilet = depo.issue({"host": "ornek.com"})
    monkeypatch.setattr(time, "monotonic", lambda: simdi + 61)
    assert depo.redeem(bilet) is None
