import Ikon from '../ui/Ikon'
import YoneticiDugmesi from './YoneticiDugmesi'
import { MOBIL_MENU, menuDurumu } from '../../lib/tools'

// TopAppBar — yalnız mobilde (<600px). Marka kutusu, ürün adı, Yönetici
// Girişi ikon düğmesi. Altında arama çubuğu gelir (TargetBar).
export function UstCubuk({ onNavigate }) {
  return (
    <header className="hc-appbar">
      <span className="hc-appbar__mark"><Ikon ad="server" kucuk /></span>
      <button type="button" className="hc-appbar__title" onClick={() => onNavigate('genel-bakis')}>
        HostCheck
        <span className="hc-visually-hidden"> — Genel Bakış'a dön</span>
      </button>
      <YoneticiDugmesi ikon />
    </header>
  )
}

// BottomNav — yalnız mobilde. 5 öğe: Genel, DNS, Mail, Sunucu, Tümü.
// Sabitlenmiş (position:fixed) değil, kabuğun flex sütununun son öğesi:
// içeriğin üstüne binmez, 80px'lik telafi boşluğu gerekmez.
export function AltMenu({ view, onNavigate, onMenuAc, menuAcik }) {
  return (
    <nav className="hc-bottom-nav" aria-label="Ana menü">
      {MOBIL_MENU.map(o => {
        const durum = menuDurumu(o, MOBIL_MENU, view)
        const menuyuAcar = o.hedef === null
        return (
          <button
            key={o.id}
            type="button"
            className="hc-bottom-nav__item"
            aria-current={durum || undefined}
            aria-haspopup={menuyuAcar ? 'dialog' : undefined}
            aria-expanded={menuyuAcar ? !!menuAcik : undefined}
            onClick={() => (menuyuAcar ? onMenuAc() : onNavigate(o.hedef))}
          >
            <span className="hc-bottom-nav__indicator"><Ikon ad={o.ikon} /></span>
            {o.kisa}
          </button>
        )
      })}
    </nav>
  )
}
