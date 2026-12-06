import { useState } from 'react'
import toast from 'react-hot-toast'
import Ikon from '../ui/Ikon'
import { useYonetici } from '../../context/YoneticiContext'

// Yönetici Girişi — kimlik Nginx Basic Auth'ta; bu düğme yalnızca tarayıcının
// kendi parola penceresini tetikler. Parola uygulamaya hiç gelmez, dolayısıyla
// burada saklanamaz da. Yetki kapısı Nginx'te: bayrağı elle açmak hiçbir şey
// açmaz (YoneticiContext.jsx).
//
// ikon=true → TopAppBar'daki yalnız ikonlu düğme (mobil); etiketi aria-label'da.
export default function YoneticiDugmesi({ ikon = false }) {
  const { yonetici, girisYap, cikisYap } = useYonetici()
  const [bekliyor, setBekliyor] = useState(false)

  const giris = async () => {
    setBekliyor(true)
    try {
      if (await girisYap()) toast.success('Yönetici modu açık — düzenleme etkin')
      else toast.error('Giriş yapılmadı')
    } finally {
      setBekliyor(false)
    }
  }

  const cikis = () => {
    cikisYap()
    toast('Yönetici modu kapandı. Kimliği tamamen düşürmek için tarayıcıyı kapatın.')
  }

  // Basic Auth kimliğini JavaScript silemez; ortak makinede bunu bilmek önemli
  const cikisIpucu = 'Yönetici modundan çık — kimliği tamamen düşürmek için tarayıcıyı kapatın'
  const etiket = yonetici ? 'Yönetici modundan çık' : (bekliyor ? 'Giriş bekleniyor…' : 'Yönetici Girişi')

  if (ikon) {
    return (
      <button
        type="button"
        className="hc-btn hc-btn--icon"
        aria-label={etiket}
        title={yonetici ? cikisIpucu : etiket}
        disabled={bekliyor}
        onClick={yonetici ? cikis : giris}
      >
        <Ikon ad={yonetici ? 'check' : 'admin-key'} />
      </button>
    )
  }

  return (
    <button
      type="button"
      className="hc-btn hc-btn--outlined hc-topbar__admin"
      title={yonetici ? cikisIpucu : 'Hazır yanıtları düzenlemek için yönetici kimliği'}
      disabled={bekliyor}
      onClick={yonetici ? cikis : giris}
    >
      <Ikon ad={yonetici ? 'check' : 'admin-key'} kucuk />
      {etiket}
    </button>
  )
}
