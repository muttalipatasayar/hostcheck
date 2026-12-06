import { LayoutGrid, Zap, Gauge, Shield, Wrench, History, Terminal, Monitor, Globe, MessageSquare, Radar, ShieldAlert, Mail, FolderOpen } from 'lucide-react'

// Araç kataloğu — NavRail, mobil menüler, TargetBar ve (Aşama 2'de) komut paleti buradan okur.
//
// target : 'domain' → çubuktaki hedefi sorgu girdisi olarak kullanır
//          'host'   → hedefi bağlantı formuna TEK YÖNLÜ ön-doldurur, geri yazmaz
//          'none'   → paylaşılan hedefi kullanmaz (yerel filtre vb.)
// autoRun: true  → ucuz/idempotent; sekmeye gelindiğinde commit edilmiş hedefle
//                  kendiliğinden çalışabilir
//          false → pahalı (rate limit, dış API kotası, SMTP el sıkışması);
//                  yalnızca açık Enter/Çalıştır ile çalışır
// keepAlive: true → ilk ziyaretten sonra ağaçta kalır (display:none) —
//                   canlı oturum sekme değişiminde kopmaz
// ikon   : HostCheck Tonal ikon adı (src/lib/ikonlar.js)
// grup   : dar ekran menüsünde hangi öğenin altında "buradasınız" yanar
//          (tablet rayı ve mobil alt menü 14 aracı ayrı ayrı göstermez)
export const TOOLS = [
  { id: 'genel-bakis',    label: 'Genel Bakış',    icon: LayoutGrid,    target: 'domain', autoRun: true,  keepAlive: false, ikon: 'overview', grup: 'genel' },
  { id: 'quick-check',    label: 'Hızlı Kontrol',  icon: Zap,           target: 'domain', autoRun: false, keepAlive: false, ikon: 'quick-check', grup: null },
  { id: 'site-speed',     label: 'Site Hızı',      icon: Gauge,         target: 'domain', autoRun: false, keepAlive: false, ikon: 'site-speed', grup: null },
  { id: 'ssl-tools',      label: 'SSL Araçları',   icon: Shield,        target: 'domain', autoRun: false, keepAlive: false, ikon: 'ssl', grup: null },
  { id: 'dns-toolbox',    label: 'DNS Toolbox',    icon: Wrench,        target: 'domain', autoRun: true,  keepAlive: false, ikon: 'globe', grup: 'dns' },
  { id: 'dns-history',    label: 'DNS History',    icon: History,       target: 'domain', autoRun: false, keepAlive: false, ikon: 'dns-history', grup: 'dns' },
  { id: 'dns-propagation', label: 'DNS Yayılma',   icon: Radar,         target: 'domain', autoRun: true,  keepAlive: false, ikon: 'dns-propagation', grup: 'dns' },
  { id: 'blacklist',      label: 'Blacklist / RBL', icon: ShieldAlert,  target: 'domain', autoRun: true,  keepAlive: false, ikon: 'blacklist', grup: 'mail' },
  { id: 'mail-health',    label: 'Mail Sağlığı',   icon: Mail,          target: 'domain', autoRun: false, keepAlive: false, ikon: 'mail', grup: 'mail' },
  { id: 'ssh-access',     label: 'SSH Erişimi',    icon: Terminal,      target: 'host',   autoRun: false, keepAlive: true , ikon: 'ssh', grup: 'sunucu' },
  { id: 'rdp-access',     label: 'RDP Erişimi',    icon: Monitor,       target: 'host',   autoRun: false, keepAlive: true , ikon: 'rdp', grup: 'sunucu' },
  { id: 'ftp',            label: 'FTP Dosyaları',  icon: FolderOpen,    target: 'host',   autoRun: false, keepAlive: true , ikon: 'ftp', grup: 'sunucu' },
  { id: 'ip-lookup',      label: 'IP Sorgulama',   icon: Globe,         target: 'domain', autoRun: true,  keepAlive: false, ikon: 'ip-lookup', grup: null },
  { id: 'hazir-yanitlar', label: 'Hazır Yanıtlar', icon: MessageSquare, target: 'none',   autoRun: false, keepAlive: false, ikon: 'canned-replies', grup: null },
]

export function getTool(id) {
  return TOOLS.find(t => t.id === id)
}

// Dar ekran menüleri — HostCheck Tonal NavRail/BottomNav README'leri.
// `hedef` null ise öğe sayfa değil, tüm araçlar menüsünü açar.
// `grup` öğenin hangi araçlarda "buradasınız" (aria-current) göstereceğini
// söyler; grubu olmayan araçlarda menüyü açan öğe yanar.
export const TABLET_MENU = [
  { id: 'genel-bakis', kisa: 'Genel',      ikon: 'overview',    hedef: 'genel-bakis', grup: 'genel' },
  { id: 'quick-check', kisa: 'Hızlı',      ikon: 'quick-check', hedef: 'quick-check' },
  { id: 'site-speed',  kisa: 'Hız',        ikon: 'site-speed',  hedef: 'site-speed' },
  { id: 'ssl-tools',   kisa: 'SSL',        ikon: 'ssl',         hedef: 'ssl-tools' },
  { id: 'dns',         kisa: 'DNS',        ikon: 'globe',       hedef: 'dns-toolbox', grup: 'dns' },
  { id: 'mail-health', kisa: 'Mail',       ikon: 'mail',        hedef: 'mail-health' },
  { id: 'blacklist',   kisa: 'RBL',        ikon: 'blacklist',   hedef: 'blacklist' },
  { id: 'sunucu',      kisa: 'Sunucu',     ikon: 'ssh',         hedef: 'ssh-access',  grup: 'sunucu' },
  { id: 'daha-fazla',  kisa: 'Daha fazla', ikon: 'more',        hedef: null },
]

export const MOBIL_MENU = [
  { id: 'genel-bakis', kisa: 'Genel',  ikon: 'overview', hedef: 'genel-bakis', grup: 'genel' },
  { id: 'dns',         kisa: 'DNS',    ikon: 'globe',    hedef: 'dns-toolbox', grup: 'dns' },
  { id: 'mail',        kisa: 'Mail',   ikon: 'mail',     hedef: 'mail-health', grup: 'mail' },
  { id: 'sunucu',      kisa: 'Sunucu', ikon: 'ssh',      hedef: 'ssh-access',  grup: 'sunucu' },
  { id: 'tumu',        kisa: 'Tümü',   ikon: 'menu',     hedef: null },
]

// Bir menü öğesi şu anki görünüm için "buradasınız" mı?
//   'page' → öğe tam olarak bu sayfa
//   'true' → öğe bu sayfanın grubunu ya da (menü öğesiyse) kapsamadığı araçları temsil ediyor
//   null   → değil
export function menuDurumu(oge, menu, view) {
  if (oge.hedef === view) return 'page'
  const arac = getTool(view)
  if (!arac) return null
  if (oge.grup) {
    return arac.grup === oge.grup ? 'true' : null
  }
  if (oge.hedef === null) {
    // Menüyü açan öğe: bu menüde başka hiçbir öğe görünümü kapsamıyorsa yanar
    const kapsayan = menu.some(o => o !== oge && (o.hedef === view || (o.grup && o.grup === arac.grup)))
    return kapsayan ? null : 'true'
  }
  return null
}
