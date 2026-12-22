#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════════════
# HostCheck — yanlış teşhisler, 2. tur (3b) — canlıya al
#
#   sudo bash deploy/teshis-3b-dagit.sh
#
# 22 Ara 2026 incelemesinin 3b maddesi. Panelin SESSİZCE yanlış cevap verdiği
# yerler:
#
# Backend:
#   - DNS Yayılma: referans artık alan adının YETKİLİ ad sunucusu (çoğunluk,
#     kayıt yeni değişince sonucu tersine çeviriyordu); ulaşılamayan resolver
#     yüzdeye girmiyor (Superonline yüzünden hiçbir alan adı "tamamlandı"
#     olamıyordu); her yerde "kayıt yok" artık hata değil; CDN/coğrafi DNS
#     ve dönüşümlü yanıt "yayılma sürüyor" sayılmıyor; SERVFAIL ayrı.
#   - DNSSEC: zincir doğrulanıyor (DS↔DNSKEY eşleşmesi, imza süresi,
#     doğrulayan resolver). Kırık zincir artık "etkin" değil, "KIRIK".
#   - Mail Sağlığı: DNS zaman aşımı "MX/SPF/DMARC yok" sayılmıyor; Null MX;
#     SPF redirect= izleniyor; çoklu DMARC; Ed25519 / gerçek RSA boyutu.
#   - TXT parçaları boşluksuz birleştiriliyor (RFC 7208/6376).
#   - Hata analizi platforma göre (nginx'teki 403'e IIS adımları verilmiyor).
# Frontend:
#   - Geç gelen eski yanıt yenisinin üstüne yazılmıyor (10 araç).
#   - DNS Yayılma ekranı yeni yanıta uyarlandı.
#
# SIRA: backend → import kontrolü → frontend → CLAUDE.md → restart (son).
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
YEDEK=/opt/hostcheck/teshis3b-yedek-$(date +%Y%m%d-%H%M%S)

DOSYALAR=(
  dns_core.py
  error_analysis.py
  mail_analysis.py
  routers/dns_propagation.py
  routers/dns_toolbox.py
  routers/mail_health.py
  routers/quick_check.py
  tests/test_tarayici_vekili.py
  tests/test_teshis_3b.py
)

# 22 Ara 2026, 367a2d4 dağıtımından sonra /opt'ta ölçülen hâl
# (error_analysis.py canlıda CRLF satır sonlu — içerik depoyla aynı)
declare -A BEKLENEN=(
  [dns_core.py]=2a82d203dc35b380030b7fefc0cb763d68e916796d34926ec4780817e6be0033
  [error_analysis.py]=86b48e78e5ce89bb137a7212c45e3cfa24132945177871cd3f9a2e2bf0a755df
  [mail_analysis.py]=ce2922e208e2a82d26d14c2e78f85263132416cefbc2aa83fd28981d52127e62
  [routers/dns_propagation.py]=d05e29394b852e1431da87e8f8bfa8ce75987d6dfc89a49969e0a00a3708a419
  [routers/dns_toolbox.py]=d516281d1070e744c416c39a75121230e3e93ac83e468cb67a562c3c5b2d837a
  [routers/mail_health.py]=497ad7ab717050b7c291b345bd6ac8422bac7a8445df1eeed1db74730ef96c36
  [routers/quick_check.py]=7c604beef2f5a4487334a0783c3c7527b6feb8f02b9f544df4c38a0c9d626305
  [tests/test_tarayici_vekili.py]=ceb7fb7488a0f249291cc870ee09df11d478b0b28c67b8162996b3a58e374790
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

grep -q "^async def _yetkili_yanit" "$SRC/routers/dns_propagation.py" || hata "kaynak eski: yetkili referans yok"
grep -q "^def dnssec_analizi" "$SRC/routers/dns_toolbox.py"           || hata "kaynak eski: DNSSEC zincir analizi yok"
grep -q "_DNSSEC_KELEPCE.release()" "$SRC/routers/dns_toolbox.py"     || hata "kaynak eski: DNSSEC kelepçesi yok"
grep -q "^def txt_birlestir" "$SRC/dns_core.py"                        || hata "kaynak eski: TXT birleştirme düzeltmesi yok"
grep -q "^async def _spf_yonlendirme" "$SRC/routers/mail_health.py"   || hata "kaynak eski: SPF redirect izleme yok"
grep -q "^def sunucu_platformu" "$SRC/error_analysis.py"              || hata "kaynak eski: platform tespiti yok"
grep -q "baglanti_sahibi" "$SRC/egress_proxy.py"                        || hata "kaynak 6. maddeden ESKİ — yanlış ağaç"
for f in "${DOSYALAR[@]}"; do [ -f "$SRC/$f" ] || hata "kaynakta yok: $f"; done
[ -f "$DIST/index.html" ] || hata "frontend derlemesi yok: $DIST (cd frontend && npm run build)"
grep -q "Ad sunucusunun yanıtı" "$DIST"/assets/*.js || hata "frontend derlemesi ESKİ — npm run build"
grep -q "Aracı yeniden başlat" "$DIST"/assets/*.js  || hata "frontend derlemesi 3. maddeden ESKİ — npm run build"
ok "kaynak ve derleme yeni sürüm"

"$DST/venv/bin/python" -c "import cryptography, dns.dnssec, dns.asyncquery" \
  || hata "canlı venv'de cryptography / dnspython DNSSEC modülleri yok"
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
from routers.dns_propagation import degerlendir, PropagationResponse
from routers.dns_toolbox import dnssec_analizi
from error_analysis import sunucu_platformu
assert 'referans' in PropagationResponse.model_fields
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

# ── 5. Duman testi ───────────────────────────────────────────────────────────
# Araçların işi dışarı DNS sorgusu atmaktır; bu testler genel resolver'lara
# birkaç sorgu gönderir. Ağ sorunu olabileceğinden sonuç UYARIDIR, geri
# almaz — beklenmeyen bir sonuçta aşağıdaki komutlarla geri alın.
bilgi "Duman testi (genel DNS'e birkaç sorgu)"
post() { curl -s -m 40 -X POST "http://127.0.0.1:8000$1" -H 'Content-Type: application/json' -d "$2" || true; }
alan() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)" 2>/dev/null || echo "?"; }

d=$(post /api/dns-toolbox/query '{"domain":"dnssec-failed.org","record_type":"DNSSEC"}' | alan "d['status'], d['message'][:40]")
case "$d" in *KIRIK*) ok "DNSSEC: bilerek kırık alan adı KIRIK görünüyor" ;;
             *) uyari "DNSSEC: dnssec-failed.org → $d (beklenen KIRIK)" ;; esac

d=$(post /api/dns-propagation/check '{"domain":"example.com","record_type":"A"}' | alan "d['referans'], d['overall'], d['propagated_pct']")
case "$d" in "yetkili healthy 100"|yetkili\ warning*) ok "DNS Yayılma: referans yetkili sunucu ($d)" ;;
             *) uyari "DNS Yayılma: example.com A → $d" ;; esac

d=$(post /api/mail-health/check '{"domain":"example.com"}' | alan "d['summary'][:45]")
case "$d" in *"Null MX"*) ok "Mail Sağlığı: example.com Null MX tanınıyor" ;;
             *) uyari "Mail Sağlığı: example.com → $d" ;; esac

printf '\n\033[0;32m✔ Dağıtım tamam.\033[0m\n'
printf '  Geri alma:\n'
printf '    cd %s && while read -r f; do grep -qxF "$f" onceden-vardi.txt || sudo rm -f %s/$f; done < dosyalar.txt\n' "$YEDEK" "$DST"
printf '    sudo tar xzf %s/backend.tgz -C %s\n' "$YEDEK" "$DST"
printf '    sudo cp -a %s/index.html %s/index.html\n' "$YEDEK" "$WEB"
printf '    sudo systemctl restart %s\n' "$SVC"
