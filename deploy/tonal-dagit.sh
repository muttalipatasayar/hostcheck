#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════════════
# HostCheck — HostCheck Tonal arayüzü: canlıya al (YALNIZCA frontend)
#
#   bash deploy/tonal-dagit.sh            (sudo gerekmez: web kökü www-data grubunda)
#
# Ne değişiyor:
#   - Yeni kabuk: NavRail (masaüstü/tablet), TopAppBar + BottomNav (mobil),
#     "Tüm araçlar" menüsü, SearchBar + SystemStatus + Yönetici Girişi.
#   - Genel Bakış: ResultSummary, "Önce buraya bak", CheckCard / CheckListItem,
#     Site hızı paneli (cihaz seçimi backend'e gider), araç chip'leri.
#   - Tüm araçlar Tonal token'larına taşındı (renk, yazı ölçeği, köşe).
#   - Roboto Flex kendi sunucumuzdan; Google Fonts isteği kalktı.
#
# Backend DEĞİŞMİYOR. Site Hızı'nın `stratejiler` alanı backend'de zaten var.
#
# Sıra: önce testler ve derleme (kapı), sonra web kökünün yedeği, sonra
# hash'li varlıklar, EN SON index.html (atomik mv). Böylece hiçbir ziyaretçi
# henüz kopyalanmamış bir JS/CSS dosyasını isteyen bir index.html görmez.
# Eski hash'li dosyalar silinmez: açık sekmeler yenilenene dek çalışır.
# ══════════════════════════════════════════════════════════════════════════════
set -euo pipefail

BETIK_DIZINI=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
YEREL="$BETIK_DIZINI/yerel.env"
[ -f "$YEREL" ] && . "$YEREL"
SRC_KOK=${SRC:-$(dirname "$BETIK_DIZINI")}
FE="$SRC_KOK/frontend"
DIST="$FE/dist"
WEB=${WEB_KOKU:?yerel.env içinde WEB_KOKU tanımlı değil}
PANEL=${PANEL_URL:?yerel.env içinde PANEL_URL tanımlı değil}
HOST=${PANEL#https://}; HOST=${HOST%%/*}
YEDEK="$HOME/hostcheck-yedek-tonal-$(date +%Y%m%d-%H%M%S)"

bilgi() { printf '\n\033[1;34m▸ %s\033[0m\n' "$*"; }
ok()    { printf '\033[0;32m  ✓ %s\033[0m\n' "$*"; }
hata()  { printf '\033[0;31m  ✗ %s\033[0m\n' "$*" >&2; exit 1; }

# ── 0. Ön koşullar ───────────────────────────────────────────────────────────
bilgi "Ön koşullar"
[ -d "$WEB" ] || hata "web kökü yok: $WEB"
[ -w "$WEB" ] && [ -w "$WEB/assets" ] || hata "web köküne yazılamıyor: $WEB (www-data grubunda mısınız?)"
command -v node >/dev/null || hata "node yok"
ok "web kökü yazılabilir: $WEB"

# ── 1. Kapı: birim testleri + derleme + içerik denetimi ─────────────────────
bilgi "Testler ve derleme"
KAYIT=$(mktemp)
trap 'rm -f "$KAYIT"' EXIT
( cd "$FE" && npm test --silent ) >"$KAYIT" 2>&1 || { cat "$KAYIT"; hata "birim testleri geçmedi — dağıtım durduruldu"; }
ok "birim testleri geçti ($(grep -c '^ok ' "$KAYIT") test)"
( cd "$FE" && npm run build --silent ) >"$KAYIT" 2>&1 || { cat "$KAYIT"; hata "derleme başarısız"; }
[ -f "$DIST/index.html" ] || hata "derleme çıktısı yok: $DIST"
grep -q "hc-shell" "$DIST"/assets/*.css || hata "derleme Tonal değil (hc-shell yok)"
ls "$DIST"/assets/roboto-flex-latin-*.woff2 >/dev/null 2>&1 || hata "yerel font derlemede yok"
if grep -qE "fonts\.(googleapis|gstatic)\.com" "$DIST"/index.html "$DIST"/assets/*; then
  hata "derleme hâlâ Google Fonts'a gidiyor"
fi
grep -q '<script>' "$DIST/index.html" && hata "index.html satır içi betik içeriyor (önerilen CSP'yi bozar)"
ok "derleme denetimi geçti"

# ── 2. Yedek ─────────────────────────────────────────────────────────────────
bilgi "Web kökü yedekleniyor → $YEDEK"
mkdir -p "$YEDEK"
tar czf "$YEDEK/web.tgz" -C "$WEB" .
ok "yedek: $YEDEK/web.tgz"

geri_al() {
  printf '\n\033[0;31m  ✗ doğrulama başarısız — index.html geri alınıyor\033[0m\n' >&2
  tar xzf "$YEDEK/web.tgz" -C "$WEB" ./index.html
  exit 1
}

# ── 3. Kopyala: varlıklar önce, index.html EN SON ────────────────────────────
bilgi "Dosyalar kopyalanıyor"
cp -r "$DIST"/assets/. "$WEB"/assets/
[ -f "$DIST/favicon.svg" ] && cp "$DIST/favicon.svg" "$WEB/favicon.svg"
cp "$DIST/index.html" "$WEB/.index.html.yeni"
mv -f "$WEB/.index.html.yeni" "$WEB/index.html"
ok "index.html değiştirildi"

# ── 4. Doğrula (nginx üzerinden, yerelden) ───────────────────────────────────
bilgi "Doğrulama"
al() { curl -sk --resolve "$HOST:443:127.0.0.1" -o /dev/null -w '%{http_code} %{content_type}' "https://$HOST$1"; }
JS=$(grep -o '/assets/index-[A-Za-z0-9_-]*\.js' "$DIST/index.html")
CSS=$(grep -o '/assets/index-[A-Za-z0-9_-]*\.css' "$DIST/index.html")
FONT=/assets/$(basename "$(ls "$DIST"/assets/roboto-flex-latin-opsz-normal-*.woff2)")
curl -sk --resolve "$HOST:443:127.0.0.1" "https://$HOST/" | grep -q "$JS" || geri_al
for yol in "$JS" "$CSS" "$FONT"; do
  sonuc=$(al "$yol")
  case "$sonuc" in 200\ *) ok "$yol → $sonuc" ;; *) echo "  $yol → $sonuc"; geri_al ;; esac
done
al "$FONT" | grep -q "font/woff2" || { echo "  font MIME tipi font/woff2 değil"; geri_al; }
sonuc=$(al /api/health); case "$sonuc" in 200\ *) ok "/api/health → 200" ;; *) hata "/api/health → $sonuc (backend?)" ;; esac

printf '\n\033[1;32mHostCheck Tonal canlıda.\033[0m Tarayıcıda Ctrl+F5 ile yenileyin.\n'
printf '\nGeri almak için:\n    tar xzf %s/web.tgz -C %s ./index.html\n' "$YEDEK" "$WEB"
