"""İstek gövdesi boyut sınırı — saf ASGI ara katmanı.

Neden gerekli (22 Ara 2026 incelemesi, 4b): nginx'teki `client_max_body_size
550M` FTP yüklemesi için konmuştu ama SUNUCU düzeyinde; kimlik doğrulamasız
her JSON ucu 550 MB gövde kabul ediyordu. Starlette JSON gövdesini belleğe
TAMAMEN okur ve sonra ayrıştırır — Pydantic'in `max_length` sınırları ancak
ondan sonra devreye girer. Ölçüldü: 100 MB'lık gövde süreç belleğini en
yüksek noktada 300 MB artırıyor. 550 MB'lık iki eşzamanlı istek birimin 2G
tavanını aşar; OOM katili en büyük süreci (uvicorn) öldürür, servis yeniden
başlar ve açık SSH/RDP/FTP oturumları düşer.

Sınır ÖNCE `Content-Length` ile uygulanır (tek bayt okunmadan 413). Başlık
yoksa (parçalı gönderim) gövde okunurken sayılır; aşıldığı an 413 fırlatılır.
FastAPI gövde ayrıştırırken yükselen `HTTPException`'ı olduğu gibi geçirir.

FTP yüklemesi bu katmandan MUAFTIR: gövdeyi diske ya da belleğe almadan
doğrudan FTP sunucusuna akıtır ve kendi sınırını (`MAX_UPLOAD_BYTES`)
kendisi uygular.
"""
from fastapi import HTTPException

VARSAYILAN_SINIR = 2 * 1024 * 1024
# Bu katmandan muaf yollar — TAM eşleşme. Önekle eşleşseydi ileride eklenen
# `/api/ftp/upload-...` gibi bir uç da sessizce sınırsız kalırdı.
MUAF_YOLLAR = {"/api/ftp/upload"}
# Önek → sınır (bayt). İlk eşleşen geçerlidir.
ONEK_SINIRLARI: list[tuple[str, int]] = [
    # Satır içi düzenleyici: 1M karakter içerik, JSON kaçışıyla en kötü ~6 MB
    ("/api/ftp/", 8 * 1024 * 1024),
]


def sinir_bul(yol: str) -> int | None:
    """Bayt sınırı; None = bu katman uygulamaz (uç kendisi uygular)."""
    if yol in MUAF_YOLLAR:
        return None
    for onek, sinir in ONEK_SINIRLARI:
        if yol.startswith(onek):
            return sinir
    return VARSAYILAN_SINIR


def _asildi(sinir: int) -> HTTPException:
    return HTTPException(413, f"İstek gövdesi çok büyük — en fazla {sinir // 1024} KB gönderilebilir")


class GovdeSiniri:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        sinir = sinir_bul(scope.get("path", ""))
        if sinir is None:
            return await self.app(scope, receive, send)

        for ad, deger in scope.get("headers") or []:
            if ad == b"content-length":
                try:
                    beyan = int(deger)
                except ValueError:
                    return await _yanit(send, 400, "Geçersiz Content-Length")
                if beyan > sinir:
                    # Gövde hiç okunmadan — uygulama çağrılmaz
                    return await _yanit(send, 413, _asildi(sinir).detail)

        alinan = 0

        async def sayan_receive():
            nonlocal alinan
            mesaj = await receive()
            if mesaj.get("type") == "http.request":
                alinan += len(mesaj.get("body", b""))
                if alinan > sinir:
                    raise _asildi(sinir)
            return mesaj

        await self.app(scope, sayan_receive, send)


async def _yanit(send, kod: int, detay: str) -> None:
    import json
    govde = json.dumps({"detail": detay}, ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": kod,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(govde)).encode()),
                            (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": govde})
