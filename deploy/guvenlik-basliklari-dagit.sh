#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════════════
# HostCheck — statik sayfaya güvenlik başlıkları (CSP, X-Frame-Options, …)
#
#   sudo bash deploy/guvenlik-basliklari-dagit.sh
#   KURU=1 bash deploy/guvenlik-basliklari-dagit.sh   # sudo'suz önizleme: vhost'un
#                                                    # kopyasında farkı gösterir
#   SADECE_DOGRULA=1 bash deploy/guvenlik-basliklari-dagit.sh  # başlıklar yerinde mi?
#
# Sorun: canlı HTML belgesi hiçbir güvenlik başlığı taşımıyordu; başlıklar
# yalnızca /api yanıtlarındaydı. Panel başka bir sitenin çerçevesine
# gömülebiliyordu (clickjacking).
#
# Ne yapar:
#   1. nginx-guvenlik-basliklari.conf şablonunu /etc/nginx/snippets/ altına yazar
#   2. vhost'taki ÜÇ statik location'a include ekler (/assets/, = /index.html, /)
#      — satırlar BİREBİR beklenen hâlde değilse hiçbir şeye dokunmadan durur
#   3. nginx -t; geçmezse yedeği geri yükler. Geçerse reload.
#   4. Başlıkları gerçekten nginx üzerinden doğrular; eksikse geri alır.
#
# /api location'larına dokunmaz (başlıklarını backend koyar). İdempotent.
# ══════════════════════════════════════════════════════════════════════════════
set -euo pipefail

BETIK_DIZINI=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
YEREL="$BETIK_DIZINI/yerel.env"
[ -f "$YEREL" ] && . "$YEREL"
SITE_LINK=${NGINX_SITE:?yerel.env içinde NGINX_SITE tanımlı değil}
PANEL=${PANEL_URL:?yerel.env içinde PANEL_URL tanımlı değil}
HOST=${PANEL#https://}; HOST=${HOST%%/*}
SABLON="$BETIK_DIZINI/nginx-guvenlik-basliklari.conf"
SNIPPET_AD=hostcheck-statik-basliklar.conf
SNIPPET=/etc/nginx/snippets/$SNIPPET_AD
INC="include snippets/$SNIPPET_AD;"
YEDEK=/var/backups/hostcheck-nginx-$(date +%Y%m%d-%H%M%S)
KURU=${KURU:-0}

bilgi() { printf '\n\033[1;34m▸ %s\033[0m\n' "$*"; }
ok()    { printf '\033[0;32m  ✓ %s\033[0m\n' "$*"; }
hata()  { printf '\033[0;31m  ✗ %s\033[0m\n' "$*" >&2; exit 1; }

# Başlıkları nginx ÜZERİNDEN ölçer. GET kullanır: backend HEAD'e 405 verir.
# $1: başarısızlıkta çağrılacak işlev (gerçek çalıştırmada geri_al).
dogrula() {
  local basarisiz=$1 port=${PORT:-443}
  bilgi "Başlıklar nginx üzerinden doğrulanıyor"
  basliklar() { curl -sk --resolve "$HOST:$port:127.0.0.1" -D - -o /dev/null "https://$HOST:$port$1" | tr -d '\r'; }
  local js b
  js=$(curl -sk --resolve "$HOST:$port:127.0.0.1" "https://$HOST:$port/" | grep -o '/assets/index-[A-Za-z0-9_-]*\.js' | head -1)
  [ -n "$js" ] || $basarisiz "index.html'den JS yolu okunamadı"
  for yol in / /index.html /bir/spa/yolu "$js"; do
    b=$(basliklar "$yol")
    echo "$b" | head -1 | grep -q ' 200' || $basarisiz "$yol: 200 değil"
    echo "$b" | grep -qi "^content-security-policy: .*frame-ancestors 'none'" || $basarisiz "$yol: CSP yok"
    [ "$(echo "$b" | grep -ci '^content-security-policy:')" -eq 1 ] || $basarisiz "$yol: CSP birden fazla"
    echo "$b" | grep -qi '^x-frame-options: DENY$' || $basarisiz "$yol: X-Frame-Options yok"
    [ "$(echo "$b" | grep -ci '^x-frame-options:')" -eq 1 ] || $basarisiz "$yol: X-Frame-Options çiftlendi"
    ok "$yol"
  done
  basliklar /index.html | grep -qi '^cache-control: no-cache' || $basarisiz "index.html Cache-Control kayboldu"
  ok "index.html Cache-Control korunuyor"
  b=$(basliklar /api/health)
  echo "$b" | head -1 | grep -q ' 200' || $basarisiz "/api/health 200 değil"
  [ "$(echo "$b" | grep -ci '^x-frame-options:')" -le 1 ] || $basarisiz "/api'de X-Frame-Options çiftlendi"
  ok "/api/health 200, başlıklar tekil (backend'inki)"
}

if [ "${SADECE_DOGRULA:-0}" = 1 ]; then
  dogrula hata
  printf '\n\033[1;32mBaşlıklar yerinde.\033[0m\n'
  exit 0
fi

# ── 0. Ön koşullar ───────────────────────────────────────────────────────────
bilgi "Ön koşullar"
[ "$KURU" = 1 ] || [ "$(id -u)" -eq 0 ] || hata "sudo ile çalıştırın (önizleme için: KURU=1)"
[[ "$HOST" =~ ^[a-z0-9.-]+$ ]] || hata "PANEL_URL'den geçersiz alan adı: $HOST"
SITE=$(readlink -f "$SITE_LINK")
[ -f "$SITE" ] || hata "vhost yok: $SITE_LINK"
[ -f "$SABLON" ] || hata "şablon yok: $SABLON"
command -v nginx >/dev/null || hata "nginx yok"
[ "$KURU" = 1 ] || nginx -t >/dev/null 2>&1 || hata "nginx -t ŞU AN zaten hatalı — önce onu düzeltin, bu betik dokunmadı"
ok "vhost: $SITE  ·  alan adı: $HOST"

# Beklenen satırlar (6 Ara 2026'da ölçüldü). Biri farklıysa elle düzenlenmiş
# demektir: kör ekleme yapmak yerine dur.
ESKILER=(
  '    location ^~ /assets/ { expires 1y; add_header Cache-Control "public, immutable"; access_log off; }'
  '    location = /index.html { add_header Cache-Control "no-cache, must-revalidate" always; }'
  '    location / { try_files $uri $uri/ /index.html; }'
)
YENILER=()
for e in "${ESKILER[@]}"; do YENILER+=("${e% \}} $INC }"); done

if grep -qF "$INC" "$SITE"; then
  ok "vhost zaten include ediyor — yalnızca snippet güncellenecek"
  VHOST_DEGISECEK=0
else
  for satir in "${ESKILER[@]}"; do
    [ "$(grep -cxF "$satir" "$SITE")" -eq 1 ] || hata "beklenen satır bulunamadı (ya da birden fazla): $satir"
  done
  VHOST_DEGISECEK=1
  ok "üç statik location beklenen hâlde"
fi

if [ "$KURU" = 1 ]; then
  bilgi "KURU ÇALIŞTIRMA — sisteme dokunulmuyor"
  KOPYA=$(mktemp)
  cp "$SITE" "$KOPYA"
  if [ "$VHOST_DEGISECEK" -eq 1 ]; then
    for i in "${!ESKILER[@]}"; do
      ESKI="${ESKILER[$i]}" YENI_SATIR="${YENILER[$i]}" python3 -I -c '
import os, sys
p = sys.argv[1]; s = open(p, encoding="utf-8").read().split("\n")
s[s.index(os.environ["ESKI"])] = os.environ["YENI_SATIR"]
open(p, "w", encoding="utf-8").write("\n".join(s))' "$KOPYA"
    done
  fi
  echo "  vhost farkı:"; diff -u "$SITE" "$KOPYA" | sed 's/^/    /' || true
  echo "  $SNIPPET içeriği (başlıklar):"
  sed "s/__PANEL_HOST__/$HOST/g" "$SABLON" | grep '^add_header' | sed 's/^/    /'
  rm -f "$KOPYA"
  exit 0
fi

# ── 1. Yedek ─────────────────────────────────────────────────────────────────
bilgi "Yedek → $YEDEK"
mkdir -p "$YEDEK"
cp -a "$SITE" "$YEDEK/"
[ -f "$SNIPPET" ] && cp -a "$SNIPPET" "$YEDEK/"
ok "yedeklendi"

geri_al() {
  printf '\033[0;31m  ✗ %s — geri alınıyor\033[0m\n' "$1" >&2
  cp -a "$YEDEK/$(basename "$SITE")" "$SITE"
  if [ -f "$YEDEK/$SNIPPET_AD" ]; then cp -a "$YEDEK/$SNIPPET_AD" "$SNIPPET"; else rm -f "$SNIPPET"; fi
  nginx -t >/dev/null 2>&1 && systemctl reload nginx
  exit 1
}

# ── 2. Snippet + vhost ───────────────────────────────────────────────────────
bilgi "Başlıklar yazılıyor"
sed "s/__PANEL_HOST__/$HOST/g" "$SABLON" > "$SNIPPET.yeni"
grep -q "__PANEL_HOST__" "$SNIPPET.yeni" && { rm -f "$SNIPPET.yeni"; hata "yer tutucu kaldı"; }
mv -f "$SNIPPET.yeni" "$SNIPPET"
chmod 644 "$SNIPPET"
ok "$SNIPPET"

if [ "$VHOST_DEGISECEK" -eq 1 ]; then
  GECICI=$(mktemp)
  cp -a "$SITE" "$GECICI"
  for i in "${!ESKILER[@]}"; do
    ESKI="${ESKILER[$i]}" YENI_SATIR="${YENILER[$i]}" python3 -I -c '
import os, sys
p = sys.argv[1]; s = open(p, encoding="utf-8").read()
e, y = os.environ["ESKI"], os.environ["YENI_SATIR"]
satirlar = s.split("\n")
assert satirlar.count(e) == 1, "satır tekil değil"
satirlar[satirlar.index(e)] = y
open(p, "w", encoding="utf-8").write("\n".join(satirlar))
' "$GECICI" || { rm -f "$GECICI"; geri_al "vhost düzenlenemedi"; }
  done
  cat "$GECICI" > "$SITE"; rm -f "$GECICI"
  ok "vhost: 3 location include ediyor"
fi

# ── 3. Doğrula ve yükle ──────────────────────────────────────────────────────
bilgi "nginx -t"
nginx -t 2>&1 | sed 's/^/    /' || true
nginx -t >/dev/null 2>&1 || geri_al "nginx -t başarısız"
systemctl reload nginx
sleep 1
ok "nginx yeniden yüklendi"

dogrula "geri_al"
printf '\n\033[1;32mGüvenlik başlıkları canlıda.\033[0m\n'
printf '\nGeri almak için:\n    sudo cp -a %s/%s %s && sudo rm -f %s && sudo nginx -t && sudo systemctl reload nginx\n' \
  "$YEDEK" "$(basename "$SITE")" "$SITE" "$SNIPPET"
