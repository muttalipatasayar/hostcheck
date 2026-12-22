import { useState } from 'react'
import { Printer, Copy, Check, X, FileText } from 'lucide-react'
import toast from 'react-hot-toast'
import { saydam } from '../lib/renk'
import { useHotkeys } from '../hooks/useHotkeys'
import { musteriMetni } from '../lib/musteriRaporu'

// Müşteriye gidecek çıktı.
//
// Panelin varlık sebebi müşteri sitesini teşhis edip MÜŞTERİYE ANLATMAK'tı,
// ama bulgular 13 sekmeye dağılmış hâlde kalıyordu; teknisyen elle kopyalıyordu.
// Bu bileşen aynı veriden iki çıktı üretir:
//   • yazdırılabilir/PDF sayfa (tarayıcının kendi yazdır işlevi — yeni bağımlılık yok)
//   • panoya kopyalanabilir düz Türkçe metin (destek talebine yapıştırmak için)

const DURUM_METIN = {
  healthy: 'Sorun yok',
  warning: 'İyileştirilmeli',
  error:   'Sorunlu',
  // Genel Bakış'ta `info` = kontrol edilemedi; müşteriye "Bilgi" yanıltıcıydı
  info:    'Doğrulanamadı',
}
const DURUM_ISARET = { healthy: '●', warning: '■', error: '▲', info: '·' }
const DURUM_RENK = { healthy: 'var(--on-success-container)', warning: 'var(--warning)', error: 'var(--error-strong)', info: 'var(--on-surface-variant)' }

export default function MusteriRaporu({ veri, hiz, onKapat }) {
  const [kopyalandi, setKopyalandi] = useState(false)
  // Esc kapatır — paneldeki diğer katmanlar (palet, araç menüsü, Hazır Yanıtlar
  // modalı) gibi. Hotkey yığınının tepesinde olduğu için Esc alttakine düşmez.
  useHotkeys({ escape: () => onKapat?.() })
  if (!veri) return null

  const tarih = new Date().toLocaleString('tr-TR')
  const metin = musteriMetni(veri)

  const kopyala = async () => {
    try {
      await navigator.clipboard.writeText(metin)
      setKopyalandi(true)
      toast.success('Müşteri metni kopyalandı')
      setTimeout(() => setKopyalandi(false), 2000)
    } catch {
      toast.error('Panoya erişilemedi — metni elle seçip kopyalayın')
    }
  }

  return (
    <div className="fixed inset-0 z-50 overflow-y-auto rapor-katman"
         style={{ background: 'color-mix(in srgb, var(--on-surface) 32%, transparent)' }}>
      <div className="min-h-full flex items-start justify-center p-4 sm:p-8">
        <div className="w-full rapor-sayfa" style={{ maxWidth: 860, background: 'var(--surface-card)', borderRadius: 12 }}>

          {/* Araç çubuğu — yazdırmada gizlenir */}
          <div className="flex items-center justify-between px-6 py-3 yazdirma-gizle"
               style={{ borderBottom: '1px solid var(--border-card)' }}>
            <div className="flex items-center gap-2">
              <FileText className="w-4 h-4" style={{ color: 'var(--primary)' }} />
              <p className="text-body-sm font-medium" style={{ color: 'var(--on-surface)' }}>Müşteri Raporu</p>
            </div>
            <div className="flex items-center gap-2">
              <button onClick={kopyala} className="btn-ghost text-label-md">
                {kopyalandi ? <><Check className="w-3.5 h-3.5" style={{ color: 'var(--on-success-container)' }} /> Kopyalandı</>
                            : <><Copy className="w-3.5 h-3.5" /> Müşteri metnini kopyala</>}
              </button>
              <button onClick={() => window.print()} className="btn-primary text-label-md py-1.5 px-3">
                <Printer className="w-3.5 h-3.5" /> Yazdır / PDF
              </button>
              <button onClick={onKapat} aria-label="Raporu kapat" className="btn-ghost p-1.5">
                <X className="w-4 h-4" />
              </button>
            </div>
          </div>

          {/* Rapor gövdesi */}
          <div className="px-8 py-7">
            <div className="flex items-start justify-between gap-4 mb-6"
                 style={{ borderBottom: '2px solid var(--outline)', paddingBottom: 14 }}>
              <div>
                <h1 className="font-semibold" style={{ fontSize: 22, color: 'var(--on-surface)', letterSpacing: '-0.01em' }}>
                  Teknik Kontrol Raporu
                </h1>
                <p className="text-body-sm font-mono mt-1" style={{ color: 'var(--primary)' }}>{veri.domain}</p>
              </div>
              <div className="text-right">
                <p className="text-label-md" style={{ color: 'var(--on-surface-variant)' }}>{tarih}</p>
                <p className="text-label-sm mt-0.5" style={{ color: 'var(--on-surface-variant)' }}>HostCheck Destek Paneli</p>
              </div>
            </div>

            <div className="mb-6 px-4 py-3 rounded-card"
                 style={{ background: saydam(DURUM_RENK[veri.genel_durum], 7),
                          borderLeft: `3px solid ${DURUM_RENK[veri.genel_durum]}` }}>
              <p className="text-body-sm font-medium" style={{ color: 'var(--on-surface)' }}>
                <span style={{ color: DURUM_RENK[veri.genel_durum] }}>
                  {DURUM_ISARET[veri.genel_durum]}
                </span>{' '}
                {veri.ozet}
              </p>
            </div>

            <table className="w-full" style={{ borderCollapse: 'collapse' }}>
              <thead>
                <tr style={{ borderBottom: '1px solid var(--border-card)' }}>
                  <th className="text-left text-label-sm font-medium uppercase tracking-wider py-2"
                      style={{ color: 'var(--on-surface-variant)' }}>Kontrol</th>
                  <th className="text-left text-label-sm font-medium uppercase tracking-wider py-2"
                      style={{ color: 'var(--on-surface-variant)' }}>Durum</th>
                  <th className="text-left text-label-sm font-medium uppercase tracking-wider py-2"
                      style={{ color: 'var(--on-surface-variant)' }}>Bulgu</th>
                </tr>
              </thead>
              <tbody>
                {veri.kartlar.map(k => (
                  <tr key={k.id} style={{ borderBottom: '1px solid var(--border-card)' }}>
                    <td className="py-2.5 text-body-sm font-medium" style={{ color: 'var(--on-surface)', width: 150 }}>
                      {k.baslik}
                    </td>
                    <td className="py-2.5 text-body-sm" style={{ width: 140 }}>
                      <span style={{ color: DURUM_RENK[k.durum] }}>{DURUM_ISARET[k.durum]}</span>{' '}
                      <span style={{ color: DURUM_RENK[k.durum] }}>{DURUM_METIN[k.durum]}</span>
                    </td>
                    <td className="py-2.5 text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>
                      {k.deger}{k.detay ? <span style={{ color: 'var(--on-surface-variant)' }}> — {k.detay}</span> : null}
                    </td>
                  </tr>
                ))}
                {hiz && (
                  <tr style={{ borderBottom: '1px solid var(--border-card)' }}>
                    <td className="py-2.5 text-body-sm font-medium" style={{ color: 'var(--on-surface)' }}>Site Hızı</td>
                    <td className="py-2.5 text-body-sm">
                      <span style={{ color: DURUM_RENK[hiz.durum] }}>{DURUM_ISARET[hiz.durum]}</span>{' '}
                      <span style={{ color: DURUM_RENK[hiz.durum] }}>{DURUM_METIN[hiz.durum]}</span>
                    </td>
                    <td className="py-2.5 text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>
                      Mobil skor {hiz.skor}/100
                    </td>
                  </tr>
                )}
              </tbody>
            </table>

            {veri.alt_alan_mi && (
              <p className="text-label-sm mt-4" style={{ color: 'var(--on-surface-variant)' }}>
                Not: Kayıt bilgileri ve e-posta politikası <strong>{veri.kayit_alan_adi}</strong> üzerinden;
                sertifika ve erişim kontrolleri <strong>{veri.domain}</strong> üzerinden yapılmıştır.
              </p>
            )}

            {/* Müşteriye gidecek metin — yazdırmada da görünür */}
            <div className="mt-7 pt-5" style={{ borderTop: '1px solid var(--border-card)' }}>
              <p className="text-label-sm font-medium uppercase tracking-wider mb-2.5"
                 style={{ color: 'var(--on-surface-variant)' }}>Müşteriye Gönderilecek Metin</p>
              <pre className="text-body-sm whitespace-pre-wrap"
                   style={{ color: 'var(--on-surface-variant)', lineHeight: 1.7, fontFamily: 'inherit', margin: 0 }}>
{metin}
              </pre>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
