# aturan_kemasan.py
# ==========================================================
# SATU SUMBER ATURAN KEMASAN & IDENTITAS PART NUMBER
# Dipakai SEMUA aplikasi (wms_core, LTIn, LTOut, LTOut2, RQC, rx_2d, laporan_pengiriman, app.py).
# File ini sengaja tidak memakai streamlit / supabase agar ringan diimpor di mana pun.
#
# Struktur Part Number:  [PLANT 3 huruf][KODE BARANG][KEMASAN 1 huruf] [VARIAN PALET opsional]
#   MJSCN0302412D           -> plant MJS, kemasan D (Dus)
#   CK1CN0302412D 1P=15B    -> plant CK1, kemasan D (Dus), varian palet non-standar 1 palet = 15 box
#   MJSCJ0203504K           -> plant MJS, kemasan K (Impraboard)
#
# Kemasan (huruf terakhir KODE INTI, bukan huruf terakhir teks lengkap):
#   D, G = Dus | C = Sak | A = Nictainer | K = Impraboard | E, L = Ball (botol, disimpan di AREA LUAR RAK)
# Varian "1P=xxB" (B = Box) hanya mengubah isi per palet (sudah tercatat di Master_Produk.csv),
# satuan pecahannya tetap mengikuti kode inti (umumnya Dus).
# ==========================================================
import re

# huruf kemasan -> (nama satuan, kolom isi pcs per satuan di Master_Produk.csv, kapasitas lorong ala dus?)
KEMASAN = {
    "D": ("Dus", "Box / Pallet", True),
    "G": ("Dus", "Box / Pallet", True),
    "K": ("Impraboard", "Box / Pallet", True),
    "C": ("Sak", "Sac / Pallet", False),
    "A": ("Nictainer", "Box / Pallet", False),
    # Botol: isi pcs per ball disimpan di kolom "Box / Pallet" Master_Produk.csv
    "E": ("Ball", "Box / Pallet", False),
    "L": ("Ball", "Box / Pallet", False),
}
# Kemasan yang barangnya TIDAK disimpan di racking A-G (tidak boleh muncul di pilihan inbound/outbound rak)
KEMASAN_LUAR_RAK = {"E", "L"}
KEMASAN_DEFAULT = ("Dus", "Box / Pallet", True)

POLA_VARIAN_PALET = re.compile(r"\s+(\d+\s*P\s*=\s*\d+\s*[A-Z]+)\s*$", re.IGNORECASE)


def bersihkan_part(part_number) -> str:
    s = "" if part_number is None else str(part_number)
    if s.strip().lower() in ("nan", "none"):
        return ""
    return " ".join(s.strip().upper().split())


def kode_inti(part_number) -> str:
    """Part Number tanpa varian palet: 'CK1CN0302412D 1P=15B' -> 'CK1CN0302412D'."""
    p = bersihkan_part(part_number)
    return p.split(" ")[0] if p else ""


def varian_palet(part_number) -> str:
    """'CK1CN0302412D 1P=15B' -> '1P=15B'; tanpa varian -> ''."""
    m = POLA_VARIAN_PALET.search(bersihkan_part(part_number))
    return m.group(1).replace(" ", "") if m else ""


def huruf_kemasan(part_number) -> str:
    inti = kode_inti(part_number)
    return inti[-1] if inti else ""


def info_kemasan(part_number) -> tuple:
    return KEMASAN.get(huruf_kemasan(part_number), KEMASAN_DEFAULT)


def is_luar_rak(part_number) -> bool:
    """True untuk barang yang disimpan di area luar racking (saat ini: botol, kemasan Ball)."""
    return huruf_kemasan(part_number) in KEMASAN_LUAR_RAK


def get_satuan_kemasan(part_number) -> str:
    """Nama satuan pecahan: Dus / Sak / Nictainer / Impraboard."""
    return info_kemasan(part_number)[0]


def is_satuan_sak(part_number) -> bool:
    return huruf_kemasan(part_number) == "C"


def kolom_isi_satuan(part_number) -> str:
    """Kolom Master_Produk.csv berisi jumlah pcs per 1 satuan pecahan."""
    return info_kemasan(part_number)[1]


def is_kapasitas_dus(part_number) -> bool:
    """True -> kapasitas lorong ala dus (32 / 46 palet); False -> ala sak (31 / 44 palet)."""
    return bool(info_kemasan(part_number)[2])


def kode_plant(part_number) -> str:
    """3 huruf pertama: MJS (Mojosari), CK1 (Cikarang 1), CK5, CKS, dst."""
    inti = kode_inti(part_number)
    return inti[:3] if len(inti) > 3 else ""


def kode_keluarga(part_number) -> str:
    """
    Kode barang tanpa kode plant & tanpa varian palet -> barang fisik yang sama.
    MJSCN0302412D, CK1CN0302412D, 'CK1CN0302412D 1P=15B' -> 'CN0302412D'
    """
    inti = kode_inti(part_number)
    return inti[3:] if len(inti) > 3 else inti


def sekeluarga(part_a, part_b) -> bool:
    ka, kb = kode_keluarga(part_a), kode_keluarga(part_b)
    return bool(ka) and ka == kb


def label_part(part_number, nama_barang: str = "") -> str:
    """Label pilihan yang selalu unik: 'Nama Barang — PART NUMBER'."""
    p = bersihkan_part(part_number)
    n = " ".join(str(nama_barang or "").split())
    return f"{n} — {p}" if (n and p) else (n or p)


def badge_kemasan(part_number) -> str:
    sat = get_satuan_kemasan(part_number)
    ikon = {"Dus": "📦", "Sak": "👝", "Nictainer": "🗃️", "Impraboard": "🟦", "Ball": "🍶"}.get(sat, "📦")
    var = varian_palet(part_number)
    return f"[{ikon} {sat.upper()}{' ' + var if var else ''}]"


# ----------------------------------------------------------
# IDENTITAS RESMI (UNTUK COA & LAPORAN KE CUSTOMER)
# ----------------------------------------------------------
# Varian palet "1P=xxB" / "1P=xxS" hanya siasat penataan gudang. Di dokumen resmi (COA, laporan
# pengiriman) produk ditampilkan dengan kode & nama aslinya. Konversi pcs TETAP memakai Part Number varian.
POLA_VARIAN_NAMA = re.compile(r"\s+\d+\s*P\s*=\s*\d+\s*[A-Z]+\s*$", re.IGNORECASE)


def kode_resmi(part_number) -> str:
    """'CK1CN1202501D 1P=15B' -> 'CK1CN1202501D'."""
    return kode_inti(part_number)


# Keterangan kemasan internal yang tidak ditampilkan di dokumen resmi
POLA_KEMASAN_NAMA = re.compile(r"\s*[\(\[]?\s*\bimpraboard\b\s*[\)\]]?", re.IGNORECASE)


def nama_resmi(nama_barang) -> str:
    """
    Nama untuk COA / laporan resmi (tanpa siasat & keterangan kemasan internal):
    'Cup Natural 150ml, 2.5gr (CK1), KIPAS 1P=15B'       -> 'Cup Natural 150ml, 2.5gr (CK1), KIPAS'
    'Cup Color White 180ml, 3.5gr, Wings (Impraboard)'   -> 'Cup Color White 180ml, 3.5gr, Wings'
    """
    n = " ".join(str(nama_barang or "").split())
    n = POLA_VARIAN_NAMA.sub("", n)
    n = POLA_KEMASAN_NAMA.sub("", n)
    n = re.sub(r"\s+,", ",", n)
    return re.sub(r"[\s,]+$", "", " ".join(n.split())).strip()


# ==========================================================
# KATEGORI QC (dipakai Approval QC & Laporan/COA untuk membatasi produk per PIC)
# ==========================================================
KATEGORI_QC = ("Cup Natural", "Cup Color", "Cup Printing", "All Preform")
_KATA_WARNA = (
    "COLOR", "COLOUR", "MERAH", "BIRU", "HIJAU", "KUNING", "COKLAT", "COKELAT", "PUTIH", "HITAM",
    "ORANGE", "UNGU", "PINK", "GOLD", "SILVER", "TOSCA", "MAROON", "RED", "BLUE", "GREEN", "YELLOW",
)


def kategori_qc(part_number, nama_produk="", meta="") -> str:
    """Cup Natural / Cup Color / Cup Printing / All Preform dari Part Number + nama (+ teks master)."""
    import re as _re
    gab = f"{str(part_number or '').upper()} {str(nama_produk or '').upper()} {str(meta or '').upper()}"
    if "MOUNTEA" in gab and _re.search(r"2[.,]9|3[.,]1", gab):
        return "Cup Color"
    # Botol ditangani PIC Preform
    if is_luar_rak(part_number) or "BOTTLE" in gab or "BOTOL" in gab:
        return "All Preform"
    if "PREFORM" in gab or "PFM" in gab:
        return "All Preform"
    if "PRINTING" in gab or "PRINT" in gab or "PRT" in gab:
        return "Cup Printing"
    if any(_re.search(rf"\b{w}\b", gab) for w in _KATA_WARNA):
        return "Cup Color"
    return "Cup Natural"
