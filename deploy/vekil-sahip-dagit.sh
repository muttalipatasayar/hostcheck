#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════════════
# HostCheck — tarayıcı vekiline yalnızca servisin kendisi bağlanabilsin — canlıya al
#
#   sudo bash deploy/vekil-sahip-dagit.sh
#
# 22 Ara 2026 incelemesinin 6. maddesi.
#
# Tarayıcı vekili (egress_proxy) ekran görüntüsü / Site Hızı sürerken
# 127.0.0.1'de bir port açar. Loopback makinedeki HERKESE açıktır: bu sunucuda
# www-data (WordPress/PHP), mysql, redis gibi kullanıcılar da var. Ele
# geçirilmiş bir eklenti porta bağlanıp hostcheck kimliğiyle dışarı istek
# atabiliyor ya da 64 bağlantıyla vekili 503'e kilitleyip ölçümü bozabiliyordu.
#
# Artık vekil, bağlanan soketin sahibini çekirdeğe sorar (netlink sock_diag)
# ve yalnızca hostcheck kullanıcısını kabul eder; gerisi tek bayt okunmadan
# kapatılır.
#
# UNIT DEĞİŞİYOR: RestrictAddressFamilies'e AF_NETLINK eklenir. O olmadan
# sorgu yanıt alamaz ve vekil HER bağlantıyı reddeder — ekran görüntüsü ve
# Site Hızı tamamen durur. Betik bu yüzden restart'tan ÖNCE iki şeyi kanıtlar:
#   (a) yeni unit'in sandbox satırlarıyla sorgu çalışıyor,
#   (b) gerçek UID'lerle: nobody reddediliyor, hostcheck kabul ediliyor.
# İkisi de dış ağa çıkmaz. Biri başarısızsa HİÇBİR ŞEY değişmeden durur.
#
# Frontend değişmedi. Restart'ta açık SSH/RDP/FTP oturumları düşer.
# Hedefler SHA-256 ile doğrulanır; betik idempotenttir; geri alma sonda yazar.
# ══════════════════════════════════════════════════════════════════════════════
set -euo pipefail

BETIK_DIZINI=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SRC_KOK=${SRC:-$(dirname "$BETIK_DIZINI")}
SRC="$SRC_KOK/backend"
DST=/opt/hostcheck/backend
SVC=hostcheck-backend
UNIT_SRC="$SRC_KOK/deploy/hostcheck-backend.service"
UNIT_DST=/etc/systemd/system/hostcheck-backend.service
YEDEK=/opt/hostcheck/vekilsahip-yedek-$(date +%Y%m%d-%H%M%S)

DOSYALAR=(
  egress_proxy.py
  tests/test_tarayici_vekili.py
)

# 22 Ara 2026, b26ee85 dağıtımından sonra ölçülen hâl
declare -A BEKLENEN=(
  [egress_proxy.py]=4c4eabdff3df87693881c08d06286ec96ba36348863a9a7273f578b9ee9b9bfe
  [tests/test_tarayici_vekili.py]=a5416e78f39726782307af39c369614732e34d132597e3c21dc07d59c077a10e
)
UNIT_BEKLENEN=2ec724b76f827449646c8dd5bd7ef4ea8b3964eba3f2f39fbe377eba52cf966c

bilgi() { printf '\n\033[1;34m▸ %s\033[0m\n' "$*"; }
ok()    { printf '\033[0;32m  ✓ %s\033[0m\n' "$*"; }
uyari() { printf '\033[0;33m  ! %s\033[0m\n' "$*"; }
hata()  { printf '\033[0;31m  ✗ %s\033[0m\n' "$*" >&2; exit 1; }

# ── 0. Ön koşullar ───────────────────────────────────────────────────────────
bilgi "Ön koşullar"
[ "$(id -u)" -eq 0 ] || hata "sudo ile çalıştırın"
[ -d "$SRC" ] || hata "kaynak yok: $SRC"
id nobody >/dev/null 2>&1 || hata "nobody kullanıcısı yok (yabancı UID testi için gerekli)"

grep -q "^def baglanti_sahibi" "$SRC/egress_proxy.py"            || hata "kaynak eski: sahip kontrolü yok"
grep -q "_sahibi_biz_miyiz(yazici)" "$SRC/egress_proxy.py"        || hata "kaynak eski: kontrol kabul yoluna bağlı değil"
grep -q "kendi_ip_portu_yasak" "$SRC/egress_proxy.py"             || hata "kaynak 5. maddeden ESKİ — yanlış ağaç"
grep -q "^RestrictAddressFamilies=.*AF_NETLINK" "$UNIT_SRC"       || hata "kaynaktaki unit AF_NETLINK içermiyor"
grep -q "^OOMPolicy=continue" "$UNIT_SRC"                         || hata "kaynaktaki unit 4. maddeden ESKİ — yanlış ağaç"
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
# Unit'te AF_NETLINK satırından başka fark olmamalı
fark=$(diff <(grep -v "^#" "$UNIT_DST" | grep -v "^RestrictAddressFamilies=") \
            <(grep -v "^#" "$UNIT_SRC" | grep -v "^RestrictAddressFamilies=") || true)
[ -z "$fark" ] || hata "kaynaktaki unit canlıdakinden AF_NETLINK dışında da farklı:
$fark"
ok "/opt hedefleri ve unit beklenen hâlde"

# ── 1. Yedek ─────────────────────────────────────────────────────────────────
bilgi "Yedek alınıyor → $YEDEK"
mkdir -p "$YEDEK"
chmod 700 "$YEDEK"
LOG="$YEDEK/dagitim.log"
trap '' HUP
exec > >(tee --output-error=warn -a "$LOG") 2>&1
tar czf "$YEDEK/backend.tgz" -C "$DST" "${DOSYALAR[@]}"
cp -a "$UNIT_DST" "$YEDEK/hostcheck-backend.service"
ok "${#DOSYALAR[@]} backend dosyası ve unit yedeklendi"

geri_al() {
  bilgi "GERİ ALINIYOR — backend dosyaları VE unit"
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

# ── 3. Restart'tan ÖNCE kanıt (dış ağa çıkmaz) ───────────────────────────────
# /tmp DEĞİL: systemd-run'da PrivateTmp=yes, betik orada görünmezdi.
DENEME=$(mktemp -d /opt/hostcheck/.hc-vekil-XXXX); chmod 755 "$DENEME"
trap 'rm -rf "$DENEME"' EXIT
install -m 644 "$SRC/egress_proxy.py" "$DENEME/egress_proxy.py"
install -m 644 "$DST/net_validation.py" "$DENEME/net_validation.py"

cat > "$DENEME/sahip.py" <<'PY'
import os, socket, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from egress_proxy import baglanti_sahibi
srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen()
c = socket.create_connection(srv.getsockname()); a, _ = srv.accept()
sahip = baglanti_sahibi(a.getpeername(), a.getsockname())
print(f"sahip={sahip} uid={os.geteuid()}")
sys.exit(0 if sahip == os.geteuid() else 1)
PY

cat > "$DENEME/vekil.py" <<'PY'
# hostcheck olarak: vekili açar, portu yazar, stdin kapanana kadar bekler,
# vekilin İŞLEDİĞİ hedefleri yazar. Çözümleyici dışarı çıkmadan reddeder.
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from egress_proxy import tarayici_vekili
islenen = []
async def coz(host, port):
    islenen.append(host)
    raise OSError("duman testi — dışarı çıkılmaz")
with tarayici_vekili(cozumleyici=coz) as v:
    print(v.port, flush=True)
    sys.stdin.readline()
print(",".join(islenen) or "-", flush=True)
PY

cat > "$DENEME/istemci.py" <<'PY'
import socket, sys
port, ad = int(sys.argv[1]), sys.argv[2]
try:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(f"CONNECT {ad}.duman.test:443 HTTP/1.1\r\n\r\n".encode())
        print(s.recv(64)[:12].decode("latin-1") or "BOS")
except (ConnectionResetError, socket.timeout):
    print("BOS")                 # yanıtsız kapandı / RST — ret
except OSError as e:
    print(f"HATA:{e}")           # bağlantı reddi vb. — ret SAYILMAZ
PY
chmod 644 "$DENEME"/*.py

bilgi "(a) Sahip sorgusu YENİ unit'in sandbox'ında çalışıyor mu"
mapfile -t SANDBOX < <(grep -E "^(NoNewPrivileges|PrivateTmp|Protect[A-Za-z]+|Restrict[A-Za-z]+|LockPersonality)=" "$UNIT_SRC")
[ "${#SANDBOX[@]}" -ge 8 ] || hata "unit'ten sandbox satırları okunamadı (${#SANDBOX[@]})"
props=(); for s in "${SANDBOX[@]}"; do props+=(-p "$s"); done
systemd-run --wait --pipe --quiet --uid=hostcheck --gid=hostcheck "${props[@]}" \
  "$DST/venv/bin/python" -I "$DENEME/sahip.py" \
  || hata "sahip sorgusu yeni unit kısıtlarıyla çalışmadı — HİÇBİR ŞEY değişmedi"
ok "netlink sorgusu yeni sandbox'ta hostcheck UID'sini buluyor"

bilgi "(b) Gerçek UID'lerle: nobody reddediliyor mu, hostcheck kabul ediliyor mu"
coproc VEKIL { cd / && runuser -u hostcheck -- "$DST/venv/bin/python" -I "$DENEME/vekil.py"; }
# Coproc bitince bash VEKIL dizisini ve VEKIL_PID'i siler (set -u altında
# okumadan önce düşerdik) — tanımlayıcılar hemen kopyalanır.
VPID=$VEKIL_PID
exec {VOKU}<&"${VEKIL[0]}" {VYAZ}>&"${VEKIL[1]}"
VPORT=""
read -r -t 20 VPORT <&"$VOKU" || true
[[ "$VPORT" =~ ^[0-9]+$ ]] || { kill "$VPID" 2>/dev/null || true; hata "deneme vekili açılmadı — HİÇBİR ŞEY değişmedi"; }
yabanci=$(cd / && runuser -u nobody -- python3 -I "$DENEME/istemci.py" "$VPORT" yabanci)
bizim=$(cd / && runuser -u hostcheck -- python3 -I "$DENEME/istemci.py" "$VPORT" bizim)
echo >&"$VYAZ"
islenen=""
read -r -t 20 islenen <&"$VOKU" || true
exec {VOKU}<&- {VYAZ}>&-
wait "$VPID" 2>/dev/null || true
printf '    nobody → %s | hostcheck → %s | vekilin işlediği: %s\n' "$yabanci" "$bizim" "$islenen"
[ "$yabanci" = "BOS" ]                || hata "nobody vekilden yanıt aldı — HİÇBİR ŞEY değişmedi"
[[ "$bizim" == "HTTP/1.1 403" ]]      || hata "hostcheck kendi vekiline bağlanamadı — HİÇBİR ŞEY değişmedi"
[ "$islenen" = "bizim.duman.test" ]   || hata "vekil yabancı isteği işledi ($islenen) — HİÇBİR ŞEY değişmedi"
ok "nobody: bağlantı yanıtsız kapandı, istek işlenmedi"
ok "hostcheck: kabul edildi (iç hedef olduğu için 403 — beklenen)"

# ── 4. Kurulum ───────────────────────────────────────────────────────────────
bilgi "Backend dosyaları ve unit kuruluyor"
for f in "${DOSYALAR[@]}"; do
  install -D -o hostcheck -g hostcheck -m 644 "$SRC/$f" "$DST/$f"
done
install -o root -g root -m 644 "$UNIT_SRC" "$UNIT_DST"
systemctl daemon-reload
ok "${#DOSYALAR[@]} dosya + unit"

bilgi "Uygulama import ediliyor (servisi yeniden başlatmadan önce)"
( cd "$DST" && sudo -u hostcheck "$DST/venv/bin/python" -c "
import main
from egress_proxy import baglanti_sahibi
" ) || { geri_al; hata "import başarısız — geri alındı"; }
ok "import temiz"

install -o hostcheck -g hostcheck -m 664 "$SRC_KOK/CLAUDE.md" /opt/hostcheck/CLAUDE.md
ok "CLAUDE.md eşitlendi"

# ── 5. Servis — son adım ─────────────────────────────────────────────────────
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

# ── 6. Duman testi ───────────────────────────────────────────────────────────
bilgi "Duman testi"
systemctl show "$SVC" -p RestrictAddressFamilies --value | grep -q AF_NETLINK \
  || { geri_al; systemctl restart "$SVC"; hata "AF_NETLINK canlı birimde yok — geri alındı"; }
ok "canlı birimde AF_NETLINK var"
[ "$(systemctl show "$SVC" -p OOMPolicy --value)" = "continue" ] || hata "OOMPolicy canlıda continue değil"
ok "diğer sertleştirme yerinde"

# Gerçek uç (DIŞ AĞA ÇIKAR — tek istek). Ağ sorunu olabileceğinden yalnızca
# vekilin KENDİ bağlantılarını reddettiği kanıtlanırsa otomatik geri alınır.
bas=$(date '+%Y-%m-%d %H:%M:%S')
kod=$(curl -s -o /dev/null -w '%{http_code}' -m 40 http://127.0.0.1:8000/api/screenshot/example.com || true)
if [ "$kod" = "200" ]; then
  ok "ekran görüntüsü vekil üzerinden çalışıyor (example.com → 200)"
elif journalctl -u "$SVC" --since "$bas" --no-pager | grep -q "sahibi doğrulanamayan"; then
  geri_al; systemctl restart "$SVC"
  hata "vekil Chromium'un kendi bağlantılarını reddetti ($kod) — geri alındı"
else
  uyari "ekran görüntüsü $kod döndü; vekil ret kaydı yok (büyük olasılıkla ağ)."
  uyari "Ayrıntı: journalctl -u $SVC -n 80 --no-pager"
fi

printf '\n\033[0;32m✔ Dağıtım tamam.\033[0m\n'
printf '  Geri alma:\n'
printf '    sudo tar xzf %s/backend.tgz -C %s\n' "$YEDEK" "$DST"
printf '    sudo cp -a %s/hostcheck-backend.service %s && sudo systemctl daemon-reload\n' "$YEDEK" "$UNIT_DST"
printf '    sudo systemctl restart %s\n' "$SVC"
