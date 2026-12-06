import { useEffect, useRef, useState } from 'react'
import {
  FolderOpen, Plug, X, RefreshCw, FolderPlus, Upload,
  Star, Loader2, AlertTriangle, ShieldAlert,
} from 'lucide-react'
import toast from 'react-hot-toast'
import { useTarget } from '../../context/TargetContext'
import { useSavedConnections } from '../../hooks/useSavedConnections'
import { useFtpSession, joinPath, parentPath, FTP_VARSAYILAN_PORT } from '../../hooks/useFtpSession'
import { useHotkeys } from '../../hooks/useHotkeys'
import RemoteWindowFrame from '../remote/RemoteWindowFrame'
import SavedConnectionsList from '../remote/SavedConnectionsList'
import ConnectionHeader from '../remote/ConnectionHeader'
import Breadcrumb from './Breadcrumb'
import FileTable from './FileTable'
import InlineEditor from './InlineEditor'
import { DropOverlay, UploadQueue } from './UploadDrop'
import { apiHataMesaji } from '../../lib/apiHata'

const EDIT_LIMIT = 1024 * 1024  // backend MAX_INLINE_EDIT_BYTES ile uyumlu
const VARSAYILAN_PORT = String(FTP_VARSAYILAN_PORT)
const BOS_FORM = { host: '', port: VARSAYILAN_PORT, username: '', password: '' }

// Araç yalnızca düz FTP konuşur. Teknisyen alışkanlıkla SFTP/FTPS portu
// girerse bağlantı denemeden önce neden çalışmayacağını söyle.
const PORT_IPUCU = {
  '22': '22 SSH/SFTP portudur — FTP genellikle 21 numaralı porttadır.',
  '990': '990 örtük FTPS portudur — bu araç yalnızca düz FTP destekler (genellikle 21).',
}

// Aralık 2026 öncesi kayıtlar SFTP bağlantısıydı (protocol alanı yok, port
// çoğunlukla 22). Seçildiğinde port 22'yi doldurup kesin başarısız olacak bir
// FTP denemesi yaptırmasınlar: FTP'nin varsayılan portuna taşınır.
const eskiKaydiTasi = (c) => (c && c.host
  ? (c.protocol === 'ftp' ? c : { host: c.host, username: c.username, port: VARSAYILAN_PORT, protocol: 'ftp' })
  : null)

// Küçük eylem diyaloğu (yeni klasör / yeniden adlandır / chmod / silme onayı)
function ActionDialog({ title, label, initial = '', placeholder, confirmLabel, danger, message, onConfirm, onClose }) {
  const [value, setValue] = useState(initial)
  const inputRef = useRef(null)
  useEffect(() => { inputRef.current?.focus(); inputRef.current?.select() }, [])
  useHotkeys({ escape: () => onClose() })

  const confirm = () => onConfirm(value.trim())

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-6"
      style={{ background: 'color-mix(in srgb, var(--on-surface) 32%, transparent)', backdropFilter: 'blur(4px)' }} onClick={onClose}>
      <div className="w-full max-w-sm rounded-xl p-5 animate-slide-up"
        style={{ background: 'var(--surface-card)', boxShadow: 'none' }}
        onClick={e => e.stopPropagation()}>
        <p className="text-body-md font-semibold mb-3" style={{ color: 'var(--on-surface)' }}>{title}</p>
        {message && (
          <p className="text-body-sm mb-3 flex items-start gap-2" style={{ color: 'var(--on-surface-variant)' }}>
            {danger && <AlertTriangle className="w-4 h-4 mt-0.5 flex-shrink-0" style={{ color: 'var(--error-strong)' }} />}
            {message}
          </p>
        )}
        {label != null && (
          <>
            <label className="text-label-sm mb-1.5 block" style={{ color: 'var(--on-surface-variant)' }}>{label}</label>
            <input
              ref={inputRef}
              type="text"
              className="input-field w-full font-mono mb-4"
              value={value}
              placeholder={placeholder}
              onChange={e => setValue(e.target.value)}
              onKeyDown={e => e.key === 'Enter' && confirm()}
            />
          </>
        )}
        <div className="flex justify-end gap-2">
          <button onClick={onClose} className="px-3 py-2 rounded-btn text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>
            İptal
          </button>
          <button
            onClick={confirm}
            className="px-4 py-2 rounded-btn text-body-sm font-medium"
            style={danger
              ? { background: 'var(--error-row)', color: 'var(--error-strong)' }
              : { background: 'var(--primary)', color: 'var(--on-primary)' }}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  )
}

export default function FTPManager() {
  const ftp = useFtpSession()
  const [form, setForm] = useState(BOS_FORM)
  const [dialog, setDialog] = useState(null)       // { type, entry? }
  const [editorPath, setEditorPath] = useState(null)
  const [uploads, setUploads] = useState([])
  const [dragActive, setDragActive] = useState(false)
  const [bookmarks, setBookmarks] = useState([])
  const [bookmarksOpen, setBookmarksOpen] = useState(false)
  const fileInputRef = useRef(null)
  const dragCounter = useRef(0)

  const saved = useSavedConnections(
    'ftp_saved_connections',
    (a, b) => a.host === b.host && a.port === b.port && a.username === b.username,
    8,
    eskiKaydiTasi,
  )

  // Paylaşılan hedefi TEK YÖNLÜ tüket: mount'ta host alanına ön-doldur
  const { target } = useTarget()
  useEffect(() => {
    const t = target.trim()
    if (t) setForm(f => f.host ? f : { ...f, host: t })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const bookmarksKey = ftp.session ? `ftp_bookmarks::${ftp.session.server}` : null
  useEffect(() => {
    if (!bookmarksKey) return
    try { setBookmarks(JSON.parse(localStorage.getItem(bookmarksKey) || '[]')) }
    catch { setBookmarks([]) }
  }, [bookmarksKey])

  const persistBookmarks = (list) => {
    setBookmarks(list)
    if (bookmarksKey) localStorage.setItem(bookmarksKey, JSON.stringify(list.slice(0, 20)))
  }

  const connect = async (overrideForm) => {
    const f = overrideForm || form
    if (!f.host?.trim() || !f.username?.trim()) return
    const ok = await ftp.connect(f)
    if (ok) {
      // Müşterinin FTP şifresi bağlantıdan sonra bileşen durumunda kalmasın
      setForm(prev => ({ ...prev, password: '' }))
      saved.save({
        host: f.host.trim(), port: String(f.port || VARSAYILAN_PORT),
        username: f.username.trim(), protocol: 'ftp',
      })
    }
  }

  const newConnection = () => {
    ftp.disconnect()
    setForm(BOS_FORM)
    setUploads([])
  }

  const portIpucu = PORT_IPUCU[String(form.port).trim()]

  const opError = (err, fallback) => toast.error(apiHataMesaji(err, fallback))

  // ── Dosya eylemleri ────────────────────────────────────────────────────────
  const doMkdir = async (name) => {
    if (!name) return
    try {
      await ftp.mkdir(joinPath(ftp.cwd, name))
      setDialog(null)
      await ftp.refresh()
    } catch (err) { opError(err, 'Dizin oluşturulamadı') }
  }

  const doRename = async (entry, dst) => {
    if (!dst) return
    const dstPath = dst.startsWith('/') ? dst : joinPath(ftp.cwd, dst)
    try {
      await ftp.rename(joinPath(ftp.cwd, entry.name), dstPath)
      setDialog(null)
      await ftp.refresh()
    } catch (err) { opError(err, 'Yeniden adlandırılamadı') }
  }

  const doChmod = async (entry, mode) => {
    if (!/^[0-7]{3,4}$/.test(mode)) { toast.error('Geçersiz mod — örn. 755 veya 0644'); return }
    try {
      await ftp.chmodPath(joinPath(ftp.cwd, entry.name), mode)
      setDialog(null)
      await ftp.refresh()
    } catch (err) { opError(err, 'İzinler değiştirilemedi') }
  }

  const doDelete = async (entry) => {
    try {
      await ftp.remove(joinPath(ftp.cwd, entry.name), entry.type === 'dir')
      setDialog(null)
      await ftp.refresh()
    } catch (err) { opError(err, 'Silinemedi') }
  }

  const doDownload = async (entry) => {
    try { await ftp.download(joinPath(ftp.cwd, entry.name)) }
    catch (err) { opError(err, 'İndirme bileti alınamadı') }
  }

  // ── Yükleme (çoklu + sürükle-bırak) ───────────────────────────────────────
  const uploadFiles = async (fileList) => {
    const files = [...fileList]
    if (!files.length) return
    const targetDir = ftp.cwd
    const items = files.map((f, i) => ({ id: `${Date.now()}-${i}`, name: f.name, pct: 0, status: 'yükleniyor' }))
    setUploads(prev => [...prev, ...items])
    for (let i = 0; i < files.length; i++) {
      const id = items[i].id
      try {
        await ftp.upload(files[i], targetDir, (pct) =>
          setUploads(prev => prev.map(u => u.id === id ? { ...u, pct } : u)))
        setUploads(prev => prev.map(u => u.id === id ? { ...u, pct: 100, status: 'tamam' } : u))
      } catch (err) {
        setUploads(prev => prev.map(u => u.id === id
          ? { ...u, status: 'hata', error: apiHataMesaji(err, 'Yükleme başarısız') } : u))
      }
    }
    await ftp.refresh()
  }

  const onDrop = (e) => {
    e.preventDefault()
    dragCounter.current = 0
    setDragActive(false)
    if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files)
  }

  const isBookmarked = bookmarks.includes(ftp.cwd)
  const toggleBookmark = () => {
    persistBookmarks(isBookmarked ? bookmarks.filter(b => b !== ftp.cwd) : [...bookmarks, ftp.cwd])
  }

  const connected = !!ftp.session

  return (
    <div className="flex flex-col h-full overflow-hidden">
      <ConnectionHeader
        icon={<FolderOpen className="w-4 h-4" style={{ color: 'var(--warning)' }} />}
        iconBg="var(--secondary-container)"
        title="FTP Dosyaları"
        subtitle={connected
          ? `${ftp.session.server} — FTP oturumu aktif`
          : 'Sunucu dosyalarını tarayıcıdan yönetin — FTP (port 21)'}
        showNewConnection={connected}
        onNewConnection={newConnection}
      />

      {/* ── Bağlantı formu ─────────────────────────────────────────────────── */}
      {!connected && (
        <div className="px-8 pb-5 flex-shrink-0 overflow-y-auto">
          <div className="rounded-card p-5" style={{ background: 'var(--surface-card)' }}>
            <div className="flex items-center justify-between mb-4">
              <p className="text-label-sm font-medium" style={{ color: 'var(--on-surface-variant)' }}>
                BAĞLANTI BİLGİLERİ
              </p>
              <span className="text-label-sm px-2 py-0.5 rounded font-mono"
                style={{ background: 'var(--secondary-container)', color: 'var(--primary)' }}>
                FTP
              </span>
            </div>

            <div className="grid grid-cols-3 gap-3 mb-3">
              <div className="col-span-2">
                <label className="text-label-sm mb-1.5 block" style={{ color: 'var(--on-surface-variant)' }}>
                  Sunucu (Host / IP)
                </label>
                <input type="text" className="input-field w-full"
                  placeholder="192.168.1.1 veya sunucu.com"
                  value={form.host}
                  onChange={e => setForm(f => ({ ...f, host: e.target.value }))}
                  onKeyDown={e => e.key === 'Enter' && connect()} />
              </div>
              <div>
                <label className="text-label-sm mb-1.5 block" style={{ color: 'var(--on-surface-variant)' }}>Port</label>
                <input type="number" className="input-field w-full" placeholder={VARSAYILAN_PORT}
                  value={form.port}
                  onChange={e => setForm(f => ({ ...f, port: e.target.value }))}
                  min="1" max="65535" />
              </div>
            </div>

            {portIpucu && (
              <p className="text-label-sm mb-3 flex items-center gap-1.5" style={{ color: 'var(--warning)' }}>
                <AlertTriangle className="w-3.5 h-3.5 flex-shrink-0" />
                {portIpucu}
              </p>
            )}

            <div className="grid grid-cols-2 gap-3 mb-4">
              <div>
                <label className="text-label-sm mb-1.5 block" style={{ color: 'var(--on-surface-variant)' }}>Kullanıcı Adı</label>
                <input type="text" className="input-field w-full" placeholder="root"
                  value={form.username}
                  onChange={e => setForm(f => ({ ...f, username: e.target.value }))}
                  onKeyDown={e => e.key === 'Enter' && connect()}
                  autoComplete="off" spellCheck={false} />
              </div>
              <div>
                <label className="text-label-sm mb-1.5 block" style={{ color: 'var(--on-surface-variant)' }}>Şifre</label>
                <input type="password" className="input-field w-full" placeholder="••••••••"
                  value={form.password}
                  onChange={e => setForm(f => ({ ...f, password: e.target.value }))}
                  onKeyDown={e => e.key === 'Enter' && connect()}
                  // Bu MÜŞTERİNİN şifresi, teknisyenin panel girişi değil:
                  // "current-password" tarayıcıyı onu panel adresi için
                  // kaydetmeye (ve buluta senkronlamaya) davet ediyordu.
                  autoComplete="new-password" data-lpignore="true" data-1p-ignore="true" />
              </div>
            </div>

            {ftp.error && (
              <div className="rounded-btn px-4 py-2.5 mb-4 text-body-sm flex items-start gap-2"
                style={{ background: 'var(--error-row)', color: 'var(--error-strong)', border: '1px solid var(--error-border)' }}>
                <X className="w-4 h-4 mt-0.5 flex-shrink-0" />
                {ftp.error}
              </div>
            )}

            <div className="flex items-center gap-4 flex-wrap">
              <button
                onClick={() => connect()}
                disabled={ftp.connecting || !form.host || !form.username}
                className="btn-primary flex items-center gap-2"
              >
                {ftp.connecting
                  ? <><Loader2 className="w-4 h-4 animate-spin" /> Bağlanıyor…</>
                  : <><Plug className="w-4 h-4" /> Bağlan</>}
              </button>
              <p className="text-label-sm flex items-center gap-1.5" style={{ color: 'var(--on-surface-variant)' }}>
                <ShieldAlert className="w-3.5 h-3.5 flex-shrink-0" />
                FTP şifresizdir: kullanıcı adı, şifre ve dosyalar sunucuya açık metin iletilir.
              </p>
            </div>
          </div>

          <SavedConnectionsList
            items={saved.items}
            icon={<FolderOpen className="w-3.5 h-3.5" style={{ color: 'var(--warning)' }} />}
            iconBg="var(--warning-container)"
            subtitle={(c) => `FTP · port ${c.port}`}
            onSelect={(c) => setForm({ host: c.host, port: c.port, username: c.username, password: '' })}
            onRemove={saved.remove}
          />
        </div>
      )}

      {/* ── Dosya yöneticisi penceresi ─────────────────────────────────────── */}
      <RemoteWindowFrame
        tabIcon={<FolderOpen className="w-3.5 h-3.5 flex-shrink-0" style={{ color: '#f5c04a' }} />}
        tabLabel={connected ? ftp.session.server : 'ftp'}
        isFullscreen={false}
        isConnected={connected}
        isConnecting={ftp.connecting}
        onToggleFullscreen={() => {}}
        onDisconnect={newConnection}
      >
        {!connected ? (
          <div className="flex-1 flex flex-col items-center justify-center gap-3" style={{ background: '#0d0f13' }}>
            <FolderOpen className="w-16 h-16" style={{ color: '#f2f4fa' }} />
            <p className="text-body-md" style={{ color: '#9da5be' }}>FTP bağlantısı bekleniyor</p>
          </div>
        ) : (
          <div
            className="flex-1 min-h-0 flex flex-col relative"
            onDragEnter={(e) => { e.preventDefault(); dragCounter.current += 1; setDragActive(true) }}
            onDragOver={(e) => e.preventDefault()}
            onDragLeave={(e) => {
              e.preventDefault()
              dragCounter.current -= 1
              if (dragCounter.current <= 0) { dragCounter.current = 0; setDragActive(false) }
            }}
            onDrop={onDrop}
          >
            {/* Araç çubuğu */}
            <div className="flex items-center gap-2 px-4 py-2 flex-shrink-0"
              style={{ background: 'var(--surface-card)', borderBottom: '1px solid var(--border-card)' }}>
              <Breadcrumb path={ftp.cwd} onNavigate={(p) => ftp.list(p).catch(() => {})} />
              <div className="flex-1" />
              <ToolbarBtn title="Yenile" onClick={() => ftp.refresh().catch(() => {})}>
                <RefreshCw className="w-3.5 h-3.5" />
              </ToolbarBtn>
              <ToolbarBtn title="Yeni klasör" onClick={() => setDialog({ type: 'mkdir' })}>
                <FolderPlus className="w-3.5 h-3.5" />
              </ToolbarBtn>
              <ToolbarBtn title="Dosya yükle" onClick={() => fileInputRef.current?.click()}>
                <Upload className="w-3.5 h-3.5" />
              </ToolbarBtn>
              <div className="relative">
                <ToolbarBtn
                  title={isBookmarked ? 'Yer imini kaldır' : 'Bu dizini yer imlerine ekle'}
                  onClick={toggleBookmark}
                  onContextMenu={(e) => { e.preventDefault(); setBookmarksOpen(v => !v) }}
                >
                  <Star className="w-3.5 h-3.5" style={isBookmarked ? { fill: 'var(--warning)', color: 'var(--warning)' } : {}} />
                </ToolbarBtn>
              </div>
              {bookmarks.length > 0 && (
                <select
                  className="text-label-sm rounded-btn px-2 py-1 outline-none font-mono"
                  style={{ background: 'var(--surface)', color: 'var(--on-surface-variant)', border: '1px solid var(--border-card)', maxWidth: 180 }}
                  value=""
                  onChange={(e) => { if (e.target.value) ftp.list(e.target.value).catch(() => {}) }}
                  title="Yer imleri"
                >
                  <option value="">Yer imleri…</option>
                  {bookmarks.map(b => <option key={b} value={b}>{b}</option>)}
                </select>
              )}
              <input
                ref={fileInputRef}
                type="file"
                multiple
                className="hidden"
                onChange={(e) => { uploadFiles(e.target.files); e.target.value = '' }}
              />
            </div>

            {/* Hata bandı */}
            {ftp.error && connected && (
              <div className="px-4 py-2 text-body-sm flex-shrink-0 flex items-center gap-2"
                style={{ background: 'var(--error-row)', color: 'var(--error-strong)' }}>
                <AlertTriangle className="w-4 h-4 flex-shrink-0" />
                {ftp.error}
              </div>
            )}

            <FileTable
              entries={ftp.entries}
              cwd={ftp.cwd}
              loading={ftp.loading}
              features={ftp.session.features}
              editableLimit={EDIT_LIMIT}
              onOpenDir={(name) => ftp.list(joinPath(ftp.cwd, name)).catch(() => {})}
              onGoUp={() => ftp.list(parentPath(ftp.cwd)).catch(() => {})}
              onDownload={doDownload}
              onEdit={(e) => setEditorPath(joinPath(ftp.cwd, e.name))}
              onRename={(e) => setDialog({ type: 'rename', entry: e })}
              onChmod={(e) => setDialog({ type: 'chmod', entry: e })}
              onDelete={(e) => setDialog({ type: 'delete', entry: e })}
            />

            <UploadQueue uploads={uploads} onClear={() => setUploads([])} />

            {/* Durum çubuğu */}
            <div className="flex items-center gap-3 px-4 py-1.5 flex-shrink-0"
              style={{ background: 'var(--surface-container-low)', borderTop: '1px solid var(--border-card)' }}>
              <span className="text-label-sm" style={{ color: 'var(--on-surface-variant)' }}>
                {ftp.entries.length} öğe
              </span>
              {ftp.truncated && (
                <span className="text-label-sm flex items-center gap-1" style={{ color: 'var(--warning)' }}>
                  <AlertTriangle className="w-3 h-3" />
                  Liste kırpıldı — dizinde daha fazla girdi var
                </span>
              )}
              <div className="flex-1" />
              <span className="text-label-sm font-mono" style={{ color: 'var(--on-surface-variant)' }}>
                FTP · {ftp.session.features.join(' · ') || 'temel'}
              </span>
            </div>

            <DropOverlay active={dragActive} />
          </div>
        )}
      </RemoteWindowFrame>

      {/* ── Diyaloglar ─────────────────────────────────────────────────────── */}
      {dialog?.type === 'mkdir' && (
        <ActionDialog
          title="Yeni Klasör"
          label={`${ftp.cwd} içinde oluşturulacak klasör adı`}
          placeholder="yeni-klasor"
          confirmLabel="Oluştur"
          onConfirm={doMkdir}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog?.type === 'rename' && (
        <ActionDialog
          title="Yeniden Adlandır / Taşı"
          label="Yeni ad (veya / ile başlayan hedef yol)"
          initial={dialog.entry.name}
          confirmLabel="Uygula"
          onConfirm={(v) => doRename(dialog.entry, v)}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog?.type === 'chmod' && (
        <ActionDialog
          title={`İzinler — ${dialog.entry.name}`}
          label="Sekizlik mod"
          initial={dialog.entry.perm_octal || '644'}
          placeholder="755"
          confirmLabel="Uygula"
          onConfirm={(v) => doChmod(dialog.entry, v)}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog?.type === 'delete' && (
        <ActionDialog
          title="Silinsin mi?"
          message={dialog.entry.type === 'dir'
            ? `"${dialog.entry.name}" dizini ve İÇİNDEKİ HER ŞEY kalıcı olarak silinecek.`
            : `"${dialog.entry.name}" kalıcı olarak silinecek.`}
          confirmLabel="Evet, sil"
          danger
          onConfirm={() => doDelete(dialog.entry)}
          onClose={() => setDialog(null)}
        />
      )}

      {editorPath && (
        <InlineEditor path={editorPath} ftp={ftp} onClose={() => setEditorPath(null)} />
      )}
    </div>
  )
}

function ToolbarBtn({ title, onClick, onContextMenu, children }) {
  return (
    <button
      onClick={onClick}
      onContextMenu={onContextMenu}
      title={title}
      className="p-1.5 rounded-btn hover:bg-black/5 flex-shrink-0"
      style={{ color: 'var(--on-surface-variant)' }}
    >
      {children}
    </button>
  )
}
