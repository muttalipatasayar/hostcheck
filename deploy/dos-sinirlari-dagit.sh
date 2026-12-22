#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════════════
# HostCheck — DoS sınırları — canlıya al
#
#   sudo bash deploy/dos-sinirlari-dagit.sh
#
# 22 Ara 2026 incelemesinin 4. maddesi: tek auth'suz istekle paneli düşüren
# ya da bir aracı herkes için kilitleyen yollar. (Tek worker, tek event loop:
# bu sınıf burada tüm paneli — SSH/RDP/FTP oturumları dahil — etkiler.)
#
#   - Hızlı Kontrol erişim satırı gövdeyi hiç okumaz (gzip bombası → OOM),
#     toplam 25 sn sınırı (başlık damlatma), doğrulanmış IP'ye bağlanır
#     (DNS rebinding — aynı yeniden yazımda kapandı).
#   - Site Hızı: donan sayfada (for(;;){}) Chromium süreç grubu öldürülür —
#     tek worker'lı havuz kalıcı kilitleniyordu; strateji tekrarı (×1000)
#     reddedilir; işin toplam ömrü 7 dk; süpürücü çalışan işi silmez;
#     bağlantı ölçümünde çalıştırma başına 30 sn.
#   - systemd: OOMPolicy=continue — şişen renderer ölür, panel yaşar
#     (varsayılan "stop" bütün birimi yeniden başlatıyordu). V8 yığını 512 MB.
#   - /api/ssl/check: STARTTLS portları açık mesajla reddedilir, ayrılmış
#     havuz + 25 sn (varsayılan havuzu doldurup tüm araçları düşürüyordu).
#   - Genel Bakış Hızlı Kontrol'ün eşzamanlılık kelepçesini alır.
#   - DKIM keşif kuyruğu en fazla 3 (yanıtsız nameserver'la kilitleniyordu).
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
DST=/opt/hostcheck/backend
UNIT_SRC="$SRC_KOK/deploy/hostcheck-backend.service"
UNIT_DST=/etc/systemd/system/hostcheck-backend.service
SVC=hostcheck-backend
YEDEK=/opt/hostcheck/dos-yedek-$(date +%Y%m%d-%H%M%S)

DOSYALAR=(
  egress_proxy.py
  routers/quick_check.py
  routers/genel_bakis.py
  routers/ssl_tools.py
  routers/dns_toolbox.py
  routers/mail_health.py
  routers/screenshot.py
  routers/site_speed/__init__.py
  routers/site_speed/engine.py
  routers/site_speed/timing.py
  tests/test_dos_sinirlari.py
)

# 22 Ara 2026, 537d501 dağıtımından sonra /opt'ta ölçülen hâl
declare -A BEKLENEN=(
  [egress_proxy.py]=f474d2a126cfb8de8623d1d3af0b5a6f50b14326268362dfae71c9ccac112426
  [routers/quick_check.py]=9424ca7d647f5acdad958c77c169e6af6b404daf5fc9003b844b675e1b34ccd6
  [routers/genel_bakis.py]=b52d2e0c5cf734fdb1acb4d40f576c9f8694f2d3ee92de9453dbccd6e3245c84
  [routers/ssl_tools.py]=55ed5f8a4262226ab1da812ab064a774f81e42965b0ee8e1df53f24c775624fb
  [routers/dns_toolbox.py]=a003aa3568c6d81c4f86992b7a1aa227f335f492809d0a28d87ab6f974ec653a
  [routers/mail_health.py]=94bd497d274774ec6764ea747ac5762ff898a7ffae4b122d339a7c37935af823
  [routers/screenshot.py]=1d01453a7355d369287349ce62ead88fbd19e563fae266d1525bec7161f029d6
  [routers/site_speed/__init__.py]=a03ce9a9e4b84ebce11eb85e4555ddea5ad292acc06d1440efe9172f6661b1cb
  [routers/site_speed/engine.py]=d3bb52b3e5432b52932a30ff88d7fa96e5b72a0f078b05d766fba6fee14a4668
  [routers/site_speed/timing.py]=33977b3d2a16979bc81ec1b6231b9a338174365290cae6c7860d584748003bab
)
UNIT_BEKLENEN=b05afd4b1ce192afdf0d7c0243c5955f6548d5776d8fe1ac746b2e3eb4921ede

bilgi() { printf '\n\033[1;34m▸ %s\033[0m\n' "$*"; }
ok()    { printf '\033[0;32m  ✓ %s\033[0m\n' "$*"; }
hata()  { printf '\033[0;31m  ✗ %s\033[0m\n' "$*" >&2; exit 1; }

# ── 0. Ön koşullar ───────────────────────────────────────────────────────────
bilgi "Ön koşullar"
[ "$(id -u)" -eq 0 ] || hata "sudo ile çalıştırın"
[ -d "$SRC" ] || hata "kaynak yok: $SRC"
grep -q "def tarayiciyi_oldur" "$SRC/egress_proxy.py"            || hata "kaynak eski: tarayıcı öldürme yok"
grep -q "class _Yanit" "$SRC/routers/quick_check.py"              || hata "kaynak eski: gövdesiz _safe_get yok"
grep -q "_IS_AZAMI_SURE" "$SRC/routers/site_speed/__init__.py"    || hata "kaynak eski: iş ömrü sınırı yok"
grep -q "class KesifMesgul" "$SRC/routers/dns_toolbox.py"         || hata "kaynak eski: keşif kuyruk tavanı yok"
grep -q "^OOMPolicy=continue" "$UNIT_SRC"                         || hata "kaynaktaki unit OOMPolicy=continue içermiyor"
grep -q "^RestrictAddressFamilies=" "$UNIT_SRC"                   || hata "kaynaktaki unit sertleştirmeyi içermiyor — yanlış ağaç"
for f in "${DOSYALAR[@]}"; do [ -f "$SRC/$f" ] || hata "kaynakta yok: $f"; done
ok "kaynak yeni sürüm"

for f in "${!BEKLENEN[@]}"; do
  hedef="$DST/$f"
  [ -e "$hedef" ] || hata "hedef dosya yok: $hedef"
  if [ "$(sha256sum "$hedef" | cut -d' ' -f1)" != "${BEKLENEN[$f]}" ]; then
    cmp -s "$SRC/$f" "$hedef" && continue
    hata "$hedef betik yazıldıktan sonra DEĞİŞMİŞ. Kör kopyalama bu değişikliği
     geri alır. Önce karşılaştırın:  diff $hedef $SRC/$f"
  fi
done
if [ "$(sha256sum "$UNIT_DST" | cut -d' ' -f1)" != "$UNIT_BEKLENEN" ] && ! cmp -s "$UNIT_SRC" "$UNIT_DST"; then
  hata "$UNIT_DST betik yazıldıktan sonra değişmiş. Karşılaştırın: diff $UNIT_DST $UNIT_SRC"
fi
ok "/opt ve /etc hedefleri beklenen hâlde"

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
cp -a "$UNIT_DST" "$YEDEK/hostcheck-backend.service"
ok "${#mevcutlar[@]} dosya ve systemd unit yedeklendi"

geri_al() {
  bilgi "GERİ ALINIYOR"
  while read -r f; do
    grep -qxF "$f" "$YEDEK/onceden-vardi.txt" || rm -f "$DST/$f"
  done < "$YEDEK/dosyalar.txt"
  tar xzf "$YEDEK/backend.tgz" -C "$DST"
  cp -a "$YEDEK/hostcheck-backend.service" "$UNIT_DST"
  systemctl daemon-reload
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
import main, egress_proxy
from routers.site_speed import engine
assert hasattr(engine, '_sinirli_olc') and hasattr(egress_proxy, 'tarayiciyi_oldur')
" ) || { geri_al; hata "import başarısız — geri alındı"; }
ok "import temiz"

bilgi "systemd unit kuruluyor"
install -o root -g root -m 644 "$UNIT_SRC" "$UNIT_DST"
systemctl daemon-reload
ok "unit kuruldu"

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

# ── 5. Duman testi (dış ağa çıkmaz) ──────────────────────────────────────────
bilgi "Duman testi"
[ "$(systemctl show "$SVC" -p OOMPolicy --value)" = "continue" ] || hata "OOMPolicy canlıda continue değil"
ok "OOMPolicy=continue etkin"
[ "$(systemctl show "$SVC" -p RestrictAddressFamilies --value)" != "" ] || hata "sertleştirme kaybolmuş"
ok "sertleştirme yerinde"

kod=$(curl -s -o /dev/null -w '%{http_code}' -m 10 -X POST http://127.0.0.1:8000/api/site-speed/run \
        -H 'Content-Type: application/json' \
        -d '{"domain":"example.com","stratejiler":["mobile","mobile","mobile"]}')
[ "$kod" = "422" ] || hata "strateji tekrarı reddedilmedi ($kod) — geri al: $YEDEK"
ok "strateji listesi sınırlı (422)"

kod=$(curl -s -o /dev/null -w '%{http_code}' -m 10 \
        "http://127.0.0.1:8000/api/ssl/check?domain=hostcheck-duman.invalid&port=587")
[ "$kod" = "400" ] || hata "STARTTLS portu reddedilmedi ($kod) — geri al: $YEDEK"
ok "STARTTLS portu açık mesajla reddediliyor (400)"

printf '\n\033[0;32m✔ Dağıtım tamam.\033[0m\n'
printf '  Geri alma:\n'
printf '    cd %s && while read -r f; do grep -qxF "$f" onceden-vardi.txt || sudo rm -f %s/$f; done < dosyalar.txt\n' "$YEDEK" "$DST"
printf '    sudo tar xzf %s/backend.tgz -C %s\n' "$YEDEK" "$DST"
printf '    sudo cp -a %s/hostcheck-backend.service %s && sudo systemctl daemon-reload\n' "$YEDEK" "$UNIT_DST"
printf '    sudo systemctl restart %s\n' "$SVC"
