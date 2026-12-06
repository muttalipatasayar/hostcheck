// Genel Bakış modeli — sessizce yanlış görünebilecek kararlar.
// Çalıştırma: npm test   (Node'un yerleşik test koşucusu; ek bağımlılık yok)
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  kartModeli, kartlariSirala, halkaDegeri, oncelikliSorun, belirtmeEki,
  ozetParcalari, parcalariMetneCevir, genelBakisModeli, aracaGitMetni, siteBaglantisi,
} from '../src/lib/genelBakis.js'

const kart = (id, durum, ek = {}) => ({
  id, baslik: { 'alan-adi': 'Alan Adı', ssl: 'SSL', dns: 'DNS', http: 'HTTP Erişim', eposta: 'E-posta', blacklist: 'Blacklist' }[id] ?? id,
  durum, deger: null, detay: null, arac: null, oncelik: 5, ...ek,
})

// Backend'in gerçek sırası (genel_bakis.py: kartlar = [...])
const altiSaglikli = () => ['alan-adi', 'ssl', 'dns', 'http', 'eposta', 'blacklist'].map(id => kart(id, 'healthy'))

test('durum → rozet türü ve sabit kelimeler', () => {
  assert.equal(kartModeli(kart('ssl', 'healthy')).statusLabel, 'Geçerli')
  assert.equal(kartModeli(kart('http', 'healthy')).statusLabel, 'Erişilebilir')
  assert.equal(kartModeli(kart('blacklist', 'healthy')).statusLabel, 'Temiz')
  assert.equal(kartModeli(kart('dns', 'healthy')).statusLabel, 'Sağlıklı')
  for (const id of ['alan-adi', 'ssl', 'dns', 'http', 'eposta', 'blacklist']) {
    assert.equal(kartModeli(kart(id, 'error')).statusLabel, 'Sorun', id)
    assert.equal(kartModeli(kart(id, 'warning')).statusLabel, 'Dikkat', id)
    assert.equal(kartModeli(kart(id, 'info')).statusLabel, 'Ölçülmedi', id)
  }
  assert.deepEqual(
    ['healthy', 'error', 'warning', 'info'].map(d => kartModeli(kart('ssl', d)).tur),
    ['success', 'error', 'warning', 'neutral'],
  )
  assert.deepEqual(
    ['healthy', 'error', 'warning', 'info'].map(d => kartModeli(kart('ssl', d)).status),
    ['ok', 'error', 'warning', 'pending'],
  )
})

test('bilinmeyen backend durumu "sağlıklı" görünmez', () => {
  // Backend yeni bir durum eklerse (ör. "critical") yeşil rozet ÇIKMAMALI
  const m = kartModeli(kart('ssl', 'critical'))
  assert.equal(m.tur, 'neutral')
  assert.notEqual(m.status, 'ok')
})

test('değer yoksa kart boş kalmaz', () => {
  assert.equal(kartModeli(kart('ssl', 'healthy')).value, 'Geçerli')
  assert.equal(kartModeli(kart('dns', 'error')).value, 'Sorun')
  assert.equal(kartModeli(kart('dns', 'error', { deger: 'MX kaydı yok' })).value, 'MX kaydı yok')
})

test('kart sırası tasarımın sabit sırası; bilinmeyen kart kaybolmaz', () => {
  const karisik = [kart('blacklist', 'healthy'), kart('yeni', 'healthy'), kart('ssl', 'error'), kart('alan-adi', 'healthy')]
  assert.deepEqual(kartlariSirala(karisik).map(k => k.id), ['alan-adi', 'ssl', 'blacklist', 'yeni'])
})

test('halka: sağlıklı / toplam × 100, yuvarlanmış', () => {
  const m = altiSaglikli().map(kartModeli)
  assert.equal(halkaDegeri(m), 100)
  m[2] = kartModeli(kart('dns', 'error'))
  assert.equal(halkaDegeri(m), 83)        // tasarımdaki örnek: 5/6 → 83
  assert.equal(halkaDegeri([]), 0)        // sıfıra bölme yok
  // Dikkat ve ölçülmedi "sağlıklı" sayılmaz
  m[0] = kartModeli(kart('alan-adi', 'warning'))
  m[1] = kartModeli(kart('ssl', 'info'))
  assert.equal(halkaDegeri(m), 50)
})

test('önce buraya bak: sorun, dikkatten her zaman önce gelir', () => {
  const m = [
    kartModeli(kart('ssl', 'warning', { oncelik: 1, arac: 'ssl-tools' })),
    kartModeli(kart('dns', 'error', { oncelik: 3, arac: 'dns-toolbox' })),
  ]
  assert.equal(oncelikliSorun(m).key, 'dns')
})

test('önce buraya bak: sorunlar arasında backend önceliği, eşitlikte kart sırası', () => {
  const m = [
    kartModeli(kart('alan-adi', 'error', { oncelik: 2 })),
    kartModeli(kart('ssl', 'error', { oncelik: 1 })),
    kartModeli(kart('dns', 'error', { oncelik: 1 })),
  ]
  assert.equal(oncelikliSorun(m).key, 'ssl')
  assert.equal(oncelikliSorun(altiSaglikli().map(kartModeli)), null)
  // "info" (ölçülmedi) banda çıkmaz
  assert.equal(oncelikliSorun([kartModeli(kart('blacklist', 'info'))]), null)
})

test('Türkçe belirtme eki okunuşa göre', () => {
  const beklenen = {
    0: "0'ı", 1: "1'i", 2: "2'si", 3: "3'ü", 4: "4'ü", 5: "5'i", 6: "6'sı",
    7: "7'si", 8: "8'i", 9: "9'u", 10: "10'u", 20: "20'si", 30: "30'u",
    40: "40'ı", 50: "50'si", 60: "60'ı", 70: "70'i", 80: "80'i", 90: "90'ı",
    100: "100'ü", 1000: "1000'i", 12: "12'si", 26: "26'sı",
  }
  for (const [n, e] of Object.entries(beklenen)) assert.equal(belirtmeEki(Number(n)), e, n)
})

test('özet cümlesi — tasarımdaki örnekler birebir', () => {
  const m = altiSaglikli().map(kartModeli)
  assert.equal(parcalariMetneCevir(ozetParcalari(m)), '6 başlığın tamamı sağlıklı.')

  m[2] = kartModeli(kart('dns', 'error'))
  const p = ozetParcalari(m)
  assert.equal(parcalariMetneCevir(p), "6 başlıktan 5'i sağlıklı. 1 başlıkta sorun var: DNS.")
  // Başlık adı vurgulu (README: <strong>DNS</strong>)
  assert.deepEqual(p.filter(x => x.tip === 'vurgu').map(x => x.metin), ['DNS'])
})

test('özet cümlesi — karışık ve uç durumlar', () => {
  const m = [
    kartModeli(kart('alan-adi', 'healthy')),
    kartModeli(kart('ssl', 'warning')),
    kartModeli(kart('dns', 'error')),
    kartModeli(kart('http', 'error')),
    kartModeli(kart('eposta', 'healthy')),
    kartModeli(kart('blacklist', 'info')),
  ]
  assert.equal(parcalariMetneCevir(ozetParcalari(m)),
    "6 başlıktan 2'si sağlıklı. 2 başlıkta sorun var: DNS, HTTP Erişim." +
    ' 1 başlıkta dikkat gerekiyor: SSL. 1 başlık kontrol edilemedi: Blacklist.')

  const hicbiri = ['alan-adi', 'ssl'].map(id => kartModeli(kart(id, 'error')))
  assert.equal(parcalariMetneCevir(ozetParcalari(hicbiri)),
    '2 başlıktan hiçbiri sağlıklı değil. 2 başlıkta sorun var: Alan Adı, SSL.')
  assert.equal(parcalariMetneCevir(ozetParcalari([])), 'Kontrol sonucu boş döndü.')
})

test('ekran modeli: bant başlığı "<Başlık> — <bulgu>" ve doğru düğme metni', () => {
  const veri = {
    domain: 'ornek.com.tr', kayit_alan_adi: 'ornek.com.tr', alt_alan_mi: false, sure_ms: 397,
    kartlar: [
      ...altiSaglikli().filter(k => k.id !== 'dns'),
      kart('dns', 'error', { deger: 'MX kaydı yok', detay: 'MX kaydı alınamadı.', arac: 'dns-toolbox', oncelik: 2 }),
    ],
  }
  const g = genelBakisModeli(veri)
  assert.deepEqual(g.kartlar.map(k => k.key), ['alan-adi', 'ssl', 'dns', 'http', 'eposta', 'blacklist'])
  assert.equal(g.halka, 83)
  assert.equal(g.halkaEtiketi, "6 başlıktan 5'i sağlıklı")
  assert.equal(g.sorun.tur, 'error')
  assert.equal(g.sorun.baslik, 'DNS — MX kaydı yok')
  assert.equal(g.sorun.metin, 'MX kaydı alınamadı.')
  assert.equal(g.sorun.dugme, "DNS Toolbox'a git")
  assert.equal(g.sureMs, 397)
})

test('ekran modeli: yalnız dikkat varsa bant turuncu', () => {
  const veri = { domain: 'a.com', kartlar: [kart('ssl', 'warning', { deger: '21 gün kaldı', arac: 'ssl-tools' })] }
  const g = genelBakisModeli(veri)
  assert.equal(g.sorun.tur, 'warning')
  assert.equal(g.sorun.dugme, "SSL Araçları'na git")
})

test('araca git metinleri — her araç için yönelme eki', () => {
  assert.equal(aracaGitMetni('blacklist'), "Blacklist / RBL'ye git")
  assert.equal(aracaGitMetni('dns-history'), "DNS History'ye git")
  assert.equal(aracaGitMetni('mail-health'), "Mail Sağlığı'na git")
  assert.equal(aracaGitMetni('quick-check'), "Hızlı Kontrol'e git")
  assert.equal(aracaGitMetni('bilinmeyen'), 'Aracı aç')
})

test('siteyi aç bağlantısı yalnızca https ve yalnızca o ana makine', () => {
  assert.equal(siteBaglantisi('ornek.com.tr'), 'https://ornek.com.tr/')
  assert.equal(siteBaglantisi('WWW.Example.com'), 'https://www.example.com/')   // DNS büyük/küçük harf duyarsız
  assert.equal(siteBaglantisi('xn--bcher-kva.de'), 'https://xn--bcher-kva.de/') // IDN punycode hâliyle
  for (const kotu of [
    'javascript:alert(1)', 'evil.com/yol', 'a@evil.com', 'evil.com:8080', 'evil.com#x',
    ' evil.com', 'evil.com\n', '', null, undefined, 42, 'evil.com?x=1', '//evil.com',
  ]) {
    assert.equal(siteBaglantisi(kotu), null, String(kotu))
  }
})
