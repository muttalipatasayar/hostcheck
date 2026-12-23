# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

All backend commands assume `cd backend` with the venv activated (`venv\Scripts\activate` on Windows).

```bash
# First-time backend setup
python -m venv venv && venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium     # required for the screenshot endpoint

# Run (both processes, from repo root)
start.bat                                  # backend + frontend + opens browser

# Run backend alone — keep the host at 127.0.0.1 (see "No authentication" below)
uvicorn main:app --reload --host 127.0.0.1 --port 8000

# Run frontend alone
cd frontend && npm install && npm run dev   # http://localhost:5173
cd frontend && npm run build                # production build; catches unused/broken imports
```

### Database migrations

Alembic runs automatically on app startup via `db_migrate.run_migrations()` in `main.py` — there is no separate migrate step in normal use. Manual operations:

```bash
alembic upgrade head                              # apply pending migrations
alembic revision --autogenerate -m "description"  # after changing models.py
alembic downgrade -1
```

Migrations must be written **idempotently** (inspect `sa.inspect(op.get_bind()).get_table_names()` before creating/dropping) because existing installs may carry databases built by the pre-Alembic `create_all()` path. `render_as_batch=True` is set in `migrations/env.py` — required for SQLite `ALTER TABLE`.

### Tests

Backend has a pytest suite under `backend/tests/`. Frontend has two layers,
neither adds an npm dependency:

```bash
cd frontend
npm test                    # node --test tests/ — saf mantık + tasarım kuralları (ağsız, ~1 sn)
npm run build && npx vite preview --port 4173 --strictPort --host 127.0.0.1 &
npm run test:e2e -- http://127.0.0.1:4173 /tmp/e2e   # Chromium; /api TAKLİT edilir, üretime istek gitmez
```

`tests/genelBakis.test.mjs` Genel Bakış modelini (rozet, halka, "önce buraya bak"
seçimi, Türkçe ekli özet cümlesi), `tests/tasarim.test.mjs` tasarım kurallarını
(menü/ikon eşlemesi, ikon üretecinin güvenlik kapısı, token kontrastları, **yeni
kodda sabit renk yok**) ölçer. `tests/e2e/tonal_e2e.py` teslim kontrol listesini
gerçek tarayıcıda doğrular: 360/834/1440 px'te taşma, ≥44 px dokunma hedefi,
WCAG kontrastı, odak halkası, canlı bölge, üçüncü taraf istek yokluğu.

```bash
cd backend
venv/bin/pip install -r requirements-dev.txt   # pytest; ÜRETİME kurulmaz
venv/bin/python -m pytest                       # tümü
venv/bin/python -m pytest -m "not network"      # ağsız (CI)
```

Kapsam bilinçli olarak dar: **sessizce yanlış cevap üretebilecek** yerler.
SSRF kapısı ve girdi doğrulama (`test_guvenlik_kapilari.py`), zincir motorunun
saf mantığı — joker eşleşmesi, SC-081v3 geçerlilik takvimi, yol kurma, güven
depolarının tutarlılığı (`test_ssl_chain_core.py`) ve Hızlı Kontrol'ün SSL
teşhisi (`test_quick_check_ssl.py`).

`test_hazir_yanitlar_erisim.py` Hazır Yanıtlar'ın **erişim sözleşmesini**
sabitler: okuma anonim çalışıyor mu, yazma uygulamada gerçekten AÇIK mı
(koruma Nginx'te — testin mesajı bunu söyler), üyelik uçları 404 mü, üyelik
tabloları şemadan düştü mü. Ayrıca üyelikten kalan ve bilerek korunan
sertleştirmeleri (içerik uzunluk sınırı, kategori rengi regex'i, yazma
uçlarındaki rate limit) doğrular. `conftest.py` süiti geçici bir veritabanına
yönlendirir ve rate limiti kapatır.

`test_ftp.py` FTP dosya yöneticisini aynı süreçte koşan bir **pyftpdlib**
sunucusuna (geliştirme bağımlılığı) ve pyftpdlib'in taklit edemediği Pure-FTPd
davranışları için betikli bir sahte sunucuya karşı test eder; ağ gerekmez.
Loopback SSRF kapısında yasaklı olduğundan entegrasyon testleri `loopback_izni`
fikstürüyle kapıyı yalnızca loopback için gevşetir.

İki kural:

- **`conftest.py` rate limit'i kapatır.** Uçlar 10-20/dakika sınırlı; onlarca
  doğrulama testi aynı istemciden gelince 400 yerine 429 görülüyor ve test
  gerçek davranışı değil kendi kurgusunu ölçüyor. Sınırın kendisi
  `test_rate_limit_calisiyor` içinde bilerek açılarak doğrulanır.
- **Ağ gerektiren testler `@pytest.mark.network` ile işaretlenir.** Geri kalanı
  tamamen ağsız çalışır; TLS el sıkışmaları sentetik sertifikalarla ve
  monkeypatch ile taklit edilir.

## Architecture

Two local processes. Vite (5173) proxies `/api` → FastAPI (8000) with `ws: true`, so HTTP **and** WebSockets share one origin in dev. Frontend code must therefore use relative paths (`/api/...`) and derive WebSocket URLs from `window.location` — hardcoding `localhost:8000` breaks the panel for anyone not on the serving machine.

### No authentication in the app — the boundary is Nginx

The panel has **no application-level auth**. Membership (corporate-email signup,
roles, admin panel) shipped 31 Aug 2026 and was **reverted 3 Sep 2026**; every
`auth_core` / `uyelik` / `yonetim` module is gone and migration
`0004_uyelik_kaldir` drops the four tables. Do not reintroduce a login without
being asked — the revert was a product decision, not a bug.

Adding an endpoint means deciding which tier it joins:

| Tier | Endpoints | Enforced by |
|---|---|---|
| **Open** | DNS, SSL, quick-check, screenshot, blacklist, mail-health, IP, site-speed, `GET /api/hazir-yanitlar` | nothing |
| **Nginx Basic Auth** | `/api/admin`, `/api/ssh`, `/api/rdp`, `/api/ftp`, and `/api/hazir-yanitlar` **write methods** (`limit_except GET HEAD`) | reverse proxy, ambient credentials |

**The UI has an "admin mode", but it is NOT application auth.**
`context/YoneticiContext.jsx` holds one boolean: *has this browser authenticated
to Nginx?* It is set by clicking "Yönetici Girişi", which calls
`GET /api/admin/ping` — the same probe SSH/RDP/FTP already use — and lets the
browser's native Basic Auth dialog do the work. The password never reaches
JavaScript and is never stored by us; the browser caches it, keyed by origin +
realm. **All four protected locations must keep the same `auth_basic $auth_realm`
string**, or logging in once stops carrying over and every edit re-prompts.

The boolean gates only *rendering*. Flipping it by hand in devtools opens no
door — the write still hits Nginx and returns 401. A `localStorage` flag
remembers the intent across reloads so a returning admin is re-probed silently;
an anonymous visitor is never probed, because a 401 would pop the dialog at
them. "Çıkış" clears the flag but **cannot** clear the browser's cached
credential — only closing the browser does that. That matters on shared machines.

Two consequences that bite:

- **Hazır Yanıtlar write protection lives ONLY in `deploy/nginx-hostcheck.conf`.**
  `routers/hazir_yanitlar.py` has no dependency guarding POST/PUT/PATCH/DELETE.
  Drop that `limit_except` block, move the router behind a different prefix, or
  serve the backend from anywhere but that vhost, and the 89-entry library
  becomes world-writable — and those texts get copied to customers, so it is a
  phishing-distribution path. `test_hazir_yanitlar_erisim.py` pins the contract
  from the app side; nothing but review pins the Nginx side.
- The SSH and RDP WebSocket endpoints proxy a connection to any host for anyone
  who gets past Basic Auth, so binding to `127.0.0.1` behind the reverse proxy
  remains the boundary. Do not expose the backend directly.

### Static page security headers — nginx, not the backend

The backend's `SecurityHeadersMiddleware` only covers `/api` responses. The HTML
document and `/assets/` are served by nginx and get their CSP, `X-Frame-Options`
etc. from `deploy/nginx-guvenlik-basliklari.conf` (installed as
`snippets/hostcheck-statik-basliklar.conf` by `deploy/guvenlik-basliklari-dagit.sh`).
Until 6 Dec 2026 the page had **none** — the panel could be framed (clickjacking).

- Every static `location` that declares its own `add_header` must `include` the
  snippet again: nginx drops inherited `add_header`s in such blocks, and
  `= /index.html` (Cache-Control) is exactly the document that needs them.
- Do **not** include it in `/api` locations — the backend already sends
  `X-Frame-Options`; two copies become `DENY, DENY`.
- Adding any external resource (CDN, map tile, analytics, font) means updating
  that CSP. `SADECE_DOGRULA=1 bash deploy/guvenlik-basliklari-dagit.sh` checks the
  live headers without sudo.

### Backend: one router per tool

`backend/routers/*.py` are self-contained — each defines its own Pydantic request/response models inline rather than sharing a central `schemas.py`. Adding a tool means: new router file + one `include_router()` line in `main.py`. Shared pieces are deliberately few:

- `quick_check.validate_domain()` — the **format** guard (regex, length, null byte, IP-literal rejection). It is *not* sufficient on its own: it never resolves the name, so `127.0.0.1.nip.io` and `localtest.me` pass it and point at loopback.
- `net_validation.resolve_public_ips_async()` / `assert_public_target()` — the **SSRF** guard. Any endpoint that opens an outbound connection must resolve the target through this and connect to the returned IP, not to the hostname (connecting by name lets the OS resolve a second time, reopening the DNS-rebinding window). `screenshot.py`, `quick_check.py`, `mail_health.py` and `ssl_tools.py` all go through it.
  - A target derived from a *DNS answer* (an MX host, a redirect `Location`) counts as user input — the domain owner controls it. `mail_health._smtp_banner` and `quick_check._safe_get` re-validate at those points.
  - `httpx` must run with `follow_redirects=False`; use `quick_check._safe_get`, which follows hops manually and validates each one.
  - **Browser-side gate = `egress_proxy.py`.** Every Chromium launch runs inside `with tarayici_vekili({host: validated_ip}) as v:` and adds `tarayici_argumanlari(v.port)` to its args. Chromium then sends *all* traffic (loopback included, via `--proxy-bypass-list=<-loopback>`) through a per-launch local proxy that resolves each target once, rejects non-public IPs, and connects to the validated IP. A `page.route` hook is **not** a gate: Playwright calls it only for the first URL of a redirect chain, and never for WebSockets, Service Workers or popups (proven locally 22 Dec 2026 — a `302 → 127.0.0.1` put internal pages in screenshots). `net_validation.guvenli_tarayici_baglami(context)` + `TARAYICI_BAGLAM_SECENEKLERI` remain as a cheap second layer (scheme filter, IP-literal check, SW blocked) and are installed at *context* level so popups are covered. `screenshot.py` and `site_speed/engine.py` both use these — do not fork a copy. `tests/test_tarayici_vekili.py` drives the real endpoint code through real Chromium against a redirect/WS/popup/iframe attack page.
    - Plain-HTTP requests through the proxy are forced to one request per connection (`Connection: close` both ways) so Chromium cannot reuse a proxy socket for another host. HTTPS/WSS go through `CONNECT` tunnels and keep their keep-alive.
    - The proxy listens on loopback, which every local user can reach (this box also runs www-data/PHP sites). `egress_proxy.baglanti_sahibi` asks the kernel via netlink `sock_diag` who owns the connecting socket, and anything not owned by the service's own UID is closed before a byte is read. This **requires `AF_NETLINK` in the unit's `RestrictAddressFamilies`** — without it every lookup fails and the proxy refuses all traffic (screenshots and Site Hızı stop). Do not switch it to reading `/proc/net/tcp`: that walks the whole connection hash table (~7 ms here) and would add to every connection Site Hızı measures.
- **Two target gates, two policies** — both in `net_validation`, pick by tier:
  - *Open tools* → `resolve_public_ips_async(host, port)`: public addresses only (`is_global`, so CGNAT 100.64/10 is out). The server's **own** public IP is allowed only on standard web/mail/FTP ports (`_KENDI_IP_IZINLI_PORTLAR`): sites hosted on this box must stay checkable, but traffic to the own IP flows over `lo` and reaches ports ufw closes externally.
  - *Basic-Auth tools (SSH, RDP, FTP)* → `yonetici_hedefini_coz(host, port)`: private networks **allowed** (technicians reach internal hosting servers), but loopback, link-local/metadata, the server's own addresses and container bridges (guacd on 172.17.0.x) are refused. SSH and RDP skipped this until 22 Dec 2026 — with root password login enabled and fail2ban ignoring 127.0.0.1 that made `/api/ssh/ws` an unthrottled root brute-forcer. Always connect to the returned IP (RDP hands the IP to guacd).
- `rate_limiter.limiter` — slowapi. Apply as `@router.get(...)` then `@limiter.limit("N/minute")` (limiter must be the *inner* decorator), and the endpoint function **must** take `request: Request` or slowapi raises at runtime. Every endpoint that costs anything (an outbound connection, a DNS fan-out, CPU, a DB write) carries a limit; keep it that way when adding endpoints.
  - **slowapi and Pydantic run AFTER the body is read.** FastAPI reads the whole request body (JSON into memory, `UploadFile` spooled to disk) before calling the endpoint function, so neither the rate limit nor `max_length` protects against a huge body. `govde_siniri.GovdeSiniri` (innermost middleware) rejects by `Content-Length` before a byte is read and counts chunked bodies: 2 MB default, 8 MB under `/api/ftp/`, `/api/ftp/upload` exempt (exact match — it streams and enforces its own cap). nginx still allows 550 MB **server-wide** (set for FTP); a 100 MB JSON body raised RSS by 300 MB, and two 550 MB ones would OOM-kill uvicorn and drop every SSH/RDP/FTP session.
- `ws_utils.check_origin()` — call it **before** `websocket.accept()` on every WebSocket endpoint. WebSocket handshakes are not subject to CORS, and Basic Auth is ambient, so without this a malicious page can open a socket from the operator's browser (CSWSH).
- `error_analysis.ERROR_DB` — HTTP status → cause list, technician steps, and a customer-facing Turkish draft. Consumed by `quick_check` to enrich failing checks.

**Untrusted keys and certificates are parsed in `ssl_tools._CRYPTO_EXECUTOR`, never on the loop** — and a private key's *size* is not its cost. Loading an RSA-16384 key with validation took 50 s of CPU (the whole panel frozen); `pfx-convert` therefore loads with `unsafe_skip_rsa_key_validation=True` and replaces the skipped check with cheap ones (`_anahtar_boyutlari_makul`: modulus cap, `p·q == n` and CRT components below their moduli; DSA p/q caps) plus a sign/verify round trip against the certificate's public key. Do not drop the component check: a hand-built 31 KB PEM with n = 2048 bits but p = 60000 bits passes the modulus cap and one signature took 168 s.

**Blocking I/O must go through `run_in_executor`.** DNS (dnspython), raw WHOIS over port 43, synchronous SSL handshakes, and Playwright are all blocking; every call site wraps them and adds an `asyncio.wait_for` timeout. Playwright additionally uses its own `ThreadPoolExecutor` because `sync_playwright` needs a thread with no running event loop.

### Credential handling on the terminal endpoints

Neither SSH nor RDP credentials may appear in a URL — URLs land in browser history, proxy logs, and uvicorn's access log.

- **SSH** (`routers/ssh.py`): the browser opens the socket, then sends host/username/password as the **first JSON message**. Subsequent frames are raw terminal bytes, except JSON `{type: "resize"}` control messages. Server→browser: **binary frames are raw shell output** (written to xterm as bytes, never parsed — Turkish output once flipped the UI into an error state and split UTF-8 chars rendered as �); **text frames are panel status**, errors always prefixed `Hata:`. Writes to the channel go through `_kanala_yaz`, which loops until every byte is accepted (`Channel.send` is partial).
- **RDP** (`routers/rdp.py`): credentials go to `POST /api/rdp/session` in the body; it returns a 60-second, **single-use ticket** held in an in-process dict. The WebSocket carries only `?ticket=`. `_redeem_ticket()` pops the entry, so a replayed ticket fails. Because the store is in-process, this does not survive a reload mid-connect and will not work across multiple workers.

Both WebSocket endpoints validate `Origin` against `CORS_ORIGINS` before accepting (`ws_utils.check_origin`); a request with no `Origin` header is not from a browser and is allowed through, since the network boundary is then the only relevant control.

RDP also requires `guacd` reachable at `127.0.0.1:4822` (`docker run -d -p 127.0.0.1:4822:4822 guacamole/guacd` — **never** a bare `-p 4822:4822`: that publishes an unauthenticated RDP/SSH/VNC relay on 0.0.0.0, and Docker's iptables rules bypass ufw); `rdp.py` speaks the Guacamole wire protocol directly (`LEN.VALUE,...;` instructions) and hands frames to `guacamole-common-js` in the browser.

### Frontend: no router

`App.jsx` holds a `view` string in `useState` and switches on it; `lib/tools.js` (`TOOLS`) is the catalogue every menu reads — NavRail, tablet rail, mobile BottomNav, "Tüm araçlar" sheet, command palette. There is no react-router; menu items are `<button>`s with `aria-current`. Adding a tab = new component + one `TOOLS` entry (with a Tonal `ikon` and a `grup`) + one `case` in the switch. `tests/tasarim.test.mjs` fails if a view lights up zero or two items in the narrow menus. Components fetch with bare `axios` (no shared API client) and own their loading/error state.

**Every tool wired to `useCommittedTarget` must drop stale responses** — `const guncel = yeniIstek()` from `lib/sonIstek.js` (`useSonIstek`), then `if (guncel())` before every `setResult`/`setLoading`/toast. A new target can be committed (or a DNS Toolbox type clicked) while the previous request is still in flight; without the guard the late answer for `ornek1.com` rendered under `ornek2.com` (reproduced in a real browser, 22 Dec 2026). Identity, not `AbortController`: aborting broke StrictMode's fake unmount in dev. `tests/sonIstek.test.mjs` fails if a target-driven component lacks the guard; `tonal_e2e.py yaris` drives the race in Chromium.

### Styling — HostCheck Tonal

The UI follows the **HostCheck Tonal** design system (light, tonal surfaces, no
shadows, Roboto Flex). Source pack: `/opt/hostcheck/yenitasarim` (README,
`Gelistirici-Teslimi.md`, component READMEs). Layers, in import order (`main.jsx`):

1. `src/styles/fonts/roboto-flex.css` — Roboto Flex **self-hosted** (latin +
   latin-ext woff2, OFL). No Google Fonts: it leaked every visitor's IP to Google
   and needs third-party CSP entries.
2. `src/styles/tasarim/tokens.css`, `bundle.css` — **generated, do not edit**.
   `npm run tasarim:al [pack-path]` regenerates them plus `src/lib/ikonlar.js`;
   the script strips the `@import` and refuses SVGs with anything but drawing
   elements/geometry attributes.
3. `src/styles/hc-ek.css` — what the pack lacks: shell layout, the handoff's
   responsive rules (tablet 600–839, mobile <600), skeletons, the "Tüm araçlar"
   `<dialog>`, focus fixes (segment ring was clipped; forced-colors mode lost focus).
4. `src/index.css` + `tailwind.config.js` — legacy classes (`.card`, `.btn-primary`,
   `.input-field`…) and Tailwind colours are **bound to the tokens**.

Rules that bite:

- New code uses `hc-*` classes and `var(--token)` only. `tests/tasarim.test.mjs`
  fails on any hex/rgba in shell, `ui/`, `GenelBakis.jsx`, `hc-ek.css` — and in
  legacy tools outside three deliberate exceptions: dark terminal/remote frames
  (SSH, RDP, FTP waiting area, `RemoteWindowFrame`), Hazır Yanıtlar category
  colours (user data in the DB, hex + alpha concatenation), Site Hızı chart series.
- Never build alpha by appending hex digits (`${renk}30`): with tokens that is
  `var(--error)30`, invalid CSS the browser drops silently. Use `saydam()` /
  `metinRengi()` from `lib/renk.js`.
- SVG presentation attributes (`stroke="…"`, `fill={…}`) do **not** resolve
  `var()`. Put colours in `style={{ stroke: … }}`.
- `.hc-shell`, `__main`, `__scroll` are `position: relative` on purpose: visually
  hidden a11y text is `position:absolute` and otherwise extends the document past
  100dvh — on mobile the whole page scrolled and the bottom nav moved.
- Status words are fixed (Sağlıklı, Geçerli, Erişilebilir, Temiz, Sorun, Dikkat,
  Bekliyor/Ölçülmedi) and every status chip carries word + icon.

`DESIGN.md` (dark "Atmospheric Precision") is obsolete; the Tonal pack is the source of truth.

### Ortam bayrağı

`os.getenv("ENV", ...)` çağrılarının varsayılanı **`production`**'dır (`main.py`
`/docs` kararı, `screenshot.py` `--no-sandbox` kararı). `.env` okunamazsa
uygulama güvenli tarafa düşmelidir; geliştirme modu açıkça seçilir.

### Site Hızı (`routers/site_speed/`)

The one tool that is a package rather than a single file, because it carries
genuinely separate concerns: `engine.py` (Playwright + CDP device/network
emulation), `timing.py` (raw asyncio DNS/TCP/TLS/TTFB phases, median of 3),
`scoring.py` (a line-for-line port of Lighthouse `getLogNormalScore` and its
curve control points), `audits.py` (our own hosting checks), `advice.py` (the
Turkish advice DB — same shape as `error_analysis.ERROR_DB`), `google.py`
(optional PSI + CrUX), `store.py` (history).

Things that will bite you here:

- **Measurement takes 20-60 s**, so the endpoint is job-based: `POST /run`
  returns an id, the UI polls `GET /job/{id}`. The job store `_ISLER` is
  in-process, like `rdp._tickets` — it does not survive a reload and needs
  the single worker.
- **Every job and every browser has a wall clock, and a hung browser is
  killed, not abandoned.** Sync Playwright calls cannot be cancelled and
  `page.evaluate` has no timeout: a page running `for(;;){}` used to pin the
  single `sitespeed` worker until restart. `engine._sinirli_olc` waits with
  `asyncio.shield` and on timeout calls `egress_proxy.tarayiciyi_oldur(port)`,
  which finds the Chromium whose command line carries that launch's unique
  proxy port and SIGKILLs its process group. Jobs are capped by
  `_IS_AZAMI_SURE`; the sweeper never deletes a running job. The unit runs
  with `OOMPolicy=continue` so a bloated renderer dies alone instead of the
  whole service restarting.
- **The resolution gate runs in the endpoint, not the background task.**
  `validate_domain` is only a format check; `127.0.0.1.nip.io` passes it.
  Queueing first and validating later still failed safely, but wasted a queue
  slot and reported the error 15 s late.
- **Speed Index is not measured** (needs a filmstrip trace). `performance_score`
  divides by the weight of the metrics actually present, so dropping SI
  renormalises the remaining four. Say so in any UI that shows the score.
- **INP cannot be measured in a lab** — it needs real interaction. TBT is shown
  as its proxy and labelled as such; real INP only ever comes from CrUX.
- **`web-vitals` is vendored** at `site_speed/vendor/` and injected via
  `add_init_script` *before* navigation. It is not loaded from a CDN at
  runtime. Its `onLCP` silently fails to report on some pages, so
  `collector.js` also keeps a raw `largest-contentful-paint` observer and the
  engine falls back to it.
- **Emulation values come from Lighthouse's `constants.js`** (mobile: 4x CPU,
  562.5 ms latency, 1.6 Mbps; desktop: 1x CPU, 40 ms, 10 Mbps). Lighthouse
  *simulates* throttling and we *apply* it, so numbers are close but not
  identical. Changing these numbers moves every score.
- **Google is optional.** Without `PAGESPEED_API_KEY` those sections are simply
  absent. Do not try keyless PSI calls — Google bills anonymous use to a shared
  project whose daily quota is permanently 0, so every request returns 429.

### FTP Dosyaları (`routers/ftp/`)

**Yalnızca düz FTP** (Aralık 2026, sahibin kararı): SFTP backend'i kaldırıldı,
FTPS yok, backend başka `protocol` değerini 400 ile reddeder. FTP şifresizdir;
arayüz bunu söyler — "FTPS'e geçelim" önerisi bu kararı geri almaktır.

**Hedef FTP sunucusu güvenilmez girdidir** (müşteri kendi sunucusunu verebilir).
`ftp_backend.py` başındaki liste yük taşır: PASV IP'si yok sayılır
(`trust_server_pasv_ipv4_address=False`, test sabitler), aktif mod kapalı,
çok satırlı yanıt / listeleme bayt-satır-süre sınırlı, sunucuya giden her metinde
kontrol karakteri reddedilir (CR/LF ile ikinci komut). Loopback / link-local /
metadata hedefleri yasak, **özel ağlar bilerek serbest** (iç ağdaki hosting
sunucuları — SSH/RDP ile aynı model); bağlantı çözülen IP'ye yapılır.
Adres sınıfı yetmez: `_yerel_ag_hedefi_mi` makinenin KENDİ adreslerini (genel IP
dahil) ve Docker/sanal köprü arkasındaki konteynerleri de kapatır — guacd
127.0.0.1'e yayınlı olsa da köprü IP'sinden (172.17.0.x:4822) erişilebiliyordu.

Things that will bite you here:

- **Tek kontrol bağlantısı = tek konuşmacı.** İki komut aynı anda giderse
  yanıtlar kayar ve DELE'nin sonucu RNFR'ye atfedilir. Yol çözümleme dahil HER
  sunucu konuşması `session._islem` içinde (kilit + hata çevirisi) yapılır.
  İstek iptal edilirse thread komutun ortasında olabilir → oturum feda edilir.
- **Yarıda kesilen aktarımda sunucular farklı sayıda yanıt verir** (gerçek
  sunucularla ölçüldü): vsftpd/ProFTPD veri kapanınca 426 + ABOR'a ayrıca bir
  yanıt; **Pure-FTPd ABOR görmeden hiç konuşmaz**. `_iptal_senkronu`: ABOR →
  `TYPE I` işaretçisi → işaretçinin satırına kadar her satır tüketilir. NOOP
  KULLANMAYIN: kısıtlı Pure-FTPd derlemeleri NOOP'a 500 der (nabız da TYPE I).
- **Özyinelemeli silme linke girmez — üç bağımsız işaretle.** pyftpdlib (ve
  stat() kullanan sunucular) MLSD'de dizin linkini `dir` gösterir VE PWD'de
  mantıksal yolu söyler; tek işaretle hedefin içeriği silinirdi. MLSD + LIST
  (`link_duyarli`) + PWD karşılaştırması; biri link derse yalnızca link silinir.
- **`LIST -a`**: çoğu sunucu `-a` olmadan `.htaccess`'i gizler. MLSD yoksa
  (vsftpd) dizine CWD edilip argümansız `LIST -a` gönderilir — LIST argümanı
  bazı sunucularda glob'tur (`[köşeli]` adlı dizin).
- **Tel kodlaması latin-1** (bayt-şeffaf): ftplib'in utf-8 varsayılanı tek bir
  cp1254 dosya adında tüm listelemeyi düşürürdü.
- **Yükleme sözleşmesi: ham gövde + başlıklar.** `POST /api/ftp/upload`,
  `Content-Type: application/octet-stream`, dizin ve ad `X-FTP-Dizin` /
  `X-FTP-Dosya` başlıklarında (yüzde kodlamalı UTF-8). Uç yalnızca başlık
  parametresi aldığından FastAPI gövdeyi okumaz: oturum, ad, boy ve rate limit
  tek bayt okunmadan kontrol edilir, gövde diske inmeden FTP'ye akar.
  `UploadFile`'a geri DÖNMEYİN — o, 550 MB'ı diske aldıktan SONRA 401
  dönüyordu; multipart "basit istek" olduğundan başka bir site operatörün
  Basic Auth'uyla bunu tetikleyebiliyordu. Parça başına `_YUKLEME_BOSTA`
  süresi var: yükleme boyunca oturum kilidi tutulur.
- **Başarısız yükleme yalnızca KENDİ yarattığı dosyayı siler.** Hedef önceden
  varsa DELE gönderilmez: atomik yükleme yapan sunucularda (ProFTPD
  HiddenStores, Pure-FTPd NoTruncate) orijinal sağlamdır; teknisyen uyarılır.
- **Satır içi düzenleyici UTF-8 olmayan dosyayı açmaz (415)** — `errors="replace"`
  ile açıp kaydetmek cp1254 dosyadaki tüm Türkçe karakterleri yok ederdi.
- **Temizlik adımı zaman aşımına uğrarsa oturum kilit bırakılmadan sert düşer**
  (`_temizle`); thread kontrol soketinde kalmış olabilir.
- **`safe_join` `strip()` yapmaz ve ardışık `/`'leri tekler.** `"rapor.pdf "`
  ayrı bir dosyadır; `normpath("//")` ise `"//"` döner ve kök `/` iken "kök
  silinemez" kontrolünü atlatırdı.

### Data

`models.py` holds the response library (`HazirYanit`, `HazirYanitKategori`) and
the site-speed history (`SiteHiziOlcum`); the ticket/AI and membership modules
were removed. `seed_if_empty()` loads `backend/data/hazirYanitlar.json` (89
entries) **at startup** (`main._yasam_dongusu`), not on first `GET` — it moved
there when the endpoint was behind membership and stayed, because seeding in the
handler put a `COUNT(*)` on every list request.
The backend must not read from `frontend/` — that coupling was removed
deliberately so the backend can be deployed alone.

SQLite runs in **WAL** with `foreign_keys=ON` (`database.py`). Both matter:
`delete` journal mode blocked every reader on each commit, and FK constraints are
off by default in SQLite, so `ondelete="CASCADE"` silently does nothing without
the pragma. `HOSTCHECK_DB_URL` overrides the path — `tests/conftest.py` uses it to
keep the suite out of the working database.

In `hazir_yanitlar.py`, the `/kategoriler` routes are declared **before** `/{yanit_id}`; reordering them makes FastAPI match `kategoriler` as an int path param and break the category endpoints.

## Conventions

- **All user-facing strings, comments, and commit messages are Turkish.** API error `detail` values are shown directly in the UI, so write them for the support technician reading the screen.
- DNS queries bypass the system resolver and go to public resolvers (`8.8.8.8`, `1.1.1.1`, `9.9.9.9`) with explicit timeouts — the panel is used to diagnose DNS, so it must not inherit the local machine's cache or resolver.
  - TXT character-strings are joined **without** spaces (`dns_core.txt_birlestir`, RFC 7208 §3.3 / RFC 6376). Joining with a space showed SPF/DKIM records the receiving server never sees.
  - `classify_dns_error` separates `servfail` (the resolver could not resolve the name — its users cannot reach the site) from `refused` / `timeout` (the resolver will not talk to *us* — says nothing about the domain).
  - **DNS Yayılma's reference is the zone's authoritative server**, not the majority: right after a record change most resolvers still cache the old IP, so "majority" inverted the answer. Unreachable resolvers do not count toward the percentage (Superonline never answers from this network — every domain used to stall at 92%). Several distinct non-reference answers = CDN/geo DNS (`info`, no percentage); the authoritative server is sampled several times because some rotate answers (www.github.com). NS IPs come from DNS → they pass `is_public_ip` + the own-IP port rule before a packet is sent.
  - **DNSSEC** is judged by the chain, not by "any record exists": raw data via CD+DO, DS↔DNSKEY digest match and RRSIG expiry computed locally, confirmed by a validating resolver (AD flag vs SERVFAIL). DS present + no/mismatched DNSKEY = **broken** — validating resolvers return SERVFAIL and the site is down for their users; the old code called that "etkin".
- Check results use a four-state vocabulary — `healthy` / `warning` / `error` / `info` — that maps to the `.status-dot-*` classes. `quick_check` deliberately downgrades DNS `error` → `warning` when HTTP and SSL both succeed, since the site is demonstrably reachable.
  - **`info` means "could not be checked"**, not "fine". In score-based tools a section that could not be checked is `info` with `max_score=0` (`mail_health._bakilamadi`) — a DNS timeout used to read as "MX/SPF/DMARC yok" and cost points. A WHOIS timeout or an unresponsive RBL zone is `info`, never `warning` (that once made the customer report say "your renewal date is approaching") and never `healthy` (the Blacklist card once showed "Temiz" for every IP). Summaries must not say "all checks passed" while an `info` row exists.
  - `CheckItem.neden` / `Kart.neden` carries the machine-readable sub-reason (`sure_doldu`, `askida`, `kayitsiz`, `sertifika`, `cozulemiyor`, `dogrulanamadi`, …). One status covers several situations; customer-facing text (`frontend/src/lib/musteriRaporu.js`) translates the *reason*, falling back to the status.
  - An unresolvable target is a **diagnosis**, not an error: `net_validation` raises `CozumlenemediHatasi` (an `HTTPException` subclass) so Quick Check / Genel Bakış can skip SSL/HTTP and still show WHOIS/NS. A target resolving to a *private* address stays a plain 400.
  - Registration-level checks (WHOIS, NS, MX, SPF/DMARC) go to the apex (`dns_core.kayit_alan_adi`); SSL, HTTP and A go to the exact host the user typed.
