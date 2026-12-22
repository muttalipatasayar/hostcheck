import { Component } from 'react'

// Hata sınırı (ErrorBoundary) — bir aracın render hatası yalnızca O ARACI düşürsün.
//
// Neden: uygulamada hiç sınır yoktu. Tek bir araçtaki render hatası (ör. FTP
// formunda backend'in 422 nesne dizisini metin gibi basmak) React'in TÜM
// ağacı sökmesine yol açıyordu: ekran beyaza dönüyor, display:none ile canlı
// tutulan SSH/RDP/FTP oturumları da kopuyordu. Her araç kabı ve her keepAlive
// oturum ayrı bir sınırla sarılır; biri çökerse diğerleri yaşamaya devam eder.
export default class AracSiniri extends Component {
  constructor(props) {
    super(props)
    this.state = { hata: null }
  }

  static getDerivedStateFromError(hata) {
    return { hata }
  }

  componentDidCatch(hata, bilgi) {
    // Teşhis için konsola — teknisyen F12 ile bakabilsin
    console.error(`[${this.props.ad || 'araç'}] render hatası:`, hata, bilgi?.componentStack)
  }

  render() {
    if (!this.state.hata) return this.props.children
    return (
      <div role="alert" className="mx-8 my-6 rounded-card px-6 py-5"
           style={{ background: 'var(--error-container)', color: 'var(--on-error-container)' }}>
        <p className="text-title-md font-semibold mb-1">
          {this.props.ad ? `${this.props.ad} beklenmeyen bir hatayla durdu` : 'Bu araç beklenmeyen bir hatayla durdu'}
        </p>
        <p className="text-body-sm mb-4" style={{ color: 'var(--error-text-variant)', lineHeight: 1.6 }}>
          Diğer araçlar ve açık oturumlar etkilenmedi. Aracı yeniden başlatabilirsiniz;
          sorun sürerse sayfayı yenileyin.
        </p>
        <button type="button" className="btn-primary"
                onClick={() => this.setState({ hata: null })}>
          Aracı yeniden başlat
        </button>
      </div>
    )
  }
}
