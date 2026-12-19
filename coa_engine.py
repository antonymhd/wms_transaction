# coa_engine.py
"""
Mesin pengisi COA resmi dari file master Excel QC (formulir F.QA.GNR.011).

Tidak bergantung pada Streamlit / Supabase, sehingga bisa diuji terpisah.
Prinsip kerja:
  1. Label dicari otomatis ("Certificate No.", "Customer Name", "Delivery Date",
     "Production date" / "Production / Expired date", "Note", tabel "Shift - Production Lot -
     Delivery Quantity"). Sel isian = sel pertama setelah tanda ":" di kanan label.
  2. Formulir berisi 2 salinan COA berdampingan (kiri & kanan). Peta sel sisi kiri dicari,
     lalu sisi kanan dihitung dari jarak kolom antara label yang muncul dua kali.
  3. Sel yang berisi RUMUS tidak pernah ditimpa (mis. sisi kanan `=+F9`, Expired `=+M11+8*30`,
     TOTAL `=SUM(...)`), sehingga logika master QC tetap berjalan.
  4. Sheet lain dihapus; hasilnya 1 sheet identik dengan master + isian.
  5. 1 tanggal produksi = 1 COA = 1 Certificate No. 1 COA -> hanya salinan kiri yang dicetak (A4 tegak);
     2 COA (2 tanggal produksi) -> kiri & kanan berdampingan dalam 1 lembar (A4 mendatar), nomor masing-masing.
  6. Master dibuka hanya sheet yang dipakai (master_satu_sheet), jauh lebih cepat daripada
     membuka seluruh file (puluhan sheet).
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
import warnings
from collections import Counter
from copy import copy
from datetime import date, datetime

import openpyxl
from openpyxl.cell.cell import MergedCell
from openpyxl.styles import Alignment

SHIFT_ROMAWI = ("I", "II", "III")
# Format pendek agar tidak tampil "###" di kolom sempit (dipakai bila sel master belum berformat tanggal)
FORMAT_TANGGAL_DEFAULT = "d-mmm-yy"
SHEET_DIABAIKAN = {"KODE MATERIAL", "OBSOLETE"}

LABEL_KUNCI = {
    "certificate_no": ("certificate no",),
    "customer": ("customer name",),
    "delivery_date": ("delivery date",),
    "production_date": ("production / expired date", "production/expired date", "production date"),
    "product_code": ("product code",),
    "product_number": ("product number",),
    "product_description": ("product description", "product name"),
    # Isian kepala tambahan (form COA menyesuaikan baris yang ADA di sheet master)
    "part_no": ("part no", "part / no", "part/no"),
    "composition": ("composition",),
    "colour": ("colour", "color"),
    "grade": ("grade",),
    "vendor": ("vendor",),
    "lot_bahan": ("lot",),
    "pic": ("pic",),
}

# Label yang harus PERSIS (bukan awalan), agar "lot" tidak tertukar dengan "lot number"/"lot produksi"
LABEL_PERSIS = {"lot_bahan": ("lot",), "pic": ("pic",)}

# Isian yang bisa diedit QC di form COA: (kunci, label tampil, cakupan)
#   cakupan "kirim" = 1 isian untuk semua COA dalam 1 pengiriman
#   cakupan "coa"   = per COA (per tanggal produksi), mis. resin/bahan baku yang bisa berganti
ISIAN_EDIT = [
    ("product_code", "Product Code", "kirim"),
    ("product_number", "Product Number", "kirim"),
    ("part_no", "Part No", "kirim"),
    ("colour", "Colour", "kirim"),
    ("pic", "PIC", "kirim"),
    ("composition", "Composition", "kirim"),
    ("grade", "Grade (bahan baku)", "coa"),
    ("vendor", "Vendor (bahan baku)", "coa"),
    ("lot_bahan", "Lot bahan baku", "coa"),
]

# Format baku lot: [Mesin 1-6][Grup A-D][Shift 1-3][DDMMYY]
POLA_LOT = re.compile(r"^[1-6][A-D]([1-3])(\d{2})(\d{2})(\d{2})$")


# ----------------------------------------------------------------------------
# Utilitas dasar
# ----------------------------------------------------------------------------
def _norm(v) -> str:
    if v is None:
        return ""
    return re.sub(r"\s+", " ", str(v)).strip().lower()


def _is_formula(v) -> bool:
    return isinstance(v, str) and v.startswith("=")


def _is_colon(v) -> bool:
    s = "" if v is None else str(v).strip()
    return s in (":", ": ") or s == ":"


def _is_colon_gabung(v) -> bool:
    """Sel berisi titik dua + teks sekaligus, mis. ': PT TIRTA ALAM SEGAR' (bukan rumus)."""
    return isinstance(v, str) and not v.startswith("=") and v.strip().startswith(":") and len(v.strip()) > 1


def _buang_colon_depan(v):
    if isinstance(v, str) and v.strip().startswith(":"):
        return v.strip()[1:].strip()
    return v


def _angka_bila_digit(v):
    """'3000011856' -> 3000011856 (tampil seperti master tanpa tanda teks); selain angka dibiarkan teks."""
    s = re.sub(r"\s+", "", str(v or ""))
    return int(s) if s.isdigit() and len(s) < 16 else (str(v).strip() if v else "")


def _top_left(ws, row: int, col: int):
    """Mengembalikan sel kiri-atas bila (row, col) berada di dalam merged range."""
    cell = ws.cell(row=row, column=col)
    if isinstance(cell, MergedCell):
        for rng in ws.merged_cells.ranges:
            if rng.min_row <= row <= rng.max_row and rng.min_col <= col <= rng.max_col:
                return ws.cell(row=rng.min_row, column=rng.min_col)
    return cell


def _merged_end_col(ws, row: int, col: int) -> int:
    for rng in ws.merged_cells.ranges:
        if rng.min_row <= row <= rng.max_row and rng.min_col <= col <= rng.max_col:
            return rng.max_col
    return col


def _iter_label_cells(ws, max_row=70, max_col=60):
    for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row, max_row), max_col=min(ws.max_column, max_col)):
        for c in row:
            if isinstance(c.value, str) and not c.value.startswith("="):
                yield c


def _cari_label(ws, kunci: tuple):
    """Semua sel yang teksnya diawali salah satu kunci label, urut (baris, kolom)."""
    hasil = []
    for c in _iter_label_cells(ws):
        n = _norm(c.value)
        if any(n.startswith(k) for k in kunci):
            hasil.append(c)
    return sorted(hasil, key=lambda x: (x.row, x.column))


def _target_setelah_titik_dua(ws, row: int, col_label: int, batas_kolom: int = 14):
    """Sel isian = kolom pertama setelah ':' di kanan label (dibatasi agar tidak melompat ke label lain)."""
    start = _merged_end_col(ws, row, col_label) + 1
    for col in range(start, start + batas_kolom):
        v = ws.cell(row=row, column=col).value
        if _is_colon(v):
            return _top_left(ws, row, col + 1)
        if _is_colon_gabung(v):
            # Titik dua & isi dalam 1 sel, mis. ": PT TIRTA ALAM SEGAR" -> sel ini sendiri yang diisi
            return _top_left(ws, row, col)
        # Bertemu label lain sebelum ':' -> label ini tidak punya sel isian
        n = _norm(v)
        if n and not _is_formula(v) and any(n.startswith(k) for ks in LABEL_KUNCI.values() for k in ks):
            return None
    return None


# ----------------------------------------------------------------------------
# Deteksi peta sel
# ----------------------------------------------------------------------------
def _hitung_offset_kanan(ws):
    """Jarak kolom salinan COA kanan terhadap kiri (None bila hanya 1 salinan)."""
    selisih = Counter()
    kunci_semua = ("certificate no", "customer name", "product name", "product code",
                   "composition", "colour", "note", "shift", "production lot", "certificate of analysis")
    for k in kunci_semua:
        per_baris = {}
        for c in _cari_label(ws, (k,)):
            per_baris.setdefault(c.row, []).append(c.column)
        for cols in per_baris.values():
            cols = sorted(set(cols))
            if len(cols) >= 2:
                selisih[cols[1] - cols[0]] += 1
    if not selisih:
        return None
    off, _ = selisih.most_common(1)[0]
    return off if off >= 8 else None


def _deteksi_tabel_shift(ws):
    """Mencari tabel Shift / Production Lot / Delivery Quantity sisi kiri."""
    lot_hdrs = _cari_label(ws, ("production lot",))
    if not lot_hdrs:
        return None
    hdr = lot_hdrs[0]
    hr = hdr.row
    shift_hdr = next((c for c in _cari_label(ws, ("shift",)) if c.row == hr and c.column < hdr.column), None)
    qty_hdr = next((c for c in _cari_label(ws, ("delivery quantity",)) if c.row == hr and c.column > hdr.column), None)
    if shift_hdr is None or qty_hdr is None:
        return None

    baris_shift = {}
    total_row = None
    for r in range(hr + 1, hr + 7):
        v = _norm(ws.cell(row=r, column=shift_hdr.column).value).upper()
        if v in SHIFT_ROMAWI:
            baris_shift[v] = r
        elif v == "TOTAL":
            total_row = r
            break
    if set(baris_shift) != set(SHIFT_ROMAWI):
        return None

    # Kolom lot & qty ditentukan dari baris Shift I (baris II/III kadang berisi rumus '=+H40' alih-alih ':')
    r1 = baris_shift["I"]
    lot_col = qty_col = None
    for col in range(shift_hdr.column + 1, qty_hdr.column):
        if _is_colon(ws.cell(row=r1, column=col).value):
            lot_col = _top_left(ws, r1, col + 1).column
            break
    for col in range(qty_hdr.column, qty_hdr.column + 4):
        if _is_colon(ws.cell(row=r1, column=col).value):
            qty_col = _top_left(ws, r1, col + 1).column
            break
    if lot_col is None:
        lot_col = hdr.column
    if qty_col is None:
        return None

    total_col = None
    if total_row:
        for col in range(qty_hdr.column, qty_hdr.column + 4):
            if _is_colon(ws.cell(row=total_row, column=col).value):
                total_col = _top_left(ws, total_row, col + 1).column
                break
    return {
        "rows": baris_shift,
        "lot_col": lot_col,
        "qty_col": qty_col,
        "total_row": total_row,
        "total_col": total_col or qty_col,
    }


def deteksi_peta_sheet(ws) -> dict:
    """
    Mengembalikan peta sel isian sisi kiri + offset sisi kanan.
    `didukung` False bila sheet bukan formulir COA standar (mis. format AWI).
    """
    peta = {"fields": {}, "tabel": None, "offset": None, "note": None, "didukung": False, "alasan": ""}
    for nama, kunci in LABEL_KUNCI.items():
        lbls = _cari_label(ws, kunci)
        if nama in LABEL_PERSIS:
            lbls = [c for c in lbls if _norm(c.value).rstrip(" :") in LABEL_PERSIS[nama]]
        if lbls:
            # Hanya salinan COA KIRI (salinan kanan berjarak >= 8 kolom diisi lewat offset)
            kol_min = min(c.column for c in lbls)
            lbls = [c for c in lbls if c.column < kol_min + 8]
        for lbl in lbls:
            tgt = _target_setelah_titik_dua(ws, lbl.row, lbl.column)
            if tgt is not None:
                peta["fields"][nama] = tgt.coordinate
                break

    notes = _cari_label(ws, ("note",))
    notes = [c for c in notes if _norm(c.value).rstrip(" :") == "note"]
    if notes:
        n = notes[0]
        peta["note"] = _top_left(ws, n.row, _merged_end_col(ws, n.row, n.column) + 1).coordinate

    peta["tabel"] = _deteksi_tabel_shift(ws)
    peta["offset"] = _hitung_offset_kanan(ws)

    wajib = ("certificate_no", "customer", "delivery_date")
    kurang = [k for k in wajib if k not in peta["fields"]]
    if kurang or peta["tabel"] is None:
        alasan = []
        if kurang:
            alasan.append("label tidak ditemukan: " + ", ".join(kurang))
        if peta["tabel"] is None:
            alasan.append("tabel Shift/Production Lot tidak standar")
        peta["alasan"] = "; ".join(alasan) + " (format khusus, belum didukung)"
    else:
        peta["didukung"] = True
    return peta


# ----------------------------------------------------------------------------
# Data tabel shift
# ----------------------------------------------------------------------------
def shift_dari_lot(lot: str) -> str:
    """Shift dari digit ke-3 lot baku (1A1201221 -> I). Fallback: digit sebelum DDMMYY."""
    s = re.sub(r"\s+", "", str(lot or "")).upper()
    m = POLA_LOT.match(s)
    if m:
        return SHIFT_ROMAWI[int(m.group(1)) - 1]
    m2 = re.search(r"([123])\d{6}$", s)
    if m2:
        return SHIFT_ROMAWI[int(m2.group(1)) - 1]
    return "-"


def tanggal_dari_lot(lot: str):
    s = re.sub(r"\s+", "", str(lot or "")).upper()
    if "BONGKARAN" in s:
        # Barang dari plant lain: 6 digit di akhir = tanggal KEDATANGAN, bukan tanggal produksi -> QC isi manual
        return None
    m = re.search(r"(\d{2})(\d{2})(\d{2})$", s)
    if not m:
        return None
    dd, mm, yy = (int(x) for x in m.groups())
    try:
        return date(2000 + yy, mm, dd)
    except ValueError:
        return None


def kelompokkan_per_tanggal_produksi(lot_qty: list) -> list:
    """
    1 COA = 1 tanggal produksi. Mengelompokkan [(lot, qty), ...] menurut tanggal DDMMYY di akhir lot.
    Return [(tanggal | None, [(lot, qty), ...]), ...] urut tanggal terlama; lot tanpa tanggal terbaca -> grup None (terakhir).
    """
    grup = {}
    for lot, qty in lot_qty:
        grup.setdefault(tanggal_dari_lot(lot), []).append((lot, qty))
    kunci = sorted([k for k in grup if k is not None]) + ([None] if None in grup else [])
    return [(k, grup[k]) for k in kunci]


def susun_tabel_shift(lot_qty: list) -> tuple:
    """
    lot_qty: [(lot, qty_pcs), ...] (urutan dipertahankan: sebaiknya sudah FIFO).
    Return (tabel, lot_tanpa_shift):
      tabel = {"I": {"lots": [...], "qty": int}, "II": ..., "III": ...}
      Beberapa lot di shift yang sama digabung 1 sel (dipisah koma), qty dijumlah.
    """
    tabel = {s: {"lots": [], "qty": 0} for s in SHIFT_ROMAWI}
    tanpa_shift = []
    for lot, qty in lot_qty:
        lot_s = re.sub(r"\s+", "", str(lot or "")).upper()
        q = int(qty or 0)
        if q <= 0:
            continue
        sh = shift_dari_lot(lot_s)
        if sh == "-":
            tanpa_shift.append((lot_s or "-", q))
            continue
        if lot_s not in tabel[sh]["lots"]:
            tabel[sh]["lots"].append(lot_s)
        tabel[sh]["qty"] += q
    return tabel, tanpa_shift


# ----------------------------------------------------------------------------
# Inspeksi workbook
# ----------------------------------------------------------------------------
def _muat_wb(xlsx_bytes: bytes):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return openpyxl.load_workbook(io.BytesIO(xlsx_bytes))


def master_satu_sheet(xlsx_bytes: bytes, sheet_name: str) -> bytes:
    """
    Salinan file master yang hanya "mendaftarkan" 1 sheet di workbook.xml. Isi sheet, gambar, stempel,
    dan gaya tidak diubah sama sekali; sheet lain hanya tidak dibuka. Membuka 1 sheet ±0,1 dtk,
    dibanding membuka master utuh (puluhan sheet) ±5-9 dtk.
    """
    from xml.sax.saxutils import unescape
    zin = zipfile.ZipFile(io.BytesIO(xlsx_bytes))
    wb_xml = zin.read("xl/workbook.xml").decode("utf8")
    m = re.search(r"<sheets>(.*?)</sheets>", wb_xml, re.S)
    if not m:
        raise ValueError("Struktur workbook tidak dikenali.")
    sheets = re.findall(r"<sheet\b[^>]*/>", m.group(1))
    idx = None
    for i, el in enumerate(sheets):
        nm = re.search(r'\bname="([^"]*)"', el)
        if nm and unescape(nm.group(1), {"&quot;": '"', "&apos;": "'"}) == sheet_name:
            idx = i
            break
    if idx is None:
        raise ValueError(f"Sheet '{sheet_name}' tidak ada di file master.")
    target = re.sub(r'\sstate="[^"]*"', "", sheets[idx])
    wb_xml = wb_xml[:m.start(1)] + target + wb_xml[m.end(1):]

    def _nama(mm):
        el = mm.group(0)
        loc = re.search(r'localSheetId="(\d+)"', el)
        if loc and int(loc.group(1)) == idx:
            return el.replace(loc.group(0), 'localSheetId="0"')  # print area / judul cetak sheet ini
        return ""  # nama milik sheet lain atau nama global tidak dipakai COA
    wb_xml = re.sub(r"<definedName\b[^>]*>.*?</definedName>", _nama, wb_xml, flags=re.S)
    wb_xml = re.sub(r"<definedName\b[^>]*/>", "", wb_xml)
    wb_xml = re.sub(r"<definedNames>\s*</definedNames>", "", wb_xml)
    wb_xml = re.sub(r'\b(firstSheet|activeTab)="\d+"', r'\1="0"', wb_xml)

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for it in zin.infolist():
            if it.filename == "xl/calcChain.xml":
                continue
            data = zin.read(it.filename)
            if it.filename == "xl/workbook.xml":
                data = wb_xml.encode("utf8")
            elif it.filename == "xl/_rels/workbook.xml.rels":
                data = re.sub(rb"<Relationship\b[^>]*calcChain[^>]*/>", b"", data)
            elif it.filename == "[Content_Types].xml":
                data = re.sub(rb"<Override\b[^>]*calcChain[^>]*/>", b"", data)
            zout.writestr(it, data)
    return out.getvalue()


def _bytes_satu_sheet(xlsx_bytes: bytes, sheet_name: str) -> bytes:
    """master_satu_sheet dengan cadangan: bila gagal, pakai file utuh (lebih lambat tetapi tetap jalan)."""
    try:
        return master_satu_sheet(xlsx_bytes, sheet_name)
    except ValueError:
        raise
    except Exception:
        return xlsx_bytes


def daftar_sheet_coa(xlsx_bytes: bytes) -> list:
    """[{'sheet', 'didukung', 'alasan', 'customer_master'}] untuk semua sheet COA di file master."""
    wb = _muat_wb(xlsx_bytes)
    hasil = []
    for ws in wb.worksheets:
        if ws.title.strip().upper() in SHEET_DIABAIKAN or ws.sheet_state != "visible":
            continue
        peta = deteksi_peta_sheet(ws)
        if not peta["didukung"] and not peta["fields"] and peta["tabel"] is None:
            continue  # bukan sheet COA sama sekali
        def _nilai(k):
            if k not in peta["fields"]:
                return ""
            v = _buang_colon_depan(ws[peta["fields"][k]].value)
            return "" if v is None or _is_formula(v) else re.sub(r"\s+", " ", str(v)).strip()
        hasil.append({
            "sheet": ws.title, "didukung": peta["didukung"], "alasan": peta["alasan"],
            "customer_master": _nilai("customer"),
            "product_description": _nilai("product_description"),
            "product_code": _nilai("product_code"),
        })
    return hasil


def _drawing_milik_sheet(z: zipfile.ZipFile, sheet_name: str) -> list:
    """Nama file drawing (mis. 'drawing3.xml') yang dipakai sebuah sheet."""
    wbxml = z.read("xl/workbook.xml").decode("utf8", "ignore")
    rels = z.read("xl/_rels/workbook.xml.rels").decode("utf8", "ignore")
    rid = None
    for m in re.finditer(r'<sheet [^>]*name="([^"]+)"[^>]*r:id="([^"]+)"', wbxml):
        nm = m.group(1).replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'").replace("&apos;", "'")
        if nm == sheet_name:
            rid = m.group(2)
    if not rid:
        return []
    m = re.search(rf'Id="{re.escape(rid)}"[^>]*Target="([^"]+)"', rels) or re.search(
        rf'Target="([^"]+)"[^>]*Id="{re.escape(rid)}"', rels)
    if not m:
        return []
    sheet_path = "xl/" + m.group(1).lstrip("/").replace("xl/", "")
    sheet_rels = sheet_path.replace("worksheets/", "worksheets/_rels/") + ".rels"
    if sheet_rels not in z.namelist():
        return []
    srels = z.read(sheet_rels).decode("utf8", "ignore")
    return re.findall(r'Target="\.\./drawings/(drawing\d+\.xml)"', srels)


def _media_warna_transparan(xlsx_bytes: bytes, sheet_name: str) -> dict:
    """
    Gambar yang di master diberi efek Excel "Set Transparent Color" (`<a:clrChange>`), biasanya
    stempel & tanda tangan JPEG berlatar putih. openpyxl tidak menyimpan efek ini, jadi dicatat di sini:
    {md5_bytes_gambar: (r, g, b) warna yang dibuat transparan}.
    """
    hasil = {}
    try:
        z = zipfile.ZipFile(io.BytesIO(xlsx_bytes))
        for dname in _drawing_milik_sheet(z, sheet_name):
            dxml = z.read(f"xl/drawings/{dname}").decode("utf8", "ignore")
            drel_path = f"xl/drawings/_rels/{dname}.rels"
            if drel_path not in z.namelist():
                continue
            drel = z.read(drel_path).decode("utf8", "ignore")
            target_rid = {}
            for m in re.finditer(r'<Relationship [^>]*>', drel):
                tag = m.group(0)
                i = re.search(r'Id="([^"]+)"', tag)
                t = re.search(r'Target="([^"]+)"', tag)
                if i and t:
                    target_rid[i.group(1)] = t.group(1)
            for pic in re.findall(r"<xdr:pic>.*?</xdr:pic>", dxml, re.S):
                cc = re.search(r'<a:clrChange>\s*<a:clrFrom>\s*<a:srgbClr val="([0-9A-Fa-f]{6})"', pic)
                emb = re.search(r'r:embed="([^"]+)"', pic)
                if not cc or not emb or emb.group(1) not in target_rid:
                    continue
                media_path = "xl/" + target_rid[emb.group(1)].replace("../", "")
                if media_path not in z.namelist():
                    continue
                hx = cc.group(1)
                hasil[hashlib.md5(z.read(media_path)).hexdigest()] = (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
    except Exception:
        pass
    return hasil


def _png_transparan(data: bytes, rgb: tuple, toleransi: int = 28) -> bytes:
    """Mengubah gambar menjadi PNG; piksel yang mendekati warna `rgb` dibuat transparan (JPEG punya noise)."""
    from PIL import Image as PILImage
    im = PILImage.open(io.BytesIO(data)).convert("RGBA")
    r0, g0, b0 = rgb
    px = im.load()
    w, h = im.size
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            jarak = max(abs(r - r0), abs(g - g0), abs(b - b0))
            if jarak <= toleransi:
                px[x, y] = (r, g, b, 0)
            elif jarak <= toleransi * 2:
                # tepi halus agar garis stempel tidak bergerigi
                px[x, y] = (r, g, b, int(a * (jarak - toleransi) / toleransi))
    out = io.BytesIO()
    im.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _pulihkan_transparansi_gambar(ws, peta_warna: dict) -> int:
    """Ganti gambar ber-efek 'Set Transparent Color' dengan PNG transparan sungguhan (anchor & ukuran sama)."""
    if not peta_warna:
        return 0
    from openpyxl.drawing.image import Image as XLImage
    diganti = 0
    for i, img in enumerate(list(ws._images)):
        # Baca bytes tanpa img._data(): fungsi itu menutup file sumber sehingga gambar gagal disimpan nanti
        ref = getattr(img, "ref", None)
        try:
            if hasattr(ref, "getvalue"):
                data = ref.getvalue()
            elif hasattr(ref, "read"):
                pos = ref.tell()
                ref.seek(0)
                data = ref.read()
                ref.seek(pos)
            else:
                continue
        except Exception:
            continue
        rgb = peta_warna.get(hashlib.md5(data).hexdigest())
        if not rgb:
            continue
        baru = XLImage(io.BytesIO(_png_transparan(data, rgb)))
        baru.anchor = img.anchor
        baru.width, baru.height = img.width, img.height
        ws._images[i] = baru
        diganti += 1
    return diganti


# ----------------------------------------------------------------------------
# Pemulihan shape / kotak teks (mis. angka penunjuk titik ukur di gambar teknik botol/preform)
# openpyxl membuang shape saat menyimpan; shape diambil dari master lalu disisipkan kembali.
# ----------------------------------------------------------------------------
_RE_ANCHOR = re.compile(r"<xdr:(twoCellAnchor|oneCellAnchor|absoluteAnchor)\b.*?</xdr:\1>", re.S)
_RE_SP = re.compile(r"<xdr:sp\b.*?</xdr:sp>", re.S)


_CT_GAMBAR = {
    "png": "image/png", "jpeg": "image/jpeg", "jpg": "image/jpeg", "gif": "image/gif",
    "emf": "image/x-emf", "wmf": "image/x-wmf", "bmp": "image/bmp", "tif": "image/tiff", "tiff": "image/tiff",
    "wdp": "image/vnd.ms-photo",
}


def _rels_map(xml_rels: str) -> dict:
    out = {}
    for m in re.finditer(r"<Relationship [^>]*>", xml_rels):
        tag = m.group(0)
        i = re.search(r'Id="([^"]+)"', tag)
        t = re.search(r'Target="([^"]+)"', tag)
        if i and t:
            out[i.group(1)] = t.group(1)
    return out


def _pulihkan_shape_dan_grup(xlsx_master: bytes, sheet_name: str, xlsx_out: bytes) -> tuple:
    """
    openpyxl membuang shape/kotak teks dan grup gambar (mis. gambar teknik botol + angka penunjuk 1-9).
    Anchor tersebut disalin UTUH dari master (posisi sel sama persis), gambar di dalam grup ikut disalin
    beserta efek transparannya, lalu salinan gambar ganda yang sempat dibuat openpyxl dihapus.
    Return (bytes_hasil, jumlah_anchor_dipulihkan).
    """
    try:
        zm = zipfile.ZipFile(io.BytesIO(xlsx_master))
        anchors, media_baru, md5_grup = [], [], set()
        akar_ns = {}
        for dname in _drawing_milik_sheet(zm, sheet_name):
            xo = zm.read(f"xl/drawings/{dname}").decode("utf8", "ignore")
            m_root = re.search(r"<xdr:wsDr\b[^>]*>", xo)
            if m_root:
                for ns in re.finditer(r'xmlns:(\w+)="([^"]+)"', m_root.group(0)):
                    akar_ns[ns.group(1)] = ns.group(2)
            rel_path = f"xl/drawings/_rels/{dname}.rels"
            rels = _rels_map(zm.read(rel_path).decode("utf8", "ignore")) if rel_path in zm.namelist() else {}
            for m in _RE_ANCHOR.finditer(xo):
                a = m.group(0)
                punya_grup = "<xdr:grpSp>" in a or "<xdr:grpSp " in a
                punya_sp = bool(_RE_SP.search(a))
                # Gambar EMF/WMF berdiri sendiri juga dibuang openpyxl -> ikut disalin
                emb_vec = any(
                    rels.get(e, "").lower().endswith((".emf", ".wmf"))
                    for e in re.findall(r'r:embed="([^"]+)"', a)
                )
                if not (punya_grup or emb_vec or (punya_sp and "<xdr:pic" not in a)):
                    continue  # gambar JPEG/PNG biasa: sudah ditangani openpyxl
                # Salin gambar yang dirujuk anchor ini dengan Id relasi baru
                for emb in sorted(set(re.findall(r'r:embed="([^"]+)"', a))):
                    tgt = rels.get(emb)
                    if not tgt:
                        continue
                    src = "xl/" + tgt.replace("../", "")
                    if src not in zm.namelist():
                        continue
                    data = zm.read(src)
                    md5_grup.add(hashlib.md5(data).hexdigest())
                    ext = src.rsplit(".", 1)[-1].lower()
                    rid = f"rIdCoa{len(media_baru) + 1}"
                    media_baru.append((rid, f"xl/media/coa_grup_{len(media_baru) + 1}.{ext}", ext, data))
                    a = a.replace(f'r:embed="{emb}"', f'r:embed="{rid}"')
                anchors.append(a)
        if not anchors:
            return xlsx_out, 0

        zin = zipfile.ZipFile(io.BytesIO(xlsx_out))
        names = zin.namelist()
        drawings = sorted(n for n in names if re.match(r"xl/drawings/drawing\d+\.xml$", n))
        if not drawings:
            return xlsx_out, 0  # sheet tanpa drawing sama sekali (jarang) -> lewati
        target = drawings[0]
        target_rels = target.replace("drawings/", "drawings/_rels/") + ".rels"
        xml = zin.read(target).decode("utf8")
        rels_out = zin.read(target_rels).decode("utf8") if target_rels in names else (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>')
        rmap_out = _rels_map(rels_out)

        # Hapus gambar ganda openpyxl (gambar yang sebenarnya bagian dari grup)
        def _buang_duplikat(mm):
            blok = mm.group(0)
            e = re.search(r'r:embed="([^"]+)"', blok)
            if e and e.group(1) in rmap_out:
                path = "xl/" + rmap_out[e.group(1)].replace("../", "").lstrip("/").replace("xl/", "")
                if path in names and hashlib.md5(zin.read(path)).hexdigest() in md5_grup:
                    return ""
            return blok
        xml = re.sub(r"<(\w+:)?(twoCellAnchor|oneCellAnchor|absoluteAnchor)\b.*?</(\w+:)?\2>", _buang_duplikat, xml, flags=re.S)

        # Deklarasi namespace dari root master (xdr, a, r, dll.) ditambahkan ke root hasil
        m_root = re.search(r"<(\w+:)?wsDr\b[^>]*>", xml)
        root = m_root.group(0)
        tambah = ""
        akar_ns.setdefault("xdr", "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing")
        akar_ns.setdefault("a", "http://schemas.openxmlformats.org/drawingml/2006/main")
        akar_ns.setdefault("r", "http://schemas.openxmlformats.org/officeDocument/2006/relationships")
        for pfx, uri in akar_ns.items():
            if f"xmlns:{pfx}=" not in root:
                tambah += f' xmlns:{pfx}="{uri}"'
        xml = xml[:m_root.end() - 1] + tambah + xml[m_root.end() - 1:]

        # ID objek unik
        anchors_fix = []
        for i, a in enumerate(anchors):
            n = [0]
            def _id(mm):
                n[0] += 1
                return f'{mm.group(1)}id="{6000 + i * 100 + n[0]}"'
            anchors_fix.append(re.sub(r'(<xdr:cNvPr [^>]*?)id="\d+"', _id, a))
        m_end = re.search(r"</(\w+:)?wsDr>\s*$", xml)
        xml = xml[:m_end.start()] + "".join(anchors_fix) + xml[m_end.start():]

        # Relasi gambar baru
        rel_tambah = "".join(
            f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
            f'Target="../media/{path.rsplit("/", 1)[-1]}"/>'
            for rid, path, _, _ in media_baru)
        rels_out = rels_out.replace("</Relationships>", rel_tambah + "</Relationships>")

        # Content type untuk ekstensi gambar yang belum terdaftar
        ct = zin.read("[Content_Types].xml").decode("utf8")
        for ext in sorted({e for _, _, e, _ in media_baru}):
            if f'Extension="{ext}"' not in ct and ext in _CT_GAMBAR:
                ct = ct.replace("<Default ", f'<Default Extension="{ext}" ContentType="{_CT_GAMBAR[ext]}"/><Default ', 1)

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename == target:
                    zout.writestr(item, xml.encode("utf8"))
                elif item.filename == target_rels:
                    zout.writestr(item, rels_out.encode("utf8"))
                elif item.filename == "[Content_Types].xml":
                    zout.writestr(item, ct.encode("utf8"))
                else:
                    zout.writestr(item, zin.read(item.filename))
            if target_rels not in names:
                zout.writestr(target_rels, rels_out.encode("utf8"))
            for _, path, _, data in media_baru:
                zout.writestr(path, data)
        return buf.getvalue(), len(anchors)
    except Exception:
        return xlsx_out, 0


def cek_risiko_sheet(xlsx_bytes: bytes, sheet_name: str) -> list:
    """
    Peringatan objek yang belum bisa dipertahankan. Gambar JPEG/PNG, efek transparan stempel,
    grup gambar teknik, kotak teks/shape, dan gambar EMF/WMF sudah dipulihkan otomatis.
    Yang tersisa: grafik (chart) dan objek tertanam (OLE), yang jarang ada di formulir COA.
    """
    peringatan = []
    try:
        z = zipfile.ZipFile(io.BytesIO(xlsx_bytes))
        for dname in _drawing_milik_sheet(z, sheet_name):
            dxml = z.read(f"xl/drawings/{dname}").decode("utf8", "ignore")
            n_chart = dxml.count("<c:chart ") + dxml.count("drawingml/2006/chart")
            if n_chart:
                peringatan.append("Sheet berisi grafik (chart) yang tidak ikut tercetak di hasil COA.")
            if "<xdr:graphicFrame" in dxml and "oleObj" in dxml:
                peringatan.append("Sheet berisi objek tertanam (OLE) yang tidak ikut tercetak di hasil COA.")
    except Exception:
        pass
    return peringatan


def baca_isian_sheet(xlsx_bytes: bytes, sheet_name: str) -> dict:
    """
    Untuk form COA adaptif: isian mana yang ADA di sheet ini + nilai bawaan master.
    Return {"tersedia": [kunci ISIAN_EDIT yang ada barisnya], "nilai": {kunci: teks ('' bila kosong)},
            "rumus": [kunci yang selnya berisi rumus Excel (terisi otomatis, tidak ditimpa)],
            "salinan": 2 bila formulir punya salinan kiri & kanan (2 tanggal produksi per halaman), selain itu 1}.
    """
    wb = _muat_wb(_bytes_satu_sheet(xlsx_bytes, sheet_name))
    ws = wb[sheet_name]
    peta = deteksi_peta_sheet(ws)
    tersedia, nilai, rumus = [], {}, []
    for k, _, _ in ISIAN_EDIT:
        if k in peta["fields"]:
            tersedia.append(k)
            v = _buang_colon_depan(ws[peta["fields"][k]].value)
            if _is_formula(v):
                rumus.append(k)
            nilai[k] = "" if v is None or _is_formula(v) else re.sub(r"\s+", " ", str(v)).strip()
    return {"tersedia": tersedia, "nilai": nilai, "rumus": rumus, "salinan": 2 if peta["offset"] else 1}


def baca_isian_master(xlsx_bytes: bytes, sheet_name: str) -> dict:
    """Nilai yang sudah tertulis di master (mis. nama customer resmi) untuk dijadikan default isian."""
    wb = _muat_wb(_bytes_satu_sheet(xlsx_bytes, sheet_name))
    ws = wb[sheet_name]
    peta = deteksi_peta_sheet(ws)
    out = {}
    for k, coord in peta["fields"].items():
        v = _buang_colon_depan(ws[coord].value)
        if v is not None and not _is_formula(v) and str(v).strip():
            out[k] = v
    return out


# ----------------------------------------------------------------------------
# Pengisian
# ----------------------------------------------------------------------------
def _isi(ws, row: int, col: int, nilai, laporan: list, nama: str, fmt: str | None = None, shrink=False):
    cell = _top_left(ws, row, col)
    if _is_formula(cell.value):
        laporan.append(f"{nama} {cell.coordinate}: berisi rumus, tidak ditimpa")
        return
    fmt_asli = cell.number_format  # dibaca dulu: openpyxl otomatis mengganti format saat diisi tanggal
    if _is_colon_gabung(cell.value):
        # Pertahankan gaya master ": isi" dalam satu sel
        teks = nilai.strftime("%d-%b-%y") if isinstance(nilai, (date, datetime)) else ("" if nilai is None else str(nilai))
        cell.value = f": {teks}" if teks else ":"
        fmt = None
    else:
        cell.value = nilai
    if fmt and (fmt_asli in (None, "General")):
        cell.number_format = fmt
    if shrink:
        al = copy(cell.alignment) if cell.alignment else Alignment()
        cell.alignment = Alignment(
            horizontal=al.horizontal or "center", vertical=al.vertical or "center",
            wrap_text=False, shrink_to_fit=True, indent=al.indent, text_rotation=al.text_rotation,
        )


def _atur_lot_banyak_baris(ws, row: int, col: int, teks: str) -> bool:
    """
    Bila daftar lot tidak muat 1 baris, sel dibuat bertingkat (wrap) dengan ukuran huruf normal
    alih-alih huruf dikecilkan sampai sulit dibaca saat dicetak. Return True bila tinggi baris diubah.
    """
    import math
    cell = _top_left(ws, row, col)
    c1 = c2 = cell.column
    for rng in ws.merged_cells.ranges:
        if rng.min_row <= row <= rng.max_row and rng.min_col <= cell.column <= rng.max_col:
            c1, c2 = rng.min_col, rng.max_col
            break
    lebar = 0.0
    for c in range(c1, c2 + 1):
        w = ws.column_dimensions[openpyxl.utils.get_column_letter(c)].width
        lebar += w if w else 8.43
    ukuran = float(cell.font.sz or 11) if cell.font else 11.0
    kapasitas = max(6, int(lebar * (11.0 / ukuran) * 0.92))  # perkiraan jumlah karakter per baris
    if len(teks) <= kapasitas * 1.15:
        return False  # cukup dikecilkan sedikit (shrink-to-fit) dalam 1 baris
    n_baris = min(3, math.ceil(len(teks) / kapasitas))
    al = copy(cell.alignment) if cell.alignment else Alignment()
    cell.alignment = Alignment(
        horizontal=al.horizontal or "center", vertical="center",
        wrap_text=True, shrink_to_fit=False, indent=al.indent, text_rotation=al.text_rotation,
    )
    tinggi_lama = ws.row_dimensions[row].height or 15.0
    tinggi_baru = max(tinggi_lama, round(ukuran * 1.3 * n_baris + 3, 1))
    if tinggi_baru > tinggi_lama:
        ws.row_dimensions[row].height = tinggi_baru
        return True
    return False


def _atur_cetak_1_halaman(ws, offset_kanan, dua_sisi: bool) -> None:
    """
    1 COA = 1 halaman. Skala cetak tetap di master (73-85%) membuat baris footer meluber ke halaman 2
    yang kosong; diganti "muat 1 halaman". Bila hanya 1 tanggal produksi, area cetak = salinan kiri saja
    dan kertas dibuat tegak (portrait) agar COA tampil penuh 1 halaman.
    """
    from openpyxl.worksheet.properties import PageSetupProperties
    from openpyxl.utils import get_column_letter
    from openpyxl.utils.cell import range_boundaries
    try:
        if ws.sheet_properties.pageSetUpPr is None:
            ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        else:
            ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 1
        ws.page_setup.scale = None
    except Exception:
        pass
    try:
        ws.print_options.horizontalCentered = True
    except Exception:
        pass
    if dua_sisi or not offset_kanan:
        return
    try:
        pa = ws.print_area
        if isinstance(pa, (list, tuple)):
            pa = pa[0] if pa else None
        if pa:
            rng = str(pa).split("!")[-1].replace("$", "")
            c1, r1, c2, r2 = range_boundaries(rng)
        else:
            c1, r1, c2, r2 = ws.min_column, ws.min_row, ws.max_column, ws.max_row
        c2_kiri = min(c2, c1 + int(offset_kanan) - 1)
        ws.print_area = f"{get_column_letter(c1)}{r1}:{get_column_letter(c2_kiri)}{r2}"
        ws.page_setup.orientation = "portrait"
    except Exception:
        pass


def buat_coa(xlsx_bytes: bytes, sheet_name: str, data: dict) -> tuple:
    """
    data = {
      'certificate_no': str, 'customer': str, 'delivery_date': date, 'production_date': date|None,
      'note': str, 'tabel_shift': output susun_tabel_shift()[0],
      (opsional) isian ISIAN_EDIT lain, mis. 'composition',
      (opsional) 'kanan': {'certificate_no', 'production_date', 'tabel_shift', isian per-COA...}
                 -> COA tanggal produksi ke-2 dicetak di salinan kanan lembar yang sama, dengan nomornya sendiri.
    }
    Tanpa 'kanan': hanya salinan kiri yang dicetak (1 halaman tegak).
    Return (bytes_xlsx_hasil, laporan_list).
    """
    xlsx_bytes = _bytes_satu_sheet(xlsx_bytes, sheet_name)
    wb = _muat_wb(xlsx_bytes)
    if sheet_name not in wb.sheetnames:
        raise ValueError(f"Sheet '{sheet_name}' tidak ada di file master.")
    ws = wb[sheet_name]
    peta = deteksi_peta_sheet(ws)
    if not peta["didukung"]:
        raise ValueError(f"Sheet '{sheet_name}': {peta['alasan']}")

    laporan = []
    _pulihkan_transparansi_gambar(ws, _media_warna_transparan(xlsx_bytes, sheet_name))
    kanan = data.get("kanan") or None
    if kanan and not peta["offset"]:
        raise ValueError(f"Sheet '{sheet_name}' hanya punya 1 salinan COA; 2 tanggal produksi harus dibuat terpisah.")
    off_kanan = peta["offset"] or 0
    dua_sisi = bool(kanan)
    # Isian bersama (customer, tanggal kirim, nomor, note, dll.) ditulis ke salinan yang dicetak
    offsets_bersama = [0, off_kanan] if dua_sisi else [0]
    # Isian per sisi (tanggal produksi, tabel lot, isian per-COA): kiri = data, kanan = data['kanan']
    sisi = [(0, data)] + ([(off_kanan, kanan)] if dua_sisi else [])

    # Format tanggal mengikuti master bila ada; delivery memakai format production bila master kosong
    fmt_prod = None
    if "production_date" in peta["fields"]:
        f0 = ws[peta["fields"]["production_date"]].number_format
        fmt_prod = f0 if f0 and f0 != "General" else None
    fmt_tgl = fmt_prod or FORMAT_TANGGAL_DEFAULT

    def _nilai_isian(src, nama):
        if nama in ("delivery_date", "production_date"):
            v = src.get(nama)
            return v.date() if isinstance(v, datetime) else v
        if nama == "product_number":
            return _angka_bila_digit(src.get(nama))
        return src.get(nama) or ""

    kunci_per_sisi = {"production_date"} | {k for k, _, cak in ISIAN_EDIT if cak == "coa"}
    kunci_bersama = ["certificate_no", "customer", "delivery_date", "product_code", "product_number"] + [
        k for k, _, cak in ISIAN_EDIT if cak != "coa" and k not in ("product_code", "product_number")
    ]
    for nama, coord in peta["fields"].items():
        base = ws[coord]
        fmt = fmt_tgl if nama in ("delivery_date", "production_date") else None
        shrink = nama in ("delivery_date", "production_date")
        if nama in kunci_per_sisi or (nama in ("composition", "certificate_no") and kanan and nama in kanan):
            for off, src in sisi:
                nilai = _nilai_isian(src, nama)
                if nilai in (None, "") and off and nama not in ("production_date", "composition"):
                    nilai = _nilai_isian(data, nama)  # isian per-COA kanan kosong = sama dengan kiri
                if nilai in (None, ""):
                    continue
                cell = _top_left(ws, base.row, base.column + off)
                if off and _is_formula(cell.value):
                    # Salinan kanan sering berupa rumus "=+F12" (menyalin kiri); untuk isian per tanggal
                    # produksi nilainya bisa berbeda, jadi ditulis langsung.
                    cell.value = None
                _isi(ws, base.row, base.column + off, nilai, laporan, nama, fmt, shrink=shrink)
        elif nama in kunci_bersama:
            nilai = _nilai_isian(data, nama)
            if nilai in (None, ""):
                continue
            for off in offsets_bersama:
                _isi(ws, base.row, base.column + off, nilai, laporan, nama, fmt, shrink=shrink)

    if data.get("note") and peta["note"]:
        nb = ws[peta["note"]]
        for off in offsets_bersama:
            _isi(ws, nb.row, nb.column + off, data["note"], laporan, "note")

    tab = peta["tabel"]
    for off, src in sisi:
        tabel_shift = src.get("tabel_shift") or {}
        total = 0
        for sh in SHIFT_ROMAWI:
            isi_sh = tabel_shift.get(sh) or {"lots": [], "qty": 0}
            r = tab["rows"][sh]
            lot_txt = ", ".join(isi_sh["lots"]) if isi_sh["lots"] else ""
            qty = int(isi_sh["qty"] or 0)
            total += qty
            for kol, nilai, nm, fmt in ((tab["lot_col"], lot_txt or None, f"lot {sh}", None),
                                        (tab["qty_col"], qty if qty > 0 else None, f"qty {sh}", "#,##0")):
                cell = _top_left(ws, r, kol + off)
                if off and _is_formula(cell.value):
                    cell.value = None  # rumus salinan kanan (menyalin kiri) diganti data tanggal produksi ke-2
                _isi(ws, r, kol + off, nilai, laporan, nm, fmt=fmt, shrink=(fmt is None))
            if lot_txt:
                _atur_lot_banyak_baris(ws, r, tab["lot_col"] + off, lot_txt)
        if tab["total_row"]:
            c = _top_left(ws, tab["total_row"], tab["total_col"] + off)
            if not _is_formula(c.value) or (off and "SUM" not in str(c.value).upper()):
                c.value = total
                if c.number_format in (None, "General"):
                    c.number_format = "#,##0"

    _atur_cetak_1_halaman(ws, off_kanan, dua_sisi)

    # Hanya sisakan sheet terpilih
    for nm in list(wb.sheetnames):
        if nm != sheet_name:
            del wb[nm]
    # Bersihkan nama terdefinisi yang merujuk sheet lain (mencegah peringatan "repair" di Excel)
    try:
        for dn in list(wb.defined_names.keys()):
            txt = str(wb.defined_names[dn].attr_text or "")
            if "!" in txt and sheet_name not in txt:
                del wb.defined_names[dn]
    except Exception:
        pass
    # Peringatan rumus yang merujuk sheet lain (akan menjadi #REF!)
    for row in ws.iter_rows():
        for c in row:
            if _is_formula(c.value) and "!" in c.value and sheet_name not in c.value:
                laporan.append(f"Rumus {c.coordinate} merujuk sheet lain ({c.value[:40]}) dan mungkin menjadi #REF!")
    ws.sheet_state = "visible"
    wb.active = 0
    ws.sheet_view.tabSelected = True
    try:
        for v in wb.views:
            v.activeTab = 0
            v.firstSheet = 0
            v.visibility = "visible"
    except Exception:
        pass
    try:
        wb.calculation.fullCalcOnLoad = True
    except Exception:
        pass

    out = io.BytesIO()
    wb.save(out)
    hasil = out.getvalue()
    hasil, n_grup = _pulihkan_shape_dan_grup(xlsx_bytes, sheet_name, hasil)
    if n_grup:
        laporan.append(f"{n_grup} grup gambar/kotak teks disalin utuh dari master (mis. angka penunjuk di gambar teknik).")
    return hasil, laporan


# ----------------------------------------------------------------------------
# Konversi ke PDF (LibreOffice headless)
# ----------------------------------------------------------------------------
import os
import shutil
import subprocess
import tempfile
import threading

_KUNCI_LO = threading.Lock()  # LibreOffice tidak bisa dipakai paralel dengan 1 profil -> antre


def cari_libreoffice() -> str | None:
    for nama in ("soffice", "libreoffice"):
        p = shutil.which(nama)
        if p:
            return p
    for p in ("/usr/bin/soffice", "/usr/lib/libreoffice/program/soffice", "/opt/libreoffice/program/soffice"):
        if os.path.exists(p):
            return p
    return None


def ke_pdf(xlsx_bytes: bytes, timeout_detik: int = 120) -> bytes:
    """
    Merender COA (.xlsx) menjadi PDF dengan LibreOffice. Rumus (Expired, sisi kanan, TOTAL) dihitung
    saat render, sehingga PDF selalu menampilkan nilai yang benar. Ukuran ~100 KB per COA.
    """
    soffice = cari_libreoffice()
    if not soffice:
        raise RuntimeError(
            "LibreOffice belum terpasang di server. Tambahkan `libreoffice-calc-nogui`, `fonts-liberation`, "
            "dan `fonts-crosextra-carlito` ke packages.txt, lalu reboot aplikasi."
        )
    with _KUNCI_LO:
        with tempfile.TemporaryDirectory(prefix="coa_pdf_") as tmp:
            src = os.path.join(tmp, "coa.xlsx")
            with open(src, "wb") as f:
                f.write(xlsx_bytes)
            profil = os.path.join(tempfile.gettempdir(), "coa_lo_profile")
            cmd = [
                soffice, f"-env:UserInstallation=file://{profil}", "--headless", "--norestore",
                "--nolockcheck", "--convert-to", "pdf", "--outdir", tmp, src,
            ]
            try:
                hasil = subprocess.run(cmd, capture_output=True, timeout=timeout_detik)
            except subprocess.TimeoutExpired:
                raise RuntimeError("LibreOffice terlalu lama merender PDF (timeout). Coba lagi.")
            pdf = os.path.join(tmp, "coa.pdf")
            if not os.path.exists(pdf):
                pesan = (hasil.stderr or hasil.stdout or b"").decode("utf8", "ignore")[-400:]
                raise RuntimeError(f"Gagal membuat PDF. {pesan}")
            with open(pdf, "rb") as f:
                return f.read()
