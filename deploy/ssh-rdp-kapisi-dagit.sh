#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════════════
# HostCheck — SSH/RDP hedef kapısı ve SSH düzeltmeleri — canlıya al
#
#   sudo bash deploy/ssh-rdp-kapisi-dagit.sh
#
# 22 Ara 2026 incelemesinin 5. maddesi.
#
# Backend:
#   - SSH ve RDP panelin KENDİSİNE bağlanabiliyordu (loopback, kendi genel IP,
#     konteyner köprüleri, metadata). Bu makinede sshd root parolasını kabul
#     ediyor, fail2ban 127.0.0.1'i muaf tutuyor: /api/ssh/ws sınırsız bir
#     root kaba kuvvet aracıydı. FTP'nin kapısı net_validation'a taşındı ve
#     üçü ortak kullanıyor; bağlantı doğrulanan IP'ye (RDP: guacd'ye IP).
#   - SSH: büyük yapıştırma kesiliyordu (Channel.send kısmi); ilk mesaj
#     Pydantic ile doğrulanıyor; parola bağlantıdan sonra siliniyor; çıktı
#     okuma hızı sınırı kalktı; uzak kabuk bitince WS kapanıyor.
#   - RDP: parola guacd el sıkışmasından sonra siliniyor; hata mesajındaki
#     docker komutu guacd'yi 0.0.0.0'a açıyordu → 127.0.0.1:4822.
#   - Genel araç kapısı: is_global (CGNAT 100.64/10 dışarıda), Azure
#     WireServer, sunucunun KENDİ genel IP'sine yalnızca standart portlar —
#     tarayıcı vekilinin sabitlenmiş ana hostu dahil (A kaydı bu sunucuyu
#     gösteren alan adı :3048 gibi dışarıya kapalı porta ulaşamaz).
# Frontend:
#   - SSH: ikili çerçeve ham çıktı (Türkçe karakter bozulması ve kabuk
#     çıktısındaki "başarısız" kelimesiyle oturumun hata durumuna düşmesi
#     bitti); bağlantıdan sonra gerçek terminal boyutu bildiriliyor.
#   - SSH/RDP şifresi bağlantıdan sonra formdan siliniyor.
#
# SIRA: backend → import kontrolü → frontend → CLAUDE.md → restart (son).
# Restart'ta açık SSH/RDP/FTP oturumları düşer.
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
YEDEK=/opt/hostcheck/sshrdp-yedek-$(date +%Y%m%d-%H%M%S)

DOSYALAR=(
  net_validation.py
  egress_proxy.py
  routers/ssh.py
  routers/rdp.py
  routers/ftp/session.py
  tests/test_ftp.py
  tests/test_yonetici_hedef_kapisi.py
  tests/test_tarayici_vekili.py
  tests/test_dos_sinirlari.py
)

# 22 Ara 2026, 1ebdc71 dağıtımından sonra /opt'ta ölçülen hâl
declare -A BEKLENEN=(
  [net_validation.py]=ab6376cd49e4696454d3c5f79ef629777c2156eb677ef6e5bab9232d0717c5e8
  [routers/ssh.py]=0d9ac82b5ed155e5339f76932da984f9eb4e4ae50b3b5e415a4bcf52ba8ec548
  [routers/rdp.py]=c8fed166da91eaebe5b7fe8e48da45ab91f4aa9eb571a0ba8c1ed97ca8c08348
  [routers/ftp/session.py]=d4bf233f3a2c2d9ec1d3889f888c9eb5188a171d3d1a3b6f47c30236c3dafb31
  [tests/test_ftp.py]=e61b3788e753248d1aa26761f529fd1dc277203e717072114700e461db708954
  [egress_proxy.py]=e64a8584a90e68748062e26c820c3816b45cd913cbb634eb9aa5a70978b6cee7
  [tests/test_tarayici_vekili.py]=3d2e0430821a3d470f59f9b29531f352216a8bc26410a20644e88d5a48842486
  [tests/test_dos_sinirlari.py]=c9a7f564fb1efb3c0063b4feffca4547a8e0db9328b6f5417c48f21ffa8f4f1c
)

bilgi() { printf '\n\033[1;34m▸ %s\033[0m\n' "$*"; }
ok()    { printf '\033[0;32m  ✓ %s\033[0m\n' "$*"; }
hata()  { printf '\033[0;31m  ✗ %s\033[0m\n' "$*" >&2; exit 1; }

# ── 0. Ön koşullar ───────────────────────────────────────────────────────────
bilgi "Ön koşullar"
[ "$(id -u)" -eq 0 ] || hata "sudo ile çalıştırın"
[ -d "$SRC" ] || hata "kaynak yok: $SRC"
[ -d "$WEB" ] || hata "web kökü yok: $WEB"

grep -q "async def yonetici_hedefini_coz" "$SRC/net_validation.py"   || hata "kaynak eski: ortak yönetici kapısı yok"
grep -q "yonetici_hedefini_coz" "$SRC/routers/ssh.py"                 || hata "kaynak eski: SSH kapısız"
grep -q "yonetici_hedefini_coz" "$SRC/routers/rdp.py"                 || hata "kaynak eski: RDP kapısız"
grep -q "async def _kanala_yaz" "$SRC/routers/ssh.py"                 || hata "kaynak eski: kısmi gönderim düzeltmesi yok"
grep -q "kendi_ip_portu_yasak" "$SRC/egress_proxy.py"                  || hata "kaynak eski: vekil kendi-IP port kuralı yok"
grep -q "class _Yanit" "$SRC/routers/quick_check.py"                  || hata "kaynak 4. maddeden ESKİ — yanlış ağaç"
for f in "${DOSYALAR[@]}"; do [ -f "$SRC/$f" ] || hata "kaynakta yok: $f"; done
[ -f "$DIST/index.html" ] || hata "frontend derlemesi yok: $DIST (cd frontend && npm run build)"
grep -q "Aracı yeniden başlat" "$DIST"/assets/*.js || hata "frontend derlemesi 3. maddeden ESKİ — npm run build"
grep -q "127.0.0.1:4822:4822" "$DIST"/assets/*.js || hata "frontend derlemesi ESKİ (guacd ipucu) — npm run build"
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
from net_validation import yonetici_hedefini_coz
from routers import ssh
assert hasattr(ssh, '_kanala_yaz')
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

# CLAUDE.md — /opt kopyası bu dizindeki ajan oturumlarına yükleniyor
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

# ── 5. Duman testi (dış ağa çıkmaz) ──────────────────────────────────────────
bilgi "Duman testi"
kod() { curl -s -o /dev/null -w '%{http_code}' -m 20 -X POST http://127.0.0.1:8000/api/rdp/session \
          -H 'Content-Type: application/json' -d "$1"; }
[ "$(kod '{"hostname":"127.0.0.1","username":"u"}')" = "400" ] \
  || hata "RDP loopback hedefi reddedilmedi — geri al: $YEDEK"
ok "RDP: loopback reddediliyor (400)"
[ "$(kod '{"hostname":"169.254.169.254","username":"u"}')" = "400" ] \
  || hata "RDP metadata hedefi reddedilmedi — geri al: $YEDEK"
ok "RDP: metadata reddediliyor (400)"
[ "$(kod '{"hostname":"10.20.30.40","username":"u"}')" = "200" ] \
  || hata "RDP özel ağ hedefi kabul edilmedi (teknisyenler iç ağa bağlanıyor) — geri al: $YEDEK"
ok "RDP: özel ağ serbest (200)"

printf '\n\033[0;32m✔ Dağıtım tamam.\033[0m\n'
printf '  Geri alma:\n'
printf '    cd %s && while read -r f; do grep -qxF "$f" onceden-vardi.txt || sudo rm -f %s/$f; done < dosyalar.txt\n' "$YEDEK" "$DST"
printf '    sudo tar xzf %s/backend.tgz -C %s\n' "$YEDEK" "$DST"
printf '    sudo cp -a %s/index.html %s/index.html\n' "$YEDEK" "$WEB"
printf '    sudo systemctl restart %s\n' "$SVC"
