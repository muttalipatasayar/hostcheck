import { useState } from 'react'
import { Toaster } from 'react-hot-toast'
import NavRail from './components/shell/NavRail'
import { UstCubuk, AltMenu } from './components/shell/MobilNav'
import TumAraclar from './components/shell/TumAraclar'
import TargetBar from './components/shell/TargetBar'
import GenelBakis from './components/GenelBakis'
import QuickCheck from './components/QuickCheck'
import SiteSpeed from './components/SiteSpeed'
import SSLTools from './components/SSLTools'
import DNSToolbox from './components/DNSToolbox'
import DNSHistory from './components/DNSHistory'
import DNSPropagation from './components/DNSPropagation'
import Blacklist from './components/Blacklist'
import MailHealth from './components/MailHealth'
import SSHAccess from './components/SSHAccess'
import HazirYanitlar from './components/HazirYanitlar'
import RDPAccess from './components/RDPAccess'
import FTPManager from './components/FTPManager'
import IPLookup from './components/IPLookup'
import CommandPalette from './components/shell/CommandPalette'
import AracSiniri from './components/shell/AracSiniri'
import { TargetProvider, useTarget } from './context/TargetContext'
import { YoneticiProvider } from './context/YoneticiContext'
import { HotkeyProvider, useHotkeys } from './hooks/useHotkeys'
import { getTool } from './lib/tools'

// keepAlive araçlar: ilk ziyarette lazy mount edilir, sonra display:none ile
// ağaçta kalır — canlı SSH/RDP oturumu sekme değişiminde kopmaz. Herkesi
// mount tutmak yanlış olurdu: örn. HazirYanitlar mount'ta fetch yapıyor.
const KEEP_ALIVE_COMPONENTS = {
  'ssh-access': SSHAccess,
  'rdp-access': RDPAccess,
  'ftp': FTPManager,
}

// Odak bir uzak oturumun (xterm / Guacamole canvas) içindeyse Ctrl+K uzak
// makineye gitmeli — palet ancak Ctrl+Alt+K ile açılır.
function isRemoteSessionFocused(e) {
  const el = e.target instanceof Element ? e.target : null
  return !!el?.closest('.xterm, [data-remote-session]')
}

function AppShell() {
  // Açılış ekranı Genel Bakış: panel araç merkezliydi ve boş bir araçla
  // açılıyordu; destek çağrısı ise alan adı merkezlidir.
  const [view, setView] = useState('genel-bakis')
  const [visitedKeepAlive, setVisitedKeepAlive] = useState(() => new Set())
  const [paletteOpen, setPaletteOpen] = useState(false)
  // Tüm araçlar menüsü — mobilde "Tümü", tablette "Daha fazla" açar.
  // Masaüstünde ray 14 aracın hepsini gösterdiği için hiç kullanılmaz.
  const [menuAcik, setMenuAcik] = useState(false)
  const { setPendingIntent } = useTarget()

  const navigate = (destination) => {
    if (getTool(destination)?.keepAlive) {
      setVisitedKeepAlive(prev => prev.has(destination) ? prev : new Set(prev).add(destination))
    }
    setView(destination)
    setMenuAcik(false)     // dar ekranda seçim yapınca menü kapansın
  }

  // Kabuk kısayolları — yığının tabanı; modal/palet scope'ları üstüne biner
  useHotkeys({
    'ctrl+k': (e) => {
      if (isRemoteSessionFocused(e)) return false // tuş uzak oturuma gitsin
      setPaletteOpen(true)
    },
    'ctrl+alt+k': () => setPaletteOpen(true),
    '/': (e) => {
      // Bir girdi alanında yazarken '/' normal karakterdir
      if (['INPUT', 'TEXTAREA'].includes(document.activeElement?.tagName)) return false
      if (isRemoteSessionFocused(e)) return false
      document.getElementById('target-bar-input')?.focus()
    },
  })

  const runCommand = (cmd) => {
    if (cmd.payload) setPendingIntent(cmd.view, cmd.payload)
    navigate(cmd.view)
  }

  const renderContent = () => {
    switch (view) {
      case 'genel-bakis':    return <GenelBakis onNavigate={navigate} />
      case 'quick-check':    return <QuickCheck />
      case 'site-speed':     return <SiteSpeed />
      case 'ssl-tools':      return <SSLTools />
      case 'dns-toolbox':    return <DNSToolbox />
      case 'dns-history':    return <DNSHistory />
      case 'dns-propagation': return <DNSPropagation />
      case 'blacklist':      return <Blacklist />
      case 'mail-health':    return <MailHealth />
      case 'ip-lookup':      return <IPLookup />
      case 'hazir-yanitlar': return <HazirYanitlar />
      default:               return <GenelBakis onNavigate={navigate} />
    }
  }

  const isKeepAliveView = view in KEEP_ALIVE_COMPONENTS

  return (
    <>
      <div className="hc-root hc-shell">
        {/* Klavyeyle gezen biri içeriğe ulaşmak için 14 menü öğesini geçmesin */}
        <a href="#icerik" className="hc-atla">İçeriğe geç</a>

        <NavRail view={view} onNavigate={navigate} onMenuAc={() => setMenuAcik(true)} menuAcik={menuAcik} />

        <div className="hc-shell__main">
          <UstCubuk onNavigate={navigate} />

          <div className="hc-shell__top">
            <div className="hc-col">
              <TargetBar view={view} />
            </div>
          </div>

          <main id="icerik" tabIndex={-1} className="hc-shell__scroll">
            {/* Koşullu render edilen araçlar — key yalnızca fade animasyonu için,
                keepAlive araçlar bu bloğun DIŞINDA yaşadığından unmount etmez.
                Genel Bakış Tonal sayfa düzenini kendisi kurar; eski araçlar
                kendi px-8 boşluklarıyla gelir ve hc-legacy onları hizalar. */}
            {!isKeepAliveView && (
              <div className={`animate-fade-in${view === 'genel-bakis' ? '' : ' hc-legacy'}`} key={view}>
                {/* key={view}: araç değişince sınır da sıfırlanır */}
                <AracSiniri ad={getTool(view)?.label}>
                  {renderContent()}
                </AracSiniri>
              </div>
            )}

            {/* keepAlive araçlar: ziyaret edildiyse gizli de olsa mount kalır */}
            {[...visitedKeepAlive].map(id => {
              const Component = KEEP_ALIVE_COMPONENTS[id]
              return (
                <div
                  key={id}
                  className="hc-legacy"
                  style={{ display: view === id ? undefined : 'none' }}
                >
                  {/* Her oturum kendi sınırında: FTP çökse SSH/RDP yaşamaya devam eder */}
                  <AracSiniri ad={getTool(id)?.label}>
                    <Component />
                  </AracSiniri>
                </div>
              )
            })}
          </main>

          <AltMenu view={view} onNavigate={navigate} onMenuAc={() => setMenuAcik(true)} menuAcik={menuAcik} />
        </div>

        {menuAcik && (
          <TumAraclar view={view} onNavigate={navigate} onKapat={() => setMenuAcik(false)} />
        )}

        <Toaster
          position="bottom-right"
          containerClassName="hc-toaster"
          toastOptions={{
            style: {
              background: 'var(--surface-card)',
              color: 'var(--on-surface)',
              border: '1px solid var(--outline)',
              borderRadius: 'var(--radius-12)',
              font: 'var(--text-body-md)',
              boxShadow: 'none',
              maxWidth: 420,
            },
            success: { iconTheme: { primary: 'var(--success)', secondary: 'var(--on-primary)' } },
            error:   { iconTheme: { primary: 'var(--error)', secondary: 'var(--on-primary)' } },
            duration: 3000,
          }}
        />
      </div>

      {paletteOpen && (
        <CommandPalette onRun={runCommand} onClose={() => setPaletteOpen(false)} />
      )}
    </>
  )
}

export default function App() {
  return (
    <YoneticiProvider>
      <TargetProvider>
        <HotkeyProvider>
          <AppShell />
        </HotkeyProvider>
      </TargetProvider>
    </YoneticiProvider>
  )
}
