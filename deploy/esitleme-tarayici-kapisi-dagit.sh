#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════════════
# HostCheck — canlı/depo eşitleme + tarayıcı çıkış vekili — canlıya al
#
#   sudo bash deploy/esitleme-tarayici-kapisi-dagit.sh
#
# 22 Ara 2026 incelemesinin ilk iki maddesi.
#
# 1) Canlı (/opt) ile depo iki yönde ayrışmıştı:
#    - Depoda olup canlıya HİÇ gitmemiş düzeltmeler:
#        ssl_chain_core.py   AIA çözümlemesi event loop'u donduruyordu (auth'suz DoS)
#                            + CHAIN_EXECUTOR: canlıda tanımsızdı, Hızlı Kontrol'ün
#                            SSL teşhisi AttributeError'ı yutup SESSİZCE kapalıydı
#        ssl_tools.py        paylaşılan CHAIN_EXECUTOR
#        site_speed/store.py toplam satır tavanı (auth'suz disk doldurma)
#        site_speed/engine.py kayit_alan_adi tek kaynaktan (dns_core)
#        + bu düzeltmelerin testleri
#    - /opt'ta olup depoda OLMAYAN yamalar depoya alındı (admin/mail_health/
#      rdp/ssh); burada yalnızca satır sonları (CRLF→LF) değişir.
#    - systemd unit: depodaki sürüm canlıya kurulunca 6 sertleştirme satırı
#      düşmüştü (ProtectKernel*, RestrictAddressFamilies, ...). Birleştirildi.
#
# 2) Tarayıcı SSRF kapısı (egress_proxy.py): ekran görüntüsü ve Site Hızı'nda
#    Chromium'un BÜTÜN trafiği doğrulayan bir yerel vekilden geçer. Eski
#    `page.route` kancası yönlendirme/WebSocket/popup/Service Worker'ı
#    görmüyordu; `saldirgan.com → 302 → 127.0.0.1` iç sayfayı ekran
#    görüntüsüne sokuyordu (yerelde kanıtlandı).
#
# Hedef dosyalar betik yazılırken ölçülen hâlleriyle SHA-256 ile doğrulanır;
# farklıysa KOPYALANMAZ (kör kopyalama /opt'taki doğrudan yamaları geri alırdı).
# Betik idempotenttir. Geri alma yolu sonda yazdırılır.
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
YEDEK=/opt/hostcheck/esitleme-yedek-$(date +%Y%m%d-%H%M%S)

DOSYALAR=(
  egress_proxy.py
  net_validation.py
  ssl_chain_core.py
  routers/ssl_tools.py
  routers/screenshot.py
  routers/site_speed/engine.py
  routers/site_speed/store.py
  routers/admin.py
  routers/mail_health.py
  routers/rdp.py
  routers/ssh.py
  pytest.ini
  tests/test_guvenlik_kapilari.py
  tests/test_dns_core_yedeklilik.py
  tests/test_ftp.py
  tests/test_site_speed_store.py
  tests/test_thread_havuzlari.py
  tests/test_websocket_kapilari.py
  tests/test_tarayici_vekili.py
)

# Betik yazılırken /opt'ta ölçülen içerik (22 Ara 2026, dağıtım ÖNCESİ hâl).
# Burada olmayan dosyalar o gün /opt'ta YOKTU.
declare -A BEKLENEN=(
  [net_validation.py]=e4d49d837b21a6a57489a32a2eb13ecd91a486b21a76c90d70377b79c1961bf1
  [ssl_chain_core.py]=a3dc94812c780b4cfe334fc153b611b68932c6023948650b3f0f15451be92f98
  [routers/ssl_tools.py]=26176d3e2a90cface75f9f62fc1ea51e2c3800dbf189630efa78355223502b39
  [routers/screenshot.py]=cc842a026539c0bfdfa612a9127ed072bad15c8672e5b4b883df316411540b9c
  [routers/site_speed/engine.py]=6097cbd2babdd853749ddbcb773c09292c13d4a712e15828291a2438b2ec7b14
  [routers/site_speed/store.py]=13a0f9cfb2b353e99e44435b63f97e42597866efece2cdf8fbf090cb4b85f400
  [routers/admin.py]=f701cec3c87f60df8504859e5aed8f98ca2f7a0553edc405891ebf1ea3c5b4b7
  [routers/mail_health.py]=94bd497d274774ec6764ea747ac5762ff898a7ffae4b122d339a7c37935af823
  [routers/rdp.py]=c8fed166da91eaebe5b7fe8e48da45ab91f4aa9eb571a0ba8c1ed97ca8c08348
  [routers/ssh.py]=a27bdab226eeadb477958b83eaf8f61b61870ef19845920c153ea0cb696d6ca7
  [pytest.ini]=79e78a6676ea63a167a3028d5d97e65ac313adf22bdf87de7e1a7a7794859478
  [tests/test_guvenlik_kapilari.py]=afb53fde9d9fbb25089f7976b584293f0bbeb9c466c5e866a49f37261d5750fb
)
UNIT_BEKLENEN=b425daa3ed494345eecaaa8a6c2cc2e6adb6912f1bd5c84cd09d8211b4dc4b70

bilgi() { printf '\n\033[1;34m▸ %s\033[0m\n' "$*"; }
ok()    { printf '\033[0;32m  ✓ %s\033[0m\n' "$*"; }
uyari() { printf '\033[0;33m  ! %s\033[0m\n' "$*"; }
hata()  { printf '\033[0;31m  ✗ %s\033[0m\n' "$*" >&2; exit 1; }

# ── 0. Ön koşullar ───────────────────────────────────────────────────────────
bilgi "Ön koşullar"
[ "$(id -u)" -eq 0 ] || hata "sudo ile çalıştırın"
[ -d "$SRC" ] || hata "kaynak yok: $SRC"

# Kaynak GERÇEKTEN yeni sürüm mü — eski checkout sessizce dağıtılmasın
grep -q "^CHAIN_EXECUTOR" "$SRC/ssl_chain_core.py"            || hata "kaynakta CHAIN_EXECUTOR yok — yanlış ağaç"
grep -q "await resolve_public_ips_async(host, 80)" "$SRC/ssl_chain_core.py" || hata "kaynakta async AIA çözümü yok"
grep -q "check_origin(websocket)" "$SRC/routers/ssh.py"       || hata "kaynaktaki ssh.py CSWSH korumasını içermiyor — /opt yaması kaybolurdu"
grep -q "check_origin(websocket)" "$SRC/routers/rdp.py"       || hata "kaynaktaki rdp.py CSWSH korumasını içermiyor — /opt yaması kaybolurdu"
grep -q "resolve_public_ips_async(host, 25)" "$SRC/routers/mail_health.py" || hata "kaynaktaki mail_health.py MX SSRF düzeltmesini içermiyor"
grep -q "tarayici_vekili" "$SRC/routers/screenshot.py"        || hata "kaynaktaki screenshot.py vekile bağlı değil"
grep -q "tarayici_vekili" "$SRC/routers/site_speed/engine.py" || hata "kaynaktaki engine.py vekile bağlı değil"
grep -q "^RestrictAddressFamilies=" "$UNIT_SRC"               || hata "kaynaktaki unit sertleştirme satırlarını içermiyor"
for f in "${DOSYALAR[@]}"; do [ -f "$SRC/$f" ] || hata "kaynakta yok: $f"; done
ok "kaynak yeni sürüm"

for f in "${!BEKLENEN[@]}"; do
  hedef="$DST/$f"
  [ -e "$hedef" ] || hata "hedef dosya yok: $hedef"
  if [ "$(sha256sum "$hedef" | cut -d' ' -f1)" != "${BEKLENEN[$f]}" ]; then
    # Zaten dağıtılmışsa (yeniden çalıştırma) kaynakla aynıdır — sorun değil
    cmp -s "$SRC/$f" "$hedef" && continue
    hata "$hedef betik yazıldıktan sonra DEĞİŞMİŞ. Kör kopyalama bu değişikliği
     geri alır. Önce karşılaştırın:  diff <(tr -d '\\r' < $hedef) $SRC/$f"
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
# Panelin SSH aracından çalışılıyorsa restart'ta terminal kopar: SIGHUP yok
# sayılır, çıktı log'a da yazılır (bkz. ftp-duz-dagit.sh'deki 6 Ara olayı).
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
  # Önceden olmayan (yeni) dosyaları sil, olanları yedekten geri koy
  while read -r f; do
    grep -qxF "$f" "$YEDEK/onceden-vardi.txt" || rm -f "$DST/$f"
  done < "$YEDEK/dosyalar.txt"
  tar xzf "$YEDEK/backend.tgz" -C "$DST"
  cp -a "$YEDEK/hostcheck-backend.service" "$UNIT_DST"
  systemctl daemon-reload
}

# ── 2. Kaynakta doğrulama (kopyalamadan ÖNCE) ────────────────────────────────
bilgi "Söz dizimi kaynakta doğrulanıyor"
for f in "${DOSYALAR[@]}"; do
  case "$f" in *.py) "$DST/venv/bin/python" -m py_compile "$SRC/$f" || hata "$f derlenmedi" ;; esac
done
ok "hepsi derlendi"

bilgi "Chromium yeni sertleştirme kısıtlarıyla açılabiliyor mu (unit kurulmadan ÖNCE)"
# RestrictAddressFamilies AF_NETLINK içermiyor; Chromium bunu tolere etmeli.
# Ekran görüntüsü ve Site Hızı bu kısıtla kırılacaksa unit'i HİÇ kurma.
# /tmp DEĞİL: birimde PrivateTmp=yes, betik orada görünmezdi.
DENEME=$(mktemp -d /opt/hostcheck/.hc-chromium-XXXX); chmod 755 "$DENEME"
cat > "$DENEME/d.py" <<'PY'
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--disable-gpu"])
    pg = b.new_page(); pg.goto("data:text/html,<title>tamam</title>")
    assert pg.title() == "tamam"; b.close(); print("chromium tamam")
PY
chmod 644 "$DENEME/d.py"
systemd-run --wait --pipe --quiet --uid=hostcheck --gid=hostcheck \
  -p WorkingDirectory="$DST" -p NoNewPrivileges=yes -p PrivateTmp=yes \
  -p ProtectSystem=full -p ProtectHome=read-only \
  -p ProtectKernelTunables=yes -p ProtectKernelModules=yes -p ProtectControlGroups=yes \
  -p RestrictSUIDSGID=yes -p LockPersonality=yes \
  -p "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX" \
  "$DST/venv/bin/python" -I "$DENEME/d.py" \
  || { rm -rf "$DENEME"; hata "Chromium sertleştirilmiş birimde açılmadı — unit kurulmadı, hiçbir şey değişmedi"; }
rm -rf "$DENEME"
ok "Chromium kısıtlar altında çalışıyor"

# ── 3. Dosyalar — servis yeniden başlatılmadan ÖNCE ──────────────────────────
bilgi "Backend dosyaları kopyalanıyor"
for f in "${DOSYALAR[@]}"; do
  install -D -o hostcheck -g hostcheck -m 644 "$SRC/$f" "$DST/$f"
done
ok "${#DOSYALAR[@]} dosya"

bilgi "Uygulama import ediliyor (servisi yeniden başlatmadan önce)"
( cd "$DST" && sudo -u hostcheck "$DST/venv/bin/python" -c "
import main, ssl_chain_core, egress_proxy
assert ssl_chain_core.CHAIN_EXECUTOR is not None
" ) || { geri_al; hata "import başarısız — geri alındı"; }
ok "import temiz (CHAIN_EXECUTOR var → Hızlı Kontrol SSL teşhisi açılır)"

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

# ── 5. Duman testi ───────────────────────────────────────────────────────────
bilgi "Duman testi"
for d in ProtectKernelTunables RestrictAddressFamilies LockPersonality; do
  deger=$(systemctl show "$SVC" -p "$d" --value)
  case "$deger" in ""|no|"~") hata "$d canlıda etkin değil ($deger)";; esac
done
ok "sertleştirme direktifleri canlıda etkin"

# Vekil iç hedefi reddediyor mu (dış ağa çıkmaz)
( cd "$DST" && sudo -u hostcheck "$DST/venv/bin/python" -c "
import socket
from egress_proxy import tarayici_vekili
with tarayici_vekili() as v:
    for hedef in (b'CONNECT 127.0.0.1:8000 HTTP/1.1\r\n\r\n', b'GET http://localhost:8000/api/health HTTP/1.1\r\n\r\n'):
        s = socket.create_connection(('127.0.0.1', v.port), timeout=10); s.sendall(hedef)
        y = s.recv(64); s.close()
        assert y.startswith(b'HTTP/1.1 403'), y
print('ok')
" ) || { geri_al; systemctl restart "$SVC"; hata "vekil iç hedefi reddetmedi — geri alındı"; }
ok "vekil 127.0.0.1 ve localhost'u reddediyor (403)"

# Gerçek uç: genel bir siteyi vekil üzerinden çekebiliyor mu (DIŞ AĞA ÇIKAR —
# tek istek). Ağ sorunu olabileceği için başarısızlık otomatik geri almaz.
kod=$(curl -s -o /dev/null -w '%{http_code}' -m 40 http://127.0.0.1:8000/api/screenshot/example.com || true)
if [ "$kod" = "200" ]; then
  ok "ekran görüntüsü vekil üzerinden çalışıyor (example.com → 200)"
else
  uyari "ekran görüntüsü $kod döndü. Ağ sorunu değilse geri alın (komutlar aşağıda)."
  uyari "Ayrıntı: journalctl -u $SVC -n 80 --no-pager"
fi

# CLAUDE.md'yi de eşitle — /opt kopyası ajanlara yükleniyor
install -o hostcheck -g hostcheck -m 664 "$SRC_KOK/CLAUDE.md" /opt/hostcheck/CLAUDE.md
ok "CLAUDE.md eşitlendi"

printf '\n\033[0;32m✔ Dağıtım tamam.\033[0m\n'
printf '  Geri alma:\n'
printf '    cd %s && while read -r f; do grep -qxF "$f" onceden-vardi.txt || sudo rm -f %s/$f; done < dosyalar.txt\n' "$YEDEK" "$DST"
printf '    sudo tar xzf %s/backend.tgz -C %s\n' "$YEDEK" "$DST"
printf '    sudo cp -a %s/hostcheck-backend.service %s && sudo systemctl daemon-reload\n' "$YEDEK" "$UNIT_DST"
printf '    sudo systemctl restart %s\n' "$SVC"
