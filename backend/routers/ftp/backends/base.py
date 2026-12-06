"""Protokol soyutlaması — dosya yöneticisi oturumu ile tel protokolü arasındaki sözleşme.

Bugün tek uygulaması düz FTP'dir (`ftp_backend.DuzFtpBackend`). SFTP backend'i
Aralık 2026'da kaldırıldı: araç yalnızca FTP konuşur.

Tüm metotlar SENKRON'dur ve ayrılmış FTP executor'ında çalıştırılır
(session.py'deki run_ftp). Backend'ler thread-güvenli DEĞİLDİR; oturum
kilidi (FtpSession.lock) eşzamanlı çağrıyı engeller. Tek istisna `kill()`:
event loop thread'inden, başka bir thread komut beklerken çağrılabilir.

`capabilities` kümesi frontend'e `features` olarak gider; arayüz desteklenmeyen
eylemleri bu kümeye göre gizler. Olası değer: {'chmod'}

Hatalar protokolden bağımsız tiplerle bildirilir; HTTP koduna çeviri
session.py'deki `_map_ftp_error`'dadır:

    FileNotFoundError      → 404     PermissionError       → 403
    FileExistsError        → 409     FtpDesteklenmiyor     → 501
    FtpKotaDoldu           → 507     FtpGecersizGirdi      → 400
    FtpSunucuHatasi        → 502     FtpBaglantiKoptu      → 410 + oturum düşer
"""
from abc import ABC, abstractmethod
from typing import BinaryIO, Optional


# ── Hata tipleri ──────────────────────────────────────────────────────────────

class FtpHatasi(Exception):
    """Tüm backend hatalarının tabanı. Mesaj teknisyene gösterilir (Türkçe)."""


class FtpBaglantiKoptu(FtpHatasi):
    """Kontrol bağlantısı artık güvenilir değil (kopma, zaman aşımı, protokol
    kayması). Oturum KULLANILAMAZ — yeniden bağlanmak gerekir."""


class FtpGecersizGirdi(FtpHatasi, ValueError):
    """Sunucuya gönderilemeyecek girdi (kontrol karakteri, CR/LF vb.)."""


class FtpDesteklenmiyor(FtpHatasi):
    """Sunucu bu komutu/özelliği desteklemiyor."""


class FtpKotaDoldu(FtpHatasi):
    """Sunucuda disk kotası / alan yetersiz."""


class FtpSunucuHatasi(FtpHatasi):
    """Sınıflandırılamayan sunucu reddi; mesaj sunucunun yanıtını taşır."""


class FtpKimlikHatasi(FtpHatasi):
    """Kullanıcı adı / şifre reddedildi."""


class FtpTlsZorunlu(FtpHatasi):
    """Sunucu şifresiz FTP oturumunu kabul etmiyor (yalnızca FTPS)."""


class FtpProtokolUyumsuz(FtpHatasi):
    """Karşıdaki servis FTP değil (ör. SSH/SFTP portu)."""


# ── Sözleşme ──────────────────────────────────────────────────────────────────

class FtpEntry(dict):
    """Dizin girdisi sözlüğü: name, type ('file'|'dir'|'link'), size,
    mtime (epoch sn veya None), perm_octal ('755' veya None), perms (rwx metni veya None)."""


class AktarimTutamaci(ABC):
    """Açık bir okuma/yazma veri akışı. `close()` MUTLAKA çağrılmalıdır."""

    @abstractmethod
    def read(self, n: int) -> bytes: ...

    @abstractmethod
    def write(self, data: bytes) -> None: ...

    @abstractmethod
    def close(self, iptal: bool = False) -> None:
        """iptal=True: aktarım yarıda bırakılıyor (hata yanıtları beklenir, yutulur)."""


class FtpBackend(ABC):
    """Bağlı bir dosya aktarım oturumu."""

    capabilities: frozenset[str] = frozenset()

    @property
    def kirik(self) -> bool:
        """True ise bağlantı kullanılamaz; oturum düşürülmelidir."""
        return False

    @abstractmethod
    def home(self) -> str:
        """Oturumun ev dizini (jail kökü) — sunucudaki gerçek mutlak yol."""

    @abstractmethod
    def realpath(self, path: str) -> str:
        """Sunucunun kendi çözümlemesiyle mutlak yol. Dizinler için sunucunun
        kanonik yolu; dosyalar için kanonik üst dizin + ad (varlık doğrulanmaz)."""

    @abstractmethod
    def listdir(self, path: str, limit: Optional[int] = None) -> list[FtpEntry]:
        """limit verilirse en fazla o kadar girdi okunur (fazlası sunucudan çekilmez)."""

    @abstractmethod
    def stat(self, path: str) -> FtpEntry: ...

    @abstractmethod
    def mkdir(self, path: str) -> None: ...

    @abstractmethod
    def rename(self, src: str, dst: str) -> None: ...

    @abstractmethod
    def delete_file(self, path: str) -> None: ...

    @abstractmethod
    def rmdir(self, path: str) -> None:
        """Yalnızca BOŞ dizini siler; özyineleme session katmanında yapılır."""

    @abstractmethod
    def open_read(self, path: str) -> AktarimTutamaci: ...

    @abstractmethod
    def open_write(self, path: str) -> AktarimTutamaci: ...

    @abstractmethod
    def read_bytes(self, path: str, max_bytes: int) -> bytes: ...

    @abstractmethod
    def write_bytes(self, path: str, data: bytes) -> None: ...

    def chmod(self, path: str, mode: int) -> None:
        """capabilities'te 'chmod' yoksa çağrılmamalıdır."""
        raise FtpDesteklenmiyor("Bu protokol chmod desteklemiyor")

    def keepalive(self) -> None:
        """Sunucunun boşta kalma zaman aşımını sıfırlar (varsayılan: no-op)."""

    def kill(self) -> None:
        """Bloklanmış çağrıları serbest bırakmak için soketleri sert kapatır.
        Başka bir thread'den çağrılabilen TEK metottur."""

    @abstractmethod
    def close(self, nazik: bool = True) -> None:
        """nazik=True: sunucuya veda edilir (QUIT); False: yalnızca soket kapatılır."""
