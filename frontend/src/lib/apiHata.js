// Backend hatalarını teknisyenin okuyacağı Türkçe mesaja çevirir.
//
// Neden ortak bir yardımcı: FastAPI `HTTPException` gövdeyi {"detail": "..."}
// olarak döndürür, ama slowapi'nin rate limit yanıtı {"error": "Rate limit
// exceeded: 5 per 1 minute"} biçimindedir — farklı ALAN adı. Tüm bileşenler
// yalnızca `detail` okuduğu için 429 yediklerinde mesaj `undefined` oluyor ve
// kullanıcı "backend çalışıyor mu?" gibi alakasız bir yedek metin görüyordu.
// Teknisyen gerçekte kotayı doldurmuşken bağlantı sorunu arıyordu.

// Pydantic doğrulama hatası (422) → Türkçe cümle. Ham `msg` İngilizcedir
// ("Input should be less than or equal to 65535"); teknisyen ekranda Türkçe
// ve HANGİ ALANIN sorunlu olduğunu görmeli.
const ALAN_ADLARI = {
  port: 'Port', host: 'Sunucu adresi', username: 'Kullanıcı adı', password: 'Şifre',
  domain: 'Alan adı', path: 'Yol', name: 'Ad', content: 'İçerik', selector: 'DKIM seçici',
  stratejiler: 'Strateji listesi', ip: 'IP adresi', title: 'Başlık', baslik: 'Başlık',
}

export function dogrulamaMesaji(hata) {
  const loc = Array.isArray(hata?.loc) ? hata.loc : []
  const alan = [...loc].reverse().find(p => typeof p === 'string' && p !== 'body')
  const ad = ALAN_ADLARI[alan] || (alan ? `"${alan}" alanı` : 'Girdi')
  const c = hata?.ctx || {}
  if (hata?.type === 'missing') return `${ad} zorunlu.`
  if (c.le != null) return `${ad} en fazla ${c.le} olabilir.`
  if (c.lt != null) return `${ad} ${c.lt} değerinden küçük olmalı.`
  if (c.ge != null) return `${ad} en az ${c.ge} olmalı.`
  if (c.gt != null) return `${ad} ${c.gt} değerinden büyük olmalı.`
  if (c.max_length != null) return `${ad} en fazla ${c.max_length} karakter olabilir.`
  if (c.min_length != null) return `${ad} en az ${c.min_length} karakter olmalı.`
  if (typeof hata?.type === 'string' && /int|float|number/.test(hata.type)) return `${ad} bir sayı olmalı.`
  return `${ad} geçersiz.`
}

export function apiHataMesaji(err, yedek = 'İşlem tamamlanamadı') {
  // Ağ / zaman aşımı — yanıt hiç gelmemiş
  if (err?.code === 'ECONNABORTED') return 'İstek zaman aşımına uğradı.'
  if (!err?.response) return 'Sunucuya ulaşılamadı — backend çalışıyor mu?'

  const { status, data } = err.response

  if (status === 429) {
    const ham = typeof data?.error === 'string' ? data.error : ''
    const m = ham.match(/(\d+)\s*per\s*(\d+)?\s*(second|minute|hour)/i)
    if (m) {
      // Ek yerine tam biçim: "dakika"+"de" ünlü uyumunu bozup "dakikade" veriyordu
      const birim = { second: 'saniyede', minute: 'dakikada', hour: 'saatte' }[m[3].toLowerCase()]
      return `Hız sınırına takıldınız (${birim} ${m[1]} istek). Biraz bekleyip tekrar deneyin.`
    }
    return 'Çok sık istek gönderildi. Biraz bekleyip tekrar deneyin.'
  }

  // FastAPI'nin doğrulama hatası: detail bir liste olabilir
  const d = data?.detail
  if (typeof d === 'string' && d.trim()) return d
  if (Array.isArray(d) && d.length) return dogrulamaMesaji(d[0])
  if (typeof data?.error === 'string' && data.error.trim()) return data.error

  if (status === 401 || status === 403) return 'Yetki gerekiyor — oturum bilgileriniz kabul edilmedi.'
  if (status === 404) return 'İstenen kayıt bulunamadı.'
  if (status >= 500) return `Sunucu hatası (${status}). Kayıtlara bakılması gerekiyor.`
  return yedek
}
