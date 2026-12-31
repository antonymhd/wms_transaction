import baca_cepat as _cepat
import catatan_error as _err
import kartu_stok as _ks
import simpan_rak as _simpan
import streamlit as st
import aturan_kemasan as _ak
import hold_lot as _hold
import cek_master as _cek
import streamlit.components.v1 as components
import pandas as pd
from supabase import create_client, Client
from postgrest.exceptions import APIError
import re
import io
import json
import copy
import koreksi_transaksi as kt
import plot_jadwal as _plot
import math
import hmac
import html
import difflib
from datetime import datetime, timedelta, timezone
import plotly.express as px

# ==========================================================
# 1. KONFIGURASI HALAMAN & SESSION STATE
# ==========================================================
st.set_page_config(
    page_title="Peta Rak",
    page_icon="📦",
    layout="wide",
    initial_sidebar_state="expanded"
)

DEFAULT_SESSION_STATE = {
    'kolom_versions': {},
    'undo_dict': {},
    'undo_jadwal_ops': [],
    'action_msg': "",
    'action_status': None,
    'log_loaded_records': [],
    'plot_authenticated': False,
    'undo_meta': None,
    '_log_ids_aksi': [],
}
for k_st, v_st in DEFAULT_SESSION_STATE.items():
    if k_st not in st.session_state:
        st.session_state[k_st] = copy.deepcopy(v_st)

# ==========================================================
# 2. INIT SUPABASE & KONSTANTA TABEL
# ==========================================================
NAMA_TABEL = 'uji_coba_rak'
TBL_STOK_RAK = 'uji_coba_rak'
TBL_LOG_MUTASI = 'log_mutasi_rak'
TBL_JADWAL_PENGIRIMAN = 'jadwal_pengiriman'
KOLOM_RACKING_AG = ['A', 'B', 'C', 'D', 'E', 'F', 'G']

@st.cache_resource
def init_supabase() -> Client:
    if "supabase" in st.secrets:
        url = st.secrets["supabase"]["url"]
        key = st.secrets["supabase"]["key"]
    elif "connections" in st.secrets and "supabase" in st.secrets["connections"]:
        url = st.secrets["connections"]["supabase"]["SUPABASE_URL"]
        key = st.secrets["connections"]["supabase"]["SUPABASE_KEY"]
    else:
        url = st.secrets["SUPABASE_URL"]
        key = st.secrets["SUPABASE_KEY"]
    return create_client(str(url).strip().rstrip("/"), str(key).strip())

supabase = init_supabase()

# ==========================================================
# 3. FUNGSI SANITASI & ADAPTER SUPABASE (READ & WRITE)
# ==========================================================
def get_waktu_jkt():
    return datetime.now(timezone.utc) + timedelta(hours=7)

def clean_str(val):
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    s = str(val).strip()
    if s.lower() in ["nan", "none", "<na>"]:
        return ""
    return re.sub(r'(\s*\|\s*nan\b|\bnan\s*\|\s*)', '', s, flags=re.IGNORECASE).strip()

def safe_float(val, default=0.0):
    if val is None or isinstance(val, bool):
        return float(default)
    num = pd.to_numeric(val, errors='coerce')
    return float(default) if pd.isna(num) else float(num)

def safe_int(val, default=0):
    return int(round(safe_float(val, float(default))))

def parse_json_list(val) -> list:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return []
    if isinstance(val, list):
        return copy.deepcopy(val)
    if isinstance(val, dict):
        return [copy.deepcopy(val)]
    s = clean_str(val)
    if not s:
        return []
    try:
        parsed = json.loads(s)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict):
            return [parsed]
    except Exception:
        pass
    return []

def _parse_ddmmyyyy_to_iso_date(jk_str: str) -> str:
    s = clean_str(jk_str)
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return get_waktu_jkt().date().isoformat()

def db_row_to_app_dict(row: dict) -> dict:
    return {
        'Kolom': clean_str(row.get('kolom')).upper(),
        'Baris': safe_float(row.get('baris'), 0.0),
        'Pallet Ke': safe_float(row.get('pallet_ke'), 0.0),
        'Part Number': clean_str(row.get('part_number')).upper(),
        'Lot Number': clean_str(row.get('lot_number')),
        'Nama Produk': clean_str(row.get('nama_produk')),
        'Keterangan': clean_str(row.get('keterangan')),
        'Catatan': clean_str(row.get('catatan')),
        'Approval QC': clean_str(row.get('approval_qc')),
        'Jadwal Kirim': clean_str(row.get('jadwal_kirim')),
        'Target Penerima': clean_str(row.get('target_penerima')),
        'Status': clean_str(row.get('status')) or 'Terisi',
        'Updated At': clean_str(row.get('updated_at')),
    }

def app_dict_to_db_row(item: dict, kolom_fallback: str = "") -> dict:
    kol = clean_str(item.get('Kolom') or kolom_fallback).upper()
    bar = safe_int(item.get('Baris'), 0)
    plt_ke = safe_int(item.get('Pallet Ke'), 0)
    return {
        'kolom': kol,
        'baris': bar,
        'pallet_ke': plt_ke,
        'part_number': clean_str(item.get('Part Number')).upper(),
        'nama_produk': clean_str(item.get('Nama Produk')),
        'lot_number': clean_str(item.get('Lot Number')),
        'keterangan': clean_str(item.get('Keterangan')),
        'catatan': clean_str(item.get('Catatan')),
        'approval_qc': clean_str(item.get('Approval QC')),
        'jadwal_kirim': clean_str(item.get('Jadwal Kirim')),
        'target_penerima': clean_str(item.get('Target Penerima')),
        'status': clean_str(item.get('Status')) or 'Terisi',
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }

def _extract_max_updated_at(records: list) -> str:
    stamps = [
        clean_str(r.get('Updated At') or r.get('updated_at'))
        for r in records
        if clean_str(r.get('Updated At') or r.get('updated_at'))
    ]
    return max(stamps) if stamps else ""

def get_kolom_db_version(kolom_id: str) -> str:
    kol = clean_str(kolom_id).upper()
    res = (
        supabase.table(TBL_STOK_RAK)
        .select("updated_at")
        .eq("kolom", kol)
        .order("updated_at", desc=True)
        .limit(1)
        .execute()
    )
    rows = res.data or []
    return clean_str(rows[0].get('updated_at')) if rows else ""

def load_kolom_from_supabase(kolom_id: str) -> list:
    kol = clean_str(kolom_id).upper()
    semua = []
    step = 1000
    start = 0
    while True:
        res = (
            supabase.table(TBL_STOK_RAK)
            .select("*")
            .eq("kolom", kol)
            .order("baris", desc=False)
            .order("pallet_ke", desc=False)
            .range(start, start + step - 1)
            .execute()
        )
        batch = res.data or []
        semua.extend(db_row_to_app_dict(r) for r in batch)
        if len(batch) < step:
            break
        start += step
    st.session_state['kolom_versions'][kol] = _extract_max_updated_at(semua)
    _simpan_dasar_kolom(kol, semua)
    return semua

def is_valid_item(d):
    return clean_str(d.get('Part Number')) != ""

def is_same_baris(d, baris_num):
    return safe_int(d.get('Baris'), 0) == safe_int(baris_num, 0)

def get_baris_records(data_list, baris_num, only_valid=True):
    return [
        copy.deepcopy(d) for d in data_list
        if is_same_baris(d, baris_num) and (not only_valid or is_valid_item(d))
    ]

def _baris_db_isi(row: dict) -> dict:
    """Baris tabel -> dirapikan dengan cara yang sama seperti saat dibaca & ditulis aplikasi ini."""
    return app_dict_to_db_row(db_row_to_app_dict(row), clean_str(row.get('kolom')))


def _simpan_dasar_kolom(kol: str, records: list):
    """Ingat isi kolom persis seperti saat dibaca (3 pembacaan terakhir) -> dasar pengecekan bentrok per lorong."""
    dasar = st.session_state.setdefault('_dasar_kolom', {}).setdefault(kol, {})
    ver = st.session_state['kolom_versions'].get(kol)
    dasar.pop(ver, None)
    dasar[ver] = _simpan.ringkas([app_dict_to_db_row(d, kol) for d in records if is_valid_item(d)])
    while len(dasar) > 3:
        dasar.pop(next(iter(dasar)))


def simpan_beberapa_kolom(daftar: list):
    """
    daftar = [(kolom, records, versi_saat_dibaca), ...]. Semua tersimpan, atau tidak ada yang berubah.
    Hanya lorong yang berubah yang ditulis; lorong lain di kolom yang sama (mis. sedang diisi operator) tidak disentuh.
    """
    siap = []
    for kolom_id, records, ver in daftar:
        kol = clean_str(kolom_id).upper()
        sebelum = (st.session_state.get('_dasar_kolom') or {}).get(kol, {}).get(ver)
        if sebelum is None:
            raise RuntimeError(f"Data kolom {kol} perlu dimuat ulang dulu. Tidak ada data yang diubah.")
        siap.append((kol, sebelum, _simpan.ringkas([app_dict_to_db_row(d, kol) for d in records if is_valid_item(d)])))
    ditulis = _simpan.simpan(supabase, TBL_STOK_RAK, siap, bersih=_baris_db_isi)
    st.session_state.setdefault('_lorong_ditulis', set()).update(ditulis)
    for kol, _, _ in siap:
        st.session_state['_dasar_kolom'].pop(kol, None)  # wajib dibaca ulang sebelum simpan berikutnya


def save_kolom_to_supabase(kolom_id: str, records_list: list, expected_version: str = None):
    kol = clean_str(kolom_id).upper()
    if expected_version is not None and expected_version in (st.session_state.get('_dasar_kolom') or {}).get(kol, {}):
        simpan_beberapa_kolom([(kol, records_list, expected_version)])
        return
    if expected_version is not None:
        current_ver = get_kolom_db_version(kol)
        if current_ver and expected_version and current_ver != expected_version:
            raise RuntimeError(
                f"Konflik konkuren pada Kolom {kol}: data baru saja diubah oleh user/modul lain. "
                f"Muat ulang data rak terlebih dahulu sebelum menyimpan."
            )

    rows_map = {}
    for item in records_list:
        if not is_valid_item(item):
            continue
        db_row = app_dict_to_db_row(item, kol)
        if db_row['baris'] > 0 and db_row['pallet_ke'] > 0:
            rows_map[(db_row['baris'], db_row['pallet_ke'])] = db_row

    payload = list(rows_map.values())
    if not payload:
        supabase.table(TBL_STOK_RAK).delete().eq("kolom", kol).execute()
        st.session_state['kolom_versions'][kol] = ""
        return

    BATCH_SIZE = 500
    for i in range(0, len(payload), BATCH_SIZE):
        batch = payload[i : i + BATCH_SIZE]
        supabase.table(TBL_STOK_RAK).upsert(batch, on_conflict="kolom,baris,pallet_ke").execute()

    existing_res = (
        supabase.table(TBL_STOK_RAK)
        .select("id,baris,pallet_ke")
        .eq("kolom", kol)
        .execute()
    )
    ids_to_delete = [
        r['id'] for r in (existing_res.data or [])
        if (safe_int(r['baris']), safe_int(r['pallet_ke'])) not in rows_map
    ]
    if ids_to_delete:
        for i in range(0, len(ids_to_delete), 200):
            supabase.table(TBL_STOK_RAK).delete().in_("id", ids_to_delete[i : i + 200]).execute()

    converted = [db_row_to_app_dict(r) for r in payload]
    st.session_state['kolom_versions'][kol] = _extract_max_updated_at(converted)

# ----------------------------------------------------------
# HELPER TABEL JADWAL PENGIRIMAN (SINGLE SOURCE OF TRUTH PPIC)
# ----------------------------------------------------------
@st.cache_data(ttl=60)
def load_jadwal_pengiriman_from_supabase() -> pd.DataFrame:
    try:
        res = (
            supabase.table(TBL_JADWAL_PENGIRIMAN)
            .select("*")
            .order("id", desc=True)
            .limit(1000)
            .execute()
        )
        rows = res.data or []
        if not rows:
            return pd.DataFrame()
        df_j = pd.DataFrame(rows)

        if 'jadwal_kirim' not in df_j.columns:
            df_j['jadwal_kirim'] = ""
        if 'tanggal_kirim' in df_j.columns:
            mask_jk_empty = df_j['jadwal_kirim'].apply(clean_str) == ""
            if mask_jk_empty.any():
                tgl_fb = (
                    pd.to_datetime(df_j.loc[mask_jk_empty, 'tanggal_kirim'], errors='coerce')
                    .dt.strftime('%d-%m-%Y')
                    .fillna("")
                )
                df_j.loc[mask_jk_empty, 'jadwal_kirim'] = tgl_fb

        if 'target_penerima' not in df_j.columns:
            df_j['target_penerima'] = ""
        if 'tujuan_kirim' in df_j.columns:
            mask_tp_empty = df_j['target_penerima'].apply(clean_str) == ""
            if mask_tp_empty.any():
                df_j.loc[mask_tp_empty, 'target_penerima'] = df_j.loc[mask_tp_empty, 'tujuan_kirim'].apply(clean_str)

        rename_map = {
            'jadwal_kirim': 'Jadwal Kirim',
            'target_penerima': 'Target Penerima',
            'part_number': 'Part Number',
            'nama_produk': 'Nama Produk',
            'qty_pallet': 'Qty_Pallet',
            'qty_pecahan': 'Qty_Pecahan',
            'qty_pcs': 'Qty_Pcs',
            'realisasi_pallet': 'Realisasi_Pallet',
            'realisasi_pecahan': 'Realisasi_Pecahan',
            'realisasi_pcs': 'Realisasi_Pcs',
            'status': 'Status',
            'catatan': 'Catatan',
        }
        df_j.rename(columns={c: rename_map[c] for c in df_j.columns if c in rename_map}, inplace=True)
        for col_s in ['Jadwal Kirim', 'Target Penerima', 'Part Number', 'Nama Produk', 'Status', 'Catatan']:
            if col_s in df_j.columns:
                df_j[col_s] = df_j[col_s].apply(clean_str)
        if 'Part Number' in df_j.columns:
            df_j['Part Number'] = df_j['Part Number'].str.upper()
        for col_n in ['Qty_Pallet', 'Qty_Pecahan', 'Qty_Pcs', 'Realisasi_Pallet', 'Realisasi_Pecahan', 'Realisasi_Pcs']:
            if col_n in df_j.columns:
                df_j[col_n] = pd.to_numeric(df_j[col_n], errors='coerce').fillna(0).astype(int)

        if 'approved_lots' not in df_j.columns:
            df_j['approved_lots'] = [[] for _ in range(len(df_j))]
        else:
            df_j['approved_lots'] = df_j['approved_lots'].apply(parse_json_list)

        if 'skipped_lots' not in df_j.columns:
            df_j['skipped_lots'] = [[] for _ in range(len(df_j))]
        else:
            df_j['skipped_lots'] = df_j['skipped_lots'].apply(parse_json_list)

        return df_j
    except Exception as e:
        _err.catat("rx_2d.py · load_jadwal_pengiriman_from_supabase", e)
        st.warning(f"⚠️ Gagal memuat tabel `{TBL_JADWAL_PENGIRIMAN}`: {e}")
        return pd.DataFrame()

def upsert_jadwal_pengiriman_ppic(
    jadwal_kirim: str,
    target_penerima: str,
    part_number: str,
    nama_produk: str,
    qty_pallet: int,
    qty_pecahan: int,
    qty_pcs: int,
    catatan: str = "",
    tanggal_kirim_iso: str = ""
) -> dict:
    """
    Menyimpan atau menambahkan target order per customer ke tabel jadwal_pengiriman
    sambil mempertahankan riwayat approved_lots & skipped_lots yang sudah dikerjakan RQC.
    """
    jk = clean_str(jadwal_kirim)
    tp = clean_str(target_penerima)
    pn = clean_str(part_number).upper()
    nm = clean_str(nama_produk)
    tgl_iso = clean_str(tanggal_kirim_iso) or _parse_ddmmyyyy_to_iso_date(jk)
    now_iso = datetime.now(timezone.utc).isoformat()

    res_ex = (
        supabase.table(TBL_JADWAL_PENGIRIMAN)
        .select("*")
        .eq("part_number", pn)
        .execute()
    )
    aktif_rows = []
    for r in (res_ex.data or []):
        if clean_str(r.get("status")).upper() in ["CANCELLED", "BATAL"]:
            continue
        r_jk = clean_str(r.get("jadwal_kirim"))
        r_tgl = clean_str(r.get("tanggal_kirim"))
        r_tp = clean_str(r.get("target_penerima")) or clean_str(r.get("tujuan_kirim"))
        same_date = (r_jk == jk) or (r_tgl == tgl_iso)
        same_dest = (r_tp == tp)
        if same_date and same_dest:
            aktif_rows.append(r)

    if aktif_rows:
        row_old = aktif_rows[0]
        j_id = row_old["id"]
        new_qp = safe_int(row_old.get("qty_pallet"), 0) + safe_int(qty_pallet, 0)
        new_qd = safe_int(row_old.get("qty_pecahan"), 0) + safe_int(qty_pecahan, 0)
        new_qpcs = safe_int(row_old.get("qty_pcs"), 0) + safe_int(qty_pcs, 0)
        cat_old = clean_str(row_old.get("catatan"))
        cat_new = f"{cat_old} | {clean_str(catatan)}".strip(" |") if clean_str(catatan) else cat_old
        status_upd = status_awal_jadwal(new_qp, new_qd, cat_new)

        supabase.table(TBL_JADWAL_PENGIRIMAN).update({
            "jadwal_kirim": jk,
            "tanggal_kirim": tgl_iso,
            "target_penerima": tp,
            "tujuan_kirim": tp,
            "nama_produk": nm or clean_str(row_old.get("nama_produk")),
            "qty_pallet": new_qp,
            "qty_pecahan": new_qd,
            "qty_pcs": new_qpcs,
            "status": status_upd,
            "catatan": cat_new,
            "updated_at": now_iso,
        }).eq("id", j_id).execute()

        return {"action": "UPDATE", "id": j_id, "prev_row": copy.deepcopy(row_old)}
    else:
        ins_payload = {
            "jadwal_kirim": jk,
            "tanggal_kirim": tgl_iso,
            "target_penerima": tp,
            "tujuan_kirim": tp,
            "part_number": pn,
            "nama_produk": nm,
            "qty_pallet": safe_int(qty_pallet, 0),
            "qty_pecahan": safe_int(qty_pecahan, 0),
            "qty_pcs": safe_int(qty_pcs, 0),
            "realisasi_pallet": 0,
            "realisasi_pecahan": 0,
            "realisasi_pcs": 0,
            "approved_lots": [],
            "skipped_lots": [],
            "status": status_awal_jadwal(qty_pallet, qty_pecahan, catatan),
            "catatan": clean_str(catatan),
            "created_by": "Admin",
            "updated_at": now_iso,
        }
        res_ins = supabase.table(TBL_JADWAL_PENGIRIMAN).insert(ins_payload).execute()
        inserted_id = res_ins.data[0]["id"] if (res_ins.data and "id" in res_ins.data[0]) else None
        return {"action": "INSERT", "id": inserted_id, "prev_row": None}

# ----------------------------------------------------------
# HELPER SISIPAN PRODUK DARI LUAR RAK (FORMAT SAMA DENGAN "OKE SORTIR" DI RQC)
# Tag `[OKE SORTIR: X dus/sak | Lot: Y]` di kolom `catatan` sudah dibaca oleh LTOut2
# (banner "Wajib muat dari Area Oke Sortir") dan oleh RQC, jadi tidak perlu kolom DB baru.
# ----------------------------------------------------------
def buat_tag_luar_rak(qty_unit: int, satuan: str, lot: str, area: str = "") -> str:
    return _plot.buat_tag_luar_rak(safe_int(qty_unit, 0), clean_str(satuan) or "dus", clean_str(lot) or "-", area)

def extract_tag_luar_rak(catatan_str: str) -> list:
    """Membaca semua sisipan luar rak dari catatan jadwal -> [{'qty', 'satuan', 'lot'}]."""
    s = clean_str(catatan_str)
    if not s:
        return []
    return _plot.baca_tag_luar_rak(s)

@st.cache_data(ttl=120, show_spinner=False)
def riwayat_hold_qc_item(part_number: str) -> pd.DataFrame:
    """Barang item ini yang keluar ke HOLD QC (temuan muat di LTOut2 / hold di LTOut) dalam 60 hari terakhir."""
    pn = clean_str(part_number).upper()
    if not pn:
        return pd.DataFrame()
    try:
        batas = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        res = (
            supabase.table(TBL_LOG_MUTASI)
            .select("waktu_transaksi,lokasi_rak,lot_number,mutasi_pallet,mutasi_pecahan,keterangan,jenis_transaksi")
            .eq("part_number", pn).ilike("jenis_transaksi", "%HOLD QC%").eq("arus", "KELUAR")
            .gte("waktu_transaksi", batas).order("waktu_transaksi", desc=True).limit(50).execute()
        )
        rows = res.data or []
    except Exception:
        return pd.DataFrame()
    hasil = []
    for r in rows:
        ket = clean_str(r.get("keterangan"))
        m_al = re.search(r"HOLD QC:\s*([^|]+)", ket)
        hasil.append({
            "Tanggal": (pd.to_datetime(r.get("waktu_transaksi"), utc=True) + pd.Timedelta(hours=7)).strftime("%d-%m %H:%M"),
            "Rak": clean_str(r.get("lokasi_rak")),
            "Lot": clean_str(r.get("lot_number")),
            "Palet": safe_int(r.get("mutasi_pallet"), 0),
            "Pecahan": safe_int(r.get("mutasi_pecahan"), 0),
            "Alasan": clean_str(m_al.group(1)) if m_al else "",
        })
    return pd.DataFrame(hasil)


def status_awal_jadwal(qty_pallet, qty_pecahan, catatan_str: str) -> str:
    """
    Jadwal yang 100% dipenuhi dari luar rak (target rak 0) tidak butuh release lot di RQC,
    jadi langsung QC_APPROVED agar LTOut2 bisa menampilkannya sebagai "Siap Muat".
    Selain itu tetap PLOTTED seperti biasa.
    """
    # Jadwal 100% luar rak (botol / Area Oke Sortir) menunggu QC meng-approve jumlahnya.
    tags = extract_tag_luar_rak(catatan_str)
    if safe_int(qty_pallet, 0) == 0 and safe_int(qty_pecahan, 0) == 0 and tags and all(e.get("qc") for e in tags):
        return "QC_APPROVED"
    return "PLOTTED"

# Format baku Lot Produksi: [Mesin 1-6][Grup A-D][Shift 1-3][DDMMYY]  -> contoh: 1A1201221
POLA_LOT_PRODUKSI = re.compile(r'^([1-6])([A-D])([1-3])(\d{2})(\d{2})(\d{2})$')

def validasi_format_lot(lot_str: str) -> dict:
    """
    Memeriksa No. Lot sesuai format baku: 1 digit mesin (1-6), 1 huruf grup (A-D),
    1 digit shift (1-3), lalu tanggal produksi DDMMYY yang valid dan tidak di masa depan.
    Return: {'valid', 'lot' (huruf besar, tanpa spasi), 'pesan', 'info'}.
    """
    lot = re.sub(r'\s+', '', clean_str(lot_str)).upper()
    hasil = {"valid": False, "lot": lot, "pesan": "", "info": ""}
    if not lot:
        hasil["pesan"] = "No. Lot kosong."
        return hasil
    m = POLA_LOT_PRODUKSI.match(lot)
    if not m:
        if len(lot) != 9:
            hasil["pesan"] = f"`{lot}` harus 9 karakter (sekarang {len(lot)}). Contoh benar: `1A1201221`."
        elif lot[0] not in "123456":
            hasil["pesan"] = f"`{lot}`: digit ke-1 (No. Mesin) harus 1–6."
        elif lot[1] not in "ABCD":
            hasil["pesan"] = f"`{lot}`: karakter ke-2 (Grup) harus A, B, C, atau D."
        elif lot[2] not in "123":
            hasil["pesan"] = f"`{lot}`: digit ke-3 (Shift) harus 1, 2, atau 3."
        else:
            hasil["pesan"] = f"`{lot}`: 6 digit terakhir (tanggal DDMMYY) harus berupa angka."
        return hasil
    mesin, grup, shift, dd, mm, yy = m.groups()
    try:
        tgl_prod = datetime(2000 + int(yy), int(mm), int(dd)).date()
    except ValueError:
        hasil["pesan"] = f"`{lot}`: tanggal produksi `{dd}-{mm}-{yy}` tidak ada di kalender."
        return hasil
    if tgl_prod > get_waktu_jkt().date():
        hasil["pesan"] = f"`{lot}`: tanggal produksi {tgl_prod.strftime('%d-%m-%Y')} belum terjadi (masa depan)."
        return hasil
    romawi = {"1": "I", "2": "II", "3": "III"}[shift]
    hasil.update({
        "valid": True,
        "info": f"Mesin {mesin} • Grup {grup} • Shift {romawi} • Produksi {tgl_prod.strftime('%d-%m-%Y')}",
    })
    return hasil

def format_ringkas_luar_rak(catatan_str: str) -> str:
    entries = extract_tag_luar_rak(catatan_str)
    if not entries:
        return "-"
    return ", ".join(
        f"{e['qty']} {e['satuan']}" + (f" @{e['area']}" if e.get('area') else "") + (f" (Lot {e['lot']})" if e['lot'] != "-" else "")
        + (f" {_plot.tanda_qc_luar(e)}" if _plot.is_skip_luar(e) else (" ✅QC" if e.get("qc") else " ⏳QC"))
        for e in entries
    )

def clear_all_rak_caches():
    st.cache_data.clear()

@st.cache_data(ttl=300)
def load_data_from_supabase():
    try:
        semua_data = _cepat.muat_rak(supabase, NAMA_TABEL)
    except APIError as e:
        _err.catat("rx_2d.py · load_data_from_supabase", e)
        st.error(
            f"❌ **Gagal membaca tabel `{NAMA_TABEL}` di Supabase**\n\n"
            f"- **Code:** `{e.code}`\n"
            f"- **Message:** {e.message}\n"
            f"- **Hint:** {e.hint}"
        )
        st.stop()
    except Exception as e:
        _err.catat("rx_2d.py · load_data_from_supabase", e)
        st.error(f"❌ **Kesalahan koneksi Supabase:** {e}")
        st.stop()

    if not semua_data:
        return pd.DataFrame()

    df = pd.DataFrame(semua_data)

    col_mapping = {
        'kolom': 'Kolom',
        'baris': 'Baris',
        'pallet_ke': 'Pallet Ke',
        'palet_ke': 'Pallet Ke',
        'palet ke': 'Pallet Ke',
        'pallet ke': 'Pallet Ke',
        'part_number': 'Part Number',
        'nama_produk': 'Nama Produk',
        'nama_barang': 'Nama Barang',
        'lot_number': 'Lot Number',
        'keterangan': 'Keterangan',
        'catatan': 'Catatan',
        'approval_qc': 'Approval QC',
        'jadwal_kirim': 'Jadwal Kirim',
        'target_penerima': 'Target Penerima',
    }
    rename_dict = {
        c: col_mapping[c.strip().lower()]
        for c in df.columns
        if c.strip().lower() in col_mapping
    }
    df.rename(columns=rename_dict, inplace=True)

    for col in ['Baris', 'Pallet Ke']:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce').fillna(0).astype(int)

    if 'Kolom' in df.columns:
        df['Kolom'] = df['Kolom'].astype(str).str.strip().str.upper()
        df = df[df['Kolom'].isin(KOLOM_RACKING_AG)].copy()

    return df

@st.cache_data(ttl=3600)
def load_master_produk():
    try:
        try:
            df_master = pd.read_csv("Master_Produk.csv", sep=";", encoding='utf-8-sig')
        except Exception:
            df_master = pd.read_csv("Master_Produk.csv", sep=",", encoding='utf-8-sig')

        df_master.columns = df_master.columns.str.strip()
        if 'Part Number' in df_master.columns:
            df_master['Part Number Clean'] = df_master['Part Number'].apply(clean_str).str.upper()
        return df_master
    except Exception:
        return pd.DataFrame()

df_master_global = load_master_produk()
master_dict = {}
if not df_master_global.empty and 'Part Number Clean' in df_master_global.columns:
    kat_cols = [c for c in df_master_global.columns if any(k in c.lower() for k in ['kategori', 'jenis', 'group', 'tipe', 'nama'])]
    for _, row in df_master_global.iterrows():
        pn = row['Part Number Clean']
        ip = pd.to_numeric(row.get('Isi 1 Pallet (pcs)', 0), errors='coerce')
        pb = pd.to_numeric(row.get('Box / Pallet', 0), errors='coerce')
        ps = pd.to_numeric(row.get('Sac / Pallet', 0), errors='coerce')
        meta_text = " ".join([str(row.get(c, '')) for c in kat_cols if pd.notna(row.get(c, ''))]).upper()
        master_dict[pn] = {
            'ip': 0 if pd.isna(ip) else float(ip),
            'pb': 0 if pd.isna(pb) else float(pb),
            'ps': 0 if pd.isna(ps) else float(ps),
            'meta': meta_text
        }

# ==========================================================
# 4. HELPER PARSER, PALET CAMPUR 2 LOT, KONVERSI & LOG MUTASI
# ==========================================================
def extract_individual_lots(lot_str: str) -> list:
    """Memecah string Lot Number (termasuk palet gabungan 'LOT1 + LOT2') menjadi daftar lot bersih."""
    s = clean_str(lot_str)
    if not s or s.lower() in ["-", "0"]:
        return []
    parts = [p.strip() for p in s.split("+") if p.strip() and p.strip() not in ["-", "0"]]
    return parts

def parse_tag_campur_2_lot(catatan_str: str) -> list:
    """Mengekstrak komposisi [(lot_lama, qty_lama), (lot_baru, qty_baru)] dari tag `[CAMPUR 2 LOT: ...]`."""
    s = clean_str(catatan_str)
    if not s:
        return []
    # Format standar: [CAMPUR 2 LOT: A=x + B=y]; format lama hasil inbound: [CAMPUR 2 LOT: A=x | B=y]
    m = re.search(r'\[CAMPUR\s*2\s*LOT\s*:\s*([^\]]+)\]', s, flags=re.IGNORECASE)
    if not m:
        return []
    hasil = []
    for seg in re.split(r'\s*[|+]\s*', m.group(1)):
        if "=" in seg:
            lot_part, qty_part = seg.rsplit("=", 1)
            lot_c = clean_str(lot_part)
            if lot_c:
                hasil.append((lot_c, safe_int(qty_part, 0)))
    return hasil

def strip_tag_campur_2_lot(catatan_str: str) -> str:
    """Menghapus tag `[CAMPUR 2 LOT: ...]` dari teks catatan rak agar tidak tercampur dengan catatan peringatan lain."""
    s = clean_str(catatan_str)
    if not s:
        return ""
    cleaned = re.sub(r'\[CAMPUR 2 LOT:[^\]]+\]', '', s, flags=re.IGNORECASE)
    return re.sub(r'\s*\|\s*\|\s*', ' | ', cleaned).strip(" |").strip()

# ==========================================================
# ATURAN SISI AMBIL & REVERSAL AKURAT (SELARAS DENGAN WMS_CORE)
# ==========================================================
# Pallet Ke 1 = DEPAN (pintu keluar), Pallet Ke N = BELAKANG (pintu masuk).
# Lorong 1 jenis item wajib diambil dari DEPAN (FIFO). Lorong campur (>=2 Part Number) ditoleransi
# diambil dari sisi dengan penghalang paling sedikit (termasuk BELAKANG) selama masa transisi.
def tentukan_sisi_ambil(pallet_lorong: list, pallet_grup: list) -> dict:
    lorong = [(safe_int(p, 0), clean_str(pn).upper()) for p, pn in (pallet_lorong or []) if clean_str(pn)]
    grup = sorted(safe_int(p, 0) for p in (pallet_grup or []))
    if not grup:
        return {"sisi": "DEPAN", "terhalang": 0, "lorong_campur": False, "label": "DEPAN (Siap Ambil)"}
    set_grup = set(grup)
    min_g, max_g = grup[0], grup[-1]
    lorong_campur = len({pn for _, pn in lorong}) >= 2
    blok_depan = sum(1 for p, _ in lorong if p < min_g and p not in set_grup)
    blok_belakang = sum(1 for p, _ in lorong if p > max_g and p not in set_grup)
    if lorong_campur and blok_belakang < blok_depan:
        sisi, terhalang = "BELAKANG", blok_belakang
    else:
        sisi, terhalang = "DEPAN", blok_depan
    if sisi == "DEPAN":
        label = "DEPAN (Siap Ambil)" if terhalang == 0 else f"DEPAN — Terhalang {terhalang} Plt"
    else:
        label = "BELAKANG (Lorong Campur)" if terhalang == 0 else f"BELAKANG — Terhalang {terhalang} Plt (Lorong Campur)"
    return {"sisi": sisi, "terhalang": terhalang, "lorong_campur": lorong_campur, "label": label}


def sisi_masuk_dari_log(log_row: dict) -> str:
    """Sisi masuk transaksi inbound dari teks log ('Sisi: DEPAN (Push-Back)' / 'Sisi: Push-Back (Depan)')."""
    teks = f"{clean_str(log_row.get('Detail Sistem'))} | {clean_str(log_row.get('Keterangan'))}"
    m = re.search(r'Sisi:\s*([^|]+)', teks, flags=re.IGNORECASE)
    if m and ("PUSH" in m.group(1).upper() or m.group(1).strip().upper().startswith("DEPAN")):
        return "DEPAN"
    return "BELAKANG"


def sisi_ambil_dari_log(log_row: dict) -> str:
    """Sisi barang diambil pada transaksi outbound. Log lama (tanpa keterangan sisi) dulu dipotong dari BELAKANG."""
    teks = f"{clean_str(log_row.get('Detail Sistem'))} | {clean_str(log_row.get('Keterangan'))}"
    m = re.search(r'Sisi Ambil:\s*(DEPAN|BELAKANG)', teks, flags=re.IGNORECASE)
    return m.group(1).upper() if m else "BELAKANG"


def tarik_stok_reversal_inbound(baris_records: list, pn: str, lot: str, tarik_p: int, tarik_d: int,
                                tarik_e: int, sisi: str, unit_per_pallet: int = 0):
    """
    Menarik kembali stok hasil inbound yang salah dari 1 lorong.
    Pencocokan HANYA berdasarkan Part Number + Lot (tag bayangan & isi catatan diabaikan),
    palet ditarik dari sisi tempat ia masuk. Return (records_baru, pesan_error).
    """
    recs = copy.deepcopy(baris_records)
    pn_c, lot_c = clean_str(pn).upper(), clean_str(lot)
    dari_belakang = clean_str(sisi).upper() != "DEPAN"
    kandidat = sorted(
        [i for i, d in enumerate(recs)
         if clean_str(d.get('Part Number')).upper() == pn_c and clean_str(d.get('Lot Number')) == lot_c],
        key=lambda i: safe_float(recs[i].get('Pallet Ke'), 0.0),
        reverse=dari_belakang,
    )
    if not kandidat:
        return None, f"Stok Lot {lot_c} tidak ditemukan di lorong ini."

    def _is_frac(d):
        k = clean_str(d.get('Keterangan')).lower()
        return 'pecahan' in k or 'eceran' in k

    hapus = set()
    utuh_idx = [i for i in kandidat if not _is_frac(recs[i])]
    if len(utuh_idx) < tarik_p:
        return None, f"Palet utuh Lot {lot_c} tinggal {len(utuh_idx)}, kurang dari {tarik_p} yang akan ditarik."
    hapus.update(utuh_idx[:tarik_p])
    utuh_sisa = utuh_idx[tarik_p:]

    need_d, need_e = max(0, safe_int(tarik_d)), max(0, safe_int(tarik_e))
    for i in kandidat:
        if need_d <= 0 and need_e <= 0:
            break
        if i in hapus or not _is_frac(recs[i]):
            continue
        p_v, e_v = parse_keterangan(recs[i].get('Keterangan'))
        ambil_d, ambil_e = min(p_v, need_d), min(e_v, need_e)
        need_d -= ambil_d
        need_e -= ambil_e
        sisa_d, sisa_e = p_v - ambil_d, e_v - ambil_e
        if sisa_d <= 0 and sisa_e <= 0:
            hapus.add(i)
        else:
            recs[i]['Keterangan'] = format_keterangan(sisa_d, sisa_e)
    # Pecahan yang dulu tergabung menjadi palet penuh: bongkar 1 palet utuh
    if need_d > 0 and utuh_sisa and unit_per_pallet > need_d and need_e == 0:
        i_b = utuh_sisa[0]
        recs[i_b]['Keterangan'] = format_keterangan(unit_per_pallet - need_d, 0)
        need_d = 0
    if need_d > 0 or need_e > 0:
        return None, (f"Pecahan Lot {lot_c} di lorong ini tidak cukup untuk ditarik "
                      f"(kurang {need_d} dus/sak, {need_e} pcs).")

    hasil = [d for i, d in enumerate(recs) if i not in hapus]
    return sorted(hasil, key=lambda x: safe_float(x.get('Pallet Ke'), 0.0)), ""



def parse_porsi_lot_log(teks: str) -> list:
    """Membaca tag `[PORSI LOT: A=5 + B=5]` (porsi per lot yang benar-benar keluar) dari log mutasi."""
    m = re.search(r'\[PORSI\s*LOT\s*:\s*([^\]]+)\]', clean_str(teks), flags=re.IGNORECASE)
    if not m:
        return []
    hasil = []
    for seg in re.split(r'\s*[|+]\s*', m.group(1)):
        if "=" in seg:
            lot_part, qty_part = seg.rsplit("=", 1)
            if clean_str(lot_part):
                hasil.append((clean_str(lot_part), safe_int(qty_part, 0)))
    return hasil


def lot_tunggal_dari_porsi_log(log_row: dict) -> str:
    """Jika dari palet campur hanya 1 lot yang keluar, Reversal mengembalikan stok sebagai lot tunggal tersebut."""
    combined_txt = f"{clean_str(log_row.get('Detail Sistem'))} | {clean_str(log_row.get('Keterangan'))}"
    porsi_pairs = parse_porsi_lot_log(combined_txt)
    return porsi_pairs[0][0] if len(porsi_pairs) == 1 else ""


def reconstruct_tag_campur_from_log(log_row: dict) -> str:
    """Merekam ulang tag `[CAMPUR 2 LOT: ...]` dari log mutasi jika transaksi palet campur dibatalkan (Reversal)."""
    combined_txt = f"{clean_str(log_row.get('Detail Sistem'))} | {clean_str(log_row.get('Keterangan'))}"
    # Prioritas 1: porsi yang benar-benar keluar (tag [PORSI LOT: ...] dari LTOut/LTOut2)
    porsi_pairs = parse_porsi_lot_log(combined_txt)
    if len(porsi_pairs) == 2:
        (l1, q1), (l2, q2) = porsi_pairs
        return f"[CAMPUR 2 LOT: {l1}={q1} + {l2}={q2}]"
    if len(porsi_pairs) == 1:
        return ""
    existing_pairs = parse_tag_campur_2_lot(combined_txt)
    if len(existing_pairs) == 2:
        (l1, q1), (l2, q2) = existing_pairs
        return f"[CAMPUR 2 LOT: {l1}={q1} + {l2}={q2}]"
    m = re.search(
        r'Campur:\s*([^(\|]+?)\s*\((\d+)\s*(?:Dus|Sak|Box|Sac|Nictainer|Qty)\)\s*\+\s*([^(\|]+?)\s*\((\d+)\s*(?:Dus|Sak|Box|Sac|Nictainer|Qty)\)',
        combined_txt,
        flags=re.IGNORECASE,
    )
    if m:
        return f"[CAMPUR 2 LOT: {clean_str(m.group(1))}={safe_int(m.group(2))} + {clean_str(m.group(3))}={safe_int(m.group(4))}]"
    return ""

def _parse_single_lot_date(single_lot: str) -> datetime:
    cleaned = clean_str(single_lot)
    if len(cleaned) >= 6:
        date_str = cleaned[-6:]
        shift_char = cleaned[-7] if len(cleaned) >= 7 and cleaned[-7].isdigit() else '9'
        shift_num = int(shift_char)
        try:
            day = int(date_str[0:2])
            month = int(date_str[2:4])
            year = int('20' + date_str[4:6])
            return datetime(year, month, day, hour=shift_num)
        except Exception:
            return datetime(2099, 12, 31, hour=23)
    return datetime(2099, 12, 31, hour=23)

def parse_lot_date(lot_str):
    """Mengambil tanggal produksi tertua (FIFO) — mendukung lot tunggal maupun palet campur 'LOT1 + LOT2'."""
    parts = extract_individual_lots(lot_str)
    if not parts:
        return _parse_single_lot_date(lot_str)
    dates = [_parse_single_lot_date(p) for p in parts]
    return min(dates)

def format_lot_dates_display(lot_str: str) -> str:
    """Menampilkan tanggal produksi untuk kartu cetak (mendukung 1 lot maupun 2 lot dalam palet campur)."""
    parts = extract_individual_lots(lot_str)
    if not parts:
        dt = parse_lot_date(lot_str)
        return dt.strftime('%d-%m-%Y') if dt.year != 2099 else "-"
    formatted = []
    for p in parts:
        dt = _parse_single_lot_date(p)
        if dt.year != 2099:
            s_dt = dt.strftime('%d-%m-%Y')
            if s_dt not in formatted:
                formatted.append(s_dt)
    return " / ".join(formatted) if formatted else "-"

def format_compact_number(num):
    if num >= 1_000_000:
        return f"{num/1_000_000:.1f}M".replace('.0M', 'M')
    elif num >= 1_000:
        return f"{num/1_000:.1f}k".replace('.0k', 'k')
    return str(int(num))

def parse_keterangan_stok(row_ket):
    ket_str = str(row_ket).strip().lower()
    if not ket_str or ket_str in ['nan', 'none', '-', 'utuh', 'full']:
        return 1, 0, 0

    if 'pecahan' not in ket_str and 'eceran' not in ket_str and 'dus' not in ket_str and 'sak' not in ket_str and 'pcs' not in ket_str:
        return 1, 0, 0

    val_pecahan = 0
    val_eceran = 0

    mp = re.search(r'pecahan\s*:?\s*(\d+)', ket_str)
    if mp:
        val_pecahan += int(mp.group(1))
    else:
        mp_unit = re.search(r'(\d+)\s*(?:dus|box|sak|sac|impraboard|impra)', ket_str)
        if mp_unit:
            val_pecahan += int(mp_unit.group(1))

    me = re.search(r'eceran\s*:?\s*(\d+)', ket_str)
    if me:
        val_eceran += int(me.group(1))
    else:
        me_unit = re.search(r'(\d+)\s*pcs', ket_str)
        if me_unit:
            val_eceran += int(me_unit.group(1))

    if val_pecahan == 0 and val_eceran == 0 and 'pecahan' in ket_str:
        nums = re.findall(r'\d+', ket_str)
        if nums:
            val_pecahan += int(nums[0])

    return 0, val_pecahan, val_eceran

def hitung_pcs_baris(row_ket, part_num):
    pn = str(part_num).strip().upper()
    jml_utuh, val_pecahan, val_eceran = parse_keterangan_stok(row_ket)
    master_info = master_dict.get(pn, {'ip': 0, 'pb': 0, 'ps': 0})
    pss = master_info['pb'] if not _ak.is_satuan_sak(pn) else master_info['ps']
    return (jml_utuh * master_info['ip']) + (val_pecahan * pss) + val_eceran

def parse_keterangan(ket_str):
    s = clean_str(ket_str).lower()
    m_pec = re.search(r'pecahan:\s*(\d+)', s)
    m_ec = re.search(r'eceran:\s*(\d+)', s)
    return (int(m_pec.group(1)) if m_pec else 0, int(m_ec.group(1)) if m_ec else 0)

def format_keterangan(pecahan, eceran):
    parts = []
    if pecahan > 0:
        parts.append(f"Pecahan: {safe_int(pecahan)} qty")
    if eceran > 0:
        parts.append(f"Eceran: {safe_int(eceran)} pcs")
    return " | ".join(parts)

def get_satuan_kemasan(part_number):
    # Aturan tunggal di aturan_kemasan.py (D/G=dus, C=sak, A=nictainer, K=impraboard; varian "1P=xxB" ikut kode inti)
    return _ak.get_satuan_kemasan(part_number).lower()

def get_master_konversi(df_master, part_num):
    pn = clean_str(part_num).upper()
    if df_master.empty or 'Part Number Clean' not in df_master.columns or pn not in df_master['Part Number Clean'].values:
        return 0, 0
    m_row = df_master[df_master['Part Number Clean'] == pn].iloc[0]
    isi_pallet = safe_int(m_row.get('Isi 1 Pallet (pcs)'), 0)
    col_satuan = _ak.kolom_isi_satuan(pn)
    pcs_per_satuan = safe_int(m_row.get(col_satuan), 0)
    return isi_pallet, pcs_per_satuan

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
    selisih_pcs = total_pcs_plot - kebutuhan_pcs

    return {
        "palet_utuh": int(palet_utuh),
        "dus_sak": int(dus_sak),
        "total_pcs_plot": int(total_pcs_plot),
        "selisih_pcs": int(selisih_pcs),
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

def hitung_ringkasan_stok_lot(records_list, df_master):
    summary = {}
    for d in records_list:
        pn = clean_str(d.get('Part Number')).upper()
        if not pn:
            continue
        lot = clean_str(d.get('Lot Number')) or "-"
        nama = clean_str(d.get('Nama Produk'))
        key = (pn, lot)
        if key not in summary:
            summary[key] = {'nama': nama, 'utuh': 0, 'dus': 0, 'pcs_ec': 0, 'tot_pcs': 0}
        elif nama and not summary[key]['nama']:
            summary[key]['nama'] = nama

        ket = clean_str(d.get('Keterangan')).lower()
        if 'pecahan' in ket or 'eceran' in ket:
            p_val, e_val = parse_keterangan(ket)
            summary[key]['dus'] += p_val
            summary[key]['pcs_ec'] += e_val
        else:
            summary[key]['utuh'] += 1

    for (pn, _), vals in summary.items():
        isi_p, pcs_s = get_master_konversi(df_master, pn)
        if isi_p > 0:
            vals['tot_pcs'] = (vals['utuh'] * isi_p) + (vals['dus'] * pcs_s) + vals['pcs_ec']
        else:
            vals['tot_pcs'] = vals['pcs_ec']
    return summary

def make_g_key(lot, prod, cat, jk="", tp=""):
    return f"{clean_str(lot)}_{clean_str(prod)}_{clean_str(cat)}_{clean_str(jk)}_{clean_str(tp)}"

def match_g_key(d, target_key):
    return make_g_key(
        d.get('Lot Number'), d.get('Nama Produk'), d.get('Catatan'),
        d.get('Jadwal Kirim'), d.get('Target Penerima')
    ) == target_key

def apply_slot_reduction(records_list, baris_num, g_key, sisa_utuh, sisa_dus, sisa_pcs, catatan_tambahan=""):
    df_lot = pd.DataFrame([
        d for d in records_list
        if match_g_key(d, g_key) and is_same_baris(d, baris_num) and is_valid_item(d)
    ])
    if df_lot.empty:
        return None, "empty"

    df_lot['Pallet Ke'] = pd.to_numeric(df_lot['Pallet Ke'], errors='coerce').fillna(0)
    df_lot = df_lot.sort_values('Pallet Ke', ascending=False)

    slot_tambahan = 1 if (sisa_dus > 0 or sisa_pcs > 0) else 0
    total_slot_sisa = sisa_utuh + slot_tambahan
    if total_slot_sisa > len(df_lot):
        return None, f"over:{len(df_lot)}"

    out_qty = len(df_lot) - total_slot_sisa
    pallets_to_remove = df_lot['Pallet Ke'].head(out_qty).tolist() if out_qty > 0 else []
    sisa_pallets = df_lot[~df_lot['Pallet Ke'].isin(pallets_to_remove)]
    max_sisa_pallet = sisa_pallets['Pallet Ke'].max() if not sisa_pallets.empty else None

    updated_records = []
    for orig_d in records_list:
        d = copy.deepcopy(orig_d)
        if match_g_key(d, g_key) and is_same_baris(d, baris_num):
            p_val = safe_float(d.get('Pallet Ke'), 0.0)
            if p_val in pallets_to_remove:
                continue

            c_lama = clean_str(d.get('Catatan'))
            if catatan_tambahan and catatan_tambahan not in c_lama:
                d['Catatan'] = f"{c_lama} | {catatan_tambahan}".strip(' |')
            else:
                d['Catatan'] = c_lama

            if max_sisa_pallet is not None and p_val == max_sisa_pallet:
                d['Keterangan'] = format_keterangan(sisa_dus, sisa_pcs)
            else:
                ket_lama = clean_str(d.get('Keterangan'))
                if 'Pecahan' in ket_lama or 'Eceran' in ket_lama:
                    d['Keterangan'] = ""
        updated_records.append(d)

    return updated_records, ""

def get_max_slot(kolom_id, baris_num, records_baris, extra_part=""):
    if kolom_id == 'S':
        return 999
    valid_parts = [clean_str(d.get('Part Number')).upper() for d in records_baris if is_valid_item(d)]
    if clean_str(extra_part):
        valid_parts.append(clean_str(extra_part).upper())
    is_all_box = bool(valid_parts) and all(_ak.is_kapasitas_dus(pn) for pn in valid_parts)
    if is_all_box:
        return 32 if baris_num <= 16 else 46
    return 31 if baris_num <= 16 else 44

def update_bayangan_baris(records_baris, kolom_id, baris_num):
    max_slot = get_max_slot(kolom_id, baris_num, records_baris)
    result = []
    for idx, orig_item in enumerate(records_baris, start=1):
        item = copy.deepcopy(orig_item)
        item['Pallet Ke'] = float(idx)
        item['Keterangan'] = clean_str(item.get('Keterangan'))
        item['Approval QC'] = clean_str(item.get('Approval QC'))
        item['Jadwal Kirim'] = clean_str(item.get('Jadwal Kirim'))
        item['Target Penerima'] = clean_str(item.get('Target Penerima'))
        cat_lama = clean_str(item.get('Catatan'))
        if idx > max_slot and 'BAYANGAN' not in cat_lama.upper():
            item['Catatan'] = f"[BAYANGAN - OVERCAPACITY] {cat_lama}".strip()
        elif idx <= max_slot and 'BAYANGAN' in cat_lama.upper():
            item['Catatan'] = cat_lama.replace("[BAYANGAN - OVERCAPACITY]", "").strip()
        else:
            item['Catatan'] = cat_lama
        result.append(item)
    return result

def hitung_ulang_pcs_log(df_log, df_master):
    if df_log.empty:
        return df_log

    pcs_recalc_list = []
    selisih_info_list = []

    for _, row in df_log.iterrows():
        pn = clean_str(row.get('Part Number')).upper()
        m_pallet = safe_float(row.get('Mutasi Pallet'), 0.0)
        m_pecahan = safe_float(row.get('Mutasi Pecahan (Dus/Sak)'), 0.0)
        m_eceran_lama = safe_float(row.get('Mutasi Eceran (Pcs)'), 0.0)

        isi_pallet, pcs_per_satuan = get_master_konversi(df_master, pn)

        if isi_pallet > 0 and (m_pallet != 0 or m_pecahan != 0):
            pcs_baru = int(round((m_pallet * isi_pallet) + (m_pecahan * pcs_per_satuan)))
            pcs_recalc_list.append(pcs_baru)

            if m_eceran_lama > 0 and int(round(m_eceran_lama)) != pcs_baru:
                selisih_info_list.append(f"Master Baru (Lama: {int(round(m_eceran_lama)):,})")
            else:
                selisih_info_list.append("Sesuai Master")
        else:
            pcs_recalc_list.append(int(round(m_eceran_lama)))
            selisih_info_list.append("Eceran / Non-Master")

    df_log['Total Pcs (Master Terbaru)'] = pcs_recalc_list
    df_log['Status Konversi'] = selisih_info_list
    return df_log

def tentukan_arus_log(jenis_transaksi):
    jt = clean_str(jenis_transaksi).upper()
    # Reversal inbound = stok DITARIK keluar (dicek paling awal: teksnya juga mengandung kata "INBOUND")
    if "REVERSAL INBOUND" in jt:
        return "KELUAR"
    # Jadwal PPIC hanyalah rencana (belum ada barang bergerak). Jangan dicatat sebagai KELUAR,
    # karena laporan_pengiriman membaca semua arus KELUAR sebagai pengiriman yang sudah terjadi.
    if "JADWAL" in jt:
        return "KOREKSI"
    if "REVERSAL OUTBOUND" in jt or "INBOUND" in jt or "RESTORE" in jt or "MASUK (KOREKSI)" in jt:
        return "MASUK"
    if "REVERSAL INBOUND" in jt or "OUTBOUND" in jt or "WIP" in jt or "STAGING" in jt or "KELUAR (KOREKSI)" in jt:
        return "KELUAR"
    if "RELOKASI" in jt:
        return "PINDAH"
    return "KOREKSI"

def catat_log_mutasi(
    jenis, kolom, baris, produk, part_num, no_lot,
    pallet_utuh, pecahan, eceran, keterangan="",
    tujuan_kategori="", detail_sistem="", total_pcs=None
):
    b_str = clean_str(baris)
    bar_int = safe_int(b_str, 0)
    if bar_int > 0:
        lok_str = f"{clean_str(kolom)}-{bar_int}"
    elif b_str and b_str.upper() not in ["ALL", "NONE", "PLOT", "JADWAL"]:
        lok_str = b_str
    else:
        lok_str = clean_str(kolom)

    tujuan_clean = clean_str(tujuan_kategori) or clean_str(keterangan)
    detail_clean = clean_str(detail_sistem)
    ket_gabungan = f"{tujuan_clean} | {detail_clean}".strip(" |") if detail_clean else tujuan_clean

    ec_int = safe_int(eceran, 0)
    tot_pcs_int = safe_int(total_pcs, ec_int) if total_pcs is not None else ec_int

    row_insert = {
        "waktu_transaksi": datetime.now(timezone.utc).isoformat(),
        "arus": tentukan_arus_log(jenis),
        "jenis_transaksi": clean_str(jenis),
        "lokasi_rak": lok_str,
        "kolom": clean_str(kolom),
        "baris": bar_int,
        "part_number": clean_str(part_num),
        "nama_produk": clean_str(produk),
        "lot_number": clean_str(no_lot) or "-",
        "mutasi_pallet": safe_int(pallet_utuh, 0),
        "mutasi_pecahan": safe_int(pecahan, 0),
        "mutasi_eceran": ec_int,
        "total_pcs": tot_pcs_int,
        "tujuan_kategori": tujuan_clean,
        "detail_sistem": detail_clean,
        "operator": "Admin",
        "keterangan": ket_gabungan,
    }
    try:
        res_ins = supabase.table(TBL_LOG_MUTASI).insert(row_insert).execute()
        id_baru = (res_ins.data or [{}])[0].get('id') if isinstance(res_ins.data, list) else None
        if id_baru is not None:
            st.session_state.setdefault('_log_ids_aksi', []).append(id_baru)
    except Exception as e:
        _err.catat("rx_2d.py · catat_log_mutasi", e)
        st.toast(f"⚠️ Peringatan: Gagal mencatat log mutasi ({e})", icon="⚠️")


# ==========================================================
# UNDO PER LORONG + PENANDAAN LOG (lihat koreksi_transaksi.py)
# ==========================================================
def _tanda_undo_aksi():
    snap = st.session_state.get('undo_dict') or {}
    return (id(snap), clean_str(st.session_state.get('action_msg')), tuple(sorted((k, len(v)) for k, v in snap.items())))


def _ikat_undo_aksi():
    """Dipanggil sekali setelah aksi tersimpan: catat lorong yang diubah aksi ini + log yang ditulisnya."""
    snap = st.session_state.get('undo_dict') or {}
    sesudah = {}
    for kol in snap:
        try:
            sesudah[kol] = load_kolom_from_supabase(kol)
        except Exception:
            sesudah[kol] = []
    lorong_aksi = kt.hitung_lorong_berubah(snap, sesudah)
    ditulis = st.session_state.pop('_lorong_ditulis', None)
    if ditulis:  # lorong yang diubah operator lain pada saat bersamaan tidak ikut di-undo
        lorong_aksi = {k: {b: i for b, i in inf.items() if f"{k}-{safe_int(b)}" in ditulis} for k, inf in lorong_aksi.items()}
        lorong_aksi = {k: inf for k, inf in lorong_aksi.items() if inf}
    st.session_state['undo_meta'] = {
        'tanda': _tanda_undo_aksi(),
        'lorong': lorong_aksi,
        'log_ids': list(st.session_state.get('_log_ids_aksi') or []),
        'extra': st.session_state.pop('undo_extra_pending', None) or {},
    }
    st.session_state['_log_ids_aksi'] = []


def _jalankan_undo_aksi():
    """Return (berhasil, pesan). Lorong dipulihkan hanya bila belum diubah transaksi lain sejak aksi disimpan."""
    meta = st.session_state.get('undo_meta') or {}
    lorong = meta.get('lorong') or {}
    rencana, konflik = {}, []
    for kol, info in lorong.items():
        fresh = load_kolom_from_supabase(kol)
        ver = st.session_state['kolom_versions'].get(kol)
        baru, berubah = kt.susun_kolom_undo(fresh, info)
        if berubah:
            konflik.extend(f"{kol}-{b}" for b in berubah)
        else:
            rencana[kol] = (baru, ver)
    if konflik:
        return False, (
            f"UNDO tidak dijalankan: lorong **{', '.join(konflik)}** sudah berubah oleh transaksi lain setelah aksi ini. "
            "Tidak ada data yang diubah. Batalkan lewat **Reversal** (Laporan Mutasi) atau menu **Koreksi**."
        )
    simpan_beberapa_kolom([(kol, baru, ver) for kol, (baru, ver) in rencana.items()])
    extra = meta.get('extra') or {}
    try:
        if extra.get('lepas_tanda_reversal') is not None:
            kt.lepas_tanda_direversal(supabase, TBL_LOG_MUTASI, extra['lepas_tanda_reversal'])
        if extra.get('jadwal_snapshot'):
            kt.pulihkan_jadwal(supabase, TBL_JADWAL_PENGIRIMAN, extra['jadwal_snapshot'])
    except Exception as e_x:
        _err.catat("rx_2d.py · _jalankan_undo_aksi", e_x)
        st.toast(f"⚠️ Sebagian data pendukung gagal dipulihkan: {e_x}", icon="⚠️")
    lorong_set = {f"{k}-{b}" for k, inf in lorong.items() for b in inf}
    try:
        kt.tandai_log_dibatalkan(supabase, TBL_LOG_MUTASI, meta.get('log_ids'), lorong_set)
    except Exception as e_l:
        _err.catat("rx_2d.py · _jalankan_undo_aksi", e_l)
        st.toast(f"⚠️ Log transaksi gagal ditandai batal: {e_l}", icon="⚠️")
    return True, ", ".join(sorted(lorong_set)) or "-"

@st.cache_data(ttl=30, show_spinner=False)
def daftar_hold_aktif_rx() -> list:
    return _hold.muat_hold_aktif(supabase)


def hitung_ringkasan_stok_bebas_item(df_rak: pd.DataFrame, part_num: str, isi_pallet: int, pcs_satuan: int) -> dict:
    """Menghitung stok bebas serta stok yang sudah di-release RQC secara read-only."""
    pn = clean_str(part_num).upper()
    if df_rak.empty or 'Part Number' not in df_rak.columns:
        return {"bebas_p": 0, "bebas_d": 0, "bebas_pcs": 0, "released_p": 0, "released_d": 0, "terkunci_p": 0, "terkunci_d": 0}

    sub = df_rak[
        (df_rak['Kolom'].isin(KOLOM_RACKING_AG)) &
        (df_rak['Part Number'].astype(str).str.strip().str.upper() == pn)
    ].copy()
    if sub.empty:
        return {"bebas_p": 0, "bebas_d": 0, "bebas_pcs": 0, "released_p": 0, "released_d": 0, "terkunci_p": 0, "terkunci_d": 0}

    jk_s = sub['Jadwal Kirim'].apply(clean_str) if 'Jadwal Kirim' in sub.columns else pd.Series("", index=sub.index)
    tp_s = sub['Target Penerima'].apply(clean_str) if 'Target Penerima' in sub.columns else pd.Series("", index=sub.index)
    app_s = sub['Approval QC'].apply(clean_str).str.upper() if 'Approval QC' in sub.columns else pd.Series("", index=sub.index)
    is_free = (jk_s == "") & (tp_s == "")

    bebas_p, bebas_d, bebas_ec = 0, 0, 0
    released_p, released_d = 0, 0
    hold_p, hold_d = 0, 0
    kunci_hold_rx = _hold.kunci_hold(daftar_hold_aktif_rx())
    for idx_r, r in sub[is_free].iterrows():
        u, p, e = parse_keterangan_stok(r.get('Keterangan', ''))
        if _hold.lot_dihold(pn, r.get('Lot Number', ''), kunci_hold_rx):
            # Lot HOLD tidak dihitung sebagai stok yang bisa dijadwalkan
            hold_p += u
            hold_d += p
            continue
        bebas_p += u
        bebas_d += p
        bebas_ec += e
        if app_s.loc[idx_r].startswith("RELEASED QC"):
            released_p += u
            released_d += p

    terkunci_p, terkunci_d = 0, 0
    for _, r in sub[~is_free].iterrows():
        u, p, _ = parse_keterangan_stok(r.get('Keterangan', ''))
        terkunci_p += u
        terkunci_d += p

    bebas_pcs = (bebas_p * isi_pallet) + (bebas_d * pcs_satuan) + bebas_ec if isi_pallet > 0 else bebas_ec
    return {
        "bebas_p": int(bebas_p),
        "bebas_d": int(bebas_d),
        "bebas_pcs": int(bebas_pcs),
        "released_p": int(released_p),
        "released_d": int(released_d),
        "terkunci_p": int(terkunci_p),
        "terkunci_d": int(terkunci_d),
        "hold_p": int(hold_p),
        "hold_d": int(hold_d),
    }

# ----------------------------------------------------------
# TEMPEL JADWAL DARI SHEET CSD (banyak item & customer sekaligus)
# Kolom yang dipakai: Pelanggan | Spesifikasi Produk | Spesifikasi 1 (ml) | Spesifikasi 2 (gr) | Quantity (pcs)
# Kolom lain (antrian, jam, ekspedisi, kode) diabaikan.
# ----------------------------------------------------------
TBL_ALIAS_CSD = 'alias_produk_csd'
_POLA_GR = re.compile(r'^\d+(?:[.,]\d+)?\s*gr?$', re.IGNORECASE)
_POLA_ML = re.compile(r'^\d+(?:[.,]\d+)?\s*ml$', re.IGNORECASE)
_KATA_ABAI_CSD = {"new", "dia", "mm", "sisa", "space", "the", "dan", "and", "amdk", "sak", "box", "dus",
                  "all", "stok", "stock", "semua"}
_JENIS_CSD = ("cup", "preform", "cap", "botol", "bottle", "galon", "tutup")
_SINONIM_JENIS_CSD = {"botol": "bottle"}


def _angka_satuan(teks: str, satuan: str):
    m = re.search(r'(\d+(?:[.,]\d+)?)\s*' + satuan + r'\b', clean_str(teks).lower())
    return float(m.group(1).replace(',', '.')) if m else None


def _qty_csd(teks: str):
    """'569.100' / '569,100' / '9600' -> int pcs (None bila bukan angka)."""
    s = re.sub(r'[.,\s]', '', clean_str(teks))
    return int(s) if s.isdigit() and int(s) > 0 else None


def urai_jadwal_csd(teks: str) -> list:
    """
    Mengurai blok yang di-copy dari sheet CSD (tab-separated).
    Patokan tiap baris produk = sel gram (Spesifikasi 2); sel di kirinya Spesifikasi 1, Spesifikasi Produk, Pelanggan,
    dan sel di kanannya Quantity. Pelanggan kosong = ikut baris di atasnya. Baris tanpa gram = catatan item di atasnya.
    """
    hasil, cust_terakhir = [], ""
    for baris in clean_str(teks).replace('\r', '').split('\n'):
        sel = [clean_str(x).strip('"').strip() for x in baris.split('\t')]
        if not any(sel):
            continue
        idx = next((i for i, v in enumerate(sel) if _POLA_GR.match(v)), None)
        if idx is None:
            idx_ml = next((i for i, v in enumerate(sel) if _POLA_ML.match(v)), None)
            idx = idx_ml + 1 if idx_ml is not None else None
        if idx is None or idx < 1:
            isi = " ".join(v for v in sel if v)
            if hasil and isi and not re.search(r'pelanggan|spesifikasi|quantity', isi, re.IGNORECASE):
                hasil[-1]["catatan"] = (hasil[-1]["catatan"] + "; " + isi).strip("; ")
            continue
        gr = sel[idx]
        ml = sel[idx - 1] if idx >= 1 else ""
        produk = sel[idx - 2] if idx >= 2 else ""
        cust = sel[idx - 3] if idx >= 3 else ""
        qty = next((q for q in (_qty_csd(v) for v in sel[idx + 1: idx + 4]) if q), None)
        mode = _plot.deteksi_mode(" ".join(sel))
        if not produk or not (qty or mode):
            continue
        if cust:
            cust_terakhir = cust
        hasil.append({"customer": cust or cust_terakhir, "produk": produk, "ml": ml, "gr": gr, "pcs": qty or 0,
                      "catatan": "", "mode": mode, "nama_ditulis": bool(cust)})
    for h in hasil:  # "sisa space" / "all stok" bisa juga ditulis di baris catatan di bawah item
        h["mode"] = h["mode"] or _plot.deteksi_mode(h["catatan"])
    return nomori_truk_csd(hasil)


def nomori_truk_csd(baris: list) -> list:
    """
    Customer yang muncul lagi dengan produk yang sama = truk berikutnya di hari itu -> "CS2 Sukabumi 1", "CS2 Sukabumi 2", ...
    1 nama = 1 pengiriman = 1 set COA. Baris tanpa nama customer selalu ikut truk di atasnya.
    """
    truk, isi = {}, {}
    for b in baris:
        c = re.sub(r'\s+', ' ', b["customer"]).strip()
        item = kunci_alias_csd(_plot.tanpa_kata_mode(b["produk"]), b["ml"], b["gr"])
        if c.upper() not in truk or (b.pop("nama_ditulis", False) and item in isi[c.upper()]):
            truk[c.upper()] = truk.get(c.upper(), 0) + 1
            isi[c.upper()] = set()
        isi[c.upper()].add(item)
        b["customer"], b["truk"] = c, truk[c.upper()]
    for b in baris:
        b.pop("nama_ditulis", None)
        b["jml_truk"] = truk[b["customer"].upper()]
        if b["jml_truk"] > 1:
            b["customer"] = f"{b['customer']} {b['truk']}"
    return baris


def kunci_alias_csd(produk: str, ml: str, gr: str) -> str:
    return re.sub(r'[^a-z0-9.]', '', f"{produk}{ml}{gr}".lower().replace(',', '.'))


def kandidat_pn_csd(produk: str, ml: str, gr: str, master_list: list) -> list:
    """Urutan kandidat [(skor, pn, nama)] dari Master_Produk berdasarkan ml, gram, jenis & kata kunci."""
    teks = f"{produk} {ml} {gr}"
    v_ml, v_gr = _angka_satuan(teks, "ml"), _angka_satuan(teks, "gr")
    low = clean_str(produk).lower()
    jenis = next((j for j in _JENIS_CSD if j in low), "")
    kata = [w for w in re.findall(r'[a-z]+', low) if len(w) >= 3 and w not in _KATA_ABAI_CSD and w != jenis]
    jenis = _SINONIM_JENIS_CSD.get(jenis, jenis)
    # Kode varian seperti T140 / T120 / T95 (tinggi/tipe) membedakan PN dengan ml & gram yang sama
    kode_t = set(re.findall(r'\bt\s?(\d{2,3})\b', low))
    pakai_sak = bool(re.search(r'\bsak\b', low))
    pakai_box = bool(re.search(r'\b(box|dus)\b', low))
    out = []
    for pn, nama in master_list:
        nm = clean_str(nama).lower()
        if jenis and jenis not in nm:
            continue
        m_ml, m_gr = _angka_satuan(nm, "ml"), _angka_satuan(nm, "gr")
        if v_ml is not None and (m_ml is None or abs(m_ml - v_ml) > 0.01):
            continue
        if v_gr is not None and (m_gr is None or abs(m_gr - v_gr) > 0.001):
            continue
        rapat = re.sub(r'[^a-z]', '', nm)
        skor = 0.0
        for w in kata:
            if w in rapat:
                skor += 1.0
            elif len(w) >= 5:
                # Ejaan CSD sering beda (okkyjellimax vs OKKY JELLY MAXX, blackcurant vs BLACKCURRANT)
                mirip = max((difflib.SequenceMatcher(None, w, rapat[i:i + len(w)]).ratio()
                             for i in range(0, max(1, len(rapat) - len(w) + 1))), default=0)
                if mirip >= 0.8:
                    skor += mirip
        skor -= 0.01 * len(nm)  # seri -> pilih nama paling ringkas (tanpa varian tambahan)
        kode_nm = set(re.findall(r'\bt\s?(\d{2,3})\b', nm))
        if kode_t and (kode_t & kode_nm):
            skor += 2
        elif kode_t and kode_nm:
            continue  # kode berbeda (mis. T140 vs T120) -> pasti bukan
        elif kode_nm and not kode_t:
            skor -= 1  # CSD tanpa kode -> utamakan varian standar
        if " 1p=" in f" {nm}":
            skor -= 0.5
        if _ak.huruf_kemasan(pn) == "L":
            skor += 0.6  # botol pengemasan otomatis (dipakai); akhiran E = manual, tidak dipakai lagi
        if pakai_sak and pn.endswith("C"):
            skor += 1
        if pakai_box and pn.endswith("D"):
            skor += 1
        out.append((skor, pn, nama))
    out.sort(key=lambda x: (-x[0], x[1]))
    return out


@st.cache_data(ttl=300)
def load_alias_csd():
    """{kunci: part_number}; None bila tabel belum dibuat."""
    try:
        res = supabase.table(TBL_ALIAS_CSD).select("kunci,part_number").limit(5000).execute()
        return {clean_str(r.get("kunci")): clean_str(r.get("part_number")).upper() for r in (res.data or [])}
    except Exception:
        return None


def simpan_alias_csd(pasangan: dict, contoh: dict):
    if not pasangan:
        return
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        supabase.table(TBL_ALIAS_CSD).upsert(
            [{"kunci": k, "part_number": v, "teks_contoh": contoh.get(k, ""), "updated_at": now_iso} for k, v in pasangan.items()],
            on_conflict="kunci",
        ).execute()
        load_alias_csd.clear()
    except Exception as e:
        _err.catat("rx_2d.py · simpan_alias_csd", e)
        st.toast(f"⚠️ Kamus pencocokan belum tersimpan ({e})", icon="⚠️")



# ----------------------------------------------------------
# PIVOT JADWAL + GAMBAR PLOT RENCANA (untuk dibagikan Admin ke grup sebelum approval QC)
# ----------------------------------------------------------
LABEL_STATUS_JADWAL = {
    "PLOTTED": "⏳ Menunggu QC",
    "QC_APPROVED": "✅ Approved QC",
    "COMPLETED": "🚚 Selesai",
    "IN_STAGING": "📦 Staging",
    "PARTIAL_OUTBOUND": "🚚 Dimuat sebagian",
}


def _tgl_kirim_key(jk: str):
    try:
        return datetime.strptime(clean_str(jk), "%d-%m-%Y")
    except ValueError:
        return datetime.max


def _baris_jadwal_tanggal(df_jadwal: pd.DataFrame, jk: str) -> pd.DataFrame:
    sub = df_jadwal[(df_jadwal["Jadwal Kirim"] == jk) & (~df_jadwal["Status"].str.upper().isin(["CANCELLED", "BATAL"]))].copy()
    if sub.empty:
        return sub
    urut_cust = {}
    for _, r in sub.sort_values("id").iterrows():
        urut_cust.setdefault(clean_str(r["Target Penerima"]).upper(), len(urut_cust))
    sub["_urut_cust"] = sub["Target Penerima"].apply(lambda c: urut_cust.get(clean_str(c).upper(), 999))
    return sub.sort_values(["_urut_cust", "id"])


def _info_baris_jadwal(r, df_m) -> dict:
    pn = clean_str(r.get("Part Number")).upper()
    ip, ps = get_master_konversi(df_m, pn)
    upp = int(round(ip / ps)) if ip > 0 and ps > 0 else 0
    sat = get_satuan_kemasan(pn)
    luar = _plot.baca_tag_luar_rak(r.get("Catatan", ""))
    luar_unit = sum(e["qty"] for e in luar)
    tgt_u = safe_int(r.get("Qty_Pallet"), 0) * upp + safe_int(r.get("Qty_Pecahan"), 0)
    real_u = safe_int(r.get("Realisasi_Pallet"), 0) * upp + safe_int(r.get("Realisasi_Pecahan"), 0)
    order_pcs = safe_int(r.get("Qty_Pcs"), 0) + luar_unit * ps
    mode = _plot.baca_mode(r.get("Catatan", ""))
    if mode and clean_str(r.get("Status")).upper() == "COMPLETED":
        tgt_u = min(tgt_u, real_u)  # truk penuh: sisa perkiraan hangus
    return {"mode": mode, "pn": pn, "upp": upp, "ps": ps, "sat": sat, "luar": luar, "luar_unit": luar_unit,
            "tgt_u": tgt_u, "real_u": real_u, "sisa_u": max(0, tgt_u - real_u), "order_pcs": order_pcs}


def _fmt_unit(unit: int, upp: int, sat: str) -> str:
    if unit <= 0:
        return "-"
    return _plot.fmt_qty(unit // upp, unit % upp, sat) if upp > 0 else _plot.fmt_qty(0, unit, sat)


def render_pivot_jadwal(df_jadwal: pd.DataFrame, jk: str, df_m: pd.DataFrame):
    sub = _baris_jadwal_tanggal(df_jadwal, jk)
    if sub.empty:
        st.info("Belum ada jadwal di tanggal ini.")
        return
    th = "border:1px solid #999;padding:6px 8px;background:#FFC000;text-align:center;"
    td = "border:1px solid #bbb;padding:5px 8px;"
    baris_html, total_pcs = [], 0
    for cust, g in sub.groupby("_urut_cust", sort=True):
        rows = g.to_dict("records")
        infos = [_info_baris_jadwal(r, df_m) for r in rows]
        tot_c = sum(i["order_pcs"] for i in infos)
        total_pcs += tot_c
        for j, (r, inf) in enumerate(zip(rows, infos)):
            luar_txt = ", ".join(
                f"{e['qty']} {_plot.satuan_label(e['satuan'])}" + (f" @{e['area']}" if e["area"] else "") + f" {_plot.tanda_qc_luar(e)}"
                for e in inf["luar"]
            ) or "-"
            status = LABEL_STATUS_JADWAL.get(clean_str(r.get("Status")).upper(), clean_str(r.get("Status")))
            sel_cust = ""
            if j == 0:
                sel_cust = (f"<td rowspan='{len(rows)}' style='{td}font-weight:700;vertical-align:top;background:#FFF2CC;'>"
                            f"{html.escape(clean_str(r.get('Target Penerima')))}<br>"
                            f"<span style='font-weight:400;font-size:12px'>{_plot.fmt_pcs(tot_c)} pcs</span></td>")
            baris_html.append(
                f"<tr>{sel_cust}"
                f"<td style='{td}'>{html.escape(clean_str(r.get('Nama Produk')) or inf['pn'])}"
                + (f" <b style='background:#FCE4D6;padding:1px 6px;border-radius:4px'>🚚 {_plot.LABEL_MODE[inf['mode']]}</b>" if inf["mode"] else "")
                + f"</td><td style='{td}text-align:right'>{'± ' if inf['mode'] else ''}{_plot.fmt_pcs(inf['order_pcs'])}</td>"
                f"<td style='{td}text-align:center'>{_fmt_unit(inf['tgt_u'], inf['upp'], inf['sat'])}</td>"
                f"<td style='{td}text-align:center'>{html.escape(luar_txt)}</td>"
                f"<td style='{td}text-align:center'>{_fmt_unit(inf['real_u'], inf['upp'], inf['sat'])}</td>"
                f"<td style='{td}text-align:center'>{_fmt_unit(inf['sisa_u'], inf['upp'], inf['sat'])}</td>"
                f"<td style='{td}text-align:center'>{status}</td></tr>"
            )
    kepala = "".join(f"<th style='{th}'>{h}</th>" for h in
                     ["Customer", "Produk", "Order (pcs)", "Dari Rak", "Luar Rak", "Sudah Muat", "Sisa Rak", "Status"])
    st.markdown(
        f"<div style='overflow-x:auto'><table style='border-collapse:collapse;font-size:14px;width:100%'>"
        f"<tr>{kepala}</tr>{''.join(baris_html)}"
        f"<tr><td colspan='2' style='{td}font-weight:700;text-align:right;background:#FFF2CC'>TOTAL {html.escape(jk)}</td>"
        f"<td style='{td}font-weight:700;text-align:right;background:#FFF2CC'>{_plot.fmt_pcs(total_pcs)}</td>"
        f"<td colspan='5' style='{td}background:#FFF2CC'></td></tr></table></div>",
        unsafe_allow_html=True,
    )
    st.caption("⏳ = luar rak belum di-approve QC · ✅ = sudah di-approve QC.")


def susun_blok_plot_rencana(df_jadwal: pd.DataFrame, jk: str, df_rak: pd.DataFrame, df_m: pd.DataFrame, cadangan: int = 2) -> list:
    sub = _baris_jadwal_tanggal(df_jadwal, jk)
    sub = sub[~sub["Status"].str.upper().isin(["COMPLETED"])] if not sub.empty else sub
    if sub.empty:
        return []
    records = df_rak.to_dict("records") if not df_rak.empty else []
    kunci_hold = _hold.kunci_hold(daftar_hold_aktif_rx())
    sisa_per_pn, warna_pn, blok = {}, {}, []

    baris_urut = sorted(sub.to_dict("records"), key=lambda x: bool(_plot.baca_mode(x.get("Catatan"))))
    for r in baris_urut:
        inf = _info_baris_jadwal(r, df_m)
        pn = inf["pn"]
        warna_pn.setdefault(pn, len(warna_pn))
        cust = clean_str(r.get("Target Penerima"))
        if pn not in sisa_per_pn:
            def _boleh(row, _pn=pn):
                return (clean_str(row.get("Jadwal Kirim")) == "" and clean_str(row.get("Target Penerima")) == ""
                        and not _hold.lot_dihold(_pn, row.get("Lot Number", ""), kunci_hold))
            stok = _plot.stok_rak_item(records, pn, inf["upp"], boleh=_boleh)
            sisa_per_pn[pn] = [[x, x["unit"]] for x in stok]
        antre = sisa_per_pn[pn]

        rows = [(e["area"] or "Luar Rak", _plot.label_sumber_luar(e), _plot.fmt_qty(0, e["qty"], e["satuan"]), {"jenis": "luar"})
                for e in inf["luar"]]
        # Sisa space / all stok: tampilkan stok sampai batas maksimal supaya QC bisa approve lebih
        butuh_wajib = inf["sisa_u"]
        butuh = max(0, _plot.batas_unit(inf["mode"], inf["tgt_u"]) - inf["real_u"]) if inf["mode"] else butuh_wajib
        dipakai, tutup, i_akhir = [], 0, -1
        for i, (x, sisa) in enumerate(antre):
            if tutup >= butuh:
                break
            if sisa <= 0:
                continue
            ambil = min(sisa, butuh - tutup)
            antre[i][1] -= ambil
            tutup += ambil
            dipakai.append(x)
            i_akhir = i
        cad = [x for x, sisa in antre[i_akhir + 1:] if sisa > 0][:max(0, cadangan)] if butuh > 0 else []
        for x in dipakai + cad:
            rows.append((
                _plot.lokasi_lapangan(x["kolom"], x["baris"], x["sisi"]),
                _plot.label_lot(x["lot"], x["catatan"], x["nama"]),
                _plot.fmt_qty(x["palet"], x["pecahan"], inf["sat"]),
            ))
        catatan = ""
        if inf["mode"]:
            catatan = ("Sisa space: muat paling akhir, isi sampai truk penuh" if inf["mode"] == _plot.MODE_SISA
                       else "All stok: kirim semua stok yang di-approve")
        elif butuh > tutup:
            catatan = f"⚠ {cust}: stok rak kurang {_fmt_unit(butuh - tutup, inf['upp'], inf['sat'])} → muat fresh dari produksi"
        nama = clean_str(r.get("Nama Produk")) or pn
        blok.append({
            "customer": cust.upper(),
            "kunci": (pn, inf["mode"]),
            "qty": _plot.teks_order(inf["order_pcs"], inf["mode"]),
            "produk": nama.upper() + (f"  @{inf['upp']} {_plot.satuan_label(inf['sat'])}/P" if inf["upp"] else ""),
            "warna_idx": warna_pn[pn],
            "baris": rows,
            "catatan": catatan,
        })
    return blok


def render_plot_rencana(df_jadwal: pd.DataFrame, jk: str, df_rak: pd.DataFrame, df_m: pd.DataFrame):
    c_p1, c_p2 = st.columns([1, 2])
    cadangan = c_p1.number_input("Lokasi cadangan per item", min_value=0, max_value=5, value=2, step=1,
                                 key="plot_rencana_cadangan",
                                 help="Lokasi tambahan setelah stok cukup, supaya QC bisa memilih.")
    c_p2.caption("Isi gambar: luar rak di atas, lalu lokasi rak sesuai urutan ambil. Qty = stok yang ada di lokasi itu.")
    if st.button("🖼️ Buat Gambar Plot RENCANA", type="primary", width="stretch", key="btn_plot_rencana"):
        blok = susun_blok_plot_rencana(df_jadwal, jk, df_rak, df_m, int(cadangan))
        if not blok:
            st.session_state.pop("plot_rencana_png", None)
            st.warning("Tidak ada jadwal aktif di tanggal ini.")
        else:
            st.session_state["plot_rencana_png"] = (jk, _plot.gambar_plot_png(
                blok, f"PLOT PENGAMBILAN — Kirim {jk}",
                f"Dibuat Admin {get_waktu_jkt().strftime('%d-%m-%Y %H:%M')} WIB • BL = ambil dari belakang, tanpa BL = dari depan • Acuan: aplikasi Outbound",
                "RENCANA • belum approval QC", (200, 120, 0),
            ))
    hasil = st.session_state.get("plot_rencana_png")
    if hasil and hasil[0] == jk:
        st.image(hasil[1], width="stretch")
        st.download_button(
            "⬇️ Unduh Gambar (PNG)", data=hasil[1], file_name=f"Plot_Rencana_{jk}.png", mime="image/png",
            width="stretch", key="dl_plot_rencana",
        )

def kirim_telegram_jadwal(pesan_html: str):
    """Notifikasi ke grup gudang bila Secrets [telegram] tersedia di aplikasi ini (diam bila tidak)."""
    try:
        import urllib.parse
        import urllib.request
        cfg = st.secrets.get("telegram")
        if not cfg:
            return
        ids = cfg.get("chat_id", "")
        ids = [str(x).strip() for x in ids] if isinstance(ids, (list, tuple)) else [x.strip() for x in str(ids).split(",")]
        thread_id = str(cfg.get("message_thread_id", "")).strip()
        for cid in [x for x in ids if x]:
            data = {"chat_id": cid, "text": pesan_html, "parse_mode": "HTML"}
            if thread_id.isdigit():
                data["message_thread_id"] = thread_id
            _cepat.di_belakang("kirim Telegram", urllib.request.urlopen,
                               f"https://api.telegram.org/bot{str(cfg.get('bot_token', '')).strip()}/sendMessage",
                               data=urllib.parse.urlencode(data).encode(), timeout=8)
    except Exception:
        pass


def jadwal_sudah_berjalan(tgl_str: str) -> bool:
    """True bila jadwal tanggal ini sudah ada dan QC sudah mulai approve, atau tanggalnya hari ini -> order baru = TAMBAHAN."""
    df_j = load_jadwal_pengiriman_from_supabase()
    if df_j.empty or 'Jadwal Kirim' not in df_j.columns:
        return False
    sub = df_j[(df_j['Jadwal Kirim'] == tgl_str) & (~df_j['Status'].str.upper().isin(["CANCELLED", "BATAL"]))]
    if sub.empty:
        return False
    return tgl_str == get_waktu_jkt().strftime("%d-%m-%Y") or bool((sub['Status'].str.upper() != "PLOTTED").any())


def render_daftar_tambahan():
    """Order tambahan 3 hari terakhir: dicocokkan Admin dengan sheet CSD."""
    df_j = load_jadwal_pengiriman_from_supabase()
    if df_j.empty or 'Catatan' not in df_j.columns:
        return
    batas = get_waktu_jkt().date() - timedelta(days=3)
    baris = []
    for _, r in df_j.iterrows():
        tb = _plot.baca_tambahan(r['Catatan'])
        tgl = pd.to_datetime(r['Jadwal Kirim'], format="%d-%m-%Y", errors="coerce")
        if not tb or pd.isna(tgl) or tgl.date() < batas:
            continue
        lisan = _plot.baca_lisan(r['Catatan'])
        luar = extract_tag_luar_rak(r['Catatan'])
        qty = f"{safe_int(r.get('Qty_Pallet'))}P" + (f" + {safe_int(r.get('Qty_Pecahan'))} {get_satuan_kemasan(r['Part Number']).lower()}" if safe_int(r.get('Qty_Pecahan')) else "")
        if luar:
            qty = (qty + " + " if qty != "0P" else "") + ", ".join(f"{x['qty']} {x['satuan'].lower()} luar rak" for x in luar)
        status = {"COMPLETED": "Selesai dimuat", "PARTIAL_OUTBOUND": "Dimuat sebagian", "CANCELLED": "Dibatalkan", "BATAL": "Dibatalkan",
                  "QC_APPROVED": "Siap muat"}.get(str(r['Status']).upper(), "Menunggu QC")
        baris.append({"Tanggal": r['Jadwal Kirim'], "Customer": r['Target Penerima'], "Produk": r['Nama Produk'], "Jumlah": qty,
                      "CSD": tb["csd"] or "-", "Dibuat": f"{tb['oleh']}, {tb['waktu']}",
                      "Status": status + (f" · QC lisan {lisan['qc']}, belum disahkan" if lisan else "")})
    if baris:
        with st.expander(f"🆕 Order tambahan 3 hari terakhir ({len(baris)})", expanded=False):
            st.caption("Cocokkan dengan sheet CSD. Order ini sudah masuk jadwal, jangan ditempel lagi.")
            st.dataframe(pd.DataFrame(baris[::-1]), hide_index=True, width="stretch")


def nama_customer_terjadwal(tgl_str: str) -> list:
    df_j = load_jadwal_pengiriman_from_supabase()
    if df_j.empty or 'Jadwal Kirim' not in df_j.columns:
        return []
    aktif = df_j[(df_j['Jadwal Kirim'] == tgl_str) & (~df_j['Status'].str.upper().isin(["CANCELLED", "BATAL"]))]
    return [clean_str(x) for x in aktif['Target Penerima'].unique()]


def render_tempel_jadwal_csd(df_rak: pd.DataFrame):
    with st.expander("📋 Tempel dari Jadwal CSD — banyak item & customer sekaligus", expanded=True):
        st.caption(
            "Di sheet harian CSD, blok baris jadwal (minimal kolom **Pelanggan** s/d **Quantity**; lebih lebar juga boleh), "
            "Ctrl+C, lalu tempel di bawah. Botol (🍶) dijadwalkan dari Area Botol luar rak; "
            "barang yang tidak ada di Master_Produk tidak dicentang. Sisipan Area Oke Sortir: pilih itemnya di bawah tabel "
            "(tarikan rak otomatis berkurang)."
        )
        c_t1, c_t2 = st.columns([1, 3])
        with c_t1:
            tgl_csd = st.date_input("Tanggal Jadwal Kirim:", value=get_waktu_jkt().date() + timedelta(days=1),
                                    format="DD/MM/YYYY", key="csd_tgl")
        with c_t2:
            teks_csd = st.text_area("Tempel blok dari sheet CSD di sini:", height=140, key="csd_teks",
                                    placeholder="TRMS Kletek\tCup natural JDO Diamond New DIA 70,5mm\t145ml\t2,7gr\t569.700 ...")
        if not clean_str(teks_csd):
            return
        baris_csd = urai_jadwal_csd(teks_csd)
        if not baris_csd:
            st.warning("Tidak ada baris produk yang terbaca. Pastikan kolom Spesifikasi 2 (gram) dan Quantity ikut ter-copy.")
            return

        # Truk pertama sudah tersimpan tanpa nomor (ditempel sebelum truk berikutnya muncul di sheet) -> namanya dipertahankan
        terjadwal = {x.upper() for x in nama_customer_terjadwal(tgl_csd.strftime("%d-%m-%Y"))}
        for b in baris_csd:
            dasar_b = re.sub(r'\s+\d+$', '', b["customer"])
            if b["jml_truk"] > 1 and b["truk"] == 1 and dasar_b.upper() in terjadwal and b["customer"].upper() not in terjadwal:
                b["customer"] = dasar_b

        df_m = load_master_produk()
        if df_m.empty:
            st.error("❌ Master_Produk.csv tidak ditemukan.")
            return
        df_m = df_m.dropna(subset=['Nama Barang', 'Part Number']).copy()
        df_m['PN'] = df_m['Part Number'].apply(clean_str).str.upper()
        df_m = df_m.drop_duplicates(subset=['PN'])
        master_list = list(zip(df_m['PN'], df_m['Nama Barang'].apply(clean_str)))
        nama_pn = dict(master_list)
        opsi_tampil = sorted(f"{pn} — {nm}" for pn, nm in master_list)
        tampil = lambda pn: f"{pn} — {nama_pn[pn]}" if pn in nama_pn else None

        kamus = load_alias_csd()
        if kamus is None:
            st.caption("ℹ️ Tabel kamus `alias_produk_csd` belum dibuat, jadi pilihan PN belum diingat untuk hari berikutnya.")
            kamus = {}

        rows = []
        for b in baris_csd:
            kunci = kunci_alias_csd(_plot.tanpa_kata_mode(b["produk"]), b["ml"], b["gr"])
            kunci_asli = kunci_alias_csd(b["produk"], b["ml"], b["gr"])
            pn, status = "", ""
            pn_kamus = next((kamus[x] for x in (kunci, kunci_asli) if kamus.get(x) in nama_pn), None)
            if pn_kamus:
                pn, status = pn_kamus, "✅ Sudah dikenal"
            else:
                kand = kandidat_pn_csd(b["produk"], b["ml"], b["gr"], master_list)
                if "galon" in b["produk"].lower():
                    status = "⏭️ Bukan barang WMS"
                elif not kand:
                    status = "❌ Tidak ada di master — pilih manual / lewati"
                elif len(kand) == 1 or kand[0][0] - kand[1][0] >= 0.5:
                    pn, status = kand[0][1], "🟡 Tebakan — cek"
                else:
                    pn, status = kand[0][1], f"🟡 {sum(1 for k in kand if kand[0][0] - k[0] < 0.5)} kandidat mirip — pilih yang benar"
            if pn and _ak.is_luar_rak(pn):
                status = status.replace("✅", "✅ 🍶").replace("🟡", "🟡 🍶") + " · Area Botol"
            rows.append({
                "Ikut": bool(pn),
                "Customer": b["customer"],
                "Dari CSD": f"{b['produk']} | {b['ml']} | {b['gr']}".replace("|  |", "|"),
                "Produk WMS": tampil(pn),
                "Qty (pcs)": int(b["pcs"]),
                "Jenis Qty": _plot.LABEL_MODE[b["mode"]],
                "Catatan": b["catatan"],
                "Status": status,
                "_kunci": kunci,
            })
        df_awal = pd.DataFrame(rows)
        st.markdown(f"**Hasil baca: {len(df_awal)} baris.** Cek kolom *Produk WMS* yang 🟡/❌, lalu centang *Ikut*.")
        multi_truk = {}
        for b in baris_csd:
            if b["jml_truk"] > 1:
                multi_truk.setdefault(re.sub(r'\s+\d+$', '', b["customer"]), []).append(b["customer"])
        if multi_truk:
            st.info("🚚 " + "; ".join(f"**{c}** dikirim {len(set(n))} truk → {', '.join(dict.fromkeys(n))}" for c, n in multi_truk.items())
                    + ". Bila sebenarnya satu truk, samakan namanya di kolom Customer.")
        df_ed = st.data_editor(
            df_awal,
            column_config={
                "Ikut": st.column_config.CheckboxColumn("Ikut", width="small"),
                "Customer": st.column_config.TextColumn("Customer", width=140),
                "Dari CSD": st.column_config.TextColumn("Dari sheet CSD", width="medium"),
                "Produk WMS": st.column_config.SelectboxColumn("Produk WMS (PN — Nama)", options=opsi_tampil, width="medium"),
                "Qty (pcs)": st.column_config.NumberColumn("Qty (pcs)", min_value=0, step=100, format="%d",
                                                           help="Total kebutuhan customer, termasuk yang dari Area Oke Sortir."),
                "Jenis Qty": st.column_config.SelectboxColumn(
                    "Jenis Qty", options=list(_plot.LABEL_MODE.values()), required=True, width="small",
                    help="Sisa space = perkiraan, truk boleh diisi kurang atau lebih (maks 2x). All stok = kirim semua stok."),
                "Catatan": st.column_config.TextColumn("Catatan", width="medium"),
                "Status": st.column_config.TextColumn("Status cocok", width="medium"),
                "_kunci": None,
            },
            column_order=["Ikut", "Customer", "Qty (pcs)", "Jenis Qty", "Produk WMS", "Dari CSD", "Status", "Catatan"],
            disabled=["Dari CSD", "Status"],
            hide_index=True,
            width="stretch",
            key=f"csd_editor_{abs(hash(teks_csd)) % 10**8}",
        )

        # ---------- Sisipan Area Oke Sortir: kotak per item (bukan kolom tabel) ----------
        k_editor = abs(hash(teks_csd)) % 10**8
        mode_label = {v: k for k, v in _plot.LABEL_MODE.items()}
        opsi_sisip = {}
        for i_r, r_s in df_ed.iterrows():
            pn_s = clean_str(r_s.get("Produk WMS")).split(" — ")[0].upper()
            if bool(r_s.get("Ikut")) and pn_s and not _ak.is_luar_rak(pn_s) and (
                    safe_int(r_s.get("Qty (pcs)"), 0) > 0 or mode_label.get(clean_str(r_s.get("Jenis Qty"))) == _plot.MODE_ALL):
                opsi_sisip[f"{clean_str(r_s.get('Customer'))} · {nama_pn.get(pn_s, pn_s)}"] = i_r
        sisip_map, area_map = {}, {}
        if opsi_sisip:
            pilih_sisip = st.multiselect(
                "📦 Ada sisipan dari Area Oke Sortir? Pilih itemnya:",
                list(opsi_sisip.keys()), key=f"csd_sisip_pilih_{k_editor}",
                placeholder="Kosongkan bila semua dari rak",
            )
            if pilih_sisip:
                kol_s = st.columns(2)
                for j_s, lbl_s in enumerate(pilih_sisip):
                    i_r = opsi_sisip[lbl_s]
                    r_s = df_ed.loc[i_r]
                    pn_s = clean_str(r_s.get("Produk WMS")).split(" — ")[0].upper()
                    ip_s, ps_s = get_master_konversi(df_m, pn_s)
                    sat_s = get_satuan_kemasan(pn_s).lower()
                    pcs_s = safe_int(r_s.get("Qty (pcs)"), 0)
                    with kol_s[j_s % 2]:
                        with st.container(border=True):
                            st.markdown(f"**📦 {lbl_s}**")
                            st.caption(
                                f"Kebutuhan {pcs_s:,} pcs"
                                + (f" = {pcs_s // ps_s:,} {sat_s} · 1 {sat_s} = {ps_s:,} pcs" if ps_s > 0 else "")
                            )
                            c_sq, c_sa = st.columns([1, 1.3])
                            sisip_map[i_r] = c_sq.number_input(
                                f"Jumlah ({sat_s})", min_value=0, step=1, value=0,
                                key=f"csd_sisip_{k_editor}_{i_r}",
                            )
                            area_map[i_r] = c_sa.selectbox(
                                "Area", _plot.AREA_LUAR_RAK, key=f"csd_sisip_area_{k_editor}_{i_r}",
                                accept_new_options=True,
                            )

        # ---------- Ringkasan per customer × item + cek stok + cek jadwal yang sudah ada ----------
        tgl_str = tgl_csd.strftime("%d-%m-%Y")
        df_j = load_jadwal_pengiriman_from_supabase()
        sudah_ada = set()
        isi_sudah_ada = {}  # (pn, CUST) -> qty jadwal yang sudah tersimpan di tanggal ini
        if not df_j.empty and 'Jadwal Kirim' in df_j.columns:
            aktif = df_j[(df_j['Jadwal Kirim'] == tgl_str) & (~df_j['Status'].str.upper().isin(["CANCELLED", "BATAL"]))]
            sudah_ada = {(r['Part Number'], clean_str(r['Target Penerima']).upper()) for _, r in aktif.iterrows()}
            for _, r_a in aktif.iterrows():
                k_a = (r_a['Part Number'], clean_str(r_a['Target Penerima']).upper())
                inf_a = isi_sudah_ada.setdefault(k_a, {"p": 0, "d": 0, "luar": 0})
                inf_a["p"] += safe_int(r_a.get('Qty_Pallet'), 0)
                inf_a["d"] += safe_int(r_a.get('Qty_Pecahan'), 0)
                inf_a["luar"] += sum(e["qty"] for e in extract_tag_luar_rak(r_a.get('Catatan', '')))

        agg, err = {}, []
        for i_row, r in df_ed.iterrows():
            if not bool(r.get("Ikut")):
                continue
            pn = clean_str(r.get("Produk WMS")).split(" — ")[0].upper()
            cust = clean_str(r.get("Customer"))
            pcs = safe_int(r.get("Qty (pcs)"), 0)
            mode_r = mode_label.get(clean_str(r.get("Jenis Qty")), "")
            all_rak = mode_r == _plot.MODE_ALL and pn and not _ak.is_luar_rak(pn)  # qty = semua stok bebas di rak
            if not pn or not cust or (pcs <= 0 and not all_rak):
                err.append(f"Baris '{clean_str(r.get('Dari CSD'))}' belum lengkap (produk/customer/qty).")
                continue
            # Lot barang Area Oke Sortir tidak diisi Admin: dilengkapi QC saat membuat COA
            q_luar = safe_int(sisip_map.get(i_row), 0) if not _ak.is_luar_rak(pn) else 0
            lot_luar = "-"
            area_luar = clean_str(area_map.get(i_row)) or _plot.AREA_LUAR_RAK[0]
            k = (pn, cust.upper())
            if k not in agg:
                agg[k] = {"pn": pn, "cust": cust, "pcs": 0, "cat": [], "kunci": [], "luar_items": [], "mode": ""}
            agg[k]["pcs"] += pcs
            if mode_r and agg[k]["mode"] != _plot.MODE_ALL:
                agg[k]["mode"] = mode_r
            if q_luar > 0:
                sudah_l = next((x for x in agg[k]["luar_items"] if x["lot"] == lot_luar and x.get("area") == area_luar), None)
                if sudah_l:
                    sudah_l["qty"] += q_luar
                else:
                    agg[k]["luar_items"].append({"lot": lot_luar, "qty": q_luar, "area": area_luar})
            if clean_str(r.get("Catatan")):
                agg[k]["cat"].append(clean_str(r.get("Catatan")))
            agg[k]["kunci"].append((r.get("_kunci"), clean_str(r.get("Dari CSD"))))

        rencana, tarik_per_pn = [], {}
        # All stok = stok bebas dikurangi jadwal lain untuk item yang sama (di tempelan ini & yang sudah tersimpan di tanggal ini)
        lain_pcs = {}
        for a in agg.values():
            if a["mode"] != _plot.MODE_ALL:
                lain_pcs[a["pn"]] = lain_pcs.get(a["pn"], 0) + a["pcs"]
        for (pn_l, cust_l), inf_l in isi_sudah_ada.items():
            if (pn_l, cust_l) not in agg:
                ip_l, ps_l = get_master_konversi(df_m, pn_l)
                lain_pcs[pn_l] = lain_pcs.get(pn_l, 0) + inf_l["p"] * ip_l + inf_l["d"] * ps_l
        for k, a in agg.items():
            ip, ps = get_master_konversi(df_m, a["pn"])
            sat = get_satuan_kemasan(a["pn"])
            if ip <= 0:
                err.append(f"`{a['pn']}`: Isi 1 Pallet (pcs) kosong di Master_Produk — jadwalkan lewat input manual di bawah.")
                continue
            luar_unit = sum(x["qty"] for x in a["luar_items"])
            luar_pcs = luar_unit * ps if ps > 0 else 0
            if a["mode"] == _plot.MODE_ALL and not _ak.is_luar_rak(a["pn"]):
                a["pcs"] = max(0, hitung_ringkasan_stok_bebas_item(df_rak, a["pn"], ip, ps)["bebas_pcs"]
                               - lain_pcs.get(a["pn"], 0)) + luar_pcs
                if a["pcs"] <= 0:
                    err.append(f"{a['cust']} · {a['pn']}: All stok, tetapi stok di rak kosong dan sisipan luar rak belum diisi.")
                    continue
            hk_order = hitung_kebutuhan_palet_dus(a["pcs"], ip, ps)
            if luar_unit > 0 and ps <= 0:
                err.append(f"`{a['pn']}`: isi per {sat.lower()} kosong di Master_Produk — sisipan luar rak tidak bisa dihitung.")
                continue
            if luar_pcs > a["pcs"]:
                err.append(f"{a['cust']} · {a['pn']}: luar rak {luar_unit} {sat.lower()} ({luar_pcs:,} pcs) "
                           f"melebihi kebutuhan ({a['pcs']:,} pcs). Kolom Luar Rak diisi dalam {sat.lower()}: "
                           f"1 {sat.lower()} = {ps:,} pcs, maksimal {a['pcs'] // ps} {sat.lower()}.")
                continue
            hk = hitung_kebutuhan_palet_dus(a["pcs"] - luar_pcs, ip, ps) if a["pcs"] > luar_pcs else {"palet_utuh": 0, "dus_sak": 0}
            a.update({"p": hk["palet_utuh"], "d": hk["dus_sak"], "sat": sat,
                      "order_p": hk_order["palet_utuh"], "order_d": hk_order["dus_sak"],
                      "luar_unit": luar_unit, "luar_pcs": luar_pcs,
                      "tgt_pcs": hk["palet_utuh"] * ip + hk["dus_sak"] * ps, "ada": k in sudah_ada,
                      "luar": _ak.is_luar_rak(a["pn"])})
            if a["luar"]:
                # Area luar rak: target rak 0, muatan dicatat sebagai jumlah ball (dibaca LTOut2 & laporan)
                a["ball"] = int(math.ceil(a["pcs"] / ps)) if ps > 0 else 0
            elif a["p"] or a["d"]:
                # Tarikan rak dihitung dalam pcs (palet pecahan di rak ikut terhitung sebagai stok)
                tarik_per_pn[a["pn"]] = tarik_per_pn.get(a["pn"], 0) + a["tgt_pcs"]
            rencana.append(a)

        if err:
            st.error("\n".join(f"- {e}" for e in err))
        if not rencana:
            return

        stok_pn = {}
        for pn in {a["pn"] for a in rencana if not a["luar"]}:
            ip, ps = get_master_konversi(df_m, pn)
            stok_pn[pn] = hitung_ringkasan_stok_bebas_item(df_rak, pn, ip, ps)
        tabel = []
        for a in rencana:
            if a["luar"]:
                tabel.append({
                    "Customer": a["cust"],
                    "Produk": f"{a['pn']} — {nama_pn.get(a['pn'], '')}",
                    "Qty (pcs)": ("± " if a["mode"] else "") + f"{a['pcs']:,}",
                    "Jenis Qty": _plot.LABEL_MODE[a["mode"]],
                    "Tarikan rak": f"🍶 Area Botol: {a['ball']} ball (≈{a['p']}P" + (f" + {a['d']} ball)" if a["d"] else ")"),
                    "Stok rak (item ini)": "luar rak",
                    "Cek": "⚠️ Sudah terjadwal di tanggal ini" if a["ada"] else "🍶 Stok area botol belum didata",
                })
                continue
            ada_rak = bool(a["p"] or a["d"])
            stk = stok_pn[a["pn"]]
            kurang_pcs = max(0, tarik_per_pn[a["pn"]] - stk["bebas_pcs"]) if ada_rak else 0
            if kurang_pcs > 0:
                ip_k, ps_k = get_master_konversi(df_m, a["pn"])
                hk_k = hitung_kebutuhan_palet_dus(kurang_pcs, ip_k, ps_k)
                kurang = (f"{hk_k['palet_utuh']}P" if hk_k["palet_utuh"] else "") + (
                    (" + " if hk_k["palet_utuh"] and hk_k["dus_sak"] else "")
                    + (f"{hk_k['dus_sak']} {a['sat'].lower()}" if hk_k["dus_sak"] else ""))
            else:
                kurang = ""
            luar_lbl = (f" + 📦 {a['luar_unit']} {a['sat'].lower()} ({a['luar_pcs']:,} pcs) luar rak"
                        if a["luar_unit"] else "")

            def _teks_qty(p_q, d_q, l_q, sat_q=a['sat'].lower()):
                bag = []
                if p_q or d_q or not l_q:
                    bag.append(f"{p_q}P" + (f" + {d_q} {sat_q}" if d_q else "") + " rak")
                if l_q:
                    bag.append(f"{l_q} {sat_q} luar rak")
                return " + ".join(bag)

            if a["ada"]:
                lama = isi_sudah_ada.get((a["pn"], a["cust"].upper()), {"p": 0, "d": 0, "luar": 0})
                teks_ada = (f"⚠️ Sudah ada jadwal: {_teks_qty(lama['p'], lama['d'], lama['luar'])}. "
                            f"Bila ditambahkan → {_teks_qty(lama['p'] + a['p'], lama['d'] + a['d'], lama['luar'] + a['luar_unit'])}")
            tabel.append({
                "Customer": a["cust"],
                "Produk": f"{a['pn']} — {nama_pn.get(a['pn'], '')}",
                "Qty (pcs)": ("± " if a["mode"] else "") + f"{a['pcs']:,}",
                "Jenis Qty": _plot.LABEL_MODE[a["mode"]],
                "Tarikan rak": (f"{a['p']}P" + (f" + {a['d']} {a['sat']}" if a["d"] else "") if ada_rak else "0") + luar_lbl,
                "Stok rak (item ini)": (f"{stk['bebas_p']}P" + (f" + {stk['bebas_d']} {a['sat'].lower()}" if stk['bebas_d'] else "")
                                        if ada_rak else "-"),
                "Cek": (teks_ada if a["ada"] else
                        ("📦 100% dari luar rak" if not ada_rak else
                         (f"🏭 Item ini kurang ±{kurang} (total semua customer) → muat fresh dari produksi" if kurang else "✅"))),
            })
        st.dataframe(pd.DataFrame(tabel), hide_index=True, width="stretch")

        n_ada = sum(1 for a in rencana if a["ada"])
        tambah_ada = False
        if n_ada:
            pilih_ada = st.radio(
                f"**{n_ada} baris di atas sudah ada jadwalnya** (⚠️ di kolom Cek). Baris ini mau diapakan?",
                ["Lewati — saya hanya menempel ulang sheet yang sama",
                 "Truk baru — kirim terpisah, nama diberi nomor truk berikutnya",
                 "Tambahkan — ini order tambahan, qty dijumlahkan ke jadwal yang sudah ada"],
                index=0, key="csd_tambah_ada",
            )
            tambah_ada = not pilih_ada.startswith("Lewati")
            if pilih_ada.startswith("Truk baru"):
                nama_jadwal = [clean_str(x) for x in nama_customer_terjadwal(tgl_str)]
                ganti = {}
                for c_b in dict.fromkeys(a["cust"] for a in rencana if a["ada"]):
                    ganti[c_b.upper()] = _plot.nama_truk_berikutnya(c_b, nama_jadwal + list(ganti.values()))
                for a in rencana:
                    a["cust"] = ganti.get(a["cust"].upper(), a["cust"])
                st.info("🚚 Disimpan sebagai: " + ", ".join(f"**{x}**" for x in ganti.values()))
        disimpan = [a for a in rencana if tambah_ada or not a["ada"]]

        tanda = json.dumps([tgl_str] + [[a["pn"], a["cust"], a["pcs"], a.get("luar_unit", 0)] for a in disimpan], sort_keys=True)
        kunci_lama = st.session_state.get("_csd_kunci_simpan")
        terkunci = bool(kunci_lama and kunci_lama[0] == tanda and (datetime.now().timestamp() - kunci_lama[1]) < 90)
        if terkunci:
            st.info("⏳ Jadwal yang sama baru saja disimpan. Tombol dikunci 90 detik untuk mencegah dobel input.")
        if st.button(f"✅ Simpan {len(disimpan)} Jadwal ({tgl_str})", type="primary", width="stretch",
                     disabled=(not disimpan) or terkunci, key="btn_simpan_csd"):
            st.session_state["_csd_kunci_simpan"] = (tanda, datetime.now().timestamp())
            undo_ops, alias_baru, contoh = [], {}, {}
            tag_tb = (_plot.buat_tag_tambahan("", "Admin", get_waktu_jkt().strftime("%d/%m %H:%M")) if jadwal_sudah_berjalan(tgl_str) else "")
            try:
                with st.spinner("Menyimpan jadwal..."):
                    for a in disimpan:
                        nm = nama_pn.get(a["pn"], "")
                        cat = f"Order: {a['order_p']}P" + (f"+{a['order_d']}{a['sat']}" if a["order_d"] else "")
                        if a["luar_unit"]:
                            cat += f" | Rak: {a['p']}P" + (f"+{a['d']}{a['sat']}" if a["d"] else "")
                        cat += " | Sumber: Jadwal CSD"
                        if a["mode"]:
                            cat += " | " + _plot.buat_tag_mode(a["mode"])
                        if tag_tb:
                            cat += " | " + tag_tb
                        if a["cat"]:
                            cat += " | CSD: " + "; ".join(a["cat"])
                        for it_l in a["luar_items"]:
                            # Tag luar rak (dibaca LTOut2 & RQC) — satu tag per lot, format sama dengan input manual
                            cat += " | " + buat_tag_luar_rak(it_l["qty"], a["sat"], it_l["lot"], it_l.get("area", ""))
                        if a["luar"]:
                            # Botol: 100% dari area luar rak -> target rak 0 + tag luar rak (status langsung Siap Muat)
                            cat += " | Area Botol | " + _plot.buat_tag_luar_rak(a["ball"], "ball", "-", "Area Botol")
                        j_op = upsert_jadwal_pengiriman_ppic(
                            jadwal_kirim=tgl_str, target_penerima=a["cust"], part_number=a["pn"], nama_produk=nm,
                            qty_pallet=0 if a["luar"] else a["p"], qty_pecahan=0 if a["luar"] else a["d"],
                            qty_pcs=0 if a["luar"] else a["tgt_pcs"], catatan=cat,
                            tanggal_kirim_iso=tgl_csd.isoformat(),
                        )
                        if j_op:
                            undo_ops.append(j_op)
                        det = (f"Jadwal: {tgl_str} | Penerima: {a['cust']} | "
                               + (f"Area Botol (luar rak): {a['ball']} ball ({a['pcs']:,} pcs)" if a["luar"] else
                                  f"Target Rak: {a['p']}P" + (f"+{a['d']}{a['sat']}" if a["d"] else "") + f" ({a['tgt_pcs']:,} pcs)"
                                  + (" | Luar Rak: " + ", ".join(f"{x['qty']} {a['sat'].lower()} @{x.get('area') or '-'}" for x in a["luar_items"])
                                     if a["luar_items"] else ""))
                               + " | Sumber: Jadwal CSD")
                        catat_log_mutasi("JADWAL OUTBOUND", "JADWAL", "0", nm, a["pn"], "-",
                                         0 if a["luar"] else a["p"], a["ball"] if a["luar"] else a["d"], 0,
                                         keterangan=det, tujuan_kategori=f"JADWAL: {a['cust']} ({tgl_str})",
                                         detail_sistem=det, total_pcs=a["pcs"] if a["luar"] else a["tgt_pcs"])
                        for kn, teks_c in a["kunci"]:
                            if kn and kamus.get(kn) != a["pn"]:
                                alias_baru[kn] = a["pn"]
                                contoh[kn] = teks_c
                simpan_alias_csd(alias_baru, contoh)
                clear_all_rak_caches()
                if tag_tb:
                    kirim_telegram_jadwal(
                        f"🆕 <b>JADWAL TAMBAHAN {tgl_str}, MENUNGGU QC</b>\n"
                        + "\n".join(f"• {html.escape(a['cust'])}: {html.escape(nama_pn.get(a['pn'], a['pn']))} ({a['pcs']:,} pcs)" for a in disimpan[:15]))
                st.session_state.update({
                    'undo_dict': {},
                    'undo_jadwal_ops': undo_ops,
                    'action_msg': f"{len(disimpan)} jadwal dari sheet CSD untuk {tgl_str} tersimpan!",
                    'action_status': 'DONE',
                })
                st.rerun()
            except Exception as e:
                _err.catat("rx_2d.py · render_tempel_jadwal_csd", e)
                st.session_state.pop("_csd_kunci_simpan", None)
                st.error(f"❌ Gagal menyimpan: {e}. Cek daftar jadwal di bawah sebelum mencoba lagi (sebagian mungkin sudah tersimpan).")

def rapikan_label_qc_rak_pasca_batal_jadwal(pairs_unik: list, fresh_unlock_map: dict) -> dict:
    """
    Memperbarui atau membersihkan label 'RELEASED QC | ...' pada stok bebas di uji_coba_rak
    ketika jadwal pengiriman dibatalkan oleh PPIC.
    """
    if not pairs_unik:
        return fresh_unlock_map

    res_j_now = (
        supabase.table(TBL_JADWAL_PENGIRIMAN)
        .select("*")
        .order("id", desc=True)
        .limit(1000)
        .execute()
    )
    rows_j_aktif = [
        r for r in (res_j_now.data or [])
        if clean_str(r.get("status")).upper() not in ["CANCELLED", "BATAL", "COMPLETED", "IN_STAGING"]
    ]

    for pn_u, lot_u in sorted(set(pairs_unik)):
        approved_tags = []
        for jr in rows_j_aktif:
            if clean_str(jr.get("part_number")).upper() != pn_u:
                continue
            for ent in parse_json_list(jr.get("approved_lots")):
                if (clean_str(ent.get("lot_number")) or "-") == lot_u:
                    jk_e = clean_str(jr.get("jadwal_kirim"))
                    tp_e = clean_str(jr.get("target_penerima")) or clean_str(jr.get("tujuan_kirim"))
                    pic_e = clean_str(ent.get("pic")) or "PIC QC"
                    approved_tags.append(f"{jk_e}:{tp_e} [{pic_e}]")
                    break

        new_qc_label = ("RELEASED QC | " + ", ".join(approved_tags)) if approved_tags else ""

        for kol in KOLOM_RACKING_AG:
            res_chk = (
                supabase.table(TBL_STOK_RAK)
                .select("id")
                .eq("kolom", kol)
                .eq("part_number", pn_u)
                .eq("lot_number", lot_u)
                .limit(1)
                .execute()
            )
            if not (res_chk.data or []):
                continue

            arr = load_kolom_from_supabase(kol)
            if kol not in fresh_unlock_map:
                fresh_unlock_map[kol] = copy.deepcopy(arr)
            ver_k = st.session_state['kolom_versions'].get(kol)
            changed = False
            for slot in arr:
                if (
                    clean_str(slot.get("Part Number")).upper() == pn_u and
                    (clean_str(slot.get("Lot Number")) or "-") == lot_u and
                    clean_str(slot.get("Jadwal Kirim")) == "" and
                    clean_str(slot.get("Target Penerima")) == ""
                ):
                    if clean_str(slot.get("Approval QC")) != new_qc_label:
                        slot["Approval QC"] = new_qc_label
                        changed = True
            if changed:
                save_kolom_to_supabase(kol, arr, expected_version=ver_k)

    return fresh_unlock_map

# ==========================================================
# 5. KLASIFIKASI PRODUK & KARTU RACKING HTML
# ==========================================================
def klasifikasi_kategori_palet(part_num, nama_produk, baris=0):
    pn = str(part_num).strip().upper()
    prod = str(nama_produk).strip().upper()
    meta = master_dict.get(pn, {}).get('meta', '')
    combined = f"{pn} {prod} {meta}"

    if "MOUNTEA" in combined and re.search(r'2[.,]9|3[.,]1', combined):
        return "Cup Color"

    if "PREFORM" in combined or "PFM" in combined or (1 <= int(baris) <= 16 and "CUP" not in combined):
        return "All Preform"

    if "PRINTING" in combined or "PRINT" in combined or "PRT" in combined:
        return "Cup Printing"

    warna_keywords = [
        "COLOR", "COLOUR", "MERAH", "BIRU", "HIJAU", "KUNING",
        "COKLAT", "COKELAT", "PUTIH", "HITAM", "ORANGE", "UNGU",
        "PINK", "GOLD", "SILVER", "TOSCA", "MAROON", "RED", "BLUE", "GREEN", "YELLOW"
    ]
    if any(re.search(rf'\b{w}\b', combined) for w in warna_keywords):
        return "Cup Color"

    return "Cup Natural"

@st.cache_data(ttl=300)
def hitung_distribusi_produk_palet(df, prod_col, kapasitas_total=6548):
    if df.empty or 'Part Number' not in df.columns:
        return pd.DataFrame({
            'Kategori': ['Free Space'],
            'Jumlah Palet': [kapasitas_total]
        }), 0

    valid_mask = ~df['Part Number'].astype(str).str.strip().str.lower().isin(["", "nan", "none", "<na>"])
    df_valid = df[valid_mask].copy()
    total_terisi = len(df_valid)

    if total_terisi == 0:
        return pd.DataFrame({
            'Kategori': ['Free Space'],
            'Jumlah Palet': [kapasitas_total]
        }), 0

    kategori_series = [
        klasifikasi_kategori_palet(
            row.get('Part Number', ''),
            row.get(prod_col, '') if prod_col in df_valid.columns else '',
            row.get('Baris', 0)
        )
        for _, row in df_valid.iterrows()
    ]

    counts = pd.Series(kategori_series).value_counts().to_dict()
    free_space = max(0, kapasitas_total - total_terisi)

    urutan_label = ['All Preform', 'Cup Printing', 'Cup Natural', 'Cup Color', 'Free Space']
    data_pie = []
    for lbl in urutan_label:
        val = free_space if lbl == 'Free Space' else counts.get(lbl, 0)
        if val > 0:
            data_pie.append({'Kategori': lbl, 'Jumlah Palet': int(val)})

    return pd.DataFrame(data_pie), total_terisi

# ----------------------------------------------------------
# KARTU RACKING FORMAT LAPANGAN (sama dengan app.py; sesuai kartu Excel gudang)
# ----------------------------------------------------------
def urai_lot_lapangan(lot_str: str) -> dict:
    """'3C1161226' -> mesin 3, grup C, shift 1, tgl 16, bln 12, thn 26. Bongkaran -> label plant + tgl datang."""
    s = clean_str(lot_str)
    kosong = {"mesin": "", "grup": "", "shift": "", "tgl": "", "bln": "", "thn": "", "label": ""}
    m = re.fullmatch(r'([1-9])([A-Za-z])([1-3])(\d{2})(\d{2})(\d{2})', s.replace(" ", ""))
    if m:
        return {**kosong, "mesin": m.group(1), "grup": m.group(2).upper(), "shift": m.group(3),
                "tgl": m.group(4), "bln": m.group(5), "thn": m.group(6)}
    m_b = re.search(r'(\d{2})(\d{2})(\d{2})\s*$', s)
    if "BONGKARAN" in s.upper():
        asal = clean_str(re.sub(r'(?i)bongkaran', '', s[:m_b.start()] if m_b else s))
        return {**kosong, "label": f"Bongkaran {asal}".strip(),
                "tgl": m_b.group(1) if m_b else "", "bln": m_b.group(2) if m_b else "", "thn": m_b.group(3) if m_b else ""}
    return {**kosong, "label": s or "-"}


def build_kartu_lapangan(baris_num, kolom_id, baris_records):
    """Baris-baris kartu lapangan untuk 1 lorong (urut Palet Ke 1 = DEPAN)."""
    valid_items = sorted([d for d in baris_records if is_valid_item(d)], key=lambda x: safe_float(x.get('Pallet Ke'), 0.0))
    if not valid_items:
        return []
    seg = []  # tiap segmen = 1 baris kartu (1 lot berurutan)

    def _seg_baru(pn, lot, nama, idx):
        seg.append({"pn": pn, "lot": lot, "nama": nama, "p_awal": idx, "p_akhir": idx,
                    "kiri": 0, "palet": 0, "kanan": 0, "pcs": 0, "kiri_campur": False, "kanan_campur": False})
        return seg[-1]

    for d in valid_items:
        pn = clean_str(d.get('Part Number')).upper()
        nama = clean_str(d.get('Nama Produk'))
        lot = clean_str(d.get('Lot Number'))
        idx = safe_int(d.get('Pallet Ke'), 0)
        ket = clean_str(d.get('Keterangan'))
        komposisi = parse_tag_campur_2_lot(d.get('Catatan'))
        lots_di_palet = extract_individual_lots(lot)

        if len(komposisi) >= 2 or len(lots_di_palet) > 1:
            # Palet campur: bagian lot lama -> box/sak KANAN segmen lama; lot baru -> box/sak KIRI segmen baru
            if len(komposisi) < 2:
                komposisi = [(l, 0) for l in lots_di_palet[:2]]
            (l_lama, q_lama), (l_baru, q_baru) = komposisi[0], komposisi[1]
            cur = seg[-1] if seg and seg[-1]["pn"] == pn and seg[-1]["lot"] == l_lama else _seg_baru(pn, l_lama, nama, idx)
            cur["kanan"] += q_lama
            cur["kanan_campur"] = True
            cur["p_akhir"] = idx
            nxt = _seg_baru(pn, l_baru, nama, idx)
            nxt["kiri"] += q_baru
            nxt["kiri_campur"] = True
            continue

        cur = seg[-1] if seg and seg[-1]["pn"] == pn and seg[-1]["lot"] == lot else _seg_baru(pn, lot, nama, idx)
        cur["p_akhir"] = idx
        if 'pecahan' in ket.lower() or 'eceran' in ket.lower():
            p_val, e_val = parse_keterangan(ket)
            if cur["palet"] == 0 and not cur["kiri_campur"]:
                cur["kiri"] += p_val
            else:
                cur["kanan"] += p_val
            cur["pcs"] += e_val
        else:
            cur["palet"] += 1

    hasil = []
    for sg in seg:
        sat_h = "S" if clean_str(get_satuan_kemasan(sg["pn"])).lower() == "sak" else "B"
        u = urai_lot_lapangan(sg["lot"])
        hasil.append({
            "Baris": safe_int(baris_num), "Kolom": kolom_id,
            "Palet Ke": f"{sg['p_awal']}" if sg["p_awal"] == sg["p_akhir"] else f"{sg['p_awal']}-{sg['p_akhir']}",
            "Nama Produk": sg["nama"], "Part Number": sg["pn"], "Lot": sg["lot"],
            "No Mesin": u["mesin"], "Grup": u["grup"], "Shift": u["shift"],
            "Tanggal": u["tgl"], "Bulan": u["bln"], "Tahun": u["thn"], "Label Lot": u["label"],
            "Box/Sak Depan": f"{sg['kiri']}{sat_h}" if sg["kiri"] else "",
            "Palet": f"{sg['palet']}P" if sg["palet"] else "",
            "Box/Sak Belakang": (f"{sg['kanan']}{sat_h}" if sg["kanan"] else "") + (f" +{sg['pcs']}pcs" if sg["pcs"] else ""),
            "_kiri_campur": sg["kiri_campur"], "_kanan_campur": sg["kanan_campur"],
        })
    return hasil


_POLA_LOT_KARTU = re.compile(r'^\s*\d[A-Za-z]([1-3])(\d{2})(\d{2})(\d{2})\s*$')


def _urut_produksi_kartu(lot):
    """Urutan produksi lot 'MGSDDMMYY' (tanggal x 3 + shift): shift berikutnya = +1, termasuk shift 3 -> shift 1 esok hari."""
    m = _POLA_LOT_KARTU.match(str(lot or ""))
    if not m:
        return None
    try:
        tgl = datetime(2000 + int(m.group(4)), int(m.group(3)), int(m.group(2)))
    except ValueError:
        return None
    return tgl.toordinal() * 3 + int(m.group(1)) - 1


def pecah_kartu_per_item(rows):
    """
    1 kartu = 1 item. Lot-lot item itu tetap di kartu yang sama selama shift & tanggalnya berurutan
    (1-2-3-1-2 ... / 2-3-1 ...). Shift loncat, lot non-produksi yang berbeda, atau item lain -> kartu baru,
    meski masih di lorong yang sama. 2 bagian 1 palet campur tidak pernah dipisah.
    """
    kartu = []
    for r in rows:
        if kartu:
            akhir = kartu[-1][-1]
            if akhir["Part Number"] == r["Part Number"]:
                a, b = _urut_produksi_kartu(akhir["Lot"]), _urut_produksi_kartu(r["Lot"])
                if (
                    clean_str(akhir["Lot"]).upper() == clean_str(r["Lot"]).upper()
                    or (akhir.get("_kanan_campur") and r.get("_kiri_campur"))
                    or (a is not None and b is not None and abs(b - a) <= 1)
                ):
                    kartu[-1].append(r)
                    continue
        kartu.append([r])
    return kartu


def render_kartu_lapangan_html(lorong_list, judul_cetak, waktu_cetak, satu_per_halaman=True):
    """
    lorong_list: [(baris, kolom, [baris_kartu...]), ...] -> HTML A4 landscape siap cetak.
    1 kartu = 1 item dengan lot yang berurutan (lihat pecah_kartu_per_item); 1 lorong bisa lebih dari 1 kartu.
    satu_per_halaman=True: tiap kartu tercetak di kertas sendiri untuk ditempel di raknya.
    """
    e = lambda v: html.escape(str(v if v is not None else ""))
    kartu_list = []
    for b_num, k_id, rows in lorong_list:
        pecahan_kartu = pecah_kartu_per_item(rows) if rows else [rows]
        for no_k, rows_k in enumerate(pecahan_kartu, start=1):
            kartu_list.append((b_num, k_id, rows_k, no_k, len(pecahan_kartu)))
    tbodies = []
    for b_num, k_id, rows, _no_k, _jml_k in kartu_list:
        if not rows:
            tbodies.append(
                f"<tbody class='lorong'><tr><td class='c'>-</td><td class='c b'>{b_num}</td><td class='c b'>{e(k_id)}</td>"
                f"<td colspan='10' class='kosong'>KOSONG</td></tr></tbody>"
            )
            continue
        tr = []
        n = len(rows)
        i_nama = 0
        while i_nama < n:
            j = i_nama
            while j + 1 < n and rows[j + 1]["Part Number"] == rows[i_nama]["Part Number"]:
                j += 1
            rows[i_nama]["_span_nama"] = j - i_nama + 1
            for t in range(i_nama + 1, j + 1):
                rows[t]["_span_nama"] = 0
            i_nama = j + 1
        for i, r in enumerate(rows):
            sel = [f"<td class='c'>{e(r['Palet Ke'])}</td>"]
            if i == 0:
                sel.append(f"<td rowspan='{n}' class='c b big'>{r['Baris']}</td><td rowspan='{n}' class='c b big'>{e(r['Kolom'])}</td>")
            if r["_span_nama"]:
                sel.append(f"<td rowspan='{r['_span_nama']}' class='c'>{e(r['Nama Produk'])}<div class='pn'>{e(r['Part Number'])}</div></td>")
            if r["Label Lot"] and not r["No Mesin"]:
                sel.append(f"<td colspan='3' class='c'>{e(r['Label Lot'])}</td>")
            else:
                sel.append(f"<td class='c'>{e(r['No Mesin'])}</td><td class='c'>{e(r['Grup'])}</td><td class='c'>{e(r['Shift'])}</td>")
            sel.append(f"<td class='c'>{e(r['Tanggal'])}</td><td class='c'>{e(r['Bulan'])}</td><td class='c'>{e(r['Tahun'])}</td>")
            sel.append(f"<td class='c{' campur' if r['_kiri_campur'] else ''}'>{e(r['Box/Sak Depan'])}</td>")
            sel.append(f"<td class='c b'>{e(r['Palet'])}</td>")
            sel.append(f"<td class='c{' campur' if r['_kanan_campur'] else ''}'>{e(r['Box/Sak Belakang'])}</td>")
            tr.append("<tr>" + "".join(sel) + "</tr>")
        tbodies.append("<tbody class='lorong'>" + "".join(tr) + "</tbody>")

    kepala_tabel = """
      <thead>
        <tr><th colspan="3">Kode Lokasi</th><th rowspan="2" style="width:22%;">Nama Produk</th><th colspan="6">Lot Produksi</th><th colspan="3">Jumlah</th></tr>
        <tr><th>Palet ke</th><th>Baris</th><th>Kolom</th><th>No Mesin</th><th>Grup</th><th>Shift</th><th>Tanggal</th><th>Bulan</th><th>Tahun</th>
            <th>box/sak</th><th>Palet</th><th>box/sak</th></tr>
      </thead>"""
    if satu_per_halaman:
        isi_tabel = "".join(
            f"<div class='halaman'><div class='judul-lorong'>RAK {b_l}{e(k_l)}"
            + (f" <span class='no-kartu'>Kartu {no_k}/{jml_k}</span>" if jml_k > 1 else "")
            + f"<span class='waktu'>Dicetak {e(waktu_cetak)} • Palet ke-1 = DEPAN • ungu = 1 palet campur 2 lot</span></div>"
            f"<table>{kepala_tabel}{tb}</table></div>"
            for (b_l, k_l, _, no_k, jml_k), tb in zip(kartu_list, tbodies)
        )
    else:
        isi_tabel = f"<table>{kepala_tabel}{''.join(tbodies)}</table>"

    return f"""
    <!DOCTYPE html><html><head><meta charset="utf-8"><style>
        body {{ font-family: Arial, Helvetica, sans-serif; margin: 12px; color: #000; background: #fff;
                -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
        .toolbar {{ display:flex; justify-content:space-between; align-items:center; padding:10px 14px; margin-bottom:12px;
                    background:#f1f5f9; border:1px solid #cbd5e1; border-radius:6px; }}
        .btn-print {{ background:#0f172a; color:#fff; border:none; padding:8px 16px; font-size:13px; font-weight:bold; border-radius:4px; cursor:pointer; }}
        .meta {{ font-size:12px; color:#334155; }}
        table {{ width:100%; border-collapse:collapse; font-size:12px; }}
        th, td {{ border:1px solid #000; padding:4px 6px; }}
        thead th {{ background:#e2e8f0; font-weight:bold; text-align:center; }}
        td.c {{ text-align:center; vertical-align:middle; }}
        td.b {{ font-weight:bold; }}
        td.big {{ font-size:15px; }}
        td.kosong {{ color:#64748b; font-style:italic; text-align:center; }}
        td.campur {{ background:#ede9fe; color:#5b21b6; font-weight:bold; }}
        .pn {{ font-size:10px; color:#475569; margin-top:2px; }}
        .legend {{ font-size:11px; color:#334155; margin:6px 0 10px 0; }}
        tbody.lorong {{ break-inside: avoid; page-break-inside: avoid; }}
        tbody.lorong tr:first-child td {{ border-top:2px solid #000; }}
        .halaman {{ margin-bottom: 18px; }}
        .judul-lorong {{ font-size: 20px; font-weight: bold; margin: 4px 0 6px 0; }}
        .judul-lorong .waktu {{ font-size: 11px; font-weight: normal; color: #475569; margin-left: 12px; }}
        .judul-lorong .no-kartu {{ font-size: 14px; font-weight: bold; color: #0f172a; border: 1px solid #0f172a;
                                   border-radius: 4px; padding: 0 6px; margin-left: 8px; }}
        @page {{ size: A4 landscape; margin: 10mm; }}
        @media print {{ .halaman {{ page-break-after: always; break-after: page; margin-bottom: 0; }}
                        .halaman:last-child {{ page-break-after: auto; break-after: auto; }} }}
        @media print {{ .toolbar {{ display:none !important; }} body {{ margin:0; }} }}
    </style></head><body>
    <div class="toolbar"><div class="meta"><strong>{e(judul_cetak)}</strong> • Dicetak: {e(waktu_cetak)} • {len(lorong_list)} lorong • {len(kartu_list)} kartu</div>
    <button class="btn-print" onclick="window.print()">🖨️ Cetak / Simpan PDF</button></div>
    <div class="legend">Palet ke-1 = sisi DEPAN (pintu keluar). Box/sak kiri = pecahan di awal lot, kanan = di akhir lot.
    <span style="background:#ede9fe;color:#5b21b6;font-weight:bold;padding:0 4px;">Ungu</span> = bagian dari 1 palet campur 2 lot. Dicetak {e(waktu_cetak)}.</div>
    {isi_tabel}
    </body></html>
    """


def kartu_stok_dari_info(kolom, baris, info_rak, prod_col):
    """(nama rak, isi kartu, sudah penuh?) untuk Kartu Stok; penuh = sisa slot 0-2."""
    df_sub = info_rak.get('df_sub')
    recs = df_sub.to_dict("records") if df_sub is not None and not df_sub.empty else []
    if prod_col != "Nama Produk":
        recs = [{**x, "Nama Produk": x.get(prod_col, x.get("Nama Produk", ""))} for x in recs]
    return f"{baris}{kolom}", _ks.susun(recs, get_satuan_kemasan), safe_int(info_rak.get('usable_space'), 0) <= 2


def kartu_lapangan_dari_df(kolom, baris, df_sub, prod_col):
    """Adapter rx_2d: DataFrame isi 1 lorong -> baris kartu format lapangan."""
    if df_sub is None or df_sub.empty:
        return []
    recs = df_sub.to_dict("records")
    for r in recs:
        if prod_col != "Nama Produk":
            r["Nama Produk"] = r.get(prod_col, r.get("Nama Produk", ""))
    return build_kartu_lapangan(baris, kolom, recs)


def build_picking_cards(kolom, baris, df_sub, prod_col):
    lokasi_str = f"{kolom}-{baris}"
    area_str = "Area 1 (1–16)" if baris <= 16 else "Area 2 (17–28)"

    if df_sub.empty or 'Part Number' not in df_sub.columns:
        return [{
            'Lokasi': lokasi_str, 'Area': area_str, 'Part Number': '-',
            'Nama Produk': 'RAK KOSONG', 'Total Fisik': '0', 'Total Pcs': 0,
            'Rumus Konversi': '-', 'Detail Lot': [], 'Is_Empty': True
        }]

    valid_df = df_sub[~df_sub['Part Number'].astype(str).str.strip().str.lower().isin(["", "nan", "none", "<na>"])].copy()
    if valid_df.empty:
        return [{
            'Lokasi': lokasi_str, 'Area': area_str, 'Part Number': '-',
            'Nama Produk': 'RAK KOSONG', 'Total Fisik': '0', 'Total Pcs': 0,
            'Rumus Konversi': '-', 'Detail Lot': [], 'Is_Empty': True
        }]

    valid_df['PN_Clean'] = valid_df['Part Number'].astype(str).str.strip().str.upper()
    if 'Pallet Ke' in valid_df.columns:
        valid_df = valid_df.sort_values(by='Pallet Ke', ascending=True)

    pn_order = valid_df.groupby('PN_Clean')['Pallet Ke'].min().sort_values().index.tolist()
    cards = []

    for pn in pn_order:
        df_item = valid_df[valid_df['PN_Clean'] == pn].copy()
        prod_name = str(df_item[prod_col].dropna().values[0]).strip() if prod_col in df_item.columns and len(df_item[prod_col].dropna().values) > 0 else "-"

        master_info = master_dict.get(pn, {'ip': 0, 'pb': 0, 'ps': 0})
        pss = master_info['pb'] if not _ak.is_satuan_sak(pn) else master_info['ps']
        satuan_pecahan = _ak.get_satuan_kemasan(pn)

        df_item['Lot_Clean'] = df_item['Lot Number'].fillna('-').astype(str).str.strip()
        df_item['Tgl_Sort'] = df_item['Lot_Clean'].apply(parse_lot_date)
        df_item = df_item.sort_values(by=['Tgl_Sort', 'Pallet Ke'], ascending=[True, True])

        lot_details = []
        tot_item_utuh, tot_item_pecahan, tot_item_eceran, tot_item_pcs = 0, 0, 0, 0

        for lot_val, grp_lot in df_item.groupby('Lot_Clean', sort=False):
            pallets = sorted(grp_lot['Pallet Ke'].tolist())
            plt_range = f"{pallets[0]}–{pallets[-1]}" if len(pallets) > 1 else str(pallets[0])

            u, p_val, e_val = 0, 0, 0
            catatan_set = set()
            campur_totals = {}
            for _, r in grp_lot.iterrows():
                du, dp, de = parse_keterangan_stok(r.get('Keterangan', ''))
                u += du
                p_val += dp
                e_val += de

                cat_raw = clean_str(r.get('Catatan', ''))
                for l_part, q_part in parse_tag_campur_2_lot(cat_raw):
                    campur_totals[l_part] = campur_totals.get(l_part, 0) + q_part

                cat_str = strip_tag_campur_2_lot(cat_raw)
                if cat_str and cat_str.lower() not in ['nan', 'none', '']:
                    catatan_set.add(cat_str)

            pcs_lot = (u * master_info['ip']) + (p_val * pss) + e_val
            tot_item_utuh += u
            tot_item_pecahan += p_val
            tot_item_eceran += e_val
            tot_item_pcs += pcs_lot

            qty_parts = []
            if u > 0: qty_parts.append(f"{u} Plt")
            if p_val > 0: qty_parts.append(f"{p_val} {satuan_pecahan}")
            if e_val > 0: qty_parts.append(f"{e_val} Pcs")
            qty_str = " + ".join(qty_parts) if qty_parts else "0"

            rumus_lot_parts = []
            if u > 0 and master_info['ip'] > 0:
                rumus_lot_parts.append(f"{u}×{master_info['ip']:,.0f}".replace(',', '.'))
            if p_val > 0 and pss > 0:
                rumus_lot_parts.append(f"{p_val}×{pss:,.0f}".replace(',', '.'))
            if e_val > 0:
                rumus_lot_parts.append(f"{e_val:,.0f} ecer".replace(',', '.'))
            rumus_lot_str = " + ".join(rumus_lot_parts) if rumus_lot_parts else "-"

            tgl_str = format_lot_dates_display(lot_val)
            campur_str = (
                " + ".join(f"{l_k}: {q_v} {satuan_pecahan}" for l_k, q_v in campur_totals.items())
                if campur_totals
                else ("Palet Campur 2 Lot" if len(extract_individual_lots(lot_val)) > 1 else "")
            )

            lot_details.append({
                'lot': lot_val,
                'tgl': tgl_str,
                'pallet_range': plt_range,
                'qty_str': qty_str,
                'rumus_lot': rumus_lot_str,
                'pcs': int(pcs_lot),
                'campur_info': campur_str,
                'catatan': ", ".join(sorted(catatan_set)) if catatan_set else "-"
            })

        tot_parts = []
        if tot_item_utuh > 0: tot_parts.append(f"{tot_item_utuh} Plt")
        if tot_item_pecahan > 0: tot_parts.append(f"{tot_item_pecahan} {satuan_pecahan}")
        if tot_item_eceran > 0: tot_parts.append(f"{tot_item_eceran} Pcs")

        rumus_tot_parts = []
        if tot_item_utuh > 0 and master_info['ip'] > 0:
            rumus_tot_parts.append(f"{tot_item_utuh} Plt × {master_info['ip']:,.0f}".replace(',', '.'))
        if tot_item_pecahan > 0 and pss > 0:
            rumus_tot_parts.append(f"{tot_item_pecahan} {satuan_pecahan} × {pss:,.0f}".replace(',', '.'))
        if tot_item_eceran > 0:
            rumus_tot_parts.append(f"{tot_item_eceran:,.0f} Pcs Eceran".replace(',', '.'))
        rumus_konversi_str = " + ".join(rumus_tot_parts) if rumus_tot_parts else "-"

        cards.append({
            'Lokasi': lokasi_str,
            'Area': area_str,
            'Part Number': pn,
            'Nama Produk': prod_name,
            'Total Fisik': " + ".join(tot_parts) if tot_parts else "0",
            'Total Pcs': int(tot_item_pcs),
            'Rumus Konversi': rumus_konversi_str,
            'Detail Lot': lot_details,
            'Is_Empty': False
        })

    return cards

def render_print_html(cards, judul_dok, waktu_cetak):
    cards_html = ""
    for c in cards:
        if c['Is_Empty']:
            cards_html += f"""
            <div class="card empty-card">
                <div class="card-header">
                    <div class="loc-badge">{c['Lokasi']}</div>
                    <div class="area-tag">{c['Area']} — RAK KOSONG (Siap Diisi Inbound)</div>
                </div>
                <div class="card-footer">
                    <span>Dicetak: {waktu_cetak}</span>
                    <span>Paraf Operator: ______________________</span>
                </div>
            </div>
            """
        else:
            rows_html = ""
            for idx, ld in enumerate(c['Detail Lot'], start=1):
                pcs_fmt = f"{ld['pcs']:,.0f}".replace(',', '.') if ld['pcs'] > 0 else "-"
                campur_badge = (
                    f"<div class='campur-badge'>🔀 Campur: {ld['campur_info']}</div>"
                    if ld.get('campur_info')
                    else ""
                )
                cat_badge = f" <span class='cat-warn'>[{ld['catatan']}]</span>" if ld['catatan'] != "-" else ""
                rows_html += f"""
                <tr>
                    <td class="center">{idx}</td>
                    <td class="bold">{ld['lot']}{cat_badge}{campur_badge}</td>
                    <td class="center">{ld['tgl']}</td>
                    <td class="center bold">{ld['pallet_range']}</td>
                    <td class="right bold">{ld['qty_str']}</td>
                    <td class="right muted">{ld['rumus_lot']}</td>
                    <td class="right bold">{pcs_fmt}</td>
                </tr>
                """
            tot_pcs_fmt = f"{c['Total Pcs']:,.0f}".replace(',', '.')
            cards_html += f"""
            <div class="card">
                <div class="card-header">
                    <div class="loc-badge">{c['Lokasi']}</div>
                    <div class="prod-box">
                        <div class="pn-text">{c['Part Number']}</div>
                        <div class="prod-name">{c['Nama Produk']}</div>
                    </div>
                    <div class="header-total-box">
                        <div class="header-total-label">TOTAL KUANTITAS</div>
                        <div class="header-total-val">{tot_pcs_fmt} Pcs</div>
                    </div>
                </div>
                <table class="lot-table">
                    <thead>
                        <tr>
                            <th style="width:5%;">#</th>
                            <th style="width:20%;">Lot Number</th>
                            <th style="width:13%;">Tgl Prod</th>
                            <th style="width:11%;">Plt Ke</th>
                            <th style="width:18%;">Qty Fisik</th>
                            <th style="width:19%;">Rincian Konversi</th>
                            <th style="width:14%;">Total Pcs</th>
                        </tr>
                    </thead>
                    <tbody>
                        {rows_html}
                    </tbody>
                    <tfoot>
                        <tr>
                            <td colspan="4" class="right bold">TOTAL KESELURUHAN:</td>
                            <td class="right bold">{c['Total Fisik']}</td>
                            <td class="right muted">{c['Rumus Konversi']}</td>
                            <td class="right bold total-pcs">{tot_pcs_fmt} Pcs</td>
                        </tr>
                    </tfoot>
                </table>
                <div class="card-footer">
                    <span>{c['Area']} | Dicetak: {waktu_cetak}</span>
                    <span>Paraf / Operator Forklift: __________________________</span>
                </div>
            </div>
            """

    return f"""
    <!DOCTYPE html>
    <html>
    <head>
    <meta charset="utf-8">
    <style>
        body {{ font-family: 'Segoe UI', Arial, sans-serif; margin: 0; padding: 12px; background: #f1f5f9; color: #0f172a; }}
        .toolbar {{ display: flex; justify-content: space-between; align-items: center; background: #1e293b; color: white; padding: 10px 16px; border-radius: 8px; margin-bottom: 14px; }}
        .toolbar-title {{ font-size: 14px; font-weight: 700; }}
        .print-btn {{ background: #2563eb; color: white; border: none; padding: 8px 18px; font-size: 14px; font-weight: 700; border-radius: 6px; cursor: pointer; }}
        .print-btn:hover {{ background: #1d4ed8; }}
        .grid-cards {{ display: flex; flex-direction: column; gap: 14px; width: 100%; }}
        .card {{ width: 100%; box-sizing: border-box; background: white; border: 2px solid #0f172a; border-radius: 6px; padding: 12px 14px; page-break-inside: avoid; break-inside: avoid; }}
        .empty-card {{ border: 2px dashed #94a3b8; background: #f8fafc; }}
        .card-header {{ display: flex; align-items: center; justify-content: space-between; gap: 14px; border-bottom: 2px solid #0f172a; padding-bottom: 8px; margin-bottom: 10px; }}
        .loc-badge {{ background: #0f172a; color: white; font-size: 24px; font-weight: 900; padding: 6px 14px; border-radius: 4px; min-width: 72px; text-align: center; letter-spacing: 0.5px; }}
        .prod-box {{ flex: 1; }}
        .pn-text {{ font-size: 14px; font-weight: 800; color: #1d4ed8; }}
        .prod-name {{ font-size: 15px; font-weight: 700; color: #0f172a; line-height: 1.3; }}
        .header-total-box {{ text-align: right; background: #eff6ff; border: 1px solid #bfdbfe; padding: 5px 12px; border-radius: 5px; }}
        .header-total-label {{ font-size: 10px; font-weight: 800; color: #475569; }}
        .header-total-val {{ font-size: 16px; font-weight: 900; color: #1d4ed8; }}
        .area-tag {{ flex: 1; font-size: 14px; font-weight: 700; color: #475569; }}
        .lot-table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; margin-bottom: 8px; }}
        .lot-table th, .lot-table td {{ border: 1px solid #cbd5e1; padding: 6px 8px; }}
        .lot-table th {{ background: #e2e8f0; font-weight: 800; text-align: center; }}
        .lot-table tfoot td {{ background: #f8fafc; border-top: 2px solid #0f172a; font-size: 12.5px; }}
        .total-pcs {{ color: #1d4ed8; font-size: 13.5px; }}
        .muted {{ color: #475569; font-size: 11.5px; }}
        .cat-warn {{ font-size: 11px; color: #b91c1c; font-weight: 700; }}
        .campur-badge {{ font-size: 11px; color: #5b21b6; background: #f5f3ff; border: 1px solid #ddd6fe; border-radius: 4px; padding: 2px 6px; margin-top: 3px; display: inline-block; font-weight: 700; }}
        .center {{ text-align: center; }}
        .right {{ text-align: right; }}
        .bold {{ font-weight: 700; }}
        .card-footer {{ display: flex; justify-content: space-between; font-size: 11.5px; color: #475569; border-top: 1px solid #cbd5e1; padding-top: 6px; }}
        @media print {{
            @page {{ margin: 10mm; }}
            body {{ background: white; padding: 0; }}
            .toolbar {{ display: none !important; }}
            .grid-cards {{ gap: 10px; }}
        }}
    </style>
    </head>
    <body>
        <div class="toolbar">
            <div class="toolbar-title">🖨️ {judul_dok} ({len(cards)} Kartu)</div>
            <button class="print-btn" onclick="window.print()">🖨️ Cetak Kartu Sekarang</button>
        </div>
        <div class="grid-cards">
            {cards_html}
        </div>
    </body>
    </html>
    """

# ==========================================================
# 6. SIDEBAR & PENGATURAN
# ==========================================================
st.sidebar.header("🔄 Sinkronisasi Real-Time")
st.sidebar.info("Data dikunci selama 5 menit (cache lokal) agar pemuatan grid seketika.")

if st.sidebar.button("🔄 Tarik Data Gudang Terbaru", width="stretch", type="primary"):
    st.cache_data.clear()
    st.rerun()

st.sidebar.divider()
st.sidebar.header("👁️ Mode Tampilan Kotak")
mode_tampilan = st.sidebar.radio("Angka di dalam kotak rak mewakili:", [
    "Variasi SKU (Jenis Barang)",
    "Sisa Slot Kosong"
])

# ==========================================================
# 7. HEADER, NOTIFIKASI UNDO, & MEMUAT DATA UTAMA
# ==========================================================
st.title("📦 RMS HDI MJS · Peta Rak & Jadwal Outbound")
st.caption(f"Terhubung ke Supabase: {NAMA_TABEL} & {TBL_JADWAL_PENGIRIMAN} (Area Shuttle A - G)")

if st.session_state['action_status'] in ['DONE', 'DONE_NO_UNDO']:
    st.toast(f"Berhasil: {st.session_state['action_msg']}", icon="✅")

_ada_undo_rx = st.session_state['action_status'] == 'DONE' and (st.session_state.get('undo_dict') or st.session_state.get('undo_jadwal_ops'))
if _ada_undo_rx:
    meta_u = st.session_state.get('undo_meta')
    if not meta_u or meta_u.get('tanda') != _tanda_undo_aksi():
        _ikat_undo_aksi()
else:
    # Tidak ada aksi yang bisa di-UNDO: id log yang terkumpul tidak dipakai lagi
    st.session_state['_log_ids_aksi'] = []

if _ada_undo_rx:
    with st.container(border=True):
        st.success(f"✅ **Sukses:** {st.session_state['action_msg']}")
        c_u1, c_u2, c_u3 = st.columns([2, 1, 1])
        with c_u1:
            st.caption("Jika terjadi kesalahan input, Anda bisa mengembalikan data yang diubah aksi ini ke kondisi sebelumnya.")
        with c_u2:
            if st.button("🔙 UNDO AKSI INI", type="primary", width="stretch"):
                with st.spinner("Memulihkan data ke kondisi semula..."):
                    jadwal_ops_restore = copy.deepcopy(st.session_state.get('undo_jadwal_ops', []))
                    pesan_batal = st.session_state['action_msg']
                    ok_undo, info_undo = _jalankan_undo_aksi()
                    if not ok_undo:
                        st.session_state['undo_gagal_msg'] = info_undo
                    else:
                        for j_op in jadwal_ops_restore:
                            try:
                                if j_op.get("action") == "INSERT" and j_op.get("id") is not None:
                                    supabase.table(TBL_JADWAL_PENGIRIMAN).delete().eq("id", j_op["id"]).execute()
                                elif j_op.get("action") == "UPDATE" and j_op.get("id") is not None and j_op.get("prev_row"):
                                    prev_r = copy.deepcopy(j_op["prev_row"])
                                    prev_r.pop("id", None)
                                    supabase.table(TBL_JADWAL_PENGIRIMAN).update(prev_r).eq("id", j_op["id"]).execute()
                            except Exception:
                                pass

                        clear_all_rak_caches()
                        st.session_state['undo_dict'] = {}
                        st.session_state['undo_jadwal_ops'] = []
                        st.session_state['undo_meta'] = None
                        st.session_state['undo_gagal_msg'] = ""
                        st.session_state['action_status'] = 'UNDONE'
                        lokasi_undo = info_undo if info_undo != "-" else "JADWAL"
                        catat_log_mutasi(
                            "PEMBATALAN (UNDO)", lokasi_undo, "ALL",
                            "Koreksi Sistem", "-", "-", 0, 0, 0,
                            keterangan=f"Membatalkan: {pesan_batal}",
                            tujuan_kategori="UNDO TRANSAKSI",
                            detail_sistem=f"Membatalkan: {pesan_batal}"
                        )
                    st.rerun()
        with c_u3:
            if st.button("Tutup & Lanjut", width="stretch"):
                st.session_state['undo_dict'] = {}
                st.session_state['undo_jadwal_ops'] = []
                st.session_state['undo_meta'] = None
                st.session_state['undo_gagal_msg'] = ""
                st.session_state['action_status'] = None
                st.rerun()
        if st.session_state.get('undo_gagal_msg'):
            st.error(st.session_state['undo_gagal_msg'])

elif st.session_state['action_status'] == 'UNDONE':
    with st.container(border=True):
        st.warning("⏪ **Berhasil dibatalkan.** Data telah kembali persis seperti semula.")
        if st.button("Tutup Pesan", width="stretch"):
            st.session_state['action_status'] = None
            st.rerun()

df = load_data_from_supabase()

if df.empty or 'Kolom' not in df.columns:
    st.warning("Gudang kosong atau aplikasi sedang sinkronisasi. Harap tunggu...")
    st.stop()

product_col = 'Nama Produk' if 'Nama Produk' in df.columns else 'Nama Barang'

st.sidebar.header("🔍 Pencarian Spesifik")
tipe_cari = st.sidebar.radio("Metode Pencarian:", ["Berdasarkan Produk", "Berdasarkan Part Number", "Berdasarkan No. Lot"])
search_query, search_lot = "", ""

if tipe_cari in ["Berdasarkan Produk", "Berdasarkan Part Number"]:
    search_col = product_col if tipe_cari == "Berdasarkan Produk" else 'Part Number'

    if search_col in df.columns:
        valid_mask = ~df[search_col].astype(str).str.strip().str.lower().isin(["", "nan", "none", "<na>"])
        daftar_pilihan = sorted(df[valid_mask][search_col].dropna().astype(str).unique().tolist())
    else:
        daftar_pilihan = []

    label_selectbox = "Pilih Produk:" if tipe_cari == "Berdasarkan Produk" else "Pilih Part Number:"
    pilihan_pencarian = st.sidebar.selectbox(label_selectbox, options=["-- Tampilkan Semua --"] + daftar_pilihan)
    search_query = "" if pilihan_pencarian == "-- Tampilkan Semua --" else pilihan_pencarian

    if search_query:
        st.markdown(f"### 🔎 Lokasi Pengambilan **{search_query}** (Urutan FIFO)")
        q_clean = search_query.strip().lower()
        df_search = df[
            (df[search_col].astype(str).str.strip().str.lower() == q_clean) &
            (df['Kolom'].isin(KOLOM_RACKING_AG))
        ].copy()

        if not df_search.empty:
            df_search['Tgl_Produksi'] = df_search['Lot Number'].apply(parse_lot_date)
            df_search = df_search.sort_values(by=['Tgl_Produksi', 'Kolom', 'Baris', 'Pallet Ke'], ascending=[True, True, True, True])
            fifo_summary = []
            grouped = df_search.groupby(['Kolom', 'Baris', 'Part Number', 'Lot Number', 'Tgl_Produksi'], dropna=False)
            grand_total_search_pcs = 0

            for name, group in grouped:
                kolom, baris, part_num, lot, tgl = name
                pallets = sorted(group['Pallet Ke'].tolist())
                pallet_range = f"{pallets[0]} - {pallets[-1]}" if len(pallets) > 1 else str(pallets[0]) if pallets else "-"

                pn_clean = str(part_num).strip().upper()
                master_info = master_dict.get(pn_clean, {'ip': 0, 'pb': 0, 'ps': 0})
                pss = master_info['pb'] if not _ak.is_satuan_sak(pn_clean) else master_info['ps']
                sat_fifo = _ak.get_satuan_kemasan(pn_clean)

                jml_utuh, val_pecahan, val_eceran = 0, 0, 0
                campur_fifo = {}
                for _, row in group.iterrows():
                    du, dp, de = parse_keterangan_stok(row.get('Keterangan', ''))
                    jml_utuh += du
                    val_pecahan += dp
                    val_eceran += de
                    for l_p, q_p in parse_tag_campur_2_lot(row.get('Catatan', '')):
                        campur_fifo[l_p] = campur_fifo.get(l_p, 0) + q_p

                total_pcs_group = (jml_utuh * master_info['ip']) + (val_pecahan * pss) + val_eceran
                grand_total_search_pcs += total_pcs_group

                stok_str = []
                if jml_utuh > 0: stok_str.append(f"{jml_utuh} Plt")
                if val_pecahan > 0: stok_str.append(f"{val_pecahan} Dus/Sak")
                if val_eceran > 0: stok_str.append(f"{val_eceran} Pcs")
                fisik_str = " + ".join(stok_str) if stok_str else "0"

                if master_info['ip'] > 0 or total_pcs_group > 0:
                    pcs_format = f"{total_pcs_group:,.0f}".replace(',', '.')
                    fisik_str += f" ➔ {pcs_format} Pcs"

                lot_display = str(lot)
                if campur_fifo:
                    det_c = " + ".join(f"{lk}={qv} {sat_fifo}" for lk, qv in campur_fifo.items())
                    lot_display += f" (🔀 Campur: {det_c})"
                elif len(extract_individual_lots(lot)) > 1:
                    lot_display += " (🔀 Palet Campur)"

                fifo_summary.append({
                    'Lokasi Rak': f"{kolom}-{baris}", 'Part Number': part_num, 'Lot Number': lot_display,
                    'Jumlah Stok (Fisik & Pcs)': fisik_str, 'Range Pallet Ke': pallet_range,
                    'Tanggal Produksi': tgl, 'Urutan_Sort': tgl, '_pcs': total_pcs_group
                })

            df_fifo = pd.DataFrame(fifo_summary).sort_values('Urutan_Sort').drop(columns=['Urutan_Sort'])
            df_fifo['Tanggal Produksi'] = df_fifo['Tanggal Produksi'].apply(lambda x: x.strftime('%d-%m-%Y') if x.year != 2099 else "Strip/Tidak Valid")
            df_fifo = df_fifo[['Lokasi Rak', 'Part Number', 'Lot Number', 'Jumlah Stok (Fisik & Pcs)', 'Range Pallet Ke', 'Tanggal Produksi', '_pcs']]

            st.info(f"💡 **Rekomendasi Ambil Pertama (Paling Lama):** Rak **{df_fifo.iloc[0]['Lokasi Rak']}** (Lot: {df_fifo.iloc[0]['Lot Number']}) dengan {df_fifo.iloc[0]['Jumlah Stok (Fisik & Pcs)']}")
            # Centang untuk pencocokan stok opname (hanya di layar ini; tidak mengubah data rak)
            n_reset = st.session_state.get(f"fifo_cek_reset_{search_query}", 0)
            df_fifo_cek = df_fifo.reset_index(drop=True)
            df_fifo_cek.insert(0, '✔ Cocok', False)
            df_cek = st.data_editor(
                df_fifo_cek,
                column_config={
                    '✔ Cocok': st.column_config.CheckboxColumn('✔ Cocok', help="Centang bila fisik di rak sesuai saat stok opname", width="small"),
                    '_pcs': None,
                },
                disabled=[c for c in df_fifo_cek.columns if c != '✔ Cocok'],
                width="stretch", hide_index=True,
                key=f"fifo_cek_{search_query}_{n_reset}",
            )
            n_cek = int(df_cek['✔ Cocok'].sum())
            pcs_cek = float(df_cek.loc[df_cek['✔ Cocok'], '_pcs'].sum())
            belum = df_cek.loc[~df_cek['✔ Cocok'], 'Lokasi Rak'].tolist()
            c_op1, c_op2 = st.columns([4, 1])
            with c_op1:
                if n_cek == len(df_cek):
                    st.success(f"✅ Semua {n_cek} baris sudah dicocokkan ({pcs_cek:,.0f} pcs).".replace(',', '.'))
                elif n_cek > 0:
                    st.caption(
                        f"📋 Opname: **{n_cek} dari {len(df_cek)}** baris cocok ({pcs_cek:,.0f} pcs).".replace(',', '.')
                        + f" Belum: {', '.join(dict.fromkeys(belum))}"
                    )
                else:
                    st.caption("📋 Centang **✔ Cocok** pada baris yang fisiknya sesuai saat stok opname. Centang tidak mengubah data rak.")
            with c_op2:
                if n_cek and st.button("↺ Hapus centang", key=f"fifo_cek_btn_reset_{search_query}", width="stretch"):
                    st.session_state[f"fifo_cek_reset_{search_query}"] = n_reset + 1
                    st.rerun()

            if grand_total_search_pcs > 0:
                total_semua_format = f"{grand_total_search_pcs:,.0f}".replace(',', '.')
                st.markdown(
                    f"<div style='text-align: right; padding-top: 8px; font-size: 16px; color: #475569;'>"
                    f"Total Kuantitas Keseluruhan (Rak A-G): <span style='color: #2563eb; font-weight: 900; font-size: 18px;'>{total_semua_format} Pcs</span>"
                    f"</div>",
                    unsafe_allow_html=True
                )
            st.divider()
        else:
            st.warning("Data tidak ditemukan di rak A-G.")
else:
    if 'Lot Number' in df.columns:
        valid_mask = ~df['Lot Number'].astype(str).str.strip().str.lower().isin(["", "nan", "none", "<na>", "-", "0"])
        lot_set = set()
        for raw_lot in df[valid_mask]['Lot Number'].dropna().astype(str):
            for single_l in extract_individual_lots(raw_lot):
                lot_set.add(single_l)
        if 'Catatan' in df.columns:
            for raw_cat in df['Catatan'].dropna().astype(str):
                for l_part, _ in parse_tag_campur_2_lot(raw_cat):
                    if l_part and l_part not in ["-", "0"]:
                        lot_set.add(l_part)
        daftar_lot = sorted(lot_set)
    else:
        daftar_lot = []

    pilihan_lot = st.sidebar.selectbox("Pilih No. Lot:", options=["-- Tampilkan Semua --"] + daftar_lot)
    search_lot = "" if pilihan_lot == "-- Tampilkan Semua --" else pilihan_lot

# ==========================================================
# 8. LOGIKA MATRIKS RAK (CACHED UNTUK POP-UP INSTAN)
# ==========================================================
def is_rack_exist(kolom, baris):
    if kolom == 'F' and baris < 5: return False
    if kolom == 'G' and baris < 17: return False
    return True

@st.cache_data(ttl=300)
def process_matrix_data(df, search_term, search_lot_term, prod_col):
    kolom_list = ['G', 'F', 'E', 'D', 'C', 'B', 'A']
    baris_list = list(range(1, 29))
    matrix_info = {}

    total_critical, total_warning, total_ideal, total_kosong = 0, 0, 0, 0
    total_slot_ideal, total_slot_warning = 0, 0

    term_clean = search_term.strip().lower() if search_term else ""
    lot_term_clean = search_lot_term.strip().lower() if search_lot_term else ""
    grouped_racks = dict(tuple(df.groupby(['Kolom', 'Baris'])))

    for k in kolom_list:
        for b in baris_list:
            if not is_rack_exist(k, b):
                matrix_info[(k, b)] = {'exist': False}
                continue

            sub = grouped_racks.get((k, b), pd.DataFrame(columns=df.columns))
            is_all_box, filled, sku, is_match = False, 0, 0, False

            if 'Part Number' in sub.columns and not sub.empty:
                p_series = sub['Part Number'].astype(str).str.strip()
                valid_mask = ~p_series.str.lower().isin(["", "nan", "none", "<na>"])
                p_valid = p_series[valid_mask]

                filled = int(valid_mask.sum())
                sku = len(p_valid.unique())

                if not p_valid.empty:
                    is_all_box = bool(p_valid.apply(_ak.is_kapasitas_dus).all())

                if term_clean:
                    m_part = (p_series.str.lower() == term_clean).any()
                    m_prod = (sub[prod_col].astype(str).str.strip().str.lower() == term_clean).any() if prod_col in sub.columns else False
                    is_match = bool(m_part or m_prod)
                elif lot_term_clean:
                    if 'Lot Number' in sub.columns:
                        for idx_r, raw_l in sub['Lot Number'].items():
                            l_clean = str(raw_l).strip().lower()
                            if l_clean == lot_term_clean or any(p.lower() == lot_term_clean for p in extract_individual_lots(raw_l)):
                                is_match = True
                                break
                            if not is_match and 'Catatan' in sub.columns:
                                for lp, _ in parse_tag_campur_2_lot(sub.loc[idx_r, 'Catatan']):
                                    if lp.lower() == lot_term_clean:
                                        is_match = True
                                        break
                            if is_match:
                                break

            max_slot = int(32 if b <= 16 else 46) if is_all_box else int(31 if b <= 16 else 44)
            usable_space = max(0, max_slot - filled)

            if sku >= 3:
                total_critical += 1
            elif sku == 2:
                total_warning += 1
                if usable_space > 1: total_slot_warning += usable_space
            elif sku == 1:
                total_ideal += 1
                if usable_space > 1: total_slot_ideal += usable_space
            elif sku == 0:
                total_kosong += 1

            matrix_info[(k, b)] = {
                'exist': True, 'sku_cnt': sku, 'filled': filled,
                'usable_space': usable_space, 'max_slot': max_slot,
                'df_sub': sub, 'is_match': is_match
            }

    return matrix_info, total_critical, total_warning, total_ideal, total_kosong, total_slot_ideal, total_slot_warning, kolom_list, baris_list

matrix_info, total_critical, total_warning, total_ideal, total_kosong, total_slot_ideal, total_slot_warning, kolom_list, baris_list = process_matrix_data(df, search_query, search_lot, product_col)

# ----------------------------------------------------------
# FITUR PANTAU RAK OVERLIMIT / ABNORMAL (BAYANGAN)
# ----------------------------------------------------------
st.sidebar.divider()
st.sidebar.header("🚨 Peringatan Rak Overlimit")
st.sidebar.caption("Memantau rak yang jumlah fisiknya melebihi kapasitas.")

bayangan_data = []
rak_bermasalah = set()
for (k, b), info in matrix_info.items():
    if info['exist'] and not info['df_sub'].empty:
        df_sub = info['df_sub']
        if 'Catatan' in df_sub.columns:
            anomali = df_sub[df_sub['Catatan'].astype(str).str.contains('BAYANGAN', case=False, na=False)]
            if not anomali.empty:
                rak_bermasalah.add(f"{k}-{b}")
                for _, row in anomali.iterrows():
                    bayangan_data.append(row.to_dict())

if bayangan_data:
    st.sidebar.error(f"⚠️ **Ditemukan {len(rak_bermasalah)} Rak Overlimit:**\n\n{', '.join(sorted(list(rak_bermasalah)))}")
    df_bayangan = pd.DataFrame(bayangan_data)
    cols_tersedia = [c for c in ['Kolom', 'Baris', 'Pallet Ke', 'Part Number', product_col, 'Lot Number', 'Keterangan', 'Catatan'] if c in df_bayangan.columns]
    df_bayangan = df_bayangan[cols_tersedia].sort_values(by=['Kolom', 'Baris', 'Pallet Ke'])
    csv = df_bayangan.to_csv(index=False, sep=";").encode('utf-8-sig')
    st.sidebar.download_button(
        label="📥 Unduh Daftar Pallet Bayangan",
        data=csv,
        file_name=f"Cek_Lapangan_Overlimit_{get_waktu_jkt().strftime('%Y%m%d_%H%M')}.csv",
        mime="text/csv",
        type="primary"
    )
else:
    st.sidebar.success("✅ Seluruh rak dalam batas kapasitas normal.")

# ==========================================================
# 9. POP-UP DETAIL RAK (+ CETAK KARTU CEPAT)
# ==========================================================
@st.dialog("📦 Rincian Detail Rak", width="large")
def show_rack_detail(k, b, info):
    grand_total_pcs = 0
    if info['sku_cnt'] > 0:
        df_terisi_awal = info['df_sub'][~info['df_sub']['Part Number'].astype(str).str.strip().str.lower().isin(["", "nan", "none", "<na>"])]
        for _, row in df_terisi_awal.iterrows():
            grand_total_pcs += hitung_pcs_baris(row.get('Keterangan', ''), row.get('Part Number', ''))

    st.subheader(f"📍 Lokasi Racking: {k} - Baris {b}")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Variasi SKU", f"{info['sku_cnt']} Jenis")
    c2.metric("Slot Fisik Terpakai", f"{info['filled']} / {info['max_slot']}")
    c3.metric("Space Kosong", f"{info['usable_space']} Slot")
    c4.metric("Total Kuantitas", format_compact_number(grand_total_pcs) + " Pcs")
    st.divider()

    if info['sku_cnt'] > 0:
        df_terisi = info['df_sub'][~info['df_sub']['Part Number'].astype(str).str.strip().str.lower().isin(["", "nan", "none", "<na>"])]

        if 'Pallet Ke' in df_terisi.columns:  # rekap urut posisi palet: yang paling depan di atas
            df_terisi = df_terisi.sort_values(by='Pallet Ke', key=lambda x: x.map(lambda v: safe_int(v, 0)), kind='stable')

        rekap_data = []
        for part_num in df_terisi['Part Number'].astype(str).str.strip().unique():
            df_prod = df_terisi[df_terisi['Part Number'].astype(str).str.strip() == part_num]
            prod_name = str(df_prod[product_col].dropna().values[0]) if product_col in df_prod.columns and len(df_prod[product_col].dropna().values) > 0 else "-"

            pnc = str(part_num).strip().upper()
            master_info = master_dict.get(pnc, {'ip': 0, 'pb': 0, 'ps': 0})

            jml_utuh, val_pecahan, val_eceran = 0, 0, 0
            for _, row in df_prod.iterrows():
                du, dp, de = parse_keterangan_stok(row.get('Keterangan', ''))
                jml_utuh += du
                val_pecahan += dp
                val_eceran += de

            sc = _ak.get_satuan_kemasan(pnc)
            pss = master_info['pb'] if not _ak.is_satuan_sak(pnc) else master_info['ps']

            if master_info['ip'] > 0:
                tot = (jml_utuh * master_info['ip']) + (val_pecahan * pss) + val_eceran
                teks_rincian = f"{jml_utuh} Pallet * {master_info['ip']:,.0f}"
                if val_pecahan > 0: teks_rincian += f" + {val_pecahan} {sc} * {pss:,.0f}"
                if val_eceran > 0: teks_rincian += f" + {val_eceran} Pcs"
                teks_rincian += f" = Total {tot:,.0f} Pcs"
            else:
                teks_rincian = f"{jml_utuh} Pallet"

            rekap_data.append({'Part Number': pnc, 'Nama Produk': prod_name, 'Pallet Utuh': jml_utuh, 'Konversi Total Pcs': teks_rincian})

        st.markdown("#### 📊 Rekapitulasi Stok (Otomatis)")
        st.dataframe(pd.DataFrame(rekap_data), width="stretch", hide_index=True)
        st.write("")

        st.markdown("#### 📑 Rincian Posisi per Pallet")
        avail = [c for c in ['Pallet Ke', 'Part Number', 'Lot Number', product_col, 'Keterangan', 'Approval QC', 'Jadwal Kirim', 'Target Penerima', 'Catatan'] if c in df_terisi.columns]
        df_tampil = df_terisi[avail].copy()
        if 'Pallet Ke' in df_tampil.columns:
            df_tampil = df_tampil.sort_values(by='Pallet Ke', ascending=True)

        info_campur_list = []
        for _, r_c in df_tampil.iterrows():
            pairs_c = parse_tag_campur_2_lot(r_c.get('Catatan', ''))
            p_ke_c = safe_int(r_c.get('Pallet Ke'), 0)
            pn_c = clean_str(r_c.get('Part Number')).upper()
            sat_c = _ak.get_satuan_kemasan(pn_c)
            if pairs_c:
                rinc_c = " + ".join(f"`{lk}` (**{qv} {sat_c}**)" for lk, qv in pairs_c)
                info_campur_list.append(f"Palet Ke-{p_ke_c}: {rinc_c}")
            elif len(extract_individual_lots(r_c.get('Lot Number', ''))) > 1:
                info_campur_list.append(f"Palet Ke-{p_ke_c}: `{clean_str(r_c.get('Lot Number'))}`")

        if info_campur_list:
            st.info("🔀 **Deteksi Palet Campur 2 Lot di Rak Ini:** " + "  |  ".join(info_campur_list))

        def highlight_bayangan(row):
            cat = str(row.get('Catatan', '')).upper()
            jk = clean_str(row.get('Jadwal Kirim', ''))
            app_qc = clean_str(row.get('Approval QC', '')).upper()
            is_campur = ('CAMPUR 2 LOT' in cat) or (len(extract_individual_lots(row.get('Lot Number', ''))) > 1)
            if 'BAYANGAN' in cat:
                return ['background-color: #fef2f2; color: #991b1b; font-weight: bold;'] * len(row)
            elif app_qc.startswith('RELEASED QC'):
                return ['background-color: #ecfdf5; color: #065f46; font-weight: bold; border-left: 4px solid #10b981;'] * len(row)
            elif 'BOOKED' in cat or jk != "":
                return ['background-color: #eff6ff; color: #1e3a8a; font-weight: bold; border-left: 4px solid #2563eb;'] * len(row)
            elif is_campur:
                return ['background-color: #f5f3ff; color: #5b21b6; font-weight: bold; border-left: 4px solid #7c3aed;'] * len(row)
            return [''] * len(row)

        try:
            st.dataframe(df_tampil.style.apply(highlight_bayangan, axis=1), width="stretch", hide_index=True)
        except Exception:
            st.dataframe(df_tampil, width="stretch", hide_index=True)
    else:
        st.success("✅ Rak Kosong. Aman untuk diisi.")

    st.divider()
    with st.expander(f"🖨️ Cetak Kartu Racking Rak {k}-{b}"):
        fmt_single = st.radio(
            "Format Kartu", ["📝 Kartu Stok", "📋 Format Lapangan", "📄 Format Lama (per item + konversi)"],
            horizontal=True, key=f"fmt_kartu_single_{k}_{b}",
        )
        waktu_single = get_waktu_jkt().strftime("%d-%m-%Y %H:%M WIB")
        if fmt_single.startswith("📝"):
            html_single = _ks.render_html([kartu_stok_dari_info(k, b, info, product_col)], waktu_single)
        elif fmt_single.startswith("📋"):
            rows_single = kartu_lapangan_dari_df(k, b, info['df_sub'], product_col)
            html_single = render_kartu_lapangan_html([(b, k, rows_single)], f"Kartu Racking {k}-{b}", waktu_single)
        else:
            kartu_single = build_picking_cards(k, b, info['df_sub'], product_col)
            html_single = render_print_html(kartu_single, f"Kartu Racking {k}-{b}", waktu_single)
        components.html(html_single, height=420, scrolling=True)

# ==========================================================
# 10. METRIK ATAS & 4 TABS UTAMA
# ==========================================================
col_m1, col_m2, col_m3, col_m4, col_m5 = st.columns(5)
total_baris_hitung = total_ideal + total_warning + total_critical + total_kosong

col_m1.metric("Total Baris Aktif", f"{total_baris_hitung} Baris")
col_m2.metric("🟢 Rak Ideal (1 SKU)", f"{total_ideal} Baris", f"{total_slot_ideal} Slot Siap Isi", delta_color="normal")
col_m3.metric("🟡 Rak Campur (2 SKU)", f"{total_warning} Baris", f"{total_slot_warning} Slot Siap Isi", delta_color="normal")
col_m4.metric("🔴 Rak Kritis (>= 3 SKU)", f"{total_critical} Baris", "Hindari Inbound", delta_color="off")
col_m5.metric("⚪ Rak Kosong Bersih", f"{total_kosong} Baris")

# Menu utama pengganti st.tabs: pilihan disimpan di session_state, sehingga halaman TIDAK kembali ke menu
# pertama setiap kali ada tombol simpan / rerun. Hanya menu yang dipilih yang dijalankan (lebih ringan).
MENU_RX = [
    "🗺️ Grid 2D & Status Blok",
    "🖨️ Cetak Kartu Racking",
    "📊 Log Mutasi",
    "📅 Jadwal Outbound",
    "🛑 Hold Lot",
    "📋 Cek Master Produk",
]
if st.session_state.get("menu_rx") not in MENU_RX:
    st.session_state["menu_rx"] = MENU_RX[0]
try:
    _pilih_menu = st.segmented_control(
        "Menu", MENU_RX, key="menu_rx_pilih", default=st.session_state["menu_rx"], label_visibility="collapsed",
    )
except AttributeError:  # Streamlit lama tanpa segmented_control
    _pilih_menu = st.radio(
        "Menu", MENU_RX, key="menu_rx_pilih", horizontal=True,
        index=MENU_RX.index(st.session_state["menu_rx"]), label_visibility="collapsed",
    )
if _pilih_menu in MENU_RX:  # segmented_control bisa None bila tombol aktif ditekan ulang
    st.session_state["menu_rx"] = _pilih_menu
menu_rx = st.session_state["menu_rx"]
st.divider()

# ==========================================================
# TAB 1: DUAL PIE CHART, GRID 2D, & DAFTAR LOKASI BLOK
# ==========================================================
if menu_rx == MENU_RX[0]:
    st.write("")
    col_chart_kiri, col_chart_kanan = st.columns(2)

    with col_chart_kiri:
        st.markdown("<div style='text-align:center; font-weight:800; font-size:15px; color:#334155;'>📊 Proporsi Status Baris Rak</div>", unsafe_allow_html=True)
        df_pie = pd.DataFrame({
            'Status': ['🟢 Ideal', '🟡 Campur', '🔴 Kritis', '⚪ Kosong'],
            'Jumlah': [total_ideal, total_warning, total_critical, total_kosong]
        })

        warna_pie = {
            '🟢 Ideal': 'palegreen',
            '🟡 Campur': 'gold',
            '🔴 Kritis': 'crimson',
            '⚪ Kosong': 'gainsboro'
        }

        fig_status = px.pie(
            df_pie,
            values='Jumlah',
            names='Status',
            color='Status',
            color_discrete_map=warna_pie,
            hole=0.4
        )

        fig_status.update_traces(
            textposition='inside',
            textinfo='percent+label',
            hovertemplate="<b>%{label}</b><br>Jumlah: %{value} Rak<br>Persentase: %{percent}<extra></extra>",
            textfont_size=13,
            textfont_color='black'
        )

        fig_status.update_layout(
            margin=dict(t=15, b=15, l=10, r=10),
            height=300,
            showlegend=False,
            plot_bgcolor='rgba(0,0,0,0)',
            paper_bgcolor='rgba(0,0,0,0)'
        )
        st.plotly_chart(fig_status, width="stretch")

    with col_chart_kanan:
        KAPASITAS_IDEAL_TOTAL = 6548
        df_prod_pie, total_palet_terisi = hitung_distribusi_produk_palet(df, product_col, KAPASITAS_IDEAL_TOTAL)
        persen_isi = (total_palet_terisi / KAPASITAS_IDEAL_TOTAL * 100) if KAPASITAS_IDEAL_TOTAL > 0 else 0
        st.markdown(
            f"<div style='text-align:center; font-weight:800; font-size:15px; color:#334155;'>"
            f"📦 Komposisi Palet Produk vs Free Space ({total_palet_terisi:,} / {KAPASITAS_IDEAL_TOTAL:,} Plt • {persen_isi:.1f}%)"
            f"</div>".replace(',', '.'),
            unsafe_allow_html=True
        )

        warna_produk = {
            'All Preform': '#3b82f6',
            'Cup Printing': '#f59e0b',
            'Cup Natural': '#10b981',
            'Cup Color': '#ec4899',
            'Free Space': '#e2e8f0'
        }

        fig_prod = px.pie(
            df_prod_pie,
            values='Jumlah Palet',
            names='Kategori',
            color='Kategori',
            color_discrete_map=warna_produk,
            hole=0.4
        )

        fig_prod.update_traces(
            textposition='inside',
            textinfo='percent+label',
            hovertemplate="<b>%{label}</b><br>Jumlah: %{value:,} Palet<br>Persentase: %{percent}<extra></extra>",
            textfont_size=12,
            textfont_color='black'
        )

        fig_prod.update_layout(
            margin=dict(t=15, b=15, l=10, r=10),
            height=300,
            showlegend=True,
            legend=dict(orientation="v", yanchor="middle", y=0.5, xanchor="left", x=1.0),
            plot_bgcolor='rgba(0,0,0,0)',
            paper_bgcolor='rgba(0,0,0,0)'
        )
        st.plotly_chart(fig_prod, width="stretch")

    st.divider()

    css_block_1 = ".block-container { max-width: 98% !important; padding-top: 2rem !important; padding-bottom: 2rem !important; }"
    css_block_2 = 'div[data-testid="stHorizontalBlock"] { flex-wrap: nowrap !important; }'
    css_block_3 = 'div[data-testid="stColumn"] { padding-left: 2px !important; padding-right: 2px !important; }'
    css_block_4 = 'div[data-testid="stColumn"]:nth-child(1) { display: flex; align-items: center; justify-content: center; }'
    css_btn = '''
    div[class^="st-key-btn_"] button {
        aspect-ratio: 1/1 !important; 
        width: 100% !important; 
        min-width: 20px !important;
        padding: 0px !important; margin: 0px !important; border: 1px solid #475569 !important;
        border-radius: 4px !important; display: flex !important; align-items: center !important; justify-content: center !important;
        font-weight: 900 !important;
    }
    div[class^="st-key-btn_"] button:hover { transform: scale(1.15); border: 2px solid #fff !important; z-index: 10; }
    div[class^="st-key-btn_"] button p { margin: 0 !important; line-height: 1 !important; font-size: clamp(9px, 1.2vw, 14px) !important; }
    '''
    dynamic_css = f"{css_block_1}\n{css_block_2}\n{css_block_3}\n{css_block_4}\n{css_btn}"
    color_map = {
        'match': {"bg": "deepskyblue", "txt": "black", "sel": []},
        'critical': {"bg": "crimson", "txt": "white", "sel": []},
        'warning': {"bg": "gold", "txt": "black", "sel": []},
        'ideal': {"bg": "palegreen", "txt": "black", "sel": []},
        'empty': {"bg": "gainsboro", "txt": "gray", "sel": []}
    }

    for k in kolom_list:
        for b in baris_list:
            info = matrix_info.get((k, b))
            if not info or not info['exist']: continue
            sku = info['sku_cnt']
            sel = f".st-key-btn_{k}_{b} button"

            if info['is_match']: color_map['match']['sel'].append(sel)
            elif sku >= 3: color_map['critical']['sel'].append(sel)
            elif sku == 2: color_map['warning']['sel'].append(sel)
            elif sku == 1: color_map['ideal']['sel'].append(sel)
            else: color_map['empty']['sel'].append(sel)

    for group in color_map.values():
        if group['sel']: dynamic_css += f"\n{', '.join(group['sel'])} {{ background-color: {group['bg']} !important; color: {group['txt']} !important; }}"

    st.markdown(f"<style>{dynamic_css}</style>", unsafe_allow_html=True)

    def render_grid_area(title, start_baris, end_baris):
        st.markdown(f"### {title}")
        header_cols = st.columns([0.6] + [1] * 16, gap="small")
        with header_cols[0]: st.empty()

        for idx, b in enumerate(list(range(start_baris, end_baris + 1))):
            with header_cols[idx + 1]:
                st.markdown(f"<div style='text-align:center; font-weight:900; font-size:14px; color:#94a3b8; margin-bottom:4px;'>{b}</div>", unsafe_allow_html=True)

        for k in kolom_list:
            cols = st.columns([0.6] + [1] * 16, gap="small")
            with cols[0]: st.markdown(f"<div style='font-weight:900;'>{k}</div>", unsafe_allow_html=True)

            for idx, b in enumerate(list(range(start_baris, end_baris + 1))):
                info = matrix_info[(k, b)]
                with cols[idx + 1]:
                    if info['exist']:
                        lbl = str(info['usable_space']) if mode_tampilan == "Sisa Slot Kosong" else str(info['sku_cnt'])
                        if st.button(lbl, key=f"btn_{k}_{b}", width="stretch"):
                            show_rack_detail(k, b, info)

    render_grid_area("📍 Area 1 (Rak 1 - 16)", 1, 16)
    st.divider()
    render_grid_area("📍 Area 2 (Rak 17 - 28)", 17, 28)

    st.divider()

    def group_by_block(rack_list):
        if not rack_list: return "Tidak ada rak."
        grouped = {}
        for r in rack_list:
            k, b = r.split('-')
            if k not in grouped: grouped[k] = []
            grouped[k].append(r)

        res = ""
        for k in sorted(grouped.keys()):
            res += f"**Blok {k}:** {', '.join(grouped[k])}<br>"
        return res

    list_merah, list_kuning, list_hijau, list_abu = [], [], [], []

    for k in kolom_list:
        for b in baris_list:
            info = matrix_info.get((k, b))
            if info and info['exist']:
                sku = info['sku_cnt']
                lokasi = f"{k}-{b}"

                if sku >= 3: list_merah.append(lokasi)
                elif sku == 2: list_kuning.append(lokasi)
                elif sku == 1: list_hijau.append(lokasi)
                elif sku == 0: list_abu.append(lokasi)

    st.markdown("### 📋 Daftar Lokasi Berdasarkan Status Rak (Dikelompokkan per Blok)")

    col_list1, col_list2, col_list3, col_list4 = st.columns(4)
    with col_list1:
        st.markdown(f"**⚪ Kosong ({len(list_abu)} Rak)**")
        st.markdown(f"<div style='background-color: #f8fafc; padding: 10px; border-radius: 6px; font-size: 13px; color: #475569; border: 1px solid #cbd5e1;'>{group_by_block(list_abu)}</div>", unsafe_allow_html=True)
    with col_list2:
        st.markdown(f"**🟢 Ideal ({len(list_hijau)} Rak)**")
        st.markdown(f"<div style='background-color: #f0fdf4; padding: 10px; border-radius: 6px; font-size: 13px; color: #166534; border: 1px solid #bbf7d0;'>{group_by_block(list_hijau)}</div>", unsafe_allow_html=True)
    with col_list3:
        st.markdown(f"**🟡 Campur ({len(list_kuning)} Rak)**")
        st.markdown(f"<div style='background-color: #fefce8; padding: 10px; border-radius: 6px; font-size: 13px; color: #854d0e; border: 1px solid #fef08a;'>{group_by_block(list_kuning)}</div>", unsafe_allow_html=True)
    with col_list4:
        st.markdown(f"**🔴 Kritis ({len(list_merah)} Rak)**")
        st.markdown(f"<div style='background-color: #fef2f2; padding: 10px; border-radius: 6px; font-size: 13px; color: #991b1b; border: 1px solid #fecaca;'>{group_by_block(list_merah)}</div>", unsafe_allow_html=True)

# ==========================================================
# TAB 2: CETAK KARTU RACKING / PICKING LIST (1 KARTU PER ITEM)
# ==========================================================
if menu_rx == MENU_RX[1]:
    st.markdown("### 🖨️ Cetak Kartu Racking / Petunjuk Pengambilan (A-1 s/d G-28)")

    daftar_semua_lokasi = [
        f"{k}-{b}"
        for b in range(1, 29)
        for k in KOLOM_RACKING_AG
        if is_rack_exist(k, b)
    ]

    mode_cetak = st.radio(
        "Pilih Mode Cetak:",
        ["🎯 Lokasi Spesifik (Pilih / Ketik Bebas)", "📑 Rentang Massal (Per Kolom & Baris)"],
        horizontal=True,
        key="print_mode_radio"
    )

    target_lokasi_list = []

    if mode_cetak.startswith("🎯"):
        sp_c1, sp_c2 = st.columns([2, 1])
        with sp_c1:
            pilih_lokasi_multi = st.multiselect(
                "Pilih Satu atau Beberapa Lokasi Rak:",
                options=daftar_semua_lokasi,
                placeholder="Contoh: A-1, B-2, E-14...",
                key="print_multi_loc"
            )
        with sp_c2:
            ketik_lokasi_manual = st.text_input(
                "Atau Ketik Cepat (pisah koma/spasi):",
                placeholder="Cth: A-1, 5C, E-14",
                key="print_manual_loc"
            )

        seen_loc = set()
        for loc in pilih_lokasi_multi:
            if loc not in seen_loc:
                target_lokasi_list.append(loc)
                seen_loc.add(loc)

        if ketik_lokasi_manual and ketik_lokasi_manual.strip():
            tokens = re.split(r'[\s,;]+', ketik_lokasi_manual.strip().upper())
            for tok in tokens:
                if not tok:
                    continue
                m1 = re.fullmatch(r'([A-G])-?(\d{1,2})', tok)
                m2 = re.fullmatch(r'(\d{1,2})-?([A-G])', tok)
                k_parsed, b_parsed = None, None
                if m1:
                    k_parsed, b_parsed = m1.group(1), int(m1.group(2))
                elif m2:
                    b_parsed, k_parsed = int(m2.group(1)), m2.group(2)

                if k_parsed and b_parsed and 1 <= b_parsed <= 28 and is_rack_exist(k_parsed, b_parsed):
                    norm_loc = f"{k_parsed}-{b_parsed}"
                    if norm_loc not in seen_loc:
                        target_lokasi_list.append(norm_loc)
                        seen_loc.add(norm_loc)
                else:
                    st.warning(f"⚠️ Lokasi '{tok}' tidak valid atau tidak tersedia secara fisik (cek batas F5-F28 & G17-G28).")
    else:
        p_col1, p_col2, p_col3, p_col4 = st.columns([2, 1, 1, 2])
        with p_col1:
            pilih_kolom_cetak = st.multiselect(
                "Pilih Kolom Racking",
                options=KOLOM_RACKING_AG,
                default=KOLOM_RACKING_AG,
                key="print_kolom_sel"
            )
        with p_col2:
            baris_awal_cetak = st.number_input("Dari Baris", min_value=1, max_value=28, value=1, key="print_b_start")
        with p_col3:
            baris_akhir_cetak = st.number_input("Sampai Baris", min_value=1, max_value=28, value=28, key="print_b_end")
        with p_col4:
            mode_urutan = st.selectbox(
                "Urutan Cetak",
                ["Per Baris (A-1, B-1 ... G-28)", "Per Kolom (A-1, A-2 ... G-28)"],
                key="print_sort_mode"
            )

        if pilih_kolom_cetak and baris_awal_cetak <= baris_akhir_cetak:
            kolom_terurut = [k for k in KOLOM_RACKING_AG if k in pilih_kolom_cetak]
            rentang_baris = range(int(baris_awal_cetak), int(baris_akhir_cetak) + 1)
            if mode_urutan.startswith("Per Baris"):
                target_lokasi_list = [f"{k}-{b}" for b in rentang_baris for k in kolom_terurut if is_rack_exist(k, b)]
            else:
                target_lokasi_list = [f"{k}-{b}" for k in kolom_terurut for b in rentang_baris if is_rack_exist(k, b)]
        elif baris_awal_cetak > baris_akhir_cetak:
            st.error("❌ 'Dari Baris' tidak boleh lebih besar dari 'Sampai Baris'.")

    sertakan_kosong = st.checkbox("Sertakan kartu untuk rak kosong", value=False, key="print_include_empty")
    format_kartu_rx = st.radio(
        "Format Kartu:",
        ["📝 Kartu Stok (ada kolom Sisa)", "📋 Format Lapangan (seperti kartu Excel gudang)", "📄 Format Lama (1 kartu per item + konversi pcs)"],
        horizontal=True, key="print_format_kartu_rx",
    )

    if target_lokasi_list and format_kartu_rx.startswith("📝"):
        hanya_penuh = st.checkbox("Hanya rak yang sudah penuh (sisa slot 0–2)", value=False, key="print_hanya_penuh")
        rak_ks = []
        for loc in target_lokasi_list:
            k_id, b_str = loc.split('-')
            info_rak = matrix_info.get((k_id, int(b_str)), {})
            if not info_rak.get('exist'):
                continue
            kartu_ks = kartu_stok_dari_info(k_id, int(b_str), info_rak, product_col)
            if (not kartu_ks[1] and not sertakan_kosong) or (hanya_penuh and not kartu_ks[2]):
                continue
            rak_ks.append(kartu_ks)
        if rak_ks:
            st.success(f"✅ Siap cetak: **{len(rak_ks)} rak**, sekitar {_ks.perkiraan_halaman(rak_ks)} halaman.")
            components.html(_ks.render_html(rak_ks, get_waktu_jkt().strftime("%d-%m-%Y %H:%M")), height=650, scrolling=True)
        else:
            st.info("Tidak ada rak yang cocok dengan pilihan ini.")

    elif target_lokasi_list and format_kartu_rx.startswith("📋"):
        lorong_list_rx, baris_csv_rx = [], []
        for loc in target_lokasi_list:
            k_id, b_str = loc.split('-')
            b_num = int(b_str)
            info_rak = matrix_info.get((k_id, b_num), {})
            if not info_rak.get('exist'):
                continue
            rows_rx = kartu_lapangan_dari_df(k_id, b_num, info_rak['df_sub'], product_col)
            if not rows_rx and not sertakan_kosong:
                continue
            lorong_list_rx.append((b_num, k_id, rows_rx))
            baris_csv_rx.extend(rows_rx)
        if lorong_list_rx:
            info_l1, info_l2 = st.columns([2, 1])
            with info_l1:
                jml_isi_rx = sum(1 for _, _, r in lorong_list_rx if r)
                st.success(f"✅ Siap Cetak: **{len(lorong_list_rx)} lorong** ({jml_isi_rx} terisi, {len(lorong_list_rx) - jml_isi_rx} kosong).")
            with info_l2:
                if baris_csv_rx:
                    buf_rx = io.StringIO()
                    pd.DataFrame(baris_csv_rx).drop(columns=["_kiri_campur", "_kanan_campur", "_span_nama"], errors="ignore").to_csv(buf_rx, index=False, sep=";")
                    st.download_button(
                        label="⬇️ Unduh Kartu Lapangan (CSV)",
                        data=buf_rx.getvalue(),
                        file_name=f"Kartu_Racking_Lapangan_{get_waktu_jkt().strftime('%Y%m%d_%H%M')}.csv",
                        mime="text/csv",
                        width="stretch",
                    )
            ringkasan_rx = ", ".join(target_lokasi_list[:6]) + (f" (+{len(target_lokasi_list)-6} lainnya)" if len(target_lokasi_list) > 6 else "")
            satu_hal_rx = st.checkbox("1 lorong per halaman (untuk ditempel di tiap rak)", value=True, key="print_lap_per_hal_rx")
            components.html(
                render_kartu_lapangan_html(lorong_list_rx, f"Kartu Racking: {ringkasan_rx}",
                                           get_waktu_jkt().strftime("%d-%m-%Y %H:%M WIB"), satu_per_halaman=satu_hal_rx),
                height=650, scrolling=True,
            )
        else:
            st.info("ℹ️ Seluruh lokasi yang dipilih sedang kosong (centang 'Sertakan kartu untuk rak kosong' jika tetap ingin mencetak).")

    elif target_lokasi_list:
        semua_kartu = []
        for loc in target_lokasi_list:
            k_id, b_str = loc.split('-')
            b_num = int(b_str)
            info_rak = matrix_info.get((k_id, b_num), {})
            if info_rak.get('exist'):
                kartu_rak = build_picking_cards(k_id, b_num, info_rak['df_sub'], product_col)
                for krt in kartu_rak:
                    if krt['Is_Empty'] and not sertakan_kosong:
                        continue
                    semua_kartu.append(krt)

        if semua_kartu:
            info_c1, info_c2 = st.columns([2, 1])
            with info_c1:
                jml_isi = sum(1 for c in semua_kartu if not c['Is_Empty'])
                jml_kosong = sum(1 for c in semua_kartu if c['Is_Empty'])
                st.success(f"✅ Siap Cetak: **{len(semua_kartu)} Kartu Item** dari **{len(target_lokasi_list)} Lokasi** ({jml_isi} Kartu Terisi, {jml_kosong} Kartu Kosong).")
            with info_c2:
                csv_rows = []
                for c in semua_kartu:
                    if c['Is_Empty']:
                        csv_rows.append({
                            'Lokasi': c['Lokasi'], 'Part Number': '-', 'Nama Produk': 'RAK KOSONG',
                            'Lot Number': '-', 'Komposisi Campur': '-', 'Range Pallet Ke': '-', 'Qty Fisik': '0',
                            'Rincian Konversi': '-', 'Total Pcs': 0
                        })
                    else:
                        for ld in c['Detail Lot']:
                            csv_rows.append({
                                'Lokasi': c['Lokasi'], 'Part Number': c['Part Number'], 'Nama Produk': c['Nama Produk'],
                                'Lot Number': ld['lot'], 'Komposisi Campur': ld.get('campur_info') or '-',
                                'Range Pallet Ke': ld['pallet_range'],
                                'Qty Fisik': ld['qty_str'], 'Rincian Konversi': ld['rumus_lot'],
                                'Total Pcs': ld['pcs']
                            })
                df_print_csv = pd.DataFrame(csv_rows)
                csv_print_buf = io.StringIO()
                df_print_csv.to_csv(csv_print_buf, index=False, sep=";")
                st.download_button(
                    label="⬇️ Unduh Data Kartu (CSV)",
                    data=csv_print_buf.getvalue(),
                    file_name=f"Kartu_Racking_{get_waktu_jkt().strftime('%Y%m%d_%H%M')}.csv",
                    mime="text/csv",
                    width="stretch"
                )

            ringkasan_judul = ", ".join(target_lokasi_list[:6]) + (f" (+{len(target_lokasi_list)-6} lainnya)" if len(target_lokasi_list) > 6 else "")
            judul_dok = f"Kartu Racking: {ringkasan_judul}"
            waktu_skrg = get_waktu_jkt().strftime("%d-%m-%Y %H:%M WIB")
            html_cetak = render_print_html(semua_kartu, judul_dok, waktu_skrg)
            components.html(html_cetak, height=650, scrolling=True)
        else:
            st.info("ℹ️ Seluruh lokasi yang dipilih sedang kosong (centang 'Sertakan kartu untuk rak kosong' jika tetap ingin mencetak kartu kosong).")

# ==========================================================
# TAB 3: LOG MUTASI & REVERSAL TRANSAKSI SALAH
# ==========================================================
if menu_rx == MENU_RX[2]:
    st.markdown("### 📊 Laporan Riwayat Mutasi & Reversal")
    st.caption("Total Pcs otomatis dihitung ulang mengikuti Master_Produk.csv terbaru. Gunakan fitur Reversal untuk membatalkan transaksi outbound/inbound yang keliru.")

    hari_ini_jkt = get_waktu_jkt().date()
    c_tgl1, c_tgl2 = st.columns(2)
    with c_tgl1:
        tgl_mulai = st.date_input("Dari Tanggal", value=hari_ini_jkt, max_value=hari_ini_jkt, key="log_tgl_mulai")
    with c_tgl2:
        tgl_selesai = st.date_input("Sampai Tanggal", value=hari_ini_jkt, min_value=tgl_mulai, max_value=hari_ini_jkt, key="log_tgl_selesai")

    c_opt1, c_opt2 = st.columns(2)
    with c_opt1:
        tampilkan_ket_gabungan = st.checkbox(
            "Tampilkan kolom 'Keterangan' gabungan (untuk arsip lama)",
            value=False,
            key="chk_show_ket_gabungan"
        )
    with c_opt2:
        filter_arus = st.multiselect(
            "Filter Arus Transaksi (Opsional):",
            options=["MASUK", "KELUAR", "PINDAH", "KOREKSI"],
            default=[],
            key="filter_arus_log"
        )

    if st.button("Racik Laporan Mutasi Sekarang", type="primary", key="btn_load_log_mutasi"):
        with st.spinner("Menarik data log mutasi dari Supabase & menyesuaikan konversi Master..."):
            try:
                start_utc = (datetime.combine(tgl_mulai, datetime.min.time(), tzinfo=timezone.utc) - timedelta(hours=7)).isoformat()
                end_utc = (datetime.combine(tgl_selesai, datetime.max.time(), tzinfo=timezone.utc) - timedelta(hours=7)).isoformat()

                res_logs = (
                    supabase.table(TBL_LOG_MUTASI)
                    .select("*")
                    .gte("waktu_transaksi", start_utc)
                    .lte("waktu_transaksi", end_utc)
                    .order("waktu_transaksi", desc=True)
                    .limit(5000)
                    .execute()
                )

                raw_log_records = []
                for r in (res_logs.data or []):
                    dt_utc = pd.to_datetime(r.get('waktu_transaksi'), utc=True, errors='coerce')
                    waktu_wib_str = (dt_utc + timedelta(hours=7)).strftime("%Y-%m-%d %H:%M:%S") if pd.notna(dt_utc) else ""
                    jenis_val = clean_str(r.get('jenis_transaksi'))
                    arus_val = clean_str(r.get('arus')) or tentukan_arus_log(jenis_val)
                    tuj_val = clean_str(r.get('tujuan_kategori')) or clean_str(r.get('keterangan'))
                    det_val = clean_str(r.get('detail_sistem'))

                    raw_log_records.append({
                        '_doc_id': r.get('id'),
                        'Waktu Transaksi': waktu_wib_str,
                        'Arus': arus_val,
                        'Jenis Transaksi': jenis_val,
                        'Lokasi Rak': clean_str(r.get('lokasi_rak')),
                        'Part Number': clean_str(r.get('part_number')),
                        'Nama Produk': clean_str(r.get('nama_produk')),
                        'No Lot': clean_str(r.get('lot_number')) or "-",
                        'Mutasi Pallet': safe_float(r.get('mutasi_pallet'), 0.0),
                        'Mutasi Pecahan (Dus/Sak)': safe_float(r.get('mutasi_pecahan'), 0.0),
                        'Mutasi Eceran (Pcs)': safe_float(r.get('total_pcs') or r.get('mutasi_eceran'), 0.0),
                        'Tujuan / Kategori': tuj_val,
                        'Detail Sistem': det_val,
                        'Keterangan': clean_str(r.get('keterangan')),
                    })

                st.session_state['log_loaded_records'] = raw_log_records
                if not raw_log_records:
                    st.info("Tidak ada catatan mutasi pada rentang tanggal tersebut.")
            except Exception as e:
                _err.catat("rx_2d.py · gagal memuat log mutasi", e)
                st.error(f"Gagal memuat log mutasi: {e}")

    if st.session_state.get('log_loaded_records'):
        df_log_raw = pd.DataFrame(st.session_state['log_loaded_records'])
        df_master_log = load_master_produk()
        df_log = hitung_ulang_pcs_log(df_log_raw.copy(), df_master_log)

        if filter_arus:
            df_log = df_log[df_log['Arus'].isin(filter_arus)]

        target_cols = [
            "Waktu Transaksi", "Arus", "Jenis Transaksi", "Lokasi Rak",
            "Part Number", "Nama Produk", "No Lot",
            "Mutasi Pallet", "Mutasi Pecahan (Dus/Sak)",
            "Total Pcs (Master Terbaru)", "Status Konversi",
            "Tujuan / Kategori", "Detail Sistem"
        ]
        if tampilkan_ket_gabungan:
            target_cols.append("Keterangan")

        avail_cols = [c for c in target_cols if c in df_log.columns]
        df_log_display = df_log[avail_cols]

        jml_recalc = int((df_log_display['Status Konversi'].str.startswith("Master Baru")).sum()) if 'Status Konversi' in df_log_display.columns else 0
        st.dataframe(df_log_display, hide_index=True, width="stretch", height=320)

        csv_log_buffer = io.StringIO()
        df_log_display.to_csv(csv_log_buffer, index=False, sep=";")
        info_recalc = f" | **{jml_recalc} baris** disesuaikan dengan Master terbaru" if jml_recalc > 0 else ""
        st.success(f"✅ Menampilkan **{len(df_log_display)}** catatan mutasi{info_recalc}.")
        st.download_button(
            label="⬇️ Unduh Laporan Mutasi",
            data=csv_log_buffer.getvalue(),
            file_name=f"Mutasi_WMS_{tgl_mulai.strftime('%Y%m%d')}_{tgl_selesai.strftime('%Y%m%d')}.csv",
            mime="text/csv"
        )

        # --- PANEL REVERSAL TRANSAKSI SALAH ---
        st.divider()
        with st.expander("⏪ Batalkan / Balikkan Transaksi Salah (Reversal Mutasi)", expanded=False):
            st.caption("Pilih transaksi `KELUAR` (Outbound/WIP) atau `MASUK` (Inbound) yang keliru.")

            kandidat_rev = []
            kunci_direversal = kt.kunci_sudah_direversal(st.session_state['log_loaded_records'])
            for r_log in st.session_state['log_loaded_records']:
                if not kt.bisa_direversal(r_log, kunci_direversal):
                    continue
                arus_r = clean_str(r_log.get('Arus')) or tentukan_arus_log(r_log.get('Jenis Transaksi'))
                lok_r = clean_str(r_log.get('Lokasi Rak'))
                pn_r = clean_str(r_log.get('Part Number')).upper()
                jenis_r = clean_str(r_log.get('Jenis Transaksi'))
                m_pal = safe_int(r_log.get('Mutasi Pallet'), 0)
                m_pec = safe_int(r_log.get('Mutasi Pecahan (Dus/Sak)'), 0)
                m_pcs = safe_int(r_log.get('Mutasi Eceran (Pcs)'), 0)

                if (arus_r in ["KELUAR", "MASUK"]
                        and re.fullmatch(r'[A-GS]-\d{1,2}', lok_r)
                        and pn_r and pn_r != "-"
                        and "REVERSAL" not in jenis_r.upper()
                        and (m_pal > 0 or m_pec > 0 or m_pcs > 0)):
                    sat_r = get_satuan_kemasan(pn_r)
                    lbl_rev = (
                        f"[{clean_str(r_log.get('Waktu Transaksi'))}] {arus_r} | {lok_r} | "
                        f"{clean_str(r_log.get('Nama Produk'))} (Lot: {clean_str(r_log.get('No Lot'))}) | "
                        f"{m_pal}P {m_pec} {sat_r} ({m_pcs:,} pcs) — {clean_str(r_log.get('Tujuan / Kategori'))}"
                    )
                    kandidat_rev.append((lbl_rev, r_log))

            if kandidat_rev:
                pilih_rev_lbl = st.selectbox(
                    "Pilih Transaksi yang Akan Dibalikkan:",
                    options=[x[0] for x in kandidat_rev],
                    key="select_reversal_tx"
                )
                alasan_rev = st.text_input(
                    "Alasan Reversal (Wajib diisi):",
                    placeholder="Cth: Salah input qty outbound customer MAS",
                    key="input_alasan_reversal"
                )
                target_log = next(x[1] for x in kandidat_rev if x[0] == pilih_rev_lbl)

                if st.button("⏪ Eksekusi Reversal Sekarang", type="primary", key="btn_exec_reversal"):
                    if not clean_str(alasan_rev):
                        st.error("⚠️ Alasan reversal wajib diisi untuk jejak audit!")
                    else:
                        lok_parts = clean_str(target_log.get('Lokasi Rak')).split("-")
                        rk_kol, rk_baris = lok_parts[0], safe_int(lok_parts[1])
                        rk_pn = clean_str(target_log.get('Part Number')).upper()
                        rk_nama = clean_str(target_log.get('Nama Produk'))
                        rk_lot = clean_str(target_log.get('No Lot'))
                        rk_arus = clean_str(target_log.get('Arus')) or tentukan_arus_log(target_log.get('Jenis Transaksi'))
                        rk_pal = safe_int(target_log.get('Mutasi Pallet'), 0)
                        rk_pec = safe_int(target_log.get('Mutasi Pecahan (Dus/Sak)'), 0)
                        rk_pcs_tot = safe_int(target_log.get('Mutasi Eceran (Pcs)'), 0)
                        cat_campur_rev = reconstruct_tag_campur_from_log(target_log)
                        lot_porsi_rev = lot_tunggal_dari_porsi_log(target_log)
                        if lot_porsi_rev:
                            rk_lot = lot_porsi_rev
                        # Palet campur utuh yang dikembalikan tetap membawa tag komposisinya
                        cat_utuh_rev = cat_campur_rev if (cat_campur_rev and rk_pal == 1) else ''

                        isi_p_rev, pcs_s_rev = get_master_konversi(df_master_log, rk_pn)
                        if isi_p_rev > 0 and pcs_s_rev > 0:
                            sisa_rem_pcs = max(0, rk_pcs_tot - (rk_pal * isi_p_rev) - (rk_pec * pcs_s_rev))
                            rk_ec_only = sisa_rem_pcs
                        else:
                            rk_ec_only = rk_pcs_tot if (rk_pal == 0 and rk_pec == 0) else 0

                        fresh_rev = load_kolom_from_supabase(rk_kol)
                        ver_rev = st.session_state['kolom_versions'].get(rk_kol)
                        working_rev = copy.deepcopy(fresh_rev)
                        baris_rev = get_baris_records(working_rev, rk_baris, only_valid=True)
                        lain_rev = [d for d in working_rev if not is_same_baris(d, rk_baris)]

                        sukses_rev, err_rev = True, ""
                        combined_baris = []
                        if rk_arus == "KELUAR":
                            rest_records = [
                                {
                                    'Kolom': rk_kol, 'Baris': float(rk_baris), 'Pallet Ke': 0.0,
                                    'Part Number': rk_pn, 'Lot Number': rk_lot, 'Nama Produk': rk_nama,
                                    'Status': 'Terisi', 'Keterangan': '', 'Catatan': cat_utuh_rev,
                                    'Approval QC': '', 'Jadwal Kirim': '', 'Target Penerima': ''
                                }
                                for _ in range(rk_pal)
                            ]
                            if rk_pec > 0 or rk_ec_only > 0:
                                merged = False
                                if not cat_campur_rev:
                                    for item_ex in baris_rev:
                                        if (clean_str(item_ex.get('Part Number')).upper() == rk_pn
                                                and clean_str(item_ex.get('Lot Number')) == rk_lot
                                                and ('Pecahan' in clean_str(item_ex.get('Keterangan')) or 'Eceran' in clean_str(item_ex.get('Keterangan')))):
                                            ex_p, ex_e = parse_keterangan(item_ex.get('Keterangan'))
                                            item_ex['Keterangan'] = format_keterangan(ex_p + rk_pec, ex_e + rk_ec_only)
                                            merged = True
                                            break
                                if not merged:
                                    rest_records.append({
                                        'Kolom': rk_kol, 'Baris': float(rk_baris), 'Pallet Ke': 0.0,
                                        'Part Number': rk_pn, 'Lot Number': rk_lot, 'Nama Produk': rk_nama,
                                        'Status': 'Terisi', 'Keterangan': format_keterangan(rk_pec, rk_ec_only),
                                        'Catatan': (cat_campur_rev if rk_pal == 0 else ''), 'Approval QC': '', 'Jadwal Kirim': '', 'Target Penerima': ''
                                    })
                            baris_sorted = sorted(baris_rev, key=lambda x: safe_float(x.get('Pallet Ke'), 0.0))
                            # Kembalikan ke sisi tempat barang diambil (log baru mencatat 'Sisi Ambil';
                            # log lama dulu dipotong dari BELAKANG)
                            if sisi_ambil_dari_log(target_log) == "DEPAN":
                                combined_baris = update_bayangan_baris(rest_records + baris_sorted, rk_kol, rk_baris)
                            else:
                                combined_baris = update_bayangan_baris(baris_sorted + rest_records, rk_kol, rk_baris)
                        else:
                            # Tarik stok inbound yang salah: cocokkan Part Number + Lot saja (palet bayangan &
                            # beda catatan ikut terhitung), ditarik dari sisi tempat palet tersebut masuk.
                            sisi_masuk_rev = sisi_masuk_dari_log(target_log)
                            stok_sebelum = hitung_ringkasan_stok_lot(baris_rev, df_master_log).get((rk_pn, rk_lot))
                            updated_baris, err_c = tarik_stok_reversal_inbound(
                                baris_rev, rk_pn, rk_lot, rk_pal, rk_pec, rk_ec_only, sisi_masuk_rev,
                                unit_per_pallet=(isi_p_rev // pcs_s_rev) if (isi_p_rev > 0 and pcs_s_rev > 0) else 0
                            )
                            if err_c or not stok_sebelum:
                                sukses_rev, err_rev = False, f"❌ Reversal dibatalkan di Rak {rk_kol}-{rk_baris}: {err_c or 'stok lot tidak ditemukan.'}"
                            else:
                                # Pengecekan akhir: stok lot harus berkurang TEPAT sejumlah transaksi yang dibalik
                                stok_sesudah = hitung_ringkasan_stok_lot(updated_baris, df_master_log).get(
                                    (rk_pn, rk_lot), {'utuh': 0, 'dus': 0, 'pcs_ec': 0, 'tot_pcs': 0}
                                )
                                if isi_p_rev > 0:
                                    harus_turun = (rk_pal * isi_p_rev) + (rk_pec * pcs_s_rev) + rk_ec_only
                                    turun_aktual = stok_sebelum['tot_pcs'] - stok_sesudah['tot_pcs']
                                    cocok_rev = (turun_aktual == harus_turun)
                                else:
                                    turun_aktual = stok_sebelum['utuh'] - stok_sesudah['utuh']
                                    harus_turun = rk_pal
                                    cocok_rev = (turun_aktual == harus_turun)
                                if not cocok_rev:
                                    sukses_rev, err_rev = False, (
                                        f"❌ Reversal dibatalkan: stok Lot {rk_lot} hanya bisa berkurang {turun_aktual:,} "
                                        f"dari seharusnya {harus_turun:,}. Periksa data rak lewat menu Koreksi."
                                    )
                                else:
                                    combined_baris = update_bayangan_baris(updated_baris, rk_kol, rk_baris)

                        if not sukses_rev:
                            st.error(err_rev)
                        else:
                            try:
                                save_kolom_to_supabase(rk_kol, lain_rev + combined_baris, expected_version=ver_rev)
                                jenis_jurnal_rev = "REVERSAL OUTBOUND (Pengembalian Stok)" if rk_arus == "KELUAR" else "REVERSAL INBOUND (Tarik Stok)"
                                det_jurnal_rev = f"Membalikkan transaksi [{clean_str(target_log.get('Waktu Transaksi'))}] | Alasan: {clean_str(alasan_rev)}"
                                catat_log_mutasi(
                                    jenis_jurnal_rev, rk_kol, rk_baris, rk_nama, rk_pn, rk_lot,
                                    rk_pal, rk_pec, rk_ec_only,
                                    keterangan=det_jurnal_rev,
                                    tujuan_kategori=f"REVERSAL: {clean_str(alasan_rev)}",
                                    detail_sistem=det_jurnal_rev,
                                    total_pcs=rk_pcs_tot
                                )
                                # Log asli ditandai agar tidak bisa di-reversal dua kali; outbound jadwal (LTOut2)
                                # ikut mengurangi realisasi jadwal pengiriman.
                                snap_jdw_rev = []
                                if rk_arus == "KELUAR":
                                    jd_rev = kt.jadwal_dari_log(target_log)
                                    if jd_rev:
                                        try:
                                            snap_jdw_rev = kt.kurangi_realisasi_jadwal(
                                                supabase, TBL_JADWAL_PENGIRIMAN, jd_rev[0], jd_rev[1], rk_pn,
                                                rk_pal, rk_pec, rk_pcs_tot,
                                                unit_per_pallet=(isi_p_rev // pcs_s_rev) if (isi_p_rev > 0 and pcs_s_rev > 0) else 0,
                                            )
                                        except Exception as e_j:
                                            _err.catat("rx_2d.py · utama", e_j)
                                            st.toast(f"⚠️ Realisasi jadwal gagal dikoreksi: {e_j}", icon="⚠️")
                                try:
                                    kt.tandai_sudah_direversal(supabase, TBL_LOG_MUTASI, target_log.get('_doc_id'))
                                except Exception:
                                    pass
                                st.session_state['undo_extra_pending'] = {
                                    'lepas_tanda_reversal': target_log.get('_doc_id'),
                                    'jadwal_snapshot': snap_jdw_rev,
                                }
                                clear_all_rak_caches()
                                st.session_state['log_loaded_records'] = []
                                st.session_state.update({
                                    'undo_dict': {rk_kol: copy.deepcopy(fresh_rev)},
                                    'undo_jadwal_ops': [],
                                    'action_msg': f"Reversal berhasil di Rak {rk_kol}-{rk_baris} ({rk_nama} Lot {rk_lot})",
                                    'action_status': 'DONE'
                                })
                                st.rerun()
                            except Exception as e:
                                _err.catat("rx_2d.py · gagal menyimpan reversal", e)
                                st.error(f"❌ Gagal menyimpan reversal: {e}")
            else:
                st.info("Tidak ada transaksi MASUK/KELUAR pada lokasi rak spesifik dalam daftar di atas yang dapat di-reversal.")

    st.divider()
    with st.expander("🗑️ Bersihkan Log Mutasi Lama (Hemat Storage Supabase)"):
        st.warning("⚠️ Pastikan Anda sudah mengunduh laporan CSV di atas sebagai arsip sebelum menghapus data dari database!")
        batas_default = hari_ini_jkt - timedelta(days=90)
        tgl_batas_hapus = st.date_input(
            "Hapus seluruh log SEBELUM tanggal:",
            value=batas_default,
            max_value=hari_ini_jkt,
            key="tgl_batas_hapus"
        )
        konfirmasi_hapus = st.checkbox(f"Saya sudah backup CSV dan yakin menghapus log sebelum {tgl_batas_hapus.strftime('%d-%m-%Y')}.", key="chk_konf_hapus_log")

        if st.button("🗑️ Hapus Log Lama", type="secondary", disabled=not konfirmasi_hapus, key="btn_hapus_log_lama"):
            with st.spinner("Menghapus log mutasi lama dari Supabase..."):
                try:
                    cutoff_utc = (datetime.combine(tgl_batas_hapus, datetime.min.time(), tzinfo=timezone.utc) - timedelta(hours=7)).isoformat()
                    del_res = (
                        supabase.table(TBL_LOG_MUTASI)
                        .delete()
                        .lt("waktu_transaksi", cutoff_utc)
                        .execute()
                    )
                    jml_terhapus = len(del_res.data or [])
                    st.success(f"✅ Berhasil menghapus **{jml_terhapus}** baris log mutasi lama.")
                except Exception as e:
                    _err.catat("rx_2d.py · gagal menghapus log", e)
                    st.error(f"Gagal menghapus log: {e}")

# ==========================================================
# TAB 4: JADWAL PENGIRIMAN OUTBOUND (PPIC — PER CUSTOMER)
# ==========================================================
if menu_rx == MENU_RX[3]:
    if not st.session_state.get('plot_authenticated', False):
        st.markdown("### 🔒 Akses Terbatas — Jadwal Outbound")
        st.info("Halaman ini dilindungi password. Silakan masukkan password Admin untuk membuat atau mengelola jadwal pengiriman.")

        with st.form("form_login_jadwal_outbound", clear_on_submit=False):
            col_auth1, col_auth2 = st.columns([2, 1])
            with col_auth1:
                pwd_plot_input = st.text_input(
                    "Password Akses Jadwal Outbound:",
                    type="password",
                    placeholder="Masukkan password...",
                    key="pwd_plot_tab_input"
                )
            with col_auth2:
                st.write("")
                st.write("")
                btn_login_plot = st.form_submit_button(
                    "🔓 Buka Akses",
                    type="primary",
                    width="stretch"
                )

        if btn_login_plot:
            # Password PPIC diambil dari Streamlit Secrets (repo public -> jangan tulis password di kode).
            # Secrets TOML (paling atas): ppic_password = "...";  jika kosong, memakai wms_password.
            try:
                pwd_ppic = str(st.secrets.get("ppic_password", "") or st.secrets.get("wms_password", "")).strip()
            except Exception:
                pwd_ppic = ""
            if not pwd_ppic:
                st.error("❌ Password akses belum diatur di Secrets. Hubungi admin.")
            elif hmac.compare_digest(str(pwd_plot_input or "").strip(), pwd_ppic):
                st.session_state['plot_authenticated'] = True
                st.rerun()
            else:
                st.error("❌ Password salah! Akses ditolak.")
    else:
        col_hd_pl1, col_hd_pl2 = st.columns([4, 1])
        with col_hd_pl1:
            st.markdown("### 📅 Buat Jadwal Pengiriman Outbound")
        with col_hd_pl2:
            if st.button("🔒 Kunci Tab", width="stretch", key="btn_lock_plot_tab"):
                st.session_state['plot_authenticated'] = False
                st.rerun()

        st.caption(
            "Admin menjadwalkan **Tanggal Kirim**, **Item Produk**, serta **Daftar Customer & Kebutuhan Qty**. "
            "Setiap customer otomatis disimpan sebagai baris target terpisah di `jadwal_pengiriman` agar **QC** dapat memetakan "
            "Diagram Venn Lot per customer dan **Outbound** membatasi pengeluaran sesuai permintaan masing-masing."
        )

        render_daftar_tambahan()
        render_tempel_jadwal_csd(df)
        with st.expander("✍️ Input satu item (manual) — palet manual / produk di luar sheet CSD", expanded=False):

            df_master_plot = load_master_produk()
            if df_master_plot.empty:
                st.error("❌ Master_Produk.csv tidak ditemukan atau kosong.")
            else:
                df_master_plot = df_master_plot.dropna(subset=['Nama Barang', 'Part Number']).copy()
                df_master_plot['Part_Clean'] = df_master_plot['Part Number'].apply(clean_str).str.upper()
                # Botol (area luar rak) dijadwalkan lewat "Tempel dari Jadwal CSD"
                df_master_plot = df_master_plot[~df_master_plot['Part_Clean'].apply(_ak.is_luar_rak)].copy()
                df_master_plot['Nama_Clean'] = df_master_plot['Nama Barang'].apply(clean_str)
                df_master_plot['Display_Option'] = df_master_plot['Part_Clean'] + " — " + df_master_plot['Nama_Clean']
                df_master_plot = df_master_plot.drop_duplicates(subset=['Part_Clean']).sort_values('Part_Clean').reset_index(drop=True)

                c_top_j1, c_top_j2 = st.columns([1.2, 2.3])
                with c_top_j1:
                    tgl_kirim_input = st.date_input(
                        "1. Tanggal Jadwal Kirim:",
                        value=get_waktu_jkt().date() + timedelta(days=1),
                        format="DD/MM/YYYY",
                        key="plot_tgl_kirim"
                    )
                with c_top_j2:
                    opsi_produk_plot = df_master_plot['Display_Option'].tolist()
                    pilih_opsi_plot = st.selectbox(
                        "2. Pilih Item Produk (Ketik Part Number atau Nama Barang):",
                        options=opsi_produk_plot,
                        key="plot_single_item_sel"
                    )

                row_m_plot = df_master_plot[df_master_plot['Display_Option'] == pilih_opsi_plot].iloc[0]
                part_plot_clean = row_m_plot['Part_Clean']
                pilih_item_plot = row_m_plot['Nama_Clean']
                satuan_plot = get_satuan_kemasan(part_plot_clean)
                isi_pallet_master, pcs_satuan_master = get_master_konversi(df_master_plot, part_plot_clean)

                # Info ketersediaan stok bebas & stok Released QC di gudang (Read-Only dari cache df)
                stok_info = hitung_ringkasan_stok_bebas_item(df, part_plot_clean, isi_pallet_master, pcs_satuan_master)
                bebas_pec_txt = f" + {stok_info['bebas_d']} {satuan_plot}" if stok_info['bebas_d'] > 0 else ""
                rel_txt = (
                    f" | Sudah Released QC: **{stok_info['released_p']}P**"
                    + (f"+{stok_info['released_d']}{satuan_plot}" if stok_info['released_d'] > 0 else "")
                    if (stok_info['released_p'] > 0 or stok_info['released_d'] > 0)
                    else ""
                )
                kunci_txt = (
                    f" | Terkunci Jadwal Lama: **{stok_info['terkunci_p']}P**"
                    + (f"+{stok_info['terkunci_d']}{satuan_plot}" if stok_info['terkunci_d'] > 0 else "")
                    if (stok_info['terkunci_p'] > 0 or stok_info['terkunci_d'] > 0)
                    else ""
                )
                st.caption(
                    f"📦 **Info Stok Gudang (`{part_plot_clean}`):** "
                    f"Total Stok Pool: **{stok_info['bebas_p']} Palet{bebas_pec_txt}** "
                    f"(*{stok_info['bebas_pcs']:,} pcs*){rel_txt}{kunci_txt}"
                    + (f" | 🛑 HOLD (tidak dihitung): **{stok_info.get('hold_p', 0)}P**"
                       + (f"+{stok_info.get('hold_d', 0)}{satuan_plot}" if stok_info.get('hold_d', 0) > 0 else "")
                       if (stok_info.get('hold_p', 0) or stok_info.get('hold_d', 0)) else "")
                )

                mode_input_plot = st.radio(
                    "Satuan Input Kebutuhan Delivery:",
                    [
                        "🔢 Input dalam Pcs (Otomatis Konversi ke Palet + Dus/Sak)",
                        "📦 Input Manual Palet Utuh & Dus/Sak"
                    ],
                    horizontal=True,
                    key="plot_mode_satuan"
                )

                # +1 Palet Buffer DIHAPUS: kekurangan di lapangan kini ditangani Lot Cadangan QC,
                # koreksi "Fisik tidak sesuai" di LTOut2, dan Sisipan Hasil Produksi (target = order sebenarnya).
                pakai_buffer_1 = False
                catatan_ppic_input = st.text_input(
                    "📝 Catatan (Opsional):",
                    placeholder="Cth: Muat jam 08.00 WIB / Ekspedisi ...",
                    key="plot_catatan_ppic"
                )

                konversi_valid = True
                baris_tanpa_nama = False
                order_list = []  # kebutuhan TOTAL per customer (sebelum dikurangi luar rak & sebelum buffer)

                st.markdown("**3. Daftar Customer & Kebutuhan Pengiriman (Tambah Baris `+` untuk Multi-Customer)**")

                if mode_input_plot.startswith("🔢"):
                    df_init_pool_pcs = pd.DataFrame([
                        {"Nama Penerima": "", "Kebutuhan (Pcs)": max(isi_pallet_master, 1000)}
                    ])
                    edited_pool_pcs = st.data_editor(
                        df_init_pool_pcs,
                        column_config={
                            "Nama Penerima": st.column_config.TextColumn(
                                "Nama Penerima / Customer",
                                help="Cth: PT Tirta Fresindo Jaya",
                                width="large"
                            ),
                            "Kebutuhan (Pcs)": st.column_config.NumberColumn(
                                "Kebutuhan (Pcs)",
                                min_value=0,
                                step=100,
                                format="%d"
                            ),
                        },
                        num_rows="dynamic",
                        hide_index=True,
                        width="stretch",
                        key="plot_pool_pcs_editor"
                    )

                    agg_cust_pcs = {}
                    for _, r_p in edited_pool_pcs.iterrows():
                        nm_p = clean_str(r_p.get("Nama Penerima"))
                        q_p = safe_int(r_p.get("Kebutuhan (Pcs)"), 0)
                        if q_p > 0 and not nm_p:
                            baris_tanpa_nama = True
                        if nm_p and q_p > 0:
                            k_nm = nm_p.upper()
                            if k_nm not in agg_cust_pcs:
                                agg_cust_pcs[k_nm] = {"nama": nm_p, "pcs": 0}
                            agg_cust_pcs[k_nm]["pcs"] += q_p

                    if isi_pallet_master <= 0:
                        konversi_valid = False
                        st.error(
                            f"❌ Data `Isi 1 Pallet (pcs)` untuk `{part_plot_clean}` belum terisi di `Master_Produk.csv`. "
                            f"Gunakan mode input manual."
                        )
                    elif not agg_cust_pcs:
                        konversi_valid = False
                    else:
                        for _, info_c in agg_cust_pcs.items():
                            hk = hitung_kebutuhan_palet_dus(int(info_c["pcs"]), isi_pallet_master, pcs_satuan_master)
                            order_list.append({
                                "nama_penerima": info_c["nama"],
                                "input_pcs": int(info_c["pcs"]),
                                "order_p": int(hk['palet_utuh']),
                                "order_d": int(hk['dus_sak']),
                                # Basis pengurangan luar rak = kebutuhan pcs riil customer
                                "order_pcs": int(info_c["pcs"]),
                            })
                else:
                    df_init_pool_man = pd.DataFrame([
                        {"Nama Penerima": "", "Palet Utuh": 1, "Pecahan": 0}
                    ])
                    edited_pool_man = st.data_editor(
                        df_init_pool_man,
                        column_config={
                            "Nama Penerima": st.column_config.TextColumn(
                                "Nama Penerima / Customer",
                                help="Cth: PT Tirta Fresindo Jaya",
                                width="large"
                            ),
                            "Palet Utuh": st.column_config.NumberColumn("Palet Utuh", min_value=0, step=1, format="%d"),
                            "Pecahan": st.column_config.NumberColumn(f"Pecahan ({satuan_plot.title()})", min_value=0, step=1, format="%d"),
                        },
                        num_rows="dynamic",
                        hide_index=True,
                        width="stretch",
                        key="plot_pool_man_editor"
                    )

                    agg_cust_man = {}
                    for _, r_m in edited_pool_man.iterrows():
                        nm_m = clean_str(r_m.get("Nama Penerima"))
                        p_m = safe_int(r_m.get("Palet Utuh"), 0)
                        d_m = safe_int(r_m.get("Pecahan"), 0)
                        if (p_m > 0 or d_m > 0) and not nm_m:
                            baris_tanpa_nama = True
                        if nm_m and (p_m > 0 or d_m > 0):
                            k_nm = nm_m.upper()
                            if k_nm not in agg_cust_man:
                                agg_cust_man[k_nm] = {"nama": nm_m, "p": 0, "d": 0}
                            agg_cust_man[k_nm]["p"] += p_m
                            agg_cust_man[k_nm]["d"] += d_m

                    if not agg_cust_man:
                        konversi_valid = False
                    else:
                        for _, info_m in agg_cust_man.items():
                            o_p = int(info_m["p"])
                            o_d = int(info_m["d"])
                            o_pcs = (o_p * isi_pallet_master) + (o_d * pcs_satuan_master) if isi_pallet_master > 0 else 0
                            order_list.append({
                                "nama_penerima": info_m["nama"],
                                "input_pcs": 0,
                                "order_p": o_p,
                                "order_d": o_d,
                                "order_pcs": int(o_pcs),
                            })

                if baris_tanpa_nama:
                    st.warning("⚠️ Ada baris dengan jumlah kebutuhan > 0 yang belum diisi **Nama Penerima**-nya.")

                # ------------------------------------------------------
                # 4. SISIPKAN PRODUK DARI LUAR RAK (OPSIONAL)
                # Barang lama yang sudah treatment / sortir dan berada di luar racking.
                # Jumlahnya memotong kebutuhan yang harus diambil dari rak.
                # ------------------------------------------------------
                luar_rak_map = {}  # NAMA_UPPER -> [{"lot": str, "qty": int}]
                luar_rak_error = []
                nama_cust_valid = [o["nama_penerima"] for o in order_list]

                pakai_luar_rak = st.checkbox(
                    "📦 4. Sisipkan Produk dari Luar Rak (Barang Treatment / Sortir)",
                    value=False,
                    help=(
                        "Centang jika sebagian kiriman diambil dari barang di luar racking. "
                        "Jumlahnya otomatis mengurangi tarikan dari rak, dan Outbound akan menampilkan "
                        "instruksi 'Wajib muat dari Area Oke Sortir'."
                    ),
                    key="plot_chk_luar_rak"
                )

                if pakai_luar_rak:
                    with st.container(border=True):
                        if pcs_satuan_master <= 0 and isi_pallet_master > 0:
                            st.error(
                                f"❌ Isi per {satuan_plot} untuk `{part_plot_clean}` belum ada di `Master_Produk.csv` "
                                f"(kolom `{_ak.kolom_isi_satuan(part_plot_clean)}`), "
                                f"sehingga jumlah {satuan_plot} dari luar rak tidak bisa dikonversi ke pcs."
                            )
                            konversi_valid = False
                        elif not nama_cust_valid:
                            st.info("Isi dulu daftar customer di Langkah 3, lalu tentukan sisipan luar rak per customer.")
                        else:
                            if isi_pallet_master > 0 and pcs_satuan_master > 0:
                                st.caption(
                                    f"📐 `1 {satuan_plot} = {pcs_satuan_master:,} pcs` • "
                                    f"`1 Palet = {isi_pallet_master // pcs_satuan_master} {satuan_plot}`. "
                                    f"No. Lot **opsional** (isi kalau tahu, format baku `1A1201221`); bila kosong, lot diisi operator Outbound saat muat."
                                )
                            df_init_luar = pd.DataFrame([
                                {"Nama Penerima": None, "Area": _plot.AREA_LUAR_RAK[0], "Lot Number": "", f"Jumlah ({satuan_plot.title()})": 0}
                            ])
                            edited_luar = st.data_editor(
                                df_init_luar,
                                column_config={
                                    "Nama Penerima": st.column_config.SelectboxColumn(
                                        "Untuk Customer",
                                        options=nama_cust_valid,
                                        width="large",
                                        help="Kosongkan bila hanya ada 1 customer (otomatis diarahkan ke customer tersebut).",
                                    ),
                                    "Area": st.column_config.SelectboxColumn(
                                        "Area", options=_plot.AREA_LUAR_RAK, required=True,
                                    ),
                                    "Lot Number": st.column_config.TextColumn(
                                        "No. Lot (opsional, isi kalau tahu)",
                                        help="Format: [Mesin 1-6][Grup A-D][Shift 1-3][DDMMYY], contoh 1A1201221 = Mesin 1, Grup A, Shift 1, 20-12-2021.",
                                        max_chars=12,
                                    ),
                                    f"Jumlah ({satuan_plot.title()})": st.column_config.NumberColumn(
                                        f"Jumlah ({satuan_plot.title()})", min_value=0, step=1, format="%d"
                                    ),
                                },
                                num_rows="dynamic",
                                hide_index=True,
                                width="stretch",
                                key="plot_luar_rak_editor"
                            )

                            nama_upper_valid = {n.upper(): n for n in nama_cust_valid}
                            lot_info_map = {}
                            for _, r_l in edited_luar.iterrows():
                                q_l = safe_int(r_l.get(f"Jumlah ({satuan_plot.title()})"), 0)
                                if q_l <= 0:
                                    continue
                                nm_l = clean_str(r_l.get("Nama Penerima"))
                                if not nm_l and len(nama_cust_valid) == 1:
                                    nm_l = nama_cust_valid[0]
                                lot_l = clean_str(r_l.get("Lot Number"))
                                if not nm_l or nm_l.upper() not in nama_upper_valid:
                                    luar_rak_error.append(f"Baris {q_l} {satuan_plot} belum dipilih customer-nya.")
                                    continue
                                if not lot_l or lot_l == "-":
                                    # Lot belum diketahui admin -> diisi operator di LTOut2 sesuai label fisik
                                    lot_l = "-"
                                else:
                                    cek_lot = validasi_format_lot(lot_l)
                                    if not cek_lot["valid"]:
                                        luar_rak_error.append(f"{nm_l}: {cek_lot['pesan']}")
                                        continue
                                    lot_l = cek_lot["lot"]
                                    lot_info_map[lot_l] = cek_lot["info"]
                                # Baris dobel (customer & lot sama) digabung jadi satu sisipan
                                area_l = clean_str(r_l.get("Area")) or _plot.AREA_LUAR_RAK[0]
                                daftar_cust = luar_rak_map.setdefault(nm_l.upper(), [])
                                sudah_ada = next((x for x in daftar_cust if x["lot"] == lot_l and x.get("area") == area_l), None)
                                if sudah_ada:
                                    sudah_ada["qty"] += q_l
                                else:
                                    daftar_cust.append({"lot": lot_l, "qty": q_l, "area": area_l})

                            if lot_info_map:
                                st.caption(
                                    "🔎 **Cek Lot:** " + "  |  ".join(
                                        f"`{lt}` = {inf}" for lt, inf in sorted(lot_info_map.items())
                                    )
                                )

                            # Bantuan: barang item ini yang pernah keluar ke HOLD QC (kandidat Oke Sortir)
                            df_hold_riw = riwayat_hold_qc_item(part_plot_clean)
                            if not df_hold_riw.empty:
                                st.markdown("**🛑 Riwayat HOLD QC item ini (60 hari terakhir)** — bantuan memilih barang Oke Sortir:")
                                st.dataframe(df_hold_riw, hide_index=True, width="stretch")

                # ------------------------------------------------------
                # HITUNG TARGET TARIKAN DARI RAK PER CUSTOMER
                # Target Rak = Kebutuhan Total - Luar Rak (+1 Palet Buffer bila masih ada tarikan rak)
                # ------------------------------------------------------
                customer_orders = []
                for o in order_list:
                    luar_items = luar_rak_map.get(o["nama_penerima"].upper(), [])
                    luar_unit = sum(x["qty"] for x in luar_items)
                    luar_pcs = luar_unit * pcs_satuan_master if pcs_satuan_master > 0 else 0

                    if luar_unit <= 0:
                        base_p, base_d = o["order_p"], o["order_d"]
                    elif isi_pallet_master > 0 and pcs_satuan_master > 0:
                        if luar_pcs > o["order_pcs"]:
                            luar_rak_error.append(
                                f"Luar rak untuk {o['nama_penerima']} ({luar_pcs:,} pcs) melebihi kebutuhannya ({o['order_pcs']:,} pcs)."
                            )
                            continue
                        hk_rak = hitung_kebutuhan_palet_dus(o["order_pcs"] - luar_pcs, isi_pallet_master, pcs_satuan_master)
                        base_p, base_d = hk_rak["palet_utuh"], hk_rak["dus_sak"]
                    else:
                        # Tanpa isi palet di master: potong langsung dari jumlah pecahan
                        if luar_unit > o["order_d"]:
                            luar_rak_error.append(
                                f"Luar rak untuk {o['nama_penerima']} ({luar_unit} {satuan_plot}) melebihi pecahan order ({o['order_d']} {satuan_plot})."
                            )
                            continue
                        base_p, base_d = o["order_p"], o["order_d"] - luar_unit

                    ada_tarikan_rak = (base_p > 0 or base_d > 0)
                    pakai_buf = pakai_buffer_1 and ada_tarikan_rak
                    tgt_p = base_p + (1 if pakai_buf else 0)
                    tgt_d = base_d
                    tgt_pcs = (tgt_p * isi_pallet_master) + (tgt_d * pcs_satuan_master) if isi_pallet_master > 0 else 0

                    customer_orders.append({
                        "nama_penerima": o["nama_penerima"],
                        "input_pcs": o["input_pcs"],
                        "order_p": o["order_p"],
                        "order_d": o["order_d"],
                        "luar_items": luar_items,
                        "luar_unit": int(luar_unit),
                        "luar_pcs": int(luar_pcs),
                        "base_p": int(base_p),
                        "base_d": int(base_d),
                        "pakai_buf": pakai_buf,
                        "tgt_p": int(tgt_p),
                        "tgt_d": int(tgt_d),
                        "tgt_pcs": int(tgt_pcs),
                    })

                if luar_rak_error:
                    konversi_valid = False
                    st.error("❌ Periksa sisipan luar rak:\n\n" + "\n".join(f"- {e}" for e in luar_rak_error))

                tot_target_p_all = sum(x["tgt_p"] for x in customer_orders)
                tot_target_d_all = sum(x["tgt_d"] for x in customer_orders)
                tot_target_pcs_all = sum(x["tgt_pcs"] for x in customer_orders)
                tot_luar_unit_all = sum(x["luar_unit"] for x in customer_orders)
                tot_luar_pcs_all = sum(x["luar_pcs"] for x in customer_orders)

                if konversi_valid and customer_orders:
                    satuan_info_str = f" | `1 {satuan_plot} = {pcs_satuan_master:,} pcs`" if pcs_satuan_master > 0 else ""
                    master_hdr = f"📐 **Konversi Master (`{part_plot_clean}`):** `1 Palet = {isi_pallet_master:,} pcs`{satuan_info_str}\n\n" if isi_pallet_master > 0 else ""
                    lines_preview = []
                    for co in customer_orders:
                        order_pec = f"+{co['order_d']}{satuan_plot}" if co['order_d'] > 0 else ""
                        tgt_pec = f" + **{co['tgt_d']} {satuan_plot}**" if co['tgt_d'] > 0 else ""
                        in_pcs_lbl = f"{co['input_pcs']:,} pcs ➔ " if co['input_pcs'] > 0 else ""
                        luar_lbl = ""
                        if co["luar_unit"] > 0:
                            luar_pcs_lbl = f" = {co['luar_pcs']:,} pcs" if co['luar_pcs'] > 0 else ""
                            luar_lbl = f" ➔ 📦 Luar Rak: **{co['luar_unit']} {satuan_plot}**{luar_pcs_lbl}"
                        buf_lbl = " *(+1P Buffer)*" if co["pakai_buf"] else ""
                        if co["tgt_p"] == 0 and co["tgt_d"] == 0:
                            rak_lbl = "Tarikan Rak: **0** *(100% dari luar rak)*"
                        else:
                            rak_lbl = f"Tarikan Rak: **{co['tgt_p']} Palet**{tgt_pec}{buf_lbl} (`{co['tgt_pcs']:,} pcs`)"
                        lines_preview.append(
                            f"- **{co['nama_penerima']}**: {in_pcs_lbl}Order `{co['order_p']}P{order_pec}`{luar_lbl} ➔ {rak_lbl}"
                        )
                    tot_pec_all_str = f" + **{tot_target_d_all} {satuan_plot}**" if tot_target_d_all > 0 else ""
                    tot_luar_str = (
                        f"\n\n📦 **Total dari Luar Rak:** **{tot_luar_unit_all} {satuan_plot}**"
                        + (f" (`{tot_luar_pcs_all:,} pcs`)" if tot_luar_pcs_all > 0 else "")
                        if tot_luar_unit_all > 0 else ""
                    )
                    st.info(
                        master_hdr
                        + "\n".join(lines_preview)
                        + f"\n\n📊 **Total Tarikan dari Rak ({len(customer_orders)} Customer):** "
                        + f"**{tot_target_p_all} Palet**{tot_pec_all_str} (`{tot_target_pcs_all:,} pcs`)"
                        + tot_luar_str
                    )

                    if stok_info['bebas_p'] < tot_target_p_all:
                        st.warning(
                            f"⚠️ Perhatian: Total tarikan rak **{tot_target_p_all} Palet** melebihi stok pool saat ini "
                            f"(**{stok_info['bebas_p']} Palet**). Jadwal tetap dapat disimpan bila menunggu hasil produksi masuk."
                        )

                if st.button("✅ Simpan Jadwal Pengiriman ke Database", type="primary", width="stretch", disabled=not konversi_valid, key="btn_simpan_plotting"):
                    tgl_kirim_str = tgl_kirim_input.strftime("%d-%m-%Y")
                    tgl_kirim_iso = tgl_kirim_input.isoformat()

                    if baris_tanpa_nama:
                        st.error("⚠️ Lengkapi terlebih dahulu Nama Penerima pada tabel di Langkah 3!")
                    elif not customer_orders:
                        st.error("⚠️ Minimal 1 Nama Penerima dan kebutuhan pengiriman wajib diisi!")
                    else:
                        with st.spinner("Menyimpan jadwal pengiriman per customer ke tabel jadwal_pengiriman..."):
                            try:
                                undo_ops_batch = []
                                tag_tb = (_plot.buat_tag_tambahan("", "Admin", get_waktu_jkt().strftime("%d/%m %H:%M"))
                                          if jadwal_sudah_berjalan(tgl_kirim_str) else "")
                                for co in customer_orders:
                                    cust_nm = co["nama_penerima"]
                                    c_tgt_p = co["tgt_p"]
                                    c_tgt_d = co["tgt_d"]
                                    c_tgt_pcs = co["tgt_pcs"]

                                    cat_parts = [
                                        f"Order: {co['order_p']}P" + (f"+{co['order_d']}{satuan_plot}" if co['order_d'] > 0 else "")
                                    ]
                                    if co["luar_unit"] > 0:
                                        cat_parts.append(
                                            f"Rak: {co['base_p']}P" + (f"+{co['base_d']}{satuan_plot}" if co['base_d'] > 0 else "")
                                        )
                                    if co["pakai_buf"]:
                                        cat_parts.append("+1P Buffer")
                                    if clean_str(catatan_ppic_input):
                                        cat_parts.append(clean_str(catatan_ppic_input))
                                    # Tag luar rak (dibaca LTOut2 & RQC) — satu tag per lot
                                    for it_l in co["luar_items"]:
                                        cat_parts.append(buat_tag_luar_rak(it_l["qty"], satuan_plot, it_l["lot"], it_l.get("area", "")))
                                    if tag_tb:
                                        cat_parts.append(tag_tb)
                                    cat_jadwal_final = " | ".join(cat_parts)

                                    j_op = upsert_jadwal_pengiriman_ppic(
                                        jadwal_kirim=tgl_kirim_str,
                                        target_penerima=cust_nm,
                                        part_number=part_plot_clean,
                                        nama_produk=pilih_item_plot,
                                        qty_pallet=c_tgt_p,
                                        qty_pecahan=c_tgt_d,
                                        qty_pcs=c_tgt_pcs,
                                        catatan=cat_jadwal_final,
                                        tanggal_kirim_iso=tgl_kirim_iso
                                    )
                                    if j_op:
                                        undo_ops_batch.append(j_op)

                                    luar_log = (
                                        " | Luar Rak: " + ", ".join(f"{x['qty']} {satuan_plot} (Lot {x['lot']})" for x in co["luar_items"])
                                        if co["luar_items"] else ""
                                    )
                                    det_log = (
                                        f"Jadwal: {tgl_kirim_str} | Penerima: {cust_nm} | "
                                        f"Target Rak: {c_tgt_p}P" + (f"+{c_tgt_d}{satuan_plot}" if c_tgt_d > 0 else "")
                                        + f" ({c_tgt_pcs:,} pcs)" + luar_log
                                    )
                                    catat_log_mutasi(
                                        "JADWAL OUTBOUND", "JADWAL", "0",
                                        pilih_item_plot, part_plot_clean, "-",
                                        c_tgt_p, c_tgt_d, 0,
                                        keterangan=det_log,
                                        tujuan_kategori=f"JADWAL: {cust_nm} ({tgl_kirim_str})",
                                        detail_sistem=det_log,
                                        total_pcs=c_tgt_pcs
                                    )

                                clear_all_rak_caches()
                                if tag_tb:
                                    kirim_telegram_jadwal(
                                        f"🆕 <b>JADWAL TAMBAHAN {tgl_kirim_str}, MENUNGGU QC</b>\n"
                                        + "\n".join(f"• {html.escape(co['nama_penerima'])}: {html.escape(pilih_item_plot)} ({co['tgt_pcs']:,} pcs)" for co in customer_orders))
                                cust_summary_msg = ", ".join(
                                    f"{x['nama_penerima']} ({x['tgt_p']}P"
                                    + (f" + {x['luar_unit']} {satuan_plot} luar rak" if x['luar_unit'] > 0 else "")
                                    + ")"
                                    for x in customer_orders
                                )
                                st.session_state.update({
                                    'undo_dict': {},
                                    'undo_jadwal_ops': undo_ops_batch,
                                    'action_msg': (
                                        f"Jadwal Outbound '{pilih_item_plot}' [{tgl_kirim_str}] untuk "
                                        f"{cust_summary_msg} tersimpan!"
                                    ),
                                    'action_status': 'DONE'
                                })
                                st.rerun()
                            except Exception as e:
                                _err.catat("rx_2d.py · gagal menyimpan jadwal pengiriman", e)
                                st.error(f"❌ Gagal menyimpan jadwal pengiriman: {e}")

        # --- MONITOR PROGRES & PEMBATALAN JADWAL PENGIRIMAN ---
        st.divider()
        st.subheader("📊 Jadwal Pengiriman")
        df_jadwal_mon = load_jadwal_pengiriman_from_supabase()
        if df_jadwal_mon.empty:
            st.info("Belum ada catatan jadwal pengiriman di tabel `jadwal_pengiriman`.")
        else:
            aktif_tgl = df_jadwal_mon[~df_jadwal_mon["Status"].str.upper().isin(["CANCELLED", "BATAL"])]
            opsi_tgl_pv = sorted({j for j in aktif_tgl["Jadwal Kirim"].tolist() if j}, key=_tgl_kirim_key)
            if opsi_tgl_pv:
                hari_ini_pv = get_waktu_jkt().replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
                idx_pv = next((i for i, j in enumerate(opsi_tgl_pv) if _tgl_kirim_key(j) >= hari_ini_pv), len(opsi_tgl_pv) - 1)
                tgl_pv = st.selectbox("Tanggal kirim", opsi_tgl_pv, index=idx_pv, key="pivot_tgl_kirim")
                df_m_pv = load_master_produk()
                tab_pv, tab_plot = st.tabs(["🧮 Pivot", "🖼️ Gambar Plot RENCANA"])
                with tab_pv:
                    render_pivot_jadwal(df_jadwal_mon, tgl_pv, df_m_pv)
                with tab_plot:
                    render_plot_rencana(df_jadwal_mon, tgl_pv, df, df_m_pv)
            st.markdown("##### 📋 Tabel detail")
            c_mon_f1, c_mon_f2 = st.columns([1.4, 2])
            with c_mon_f1:
                tampil_semua_jadwal = st.checkbox(
                    "Tampilkan juga status `CANCELLED` / `COMPLETED`",
                    value=False,
                    key="chk_show_all_jadwal_mon"
                )
            with c_mon_f2:
                opsi_jk_mon = sorted([j for j in df_jadwal_mon["Jadwal Kirim"].unique().tolist() if j]) if "Jadwal Kirim" in df_jadwal_mon.columns else []
                filter_jk_mon = st.multiselect(
                    "Filter Tanggal Kirim (Opsional):",
                    options=opsi_jk_mon,
                    default=[],
                    key="filter_jk_jadwal_mon"
                )

            df_j_view = df_jadwal_mon.copy()
            if not tampil_semua_jadwal and "Status" in df_j_view.columns:
                df_j_view = df_j_view[~df_j_view["Status"].str.upper().isin(["CANCELLED", "BATAL", "COMPLETED", "IN_STAGING"])]
            if filter_jk_mon and "Jadwal Kirim" in df_j_view.columns:
                df_j_view = df_j_view[df_j_view["Jadwal Kirim"].isin(filter_jk_mon)]

            if "approved_lots" in df_j_view.columns:
                df_j_view["Lot Approved (RQC)"] = df_j_view["approved_lots"].apply(
                    lambda lst: ", ".join(
                        dict.fromkeys(
                            clean_str(x.get("lot_number"))
                            for x in (lst or [])
                            if clean_str(x.get("lot_number"))
                        )
                    ) or "-"
                )
            if "Qty_Pallet" in df_j_view.columns and "Realisasi_Pallet" in df_j_view.columns:
                df_j_view["Sisa_Pallet"] = (df_j_view["Qty_Pallet"] - df_j_view["Realisasi_Pallet"]).clip(lower=0)
            if "Catatan" in df_j_view.columns:
                df_j_view["Dari Luar Rak"] = df_j_view["Catatan"].apply(format_ringkas_luar_rak)

            cols_j_avail = [
                c for c in [
                    "Jadwal Kirim", "Target Penerima", "Part Number", "Nama Produk",
                    "Qty_Pallet", "Qty_Pecahan", "Qty_Pcs", "Dari Luar Rak",
                    "Realisasi_Pallet", "Realisasi_Pecahan", "Realisasi_Pcs",
                    "Sisa_Pallet", "Lot Approved (RQC)", "Status", "Catatan"
                ] if c in df_j_view.columns
            ]
            st.caption("`Qty_Pallet / Qty_Pecahan / Qty_Pcs` = target tarikan dari **rak**. Kolom **Dari Luar Rak** = barang treatment/sortir yang dimuat terpisah.")
            st.dataframe(df_j_view[cols_j_avail], hide_index=True, width="stretch")

            df_j_batal_kandidat = df_jadwal_mon[
                ~df_jadwal_mon["Status"].str.upper().isin(["CANCELLED", "BATAL", "COMPLETED", "IN_STAGING"])
            ].copy() if "Status" in df_jadwal_mon.columns else pd.DataFrame()

            if not df_j_batal_kandidat.empty:
                with st.expander("🗑️ Batalkan Jadwal Pengiriman"):
                    df_j_batal_kandidat['Label_Batal'] = df_j_batal_kandidat.apply(
                        lambda r: (
                            f"[{r['Jadwal Kirim']}] {r['Target Penerima']} | "
                            f"{r['Part Number']} — {r['Nama Produk']} "
                            f"({int(r['Qty_Pallet'])}P {int(r['Qty_Pecahan'])} Pecahan • Status: {r['Status']})"
                        ),
                        axis=1
                    )
                    pilih_batal_j = st.multiselect(
                        "Pilih jadwal pengiriman yang ingin dibatalkan:",
                        options=df_j_batal_kandidat['Label_Batal'].tolist(),
                        key="sel_batal_jadwal_ppic"
                    )
                    if st.button("🚫 Batalkan Jadwal Terpilih", type="secondary", key="btn_exec_batal_jadwal"):
                        if not pilih_batal_j:
                            st.warning("Pilih minimal 1 jadwal pengiriman untuk dibatalkan.")
                        else:
                            try:
                                rows_cancel = df_j_batal_kandidat[df_j_batal_kandidat['Label_Batal'].isin(pilih_batal_j)]
                                now_iso_cancel = datetime.now(timezone.utc).isoformat()
                                undo_ops_cancel = []
                                kol_terlibat_unlock = set()
                                kombinasi_unlock = []
                                pairs_qc_cleanup = []

                                for _, rc in rows_cancel.iterrows():
                                    j_id = rc.get("id")
                                    pn_c = clean_str(rc['Part Number']).upper()
                                    if j_id is not None:
                                        res_prev = supabase.table(TBL_JADWAL_PENGIRIMAN).select("*").eq("id", j_id).execute()
                                        if res_prev.data:
                                            prev_row_data = copy.deepcopy(res_prev.data[0])
                                            undo_ops_cancel.append({
                                                "action": "UPDATE",
                                                "id": j_id,
                                                "prev_row": prev_row_data
                                            })
                                            for ent_app in parse_json_list(prev_row_data.get("approved_lots")):
                                                lt_app = clean_str(ent_app.get("lot_number")) or "-"
                                                if pn_c:
                                                    pairs_qc_cleanup.append((pn_c, lt_app))

                                        supabase.table(TBL_JADWAL_PENGIRIMAN).update({
                                            "status": "CANCELLED",
                                            "updated_at": now_iso_cancel
                                        }).eq("id", j_id).execute()

                                    jk_c = clean_str(rc['Jadwal Kirim'])
                                    tp_c = clean_str(rc['Target Penerima'])
                                    kombinasi_unlock.append((jk_c, tp_c, pn_c))

                                    # Lepas kunci slot legacy bila ada
                                    res_locked = (
                                        supabase.table(TBL_STOK_RAK)
                                        .select("kolom")
                                        .eq("jadwal_kirim", jk_c)
                                        .eq("target_penerima", tp_c)
                                        .eq("part_number", pn_c)
                                        .execute()
                                    )
                                    for r_lk in (res_locked.data or []):
                                        k_lk = clean_str(r_lk.get("kolom")).upper()
                                        if k_lk:
                                            kol_terlibat_unlock.add(k_lk)

                                fresh_unlock_map = {}
                                if kol_terlibat_unlock:
                                    for k_u in sorted(kol_terlibat_unlock):
                                        arr_u = load_kolom_from_supabase(k_u)
                                        fresh_unlock_map[k_u] = copy.deepcopy(arr_u)
                                        ver_u = st.session_state['kolom_versions'].get(k_u)
                                        work_u = copy.deepcopy(arr_u)
                                        for slot in work_u:
                                            if (
                                                clean_str(slot.get('Jadwal Kirim')),
                                                clean_str(slot.get('Target Penerima')),
                                                clean_str(slot.get('Part Number')).upper()
                                            ) in kombinasi_unlock:
                                                slot['Jadwal Kirim'] = ""
                                                slot['Target Penerima'] = ""
                                                slot['Approval QC'] = ""
                                        save_kolom_to_supabase(k_u, work_u, expected_version=ver_u)

                                # Bersihkan / perbarui label 'RELEASED QC | ...' pada stok bebas di rak
                                if pairs_qc_cleanup:
                                    fresh_unlock_map = rapikan_label_qc_rak_pasca_batal_jadwal(
                                        pairs_unik=pairs_qc_cleanup,
                                        fresh_unlock_map=fresh_unlock_map
                                    )

                                catat_log_mutasi(
                                    "BATAL JADWAL OUTBOUND", "JADWAL", "0",
                                    "Pembatalan Jadwal Pengiriman", "-", "-", 0, 0, 0,
                                    keterangan=f"Membatalkan {len(rows_cancel)} jadwal pengiriman",
                                    tujuan_kategori="BATAL JADWAL",
                                    detail_sistem="; ".join(pilih_batal_j)
                                )
                                clear_all_rak_caches()
                                st.session_state.update({
                                    'undo_dict': copy.deepcopy(fresh_unlock_map),
                                    'undo_jadwal_ops': undo_ops_cancel,
                                    'action_msg': f"Berhasil membatalkan {len(rows_cancel)} jadwal pengiriman.",
                                    'action_status': 'DONE'
                                })
                                st.rerun()
                            except Exception as e:
                                _err.catat("rx_2d.py · gagal membatalkan jadwal", e)
                                st.error(f"❌ Gagal membatalkan jadwal: {e}")


# ==========================================================
# TAB 5: HOLD LOT DI RAK (PPIC) — komplain customer / instruksi QC
# ==========================================================
if menu_rx == MENU_RX[4]:
    st.markdown("### 🛑 Hold Lot di Rak")
    if not st.session_state.get('plot_authenticated', False):
        st.info("🔒 Buka akses dulu dengan password di tab **📅 Jadwal Outbound**.")
    else:
        def _hold_selalu_boleh(_pn, _nm):
            return True
        _hold.render_menu_hold(
            supabase, aktor="Admin", peran="Admin",
            boleh_hold=_hold_selalu_boleh, boleh_lepas=_hold_selalu_boleh, key_prefix="hold_rx",
        )
        if st.button("🔄 Muat ulang status hold", key="hold_rx_refresh"):
            daftar_hold_aktif_rx.clear()
            st.rerun()


# ==========================================================
# TAB 6: CEK MASTER PRODUK — checklist & koreksi oleh Admin Warehouse
# ==========================================================
if menu_rx == MENU_RX[5]:
    if not st.session_state.get('plot_authenticated', False):
        st.markdown("### 📋 Cek Master Produk")
        with st.form("form_login_cek_master"):
            pwd_cm = st.text_input("Password Admin", type="password", key="pwd_cek_master")
            if st.form_submit_button("🔓 Buka Akses", type="primary", width="stretch"):
                try:
                    pwd_benar = str(st.secrets.get("ppic_password", "") or st.secrets.get("wms_password", "")).strip()
                except Exception:
                    pwd_benar = ""
                if not pwd_benar:
                    st.error("❌ Password akses belum diatur di Secrets. Hubungi administrator RMS.")
                elif hmac.compare_digest(str(pwd_cm or "").strip().encode(), pwd_benar.encode()):
                    st.session_state['plot_authenticated'] = True
                    st.rerun()
                else:
                    st.error("❌ Password salah.")
    else:
        lokasi_cm = {}
        if not df.empty:
            isi_cm = df[(df['Part Number'].apply(clean_str) != "") & (df['Kolom'].astype(str).str.upper().isin(list("ABCDEFG")))]
            for (pn_cm, kol_cm, bar_cm), g_cm in isi_cm.groupby(['Part Number', 'Kolom', 'Baris']):
                lokasi_cm.setdefault(clean_str(pn_cm).upper(), []).append((len(g_cm), f"{safe_int(bar_cm)}{kol_cm}"))
        lokasi_cm = {pn_cm: ", ".join(x for _, x in sorted(isi, reverse=True)[:3]) + ("…" if len(isi) > 3 else "") for pn_cm, isi in lokasi_cm.items()}
        _cek.render_cek_master(supabase, lokasi_cm)
