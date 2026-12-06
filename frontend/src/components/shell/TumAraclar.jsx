import { useEffect, useRef } from 'react'
import Ikon from '../ui/Ikon'
import { TOOLS } from '../../lib/tools'
import { useHotkeys } from '../../hooks/useHotkeys'

// Tüm araçlar menüsü — mobilde "Tümü", tablette "Daha fazla".
//
// Yerel <dialog> + showModal(): odak tuzağı, arka planın etkisizleşmesi (inert)
// ve üst katman tarayıcıdan gelir; elle yazılmış bir odak tuzağının
// kaçırabileceği kenar durumları (Shift+Tab, ekran okuyucu sanal imleci) yok.
//
// Escape iki yoldan gelebilir: tarayıcının "cancel" olayı ve uygulamanın tuş
// yığını. İkisi de aynı onKapat'a gider; yığına scope itmek ayrıca Ctrl+K ve
// "/" gibi kabuk kısayollarının menü açıkken arkadaki sayfada çalışmasını engeller.
export default function TumAraclar({ view, onNavigate, onKapat }) {
  const ref = useRef(null)

  useHotkeys({
    escape: () => onKapat(),
    'ctrl+k': () => {},          // yut: palet menünün arkasında açılmasın
    'ctrl+alt+k': () => {},
    '/': () => false,            // menüde yazılabilir alan yok; tarayıcıya bırak
  })

  useEffect(() => {
    // Kapanınca odak menüyü açan düğmeye dönsün — showModal odağı içeri
    // taşıdığı için öncesindeki öğe ÖNCE okunmalı.
    const once = document.activeElement
    const d = ref.current
    if (d && !d.open) d.showModal()
    return () => {
      if (d?.open) d.close()
      if (once instanceof HTMLElement && document.contains(once)) once.focus()
    }
  }, [])

  const sec = (id) => {
    onNavigate(id)
    onKapat()
  }

  return (
    <dialog
      ref={ref}
      className="hc-sheet hc-root"
      aria-labelledby="tum-araclar-baslik"
      onCancel={(e) => { e.preventDefault(); onKapat() }}
      // Arka plana (backdrop) tıklama: olay hedefi dialog'un kendisi olur
      onClick={(e) => { if (e.target === ref.current) onKapat() }}
    >
      <div className="hc-sheet__inner">
        <div className="hc-sheet__head">
          <h2 className="hc-sheet__title" id="tum-araclar-baslik">Tüm araçlar</h2>
          <button type="button" className="hc-btn hc-btn--icon" aria-label="Menüyü kapat" onClick={onKapat}>
            <Ikon ad="chevron-down" />
          </button>
        </div>
        <div className="hc-sheet__body">
          <ul className="hc-list">
            {TOOLS.map(t => (
              <li key={t.id}>
                <button
                  type="button"
                  className="hc-list__item"
                  aria-current={view === t.id ? 'page' : undefined}
                  onClick={() => sec(t.id)}
                >
                  <span className="hc-list__icon"><Ikon ad={t.ikon} kucuk /></span>
                  <span className="hc-list__text"><span className="hc-list__title">{t.label}</span></span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </dialog>
  )
}
