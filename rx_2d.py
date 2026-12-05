import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
from supabase import create_client, Client
from postgrest.exceptions import APIError
import re
import io
import copy
import math
import hmac
from datetime import datetime, timedelta, timezone
import plotly.express as px

# ==========================================================
# 1. KONFIGURASI HALAMAN & SESSION STATE
# ==========================================================
st.set_page_config(
    page_title="Warehouse 2D Racking",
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
    'plot_all_records_cache': [],
    'plot_target_part': "",
    'plot_target_item': "",
    'plot_search_ready': False,
    'active_plots_list': None,
    'plot_authenticated': False,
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
    stamps = [clean_str(r.get('Updated At') or r.get('updated_at')) for r in records if clean_str(r.get('Updated At') or r.get('updated_at'))]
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
    return semua

def load_all_rak_from_supabase() -> list:
    semua = []
    step = 1000
    start = 0
    while True:
        res = (
            supabase.table(TBL_STOK_RAK)
            .select("*")
            .order("kolom", desc=False)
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

    by_kol = {k: [] for k in KOLOM_RACKING_AG + ['S']}
    for d in semua:
        k = d['Kolom']
        if k in by_kol:
            by_kol[k].append(d)
    for k, arr in by_kol.items():
        st.session_state['kolom_versions'][k] = _extract_max_updated_at(arr)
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

def save_kolom_to_supabase(kolom_id: str, records_list: list, expected_version: str = None):
    kol = clean_str(kolom_id).upper()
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
# HELPER TABEL JADWAL PENGIRIMAN (SINKRONISASI PPIC / RQC / LTOUT2)
# ----------------------------------------------------------
@st.cache_data(ttl=120)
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
        return df_j
    except Exception:
        return pd.DataFrame()

def upsert_jadwal_pengiriman_ppic(
    jadwal_kirim: str,
    target_penerima: str,
    part_number: str,
    nama_produk: str,
    qty_pallet: int,
    qty_pecahan: int,
    qty_pcs: int,
    catatan: str = ""
) -> dict:
    """Menyimpan atau menambahkan target order ke tabel jadwal_pengiriman. Mengembalikan snapshot undo."""
    jk = clean_str(jadwal_kirim)
    tp = clean_str(target_penerima)
    pn = clean_str(part_number).upper()
    nm = clean_str(nama_produk)
    now_iso = datetime.now(timezone.utc).isoformat()

    try:
        res_ex = (
            supabase.table(TBL_JADWAL_PENGIRIMAN)
            .select("*")
            .eq("jadwal_kirim", jk)
            .eq("target_penerima", tp)
            .eq("part_number", pn)
            .execute()
        )
        aktif_rows = [
            r for r in (res_ex.data or [])
            if clean_str(r.get("status")).upper() not in ["CANCELLED", "BATAL"]
        ]

        if aktif_rows:
            row_old = aktif_rows[0]
            j_id = row_old["id"]
            new_qp = safe_int(row_old.get("qty_pallet"), 0) + safe_int(qty_pallet, 0)
            new_qd = safe_int(row_old.get("qty_pecahan"), 0) + safe_int(qty_pecahan, 0)
            new_qpcs = safe_int(row_old.get("qty_pcs"), 0) + safe_int(qty_pcs, 0)
            cat_old = clean_str(row_old.get("catatan"))
            cat_new = f"{cat_old} | {clean_str(catatan)}".strip(" |") if clean_str(catatan) else cat_old

            supabase.table(TBL_JADWAL_PENGIRIMAN).update({
                "nama_produk": nm or clean_str(row_old.get("nama_produk")),
                "qty_pallet": new_qp,
                "qty_pecahan": new_qd,
                "qty_pcs": new_qpcs,
                "status": "PLOTTED",
                "catatan": cat_new,
                "updated_at": now_iso,
            }).eq("id", j_id).execute()

            return {"action": "UPDATE", "id": j_id, "prev_row": copy.deepcopy(row_old)}
        else:
            ins_payload = {
                "jadwal_kirim": jk,
                "target_penerima": tp,
                "part_number": pn,
                "nama_produk": nm,
                "qty_pallet": safe_int(qty_pallet, 0),
                "qty_pecahan": safe_int(qty_pecahan, 0),
                "qty_pcs": safe_int(qty_pcs, 0),
                "realisasi_pallet": 0,
                "realisasi_pecahan": 0,
                "realisasi_pcs": 0,
                "status": "PLOTTED",
                "catatan": clean_str(catatan),
                "updated_at": now_iso,
            }
            res_ins = supabase.table(TBL_JADWAL_PENGIRIMAN).insert(ins_payload).execute()
            inserted_id = res_ins.data[0]["id"] if (res_ins.data and "id" in res_ins.data[0]) else None
            return {"action": "INSERT", "id": inserted_id, "prev_row": None}
    except Exception as e:
        st.toast(f"⚠️ Peringatan sinkronisasi jadwal_pengiriman: {e}", icon="⚠️")
        return {}

def batalkan_jadwal_pengiriman_jika_kosong(jadwal_kirim: str, target_penerima: str, part_number: str):
    """Menandai CANCELLED pada jadwal_pengiriman jika seluruh slot rak untuk item tersebut sudah dilepas."""
    jk = clean_str(jadwal_kirim)
    tp = clean_str(target_penerima)
    pn = clean_str(part_number).upper()
    try:
        rem_res = (
            supabase.table(TBL_STOK_RAK)
            .select("id")
            .eq("jadwal_kirim", jk)
            .eq("target_penerima", tp)
            .eq("part_number", pn)
            .limit(1)
            .execute()
        )
        if not (rem_res.data or []):
            supabase.table(TBL_JADWAL_PENGIRIMAN).update({
                "status": "CANCELLED",
                "updated_at": datetime.now(timezone.utc).isoformat()
            }).eq("jadwal_kirim", jk).eq("target_penerima", tp).eq("part_number", pn).execute()
    except Exception:
        pass

def clear_all_rak_caches():
    """Membersihkan cache session dan cache visualisasi Grid 2D setiap kali ada mutasi."""
    st.session_state['plot_all_records_cache'] = []
    st.session_state['active_plots_list'] = None
    st.cache_data.clear()

@st.cache_data(ttl=300)
def load_data_from_supabase():
    semua_data = []
    batch_size = 1000
    offset = 0

    try:
        while True:
            response = (
                supabase.table(NAMA_TABEL)
                .select("*")
                .range(offset, offset + batch_size - 1)
                .execute()
            )
            rows = response.data or []
            semua_data.extend(rows)
            if len(rows) < batch_size:
                break
            offset += batch_size
    except APIError as e:
        st.error(
            f"❌ **Gagal membaca tabel `{NAMA_TABEL}` di Supabase**\n\n"
            f"- **Code:** `{e.code}`\n"
            f"- **Message:** {e.message}\n"
            f"- **Hint:** {e.hint}"
        )
        st.stop()
    except Exception as e:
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
# 4. HELPER PARSER, KONVERSI, LOG MUTASI & ALGORITMA PLOTTING
# ==========================================================
def parse_lot_date(lot_str):
    cleaned = str(lot_str).strip()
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
        mp_unit = re.search(r'(\d+)\s*(?:dus|box|sak|sac)', ket_str)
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
    pss = master_info['pb'] if pn.endswith(('D', 'G')) else master_info['ps']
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
    pn = clean_str(part_number).upper()
    if pn.endswith(('D', 'G')):
        return "dus"
    if pn.endswith('C'):
        return "sak"
    if pn.endswith('A'):
        return "nictainer"
    return "qty"

def parse_fifo_lot_key(lot_str):
    s = clean_str(lot_str)
    m_sh = re.search(r'([123])(\d{2})(\d{2})(\d{2})$', s)
    if m_sh:
        sh, dd, mm, yy = m_sh.groups()
        return f"{yy}{mm}{dd}{sh}"
    m_dt = re.search(r'(\d{2})(\d{2})(\d{2})$', s)
    if m_dt:
        dd, mm, yy = m_dt.groups()
        return f"{yy}{mm}{dd}0"
    return "9999999"

def get_master_konversi(df_master, part_num):
    pn = clean_str(part_num).upper()
    if df_master.empty or 'Part Number Clean' not in df_master.columns or pn not in df_master['Part Number Clean'].values:
        return 0, 0
    m_row = df_master[df_master['Part Number Clean'] == pn].iloc[0]
    isi_pallet = safe_int(m_row.get('Isi 1 Pallet (pcs)'), 0)
    col_satuan = 'Sac / Pallet' if pn.endswith('C') else 'Box / Pallet'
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
    is_all_box = bool(valid_parts) and all(pn.endswith(('D', 'G')) for pn in valid_parts)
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
    elif b_str and b_str.upper() not in ["ALL", "NONE", "PLOT"]:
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
        "operator": "Admin PPIC",
        "keterangan": ket_gabungan,
    }
    try:
        supabase.table(TBL_LOG_MUTASI).insert(row_insert).execute()
    except Exception as e:
        st.toast(f"⚠️ Peringatan: Gagal mencatat log mutasi ({e})", icon="⚠️")

def scan_stok_bebas_untuk_plotting(semua_data, target_part_num, strict_fifo_shift=True):
    if not semua_data:
        return pd.DataFrame()

    df_all = pd.DataFrame(semua_data)
    df_all = df_all[df_all['Kolom'].apply(clean_str).str.upper().isin(KOLOM_RACKING_AG)].copy()
    if df_all.empty:
        return pd.DataFrame()

    df_all['Baris_Int'] = pd.to_numeric(df_all['Baris'], errors='coerce').fillna(0).astype(int)
    df_all['Pallet_Ke_Num'] = pd.to_numeric(df_all['Pallet Ke'], errors='coerce').fillna(0)
    for col_opt in ['Catatan', 'Approval QC', 'Jadwal Kirim', 'Target Penerima', 'Keterangan']:
        df_all[col_opt] = df_all[col_opt].apply(clean_str) if col_opt in df_all.columns else ""

    pn_target = clean_str(target_part_num).upper()
    df_free = df_all[
        (df_all['Part Number'].apply(clean_str).str.upper() == pn_target) &
        (df_all['Jadwal Kirim'] == "") &
        (df_all['Target Penerima'] == "")
    ].copy()

    if df_free.empty:
        return pd.DataFrame()

    df_free['Loc_Lot_Key'] = (
        df_free['Kolom'].apply(clean_str) + "_" +
        df_free['Baris_Int'].astype(str) + "_" +
        df_free['Lot Number'].apply(clean_str)
    )

    rekap = []
    for _, grp in df_free.groupby('Loc_Lot_Key'):
        kol = clean_str(grp.iloc[0]['Kolom'])
        bar = int(grp.iloc[0]['Baris_Int'])
        lot = clean_str(grp.iloc[0]['Lot Number'])
        nama = clean_str(grp.iloc[0]['Nama Produk'])
        cat_rak = clean_str(grp.iloc[0]['Catatan'])
        qc_st = clean_str(grp.iloc[0]['Approval QC'])

        is_pec_mask = grp['Keterangan'].str.contains('Pecahan|Eceran', case=False, na=False)
        jml_utuh = int((~is_pec_mask).sum())
        jml_dus = sum(parse_keterangan(k)[0] for k in grp.loc[is_pec_mask, 'Keterangan'])

        min_pos = grp['Pallet_Ke_Num'].min()
        max_pos = grp['Pallet_Ke_Num'].max()
        df_aisle = df_all[(df_all['Kolom'].apply(clean_str) == kol) & (df_all['Baris_Int'] == bar)]
        is_other = ~((df_aisle['Part Number'].apply(clean_str).str.upper() == pn_target) &
                     (df_aisle['Lot Number'].apply(clean_str) == lot) &
                     (df_aisle['Jadwal Kirim'] == ""))

        depan_blk = int((is_other & (df_aisle['Pallet_Ke_Num'] < min_pos)).sum())
        belakang_blk = int((is_other & (df_aisle['Pallet_Ke_Num'] > max_pos)).sum())

        if depan_blk == 0:
            akses_rank, min_blk, sisi_str = 0, 0, "DEPAN (FIFO)"
        elif belakang_blk == 0:
            akses_rank, min_blk, sisi_str = 1, 0, "BELAKANG (LIFO)"
        else:
            akses_rank = 2
            if depan_blk <= belakang_blk:
                min_blk, sisi_str = depan_blk, f"TERHALANG DEPAN ({depan_blk}P)"
            else:
                min_blk, sisi_str = belakang_blk, f"TERHALANG BELAKANG ({belakang_blk}P)"

        rekap.append({
            'Kolom': kol,
            'Baris': bar,
            'Lokasi': f"{kol}-{bar}",
            'Lot Number': lot,
            'FIFO_Key': parse_fifo_lot_key(lot),
            'Nama Produk': nama,
            'Part Number': pn_target,
            'Stok Utuh': jml_utuh,
            'Stok Dus/Sak': jml_dus,
            'Akses Pintu': sisi_str,
            'AksesRank': akses_rank,
            'MinPenghalang': min_blk,
            'Status QC': qc_st or "Pending",
            'Catatan Rak': cat_rak
        })

    if strict_fifo_shift:
        sort_cols = ['FIFO_Key', 'Stok Utuh', 'MinPenghalang', 'AksesRank', 'Lot Number', 'Kolom', 'Baris']
    else:
        sort_cols = ['MinPenghalang', 'FIFO_Key', 'Stok Utuh', 'AksesRank', 'Lot Number', 'Kolom', 'Baris']

    return pd.DataFrame(rekap).sort_values(
        by=sort_cols,
        ascending=[True] * len(sort_cols)
    ).reset_index(drop=True)

def evaluasi_akses_dinamis_plot(df_kandidat, all_rak_records, target_part_num, satuan_col_name):
    if df_kandidat.empty:
        return df_kandidat

    pn_target = clean_str(target_part_num).upper()
    df_all = pd.DataFrame(all_rak_records)
    df_all['Baris_Int'] = pd.to_numeric(df_all['Baris'], errors='coerce').fillna(0).astype(int)
    df_all['Pallet_Ke_Num'] = pd.to_numeric(df_all['Pallet Ke'], errors='coerce').fillna(0)
    for col_opt in ['Jadwal Kirim', 'Target Penerima', 'Keterangan']:
        df_all[col_opt] = df_all[col_opt].apply(clean_str) if col_opt in df_all.columns else ""

    plot_map = {}
    for _, r in df_kandidat.iterrows():
        slot_pec_diambil = 1 if safe_int(r.get(satuan_col_name), 0) > 0 else 0
        plot_map[(r['Kolom'], safe_int(r['Baris']), clean_str(r['Lot Number']))] = (
            safe_int(r['Plot Utuh']) + slot_pec_diambil
        )

    akses_dinamis_list = []
    for _, r in df_kandidat.iterrows():
        kol = r['Kolom']
        bar = safe_int(r['Baris'])
        lot = clean_str(r['Lot Number'])

        df_aisle = df_all[
            (df_all['Kolom'].apply(clean_str) == kol) &
            (df_all['Baris_Int'] == bar)
        ].sort_values('Pallet_Ke_Num')

        target_slots = df_aisle[
            (df_aisle['Part Number'].apply(clean_str).str.upper() == pn_target) &
            (df_aisle['Lot Number'].apply(clean_str) == lot) &
            (df_aisle['Jadwal Kirim'] == "") &
            (df_aisle['Target Penerima'] == "")
        ]
        if target_slots.empty:
            akses_dinamis_list.append(r['Akses Pintu'])
            continue

        min_pos = target_slots['Pallet_Ke_Num'].min()
        max_pos = target_slots['Pallet_Ke_Num'].max()

        sisa_depan = 0
        sisa_belakang = 0
        terbuka_oleh_rombongan = False

        for pos_side, df_side in [
            ("DEPAN", df_aisle[df_aisle['Pallet_Ke_Num'] < min_pos]),
            ("BELAKANG", df_aisle[df_aisle['Pallet_Ke_Num'] > max_pos])
        ]:
            sisa_sisi = 0
            for (p_s, l_s, jk_s), grp_s in df_side.groupby([
                df_side['Part Number'].apply(clean_str).str.upper(),
                df_side['Lot Number'].apply(clean_str),
                df_side['Jadwal Kirim']
            ]):
                total_slot_grup = len(grp_s)
                if p_s == pn_target and jk_s == "":
                    diambil_plot = plot_map.get((kol, bar, l_s), 0)
                    sisa_grup = max(0, total_slot_grup - diambil_plot)
                    if diambil_plot > 0 and sisa_grup == 0 and pos_side == "DEPAN":
                        terbuka_oleh_rombongan = True
                else:
                    sisa_grup = total_slot_grup
                sisa_sisi += sisa_grup

            if pos_side == "DEPAN":
                sisa_depan = sisa_sisi
            else:
                sisa_belakang = sisa_sisi

        if sisa_depan == 0:
            if terbuka_oleh_rombongan:
                akses_dinamis_list.append("DEPAN (FIFO - Lanjut Antrean)")
            else:
                akses_dinamis_list.append("DEPAN (FIFO)")
        elif sisa_belakang == 0:
            akses_dinamis_list.append("BELAKANG (LIFO)")
        else:
            if sisa_depan <= sisa_belakang:
                akses_dinamis_list.append(f"TERHALANG DEPAN ({sisa_depan}P)")
            else:
                akses_dinamis_list.append(f"TERHALANG BELAKANG ({sisa_belakang}P)")

    df_out = df_kandidat.copy()
    df_out['Akses Pintu'] = akses_dinamis_list
    return df_out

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
        pss = master_info['pb'] if pn.endswith(('D', 'G')) else master_info['ps']
        satuan_pecahan = "Dus" if pn.endswith(('D', 'G')) else "Sak"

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
            for _, r in grp_lot.iterrows():
                du, dp, de = parse_keterangan_stok(r.get('Keterangan', ''))
                u += du
                p_val += dp
                e_val += de

                cat_str = str(r.get('Catatan', '')).strip()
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

            tgl_dt = parse_lot_date(lot_val)
            tgl_str = tgl_dt.strftime('%d-%m-%Y') if tgl_dt.year != 2099 else "-"

            lot_details.append({
                'lot': lot_val,
                'tgl': tgl_str,
                'pallet_range': plt_range,
                'qty_str': qty_str,
                'rumus_lot': rumus_lot_str,
                'pcs': int(pcs_lot),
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
                cat_badge = f" <span class='cat-warn'>[{ld['catatan']}]</span>" if ld['catatan'] != "-" else ""
                rows_html += f"""
                <tr>
                    <td class="center">{idx}</td>
                    <td class="bold">{ld['lot']}{cat_badge}</td>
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

if st.sidebar.button("🔄 Tarik Data Gudang Terbaru", use_container_width=True, type="primary"):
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
st.title("📦 Visualisasi Grid Gudang & Plotting Outbound")
st.caption(f"Terhubung ke Supabase: {NAMA_TABEL} & {TBL_JADWAL_PENGIRIMAN} (Area Shuttle A - G)")

if st.session_state['action_status'] in ['DONE', 'DONE_NO_UNDO']:
    st.toast(f"Berhasil: {st.session_state['action_msg']}", icon="✅")

if st.session_state['action_status'] == 'DONE' and st.session_state.get('undo_dict'):
    with st.container(border=True):
        st.success(f"✅ **Sukses:** {st.session_state['action_msg']}")
        c_u1, c_u2, c_u3 = st.columns([2, 1, 1])
        with c_u1:
            st.caption("Jika terjadi kesalahan input, Anda bisa mengembalikan stok dan atribut rak ke kondisi persis sebelum aksi ini.")
        with c_u2:
            if st.button("🔙 UNDO AKSI INI", type="primary", use_container_width=True):
                with st.spinner("Memulihkan data ke kondisi semula..."):
                    snapshot_restore = copy.deepcopy(st.session_state['undo_dict'])
                    jadwal_ops_restore = copy.deepcopy(st.session_state.get('undo_jadwal_ops', []))
                    pesan_batal = st.session_state['action_msg']
                    kolom_terdampak = []
                    for kol, dat in snapshot_restore.items():
                        save_kolom_to_supabase(kol, dat)
                        kolom_terdampak.append(kol)

                    # Pulihkan jadwal_pengiriman jika transaksi sebelumnya menyentuh jadwal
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
                    st.session_state['action_status'] = 'UNDONE'
                    catat_log_mutasi(
                        "PEMBATALAN (UNDO)", ",".join(kolom_terdampak), "ALL",
                        "Koreksi Sistem", "-", "-", 0, 0, 0,
                        keterangan=f"Membatalkan: {pesan_batal}",
                        tujuan_kategori="UNDO TRANSAKSI",
                        detail_sistem=f"Membatalkan: {pesan_batal}"
                    )
                    st.rerun()
        with c_u3:
            if st.button("Tutup & Lanjut", use_container_width=True):
                st.session_state['undo_dict'] = {}
                st.session_state['undo_jadwal_ops'] = []
                st.session_state['action_status'] = None
                st.rerun()

elif st.session_state['action_status'] == 'UNDONE':
    with st.container(border=True):
        st.warning("⏪ **Berhasil dibatalkan.** Stok, pecahan dus/sak, dan atribut plotting telah kembali persis seperti semula.")
        if st.button("Tutup Pesan", use_container_width=True):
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
                pss = master_info['pb'] if pn_clean.endswith(('D', 'G')) else master_info['ps']

                jml_utuh, val_pecahan, val_eceran = 0, 0, 0
                for _, row in group.iterrows():
                    du, dp, de = parse_keterangan_stok(row.get('Keterangan', ''))
                    jml_utuh += du
                    val_pecahan += dp
                    val_eceran += de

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

                fifo_summary.append({
                    'Lokasi Rak': f"{kolom}-{baris}", 'Part Number': part_num, 'Lot Number': lot,
                    'Jumlah Stok (Fisik & Pcs)': fisik_str, 'Range Pallet Ke': pallet_range,
                    'Tanggal Produksi': tgl, 'Urutan_Sort': tgl
                })

            df_fifo = pd.DataFrame(fifo_summary).sort_values('Urutan_Sort').drop(columns=['Urutan_Sort'])
            df_fifo['Tanggal Produksi'] = df_fifo['Tanggal Produksi'].apply(lambda x: x.strftime('%d-%m-%Y') if x.year != 2099 else "Strip/Tidak Valid")
            df_fifo = df_fifo[['Lokasi Rak', 'Part Number', 'Lot Number', 'Jumlah Stok (Fisik & Pcs)', 'Range Pallet Ke', 'Tanggal Produksi']]

            st.info(f"💡 **Rekomendasi Ambil Pertama (Paling Lama):** Rak **{df_fifo.iloc[0]['Lokasi Rak']}** (Lot: {df_fifo.iloc[0]['Lot Number']}) dengan {df_fifo.iloc[0]['Jumlah Stok (Fisik & Pcs)']}")
            st.dataframe(df_fifo, use_container_width=True, hide_index=True)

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
        daftar_lot = sorted(df[valid_mask]['Lot Number'].dropna().astype(str).unique().tolist())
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
                    is_all_box = bool(p_valid.str.upper().str.endswith(('D', 'G')).all())

                if term_clean:
                    m_part = (p_series.str.lower() == term_clean).any()
                    m_prod = (sub[prod_col].astype(str).str.strip().str.lower() == term_clean).any() if prod_col in sub.columns else False
                    is_match = bool(m_part or m_prod)
                elif lot_term_clean:
                    if 'Lot Number' in sub.columns:
                        is_match = (sub['Lot Number'].astype(str).str.strip().str.lower() == lot_term_clean).any()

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

            sc = "Dus" if pnc.endswith(('D', 'G')) else "Sak"
            pss = master_info['pb'] if pnc.endswith(('D', 'G')) else master_info['ps']

            if master_info['ip'] > 0:
                tot = (jml_utuh * master_info['ip']) + (val_pecahan * pss) + val_eceran
                teks_rincian = f"{jml_utuh} Pallet * {master_info['ip']:,.0f}"
                if val_pecahan > 0: teks_rincian += f" + {val_pecahan} {sc} * {pss:,.0f}"
                if val_eceran > 0: teks_rincian += f" + {val_eceran} Pcs"
                teks_rincian += f" = **Total {tot:,.0f} Pcs**"
            else:
                teks_rincian = f"{jml_utuh} Pallet"

            rekap_data.append({'Part Number': pnc, 'Nama Produk': prod_name, 'Pallet Utuh': jml_utuh, 'Konversi Total Pcs': teks_rincian})

        st.markdown("#### 📊 Rekapitulasi Stok (Otomatis)")
        st.dataframe(pd.DataFrame(rekap_data), use_container_width=True, hide_index=True)
        st.write("")

        st.markdown("#### 📑 Rincian Posisi per Pallet")
        avail = [c for c in ['Pallet Ke', 'Part Number', 'Lot Number', product_col, 'Keterangan', 'Approval QC', 'Jadwal Kirim', 'Target Penerima', 'Catatan'] if c in df_terisi.columns]
        df_tampil = df_terisi[avail].copy()
        if 'Pallet Ke' in df_tampil.columns:
            df_tampil = df_tampil.sort_values(by='Pallet Ke', ascending=True)

        def highlight_bayangan(row):
            cat = str(row.get('Catatan', '')).upper()
            jk = clean_str(row.get('Jadwal Kirim', ''))
            if 'BAYANGAN' in cat:
                return ['background-color: #fef2f2; color: #991b1b; font-weight: bold;'] * len(row)
            elif 'BOOKED' in cat or jk != "":
                return ['background-color: #eff6ff; color: #1e3a8a; font-weight: bold; border-left: 4px solid #2563eb;'] * len(row)
            return [''] * len(row)

        try:
            st.dataframe(df_tampil.style.apply(highlight_bayangan, axis=1), use_container_width=True, hide_index=True)
        except Exception:
            st.dataframe(df_tampil, use_container_width=True, hide_index=True)
    else:
        st.success("✅ Rak Kosong. Aman untuk diisi.")

    st.divider()
    with st.expander(f"🖨️ Cetak Kartu Racking Rak {k}-{b} ({max(1, info['sku_cnt'])} Kartu)"):
        kartu_single = build_picking_cards(k, b, info['df_sub'], product_col)
        html_single = render_print_html(kartu_single, f"Kartu Racking {k}-{b}", get_waktu_jkt().strftime("%d-%m-%Y %H:%M WIB"))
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

tab_grid, tab_cetak, tab_log, tab_plot = st.tabs([
    "🗺️ Grid 2D & Status Blok",
    "🖨️ Cetak Kartu Racking",
    "📊 Log Mutasi",
    "📅 Plotting Outbound"
])

# ==========================================================
# TAB 1: DUAL PIE CHART, GRID 2D, & DAFTAR LOKASI BLOK
# ==========================================================
with tab_grid:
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
        st.plotly_chart(fig_status, use_container_width=True)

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
        st.plotly_chart(fig_prod, use_container_width=True)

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
                        if st.button(lbl, key=f"btn_{k}_{b}", use_container_width=True):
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
with tab_cetak:
    st.markdown("### 🖨️ Cetak Kartu Racking / Petunjuk Pengambilan (A-1 s/d G-28)")
    st.caption("0 Kuota Database tambahan: kartu disusun langsung dari cache memori aktif. 1 kartu mewakili 1 Part Number (memuat seluruh Lot sejenis di rak tersebut).")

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

    if target_lokasi_list:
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
                            'Lot Number': '-', 'Range Pallet Ke': '-', 'Qty Fisik': '0',
                            'Rincian Konversi': '-', 'Total Pcs': 0
                        })
                    else:
                        for ld in c['Detail Lot']:
                            csv_rows.append({
                                'Lokasi': c['Lokasi'], 'Part Number': c['Part Number'], 'Nama Produk': c['Nama Produk'],
                                'Lot Number': ld['lot'], 'Range Pallet Ke': ld['pallet_range'],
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
                    use_container_width=True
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
with tab_log:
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
        st.dataframe(df_log_display, hide_index=True, use_container_width=True, height=320)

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
            for r_log in st.session_state['log_loaded_records']:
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
                                    'Status': 'Terisi', 'Keterangan': '', 'Catatan': '',
                                    'Approval QC': '', 'Jadwal Kirim': '', 'Target Penerima': ''
                                }
                                for _ in range(rk_pal)
                            ]
                            if rk_pec > 0 or rk_ec_only > 0:
                                merged = False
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
                                        'Catatan': '', 'Approval QC': '', 'Jadwal Kirim': '', 'Target Penerima': ''
                                    })
                            baris_sorted = sorted(baris_rev, key=lambda x: safe_float(x.get('Pallet Ke'), 0.0))
                            combined_baris = update_bayangan_baris(baris_sorted + rest_records, rk_kol, rk_baris)
                        else:
                            stok_lot = hitung_ringkasan_stok_lot(baris_rev, df_master_log).get((rk_pn, rk_lot))
                            if not stok_lot:
                                sukses_rev, err_rev = False, f"❌ Stok Lot {rk_lot} tidak ditemukan di Rak {rk_kol}-{rk_baris} untuk ditarik kembali."
                            else:
                                _, _, _, diff_p = hitung_konversi_mutasi_pcs(
                                    df_master_log, rk_pn,
                                    stok_lot['utuh'], stok_lot['dus'], stok_lot['pcs_ec'],
                                    max(0, stok_lot['utuh'] - rk_pal),
                                    max(0, stok_lot['dus'] - rk_pec),
                                    max(0, stok_lot['pcs_ec'] - rk_ec_only)
                                )
                                if diff_p == -1 or (stok_lot['tot_pcs'] < rk_pcs_tot and isi_p_rev > 0):
                                    sukses_rev, err_rev = False, f"❌ Stok fisik Lot {rk_lot} di Rak {rk_kol}-{rk_baris} sudah berkurang, tidak cukup untuk ditarik."
                                else:
                                    target_sisa_pcs = max(0, stok_lot['tot_pcs'] - rk_pcs_tot) if isi_p_rev > 0 else 0
                                    if isi_p_rev > 0 and pcs_s_rev > 0:
                                        sisa_u_baru = target_sisa_pcs // isi_p_rev
                                        rem_u = target_sisa_pcs % isi_p_rev
                                        sisa_d_baru = rem_u // pcs_s_rev
                                        sisa_e_baru = rem_u % pcs_s_rev
                                    else:
                                        sisa_u_baru = max(0, stok_lot['utuh'] - rk_pal)
                                        sisa_d_baru = max(0, stok_lot['dus'] - rk_pec)
                                        sisa_e_baru = max(0, stok_lot['pcs_ec'] - rk_ec_only)

                                    sample_match = next(
                                        (d for d in baris_rev if clean_str(d.get('Part Number')).upper() == rk_pn and clean_str(d.get('Lot Number')) == rk_lot),
                                        None
                                    )
                                    g_key_rev = make_g_key(
                                        sample_match.get('Lot Number'), sample_match.get('Nama Produk'),
                                        sample_match.get('Catatan'), sample_match.get('Jadwal Kirim'),
                                        sample_match.get('Target Penerima')
                                    )
                                    updated_baris, err_c = apply_slot_reduction(baris_rev, rk_baris, g_key_rev, sisa_u_baru, sisa_d_baru, sisa_e_baru)
                                    if err_c:
                                        sukses_rev, err_rev = False, f"❌ Gagal mengurangi slot: {err_c}"
                                    else:
                                        combined_baris = update_bayangan_baris(
                                            sorted(updated_baris, key=lambda x: safe_float(x.get('Pallet Ke'), 0.0)),
                                            rk_kol, rk_baris
                                        )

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
                    st.error(f"Gagal menghapus log: {e}")

# ==========================================================
# TAB 4: PLOTTING JADWAL OUTBOUND — MULTI-PENERIMA PURE POOL
# ==========================================================
with tab_plot:
    if not st.session_state.get('plot_authenticated', False):
        st.markdown("### 🔒 Akses Terbatas — Plotting Outbound (PPIC)")
        st.info("Halaman ini dilindungi password. Silakan masukkan password Admin untuk membuka fitur Plotting Outbound.")

        col_auth1, col_auth2 = st.columns([2, 1])
        with col_auth1:
            pwd_plot_input = st.text_input(
                "Password Akses Plotting:",
                type="password",
                placeholder="Masukkan password...",
                key="pwd_plot_tab_input"
            )
        with col_auth2:
            st.write("")
            st.write("")
            btn_login_plot = st.button("🔓 Buka Akses Plotting", type="primary", use_container_width=True, key="btn_login_plot_tab")

        if btn_login_plot:
            if hmac.compare_digest(str(pwd_plot_input), "Admin123"):
                st.session_state['plot_authenticated'] = True
                st.rerun()
            else:
                st.error("❌ Password salah! Akses ditolak.")
    else:
        col_hd_pl1, col_hd_pl2 = st.columns([4, 1])
        with col_hd_pl1:
            st.markdown("### 📅 Plotting Jadwal Outbound (Multi-Penerima Pure Pool)")
        with col_hd_pl2:
            if st.button("🔒 Kunci Tab Plotting", use_container_width=True, key="btn_lock_plot_tab"):
                st.session_state['plot_authenticated'] = False
                st.session_state['plot_search_ready'] = False
                st.rerun()

        st.caption(
            "Pilih item produk (`PART_NUMBER — Nama Barang`), lalu masukkan satu atau beberapa penerima pengiriman. "
            "Seluruh kebutuhan digabung menjadi satu tarikan **Strict FIFO** agar stok di lorong saling menopang antar truk."
        )

        df_master_plot = load_master_produk()
        if df_master_plot.empty:
            st.error("❌ Master_Produk.csv tidak ditemukan atau kosong.")
        else:
            df_master_plot = df_master_plot.dropna(subset=['Nama Barang', 'Part Number']).copy()
            df_master_plot['Part_Clean'] = df_master_plot['Part Number'].apply(clean_str).str.upper()
            df_master_plot['Nama_Clean'] = df_master_plot['Nama Barang'].apply(clean_str)
            df_master_plot['Display_Option'] = df_master_plot['Part_Clean'] + " — " + df_master_plot['Nama_Clean']
            df_master_plot = df_master_plot.drop_duplicates(subset=['Part_Clean']).sort_values('Part_Clean').reset_index(drop=True)

            opsi_produk_plot = df_master_plot['Display_Option'].tolist()
            pilih_opsi_plot = st.selectbox(
                "1. Pilih Item Produk (Ketik Part Number atau Nama Barang):",
                options=opsi_produk_plot,
                key="plot_single_item_sel"
            )

            row_m_plot = df_master_plot[df_master_plot['Display_Option'] == pilih_opsi_plot].iloc[0]
            part_plot_clean = row_m_plot['Part_Clean']
            pilih_item_plot = row_m_plot['Nama_Clean']
            satuan_plot = get_satuan_kemasan(part_plot_clean)
            isi_pallet_master, pcs_satuan_master = get_master_konversi(df_master_plot, part_plot_clean)

            mode_input_plot = st.radio(
                "Satuan Input Kebutuhan Delivery (Multi-Penerima Pool):",
                [
                    "🔢 Input dalam Pcs (Otomatis Gabung & Bulatkan ke Palet + Dus/Sak)",
                    "📦 Input Manual Palet Utuh & Dus/Sak per Penerima"
                ],
                horizontal=True,
                key="plot_mode_satuan"
            )

            qty_plot_palet = 0
            qty_plot_dus = 0
            qty_plot_pcs = 0
            konversi_valid = True
            penerima_valid_list = []
            baris_tanpa_nama = False

            st.markdown("**2. Daftar Penerima & Kebutuhan Pengiriman (Tambah Baris `+` untuk Multi-Customer)**")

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
                    use_container_width=True,
                    key="plot_pool_pcs_editor"
                )

                for _, r_p in edited_pool_pcs.iterrows():
                    nm_p = clean_str(r_p.get("Nama Penerima"))
                    q_p = safe_int(r_p.get("Kebutuhan (Pcs)"), 0)
                    if q_p > 0 and not nm_p:
                        baris_tanpa_nama = True
                    if nm_p and q_p > 0:
                        penerima_valid_list.append((nm_p, q_p, f"{q_p:,} pcs"))
                        qty_plot_pcs += q_p

                if isi_pallet_master > 0:
                    if qty_plot_pcs > 0:
                        hasil_konv = hitung_kebutuhan_palet_dus(int(qty_plot_pcs), isi_pallet_master, pcs_satuan_master)
                        qty_plot_palet = hasil_konv['palet_utuh']
                        qty_plot_dus = hasil_konv['dus_sak']
                        total_pcs_bulat = hasil_konv['total_pcs_plot']
                        selisih_pcs = hasil_konv['selisih_pcs']

                        satuan_info_str = f" | `1 {satuan_plot} = {pcs_satuan_master:,} pcs`" if pcs_satuan_master > 0 else ""
                        pecahan_str = f" + **{qty_plot_dus} {satuan_plot}**" if qty_plot_dus > 0 else ""
                        st.info(
                            f"📐 **Master (`{part_plot_clean}`):** `1 Palet = {isi_pallet_master:,} pcs`{satuan_info_str}\n\n"
                            f"🔄 **Total Pool ({len(penerima_valid_list)} Penerima): {qty_plot_pcs:,} pcs** ➔ "
                            f"Dibulatkan menjadi **{qty_plot_palet} Palet Utuh**{pecahan_str} "
                            f"(`{total_pcs_bulat:,} pcs`, cadangan pembulatan `+{selisih_pcs:,} pcs`)"
                        )
                    else:
                        konversi_valid = False
                else:
                    konversi_valid = False
                    st.error(
                        f"❌ Data `Isi 1 Pallet (pcs)` untuk `{part_plot_clean}` belum terisi di `Master_Produk.csv`. "
                        f"Gunakan mode input manual."
                    )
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
                    use_container_width=True,
                    key="plot_pool_man_editor"
                )

                for _, r_m in edited_pool_man.iterrows():
                    nm_m = clean_str(r_m.get("Nama Penerima"))
                    p_m = safe_int(r_m.get("Palet Utuh"), 0)
                    d_m = safe_int(r_m.get("Pecahan"), 0)
                    if (p_m > 0 or d_m > 0) and not nm_m:
                        baris_tanpa_nama = True
                    if nm_m and (p_m > 0 or d_m > 0):
                        ringkas_unit = f"{p_m}P" + (f"+{d_m}{satuan_plot}" if d_m > 0 else "")
                        penerima_valid_list.append((nm_m, 0, ringkas_unit))
                        qty_plot_palet += p_m
                        qty_plot_dus += d_m

                if qty_plot_palet == 0 and qty_plot_dus == 0:
                    konversi_valid = False
                else:
                    est_man_pcs = ((qty_plot_palet * isi_pallet_master) + (qty_plot_dus * pcs_satuan_master)) if isi_pallet_master > 0 else 0
                    st.info(
                        f"📦 **Total Pool ({len(penerima_valid_list)} Penerima):** "
                        f"**{qty_plot_palet} Palet Utuh** + **{qty_plot_dus} {satuan_plot}**"
                        + (f" *(Setara **{est_man_pcs:,} pcs**)*" if est_man_pcs > 0 else "")
                    )

            if baris_tanpa_nama:
                st.warning("⚠️ Ada baris dengan jumlah kebutuhan > 0 yang belum diisi **Nama Penerima**-nya.")

            if len(penerima_valid_list) == 1:
                target_penerima_pool_str = penerima_valid_list[0][0]
            elif len(penerima_valid_list) > 1:
                if mode_input_plot.startswith("🔢"):
                    target_penerima_pool_str = "POOL: " + " | ".join(f"{nm} ({pcs:,})" for nm, pcs, _ in penerima_valid_list)
                else:
                    target_penerima_pool_str = "POOL: " + " | ".join(f"{nm} ({lbl})" for nm, _, lbl in penerima_valid_list)
            else:
                target_penerima_pool_str = ""

            c_opt_pl1, c_opt_pl2 = st.columns(2)
            with c_opt_pl1:
                pakai_buffer_1 = st.checkbox(
                    "🛡️ Tambahkan 1 Palet Buffer Antisipasi (Untuk Total Pool)",
                    value=True,
                    help="Cukup 1 palet buffer untuk seluruh gabungan penerima agar operator forklift tidak kekurangan stok di lorong.",
                    key="plot_chk_buffer"
                )
            with c_opt_pl2:
                ikut_pecahan_fifo = st.checkbox(
                    "🧹 Prioritaskan slot pecahan tertua (FIFO) di rak",
                    value=True,
                    help="Menyerap sisa pecahan dus/sak tertua agar tidak tertinggal menjadi stok mati di rak.",
                    key="plot_chk_pecahan_fifo"
                )

            if st.button("🔍 Cari Lot & Lokasi Racking (Strict FIFO)", type="primary", use_container_width=True, disabled=not konversi_valid, key="btn_cari_lot_plot"):
                with st.spinner("Memindai seluruh rak A–G untuk mencari stok bebas (Strict FIFO)..."):
                    all_rak_records = load_all_rak_from_supabase()
                    st.session_state['plot_all_records_cache'] = all_rak_records
                    st.session_state['plot_target_part'] = part_plot_clean
                    st.session_state['plot_target_item'] = pilih_item_plot
                    st.session_state['plot_search_ready'] = True

            if st.session_state.get('plot_search_ready') and st.session_state.get('plot_target_part') == part_plot_clean and konversi_valid:
                all_rak_records = st.session_state.get('plot_all_records_cache', [])
                df_kandidat = scan_stok_bebas_untuk_plotting(all_rak_records, part_plot_clean, strict_fifo_shift=True)

                if df_kandidat.empty:
                    st.warning(f"⚠️ Tidak ditemukan stok bebas (belum ter-plot) untuk **{pilih_item_plot}** (`{part_plot_clean}`) di rak A–G.")
                else:
                    target_p_total = int(qty_plot_palet) + (1 if pakai_buffer_1 and (qty_plot_palet > 0 or qty_plot_dus > 0) else 0)
                    target_d_total = int(qty_plot_dus)

                    auto_pecahan_map = {}
                    total_pcs_dari_pecahan = 0
                    total_dus_dari_pecahan = 0

                    if ikut_pecahan_fifo:
                        for idx_r, r_k in df_kandidat.iterrows():
                            avail_d = safe_int(r_k['Stok Dus/Sak'])
                            if avail_d <= 0:
                                continue
                            if mode_input_plot.startswith("🔢"):
                                if total_pcs_dari_pecahan >= int(qty_plot_pcs):
                                    break
                                auto_pecahan_map[idx_r] = avail_d
                                total_dus_dari_pecahan += avail_d
                                if pcs_satuan_master > 0:
                                    total_pcs_dari_pecahan += avail_d * pcs_satuan_master
                            else:
                                if target_d_total > 0 and total_dus_dari_pecahan < target_d_total:
                                    auto_pecahan_map[idx_r] = avail_d
                                    total_dus_dari_pecahan += avail_d
                                elif target_d_total == 0:
                                    auto_pecahan_map[idx_r] = avail_d
                                    total_dus_dari_pecahan += avail_d

                    if mode_input_plot.startswith("🔢") and isi_pallet_master > 0 and ikut_pecahan_fifo and total_pcs_dari_pecahan > 0:
                        sisa_pcs_setelah_pecahan = max(0, int(qty_plot_pcs) - total_pcs_dari_pecahan)
                        if sisa_pcs_setelah_pecahan > 0:
                            konv_sisa = hitung_kebutuhan_palet_dus(sisa_pcs_setelah_pecahan, isi_pallet_master, pcs_satuan_master)
                            p_sisa_need = konv_sisa['palet_utuh']
                            d_sisa_need = konv_sisa['dus_sak']
                        else:
                            p_sisa_need = 0
                            d_sisa_need = 0
                        target_p_total = p_sisa_need + (1 if pakai_buffer_1 else 0)
                        target_d_total = d_sisa_need
                    elif not mode_input_plot.startswith("🔢") and ikut_pecahan_fifo and total_dus_dari_pecahan > 0:
                        target_d_total = max(0, target_d_total - total_dus_dari_pecahan)

                    sisa_p_need = target_p_total
                    sisa_d_need = target_d_total
                    plot_p_list, plot_d_list = [], []

                    for idx_r, r_k in df_kandidat.iterrows():
                        avail_p = safe_int(r_k['Stok Utuh'])
                        avail_d = safe_int(r_k['Stok Dus/Sak'])

                        take_p = min(avail_p, sisa_p_need)
                        sisa_p_need -= take_p

                        if idx_r in auto_pecahan_map:
                            take_d = auto_pecahan_map[idx_r]
                        else:
                            take_d = min(avail_d, sisa_d_need)
                            sisa_d_need -= take_d

                        plot_p_list.append(take_p)
                        plot_d_list.append(take_d)

                    if sisa_d_need > 0:
                        for idx_r, r_k in df_kandidat.iterrows():
                            avail_p = safe_int(r_k['Stok Utuh'])
                            if plot_p_list[idx_r] < avail_p:
                                plot_p_list[idx_r] += 1
                                sisa_d_need = 0
                                break

                    col_plot_satuan = f'Plot {satuan_plot.title()}'
                    df_kandidat['Plot Utuh'] = plot_p_list
                    df_kandidat[col_plot_satuan] = plot_d_list
                    df_kandidat = evaluasi_akses_dinamis_plot(df_kandidat, all_rak_records, part_plot_clean, col_plot_satuan)

                    st.divider()
                    st.markdown(f"**3. Hasil Kandidat Lot & Lokasi Rak untuk `{part_plot_clean} — {pilih_item_plot}`**")

                    tot_plot_p_prev = int(df_kandidat['Plot Utuh'].sum())
                    tot_plot_d_prev = int(df_kandidat[col_plot_satuan].sum())

                    info_target_str = f"Rencana Ter-plot: **{tot_plot_p_prev} Palet Utuh**"
                    if tot_plot_d_prev > 0:
                        info_target_str += f" + **{tot_plot_d_prev} {satuan_plot}**"
                    if mode_input_plot.startswith("🔢") and isi_pallet_master > 0:
                        est_total_pcs = (tot_plot_p_prev * isi_pallet_master) + (tot_plot_d_prev * pcs_satuan_master)
                        info_target_str += f" *(Kebutuhan Pool: {qty_plot_pcs:,} pcs ➔ Estimasi Muat: **{est_total_pcs:,} pcs**)*"
                    elif isi_pallet_master > 0:
                        est_total_pcs = (tot_plot_p_prev * isi_pallet_master) + (tot_plot_d_prev * pcs_satuan_master)
                        info_target_str += f" *(Setara **{est_total_pcs:,} pcs**)*"

                    st.caption(info_target_str + ". *Silakan sesuaikan kolom `PLOT PALET` / `PLOT DUS/SAK` jika perlu.*")

                    if sisa_p_need > 0 or sisa_d_need > 0:
                        st.warning(
                            f"⚠️ Stok bebas di gudang kurang **{sisa_p_need} Palet** "
                            f"{f'dan **{sisa_d_need} {satuan_plot}**' if sisa_d_need > 0 else ''} dari target plotting!"
                        )

                    cols_tampil = [
                        'Lokasi', 'Lot Number', 'Akses Pintu', 'Stok Utuh', 'Stok Dus/Sak',
                        'Plot Utuh', col_plot_satuan, 'Status QC', 'Catatan Rak'
                    ]
                    edited_plot_df = st.data_editor(
                        df_kandidat[cols_tampil],
                        column_config={
                            'Lokasi': st.column_config.TextColumn("Lokasi Rak", disabled=True),
                            'Lot Number': st.column_config.TextColumn("No. Lot (FIFO)", disabled=True),
                            'Akses Pintu': st.column_config.TextColumn("Akses Pintu (Dinamis)", disabled=True),
                            'Stok Utuh': st.column_config.NumberColumn("Stok Palet", disabled=True),
                            'Stok Dus/Sak': st.column_config.NumberColumn(f"Stok {satuan_plot.title()}", disabled=True),
                            'Plot Utuh': st.column_config.NumberColumn("🎯 PLOT PALET", min_value=0, required=True),
                            col_plot_satuan: st.column_config.NumberColumn(f"🎯 PLOT {satuan_plot.upper()}", min_value=0, required=True),
                            'Status QC': st.column_config.TextColumn("Status QC", disabled=True),
                            'Catatan Rak': st.column_config.TextColumn("Catatan Rak", disabled=True),
                        },
                        hide_index=True,
                        use_container_width=True,
                        key=f"editor_plotting_{part_plot_clean}_{target_p_total}_{target_d_total}_{ikut_pecahan_fifo}"
                    )

                    st.markdown("**4. Konfirmasi Jadwal Kirim & Label Target Penerima (Pool)**")
                    c_dst1, c_dst2 = st.columns([1.2, 2.3])
                    with c_dst1:
                        tgl_kirim_input = st.date_input(
                            "Tanggal Jadwal Kirim:",
                            value=get_waktu_jkt().date() + timedelta(days=1),
                            format="DD/MM/YYYY",
                            key="plot_tgl_kirim"
                        )
                    with c_dst2:
                        target_penerima_final_input = st.text_input(
                            "Label Target Penerima yang Disematkan ke Slot Rak:",
                            value=target_penerima_pool_str,
                            help="Otomatis terisi dari daftar penerima di Langkah 2. Dapat disesuaikan bila perlu.",
                            key=f"plot_label_final_{hash(target_penerima_pool_str)}"
                        )

                    if st.button("✅ Simpan Plotting Pool ke Database", type="primary", use_container_width=True, key="btn_simpan_plotting"):
                        cust_clean = clean_str(target_penerima_final_input)
                        tgl_kirim_str = tgl_kirim_input.strftime("%d-%m-%Y")

                        if baris_tanpa_nama:
                            st.error("⚠️ Lengkapi terlebih dahulu Nama Penerima pada tabel di Langkah 2!")
                        elif not cust_clean or not penerima_valid_list:
                            st.error("⚠️ Minimal 1 Nama Penerima dan kebutuhan pengiriman wajib diisi!")
                        else:
                            alokasi_valid = []
                            err_plot = ""
                            for _, r_ed in edited_plot_df.iterrows():
                                p_ambil = safe_int(r_ed['Plot Utuh'])
                                d_ambil = safe_int(r_ed[col_plot_satuan])
                                if p_ambil == 0 and d_ambil == 0:
                                    continue
                                if p_ambil > safe_int(r_ed['Stok Utuh']) or d_ambil > safe_int(r_ed['Stok Dus/Sak']):
                                    err_plot = f"❌ Jumlah plot pada Rak {r_ed['Lokasi']} (Lot {r_ed['Lot Number']}) melebihi stok bebas tersedia!"
                                    break
                                alokasi_valid.append({
                                    'Lokasi': r_ed['Lokasi'],
                                    'Kolom': r_ed['Lokasi'].split("-")[0],
                                    'Baris': safe_int(r_ed['Lokasi'].split("-")[1]),
                                    'Lot': clean_str(r_ed['Lot Number']),
                                    'Akses': clean_str(r_ed['Akses Pintu']),
                                    'Plot_P': p_ambil,
                                    'Plot_D': d_ambil
                                })

                            if err_plot:
                                st.error(err_plot)
                            elif not alokasi_valid:
                                st.warning("⚠️ Tidak ada palet/pecahan yang di-plot (semua bernilai 0).")
                            else:
                                with st.spinner("Menyematkan Jadwal Kirim & Target Penerima Pool ke slot rak & jadwal_pengiriman..."):
                                    try:
                                        kolom_terlibat = sorted({x['Kolom'] for x in alokasi_valid})
                                        fresh_map = {}
                                        ver_map = {}
                                        work_map = {}
                                        for k in kolom_terlibat:
                                            arr = load_kolom_from_supabase(k)
                                            fresh_map[k] = copy.deepcopy(arr)
                                            ver_map[k] = st.session_state['kolom_versions'].get(k)
                                            work_map[k] = copy.deepcopy(arr)

                                        ok_pl = True
                                        err_tx_pl = ""
                                        for al in alokasi_valid:
                                            k_id, b_num, lot_id = al['Kolom'], al['Baris'], al['Lot']
                                            need_p, need_d = al['Plot_P'], al['Plot_D']
                                            dari_belakang = "BELAKANG" in al['Akses'].upper()

                                            baris_items = [
                                                d for d in work_map[k_id]
                                                if is_same_baris(d, b_num)
                                                and clean_str(d.get('Part Number')).upper() == part_plot_clean
                                                and clean_str(d.get('Lot Number')) == lot_id
                                                and clean_str(d.get('Jadwal Kirim')) == ""
                                                and clean_str(d.get('Target Penerima')) == ""
                                            ]
                                            baris_items.sort(
                                                key=lambda x: safe_float(x.get('Pallet Ke'), 0.0),
                                                reverse=dari_belakang
                                            )

                                            tagged_p = 0
                                            slot_pecahan_butuh = 1 if need_d > 0 else 0
                                            tagged_slot_pec = 0

                                            for slot_d in baris_items:
                                                ket_s = clean_str(slot_d.get('Keterangan')).lower()
                                                is_pec = ('pecahan' in ket_s or 'eceran' in ket_s)
                                                if not is_pec and tagged_p < need_p:
                                                    slot_d['Jadwal Kirim'] = tgl_kirim_str
                                                    slot_d['Target Penerima'] = cust_clean
                                                    tagged_p += 1
                                                elif is_pec and tagged_slot_pec < slot_pecahan_butuh:
                                                    slot_d['Jadwal Kirim'] = tgl_kirim_str
                                                    slot_d['Target Penerima'] = cust_clean
                                                    tagged_slot_pec += 1

                                            if tagged_p < need_p or tagged_slot_pec < slot_pecahan_butuh:
                                                ok_pl = False
                                                err_tx_pl = f"❌ Stok bebas di Rak {k_id}-{b_num} (Lot {lot_id}) berubah sebelum disimpan. Silakan klik 'Cari Lot & Lokasi Racking' ulang."
                                                break

                                        if not ok_pl:
                                            st.error(err_tx_pl)
                                        else:
                                            for k_u in kolom_terlibat:
                                                save_kolom_to_supabase(k_u, work_map[k_u], expected_version=ver_map[k_u])

                                            tot_pl_p = sum(x['Plot_P'] for x in alokasi_valid)
                                            tot_pl_d = sum(x['Plot_D'] for x in alokasi_valid)
                                            tot_pl_pcs = ((tot_pl_p * isi_pallet_master) + (tot_pl_d * pcs_satuan_master)) if isi_pallet_master > 0 else 0

                                            # Target bersih order (tanpa buffer jika buffer diaktifkan)
                                            target_order_p = max(0, tot_pl_p - (1 if pakai_buffer_1 and tot_pl_p > 1 else 0))
                                            target_order_d = tot_pl_d
                                            target_order_pcs = (
                                                int(qty_plot_pcs)
                                                if (mode_input_plot.startswith("🔢") and qty_plot_pcs > 0)
                                                else (((target_order_p * isi_pallet_master) + (target_order_d * pcs_satuan_master)) if isi_pallet_master > 0 else 0)
                                            )
                                            cat_jadwal = (
                                                f"Plot Rak: {tot_pl_p}P"
                                                + (f"+{tot_pl_d}{satuan_plot}" if tot_pl_d > 0 else "")
                                                + (" (Termasuk 1P Buffer)" if pakai_buffer_1 else "")
                                            )

                                            jadwal_undo_op = upsert_jadwal_pengiriman_ppic(
                                                jadwal_kirim=tgl_kirim_str,
                                                target_penerima=cust_clean,
                                                part_number=part_plot_clean,
                                                nama_produk=pilih_item_plot,
                                                qty_pallet=target_order_p,
                                                qty_pecahan=target_order_d,
                                                qty_pcs=target_order_pcs,
                                                catatan=cat_jadwal
                                            )

                                            ringkas_lok = ", ".join(
                                                f"{x['Lokasi']} ({x['Lot']}: {x['Plot_P']}P"
                                                + (f"+{x['Plot_D']}{satuan_plot}" if x['Plot_D'] > 0 else "")
                                                + ")"
                                                for x in alokasi_valid
                                            )
                                            req_pcs_note = f" | Total Req Pool: {qty_plot_pcs:,} pcs" if mode_input_plot.startswith("🔢") else ""
                                            det_pl = f"Jadwal: {tgl_kirim_str} | Penerima: {cust_clean}{req_pcs_note} | Lokasi: {ringkas_lok}"

                                            catat_log_mutasi(
                                                "PLOTTING OUTBOUND (PPIC)", ",".join(kolom_terlibat), "PLOT",
                                                pilih_item_plot, part_plot_clean, "-",
                                                tot_pl_p, tot_pl_d, 0,
                                                keterangan=det_pl,
                                                tujuan_kategori=f"PLOT: {cust_clean} ({tgl_kirim_str})",
                                                detail_sistem=det_pl,
                                                total_pcs=tot_pl_pcs
                                            )
                                            clear_all_rak_caches()
                                            st.session_state['plot_search_ready'] = False
                                            st.session_state.update({
                                                'undo_dict': copy.deepcopy(fresh_map),
                                                'undo_jadwal_ops': [jadwal_undo_op] if jadwal_undo_op else [],
                                                'action_msg': f"Plotting Pool {tot_pl_p}P {tot_pl_d} {satuan_plot} '{pilih_item_plot}' ({cust_clean} | Jadwal {tgl_kirim_str}) tersimpan!",
                                                'action_status': 'DONE'
                                            })
                                            st.rerun()
                                    except Exception as e:
                                        st.error(f"❌ Gagal menyimpan plotting: {e}")

        # --- MONITOR PROGRES JADWAL PENGIRIMAN (PPIC -> QC -> STAGING S-1) ---
        st.divider()
        st.subheader("📊 Monitor Progres Jadwal Pengiriman (Tabel `jadwal_pengiriman`)")
        df_jadwal_mon = load_jadwal_pengiriman_from_supabase()
        if df_jadwal_mon.empty:
            st.info("Belum ada catatan jadwal pengiriman di tabel `jadwal_pengiriman`.")
        else:
            tampil_semua_jadwal = st.checkbox(
                "Tampilkan juga jadwal berstatus `CANCELLED` / `IN_STAGING`",
                value=False,
                key="chk_show_all_jadwal_mon"
            )
            df_j_view = df_jadwal_mon.copy()
            if not tampil_semua_jadwal and "Status" in df_j_view.columns:
                df_j_view = df_j_view[~df_j_view["Status"].str.upper().isin(["CANCELLED", "BATAL"])]

            cols_j_avail = [
                c for c in [
                    "Jadwal Kirim", "Target Penerima", "Part Number", "Nama Produk",
                    "Qty_Pallet", "Qty_Pecahan", "Qty_Pcs",
                    "Realisasi_Pallet", "Realisasi_Pecahan", "Realisasi_Pcs",
                    "Status", "Catatan"
                ] if c in df_j_view.columns
            ]
            st.dataframe(df_j_view[cols_j_avail], hide_index=True, use_container_width=True)

        # --- MONITOR & BATALKAN PLOTTING AKTIF ---
        st.divider()
        st.subheader("📋 Daftar Plotting Aktif di Rak Gudang")
        if st.button("🔄 Muat Daftar Plotting Aktif", key="btn_load_active_plots"):
            all_act = load_all_rak_from_supabase()
            active_rows = []
            for item_ac in all_act:
                jk = clean_str(item_ac.get('Jadwal Kirim'))
                tp = clean_str(item_ac.get('Target Penerima'))
                if jk or tp:
                    ket_ac = clean_str(item_ac.get('Keterangan')).lower()
                    is_pec_ac = ('pecahan' in ket_ac or 'eceran' in ket_ac)
                    pec_val_ac = parse_keterangan(ket_ac)[0] if is_pec_ac else 0
                    active_rows.append({
                        'Jadwal Kirim': jk,
                        'Target Penerima': tp,
                        'Lokasi': f"{clean_str(item_ac.get('Kolom'))}-{safe_int(item_ac.get('Baris'))}",
                        'Part Number': clean_str(item_ac.get('Part Number')),
                        'Nama Produk': clean_str(item_ac.get('Nama Produk')),
                        'Lot Number': clean_str(item_ac.get('Lot Number')),
                        'Approval QC': clean_str(item_ac.get('Approval QC')) or "Menunggu QC",
                        'Pallet_Utuh': 0 if is_pec_ac else 1,
                        'Qty_Pecahan': pec_val_ac
                    })
            st.session_state['active_plots_list'] = active_rows

        if st.session_state.get('active_plots_list') is not None:
            act_list = st.session_state['active_plots_list']
            if not act_list:
                st.info("Saat ini tidak ada palet yang sedang dalam status Plotting Outbound.")
            else:
                df_act = pd.DataFrame(act_list)
                df_act_grp = df_act.groupby(
                    ['Jadwal Kirim', 'Target Penerima', 'Lokasi', 'Part Number', 'Nama Produk', 'Lot Number', 'Approval QC'],
                    as_index=False
                ).agg(
                    Pallet_Utuh=('Pallet_Utuh', 'sum'),
                    Qty_Pecahan=('Qty_Pecahan', 'sum')
                )
                st.dataframe(df_act_grp, hide_index=True, use_container_width=True)

                with st.expander("🗑️ Batalkan Plotting Aktif (Lepas Kunci Jadwal Kirim)"):
                    df_act_grp['Label_Batal'] = df_act_grp.apply(
                        lambda r: f"[{r['Jadwal Kirim']}] {r['Target Penerima']} | Rak {r['Lokasi']} | {r['Nama Produk']} (Lot {r['Lot Number']}) — {int(r['Pallet_Utuh'])}P {int(r['Qty_Pecahan'])} Pecahan",
                        axis=1
                    )
                    pilih_batal_list = st.multiselect(
                        "Pilih baris plotting yang ingin dibatalkan (dikembalikan ke stok bebas):",
                        options=df_act_grp['Label_Batal'].tolist(),
                        key="sel_batal_plotting"
                    )
                    if st.button("🔓 Batalkan Plotting Terpilih", type="secondary", key="btn_batal_plotting"):
                        if not pilih_batal_list:
                            st.warning("Pilih minimal 1 baris plotting yang akan dibatalkan.")
                        else:
                            try:
                                rows_to_cancel = df_act_grp[df_act_grp['Label_Batal'].isin(pilih_batal_list)]
                                kol_batal = sorted({r['Lokasi'].split("-")[0] for _, r in rows_to_cancel.iterrows()})
                                fresh_b, ver_b, work_b = {}, {}, {}
                                for k in kol_batal:
                                    arr = load_kolom_from_supabase(k)
                                    fresh_b[k] = copy.deepcopy(arr)
                                    ver_b[k] = st.session_state['kolom_versions'].get(k)
                                    work_b[k] = copy.deepcopy(arr)

                                kombinasi_batal = set()
                                for _, rc in rows_to_cancel.iterrows():
                                    k_b, b_b = rc['Lokasi'].split("-")[0], safe_int(rc['Lokasi'].split("-")[1])
                                    pn_b = clean_str(rc['Part Number']).upper()
                                    jk_b = clean_str(rc['Jadwal Kirim'])
                                    tp_b = clean_str(rc['Target Penerima'])
                                    kombinasi_batal.add((jk_b, tp_b, pn_b))

                                    for slot in work_b[k_b]:
                                        if (is_same_baris(slot, b_b)
                                                and clean_str(slot.get('Part Number')).upper() == pn_b
                                                and clean_str(slot.get('Lot Number')) == clean_str(rc['Lot Number'])
                                                and clean_str(slot.get('Jadwal Kirim')) == jk_b
                                                and clean_str(slot.get('Target Penerima')) == tp_b):
                                            slot['Jadwal Kirim'] = ""
                                            slot['Target Penerima'] = ""
                                            slot['Approval QC'] = ""

                                for k_u in kolom_batal:
                                    save_kolom_to_supabase(k_u, work_b[k_u], expected_version=ver_b[k_u])

                                for jk_b, tp_b, pn_b in kombinasi_batal:
                                    batalkan_jadwal_pengiriman_jika_kosong(jk_b, tp_b, pn_b)

                                catat_log_mutasi(
                                    "BATAL PLOTTING (PPIC)", ",".join(kol_batal), "PLOT",
                                    "Pembatalan Plotting Outbound", "-", "-", 0, 0, 0,
                                    keterangan=f"Membatalkan {len(rows_to_cancel)} grup plotting",
                                    tujuan_kategori="BATAL PLOTTING",
                                    detail_sistem="; ".join(pilih_batal_list)
                                )
                                clear_all_rak_caches()
                                st.session_state.update({
                                    'undo_dict': copy.deepcopy(fresh_b),
                                    'undo_jadwal_ops': [],
                                    'action_msg': f"Berhasil membatalkan {len(rows_to_cancel)} grup plotting (kembali ke stok bebas).",
                                    'action_status': 'DONE'
                                })
                                st.rerun()
                            except Exception as e:
                                st.error(f"❌ Gagal membatalkan plotting: {e}")
