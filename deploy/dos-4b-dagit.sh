#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════════════
# HostCheck — kalan DoS yolları (4b) — canlıya al
#
#   sudo bash deploy/dos-4b-dagit.sh
#
# 22 Ara 2026 incelemesinin 4b maddesi.
#
# Backend:
#   - Gövde sınırı (govde_siniri.py): kimlik doğrulamasız JSON uçları 550 MB
#     gövdeyi belleğe alıyordu (nginx sınırı sunucu düzeyinde). 100 MB → +300 MB
#     ölçüldü; iki büyük istek uvicorn'u OOM ile düşürüp oturumları koparırdı.
#     Artık 2 MB (FTP JSON 8 MB), Content-Length ile gövde okunmadan 413.
#   - FTP yüklemesi: gövde akışla FTP'ye gider, diske inmez. Oturum / ad /
#     boy / rate limit gövdeden ÖNCE. Eskiden 550 MB diske indikten sonra 401.
#   - PFX dönüştürme: ayrıştırma kripto havuzunda. RSA-16384 anahtar ana
#     döngüde 50 sn donduruyordu. Yanlış anahtar artık reddediliyor (eskiden
#     çalışmayan PFX indiriliyordu). Elle kurulmuş anahtar kripto havuzunu
#     kilitleyemez (bileşen denetimi).
# Frontend:
#   - Yükleme yeni sözleşmeyle (ham gövde + başlıklar). Dağıtımdan önce açık
#     kalmış sekme yüklemede "sayfayı yenileyin" (415) görür.
#
# SIRA: backend → import kontrolü → frontend → CLAUDE.md → restart (son).
# Backend ve frontend AYNI ANDA gitmeli — yükleme sözleşmesi değişti.
# Restart'ta açık SSH/RDP/FTP oturumları düşer.
#
# Hedefler SHA-256 ile doğrulanır; betik idempotenttir; geri alma sonda yazar.
# ══════════════════════════════════════════════════════════════════════════════
set -euo pipefail

BETIK_DIZINI=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
YEREL="$BETIK_DIZINI/yerel.env"
[ -f "$YEREL" ] && . "$YEREL"
SRC_KOK=${SRC:-$(dirname "$BETIK_DIZINI")}
SRC="$SRC_KOK/backend"
DIST="$SRC_KOK/frontend/dist"
DST=/opt/hostcheck/backend
WEB=${WEB_KOKU:?yerel.env içinde WEB_KOKU tanımlı değil}
SVC=hostcheck-backend
YEDEK=/opt/hostcheck/dos4b-yedek-$(date +%Y%m%d-%H%M%S)

DOSYALAR=(
  govde_siniri.py
  main.py
  routers/ssl_tools.py
  routers/ftp/session.py
  tests/test_ftp.py
  tests/test_dos_4b.py
)

# 23 Ara 2026, 0d3a242 dağıtımından sonra /opt'ta ölçülen hâl
# (govde_siniri.py ve test_dos_4b.py canlıda yok — yeni dosya)
declare -A BEKLENEN=(
  [main.py]=0e45844ec80d7665c556eb8a3c280f2d5ee35af89a792274e4de22330375a16d
  [routers/ssl_tools.py]=ba96fbed9f1cc5516d60ed92a553d726b3557684f08ecd699debc208ae09d8b2
  [routers/ftp/session.py]=38ea5ac142687a8259ace0667ed524cc3584e5dd0f32d4bbc3f6d563c6ab9bc0
  [tests/test_ftp.py]=a86112e906d92d27031cf9aaec4d45986c7fbf0eaa72a6c7f6013071cea4a241
)

bilgi() { printf '\n\033[1;34m▸ %s\033[0m\n' "$*"; }
ok()    { printf '\033[0;32m  ✓ %s\033[0m\n' "$*"; }
uyari() { printf '\033[0;33m  ! %s\033[0m\n' "$*"; }
hata()  { printf '\033[0;31m  ✗ %s\033[0m\n' "$*" >&2; exit 1; }

# ── 0. Ön koşullar ───────────────────────────────────────────────────────────
bilgi "Ön koşullar"
[ "$(id -u)" -eq 0 ] || hata "sudo ile çalıştırın"
[ -d "$SRC" ] || hata "kaynak yok: $SRC"
[ -d "$WEB" ] || hata "web kökü yok: $WEB"

grep -q "^class GovdeSiniri" "$SRC/govde_siniri.py"                  || hata "kaynak eski: gövde sınırı yok"
grep -q "app.add_middleware(GovdeSiniri)" "$SRC/main.py"               || hata "kaynak eski: gövde sınırı kayıtlı değil"
grep -q "async def _govde_parcalari" "$SRC/routers/ftp/session.py"     || hata "kaynak eski: akışlı yükleme yok"
grep -q "^def _anahtar_boyutlari_makul" "$SRC/routers/ssl_tools.py"    || hata "kaynak eski: PFX anahtar denetimi yok"
grep -q "^def dnssec_analizi" "$SRC/routers/dns_toolbox.py"            || hata "kaynak 3b'den ESKİ — yanlış ağaç"
for f in "${DOSYALAR[@]}"; do [ -f "$SRC/$f" ] || hata "kaynakta yok: $f"; done
[ -f "$DIST/index.html" ] || hata "frontend derlemesi yok: $DIST (cd frontend && npm run build)"
grep -q "X-FTP-Dosya" "$DIST"/assets/*.js          || hata "frontend derlemesi ESKİ (yükleme sözleşmesi) — npm run build"
grep -q "Ad sunucusunun yanıtı" "$DIST"/assets/*.js || hata "frontend derlemesi 3b'den ESKİ — npm run build"
grep -q "Aracı yeniden başlat" "$DIST"/assets/*.js  || hata "frontend derlemesi 3. maddeden ESKİ — npm run build"
ok "kaynak ve derleme yeni sürüm"

"$DST/venv/bin/python" -c "
from cryptography.hazmat.primitives import serialization as s
import inspect
assert 'unsafe_skip_rsa_key_validation' in inspect.signature(s.load_pem_private_key).parameters
" || hata "canlı venv'deki cryptography unsafe_skip_rsa_key_validation desteklemiyor"
ok "bağımlılıklar canlı venv'de mevcut"

for f in "${!BEKLENEN[@]}"; do
  hedef="$DST/$f"
  [ -e "$hedef" ] || hata "hedef dosya yok: $hedef"
  if [ "$(sha256sum "$hedef" | cut -d' ' -f1)" != "${BEKLENEN[$f]}" ]; then
    cmp -s "$SRC/$f" "$hedef" && continue
    hata "$hedef betik yazıldıktan sonra DEĞİŞMİŞ. Kör kopyalama bu değişikliği
     geri alır. Önce karşılaştırın:  diff $hedef $SRC/$f"
  fi
done
ok "/opt hedefleri beklenen hâlde"

# ── 1. Yedek ─────────────────────────────────────────────────────────────────
bilgi "Yedek alınıyor → $YEDEK"
mkdir -p "$YEDEK"
chmod 700 "$YEDEK"
LOG="$YEDEK/dagitim.log"
trap '' HUP
exec > >(tee --output-error=warn -a "$LOG") 2>&1
mevcutlar=()
for f in "${DOSYALAR[@]}"; do [ -e "$DST/$f" ] && mevcutlar+=("$f"); done
tar czf "$YEDEK/backend.tgz" -C "$DST" "${mevcutlar[@]}"
printf '%s\n' "${DOSYALAR[@]}" > "$YEDEK/dosyalar.txt"
printf '%s\n' "${mevcutlar[@]}" > "$YEDEK/onceden-vardi.txt"
cp -a "$WEB/index.html" "$YEDEK/index.html"
ok "${#mevcutlar[@]} backend dosyası ve index.html yedeklendi"

geri_al() {
  bilgi "GERİ ALINIYOR — backend VE frontend"
  while read -r f; do
    grep -qxF "$f" "$YEDEK/onceden-vardi.txt" || rm -f "$DST/$f"
  done < "$YEDEK/dosyalar.txt"
  tar xzf "$YEDEK/backend.tgz" -C "$DST"
  cp -a "$YEDEK/index.html" "$WEB/index.html"
}

# ── 2. Kaynakta doğrulama ────────────────────────────────────────────────────
bilgi "Söz dizimi kaynakta doğrulanıyor"
for f in "${DOSYALAR[@]}"; do
  "$DST/venv/bin/python" -m py_compile "$SRC/$f" || hata "$f derlenmedi"
done
ok "hepsi derlendi"

# ── 3. Dosyalar — servis yeniden başlatılmadan ÖNCE ──────────────────────────
bilgi "Backend dosyaları kopyalanıyor"
for f in "${DOSYALAR[@]}"; do
  install -D -o hostcheck -g hostcheck -m 644 "$SRC/$f" "$DST/$f"
done
ok "${#DOSYALAR[@]} dosya"

bilgi "Uygulama import ediliyor (servisi yeniden başlatmadan önce)"
( cd "$DST" && sudo -u hostcheck "$DST/venv/bin/python" -c "
import main
from govde_siniri import GovdeSiniri
assert any(m.cls is GovdeSiniri for m in main.app.user_middleware)
from routers.ssl_tools import _pfx_olustur, _anahtar_boyutlari_makul
from routers.ftp.session import _govde_parcalari
" ) || { geri_al; hata "import başarısız — geri alındı"; }
ok "import temiz"

bilgi "Frontend kopyalanıyor → $WEB"
# --delete YOK: eski hash'li asset'ler zararsızdır; açık sekmeler onları ister.
cp -r "$DIST"/assets/. "$WEB"/assets/
[ -f "$DIST/favicon.svg" ] && cp "$DIST/favicon.svg" "$WEB/favicon.svg"
cp "$DIST/index.html" "$WEB/.index.html.yeni"
mv -f "$WEB/.index.html.yeni" "$WEB/index.html"
chown -R www-data:www-data "$WEB" 2>/dev/null || true
ok "frontend dağıtıldı"

install -o hostcheck -g hostcheck -m 664 "$SRC_KOK/CLAUDE.md" /opt/hostcheck/CLAUDE.md
ok "CLAUDE.md eşitlendi"

# ── 4. Servis — son adım ─────────────────────────────────────────────────────
bilgi "Servis yeniden başlatılıyor (panelin SSH aracındaysanız terminal kopabilir; betik devam eder, log: $LOG)"
systemctl restart "$SVC"
hazir=0
for _ in $(seq 1 60); do
  systemctl is-active --quiet "$SVC" \
    || { journalctl -u "$SVC" -n 50 --no-pager; geri_al; systemctl restart "$SVC"; hata "servis ayağa kalkmadı — geri alındı"; }
  if curl -fsS -m 3 http://127.0.0.1:8000/api/health >/dev/null 2>&1; then hazir=1; break; fi
  sleep 1
done
[ "$hazir" = "1" ] || { journalctl -u "$SVC" -n 50 --no-pager; geri_al; systemctl restart "$SVC"; hata "servis 60 sn içinde yanıt vermedi — geri alındı"; }
ok "$SVC çalışıyor"

# ── 5. Duman testi (dış ağa çıkmaz — hepsi 127.0.0.1) ────────────────────────
bilgi "Duman testi"
kod=$(curl -s -o /dev/null -w '%{http_code}' -m 10 -X POST http://127.0.0.1:8000/api/ssl/pfx-convert \
        -H 'Content-Type: application/json' -H 'Content-Length: 4194304' --data-binary '{}' || true)
[ "$kod" = "413" ] || { geri_al; systemctl restart "$SVC"; hata "büyük gövde reddedilmedi ($kod) — geri alındı"; }
ok "4 MB beyan eden JSON gövdesi okunmadan reddediliyor (413)"

kod=$(curl -s -o /dev/null -w '%{http_code}' -m 10 -X POST http://127.0.0.1:8000/api/ftp/upload \
        -H 'Content-Type: application/octet-stream' -H 'X-FTP-Dosya: a.bin' --data-binary 'x' || true)
[ "$kod" = "410" ] || { geri_al; systemctl restart "$SVC"; hata "oturumsuz yükleme $kod döndü (beklenen 410) — geri alındı"; }
ok "oturumsuz yükleme gövdeden önce reddediliyor (410)"

( cd / && sudo -u hostcheck "$DST/venv/bin/python" -I - <<'PY'
import datetime, json, urllib.request, urllib.error
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as s
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
def cift():
    k = ec.generate_private_key(ec.SECP256R1()); ad = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "duman.test")])
    t = datetime.datetime.now(datetime.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(ad).issuer_name(ad).public_key(k.public_key()).serial_number(1)
         .not_valid_before(t).not_valid_after(t + datetime.timedelta(days=1)).sign(k, hashes.SHA256()))
    return (k.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption()).decode(),
            c.public_bytes(s.Encoding.PEM).decode())
def gonder(cert, key):
    r = urllib.request.Request("http://127.0.0.1:8000/api/ssl/pfx-convert",
        data=json.dumps({"cert_pem": cert, "key_pem": key}).encode(), headers={"Content-Type": "application/json"})
    try:
        return urllib.request.urlopen(r, timeout=20).status, ""
    except urllib.error.HTTPError as e:
        return e.code, json.load(e).get("detail", "")
(k1, c1), (k2, _) = cift(), cift()
dogru, yanlis = gonder(c1, k1), gonder(c1, k2)
print("doğru anahtar:", dogru[0], "| yanlış anahtar:", yanlis[0], yanlis[1][:40])
assert dogru[0] == 200 and yanlis[0] == 400 and "ait değil" in yanlis[1]
PY
) || { geri_al; systemctl restart "$SVC"; hata "PFX duman testi başarısız — geri alındı"; }
ok "PFX: doğru anahtar 200, yanlış anahtar 400"

printf '\n\033[0;32m✔ Dağıtım tamam.\033[0m\n'
printf '  Geri alma:\n'
printf '    cd %s && while read -r f; do grep -qxF "$f" onceden-vardi.txt || sudo rm -f %s/$f; done < dosyalar.txt\n' "$YEDEK" "$DST"
printf '    sudo tar xzf %s/backend.tgz -C %s\n' "$YEDEK" "$DST"
printf '    sudo cp -a %s/index.html %s/index.html\n' "$YEDEK" "$WEB"
printf '    sudo systemctl restart %s\n' "$SVC"
