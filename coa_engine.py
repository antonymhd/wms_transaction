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
}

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
        if not lbls:
            continue
        lbl = lbls[0]
        tgt = _target_setelah_titik_dua(ws, lbl.row, lbl.column)
        if tgt is not None:
            peta["fields"][nama] = tgt.coordinate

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
    m = re.search(r"(\d{2})(\d{2})(\d{2})$", s)
    if not m:
        return None
    dd, mm, yy = (int(x) for x in m.groups())
    try:
        return date(2000 + yy, mm, dd)
    except ValueError:
        return None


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
        cust = ""
        if "customer" in peta["fields"]:
            v = _buang_colon_depan(ws[peta["fields"]["customer"]].value)
            cust = "" if v is None or _is_formula(v) else str(v).strip()
        hasil.append({"sheet": ws.title, "didukung": peta["didukung"], "alasan": peta["alasan"], "customer_master": cust})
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


def cek_risiko_sheet(xlsx_bytes: bytes, sheet_name: str) -> list:
    """
    Peringatan objek yang tidak bisa dipertahankan openpyxl: shape/text box Excel dan gambar EMF/WMF.
    Gambar JPEG/PNG (logo, tanda tangan, stempel) aman; efek transparan stempel dipulihkan otomatis.
    """
    peringatan = []
    try:
        z = zipfile.ZipFile(io.BytesIO(xlsx_bytes))
        for dname in _drawing_milik_sheet(z, sheet_name):
            dm_name = dname
            dxml = z.read(f"xl/drawings/{dm_name}").decode("utf8", "ignore")
            n_sp = dxml.count("<xdr:sp>") + dxml.count("<xdr:sp ")
            if n_sp:
                peringatan.append(f"Sheet berisi {n_sp} shape/text box Excel yang akan hilang di hasil COA.")
            drel = f"xl/drawings/_rels/{dm_name}.rels"
            if drel in z.namelist():
                dr = z.read(drel).decode("utf8", "ignore").lower()
                n_vec = dr.count(".emf") + dr.count(".wmf")
                if n_vec:
                    peringatan.append(f"Sheet berisi {n_vec} gambar EMF/WMF yang akan hilang di hasil COA.")
    except Exception:
        pass
    return peringatan


def baca_isian_master(xlsx_bytes: bytes, sheet_name: str) -> dict:
    """Nilai yang sudah tertulis di master (mis. nama customer resmi) untuk dijadikan default isian."""
    wb = _muat_wb(xlsx_bytes)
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


def buat_coa(xlsx_bytes: bytes, sheet_name: str, data: dict) -> tuple:
    """
    data = {
      'certificate_no': str, 'customer': str, 'delivery_date': date, 'production_date': date|None,
      'note': str, 'tabel_shift': output susun_tabel_shift()[0]
    }
    Return (bytes_xlsx_hasil, laporan_list).
    """
    wb = _muat_wb(xlsx_bytes)
    if sheet_name not in wb.sheetnames:
        raise ValueError(f"Sheet '{sheet_name}' tidak ada di file master.")
    ws = wb[sheet_name]
    peta = deteksi_peta_sheet(ws)
    if not peta["didukung"]:
        raise ValueError(f"Sheet '{sheet_name}': {peta['alasan']}")

    laporan = []
    _pulihkan_transparansi_gambar(ws, _media_warna_transparan(xlsx_bytes, sheet_name))
    offsets = [0] + ([peta["offset"]] if peta["offset"] else [])

    # Format tanggal mengikuti master bila ada; delivery memakai format production bila master kosong
    fmt_prod = None
    if "production_date" in peta["fields"]:
        f0 = ws[peta["fields"]["production_date"]].number_format
        fmt_prod = f0 if f0 and f0 != "General" else None

    nilai_field = {
        "certificate_no": (data.get("certificate_no") or "", None),
        "customer": (data.get("customer") or "", None),
        "delivery_date": (data.get("delivery_date"), fmt_prod or FORMAT_TANGGAL_DEFAULT),
        "production_date": (data.get("production_date"), fmt_prod or FORMAT_TANGGAL_DEFAULT),
    }
    for nama, coord in peta["fields"].items():
        nilai, fmt = nilai_field.get(nama, (None, None))
        if nilai in (None, ""):
            continue
        if isinstance(nilai, datetime):
            nilai = nilai.date()
        base = ws[coord]
        for off in offsets:
            _isi(ws, base.row, base.column + off, nilai, laporan, nama, fmt,
                 shrink=nama in ("delivery_date", "production_date", "customer"))

    if data.get("note") and peta["note"]:
        nb = ws[peta["note"]]
        for off in offsets:
            _isi(ws, nb.row, nb.column + off, data["note"], laporan, "note")

    tab = peta["tabel"]
    tabel_shift = data.get("tabel_shift") or {}
    total = 0
    for sh in SHIFT_ROMAWI:
        isi_sh = tabel_shift.get(sh) or {"lots": [], "qty": 0}
        r = tab["rows"][sh]
        lot_txt = ", ".join(isi_sh["lots"]) if isi_sh["lots"] else ""
        qty = int(isi_sh["qty"] or 0)
        total += qty
        for off in offsets:
            _isi(ws, r, tab["lot_col"] + off, lot_txt if lot_txt else None, laporan, f"lot {sh}", shrink=True)
            _isi(ws, r, tab["qty_col"] + off, qty if qty > 0 else None, laporan, f"qty {sh}", fmt="#,##0")
    if tab["total_row"]:
        for off in offsets:
            c = _top_left(ws, tab["total_row"], tab["total_col"] + off)
            if not _is_formula(c.value):
                c.value = total
                if c.number_format in (None, "General"):
                    c.number_format = "#,##0"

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
    return out.getvalue(), laporan
