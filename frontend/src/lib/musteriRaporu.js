// Müşteri Raporu metni — saf mantık (test edilebilir; bileşen yalnızca çizer).
//
// Teknik bulguyu müşterinin anlayacağı cümleye çevirir. Teknisyenin ekranında
// gördüğü metin ile müşteriye giden metin BİLEREK farklı: "NS kayıtları
// uyumsuz" teknisyen için bilgi, müşteri için anlamsızdır.
//
// 22 Ara 2026 düzeltmesi: çeviri yalnızca DURUMA bakıyordu. Oysa aynı durum
// farklı şeyler demek: WHOIS `warning` hem "süre yaklaşıyor" hem "WHOIS
// sunucusu yanıt vermedi" idi — müşteriye ikincisi için de "yenileme tarihiniz
// yaklaşıyor" gidiyordu; `error` hem süresi dolmuş hem askıya alınmış alan
// adını kapsıyordu. Backend artık kartta `neden` verir; çeviri önce ona bakar.
// Doğrulanamayan (`info`) başlıklar da sessizce düşmüyor: "sorun yok" cümlesi
// yalnızca HER başlık sağlıklıysa kurulur.

const NEDEN_CEVIRI = {
  'alan-adi': {
    sure_doldu:   'Alan adınızın süresi dolmuş. Yenilenmezse siteniz ve e-postalarınız erişilemez hâle gelir.',
    sure_doluyor: 'Alan adınızın süresi dolmak üzere. Kesinti yaşamamak için yenilemenizi öneririz.',
    askida:       'Alan adınız kayıt kuruluşu tarafından askıya alınmış veya kilitlenmiş görünüyor; siteniz ve e-postalarınız bu nedenle çalışmayabilir. Kayıt firmanızla iletişime geçilmesi gerekiyor.',
    kayitsiz:     'Alan adınız kayıt veritabanında bulunamadı; süresi dolup silinmiş olabilir.',
  },
  http: {
    cozulemiyor:  'Alan adınız şu anda hiçbir sunucuya yönlenmiyor; siteniz açılmıyor.',
    sertifika:    'Siteniz açılıyor, ancak güvenlik sertifikasındaki bir sorun nedeniyle ziyaretçiler tarayıcıda güvenlik uyarısı görüyor.',
  },
}

// Nedeni olmayan kartlar için duruma göre genel cümle
const DURUM_CEVIRI = {
  ssl: {
    error:   'Güvenlik sertifikanız geçersiz veya süresi dolmuş. Ziyaretçiler tarayıcıda güvenlik uyarısı görüyor.',
    warning: 'Güvenlik sertifikanızın süresi yaklaşıyor. Yenileme işlemi planlanmalı.',
  },
  dns: {
    error:   'Alan adı yönlendirme ayarlarınızda (DNS) bir sorun var; site adresine ulaşımı etkiliyor.',
    warning: 'Alan adı yönlendirme ayarlarınızda iyileştirilebilecek noktalar var.',
  },
  http: {
    error:   'Sitenize şu anda erişilemiyor. Teknik ekibimiz konuyu incelemektedir.',
    warning: 'Siteniz yanıt veriyor ancak beklenmeyen bir durum kodu döndürüyor.',
  },
  eposta: {
    error:   'E-posta doğrulama kayıtlarınızda bir hata var; gönderdiğiniz e-postalar spam klasörüne düşebilir.',
    warning: 'E-posta doğrulama kayıtlarınız eksik. Bu, e-postalarınızın spam olarak işaretlenme riskini artırır.',
  },
  blacklist: {
    error:   'Sunucu adresiniz bazı e-posta kara listelerinde görünüyor; bu, e-posta teslimatını engelliyor.',
  },
}

// Müşteri için "sorun" değil "bilinmiyor" sayılan nedenler
const DOGRULANAMADI_NEDENLERI = new Set(['dogrulanamadi', 'kismen_dogrulandi'])

export function musteriCumlesi(kart) {
  return NEDEN_CEVIRI[kart.id]?.[kart.neden] ?? DURUM_CEVIRI[kart.id]?.[kart.durum] ?? null
}

export function kartlariAyir(kartlar) {
  const dogrulanamayan = kartlar.filter(k => k.durum === 'info' || DOGRULANAMADI_NEDENLERI.has(k.neden))
  const sorunlu = kartlar.filter(k => (k.durum === 'error' || k.durum === 'warning')
                                      && !DOGRULANAMADI_NEDENLERI.has(k.neden))
  const saglikli = kartlar.filter(k => k.durum === 'healthy')
  return { sorunlu, dogrulanamayan, saglikli }
}

export function musteriMetni(veri, tarih = new Date()) {
  const t = tarih.toLocaleDateString('tr-TR', { day: '2-digit', month: 'long', year: 'numeric' })
  const { sorunlu, dogrulanamayan, saglikli } = kartlariAyir(veri.kartlar)

  const satirlar = [`${veri.domain} — Teknik Kontrol Raporu (${t})`, '']

  if (sorunlu.length === 0 && dogrulanamayan.length === 0) {
    satirlar.push(
      'Sitenizde yaptığımız kontrollerde bir sorun tespit edilmemiştir.',
      '',
      'Kontrol edilen başlıklar:',
      ...saglikli.map(k => `  • ${k.baslik}: sorun yok`),
    )
  } else if (sorunlu.length === 0) {
    satirlar.push(
      'Kontrol edebildiğimiz başlıklarda bir sorun tespit edilmemiştir.',
      '',
    )
    if (saglikli.length) {
      satirlar.push('Sorun tespit edilmeyen başlıklar:',
        '  ' + saglikli.map(k => k.baslik).join(', '), '')
    }
  } else {
    satirlar.push('Sitenizde yaptığımız kontrollerde aşağıdaki bulgular tespit edilmiştir:', '')
    sorunlu.forEach((k, i) => {
      const cumle = musteriCumlesi(k)
      satirlar.push(`${i + 1}. ${k.baslik}${k.deger ? ` (${k.deger})` : ''}`)
      if (cumle) satirlar.push(`   ${cumle}`)
      satirlar.push('')
    })
    if (saglikli.length) {
      satirlar.push('Sorun tespit edilmeyen başlıklar:',
        '  ' + saglikli.map(k => k.baslik).join(', '), '')
    }
  }

  if (dogrulanamayan.length) {
    satirlar.push(
      'Bu kontrolde doğrulanamayan başlıklar (ayrıca incelenecektir):',
      '  ' + dogrulanamayan.map(k => k.baslik).join(', '), '')
  }

  satirlar.push(
    'Konuyla ilgili sorularınız için destek ekibimize yazabilirsiniz.',
    '',
    '—',
    `Bu rapor ${t} tarihinde otomatik kontrol araçlarıyla oluşturulmuştur.`,
  )
  return satirlar.join('\n')
}
