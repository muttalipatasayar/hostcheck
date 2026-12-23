import asyncio
import concurrent.futures
import datetime
import ipaddress
import re
import socket
import ssl as _ssl
from typing import Optional

from cryptography import x509
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12, Encoding
from cryptography.x509.oid import NameOID
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from net_validation import resolve_public_ips_async
from rate_limiter import limiter

import ssl_chain_core

router = APIRouter(prefix="/api/ssl", tags=["ssl-tools"])

# Kripto işleri için AYRILMIŞ havuz (screenshot.py / ftp deseni).
# RSA-4096 anahtar üretimi bu makinede ~1.7 sn CPU harcıyor; `async def`
# içinde senkron çağrıldığında tek worker'lı sunucunun TEK event loop'unu
# o süre boyunca tamamen dondururyordu — auth'suz bir uçtan tam servis
# kesintisi anlamına geliyordu.
_CRYPTO_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="ssl-crypto")


async def _run_crypto(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(_CRYPTO_EXECUTOR, fn, *args)


# SSL Checker'ın izin verdiği portlar. Eskiden 1-65535 serbestti ve uç
# auth'suz + rate limitsiz olduğu için dış hedeflere karşı port tarayıcısı
# olarak kullanılabiliyordu (hata metni portun durumunu ele veriyordu).
ALLOWED_TLS_PORTS = {443, 8443, 993, 995, 465, 587, 636, 989, 990, 5061, 25, 21}
_SSL_CHECK_TOPLAM = 25.0     # sn — iki el sıkışma (10'ar sn) + ayrıştırma

# ── Türkçe karakter dönüşümü ─────────────────────────────────────────────────

_TR_MAP = {
    'ğ': 'g', 'Ğ': 'G', 'ü': 'u', 'Ü': 'U',
    'ş': 's', 'Ş': 'S', 'ı': 'i', 'İ': 'I',
    'ö': 'o', 'Ö': 'O', 'ç': 'c', 'Ç': 'C',
}


def _sanitize(value: str) -> str:
    for tr, en in _TR_MAP.items():
        value = value.replace(tr, en)
    return value.strip()


def _get_attr(subject, oid) -> Optional[str]:
    try:
        return subject.get_attributes_for_oid(oid)[0].value
    except (IndexError, Exception):
        return None


# ── CSR Çözümle ───────────────────────────────────────────────────────────────

class CSRDecodeRequest(BaseModel):
    csr_pem: str


class CSRDecodeResponse(BaseModel):
    common_name: Optional[str] = None
    organization: Optional[str] = None
    organization_unit: Optional[str] = None
    country: Optional[str] = None
    state: Optional[str] = None
    locality: Optional[str] = None
    email: Optional[str] = None
    key_algorithm: Optional[str] = None
    key_size: Optional[int] = None
    signature_algorithm: Optional[str] = None
    san: list[str] = []
    is_valid: bool = False


@router.post("/csr-decode", response_model=CSRDecodeResponse)
@limiter.limit("30/minute")
async def decode_csr(request: Request, payload: CSRDecodeRequest):
    try:
        csr = await _run_crypto(x509.load_pem_x509_csr, payload.csr_pem.strip().encode())
    except Exception:
        raise HTTPException(status_code=400, detail="Geçersiz CSR formatı — PEM olarak yapıştırdığınızdan emin olun")

    subject = csr.subject

    # Key bilgisi
    pub = csr.public_key()
    key_algo = key_size = None
    try:
        from cryptography.hazmat.primitives.asymmetric import rsa as _rsa, ec
        if isinstance(pub, _rsa.RSAPublicKey):
            key_algo, key_size = "RSA", pub.key_size
        elif isinstance(pub, ec.EllipticCurvePublicKey):
            key_algo, key_size = "EC", pub.key_size
    except Exception:
        pass

    # SAN listesi
    san_list = []
    try:
        ext = csr.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        san_list = ext.value.get_values_for_type(x509.DNSName)
    except Exception:
        pass

    sig_algo = None
    try:
        sig_algo = csr.signature_hash_algorithm.name.upper()
    except Exception:
        pass

    return CSRDecodeResponse(
        common_name=_get_attr(subject, NameOID.COMMON_NAME),
        organization=_get_attr(subject, NameOID.ORGANIZATION_NAME),
        organization_unit=_get_attr(subject, NameOID.ORGANIZATIONAL_UNIT_NAME),
        country=_get_attr(subject, NameOID.COUNTRY_NAME),
        state=_get_attr(subject, NameOID.STATE_OR_PROVINCE_NAME),
        locality=_get_attr(subject, NameOID.LOCALITY_NAME),
        email=_get_attr(subject, NameOID.EMAIL_ADDRESS),
        key_algorithm=key_algo,
        key_size=key_size,
        signature_algorithm=sig_algo,
        san=list(san_list),
        is_valid=csr.is_signature_valid,
    )


# ── PFX Dönüştür ──────────────────────────────────────────────────────────────

# Kimlik doğrulamasız bir uç. Eskiden sertifika, anahtar ve CA zinciri ANA
# DÖNGÜDE ayrıştırılıyordu ve alanların boy sınırı yoktu. Ölçüldü: 12,6 KB'lık
# bir RSA-16384 özel anahtarını yüklemek 50 sn CPU (RSA tutarlılık kontrolü:
# asallık testleri) — tek istek tek worker'lı paneli, açık SSH/RDP oturumları
# dahil, 50 sn donduruyordu. RSA-8192: 8 sn, sıradan RSA-4096: 0,5 sn.
#
# Şimdi: sınırlar → her şey kripto havuzunda → anahtar doğrulamasız yüklenir
# (0,2 ms) ama ucuz iki kontrolle sınanır: açık kısmı sertifikanınkiyle aynı
# mı, özel kısmı gerçekten o açık anahtara mı ait (imza turu). İkincisi
# atlanan tutarlılık kontrolünün yerini tutar; ilki eskiden HİÇ yoktu —
# yanlış anahtar verilince araç ÇALIŞMAYAN bir PFX'i hatasız indiriyordu.
_PFX_ALAN_SINIRI = 64 * 1024
_PFX_ZINCIR_SINIRI = 256 * 1024
_PFX_AZAMI_CA = 20
_RSA_AZAMI_BIT = 8192
_PFX_SURESI = 15.0


class PFXConvertRequest(BaseModel):
    cert_pem: str = Field(..., max_length=_PFX_ALAN_SINIRI)
    key_pem: str = Field(..., max_length=_PFX_ALAN_SINIRI)
    ca_pem: Optional[str] = Field(None, max_length=_PFX_ZINCIR_SINIRI)
    password: str = Field("", max_length=256)


class _PfxHatasi(Exception):
    """Kullanıcıya gösterilecek 400 — `str(e)` teknisyen için Türkçe."""


_DSA_AZAMI_BIT = 3072
_DSA_ALT_GRUP_AZAMI_BIT = 256


def _anahtar_boyutlari_makul(anahtar) -> None:
    """İmzadan ÖNCE ucuz boyut/tutarlılık denetimi.

    Doğrulama atlanınca (`unsafe_skip_rsa_key_validation`) OpenSSL yalnızca
    modülü (n) boyutlandırır: CRT bileşenleri n'den çok büyük olabilir.
    Ölçüldü: elle kurulmuş 31 KB'lık bir PEM (n 2048 bit, p 60000 bit) tavanı
    geçiyor ve TEK imza 168 sn CPU harcıyordu — iki istek kripto havuzunun
    iki thread'ini dakikalarca kilitleyip CSR/PFX araçlarını herkese
    kapatıyordu. Buradaki kontroller Python tamsayı çarpımıdır (mikrosaniye).
    """
    from cryptography.hazmat.primitives.asymmetric import dsa
    if isinstance(anahtar, rsa.RSAPrivateKey):
        if anahtar.key_size > _RSA_AZAMI_BIT:
            raise _PfxHatasi(f"RSA anahtarı {anahtar.key_size} bit — en fazla {_RSA_AZAMI_BIT} bit desteklenir")
        s = anahtar.private_numbers()
        n = s.public_numbers.n
        if not (1 < s.p < n and 1 < s.q < n and s.p * s.q == n and 0 < s.d < n
                and 0 <= s.dmp1 < s.p and 0 <= s.dmq1 < s.q and 0 <= s.iqmp < s.p):
            raise _PfxHatasi("Private Key bozuk — RSA bileşenleri birbiriyle tutarsız")
    elif isinstance(anahtar, dsa.DSAPrivateKey):
        prm = anahtar.parameters().parameter_numbers()
        if prm.p.bit_length() > _DSA_AZAMI_BIT or prm.q.bit_length() > _DSA_ALT_GRUP_AZAMI_BIT:
            raise _PfxHatasi(f"DSA anahtarı desteklenen boyutun üstünde (en fazla {_DSA_AZAMI_BIT}/"
                             f"{_DSA_ALT_GRUP_AZAMI_BIT} bit)")
        if not (1 < prm.g < prm.p and 0 < anahtar.private_numbers().x < prm.q):
            raise _PfxHatasi("Private Key bozuk — DSA parametreleri tutarsız")


def _imza_turu(anahtar, acik) -> bool:
    """Özel anahtar, verilen açık anahtarla doğrulanan bir imza üretiyor mu."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import dsa, ec, ed448, ed25519, padding
    veri = b"hostcheck-pfx-anahtar-denetimi"
    try:
        if isinstance(anahtar, rsa.RSAPrivateKey):
            imza = anahtar.sign(veri, padding.PKCS1v15(), hashes.SHA256())
            acik.verify(imza, veri, padding.PKCS1v15(), hashes.SHA256())
        elif isinstance(anahtar, ec.EllipticCurvePrivateKey):
            imza = anahtar.sign(veri, ec.ECDSA(hashes.SHA256()))
            acik.verify(imza, veri, ec.ECDSA(hashes.SHA256()))
        elif isinstance(anahtar, dsa.DSAPrivateKey):
            imza = anahtar.sign(veri, hashes.SHA256())
            acik.verify(imza, veri, hashes.SHA256())
        elif isinstance(anahtar, (ed25519.Ed25519PrivateKey, ed448.Ed448PrivateKey)):
            acik.verify(anahtar.sign(veri), veri)
        else:
            return False
    except (InvalidSignature, ValueError, TypeError):
        return False
    return True


def _pfx_olustur(cert_pem: str, key_pem: str, ca_pem: Optional[str], parola: str) -> bytes:
    """Senkron — _CRYPTO_EXECUTOR içinde. Kullanıcı hatası _PfxHatasi yükseltir."""
    try:
        cert = x509.load_pem_x509_certificate(cert_pem.strip().encode())
    except Exception:
        raise _PfxHatasi("Geçersiz sertifika (CRT/PEM) formatı")

    try:
        anahtar = serialization.load_pem_private_key(
            key_pem.strip().encode(), password=None, unsafe_skip_rsa_key_validation=True)
    except TypeError:
        raise _PfxHatasi("Private Key parolayla şifrelenmiş — şifresiz (BEGIN PRIVATE KEY) anahtar girin")
    except Exception:
        raise _PfxHatasi("Geçersiz Private Key formatı")
    _anahtar_boyutlari_makul(anahtar)

    acik = cert.public_key()
    spki = (Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if anahtar.public_key().public_bytes(*spki) != acik.public_bytes(*spki):
        raise _PfxHatasi("Private Key bu sertifikaya ait değil — sertifikayla birlikte üretilen "
                         "anahtarı girin (yanlış anahtarla oluşan PFX sunucuda çalışmaz)")
    if not _imza_turu(anahtar, acik):
        raise _PfxHatasi("Private Key bozuk — açık kısmı sertifikayla eşleşiyor ama geçerli imza "
                         "üretmiyor. Anahtar kopyalanırken bozulmuş olabilir.")

    ca_certs = []
    if ca_pem and ca_pem.strip():
        parcalar = [p.strip() for p in ca_pem.strip().encode().split(b"-----END CERTIFICATE-----")]
        parcalar = [p for p in parcalar if p]
        if len(parcalar) > _PFX_AZAMI_CA:
            raise _PfxHatasi(f"CA zincirinde en fazla {_PFX_AZAMI_CA} sertifika olabilir")
        for p in parcalar:
            try:
                ca_certs.append(x509.load_pem_x509_certificate(p + b"\n-----END CERTIFICATE-----\n"))
            except Exception:
                pass
        if not ca_certs:
            raise _PfxHatasi("Geçersiz CA sertifika formatı")

    sifreleme = (serialization.BestAvailableEncryption(parola.encode()) if parola
                 else serialization.NoEncryption())
    return pkcs12.serialize_key_and_certificates(
        name=b"certificate", key=anahtar, cert=cert,
        cas=ca_certs or None, encryption_algorithm=sifreleme)


@router.post("/pfx-convert")
@limiter.limit("20/minute")
async def convert_pfx(request: Request, payload: PFXConvertRequest):
    try:
        pfx_data = await asyncio.wait_for(
            _run_crypto(_pfx_olustur, payload.cert_pem, payload.key_pem,
                        payload.ca_pem, payload.password),
            _PFX_SURESI)
    except _PfxHatasi as e:
        raise HTTPException(status_code=400, detail=str(e))
    except asyncio.TimeoutError:
        raise HTTPException(status_code=503, detail="PFX oluşturma zaman aşımına uğradı — tekrar deneyin")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"PFX oluşturulamadı: {str(e)[:120]}")

    return Response(
        content=pfx_data,
        media_type="application/x-pkcs12",
        headers={"Content-Disposition": 'attachment; filename="certificate.pfx"'},
    )


# ── CSR Oluştur ───────────────────────────────────────────────────────────────

class CSRGenerateRequest(BaseModel):
    common_name: str
    organization: str = ""
    organization_unit: str = ""
    country: str = "TR"
    state: str = ""
    locality: str = ""
    email: str = ""
    san_list: list[str] = []
    key_size: int = 2048


class CSRGenerateResponse(BaseModel):
    csr_pem: str
    private_key_pem: str


# ── SSL Checker ───────────────────────────────────────────────────────────────

class SSLCheckResponse(BaseModel):
    domain: str
    port: int
    is_active: bool
    is_trusted: bool
    cert_type: str        # DV | OV | EV
    is_wildcard: bool
    common_name: str
    organization: str
    issuer: str
    valid_from: str
    valid_until: str
    days_remaining: int
    total_days: int
    san: list[str]
    error: Optional[str] = None


def _utc(dt: datetime.datetime) -> datetime.datetime:
    """Ensure datetime is UTC-aware regardless of cryptography version."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def _detect_cert_type(cert: x509.Certificate, org: str) -> str:
    """Detect DV / OV / EV based on Certificate Policies and Subject."""
    try:
        policies = cert.extensions.get_extension_for_class(x509.CertificatePolicies)
        for policy in policies.value:
            # CA/Browser Forum EV OID
            if policy.policy_identifier.dotted_string == "2.23.140.1.1":
                return "EV"
    except Exception:
        pass
    if org.strip():
        return "OV"
    return "DV"


# NOT: Eski `_is_private_host` kaldırıldı. Yerini `net_validation`
# içindeki ortak kapı aldı (`resolve_public_ips_async`): çözümlemeyi
# executor'da yapar, `is_reserved`/`is_multicast`/IPv4-mapped IPv6 dâhil
# tam süzgeç uygular ve bağlantı doğrulanmış IP'ye pinlenir.


def _check_ssl_sync(domain: str, port: int, target_ip: str = "") -> dict:
    """Blocking SSL check — called via run_in_executor.

    `target_ip` verilirse bağlantı O ADRESE kurulur ve `server_hostname`
    alan adı olarak kalır: SNI ve sertifika doğrulaması alan adına göre
    yapılır, ama işletim sistemi ikinci bir DNS çözümlemesi yapmaz — yani
    doğrulama ile bağlantı arasındaki rebinding penceresi kapanır.
    """
    connect_to = target_ip or domain
    base: dict = dict(
        domain=domain, port=port,
        is_active=False, is_trusted=False,
        cert_type="DV", is_wildcard=False,
        common_name="", organization="",
        issuer="", valid_from="", valid_until="",
        days_remaining=0, total_days=1, san=[], error=None,
    )

    # — Fetch certificate (no trust verification, so we get it even if expired) —
    ctx_raw = _ssl.create_default_context()
    ctx_raw.check_hostname = False
    ctx_raw.verify_mode = _ssl.CERT_NONE
    cert_der = None
    try:
        with socket.create_connection((connect_to, port), timeout=10) as raw:
            with ctx_raw.wrap_socket(raw, server_hostname=domain) as tls:
                cert_der = tls.getpeercert(binary_form=True)
    except (socket.timeout, TimeoutError):
        base["error"] = f"Bağlantı zaman aşımı — {domain}:{port} erişilemiyor"
        return base
    except ConnectionRefusedError:
        base["error"] = f"Bağlantı reddedildi — port {port} kapalı olabilir"
        return base
    except _ssl.SSLError as e:
        base["error"] = f"SSL el sıkışma hatası: {e.reason or e}"
        return base
    except OSError as e:
        base["error"] = f"Bağlantı hatası: {e}"
        return base
    except Exception as e:
        base["error"] = f"Beklenmeyen hata: {e}"
        return base

    if not cert_der:
        base["error"] = "Sertifika alınamadı"
        return base

    # — Parse certificate —
    try:
        cert = x509.load_der_x509_certificate(cert_der)
    except Exception as e:
        base["error"] = f"Sertifika çözümlenemedi: {e}"
        return base

    now = datetime.datetime.now(tz=datetime.timezone.utc)
    # `cert.not_valid_before/after` cryptography'de KULLANIMDAN KALDIRILDI ve
    # kaldırılacak. Kaldırıldığı gün bu satırlar AttributeError verir, fonksiyon
    # aşağıdaki `except Exception`'a düşer ve araç sessizce "Sertifika
    # çözümlenemedi" demeye başlar — sessiz bozulma. getattr'lı biçim eski
    # sürümlerde de çalışır (ssl_chain_core aynı deseni kullanıyor).
    valid_from  = _utc(getattr(cert, "not_valid_before_utc", None) or cert.not_valid_before)
    valid_until = _utc(getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after)
    days_remaining = (valid_until - now).days
    total_days = max((valid_until - valid_from).days, 1)

    cn       = _get_attr(cert.subject, NameOID.COMMON_NAME)       or ""
    org      = _get_attr(cert.subject, NameOID.ORGANIZATION_NAME) or ""
    issuer   = (_get_attr(cert.issuer, NameOID.COMMON_NAME) or
                _get_attr(cert.issuer, NameOID.ORGANIZATION_NAME) or "")

    # SAN list
    san_list: list[str] = []
    try:
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        san_list = list(ext.value.get_values_for_type(x509.DNSName))
    except Exception:
        pass

    is_wildcard = cn.startswith("*.") or any(s.startswith("*.") for s in san_list)
    cert_type   = _detect_cert_type(cert, org)

    # — Trust check (full CA verification + hostname matching) —
    is_trusted = False
    try:
        ctx_trusted = _ssl.create_default_context()
        with socket.create_connection((connect_to, port), timeout=10) as raw:
            with ctx_trusted.wrap_socket(raw, server_hostname=domain) as _tls:
                is_trusted = True
    except Exception:
        pass

    is_active = days_remaining > 0 and is_trusted

    base.update(
        is_active=is_active,
        is_trusted=is_trusted,
        cert_type=cert_type,
        is_wildcard=is_wildcard,
        common_name=cn,
        organization=org,
        issuer=issuer,
        valid_from=valid_from.strftime("%d %b %Y %H:%M UTC"),
        valid_until=valid_until.strftime("%d %b %Y %H:%M UTC"),
        days_remaining=days_remaining,
        total_days=total_days,
        san=san_list,
    )
    return base


@router.get("/check", response_model=SSLCheckResponse)
@limiter.limit("20/minute")
async def check_ssl(request: Request, domain: str, port: int = 443):
    """SSL sertifikasını sorgular; aktiflik, tür (DV/OV/EV/Wildcard) ve kalan gün döner."""
    # — Sanitize —
    domain = domain.strip().lower()
    for prefix in ("https://", "http://"):
        if domain.startswith(prefix):
            domain = domain[len(prefix):]
    domain = domain.split("/")[0].split("?")[0].split(":")[0]

    if not domain:
        raise HTTPException(400, "Domain adı zorunludur")
    if not re.match(r"^[a-z0-9.\-*]+$", domain):
        raise HTTPException(400, "Geçersiz domain adı")
    if port not in ALLOWED_TLS_PORTS:
        raise HTTPException(
            400,
            "Bu port sorgulanamaz. İzin verilenler: "
            + ", ".join(str(p) for p in sorted(ALLOWED_TLS_PORTS)),
        )
    # 25/587/21 STARTTLS'tir: doğrudan ClientHello her seferinde yanıltıcı bir
    # "SSL el sıkışma hatası" üretiyordu — sertifika sağlam olsa bile. Zincir
    # kontrolü bunu zaten biliyordu; aynı mesajı veriyoruz.
    if port in STARTTLS_PORTS:
        raise HTTPException(
            400,
            f"Port {port} STARTTLS kullanır, doğrudan TLS değil — bu araç onu ölçemez. "
            "Posta sunucusu için 465 (SMTPS) / 993 (IMAPS), FTP için 990 (FTPS) deneyin.",
        )

    # SSRF kapısı. Eski `_is_private_host` doğruydu ama iki kusuru vardı:
    # (1) `async def` içinde senkron `getaddrinfo` çağırıp event loop'u
    #     bloklıyordu, (2) çözümlemeyi doğrulayıp bağlantıyı ALAN ADINA
    #     kurduğu için araya DNS rebinding penceresi giriyordu.
    # Artık çözümleme executor'da yapılır ve bağlantı doğrulanmış IP'ye pinlenir.
    target_ip = (await resolve_public_ips_async(domain, port))[0]

    # Ayrılmış havuz + toplam süre. Eskiden varsayılan havuzda ve süresiz
    # çalışıyordu: iki el sıkışma × 10 sn; tek IP'den dakikada 20 istek
    # varsayılan havuzu (SSRF kapısının kendi çözümlemesi de orada) doldurup
    # BÜTÜN araçlarda "çözümleme zaman aşımı" ürettiriyordu.
    loop = asyncio.get_running_loop()
    try:
        result = await asyncio.wait_for(
            loop.run_in_executor(ssl_chain_core.CHAIN_EXECUTOR, _check_ssl_sync,
                                 domain, port, target_ip),
            timeout=_SSL_CHECK_TOPLAM,
        )
    except asyncio.TimeoutError:
        raise HTTPException(504, f"{domain}:{port} 25 saniyede TLS yanıtı vermedi.")

    if result["error"] and not result["common_name"]:
        raise HTTPException(400, result["error"])

    return result


@router.post("/csr-generate", response_model=CSRGenerateResponse)
@limiter.limit("5/minute")
async def generate_csr(request: Request, payload: CSRGenerateRequest):
    if not payload.common_name.strip():
        raise HTTPException(status_code=400, detail="Common Name (alan adı) zorunludur")

    if payload.key_size not in (2048, 4096):
        raise HTTPException(status_code=400, detail="Key boyutu 2048 veya 4096 olmalıdır")

    # Private key oluştur — AYRILMIŞ executor'da.
    # RSA-4096 ~1.7 sn CPU harcar; event loop'ta çalıştırıldığında tüm panel
    # (SSH/RDP/FTP oturumları dâhil) o süre boyunca donuyordu.
    private_key = await _run_crypto(
        lambda: rsa.generate_private_key(
            public_exponent=65537,
            key_size=payload.key_size,
            backend=default_backend(),
        )
    )

    # Subject alanları — Türkçe karakterleri temizle
    cn = _sanitize(payload.common_name)
    attrs = [x509.NameAttribute(NameOID.COMMON_NAME, cn)]

    country = _sanitize(payload.country).upper()[:2]
    if country:
        attrs.append(x509.NameAttribute(NameOID.COUNTRY_NAME, country))
    if payload.state:
        attrs.append(x509.NameAttribute(NameOID.STATE_OR_PROVINCE_NAME, _sanitize(payload.state)))
    if payload.locality:
        attrs.append(x509.NameAttribute(NameOID.LOCALITY_NAME, _sanitize(payload.locality)))
    if payload.organization:
        attrs.append(x509.NameAttribute(NameOID.ORGANIZATION_NAME, _sanitize(payload.organization)))
    if payload.organization_unit:
        attrs.append(x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, _sanitize(payload.organization_unit)))
    if payload.email:
        attrs.append(x509.NameAttribute(NameOID.EMAIL_ADDRESS, _sanitize(payload.email)))

    builder = x509.CertificateSigningRequestBuilder().subject_name(x509.Name(attrs))

    # SAN — CN + ek alan adları
    san_entries = []
    seen: set[str] = set()
    for d in [cn] + [_sanitize(s) for s in payload.san_list if s.strip()]:
        d = d.strip().lower()
        if d and d not in seen:
            san_entries.append(x509.DNSName(d))
            seen.add(d)

    if san_entries:
        builder = builder.add_extension(
            x509.SubjectAlternativeName(san_entries),
            critical=False,
        )

    csr = await _run_crypto(
        lambda: builder.sign(private_key, hashes.SHA256(), default_backend()))

    csr_pem = csr.public_bytes(Encoding.PEM).decode()
    key_pem = private_key.private_bytes(
        encoding=Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()

    return CSRGenerateResponse(csr_pem=csr_pem, private_key_pem=key_pem)


# ── Zincir Doğrulama ─────────────────────────────────────────────────────────
#
# Motor `backend/ssl_chain_core.py` içinde; burada yalnızca HTTP katmanı var
# (projenin `dns_core` / `mail_analysis` deseni). Uç, YENİ BİR ROUTER DEĞİL —
# mevcut `/api/ssl` router'ına ekleniyor ki `main.py`'ye dokunmak gerekmesin.

# Zincir kontrolü için AYRILMIŞ havuz.
#
# `run_in_executor(None, …)` KULLANILMAZ: varsayılan havuzu
# `resolve_public_ips_async`, whois ve dnspython paylaşıyor. Bir zincir
# kontrolü el sıkışma + AIA + 12 doğrulama boyunca bir thread'i tutuyor;
# havuz dolduğunda ALAKASIZ araçlar "Alan adı çözümlemesi zaman aşımına
# uğradı" vermeye başlar.
# Havuz artık ssl_chain_core'da: Hızlı Kontrol'ün SSL teşhisi de aynı
# bloklayan işi yapıyor ve ikisinin TOPLAM eşzamanlılığı sınırlı olmalı.
# Ayrı havuzlar tutsaydık her biri kendi başına "sınırlı" olur ama toplamda
# 4 thread'e çıkardık.
_CHAIN_EXECUTOR = ssl_chain_core.CHAIN_EXECUTOR

# Semafor, rate limit'in yapamadığını yapar: slowapi IP başına sayar ve
# süreç içi deposunun genel bir tavanı yoktur. Farklı IP'lerden gelen eş
# zamanlı istekler havuzu yine doldurabilir; taşan istek kuyrukta beklemek
# yerine hızlıca Türkçe 503 alır.
_CHAIN_SEM = asyncio.Semaphore(2)

# SSL Checker'ın port listesini OLDUĞU GİBİ DEVRALMIYORUZ: 25 (SMTP),
# 587 (submission) ve 21 (FTP) STARTTLS'tir, implicit TLS değil. Bu portlara
# doğrudan ClientHello göndermek düz metin bir banner'a çarpar ve bağlantı
# zaman aşımına kadar asılı kalır.
CHAIN_TLS_PORTS = {443, 8443, 993, 995, 465, 636, 989, 990, 5061}
STARTTLS_PORTS = {25, 587, 21}

_CHAIN_TOTAL_TIMEOUT = 25.0


class ChainFinding(BaseModel):
    label: str
    status: str  # healthy | warning | error | info
    detail: str = ""
    fix: str = ""
    oncelik: int = 50


class ChainCertInfo(BaseModel):
    position: int
    role: str
    subject: str
    issuer: str
    common_name: str
    organization: str
    serial: str
    not_before: str
    not_after: str
    days_remaining: int
    expired: bool
    not_yet_valid: bool
    signature_algorithm: str
    key_algorithm: str
    key_size: Optional[int] = None
    is_ca: bool
    self_signed: bool
    sha256: str
    san: list[str] = []
    source: str
    aia_ca_issuers: list[str] = []
    ocsp_urls: list[str] = []
    sct_count: int = 0
    key_usage: list[str] = []
    ext_key_usage: list[str] = []


class ChainPlatform(BaseModel):
    key: str
    ad: str
    kapsam: str
    gecis: str
    sonuc: str            # guvenilir | guvenilmez | belirsiz | bilinmiyor
    sunucu_zinciri: str   # A geçişi
    aia_onarimli: str     # B geçişi
    aciklama: str = ""
    not_: str = ""
    teknik: str = ""


class ChainStoreInfo(BaseModel):
    uretim_tarihi: str = ""
    sayilar: dict[str, int] = {}


class ChainCheckResponse(BaseModel):
    domain: str
    port: int
    durum: str
    baslik: str
    ozet: str
    protokol: str = ""
    sifre_suiti: str = ""
    ocsp_stapling: bool = False
    sunulan_sertifika_sayisi: int
    aia_ile_eklenen: int
    zincir_sonucu: str
    zincir: list[ChainCertInfo] = []
    platformlar: list[ChainPlatform] = []
    bulgular: list[ChainFinding] = []
    onerilen_pem: str = ""
    onerilen_pem_not: str = ""
    depo_bilgisi: ChainStoreInfo = ChainStoreInfo()


def _prepare_chain_domain(domain: str) -> str:
    """Girdiyi temizler ve IDN alan adlarını A-label'a çevirir."""
    # Null baytı SİLMİYORUZ, REDDEDİYORUZ. Silseydik "a\\x00b.com" sessizce
    # "ab.com"a dönüşür ve teknisyene sorduğundan BAŞKA bir alan adının
    # raporu gösterilirdi. `quick_check.validate_domain` de aynısını yapar.
    if not domain or "\x00" in domain:
        raise HTTPException(400, "Geçersiz domain adı")

    d = domain.strip().lower()
    for prefix in ("https://", "http://"):
        if d.startswith(prefix):
            d = d[len(prefix):]
    d = d.split("/")[0].split("?")[0].split("#")[0]
    if d.startswith("[") and "]" in d:  # IPv6 literali
        d = d[1:d.index("]")]
    elif d.count(":") == 1:
        d = d.split(":")[0]

    if not d:
        raise HTTPException(400, "Domain adı zorunludur")
    if len(d) > 253:
        raise HTTPException(400, "Domain adı en fazla 253 karakter olabilir")

    # Teknisyen "türkiye.com.tr" yapıştırabilmeli. A-label hem SNI hem
    # hostname eşleşmesi için kullanılır.
    if not d.isascii():
        try:
            import idna
            d = idna.encode(d, uts46=True).decode("ascii")
        except Exception:
            raise HTTPException(400, "Alan adı çözümlenemedi — Türkçe karakterleri kontrol edin")

    # `net_validation._DOMAIN_RE` punycode TLD'leri (xn--…) reddediyor;
    # bu yüzden ssl_tools'un kendi kalıbını kullanıyoruz.
    if not re.match(r"^[a-z0-9.\-]+$", d) or ".." in d or d.startswith(".") or d.endswith("."):
        raise HTTPException(400, "Geçersiz domain adı")
    return d


def _chain_pipeline_sync(host: str, ips: list[str], port: int):
    """El sıkışmaları executor'da yapar. Tüm IP'ler sırayla denenir.

    `ips[0]` yerine listenin tamamı: makinede çalışmayan bir IPv6 varsayılan
    rotası varsa `getaddrinfo` AAAA'yı öne koyduğu anda her dual-stack alan
    adı zaman aşımına düşerdi. SSRF kapısı adreslerin HEPSİNİ zaten
    doğruladı, dolayısıyla sıradakine geçmek bedava.
    """
    last_error: Optional[BaseException] = None
    for ip in ips:
        try:
            hs = ssl_chain_core.fetch_chain_sync(host, ip, port, use_sni=True)
            if not hs.certs:
                raise ValueError("Sunucu hiç sertifika göndermedi")
            # SNI'siz el sıkışma başarısız olabilir (sunucu SNI şart koşuyorsa);
            # bu bir hata değil, yalnızca karşılaştırmayı atlarız.
            no_sni_fp = None
            try:
                hs2 = ssl_chain_core.fetch_chain_sync(host, ip, port, use_sni=False)
                if hs2.certs:
                    no_sni_fp = ssl_chain_core._fp(hs2.certs[0])
            except Exception:
                pass
            return hs, no_sni_fp
        except Exception as e:  # noqa: BLE001
            last_error = e
            continue
    raise last_error or ValueError("Bağlantı kurulamadı")


@router.get("/chain-check", response_model=ChainCheckResponse)
@limiter.limit("10/minute")
async def chain_check(request: Request, domain: str, port: int = 443):
    """Sertifika zincirini doğrular ve platform platform sonucu döner.

    Sunucunun GERÇEKTEN gönderdiği zinciri alır, her güven deposuna karşı iki
    kez doğrular (sunucunun zinciri / AIA ile onarılmış) ve hangi cihazın
    kabul edip hangisinin reddedeceğini söyler.
    """
    if not ssl_chain_core.CHAIN_AVAILABLE:
        raise HTTPException(
            503,
            "Zincir doğrulama kullanılamıyor: "
            + (ssl_chain_core.CHAIN_UNAVAILABLE_REASON or "pyOpenSSL kurulu değil"),
        )

    host = _prepare_chain_domain(domain)

    if port in STARTTLS_PORTS:
        raise HTTPException(
            400,
            f"Port {port} STARTTLS kullanır, doğrudan TLS değil — zincir doğrulama "
            "bu portu desteklemiyor. Mail sunucusu için Mail Sağlığı aracını kullanın.",
        )
    if port not in CHAIN_TLS_PORTS:
        raise HTTPException(
            400,
            "Bu port sorgulanamaz. İzin verilenler: "
            + ", ".join(str(p) for p in sorted(CHAIN_TLS_PORTS)),
        )

    # SSRF kapısı: çözümleme executor'da, bağlantı DOĞRULANMIŞ IP'ye.
    ips = await resolve_public_ips_async(host, port)

    # Havuz doluysa KUYRUĞA GİRME, hızlıca 503 dön. Kuyruğa girseydi istek
    # 25 sn'lik zaman aşımı boyunca asılı kalır, kullanıcı da tarayıcıda
    # donmuş bir sekme görürdü.
    if _CHAIN_SEM.locked():
        raise HTTPException(
            503, "Zincir doğrulama şu an meşgul — birkaç saniye sonra tekrar deneyin"
        )

    async with _CHAIN_SEM:
        loop = asyncio.get_running_loop()
        try:
            hs, no_sni_fp = await asyncio.wait_for(
                loop.run_in_executor(_CHAIN_EXECUTOR, _chain_pipeline_sync, host, ips, port),
                timeout=_CHAIN_TOTAL_TIMEOUT,
            )
        except asyncio.TimeoutError:
            raise HTTPException(504, f"Zincir doğrulama zaman aşımına uğradı — {host}:{port}")
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, ssl_chain_core.handshake_error_message(e, host, port))

        # AIA indirmeleri async I/O — event loop'ta kalır, thread tutmaz.
        try:
            aia_certs, aia_findings = await asyncio.wait_for(
                ssl_chain_core.repair_chain_via_aia(hs.certs[0], hs.certs[1:], loop.time),
                timeout=ssl_chain_core.AIA_TOTAL_BUDGET + 2,
            )
        except asyncio.TimeoutError:
            aia_certs, aia_findings = [], [
                ssl_chain_core.Finding(
                    label="AIA süre bütçesi doldu",
                    status="warning",
                    detail="Eksik ara sertifikalar zamanında indirilemedi.",
                )
            ]

        try:
            result = await asyncio.wait_for(
                loop.run_in_executor(
                    _CHAIN_EXECUTOR,
                    lambda: ssl_chain_core.analyze(
                        host, port, hs, aia_certs, aia_findings, no_sni_fp
                    ),
                ),
                timeout=_CHAIN_TOTAL_TIMEOUT,
            )
        except asyncio.TimeoutError:
            raise HTTPException(504, "Zincir çözümlemesi zaman aşımına uğradı")

    # Pydantic'te `not` ayrılmış sözcük; modelde `not_` olarak taşıyoruz.
    for p in result["platformlar"]:
        p["not_"] = p.pop("not", "")
    return result
