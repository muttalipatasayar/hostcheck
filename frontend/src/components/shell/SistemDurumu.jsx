import { useApiHealth } from '../../hooks/useApiHealth'

// SystemStatus — panelin KENDİ API'sinin durumu (/api/health yoklaması).
// Renkli nokta tek başına anlam taşımaz; metin her zaman yanında.
//
// Canlı bölge (role=status) DEĞİL: süre her 20 saniyede değişiyor, ekran
// okuyucu her yoklamada "171 ms… 185 ms…" diye araya girerdi.
export default function SistemDurumu() {
  const { durum, gecikmeMs } = useApiHealth()

  if (durum === 'kopuk') {
    return (
      <span className="hc-status hc-status--down" title="Backend yanıt vermiyor — sonuçlar yüklenemeyebilir">
        <span className="hc-status__dot" />
        API yanıt vermiyor
      </span>
    )
  }
  if (durum === 'saglikli') {
    return (
      <span className="hc-status">
        <span className="hc-status__dot" />
        API yanıt veriyor{gecikmeMs != null && <> · <strong>{gecikmeMs} ms</strong></>}
      </span>
    )
  }
  return (
    <span className="hc-status hc-status--pending">
      <span className="hc-status__dot" />
      API yoklanıyor…
    </span>
  )
}
