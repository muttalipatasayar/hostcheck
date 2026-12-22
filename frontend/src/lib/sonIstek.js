import { useRef } from 'react'

// Yalnızca EN SON başlatılan isteğin sonucu ekrana yazılır.
//
// Hedef çubuğuna art arda iki alan adı girilir ya da DNS Toolbox'ta A'dan MX'e
// geçilirken ilk istek hâlâ sürüyorsa, ilk isteğin GEÇ gelen yanıtı ikincisinin
// üstüne yazılıyordu: ekranda "MX · ornek2.com" başlığı altında ornek1.com'un
// A kayıtları görünüyordu (22 Ara 2026 incelemesi). Teknisyen yanlış alan adının
// teşhisiyle müşteriye dönüyordu.
//
// İptal (AbortController) DEĞİL, kimlik: Genel Bakış'ta denendi — StrictMode'un
// geliştirmedeki sahte unmount'u isteği iptal edip ekranı "yükleniyor"da
// bırakıyordu. Sunucu tarafı iş zaten iptal edilemiyor; önemli olan eski
// yanıtın ekrana YAZILMAMASI.
//
// Kullanım:
//   const yeniIstek = useSonIstek()
//   const run = async (d) => {
//     const guncel = yeniIstek()
//     setLoading(true)
//     try { const r = await axios.post(...); if (guncel()) setResult(r.data) }
//     catch (e) { if (guncel()) toast.error(...) }
//     finally { if (guncel()) setLoading(false) }
//   }

/** Saf yönetici — React'siz test edilir. */
export function sonIstekYoneticisi() {
  let son = 0
  return {
    /** Yeni istek başlatır; dönen fonksiyon bu istek hâlâ en sonuncuysa true. */
    yeni() {
      const kimlik = ++son
      return () => kimlik === son
    },
  }
}

export function useSonIstek() {
  const ref = useRef(null)
  if (ref.current === null) ref.current = sonIstekYoneticisi()
  return ref.current.yeni
}
