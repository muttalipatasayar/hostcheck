import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App.jsx'
// Sıra önemli: font → token'lar → paket bileşenleri → uygulama ekleri → Tailwind.
// Paket sınıfları (.hc-*) Tailwind preflight'ın öğe seçicilerinden daha özgül
// olduğu için sıra çakışma yaratmaz; ekler paketin üzerine yazabilsin diye sonra.
import './styles/fonts/roboto-flex.css'
import './styles/tasarim/tokens.css'
import './styles/tasarim/bundle.css'
import './styles/hc-ek.css'
import './index.css'

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
