import { createElement } from 'react'
import { IKONLAR } from '../../lib/ikonlar'

// HostCheck Tonal ikonu — satır içi SVG, rengi kapsayıcıdan (currentColor).
//
// Varsayılan olarak dekoratiftir (aria-hidden). Anlam taşıyan tek başına bir
// ikon gerekiyorsa `etiket` verin; o zaman role="img" + aria-label alır.
// Yalnız ikonlu DÜĞMEDE etiketi ikona değil düğmeye verin (Button README).
export default function Ikon({ ad, kucuk = false, etiket, className = '' }) {
  const ogeler = IKONLAR[ad]
  if (!ogeler) {
    if (import.meta.env?.DEV) console.warn(`Ikon: "${ad}" pakette yok`)
    return null
  }
  const a11y = etiket
    ? { role: 'img', 'aria-label': etiket }
    : { 'aria-hidden': 'true', focusable: 'false' }
  return (
    <svg
      className={`hc-icon${kucuk ? ' hc-icon--sm' : ''}${className ? ` ${className}` : ''}`}
      viewBox="0 0 24 24"
      {...a11y}
    >
      {ogeler.map(([etiketAdi, oz], i) => createElement(etiketAdi, { key: i, ...oz }))}
    </svg>
  )
}
