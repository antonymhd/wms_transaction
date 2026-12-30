# wms_core/utils.py
import baca_cepat as _cepat
import catatan_error as _err
import html
import math
import re
from datetime import date, datetime, timedelta
import pandas as pd
import requests
import streamlit as st

from .config import WIB_TZ

import aturan_kemasan as _ak

TAG_CAMPUR_2_LOT_RE = re.compile(r"\[CAMPUR\s*2\s*LOT\s*:\s*([^\]]+)\]", re.IGNORECASE)


# ==========================================================
# 1. WAKTU, SANITASI & PARSER TANGGAL
# ==========================================================
def get_waktu_jkt() -> datetime:
    return datetime.now(WIB_TZ)


def _parse_dt_wib(dt_val):
    if not dt_val:
        return None
    if isinstance(dt_val, datetime):
        return dt_val.astimezone(WIB_TZ) if dt_val.tzinfo else dt_val.replace(tzinfo=WIB_TZ)
    s = str(dt_val).strip()
    if not s:
        return None
    try:
        dt_parsed = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt_parsed.astimezone(WIB_TZ) if dt_parsed.tzinfo else dt_parsed.replace(tzinfo=WIB_TZ)
    except Exception:
        pass
    try:
        return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=WIB_TZ)
    except Exception:
        return None


def clean_str(val) -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    s = str(val).strip()
    if s.lower() in {"nan", "none", "<na>", "null"}:
        return ""
    s = re.sub(r"(\s*\|\s*nan\b|\bnan\s*\|\s*)", "", s, flags=re.IGNORECASE)
    return s.strip(" |").strip()


def escape_html(text) -> str:
    return html.escape(str(text), quote=False)


def _safe_int_val(val, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return int(default)
    num = pd.to_numeric(val, errors="coerce")
    return int(default) if pd.isna(num) else int(round(float(num)))


def format_compact_number(num) -> str:
    val = float(_safe_int_val(num, 0))
    if val >= 1_000_000:
        return f"{val / 1_000_000:.1f}M".replace(".0M", "M")
    if val >= 1_000:
        return f"{val / 1_000:.1f}k".replace(".0k", "k")
    return str(int(round(val)))


# ==========================================================
# 2. PARSER KETERANGAN SLOT, LOT FIFO & TANGGAL KIRIM
# ==========================================================
def parse_keterangan(ket_str) -> tuple[int, int]:
    ket_str = str(ket_str).lower()
    m_pec = re.search(r"pecahan:\s*(\d+)", ket_str)
    m_ec = re.search(r"eceran:\s*(\d+)", ket_str)
    return (int(m_pec.group(1)) if m_pec else 0, int(m_ec.group(1)) if m_ec else 0)


def parse_keterangan_stok(row_ket) -> tuple[int, int, int]:
    """Mengembalikan (palet_utuh, pecahan_dus_sak, eceran_pcs) untuk 1 baris slot."""
    ket_str = clean_str(row_ket).lower()
    if not ket_str or ket_str in {"-", "utuh", "full"}:
        return 1, 0, 0
    if not any(k in ket_str for k in ("pecahan", "eceran", "dus", "sak", "sac", "box", "impra", "pcs")):
        return 1, 0, 0
    pec, ec = parse_keterangan(ket_str)
    return 0, pec, ec


def format_keterangan(pecahan: int, eceran: int = 0, satuan: str = "qty") -> str:
    parts = []
    if _safe_int_val(pecahan) > 0:
        parts.append(f"Pecahan: {_safe_int_val(pecahan)} {satuan}")
    if _safe_int_val(eceran) > 0:
        parts.append(f"Eceran: {_safe_int_val(eceran)} pcs")
    return " | ".join(parts) if parts else "Utuh"


def split_lot_numbers(lot_str) -> list[str]:
    """Memecah string Lot tunggal maupun gabungan (contoh: '1A3101226 + 1A1111226') menjadi list bersih."""
    s = clean_str(lot_str)
    if not s or s == "-":
        return []
    hasil = []
    for part in s.split("+"):
        p_clean = part.strip()
        if p_clean and p_clean not in hasil:
            hasil.append(p_clean)
    return hasil


def _parse_single_lot_key(single_lot: str) -> str:
    s = str(single_lot or "").strip()
    m_shift = re.search(r"([123])(\d{2})(\d{2})(\d{2})$", s)
    if m_shift:
        sh, dd, mm, yy = m_shift.groups()
        return f"{yy}{mm}{dd}{sh}"
    m_date = re.search(r"(\d{2})(\d{2})(\d{2})$", s)
    if m_date:
        dd, mm, yy = m_date.groups()
        return f"{yy}{mm}{dd}0"
    return "9999999"


def parse_fifo_key(lot_str) -> str:
    """Mengambil kunci urutan FIFO paling tua dari seluruh Lot penyusun palet (mendukung gabungan '+')."""
    parts = split_lot_numbers(lot_str)
    if not parts:
        return "9999999"
    keys = [_parse_single_lot_key(p) for p in parts]
    return min(keys) if keys else "9999999"


def parse_lifo_rank(lot_str) -> int:
    """Mengambil peringkat LIFO paling baru dari seluruh Lot penyusun palet (mendukung gabungan '+')."""
    parts = split_lot_numbers(lot_str)
    if not parts:
        return 0
    ranks = []
    for p in parts:
        key = _parse_single_lot_key(p)
        if key != "9999999" and key.isdigit():
            ranks.append(int(key))
    return max(ranks) if ranks else 0


def parse_lot_date(lot_str) -> tuple[datetime, int]:
    """
    Mengembalikan (datetime_produksi, shift_int) dari Lot paling tua di dalam palet.
    Jika format tanggal tidak terbaca, mengembalikan (datetime(2099, 12, 31), 9).
    """
    fifo_key = parse_fifo_key(lot_str)
    if len(fifo_key) == 7 and fifo_key != "9999999" and fifo_key.isdigit():
        yy = int(fifo_key[0:2])
        mm = int(fifo_key[2:4])
        dd = int(fifo_key[4:6])
        sh = int(fifo_key[6:7])
        try:
            return datetime(2000 + yy, mm, dd), sh
        except ValueError:
            pass
    return datetime(2099, 12, 31), 9


def tebak_lot_shift_sebelumnya(lot_sekarang: str) -> str:
    """
    Menebak nomor Lot shift sebelumnya dari 7 karakter terakhir [Shift][DDMMYY]:
    - Shift 2 atau 3 -> shift dikurangi 1 pada tanggal yang sama.
    - Shift 1 -> menjadi shift 3 pada tanggal kalender sebelumnya (lintas bulan/tahun).
    """
    s = clean_str(lot_sekarang).upper()
    m = re.match(r"^(.*?)([123])(\d{2})(\d{2})(\d{2})$", s)
    if not m:
        return ""
    prefix, sh_str, dd_str, mm_str, yy_str = m.groups()
    sh = int(sh_str)
    try:
        tgl = datetime(2000 + int(yy_str), int(mm_str), int(dd_str))
    except ValueError:
        return ""

    if sh in (2, 3):
        prev_sh = sh - 1
        prev_tgl = tgl
    else:
        prev_sh = 3
        prev_tgl = tgl - timedelta(days=1)

    return f"{prefix}{prev_sh}{prev_tgl.strftime('%d%m%y')}"


# ----------------------------------------------------------
# POLA ROTASI GRUP KERJA (A -> B -> C -> D)
# ----------------------------------------------------------
# Tiap shift dipegang 1 grup selama 5 hari lalu berganti ke grup berikutnya. Shift 2 berganti 1 hari setelah
# Shift 1, Shift 3 berganti 3 hari setelah Shift 1 (siklus 1 grup = 20 hari). Titik acuan dari data lot:
# cocok 309 dari 310 shift (10 Sep - 22 Des 2026). Bila jadwal HRD berubah, cukup geser titik acuan ini.
_ACUAN_ROTASI_GRUP = {"1": (date(2026, 12, 18), "D"), "2": (date(2026, 12, 19), "C"), "3": (date(2026, 12, 21), "B")}
_URUTAN_GRUP = "ABCD"


def grup_dari_pola(shift, tanggal) -> str:
    """Grup kerja menurut pola rotasi untuk shift & tanggal produksi (tanggal mulai shift). '' bila tidak valid."""
    acuan = _ACUAN_ROTASI_GRUP.get(str(shift or "").strip())
    if not acuan or not isinstance(tanggal, date):
        return ""
    if isinstance(tanggal, datetime):
        tanggal = tanggal.date()
    tgl_acuan, grup_acuan = acuan
    return _URUTAN_GRUP[(_URUTAN_GRUP.index(grup_acuan) + (tanggal - tgl_acuan).days // 5) % 4]


# Palet Pengembalian WIP yang ditaruh di belakang lot lain: diambil dulu saat Ambil WIP berikutnya
TAG_RETUR_WIP = "[RETUR WIP]"


def has_tag_retur_wip(catatan_str) -> bool:
    return TAG_RETUR_WIP in str(catatan_str or "").upper()


def format_tag_campur_2_lot(lot_lama: str, qty_lama: int, lot_baru: str, qty_baru: int) -> str:
    """Format STANDAR tag palet campur (dipakai semua aplikasi): [CAMPUR 2 LOT: LOT_LAMA=x + LOT_BARU=y]."""
    return (
        f"[CAMPUR 2 LOT: {clean_str(lot_lama)}={_safe_int_val(qty_lama)} "
        f"+ {clean_str(lot_baru)}={_safe_int_val(qty_baru)}]"
    )


def _parse_pasangan_lot_qty(isi_tag: str) -> list[tuple[str, int]]:
    """Membaca 'LOT_A=x + LOT_B=y' (pemisah '+' standar maupun '|' format lama)."""
    hasil = []
    for seg in re.split(r"\s*[|+]\s*", str(isi_tag or "")):
        seg = seg.strip()
        if "=" in seg:
            lot_part, qty_part = seg.rsplit("=", 1)
            lot_clean = clean_str(lot_part)
            qty_val = _safe_int_val(qty_part, 0)
            if lot_clean:
                hasil.append((lot_clean, qty_val))
    return hasil


def parse_tag_campur_2_lot(catatan_str) -> list[tuple[str, int]]:
    """Membaca rincian [(lot_lama, qty_lama), (lot_baru, qty_baru)] dari tag [CAMPUR 2 LOT: ...].
    Menerima pemisah '+' (standar) maupun '|' (data lama hasil inbound sebelum standarisasi)."""
    m = TAG_CAMPUR_2_LOT_RE.search(str(catatan_str or ""))
    if not m:
        return []
    return _parse_pasangan_lot_qty(m.group(1))


# ----------------------------------------------------------
# PORSI LOT YANG BENAR-BENAR KELUAR (UNTUK LOG & COA)
# ----------------------------------------------------------
TAG_PORSI_LOT_RE = re.compile(r"\[PORSI\s*LOT\s*:\s*([^\]]+)\]", re.IGNORECASE)


def format_tag_porsi_lot(pasangan: list) -> str:
    """Tag log berisi porsi per lot yang benar-benar dikirim/dipindah: [PORSI LOT: A=5 + B=5]."""
    isi = [(clean_str(l), _safe_int_val(q, 0)) for l, q in (pasangan or []) if clean_str(l)]
    isi = [(l, q) for l, q in isi if q > 0]
    if not isi:
        return ""
    return "[PORSI LOT: " + " + ".join(f"{l}={q}" for l, q in isi) + "]"


def parse_tag_porsi_lot(teks) -> list[tuple[str, int]]:
    m = TAG_PORSI_LOT_RE.search(str(teks or ""))
    if not m:
        return []
    return _parse_pasangan_lot_qty(m.group(1))


def hitung_porsi_ambil_campur(catatan_str, qty_ambil: int) -> dict:
    """
    Membagi qty yang diambil dari palet campur: LOT LAMA dihabiskan dulu (FIFO), sisanya LOT BARU.
    Return: {"is_campur", "ambil": [(lot, qty)], "sisa": [(lot, qty)]}
    """
    komp = parse_tag_campur_2_lot(catatan_str)
    if len(komp) < 2:
        return {"is_campur": False, "ambil": [], "sisa": []}
    (l_lama, q_lama), (l_baru, q_baru) = komp[0], komp[1]
    sisa_ambil = max(0, _safe_int_val(qty_ambil, 0))
    ambil_lama = min(q_lama, sisa_ambil)
    ambil_baru = min(q_baru, sisa_ambil - ambil_lama)
    ambil = [(l, q) for l, q in ((l_lama, ambil_lama), (l_baru, ambil_baru)) if q > 0]
    sisa = [(l, q) for l, q in ((l_lama, q_lama - ambil_lama), (l_baru, q_baru - ambil_baru)) if q > 0]
    return {"is_campur": True, "ambil": ambil, "sisa": sisa}


def strip_tag_campur_2_lot(catatan_str) -> str:
    """Menghapus tag [CAMPUR 2 LOT: ...] dari catatan sambil mempertahankan catatan lainnya."""
    s = TAG_CAMPUR_2_LOT_RE.sub("", str(catatan_str or ""))
    s = re.sub(r"\s*\|\s*", " | ", s).strip(" |")
    return s


def potong_stok_palet_campur(
    lot_str: str,
    catatan_str: str,
    qty_ambil: int,
    satuan: str = "Dus",
    eceran_sisa: int = 0,
    kapasitas_palet: int = 0,
) -> dict:
    """
    Memotong porsi Lot Shift Sebelumnya terlebih dahulu pada palet gabungan 2 lot.
    Jika porsi Lot lama habis dan tinggal Lot baru, lot_number otomatis berubah menjadi
    LOT_BARU tunggal dan tag [CAMPUR 2 LOT: ...] dibersihkan.
    """
    komposisi = parse_tag_campur_2_lot(catatan_str)
    cat_dasar = strip_tag_campur_2_lot(catatan_str)

    if len(komposisi) < 2:
        return {
            "is_campur": False,
            "depleted": False,
            "lot_number": clean_str(lot_str),
            "catatan": clean_str(catatan_str),
            "keterangan": "",
            "sisa_total_unit": 0,
            "komposisi_sisa": komposisi,
        }

    (lot_lama, qty_lama), (lot_baru, qty_baru) = komposisi[0], komposisi[1]
    sisa_ambil = max(0, _safe_int_val(qty_ambil, 0))

    potong_lama = min(qty_lama, sisa_ambil)
    qty_lama_sisa = qty_lama - potong_lama
    sisa_ambil -= potong_lama

    potong_baru = min(qty_baru, sisa_ambil)
    qty_baru_sisa = qty_baru - potong_baru

    sisa_total = qty_lama_sisa + qty_baru_sisa
    ec_sisa = max(0, _safe_int_val(eceran_sisa, 0))

    if sisa_total <= 0 and ec_sisa <= 0:
        return {
            "is_campur": True,
            "depleted": True,
            "lot_number": "",
            "catatan": cat_dasar,
            "keterangan": "",
            "sisa_total_unit": 0,
            "komposisi_sisa": [],
        }

    if qty_lama_sisa > 0 and qty_baru_sisa > 0:
        lot_final = f"{lot_lama} + {lot_baru}"
        tag_baru = format_tag_campur_2_lot(lot_lama, qty_lama_sisa, lot_baru, qty_baru_sisa)
        cat_final = f"{tag_baru} | {cat_dasar}".strip(" |") if cat_dasar else tag_baru
        komp_sisa = [(lot_lama, qty_lama_sisa), (lot_baru, qty_baru_sisa)]
    elif qty_baru_sisa > 0:
        lot_final = lot_baru
        cat_final = cat_dasar
        komp_sisa = [(lot_baru, qty_baru_sisa)]
    else:
        lot_final = lot_lama
        cat_final = cat_dasar
        komp_sisa = [(lot_lama, qty_lama_sisa)]

    if kapasitas_palet > 0 and sisa_total >= kapasitas_palet and ec_sisa == 0:
        ket_final = "Utuh"
    else:
        ket_final = format_keterangan(sisa_total, ec_sisa, satuan=satuan)

    return {
        "is_campur": True,
        "depleted": False,
        "lot_number": lot_final,
        "catatan": cat_final,
        "keterangan": ket_final,
        "sisa_total_unit": sisa_total,
        "komposisi_sisa": komp_sisa,
    }


def parse_tgl_kirim_sort(tgl_str) -> datetime:
    s = clean_str(tgl_str)
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt)
        except Exception:
            continue
    return datetime(2099, 12, 31)


# ==========================================================
# 3. PARSER POOL PENERIMA & DETAIL STATUS QC
# ==========================================================
def parse_pool_recipients(target_penerima: str) -> list:
    tp = clean_str(target_penerima)
    if not tp.upper().startswith("POOL:"):
        return []
    isi = tp[5:].strip()
    parts = [p.strip() for p in isi.split("|") if p.strip()]
    hasil = []
    for p in parts:
        nama_bersih = re.sub(r"\s*\([^)]*\)\s*$", "", p).strip()
        if nama_bersih and nama_bersih not in hasil:
            hasil.append(nama_bersih)
    return hasil


def parse_qc_detail_label(raw_qc_str: str) -> dict:
    raw = clean_str(raw_qc_str)
    up = raw.upper()
    if up.startswith("APPROVED"):
        status = "APPROVED"
    elif up.startswith("SKIPPED"):
        status = "SKIPPED"
    else:
        status = "PENDING"

    detail = raw.split(" - ", 1)[1].strip() if " - " in raw else ""
    peruntukan = ""
    catatan = detail

    if detail.startswith("Untuk:"):
        if " | " in detail:
            p_part, c_part = detail.split(" | ", 1)
            peruntukan = p_part.replace("Untuk:", "", 1).strip()
            catatan = c_part.strip()
        else:
            peruntukan = detail.replace("Untuk:", "", 1).strip()
            catatan = ""

    return {
        "status": status,
        "peruntukan": peruntukan,
        "catatan": catatan,
        "raw": raw,
    }


# ==========================================================
# 4. KLASIFIKASI PRODUK & KONVERSI MASTER PCS <-> PALET
# ==========================================================
def get_satuan_kemasan(part_num) -> str:
    """Satuan pecahan per kemasan (aturan tunggal di aturan_kemasan.py): Dus / Sak / Nictainer / Impraboard."""
    return _ak.get_satuan_kemasan(part_num)


def ekstrak_gramasi(nama_produk) -> str:
    match = re.search(r"(\d+[.,]\d+)\s*(?:gr|GR)", str(nama_produk), re.IGNORECASE)
    if match:
        return f"{float(match.group(1).replace(',', '.')):.2f} gr"
    return "Lainnya"


def set_kategori(nama) -> str:
    nama_str = str(nama).strip().upper()
    for prefix in ("PREFORM", "CUP NATURAL", "CUP PRINTING", "CUP COLOR", "CAP"):
        if nama_str.startswith(prefix):
            return prefix
    return "LAINNYA"


_RE_KELUARGA_DAERAH = re.compile(r"\bMT[A-Z]\d\b", re.IGNORECASE)   # MTA4, MTB4, MTR4, MTG4, ...
_RE_SUMBAWA = re.compile(r"\b(SMW|SUMBAWA)\b", re.IGNORECASE)
_RE_LOMBOK = re.compile(r"\b(LOB|LOMBOK)\b", re.IGNORECASE)
BADGE_DAERAH = {"SUMBAWA": "🟦 SUMBAWA", "LOMBOK": "🟩 LOMBOK", "UMUM": "⬜ UMUM (tanpa SMW/LOB)"}


def label_daerah(nama_barang) -> str:
    """
    Daerah tujuan produk cup printing yang punya varian per daerah (penulisan di master tidak seragam:
    'SMW' / ', Sumbawa' / 'LOB' / 'Lombok'). Return 'SUMBAWA' / 'LOMBOK' / 'UMUM', atau '' bila bukan produk berdaerah.
    """
    nama = str(nama_barang or "")
    if _RE_SUMBAWA.search(nama):
        return "SUMBAWA"
    if _RE_LOMBOK.search(nama):
        return "LOMBOK"
    if _RE_KELUARGA_DAERAH.search(nama):
        return "UMUM"
    return ""


def badge_daerah(nama_barang) -> str:
    return BADGE_DAERAH.get(label_daerah(nama_barang), "")


_IKON_BUAH_MT = {"B": "🍇", "A": "🍏", "R": "🍎"}   # MTB = blackcurrant, MTA = apel hijau, MTR = apel merah
_RE_KODE_MT = re.compile(r"\bMT([A-Z])\d", re.IGNORECASE)


def ikon_buah(nama_barang) -> str:
    m = _RE_KODE_MT.search(str(nama_barang or ""))
    return _IKON_BUAH_MT.get(m.group(1).upper(), "") if m else ""


_RE_VOLUME_ML = re.compile(r"(\d+(?:[.,]\d+)?\s*ml)\b", re.IGNORECASE)


def tebalkan_volume(teks) -> str:
    """'Preform ... 600ml, 10.8gr' -> volume (ml) dicetak tebal: 'Preform ... **600ml**, 10.8gr'."""
    return _RE_VOLUME_ML.sub(r"**\1**", str(teks), count=1)


def format_nama_bold(nama_barang) -> str:
    """Nama produk: volume (ml) tebal + bagian setelah koma terakhir (warna/varian) tebal."""
    parts = str(nama_barang).rsplit(",", 1)
    if len(parts) == 2:
        return f"{tebalkan_volume(parts[0])}, **{parts[1].strip()}**"
    return tebalkan_volume(nama_barang)


def format_nama_warna_bold(nama_barang) -> str:
    teks = format_nama_bold(nama_barang)
    ikon = ikon_buah(nama_barang)
    teks = f"{ikon} {teks}" if ikon else teks
    bdg = badge_daerah(nama_barang)
    return f"**{bdg}** · {teks}" if bdg else teks


def get_master_konversi(df_master: pd.DataFrame, part_num: str) -> tuple[int, int]:
    pn = clean_str(part_num).upper()
    if df_master is None or df_master.empty or "Part Number" not in df_master.columns:
        return 0, 0

    sub = df_master[df_master["Part Number"].astype(str).str.strip().str.upper() == pn]
    if sub.empty:
        return 0, 0

    m_row = sub.iloc[0]
    isi_pallet = _safe_int_val(
        m_row.get(
            "Total_Pcs_Pallet",
            m_row.get("Isi 1 Pallet (pcs)", m_row.get("Isi 1 Pallet (Pcs)", 0)),
        ),
        0,
    )
    if _ak.is_satuan_sak(pn):
        pcs_per_satuan = _safe_int_val(
            m_row.get(
                "Pcs_Per_Sac",
                m_row.get("Box atau Sac / Pallet", m_row.get("Sac / Pallet", 0)),
            ),
            0,
        )
    else:
        pcs_per_satuan = _safe_int_val(
            m_row.get(
                "Pcs_Per_Box",
                m_row.get("Box atau Sac / Pallet", m_row.get("Box / Pallet", 0)),
            ),
            0,
        )
    return isi_pallet, pcs_per_satuan


def get_kapasitas_palet_master(df_master: pd.DataFrame, part_num: str) -> tuple[int, int, int]:
    """
    Menghitung jumlah maksimal dus/sak dalam 1 palet utuh dari Master_Produk.csv:
    rumus: Isi 1 Pallet (pcs) // Box atau Sac / Pallet.
    Mengembalikan (kapasitas_unit_per_palet, isi_1_pallet_pcs, pcs_per_box_atau_sac).
    """
    isi_pallet, pcs_per_satuan = get_master_konversi(df_master, part_num)
    if isi_pallet > 0 and pcs_per_satuan > 0:
        kapasitas_unit = isi_pallet // pcs_per_satuan
        return int(kapasitas_unit), int(isi_pallet), int(pcs_per_satuan)
    return 0, int(isi_pallet), int(pcs_per_satuan)


def hitung_kebutuhan_palet_dus(kebutuhan_pcs: int, isi_pallet: int, pcs_per_satuan: int) -> dict:
    if kebutuhan_pcs <= 0 or isi_pallet <= 0:
        return {"palet_utuh": 0, "dus_sak": 0, "total_pcs_plot": 0, "selisih_pcs": 0}

    palet_utuh = kebutuhan_pcs // isi_pallet
    sisa_pcs = kebutuhan_pcs % isi_pallet

    if sisa_pcs > 0:
        if pcs_per_satuan > 0:
            dus_sak = int(math.ceil(sisa_pcs / pcs_per_satuan))
            unit_per_palet = isi_pallet // pcs_per_satuan
            if unit_per_palet > 0 and dus_sak >= unit_per_palet:
                palet_utuh += 1
                dus_sak = 0
        else:
            palet_utuh += 1
            dus_sak = 0
    else:
        dus_sak = 0

    total_pcs_plot = (palet_utuh * isi_pallet) + (dus_sak * pcs_per_satuan)
    return {
        "palet_utuh": int(palet_utuh),
        "dus_sak": int(dus_sak),
        "total_pcs_plot": int(total_pcs_plot),
        "selisih_pcs": int(total_pcs_plot - kebutuhan_pcs),
    }


def hitung_konversi_mutasi_pcs(df_master, part_num, awal_p, awal_d, awal_pcs, sisa_p, sisa_d, sisa_pcs):
    isi_pallet, pcs_per_satuan = get_master_konversi(df_master, part_num)
    if isi_pallet > 0 and pcs_per_satuan > 0:
        tot_awal = (awal_p * isi_pallet) + (awal_d * pcs_per_satuan) + awal_pcs
        tot_sisa = (sisa_p * isi_pallet) + (sisa_d * pcs_per_satuan) + sisa_pcs
        diff_pcs = tot_awal - tot_sisa
        if diff_pcs < 0:
            return None, None, None, -1
        kel_p = diff_pcs // isi_pallet
        rem = diff_pcs % isi_pallet
        kel_d = rem // pcs_per_satuan
        kel_pcs = rem % pcs_per_satuan
        return int(kel_p), int(kel_d), int(kel_pcs), int(diff_pcs)

    diff_p = int(awal_p - sisa_p)
    diff_d = int(awal_d - sisa_d)
    diff_ec = int(awal_pcs - sisa_pcs)
    if diff_p < 0 or (diff_p == 0 and diff_d < 0) or (diff_p == 0 and diff_d == 0 and diff_ec < 0):
        return None, None, None, -1
    return diff_p, diff_d, diff_ec, 0


def hitung_ringkasan_stok_lot(records_list: list, df_master: pd.DataFrame) -> dict:
    summary = {}
    for d in records_list:
        pn = clean_str(d.get("Part Number")).upper()
        if not pn:
            continue
        lot = clean_str(d.get("Lot Number")) or "-"
        nama = clean_str(d.get("Nama Produk"))
        key = (pn, lot)
        if key not in summary:
            summary[key] = {"nama": nama, "utuh": 0, "dus": 0, "pcs_ec": 0, "tot_pcs": 0}
        elif nama and not summary[key]["nama"]:
            summary[key]["nama"] = nama

        ket = clean_str(d.get("Keterangan")).lower()
        if "pecahan" in ket or "eceran" in ket:
            p_val, e_val = parse_keterangan(ket)
            summary[key]["dus"] += p_val
            summary[key]["pcs_ec"] += e_val
        else:
            summary[key]["utuh"] += 1

    for (pn, _), vals in summary.items():
        isi_p, pcs_s = get_master_konversi(df_master, pn)
        if isi_p > 0:
            vals["tot_pcs"] = (vals["utuh"] * isi_p) + (vals["dus"] * pcs_s) + vals["pcs_ec"]
        else:
            vals["tot_pcs"] = vals["pcs_ec"]
    return summary


# ==========================================================
# 5. NOTIFIKASI TELEGRAM (MULTI CHAT & FORUM THREAD)
# ==========================================================
def kirim_notif_telegram(pesan_html: str) -> bool:
    try:
        tele_cfg = st.secrets.get("telegram")
        if not tele_cfg:
            st.toast("⚠️ Secrets [telegram] belum dikonfigurasi pada aplikasi ini.", icon="⚠️")
            return False

        token = str(tele_cfg.get("bot_token", "")).strip()
        raw_chat_ids = tele_cfg.get("chat_id", "")
        if isinstance(raw_chat_ids, (list, tuple)):
            daftar_id = [str(cid).strip() for cid in raw_chat_ids if str(cid).strip()]
        else:
            daftar_id = [cid.strip() for cid in str(raw_chat_ids).split(",") if cid.strip()]

        if not token or not daftar_id:
            st.toast("⚠️ bot_token / chat_id Telegram kosong di Secrets.", icon="⚠️")
            return False

        thread_id = str(tele_cfg.get("message_thread_id", "")).strip()
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        def _kirim():
            for cid in daftar_id:
                payload = {"chat_id": cid, "text": pesan_html, "parse_mode": "HTML"}
                if thread_id.isdigit():
                    payload["message_thread_id"] = int(thread_id)
                resp = requests.post(url, json=payload, timeout=8)
                if not resp.ok:
                    _err.tulis("RMS-ERROR", "kirim Telegram", f"HTTP {resp.status_code} {resp.text[:120]}")

        _cepat.di_belakang("kirim Telegram", _kirim)  # operator tidak perlu menunggu Telegram
        return True
    except Exception as e:
        _err.catat("wms_core/utils.py · kirim_notif_telegram", e)
        st.toast("⚠️ Notifikasi Telegram gagal terkirim. Data transaksi tidak terpengaruh.", icon="⚠️")
        return False


# ----------------------------------------------------------
# ATURAN SISI AMBIL OUTBOUND (TRANSISI FIFO)
# ----------------------------------------------------------
# Pallet Ke 1 = DEPAN (pintu keluar, lot terlama), Pallet Ke N = BELAKANG (pintu masuk).
# - Lorong 1 jenis item  : WAJIB diambil dari DEPAN (FIFO).
# - Lorong campur (>=2 jenis item / Part Number): ditoleransi diambil dari sisi yang
#   penghalangnya paling sedikit, termasuk BELAKANG (LIFO), selama masa transisi
#   menuju 1 lorong = 1 jenis item. Jika sama banyak, DEPAN didahulukan.
def tentukan_sisi_ambil(pallet_lorong: list, pallet_grup: list, terbalik: bool = False) -> dict:
    """
    terbalik      : aturan_ambil.lorong_terbalik -> lorong 1 jenis bongkaran yang diisi dari depan (terlama di BELAKANG)
    pallet_lorong : [(pallet_ke, part_number), ...] seluruh slot terisi di 1 lorong (Kolom-Baris)
    pallet_grup   : [pallet_ke, ...] slot milik item/lot yang akan diambil
    Return: {"sisi", "terhalang", "lorong_campur", "label"}
    """
    lorong = [(_safe_int_val(p, 0), clean_str(pn).upper()) for p, pn in (pallet_lorong or []) if clean_str(pn)]
    grup = sorted(_safe_int_val(p, 0) for p in (pallet_grup or []))
    if not grup:
        return {"sisi": "DEPAN", "terhalang": 0, "lorong_campur": False, "label": "DEPAN (Siap Ambil)"}
    set_grup = set(grup)
    min_g, max_g = grup[0], grup[-1]
    lorong_campur = len({pn for _, pn in lorong}) >= 2
    blok_depan = sum(1 for p, _ in lorong if p < min_g and p not in set_grup)
    blok_belakang = sum(1 for p, _ in lorong if p > max_g and p not in set_grup)

    if (terbalik and not lorong_campur) or (lorong_campur and blok_belakang < blok_depan):
        sisi, terhalang = "BELAKANG", blok_belakang
    else:
        sisi, terhalang = "DEPAN", blok_depan

    if sisi == "DEPAN":
        label = "DEPAN (Siap Ambil)" if terhalang == 0 else f"DEPAN — Terhalang {terhalang} Plt"
        if lorong_campur and terhalang > 0:
            label += " (Lorong Campur)"
    else:
        ket = "Lorong Campur" if lorong_campur else "Terlama di belakang"
        label = f"BELAKANG ({ket})" if terhalang == 0 else f"BELAKANG — Terhalang {terhalang} Plt ({ket})"
    return {"sisi": sisi, "terhalang": terhalang, "lorong_campur": lorong_campur, "label": label}


def sisi_dari_akses(akses_str) -> str:
    """Membaca sisi ambil dari label AksesPintu / teks log ('BELAKANG' -> BELAKANG, selain itu DEPAN)."""
    return "BELAKANG" if "BELAKANG" in clean_str(akses_str).upper() else "DEPAN"


# ==========================================================
# HARI PRODUKSI DARI NOMOR LOT (untuk kartu rak LTOut / LTOut2, selaras dengan COA)
# ==========================================================
_BULAN_ID = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")
_SHIFT_ROMAWI = ("I", "II", "III")
WARNA_HARI_PRODUKSI = ("#059669", "#2563EB", "#7C3AED", "#D97706", "#DB2777", "#0891B2")


def _tgl_ddmmyy(teks6: str):
    try:
        dd, mm, yy = int(teks6[0:2]), int(teks6[2:4]), int(teks6[4:6])
        return datetime(2000 + yy, mm, dd).date()
    except (ValueError, TypeError):
        return None


def _fmt_tgl_id(tgl) -> str:
    return f"{tgl.day} {_BULAN_ID[tgl.month - 1]} {tgl.year}"


def info_hari_produksi(lot_number) -> dict:
    """
    Menerjemahkan nomor lot menjadi info hari produksi (seperti pengelompokan COA: 1 COA = 1 tanggal produksi).
      '1A2151226'                    -> Produksi 15 Des 2026 · Shift II · Mesin 1 · Grup A
      'Bongkaran Cikarang 151226'    -> Datang 15 Des 2026 · Bongkaran Cikarang
      '1A3141226 + 1A1151226' (campur) -> tanggal tertua sebagai kunci, label memuat kedua lot
    Return: {"tanggal": date|None, "jenis": "PRODUKSI"/"BONGKARAN"/"TIDAK_TERBACA", "label": str}
    """
    s = re.sub(r"\s+", " ", str(lot_number or "")).strip()
    if not s:
        return {"tanggal": None, "jenis": "TIDAK_TERBACA", "label": "Tanggal produksi tidak terbaca"}

    bagian = [p.strip() for p in re.split(r"\s*[+|]\s*", s) if p.strip()]
    if len(bagian) > 1:
        info_bagian = [info_hari_produksi(p) for p in bagian]
        tgl_ada = [i["tanggal"] for i in info_bagian if i["tanggal"]]
        return {
            "tanggal": min(tgl_ada) if tgl_ada else None,
            "jenis": info_bagian[0]["jenis"],
            "label": "Campur: " + " + ".join(
                i["label"].replace("Produksi ", "").split(" · Mesin")[0] for i in info_bagian
            ),
        }

    if "BONGKARAN" in s.upper():
        m_b = re.search(r"(\d{6})\s*$", s)
        tgl_b = _tgl_ddmmyy(m_b.group(1)) if m_b else None
        asal = re.sub(r"(?i)bongkaran", "", s[: m_b.start()] if m_b else s).strip()
        if tgl_b:
            return {"tanggal": tgl_b, "jenis": "BONGKARAN",
                    "label": f"Datang {_fmt_tgl_id(tgl_b)} · Bongkaran {asal}".rstrip()}
        return {"tanggal": None, "jenis": "BONGKARAN", "label": f"Bongkaran {asal} (tanggal datang tidak terbaca)".strip()}

    m = re.fullmatch(r"([1-9])([A-Za-z])([1-3])(\d{6})", s.replace(" ", ""))
    if m:
        tgl = _tgl_ddmmyy(m.group(4))
        if tgl:
            return {
                "tanggal": tgl, "jenis": "PRODUKSI",
                "label": f"Produksi {_fmt_tgl_id(tgl)} · Shift {_SHIFT_ROMAWI[int(m.group(3)) - 1]} "
                         f"· Mesin {m.group(1)} · Grup {m.group(2).upper()}",
            }

    m2 = re.search(r"(\d{6})\s*$", s)
    tgl2 = _tgl_ddmmyy(m2.group(1)) if m2 else None
    if tgl2:
        return {"tanggal": tgl2, "jenis": "PRODUKSI", "label": f"Produksi {_fmt_tgl_id(tgl2)}"}
    return {"tanggal": None, "jenis": "TIDAK_TERBACA", "label": "Tanggal produksi tidak terbaca"}


def badge_hari_produksi_html(lot_number, warna: str = None) -> str:
    """Badge HTML kecil berisi label hari produksi; warna dipakai untuk membedakan tanggal."""
    info = info_hari_produksi(lot_number)
    ikon = "📦" if info["jenis"] == "BONGKARAN" else ("📅" if info["tanggal"] else "❔")
    w = warna or ("#64748B" if not info["tanggal"] else WARNA_HARI_PRODUKSI[0])
    return (
        f"<span style='background:{w};color:white;padding:2px 8px;border-radius:10px;"
        f"font-size:12px;font-weight:600;'>{ikon} {escape_html(info['label'])}</span>"
    )


def peta_warna_hari_produksi(daftar_lot) -> dict:
    """{tanggal: warna} — tanggal tertua mendapat warna pertama."""
    tgl_unik = sorted({info_hari_produksi(l)["tanggal"] for l in daftar_lot} - {None})
    return {t: WARNA_HARI_PRODUKSI[i % len(WARNA_HARI_PRODUKSI)] for i, t in enumerate(tgl_unik)}
