// apiHataMesaji — backend hatasını teknisyenin okuyacağı Türkçe metne çevirir.
// Çalıştırma: npm test
//
// Sabitlenen hata (22 Ara 2026): FTP formu `detail`i doğrudan state'e
// yazıyordu; 422'de o bir NESNE DİZİSİDİR ve render edilince React tüm kökü
// söküyordu (beyaz ekran + açık SSH/RDP oturumları kopuyordu). Yardımcı her
// zaman STRING dönmeli.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { apiHataMesaji, dogrulamaMesaji } from '../src/lib/apiHata.js'

const yanit = (status, data) => ({ response: { status, data } })

test('422 nesne dizisi her zaman Türkçe bir string olur', () => {
  const err = yanit(422, { detail: [{
    type: 'less_than_equal', loc: ['body', 'port'], msg: 'Input should be less than or equal to 65535',
    input: 70000, ctx: { le: 65535 },
  }] })
  const m = apiHataMesaji(err, 'yedek')
  assert.equal(typeof m, 'string')
  assert.equal(m, 'Port en fazla 65535 olabilir.')
})

test('doğrulama türleri', () => {
  assert.equal(dogrulamaMesaji({ type: 'missing', loc: ['body', 'host'] }), 'Sunucu adresi zorunlu.')
  assert.equal(dogrulamaMesaji({ type: 'string_too_long', loc: ['body', 'password'], ctx: { max_length: 512 } }),
    'Şifre en fazla 512 karakter olabilir.')
  assert.equal(dogrulamaMesaji({ type: 'int_parsing', loc: ['body', 'port'] }), 'Port bir sayı olmalı.')
  assert.equal(dogrulamaMesaji({ type: 'x', loc: ['body', 'bilinmeyen'] }), '"bilinmeyen" alanı geçersiz.')
  assert.equal(dogrulamaMesaji({}), 'Girdi geçersiz.')
})

test('429 slowapi gövdesi', () => {
  assert.match(apiHataMesaji(yanit(429, { error: 'Rate limit exceeded: 10 per 1 minute' })),
    /dakikada 10 istek/)
})

test('string detail aynen, yanıtsız hata bağlantı mesajı', () => {
  assert.equal(apiHataMesaji(yanit(400, { detail: 'Alan adı çözümlenemedi' })), 'Alan adı çözümlenemedi')
  assert.match(apiHataMesaji({}), /Sunucuya ulaşılamadı/)
})
