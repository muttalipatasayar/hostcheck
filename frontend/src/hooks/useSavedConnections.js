import { useState } from 'react'

// localStorage'da tutulan "Son Bağlantılar" listesi (şifresiz).
// `isSame` iki kaydın aynı bağlantı sayılıp sayılmayacağını belirler —
// SSH host+kullanıcı, RDP host+port+kullanıcı ile dedupe eder.
// `migrate` (opsiyonel): eski biçimdeki kayıtları yüklerken bir kez dönüştürür;
// dönüşüm sonrası oluşan tekrarlar `isSame` ile ayıklanır.
export function useSavedConnections(storageKey, isSame, max = 8, migrate = null) {
  const [items, setItems] = useState(() => {
    let list
    try { list = JSON.parse(localStorage.getItem(storageKey) || '[]') }
    catch { return [] }
    if (!Array.isArray(list)) return []
    if (!migrate) return list
    const migrated = []
    for (const c of list.map(migrate)) {
      if (c && !migrated.some(m => isSame(m, c))) migrated.push(c)
    }
    try { localStorage.setItem(storageKey, JSON.stringify(migrated.slice(0, max))) } catch { /* boş */ }
    return migrated
  })

  const persist = (list) => {
    localStorage.setItem(storageKey, JSON.stringify(list.slice(0, max)))
  }

  const save = (entry) => {
    setItems(prev => {
      const deduped = prev.filter(c => !isSame(c, entry))
      const updated = [entry, ...deduped]
      persist(updated)
      return updated
    })
  }

  const remove = (index) => {
    setItems(prev => {
      const updated = prev.filter((_, i) => i !== index)
      persist(updated)
      return updated
    })
  }

  return { items, save, remove }
}
