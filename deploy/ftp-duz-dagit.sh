#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════════════
# HostCheck — FTP Dosyaları: yalnızca düz FTP (SFTP kaldırıldı) — canlıya al
#
#   sudo bash deploy/ftp-duz-dagit.sh
#
# Ne değişiyor:
#   - Backend: SFTP backend'i (paramiko) yerine düz FTP backend'i (ftplib).
#     Oturum katmanı: her sunucu konuşması kilit altında, adım zaman aşımı,
#     kopan bağlantıda 410, kötü niyetli sunucuya karşı sınırlar.
#   - Frontend: protokol 'ftp', varsayılan port 21, şifresizlik notu.
#
# SIRA: backend ve frontend BİRLİKTE gider. Yeni frontend protocol:'ftp' yollar,
# eski backend onu reddeder (ve tersi). Arada kalan birkaç saniyede FTP aracı
# "protokol desteklenmiyor" diyebilir; diğer araçlar etkilenmez.
#
# /opt bazı dosyalarda depodan İLERİDE olabiliyor (doğrudan yamalar). Bu betik
# hedef dosyaların, betik yazılırken ölçülen hâliyle AYNI olduğunu SHA-256 ile
# doğrular; değilse KOPYALAMAZ — kör kopyalama o yamaları sessizce geri alırdı.
# (Ölçüm 6 Ara 2026: session.py'deki tek /opt farkı 12 rate limit'ti; yeni
# session.py bunların hepsini içerir.)
#
# Betik idempotenttir. Geri alma yolu sonda yazdırılır.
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
YEDEK=/opt/hostcheck/ftp-yedek-$(date +%Y%m%d-%H%M%S)

DOSYALAR=(
  routers/ftp/session.py
  routers/ftp/paths.py
  routers/ftp/backends/base.py
  routers/ftp/backends/ftp_backend.py
)
KALDIRILACAK=routers/ftp/backends/sftp_backend.py

# Betik yazılırken /opt'ta ölçülen içerik (dağıtım ÖNCESİ hâl)
declare -A BEKLENEN=(
  [routers/ftp/session.py]=50f2d0bd6de6587410131bdf7d3144a10493d1426d177eea782222453e4dd425
  [routers/ftp/paths.py]=1b5dc0f8ce6c393697d330ebb195fd8c27d79b5f80a03a0d368daea7dadad5cd
  [routers/ftp/backends/base.py]=73ef62d6fb054413f8465473a3f0a4179625521ad60344e6a9423f8c06d39935
  [routers/ftp/backends/sftp_backend.py]=055808f6a42bce8ab4a78102937f43d0b8514838f103f4197466cd767a628601
)

bilgi() { printf '\n\033[1;34m▸ %s\033[0m\n' "$*"; }
ok()    { printf '\033[0;32m  ✓ %s\033[0m\n' "$*"; }
hata()  { printf '\033[0;31m  ✗ %s\033[0m\n' "$*" >&2; exit 1; }

# ── 0. Ön koşullar ───────────────────────────────────────────────────────────
bilgi "Ön koşullar"
[ "$(id -u)" -eq 0 ] || hata "sudo ile çalıştırın"
[ -d "$SRC" ] || hata "kaynak yok: $SRC"
[ -d "$WEB" ] || hata "web kökü yok: $WEB"

# Kaynak GERÇEKTEN yeni sürüm mü — eski checkout sessizce dağıtılmasın
grep -q "class DuzFtpBackend" "$SRC/routers/ftp/backends/ftp_backend.py" 2>/dev/null \
  || hata "kaynakta düz FTP backend'i yok: $SRC/routers/ftp/backends/ftp_backend.py"
grep -q "_iptal_senkronu" "$SRC/routers/ftp/backends/ftp_backend.py" \
  || hata "kaynak yarım: iptal senkronu yok"
[ "$(grep -c '@limiter.limit' "$SRC/routers/ftp/session.py")" -ge 12 ] \
  || hata "kaynaktaki session.py üretimdeki 12 rate limit'i içermiyor — /opt yamaları kaybolurdu"
[ ! -e "$SRC/$KALDIRILACAK" ] || hata "kaynakta hâlâ sftp_backend.py var — yanlış ağaç"
[ -f "$DIST/index.html" ] || hata "frontend derlemesi yok: $DIST (cd frontend && npm run build)"
grep -q "FTP şifresizdir" "$DIST"/assets/*.js || hata "frontend derlemesi ESKİ (FTP metinleri yok) — npm run build"
grep -q "FTP/FTPS sonraki sürümde" "$DIST"/assets/*.js && hata "frontend derlemesi hâlâ SFTP sürümü — npm run build"
ok "kaynak ve derleme yeni sürüm"

# /opt beklenen hâlde mi (ya da zaten dağıtılmış mı)
for f in "${!BEKLENEN[@]}"; do
  hedef="$DST/$f"
  if [ ! -e "$hedef" ]; then
    [ "$f" = "$KALDIRILACAK" ] && continue          # daha önce kaldırılmış
    hata "hedef dosya yok: $hedef"
  fi
  if [ "$(sha256sum "$hedef" | cut -d' ' -f1)" != "${BEKLENEN[$f]}" ]; then
    # Zaten dağıtılmışsa (yeniden çalıştırma) kaynakla aynıdır — sorun değil
    if [ -e "$SRC/$f" ] && cmp -s "$SRC/$f" "$hedef"; then continue; fi
    hata "$hedef betik yazıldıktan sonra DEĞİŞMİŞ. Kör kopyalama bu değişikliği
     geri alır. Önce karşılaştırın:  diff $SRC/$f $hedef"
  fi
done
ok "/opt hedefleri beklenen hâlde"

# ── 1. Yedek ─────────────────────────────────────────────────────────────────
bilgi "Yedek alınıyor → $YEDEK"
mkdir -p "$YEDEK"
chmod 700 "$YEDEK"
# Terminal koparsa (panelin SSH aracı backend'den geçer, restart'ta düşer)
# kabuk SIGHUP alır. Betik yarıda kalmasın: SIGHUP yok sayılır (tee de miras
# alır) ve çıktı ayrıca log'a yazılır; terminale yazamayan tee log'a devam eder.
LOG="$YEDEK/dagitim.log"
trap '' HUP
exec > >(tee --output-error=warn -a "$LOG") 2>&1
tar czf "$YEDEK/ftp-router.tgz" -C "$DST/routers" --exclude=__pycache__ ftp
tar czf "$YEDEK/web.tgz" -C "$WEB" .
ok "routers/ftp ve web kökü yedeklendi"

# ── 2. Kaynakta doğrulama (kopyalamadan ÖNCE) ────────────────────────────────
bilgi "Söz dizimi kaynakta doğrulanıyor"
for f in "${DOSYALAR[@]}"; do
  "$DST/venv/bin/python" -m py_compile "$SRC/$f" || hata "$f derlenmedi"
done
ok "hepsi derlendi"

# ── 3. Backend + frontend dosyaları — servis yeniden başlatılmadan ÖNCE ──────
# Yeniden başlatma SON değiştirici adımdır. 6 Ara 2026'daki ilk çalıştırmada
# betik yeniden başlatmadan hemen sonra öldü (büyük olasılıkla panelin kendi
# SSH aracından açılan terminal, backend yeniden başlarken koptu): yeni
# backend eski frontend'le canlıda kaldı ve FTP aracı çalışmadı. Bu sırayla
# betik restart'ta ölse bile her iki taraf da yerindedir.
geri_al() {
  bilgi "GERİ ALINIYOR — backend VE frontend birlikte (eşleşmeyen çift canlıda kalmasın)"
  rm -rf "$DST/routers/ftp"
  tar xzf "$YEDEK/ftp-router.tgz" -C "$DST/routers"
  chown -R hostcheck:hostcheck "$DST/routers/ftp"
  # Yeni hash'li asset'ler zararsız kalır; index.html eski bundle'ı göstersin
  tar xzf "$YEDEK/web.tgz" -C "$WEB" ./index.html
}

bilgi "Backend dosyaları kopyalanıyor"
for f in "${DOSYALAR[@]}"; do
  install -o hostcheck -g hostcheck -m 644 "$SRC/$f" "$DST/$f"
  ok "$f"
done
rm -f "$DST/$KALDIRILACAK"
rm -rf "$DST/routers/ftp/__pycache__" "$DST/routers/ftp/backends/__pycache__"
ok "$KALDIRILACAK kaldırıldı"

bilgi "Uygulama import ediliyor (servisi yeniden başlatmadan önce)"
( cd "$DST" && sudo -u hostcheck "$DST/venv/bin/python" -c "import main" ) \
  || { geri_al; hata "import başarısız — geri alındı"; }
ok "import temiz"

bilgi "Frontend kopyalanıyor → $WEB"
# --delete YOK: eski hash'li asset'ler zararsızdır; açık sekmeler onları ister.
cp -r "$DIST"/. "$WEB"/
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

# ── 5. Duman testi (dış ağa çıkmaz) ──────────────────────────────────────────
bilgi "Duman testi"
kod() { curl -s -o /dev/null -w '%{http_code}' -m 10 -X POST http://127.0.0.1:8000/api/ftp/session \
          -H 'Content-Type: application/json' -d "$1"; }
[ "$(kod '{"protocol":"sftp","host":"ornek.com","username":"u"}')" = "400" ] \
  || hata "SFTP isteği 400 ile reddedilmedi — geri al: $YEDEK"
ok "SFTP protokolü reddediliyor (400)"
[ "$(kod '{"protocol":"ftp","host":"127.0.0.1","username":"u"}')" = "400" ] \
  || hata "loopback hedefi reddedilmedi — geri al: $YEDEK"
ok "loopback hedefi reddediliyor (400)"
[ "$(kod '{"protocol":"ftp","host":"ornek.com","username":"u\r\nDELE x"}')" = "400" ] \
  || hata "CR/LF'li kullanıcı adı reddedilmedi — geri al: $YEDEK"
ok "CR/LF enjeksiyonu reddediliyor (400)"

printf '\n\033[0;32m✔ Dağıtım tamam.\033[0m Panelde: Navigasyon › FTP Dosyaları (port 21).\n'
printf '  Geri alma:\n'
printf '    sudo rm -rf %s/routers/ftp && sudo tar xzf %s/ftp-router.tgz -C %s/routers\n' "$DST" "$YEDEK" "$DST"
printf '    sudo chown -R hostcheck:hostcheck %s/routers/ftp && sudo systemctl restart %s\n' "$DST" "$SVC"
printf '    sudo tar xzf %s/web.tgz -C %s\n' "$YEDEK" "$WEB"
