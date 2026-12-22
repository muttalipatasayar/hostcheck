// Müşteri Raporu metni — müşteriye YANLIŞ teşhis gitmesin.
// Çalıştırma: npm test
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { musteriMetni, musteriCumlesi, kartlariAyir } from '../src/lib/musteriRaporu.js'

const kart = (id, durum, ek = {}) => ({ id, baslik: id, durum, deger: null, detay: null, ...ek })
const veri = (kartlar) => ({ domain: 'ornek.com', kartlar })

test('WHOIS yanıt vermedi → "yenileme yaklaşıyor" DENMEZ, doğrulanamadı listelenir', () => {
  const m = musteriMetni(veri([
    kart('alan-adi', 'info', { neden: 'dogrulanamadi', deger: 'Zaman aşımı' }),
    kart('ssl', 'healthy'), kart('http', 'healthy'),
  ]))
  assert.doesNotMatch(m, /yenilenme|yenilemenizi/)
  // koşulsuz olumlu cümle yok
  assert.doesNotMatch(m, /Sitenizde yaptığımız kontrollerde bir sorun tespit edilmemiştir/)
  assert.match(m, /Kontrol edebildiğimiz başlıklarda/)
  assert.match(m, /doğrulanamayan başlıklar[^\n]*\n\s+alan-adi/)
})

test('askıdaki alan adı "süresi dolmuş" diye anlatılmaz', () => {
  const c = musteriCumlesi(kart('alan-adi', 'error', { neden: 'askida' }))
  assert.match(c, /askıya alınmış/)
  assert.doesNotMatch(c, /süresi dolmuş/)
})

test('sertifika hatalı ama açılan site "beklenmeyen durum kodu" değildir', () => {
  const c = musteriCumlesi(kart('http', 'warning', { neden: 'sertifika' }))
  assert.match(c, /sertifika/)
  assert.doesNotMatch(c, /durum kodu/)
})

test('kısmen doğrulanan blacklist müşteriye sorun diye gitmez', () => {
  const { sorunlu, dogrulanamayan } = kartlariAyir([
    kart('blacklist', 'warning', { neden: 'kismen_dogrulandi' }),
  ])
  assert.equal(sorunlu.length, 0)
  assert.equal(dogrulanamayan.length, 1)
})

test('her şey sağlıklıysa olumlu cümle kurulur', () => {
  const m = musteriMetni(veri([kart('ssl', 'healthy'), kart('http', 'healthy')]))
  assert.match(m, /Sitenizde yaptığımız kontrollerde bir sorun tespit edilmemiştir\./)
  assert.doesNotMatch(m, /doğrulanamayan/)
})

test('nedeni olmayan kart duruma göre çevrilir', () => {
  assert.match(musteriCumlesi(kart('ssl', 'error')), /geçersiz veya süresi dolmuş/)
})
