import { useState, useRef, useEffect } from 'react'
import {
  Shield, FileKey, FilePlus2,
  Download, Upload, Plus, X, CheckCircle2, XCircle,
  AlertTriangle, ChevronDown, ChevronUp, Loader2, Info,
  Search, Calendar, Clock, Building2, Globe, Lock, LockOpen,
  ShieldCheck, ShieldAlert, ShieldX, BadgeCheck, Star,
} from 'lucide-react'
import toast from 'react-hot-toast'
import axios from 'axios'
import { useSonIstek } from '../lib/sonIstek'
import { SSL_TABS } from '../lib/sslTabs'
import CopyButton from './CopyButton'
import SSLChainCheck from './SSLChainCheck'
import { useTarget, useCommittedTarget } from '../context/TargetContext'
import { apiHataMesaji } from '../lib/apiHata'
import { saydam } from '../lib/renk'

// ── Yardımcı ─────────────────────────────────────────────────────────────────

const TR_MAP = { ğ:'g',Ğ:'G',ü:'u',Ü:'U',ş:'s',Ş:'S',ı:'i',İ:'I',ö:'o',Ö:'O',ç:'c',Ç:'C' }
const sanitizeTR = (s) => s.split('').map(c => TR_MAP[c] || c).join('')
const hasTR = (s) => Object.keys(TR_MAP).some(c => s.includes(c))

function PemBox({ label, value, onChange, placeholder, readOnly = false, rows = 8 }) {
  const fileRef = useRef()
  const loadFile = (e) => {
    const file = e.target.files[0]
    if (!file) return
    const reader = new FileReader()
    reader.onload = (ev) => onChange(ev.target.result)
    reader.readAsText(file)
    e.target.value = ''
  }
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-center justify-between">
        <label className="text-label-md font-medium" style={{ color: 'var(--on-surface-variant)' }}>{label}</label>
        <div className="flex items-center gap-1">
          {value && <CopyButton text={value} />}
          {!readOnly && (
            <>
              <input ref={fileRef} type="file" className="hidden" onChange={loadFile} />
              <button onClick={() => fileRef.current.click()} className="btn-ghost text-label-md py-1 px-2">
                <Upload className="w-3.5 h-3.5" /> Dosya Yükle
              </button>
            </>
          )}
        </div>
      </div>
      <textarea
        rows={rows}
        value={value}
        onChange={readOnly ? undefined : (e) => onChange(e.target.value)}
        readOnly={readOnly}
        placeholder={placeholder}
        className="w-full rounded-card px-4 py-3 font-mono text-xs outline-none resize-y"
        style={{
          background: 'var(--surface-container)',
          color: readOnly ? 'var(--on-surface-variant)' : 'var(--on-surface)',
          border: '1px solid var(--border-card)',
          lineHeight: '1.6',
        }}
      />
    </div>
  )
}

function Field({ label, value, highlight }) {
  if (!value) return null
  return (
    <div className="flex flex-col gap-0.5">
      <p className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>{label}</p>
      <p className="text-body-sm font-mono" style={{ color: highlight || 'var(--on-surface)' }}>{value}</p>
    </div>
  )
}

// ── Tab 0: SSL Sorgula ────────────────────────────────────────────────────────

const CERT_TYPE_META = {
  EV: {
    label: 'EV',
    full: 'Extended Validation',
    color: 'var(--on-success-container)',
    bg: 'var(--success-container)',
    desc: 'En yüksek güven seviyesi. Kurum kimliği doğrulanmış.',
  },
  OV: {
    label: 'OV',
    full: 'Organization Validated',
    color: 'var(--primary)',
    bg: 'var(--secondary-container)',
    desc: 'Orta güven seviyesi. Kurum bilgileri doğrulanmış.',
  },
  DV: {
    label: 'DV',
    full: 'Domain Validated',
    color: 'var(--on-surface-variant)',
    bg: 'var(--surface-container-high)',
    desc: 'Temel güven. Yalnızca alan adı doğrulanmış.',
  },
}

function DaysGauge({ days, total }) {
  const pct   = Math.max(0, Math.min(100, (days / total) * 100))
  // Grafik (halka) rengi: durum token'ları. SVG sunum öznitelikleri var()
  // çözmediği için renkler aşağıda style ile veriliyor.
  const color = days < 30 ? 'var(--error)' : days < 60 ? 'var(--warning)' : 'var(--success)'
  // Metin için ayrı ton: --success grafikte (≥3:1) yeterli ama 13px metinde 4,2:1 kalıyordu
  const metin = days < 30 ? 'var(--error-strong)' : days < 60 ? 'var(--warning)' : 'var(--on-success-container)'
  const label = days < 0 ? 'Süresi Doldu' : `${days} gün kaldı`

  // SVG donut arc
  const R = 36, C = 44, stroke = 7
  const circ = 2 * Math.PI * R
  const dash = (pct / 100) * circ

  return (
    <div className="flex flex-col items-center gap-2">
      <div className="relative flex items-center justify-center" style={{ width: 96, height: 96 }}>
        <svg width="96" height="96" style={{ transform: 'rotate(-90deg)' }}>
          {/* track */}
          <circle cx={C} cy={C} r={R} fill="none"
            strokeWidth={stroke} style={{ stroke: 'var(--surface-container-high)' }} />
          {/* progress */}
          <circle cx={C} cy={C} r={R} fill="none"
            strokeWidth={stroke}
            strokeLinecap="round"
            strokeDasharray={`${dash} ${circ}`}
            style={{ stroke: color, transition: 'stroke-dasharray 0.6s ease' }}
          />
        </svg>
        <div className="absolute flex flex-col items-center leading-tight">
          <span className="font-bold" style={{ fontSize: 22, color: metin, lineHeight: 1 }}>
            {days < 0 ? '0' : days > 999 ? '999+' : days}
          </span>
          <span style={{ fontSize: 13, color: 'var(--on-surface-variant)' }}>gün</span>
        </div>
      </div>
      <span className="text-label-sm font-medium" style={{ color: metin }}>{label}</span>
    </div>
  )
}

function StatusBadge({ isActive, isTrusted, daysRemaining }) {
  if (!isTrusted && daysRemaining > 0) {
    return (
      <div className="flex items-center gap-2.5 px-4 py-3 rounded-btn"
        style={{ background: 'var(--warning-container)', border: '1px solid var(--warning)' }}>
        <ShieldAlert className="w-5 h-5 flex-shrink-0" style={{ color: 'var(--warning)' }} />
        <div>
          <p className="text-body-sm font-semibold" style={{ color: 'var(--warning)' }}>Güvenilir Değil</p>
          <p className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>Sertifika CA tarafından doğrulanamadı (self-signed veya hatalı zincir)</p>
        </div>
      </div>
    )
  }
  if (daysRemaining < 0) {
    return (
      <div className="flex items-center gap-2.5 px-4 py-3 rounded-btn"
        style={{ background: 'var(--error-row)', border: '1px solid var(--error-border)' }}>
        <ShieldX className="w-5 h-5 flex-shrink-0" style={{ color: 'var(--error-strong)' }} />
        <div>
          <p className="text-body-sm font-semibold" style={{ color: 'var(--error-strong)' }}>Süresi Dolmuş</p>
          <p className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>SSL sertifikası geçerlilik süresi dolmuş, yenilenmesi gerekiyor</p>
        </div>
      </div>
    )
  }
  if (isActive && daysRemaining < 30) {
    return (
      <div className="flex items-center gap-2.5 px-4 py-3 rounded-btn"
        style={{ background: 'var(--error-row)', border: '1px solid var(--error-border)' }}>
        <ShieldAlert className="w-5 h-5 flex-shrink-0" style={{ color: 'var(--error-strong)' }} />
        <div>
          <p className="text-body-sm font-semibold" style={{ color: 'var(--error-strong)' }}>Yakında Sona Eriyor</p>
          <p className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>SSL sertifikası {daysRemaining} gün içinde sona eriyor, yenilemeyi planlayın</p>
        </div>
      </div>
    )
  }
  if (isActive) {
    return (
      <div className="flex items-center gap-2.5 px-4 py-3 rounded-btn"
        style={{ background: 'var(--success-container)', border: '1px solid var(--success)' }}>
        <ShieldCheck className="w-5 h-5 flex-shrink-0" style={{ color: 'var(--on-success-container)' }} />
        <div>
          <p className="text-body-sm font-semibold" style={{ color: 'var(--on-success-container)' }}>Aktif ve Güvenilir</p>
          <p className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>SSL sertifikası geçerli, güvenilir CA tarafından imzalanmış</p>
        </div>
      </div>
    )
  }
  return null
}

function SSLChecker({ isActive }) {
  const [port,   setPort]   = useState('443')
  const [loading, setLoading] = useState(false)
  const yeniIstek = useSonIstek()
  const [result,  setResult]  = useState(null)
  const [error,   setError]   = useState('')
  const { target, commitTarget } = useTarget()

  const check = async (d) => {
    if (!d) return
    const guncel = yeniIstek()
    setLoading(true)
    setError('')
    setResult(null)
    try {
      const res = await axios.get('/api/ssl/check', {
        params: { domain: d, port: parseInt(port, 10) || 443 },
      })
      if (guncel()) setResult(res.data)
    } catch (err) {
      if (!guncel()) return
      setError(apiHataMesaji(err, 'Sorgulama başarısız'))
    } finally {
      if (guncel()) setLoading(false)
    }
  }

  // autoRun:false — SSL el sıkışması pahalı; yalnızca açık Enter/Çalıştır ile.
  // Alt sekme gizliyken (display:none) gelen commit'ler de sorgu ATMAMALI.
  useCommittedTarget((d) => { if (isActive) check(d) }, { autoRun: false })

  const typeMeta = result ? (CERT_TYPE_META[result.cert_type] || CERT_TYPE_META.DV) : null

  return (
    <div className="flex flex-col gap-5 max-w-3xl">
      {/* Sorgu kutusu — alan adı üstteki hedef çubuğundan gelir */}
      <div
        className="rounded-card p-5"
        style={{ background: 'var(--surface-card)' }}
      >
        <p className="text-label-sm font-medium mb-4" style={{ color: 'var(--on-surface-variant)' }}>
          SORGULANACAK ALAN ADI — ÜSTTEKİ HEDEF ÇUBUĞU
        </p>
        <div className="flex gap-3 flex-wrap items-center">
          <div style={{ width: 88 }}>
            <input
              type="number"
              className="input-field w-full text-center font-mono"
              placeholder="443"
              value={port}
              onChange={e => setPort(e.target.value)}
              min="1" max="65535"
              title="Port"
            />
          </div>
          <button
            onClick={commitTarget}
            disabled={loading || !target.trim()}
            className="btn-primary flex items-center gap-2 flex-shrink-0"
          >
            {loading
              ? <><Loader2 className="w-4 h-4 animate-spin" />Sorgulanıyor…</>
              : <><Search className="w-4 h-4" />{target.trim() ? `${target.trim()} sorgula` : 'Sorgula'}</>}
          </button>
          {!target.trim() && (
            <p className="text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>
              Üstteki hedef çubuğuna bir alan adı yazın.
            </p>
          )}
        </div>
      </div>

      {/* Hata */}
      {error && (
        <div
          className="rounded-btn px-4 py-3 flex items-start gap-2 text-body-sm"
          style={{ background: 'var(--error-row)', color: 'var(--error-strong)', border: '1px solid var(--error-border)' }}
        >
          <XCircle className="w-4 h-4 mt-0.5 flex-shrink-0" />
          {error}
        </div>
      )}

      {/* Sonuç */}
      {result && (
        <div
          className="rounded-card overflow-hidden"
          style={{ background: 'var(--surface-card)', border: '1px solid var(--border-card)' }}
        >
          {/* ── Üst şerit ── */}
          <div
            className="px-6 py-4 flex items-center justify-between flex-wrap gap-3"
            style={{
              background: 'var(--surface-container-low)',
              borderBottom: '1px solid var(--border-card)',
            }}
          >
            <div className="flex items-center gap-3">
              <div
                className="w-9 h-9 rounded-btn flex items-center justify-center flex-shrink-0"
                style={{
                  background: result.is_active
                    ? 'var(--success-container)'
                    : 'var(--error-row)',
                }}
              >
                {result.is_active
                  ? <Lock className="w-4 h-4" style={{ color: 'var(--on-success-container)' }} />
                  : <LockOpen className="w-4 h-4" style={{ color: 'var(--error-strong)' }} />
                }
              </div>
              <div>
                <p className="text-body-md font-semibold" style={{ color: 'var(--on-surface)' }}>
                  {result.common_name || result.domain}
                </p>
                <p className="text-label-sm font-mono" style={{ color: 'var(--on-surface-variant)' }}>
                  {result.domain}:{result.port}
                </p>
              </div>
            </div>

            {/* Badges row */}
            <div className="flex items-center gap-2 flex-wrap">
              {/* Cert type */}
              <span
                className="flex items-center gap-1.5 text-label-sm font-semibold px-2.5 py-1 rounded-full"
                style={{ background: typeMeta.bg, color: typeMeta.color, border: `1px solid ${saydam(typeMeta.color, 19)}` }}
                title={typeMeta.full}
              >
                <BadgeCheck className="w-3.5 h-3.5" />
                {typeMeta.label} — {typeMeta.full}
              </span>

              {/* Wildcard */}
              {result.is_wildcard && (
                <span
                  className="flex items-center gap-1.5 text-label-sm font-semibold px-2.5 py-1 rounded-full"
                  style={{ background: 'var(--secondary-container)', color: 'var(--primary-hover)', border: '1px solid var(--outline-variant)' }}
                >
                  <Star className="w-3.5 h-3.5" />
                  Wildcard
                </span>
              )}
            </div>
          </div>

          {/* ── Ana içerik ── */}
          <div className="px-6 py-5 flex flex-col gap-5">

            {/* Durum + Gauge */}
            <div className="flex items-start gap-5 flex-wrap">
              <div className="flex-1 min-w-52 flex flex-col gap-3">
                <StatusBadge
                  isActive={result.is_active}
                  isTrusted={result.is_trusted}
                  daysRemaining={result.days_remaining}
                />

                {/* Progress bar */}
                <div>
                  <div className="flex items-center justify-between mb-1.5">
                    <span className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>Geçerlilik süresi</span>
                    <span className="text-label-sm font-mono" style={{ color: 'var(--on-surface-variant)' }}>
                      {Math.max(0, Math.round((result.days_remaining / result.total_days) * 100))}%
                    </span>
                  </div>
                  <div
                    className="w-full rounded-full overflow-hidden"
                    style={{ height: 6, background: 'var(--surface-container-high)' }}
                  >
                    <div
                      className="h-full rounded-full transition-all"
                      style={{
                        width: `${Math.max(0, Math.min(100, (result.days_remaining / result.total_days) * 100))}%`,
                        background: result.days_remaining < 0 ? 'var(--error-container)'
                          : result.days_remaining < 30 ? 'var(--error-strong)'
                          : result.days_remaining < 60 ? 'var(--warning)'
                          : 'var(--on-success-container)',
                      }}
                    />
                  </div>
                </div>
              </div>

              {/* Gauge */}
              <DaysGauge days={result.days_remaining} total={result.total_days} />
            </div>

            {/* Divider */}
            <div style={{ borderTop: '1px solid var(--border-card)' }} />

            {/* Sertifika detayları */}
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-8 gap-y-4">
              {result.organization && (
                <div className="flex items-start gap-2.5">
                  <Building2 className="w-4 h-4 mt-0.5 flex-shrink-0" style={{ color: 'var(--on-surface-variant)' }} />
                  <div>
                    <p className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>Kuruluş (Organization)</p>
                    <p className="text-body-sm font-medium" style={{ color: 'var(--on-surface)' }}>{result.organization}</p>
                  </div>
                </div>
              )}

              {result.issuer && (
                <div className="flex items-start gap-2.5">
                  <ShieldCheck className="w-4 h-4 mt-0.5 flex-shrink-0" style={{ color: 'var(--on-surface-variant)' }} />
                  <div>
                    <p className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>Sertifika Yayımlayan</p>
                    <p className="text-body-sm font-medium" style={{ color: 'var(--on-surface)' }}>{result.issuer}</p>
                  </div>
                </div>
              )}

              <div className="flex items-start gap-2.5">
                <Calendar className="w-4 h-4 mt-0.5 flex-shrink-0" style={{ color: 'var(--on-surface-variant)' }} />
                <div>
                  <p className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>Geçerlilik Başlangıcı</p>
                  <p className="text-body-sm font-mono" style={{ color: 'var(--on-surface-variant)' }}>{result.valid_from}</p>
                </div>
              </div>

              <div className="flex items-start gap-2.5">
                <Clock className="w-4 h-4 mt-0.5 flex-shrink-0" style={{ color: 'var(--on-surface-variant)' }} />
                <div>
                  <p className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>Geçerlilik Sonu</p>
                  <p
                    className="text-body-sm font-mono"
                    style={{
                      color: result.days_remaining < 30 ? 'var(--error-strong)'
                        : result.days_remaining < 60 ? 'var(--warning)'
                        : 'var(--on-surface-variant)',
                    }}
                  >
                    {result.valid_until}
                  </p>
                </div>
              </div>
            </div>

            {/* Sertifika türü açıklaması */}
            <div
              className="flex items-start gap-2.5 px-3 py-2.5 rounded-btn"
              style={{ background: typeMeta.bg }}
            >
              <BadgeCheck className="w-4 h-4 mt-0.5 flex-shrink-0" style={{ color: typeMeta.color }} />
              <div>
                <p className="text-label-sm font-semibold" style={{ color: typeMeta.color }}>
                  {typeMeta.label} — {typeMeta.full}
                </p>
                <p className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>{typeMeta.desc}</p>
              </div>
            </div>

            {/* SAN listesi */}
            {result.san.length > 0 && (
              <div>
                <p className="text-label-sm mb-2.5 flex items-center gap-1.5" style={{ color: 'var(--on-surface-variant)' }}>
                  <Globe className="w-3.5 h-3.5" />
                  Subject Alternative Names ({result.san.length})
                </p>
                <div className="flex flex-wrap gap-1.5">
                  {result.san.map((s, i) => (
                    <span
                      key={i}
                      className="text-label-sm font-mono px-2 py-1 rounded"
                      style={{
                        background: s.startsWith('*.')
                          ? 'var(--secondary-container)'
                          : 'var(--surface-container)',
                        color: s.startsWith('*.') ? 'var(--primary-hover)' : 'var(--primary)',
                      }}
                    >
                      {s}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

// ── Tab 1: CSR Çözümle ───────────────────────────────────────────────────────

function CSRDecode() {
  const [csr, setCsr] = useState('')
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(false)

  const decode = async () => {
    if (!csr.trim()) return
    setLoading(true)
    try {
      const res = await axios.post('/api/ssl/csr-decode', { csr_pem: csr })
      setResult(res.data)
    } catch (err) {
      toast.error(apiHataMesaji(err, 'CSR çözümlenemedi'))
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="flex flex-col gap-5">
      <PemBox
        label="CSR (PEM Formatı)"
        value={csr}
        onChange={setCsr}
        placeholder={'-----BEGIN CERTIFICATE REQUEST-----\n...\n-----END CERTIFICATE REQUEST-----'}
      />

      <button
        onClick={decode}
        disabled={loading || !csr.trim()}
        className="btn-primary w-fit"
      >
        {loading ? <><Loader2 className="w-4 h-4 animate-spin" />Çözümleniyor...</> : <><FileKey className="w-4 h-4" />CSR Çözümle</>}
      </button>

      {result && (
        <div className="rounded-card overflow-hidden" style={{ background: 'var(--surface-card)' }}>
          {/* Başlık */}
          <div
            className="flex items-center gap-3 px-5 py-3.5"
            style={{ borderBottom: '1px solid var(--border-card)' }}
          >
            {result.is_valid
              ? <CheckCircle2 className="w-4 h-4" style={{ color: 'var(--primary)' }} />
              : <XCircle className="w-4 h-4" style={{ color: 'var(--error-strong)' }} />}
            <p className="text-body-sm font-semibold" style={{ color: result.is_valid ? 'var(--primary)' : 'var(--error-strong)' }}>
              {result.is_valid ? 'İmza Geçerli — CSR Doğrulandı' : 'İmza Geçersiz'}
            </p>
            {result.key_algorithm && (
              <span
                className="ml-auto text-label-sm font-mono px-2 py-0.5 rounded"
                style={{ background: 'var(--secondary-container)', color: 'var(--primary)' }}
              >
                {result.key_algorithm} {result.key_size} bit
              </span>
            )}
          </div>

          {/* Alanlar */}
          <div className="px-5 py-4 grid grid-cols-1 sm:grid-cols-2 gap-x-8 gap-y-4">
            <Field label="Common Name (CN)" value={result.common_name} highlight="var(--on-surface)" />
            <Field label="Organization (O)" value={result.organization} />
            <Field label="Organization Unit (OU)" value={result.organization_unit} />
            <Field label="Country (C)" value={result.country} />
            <Field label="State / Province (ST)" value={result.state} />
            <Field label="Locality (L)" value={result.locality} />
            <Field label="E-posta" value={result.email} />
            <Field label="İmza Algoritması" value={result.signature_algorithm} />
          </div>

          {result.san.length > 0 && (
            <div className="px-5 pb-5">
              <p className="text-label-sm mb-2" style={{ color: 'var(--on-surface-variant)' }}>Subject Alternative Names (SAN)</p>
              <div className="flex flex-wrap gap-2">
                {result.san.map((s, i) => (
                  <span key={i} className="text-label-md font-mono px-2 py-1 rounded"
                    style={{ background: 'var(--surface-container)', color: 'var(--primary)' }}>
                    {s}
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

// ── Tab 2: PFX Dönüştür ──────────────────────────────────────────────────────

function PFXConvert() {
  const [cert, setCert] = useState('')
  const [key, setKey] = useState('')
  const [ca, setCa] = useState('')
  const [password, setPassword] = useState('')
  const [loading, setLoading] = useState(false)

  const convert = async () => {
    if (!cert.trim() || !key.trim()) {
      toast.error('Sertifika ve Private Key zorunludur')
      return
    }
    setLoading(true)
    try {
      const res = await axios.post('/api/ssl/pfx-convert', {
        cert_pem: cert,
        key_pem: key,
        ca_pem: ca || null,
        password,
      }, { responseType: 'blob' })

      // Dosya indir
      const url = URL.createObjectURL(new Blob([res.data], { type: 'application/x-pkcs12' }))
      const a = document.createElement('a')
      a.href = url
      a.download = 'certificate.pfx'
      a.click()
      URL.revokeObjectURL(url)
      toast.success('PFX dosyası indirildi')
    } catch (err) {
      // blob hata mesajı için text'e çevir
      if (err.response?.data instanceof Blob) {
        const text = await err.response.data.text()
        let data = null
        try { data = JSON.parse(text) } catch { /* JSON değil */ }
        toast.error(apiHataMesaji({ response: { ...err.response, data } }, 'PFX dönüşümü başarısız'))
      } else {
        toast.error(apiHataMesaji(err, 'PFX dönüşümü başarısız'))
      }
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="flex flex-col gap-5">
      <div className="rounded-card px-4 py-3 flex items-start gap-2"
        style={{ background: 'var(--secondary-container)' }}>
        <Info className="w-4 h-4 mt-0.5 flex-shrink-0" style={{ color: 'var(--primary)' }} />
        <p className="text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>
          Sertifika (CRT) + Private Key zorunludur. CA zinciri opsiyoneldir — CA olmadan da PFX oluşturulabilir.
        </p>
      </div>

      <PemBox label="Sertifika — CRT / PEM *" value={cert} onChange={setCert}
        placeholder={'-----BEGIN CERTIFICATE-----\n...\n-----END CERTIFICATE-----'} />
      <PemBox label="Private Key *" value={key} onChange={setKey}
        placeholder={'-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----'} />
      <PemBox label="CA Sertifika (Opsiyonel)" value={ca} onChange={setCa}
        placeholder={'-----BEGIN CERTIFICATE-----\n...\n-----END CERTIFICATE-----'} rows={5} />

      <div className="flex flex-col gap-1.5">
        <label className="text-label-md font-medium" style={{ color: 'var(--on-surface-variant)' }}>
          PFX Şifresi (Opsiyonel)
        </label>
        <input
          type="text"
          value={password}
          onChange={e => setPassword(e.target.value)}
          placeholder="Boş bırakılırsa şifresiz oluşturulur"
          className="rounded-card px-4 py-2.5 text-body-sm outline-none w-full max-w-sm"
          style={{ background: 'var(--surface-container)', color: 'var(--on-surface)', border: '1px solid var(--border-card)' }}
        />
      </div>

      <button
        onClick={convert}
        disabled={loading || !cert.trim() || !key.trim()}
        className="btn-primary w-fit"
      >
        {loading
          ? <><Loader2 className="w-4 h-4 animate-spin" />Dönüştürülüyor...</>
          : <><Download className="w-4 h-4" />PFX Oluştur ve İndir</>}
      </button>
    </div>
  )
}

// ── Tab 3: CSR Oluştur ───────────────────────────────────────────────────────

const EMPTY_FORM = {
  common_name: '', organization: '', organization_unit: '',
  country: 'TR', state: '', locality: '', email: '',
  san_list: [], key_size: 2048,
}

// Bileşen dışında tanımlanmalı — içinde tanımlanırsa her render'da yeni tip
// oluşur ve input odağı kaybolur.
function CSRInputField({ label, value, onChange, placeholder, required, maxLength, mono }) {
  return (
    <div className="flex flex-col gap-1.5">
      <label className="text-label-md font-medium" style={{ color: 'var(--on-surface-variant)' }}>
        {label}{required && <span style={{ color: 'var(--error-strong)' }}> *</span>}
      </label>
      <input
        type="text"
        value={value}
        onChange={onChange}
        placeholder={placeholder}
        maxLength={maxLength}
        className={`rounded-card px-3 py-2 text-body-sm outline-none ${mono ? 'font-mono' : ''}`}
        style={{ background: 'var(--surface-container)', color: 'var(--on-surface)', border: '1px solid var(--border-card)' }}
      />
      {hasTR(value || '') && (
        <p className="text-label-sm" style={{ color: 'var(--warning)' }}>
          ⚠ Türkçe karakterler otomatik dönüştürülecek: "{sanitizeTR(value)}"
        </p>
      )}
    </div>
  )
}

function CSRGenerate() {
  const [form, setForm] = useState(EMPTY_FORM)
  const [sanInput, setSanInput] = useState('')
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(false)
  const [showKey, setShowKey] = useState(false)

  const set = (k) => (e) => setForm(f => ({ ...f, [k]: e.target.value }))

  const addSan = () => {
    const s = sanInput.trim()
    if (!s || form.san_list.includes(s)) return
    setForm(f => ({ ...f, san_list: [...f.san_list, s] }))
    setSanInput('')
  }

  const removeSan = (i) => setForm(f => ({ ...f, san_list: f.san_list.filter((_, idx) => idx !== i) }))

  const trWarningFields = ['common_name', 'organization', 'organization_unit', 'state', 'locality']
  const hasTRChar = trWarningFields.some(k => hasTR(form[k] || ''))

  const generate = async () => {
    if (!form.common_name.trim()) { toast.error('Common Name zorunludur'); return }
    setLoading(true)
    try {
      const res = await axios.post('/api/ssl/csr-generate', form)
      setResult(res.data)
      toast.success('CSR ve Private Key oluşturuldu')
    } catch (err) {
      toast.error(apiHataMesaji(err, 'CSR oluşturulamadı'))
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="flex flex-col gap-5">
      {hasTRChar && (
        <div className="rounded-card px-4 py-3 flex items-start gap-2"
          style={{ background: 'var(--warning-container)', border: '1px solid var(--warning)' }}>
          <AlertTriangle className="w-4 h-4 mt-0.5 flex-shrink-0" style={{ color: 'var(--warning)' }} />
          <p className="text-body-sm" style={{ color: 'var(--warning)' }}>
            SSL sertifikaları Türkçe karakter kabul etmez. Gönderim sırasında otomatik dönüştürülecek (ğ→g, ü→u, ş→s, ı→i, ö→o, ç→c).
          </p>
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <CSRInputField label="Common Name (Alan Adı)" value={form.common_name} onChange={set('common_name')} placeholder="example.com veya *.example.com" required mono />
        <CSRInputField label="Organization (Kurum Adı)" value={form.organization} onChange={set('organization')} placeholder="Şirket A.Ş." />
        <CSRInputField label="Organization Unit (Birim)" value={form.organization_unit} onChange={set('organization_unit')} placeholder="Bilgi İşlem" />
        <div className="flex flex-col gap-1.5">
          <label className="text-label-md font-medium" style={{ color: 'var(--on-surface-variant)' }}>Ülke Kodu</label>
          <input type="text" value={form.country} onChange={set('country')} maxLength={2}
            className="rounded-card px-3 py-2 text-body-sm font-mono outline-none uppercase"
            style={{ background: 'var(--surface-container)', color: 'var(--on-surface)', border: '1px solid var(--border-card)', maxWidth: '80px' }} />
        </div>
        <CSRInputField label="Şehir / İl" value={form.state} onChange={set('state')} placeholder="İstanbul" />
        <CSRInputField label="İlçe / Lokasyon" value={form.locality} onChange={set('locality')} placeholder="Kadıköy" />
        <CSRInputField label="E-posta (Opsiyonel)" value={form.email} onChange={set('email')} placeholder="admin@example.com" />
      </div>

      {/* Key boyutu */}
      <div className="flex flex-col gap-2">
        <p className="text-label-md font-medium" style={{ color: 'var(--on-surface-variant)' }}>Key Boyutu</p>
        <div className="flex gap-2">
          {[2048, 4096].map(size => (
            <button key={size} onClick={() => setForm(f => ({ ...f, key_size: size }))}
              className={`px-4 py-2 rounded-card text-body-sm font-mono transition-colors ${form.key_size === size ? 'btn-primary' : 'btn-ghost'}`}>
              {size} bit{size === 2048 && ' (Önerilen)'}
            </button>
          ))}
        </div>
      </div>

      {/* SAN */}
      <div className="flex flex-col gap-2">
        <p className="text-label-md font-medium" style={{ color: 'var(--on-surface-variant)' }}>
          Subject Alternative Names — SAN
          <span className="text-label-sm font-normal ml-2" style={{ color: 'var(--on-surface-variant)' }}>
            (CN otomatik eklenir, www.example.com gibi alt alan adları için kullanın)
          </span>
        </p>
        <div className="flex gap-2">
          <input type="text" value={sanInput} onChange={e => setSanInput(e.target.value)}
            onKeyDown={e => e.key === 'Enter' && addSan()}
            placeholder="www.example.com"
            className="flex-1 rounded-card px-3 py-2 text-body-sm font-mono outline-none"
            style={{ background: 'var(--surface-container)', color: 'var(--on-surface)', border: '1px solid var(--border-card)' }} />
          <button onClick={addSan} className="btn-ghost px-3">
            <Plus className="w-4 h-4" /> Ekle
          </button>
        </div>
        {form.san_list.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {form.san_list.map((s, i) => (
              <span key={i} className="flex items-center gap-1.5 text-label-md font-mono px-2.5 py-1 rounded"
                style={{ background: 'var(--surface-container)', color: 'var(--primary)' }}>
                {s}
                <button onClick={() => removeSan(i)} className="opacity-60 hover:opacity-100">
                  <X className="w-3 h-3" />
                </button>
              </span>
            ))}
          </div>
        )}
      </div>

      <button onClick={generate} disabled={loading || !form.common_name.trim()} className="btn-primary w-fit">
        {loading
          ? <><Loader2 className="w-4 h-4 animate-spin" />Oluşturuluyor...</>
          : <><FilePlus2 className="w-4 h-4" />CSR ve Private Key Oluştur</>}
      </button>

      {result && (
        <div className="flex flex-col gap-4">
          <div className="rounded-card px-4 py-3 flex items-center gap-2"
            style={{ background: 'var(--secondary-container)' }}>
            <CheckCircle2 className="w-4 h-4" style={{ color: 'var(--primary)' }} />
            <p className="text-body-sm" style={{ color: 'var(--primary)' }}>
              CSR ve Private Key başarıyla oluşturuldu. Private Key'i güvenli bir yerde saklayın!
            </p>
          </div>

          <PemBox label="CSR (Sertifika Sağlayıcısına Gönderin)" value={result.csr_pem}
            onChange={() => {}} readOnly rows={10} />

          {/* Private Key — gizli, aç/kapat */}
          <div className="rounded-card overflow-hidden" style={{ background: 'var(--surface-card)' }}>
            <button onClick={() => setShowKey(v => !v)}
              className="flex items-center justify-between w-full px-4 py-3 text-left"
              style={{ borderBottom: showKey ? '1px solid var(--border-card)' : 'none' }}>
              <div className="flex items-center gap-2">
                <Shield className="w-3.5 h-3.5" style={{ color: 'var(--warning)' }} />
                <p className="text-label-md font-medium" style={{ color: 'var(--warning)' }}>
                  Private Key — Gizli (tıkla aç/kapat)
                </p>
              </div>
              {showKey
                ? <ChevronUp className="w-4 h-4" style={{ color: 'var(--on-surface-variant)' }} />
                : <ChevronDown className="w-4 h-4" style={{ color: 'var(--on-surface-variant)' }} />}
            </button>
            {showKey && (
              <div className="px-4 pb-4 pt-3">
                <div className="rounded-card px-3 py-2 mb-2 flex items-center gap-2"
                  style={{ background: 'var(--warning-container)' }}>
                  <AlertTriangle className="w-3.5 h-3.5 flex-shrink-0" style={{ color: 'var(--warning)' }} />
                  <p className="text-label-sm" style={{ color: 'var(--warning)' }}>
                    Bu anahtarı asla paylaşmayın. Sertifika yüklenirken sadece sunucunuzda kullanın.
                  </p>
                </div>
                <PemBox label="" value={result.private_key_pem} onChange={() => {}} readOnly rows={10} />
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

// ── Ana Bileşen ───────────────────────────────────────────────────────────────

export default function SSLTools() {
  const { peekPendingIntent, clearPendingIntent } = useTarget()
  // Palet niyeti ("CSR Çözümle") ilk render'da sekmeyi seçer
  const [tab, setTab] = useState(() => peekPendingIntent('ssl-tools')?.tab ?? 'ssl-checker')

  useEffect(() => { clearPendingIntent('ssl-tools') }, [clearPendingIntent])

  return (
    <div className="flex flex-col h-full overflow-y-auto">
      {/* Header */}
      <div className="px-8 pt-8 pb-6">
        <div className="flex items-center gap-3 mb-1">
          <div className="w-8 h-8 rounded-btn flex items-center justify-center"
            style={{ background: 'var(--secondary-container)' }}>
            <Shield className="w-4 h-4" style={{ color: 'var(--primary)' }} />
          </div>
          <h1 className="text-headline-md font-semibold" style={{ color: 'var(--on-surface)', letterSpacing: '-0.01em' }}>
            SSL Araçları
          </h1>
        </div>
        <p className="text-body-md" style={{ color: 'var(--on-surface-variant)' }}>
          Zincir doğrula · CSR çözümle · PFX dönüştür · CSR oluştur
        </p>
      </div>

      {/* Tabs */}
      <div className="px-8 pb-6">
        {/* Dar ekranda sekmeler alt alta kırılmaz, şerit kendi içinde kayar */}
        <div className="flex gap-1 rounded-card p-1 w-fit max-w-full overflow-x-auto" style={{ background: 'var(--surface-card)' }}>
          {SSL_TABS.map(({ id, label, icon: Icon }) => (
            <button key={id} onClick={() => setTab(id)} aria-pressed={tab === id}
              className="flex items-center gap-2 px-4 py-2 text-body-sm font-medium transition-colors flex-shrink-0 whitespace-nowrap"
              style={{
                minHeight: 'var(--size-touch-min)',
                borderRadius: 'var(--radius-full)',
                background: tab === id ? 'var(--primary-container)' : 'transparent',
                color: tab === id ? 'var(--on-primary-container)' : 'var(--on-surface-variant)',
                fontWeight: tab === id ? 600 : 500,
              }}>
              <Icon className="w-3.5 h-3.5" />
              {label}
            </button>
          ))}
        </div>
      </div>

      {/* İçerik — alt sekmeler GİZLENİR, unmount edilmez: yapıştırılan CSR/PFX
          içeriği sekme değişiminde kaybolmaz */}
      <div className="px-8 pb-10">
        <div style={{ display: tab === 'ssl-checker'  ? undefined : 'none' }}><SSLChecker isActive={tab === 'ssl-checker'} /></div>
        <div style={{ display: tab === 'chain-check'  ? undefined : 'none' }}><SSLChainCheck isActive={tab === 'chain-check'} /></div>
        <div style={{ display: tab === 'csr-decode'   ? undefined : 'none' }}><CSRDecode /></div>
        <div style={{ display: tab === 'pfx-convert'  ? undefined : 'none' }}><PFXConvert /></div>
        <div style={{ display: tab === 'csr-generate' ? undefined : 'none' }}><CSRGenerate /></div>
      </div>
    </div>
  )
}
