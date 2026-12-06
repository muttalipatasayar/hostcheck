"""Düz FTP backend — ftplib üzerinden (RFC 959 pasif mod; RFC 3659 varsa kullanılır).

BİLİNÇLİ OLARAK YALNIZCA DÜZ FTP: TLS (FTPS) ve SSH (SFTP) yoktur. Sonucu:
kullanıcı adı, şifre ve dosya içerikleri panel sunucusu ile FTP sunucusu
arasında AÇIK METİN taşınır. Arayüz bunu teknisyene söyler.

KARŞIDAKİ SUNUCU GÜVENİLMEZ GİRDİDİR — müşteri "FTP bilgilerim bunlar"
diyerek kendi kontrolündeki bir sunucuyu verebilir. Buradaki savunmaların
çoğu ona karşıdır:

1. PASV yanıtındaki IP YOK SAYILIR (`trust_server_pasv_ipv4_address=False`):
   veri bağlantısı her zaman kontrol bağlantısının eşine açılır. Aksi hâlde
   sunucu "227 (127,0,0,1,...)" diyerek paneli kendi iç ağına bağlatırdı.
   Aktif mod (PORT/EPRT) tamamen kapalıdır.
2. Çok satırlı yanıtın satır sayısı sınırlıdır — ftplib'in getmultiline'ı
   sonsuz "220-" akışında belleği sınırsız (ve karesel) büyütür.
3. Listeleme girdi / bayt / süre sınırlıdır; aşılınca veri bağlantısı
   kesilir ve kontrol bağlantısı yeniden senkronlanır.
4. Sunucuya giden her metin kontrol karakteri için reddedilir: CR/LF ile
   ikinci komut enjeksiyonu ("a\\r\\nDELE b"). ftplib de reddeder; bu katman
   ondan önce ve Türkçe mesajla davranır.

KODLAMA: tel seviyesinde latin-1 (bayt-şeffaf) kullanılır, dönüşüm bu
katmanda yapılır. ftplib'in varsayılanı (utf-8) tek bir UTF-8 olmayan dosya
adında TÜM listelemeyi UnicodeDecodeError ile düşürürdü; eski Türkçe
sunucularda cp1254 adlar gerçek bir durumdur.

PROTOKOL SENKRONU: tek kontrol bağlantısı vardır, her komut tam olarak bir
yanıt bekler. Okunmamış tek bir yanıt (ör. yarıda kesilen indirmenin
226/426'sı) sonraki TÜM komutları bir yanıt kaydırır — DELE'nin sonucu bir
sonraki RNFR'ye atfedilir. Kurallar:
  - açık aktarım varken yeni komut gönderilmez; önce kapatılır (`_calistir`),
  - aktarım kapanınca son yanıt MUTLAKA okunur (`_FtpAktarim.close`),
  - yanıtı belirsiz kalan her hata bağlantıyı `kirik` işaretler; oturum düşer.
"""
import calendar
import ftplib
import functools
import posixpath
import re
import socket
import stat as stat_mod
import time
from typing import Optional

from .base import (
    AktarimTutamaci,
    FtpBackend,
    FtpBaglantiKoptu,
    FtpDesteklenmiyor,
    FtpEntry,
    FtpGecersizGirdi,
    FtpHatasi,
    FtpKimlikHatasi,
    FtpKotaDoldu,
    FtpProtokolUyumsuz,
    FtpSunucuHatasi,
    FtpTlsZorunlu,
)

TEL_KODLAMASI = "latin-1"

MAX_YANIT_SATIRI = 512             # çok satırlı kontrol yanıtı üst sınırı
# Sınırsız (limit=None) listeleme bile bunları aşamaz: kötü niyetli sunucu
# 8 FTP thread'inin her birine yüzlerce MB satır yükleyemesin.
MAX_LISTELEME_BAYTI = 16 * 1024 * 1024
MAX_LISTELEME_SATIR_SAYISI = 200_000
MAX_LISTELEME_SATIRI = 8192        # tek bir listeleme satırı (NAME_MAX 255 + meta)
LISTELEME_SURESI = 45.0            # sn — session'daki adım zaman aşımından KISA
IPTAL_YANIT_BEKLEME = 10.0         # sn — yarıda kesilen aktarımın son yanıtı

_KONTROL = re.compile(r"[\x00-\x1f\x7f]")


# ── Kodlama ───────────────────────────────────────────────────────────────────

def tele(metin: str) -> str:
    """Python metnini FTP hattına çevirir (UTF-8 baytları latin-1 taşıyıcıda).

    Kontrol karakteri içeren girdi REDDEDİLİR — silinmez: silmek, teknisyenin
    istediğinden BAŞKA bir dosya üzerinde işlem yapmak olurdu.
    """
    if _KONTROL.search(metin):
        raise FtpGecersizGirdi("Yol, ad veya kimlik bilgisi kontrol karakteri (satır sonu vb.) içeremez")
    return metin.encode("utf-8").decode(TEL_KODLAMASI)


def telden(tel: str) -> str:
    """FTP hattından gelen metni çözer: önce UTF-8, olmazsa Windows-1254.

    UTF-8 olmayan adlar yalnızca GÖSTERİM içindir; panelden geri
    gönderildiklerinde UTF-8 kodlanacakları için sunucuda bulunamayabilirler.
    """
    ham = tel.encode(TEL_KODLAMASI)
    try:
        return ham.decode("utf-8")
    except UnicodeDecodeError:
        return ham.decode("cp1254", errors="replace")


def _yanit_metni(exc: BaseException, sinir: int = 200) -> str:
    """Sunucu yanıtını ekranda gösterilebilir hâle getirir (tek satır, kısaltılmış)."""
    try:
        metin = telden(str(exc))
    except UnicodeEncodeError:
        metin = str(exc)
    metin = " ".join(_KONTROL.sub(" ", metin).split())
    return metin[:sinir]


# ── ftplib sertleştirmesi ─────────────────────────────────────────────────────

class _YanitSiniriAsildi(ftplib.Error):
    """Çok satırlı yanıt satır sınırını aştı — akış senkronu kayboldu."""


class _GuvenliFTP(ftplib.FTP):
    # Varsayılan zaten False; açıkça yazılır ki bir sürüm/alt sınıf değişikliği
    # sessizce PASV-SSRF'i geri getirmesin (test_ftp bunu doğrular).
    trust_server_pasv_ipv4_address = False

    def getmultiline(self):
        line = self.getline()
        # Kod 3 RAKAM değilse çok satırlı sayma: "SSH-2.0-..." satırının 4.
        # karakteri '-' olduğu için ftplib onu "SSH" kodlu çok satırlı yanıt
        # sanıp hiç gelmeyecek "SSH " satırını sonsuza dek bekler.
        if line[3:4] != "-" or not line[:3].isdigit():
            return line
        code = line[:3]
        satirlar = [line]
        while True:
            if len(satirlar) >= MAX_YANIT_SATIRI:
                raise _YanitSiniriAsildi(f"çok satırlı yanıt {MAX_YANIT_SATIRI} satırı aştı")
            nextline = self.getline()
            satirlar.append(nextline)
            if nextline[:3] == code and nextline[3:4] != "-":
                return "\n".join(satirlar)

    def makeport(self):
        raise FtpDesteklenmiyor("Aktif mod (PORT) devre dışı — yalnızca pasif mod")

    def ntransfercmd(self, cmd, rest=None):
        """Yalnızca pasif mod. Veri soketi kurulamazsa kontrol bağlantısı
        senkron kalır (PASV yanıtı okundu, komut henüz gönderilmedi)."""
        if not self.passiveserver:
            raise FtpDesteklenmiyor("Aktif mod (PORT) devre dışı — yalnızca pasif mod")
        try:
            host, port = self.makepasv()
        except (ftplib.error_proto, ftplib.error_reply, ValueError, IndexError) as exc:
            # Yanıt tamamen okundu, yalnızca içeriği anlaşılamadı — senkron korunur
            raise FtpSunucuHatasi(f"Sunucunun pasif mod yanıtı anlaşılamadı: {_yanit_metni(exc)}") from exc
        try:
            conn = socket.create_connection((host, port), self.timeout,
                                            source_address=self.source_address)
        except (OSError, OverflowError, ValueError) as exc:
            raise FtpSunucuHatasi(
                f"Veri bağlantısı kurulamadı (pasif mod, port {port}): {exc}. "
                "Sunucunun pasif port aralığı güvenlik duvarında kapalı olabilir."
            ) from exc
        try:
            resp = self.sendcmd(cmd)
            # Bazı sunucular 150'den önce 2xx gönderir (ftplib ile aynı tolerans)
            if resp[0] == "2":
                resp = self.getresp()
            if resp[0] != "1":
                raise ftplib.error_reply(resp)
        except BaseException:
            conn.close()
            raise
        return conn, None


# ── Hata sınıflandırma ────────────────────────────────────────────────────────

# Zaten çevrilmiş — tekrar sınıflandırılmaz
_CEVRILMIS = (FtpHatasi, FileNotFoundError, PermissionError, FileExistsError)

_YOK = re.compile(r"no such|not found|does not exist|doesn't exist|cannot find|can't find|bulunamad")
_IZIN = re.compile(r"permission|denied|not allowed|prohibited|forbidden|access|izin")
_VAR = re.compile(r"exists|already")
_KOTA = re.compile(r"quota|disk full|no space|insufficient|exceeded storage")
_TLS = re.compile(r"\btls\b|\bssl\b|encrypt|cleartext|clear text|secure|şifreli")


def _kopma_mi(exc: BaseException) -> bool:
    """Bu hatadan sonra kontrol bağlantısının yanıt sırası güvenilir mi?"""
    if isinstance(exc, _CEVRILMIS):
        return False
    if isinstance(exc, (EOFError, OSError)):  # TimeoutError ve ConnectionError dahil
        return True
    if isinstance(exc, ftplib.error_temp):
        return str(exc).startswith("421")
    # error_reply: 2xx beklenen yerde 1xx/3xx geldi. Senkron bir kanalda bu
    # olmaz — büyük olasılıkla BAŞKA bir komutun yanıtı okundu (kayma).
    if isinstance(exc, (ftplib.error_proto, ftplib.error_reply, _YanitSiniriAsildi)):
        return True
    # Yalın ftplib.Error: "got more than 8192 bytes" — satır yarıda kaldı
    return type(exc) is ftplib.Error


def _kopma_mesaji(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        neden = "FTP sunucusu zamanında yanıt vermedi"
    elif isinstance(exc, ftplib.error_temp):
        neden = f"FTP sunucusu bağlantıyı kapattı ({_yanit_metni(exc, 120)}) — genellikle boşta kalma zaman aşımı"
    elif isinstance(exc, (EOFError, ConnectionError)):
        neden = "FTP sunucusu bağlantıyı kapattı"
    else:
        neden = "FTP sunucusundan beklenmeyen veya aşırı uzun yanıt geldi; bağlantı güvenlik için kapatıldı"
    return f"{neden} — yeniden bağlanın"


def _ceviri(exc: BaseException, islem: str) -> BaseException:
    """ftplib hatasını protokolden bağımsız tipe çevirir (base.py tablosu)."""
    if isinstance(exc, _CEVRILMIS):
        return exc
    metin = _yanit_metni(exc)
    kucuk = metin.lower()
    kod = str(exc)[:3]
    if isinstance(exc, ftplib.error_perm):
        if kod == "501":
            return FtpGecersizGirdi(f"{islem}: sunucu parametreyi kabul etmedi — {metin}")
        if kod in ("500", "502", "504"):
            return FtpDesteklenmiyor(f"{islem}: sunucu bu komutu desteklemiyor — {metin}")
        if kod == "552" or _KOTA.search(kucuk):
            return FtpKotaDoldu(f"Sunucuda disk kotası / alan yetersiz — {metin}")
        if kod == "553":
            return FtpGecersizGirdi(f"Sunucu dosya adını kabul etmedi — {metin}")
        if _IZIN.search(kucuk):
            return PermissionError(f"İzin reddedildi — sunucudaki dosya izinlerini kontrol edin ({metin})")
        if _VAR.search(kucuk):
            return FileExistsError(f"Aynı ada sahip bir dosya/dizin zaten var ({metin})")
        if _YOK.search(kucuk):
            return FileNotFoundError(f"Dosya veya dizin bulunamadı ({metin})")
        return FtpSunucuHatasi(f"{islem} sunucu tarafından reddedildi — {metin}")
    if isinstance(exc, ftplib.error_temp):
        if kod == "452" or _KOTA.search(kucuk):
            return FtpKotaDoldu(f"Sunucuda disk kotası / alan yetersiz — {metin}")
        return FtpSunucuHatasi(f"{islem}: sunucu geçici bir hata bildirdi — {metin}")
    if isinstance(exc, ftplib.error_reply):
        return FtpSunucuHatasi(f"{islem}: beklenmeyen sunucu yanıtı — {metin}")
    if isinstance(exc, ValueError):  # ftplib putline: "illegal newline character"
        return FtpGecersizGirdi("Yol, ad veya kimlik bilgisi kontrol karakteri içeremez")
    return FtpSunucuHatasi(f"{islem} başarısız ({type(exc).__name__})")


def _komut(islem: str):
    """Genel metotları `_calistir` ile sarar: senkron, kırık bağlantı, hata çevirisi."""
    def sarmala(fn):
        @functools.wraps(fn)
        def ic(self, *args, **kwargs):
            return self._calistir(islem, fn, self, *args, **kwargs)
        return ic
    return sarmala


# ── Listeleme ayrıştırıcıları ─────────────────────────────────────────────────

_AYLAR = {a: i for i, a in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}

# drwxr-xr-x   2 kullanici grup   4096 Jan 15 10:30 ad
# -rw-r--r--   1 kullanici        1234 Jan 15  2024 ad      (grup yok)
_UNIX_LIST = re.compile(
    r"^(?P<perm>[bcdlps-][rwxsStTl-]{9})[.+@]?\s+\d+\s+\S+\s+(?:\S+\s+)?"
    r"(?P<size>\d+)\s+(?P<ay>[A-Za-z]{3})\s+(?P<gun>\d{1,2})\s+"
    r"(?P<saat_yil>\d{1,2}:\d{2}|\d{4})\s(?P<ad>.+)$"
)
# 01-15-24  10:30AM       <DIR>          klasor      (IIS / MS-DOS biçimi)
_DOS_LIST = re.compile(
    r"^(?P<ay>\d{2})-(?P<gun>\d{2})-(?P<yil>\d{2,4})\s+(?P<saat>\d{1,2}):(?P<dk>\d{2})(?P<ampm>[AaPp][Mm])?\s+"
    r"(?P<boyut><DIR>|\d+)\s+(?P<ad>.+)$"
)


def _gecerli_ad(ad: str) -> bool:
    """Listelemeden gelen ad güvenle yol bileşeni yapılabilir mi?

    Kötü niyetli ya da yanlış ayrıştırılmış bir satır '../x' veya 'a/b'
    üretirse özyinelemeli silme ağacın DIŞINA çıkardı.
    """
    return bool(ad) and ad not in (".", "..") and "/" not in ad and not _KONTROL.search(ad)


def _izin_metninden_octal(perm: str) -> int:
    deger = 0
    for i, (r, w, x) in enumerate((perm[1:4], perm[4:7], perm[7:10])):
        kaydir = 6 - 3 * i
        deger |= (4 if r == "r" else 0) << kaydir
        deger |= (2 if w == "w" else 0) << kaydir
        deger |= (1 if x in "xst" else 0) << kaydir
    if perm[3] in "sS":
        deger |= 0o4000
    if perm[6] in "sS":
        deger |= 0o2000
    if perm[9] in "tT":
        deger |= 0o1000
    return deger


def _ls_zamani(ay: str, gun: str, saat_yil: str) -> Optional[int]:
    ay_no = _AYLAR.get(ay.lower())
    if not ay_no:
        return None
    try:
        if ":" in saat_yil:
            saat, dk = (int(p) for p in saat_yil.split(":"))
            simdi = time.gmtime()
            yil = simdi.tm_year
            t = calendar.timegm((yil, ay_no, int(gun), saat, dk, 0))
            # ls yalnızca son ~6 ayda saat gösterir: gelecekteyse geçen yıldır
            if t > time.time() + 86400:
                t = calendar.timegm((yil - 1, ay_no, int(gun), saat, dk, 0))
            return t
        return calendar.timegm((int(saat_yil), ay_no, int(gun), 0, 0, 0))
    except (ValueError, OverflowError):
        return None


def list_satiri_ayristir(satir: str) -> Optional[FtpEntry]:
    """LIST çıktısının tek satırı (tel metni) → FtpEntry; anlaşılamazsa None."""
    m = _UNIX_LIST.match(satir)
    if m:
        perm = m["perm"]
        ad = m["ad"]
        if perm[0] == "l":
            tip = "link"
            ad = ad.split(" -> ", 1)[0]
        elif perm[0] == "d":
            tip = "dir"
        else:
            tip = "file"
        ad = telden(ad)
        if not _gecerli_ad(ad):
            return None
        mod = _izin_metninden_octal(perm)
        return FtpEntry(
            name=ad, type=tip, size=int(m["size"]),
            mtime=_ls_zamani(m["ay"], m["gun"], m["saat_yil"]),
            perm_octal=format(mod, "o"), perms=perm,
        )
    m = _DOS_LIST.match(satir)
    if m:
        ad = telden(m["ad"])
        if not _gecerli_ad(ad):
            return None
        yil = int(m["yil"])
        if yil < 100:
            yil += 2000 if yil < 70 else 1900
        saat = int(m["saat"]) % 12 if m["ampm"] else int(m["saat"])
        if m["ampm"] and m["ampm"].lower() == "pm":
            saat += 12
        try:
            mtime = calendar.timegm((yil, int(m["ay"]), int(m["gun"]), saat, int(m["dk"]), 0))
        except (ValueError, OverflowError):
            mtime = None
        dizin = m["boyut"] == "<DIR>"
        return FtpEntry(
            name=ad, type="dir" if dizin else "file",
            size=0 if dizin else int(m["boyut"]), mtime=mtime,
            perm_octal=None, perms=None,
        )
    return None


def _mlsx_zamani(deger: Optional[str]) -> Optional[int]:
    if not deger or len(deger) < 14 or not deger[:14].isdigit():
        return None
    try:
        return calendar.timegm(time.strptime(deger[:14], "%Y%m%d%H%M%S"))
    except (ValueError, OverflowError):
        return None


def mlsx_satiri_ayristir(satir: str, *, mlst: bool = False) -> Optional[FtpEntry]:
    """MLSD/MLST girdisi (RFC 3659: 'gerçek=değer;...; ad') → FtpEntry.

    mlst=True: MLST yanıtı — ad tam yoldur ve cdir/pdir dizin sayılır.
    """
    gercekler, bosluk, ad = satir.partition(" ")
    if not bosluk or not ad:
        return None
    f: dict[str, str] = {}
    for parca in gercekler.split(";"):
        if parca:
            k, _, v = parca.partition("=")
            f[k.strip().lower()] = v
    tip_ham = f.get("type", "").lower()
    if tip_ham in ("cdir", "pdir"):
        if not mlst:
            return None
        tip = "dir"
    elif tip_ham == "dir":
        tip = "dir"
    elif "slink" in tip_ham or "symlink" in tip_ham:   # OS.unix=slink:/hedef
        tip = "link"
    else:
        tip = "file"
    ad = telden(ad)
    if not mlst and not _gecerli_ad(ad):
        return None
    boyut = f.get("size") or f.get("sizd") or ""
    # RFC biçimi "0644"; pyftpdlib Python biçimiyle "0o644" gönderir
    m_mod = re.fullmatch(r"(?:0o)?([0-7]{1,5})", f.get("unix.mode", ""))
    mod = int(m_mod.group(1), 8) if m_mod else None
    if mod is not None:
        tip_biti = {"dir": stat_mod.S_IFDIR, "link": stat_mod.S_IFLNK}.get(tip, stat_mod.S_IFREG)
        perms = stat_mod.filemode(tip_biti | (mod & 0o7777))
        perm_octal = format(mod & 0o7777, "o")
    else:
        perms = perm_octal = None
    return FtpEntry(
        name=ad, type=tip, size=int(boyut) if boyut.isdigit() else 0,
        mtime=_mlsx_zamani(f.get("modify")), perm_octal=perm_octal, perms=perms,
    )


# ── Aktarım tutamacı ──────────────────────────────────────────────────────────

class _FtpAktarim(AktarimTutamaci):
    """Açık RETR/STOR/LIST veri bağlantısı. close() kontrol bağlantısını senkronlar."""

    def __init__(self, backend: "DuzFtpBackend", conn: socket.socket, yazma: bool):
        self._b = backend
        self._conn = conn
        self._yazma = yazma
        self._eof = False
        self._kapali = False
        self.son_hata: Optional[BaseException] = None

    def read(self, n: int) -> bytes:
        if self._kapali:
            raise FtpSunucuHatasi("Aktarım zaten kapalı")
        try:
            veri = self._conn.recv(n)
        except OSError as exc:
            self.close(iptal=True)
            raise FtpSunucuHatasi(f"Veri aktarımı kesildi: {exc}") from exc
        if not veri:
            self._eof = True
        return veri

    def write(self, data: bytes) -> None:
        if self._kapali:
            raise FtpSunucuHatasi("Aktarım zaten kapalı")
        try:
            self._conn.sendall(data)
        except OSError as exc:
            # Sunucu genellikle veri bağlantısını keser ve nedeni kontrol
            # kanalında söyler (552 kota vb.) — o yanıt kullanıcıya daha değerli
            self.close(iptal=True)
            if self.son_hata is not None:
                raise _ceviri(self.son_hata, "Yükleme") from exc
            raise FtpSunucuHatasi(f"Veri aktarımı kesildi: {exc}") from exc

    def close(self, iptal: bool = False) -> None:
        if self._kapali:
            return
        self._kapali = True
        if self._b._aktarim is self:
            self._b._aktarim = None
        # shutdown: başka bir thread recv'de bloklanmışsa onu da uyandırır ve
        # FIN'i hemen gönderir (yalnızca close() bloklu çağrı bitene kadar bekler)
        try:
            self._conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._conn.close()
        except OSError:
            pass
        if not self._yazma and not self._eof:
            iptal = True  # okuma sonuna gelmeden kapatıldı
        ftp = self._b._ftp
        sock = ftp.sock
        eski = sock.gettimeout() if sock is not None else None
        try:
            if iptal:
                if sock is not None:
                    sock.settimeout(min(eski or IPTAL_YANIT_BEKLEME, IPTAL_YANIT_BEKLEME))
                self._iptal_senkronu(ftp)
            else:
                ftp.voidresp()  # 226 / 552 … — OKUNMAZSA SONRAKİ HER KOMUT KAYAR
        except (ftplib.error_temp, ftplib.error_perm) as exc:
            if str(exc).startswith("421"):
                self._b._kirik = True
                raise FtpBaglantiKoptu(_kopma_mesaji(exc)) from exc
            self.son_hata = exc
            raise _ceviri(exc, "Aktarım") from exc
        except FtpBaglantiKoptu:
            self._b._kirik = True
            raise
        except Exception as exc:  # EOF, zaman aşımı, protokol hatası, error_reply
            self._b._kirik = True
            raise FtpBaglantiKoptu(_kopma_mesaji(exc)) from exc
        finally:
            if sock is not None and ftp.sock is sock:
                try:
                    sock.settimeout(eski)
                except OSError:
                    pass

    def _iptal_senkronu(self, ftp: ftplib.FTP) -> None:
        """Yarıda bırakılan aktarımdan sonra kontrol kanalını senkronlar.

        Sunucular burada FARKLI sayıda ve biçimde yanıt verir (Aralık 2026,
        gerçek sunucularla ölçüldü):
            vsftpd    veri kapanınca 426, ABOR'a ayrıca 225
            ProFTPD   veri kapanınca 426, ABOR'a ayrıca 226
            Pure-FTPd veri kapanınca HİÇ yanıt vermez (ABOR bekler); ABOR'a
                      226, araya standart dışı "150 0.5 seconds…" satırları
        Sabit sayıda yanıt okuyan her yöntem birinde kayar ya da asılı kalır.

        Yöntem: ABOR (Pure-FTPd'yi uyandırır) → ilk satır → senkron işaretçisi
        → işaretçinin yanıt satırı gelene kadar aradaki HER SATIR tüketilir.
        Satır düzeyinde okunur: standart dışı çok satırlı bloklar getmultiline'ı
        işaretçinin yanıtını da yutacak şekilde yanıltabilir.

        İşaretçi NOOP DEĞİL "TYPE I"dır: Pure-FTPd'nin kısıtlı derlemeleri NOOP'a
        "500 Unknown command" der. TYPE I bağlanırken doğrulanmıştır, dizinden
        bağımsızdır ve 200 yanıtı hiçbir aktarım/ABOR yanıtıyla çakışmaz.
        """
        # TOPLAM süre sınırı: satır başına soket zaman aşımı yetmez — satırları
        # 9 sn arayla damlatan bir sunucu 64 satırla thread'i ~10 dk tutardı.
        son_an = time.monotonic() + IPTAL_YANIT_BEKLEME

        def satir_oku() -> str:
            kalan = son_an - time.monotonic()
            if kalan <= 0 or ftp.sock is None:
                raise FtpBaglantiKoptu(
                    "Aktarım iptal edildikten sonra sunucu zamanında senkronlanmadı — yeniden bağlanın")
            ftp.sock.settimeout(kalan)
            return ftp.getline()

        ftp.putcmd("ABOR")
        satirlar = [satir_oku()]
        ftp.putcmd("TYPE I")
        bitis = self._b._isaret_kodu + " "
        for _ in range(64):
            satir = satir_oku()
            if satir.startswith(bitis):
                break
            satirlar.append(satir)
        else:
            raise FtpBaglantiKoptu("Aktarım iptal edildikten sonra sunucuyla senkron kurulamadı — yeniden bağlanın")
        for satir in satirlar:
            m = re.match(r"([1-5]\d\d) ", satir)
            if not m:
                continue
            kod = m.group(1)
            if kod == "421":
                raise FtpBaglantiKoptu(_kopma_mesaji(ftplib.error_temp(satir)))
            # 426/451 iptalin beklenen sonucu; 500/502/504 ABOR'u tanımayan sunucu.
            # Geriye kalan hata (552 kota vb.) yüklemenin GERÇEK nedenidir.
            if kod[0] in "45" and kod not in ("426", "451", "500", "502", "504") and self.son_hata is None:
                self.son_hata = (ftplib.error_perm if kod[0] == "5" else ftplib.error_temp)(satir)


# ── Backend ───────────────────────────────────────────────────────────────────

class DuzFtpBackend(FtpBackend):
    """Tek kontrol bağlantılı düz FTP oturumu.

    Kurucu bağlanmaz: `baglan()` ayrı çağrılır ki zaman aşımında session
    katmanı nesneye erişip `kill()` ile bloklanan thread'i serbest bırakabilsin.
    Şifre nesnede SAKLANMAZ — yalnızca `baglan()` argümanıdır.
    """

    capabilities = frozenset({"chmod"})  # SITE CHMOD; sunucu reddederse açık hata

    def __init__(self, ip: str, port: int, kullanici: str, *, zaman_asimi: float = 20.0):
        self._ip = ip
        self._port = port
        self._kullanici = kullanici
        self._ftp = _GuvenliFTP(encoding=TEL_KODLAMASI, timeout=zaman_asimi)
        self._ftp.set_pasv(True)
        self._kirik = False
        self._aktarim: Optional[_FtpAktarim] = None
        self._ev = "/"
        self._mlst = False                 # FEAT'te MLST varsa MLSD/MLST kullanılır
        self._list_a: Optional[bool] = None  # "LIST -a" çalışıyor mu (None: bilinmiyor)
        self._isaret_kodu = "200"          # "TYPE I" yanıt kodu — iptal senkronu işaretçisi

    # ── Altyapı ──────────────────────────────────────────────────────────────
    @property
    def kirik(self) -> bool:
        return self._kirik

    def _calistir(self, islem, fn, *args, **kwargs):
        if self._kirik:
            raise FtpBaglantiKoptu("FTP bağlantısı kapandı — yeniden bağlanın")
        if self._aktarim is not None:
            # Kapatılmamış aktarım: yeni komuttan ÖNCE son yanıtı tüket
            self._aktarim.close(iptal=True)
        try:
            return fn(*args, **kwargs)
        except _CEVRILMIS:
            raise
        except Exception as exc:
            if _kopma_mi(exc):
                self._kirik = True
                raise FtpBaglantiKoptu(_kopma_mesaji(exc)) from exc
            raise _ceviri(exc, islem) from exc

    def _pwd(self) -> str:
        resp = self._ftp.voidcmd("PWD")
        yol = ftplib.parse257(resp) if resp.startswith("257") else ""
        if not yol:
            raise FtpSunucuHatasi("Sunucu çalışma dizinini bildirmedi (PWD yanıtı anlaşılamadı)")
        yol = re.sub(r"/+", "/", telden(yol))
        if not yol.startswith("/"):
            yol = "/" + yol
        return posixpath.normpath(yol)

    def _cwd(self, path: str) -> None:
        self._ftp.voidcmd("CWD " + tele(path))

    def _boyut(self, path: str) -> Optional[int]:
        resp = self._ftp.sendcmd("SIZE " + tele(path))
        m = re.match(r"213\s+(\d+)\s*$", resp)
        return int(m.group(1)) if m else None

    # ── Bağlantı ─────────────────────────────────────────────────────────────
    def baglan(self, sifre: str) -> None:
        """Bağlanır ve oturum açar. OSError/EOFError olduğu gibi yükselir
        (ulaşılamadı / reddedildi / zaman aşımı); diğer her şey FtpHatasi'dır."""
        try:
            self._baglan(sifre)
        except (*_CEVRILMIS, EOFError, OSError):
            raise
        except Exception as exc:
            raise FtpProtokolUyumsuz(
                f"FTP sunucusundan beklenmeyen yanıt: {_yanit_metni(exc, 120)}") from exc

    def _baglan(self, sifre: str) -> None:
        kullanici = tele(self._kullanici)
        sifre_tel = tele(sifre)
        try:
            self._ftp.connect(self._ip, self._port)
        except ftplib.error_proto as exc:
            ham = str(exc)
            if ham.startswith("SSH-"):
                raise FtpProtokolUyumsuz(
                    "Bu port bir SSH/SFTP sunucusuna ait (yanıt: "
                    f"{_yanit_metni(exc, 60)}). Bu araç yalnızca FTP ile bağlanır — "
                    "FTP portu genellikle 21'dir."
                ) from exc
            raise FtpProtokolUyumsuz(
                f"Karşıdaki servis FTP gibi yanıt vermiyor: {_yanit_metni(exc, 80)}") from exc
        except (ftplib.error_temp, ftplib.error_perm) as exc:
            raise FtpSunucuHatasi(f"Sunucu bağlantıyı kabul etmedi — {_yanit_metni(exc)}") from exc

        try:
            self._ftp.login(kullanici, sifre_tel)
        except (ftplib.error_perm, ftplib.error_temp, ftplib.error_reply) as exc:
            metin = _yanit_metni(exc)
            if _TLS.search(metin.lower()):
                raise FtpTlsZorunlu(
                    "Sunucu şifresiz FTP oturumunu kabul etmiyor (yalnızca FTPS/TLS). "
                    "Bu araç yalnızca düz FTP ile bağlanır; bu sunucu için FTPS destekleyen "
                    f"bir istemci kullanın. Sunucu yanıtı: {metin}"
                ) from exc
            if str(exc)[:3] in ("530", "430", "331", "332"):
                raise FtpKimlikHatasi(
                    f"Kimlik doğrulama başarısız — kullanıcı adı veya şifre hatalı ({metin})") from exc
            raise FtpSunucuHatasi(f"Oturum açılamadı — {metin}") from exc

        self._ozellikleri_oku()
        try:
            self._ftp.sendcmd("OPTS UTF8 ON")  # bazı sunucular (IIS) açıkça ister
        except (ftplib.error_perm, ftplib.error_temp, ftplib.error_reply):
            pass
        # TYPE I hem ikili aktarım kipi hem de iptal senkronunun / nabzın
        # işaretçisi: burada çalıştığı kanıtlanır, yanıt kodu saklanır.
        self._isaret_kodu = self._ftp.voidcmd("TYPE I")[:3]
        self._ev = self._pwd()

    def _ozellikleri_oku(self) -> None:
        try:
            resp = self._ftp.sendcmd("FEAT")
        except (ftplib.error_perm, ftplib.error_temp, ftplib.error_reply):
            return
        ozellikler: dict[str, str] = {}
        for satir in resp.split("\n")[1:-1]:
            ad, _, arg = satir.strip().partition(" ")
            if ad:
                ozellikler[ad.upper()] = arg
        self._mlst = "MLST" in ozellikler
        if self._mlst:
            istenen = {"type", "size", "modify", "unix.mode"}
            mevcut = [g.rstrip("*") for g in ozellikler["MLST"].split(";") if g]
            secilen = [g for g in mevcut if g.lower() in istenen]
            if secilen:
                try:
                    self._ftp.sendcmd("OPTS MLST " + ";".join(secilen) + ";")
                except (ftplib.error_perm, ftplib.error_temp, ftplib.error_reply):
                    pass

    # ── Yol çözümleme ────────────────────────────────────────────────────────
    def home(self) -> str:
        return self._ev

    @_komut("Yol çözümleme")
    def realpath(self, path: str) -> str:
        try:
            self._cwd(path)
            return self._pwd()
        except ftplib.error_perm:
            pass  # dizin değil, yok ya da girilemiyor
        ust, ad = posixpath.split(path.rstrip("/"))
        if not ad:
            raise FileNotFoundError("Dizin bulunamadı veya erişilemiyor")
        try:
            self._cwd(ust or "/")
        except ftplib.error_perm as exc:
            raise FileNotFoundError(f"Üst dizin bulunamadı veya erişilemiyor ({_yanit_metni(exc)})") from exc
        return posixpath.join(self._pwd(), ad)

    # ── Listeleme ────────────────────────────────────────────────────────────
    def _satirlari_oku(self, komut: str, satir_siniri: Optional[int]) -> tuple[list[str], bool]:
        """Veri bağlantısından metin satırları okur → (satırlar, kesildi_mi)."""
        self._ftp.voidcmd("TYPE A")
        conn = self._ftp.transfercmd(komut)
        aktarim = _FtpAktarim(self, conn, yazma=False)
        self._aktarim = aktarim
        satirlar: list[str] = []
        tampon = b""
        toplam = 0
        son_an = time.monotonic() + LISTELEME_SURESI
        kesildi = False
        try:
            while True:
                parca = aktarim.read(65536)
                if not parca:
                    break
                toplam += len(parca)
                if toplam > MAX_LISTELEME_BAYTI or time.monotonic() > son_an:
                    kesildi = True
                    break
                tampon += parca
                *tamamlanan, tampon = tampon.split(b"\n")
                satirlar.extend(s.rstrip(b"\r").decode(TEL_KODLAMASI) for s in tamamlanan)
                if len(satirlar) >= min(satir_siniri or MAX_LISTELEME_SATIR_SAYISI, MAX_LISTELEME_SATIR_SAYISI):
                    kesildi = True
                    break
                if len(tampon) > MAX_LISTELEME_SATIRI:
                    raise FtpSunucuHatasi("Sunucu anlaşılamayan (aşırı uzun) bir listeleme satırı gönderdi")
            if not kesildi and tampon.strip():
                satirlar.append(tampon.rstrip(b"\r").decode(TEL_KODLAMASI))
        except BaseException:
            aktarim.close(iptal=True)
            raise
        aktarim.close(iptal=kesildi)
        return satirlar, kesildi

    def _listele_mlsd(self, path: str, limit: Optional[int]):
        satirlar, kesildi = self._satirlari_oku(
            "MLSD " + tele(path), None if limit is None else limit + 2)
        girdiler = [g for g in (mlsx_satiri_ayristir(s) for s in satirlar) if g]
        return girdiler, kesildi

    def _listele_list(self, path: str, limit: Optional[int]):
        # LIST argümanı bazı sunucularda glob olarak yorumlanır ('[' içeren ad);
        # bu yüzden dizine girilir ve LIST argümansız (yalnızca -a ile) gönderilir.
        self._cwd(path)
        sinir = None if limit is None else limit + 3  # "total N", ".", ".."
        # "-a" olmadan çoğu sunucu .htaccess gibi nokta-dosyalarını GİZLER —
        # hosting desteğinde en sık düzenlenen dosya tam olarak budur.
        a_hatasi = False
        if self._list_a is not False:
            try:
                satirlar, kesildi = self._satirlari_oku("LIST -a", sinir)
                girdiler = [g for g in (list_satiri_ayristir(s) for s in satirlar) if g]
                if girdiler or self._list_a:
                    self._list_a = True
                    return girdiler, kesildi
            except ftplib.error_perm:
                a_hatasi = True
        # "-a" reddedildi ya da ad sanılıp boş döndü → düz LIST ile doğrula.
        # Düz LIST de başarısız olursa sorun "-a" değildir (ör. okuma izni yok):
        # hata yükselir ve öğrenilen bilgi DEĞİŞMEZ.
        satirlar, kesildi = self._satirlari_oku("LIST", sinir)
        girdiler = [g for g in (list_satiri_ayristir(s) for s in satirlar) if g]
        if a_hatasi or girdiler:
            self._list_a = False
        return girdiler, kesildi

    def _listele(self, path: str, limit: Optional[int]):
        """→ (girdiler, kesildi, mlsd_mi)"""
        if self._mlst:
            try:
                return (*self._listele_mlsd(path, limit), True)
            except ftplib.error_perm as exc:
                kod = str(exc)[:3]
                if kod in ("500", "502", "504"):
                    self._mlst = False   # MLSD hiç yok — bir daha deneme
                elif kod != "501":
                    raise
        return (*self._listele_list(path, limit), False)

    @_komut("Dizin listeleme")
    def listdir(self, path: str, limit: Optional[int] = None, link_duyarli: bool = False):
        """link_duyarli=True: YIKICI işlemler (özyinelemeli silme) için.

        MLSD'nin link bildirimi sunucuya göre değişir: bazıları (pyftpdlib,
        stat() kullanan sunucular) dizine işaret eden linki 'dir' gösterir.
        LIST ise Unix sunucularda lstat semantiğindedir ve 'l' der. Bu kipte
        MLSD sonucu LIST ile çapraz doğrulanır; ikisinden biri link diyorsa
        girdi link sayılır. Normal gezinmede çift maliyet ödenmez.
        """
        girdiler, kesildi, mlsd_mi = self._listele(path, limit)
        if link_duyarli and mlsd_mi:
            try:
                list_girdileri, _ = self._listele_list(path, None)
            except ftplib.error_perm:
                list_girdileri = []   # LIST yok/izin yok — PWD işareti kalır
            linkler = {g["name"] for g in list_girdileri if g["type"] == "link"}
            for girdi in girdiler:
                if girdi["name"] in linkler:
                    girdi["type"] = "link"
        if limit is not None and len(girdiler) > limit:
            girdiler, kesildi = girdiler[:limit], True
        return girdiler, kesildi

    @_komut("Bilgi alma")
    def stat(self, path: str) -> FtpEntry:
        ad = posixpath.basename(path.rstrip("/")) or "/"
        if self._mlst:
            try:
                resp = self._ftp.sendcmd("MLST " + tele(path))
                for satir in resp.split("\n")[1:-1]:
                    girdi = mlsx_satiri_ayristir(satir[1:] if satir.startswith(" ") else satir, mlst=True)
                    if girdi:
                        girdi["name"] = ad
                        return girdi
            except ftplib.error_perm as exc:
                kod = str(exc)[:3]
                if kod in ("500", "502", "504"):
                    self._mlst = False
                elif kod != "501":
                    raise
        # Dizin mi?
        try:
            self._cwd(path)
            return FtpEntry(name=ad, type="dir", size=0, mtime=None, perm_octal=None, perms=None)
        except ftplib.error_perm:
            pass
        # Dosya: SIZE (RFC 3659). ProFTPD ASCII modda SIZE'ı reddeder → önce TYPE I
        try:
            self._ftp.voidcmd("TYPE I")
            boyut = self._boyut(path)
            if boyut is not None:
                return FtpEntry(name=ad, type="file", size=boyut, mtime=None, perm_octal=None, perms=None)
        except ftplib.error_perm:
            pass  # yok, ya da SIZE desteklenmiyor — listeleme kesin söyler
        # Son çare: üst dizini listeleyip adı ara
        ust = posixpath.dirname(path.rstrip("/")) or "/"
        girdiler, _, _ = self._listele(ust, None)
        for girdi in girdiler:
            if girdi["name"] == ad:
                return girdi
        raise FileNotFoundError("Dosya veya dizin bulunamadı")

    # ── Değişiklikler ────────────────────────────────────────────────────────
    @_komut("Dizin oluşturma")
    def mkdir(self, path: str) -> None:
        self._ftp.voidcmd("MKD " + tele(path))

    @_komut("Yeniden adlandırma")
    def rename(self, src: str, dst: str) -> None:
        resp = self._ftp.sendcmd("RNFR " + tele(src))
        if resp[:1] != "3":
            raise ftplib.error_reply(resp)
        self._ftp.voidcmd("RNTO " + tele(dst))

    @_komut("Dosya silme")
    def delete_file(self, path: str) -> None:
        self._ftp.voidcmd("DELE " + tele(path))

    @_komut("Dizin silme")
    def rmdir(self, path: str) -> None:
        self._ftp.voidcmd("RMD " + tele(path))

    @_komut("İzin değiştirme (SITE CHMOD)")
    def chmod(self, path: str, mode: int) -> None:
        self._ftp.voidcmd(f"SITE CHMOD {mode & 0o7777:o} " + tele(path))

    @_komut("Bağlantı canlı tutma")
    def keepalive(self) -> None:
        # NOOP DEĞİL: Pure-FTPd'nin kısıtlı derlemeleri NOOP'a 500 der ve nabız
        # her boştaki oturumu düşürürdü. TYPE I bağlanırken doğrulandı.
        self._ftp.voidcmd("TYPE I")

    # ── İçerik ───────────────────────────────────────────────────────────────
    def _ac(self, komut: str, path: str, yazma: bool) -> _FtpAktarim:
        self._ftp.voidcmd("TYPE I")
        conn = self._ftp.transfercmd(komut + " " + tele(path))
        self._aktarim = _FtpAktarim(self, conn, yazma=yazma)
        return self._aktarim

    @_komut("İndirme")
    def open_read(self, path: str) -> AktarimTutamaci:
        return self._ac("RETR", path, yazma=False)

    @_komut("Yükleme")
    def open_write(self, path: str) -> AktarimTutamaci:
        return self._ac("STOR", path, yazma=True)

    @_komut("Dosya okuma")
    def read_bytes(self, path: str, max_bytes: int) -> bytes:
        aktarim = self._ac("RETR", path, yazma=False)
        parcalar: list[bytes] = []
        alinan = 0
        try:
            while alinan < max_bytes:
                parca = aktarim.read(min(65536, max_bytes - alinan))
                if not parca:
                    break
                parcalar.append(parca)
                alinan += len(parca)
        except BaseException:
            aktarim.close(iptal=True)
            raise
        aktarim.close()  # EOF'a varılmadıysa kendisi iptal sayar
        return b"".join(parcalar)

    @_komut("Dosya yazma")
    def write_bytes(self, path: str, data: bytes) -> None:
        aktarim = self._ac("STOR", path, yazma=True)
        try:
            for i in range(0, len(data), 65536):
                aktarim.write(data[i:i + 65536])
        except BaseException:
            aktarim.close(iptal=True)
            raise
        aktarim.close()  # 552 kota vb. burada yükselir

    # ── Kapanış ──────────────────────────────────────────────────────────────
    def kill(self) -> None:
        self._kirik = True
        aktarim = self._aktarim
        for sock in (getattr(aktarim, "_conn", None), self._ftp.sock):
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self, nazik: bool = True) -> None:
        try:
            if self._aktarim is not None:
                try:
                    self._aktarim.close(iptal=True)
                except Exception:
                    nazik = False
            if nazik and not self._kirik and self._ftp.sock is not None:
                try:
                    self._ftp.sock.settimeout(5)
                    self._ftp.quit()
                except Exception:
                    pass
        finally:
            self._kirik = True
            try:
                self._ftp.close()
            except Exception:
                pass
