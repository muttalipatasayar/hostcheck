// Eski yanıtın yenisinin üstüne yazılmaması (22 Ara 2026 incelemesi, 3b).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { join, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { sonIstekYoneticisi } from '../src/lib/sonIstek.js'

const KOK = join(dirname(fileURLToPath(import.meta.url)), '..')

test('yalnızca en son istek güncel sayılır', () => {
  const y = sonIstekYoneticisi()
  const a = y.yeni()
  assert.equal(a(), true)
  const b = y.yeni()
  // A'nın yanıtı B başladıktan sonra gelirse YAZILMAMALI
  assert.equal(a(), false)
  assert.equal(b(), true)
})

test('yarış: önce başlayan ama sonra biten istek ekranı ezmez', async () => {
  const y = sonIstekYoneticisi()
  let ekran = null
  const calistir = async (deger, gecikme) => {
    const guncel = y.yeni()
    await new Promise(r => setTimeout(r, gecikme))
    if (guncel()) ekran = deger
  }
  await Promise.all([calistir('A kaydı · ornek1.com', 40), calistir('MX · ornek2.com', 5)])
  assert.equal(ekran, 'MX · ornek2.com')
})

test('her bileşenin kendi yöneticisi var (araçlar birbirini geçersiz kılmaz)', () => {
  const a = sonIstekYoneticisi().yeni()
  sonIstekYoneticisi().yeni()
  assert.equal(a(), true)
})

test('hedef çubuğuna bağlı her araç eski yanıta karşı korumalı', () => {
  // useCommittedTarget: hedef değişince istek atılır — önceki bitmemiş olabilir.
  // Ya ortak kanca (useSonIstek) ya da Genel Bakış'taki kimlik koruması.
  const dizin = join(KOK, 'src', 'components')
  const eksik = []
  for (const ad of readdirSync(dizin)) {
    if (!ad.endsWith('.jsx')) continue
    const kaynak = readFileSync(join(dizin, ad), 'utf8')
    if (!/useCommittedTarget\(/.test(kaynak)) continue
    if (!/useSonIstek\(\)/.test(kaynak) && !/sonIstekRef/.test(kaynak)) eksik.push(ad)
  }
  assert.deepEqual(eksik, [])
})
