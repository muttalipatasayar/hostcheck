#!/usr/bin/env node
// HostCheck Tonal tasarım paketini frontend'e alır.
//
//   node scripts/tasarim-al.mjs [/paket/yolu]     (varsayılan: /opt/hostcheck/yenitasarim)
//
// Üretilen dosyalar ELLE DÜZENLENMEZ; tasarım değişince bu betik yeniden
// çalıştırılır:
//   src/styles/tasarim/tokens.css   ← tokens.css (birebir)
//   src/styles/tasarim/bundle.css   ← components/bundle.css (Google Fonts @import'u çıkarılmış)
//   src/lib/ikonlar.js              ← assets/Icons/*.svg (yalnızca çizim verisi)
//
// Neden @import çıkarılıyor: Roboto Flex src/styles/fonts/ altından kendi
// sunucumuzdan servis ediliyor. Google Fonts her ziyaretçinin IP'sini Google'a
// gönderir (KVKK) ve CSP'ye iki üçüncü taraf kaynak eklemeyi gerektirir.
//
// Neden SVG'ler doğrudan gömülmüyor: paket dışarıdan gelen bir veri. İkonlar
// koda dönüştüğü için yalnızca bilinen çizim öğeleri ve geometri öznitelikleri
// kabul edilir; <script>, on*= veya href taşıyan bir dosya betiği DURDURUR.

import { readFileSync, writeFileSync, readdirSync, mkdirSync } from 'node:fs'
import { join, dirname, basename } from 'node:path'
import { fileURLToPath } from 'node:url'

const KOK = join(dirname(fileURLToPath(import.meta.url)), '..')
const PAKET = process.argv[2] || '/opt/hostcheck/yenitasarim'

const IZINLI_ETIKET = new Set(['path', 'rect', 'circle', 'line', 'polyline', 'polygon', 'ellipse'])
const IZINLI_OZNITELIK = new Set(['d', 'x', 'y', 'width', 'height', 'rx', 'ry', 'cx', 'cy', 'r', 'x1', 'y1', 'x2', 'y2', 'points'])
const GUVENLI_DEGER = /^[0-9a-zA-Z .,\-]*$/

function dur(mesaj) {
  console.error(`tasarim-al: ${mesaj}`)
  process.exit(1)
}

export function svgCozumle(ad, svg) {
  const govde = svg.match(/<svg\b[^>]*>([\s\S]*)<\/svg>\s*$/)
  if (!govde) dur(`${ad}: <svg> kökü bulunamadı`)
  const kok = svg.match(/<svg\b([^>]*)>/)[1]
  if (!/viewBox="0 0 24 24"/.test(kok)) dur(`${ad}: 24×24 ızgarada değil`)

  const ogeler = []
  // Kapanış etiketlerini at, kalan her açılış etiketi bir çizim öğesi olmalı
  const ic = govde[1].replace(/<\/(path|rect|circle|line|polyline|polygon|ellipse)>/g, '')
  const etiketRe = /<([a-zA-Z]+)\b([^>]*?)\/?>/g
  let kalan = ic
  for (const m of ic.matchAll(etiketRe)) {
    const [tam, etiket, ozler] = m
    if (!IZINLI_ETIKET.has(etiket)) dur(`${ad}: izin verilmeyen öğe <${etiket}>`)
    const attrs = {}
    const ozRe = /([a-zA-Z_:][\w:.-]*)\s*=\s*"([^"]*)"/g
    let ozKalan = ozler
    for (const o of ozler.matchAll(ozRe)) {
      const [ozTam, isim, deger] = o
      if (!IZINLI_OZNITELIK.has(isim)) dur(`${ad}: izin verilmeyen öznitelik ${isim}`)
      if (!GUVENLI_DEGER.test(deger)) dur(`${ad}: ${isim} değeri beklenmeyen karakter içeriyor`)
      attrs[isim] = deger
      ozKalan = ozKalan.replace(ozTam, '')
    }
    if (ozKalan.replace(/[\s/]/g, '')) dur(`${ad}: çözümlenemeyen öznitelik: ${ozKalan.trim()}`)
    ogeler.push([etiket, attrs])
    kalan = kalan.replace(tam, '')
  }
  if (kalan.trim()) dur(`${ad}: çözümlenemeyen içerik: ${kalan.trim().slice(0, 60)}`)
  if (!ogeler.length) dur(`${ad}: boş ikon`)
  return ogeler
}

function main() {
  const tokens = readFileSync(join(PAKET, 'tokens.css'), 'utf8')
  let bundle = readFileSync(join(PAKET, 'components/bundle.css'), 'utf8')

  const importRe = /^@import url\("https:\/\/fonts\.googleapis\.com[^"]*"\);\s*$/m
  if (!importRe.test(bundle)) {
    console.warn('tasarim-al: UYARI — bundle.css içinde Google Fonts @import bulunamadı (paket değişmiş olabilir)')
  }
  bundle = bundle.replace(importRe,
    '/* Roboto Flex: src/styles/fonts/roboto-flex.css (kendi sunucumuzdan). Google Fonts @import\'u tasarim-al.mjs çıkardı. */')
  if (/^\s*@import/m.test(bundle)) dur('bundle.css hâlâ bir @import içeriyor — dış kaynak eklenmesin')
  if (/url\(\s*["']?https?:/i.test(tokens + bundle)) dur('CSS dış bir URL içeriyor')

  const hedef = join(KOK, 'src/styles/tasarim')
  mkdirSync(hedef, { recursive: true })
  const uyari = '/* ÜRETİLDİ — elle düzenlemeyin. Kaynak: HostCheck Tonal paketi, scripts/tasarim-al.mjs */\n'
  writeFileSync(join(hedef, 'tokens.css'), uyari + tokens)
  writeFileSync(join(hedef, 'bundle.css'), uyari + bundle)

  const ikonDizini = join(PAKET, 'assets/Icons')
  const dosyalar = readdirSync(ikonDizini).filter(f => f.endsWith('.svg')).sort()
  const ikonlar = {}
  for (const f of dosyalar) {
    ikonlar[basename(f, '.svg')] = svgCozumle(f, readFileSync(join(ikonDizini, f), 'utf8'))
  }
  const js = `// ÜRETİLDİ — elle düzenlemeyin. Kaynak: HostCheck Tonal Icons, scripts/tasarim-al.mjs
// Her ikon: [etiket, öznitelikler] listesi; 24×24 ızgara, çizgi rengi currentColor.
export const IKONLAR = ${JSON.stringify(ikonlar, null, 0).replace(/\],"/g, '],\n  "').replace(/^\{/, '{\n  ').replace(/\}$/, '\n}')}
`
  writeFileSync(join(KOK, 'src/lib/ikonlar.js'), js)
  console.log(`tasarim-al: tokens.css, bundle.css ve ${dosyalar.length} ikon alındı (${PAKET})`)
}

if (process.argv[1] === fileURLToPath(import.meta.url)) main()
