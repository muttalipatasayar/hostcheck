import { useState } from 'react'
import {
  Search, Globe, Building2, Network, MapPin, Clock,
  Loader2, X, Server, Smartphone, ShieldAlert, Wifi,
  ExternalLink, Copy, Check, Info,
} from 'lucide-react'
import toast from 'react-hot-toast'
import axios from 'axios'
import { useSonIstek } from '../lib/sonIstek'
import { useTarget, useCommittedTarget } from '../context/TargetContext'
import { apiHataMesaji } from '../lib/apiHata'

// ISO 3166-1 alpha-2 → bayrak emoji
const flagEmoji = (code) => {
  if (!code || code.length !== 2) return '🌐'
  return code.toUpperCase().replace(/./g, c =>
    String.fromCodePoint(c.charCodeAt(0) + 0x1F1A5)
  )
}

function CopyBtn({ text }) {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    await navigator.clipboard.writeText(text)
    setCopied(true)
    toast.success('Kopyalandı')
    setTimeout(() => setCopied(false), 2000)
  }
  return (
    <button
      onClick={copy}
      className="p-1 rounded opacity-50 hover:opacity-100 transition-opacity"
      style={{ color: 'var(--primary)' }}
      title="Kopyala"
    >
      {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
    </button>
  )
}

function InfoRow({ icon: Icon, label, value, mono, copy, color }) {
  if (!value) return null
  return (
    <div className="flex items-start gap-3 py-2.5" style={{ borderBottom: '1px solid var(--border-card)' }}>
      <div
        className="w-7 h-7 rounded flex items-center justify-center flex-shrink-0 mt-0.5"
        style={{ background: 'var(--secondary-container)' }}
      >
        <Icon className="w-3.5 h-3.5" style={{ color: 'var(--on-surface-variant)' }} />
      </div>
      <div className="flex-1 min-w-0">
        <p className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>{label}</p>
        <p
          className={`text-body-sm font-medium mt-0.5 ${mono ? 'font-mono' : ''}`}
          style={{ color: color || 'var(--on-surface)', wordBreak: 'break-all' }}
        >
          {value}
        </p>
      </div>
      {copy && <CopyBtn text={value} />}
    </div>
  )
}

const NETWORK_TAGS = [
  {
    key: 'is_hosting',
    label: 'Datacenter / Hosting',
    icon: Server,
    color: 'var(--primary)',
    bg: 'var(--secondary-container)',
    border: 'var(--outline-variant)',
    desc: 'Bu IP bir veri merkezi veya hosting firmasına ait',
  },
  {
    key: 'is_proxy',
    label: 'VPN / Proxy',
    icon: ShieldAlert,
    color: 'var(--warning)',
    bg: 'var(--warning-container)',
    border: 'var(--warning)',
    desc: 'Bu IP VPN, proxy veya Tor çıkış noktası olarak işaretlenmiş',
  },
  {
    key: 'is_mobile',
    label: 'Mobil Ağ',
    icon: Smartphone,
    color: 'var(--on-success-container)',
    bg: 'var(--success-container)',
    border: 'var(--success)',
    desc: 'Bu IP mobil operatör ağına ait',
  },
]

export default function IPLookup() {
  const [loading, setLoading] = useState(false)
  const yeniIstek = useSonIstek()
  const [result, setResult]   = useState(null)
  const [error, setError]     = useState('')
  const { target, setTarget, commitTarget } = useTarget()

  const lookup = async (value) => {
    const q = value.trim()
    if (!q) return
    const guncel = yeniIstek()
    setLoading(true)
    setError('')
    setResult(null)
    try {
      const res = await axios.get('/api/ip/lookup', { params: { q } })
      if (guncel()) setResult(res.data)
    } catch (err) {
      if (!guncel()) return
      setError(apiHataMesaji(err, 'Sorgulama başarısız'))
    } finally {
      if (guncel()) setLoading(false)
    }
  }

  // autoRun:true — ucuz/idempotent; commit edilmiş hedefle sekmeye gelindiğinde
  // kendiliğinden de çalışır
  useCommittedTarget(lookup, { autoRun: true })

  const mapsUrl = result?.lat && result?.lon
    ? `https://www.google.com/maps?q=${result.lat},${result.lon}`
    : null

  return (
    <div className="flex flex-col h-full overflow-y-auto">

      {/* ── Header ─────────────────────────────────────────────────────────── */}
      <div className="px-8 pt-8 pb-6">
        <div className="flex items-center gap-3 mb-1">
          <div
            className="w-8 h-8 rounded-btn flex items-center justify-center"
            style={{ background: 'var(--secondary-container)' }}
          >
            <Globe className="w-4 h-4" style={{ color: 'var(--on-success-container)' }} />
          </div>
          <h1 className="text-headline-md font-semibold" style={{ color: 'var(--on-surface)', letterSpacing: '-0.01em' }}>
            IP Sorgulama
          </h1>
        </div>
        <p className="text-body-md" style={{ color: 'var(--on-surface-variant)' }}>
          IP adresi veya alan adı sorgula — firma, ülke, ASN ve ağ türü bilgisi
        </p>
      </div>

      {/* ── Çalıştır — hedef üstteki çubuktan gelir ───────────────────────── */}
      <div className="px-8 pb-6">
        <div className="flex items-center gap-3">
          <button
            onClick={commitTarget}
            disabled={loading || !target.trim()}
            className="btn-primary flex-shrink-0 flex items-center gap-2"
            style={{ background: loading ? undefined : 'var(--primary)' }}
          >
            {loading
              ? <><Loader2 className="w-4 h-4 animate-spin" /> Sorgulanıyor…</>
              : <><Search className="w-4 h-4" /> {target.trim() ? `${target.trim()} sorgula` : 'Sorgula'}</>
            }
          </button>
          {!target.trim() && (
            <p className="text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>
              Üstteki hedef çubuğuna IP adresi veya alan adı yazın.
            </p>
          )}
        </div>
      </div>

      {/* ── Error ──────────────────────────────────────────────────────────── */}
      {error && (
        <div className="px-8 pb-4">
          <div
            className="rounded-btn px-4 py-3 flex items-center gap-2 text-body-sm"
            style={{ background: 'var(--error-row)', color: 'var(--error-strong)', border: '1px solid var(--error-border)' }}
          >
            <X className="w-4 h-4 flex-shrink-0" />
            {error}
          </div>
        </div>
      )}

      {/* ── Skeleton ───────────────────────────────────────────────────────── */}
      {loading && (
        <div className="px-8">
          <div className="rounded-card overflow-hidden animate-pulse" style={{ background: 'var(--surface-card)' }}>
            <div className="px-6 py-5 flex items-center gap-4"
              style={{ borderBottom: '1px solid var(--border-card)' }}>
              <div className="w-16 h-16 rounded-card" style={{ background: 'var(--surface-container)' }} />
              <div className="flex flex-col gap-2 flex-1">
                <div className="h-5 w-40 rounded" style={{ background: 'var(--surface-container)' }} />
                <div className="h-4 w-28 rounded" style={{ background: 'var(--surface-container)' }} />
              </div>
            </div>
            {[1,2,3,4,5].map(i => (
              <div key={i} className="flex items-center gap-3 px-6 py-3"
                style={{ borderBottom: '1px solid var(--border-card)' }}>
                <div className="w-7 h-7 rounded" style={{ background: 'var(--surface-container)' }} />
                <div className="flex flex-col gap-1.5 flex-1">
                  <div className="h-3 w-24 rounded" style={{ background: 'var(--surface-container)' }} />
                  <div className="h-4 w-52 rounded" style={{ background: 'var(--surface-container)' }} />
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* ── Result ─────────────────────────────────────────────────────────── */}
      {result && !loading && (
        <div className="px-8 pb-10 flex flex-col gap-4">

          {/* ── Hero card ── */}
          <div
            className="rounded-card overflow-hidden"
            style={{ background: 'var(--surface-card)', border: '1px solid var(--border-card)' }}
          >
            {/* Top bar */}
            <div
              className="px-6 py-5 flex items-center gap-5 flex-wrap"
              style={{ background: 'var(--surface-container-low)', borderBottom: '1px solid var(--border-card)' }}
            >
              {/* Flag + country */}
              <div
                className="w-16 h-16 rounded-card flex items-center justify-center flex-shrink-0 text-4xl select-none"
                style={{ background: 'var(--surface)' }}
                title={result.country || ''}
              >
                {flagEmoji(result.country_code)}
              </div>

              <div className="flex-1 min-w-0">
                {/* IP address */}
                <div className="flex items-center gap-2 mb-1">
                  <p className="text-title-md font-mono font-semibold" style={{ color: 'var(--on-success-container)' }}>
                    {result.query}
                  </p>
                  <CopyBtn text={result.query} />
                </div>
                {/* Country */}
                <p className="text-body-md font-medium" style={{ color: 'var(--on-surface)' }}>
                  {result.country || '—'}
                  {result.city && (
                    <span style={{ color: 'var(--on-surface-variant)' }}> · {result.city}{result.region ? `, ${result.region}` : ''}</span>
                  )}
                </p>
              </div>

              {/* Map link */}
              {mapsUrl && (
                <a
                  href={mapsUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="btn-ghost flex items-center gap-1.5 text-body-sm flex-shrink-0"
                >
                  <MapPin className="w-3.5 h-3.5" />
                  Haritada Gör
                  <ExternalLink className="w-3 h-3" />
                </a>
              )}
            </div>

            {/* Details grid */}
            <div className="px-6 py-1">
              <InfoRow
                icon={Building2}
                label="ISP / Servis Sağlayıcı"
                value={result.isp}
                copy
              />
              <InfoRow
                icon={Building2}
                label="Kuruluş (Organization)"
                value={result.org !== result.isp ? result.org : null}
                copy
              />
              <InfoRow
                icon={Network}
                label="ASN"
                value={result.asn ? `${result.asn}${result.asn_name ? '  —  ' + result.asn_name : ''}` : null}
                mono
                color="var(--primary)"
              />
              <InfoRow
                icon={MapPin}
                label="Konum"
                value={[result.city, result.region, result.country].filter(Boolean).join(', ') || null}
              />
              <InfoRow
                icon={Clock}
                label="Saat Dilimi"
                value={result.timezone}
                mono
              />
              {result.lat && result.lon && (
                <InfoRow
                  icon={MapPin}
                  label="Koordinat"
                  value={`${result.lat?.toFixed(4)}, ${result.lon?.toFixed(4)}`}
                  mono
                  color="var(--on-surface-variant)"
                />
              )}
            </div>
          </div>

          {/* ── Network type tags ── */}
          {(result.is_hosting || result.is_proxy || result.is_mobile) && (
            <div>
              <p
                className="text-label-sm font-medium uppercase tracking-wider mb-2.5"
                style={{ color: 'var(--on-surface-variant)' }}
              >
                Ağ Özellikleri
              </p>
              <div className="flex flex-wrap gap-3">
                {NETWORK_TAGS.filter(t => result[t.key]).map(t => (
                  <div
                    key={t.key}
                    className="flex items-start gap-3 px-4 py-3 rounded-card flex-1 min-w-52"
                    style={{
                      background: t.bg,
                      border: `1px solid ${t.border}`,
                    }}
                  >
                    <div
                      className="w-8 h-8 rounded-btn flex items-center justify-center flex-shrink-0 mt-0.5"
                      style={{ background: `${t.bg}` }}
                    >
                      <t.icon className="w-4 h-4" style={{ color: t.color }} />
                    </div>
                    <div>
                      <p className="text-body-sm font-semibold" style={{ color: t.color }}>
                        {t.label}
                      </p>
                      <p className="text-label-sm mt-0.5" style={{ color: 'var(--on-surface-variant)' }}>
                        {t.desc}
                      </p>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* ── Normal IP note ── */}
          {!result.is_hosting && !result.is_proxy && !result.is_mobile && (
            <div
              className="flex items-center gap-2.5 px-4 py-3 rounded-btn text-body-sm"
              style={{ background: 'var(--success-container)', border: '1px solid var(--success)' }}
            >
              <Wifi className="w-4 h-4 flex-shrink-0" style={{ color: 'var(--on-success-container)' }} />
              <p style={{ color: 'var(--on-surface-variant)' }}>
                Standart ev/ofis bağlantısı — VPN, proxy veya datacenter değil
              </p>
            </div>
          )}

          {/* Source note */}
          <p className="text-label-sm flex items-center gap-1.5" style={{ color: 'var(--on-surface-variant)' }}>
            <Info className="w-3 h-3" />
            Veri kaynağı: ip-api.com
          </p>
        </div>
      )}

      {/* ── Empty state ────────────────────────────────────────────────────── */}
      {!result && !loading && !error && (
        <div className="flex-1 flex flex-col items-center justify-center pb-20">
          <div
            className="w-16 h-16 rounded-2xl flex items-center justify-center mb-4"
            style={{ background: 'var(--success-container)' }}
          >
            <Globe className="w-7 h-7 opacity-30" style={{ color: 'var(--on-success-container)' }} />
          </div>
          <p className="text-title-md font-medium mb-1" style={{ color: 'var(--on-surface-variant)' }}>
            IP adresi veya alan adı girin
          </p>
          <p className="text-body-md text-center max-w-xs" style={{ color: 'var(--on-surface-variant)' }}>
            Firma, ülke, şehir, ASN ve ağ türü bilgisi görüntülenir
          </p>
          {/* Quick examples */}
          <div className="flex flex-wrap gap-2 mt-5 justify-center">
            {['8.8.8.8', '1.1.1.1', '208.67.222.222'].map(ip => (
              <button
                key={ip}
                onClick={() => { setTarget(ip); commitTarget() }}
                className="text-label-sm font-mono px-3 py-1.5 rounded-btn transition-colors"
                style={{ background: 'var(--surface-card)', color: 'var(--on-surface-variant)', border: '1px solid var(--border-card)' }}
              >
                {ip}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
