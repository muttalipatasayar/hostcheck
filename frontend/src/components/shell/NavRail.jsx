import Ikon from '../ui/Ikon'
import { TOOLS, TABLET_MENU, menuDurumu } from '../../lib/tools'

// NavRail — masaüstünde (≥840px) 14 aracın tamamı, tablette (600–839px) 88px'lik
// dar ray ve 9 kısa etiket. İkisi de her zaman DOM'da; hangisinin görüneceğine
// CSS karar verir (hc-ek.css). display:none olan erişilebilirlik ağacından
// düştüğü için ekran okuyucu tek bir "Ana menü" duyar.
//
// Öğeler <button>: uygulamada router yok, adres çubuğu değişmiyor. Bağlantı
// (<a href>) yeni sekmede açılabilir gibi görünür ama açılınca hep Genel
// Bakış'a düşerdi.
export default function NavRail({ view, onNavigate, onMenuAc, menuAcik }) {
  return (
    <>
      <nav className="hc-rail hc-shell-rail hc-shell-rail--genis" aria-label="Ana menü">
        <button type="button" className="hc-brand" onClick={() => onNavigate('genel-bakis')}>
          <span className="hc-brand__mark"><Ikon ad="server" /></span>
          HostCheck
          <span className="hc-visually-hidden"> — Genel Bakış'a dön</span>
        </button>
        {TOOLS.map(t => (
          <button
            key={t.id}
            type="button"
            className="hc-rail__item"
            aria-current={view === t.id ? 'page' : undefined}
            onClick={() => onNavigate(t.id)}
          >
            <span className="hc-rail__indicator"><Ikon ad={t.ikon} /></span>
            {t.label}
          </button>
        ))}
      </nav>

      <nav className="hc-rail hc-rail--compact hc-shell-rail hc-shell-rail--dar" aria-label="Ana menü">
        <span className="hc-brand__mark hc-brand__mark--dar" title="HostCheck">
          <Ikon ad="server" />
        </span>
        {TABLET_MENU.map(o => {
          const durum = menuDurumu(o, TABLET_MENU, view)
          const menuyuAcar = o.hedef === null
          return (
            <button
              key={o.id}
              type="button"
              className="hc-rail__item"
              aria-current={durum || undefined}
              aria-haspopup={menuyuAcar ? 'dialog' : undefined}
              aria-expanded={menuyuAcar ? !!menuAcik : undefined}
              onClick={() => (menuyuAcar ? onMenuAc() : onNavigate(o.hedef))}
            >
              <span className="hc-rail__indicator"><Ikon ad={o.ikon} /></span>
              {o.kisa}
            </button>
          )
        })}
      </nav>
    </>
  )
}
