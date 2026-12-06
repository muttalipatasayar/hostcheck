// Genel Bakış: backend yanıtı → HostCheck Tonal bileşen modeli.
//
// Saf modül (React yok) — `npm test` bunu doğrudan Node'da çalıştırır. Ekranda
// sessizce yanlış görünebilecek her karar burada: hangi rozet, hangi kelime,
// hangi sorun banda çıkar, halka kaç, özet cümlesi ne der.
//
// Backend sözleşmesi (routers/genel_bakis.py → Kart):
//   { id, baslik, durum: healthy|warning|error|info, deger, detay, arac, oncelik }
// Tasarım sözleşmesi (Gelistirici-Teslimi.md → "Veri → bileşen eşlemesi"):
//   { key, title, status: ok|error|warning|pending, statusLabel, value, detail, tool }

// Kartların sabit sırası ve ikonları (CheckCard README). Sorunlu kart yerinden
// oynamaz; vurgu yalnız `hc-card--error` ile verilir.
export const KART_SIRASI = ['alan-adi', 'ssl', 'dns', 'http', 'eposta', 'blacklist']

const KART_IKONU = {
  'alan-adi': 'globe',
  ssl: 'ssl',
  dns: 'dns-records',
  http: 'quick-check',
  eposta: 'mail',
  blacklist: 'blacklist',
}

// Durum kelimeleri sabittir (README › İçerik ve dil). Olumlu kelime başlığa
// göre değişir; olumsuzlar her başlıkta aynıdır.
const OLUMLU_KELIME = {
  'alan-adi': 'Sağlıklı',
  ssl: 'Geçerli',
  dns: 'Sağlıklı',
  http: 'Erişilebilir',
  eposta: 'Sağlıklı',
  blacklist: 'Temiz',
}

// Backend durumu → tasarım durumu → rozet türü.
// `info` backend'de "kontrol edilemedi / bilgi" demek; tasarımda karşılığı
// nötr rozet. Kelimesi "Ölçülmedi" (StatusChip README), çünkü "Bekliyor"
// yalnızca henüz çalışmamış kontrol içindir.
const DURUM = {
  healthy: { status: 'ok',      tur: 'success', kelime: null },
  error:   { status: 'error',   tur: 'error',   kelime: 'Sorun' },
  warning: { status: 'warning', tur: 'warning', kelime: 'Dikkat' },
  info:    { status: 'pending', tur: 'neutral', kelime: 'Ölçülmedi' },
}
const BILINMEYEN = DURUM.info

export const ARAC_ADI = {
  'dns-history': 'DNS History',
  'ssl-tools': 'SSL Araçları',
  'dns-toolbox': 'DNS Toolbox',
  'quick-check': 'Hızlı Kontrol',
  'mail-health': 'Mail Sağlığı',
  'blacklist': 'Blacklist / RBL',
}

// "<Araç>'a git" — Türkçe yönelme eki okunuşa göre değişir ve kuralla
// üretmek hataya açık (RBL → "RBL'ye", Toolbox → "Toolbox'a"), bu yüzden tablo.
const ARACA_GIT = {
  'dns-history': "DNS History'ye git",
  'ssl-tools': "SSL Araçları'na git",
  'dns-toolbox': "DNS Toolbox'a git",
  'quick-check': "Hızlı Kontrol'e git",
  'mail-health': "Mail Sağlığı'na git",
  'blacklist': "Blacklist / RBL'ye git",
}

export function aracaGitMetni(arac) {
  return ARACA_GIT[arac] || (ARAC_ADI[arac] ? `${ARAC_ADI[arac]} aracını aç` : 'Aracı aç')
}

export function durumBilgisi(durum) {
  return DURUM[durum] || BILINMEYEN
}

export function kartModeli(k) {
  const d = durumBilgisi(k.durum)
  return {
    key: k.id,
    title: k.baslik,
    status: d.status,
    tur: d.tur,
    statusLabel: d.kelime ?? OLUMLU_KELIME[k.id] ?? 'Sağlıklı',
    value: k.deger || d.kelime || OLUMLU_KELIME[k.id] || '',
    detail: k.detay || '',
    tool: k.arac || null,
    toolName: k.arac ? (ARAC_ADI[k.arac] || k.arac) : null,
    icon: KART_IKONU[k.id] || 'overview',
    oncelik: Number.isFinite(k.oncelik) ? k.oncelik : 5,
  }
}

// Kartları tasarımın sabit sırasına diz; bilinmeyen kimlikler sona, geldikleri
// sırayla (backend yeni bir başlık eklerse kaybolmasın).
export function kartlariSirala(kartlar) {
  const sira = (id) => {
    const i = KART_SIRASI.indexOf(id)
    return i === -1 ? KART_SIRASI.length : i
  }
  return kartlar
    .map((k, i) => ({ k, i }))
    .sort((a, b) => sira(a.k.id) - sira(b.k.id) || a.i - b.i)
    .map(x => x.k)
}

// Halka: sağlıklı başlık / toplam × 100 (tam sayıya yuvarlanır; 5/6 → 83).
export function halkaDegeri(modeller) {
  if (!modeller.length) return 0
  const ok = modeller.filter(m => m.status === 'ok').length
  return Math.round((ok / modeller.length) * 100)
}

// "Önce buraya bak": varsa en öncelikli SORUN, yoksa en öncelikli DİKKAT.
// Öncelik backend'in `oncelik` alanı (1 = en acil); eşitlikte kart sırası.
// Bir dikkat, öncelik sayısı küçük olsa bile bir sorunun önüne geçmez —
// bant türü (kırmızı / turuncu) bunu söylediği için tutarlı kalmalı.
export function oncelikliSorun(modeller) {
  for (const status of ['error', 'warning']) {
    const aday = modeller
      .map((m, i) => ({ m, i }))
      .filter(x => x.m.status === status)
      .sort((a, b) => a.m.oncelik - b.m.oncelik || a.i - b.i)
    if (aday.length) return aday[0].m
  }
  return null
}

// Türkçe belirtme/iyelik eki — "5'i", "6'sı", "3'ü". Ek, sayının OKUNUŞUNUN
// son ünlüsüne ve ünlüyle bitip bitmediğine bağlıdır. Okunuş son sıfırdan
// farklı basamağa ve basamak değerine göre belirlenir: 10 → "on" → "10'u",
// 20 → "yirmi" → "20'si", 100 → "yüz" → "100'ü", 1000 → "bin" → "1000'i".
const BIRLER = ['', 'bir', 'iki', 'üç', 'dört', 'beş', 'altı', 'yedi', 'sekiz', 'dokuz']
const ONLAR = ['', 'on', 'yirmi', 'otuz', 'kırk', 'elli', 'altmış', 'yetmiş', 'seksen', 'doksan']

function sonKelime(n) {
  if (n === 0) return 'sıfır'
  if (n % 10) return BIRLER[n % 10]
  if (n % 100) return ONLAR[(n % 100) / 10]
  if (n % 1000) return 'yüz'
  if (n % 1e6) return 'bin'
  if (n % 1e9) return 'milyon'
  return 'milyar'
}

export function belirtmeEki(n) {
  const kelime = sonKelime(Math.abs(Math.trunc(n)))
  const unluler = kelime.match(/[aeıioöuü]/g)
  const son = unluler[unluler.length - 1]
  const ek = { a: 'ı', ı: 'ı', e: 'i', i: 'i', o: 'u', u: 'u', ö: 'ü', ü: 'ü' }[son]
  const unluyleBiter = /[aeıioöuü]$/.test(kelime)
  return `${n}'${unluyleBiter ? 's' : ''}${ek}`
}

// Özet cümlesi parçaları — ekranda `vurgu` parçaları <strong> olur, düz metin
// sürümü canlı bölgeye ve ekran okuyucuya gider.
//   "6 başlıktan 5'i sağlıklı. 1 başlıkta sorun var: DNS."
//   "6 başlığın tamamı sağlıklı."
export function ozetParcalari(modeller) {
  const toplam = modeller.length
  const ok = modeller.filter(m => m.status === 'ok').length
  const gruplar = [
    { status: 'error',   kalip: (n) => `${n} başlıkta sorun var: ` },
    { status: 'warning', kalip: (n) => `${n} başlıkta dikkat gerekiyor: ` },
    { status: 'pending', kalip: (n) => `${n} başlık kontrol edilemedi: ` },
  ]

  if (!toplam) return [{ tip: 'metin', metin: 'Kontrol sonucu boş döndü.' }]
  if (ok === toplam) return [{ tip: 'metin', metin: `${toplam} başlığın tamamı sağlıklı.` }]

  const parcalar = [{
    tip: 'metin',
    metin: ok === 0
      ? `${toplam} başlıktan hiçbiri sağlıklı değil.`
      : `${toplam} başlıktan ${belirtmeEki(ok)} sağlıklı.`,
  }]
  for (const g of gruplar) {
    const uyan = modeller.filter(m => m.status === g.status)
    if (!uyan.length) continue
    parcalar.push({ tip: 'metin', metin: ' ' + g.kalip(uyan.length) })
    uyan.forEach((m, i) => {
      if (i > 0) parcalar.push({ tip: 'metin', metin: ', ' })
      parcalar.push({ tip: 'vurgu', metin: m.title })
    })
    parcalar.push({ tip: 'metin', metin: '.' })
  }
  return parcalar
}

export function parcalariMetneCevir(parcalar) {
  return parcalar.map(p => p.metin).join('')
}

// Tüm ekran modeli — bileşen yalnızca bunu çizer.
export function genelBakisModeli(veri) {
  const modeller = kartlariSirala(veri.kartlar || []).map(kartModeli)
  const ok = modeller.filter(m => m.status === 'ok').length
  const sorun = oncelikliSorun(modeller)
  const ozet = ozetParcalari(modeller)
  return {
    domain: veri.domain,
    kayitAlanAdi: veri.kayit_alan_adi,
    altAlanMi: !!veri.alt_alan_mi,
    sureMs: Number.isFinite(veri.sure_ms) ? veri.sure_ms : null,
    kartlar: modeller,
    toplam: modeller.length,
    saglikli: ok,
    halka: halkaDegeri(modeller),
    halkaEtiketi: `${modeller.length} başlıktan ${belirtmeEki(ok)} sağlıklı`,
    ozet,
    ozetMetni: parcalariMetneCevir(ozet),
    sorun: sorun && {
      tur: sorun.status === 'error' ? 'error' : 'warning',
      baslik: `${sorun.title} — ${sorun.value}`,
      metin: sorun.detail,
      arac: sorun.tool,
      dugme: sorun.tool ? aracaGitMetni(sorun.tool) : null,
    },
  }
}

// "Siteyi aç" bağlantısı — alan adı backend'de validate_domain'den geçti ama
// href üretirken yine de yalnızca https ve tam olarak bu ana makine kabul edilir.
// Beklenmeyen bir değer (boşluk, şema, yol, kullanıcı bilgisi) bağlantıyı
// tamamen düşürür; yanlış yere giden bir bağlantıdan iyidir.
export function siteBaglantisi(domain) {
  if (typeof domain !== 'string' || !/^[a-z0-9.-]+$/i.test(domain)) return null
  try {
    const u = new URL(`https://${domain}/`)
    if (u.protocol !== 'https:' || u.hostname !== domain.toLowerCase() || u.username || u.port) return null
    return u.href
  } catch {
    return null
  }
}
