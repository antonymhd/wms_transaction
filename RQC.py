import copy
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
import pandas as pd
from postgrest.exceptions import APIError
import streamlit as st
from supabase import Client, create_client

# ==========================================================
# 1. KONFIGURASI HALAMAN & SESSION STATE
# ==========================================================
st.set_page_config(
    page_title="RQC — Release & Approval QC",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded"
)

DEFAULT_SESSION_STATE = {
    'rqc_authenticated': False,
    'rqc_role_key': "",
    'rqc_role_label': "",
    'rqc_allowed_categories': [],
    'rqc_slide': 1,
    'selected_jk': "",
    'selected_tp': "",
    'kolom_versions': {},
    'undo_rak_dict': {},
    'undo_jadwal_rows': [],
    'action_msg': "",
    'action_status': None,
}
for k_st, v_st in DEFAULT_SESSION_STATE.items():
    if k_st not in st.session_state:
        st.session_state[k_st] = copy.deepcopy(v_st)

# ==========================================================
# 2. INIT SUPABASE, KONSTANTA TABEL & PIN 4 DIGIT PIC RQC
# ==========================================================
TBL_STOK_RAK = 'uji_coba_rak'
TBL_JADWAL_PENGIRIMAN = 'jadwal_pengiriman'
TBL_LOG_MUTASI = 'log_mutasi_rak'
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

def get_rqc_roles_config() -> dict:
    """Konfigurasi 3 PIC RQC (+ Admin QC) dengan PIN 4 digit dari st.secrets atau default."""
    sec_pins = st.secrets.get("rqc_pins", {}) if "rqc_pins" in st.secrets else {}
    return {
        "cup_natural_color": {
            "label": "PIC Cup Natural & Cup Color",
            "pin": str(sec_pins.get("cup_natural_color", "1011")).strip(),
            "categories": ["Cup Natural", "Cup Color"],
            "badge": "🟢 Cup Natural & 🌸 Cup Color",
        },
        "cup_printing": {
            "label": "PIC Cup Printing",
            "pin": str(sec_pins.get("cup_printing", "2202")).strip(),
            "categories": ["Cup Printing"],
            "badge": "🟠 Cup Printing",
        },
        "preform": {
            "label": "PIC Preform",
            "pin": str(sec_pins.get("preform", "3330")).strip(),
            "categories": ["All Preform"],
            "badge": "🔵 All Preform",
        },
        "admin_qc": {
            "label": "Supervisor / Admin QC (Semua Kategori)",
            "pin": str(sec_pins.get("admin_qc", "9999")).strip(),
            "categories": ["Cup Natural", "Cup Color", "Cup Printing", "All Preform"],
            "badge": "🛡️ Semua Kategori Produk",
        },
    }

# ==========================================================
# 3. FUNGSI SANITASI, KONVERSI & KLASIFIKASI PRODUK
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
    """Membaca kolom jsonb atau text JSON menjadi list Python secara aman."""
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

@st.cache_data(ttl=3600)
def load_master_produk() -> pd.DataFrame:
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
    kat_cols = [
        c for c in df_master_global.columns
        if any(k in c.lower() for k in ['kategori', 'jenis', 'group', 'tipe', 'nama'])
    ]
    for _, row in df_master_global.iterrows():
        pn = row['Part Number Clean']
        ip = pd.to_numeric(row.get('Isi 1 Pallet (pcs)', 0), errors='coerce')
        pb = pd.to_numeric(row.get('Box / Pallet', 0), errors='coerce')
        ps = pd.to_numeric(row.get('Sac / Pallet', 0), errors='coerce')
        meta_text = " ".join([str(row.get(c, '')) for c in kat_cols if pd.notna(row.get(c, ''))]).upper()
        master_dict[pn] = {
            'ip': 0 if pd.isna(ip) else int(round(float(ip))),
            'pb': 0 if pd.isna(pb) else int(round(float(pb))),
            'ps': 0 if pd.isna(ps) else int(round(float(ps))),
            'meta': meta_text,
        }

def klasifikasi_kategori_palet(part_num: str, nama_produk: str = "", baris: int = 0) -> str:
    """Klasifikasi kategori produk identik dengan rx_2d.py untuk pemisahan 3 PIC RQC."""
    pn = clean_str(part_num).upper()
    prod = clean_str(nama_produk).upper()
    meta = master_dict.get(pn, {}).get('meta', '')
    combined = f"{pn} {prod} {meta}"

    if "MOUNTEA" in combined and re.search(r'2[.,]9|3[.,]1', combined):
        return "Cup Color"

    if "PREFORM" in combined or "PFM" in combined or (1 <= safe_int(baris, 0) <= 16 and "CUP" not in combined):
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

def get_satuan_kemasan(part_number: str) -> str:
    pn = clean_str(part_number).upper()
    if pn.endswith(('D', 'G')):
        return "dus"
    if pn.endswith('C'):
        return "sak"
    if pn.endswith('A'):
        return "nictainer"
    return "qty"

def get_master_konversi(part_num: str):
    pn = clean_str(part_num).upper()
    info = master_dict.get(pn)
    if not info:
        return 0, 0
    isi_pallet = safe_int(info.get('ip'), 0)
    pcs_per_satuan = safe_int(info.get('pb') if pn.endswith(('D', 'G')) else info.get('ps'), 0)
    return isi_pallet, pcs_per_satuan

def parse_lot_date(lot_str: str) -> datetime:
    cleaned = clean_str(lot_str)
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

def parse_keterangan_stok(row_ket):
    ket_str = clean_str(row_ket).lower()
    if not ket_str or ket_str in ['nan', 'none', '-', 'utuh', 'full']:
        return 1, 0, 0
    if not any(k in ket_str for k in ['pecahan', 'eceran', 'dus', 'sak', 'pcs']):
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

def format_keterangan(pecahan: int, eceran: int) -> str:
    parts = []
    if safe_int(pecahan) > 0:
        parts.append(f"Pecahan: {safe_int(pecahan)} qty")
    if safe_int(eceran) > 0:
        parts.append(f"Eceran: {safe_int(eceran)} pcs")
    return " | ".join(parts)

def format_qty_ringkas(palet: int, pecahan: int, satuan: str, pcs: int = 0) -> str:
    parts = []
    if palet > 0:
        parts.append(f"{palet} Plt")
    if pecahan > 0:
        parts.append(f"{pecahan} {satuan.title()}")
    base = " + ".join(parts) if parts else "0 Plt"
    if pcs > 0:
        return f"{base} ({pcs:,} pcs)"
    return base

# ==========================================================
# 4. ADAPTER DATABASE SUPABASE (READ, WRITE, JADWAL & LOG)
# ==========================================================
def clear_rqc_caches():
    st.cache_data.clear()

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
    return semua

def is_valid_item(d: dict) -> bool:
    return clean_str(d.get('Part Number')) != ""

def is_same_baris(d: dict, baris_num: int) -> bool:
    return safe_int(d.get('Baris'), 0) == safe_int(baris_num, 0)

def get_max_slot(kolom_id: str, baris_num: int, records_baris: list) -> int:
    if kolom_id == 'S':
        return 999
    valid_parts = [clean_str(d.get('Part Number')).upper() for d in records_baris if is_valid_item(d)]
    is_all_box = bool(valid_parts) and all(pn.endswith(('D', 'G')) for pn in valid_parts)
    if is_all_box:
        return 32 if baris_num <= 16 else 46
    return 31 if baris_num <= 16 else 44

def update_bayangan_baris(records_baris: list, kolom_id: str, baris_num: int) -> list:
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

def save_kolom_to_supabase(kolom_id: str, records_list: list, expected_version: str = None):
    kol = clean_str(kolom_id).upper()
    if expected_version is not None:
        current_ver = get_kolom_db_version(kol)
        if current_ver and expected_version and current_ver != expected_version:
            raise RuntimeError(
                f"Konflik konkuren pada Kolom {kol}: data rak baru saja diubah oleh user/modul lain. "
                f"Muat ulang data terbaru sebelum menyimpan."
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

def update_jadwal_pengiriman_fields(j_id: int, fields_dict: dict):
    """Update jadwal_pengiriman secara aman untuk kolom jsonb maupun text."""
    payload = copy.deepcopy(fields_dict)
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    try:
        supabase.table(TBL_JADWAL_PENGIRIMAN).update(payload).eq("id", j_id).execute()
    except APIError:
        fallback_payload = {}
        for k, v in payload.items():
            if isinstance(v, (list, dict)):
                fallback_payload[k] = json.dumps(v, ensure_ascii=False)
            else:
                fallback_payload[k] = v
        supabase.table(TBL_JADWAL_PENGIRIMAN).update(fallback_payload).eq("id", j_id).execute()

@st.cache_data(ttl=60)
def load_all_rak_ag() -> pd.DataFrame:
    semua = []
    step = 1000
    offset = 0
    try:
        while True:
            res = (
                supabase.table(TBL_STOK_RAK)
                .select("*")
                .in_("kolom", KOLOM_RACKING_AG)
                .range(offset, offset + step - 1)
                .execute()
            )
            rows = res.data or []
            semua.extend(db_row_to_app_dict(r) for r in rows)
            if len(rows) < step:
                break
            offset += step
    except APIError as e:
        st.error(f"❌ Gagal membaca `{TBL_STOK_RAK}`: {e.message}")
        st.stop()
    except Exception as e:
        st.error(f"❌ Kesalahan koneksi Supabase: {e}")
        st.stop()

    if not semua:
        return pd.DataFrame(columns=[
            'Kolom', 'Baris', 'Pallet Ke', 'Part Number', 'Lot Number', 'Nama Produk',
            'Keterangan', 'Catatan', 'Approval QC', 'Jadwal Kirim', 'Target Penerima', 'Status'
        ])
    df = pd.DataFrame(semua)
    df['Baris'] = df['Baris'].apply(safe_int)
    df['Pallet Ke'] = df['Pallet Ke'].apply(safe_int)
    return df

@st.cache_data(ttl=60)
def load_jadwal_aktif() -> pd.DataFrame:
    try:
        res = (
            supabase.table(TBL_JADWAL_PENGIRIMAN)
            .select("*")
            .order("id", desc=False)
            .limit(1000)
            .execute()
        )
        rows = res.data or []
        if not rows:
            return pd.DataFrame()
        df_j = pd.DataFrame(rows)

        # Fallback kolom lama (tanggal_kirim -> jadwal_kirim, tujuan_kirim -> target_penerima)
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

        if 'skipped_lots' not in df_j.columns:
            df_j['skipped_lots'] = [[] for _ in range(len(df_j))]
        else:
            df_j['skipped_lots'] = df_j['skipped_lots'].apply(parse_json_list)

        if 'approved_lots' not in df_j.columns:
            df_j['approved_lots'] = [[] for _ in range(len(df_j))]
        else:
            df_j['approved_lots'] = df_j['approved_lots'].apply(parse_json_list)

        if 'Status' in df_j.columns:
            df_j = df_j[~df_j['Status'].str.upper().isin(['CANCELLED', 'BATAL', 'IN_STAGING', 'COMPLETED'])].copy()

        if not df_j.empty:
            df_j['Kategori'] = df_j.apply(
                lambda r: klasifikasi_kategori_palet(r.get('Part Number', ''), r.get('Nama Produk', '')),
                axis=1
            )
        return df_j
    except Exception as e:
        st.error(f"❌ Gagal membaca `{TBL_JADWAL_PENGIRIMAN}`: {e}")
        return pd.DataFrame()

def catat_log_mutasi(
    jenis, kolom, baris, produk, part_num, no_lot,
    pallet_utuh, pecahan, eceran, keterangan="",
    tujuan_kategori="", detail_sistem="", total_pcs=0, operator_name="PIC RQC"
):
    bar_int = safe_int(baris, 0)
    lok_str = f"{clean_str(kolom)}-{bar_int}" if bar_int > 0 else clean_str(kolom)
    tujuan_clean = clean_str(tujuan_kategori) or clean_str(keterangan)
    detail_clean = clean_str(detail_sistem)
    ket_gabungan = f"{tujuan_clean} | {detail_clean}".strip(" |") if detail_clean else tujuan_clean

    row_insert = {
        "waktu_transaksi": datetime.now(timezone.utc).isoformat(),
        "arus": "KOREKSI",
        "jenis_transaksi": clean_str(jenis),
        "lokasi_rak": lok_str,
        "kolom": clean_str(kolom),
        "baris": bar_int,
        "part_number": clean_str(part_num),
        "nama_produk": clean_str(produk),
        "lot_number": clean_str(no_lot) or "-",
        "mutasi_pallet": safe_int(pallet_utuh, 0),
        "mutasi_pecahan": safe_int(pecahan, 0),
        "mutasi_eceran": safe_int(eceran, 0),
        "total_pcs": safe_int(total_pcs, 0),
        "tujuan_kategori": tujuan_clean,
        "detail_sistem": detail_clean,
        "operator": clean_str(operator_name) or "PIC RQC",
        "keterangan": ket_gabungan,
    }
    try:
        supabase.table(TBL_LOG_MUTASI).insert(row_insert).execute()
    except Exception:
        pass

# ==========================================================
# 5. ENGINE ANALISIS STOK BEBAS FIFO, APPROVAL & SINKRONISASI
# ==========================================================
def hitung_slot_approved_item(df_rak: pd.DataFrame, jk: str, tp: str, pn: str) -> dict:
    """Menghitung total palet & pecahan yang sudah di-approve QC untuk (jk, tp, pn)."""
    if df_rak.empty:
        return {"approved_p": 0, "approved_d": 0, "approved_pcs": 0, "groups": []}

    sub = df_rak[
        (df_rak['Jadwal Kirim'] == clean_str(jk)) &
        (df_rak['Target Penerima'] == clean_str(tp)) &
        (df_rak['Part Number'] == clean_str(pn).upper())
    ].copy()

    if sub.empty:
        return {"approved_p": 0, "approved_d": 0, "approved_pcs": 0, "groups": []}

    isi_p, pcs_s = get_master_konversi(pn)
    tot_p, tot_d, tot_ec = 0, 0, 0
    groups = []

    sub = sub.sort_values(by=['Kolom', 'Baris', 'Pallet Ke'], ascending=[True, True, True])
    for (kol, bar, lot, app_qc), grp in sub.groupby(['Kolom', 'Baris', 'Lot Number', 'Approval QC'], dropna=False):
        u, p_val, e_val = 0, 0, 0
        for _, r in grp.iterrows():
            du, dp, de = parse_keterangan_stok(r.get('Keterangan', ''))
            u += du
            p_val += dp
            e_val += de
        tot_p += u
        tot_d += p_val
        tot_ec += e_val
        pallets = sorted(grp['Pallet Ke'].tolist())
        plt_range = f"{pallets[0]}–{pallets[-1]}" if len(pallets) > 1 else str(pallets[0])
        pcs_grp = (u * isi_p) + (p_val * pcs_s) + e_val if isi_p > 0 else e_val
        groups.append({
            "Kolom": kol,
            "Baris": int(bar),
            "Lokasi": f"{kol}-{int(bar)}",
            "Lot Number": clean_str(lot) or "-",
            "Pallet Range": plt_range,
            "Palet Utuh": int(u),
            "Pecahan": int(p_val),
            "Total Pcs": int(pcs_grp),
            "Approval QC": clean_str(app_qc),
        })

    tot_pcs = (tot_p * isi_p) + (tot_d * pcs_s) + tot_ec if isi_p > 0 else tot_ec
    return {
        "approved_p": int(tot_p),
        "approved_d": int(tot_d),
        "approved_pcs": int(tot_pcs),
        "groups": groups,
    }

def bangun_kandidat_stok_bebas_fifo(
    df_rak: pd.DataFrame,
    pn: str,
    skipped_lot_set: set
) -> list:
    """
    Memindai kolam stok bebas (Jadwal Kirim == '' dan Target Penerima == '') di Kolom A-G,
    menyaring keluar Lot yang di-skip untuk customer & tanggal ini,
    lalu mengurutkan berdasarkan Strict FIFO + Akses Pintu Lorong.
    """
    pn_clean = clean_str(pn).upper()
    if df_rak.empty:
        return []

    sub_item = df_rak[
        (df_rak['Part Number'] == pn_clean) &
        (df_rak['Jadwal Kirim'] == "") &
        (df_rak['Target Penerima'] == "")
    ].copy()

    if sub_item.empty:
        return []

    max_plt_rak_map = (
        df_rak.groupby(['Kolom', 'Baris'])['Pallet Ke']
        .max()
        .to_dict()
    )

    isi_p, pcs_s = get_master_konversi(pn_clean)
    kandidat_list = []

    for (kol, bar, lot), grp in sub_item.groupby(['Kolom', 'Baris', 'Lot Number'], dropna=False):
        lot_clean = clean_str(lot) or "-"
        if lot_clean in skipped_lot_set:
            continue

        u, p_val, e_val = 0, 0, 0
        for _, r in grp.iterrows():
            du, dp, de = parse_keterangan_stok(r.get('Keterangan', ''))
            u += du
            p_val += dp
            e_val += de

        if u == 0 and p_val == 0 and e_val == 0:
            continue

        pallets = sorted(grp['Pallet Ke'].tolist())
        plt_range = f"{pallets[0]}–{pallets[-1]}" if len(pallets) > 1 else str(pallets[0])
        max_grp_plt = max(pallets)
        max_rak_plt = safe_int(max_plt_rak_map.get((kol, bar), max_grp_plt), max_grp_plt)
        terhalang_plt = max(0, max_rak_plt - max_grp_plt)

        tgl_dt = parse_lot_date(lot_clean)
        tgl_str = tgl_dt.strftime("%d-%m-%Y") if tgl_dt.year != 2099 else "-"
        pcs_grp = (u * isi_p) + (p_val * pcs_s) + e_val if isi_p > 0 else e_val

        kandidat_list.append({
            "Kolom": kol,
            "Baris": int(bar),
            "Lokasi": f"{kol}-{int(bar)}",
            "Lot Number": lot_clean,
            "Pallet Range": plt_range,
            "Tgl Prod": tgl_str,
            "Tgl_Sort": tgl_dt,
            "Terhalang": int(terhalang_plt),
            "Akses Lorong": "✅ Depan (Siap Ambil)" if terhalang_plt == 0 else f"⚠️ Terhalang {terhalang_plt} Plt",
            "Stok Palet": int(u),
            "Stok Pecahan": int(p_val),
            "Total Pcs": int(pcs_grp),
        })

    kandidat_list.sort(key=lambda x: (x["Tgl_Sort"], x["Terhalang"], x["Kolom"], x["Baris"]))
    return kandidat_list

def sinkronkan_status_jadwal_item(
    jadwal_row: dict,
    df_rak_terbaru: pd.DataFrame,
    skipped_entries: list = None
) -> str:
    """Memperbarui status, approved_lots, dan skipped_lots pada baris jadwal_pengiriman."""
    j_id = jadwal_row.get("id")
    if j_id is None:
        return clean_str(jadwal_row.get("Status"))

    cur_status = clean_str(jadwal_row.get("Status")).upper()
    if cur_status in ["CANCELLED", "BATAL", "IN_STAGING", "COMPLETED"]:
        return cur_status

    jk = clean_str(jadwal_row.get("Jadwal Kirim"))
    tp = clean_str(jadwal_row.get("Target Penerima"))
    pn = clean_str(jadwal_row.get("Part Number")).upper()
    target_p = safe_int(jadwal_row.get("Qty_Pallet"), 0)
    target_d = safe_int(jadwal_row.get("Qty_Pecahan"), 0)

    if skipped_entries is None:
        skipped_entries = parse_json_list(jadwal_row.get("skipped_lots"))
    skipped_lot_set = {clean_str(x.get("lot_number")) for x in skipped_entries if clean_str(x.get("lot_number"))}

    app_info = hitung_slot_approved_item(df_rak_terbaru, jk, tp, pn)
    app_p = app_info["approved_p"]
    app_d = app_info["approved_d"]

    if (target_p + target_d) > 0 and app_p >= target_p and app_d >= target_d:
        new_status = "QC_APPROVED"
    else:
        kandidat_bebas = bangun_kandidat_stok_bebas_fifo(df_rak_terbaru, pn, skipped_lot_set)
        free_p = sum(k["Stok Palet"] for k in kandidat_bebas)
        free_d = sum(k["Stok Pecahan"] for k in kandidat_bebas)
        if (app_p + free_p) < target_p or (app_d + free_d) < target_d:
            new_status = "QC_SHORTAGE"
        elif app_p > 0 or app_d > 0:
            new_status = "QC_PARTIAL"
        else:
            new_status = "PLOTTED"

    approved_summary = [
        {
            "lokasi": g["Lokasi"],
            "lot_number": g["Lot Number"],
            "pallet_range": g["Pallet Range"],
            "palet_utuh": g["Palet Utuh"],
            "pecahan": g["Pecahan"],
            "total_pcs": g["Total Pcs"],
            "approval_qc": g["Approval QC"],
        }
        for g in app_info["groups"]
    ]

    update_jadwal_pengiriman_fields(j_id, {
        "status": new_status,
        "approved_lots": approved_summary,
        "skipped_lots": skipped_entries,
    })

    return new_status

def eksekusi_approve_stok_rak(
    jk: str,
    tp: str,
    pn: str,
    nama_produk: str,
    rencana_approve: list,
    pic_stamp: str
) -> tuple:
    """
    Mengunci slot-slot terpilih di uji_coba_rak secara eksklusif untuk (jk, tp).
    rencana_approve: list of dict {Kolom, Baris, Lot Number, approve_p, approve_d, catatan_qc}
    Mengembalikan (snapshot_kolom_lama, total_p_locked, total_d_locked, total_pcs_locked).
    """
    kolom_terlibat = sorted({clean_str(r["Kolom"]).upper() for r in rencana_approve})
    snapshot_lama = {}
    working_map = {}
    versions_map = {}

    for kol in kolom_terlibat:
        arr = load_kolom_from_supabase(kol)
        snapshot_lama[kol] = copy.deepcopy(arr)
        working_map[kol] = copy.deepcopy(arr)
        versions_map[kol] = st.session_state['kolom_versions'].get(kol)

    isi_p, pcs_s = get_master_konversi(pn)
    tot_p_locked, tot_d_locked = 0, 0

    for req in rencana_approve:
        kol = clean_str(req["Kolom"]).upper()
        bar = safe_int(req["Baris"], 0)
        lot = clean_str(req["Lot Number"])
        need_p = safe_int(req.get("approve_p"), 0)
        need_d = safe_int(req.get("approve_d"), 0)
        cat_qc = clean_str(req.get("catatan_qc"))

        if need_p <= 0 and need_d <= 0:
            continue

        label_approval = f"APPROVED | {pic_stamp}" + (f" | {cat_qc}" if cat_qc else "")
        baris_records = [d for d in working_map[kol] if is_same_baris(d, bar)]
        lain_records = [d for d in working_map[kol] if not is_same_baris(d, bar)]

        utuh_indices = []
        pecahan_indices = []
        for idx_r, slot in enumerate(baris_records):
            if (
                clean_str(slot.get('Part Number')).upper() == pn and
                (clean_str(slot.get('Lot Number')) or "-") == lot and
                clean_str(slot.get('Jadwal Kirim')) == "" and
                clean_str(slot.get('Target Penerima')) == ""
            ):
                u, p_val, _ = parse_keterangan_stok(slot.get('Keterangan', ''))
                if u > 0:
                    utuh_indices.append((safe_float(slot.get('Pallet Ke'), 0.0), idx_r))
                elif p_val > 0:
                    pecahan_indices.append((safe_float(slot.get('Pallet Ke'), 0.0), idx_r, p_val))

        utuh_indices.sort(key=lambda x: x[0], reverse=True)
        pecahan_indices.sort(key=lambda x: x[0], reverse=True)

        if len(utuh_indices) < need_p:
            raise ValueError(
                f"Stok bebas palet utuh di Rak {kol}-{bar} (Lot {lot}) tersisa {len(utuh_indices)} Plt, "
                f"kurang dari {need_p} Plt yang diminta."
            )

        tot_pecahan_avail = sum(x[2] for x in pecahan_indices)
        if tot_pecahan_avail < need_d:
            raise ValueError(
                f"Stok bebas pecahan di Rak {kol}-{bar} (Lot {lot}) tersisa {tot_pecahan_avail}, "
                f"kurang dari {need_d} yang diminta."
            )

        for i_u in range(need_p):
            _, idx_slot = utuh_indices[i_u]
            baris_records[idx_slot]['Jadwal Kirim'] = jk
            baris_records[idx_slot]['Target Penerima'] = tp
            baris_records[idx_slot]['Approval QC'] = label_approval
            tot_p_locked += 1

        sisa_need_d = need_d
        extra_split_slots = []
        for _, idx_p_slot, avail_d_slot in pecahan_indices:
            if sisa_need_d <= 0:
                break
            if avail_d_slot <= sisa_need_d:
                baris_records[idx_p_slot]['Jadwal Kirim'] = jk
                baris_records[idx_p_slot]['Target Penerima'] = tp
                baris_records[idx_p_slot]['Approval QC'] = label_approval
                sisa_need_d -= avail_d_slot
                tot_d_locked += avail_d_slot
            else:
                sisa_bebas_slot = avail_d_slot - sisa_need_d
                _, _, ec_orig = parse_keterangan_stok(baris_records[idx_p_slot].get('Keterangan', ''))
                baris_records[idx_p_slot]['Keterangan'] = format_keterangan(sisa_bebas_slot, ec_orig)

                locked_clone = copy.deepcopy(baris_records[idx_p_slot])
                locked_clone['Keterangan'] = format_keterangan(sisa_need_d, 0)
                locked_clone['Jadwal Kirim'] = jk
                locked_clone['Target Penerima'] = tp
                locked_clone['Approval QC'] = label_approval
                extra_split_slots.append((idx_p_slot, locked_clone))

                tot_d_locked += sisa_need_d
                sisa_need_d = 0

        if extra_split_slots:
            for idx_ins, clone_obj in sorted(extra_split_slots, key=lambda x: x[0], reverse=True):
                baris_records.insert(idx_ins + 1, clone_obj)
            baris_records = update_bayangan_baris(baris_records, kol, bar)

        working_map[kol] = lain_records + baris_records

    for kol in kolom_terlibat:
        save_kolom_to_supabase(kol, working_map[kol], expected_version=versions_map[kol])

    tot_pcs_locked = (tot_p_locked * isi_p) + (tot_d_locked * pcs_s) if isi_p > 0 else 0
    return snapshot_lama, tot_p_locked, tot_d_locked, tot_pcs_locked

def konsolidasikan_pecahan_bebas_baris(records_kolom: list, kolom_id: str, baris_num: int, pn: str) -> list:
    """Menggabungkan kembali slot pecahan bebas hasil split untuk (pn, lot) yang sama di satu baris."""
    isi_p, pcs_s = get_master_konversi(pn)
    max_unit_per_palet = (isi_p // pcs_s) if (isi_p > 0 and pcs_s > 0) else 0

    baris_records = [d for d in records_kolom if is_same_baris(d, baris_num)]
    lain_records = [d for d in records_kolom if not is_same_baris(d, baris_num)]

    merged_baris = []
    free_frac_index = {}

    for slot in baris_records:
        s_pn = clean_str(slot.get('Part Number')).upper()
        s_lot = clean_str(slot.get('Lot Number')) or "-"
        s_jk = clean_str(slot.get('Jadwal Kirim'))
        s_tp = clean_str(slot.get('Target Penerima'))
        u, p_val, e_val = parse_keterangan_stok(slot.get('Keterangan', ''))

        if s_pn == pn and s_jk == "" and s_tp == "" and u == 0 and (p_val > 0 or e_val > 0):
            key_fl = (s_pn, s_lot)
            if key_fl in free_frac_index:
                target_slot = merged_baris[free_frac_index[key_fl]]
                _, prev_p, prev_e = parse_keterangan_stok(target_slot.get('Keterangan', ''))
                gab_p = prev_p + p_val
                gab_e = prev_e + e_val
                if max_unit_per_palet == 0 or gab_p < max_unit_per_palet:
                    target_slot['Keterangan'] = format_keterangan(gab_p, gab_e)
                    continue
            free_frac_index[key_fl] = len(merged_baris)
        merged_baris.append(slot)

    if len(merged_baris) != len(baris_records):
        merged_baris = update_bayangan_baris(merged_baris, kolom_id, baris_num)

    return lain_records + merged_baris

# ==========================================================
# 6. GERBANG LOGIN 3 PIC RQC (PIN 4 DIGIT)
# ==========================================================
ROLES_CONFIG = get_rqc_roles_config()

if not st.session_state.get('rqc_authenticated', False):
    st.title("🛡️ RQC — Release & Approval Quality Control")
    st.caption("Silakan pilih divisi PIC QC dan masukkan PIN 4 digit untuk membuka jadwal pengiriman tanggung jawab Anda.")

    col_login_l, col_login_r = st.columns([1.4, 1])
    with col_login_l:
        with st.container(border=True):
            st.subheader("🔐 Login Operator RQC")
            role_keys = list(ROLES_CONFIG.keys())
            pilih_role_key = st.selectbox(
                "Pilih Divisi PIC RQC:",
                options=role_keys,
                format_func=lambda k: f"{ROLES_CONFIG[k]['label']}  ({ROLES_CONFIG[k]['badge']})",
                key="login_rqc_role_sel"
            )
            pin_input = st.text_input(
                "Masukkan PIN 4 Digit:",
                type="password",
                max_chars=4,
                placeholder="••••",
                key="login_rqc_pin"
            )

            if st.button("🔓 Masuk ke Dashboard RQC", type="primary", use_container_width=True, key="btn_rqc_login"):
                expected_pin = ROLES_CONFIG[pilih_role_key]["pin"]
                if len(clean_str(pin_input)) != 4 or not clean_str(pin_input).isdigit():
                    st.error("❌ PIN harus terdiri dari 4 digit angka.")
                elif hmac.compare_digest(clean_str(pin_input), expected_pin):
                    role_obj = ROLES_CONFIG[pilih_role_key]
                    st.session_state['rqc_authenticated'] = True
                    st.session_state['rqc_role_key'] = pilih_role_key
                    st.session_state['rqc_role_label'] = role_obj['label']
                    st.session_state['rqc_allowed_categories'] = role_obj['categories']
                    st.session_state['rqc_slide'] = 1
                    st.rerun()
                else:
                    st.error("❌ PIN 4 digit salah! Akses ditolak.")

    with col_login_r:
        with st.container(border=True):
            st.markdown("#### 📋 Pembagian Tanggung Jawab PIC")
            st.markdown(
                "- **PIC Cup Natural & Cup Color:** Memeriksa & approve seluruh item `Cup Natural` dan `Cup Color`.\n"
                "- **PIC Cup Printing:** Memeriksa & approve seluruh item `Cup Printing`.\n"
                "- **PIC Preform:** Memeriksa & approve seluruh item `All Preform`.\n\n"
                "Jadwal pengiriman dari PPIC otomatis disaring sesuai kategori divisi masing-masing."
            )
    st.stop()

# ==========================================================
# 7. SIDEBAR USER AKTIF, SINKRONISASI & BANNER UNDO
# ==========================================================
active_role_key = st.session_state['rqc_role_key']
active_role_info = ROLES_CONFIG.get(active_role_key, ROLES_CONFIG['admin_qc'])
allowed_categories = st.session_state['rqc_allowed_categories']
pic_audit_stamp = active_role_info['label']

st.sidebar.header("👤 Sesi PIC RQC Aktif")
st.sidebar.success(f"**{active_role_info['label']}**\n\nCakupan: {active_role_info['badge']}")

if st.sidebar.button("🔄 Refresh Data Terbaru", use_container_width=True, type="primary"):
    clear_rqc_caches()
    st.rerun()

if st.sidebar.button("🚪 Ganti PIC / Kunci Layar", use_container_width=True):
    for k_rst, v_rst in DEFAULT_SESSION_STATE.items():
        st.session_state[k_rst] = copy.deepcopy(v_rst)
    st.rerun()

st.title("🛡️ Release & Approval QC (RQC)")
st.caption(f"Mode PIC: **{active_role_info['label']}** ({active_role_info['badge']}) | Terhubung ke `jadwal_pengiriman` & `uji_coba_rak`")

if st.session_state['action_status'] == 'DONE':
    st.toast(f"Berhasil: {st.session_state['action_msg']}", icon="✅")
    has_undo_data = bool(
        st.session_state.get('undo_rak_dict') or
        st.session_state.get('undo_jadwal_rows')
    )
    with st.container(border=True):
        st.success(f"✅ **Sukses:** {st.session_state['action_msg']}")
        c_u1, c_u2, c_u3 = st.columns([2.2, 1, 1])
        with c_u1:
            st.caption("Jika terjadi kesalahan Approve atau Skip, kembalikan status rak & jadwal ke kondisi persis sebelumnya.")
        with c_u2:
            if has_undo_data and st.button("🔙 UNDO AKSI INI", type="primary", use_container_width=True, key="btn_rqc_undo"):
                with st.spinner("Memulihkan data ke kondisi sebelum aksi terakhir..."):
                    rak_snap = copy.deepcopy(st.session_state.get('undo_rak_dict') or {})
                    jadwal_snap = copy.deepcopy(st.session_state.get('undo_jadwal_rows') or [])
                    pesan_batal = st.session_state['action_msg']

                    for kol_u, dat_u in rak_snap.items():
                        save_kolom_to_supabase(kol_u, dat_u)

                    for j_prev in jadwal_snap:
                        j_id_u = j_prev.get("id")
                        if j_id_u is not None:
                            update_jadwal_pengiriman_fields(j_id_u, {
                                "status": j_prev.get("Status", "PLOTTED"),
                                "approved_lots": parse_json_list(j_prev.get("approved_lots")),
                                "skipped_lots": parse_json_list(j_prev.get("skipped_lots")),
                            })

                    catat_log_mutasi(
                        "UNDO RQC", ",".join(rak_snap.keys()) if rak_snap else "RQC", "0",
                        "Pembatalan Aksi QC", "-", "-", 0, 0, 0,
                        keterangan=f"Undo RQC: {pesan_batal}",
                        tujuan_kategori="UNDO QC",
                        detail_sistem=pesan_batal,
                        operator_name=pic_audit_stamp
                    )
                    clear_rqc_caches()
                    st.session_state['undo_rak_dict'] = {}
                    st.session_state['undo_jadwal_rows'] = []
                    st.session_state['action_status'] = 'UNDONE'
                    st.rerun()
        with c_u3:
            if st.button("Tutup Notifikasi", use_container_width=True, key="btn_rqc_close_toast"):
                st.session_state['undo_rak_dict'] = {}
                st.session_state['undo_jadwal_rows'] = []
                st.session_state['action_status'] = None
                st.rerun()

elif st.session_state['action_status'] == 'UNDONE':
    with st.container(border=True):
        st.warning("⏪ **Aksi terakhir berhasil dibatalkan.** Data telah kembali persis seperti semula.")
        if st.button("Tutup Pesan", use_container_width=True, key="btn_rqc_close_undone"):
            st.session_state['action_status'] = None
            st.rerun()

# ==========================================================
# 8. MUAT DATA JADWAL & STOK RAK (DISARING SESUAI PIC)
# ==========================================================
df_jadwal_all = load_jadwal_aktif()
df_rak_all = load_all_rak_ag()

if df_jadwal_all.empty:
    st.info("📭 Belum ada jadwal pengiriman aktif dari PPIC pada tabel `jadwal_pengiriman`.")
    st.stop()

df_jadwal_pic = df_jadwal_all[df_jadwal_all['Kategori'].isin(allowed_categories)].copy()

if df_jadwal_pic.empty:
    st.info(
        f"📭 Tidak ada jadwal pengiriman aktif yang memuat item untuk **{active_role_info['label']}** "
        f"({active_role_info['badge']}) saat ini."
    )
    st.stop()

# ==========================================================
# SLIDE 1: AGENDA JADWAL KIRIM & RINGKASAN CUSTOMER
# ==========================================================
if st.session_state['rqc_slide'] == 1:
    daftar_tgl = sorted(
        df_jadwal_pic['Jadwal Kirim'].unique().tolist(),
        key=lambda d: datetime.strptime(d, "%d-%m-%Y") if re.fullmatch(r'\d{2}-\d{2}-\d{4}', d) else datetime(2099, 12, 31)
    )

    c_f1, c_f2 = st.columns([1.4, 2.6])
    with c_f1:
        pilih_tgl_filter = st.selectbox(
            "📅 Filter Tanggal Jadwal Kirim:",
            options=["Semua Tanggal Aktif"] + daftar_tgl,
            index=1 if len(daftar_tgl) >= 1 else 0,
            key="rqc_filter_tgl_s1"
        )
    with c_f2:
        cari_cust_s1 = st.text_input(
            "🔍 Cari Customer / Part Number / Nama Produk:",
            placeholder="Ketik nama customer atau item...",
            key="rqc_search_s1"
        )

    df_view_s1 = df_jadwal_pic.copy()
    if pilih_tgl_filter != "Semua Tanggal Aktif":
        df_view_s1 = df_view_s1[df_view_s1['Jadwal Kirim'] == pilih_tgl_filter]

    if clean_str(cari_cust_s1):
        q_s1 = clean_str(cari_cust_s1).lower()
        df_view_s1 = df_view_s1[
            df_view_s1['Target Penerima'].str.lower().str.contains(q_s1, na=False) |
            df_view_s1['Part Number'].str.lower().str.contains(q_s1, na=False) |
            df_view_s1['Nama Produk'].str.lower().str.contains(q_s1, na=False)
        ]

    if df_view_s1.empty:
        st.warning("Tidak ada jadwal pengiriman yang cocok dengan filter pencarian.")
        st.stop()

    item_progress_rows = []
    for _, jrow in df_view_s1.iterrows():
        jk_v = jrow['Jadwal Kirim']
        tp_v = jrow['Target Penerima']
        pn_v = jrow['Part Number']
        nm_v = jrow['Nama Produk']
        sat_v = get_satuan_kemasan(pn_v)
        tgt_p = safe_int(jrow['Qty_Pallet'], 0)
        tgt_d = safe_int(jrow['Qty_Pecahan'], 0)

        skipped_entries = parse_json_list(jrow.get('skipped_lots'))
        skipped_set = {
            clean_str(x.get('lot_number'))
            for x in skipped_entries
            if clean_str(x.get('lot_number'))
        }

        app_stat = hitung_slot_approved_item(df_rak_all, jk_v, tp_v, pn_v)
        app_p = app_stat['approved_p']
        app_d = app_stat['approved_d']
        sisa_p = max(0, tgt_p - app_p)
        sisa_d = max(0, tgt_d - app_d)

        kand_free = bangun_kandidat_stok_bebas_fifo(df_rak_all, pn_v, skipped_set)
        free_p = sum(k['Stok Palet'] for k in kand_free)
        free_d = sum(k['Stok Pecahan'] for k in kand_free)

        if (tgt_p + tgt_d) > 0 and app_p >= tgt_p and app_d >= tgt_d:
            st_lbl = "QC_APPROVED"
        elif (app_p + free_p) < tgt_p or (app_d + free_d) < tgt_d:
            st_lbl = "QC_SHORTAGE"
        elif app_p > 0 or app_d > 0:
            st_lbl = "QC_PARTIAL"
        else:
            st_lbl = "PLOTTED"

        item_progress_rows.append({
            "id": jrow.get("id"),
            "Jadwal Kirim": jk_v,
            "Target Penerima": tp_v,
            "Part Number": pn_v,
            "Nama Produk": nm_v,
            "Kategori": jrow['Kategori'],
            "Satuan": sat_v,
            "Target_P": tgt_p,
            "Target_D": tgt_d,
            "Approved_P": app_p,
            "Approved_D": app_d,
            "Sisa_P": sisa_p,
            "Sisa_D": sisa_d,
            "Free_P": free_p,
            "Free_D": free_d,
            "Status_Live": st_lbl,
            "Catatan": clean_str(jrow.get("Catatan")),
        })

    df_prog = pd.DataFrame(item_progress_rows)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Item Tanggung Jawab Anda", f"{len(df_prog)} Item")
    m2.metric("✅ Sudah QC Approved", f"{int((df_prog['Status_Live'] == 'QC_APPROVED').sum())} Item")
    m3.metric("⏳ Menunggu / Partial QC", f"{int(df_prog['Status_Live'].isin(['PLOTTED', 'QC_PARTIAL']).sum())} Item")
    m4.metric("🚨 Stok Bebas Kurang (Shortage)", f"{int((df_prog['Status_Live'] == 'QC_SHORTAGE').sum())} Item")

    st.divider()
    st.subheader("📋 Daftar Jadwal Pengiriman per Customer / Pool")

    grouped_cust = df_prog.groupby(['Jadwal Kirim', 'Target Penerima'], sort=False)
    for idx_card, ((jk_card, tp_card), grp_c) in enumerate(grouped_cust):
        tot_item_c = len(grp_c)
        done_item_c = int((grp_c['Status_Live'] == 'QC_APPROVED').sum())
        short_item_c = int((grp_c['Status_Live'] == 'QC_SHORTAGE').sum())

        other_div_cnt = int(
            df_jadwal_all[
                (df_jadwal_all['Jadwal Kirim'] == jk_card) &
                (df_jadwal_all['Target Penerima'] == tp_card) &
                (~df_jadwal_all['Kategori'].isin(allowed_categories))
            ].shape[0]
        )
        other_div_note = f"  |  ℹ️ *+{other_div_cnt} item divisi QC lain*" if other_div_cnt > 0 else ""

        if done_item_c == tot_item_c:
            header_badge = "🟢 SELESAI QC APPROVED"
        elif short_item_c > 0:
            header_badge = f"🔴 SHORTAGE ({done_item_c}/{tot_item_c} Item Approved)"
        elif done_item_c > 0 or (grp_c['Approved_P'].sum() + grp_c['Approved_D'].sum()) > 0:
            header_badge = f"🟡 PROGRES PARSIAL ({done_item_c}/{tot_item_c} Item Approved)"
        else:
            header_badge = f"⚪ MENUNGGU PEMERIKSAAN QC (0/{tot_item_c} Item)"

        with st.container(border=True):
            ch1, ch2 = st.columns([3.2, 1.1])
            with ch1:
                st.markdown(f"#### 🚚 {tp_card}")
                st.caption(f"📅 Jadwal Kirim: **{jk_card}**  |  Status Divisi Anda: **{header_badge}**{other_div_note}")
            with ch2:
                if st.button(
                    "🔍 Periksa & Approve Stok",
                    key=f"btn_open_rqc_{idx_card}_{jk_card}_{tp_card}",
                    type="primary" if done_item_c < tot_item_c else "secondary",
                    use_container_width=True
                ):
                    st.session_state['selected_jk'] = jk_card
                    st.session_state['selected_tp'] = tp_card
                    st.session_state['rqc_slide'] = 2
                    st.rerun()

            disp_c = pd.DataFrame([
                {
                    "Part Number": r['Part Number'],
                    "Nama Produk": r['Nama Produk'],
                    "Kategori": r['Kategori'],
                    "Target PPIC": format_qty_ringkas(r['Target_P'], r['Target_D'], r['Satuan']),
                    "Sudah Approved": format_qty_ringkas(r['Approved_P'], r['Approved_D'], r['Satuan']),
                    "Sisa Kebutuhan": format_qty_ringkas(r['Sisa_P'], r['Sisa_D'], r['Satuan']),
                    "Stok Bebas Rak": format_qty_ringkas(r['Free_P'], r['Free_D'], r['Satuan']),
                    "Status": r['Status_Live'],
                }
                for _, r in grp_c.iterrows()
            ])
            st.dataframe(disp_c, hide_index=True, use_container_width=True)

# ==========================================================
# SLIDE 2: PEMERIKSAAN LOT FIFO, APPROVE & SKIP PER CUSTOMER
# ==========================================================
else:
    sel_jk = st.session_state.get('selected_jk', '')
    sel_tp = st.session_state.get('selected_tp', '')

    col_nav1, col_nav2 = st.columns([1.2, 3.8])
    with col_nav1:
        if st.button("⬅️ Kembali ke Daftar Jadwal", use_container_width=True, key="btn_back_s1"):
            st.session_state['rqc_slide'] = 1
            st.rerun()
    with col_nav2:
        st.markdown(f"### 🚚 {sel_tp}  —  📅 Jadwal Kirim: `{sel_jk}`")

    df_items_detail = df_jadwal_pic[
        (df_jadwal_pic['Jadwal Kirim'] == sel_jk) &
        (df_jadwal_pic['Target Penerima'] == sel_tp)
    ].copy()

    if df_items_detail.empty:
        st.warning("Jadwal pengiriman ini sudah tidak aktif atau tidak memiliki item pada divisi Anda.")
        st.stop()

    for idx_it, (_, j_item) in enumerate(df_items_detail.iterrows()):
        pn_it = j_item['Part Number']
        nm_it = j_item['Nama Produk']
        kat_it = j_item['Kategori']
        sat_it = get_satuan_kemasan(pn_it)
        tgt_p = safe_int(j_item['Qty_Pallet'], 0)
        tgt_d = safe_int(j_item['Qty_Pecahan'], 0)
        tgt_pcs = safe_int(j_item['Qty_Pcs'], 0)
        cat_ppic = clean_str(j_item.get('Catatan'))

        skipped_item_entries = parse_json_list(j_item.get('skipped_lots'))
        skipped_lot_set = {clean_str(x.get('lot_number')) for x in skipped_item_entries if clean_str(x.get('lot_number'))}

        app_info = hitung_slot_approved_item(df_rak_all, sel_jk, sel_tp, pn_it)
        app_p = app_info['approved_p']
        app_d = app_info['approved_d']
        app_pcs = app_info['approved_pcs']
        sisa_p = max(0, tgt_p - app_p)
        sisa_d = max(0, tgt_d - app_d)

        kandidat_fifo = bangun_kandidat_stok_bebas_fifo(df_rak_all, pn_it, skipped_lot_set)

        with st.container(border=True):
            st.markdown(f"#### 📦 {pn_it} — {nm_it}  `[{kat_it}]`")
            if cat_ppic:
                st.caption(f"📝 Catatan PPIC: {cat_ppic}")

            km1, km2, km3, km4 = st.columns(4)
            km1.metric("Target Jadwal PPIC", format_qty_ringkas(tgt_p, tgt_d, sat_it), f"{tgt_pcs:,} pcs" if tgt_pcs > 0 else None)
            km2.metric("✅ Sudah Approved QC", format_qty_ringkas(app_p, app_d, sat_it), f"{app_pcs:,} pcs" if app_pcs > 0 else None)
            km3.metric("⏳ Sisa Perlu Approve", format_qty_ringkas(sisa_p, sisa_d, sat_it))
            free_tot_p = sum(k['Stok Palet'] for k in kandidat_fifo)
            free_tot_d = sum(k['Stok Pecahan'] for k in kandidat_fifo)
            km4.metric("Kolam Stok Bebas (Non-Skip)", format_qty_ringkas(free_tot_p, free_tot_d, sat_it))

            # ------------------------------------------------------
            # BAGIAN A: SLOT RAK YANG SUDAH TERKUNCI APPROVED
            # ------------------------------------------------------
            if app_info['groups']:
                st.markdown("**🔒 Stok Rak Terkunci (`APPROVED` Eksklusif untuk Customer Ini):**")
                df_app_tbl = pd.DataFrame(app_info['groups'])[[
                    "Lokasi", "Lot Number", "Pallet Range", "Palet Utuh", "Pecahan", "Total Pcs", "Approval QC"
                ]]
                st.dataframe(df_app_tbl, hide_index=True, use_container_width=True)

                with st.expander("🔓 Batalkan Approve / Lepas Kunci Slot Rak ke Stok Bebas"):
                    opsi_unlock = [
                        f"{g['Lokasi']} | Lot: {g['Lot Number']} | Plt {g['Pallet Range']} ({g['Palet Utuh']}P {g['Pecahan']} {sat_it})"
                        for g in app_info['groups']
                    ]
                    pilih_unlock = st.multiselect(
                        "Pilih lokasi & lot yang ingin dilepas kembali ke kolam stok bebas:",
                        options=opsi_unlock,
                        key=f"ms_unlock_{idx_it}_{pn_it}"
                    )
                    if st.button("🔄 Lepas Kunci Slot Terpilih", type="secondary", key=f"btn_unlock_{idx_it}_{pn_it}"):
                        if not pilih_unlock:
                            st.warning("Pilih minimal 1 baris lokasi untuk dilepas.")
                        else:
                            try:
                                target_pairs = set()
                                target_baris_by_kol = {}
                                for lbl_u in pilih_unlock:
                                    parts_u = [p.strip() for p in lbl_u.split("|")]
                                    lok_u = parts_u[0]
                                    lot_u = parts_u[1].replace("Lot:", "").strip()
                                    target_pairs.add((lok_u, lot_u))
                                    ku_p, bu_p = lok_u.split("-")
                                    target_baris_by_kol.setdefault(ku_p, set()).add(int(bu_p))

                                kol_unlock_set = sorted(target_baris_by_kol.keys())
                                snap_unlock_lama = {}
                                work_unlock_map = {}
                                ver_unlock_map = {}

                                for ku in kol_unlock_set:
                                    arr_ku = load_kolom_from_supabase(ku)
                                    snap_unlock_lama[ku] = copy.deepcopy(arr_ku)
                                    work_unlock_map[ku] = copy.deepcopy(arr_ku)
                                    ver_unlock_map[ku] = st.session_state['kolom_versions'].get(ku)

                                unlocked_slots_cnt = 0
                                for ku in kol_unlock_set:
                                    for slot in work_unlock_map[ku]:
                                        lok_s = f"{ku}-{safe_int(slot.get('Baris'))}"
                                        lot_s = clean_str(slot.get('Lot Number')) or "-"
                                        if (
                                            (lok_s, lot_s) in target_pairs and
                                            clean_str(slot.get('Jadwal Kirim')) == sel_jk and
                                            clean_str(slot.get('Target Penerima')) == sel_tp and
                                            clean_str(slot.get('Part Number')).upper() == pn_it
                                        ):
                                            slot['Jadwal Kirim'] = ""
                                            slot['Target Penerima'] = ""
                                            slot['Approval QC'] = ""
                                            unlocked_slots_cnt += 1

                                    for bu in sorted(target_baris_by_kol[ku]):
                                        work_unlock_map[ku] = konsolidasikan_pecahan_bebas_baris(
                                            work_unlock_map[ku], ku, bu, pn_it
                                        )

                                for ku in kol_unlock_set:
                                    save_kolom_to_supabase(ku, work_unlock_map[ku], expected_version=ver_unlock_map[ku])

                                df_rak_fresh = load_all_rak_ag()
                                sinkronkan_status_jadwal_item(j_item.to_dict(), df_rak_fresh, skipped_item_entries)

                                catat_log_mutasi(
                                    "BATAL APPROVE QC", ",".join(kol_unlock_set), "0",
                                    nm_it, pn_it, "-", unlocked_slots_cnt, 0, 0,
                                    keterangan=f"Lepas approve {sel_tp} ({sel_jk})",
                                    tujuan_kategori=f"BATAL QC: {sel_tp}",
                                    detail_sistem="; ".join(pilih_unlock),
                                    operator_name=pic_audit_stamp
                                )
                                clear_rqc_caches()
                                st.session_state.update({
                                    'undo_rak_dict': snap_unlock_lama,
                                    'undo_jadwal_rows': [j_item.to_dict()],
                                    'action_msg': f"Berhasil melepas {unlocked_slots_cnt} slot dari jadwal {sel_tp} ({pn_it}).",
                                    'action_status': 'DONE',
                                })
                                st.rerun()
                            except Exception as e:
                                st.error(f"❌ Gagal melepas kunci slot: {e}")

            # ------------------------------------------------------
            # BAGIAN B: KANDIDAT STOK BEBAS (STRICT FIFO)
            # ------------------------------------------------------
            st.markdown("**🔍 Kandidat Stok Bebas di Gudang (Urutan Strict FIFO):**")
            if not kandidat_fifo:
                st.warning(
                    f"⚠️ Tidak ada stok bebas tersedia untuk `{pn_it}` di rak A–G "
                    f"(semua stok sudah terkunci jadwal lain atau masuk daftar skip jadwal ini)."
                )
            else:
                if sisa_d > 0 and free_tot_d == 0:
                    st.info(
                        f"ℹ️ Target membutuhkan pecahan **{sisa_d} {sat_it}**, namun saat ini belum tersedia palet pecahan bebas di rak "
                        f"(hanya tersedia palet utuh)."
                    )

                rem_p_suggest = sisa_p
                rem_d_suggest = sisa_d
                editor_rows = []
                for k_row in kandidat_fifo:
                    sug_p = min(k_row['Stok Palet'], rem_p_suggest) if rem_p_suggest > 0 else 0
                    rem_p_suggest = max(0, rem_p_suggest - sug_p)

                    sug_d = min(k_row['Stok Pecahan'], rem_d_suggest) if rem_d_suggest > 0 else 0
                    rem_d_suggest = max(0, rem_d_suggest - sug_d)

                    editor_rows.append({
                        "Lokasi": k_row['Lokasi'],
                        "Lot Number": k_row['Lot Number'],
                        "Pallet Range": k_row['Pallet Range'],
                        "Tgl Prod": k_row['Tgl Prod'],
                        "Akses Lorong": k_row['Akses Lorong'],
                        "Bebas Palet": k_row['Stok Palet'],
                        "Bebas Pecahan": k_row['Stok Pecahan'],
                        "Approve Palet": int(sug_p),
                        "Approve Pecahan": int(sug_d),
                        "Catatan QC": "",
                    })

                df_cand_init = pd.DataFrame(editor_rows)
                edited_cand = st.data_editor(
                    df_cand_init,
                    column_config={
                        "Lokasi": st.column_config.TextColumn("Lokasi Rak", disabled=True),
                        "Lot Number": st.column_config.TextColumn("Lot Number", disabled=True),
                        "Pallet Range": st.column_config.TextColumn("Plt Ke", disabled=True),
                        "Tgl Prod": st.column_config.TextColumn("Tgl Prod", disabled=True),
                        "Akses Lorong": st.column_config.TextColumn("Akses Lorong", disabled=True),
                        "Bebas Palet": st.column_config.NumberColumn("Bebas Plt", disabled=True, format="%d"),
                        "Bebas Pecahan": st.column_config.NumberColumn(f"Bebas {sat_it.title()}", disabled=True, format="%d"),
                        "Approve Palet": st.column_config.NumberColumn("✅ Approve Plt", min_value=0, step=1, format="%d"),
                        "Approve Pecahan": st.column_config.NumberColumn(f"✅ Approve {sat_it.title()}", min_value=0, step=1, format="%d"),
                        "Catatan QC": st.column_config.TextColumn("Syarat / Catatan QC (Opsional)", width="medium"),
                    },
                    hide_index=True,
                    use_container_width=True,
                    key=f"ed_rqc_cand_{idx_it}_{sel_jk}_{sel_tp}_{pn_it}"
                )

                tot_input_p = int(edited_cand["Approve Palet"].fillna(0).sum())
                tot_input_d = int(edited_cand["Approve Pecahan"].fillna(0).sum())

                if tot_input_p > sisa_p or tot_input_d > sisa_d:
                    st.info(
                        f"ℹ️ Jumlah yang akan di-approve (**{tot_input_p}P + {tot_input_d} {sat_it}**) "
                        f"melebihi sisa target PPIC (**{sisa_p}P + {sisa_d} {sat_it}**)."
                    )

                if st.button(
                    f"✅ Simpan Approval QC ({tot_input_p} Plt + {tot_input_d} {sat_it.title()})",
                    type="primary",
                    disabled=(tot_input_p == 0 and tot_input_d == 0),
                    use_container_width=True,
                    key=f"btn_exec_approve_{idx_it}_{pn_it}"
                ):
                    rencana_list = []
                    err_validasi = ""
                    for _, er in edited_cand.iterrows():
                        ap_p = safe_int(er.get("Approve Palet"), 0)
                        ap_d = safe_int(er.get("Approve Pecahan"), 0)
                        if ap_p == 0 and ap_d == 0:
                            continue
                        bb_p = safe_int(er.get("Bebas Palet"), 0)
                        bb_d = safe_int(er.get("Bebas Pecahan"), 0)
                        if ap_p > bb_p or ap_d > bb_d:
                            err_validasi = (
                                f"❌ Jumlah approve di Rak {er['Lokasi']} (Lot {er['Lot Number']}) "
                                f"melebihi stok bebas yang tersedia ({bb_p}P, {bb_d} {sat_it})!"
                            )
                            break
                        k_loc, b_loc = clean_str(er['Lokasi']).split("-")
                        rencana_list.append({
                            "Kolom": k_loc,
                            "Baris": int(b_loc),
                            "Lot Number": clean_str(er['Lot Number']),
                            "approve_p": ap_p,
                            "approve_d": ap_d,
                            "catatan_qc": clean_str(er.get("Catatan QC")),
                        })

                    if err_validasi:
                        st.error(err_validasi)
                    elif not rencana_list:
                        st.warning("Isi minimal 1 palet atau pecahan untuk di-approve.")
                    else:
                        with st.spinner("Mengunci slot rak eksklusif untuk customer ini..."):
                            try:
                                snap_lama, locked_p, locked_d, locked_pcs = eksekusi_approve_stok_rak(
                                    jk=sel_jk,
                                    tp=sel_tp,
                                    pn=pn_it,
                                    nama_produk=nm_it,
                                    rencana_approve=rencana_list,
                                    pic_stamp=pic_audit_stamp
                                )
                                df_rak_fresh = load_all_rak_ag()
                                sinkronkan_status_jadwal_item(j_item.to_dict(), df_rak_fresh, skipped_item_entries)

                                rangkuman_lok = ", ".join(
                                    f"{r['Kolom']}-{r['Baris']} (Lot {r['Lot Number']}: {r['approve_p']}P"
                                    + (f"+{r['approve_d']}{sat_it}" if r['approve_d'] > 0 else "")
                                    + ")"
                                    for r in rencana_list
                                )
                                catat_log_mutasi(
                                    "APPROVAL QC", ",".join(sorted(snap_lama.keys())), "0",
                                    nm_it, pn_it, "-", locked_p, locked_d, 0,
                                    keterangan=f"Approve QC {sel_tp} ({sel_jk}) | {rangkuman_lok}",
                                    tujuan_kategori=f"QC APPROVED: {sel_tp}",
                                    detail_sistem=rangkuman_lok,
                                    total_pcs=locked_pcs,
                                    operator_name=pic_audit_stamp
                                )
                                clear_rqc_caches()
                                st.session_state.update({
                                    'undo_rak_dict': snap_lama,
                                    'undo_jadwal_rows': [j_item.to_dict()],
                                    'action_msg': (
                                        f"Approved {locked_p} Plt + {locked_d} {sat_it} untuk {sel_tp} ({pn_it}). "
                                        f"Stok terkunci & tidak direkomendasikan ke customer lain."
                                    ),
                                    'action_status': 'DONE',
                                })
                                st.rerun()
                            except Exception as e:
                                st.error(f"❌ Gagal menyimpan approval QC: {e}")

                # ------------------------------------------------------
                # AKSI SKIP LOT (BERLAKU DI SEMUA RAK UNTUK CUSTOMER & JADWAL INI)
                # ------------------------------------------------------
                unique_lots_cand = list(dict.fromkeys(k['Lot Number'] for k in kandidat_fifo))
                with st.expander("⏭️ Skip Lot untuk Customer Ini (Berlaku di Semua Rak pada Jadwal Tanggal Ini)"):
                    st.caption(
                        f"Lot yang di-skip akan disembunyikan dari seluruh rak (A–G) khusus untuk **{sel_tp}** "
                        f"pada jadwal **{sel_jk}**, dan sistem otomatis menaikkan Lot FIFO berikutnya. "
                        f"Stok tetap bebas bagi customer lain maupun jadwal tanggal lainnya."
                    )
                    cs1, cs2, cs3 = st.columns([1.4, 2.2, 1.1])
                    with cs1:
                        pilih_lot_skip = st.selectbox(
                            "Pilih Lot yang Di-Skip:",
                            options=unique_lots_cand,
                            key=f"sel_skip_lot_{idx_it}_{pn_it}"
                        )
                    with cs2:
                        alasan_skip_in = st.text_input(
                            "Alasan Skip (Wajib diisi):",
                            placeholder="Cth: Dimensi tidak masuk spec customer / COA belum rilis",
                            key=f"in_alasan_skip_{idx_it}_{pn_it}"
                        )
                    with cs3:
                        st.write("")
                        st.write("")
                        btn_exec_skip = st.button(
                            "⏭️ Skip Lot Ini",
                            type="secondary",
                            use_container_width=True,
                            key=f"btn_exec_skip_{idx_it}_{pn_it}"
                        )

                    if btn_exec_skip:
                        if not clean_str(alasan_skip_in):
                            st.error("⚠️ Alasan skip wajib diisi sebelum melanjutkan!")
                        else:
                            try:
                                new_skip_list = copy.deepcopy(skipped_item_entries)
                                new_skip_list.append({
                                    "lot_number": pilih_lot_skip,
                                    "alasan": clean_str(alasan_skip_in),
                                    "pic": pic_audit_stamp,
                                    "waktu": get_waktu_jkt().strftime("%Y-%m-%d %H:%M:%S"),
                                })

                                sinkronkan_status_jadwal_item(j_item.to_dict(), df_rak_all, new_skip_list)

                                catat_log_mutasi(
                                    "SKIP LOT QC", "RQC", "0",
                                    nm_it, pn_it, pilih_lot_skip, 0, 0, 0,
                                    keterangan=f"Skip Lot {pilih_lot_skip} untuk {sel_tp} ({sel_jk}): {clean_str(alasan_skip_in)}",
                                    tujuan_kategori=f"QC SKIP: {sel_tp}",
                                    detail_sistem=f"Alasan: {clean_str(alasan_skip_in)}",
                                    operator_name=pic_audit_stamp
                                )
                                clear_rqc_caches()
                                st.session_state.update({
                                    'undo_rak_dict': {},
                                    'undo_jadwal_rows': [j_item.to_dict()],
                                    'action_msg': f"Lot '{pilih_lot_skip}' di-skip di seluruh rak untuk {sel_tp} pada jadwal {sel_jk}.",
                                    'action_status': 'DONE',
                                })
                                st.rerun()
                            except Exception as e:
                                st.error(f"❌ Gagal menyimpan status skip: {e}")

            # ------------------------------------------------------
            # BAGIAN C: DAFTAR LOT YANG DI-SKIP PADA JADWAL INI
            # ------------------------------------------------------
            if skipped_item_entries:
                st.markdown("**🚫 Lot yang Di-Skip pada Jadwal Ini (Dapat Di-Reset):**")
                df_skip_view = pd.DataFrame([
                    {
                        "Lot Number": x.get("lot_number", "-"),
                        "Alasan Skip": x.get("alasan", "-"),
                        "PIC QC": x.get("pic", "-"),
                        "Waktu": x.get("waktu", "-"),
                    }
                    for x in skipped_item_entries
                ])
                st.dataframe(df_skip_view, hide_index=True, use_container_width=True)

                lots_skipped_opts = list(dict.fromkeys(clean_str(x.get("lot_number")) for x in skipped_item_entries if clean_str(x.get("lot_number"))))
                cu1, cu2 = st.columns([2.5, 1.2])
                with cu1:
                    pilih_unskip = st.multiselect(
                        "Pilih Lot yang ingin dibatalkan status Skip-nya:",
                        options=lots_skipped_opts,
                        key=f"ms_unskip_{idx_it}_{pn_it}"
                    )
                with cu2:
                    st.write("")
                    st.write("")
                    if st.button("🔄 Batalkan Skip Terpilih", key=f"btn_unskip_{idx_it}_{pn_it}", use_container_width=True):
                        if not pilih_unskip:
                            st.warning("Pilih minimal 1 Lot untuk dibatalkan skip-nya.")
                        else:
                            try:
                                unskip_set = set(pilih_unskip)
                                filtered_skip_list = [
                                    x for x in skipped_item_entries
                                    if clean_str(x.get('lot_number')) not in unskip_set
                                ]

                                sinkronkan_status_jadwal_item(j_item.to_dict(), df_rak_all, filtered_skip_list)

                                catat_log_mutasi(
                                    "BATAL SKIP QC", "RQC", "0",
                                    nm_it, pn_it, ",".join(pilih_unskip), 0, 0, 0,
                                    keterangan=f"Batal skip Lot {', '.join(pilih_unskip)} untuk {sel_tp} ({sel_jk})",
                                    tujuan_kategori=f"BATAL SKIP QC: {sel_tp}",
                                    detail_sistem=", ".join(pilih_unskip),
                                    operator_name=pic_audit_stamp
                                )
                                clear_rqc_caches()
                                st.session_state.update({
                                    'undo_rak_dict': {},
                                    'undo_jadwal_rows': [j_item.to_dict()],
                                    'action_msg': f"Status skip dibatalkan untuk Lot {', '.join(pilih_unskip)} ({sel_tp}).",
                                    'action_status': 'DONE',
                                })
                                st.rerun()
                            except Exception as e:
                                st.error(f"❌ Gagal membatalkan skip: {e}")
