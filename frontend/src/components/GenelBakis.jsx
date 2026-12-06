import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import axios from 'axios'
import { useTarget, useCommittedTarget } from '../context/TargetContext'
import { apiHataMesaji } from '../lib/apiHata'
import { genelBakisModeli, siteBaglantisi } from '../lib/genelBakis'
import { getTool } from '../lib/tools'
import Ikon from './ui/Ikon'
import DurumRozeti from './ui/DurumRozeti'
import MusteriRaporu from './MusteriRaporu'

// Alan adı merkezli açılış ekranı — HostCheck Tonal "Genel Bakış".
//
// Panel araç merkezliydi: "example.com sorunlu" diyen bir çağrıda teknisyen
// sekiz sekmeyi tek tek geziyordu. Bu ekran tek Enter ile ucuz kontrollerin
// hepsini paralel çalıştırır (backend'de ~1.5 sn) ve "önce şu araca bak" der.
//
// Dikey sıra tasarımın "önce sorun" ilkesidir ve bozulmaz:
//   başlık → ResultSummary → AlertBanner → CheckCard ızgarası → Panel'ler
// Kontrol çalışmadan önce ResultSummary'den aşağısının yerinde EmptyState durur.
//
// Site hızı bilerek burada ölçülmüyor: 30-60 sn sürüyor ve tarayıcı başlatıyor.
// Panel yalnızca cihaz seçtirip Site Hızı aracını başlatır.

const CIHAZLAR = [
  { id: 'ikisi',    ad: 'Her ikisi', stratejiler: ['mobile', 'desktop'] },
  { id: 'mobil',    ad: 'Mobil',     stratejiler: ['mobile'] },
  { id: 'masaustu', ad: 'Masaüstü',  stratejiler: ['desktop'] },
]

// "Sunucu ve destek araçları" paneli (ToolChip README'deki sıra)
const DESTEK_ARACLARI = ['ssh-access', 'rdp-access', 'ftp', 'ip-lookup', 'dns-propagation', 'hazir-yanitlar']

export default function GenelBakis({ onNavigate }) {
  const [durum, setDurum] = useState('bos')          // bos | yukleniyor | sonuc | hata
  const [veri, setVeri] = useState(null)
  const [hata, setHata] = useState(null)
  const [raporAcik, setRaporAcik] = useState(false)
  const [cihaz, setCihaz] = useState('ikisi')
  const { setMesgul, setPendingIntent } = useTarget()

  // Yarış koruması: art arda iki hedef girilirse ilk isteğin GEÇ gelen yanıtı
  // ikincisinin sonucunu ezmesin. Her istek bir kimlik alır; yalnızca son
  // isteğin yanıtı ekrana yazılır. (AbortController yerine kimlik: StrictMode'un
  // geliştirmedeki sahte unmount'u isteği iptal edip ekranı "yükleniyor"da
  // bırakıyordu.)
  const sonIstekRef = useRef(0)
  const canliRef = useRef(true)
  const sonHedefRef = useRef('')

  useEffect(() => {
    canliRef.current = true
    return () => {
      canliRef.current = false
      setMesgul(false)
    }
  }, [setMesgul])

  const run = useCallback(async (hedef) => {
    const kimlik = ++sonIstekRef.current
    sonHedefRef.current = hedef
    setDurum('yukleniyor')
    setHata(null)
    setMesgul(true)
    try {
      const r = await axios.post('/api/genel-bakis/', { domain: hedef }, { timeout: 60000 })
      if (!canliRef.current || kimlik !== sonIstekRef.current) return
      setVeri(r.data)
      setDurum('sonuc')
    } catch (err) {
      if (!canliRef.current || kimlik !== sonIstekRef.current) return
      setHata(apiHataMesaji(err, 'Genel bakış alınamadı'))
      setDurum('hata')
    } finally {
      if (canliRef.current && kimlik === sonIstekRef.current) setMesgul(false)
    }
  }, [setMesgul])

  // autoRun:true — kontroller ucuz (~1.5 sn, tarayıcı başlatmıyor) ve pano
  // açılış ekranı; hedef zaten commit edilmişse kendiliğinden çalışsın.
  useCommittedTarget(run, { autoRun: true })

  const model = useMemo(() => (veri ? genelBakisModeli(veri) : null), [veri])
  const sonuc = durum === 'sonuc' && model

  const hiziOlc = () => {
    const secim = CIHAZLAR.find(c => c.id === cihaz) || CIHAZLAR[0]
    setPendingIntent('site-speed', { baslat: true, domain: model.domain, stratejiler: secim.stratejiler })
    onNavigate?.('site-speed')
  }

  return (
    <div className="hc-page">
      <div className="hc-col hc-page__stack">
        <div>
          <h1 className="hc-page__title">Genel Bakış</h1>
          <p className="hc-page__desc">Bir alan adının tüm sağlık başlıklarını tek seferde görün.</p>
        </div>

        {durum === 'yukleniyor' && <Iskelet />}
        {sonuc && <SonucOzeti model={model} onRapor={() => setRaporAcik(true)} />}

        {/* Kalıcı canlı bölge: kontrol bitince ekran okuyucu özeti ve varsa
            en öncelikli sorunu duyurur. Bant her kontrolde yeniden doğduğu
            için role="status" bandın kendisinde değil, hep var olan bu kapta —
            sonradan eklenen bir canlı bölge güvenilir biçimde duyurulmuyor. */}
        <div className="hc-canli" role="status">
          {durum === 'yukleniyor' && <span>Kontrol ediliyor…</span>}
          {sonuc && <span className="hc-visually-hidden">Kontrol tamamlandı. {model.ozetMetni}</span>}
          {sonuc && model.sorun && <OnceBurayaBak sorun={model.sorun} onAc={onNavigate} />}
          {durum === 'hata' && (
            <HataBandi mesaj={hata} onTekrar={() => sonHedefRef.current && run(sonHedefRef.current)} />
          )}
        </div>

        {sonuc && (
          <>
            <section className="hc-grid hc-gb-izgara" aria-label="Kontrol sonuçları">
              {model.kartlar.map(m => <KontrolKarti key={m.key} m={m} onAc={onNavigate} />)}
            </section>

            <ul className="hc-list hc-gb-liste" aria-label="Kontrol sonuçları">
              {model.kartlar.map(m => <KontrolSatiri key={m.key} m={m} onAc={onNavigate} />)}
            </ul>

            <section className="hc-panel" aria-labelledby="gb-hiz">
              <div className="hc-panel__body">
                <h2 className="hc-panel__title" id="gb-hiz">Site hızını da ölçün</h2>
                <p className="hc-panel__text">
                  Gerçek tarayıcıyla mobil + masaüstü ölçüm. 30–60 saniye sürdüğü için ayrı çalışır.
                </p>
              </div>
              <div className="hc-panel__actions">
                <div role="group" aria-label="Ölçüm cihazı" className="hc-seg">
                  {CIHAZLAR.map(c => (
                    <button
                      key={c.id}
                      type="button"
                      className="hc-seg__btn"
                      aria-pressed={cihaz === c.id}
                      onClick={() => setCihaz(c.id)}
                    >
                      {c.ad}
                    </button>
                  ))}
                </div>
                <button type="button" className="hc-btn hc-btn--filled hc-btn--lg" onClick={hiziOlc}>
                  Ölçümü başlat
                </button>
              </div>
            </section>

            <section className="hc-panel hc-panel--card" aria-labelledby="gb-araclar">
              <div className="hc-panel__body">
                <h2 className="hc-panel__title" id="gb-araclar">Sunucu ve destek araçları</h2>
                <p className="hc-panel__text">Sunucuya bağlanın, IP'yi sorgulayın ya da müşteriye hazır yanıt gönderin.</p>
              </div>
              <div className="hc-chips">
                {DESTEK_ARACLARI.map(id => (
                  <button key={id} type="button" className="hc-chip-link" onClick={() => onNavigate?.(id)}>
                    {getTool(id)?.label}
                  </button>
                ))}
              </div>
            </section>
          </>
        )}

        {(durum === 'bos' || (durum === 'hata' && !veri)) && (
          <div className="hc-empty">
            <span className="hc-empty__icon"><Ikon ad="overview" /></span>
            <h2 className="hc-empty__title">Alan adı girin</h2>
            <p className="hc-empty__text">
              Alan adı, SSL, DNS, HTTP erişimi, e-posta kayıtları ve kara liste durumu tek seferde kontrol edilir.
            </p>
          </div>
        )}
      </div>

      {raporAcik && veri && (
        <MusteriRaporu veri={veri} onKapat={() => setRaporAcik(false)} />
      )}
    </div>
  )
}

// ── ResultSummary ────────────────────────────────────────────────────────
function SonucOzeti({ model, onRapor }) {
  const site = siteBaglantisi(model.domain)
  return (
    <section className="hc-summary" aria-labelledby="gb-alan">
      <div className="hc-ring" style={{ '--value': model.halka }} role="img" aria-label={model.halkaEtiketi}>
        <div className="hc-ring__inner">
          <span className="hc-ring__value">{model.saglikli}/{model.toplam}</span>
          <span className="hc-ring__label">sağlıklı</span>
        </div>
      </div>
      <div className="hc-summary__body">
        <span className="hc-summary__meta">
          Son kontrol · {model.toplam} başlık
          {model.sureMs != null && <> · <span className="hc-birim">{model.sureMs} ms</span></>}
        </span>
        <h2 className="hc-summary__domain" id="gb-alan">{model.domain}</h2>
        <p className="hc-summary__text">
          {model.ozet.map((p, i) => (p.tip === 'vurgu' ? <strong key={i}>{p.metin}</strong> : p.metin))}
        </p>
        {model.altAlanMi && (
          <p className="hc-summary__not">
            Kayıt ve e-posta bilgileri {model.kayitAlanAdi} üzerinden, sertifika ve erişim {model.domain} üzerinden kontrol edildi.
          </p>
        )}
      </div>
      <div className="hc-summary__actions">
        <button type="button" className="hc-btn hc-btn--filled hc-btn--lg" onClick={onRapor}>
          <Ikon ad="report" kucuk />
          Müşteri Raporu
        </button>
        {site && (
          <a className="hc-btn hc-btn--outlined hc-btn--lg" href={site} target="_blank" rel="noopener noreferrer">
            <Ikon ad="external" kucuk />
            Siteyi aç
            <span className="hc-visually-hidden"> (yeni sekmede)</span>
          </a>
        )}
      </div>
    </section>
  )
}

// ── AlertBanner ──────────────────────────────────────────────────────────
function OnceBurayaBak({ sorun, onAc }) {
  const uyari = sorun.tur === 'warning'
  return (
    <section className={`hc-alert${uyari ? ' hc-alert--warning' : ''}`} aria-labelledby="gb-sorun">
      <span className="hc-alert__icon"><Ikon ad="alert" /></span>
      <div className="hc-alert__body">
        <span className="hc-alert__eyebrow">{uyari ? 'Dikkat' : 'Önce buraya bak'}</span>
        <span className="hc-alert__title" id="gb-sorun">{sorun.baslik}</span>
        {sorun.metin && <span className="hc-alert__text">{sorun.metin}</span>}
      </div>
      {sorun.arac && (
        <button
          type="button"
          className={`hc-btn ${uyari ? 'hc-btn--filled' : 'hc-btn--danger'} hc-btn--lg`}
          onClick={() => onAc?.(sorun.arac)}
        >
          {sorun.dugme}
          <Ikon ad="arrow-right" kucuk />
        </button>
      )}
    </section>
  )
}

// Kontrolün kendisi başarısız oldu (çözülemeyen alan adı, zaman aşımı, 429).
// Toast yerine sayfada kalır: toast üç saniyede kaybolur, teknisyen ekrana
// döndüğünde neden boş olduğunu göremezdi.
function HataBandi({ mesaj, onTekrar }) {
  return (
    <section className="hc-alert" aria-labelledby="gb-hata">
      <span className="hc-alert__icon"><Ikon ad="alert" /></span>
      <div className="hc-alert__body">
        <span className="hc-alert__eyebrow">Kontrol tamamlanamadı</span>
        <span className="hc-alert__title" id="gb-hata">{mesaj}</span>
        <span className="hc-alert__text">Alan adını kontrol edip yeniden deneyin.</span>
      </div>
      <button type="button" className="hc-btn hc-btn--filled hc-btn--lg" onClick={onTekrar}>
        <Ikon ad="play" kucuk />
        Yeniden dene
      </button>
    </section>
  )
}

// ── CheckCard (masaüstü / tablet) ────────────────────────────────────────
function KontrolKarti({ m, onAc }) {
  const baslikId = `gb-kart-${m.key}`
  return (
    <article className={`hc-card${m.status === 'error' ? ' hc-card--error' : ''}`} aria-labelledby={baslikId}>
      <div className="hc-card__head">
        <span className="hc-card__icon"><Ikon ad={m.icon} /></span>
        <h3 className="hc-card__title" id={baslikId}>{m.title}</h3>
        <DurumRozeti tur={m.tur} kelime={m.statusLabel} />
      </div>
      <div className="hc-card__value">{m.value}</div>
      {m.detail && <p className="hc-card__detail">{m.detail}</p>}
      {m.tool && (
        <button type="button" className="hc-card__link" onClick={() => onAc?.(m.tool)}>
          {m.toolName}
          <Ikon ad="arrow-right" kucuk />
        </button>
      )}
    </article>
  )
}

// ── CheckListItem (mobil) — satırın tamamı ilgili araca gider ─────────────
function KontrolSatiri({ m, onAc }) {
  const icerik = (
    <>
      <span className="hc-list__icon"><Ikon ad={m.icon} kucuk /></span>
      <span className="hc-list__text">
        <span className="hc-list__title">{m.title}</span>
        <span className="hc-list__detail">{m.value}</span>
      </span>
      <DurumRozeti tur={m.tur} kelime={m.statusLabel} kucuk />
    </>
  )
  const sinif = `hc-list__item${m.status === 'error' ? ' hc-list__item--error' : ''}`
  return (
    <li>
      {m.tool ? (
        <button type="button" className={sinif} onClick={() => onAc?.(m.tool)}>
          {icerik}
          <span className="hc-visually-hidden">, {m.toolName} aracını aç</span>
        </button>
      ) : (
        <div className={sinif}>{icerik}</div>
      )}
    </li>
  )
}

// ── Yükleniyor: kartların yerinde aynı ölçüde iskelet ────────────────────
function Iskelet() {
  return (
    <div className="hc-page__stack" aria-hidden="true">
      <div className="hc-iskelet hc-iskelet--ozet" />
      <div className="hc-grid hc-grid--iskelet">
        {[1, 2, 3, 4, 5, 6].map(i => <div key={i} className="hc-iskelet hc-iskelet--kart" />)}
      </div>
    </div>
  )
}
