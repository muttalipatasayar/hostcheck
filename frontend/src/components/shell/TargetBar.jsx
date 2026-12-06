import { useState } from 'react'
import Ikon from '../ui/Ikon'
import SistemDurumu from './SistemDurumu'
import YoneticiDugmesi from './YoneticiDugmesi'
import { useTarget } from '../../context/TargetContext'
import { getTool } from '../../lib/tools'

// Kalıcı üst çubuk: SearchBar + SystemStatus + Yönetici Girişi.
//
// Arama çubuğu gizlenmez, bağlama göre İÇERİĞİ değişir (gizle/göster layout
// zıplatır):
// - target:'domain' → hedef girişi + "Kontrol et" (Enter ile aynı iş)
// - target:'host'   (SSH/RDP/FTP) → hedef bağlantı formuna tek yönlü ön-doldurulur
// - target:'none'   (Hazır Yanıtlar) → yerel filtre; sorgu tetiklemez
//
// Her modda görünmez ama gerçek bir <label> var — placeholder etiket değildir.
const MOD = {
  domain: { etiket: 'Alan adı veya IP adresi', yer: 'example.com veya IP adresi' },
  host:   { etiket: 'Sunucu adresi', yer: 'Sunucu adı veya IP adresi' },
  none:   { etiket: 'Yanıtlarda ara', yer: 'Yanıtlarda ara — başlık, içerik veya kategori' },
}

// Alan adı en çok 253 karakter (RFC 1035). Sunucu tarafı yine doğruluyor;
// bu sınır yalnızca yapıştırılan dev bir metnin çubuğu kilitlemesini önler.
const AZAMI = 253

// Masaüstünde açılışta odak arama kutusunda; mobilde klavye ekranın yarısını
// kaplayacağı için kendiliğinden açılmaz.
const otomatikOdak = () =>
  typeof window !== 'undefined' && window.matchMedia?.('(min-width: 600px)').matches

export default function TargetBar({ view }) {
  const { target, setTarget, commitTarget, filter, setFilter, mesgul } = useTarget()
  const [odak] = useState(otomatikOdak)
  const mod = getTool(view)?.target ?? 'none'
  const m = MOD[mod] || MOD.none

  const gonder = (e) => {
    e.preventDefault()
    if (mod === 'domain' && target.trim() && !mesgul) commitTarget()
  }

  const ortak = {
    id: 'target-bar-input',
    className: 'hc-search__input',
    placeholder: m.yer,
    autoFocus: odak,
    autoComplete: 'off',
    autoCorrect: 'off',
    autoCapitalize: 'none',
    spellCheck: false,
  }

  return (
    <header className="hc-topbar">
      <form className="hc-search" role="search" aria-label={m.etiket} onSubmit={gonder}>
        <Ikon ad="search" />
        <label htmlFor="target-bar-input" className="hc-visually-hidden">{m.etiket}</label>

        {mod === 'none' ? (
          <>
            <input {...ortak} type="search" value={filter} onChange={(e) => setFilter(e.target.value)} />
            {filter && (
              <button type="button" className="hc-btn hc-btn--outlined" onClick={() => setFilter('')}>
                Temizle
              </button>
            )}
          </>
        ) : (
          <>
            <input
              {...ortak}
              type="text"
              inputMode="url"
              enterKeyHint={mod === 'domain' ? 'go' : 'done'}
              maxLength={AZAMI}
              value={target}
              onChange={(e) => setTarget(e.target.value)}
            />
            {mod === 'domain' && (
              <button
                type="submit"
                className="hc-btn hc-btn--filled hc-search__btn"
                disabled={!target.trim() || mesgul}
              >
                <Ikon ad="play" kucuk />
                <span className="hc-search__btn-etiket">{mesgul ? 'Kontrol ediliyor…' : 'Kontrol et'}</span>
              </button>
            )}
            {mod === 'host' && (
              <span className="hc-search__ipucu">Bağlantı formuna ön-doldurulur</span>
            )}
          </>
        )}
      </form>
      <SistemDurumu />
      <YoneticiDugmesi />
    </header>
  )
}
