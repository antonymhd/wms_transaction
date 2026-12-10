import copy
import hmac
import json
import math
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

CONTINGENCY_RATIO = 1.5

DEFAULT_SESSION_STATE = {
    'rqc_authenticated': False,
    'rqc_role_key': "",
    'rqc_role_label': "",
    'rqc_allowed_categories': [],
    'rqc_slide': 1,
    'selected_jk': "",
    'selected_pn': "",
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
# 2. INIT SUPABASE, KONSTANTA TABEL & KONFIGURASI PIC RQC (TOML)
# ==========================================================
TBL_STOK_RAK = 'uji_coba_rak'
TBL_JADWAL_PENGIRIMAN = 'jadwal_pengiriman'
TBL_LOG_MUTASI = 'log_mutasi_rak'
KOLOM_RACKING_AG = ['A', 'B', 'C', 'D', 'E', 'F', 'G']

RQC_ROLE_DEFINITIONS = {
    "cup_natural_color": {
        "label": "PIC Cup Natural & Cup Color",
        "categories": ["Cup Natural", "Cup Color"],
        "badge": "🟢 Cup Natural & 🌸 Cup Color",
    },
    "cup_printing": {
        "label": "PIC Cup Printing",
        "categories": ["Cup Printing"],
        "badge": "🟠 Cup Printing",
    },
    "preform": {
        "label": "PIC Preform",
        "categories": ["All Preform"],
        "badge": "🔵 All Preform",
    },
    "admin_qc": {
        "label": "Supervisor / Admin QC (Semua Kategori)",
        "categories": ["Cup Natural", "Cup Color", "Cup Printing", "All Preform"],
        "badge": "🛡️ Semua Kategori Produk",
    },
}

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
    """Membaca PIN 4 digit PIC RQC sepenuhnya dari st.secrets['rqc_pins'] (TOML Streamlit)."""
    try:
        sec_pins = st.secrets.get("rqc_pins", None)
    except Exception:
        sec_pins = None

    if not sec_pins:
        st.error(
            "❌ Konfigurasi `[rqc_pins]` belum ditemukan di Streamlit Secrets (TOML). "
            "Tambahkan section `[rqc_pins]` beserta PIN 4 digit untuk masing-masing PIC."
        )
        st.stop()

    roles_cfg = {}
    invalid_keys = []
    for role_key, meta in RQC_ROLE_DEFINITIONS.items():
        raw_pin = sec_pins.get(role_key, None)
        pin_str = "" if raw_pin is None else str(raw_pin).strip()
        if len(pin_str) != 4 or not pin_str.isdigit():
            invalid_keys.append(role_key)
        else:
            roles_cfg[role_key] = {
                **meta,
                "pin": pin_str,
            }

    if invalid_keys:
        st.error(
            f"❌ Konfigurasi PIN di `[rqc_pins]` pada TOML Streamlit belum lengkap atau bukan 4 digit angka "
            f"untuk key: `{', '.join(invalid_keys)}`."
        )
        st.stop()

    return roles_cfg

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

def apply_150_contingency(val: int) -> int:
    """Menghitung target kontinjensi lot 150% (dibulatkan ke atas per unit)."""
    v = max(0, safe_int(val, 0))
    return int(math.ceil(v * CONTINGENCY_RATIO)) if v > 0 else 0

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
# 5. ENGINE STRICT FIFO PER LOT & DIAGRAM VENN CUSTOMER
# ==========================================================
def agregasi_stok_bebas_per_lot(df_rak: pd.DataFrame, pn: str) -> list:
    """
    Mengelompokkan seluruh stok bebas di Kolom A-G (Jadwal Kirim == '' & Target Penerima == '')
    berdasarkan Lot Number dan mengurutkannya secara Strict FIFO.
    """
    pn_clean = clean_str(pn).upper()
    if df_rak.empty:
        return []

    sub = df_rak[
        (df_rak['Part Number'] == pn_clean) &
        (df_rak['Jadwal Kirim'] == "") &
        (df_rak['Target Penerima'] == "")
    ].copy()

    if sub.empty:
        return []

    max_plt_rak_map = (
        df_rak.groupby(['Kolom', 'Baris'])['Pallet Ke']
        .max()
        .to_dict()
    )

    isi_p, pcs_s = get_master_konversi(pn_clean)
    lot_records = []

    for lot, grp_lot in sub.groupby('Lot Number', dropna=False):
        lot_clean = clean_str(lot) or "-"
        tot_u, tot_p, tot_e = 0, 0, 0
        min_terhalang = 9999
        lokasi_badges = []
        kolom_set = set()

        grp_lot = grp_lot.sort_values(by=['Kolom', 'Baris', 'Pallet Ke'], ascending=[True, True, True])
        for (kol, bar), grp_loc in grp_lot.groupby(['Kolom', 'Baris'], sort=True):
            u_loc, p_loc, e_loc = 0, 0, 0
            for _, r in grp_loc.iterrows():
                du, dp, de = parse_keterangan_stok(r.get('Keterangan', ''))
                u_loc += du
                p_loc += dp
                e_loc += de

            if u_loc == 0 and p_loc == 0 and e_loc == 0:
                continue

            tot_u += u_loc
            tot_p += p_loc
            tot_e += e_loc
            kolom_set.add(kol)

            pallets = sorted(grp_loc['Pallet Ke'].tolist())
            plt_range = f"{pallets[0]}–{pallets[-1]}" if len(pallets) > 1 else str(pallets[0])
            max_grp_plt = max(pallets)
            max_rak_plt = safe_int(max_plt_rak_map.get((kol, bar), max_grp_plt), max_grp_plt)
            terhalang = max(0, max_rak_plt - max_grp_plt)
            min_terhalang = min(min_terhalang, terhalang)

            qty_parts = []
            if u_loc > 0:
                qty_parts.append(f"{u_loc} Plt")
            if p_loc > 0:
                qty_parts.append(f"{p_loc} {get_satuan_kemasan(pn_clean)}")
            if e_loc > 0:
                qty_parts.append(f"{e_loc} pcs")
            akses_tag = "Depan" if terhalang == 0 else f"Terhalang {terhalang} Plt"
            lokasi_badges.append(f"{kol}-{int(bar)} (Plt {plt_range}: {' + '.join(qty_parts)} | {akses_tag})")

        if tot_u == 0 and tot_p == 0 and tot_e == 0:
            continue

        if min_terhalang == 9999:
            min_terhalang = 0

        tgl_dt = parse_lot_date(lot_clean)
        tgl_str = tgl_dt.strftime("%d-%m-%Y") if tgl_dt.year != 2099 else "-"
        tot_pcs = (tot_u * isi_p) + (tot_p * pcs_s) + tot_e if isi_p > 0 else tot_e

        lot_records.append({
            "Lot Number": lot_clean,
            "Tgl Prod": tgl_str,
            "Tgl_Sort": tgl_dt,
            "Min_Terhalang": int(min_terhalang),
            "Akses Lorong": "✅ Depan (Siap Ambil)" if min_terhalang == 0 else f"⚠️ Terhalang {min_terhalang} Plt",
            "Stok Palet": int(tot_u),
            "Stok Pecahan": int(tot_p),
            "Stok Eceran": int(tot_e),
            "Total Pcs": int(tot_pcs),
            "Lokasi Detail": " • ".join(lokasi_badges),
            "Kolom List": sorted(kolom_set),
        })

    lot_records.sort(key=lambda x: (x["Tgl_Sort"], x["Min_Terhalang"], x["Lot Number"]))
    return lot_records

def hitung_cakupan_customer(
    j_row: dict,
    lot_pool_map: dict,
    all_lot_fifo: list
) -> dict:
    """
    Menghitung stok yang tercakup dari Lot yang sudah di-approve untuk satu baris customer,
    target kontinjensi lot 150%, serta status live-nya (QC_APPROVED, QC_PARTIAL, QC_SHORTAGE, PLOTTED).
    """
    pn = clean_str(j_row.get("Part Number")).upper()
    tgt_p = safe_int(j_row.get("Qty_Pallet"), 0)
    tgt_d = safe_int(j_row.get("Qty_Pecahan"), 0)
    tgt_pcs = safe_int(j_row.get("Qty_Pcs"), 0)
    isi_p, pcs_s = get_master_konversi(pn)

    if tgt_pcs <= 0 and isi_p > 0:
        tgt_pcs = (tgt_p * isi_p) + (tgt_d * pcs_s)

    contig_p = apply_150_contingency(tgt_p)
    contig_d = apply_150_contingency(tgt_d)
    contig_pcs = apply_150_contingency(tgt_pcs)

    approved_entries = parse_json_list(j_row.get("approved_lots"))
    skipped_entries = parse_json_list(j_row.get("skipped_lots"))

    app_lots = [clean_str(x.get("lot_number")) for x in approved_entries if clean_str(x.get("lot_number"))]
    skip_lots = {clean_str(x.get("lot_number")) for x in skipped_entries if clean_str(x.get("lot_number"))}

    app_p, app_d, app_pcs = 0, 0, 0
    for lt in dict.fromkeys(app_lots):
        info = lot_pool_map.get(lt)
        if info:
            app_p += info["Stok Palet"]
            app_d += info["Stok Pecahan"]
            app_pcs += info["Total Pcs"]

    if tgt_pcs > 0 and isi_p > 0:
        is_approved_enough = app_pcs >= tgt_pcs
        is_contig_150_met = app_pcs >= contig_pcs
    else:
        is_approved_enough = (tgt_p + tgt_d) > 0 and app_p >= tgt_p and app_d >= tgt_d
        is_contig_150_met = (tgt_p + tgt_d) > 0 and app_p >= contig_p and app_d >= contig_d

    non_skip_p, non_skip_d, non_skip_pcs = 0, 0, 0
    for l_obj in all_lot_fifo:
        if l_obj["Lot Number"] not in skip_lots:
            non_skip_p += l_obj["Stok Palet"]
            non_skip_d += l_obj["Stok Pecahan"]
            non_skip_pcs += l_obj["Total Pcs"]

    if tgt_pcs > 0 and isi_p > 0:
        is_shortage = non_skip_pcs < tgt_pcs
    else:
        is_shortage = non_skip_p < tgt_p or non_skip_d < tgt_d

    if is_approved_enough:
        status_live = "QC_APPROVED"
    elif is_shortage:
        status_live = "QC_SHORTAGE"
    elif len(app_lots) > 0:
        status_live = "QC_PARTIAL"
    else:
        status_live = "PLOTTED"

    return {
        "target_p": tgt_p,
        "target_d": tgt_d,
        "target_pcs": tgt_pcs,
        "contig_150_p": contig_p,
        "contig_150_d": contig_d,
        "contig_150_pcs": contig_pcs,
        "is_contig_150_met": is_contig_150_met,
        "approved_p": app_p,
        "approved_d": app_d,
        "approved_pcs": app_pcs,
        "sisa_p": max(0, tgt_p - app_p),
        "sisa_d": max(0, tgt_d - app_d),
        "sisa_pcs": max(0, tgt_pcs - app_pcs),
        "sisa_contig_150_p": max(0, contig_p - app_p),
        "sisa_contig_150_d": max(0, contig_d - app_d),
        "sisa_contig_150_pcs": max(0, contig_pcs - app_pcs),
        "non_skip_p": non_skip_p,
        "non_skip_d": non_skip_d,
        "non_skip_pcs": non_skip_pcs,
        "approved_lot_names": list(dict.fromkeys(app_lots)),
        "skipped_lot_names": skip_lots,
        "status_live": status_live,
    }

def pilih_lot_fifo_untuk_item(
    all_lot_fifo: list,
    customer_rows: list,
    tampilkan_semua: bool = False
) -> list:
    """
    Memilih daftar Lot Strict FIFO yang ditampilkan pada kartu item dengan target
    kontinjensi 150% lot:
    1. Seluruh Lot yang sudah pernah di-Approve atau di-Skip oleh minimal 1 customer pada item ini.
    2. Ditambah Lot-Lot berikutnya dalam urutan Strict FIFO hingga kumulatif stok mencukupi
       target 150% lot masing-masing customer maupun total gabungan seluruh customer.
    """
    if not all_lot_fifo:
        return []
    if tampilkan_semua:
        return list(all_lot_fifo)

    already_tagged = set()
    cust_specs = []
    for crow in customer_rows:
        app_set = {clean_str(x.get("lot_number")) for x in parse_json_list(crow.get("approved_lots")) if clean_str(x.get("lot_number"))}
        skip_set = {clean_str(x.get("lot_number")) for x in parse_json_list(crow.get("skipped_lots")) if clean_str(x.get("lot_number"))}
        already_tagged |= app_set | skip_set
        pn = clean_str(crow.get("Part Number")).upper()
        isi_p, pcs_s = get_master_konversi(pn)
        tgt_p = safe_int(crow.get("Qty_Pallet"), 0)
        tgt_d = safe_int(crow.get("Qty_Pecahan"), 0)
        tgt_pcs = safe_int(crow.get("Qty_Pcs"), 0)
        if tgt_pcs <= 0 and isi_p > 0:
            tgt_pcs = (tgt_p * isi_p) + (tgt_d * pcs_s)

        cust_specs.append({
            "tp": clean_str(crow.get("Target Penerima")),
            "c150_p": apply_150_contingency(tgt_p),
            "c150_d": apply_150_contingency(tgt_d),
            "c150_pcs": apply_150_contingency(tgt_pcs),
            "isi_p": isi_p,
            "skip_set": skip_set,
        })

    tot_combined_c150_pcs = sum(c["c150_pcs"] for c in cust_specs)
    tot_combined_c150_p = sum(c["c150_p"] for c in cust_specs)

    selected_lots = []
    cum_p_by_cust = {c["tp"]: 0 for c in cust_specs}
    cum_d_by_cust = {c["tp"]: 0 for c in cust_specs}
    cum_pcs_by_cust = {c["tp"]: 0 for c in cust_specs}
    cum_pool_pcs = 0
    cum_pool_p = 0

    def semua_kebutuhan_150_tercukupi() -> bool:
        for c in cust_specs:
            tp = c["tp"]
            if c["c150_pcs"] > 0 and c["isi_p"] > 0:
                if cum_pcs_by_cust[tp] < c["c150_pcs"]:
                    return False
            else:
                if cum_p_by_cust[tp] < c["c150_p"] or cum_d_by_cust[tp] < c["c150_d"]:
                    return False
        if tot_combined_c150_pcs > 0:
            if cum_pool_pcs < tot_combined_c150_pcs:
                return False
        elif tot_combined_c150_p > 0:
            if cum_pool_p < tot_combined_c150_p:
                return False
        return True

    for lot_obj in all_lot_fifo:
        lt_name = lot_obj["Lot Number"]
        is_tagged = lt_name in already_tagged
        need_more = not semua_kebutuhan_150_tercukupi()
        useful_for_any = any(lt_name not in c["skip_set"] for c in cust_specs)

        if is_tagged or (need_more and useful_for_any):
            selected_lots.append(lot_obj)
            if useful_for_any:
                cum_pool_pcs += lot_obj["Total Pcs"]
                cum_pool_p += lot_obj["Stok Palet"]
            for c in cust_specs:
                if lt_name not in c["skip_set"]:
                    tp = c["tp"]
                    cum_p_by_cust[tp] += lot_obj["Stok Palet"]
                    cum_d_by_cust[tp] += lot_obj["Stok Pecahan"]
                    cum_pcs_by_cust[tp] += lot_obj["Total Pcs"]

    return selected_lots

def sinkronkan_approval_rak_untuk_lot(
    jk: str,
    pn: str,
    lot_number: str,
    all_jadwal_df: pd.DataFrame,
    snapshot_kolom_acc: dict = None
) -> dict:
    """
    Memperbarui label kolom `approval_qc` pada stok bebas (Jadwal Kirim == '' & Target Penerima == '')
    untuk (Part Number, Lot Number) di uji_coba_rak berdasarkan daftar customer yang meng-approve
    Lot tersebut di jadwal_pengiriman, TANPA mengunci kuota berlebih ke satu customer.
    """
    if snapshot_kolom_acc is None:
        snapshot_kolom_acc = {}

    pn_clean = clean_str(pn).upper()
    lot_clean = clean_str(lot_number)

    approved_tags = []
    if not all_jadwal_df.empty:
        sub_j = all_jadwal_df[all_jadwal_df['Part Number'] == pn_clean]
        for _, jr in sub_j.iterrows():
            app_list = parse_json_list(jr.get('approved_lots'))
            for ent in app_list:
                if clean_str(ent.get('lot_number')) == lot_clean:
                    jk_e = clean_str(jr.get('Jadwal Kirim'))
                    tp_e = clean_str(jr.get('Target Penerima'))
                    pic_e = clean_str(ent.get('pic')) or "PIC QC"
                    approved_tags.append(f"{jk_e}:{tp_e} [{pic_e}]")
                    break

    new_qc_label = ("RELEASED QC | " + ", ".join(dict.fromkeys(approved_tags))) if approved_tags else ""

    df_rak_now = load_all_rak_ag()
    if df_rak_now.empty:
        return snapshot_kolom_acc

    kolom_terlibat = sorted(
        df_rak_now[
            (df_rak_now['Part Number'] == pn_clean) &
            (df_rak_now['Lot Number'] == lot_clean) &
            (df_rak_now['Jadwal Kirim'] == "") &
            (df_rak_now['Target Penerima'] == "")
        ]['Kolom'].unique().tolist()
    )

    for kol in kolom_terlibat:
        arr = load_kolom_from_supabase(kol)
        if kol not in snapshot_kolom_acc:
            snapshot_kolom_acc[kol] = copy.deepcopy(arr)
        ver_k = st.session_state['kolom_versions'].get(kol)
        changed = False
        for slot in arr:
            if (
                clean_str(slot.get('Part Number')).upper() == pn_clean and
                (clean_str(slot.get('Lot Number')) or "-") == lot_clean and
                clean_str(slot.get('Jadwal Kirim')) == "" and
                clean_str(slot.get('Target Penerima')) == ""
            ):
                if clean_str(slot.get('Approval QC')) != new_qc_label:
                    slot['Approval QC'] = new_qc_label
                    changed = True
        if changed:
            save_kolom_to_supabase(kol, arr, expected_version=ver_k)

    return snapshot_kolom_acc

def terapkan_aksi_venn_lot(
    jk: str,
    pn: str,
    nm_produk: str,
    lot_obj: dict,
    customer_rows: list,
    aksi: str,
    target_customers: list,
    alasan_skip: str,
    pic_stamp: str,
    df_jadwal_semua: pd.DataFrame,
    all_lot_fifo: list,
    lot_pool_map: dict,
):
    """
    Menerapkan aksi Diagram Venn ('APPROVE', 'SKIP', atau 'RESET') untuk satu Lot
    terhadap daftar customer yang dipilih pada dropdown.
    """
    lot_name = lot_obj["Lot Number"]
    target_set = set(target_customers)
    now_str = get_waktu_jkt().strftime("%Y-%m-%d %H:%M:%S")

    snap_jadwal_sebelum = [copy.deepcopy(r) for r in customer_rows]
    df_jadwal_sim = df_jadwal_semua.copy()

    for crow in customer_rows:
        tp = clean_str(crow.get("Target Penerima"))
        if tp not in target_set:
            continue

        j_id = crow.get("id")
        app_list = [
            x for x in parse_json_list(crow.get("approved_lots"))
            if clean_str(x.get("lot_number")) != lot_name
        ]
        skip_list = [
            x for x in parse_json_list(crow.get("skipped_lots"))
            if clean_str(x.get("lot_number")) != lot_name
        ]

        if aksi == "APPROVE":
            app_list.append({
                "lot_number": lot_name,
                "lokasi": lot_obj["Lokasi Detail"],
                "stok_palet": lot_obj["Stok Palet"],
                "stok_pecahan": lot_obj["Stok Pecahan"],
                "total_pcs": lot_obj["Total Pcs"],
                "contingency_ratio": CONTINGENCY_RATIO,
                "pic": pic_stamp,
                "waktu": now_str,
            })
        elif aksi == "SKIP":
            skip_list.append({
                "lot_number": lot_name,
                "alasan": clean_str(alasan_skip),
                "pic": pic_stamp,
                "waktu": now_str,
            })

        crow_updated = copy.deepcopy(crow)
        crow_updated["approved_lots"] = app_list
        crow_updated["skipped_lots"] = skip_list
        cov = hitung_cakupan_customer(crow_updated, lot_pool_map, all_lot_fifo)
        new_status = cov["status_live"]

        update_jadwal_pengiriman_fields(j_id, {
            "status": new_status,
            "approved_lots": app_list,
            "skipped_lots": skip_list,
        })

        mask_sim = df_jadwal_sim['id'] == j_id
        if mask_sim.any():
            for idx_s in df_jadwal_sim[mask_sim].index:
                df_jadwal_sim.at[idx_s, 'approved_lots'] = app_list
                df_jadwal_sim.at[idx_s, 'skipped_lots'] = skip_list
                df_jadwal_sim.at[idx_s, 'Status'] = new_status

    snap_rak = sinkronkan_approval_rak_untuk_lot(jk, pn, lot_name, df_jadwal_sim, {})

    cust_joined = ", ".join(target_customers)
    if aksi == "APPROVE":
        jenis_log = "APPROVAL QC (LOT)"
        ket_log = f"Approve Lot {lot_name} untuk [{cust_joined}] ({jk}) [150% Contingency]"
        det_log = f"Lokasi: {lot_obj['Lokasi Detail']}"
    elif aksi == "SKIP":
        jenis_log = "SKIP LOT QC"
        ket_log = f"Skip Lot {lot_name} untuk [{cust_joined}] ({jk}) | Alasan: {clean_str(alasan_skip)}"
        det_log = f"Alasan: {clean_str(alasan_skip)}"
    else:
        jenis_log = "RESET STATUS LOT QC"
        ket_log = f"Reset Lot {lot_name} untuk [{cust_joined}] ({jk})"
        det_log = "Status dikembalikan netral"

    catat_log_mutasi(
        jenis_log,
        ",".join(lot_obj["Kolom List"]) if lot_obj["Kolom List"] else "RQC",
        "0",
        nm_produk,
        pn,
        lot_name,
        lot_obj["Stok Palet"],
        lot_obj["Stok Pecahan"],
        lot_obj["Stok Eceran"],
        keterangan=ket_log,
        tujuan_kategori=f"{aksi} QC: {cust_joined}",
        detail_sistem=det_log,
        total_pcs=lot_obj["Total Pcs"],
        operator_name=pic_stamp,
    )

    return snap_rak, snap_jadwal_sebelum

# ==========================================================
# 6. GERBANG LOGIN 3 PIC RQC (PIN 4 DIGIT DARI TOML STREAMLIT)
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
            st.markdown("#### 📋 Pembagian Tanggung Jawab 3 PIC QC")
            st.markdown(
                "- **PIC Cup Natural & Cup Color:** Memeriksa & approve seluruh item `Cup Natural` dan `Cup Color`.\n"
                "- **PIC Cup Printing:** Memeriksa & approve seluruh item `Cup Printing`.\n"
                "- **PIC Preform:** Memeriksa & approve seluruh item `All Preform`.\n\n"
                "Permintaan dari berbagai customer untuk item & tanggal yang sama otomatis digabung "
                "dengan kontrol **Approve / Skip per Customer (Diagram Venn)** dan cakupan lot **150% contingency**."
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
st.caption(
    f"Mode PIC: **{active_role_info['label']}** ({active_role_info['badge']}) | "
    f"Strict FIFO Lot, Venn Customer Approval & **150% Lot Contingency**"
)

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
            st.caption("Jika terjadi kesalahan Approve atau Skip, batalkan aksi terakhir untuk kembali ke kondisi semula.")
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
# SLIDE 1: RINGKASAN JADWAL PER TANGGAL & ITEM (GABUNGAN CUSTOMER)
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
        cari_item_s1 = st.text_input(
            "🔍 Cari Part Number / Nama Produk / Customer:",
            placeholder="Ketik kode item, nama produk, atau customer...",
            key="rqc_search_s1"
        )

    df_view_s1 = df_jadwal_pic.copy()
    if pilih_tgl_filter != "Semua Tanggal Aktif":
        df_view_s1 = df_view_s1[df_view_s1['Jadwal Kirim'] == pilih_tgl_filter]

    if clean_str(cari_item_s1):
        q_s1 = clean_str(cari_item_s1).lower()
        matching_pairs = set(
            zip(
                df_view_s1[
                    df_view_s1['Target Penerima'].str.lower().str.contains(q_s1, na=False) |
                    df_view_s1['Part Number'].str.lower().str.contains(q_s1, na=False) |
                    df_view_s1['Nama Produk'].str.lower().str.contains(q_s1, na=False)
                ]['Jadwal Kirim'],
                df_view_s1[
                    df_view_s1['Target Penerima'].str.lower().str.contains(q_s1, na=False) |
                    df_view_s1['Part Number'].str.lower().str.contains(q_s1, na=False) |
                    df_view_s1['Nama Produk'].str.lower().str.contains(q_s1, na=False)
                ]['Part Number'],
            )
        )
        df_view_s1 = df_view_s1[
            df_view_s1.apply(lambda r: (r['Jadwal Kirim'], r['Part Number']) in matching_pairs, axis=1)
        ]

    if df_view_s1.empty:
        st.warning("Tidak ada jadwal pengiriman yang cocok dengan filter pencarian.")
        st.stop()

    lot_cache_by_pn = {}
    cust_status_rows = []

    for _, jrow in df_view_s1.iterrows():
        pn_v = jrow['Part Number']
        if pn_v not in lot_cache_by_pn:
            fifo_l = agregasi_stok_bebas_per_lot(df_rak_all, pn_v)
            lot_cache_by_pn[pn_v] = (fifo_l, {x["Lot Number"]: x for x in fifo_l})

        fifo_list_v, lot_map_v = lot_cache_by_pn[pn_v]
        cov_v = hitung_cakupan_customer(jrow.to_dict(), lot_map_v, fifo_list_v)

        cust_status_rows.append({
            "id": jrow.get("id"),
            "Jadwal Kirim": jrow['Jadwal Kirim'],
            "Part Number": pn_v,
            "Nama Produk": jrow['Nama Produk'],
            "Kategori": jrow['Kategori'],
            "Target Penerima": jrow['Target Penerima'],
            "Satuan": get_satuan_kemasan(pn_v),
            "Target_P": cov_v["target_p"],
            "Target_D": cov_v["target_d"],
            "Target_Pcs": cov_v["target_pcs"],
            "Contig150_P": cov_v["contig_150_p"],
            "Contig150_D": cov_v["contig_150_d"],
            "Contig150_Pcs": cov_v["contig_150_pcs"],
            "Approved_P": cov_v["approved_p"],
            "Approved_D": cov_v["approved_d"],
            "Approved_Pcs": cov_v["approved_pcs"],
            "Approved_Lots": ", ".join(cov_v["approved_lot_names"]) if cov_v["approved_lot_names"] else "-",
            "Status_Live": cov_v["status_live"],
        })

    df_cust_stat = pd.DataFrame(cust_status_rows)
    grouped_items = list(df_cust_stat.groupby(['Jadwal Kirim', 'Part Number'], sort=False))

    tot_item_cards = len(grouped_items)
    done_item_cards = sum(1 for _, g in grouped_items if (g['Status_Live'] == 'QC_APPROVED').all())
    short_item_cards = sum(1 for _, g in grouped_items if (g['Status_Live'] == 'QC_SHORTAGE').any())
    wait_item_cards = tot_item_cards - done_item_cards

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Item Divisi Anda", f"{tot_item_cards} Item")
    m2.metric("✅ Lengkap QC Approved", f"{done_item_cards} Item")
    m3.metric("⏳ Perlu Pemeriksaan QC", f"{wait_item_cards} Item")
    m4.metric("🚨 Item Terdapat Shortage", f"{short_item_cards} Item")

    st.divider()
    st.subheader("📋 Daftar Item Kirim (Gabungan Permintaan Customer per Tanggal)")

    for idx_card, ((jk_card, pn_card), grp_i) in enumerate(grouped_items):
        nm_card = grp_i.iloc[0]['Nama Produk']
        kat_card = grp_i.iloc[0]['Kategori']
        sat_card = grp_i.iloc[0]['Satuan']

        tot_cust_i = len(grp_i)
        done_cust_i = int((grp_i['Status_Live'] == 'QC_APPROVED').sum())
        short_cust_i = int((grp_i['Status_Live'] == 'QC_SHORTAGE').sum())

        sum_tgt_p = int(grp_i['Target_P'].sum())
        sum_tgt_d = int(grp_i['Target_D'].sum())
        sum_tgt_pcs = int(grp_i['Target_Pcs'].sum())

        sum_c150_p = int(grp_i['Contig150_P'].sum())
        sum_c150_d = int(grp_i['Contig150_D'].sum())
        sum_c150_pcs = int(grp_i['Contig150_Pcs'].sum())

        fifo_list_i, _ = lot_cache_by_pn.get(pn_card, ([], {}))
        free_rak_p = sum(x['Stok Palet'] for x in fifo_list_i)
        free_rak_d = sum(x['Stok Pecahan'] for x in fifo_list_i)
        free_rak_pcs = sum(x['Total Pcs'] for x in fifo_list_i)

        if done_cust_i == tot_cust_i:
            badge_item = "🟢 SEMUA CUSTOMER APPROVED"
        elif short_cust_i > 0:
            badge_item = f"🔴 SHORTAGE ({done_cust_i}/{tot_cust_i} Customer Approved)"
        elif done_cust_i > 0 or (grp_i['Approved_Lots'] != "-").any():
            badge_item = f"🟡 PROGRES PARSIAL ({done_cust_i}/{tot_cust_i} Customer Approved)"
        else:
            badge_item = f"⚪ MENUNGGU QC (0/{tot_cust_i} Customer)"

        with st.container(border=True):
            ch1, ch2 = st.columns([3.2, 1.15])
            with ch1:
                st.markdown(f"#### 📦 {pn_card} — {nm_card}  `[{kat_card}]`")
                st.caption(
                    f"📅 Jadwal Kirim: **{jk_card}**  |  "
                    f"Permintaan ({tot_cust_i} Cust): **{format_qty_ringkas(sum_tgt_p, sum_tgt_d, sat_card, sum_tgt_pcs)}**  |  "
                    f"Target Lot 150%: **{format_qty_ringkas(sum_c150_p, sum_c150_d, sat_card, sum_c150_pcs)}**  |  "
                    f"Stok Bebas Rak: **{format_qty_ringkas(free_rak_p, free_rak_d, sat_card, free_rak_pcs)}**  |  "
                    f"**{badge_item}**"
                )
            with ch2:
                if st.button(
                    "🔍 Approve / Skip Lot",
                    key=f"btn_open_item_{idx_card}_{jk_card}_{pn_card}",
                    type="primary" if done_cust_i < tot_cust_i else "secondary",
                    use_container_width=True
                ):
                    st.session_state['selected_jk'] = jk_card
                    st.session_state['selected_pn'] = pn_card
                    st.session_state['rqc_slide'] = 2
                    st.rerun()

            disp_i = pd.DataFrame([
                {
                    "Customer / Tujuan": r['Target Penerima'],
                    "Permintaan": format_qty_ringkas(r['Target_P'], r['Target_D'], sat_card, r['Target_Pcs']),
                    "Target Lot (150%)": format_qty_ringkas(r['Contig150_P'], r['Contig150_D'], sat_card, r['Contig150_Pcs']),
                    "Lot Approved (Whitelist)": r['Approved_Lots'],
                    "Kapasitas Lot Approved": format_qty_ringkas(r['Approved_P'], r['Approved_D'], sat_card, r['Approved_Pcs']),
                    "Status QC": r['Status_Live'],
                }
                for _, r in grp_i.iterrows()
            ])
            st.dataframe(disp_i, hide_index=True, use_container_width=True)

# ==========================================================
# SLIDE 2: PEMERIKSAAN LOT STRICT FIFO & DIAGRAM VENN CUSTOMER
# ==========================================================
else:
    sel_jk = st.session_state.get('selected_jk', '')
    sel_pn = st.session_state.get('selected_pn', '')

    col_nav1, col_nav2 = st.columns([1.2, 3.8])
    with col_nav1:
        if st.button("⬅️ Kembali ke Daftar Item", use_container_width=True, key="btn_back_s1"):
            st.session_state['rqc_slide'] = 1
            st.rerun()

    df_item_customers = df_jadwal_pic[
        (df_jadwal_pic['Jadwal Kirim'] == sel_jk) &
        (df_jadwal_pic['Part Number'] == sel_pn)
    ].copy()

    if df_item_customers.empty:
        st.warning("Jadwal pengiriman untuk item ini sudah tidak aktif.")
        st.stop()

    nm_item = clean_str(df_item_customers.iloc[0]['Nama Produk'])
    kat_item = clean_str(df_item_customers.iloc[0]['Kategori'])
    sat_item = get_satuan_kemasan(sel_pn)

    with col_nav2:
        st.markdown(f"### 📦 {sel_pn} — {nm_item} `[{kat_item}]`  |  📅 `{sel_jk}`")

    all_lot_fifo = agregasi_stok_bebas_per_lot(df_rak_all, sel_pn)
    lot_pool_map = {x["Lot Number"]: x for x in all_lot_fifo}

    customer_rows = [r.to_dict() for _, r in df_item_customers.iterrows()]
    all_customer_names = [clean_str(r["Target Penerima"]) for r in customer_rows]

    # ----------------------------------------------------------
    # BAGIAN A: RINGKASAN PERMINTAAN & CAKUPAN PER CUSTOMER
    # ----------------------------------------------------------
    tot_all_p = sum(safe_int(r.get("Qty_Pallet"), 0) for r in customer_rows)
    tot_all_d = sum(safe_int(r.get("Qty_Pecahan"), 0) for r in customer_rows)
    tot_all_pcs = 0
    tot_c150_pcs = 0
    cust_cov_map = {}

    summary_cust_table = []
    for crow in customer_rows:
        tp_c = clean_str(crow["Target Penerima"])
        cov_c = hitung_cakupan_customer(crow, lot_pool_map, all_lot_fifo)
        cust_cov_map[tp_c] = cov_c
        tot_all_pcs += cov_c["target_pcs"]
        tot_c150_pcs += cov_c["contig_150_pcs"]
        c150_badge = "✅ 150%" if cov_c["is_contig_150_met"] else "⏳ <150%"
        summary_cust_table.append({
            "Customer / Tujuan": tp_c,
            "Permintaan (Hard Cap LTOut2)": format_qty_ringkas(cov_c["target_p"], cov_c["target_d"], sat_item, cov_c["target_pcs"]),
            "Target Lot (150%)": format_qty_ringkas(cov_c["contig_150_p"], cov_c["contig_150_d"], sat_item, cov_c["contig_150_pcs"]),
            "Lot Approved": ", ".join(cov_c["approved_lot_names"]) if cov_c["approved_lot_names"] else "-",
            "Total Stok Lot Approved": format_qty_ringkas(cov_c["approved_p"], cov_c["approved_d"], sat_item, cov_c["approved_pcs"]),
            "Kontinjensi 150%": c150_badge,
            "Lot Di-Skip": ", ".join(sorted(cov_c["skipped_lot_names"])) if cov_c["skipped_lot_names"] else "-",
            "Catatan PPIC": clean_str(crow.get("Catatan")) or "-",
            "Status": cov_c["status_live"],
        })

    tot_c150_p = apply_150_contingency(tot_all_p)
    tot_c150_d = apply_150_contingency(tot_all_d)

    with st.container(border=True):
        st.markdown("#### 🎯 Daftar Customer Pemesan & Status Cakupan Lot (150% Contingency)")
        st.caption(
            f"Total Permintaan ({len(customer_rows)} Customer): "
            f"**{format_qty_ringkas(tot_all_p, tot_all_d, sat_item, tot_all_pcs)}**  |  "
            f"Target Lot Contingency 150%: "
            f"**{format_qty_ringkas(tot_c150_p, tot_c150_d, sat_item, tot_c150_pcs)}**  |  "
            f"Catatan: *Lot disiapkan hingga 150% untuk cadangan selisih fisik/buffer, sementara eksekusi keluar di `LTOut2` "
            f"tetap dibatasi maksimal sesuai angka permintaan tiap customer.*"
        )
        st.dataframe(pd.DataFrame(summary_cust_table), hide_index=True, use_container_width=True)

    # ----------------------------------------------------------
    # BAGIAN B: DAFTAR LOT STRICT FIFO + KONTROL DIAGRAM VENN
    # ----------------------------------------------------------
    c_hdr_l, c_hdr_r = st.columns([2.6, 1.4])
    with c_hdr_l:
        st.subheader("🧪 Daftar Lot Strict FIFO (Pilih Customer untuk Approve / Skip)")
    with c_hdr_r:
        show_all_lots = st.checkbox(
            "Tampilkan semua Lot bebas di rak",
            value=False,
            key=f"chk_all_lots_{sel_jk}_{sel_pn}"
        )

    kandidat_lots = pilih_lot_fifo_untuk_item(all_lot_fifo, customer_rows, tampilkan_semua=show_all_lots)

    if not kandidat_lots:
        st.warning(f"⚠️ Tidak ditemukan stok bebas untuk `{sel_pn}` di rak Kolom A–G.")
        st.stop()

    tot_stok_tampil_p = sum(x["Stok Palet"] for x in kandidat_lots)
    tot_stok_tampil_d = sum(x["Stok Pecahan"] for x in kandidat_lots)
    tot_stok_tampil_pcs = sum(x["Total Pcs"] for x in kandidat_lots)
    st.caption(
        f"Menampilkan **{len(kandidat_lots)} Lot** secara Strict FIFO (cakupan target 150% contingency) dengan total stok **"
        f"{format_qty_ringkas(tot_stok_tampil_p, tot_stok_tampil_d, sat_item, tot_stok_tampil_pcs)}**."
    )

    for idx_lot, lot_obj in enumerate(kandidat_lots, start=1):
        lt_name = lot_obj["Lot Number"]

        approved_by_custs = [
            tp for tp in all_customer_names
            if lt_name in cust_cov_map[tp]["approved_lot_names"]
        ]
        skipped_by_custs = [
            tp for tp in all_customer_names
            if lt_name in cust_cov_map[tp]["skipped_lot_names"]
        ]
        unfulfilled_non_skip_custs = [
            tp for tp in all_customer_names
            if tp not in approved_by_custs
            and tp not in skipped_by_custs
            and not cust_cov_map[tp]["is_contig_150_met"]
        ]

        with st.container(border=True):
            lh1, lh2 = st.columns([2.7, 1.3])
            with lh1:
                st.markdown(f"#### #{idx_lot} — Lot `{lt_name}`  (Prod: {lot_obj['Tgl Prod']})")
                st.caption(f"📍 Lokasi Rak: {lot_obj['Lokasi Detail']}")
            with lh2:
                st.metric(
                    "Total Stok Lot Ini",
                    format_qty_ringkas(lot_obj["Stok Palet"], lot_obj["Stok Pecahan"], sat_item),
                    f"{lot_obj['Total Pcs']:,} pcs" if lot_obj["Total Pcs"] > 0 else lot_obj["Akses Lorong"]
                )

            app_badge_txt = ", ".join(approved_by_custs) if approved_by_custs else "Belum ada"
            skip_badge_txt = ", ".join(skipped_by_custs) if skipped_by_custs else "Tidak ada"
            st.markdown(
                f"✅ **Approved untuk:** `{app_badge_txt}`   |   "
                f"🚫 **Skipped untuk:** `{skip_badge_txt}`"
            )

            col_app, col_skip = st.columns(2)

            # --- KONTROL APPROVE (DROPDOWN CUSTOMER + BUTTON) ---
            with col_app:
                with st.container(border=True):
                    sel_cust_approve = st.multiselect(
                        "✅ Approve Lot ini untuk siapa saja?",
                        options=all_customer_names,
                        default=unfulfilled_non_skip_custs,
                        key=f"ms_app_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                    )
                    if st.button(
                        f"✅ Approve Lot {lt_name}",
                        type="primary",
                        use_container_width=True,
                        key=f"btn_app_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                    ):
                        if not sel_cust_approve:
                            st.warning("Pilih minimal 1 customer pada dropdown Approve.")
                        else:
                            with st.spinner("Menyimpan approval QC..."):
                                try:
                                    snap_r, snap_j = terapkan_aksi_venn_lot(
                                        jk=sel_jk,
                                        pn=sel_pn,
                                        nm_produk=nm_item,
                                        lot_obj=lot_obj,
                                        customer_rows=customer_rows,
                                        aksi="APPROVE",
                                        target_customers=sel_cust_approve,
                                        alasan_skip="",
                                        pic_stamp=pic_audit_stamp,
                                        df_jadwal_semua=df_jadwal_all,
                                        all_lot_fifo=all_lot_fifo,
                                        lot_pool_map=lot_pool_map,
                                    )
                                    clear_rqc_caches()
                                    st.session_state.update({
                                        'undo_rak_dict': snap_r,
                                        'undo_jadwal_rows': snap_j,
                                        'action_msg': f"Lot '{lt_name}' di-APPROVE untuk {', '.join(sel_cust_approve)} (150% contingency).",
                                        'action_status': 'DONE',
                                    })
                                    st.rerun()
                                except Exception as e:
                                    st.error(f"❌ Gagal menyimpan approval: {e}")

            # --- KONTROL SKIP (DROPDOWN CUSTOMER + ALASAN + BUTTON) ---
            with col_skip:
                with st.container(border=True):
                    sel_cust_skip = st.multiselect(
                        "⏭️ Skip Lot ini untuk siapa saja?",
                        options=all_customer_names,
                        default=[],
                        key=f"ms_skip_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                    )
                    alasan_skip_txt = st.text_input(
                        "Alasan Skip (wajib jika Skip):",
                        placeholder="Cth: Tidak masuk spec customer / COA belum rilis",
                        key=f"in_skip_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                    )
                    if st.button(
                        f"⏭️ Skip Lot {lt_name}",
                        type="secondary",
                        use_container_width=True,
                        key=f"btn_skip_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                    ):
                        if not sel_cust_skip:
                            st.warning("Pilih minimal 1 customer pada dropdown Skip.")
                        elif not clean_str(alasan_skip_txt):
                            st.error("⚠️ Alasan skip wajib diisi sebelum menekan tombol Skip.")
                        else:
                            with st.spinner("Menyimpan status skip Lot..."):
                                try:
                                    snap_r, snap_j = terapkan_aksi_venn_lot(
                                        jk=sel_jk,
                                        pn=sel_pn,
                                        nm_produk=nm_item,
                                        lot_obj=lot_obj,
                                        customer_rows=customer_rows,
                                        aksi="SKIP",
                                        target_customers=sel_cust_skip,
                                        alasan_skip=alasan_skip_txt,
                                        pic_stamp=pic_audit_stamp,
                                        df_jadwal_semua=df_jadwal_all,
                                        all_lot_fifo=all_lot_fifo,
                                        lot_pool_map=lot_pool_map,
                                    )
                                    clear_rqc_caches()
                                    st.session_state.update({
                                        'undo_rak_dict': snap_r,
                                        'undo_jadwal_rows': snap_j,
                                        'action_msg': f"Lot '{lt_name}' di-SKIP untuk {', '.join(sel_cust_skip)}.",
                                        'action_status': 'DONE',
                                    })
                                    st.rerun()
                                except Exception as e:
                                    st.error(f"❌ Gagal menyimpan status skip: {e}")

            # --- RESET STATUS LOT (JIKA SUDAH ADA APPROVE / SKIP) ---
            tagged_custs_this_lot = list(dict.fromkeys(approved_by_custs + skipped_by_custs))
            if tagged_custs_this_lot:
                if st.button(
                    f"🔄 Reset Status Lot {lt_name} ({', '.join(tagged_custs_this_lot)})",
                    key=f"btn_reset_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                ):
                    with st.spinner("Mereset status Lot..."):
                        try:
                            snap_r, snap_j = terapkan_aksi_venn_lot(
                                jk=sel_jk,
                                pn=sel_pn,
                                nm_produk=nm_item,
                                lot_obj=lot_obj,
                                customer_rows=customer_rows,
                                aksi="RESET",
                                target_customers=tagged_custs_this_lot,
                                alasan_skip="",
                                pic_stamp=pic_audit_stamp,
                                df_jadwal_semua=df_jadwal_all,
                                all_lot_fifo=all_lot_fifo,
                                lot_pool_map=lot_pool_map,
                            )
                            clear_rqc_caches()
                            st.session_state.update({
                                'undo_rak_dict': snap_r,
                                'undo_jadwal_rows': snap_j,
                                'action_msg': f"Status Lot '{lt_name}' di-reset kembali netral.",
                                'action_status': 'DONE',
                            })
                            st.rerun()
                        except Exception as e:
                            st.error(f"❌ Gagal mereset status Lot: {e}")
