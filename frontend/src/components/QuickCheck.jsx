import { useState } from 'react'
import { useTarget, useCommittedTarget } from '../context/TargetContext'
import {
  Search, Globe, Shield, Mail, Wifi, Lock,
  CheckCircle2, XCircle, AlertTriangle, Info,
  ChevronDown, ChevronUp, Copy, Check, Loader2,
  Zap, User, Wrench, Monitor, ExternalLink, RefreshCw
} from 'lucide-react'
import toast from 'react-hot-toast'
import axios from 'axios'
import { useSonIstek } from '../lib/sonIstek'
import { apiHataMesaji } from '../lib/apiHata'

const STATUS_CONFIG = {
  healthy: { icon: CheckCircle2, color: 'var(--primary)', dot: 'status-dot-healthy', label: 'Sağlıklı' },
  warning: { icon: AlertTriangle, color: 'var(--warning)', dot: 'status-dot-warning', label: 'Uyarı' },
  error:   { icon: XCircle,       color: 'var(--error-strong)', dot: 'status-dot-error',   label: 'Hata' },
  info:    { icon: Info,           color: 'var(--primary)', dot: 'status-dot-pending', label: 'Bilgi' },
}

// EPP domain status kodları — label + renk
const EPP_STATUS = {
  ok:                           { label: 'Aktif',                       color: 'var(--on-success-container)', bg: 'var(--success-container)' },
  active:                       { label: 'Aktif',                       color: 'var(--on-success-container)', bg: 'var(--success-container)' },
  clienttransferprohibited:     { label: 'Transfer Kilitli',            color: 'var(--primary)', bg: 'var(--secondary-container)'  },
  servertransferprohibited:     { label: 'Transfer Kilitli (Kayıt Kur.)', color: 'var(--primary)', bg: 'var(--secondary-container)' },
  clienthold:                   { label: 'Askıda — DNS Yok!',           color: 'var(--error-strong)', bg: 'var(--error-row)' },
  serverhold:                   { label: 'Askıda (Sunucu Engeli)',      color: 'var(--error-strong)', bg: 'var(--error-row)' },
  pendingtransfer:              { label: 'Transfer Bekliyor',           color: 'var(--warning)', bg: 'var(--warning-container)'  },
  pendingdelete:                { label: 'Silinme Bekliyor',            color: 'var(--error-strong)', bg: 'var(--error-row)' },
  redemptionperiod:             { label: 'Kurtarma Sürecinde',          color: 'var(--error-strong)', bg: 'var(--error-row)' },
  clientdeleteprohibited:       { label: 'Silme Kilitli',               color: 'var(--on-surface-variant)', bg: 'var(--surface-container-high)'  },
  serverdeleteprohibited:       { label: 'Silme Kilitli (Kayıt Kur.)', color: 'var(--on-surface-variant)', bg: 'var(--surface-container-high)'  },
  clientupdateprohibited:       { label: 'Güncelleme Kilitli',          color: 'var(--on-surface-variant)', bg: 'var(--surface-container-high)'  },
  clientrenewprohibited:        { label: 'Yenileme Kilitli',            color: 'var(--warning)', bg: 'var(--warning-container)'  },
  addperiod:                    { label: 'Yeni Kayıt (Koruma Süresi)',  color: 'var(--primary-hover)', bg: 'var(--secondary-container)'  },
}

const CHECK_ICONS = {
  'WHOIS / Alan Adı':  Globe,
  'DNS / NS Kayıtları': Globe,
  'DNS / A Kaydı':     Globe,
  'DNS / MX Kaydı':    Mail,
  'SSL Sertifika':     Lock,
  'HTTP Erişim':       Wifi,
}

function CheckRow({ item }) {
  const cfg = STATUS_CONFIG[item.status] || STATUS_CONFIG.info
  const Icon = CHECK_ICONS[item.label] || Globe
  const StatusIcon = cfg.icon

  return (
    <div
      // Dar ekranda değer ve süre etiketin altına iner; 360px'te uzun NS/A
      // listeleri satırı taşırıyor, etiketi "D/N/S" diye harf harf kırıyordu.
      className="flex flex-wrap items-center gap-x-4 gap-y-2 px-5 py-3.5 transition-colors"
      style={{ borderBottom: '1px solid var(--border-card)' }}
      onMouseEnter={e => e.currentTarget.style.background = 'var(--surface-container-low)'}
      onMouseLeave={e => e.currentTarget.style.background = 'transparent'}
    >
      {/* Icon */}
      <div
        className="w-8 h-8 rounded-btn flex items-center justify-center flex-shrink-0"
        style={{ background: 'var(--secondary-container)' }}
      >
        <Icon className="w-3.5 h-3.5" style={{ color: 'var(--primary)' }} />
      </div>

      {/* Label + detail + EPP badges */}
      <div className="flex-1 min-w-[9rem]">
        <p className="text-body-sm font-medium" style={{ color: 'var(--on-surface)' }}>
          {item.label}
        </p>
        {item.detail && (
          <p className="text-label-md mt-0.5 truncate" style={{ color: 'var(--on-surface-variant)' }}>
            {item.detail}
          </p>
        )}
        {item.domain_statuses && item.domain_statuses.length > 0 && (
          <div className="flex flex-wrap gap-1.5 mt-1.5">
            {item.domain_statuses.map((s, i) => {
              const key = s.toLowerCase()
              const meta = EPP_STATUS[key] || { label: s, color: 'var(--on-surface-variant)', bg: 'var(--surface-container-high)' }
              return (
                <span
                  key={i}
                  className="inline-flex items-center text-label-sm font-medium px-2 py-0.5 rounded"
                  style={{ background: meta.bg, color: meta.color }}
                  title={`EPP Status: ${s}`}
                >
                  {meta.label}
                </span>
              )
            })}
          </div>
        )}
      </div>

      {/* Value */}
      {item.value && (
        <code
          className="text-label-md font-mono px-2 py-0.5 rounded max-w-full truncate"
          style={{ background: 'var(--surface-container)', color: cfg.color }}
          title={item.value}
        >
          {item.value}
        </code>
      )}

      {/* Latency */}
      {item.latency_ms != null && (
        <p className="text-label-sm font-mono flex-shrink-0" style={{ color: 'var(--on-surface-variant)' }}>
          {item.latency_ms < 1000 ? `${item.latency_ms}ms` : `${(item.latency_ms/1000).toFixed(1)}s`}
        </p>
      )}

      {/* Status */}
      <div className="flex items-center gap-1.5 flex-shrink-0">
        <span className={`status-dot ${cfg.dot}`} />
        <p className="text-label-sm" style={{ color: cfg.color }}>{cfg.label}</p>
      </div>
    </div>
  )
}

function ErrorAnalysisPanel({ analysis, httpStatus }) {
  const [showCustomer, setShowCustomer] = useState(false)
  const [copied, setCopied] = useState(false)

  const copyDraft = async () => {
    await navigator.clipboard.writeText(analysis.draft)
    setCopied(true)
    toast.success('Taslak kopyalandı')
    setTimeout(() => setCopied(false), 2000)
  }

  return (
    <div className="flex flex-col gap-4">
      {/* Hata başlığı */}
      <div
        className="flex items-center gap-3 px-5 py-4 rounded-card"
        style={{ background: 'var(--surface-container)' }}
      >
        <div
          className="w-9 h-9 rounded-btn flex items-center justify-center flex-shrink-0"
          style={{ background: 'var(--error-row)' }}
        >
          <XCircle className="w-4 h-4" style={{ color: 'var(--error-strong)' }} />
        </div>
        <div>
          <p className="text-body-sm font-semibold" style={{ color: 'var(--error-strong)' }}>
            {analysis.title}
          </p>
          <p className="text-label-sm mt-0.5" style={{ color: 'var(--on-surface-variant)' }}>
            Platform: {analysis.platform} · HTTP {httpStatus}
          </p>
        </div>
      </div>

      {/* İki kolon: nedenler + adımlar */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">

        {/* Olası nedenler */}
        <div className="rounded-card overflow-hidden" style={{ background: 'var(--surface-card)' }}>
          <div
            className="flex items-center gap-2 px-4 py-3"
            style={{ borderBottom: '1px solid var(--border-card)' }}
          >
            <Info className="w-3.5 h-3.5" style={{ color: 'var(--warning)' }} />
            <p className="text-label-md font-medium" style={{ color: 'var(--warning)' }}>
              Olası Nedenler
            </p>
          </div>
          <div className="px-4 py-3 flex flex-col gap-2">
            {analysis.causes.map((cause, i) => (
              <div key={i} className="flex items-start gap-2">
                <span
                  className="text-label-sm font-mono mt-0.5 flex-shrink-0"
                  style={{ color: 'var(--on-surface-variant)' }}
                >
                  {String(i + 1).padStart(2, '0')}
                </span>
                <p className="text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>{cause}</p>
              </div>
            ))}
          </div>
        </div>

        {/* Teknik adımlar — senin için */}
        <div className="rounded-card overflow-hidden" style={{ background: 'var(--surface-card)' }}>
          <div
            className="flex items-center gap-2 px-4 py-3"
            style={{ borderBottom: '1px solid var(--border-card)' }}
          >
            <Wrench className="w-3.5 h-3.5" style={{ color: 'var(--primary)' }} />
            <p className="text-label-md font-medium" style={{ color: 'var(--primary)' }}>
              Sen Ne Yapacaksın
            </p>
          </div>
          <div className="px-4 py-3 flex flex-col gap-2.5">
            {analysis.tech_steps.map((step, i) => (
              <div key={i} className="flex items-start gap-2.5">
                <div
                  className="w-5 h-5 rounded flex items-center justify-center flex-shrink-0 mt-0.5"
                  style={{ background: 'var(--secondary-container)' }}
                >
                  <span className="text-label-sm font-medium" style={{ color: 'var(--primary)' }}>
                    {i + 1}
                  </span>
                </div>
                <p className="text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>{step}</p>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Müşteri yanıt taslağı */}
      <div className="rounded-card overflow-hidden" style={{ background: 'var(--surface-card)' }}>
        <button
          onClick={() => setShowCustomer(!showCustomer)}
          className="flex items-center justify-between w-full px-4 py-3 text-left"
          style={{ borderBottom: showCustomer ? '1px solid var(--border-card)' : 'none' }}
        >
          <div className="flex items-center gap-2">
            <User className="w-3.5 h-3.5" style={{ color: 'var(--primary)' }} />
            <p className="text-label-md font-medium" style={{ color: 'var(--primary)' }}>
              {analysis.customer_action ? 'Müşteri Yapacak — Rehber Metin' : 'Müşteriye Yanıt Taslağı'}
            </p>
          </div>
          {showCustomer
            ? <ChevronUp className="w-4 h-4" style={{ color: 'var(--on-surface-variant)' }} />
            : <ChevronDown className="w-4 h-4" style={{ color: 'var(--on-surface-variant)' }} />
          }
        </button>
        {showCustomer && (
          <div className="px-4 pb-4 pt-3">
            <p className="text-body-sm mb-3" style={{ color: 'var(--on-surface-variant)', lineHeight: '1.7' }}>
              {analysis.draft}
            </p>
            <button onClick={copyDraft} className="btn-ghost text-label-md">
              {copied
                ? <><Check className="w-3.5 h-3.5" style={{ color: 'var(--primary)' }} /> Kopyalandı</>
                : <><Copy className="w-3.5 h-3.5" /> Kopyala</>
              }
            </button>
          </div>
        )}
      </div>
    </div>
  )
}

function SitePreview({ domain }) {
  const [imgLoaded, setImgLoaded] = useState(false)
  const [imgError, setImgError] = useState(false)
  const [key, setKey] = useState(0)

  // Backend'deki yerel Playwright endpoint — Edge ile anında screenshot
  const screenshotUrl = `/api/screenshot/${domain}?_=${key}`

  const retry = () => {
    setImgLoaded(false)
    setImgError(false)
    setKey(k => k + 1)
  }

  return (
    <div>
      <p
        className="text-label-sm font-medium uppercase tracking-wider mb-3"
        style={{ color: 'var(--on-surface-variant)' }}
      >
        Site Görünümü
      </p>

      <div className="rounded-card overflow-hidden" style={{ background: 'var(--surface-card)' }}>
        {/* Adres çubuğu */}
        <div
          className="flex items-center justify-between px-4 py-2.5"
          style={{ borderBottom: '1px solid var(--border-card)' }}
        >
          <div className="flex items-center gap-2 min-w-0">
            <Monitor className="w-3.5 h-3.5 flex-shrink-0" style={{ color: 'var(--on-surface-variant)' }} />
            <p className="text-label-md font-mono truncate" style={{ color: 'var(--on-surface-variant)' }}>
              https://{domain}
            </p>
          </div>
          <div className="flex items-center gap-2 flex-shrink-0 ml-3">
            {imgError && (
              <button onClick={retry} className="btn-ghost text-label-sm py-1 px-2">
                <RefreshCw className="w-3.5 h-3.5" /> Yeniden Dene
              </button>
            )}
            <a
              href={`https://${domain}`}
              target="_blank"
              rel="noopener noreferrer"
              className="btn-ghost text-label-sm py-1 px-2"
            >
              <ExternalLink className="w-3.5 h-3.5" /> Aç
            </a>
          </div>
        </div>

        {/* Screenshot alanı */}
        <div className="relative" style={{ minHeight: '240px', background: 'var(--surface)' }}>
          {/* Loading */}
          {!imgLoaded && !imgError && (
            <div
              className="absolute inset-0 flex flex-col items-center justify-center gap-2"
              style={{ color: 'var(--on-surface-variant)' }}
            >
              <Loader2 className="w-5 h-5 animate-spin" />
              <p className="text-label-sm">Ekran görüntüsü alınıyor...</p>
            </div>
          )}

          {/* Error */}
          {imgError && (
            <div
              className="absolute inset-0 flex flex-col items-center justify-center gap-2"
              style={{ color: 'var(--on-surface-variant)' }}
            >
              <Monitor className="w-7 h-7 opacity-30" />
              <p className="text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>Önizleme alınamadı</p>
              <p className="text-label-sm text-center max-w-xs" style={{ color: 'var(--on-surface-variant)' }}>
                Site HTTPS'i reddediyor veya screenshot servisi ulaşamıyor olabilir
              </p>
            </div>
          )}

          {/* Actual image */}
          <img
            key={key}
            src={screenshotUrl}
            alt={`${domain} önizleme`}
            className="w-full block"
            style={{ display: imgLoaded ? 'block' : 'none' }}
            onLoad={() => setImgLoaded(true)}
            onError={() => setImgError(true)}
          />
        </div>
      </div>
    </div>
  )
}

export default function QuickCheck() {
  const [loading, setLoading] = useState(false)
  const yeniIstek = useSonIstek()
  const [result, setResult] = useState(null)
  const { target, commitTarget } = useTarget()

  const run = async (d) => {
    const guncel = yeniIstek()
    setLoading(true)
    setResult(null)
    try {
      const res = await axios.post('/api/quick-check/', { domain: d })
      if (guncel()) setResult(res.data)
    } catch (err) {
      if (!guncel()) return
      toast.error(apiHataMesaji(err, 'Kontrol çalıştırılamadı'))
      console.error(err)
    } finally {
      if (guncel()) setLoading(false)
    }
  }

  // autoRun:false — endpoint 20/dk ile sınırlı; yalnızca açık Enter/Çalıştır
  // ile çalışır, sekmeye gelince kendiliğinden sorgu atmaz
  useCommittedTarget(run, { autoRun: false })

  const overallCfg = result ? (STATUS_CONFIG[result.overall] || STATUS_CONFIG.info) : null

  return (
    <div className="flex flex-col h-full overflow-y-auto">
      {/* Header */}
      <div className="px-8 pt-8 pb-6">
        <div className="flex items-center gap-3 mb-1">
          <div
            className="w-8 h-8 rounded-btn flex items-center justify-center"
            style={{ background: 'var(--secondary-container)' }}
          >
            <Zap className="w-4 h-4" style={{ color: 'var(--primary)' }} />
          </div>
          <h1
            className="text-headline-md font-semibold"
            style={{ color: 'var(--on-surface)', letterSpacing: '-0.01em' }}
          >
            Hızlı Kontrol
          </h1>
        </div>
        <p className="text-body-md" style={{ color: 'var(--on-surface-variant)' }}>
          Alan adı yaz — WHOIS, DNS, SSL, HTTP kontrollerini saniyeler içinde gör
        </p>
      </div>

      {/* Hedef hazır — tek Enter yeter */}
      <div className="px-8 pb-6">
        <div className="flex items-center gap-3">
          <button
            onClick={commitTarget}
            disabled={loading || !target.trim()}
            autoFocus
            className="btn-primary flex-shrink-0 flex items-center gap-2"
          >
            {loading
              ? <><Loader2 className="w-4 h-4 animate-spin" /> Kontrol ediliyor...</>
              : <><Zap className="w-4 h-4" /> {target.trim() ? `${target.trim()} adresini kontrol et` : 'Kontrol Et'}</>
            }
          </button>
          {!target.trim() && (
            <p className="text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>
              Üstteki hedef çubuğuna bir alan adı yazın.
            </p>
          )}
        </div>
      </div>

      {/* Results */}
      {loading && (
        <div className="px-8">
          <div className="rounded-card overflow-hidden" style={{ background: 'var(--surface-card)' }}>
            {[1,2,3,4,5,6].map(i => (
              <div
                key={i}
                className="flex items-center gap-4 px-5 py-3.5 animate-pulse"
                style={{ borderBottom: '1px solid var(--border-card)' }}
              >
                <div className="w-8 h-8 rounded-btn" style={{ background: 'var(--surface-container)' }} />
                <div className="flex-1 flex flex-col gap-1.5">
                  <div className="h-3 rounded w-32" style={{ background: 'var(--surface-container)' }} />
                  <div className="h-3 rounded w-56" style={{ background: 'var(--surface-container)' }} />
                </div>
                <div className="h-5 w-20 rounded" style={{ background: 'var(--surface-container)' }} />
              </div>
            ))}
          </div>
        </div>
      )}

      {result && !loading && (
        <div className="px-8 pb-10 flex flex-col gap-5 slide-up">

          {/* Overall status banner */}
          <div
            className="flex flex-wrap items-center justify-between gap-3 px-5 py-4 rounded-card"
            style={{ background: 'var(--surface-card)' }}
          >
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 min-w-0">
              <div className="flex items-center gap-2">
                <span className={`status-dot ${overallCfg?.dot}`} />
                <p className="text-body-sm font-medium" style={{ color: overallCfg?.color }}>
                  {overallCfg?.label}
                </p>
              </div>
              <span style={{ color: 'var(--on-surface-variant)' }}>·</span>
              <p className="text-body-sm font-mono" style={{ color: 'var(--primary)' }}>
                {result.domain}
              </p>
              <span style={{ color: 'var(--on-surface-variant)' }}>·</span>
              <p className="text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>
                {result.summary}
              </p>
            </div>
            {result.http_status && (
              <code
                className="text-label-md font-mono px-2.5 py-1 rounded"
                style={{
                  background: result.http_status >= 500 ? 'var(--error-row)'
                    : result.http_status >= 400 ? 'var(--warning-container)'
                    : 'var(--secondary-container)',
                  color: result.http_status >= 500 ? 'var(--error-strong)'
                    : result.http_status >= 400 ? 'var(--warning)'
                    : 'var(--primary)',
                }}
              >
                HTTP {result.http_status}
              </code>
            )}
          </div>

          {/* Check rows */}
          <div className="rounded-card overflow-hidden" style={{ background: 'var(--surface-card)' }}>
            {result.checks.map((item, i) => (
              <CheckRow key={i} item={item} />
            ))}
          </div>

          {/* Site önizleme */}
          <SitePreview domain={result.domain} />

          {/* Error analysis — sadece hata varsa */}
          {result.error_analysis && (
            <div>
              <p
                className="text-label-sm font-medium uppercase tracking-wider mb-3"
                style={{ color: 'var(--on-surface-variant)' }}
              >
                Hata Analizi
              </p>
              <ErrorAnalysisPanel
                analysis={result.error_analysis}
                httpStatus={result.http_status}
              />
            </div>
          )}

          {/* Hata yok ama uyarı var */}
          {!result.error_analysis && result.overall === 'warning' && (
            <div
              className="px-5 py-4 rounded-card flex items-center gap-3"
              style={{ background: 'var(--warning-container)' }}
            >
              <AlertTriangle className="w-4 h-4 flex-shrink-0" style={{ color: 'var(--warning)' }} />
              <p className="text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>
                Bazı kontrollerde uyarı mevcut. Detayları yukarıdan inceleyin.
              </p>
            </div>
          )}

          {/* Her şey sağlıklı */}
          {result.overall === 'healthy' && (
            <div
              className="px-5 py-4 rounded-card flex items-center gap-3"
              style={{ background: 'var(--secondary-container)' }}
            >
              <CheckCircle2 className="w-4 h-4 flex-shrink-0" style={{ color: 'var(--primary)' }} />
              <p className="text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>
                Tüm kontroller başarılı. Alan adı sağlıklı görünüyor.
              </p>
            </div>
          )}
        </div>
      )}

      {/* Empty state */}
      {!result && !loading && (
        <div className="flex-1 flex flex-col items-center justify-center pb-20">
          <div
            className="w-16 h-16 rounded-2xl flex items-center justify-center mb-4"
            style={{ background: 'var(--secondary-container)' }}
          >
            <Search className="w-7 h-7 opacity-30" style={{ color: 'var(--primary)' }} />
          </div>
          <p className="text-title-md font-medium mb-1" style={{ color: 'var(--on-surface-variant)' }}>
            Alan adı girin
          </p>
          <p className="text-body-md text-center max-w-xs" style={{ color: 'var(--on-surface-variant)' }}>
            WHOIS, DNS (NS/A/MX), SSL ve HTTP kontrolleri otomatik çalışır
          </p>
        </div>
      )}
    </div>
  )
}
