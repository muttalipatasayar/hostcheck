import {
  Globe, Mail, Server, FileText, Shield, Info, ChevronRight, RefreshCw,
} from 'lucide-react'

// DNS kayıt tipleri — DNSToolbox ve komut paleti buradan okur.
// (lib katmanında: palet, ağır bileşenleri bundle'a çekmeden listeleyebilsin)
// Renkler HostCheck Tonal token'ları. Kayıt türü bir DURUM değil: eski pastel
// tonlar (SPF #b1f9c2, DKIM #f9d4b1) beyaz zeminde ~1,2:1 kontrastla
// okunmuyordu ve durum renkleri yalnız durum içindir (Tonal README › Renk).
export const RECORD_TYPES = [
  { id: 'A',      label: 'A',      desc: 'IPv4 Adresi',              icon: Globe,        color: 'var(--primary)' },
  { id: 'AAAA',   label: 'AAAA',   desc: 'IPv6 Adresi',              icon: Globe,        color: 'var(--primary)' },
  { id: 'CNAME',  label: 'CNAME',  desc: 'Alias / Takma Ad',         icon: ChevronRight, color: 'var(--primary)' },
  { id: 'MX',     label: 'MX',     desc: 'Mail Sunucusu',            icon: Mail,         color: 'var(--primary)' },
  { id: 'NS',     label: 'NS',     desc: 'Ad Sunucusu',              icon: Server,       color: 'var(--primary)' },
  { id: 'TXT',    label: 'TXT',    desc: 'Metin Kaydı',              icon: FileText,     color: 'var(--on-surface-variant)' },
  { id: 'SOA',    label: 'SOA',    desc: 'Otorite Başlangıcı',       icon: Info,         color: 'var(--on-surface-variant)' },
  { id: 'PTR',    label: 'PTR',    desc: 'Ters DNS (IP girin)',      icon: RefreshCw,    color: 'var(--on-surface-variant)' },
  { id: 'SPF',    label: 'SPF',    desc: 'Gönderici Politikası',     icon: Shield,       color: 'var(--primary-hover)' },
  { id: 'DMARC',  label: 'DMARC',  desc: 'E-posta Kimlik Doğrulama', icon: Shield,       color: 'var(--primary-hover)' },
  { id: 'DKIM',   label: 'DKIM',   desc: 'E-posta İmzası',           icon: Shield,       color: 'var(--primary-hover)' },
  { id: 'DNSSEC', label: 'DNSSEC', desc: 'Zone İmza Doğrulama',      icon: Shield,       color: 'var(--primary-hover)' },
]

export const TYPE_MAP = Object.fromEntries(RECORD_TYPES.map(t => [t.id, t]))
