import { useEffect, useMemo, useRef, useState } from 'react'
import { Command, CornerDownLeft } from 'lucide-react'
import { COMMANDS } from '../../lib/commands'
import { fuzzyScore } from '../../lib/fuzzy'
import { useHotkeys } from '../../hooks/useHotkeys'

// Ctrl+K komut paleti. Açıkken hotkey yığınının tepesindedir: Escape ve ok
// tuşları yalnızca paleti yönetir, alttaki scope'lara düşmez.
export default function CommandPalette({ onRun, onClose }) {
  const [query, setQuery] = useState('')
  const [cursor, setCursor] = useState(0)
  const inputRef = useRef(null)
  const listRef = useRef(null)

  useEffect(() => { inputRef.current?.focus() }, [])

  const matches = useMemo(() => {
    const q = query.trim()
    if (!q) return COMMANDS.slice(0, 12)
    return COMMANDS
      .map(cmd => ({ cmd, score: Math.max(fuzzyScore(q, cmd.label), fuzzyScore(q, cmd.hint || '') - 5) }))
      .filter(x => x.score > 0)
      .sort((a, b) => b.score - a.score)
      .slice(0, 12)
      .map(x => x.cmd)
  }, [query])

  // İmleci liste değişince sınırla
  useEffect(() => { setCursor(c => Math.min(c, Math.max(matches.length - 1, 0))) }, [matches])

  // Seçili öğe görünür kalsın
  useEffect(() => {
    listRef.current?.children[cursor]?.scrollIntoView({ block: 'nearest' })
  }, [cursor])

  const run = (cmd) => {
    if (!cmd) return
    onRun(cmd)
    onClose()
  }

  useHotkeys({
    'escape':    () => onClose(),
    'arrowdown': () => setCursor(c => Math.min(c + 1, matches.length - 1)),
    'arrowup':   () => setCursor(c => Math.max(c - 1, 0)),
    'enter':     () => run(matches[cursor]),
  })

  return (
    <div
      className="hc-root fixed inset-0 z-50 flex items-start justify-center pt-24 px-4"
      style={{ background: 'color-mix(in srgb, var(--on-surface) 32%, transparent)' }}
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Komut paleti"
        className="w-full max-w-lg overflow-hidden animate-slide-up"
        style={{ background: 'var(--surface-card)', border: '1px solid var(--border-card)', borderRadius: 'var(--radius-24)' }}
        onClick={e => e.stopPropagation()}
      >
        {/* Arama girişi */}
        <div className="flex items-center gap-3 px-4 py-3.5" style={{ borderBottom: '1px solid var(--border-card)' }}>
          <Command className="w-4 h-4 flex-shrink-0" style={{ color: 'var(--primary)' }} />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={e => setQuery(e.target.value)}
            placeholder="Komut ara — örn. 'a kaydı', 'csr', 'ssh'"
            aria-label="Komut ara"
            className="flex-1 bg-transparent outline-none text-body-md"
            style={{ color: 'var(--on-surface)', caretColor: 'var(--primary)' }}
          />
          <kbd className="text-label-sm px-1.5 py-0.5 rounded" style={{ background: 'var(--surface-container)', color: 'var(--on-surface-variant)' }}>Esc</kbd>
        </div>

        {/* Sonuçlar */}
        <div ref={listRef} className="max-h-80 overflow-y-auto py-1.5">
          {matches.length === 0 && (
            <p className="px-4 py-6 text-center text-body-sm" style={{ color: 'var(--on-surface-variant)' }}>
              Eşleşen komut yok.
            </p>
          )}
          {matches.map((cmd, i) => {
            const Icon = cmd.icon
            const active = i === cursor
            return (
              <button
                key={cmd.id}
                onClick={() => run(cmd)}
                onMouseEnter={() => setCursor(i)}
                className="w-full flex items-center gap-3 px-4 py-2.5 text-left"
                style={{ background: active ? 'var(--primary-container)' : 'transparent' }}
              >
                <Icon className="w-4 h-4 flex-shrink-0" style={{ color: active ? 'var(--on-primary-container)' : 'var(--on-surface-variant)' }} />
                <span className="flex-1 text-body-sm" style={{ color: active ? 'var(--on-primary-container)' : 'var(--on-surface)' }}>{cmd.label}</span>
                {cmd.hint && (
                  <span className="text-label-sm flex-shrink-0" style={{ color: 'var(--on-surface-variant)' }}>{cmd.hint}</span>
                )}
                {active && <CornerDownLeft className="w-3.5 h-3.5 flex-shrink-0" style={{ color: 'var(--on-primary-container)' }} />}
              </button>
            )
          })}
        </div>
      </div>
    </div>
  )
}
