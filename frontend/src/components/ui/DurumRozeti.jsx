import Ikon from './Ikon'

// StatusChip — durum asla yalnız renkle anlatılmaz: kelime + ikon birlikte.
// tur: success | error | warning | neutral
// `kucuk` mobil liste içindir; README orada ikonun atlanabileceğini söyler,
// biz yine de koruyoruz — kırmızı/yeşil zeminler benzer açıklıkta.
const IKON = { success: 'check', error: 'alert', warning: 'alert', neutral: null }

export default function DurumRozeti({ tur, kelime, kucuk = false }) {
  const ikon = IKON[tur]
  return (
    <span className={`hc-chip hc-chip--${tur}${kucuk ? ' hc-chip--sm' : ''}`}>
      {ikon && <Ikon ad={ikon} kucuk />}
      {kelime}
    </span>
  )
}
