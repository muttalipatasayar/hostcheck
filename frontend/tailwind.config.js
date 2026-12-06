/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  theme: {
    extend: {
      // HostCheck Tonal: renkler token'lardan (src/styles/tasarim/tokens.css).
      // Anahtar adları eski araçlar kırılmasın diye korundu; değerler Tonal
      // karşılıklarına bağlandı. Not: CSS değişkeni olan renklerde Tailwind'in
      // opaklık kısaltması (bg-primary/10) çalışmaz — kodda kullanılmıyor.
      colors: {
        surface: {
          DEFAULT: 'var(--surface)',
          lowest:  'var(--surface-container-low)',
          low:     'var(--surface-card)',
          high:    'var(--surface-container)',
          highest: 'var(--surface-container-high)',
          variant: 'var(--surface-container)',
        },
        primary: {
          DEFAULT:   'var(--primary)',
          container: 'var(--primary-hover)',
          fixed:     'var(--primary-container)',
          'fixed-dim': 'var(--primary)',
          on:        'var(--on-primary)',
        },
        secondary: {
          DEFAULT:   'var(--primary-hover)',
          container: 'var(--secondary-container)',
          on:        'var(--on-primary)',
        },
        tertiary: {
          DEFAULT:   'var(--warning)',
          container: 'var(--warning-container)',
          on:        'var(--on-warning-container)',
        },
        error: {
          DEFAULT:   'var(--error)',
          container: 'var(--error-container)',
          on:        'var(--on-error-container)',
        },
        success: {
          DEFAULT:   'var(--success)',
          container: 'var(--success-container)',
          on:        'var(--on-success-container)',
        },
        'on-surface': {
          DEFAULT: 'var(--on-surface)',
          variant: 'var(--on-surface-variant)',
        },
        outline: {
          DEFAULT: 'var(--outline)',
          variant: 'var(--outline-variant)',
        },
      },
      fontFamily: {
        sans: ['var(--font-sans)'],
        // Uzak yazı tipi yok: sistemin eş aralıklı yazısı
        mono: ['ui-monospace', 'SFMono-Regular', 'Menlo', 'Consolas', '"Liberation Mono"', 'monospace'],
      },
      // Ölçek Tonal ile hizalı. Eskiden label-sm 11px, label-md 12px idi;
      // tasarım "gövde metni hiçbir ekranda 14px'in altına inmez" diyor.
      // En küçük boyut 13px (overline / nav-label ile aynı).
      fontSize: {
        'display-md':   ['36px', { lineHeight: '44px' }],
        'headline-lg':  ['32px', { lineHeight: '40px' }],
        'headline-md':  ['30px', { lineHeight: '36px' }],
        'title-lg':     ['22px', { lineHeight: '28px' }],
        'title-md':     ['18px', { lineHeight: '26px', fontWeight: '600' }],
        'body-md':      ['15px', { lineHeight: '23px' }],
        'body-sm':      ['14px', { lineHeight: '20px' }],
        'label-md':     ['14px', { lineHeight: '20px' }],
        'label-sm':     ['13px', { lineHeight: '18px' }],
      },
      borderRadius: {
        'btn':  'var(--radius-12)',
        'card': 'var(--radius-24)',
        'xl':   'var(--radius-16)',
        '2xl':  'var(--radius-24)',
      },
      // Tonal'da gölge yok (tek gölge odak halkası). Adlar korunuyor ki eski
      // sınıflar derlensin; hepsi yüzey ayrımını zemin tonuna bırakıyor.
      boxShadow: {
        'ambient':       'none',
        'ambient-lg':    'none',
        'primary-glow':  'none',
        'float':         'none',
        'card':          'none',
        'focus':         'var(--shadow-focus)',
      },
      backdropBlur: { glass: '24px' },
      animation: {
        'pulse-slow': 'pulse 3s cubic-bezier(0.4,0,0.6,1) infinite',
        'fade-in':    'fadeIn 0.2s ease-out',
        'slide-up':   'slideUp 0.2s ease-out',
        'glow-pulse': 'glowPulse 2s ease-in-out infinite',
      },
      keyframes: {
        fadeIn:    { '0%':{ opacity:'0' },           '100%':{ opacity:'1' } },
        slideUp:   { '0%':{ opacity:'0', transform:'translateY(8px)' }, '100%':{ opacity:'1', transform:'translateY(0)' } },
        glowPulse: { '0%,100%':{ opacity:'1' },      '50%':{ opacity:'0.4' } },
      },
      spacing: { '18':'4.5rem', '22':'5.5rem' },
    },
  },
  plugins: [],
}
