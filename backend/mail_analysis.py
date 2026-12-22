"""E-posta kimlik doğrulama kayıtları için YAPISAL parser'lar.

dns_toolbox'taki analyze_* fonksiyonları birer formatlayıcıdır ve buradaki
parser'ları çağırır; mail_health router'ı ise aynı parser'ların yapısal
çıktısını puanlamada kullanır. Metin biçimlendirme burada YAPILMAZ.
"""
import base64
import binascii
import re

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_der_public_key


# Politika mekanizması TAM olarak `[niteleyici]all`dır. Eskiden `endswith('all')`
# aranıyordu: `a:mail.firewall` ya da `include:_spf.install` politika sanılıyordu.
_SPF_ALL = re.compile(r'^[+\-~?]?all$', re.IGNORECASE)


def parse_spf(txt: str) -> dict:
    """SPF kaydını yapısal olarak ayrıştırır.

    policy: 'all' mekanizması küçük harfe ve açık niteleyiciye normalize edilir
    ('-ALL' → '-all', niteleyicisiz 'all' → '+all' — RFC 7208 §4.6.2).
    redirects: `redirect=` varsa ve `all` YOKSA politika o kayda devredilmiştir
    (RFC 7208 §6.1); `all` varsa redirect yok sayılır.
    """
    parts = txt.split()
    alt = [p.lower() for p in parts]
    policy_token = next((p for p in alt if _SPF_ALL.match(p)), None)
    if policy_token == 'all':
        policy_token = '+all'
    return {
        'policy': policy_token,
        'includes': [p.split(':', 1)[1] for p, a in zip(parts, alt) if a.startswith('include:')],
        'ips': [p.split(':', 1)[1] for p, a in zip(parts, alt)
                if a.startswith('ip4:') or a.startswith('ip6:')],
        'redirects': [p.split('=', 1)[1] for p, a in zip(parts, alt) if a.startswith('redirect=')],
    }


def parse_dmarc(txt: str) -> dict:
    """DMARC kaydını tag sözlüğüne ayrıştırır."""
    tags = {}
    for part in txt.split(';'):
        part = part.strip()
        if '=' in part:
            k, v = part.split('=', 1)
            tags[k.strip().lower()] = v.strip()
    return {
        'tags': tags,
        'policy': tags.get('p', 'none'),
        'subdomain_policy': tags.get('sp', ''),
        'pct': tags.get('pct', '100'),
        'rua': tags.get('rua', ''),
    }


def _anahtar_boyu(algoritma: str, b64: str) -> tuple[int, bool]:
    """(bit, çözümlendi_mi). Boyut ANAHTARIN KENDİSİNDEN okunur.

    Eskiden base64 uzunluğundan tahmin ediliyordu: SubjectPublicKeyInfo
    sarmalayıcısı yüzünden 1024 bit RSA "~1296", 2048 bit "~2352" çıkıyordu;
    32 baytlık Ed25519 anahtarı (RFC 8463 — güçlü) "~264 bit" sayılıp
    "anahtar çok küçük — güvenlik riski" diye işaretleniyordu.
    """
    try:
        der = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        return 0, False
    if algoritma == 'ed25519':
        return (256, True) if len(der) == 32 else (0, False)
    try:
        anahtar = load_der_public_key(der)          # SPKI ya da PKCS#1
    except (ValueError, TypeError, UnsupportedAlgorithm):
        return 0, False
    if not isinstance(anahtar, rsa.RSAPublicKey):
        return 0, False
    return anahtar.key_size, True


def parse_dkim(txt: str) -> dict:
    """DKIM TXT kaydını ayrıştırır.

    key_bits: anahtarın gerçek boyutu (Ed25519 için 256). anahtar_cozuldu=False
    ise p= var ama geçerli bir anahtar değil — alıcılar imzayı DOĞRULAYAMAZ.
    """
    tags = {}
    for part in txt.split(';'):
        part = part.strip()
        if '=' in part:
            k, v = part.split('=', 1)
            tags[k.strip().lower()] = v.strip()

    pub = tags.get('p', '')
    clean = re.sub(r'\s+', '', pub)
    algoritma = tags.get('k', 'rsa').strip().lower()
    key_bits, cozuldu = _anahtar_boyu(algoritma, clean) if clean else (0, False)

    return {
        'tags': tags,
        'version': tags.get('v', 'DKIM1'),
        'algorithm': algoritma.upper(),
        'public_key': pub,
        'key_bits': key_bits,
        'anahtar_cozuldu': cozuldu,
        'ed25519': algoritma == 'ed25519',
        'service': tags.get('s', ''),
        'valid': bool(clean),
    }
