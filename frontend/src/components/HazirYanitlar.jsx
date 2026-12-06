import { useState, useMemo, useEffect, useRef, useCallback } from 'react'
import {
  MessageSquare, Search, Copy, Check, Pencil, Trash2, Plus, Star,
  X, Download, Globe, Server, Shield, Mail, Network, Database,
  Layers, AlertTriangle, Save, Hash, Tag, Eye, Loader2,
} from 'lucide-react'
import axios from 'axios'
import toast from 'react-hot-toast'
import { useTarget } from '../context/TargetContext'
import { useYonetici } from '../context/YoneticiContext'
import { useHotkeys } from '../hooks/useHotkeys'
import { apiHataMesaji } from '../lib/apiHata'
import { metinRengi } from '../lib/renk'

// ─── Sabit kategoriler (built-in, API'den gelmiyor) ───────────────────────────

const BUILT_IN_CATS = [
  { id: 'Tümü',       label: 'Tümü',       icon: Layers,        color: '#3b7eff' },
  { id: 'Alan Adı',   label: 'Alan Adı',   icon: Globe,         color: '#3b7eff' },
  { id: 'Hosting',    label: 'Hosting',    icon: Server,        color: '#22c55e' },
  { id: 'SSL',        label: 'SSL',        icon: Shield,        color: '#0ea5e9' },
  { id: 'E-posta',    label: 'E-posta',    icon: Mail,          color: '#f59e0b' },
  { id: 'DNS',        label: 'DNS',        icon: Network,       color: '#a855f7' },
  { id: 'Veritabanı', label: 'Veritabanı', icon: Database,      color: '#ef4444' },
  { id: 'Genel',      label: 'Genel',      icon: MessageSquare, color: '#6b7388' },
]

const CAT_COLORS = [
  '#3b7eff','#22c55e','#f59e0b','#a855f7',
  '#ef4444','#0ea5e9','#ec4899','#14b8a6',
]

const trLower = s => s.toLocaleLowerCase('tr-TR')

// ─── Arama vurgulama ──────────────────────────────────────────────────────────

function Highlight({ text, query }) {
  if (!query || !text) return <>{text}</>
  const escaped = query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  let parts
  try { parts = text.split(new RegExp(`(${escaped})`, 'gi')) }
  catch { return <>{text}</> }
  return (
    <>
      {parts.map((p, i) =>
        i % 2 === 1
          ? <mark key={i} style={{ background: 'var(--warning-container)', color: 'var(--warning)', borderRadius: 2, padding: '0 1px' }}>{p}</mark>
          : p
      )}
    </>
  )
}

// ─── Ana bileşen ──────────────────────────────────────────────────────────────

export default function HazirYanitlar() {
  // Okuma herkese açık; ekleme/düzenleme/silme yönetici kimliği ister.
  // Kapının KENDİSİ Nginx'te (`limit_except GET HEAD`) — buradaki bayrak
  // yalnızca çalışmayacak düğmeleri gizlemek için. Bayrağı elle açmak
  // hiçbir şey kazandırmaz, istek yine 401 döner.
  const { yonetici } = useYonetici()
  const [responses,   setResponses]   = useState([])
  const [customCats,  setCustomCats]  = useState([])   // { id, name, color }
  const [loading,     setLoading]     = useState(true)
  const [savingId,    setSavingId]    = useState(null)  // şu an API çağrısı yapılan kart id'si

  const [activeCat,  setActiveCat]  = useState('Tümü')
  const [detailId,   setDetailId]   = useState(null)
  const [copiedId,   setCopiedId]   = useState(null)
  const [modal,      setModal]      = useState(null)
  const [addCatMode, setAddCatMode] = useState(false)
  const [newCatName, setNewCatName] = useState('')

  // Filtre artık üstteki hedef çubuğunda yaşıyor (TargetBar) — eski "/" kısayolu
  // ve yerel arama kutusu bu yüzden kaldırıldı
  const { filter: query, setFilter: setQuery } = useTarget()

  const newCatRef = useRef(null)

  // ── API yükle ──────────────────────────────────────────────────────────────

  const loadAll = useCallback(async () => {
    // Bağımsız istekler — biri hata verse diğeri yüklenmeye devam eder
    const [rRes, kRes] = await Promise.allSettled([
      axios.get('/api/hazir-yanitlar'),
      axios.get('/api/hazir-yanitlar/kategoriler'),
    ])
    if (rRes.status === 'fulfilled') setResponses(rRes.value.data)
    if (kRes.status === 'fulfilled') setCustomCats(kRes.value.data)
    // Hatalar eskiden sessizce yutuluyordu: kullanıcı boş bir liste görüp
    // "yanıtlar silinmiş" sanıyordu.
    if (rRes.status === 'rejected') {
      toast.error(apiHataMesaji(rRes.reason, 'Hazır yanıtlar yüklenemedi'))
    }
    setLoading(false)
  }, [])

  useEffect(() => { loadAll() }, [loadAll])

  useEffect(() => {
    if (addCatMode) newCatRef.current?.focus()
  }, [addCatMode])

  // ── Türev veriler ──────────────────────────────────────────────────────────

  const allCats = useMemo(() => [
    ...BUILT_IN_CATS,
    ...customCats.map(c => ({ id: c.name, label: c.name, icon: Tag, color: c.color, custom: true, dbId: c.id })),
  ], [customCats])

  const CAT_META = useMemo(() => Object.fromEntries(allCats.map(c => [c.id, c])), [allCats])

  const catCounts = useMemo(() => {
    const m = {}
    responses.forEach(r => { m[r.category] = (m[r.category] || 0) + 1 })
    return m
  }, [responses])

  // Arama varsa kategori filtresi yok — tüm yanıtlarda ara
  const filtered = useMemo(() => {
    const q = trLower(query.trim())
    if (q) {
      return responses.filter(r =>
        trLower(r.title).includes(q) ||
        trLower(r.content).includes(q) ||
        trLower(r.category).includes(q)
      )
    }
    if (activeCat === 'Tümü') return [...responses]
    return responses.filter(r => r.category === activeCat)
  }, [responses, activeCat, query])

  const grouped = useMemo(() => {
    if (activeCat !== 'Tümü' || query.trim()) return null
    const pinned = filtered.filter(r => r.is_pinned)
    const byCat = {}
    allCats.filter(c => c.id !== 'Tümü').forEach(c => {
      const items = filtered.filter(r => r.category === c.id && !r.is_pinned)
      if (items.length) byCat[c.id] = items
    })
    return { pinned, byCat }
  }, [filtered, activeCat, query, allCats])

  const pinCount = responses.filter(r => r.is_pinned).length

  // ── Mutators ──────────────────────────────────────────────────────────────

  const handleSave = useCallback(async (form, id = null) => {
    try {
      if (id) {
        const { data } = await axios.put(`/api/hazir-yanitlar/${id}`, form)
        setResponses(prev => prev.map(r => r.id === id ? data : r))
      } else {
        const { data } = await axios.post('/api/hazir-yanitlar', form)
        setResponses(prev => [data, ...prev])
      }
      setModal(null)
    } catch (err) {
      toast.error(apiHataMesaji(err, 'Yanıt kaydedilemedi'))
    }
  }, [])

  const handleDelete = useCallback(async id => {
    try {
      await axios.delete(`/api/hazir-yanitlar/${id}`)
      setResponses(prev => prev.filter(r => r.id !== id))
      if (detailId === id) setDetailId(null)
      toast.success('Yanıt silindi')
    } catch (err) {
      toast.error(apiHataMesaji(err, 'Yanıt silinemedi'))
    }
  }, [detailId])

  const handleCopy = useCallback(r => {
    navigator.clipboard.writeText(r.content).then(async () => {
      setCopiedId(r.id)
      setTimeout(() => setCopiedId(null), 1800)

      // Sayaç YALNIZCA yöneticide artırılır. `/use` bir POST, yani Nginx'in
      // `limit_except GET HEAD` bloğunun içinde: anonim çağrı 401 döner ve
      // tarayıcı Basic Auth PENCERESİNİ AÇAR. Kopyalamak okuma gibi bir eylem;
      // orada parola sorulması kabul edilemez, o yüzden istek hiç atılmıyor.
      //
      // Bedeli: anonim kopyalamalar sayılmıyor, "N kez kullanıldı" yalnızca
      // yönetici kopyalarını gösteriyor. Herkesin sayılması istenirse çözüm
      // arayüzde değil Nginx'te: `location ~ ^/api/hazir-yanitlar/[0-9]+/use$`
      // bloğunu auth'suz tanımlamak yeterli (sayaç artırmak zararsız, uç zaten
      // 60/dakika sınırlı).
      if (!yonetici) return
      try {
        const { data } = await axios.post(`/api/hazir-yanitlar/${r.id}/use`)
        setResponses(prev => prev.map(x => x.id === r.id ? data : x))
      } catch {
        // Sayaç kozmetik; kopyalama başarılı olduğu için kullanıcıyı rahatsız etme.
      }
    })
  }, [yonetici])

  const handlePin = useCallback(async id => {
    setSavingId(id)
    try {
      const { data } = await axios.patch(`/api/hazir-yanitlar/${id}/pin`)
      setResponses(prev => prev.map(r => r.id === id ? data : r))
    } catch (err) {
      toast.error(apiHataMesaji(err, 'Sabitleme değiştirilemedi'))
    } finally {
      setSavingId(null)
    }
  }, [])

  const handleExport = useCallback(() => {
    const text = responses.map(r => `=== ${r.title} ===\n${r.content}`).join('\n\n')
    const url  = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }))
    Object.assign(document.createElement('a'), { href: url, download: 'hazir_yanitlar.txt' }).click()
    URL.revokeObjectURL(url)
  }, [responses])

  const handleAddCat = useCallback(async () => {
    const name = newCatName.trim()
    if (!name || allCats.some(c => trLower(c.id) === trLower(name))) return
    const color = CAT_COLORS[customCats.length % CAT_COLORS.length]
    try {
      const { data } = await axios.post('/api/hazir-yanitlar/kategoriler', { name, color })
      setCustomCats(prev => [...prev, data])
      setNewCatName('')
      setAddCatMode(false)
    } catch (err) {
      toast.error(apiHataMesaji(err, 'Kategori eklenemedi'))
    }
  }, [newCatName, allCats, customCats])

  const handleDeleteCat = useCallback(async (dbId, catName) => {
    try {
      await axios.delete(`/api/hazir-yanitlar/kategoriler/${dbId}`)
      setCustomCats(prev => prev.filter(c => c.id !== dbId))
      if (activeCat === catName) setActiveCat('Tümü')
    } catch (err) {
      toast.error(apiHataMesaji(err, 'Kategori silinemedi'))
    }
  }, [activeCat])

  const detailResponse = detailId ? responses.find(r => r.id === detailId) : null

  const mkCard = r => ({
    r, catMeta: CAT_META, yonetici,
    isCopied:  copiedId === r.id,
    isPinned:  r.is_pinned,
    isSaving:  savingId === r.id,
    useCount:  r.use_count,
    query,
    onClick:  () => setDetailId(r.id),
    onCopy:   () => handleCopy(r),
    onPin:    () => handlePin(r.id),
    onEdit:   () => setModal({ mode: 'edit', response: r }),
    onDelete: () => handleDelete(r.id),
  })

  // ── Render ─────────────────────────────────────────────────────────────────

  if (loading) {
    return (
      <div className="flex h-full items-center justify-center">
        <div className="flex flex-col items-center gap-3">
          <Loader2 className="w-8 h-8 animate-spin" style={{ color: 'var(--primary)' }} />
          <p className="text-body-md" style={{ color: 'var(--on-surface-variant)' }}>Yanıtlar yükleniyor…</p>
        </div>
      </div>
    )
  }

  return (
    <>
      <div className="flex h-full overflow-hidden">

        {/* ═══ SOL SIDEBAR ════════════════════════════════════════════ */}
        <aside className="flex flex-col w-56 flex-shrink-0 h-full"
          style={{ background: 'var(--surface-card)', borderRight: '1px solid var(--border-card)' }}>

          {/* Başlık */}
          <div className="px-4 pt-5 pb-3 flex-shrink-0">
            <div className="flex items-center gap-2 mb-0.5">
              <div className="w-6 h-6 rounded flex items-center justify-center"
                style={{ background: 'var(--warning-container)' }}>
                <MessageSquare className="w-3.5 h-3.5" style={{ color: 'var(--warning)' }} />
              </div>
              <p className="text-body-sm font-semibold" style={{ color: 'var(--on-surface)' }}>Hazır Yanıtlar</p>
            </div>
            <p className="text-label-sm pl-8" style={{ color: 'var(--on-surface-variant)' }}>
              {responses.length} yanıt{pinCount > 0 ? ` · ${pinCount} sabitlenmiş` : ''}
            </p>
          </div>

          {/* Arama üstteki hedef çubuğuna taşındı ("/" ile odaklanır) */}

          {/* Kategoriler */}
          <nav className="flex-1 overflow-y-auto px-2 pb-2">
            <div className="flex items-center justify-between px-2 pt-1 pb-1.5">
              <p className="text-label-sm font-medium uppercase tracking-wider" style={{ color: 'var(--on-surface-variant)' }}>
                Kategoriler
              </p>
              {yonetici && (
                <button
                  onClick={() => { setAddCatMode(v => !v); setNewCatName('') }}
                  className="w-5 h-5 rounded flex items-center justify-center transition-colors hover:opacity-80"
                  style={{ background: addCatMode ? 'var(--secondary-container)' : 'var(--surface-container)', color: addCatMode ? 'var(--primary)' : 'var(--on-surface-variant)' }}
                  title="Yeni kategori ekle"
                >
                  {addCatMode ? <X className="w-3 h-3" /> : <Plus className="w-3 h-3" />}
                </button>
              )}
            </div>

            {allCats.map(({ id, label, icon: Icon, color, custom, dbId }) => {
              const count    = id === 'Tümü' ? responses.length : (catCounts[id] || 0)
              const isActive = activeCat === id && !query
              if (count === 0 && id !== 'Tümü' && !custom) return null
              return (
                <div key={id} className="group/catrow flex items-center mb-0.5">
                  <button
                    onClick={() => { setActiveCat(id); setQuery('') }}
                    className="flex-1 flex items-center gap-2.5 px-2.5 py-2 rounded-btn text-left transition-all"
                    style={isActive ? { background: `${color}15`, color: metinRengi(color) } : { color: 'var(--on-surface-variant)' }}
                  >
                    <Icon className="w-3.5 h-3.5 flex-shrink-0" />
                    <span className="flex-1 text-body-sm font-medium truncate">{label}</span>
                    <span className="text-label-sm px-1.5 py-0.5 rounded tabular-nums"
                      style={isActive
                        ? { background: `${color}22`, color: metinRengi(color) }
                        : { background: 'var(--surface-container)', color: 'var(--on-surface-variant)' }}>
                      {count}
                    </span>
                  </button>
                  {custom && yonetici && (
                    <button
                      onClick={() => handleDeleteCat(dbId, id)}
                      className="opacity-0 group-hover/catrow:opacity-100 transition-opacity w-5 h-5 flex items-center justify-center rounded hover:opacity-60 ml-0.5 flex-shrink-0"
                      style={{ color: 'var(--on-surface-variant)' }}
                      title="Kategoriyi sil"
                    >
                      <X className="w-3 h-3" />
                    </button>
                  )}
                </div>
              )
            })}

            {/* Yeni kategori formu */}
            {addCatMode && yonetici && (
              <div className="mt-1 px-1">
                <div className="flex items-center gap-1.5">
                  <input
                    ref={newCatRef}
                    type="text"
                    className="flex-1 text-body-sm rounded-btn px-2.5 py-1.5 outline-none"
                    style={{ background: 'var(--surface-container)', border: '1px solid var(--border-card)', color: 'var(--on-surface)' }}
                    placeholder="Kategori adı…"
                    value={newCatName}
                    onChange={e => setNewCatName(e.target.value)}
                    onKeyDown={e => {
                      if (e.key === 'Enter') handleAddCat()
                      if (e.key === 'Escape') { setAddCatMode(false); setNewCatName('') }
                    }}
                    maxLength={30}
                  />
                  <button
                    onClick={handleAddCat}
                    disabled={!newCatName.trim()}
                    className="w-7 h-7 rounded-btn flex items-center justify-center transition-colors disabled:opacity-40"
                    style={{ background: 'var(--secondary-container)', color: 'var(--primary)' }}
                  >
                    <Check className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            )}
          </nav>

          {/* Alt butonlar */}
          <div className="px-3 py-3 flex-shrink-0 flex flex-col gap-2"
            style={{ borderTop: '1px solid var(--border-card)' }}>
            {yonetici && (
              <button onClick={() => setModal({ mode: 'add' })}
                className="btn-primary w-full flex items-center justify-center gap-2 text-body-sm">
                <Plus className="w-4 h-4" />Yeni Yanıt
              </button>
            )}
            <button onClick={handleExport}
              className="btn-ghost w-full flex items-center justify-center gap-2 text-label-sm">
              <Download className="w-3.5 h-3.5" />Dışa Aktar
            </button>
          </div>
        </aside>

        {/* ═══ İÇERİK ALANI ═══════════════════════════════════════════ */}
        <div className="flex-1 flex flex-col min-w-0 overflow-hidden">

          {/* Üst bar */}
          <div className="px-6 pt-5 pb-3 flex-shrink-0 flex items-center justify-between"
            style={{ background: 'var(--surface-card)', borderBottom: '1px solid var(--border-card)' }}>
            <div className="flex items-center gap-2.5">
              {!query && activeCat !== 'Tümü' && (() => {
                const m = CAT_META[activeCat]; const Icon = m?.icon
                return Icon ? <Icon className="w-4 h-4" style={{ color: m.color }} /> : null
              })()}
              <h2 className="text-headline-md font-semibold" style={{ color: 'var(--on-surface)' }}>
                {query ? `"${query}" sonuçları` : activeCat === 'Tümü' ? 'Tüm Yanıtlar' : activeCat}
              </h2>
              <span className="text-label-sm px-2 py-0.5 rounded tabular-nums"
                style={{ background: 'var(--surface-container)', color: 'var(--on-surface-variant)' }}>
                {filtered.length}
              </span>
              {query && (
                <span className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>tüm kategorilerde</span>
              )}
            </div>
            <div className="flex items-center gap-2">
              {query && (
                <button onClick={() => setQuery('')}
                  className="btn-ghost flex items-center gap-1.5 text-label-sm">
                  <X className="w-3.5 h-3.5" /> Temizle
                </button>
              )}
              {yonetici && (
                <button onClick={() => setModal({ mode: 'add' })}
                  className="btn-ghost flex items-center gap-1.5 text-body-sm">
                  <Plus className="w-4 h-4" /> Yeni
                </button>
              )}
            </div>
          </div>

          {/* Kart listesi */}
          <div className="flex-1 overflow-y-auto px-6 py-4">
            {filtered.length === 0 ? (
              <div className="flex flex-col items-center justify-center py-20">
                <div className="w-14 h-14 rounded-2xl flex items-center justify-center mb-4"
                  style={{ background: 'var(--surface-container)' }}>
                  <Search className="w-6 h-6 opacity-20" style={{ color: 'var(--on-surface)' }} />
                </div>
                <p className="text-title-md font-medium mb-1" style={{ color: 'var(--on-surface)' }}>
                  {query ? 'Sonuç bulunamadı' : 'Bu kategoride yanıt yok'}
                </p>
                <p className="text-body-md" style={{ color: 'var(--on-surface-variant)' }}>
                  {query ? `"${query}" ile eşleşen yanıt bulunamadı`
                    : yonetici ? 'Yeni Yanıt ile ekleyebilirsiniz'
                    : 'Bu kategoriye henüz yanıt eklenmemiş'}
                </p>
                {query && (
                  <button onClick={() => setQuery('')} className="mt-4 btn-ghost text-body-sm">
                    Aramayı temizle
                  </button>
                )}
              </div>
            ) : grouped ? (
              <GroupedContent grouped={grouped} catMeta={CAT_META} mkCard={mkCard} />
            ) : (
              <div className="flex flex-col gap-2">
                {filtered.map(r => (
                  <ResponseCard key={r.id}
                    {...mkCard(r)}
                    showCategory={activeCat === 'Tümü' || !!query}
                  />
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* ═══ DETAY MODALİ ════════════════════════════════════════════ */}
      {detailResponse && (
        <DetailModal
          r={detailResponse}
          catMeta={CAT_META}
          yonetici={yonetici}
          isCopied={copiedId === detailResponse.id}
          isPinned={detailResponse.is_pinned}
          useCount={detailResponse.use_count}
          onClose={() => setDetailId(null)}
          onCopy={() => handleCopy(detailResponse)}
          onPin={() => handlePin(detailResponse.id)}
          onEdit={() => { setDetailId(null); setModal({ mode: 'edit', response: detailResponse }) }}
          onDelete={() => handleDelete(detailResponse.id)}
        />
      )}

      {/* ═══ EKLE / DÜZENLE MODALİ ══════════════════════════════════ */}
      {modal && (
        <ResponseModal
          mode={modal.mode}
          initialData={modal.mode === 'edit' ? modal.response : null}
          categories={allCats.filter(c => c.id !== 'Tümü')}
          onSave={form => handleSave(form, modal.mode === 'edit' ? modal.response.id : null)}
          onClose={() => setModal(null)}
        />
      )}
    </>
  )
}

// ─── Gruplandırılmış içerik ───────────────────────────────────────────────────

function GroupedContent({ grouped, catMeta, mkCard }) {
  const { pinned, byCat } = grouped
  return (
    <div className="flex flex-col gap-6">
      {pinned.length > 0 && (
        <section>
          <SectionHeader icon={Star} label="Sabitlenmiş" count={pinned.length} color="#f59e0b" />
          <div className="flex flex-col gap-2">
            {pinned.map(r => <ResponseCard key={r.id} {...mkCard(r)} showCategory />)}
          </div>
        </section>
      )}
      {Object.entries(byCat).map(([catId, items]) => {
        const meta = catMeta[catId]; if (!meta) return null
        return (
          <section key={catId}>
            <SectionHeader icon={meta.icon} label={catId} count={items.length} color={meta.color} />
            <div className="flex flex-col gap-2">
              {items.map(r => <ResponseCard key={r.id} {...mkCard(r)} />)}
            </div>
          </section>
        )
      })}
    </div>
  )
}

function SectionHeader({ icon: Icon, label, count, color }) {
  return (
    <div className="flex items-center gap-2 mb-3">
      <Icon className="w-3.5 h-3.5" style={{ color, ...(label === 'Sabitlenmiş' ? { fill: color } : {}) }} />
      <span className="text-label-sm font-semibold uppercase tracking-wider" style={{ color: metinRengi(color) }}>{label}</span>
      <span className="text-label-sm tabular-nums" style={{ color: metinRengi(color) }}>({count})</span>
      <div className="flex-1 h-px ml-1" style={{ background: `${color}25` }} />
    </div>
  )
}

// ─── Yanıt kartı ─────────────────────────────────────────────────────────────

function ResponseCard({
  r, catMeta, yonetici, isCopied, isPinned, isSaving, useCount, showCategory, query,
  onClick, onCopy, onPin, onEdit, onDelete,
}) {
  const [confirmDelete, setConfirmDelete] = useState(false)
  const color   = catMeta[r.category]?.color ?? '#6b7388'
  const preview = r.content.slice(0, 180)
  const isLong  = r.content.length > 180

  return (
    <article
      onClick={() => { if (!confirmDelete) onClick() }}
      className="group relative rounded-card overflow-hidden transition-all cursor-pointer"
      style={{
        background: 'var(--surface-card)',
        border:     `1px solid ${isCopied ? color + '55' : 'var(--border-card)'}`,
        borderLeft: `3px solid ${isCopied ? color : color + '50'}`,
        boxShadow:  'none',
      }}
      onMouseEnter={e => {
        e.currentTarget.style.borderLeftColor = color
        e.currentTarget.style.boxShadow = 'none'
        e.currentTarget.style.transform = 'translateY(-1px)'
      }}
      onMouseLeave={e => {
        e.currentTarget.style.borderLeftColor = isCopied ? color : color + '50'
        e.currentTarget.style.boxShadow = 'none'
        e.currentTarget.style.transform = ''
      }}
    >
      <div className="px-4 py-3">
        <div className="flex items-start justify-between gap-2 mb-1.5">
          <div className="flex items-center gap-2 flex-1 min-w-0">
            {isPinned && <Star className="w-3 h-3 flex-shrink-0" style={{ color: 'var(--warning)', fill: 'var(--warning)' }} />}
            <h3 className="text-body-sm font-semibold leading-snug" style={{ color: 'var(--on-surface)' }}>
              <Highlight text={r.title} query={query} />
            </h3>
          </div>
          {!confirmDelete && (
            <div className="flex items-center gap-0.5 flex-shrink-0 opacity-0 group-hover:opacity-100 transition-opacity"
              onClick={e => e.stopPropagation()}>
              <ActionBtn onClick={e => { e.stopPropagation(); onCopy() }} title="Hızlı kopyala" color="var(--on-surface-variant)">
                <Copy className="w-3.5 h-3.5" />
              </ActionBtn>
              {yonetici && (
                <>
                  <ActionBtn onClick={e => { e.stopPropagation(); onPin() }} title={isPinned ? 'Sabitlemeyi kaldır' : 'Sabitle'}
                    color={isPinned ? 'var(--warning)' : 'var(--on-surface-variant)'}>
                    {isSaving
                      ? <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      : <Star className="w-3.5 h-3.5" style={isPinned ? { fill: 'var(--warning)' } : {}} />
                    }
                  </ActionBtn>
                  <ActionBtn onClick={e => { e.stopPropagation(); onEdit() }} title="Düzenle" color="var(--on-surface-variant)">
                    <Pencil className="w-3.5 h-3.5" />
                  </ActionBtn>
                  <ActionBtn onClick={e => { e.stopPropagation(); setConfirmDelete(true) }} title="Sil" color="var(--on-surface-variant)">
                    <Trash2 className="w-3.5 h-3.5" />
                  </ActionBtn>
                </>
              )}
            </div>
          )}
        </div>

        {showCategory && (
          <span className="inline-block text-label-sm px-2 py-0.5 rounded mb-2 font-medium"
            style={{ background: `${color}15`, color: metinRengi(color) }}>
            {r.category}
          </span>
        )}

        <p className="text-body-sm" style={{
          color: 'var(--on-surface-variant)', lineHeight: '1.6',
          display: '-webkit-box', WebkitLineClamp: 3,
          WebkitBoxOrient: 'vertical', overflow: 'hidden',
        }}>
          <Highlight text={preview + (isLong ? '…' : '')} query={query} />
        </p>

        <div className="flex items-center justify-between mt-2">
          <div className="flex items-center gap-3">
            {useCount > 0 && (
              <span className="flex items-center gap-1 text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>
                <Hash className="w-3 h-3" />{useCount}
              </span>
            )}
            <span className="flex items-center gap-1 text-label-sm opacity-0 group-hover:opacity-100 transition-opacity"
              style={{ color: 'var(--on-surface-variant)' }}>
              <Eye className="w-3 h-3" />Görüntüle
            </span>
          </div>
          {isCopied && (
            <span className="flex items-center gap-1 text-label-sm font-medium animate-fade-in" style={{ color: 'var(--on-success-container)' }}>
              <Check className="w-3.5 h-3.5" />Kopyalandı!
            </span>
          )}
        </div>

        {confirmDelete && (
          <div className="mt-3 flex items-center gap-2 px-3 py-2.5 rounded-btn"
            style={{ background: 'var(--error-row)', border: '1px solid var(--error-border)' }}
            onClick={e => e.stopPropagation()}>
            <AlertTriangle className="w-3.5 h-3.5 flex-shrink-0" style={{ color: 'var(--error-strong)' }} />
            <p className="text-label-sm flex-1" style={{ color: 'var(--error-strong)' }}>Silinsin mi?</p>
            <button onClick={e => { e.stopPropagation(); onDelete() }}
              className="text-label-sm font-semibold px-2 py-1 rounded"
              style={{ background: 'var(--error-row)', color: 'var(--error-strong)' }}>Sil</button>
            <button onClick={e => { e.stopPropagation(); setConfirmDelete(false) }}
              className="text-label-sm px-2 py-1 rounded"
              style={{ color: 'var(--on-surface-variant)' }}>İptal</button>
          </div>
        )}
      </div>
    </article>
  )
}

function ActionBtn({ onClick, title, color, children }) {
  return (
    <button onClick={onClick} title={title}
      className="p-1.5 rounded transition-colors hover:opacity-70"
      style={{ color }}>
      {children}
    </button>
  )
}

// ─── Detay modalı ─────────────────────────────────────────────────────────────

function DetailModal({ r, catMeta, yonetici, isCopied, isPinned, useCount, onClose, onCopy, onPin, onEdit, onDelete }) {
  const color = catMeta[r.category]?.color ?? '#6b7388'
  const [confirmDelete, setConfirmDelete] = useState(false)

  // Scope stack sayesinde iki modal açıkken Escape yalnızca üsttekini kapatır
  useHotkeys({ escape: () => onClose() })

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-6"
      style={{ background: 'color-mix(in srgb, var(--on-surface) 32%, transparent)', backdropFilter: 'blur(6px)' }}
      onClick={onClose}>
      <div
        className="w-full max-w-2xl max-h-[80vh] flex flex-col rounded-xl overflow-hidden animate-slide-up"
        style={{ background: 'var(--surface-card)', boxShadow: 'none', borderTop: `4px solid ${color}` }}
        onClick={e => e.stopPropagation()}
      >
        <div className="px-6 py-5 flex-shrink-0" style={{ borderBottom: '1px solid var(--border-card)' }}>
          <div className="flex items-start justify-between gap-3">
            <div className="flex-1 min-w-0">
              <div className="flex items-center gap-2 mb-2">
                <span className="text-label-sm px-2 py-0.5 rounded font-medium"
                  style={{ background: `${color}15`, color: metinRengi(color) }}>{r.category}</span>
                {isPinned && (
                  <span className="flex items-center gap-1 text-label-sm" style={{ color: 'var(--warning)' }}>
                    <Star className="w-3 h-3" style={{ fill: 'var(--warning)' }} />Sabitlenmiş
                  </span>
                )}
                {useCount > 0 && (
                  <span className="flex items-center gap-1 text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>
                    <Hash className="w-3 h-3" />{useCount} kez kullanıldı
                  </span>
                )}
              </div>
              <h2 className="text-title-lg font-semibold leading-snug" style={{ color: 'var(--on-surface)' }}>{r.title}</h2>
            </div>
            <button onClick={onClose} className="p-2 rounded-btn transition-colors flex-shrink-0 hover:opacity-70"
              style={{ color: 'var(--on-surface-variant)', background: 'var(--surface-container)' }}>
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto px-6 py-5">
          <p className="text-body-md whitespace-pre-wrap leading-relaxed select-text"
            style={{ color: 'var(--on-surface-variant)', lineHeight: '1.8' }}>
            {r.content}
          </p>
        </div>

        <div className="px-6 py-4 flex-shrink-0 flex items-center justify-between flex-wrap gap-3"
          style={{ borderTop: '1px solid var(--border-card)', background: 'var(--surface-container-low)' }}>
          <div className="flex items-center gap-2 flex-wrap">
            {yonetici && <>
            <button onClick={onPin}
              className="flex items-center gap-1.5 px-3 py-2 rounded-btn text-body-sm transition-colors"
              style={isPinned ? { background: 'var(--warning-container)', color: 'var(--warning)' } : { background: 'var(--surface-container)', color: 'var(--on-surface-variant)' }}>
              <Star className="w-3.5 h-3.5" style={isPinned ? { fill: 'var(--warning)' } : {}} />
              {isPinned ? 'Sabitleme kaldır' : 'Sabitle'}
            </button>
            <button onClick={onEdit}
              className="flex items-center gap-1.5 px-3 py-2 rounded-btn text-body-sm transition-colors"
              style={{ background: 'var(--surface-container)', color: 'var(--on-surface-variant)' }}>
              <Pencil className="w-3.5 h-3.5" />Düzenle
            </button>
            {!confirmDelete ? (
              <button onClick={() => setConfirmDelete(true)}
                className="flex items-center gap-1.5 px-3 py-2 rounded-btn text-body-sm"
                style={{ background: 'var(--surface-container)', color: 'var(--on-surface-variant)' }}>
                <Trash2 className="w-3.5 h-3.5" />Sil
              </button>
            ) : (
              <div className="flex items-center gap-2">
                <button onClick={onDelete}
                  className="flex items-center gap-1.5 px-3 py-2 rounded-btn text-body-sm"
                  style={{ background: 'var(--error-row)', color: 'var(--error-strong)' }}>
                  <AlertTriangle className="w-3.5 h-3.5" />Evet, sil
                </button>
                <button onClick={() => setConfirmDelete(false)} className="px-3 py-2 rounded-btn text-body-sm"
                  style={{ color: 'var(--on-surface-variant)' }}>İptal</button>
              </div>
            )}
            </>}
          </div>
          <button onClick={onCopy}
            className="flex items-center gap-2 px-6 py-2.5 rounded-btn font-semibold text-body-md transition-all"
            style={isCopied
              ? { background: 'var(--success-container)', color: 'var(--on-success-container)' }
              : { background: 'var(--primary)', color: 'var(--on-primary)', boxShadow: 'none' }}>
            {isCopied ? <><Check className="w-4 h-4" />Kopyalandı!</> : <><Copy className="w-4 h-4" />Kopyala</>}
          </button>
        </div>
      </div>
    </div>
  )
}

// ─── Ekle / Düzenle modalı ────────────────────────────────────────────────────

function ResponseModal({ mode, initialData, categories, onSave, onClose }) {
  const [title,    setTitle]    = useState(initialData?.title    ?? '')
  const [content,  setContent]  = useState(initialData?.content  ?? '')
  const [category, setCategory] = useState(initialData?.category ?? (categories[0]?.id ?? 'Genel'))
  const [saving,   setSaving]   = useState(false)

  // Scope stack sayesinde iki modal açıkken Escape yalnızca üsttekini kapatır
  useHotkeys({ escape: () => onClose() })

  const canSave = title.trim() && content.trim() && !saving

  const handleSubmit = async () => {
    if (!canSave) return
    setSaving(true)
    await onSave({ title: title.trim(), content: content.trim(), category })
    setSaving(false)
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-6"
      style={{ background: 'color-mix(in srgb, var(--on-surface) 32%, transparent)', backdropFilter: 'blur(6px)' }}
      onClick={onClose}>
      <div className="w-full max-w-lg rounded-xl overflow-hidden animate-slide-up"
        style={{ background: 'var(--surface-card)', boxShadow: 'none' }}
        onClick={e => e.stopPropagation()}>

        <div className="px-6 py-4 flex items-center justify-between"
          style={{ borderBottom: '1px solid var(--border-card)' }}>
          <h2 className="text-title-md font-semibold" style={{ color: 'var(--on-surface)' }}>
            {mode === 'add' ? 'Yeni Yanıt Ekle' : 'Yanıtı Düzenle'}
          </h2>
          <button onClick={onClose} className="p-1.5 rounded hover:opacity-70" style={{ color: 'var(--on-surface-variant)' }}>
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="px-6 py-5 flex flex-col gap-4">
          <div>
            <label className="text-label-sm font-medium block mb-1.5" style={{ color: 'var(--on-surface-variant)' }}>Başlık</label>
            <input type="text" value={title} onChange={e => setTitle(e.target.value)}
              className="input-field" placeholder="Yanıt başlığı…" maxLength={120} />
          </div>
          <div>
            <label className="text-label-sm font-medium block mb-1.5" style={{ color: 'var(--on-surface-variant)' }}>Kategori</label>
            <select value={category} onChange={e => setCategory(e.target.value)}
              className="input-field" style={{ cursor: 'pointer' }}>
              {categories.map(c => <option key={c.id} value={c.id}>{c.label}</option>)}
            </select>
          </div>
          <div>
            <label className="text-label-sm font-medium block mb-1.5" style={{ color: 'var(--on-surface-variant)' }}>İçerik</label>
            <textarea value={content} onChange={e => setContent(e.target.value)}
              className="textarea-field" placeholder="Hazır yanıt metni…" style={{ minHeight: 140 }} />
          </div>
        </div>

        <div className="px-6 py-4 flex items-center justify-end gap-3"
          style={{ borderTop: '1px solid var(--border-card)', background: 'var(--surface-container-low)' }}>
          <button onClick={onClose} className="btn-ghost">İptal</button>
          <button onClick={handleSubmit} disabled={!canSave} className="btn-primary flex items-center gap-2">
            {saving ? <Loader2 className="w-4 h-4 animate-spin" /> : <Save className="w-4 h-4" />}
            {mode === 'add' ? 'Ekle' : 'Kaydet'}
          </button>
        </div>
      </div>
    </div>
  )
}
