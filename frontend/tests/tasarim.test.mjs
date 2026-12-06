// Tasarım sistemi bütünlüğü: menüler, ikon eşlemesi, paket alma betiğinin
// güvenlik kapısı ve "token dışında renk yok" kuralı.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { TOOLS, TABLET_MENU, MOBIL_MENU, menuDurumu, getTool } from '../src/lib/tools.js'
import { IKONLAR } from '../src/lib/ikonlar.js'
import { svgCozumle } from '../scripts/tasarim-al.mjs'

const KOK = join(dirname(fileURLToPath(import.meta.url)), '..')

test('NavRail sırası README ile aynı (14 araç)', () => {
  assert.deepEqual(TOOLS.map(t => t.label), [
    'Genel Bakış', 'Hızlı Kontrol', 'Site Hızı', 'SSL Araçları', 'DNS Toolbox', 'DNS History',
    'DNS Yayılma', 'Blacklist / RBL', 'Mail Sağlığı', 'SSH Erişimi', 'RDP Erişimi',
    'FTP Dosyaları', 'IP Sorgulama', 'Hazır Yanıtlar',
  ])
})

test('araç ↔ ikon eşlemesi README ile aynı ve her ikon pakette var', () => {
  const beklenen = {
    'genel-bakis': 'overview', 'quick-check': 'quick-check', 'site-speed': 'site-speed',
    'ssl-tools': 'ssl', 'dns-toolbox': 'globe', 'dns-history': 'dns-history',
    'dns-propagation': 'dns-propagation', 'blacklist': 'blacklist', 'mail-health': 'mail',
    'ssh-access': 'ssh', 'rdp-access': 'rdp', 'ftp': 'ftp', 'ip-lookup': 'ip-lookup',
    'hazir-yanitlar': 'canned-replies',
  }
  for (const t of TOOLS) {
    assert.equal(t.ikon, beklenen[t.id], t.id)
    assert.ok(IKONLAR[t.ikon], `${t.ikon} ikonu yok`)
  }
  for (const o of [...TABLET_MENU, ...MOBIL_MENU]) assert.ok(IKONLAR[o.ikon], `${o.ikon} ikonu yok`)
})

test('dar ekran menüleri yalnızca var olan araçlara gider', () => {
  for (const o of [...TABLET_MENU, ...MOBIL_MENU]) {
    if (o.hedef !== null) assert.ok(getTool(o.hedef), `${o.id} → ${o.hedef}`)
  }
  assert.equal(TABLET_MENU.length, 9)        // README: 9 kısa etiket
  assert.equal(MOBIL_MENU.length, 5)         // README: 5 öğe
  assert.deepEqual(MOBIL_MENU.map(o => o.kisa), ['Genel', 'DNS', 'Mail', 'Sunucu', 'Tümü'])
  assert.deepEqual(TABLET_MENU.map(o => o.kisa),
    ['Genel', 'Hızlı', 'Hız', 'SSL', 'DNS', 'Mail', 'RBL', 'Sunucu', 'Daha fazla'])
})

test('her görünümde dar menülerde TAM OLARAK bir öğe "buradasınız" der', () => {
  // Hiç yanmayan menü kullanıcıyı kaybeder; iki yanan menü yanlış yönlendirir.
  for (const menu of [TABLET_MENU, MOBIL_MENU]) {
    for (const t of TOOLS) {
      const yanan = menu.filter(o => menuDurumu(o, menu, t.id))
      assert.equal(yanan.length, 1, `${t.id}: ${yanan.map(o => o.id).join(',') || 'hiçbiri'}`)
    }
  }
})

test('menü durumu: tam sayfa "page", grup "true"', () => {
  const dns = MOBIL_MENU.find(o => o.id === 'dns')
  assert.equal(menuDurumu(dns, MOBIL_MENU, 'dns-toolbox'), 'page')
  assert.equal(menuDurumu(dns, MOBIL_MENU, 'dns-history'), 'true')
  assert.equal(menuDurumu(dns, MOBIL_MENU, 'ssl-tools'), null)
  const tumu = MOBIL_MENU.find(o => o.id === 'tumu')
  assert.equal(menuDurumu(tumu, MOBIL_MENU, 'ssl-tools'), 'true')
  assert.equal(menuDurumu(tumu, MOBIL_MENU, 'genel-bakis'), null)
})

test('ikon üreteci yalnızca çizim öğelerini kabul eder', () => {
  const tamam = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" stroke="#171D1C"><path d="M5 12h14"></path><circle cx="8" cy="15" r="4"/></svg>'
  assert.deepEqual(svgCozumle('ok.svg', tamam), [['path', { d: 'M5 12h14' }], ['circle', { cx: '8', cy: '15', r: '4' }]])

  // Kötü niyetli ya da bozuk paket betiği DURDURMALI (process.exit) —
  // alt süreçte çalıştırıp çıkış kodunu ölçüyoruz.
  const kotuler = [
    '<svg viewBox="0 0 24 24"><script>alert(1)</script></svg>',
    '<svg viewBox="0 0 24 24"><path d="M0 0" onload="alert(1)"/></svg>',
    '<svg viewBox="0 0 24 24"><use href="https://evil/x.svg#a"/></svg>',
    '<svg viewBox="0 0 24 24"><path d="M0 0&quot;"/></svg>',
    '<svg viewBox="0 0 24 24"><foreignObject><div/></foreignObject></svg>',
    '<svg viewBox="0 0 48 48"><path d="M0 0"/></svg>',
    '<svg viewBox="0 0 24 24"><path style="fill:url(javascript:x)" d="M0 0"/></svg>',
    '<svg viewBox="0 0 24 24">metin<path d="M0 0"/></svg>',
  ]
  for (const svg of kotuler) {
    const r = spawnSyncNode(`import { svgCozumle } from ${JSON.stringify(join(KOK, 'scripts/tasarim-al.mjs'))}; svgCozumle('x.svg', ${JSON.stringify(svg)})`)
    assert.notEqual(r.status, 0, `kabul edildi: ${svg}`)
  }
})

test('üretilmiş ikonlar yalnızca güvenli öğe/öznitelik içerir', () => {
  const izinliEtiket = new Set(['path', 'rect', 'circle', 'line', 'polyline', 'polygon', 'ellipse'])
  for (const [ad, ogeler] of Object.entries(IKONLAR)) {
    for (const [etiket, oz] of ogeler) {
      assert.ok(izinliEtiket.has(etiket), `${ad}: ${etiket}`)
      for (const [k, v] of Object.entries(oz)) {
        assert.ok(!/^on/i.test(k) && !/href/i.test(k), `${ad}: ${k}`)
        assert.match(v, /^[0-9a-zA-Z .,-]*$/, `${ad}.${k}`)
      }
    }
  }
})

// Teslim kontrol listesi: "tokens.css ve bundle.css dışında renk/ölçü yazılmadı".
// Yeni Tonal kodunun (kabuk + Genel Bakış + ui) tek bir sabit renk taşımadığını
// zorlar. Eski araçlar ayrı bir göç aşamasında; onlar bu kapının dışında.
test('Tonal bileşenlerinde sabit renk yok', () => {
  const dosyalar = [
    'src/App.jsx',
    'src/components/GenelBakis.jsx',
    ...listele('src/components/shell'),
    ...listele('src/components/ui'),
    'src/styles/hc-ek.css',
  ]
  const renk = /#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(/
  for (const f of dosyalar) {
    const satirlar = readFileSync(join(KOK, f), 'utf8').split('\n')
    satirlar.forEach((s, i) => {
      const kod = s.replace(/\/\/.*$/, '').replace(/\/\*.*?\*\//g, '')
      assert.ok(!renk.test(kod), `${f}:${i + 1} sabit renk: ${s.trim()}`)
    })
  }
})

function listele(d) {
  return readdirSync(join(KOK, d))
    .filter(f => /\.(jsx?|css)$/.test(f) && statSync(join(KOK, d, f)).isFile())
    .map(f => `${d}/${f}`)
}

import { spawnSync } from 'node:child_process'
function spawnSyncNode(kod) {
  return spawnSync(process.execPath, ['--input-type=module', '-e', kod], { encoding: 'utf8' })
}

// ── Renk yardımcıları ve eski araç göçü ─────────────────────────────────
import { saydam, metinRengi } from '../src/lib/renk.js'

const tokenDegeri = (() => {
  const css = readFileSync(join(KOK, 'src/styles/tasarim/tokens.css'), 'utf8')
  const harita = {}
  for (const m of css.matchAll(/--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})\b/g)) harita[m[1]] = m[2]
  return (ad) => harita[ad]
})()
const rgb = (h) => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16))
const lum = ([r, g, b]) => {
  const f = c => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4 }
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)
}
const kontrast = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05) }
// color-mix(in srgb, A p%, B) — sRGB'de doğrusal olmayan değerlerin ağırlıklı ortalaması (CSS Color 5)
const karistir = (a, b, p) => a.map((v, i) => Math.round(v * p + b[i] * (1 - p)))

test('saydam() hem hex hem token ile geçerli color-mix üretir', () => {
  assert.equal(saydam('#3b7eff', 19), 'color-mix(in srgb, #3b7eff 19%, transparent)')
  assert.equal(saydam('var(--error)', 7.4), 'color-mix(in srgb, var(--error) 7%, transparent)')
  assert.equal(saydam('var(--error)', 140), 'color-mix(in srgb, var(--error) 100%, transparent)')
})

test('metinRengi(): Hazır Yanıtlar kategori renkleri metin olarak ≥4,5:1', () => {
  // HazirYanitlar.jsx'teki seçilebilir palet + varsayılan kategoriler
  const kaynak = readFileSync(join(KOK, 'src/components/HazirYanitlar.jsx'), 'utf8')
  const palet = [...new Set([...kaynak.matchAll(/'(#[0-9a-fA-F]{6})'/g)].map(m => m[1].toLowerCase()))]
  assert.ok(palet.length >= 8, `palet okunamadı: ${palet}`)
  assert.match(metinRengi('#3b7eff'), /^color-mix\(in srgb, #3b7eff 55%, var\(--on-surface\)\)$/)
  const yazi = rgb(tokenDegeri('on-surface'))
  const beyaz = rgb(tokenDegeri('surface-card'))
  for (const hex of palet) {
    const metin = karistir(rgb(hex), yazi, 0.55)
    // Zemin: aynı rengin %8–13 saydamı beyazın üstünde (`${color}15`/`${color}22`)
    const zemin = karistir(rgb(hex), beyaz, 0x22 / 255)
    assert.ok(kontrast(metin, beyaz) >= 4.5, `${hex} beyazda ${kontrast(metin, beyaz).toFixed(2)}:1`)
    assert.ok(kontrast(metin, zemin) >= 4.5, `${hex} kendi zemininde ${kontrast(metin, zemin).toFixed(2)}:1`)
  }
})

test('token çiftleri README kontrast iddialarını tutuyor', () => {
  const c = (a, b) => kontrast(rgb(tokenDegeri(a)), rgb(tokenDegeri(b)))
  for (const zemin of ['surface', 'surface-card', 'surface-container', 'surface-container-high', 'hero-container']) {
    assert.ok(c('on-surface-variant', zemin) >= 4.5, `on-surface-variant / ${zemin}`)
  }
  assert.ok(c('primary', 'surface-card') >= 4.5)
  assert.ok(c('on-primary', 'primary') >= 4.5)
  assert.ok(c('error-strong', 'error-container') >= 4.5)
  assert.ok(c('on-success-container', 'success-container') >= 4.5)
  assert.ok(c('on-warning-container', 'warning-container') >= 4.5)
  assert.ok(c('warning', 'surface-card') >= 4.5, 'dikkat metni beyazda')
  assert.ok(c('error-strong', 'error-row') >= 4.5, 'mobil sorunlu satır')
  assert.ok(c('on-primary-container', 'primary-container') >= 4.5)
})

// Eski araçların renk göçü: yeni sabit renk sızmasın. İstisnalar bilinçli:
// koyu terminal/uzak masaüstü çerçeveleri (açık tema token'ı yok), Hazır
// Yanıtlar kategori renkleri (veritabanındaki kullanıcı verisi) ve Site Hızı
// kategorik grafik serileri.
test('eski araçlarda istisnalar dışında sabit renk yok', () => {
  const tumuMuaf = new Set([
    'src/components/SSHAccess.jsx', 'src/components/RDPAccess.jsx',
    'src/components/remote/RemoteWindowFrame.jsx', 'src/components/FTPManager/index.jsx',
  ])
  const izinli = {
    'src/components/HazirYanitlar.jsx': /^#(3b7eff|22c55e|0ea5e9|f59e0b|a855f7|ef4444|6b7388|ec4899|14b8a6)$/i,
    'src/components/SiteSpeed.jsx': /^#(f5b642|4a6cf7|22c55e|a855f7|06b6d4|1a1d2e|9da5be)$/i,
  }
  const renk = /#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b|\brgba?\([^)]*\)/g
  const dosyalar = [...listeleDerin('src/components'), ...listele('src/lib')]
    .filter(f => !f.includes('/shell/') && !f.includes('/ui/') && !tumuMuaf.has(f))
  for (const f of dosyalar) {
    readFileSync(join(KOK, f), 'utf8').split('\n').forEach((s, i) => {
      const kod = s.replace(/\/\/.*$/, '').replace(/\/\*.*?\*\//g, '').replace(/\{\/\*.*?\*\/\}/g, '')
      for (const m of kod.matchAll(renk)) {
        assert.ok(izinli[f]?.test(m[0]), `${f}:${i + 1} sabit renk ${m[0]}`)
      }
    })
  }
})

function listeleDerin(d) {
  return readdirSync(join(KOK, d), { withFileTypes: true }).flatMap(e =>
    e.isDirectory() ? listeleDerin(`${d}/${e.name}`) : (/\.(jsx?)$/.test(e.name) ? [`${d}/${e.name}`] : []))
}

// Göç sırasında iki kez "metin = zemin" çakışması çıktı (lacivert metin mavi
// düğmede --primary/--primary oldu, 1:1). Aynı satırdaki stil nesnelerinde
// zemin + metin token çiftlerini statik olarak ölçer.
test('aynı stil nesnesindeki zemin/metin token çiftleri ≥4,5:1', () => {
  const tokenlar = readFileSync(join(KOK, 'src/styles/tasarim/tokens.css'), 'utf8')
  const t = {}
  for (const m of tokenlar.matchAll(/--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})\b/g)) t[m[1]] = m[2]
  const kotu = []
  for (const f of listeleDerin('src/components')) {
    readFileSync(join(KOK, f), 'utf8').split('\n').forEach((s, i) => {
      for (const m of s.matchAll(/\{([^{}]*)\}/g)) {
        const bg = m[1].match(/background:\s*'var\(--([a-z-]+)\)'/)
        const c = m[1].match(/\bcolor:\s*'var\(--([a-z-]+)\)'/)
        if (bg && c && t[bg[1]] && t[c[1]]) {
          const oran = kontrast(rgb(t[c[1]]), rgb(t[bg[1]]))
          if (oran < 4.5) kotu.push(`${f}:${i + 1} ${c[1]} / ${bg[1]} = ${oran.toFixed(2)}`)
        }
      }
    })
  }
  assert.deepEqual(kotu, [])
})
