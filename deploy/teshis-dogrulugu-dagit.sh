#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════════════
# HostCheck — teşhis doğruluğu düzeltmeleri — canlıya al
#
#   sudo bash deploy/teshis-dogrulugu-dagit.sh
#
# 22 Ara 2026 incelemesinin 3. maddesi: panelin teknisyene ve müşteriye
# SESSİZCE yanlış cevap verdiği yerler.
#
# Backend:
#   - Genel Bakış Blacklist kartı var olmayan `listed` alanını okuyordu →
#     listeli IP de yanıtsız bölge de "Temiz". Artık blacklist aracıyla aynı
#     sözleşme (listeli=error, doğrulanamadı=warning/info).
#   - Hızlı Kontrol: WHOIS/NS/MX apex'e sorulur (www.X "Kayıtlı değil"
#     çıkmaz); sertifika hatası "ulaşılamıyor" değil "sertifika hatalı";
#     çözülemeyen alan adında 400 yerine WHOIS/NS gösterilir (özel adres
#     hâlâ 400). Aynısı Genel Bakış'ta.
#   - WHOIS "kontrol edilemedi" vakaları info; kartlarda `neden` kodu.
#   - kayit_alan_adi: iki seviyeli uzantı yalnızca ülke kodlu TLD'de.
#   - Site Hızı: FCP yoksa skor yok (boş sayfa 100 alıyordu); bağlantı
#     ölçümü yönlendirmeleri doğrulayarak izler (301'i değil asıl sayfayı
#     ölçer); eksik ara sertifikalı site de ölçülür.
# Frontend:
#   - Hızlı Kontrol hata yolu (eksik import → sessiz boş ekran)
#   - FTP 422 → beyaz ekran + SSH/RDP kopması; araç başına hata sınırı
#   - Müşteri Raporu nedene göre çeviri; doğrulanamayan başlıklar listelenir
#
# SIRA: backend dosyaları → import kontrolü → frontend → restart (son).
# Yeni frontend `neden` alanı yoksa duruma göre çevirir; eski/yeni karışık
# kalan birkaç saniye zararsızdır.
#
# Hedef dosyalar betik yazılırken ölçülen hâlleriyle SHA-256 ile doğrulanır;
# farklıysa KOPYALANMAZ. Betik idempotenttir. Geri alma yolu sonda yazdırılır.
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
YEDEK=/opt/hostcheck/teshis-yedek-$(date +%Y%m%d-%H%M%S)

DOSYALAR=(
  dns_core.py
  net_validation.py
  routers/quick_check.py
  routers/genel_bakis.py
  routers/site_speed/scoring.py
  routers/site_speed/__init__.py
  routers/site_speed/timing.py
  tests/test_teshis_dogrulugu.py
  tests/test_site_hizi_dogruluk.py
)

# 22 Ara 2026, c03a927 dağıtımından sonra /opt'ta ölçülen hâl
declare -A BEKLENEN=(
  [dns_core.py]=0c6f66bda78ffcf3e2810a9de7a71302ff45d7ec23fbbd2e67e45c2d598f67d3
  [net_validation.py]=80e23c9eb44bddfb7f0b96730e7d5599add631f8ecf87bd4a7313e78a25bccca
  [routers/quick_check.py]=cb80bbff1cb64a76c79b16f77b7f55bad3e2672289230d1dc0b012817ad1db64
  [routers/genel_bakis.py]=60c07e6b4512f8abb93f7967300717eee63dafb6f5a955d43f2c5380d6361dc7
  [routers/site_speed/scoring.py]=ad91f51199e52698b7532d69668ec991ec2cc5f242f756ec1b1c8ae833e9d1ab
  [routers/site_speed/__init__.py]=4f74df37b5e6c8a240f80529351bace58f91347ee7d09b6df136747b9229d4db
  [routers/site_speed/timing.py]=d1aabd73aa805e573f9e9e59a7772625eb707d9b596d6deab25295398f959957
)

bilgi() { printf '\n\033[1;34m▸ %s\033[0m\n' "$*"; }
ok()    { printf '\033[0;32m  ✓ %s\033[0m\n' "$*"; }
hata()  { printf '\033[0;31m  ✗ %s\033[0m\n' "$*" >&2; exit 1; }

# ── 0. Ön koşullar ───────────────────────────────────────────────────────────
bilgi "Ön koşullar"
[ "$(id -u)" -eq 0 ] || hata "sudo ile çalıştırın"
[ -d "$SRC" ] || hata "kaynak yok: $SRC"
[ -d "$WEB" ] || hata "web kökü yok: $WEB"

grep -q "class CozumlenemediHatasi" "$SRC/net_validation.py"      || hata "kaynak eski: CozumlenemediHatasi yok"
grep -q 's.status == "error"' "$SRC/routers/genel_bakis.py"         || hata "kaynak eski: Blacklist kartı düzeltmesi yok"
grep -q "_zinciri_izle" "$SRC/routers/site_speed/timing.py"         || hata "kaynak eski: yönlendirme izleme yok"
grep -q "tarayici_vekili" "$SRC/routers/screenshot.py"              || hata "kaynak tarayıcı kapısından ESKİ — yanlış ağaç"
for f in "${DOSYALAR[@]}"; do [ -f "$SRC/$f" ] || hata "kaynakta yok: $f"; done
[ -f "$DIST/index.html" ] || hata "frontend derlemesi yok: $DIST (cd frontend && npm run build)"
grep -q "Aracı yeniden başlat" "$DIST"/assets/*.js || hata "frontend derlemesi ESKİ (hata sınırı yok) — npm run build"
grep -q "bir sayı olmalı" "$DIST"/assets/*.js && grep -q "Kontrol edebildiğimiz başlıklarda" "$DIST"/assets/*.js \
  || hata "frontend derlemesi ESKİ (müşteri raporu) — npm run build"
ok "kaynak ve derleme yeni sürüm"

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
from net_validation import CozumlenemediHatasi
from routers.site_speed import timing
assert hasattr(timing, '_zinciri_izle')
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

# ── 5. Duman testi (genel DNS sunucularına ve IANA WHOIS'e sorgu gider) ─────
bilgi "Duman testi"
kod() { curl -s -o /dev/null -w '%{http_code}' -m 20 -X POST "http://127.0.0.1:8000/api/$1/" \
          -H 'Content-Type: application/json' -d "$2"; }
[ "$(kod quick-check '{"domain":"127.0.0.1.nip.io"}')" = "400" ] \
  || hata "özel adrese çözülen hedef 400 almadı — geri al: $YEDEK"
ok "özel adres hâlâ 400"
# .invalid RFC 2606 gereği HİÇBİR ZAMAN çözülmez: eskiden 400, şimdi 200 + teşhis
[ "$(kod quick-check '{"domain":"hostcheck-duman.invalid"}')" = "200" ] \
  || hata "çözülemeyen alan adı 200 dönmedi — geri al: $YEDEK"
ok "çözülemeyen alan adı teşhis döndürüyor (200)"

printf '\n\033[0;32m✔ Dağıtım tamam.\033[0m\n'
printf '  Geri alma:\n'
printf '    cd %s && while read -r f; do grep -qxF "$f" onceden-vardi.txt || sudo rm -f %s/$f; done < dosyalar.txt\n' "$YEDEK" "$DST"
printf '    sudo tar xzf %s/backend.tgz -C %s\n' "$YEDEK" "$DST"
printf '    sudo cp -a %s/index.html %s/index.html\n' "$YEDEK" "$WEB"
printf '    sudo systemctl restart %s\n' "$SVC"
