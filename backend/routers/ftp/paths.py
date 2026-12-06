"""Uzak yol güvenliği — path traversal jail'i.

Dürüst uyarı: bu jail bir GÜVENLİK sınırı değil, KARIŞIKLIK önleyicidir.
Teknisyen FTP kimlik bilgisine zaten sahiptir; hesabın neye erişebileceğini
FTP SUNUCUSU belirler (chroot, dosya izinleri). Jail, paneli yol
karışıklığından korur: arayüz kök ("/") olarak oturumun ev dizinini görür ve
saf string hileleriyle (../, kontrol karakteri, mutlak yol) onun dışına
çıkamaz. Uzak SYMLINK'ler saf string mantığını yenebildiği için eylemden önce
sunucunun kendi çözümlemesiyle (CWD + PWD) yeniden doğrulama da yapılır —
session.py `_resolve`. Dosyaya işaret eden symlink'ler FTP'de çözümlenemez;
onları sunucunun kendi chroot'u sınırlar.
"""
import posixpath
import re

from fastapi import HTTPException

# FTP komutları satır tabanlıdır: yoldaki CR/LF ikinci bir komut enjekte eder
# ("a.txt\r\nDELE index.php"). Null bayt dahil tüm C0 kontrol karakterleri ve
# DEL burada, sunucuya hiçbir şey gitmeden reddedilir.
_KONTROL_KARAKTERI = re.compile(r"[\x00-\x1f\x7f]")


def safe_join(root: str, user_path: str) -> str:
    """Kullanıcının verdiği yolu jail köküne bağlar.

    Kullanıcı yolları her zaman jail köküne göre yorumlanır: "/" = kök.
    Kontrol karakteri reddi → normpath → normpath SONRASI '..' reddi → kök
    prefix kontrolü. Dönen değer sunucudaki gerçek mutlak yoldur.
    """
    if user_path is None or "\x00" in user_path:
        raise HTTPException(400, "Geçersiz yol")
    if _KONTROL_KARAKTERI.search(user_path):
        raise HTTPException(400, "Yol kontrol karakteri (satır sonu, sekme vb.) içeremez")

    # Her zaman '/' köklü normalize et ("a/b", "/a/b", "" hepsi aynı davranır).
    #
    # Ardışık bölüler ÖNCE tek bölüye indirilir: POSIX normpath baştaki TAM
    # İKİ bölüyü korur ("//" → "//"). Kök "/" iken (chroot'lu FTP hesabı — en
    # yaygın durum) "/" yolu "//"ye dönüşür ve "kök silinemez" gibi eşitlik
    # kontrolleri sessizce atlanırdı.
    #
    # strip() YOK: "rapor.pdf " (sondaki boşluk) geçerli bir dosya adıdır;
    # kırpmak işlemi BAŞKA bir dosyaya (rapor.pdf) uygulatırdı — silme dahil.
    normalized = posixpath.normpath(re.sub(r"/+", "/", "/" + user_path))

    # normpath SONRASI kontrol: "a/../../b" gibi diziler normpath'te çözülür,
    # geriye '..' kaldıysa kök dışına çıkma girişimidir
    if ".." in normalized.split("/"):
        raise HTTPException(400, "Yol kök dizinin dışına çıkamaz")

    # Kök '/' ise rstrip sonucu '' olur — '//' gibi çift bölü prefix'i üretmemek
    # için birleştirme ve kontrol soyulmuş kök üzerinden yapılır
    root_stripped = root.rstrip("/")
    joined = posixpath.normpath(root_stripped + normalized)
    base = root_stripped or "/"

    if joined != base and not joined.startswith(root_stripped + "/"):
        raise HTTPException(400, "Yol kök dizinin dışına çıkamaz")
    return joined


def to_user_path(root: str, real_path: str) -> str:
    """Sunucu yolunu arayüzün gördüğü jail-göreli yola çevirir."""
    root = root.rstrip("/") or "/"
    if real_path == root:
        return "/"
    if real_path.startswith(root + "/"):
        return real_path[len(root):]
    return "/"
