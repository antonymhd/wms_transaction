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
# 1. KONFIGURASI HALAMAN, CSS MOBILE-FIRST & SESSION STATE
# ==========================================================
st.set_page_config(
    page_title="RQC — Release & Approval QC",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="collapsed"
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


def inject_mobile_css():
    """Menyesuaikan tata letak agar ringkas, terbaca jelas, dan nyaman untuk satu jempol di layar Android."""
    st.markdown(
        """
        <style>
        .block-container {
            padding-top: 0.9rem !important;
            padding-bottom: 2.5rem !important;
            padding-left: 0.85rem !important;
            padding-right: 0.85rem !important;
            max-width: 820px;
        }
        div[data-testid="stVerticalBlock"] > div {
            gap: 0.55rem;
        }
        .stButton > button {
            min-height: 2.75rem;
            font-weight: 600;
            border-radius: 10px;
        }
        .rqc-kpi-strip {
            display: flex;
            justify-content: space-between;
            gap: 6px;
            background: #f8fafc;
            border: 1px solid #e2e8f0;
            border-radius: 10px;
            padding: 8px 10px;
            margin: 4px 0 8px 0;
        }
        .rqc-kpi-box {
            flex: 1;
            text-align: center;
        }
        .rqc-kpi-val {
            font-size: 1.08rem;
            font-weight: 700;
            color: #0f172a;
            line-height: 1.2;
        }
        .rqc-kpi-lbl {
            font-size: 0.72rem;
            color: #475569;
        }
        .rqc-badge {
            display: inline-block;
            padding: 2px 8px;
            border-radius: 999px;
            font-size: 0.76rem;
            font-weight: 700;
            line-height: 1.4;
        }
        .bg-green { background: #dcfce7; color: #166534; }
        .bg-yellow { background: #fef9c3; color: #854d0e; }
        .bg-red { background: #fee2e2; color: #991b1b; }
        .bg-gray { background: #f1f5f9; color: #334155; }
        .bg-blue { background: #dbeafe; color: #1e40af; }
        .rqc-cust-row {
            padding: 7px 9px;
            border-radius: 8px;
            background: #f8fafc;
            border-left: 4px solid #94a3b8;
            margin-bottom: 6px;
            font-size: 0.85rem;
            line-height: 1.38;
        }
        .rqc-cust-row.ok { border-left-color: #16a34a; background: #f0fdf4; }
        .rqc-cust-row.part { border-left-color: #eab308; background: #fefce8; }
        .rqc-cust-row.short { border-left-color: #dc2626; background: #fef2f2; }
        .rqc-sortir-tag {
            display: inline-block;
            margin-top: 3px;
            padding: 2px 7px;
            border-radius: 6px;
            background: #e0f2fe;
            color: #0369a1;
            font-size: 0.76rem;
            font-weight: 600;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


inject_mobile_css()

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
        "label": "Supervisor / Admin QC",
        "categories": ["Cup Natural", "Cup Color", "Cup Printing", "All Preform"],
        "badge": "🛡️ Semua Kategori",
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
            roles_cfg[role_key] = {**meta, "pin": pin_str}

    if invalid_keys:
        st.error(
            f"❌ Konfigurasi PIN di `[rqc_pins]` pada TOML Streamlit belum lengkap atau bukan 4 digit angka "
            f"untuk key: `{', '.join(invalid_keys)}`."
        )
        st.stop()

    return roles_cfg


# ==========================================================
# 3. HELPER UI MOBILE (PILLS TANPA KEYBOARD VIRTUAL) & SANITASI
# ==========================================================
def mobile_pills_single(label: str, options: list, default=None, key: str = ""):
    """Selector 1 pilihan ramah layar sentuh Android tanpa memicu virtual keyboard."""
    if hasattr(st, "pills"):
        return st.pills(label, options=options, selection_mode="single", default=default, key=key)
    idx = options.index(default) if default in options else 0
    return st.radio(label, options=options, index=idx, horizontal=True, key=key)


def mobile_pills_multi(label: str, options: list, default=None, key: str = ""):
    """Selector multi-pilihan ramah layar sentuh Android tanpa memicu virtual keyboard."""
    if hasattr(st, "pills"):
        res = st.pills(label, options=options, selection_mode="multi", default=default or [], key=key)
        return list(res) if res else []
    return st.multiselect(label, options=options, default=default or [], key=key)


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
    """Menghitung Target Siap QC (1,5× Cadangan) dibulatkan ke atas per unit."""
    v = max(0, safe_int(val, 0))
    return int(math.ceil(v * CONTINGENCY_RATIO)) if v > 0 else 0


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


def extract_oke_sortir_tags(catatan_str: str) -> list:
    """Membaca daftar sisipan Oke Sortir dari tag `[OKE SORTIR: ...]` pada kolom catatan."""
    s = clean_str(catatan_str)
    if not s:
        return []
    return re.findall(r'\[OKE SORTIR:[^\]]+\]', s, flags=re.IGNORECASE)


def parse_tag_campur_2_lot(catatan_str: str) -> list:
    """Mengekstrak komposisi [(lot_lama, qty_lama), (lot_baru, qty_baru)] dari tag `[CAMPUR 2 LOT: ...]`."""
    s = clean_str(catatan_str)
    if not s:
        return []
    m = re.search(
        r'\[CAMPUR 2 LOT:\s*([^=\]]+)=\s*(\d+)\s*\+\s*([^=\]]+)=\s*(\d+)\s*\]',
        s,
        flags=re.IGNORECASE,
    )
    if not m:
        return []
    return [
        (clean_str(m.group(1)), safe_int(m.group(2), 0)),
        (clean_str(m.group(3)), safe_int(m.group(4), 0)),
    ]


def format_status_ui(status_code: str) -> tuple:
    """Mengonversi kode status internal ke label lapangan ramah mobile & kelas badge CSS."""
    code = clean_str(status_code).upper()
    if code == "QC_APPROVED":
        return "✅ Siap Kirim", "bg-green", "ok"
    if code == "QC_SHORTAGE":
        return "🚨 Stok Kurang", "bg-red", "short"
    if code == "QC_PARTIAL":
        return "🟡 Sebagian", "bg-yellow", "part"
    return "⏳ Menunggu QC", "bg-gray", ""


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


def parse_lot_date(lot_str: str) -> datetime:
    """Mengurai tanggal & shift lot; untuk palet gabungan 2 lot (`A + B`), mengambil tanggal lot tertua."""
    cleaned = clean_str(lot_str)
    if not cleaned:
        return datetime(2099, 12, 31, hour=23)
    parts = [p.strip() for p in cleaned.split("+") if p.strip()]
    if len(parts) > 1:
        return min(_parse_single_lot_date(p) for p in parts)
    return _parse_single_lot_date(cleaned)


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
    if not parts and pcs > 0:
        return f"{pcs:,} pcs"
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
                f"Konflik konkuren pada Kolom {kol}: data rak baru saja diubah oleh modul lain. "
                f"Tap tombol Refresh terlebih dahulu sebelum menyimpan."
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


@st.cache_data(ttl=15)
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


@st.cache_data(ttl=15)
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
# 5. ENGINE STRICT FIFO, DIAGRAM VENN & SISIPKAN OKE SORTIR
# ==========================================================
def agregasi_stok_bebas_per_lot(df_rak: pd.DataFrame, pn: str) -> list:
    """Mengelompokkan stok bebas di Kolom A-G per Lot Number secara Strict FIFO."""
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
    sat_lbl = get_satuan_kemasan(pn_clean)
    lot_records = []

    for lot, grp_lot in sub.groupby('Lot Number', dropna=False):
        lot_clean = clean_str(lot) or "-"
        tot_u, tot_p, tot_e = 0, 0, 0
        min_terhalang = 9999
        lokasi_badges = []
        kolom_set = set()
        campur_totals = {}

        grp_lot = grp_lot.sort_values(by=['Kolom', 'Baris', 'Pallet Ke'], ascending=[True, True, True])
        for (kol, bar), grp_loc in grp_lot.groupby(['Kolom', 'Baris'], sort=True):
            u_loc, p_loc, e_loc = 0, 0, 0
            for _, r in grp_loc.iterrows():
                du, dp, de = parse_keterangan_stok(r.get('Keterangan', ''))
                u_loc += du
                p_loc += dp
                e_loc += de
                for l_part, q_part in parse_tag_campur_2_lot(r.get('Catatan', '')):
                    campur_totals[l_part] = campur_totals.get(l_part, 0) + q_part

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
                qty_parts.append(f"{p_loc} {sat_lbl}")
            if e_loc > 0:
                qty_parts.append(f"{e_loc} pcs")
            akses_tag = "Depan" if terhalang == 0 else f"Terhalang {terhalang} Plt"
            lokasi_badges.append(f"{kol}-{int(bar)} (Plt {plt_range}: {' + '.join(qty_parts)} | {akses_tag})")

        if tot_u == 0 and tot_p == 0 and tot_e == 0:
            continue

        if min_terhalang == 9999:
            min_terhalang = 0

        tgl_dt = parse_lot_date(lot_clean)
        lot_parts = [p.strip() for p in lot_clean.split("+") if p.strip()]
        if len(lot_parts) > 1:
            tgl_parts = []
            for lp in lot_parts:
                dt_p = _parse_single_lot_date(lp)
                if dt_p.year != 2099:
                    s_p = dt_p.strftime("%d-%m-%Y")
                    if s_p not in tgl_parts:
                        tgl_parts.append(s_p)
            tgl_str = " & ".join(tgl_parts) if tgl_parts else "-"
        else:
            tgl_str = tgl_dt.strftime("%d-%m-%Y") if tgl_dt.year != 2099 else "-"

        tot_pcs = (tot_u * isi_p) + (tot_p * pcs_s) + tot_e if isi_p > 0 else tot_e
        is_campur = bool(campur_totals) or (len(lot_parts) > 1)
        campur_detail = (
            " + ".join(f"{l_k} ({q_v} {sat_lbl})" for l_k, q_v in campur_totals.items())
            if campur_totals
            else ""
        )

        lot_records.append({
            "Lot Number": lot_clean,
            "Is Campur": is_campur,
            "Campur Detail": campur_detail,
            "Tgl Prod": tgl_str,
            "Tgl_Sort": tgl_dt,
            "Min_Terhalang": int(min_terhalang),
            "Akses Lorong": "✅ Paling Depan" if min_terhalang == 0 else f"⚠️ Terhalang {min_terhalang} Plt",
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
    Menghitung cakupan Order Kirim (sisa kebutuhan dari rak), Target Siap QC (1,5× Cadangan),
    dan status live customer (QC_APPROVED, QC_PARTIAL, QC_SHORTAGE, PLOTTED).
    """
    pn = clean_str(j_row.get("Part Number")).upper()
    tgt_p = safe_int(j_row.get("Qty_Pallet"), 0)
    tgt_d = safe_int(j_row.get("Qty_Pecahan"), 0)
    tgt_pcs = safe_int(j_row.get("Qty_Pcs"), 0)
    isi_p, pcs_s = get_master_konversi(pn)

    if isi_p > 0:
        if tgt_p > 0 or tgt_d > 0:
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

    zero_rack_needed = (tgt_p == 0 and tgt_d == 0 and tgt_pcs == 0)

    if zero_rack_needed:
        is_approved_enough = True
        is_contig_150_met = True
    elif tgt_pcs > 0 and isi_p > 0:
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

    if zero_rack_needed:
        is_shortage = False
    elif tgt_pcs > 0 and isi_p > 0:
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
        if isi_p > 0 and (tgt_p > 0 or tgt_d > 0):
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
        ket_log = f"Approve Lot {lot_name} untuk [{cust_joined}] ({jk})"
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


def hitung_pemotongan_oke_sortir(pn: str, crow: dict, qty_dus_sortir: int) -> dict:
    """
    Menghitung konversi pengurangan Order Kirim dari rak saat QC menyisipkan stok dari Area Oke Sortir.
    Catatan: Kolom Qty_Pcs pada tabel jadwal_pengiriman menyimpan total pcs keseluruhan,
    bukan sisa eceran di luar palet/dus.
    """
    isi_p, pcs_s = get_master_konversi(pn)
    tgt_p = safe_int(crow.get("Qty_Pallet"), 0)
    tgt_d = safe_int(crow.get("Qty_Pecahan"), 0)
    tgt_pcs_col = safe_int(crow.get("Qty_Pcs"), 0)

    if isi_p > 0 and pcs_s > 0:
        if tgt_p > 0 or tgt_d > 0:
            order_pcs = (tgt_p * isi_p) + (tgt_d * pcs_s)
        else:
            order_pcs = tgt_pcs_col

        sortir_pcs = qty_dus_sortir * pcs_s
        if sortir_pcs > order_pcs:
            return {
                "valid": False,
                "error": f"Jumlah Oke Sortir ({sortir_pcs:,} pcs) melebihi sisa Order Kirim ({order_pcs:,} pcs)!",
            }
        sisa_pcs = order_pcs - sortir_pcs
        sisa_p = sisa_pcs // isi_p
        rem = sisa_pcs % isi_p
        sisa_d = rem // pcs_s
        return {
            "valid": True,
            "sisa_p": int(sisa_p),
            "sisa_d": int(sisa_d),
            "sisa_pcs": int(sisa_pcs),
            "sortir_pcs": int(sortir_pcs),
        }

    if isi_p > 0:
        return {
            "valid": False,
            "error": f"Item {pn} tidak memiliki rasio Dus/Sak per palet di Master_Produk.csv.",
        }

    if qty_dus_sortir > tgt_d:
        return {"valid": False, "error": f"Jumlah Oke Sortir ({qty_dus_sortir}) melebihi sisa Order Kirim ({tgt_d})!"}

    return {
        "valid": True,
        "sisa_p": tgt_p,
        "sisa_d": tgt_d - qty_dus_sortir,
        "sisa_pcs": max(0, tgt_pcs_col),
        "sortir_pcs": 0,
    }


def terapkan_sisipkan_oke_sortir(
    jk: str,
    pn: str,
    nm_produk: str,
    target_crow: dict,
    lot_sortir: str,
    qty_dus_sortir: int,
    pic_stamp: str,
    all_lot_fifo: list,
    lot_pool_map: dict,
) -> list:
    """
    Memotong `qty_pallet`, `qty_pecahan`, `qty_pcs` pada baris customer di `jadwal_pengiriman`
    dan menyematkan tag `[OKE SORTIR: X dus/sak | Lot: Y]` di kolom `catatan` agar dibaca `LTOut2`.
    """
    snap_jadwal = [copy.deepcopy(target_crow)]
    calc = hitung_pemotongan_oke_sortir(pn, target_crow, qty_dus_sortir)
    if not calc["valid"]:
        raise ValueError(calc["error"])

    sat_lbl = get_satuan_kemasan(pn)
    lot_clean = clean_str(lot_sortir)
    tag_baru = f"[OKE SORTIR: {qty_dus_sortir} {sat_lbl} | Lot: {lot_clean}]"
    cat_lama = clean_str(target_crow.get("Catatan"))
    cat_baru = f"{cat_lama} | {tag_baru}".strip(" |")

    crow_updated = copy.deepcopy(target_crow)
    crow_updated["Qty_Pallet"] = calc["sisa_p"]
    crow_updated["Qty_Pecahan"] = calc["sisa_d"]
    crow_updated["Qty_Pcs"] = calc["sisa_pcs"]
    crow_updated["Catatan"] = cat_baru

    cov_baru = hitung_cakupan_customer(crow_updated, lot_pool_map, all_lot_fifo)
    new_status = cov_baru["status_live"]

    j_id = target_crow.get("id")
    update_jadwal_pengiriman_fields(j_id, {
        "qty_pallet": calc["sisa_p"],
        "qty_pecahan": calc["sisa_d"],
        "qty_pcs": calc["sisa_pcs"],
        "catatan": cat_baru,
        "status": new_status,
    })

    tp_name = clean_str(target_crow.get("Target Penerima"))
    det_log = (
        f"Customer: {tp_name} ({jk}) | Sisipkan {qty_dus_sortir} {sat_lbl} (Lot: {lot_clean}) -> "
        f"Sisa Order Rak: {format_qty_ringkas(calc['sisa_p'], calc['sisa_d'], sat_lbl, calc['sisa_pcs'])}"
    )
    catat_log_mutasi(
        "SISIPKAN OKE SORTIR (QC)",
        "OKE-SORTIR",
        "0",
        nm_produk,
        pn,
        lot_clean,
        0,
        qty_dus_sortir,
        0,
        keterangan=det_log,
        tujuan_kategori=f"OKE SORTIR: {tp_name}",
        detail_sistem=det_log,
        total_pcs=calc["sortir_pcs"],
        operator_name=pic_stamp,
    )
    return snap_jadwal


# ==========================================================
# 6. GERBANG LOGIN 3 PIC RQC (PIN 4 DIGIT DARI TOML STREAMLIT)
# ==========================================================
ROLES_CONFIG = get_rqc_roles_config()

if not st.session_state.get('rqc_authenticated', False):
    st.title("🛡️ RQC — Release QC")
    st.caption("Pilih divisi PIC QC dan masukkan PIN 4 digit.")

    with st.form("form_rqc_login", border=True, clear_on_submit=False):
        role_keys = list(ROLES_CONFIG.keys())
        pilih_role_key = st.selectbox(
            "Divisi PIC RQC:",
            options=role_keys,
            format_func=lambda k: f"{ROLES_CONFIG[k]['label']} ({ROLES_CONFIG[k]['badge']})",
            key="login_rqc_role_sel"
        )
        pin_input = st.text_input(
            "PIN 4 Digit:",
            type="password",
            max_chars=6,
            placeholder="••••",
            key="login_rqc_pin"
        )
        btn_rqc_login = st.form_submit_button(
            "🔓 Masuk",
            type="primary",
            use_container_width=True
        )

    if btn_rqc_login:
        pin_clean = clean_str(pin_input)
        expected_pin = ROLES_CONFIG[pilih_role_key]["pin"]
        if len(pin_clean) != 4 or not pin_clean.isdigit():
            st.error("❌ PIN harus 4 digit angka.")
        elif hmac.compare_digest(pin_clean, expected_pin):
            role_obj = ROLES_CONFIG[pilih_role_key]
            st.session_state['rqc_authenticated'] = True
            st.session_state['rqc_role_key'] = pilih_role_key
            st.session_state['rqc_role_label'] = role_obj['label']
            st.session_state['rqc_allowed_categories'] = role_obj['categories']
            st.session_state['rqc_slide'] = 1
            st.session_state['action_status'] = None
            st.rerun()
        else:
            st.error("❌ PIN salah! Akses ditolak.")
    st.stop()

# ==========================================================
# 7. TOP NAVIGATION BAR (SATU JEMPOL) & BANNER UNDO
# ==========================================================
active_role_key = st.session_state['rqc_role_key']
active_role_info = ROLES_CONFIG.get(active_role_key, ROLES_CONFIG['admin_qc'])
allowed_categories = st.session_state['rqc_allowed_categories']
pic_audit_stamp = active_role_info['label']

st.markdown(f"### 🛡️ Release QC  <span class='rqc-badge bg-blue'>{active_role_info['badge']}</span>", unsafe_allow_html=True)
st.caption(f"Operator aktif: **{active_role_info['label']}**")

top_b1, top_b2 = st.columns(2)
with top_b1:
    if st.button("🔄 Refresh Data", use_container_width=True, key="top_refresh_btn"):
        clear_rqc_caches()
        st.rerun()
with top_b2:
    if st.button("🚪 Ganti PIC", use_container_width=True, key="top_logout_btn"):
        for k_rst, v_rst in DEFAULT_SESSION_STATE.items():
            st.session_state[k_rst] = copy.deepcopy(v_rst)
        st.rerun()

if st.session_state['action_status'] == 'DONE':
    st.toast(f"Berhasil: {st.session_state['action_msg']}", icon="✅")
    has_undo_data = bool(
        st.session_state.get('undo_rak_dict') or
        st.session_state.get('undo_jadwal_rows')
    )
    with st.container(border=True):
        st.success(f"✅ {st.session_state['action_msg']}")
        u_c1, u_c2 = st.columns(2)
        with u_c1:
            if has_undo_data and st.button("🔙 UNDO AKSI INI", type="primary", use_container_width=True, key="btn_rqc_undo"):
                with st.spinner("Memulihkan data..."):
                    rak_snap = copy.deepcopy(st.session_state.get('undo_rak_dict') or {})
                    jadwal_snap = copy.deepcopy(st.session_state.get('undo_jadwal_rows') or [])
                    pesan_batal = st.session_state['action_msg']

                    for kol_u, dat_u in rak_snap.items():
                        save_kolom_to_supabase(kol_u, dat_u)

                    for j_prev in jadwal_snap:
                        j_id_u = j_prev.get("id")
                        if j_id_u is not None:
                            update_jadwal_pengiriman_fields(j_id_u, {
                                "qty_pallet": safe_int(j_prev.get("Qty_Pallet"), 0),
                                "qty_pecahan": safe_int(j_prev.get("Qty_Pecahan"), 0),
                                "qty_pcs": safe_int(j_prev.get("Qty_Pcs"), 0),
                                "catatan": clean_str(j_prev.get("Catatan")),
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
        with u_c2:
            if st.button("Tutup", use_container_width=True, key="btn_rqc_close_toast"):
                st.session_state['undo_rak_dict'] = {}
                st.session_state['undo_jadwal_rows'] = []
                st.session_state['action_status'] = None
                st.rerun()

elif st.session_state['action_status'] == 'UNDONE':
    with st.container(border=True):
        st.warning("⏪ Aksi terakhir berhasil dibatalkan.")
        if st.button("Tutup", use_container_width=True, key="btn_rqc_close_undone"):
            st.session_state['action_status'] = None
            st.rerun()

# ==========================================================
# 8. MUAT DATA JADWAL & STOK RAK (DISARING SESUAI PIC)
# ==========================================================
df_jadwal_all = load_jadwal_aktif()
df_rak_all = load_all_rak_ag()

if df_jadwal_all.empty:
    st.info("📭 Belum ada jadwal pengiriman aktif dari PPIC.")
    st.stop()

df_jadwal_pic = df_jadwal_all[df_jadwal_all['Kategori'].isin(allowed_categories)].copy()

if df_jadwal_pic.empty:
    st.info(f"📭 Belum ada jadwal kirim untuk **{active_role_info['label']}** saat ini.")
    st.stop()

# ==========================================================
# SLIDE 1: RINGKASAN JADWAL PER TANGGAL & ITEM (KARTU VERTIKAL)
# ==========================================================
if st.session_state['rqc_slide'] == 1:
    daftar_tgl = sorted(
        df_jadwal_pic['Jadwal Kirim'].unique().tolist(),
        key=lambda d: datetime.strptime(d, "%d-%m-%Y") if re.fullmatch(r'\d{2}-\d{2}-\d{4}', d) else datetime(2099, 12, 31)
    )

    pilih_tgl_filter = st.selectbox(
        "📅 Tanggal Jadwal Kirim:",
        options=["Semua Tanggal Aktif"] + daftar_tgl,
        index=1 if len(daftar_tgl) >= 1 else 0,
        key="rqc_filter_tgl_s1"
    )

    filter_status_pill = mobile_pills_single(
        "Filter Status:",
        options=["Semua", "⏳ Perlu QC", "🚨 Stok Kurang", "✅ Siap Kirim"],
        default="Semua",
        key="rqc_pill_status_s1"
    ) or "Semua"

    cari_item_s1 = st.text_input(
        "🔍 Cari Produk / Kode / Customer:",
        placeholder="Ketik nama barang, kode, atau customer...",
        key="rqc_search_s1"
    )

    df_view_s1 = df_jadwal_pic.copy()
    if pilih_tgl_filter != "Semua Tanggal Aktif":
        df_view_s1 = df_view_s1[df_view_s1['Jadwal Kirim'] == pilih_tgl_filter]

    if clean_str(cari_item_s1):
        q_s1 = clean_str(cari_item_s1).lower()
        mask_q = (
            df_view_s1['Target Penerima'].str.lower().str.contains(q_s1, na=False) |
            df_view_s1['Part Number'].str.lower().str.contains(q_s1, na=False) |
            df_view_s1['Nama Produk'].str.lower().str.contains(q_s1, na=False)
        )
        matching_pairs = set(zip(df_view_s1[mask_q]['Jadwal Kirim'], df_view_s1[mask_q]['Part Number']))
        df_view_s1 = df_view_s1[
            df_view_s1.apply(lambda r: (r['Jadwal Kirim'], r['Part Number']) in matching_pairs, axis=1)
        ]

    if df_view_s1.empty:
        st.warning("Tidak ada jadwal pengiriman yang cocok.")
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
            "Catatan": clean_str(jrow.get('Catatan')),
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
    grouped_items_all = list(df_cust_stat.groupby(['Jadwal Kirim', 'Part Number'], sort=False))

    tot_item_cards = len(grouped_items_all)
    done_item_cards = sum(1 for _, g in grouped_items_all if (g['Status_Live'] == 'QC_APPROVED').all())
    short_item_cards = sum(1 for _, g in grouped_items_all if (g['Status_Live'] == 'QC_SHORTAGE').any())
    wait_item_cards = tot_item_cards - done_item_cards

    st.markdown(
        f"""
        <div class="rqc-kpi-strip">
            <div class="rqc-kpi-box"><div class="rqc-kpi-val">{tot_item_cards}</div><div class="rqc-kpi-lbl">Total Item</div></div>
            <div class="rqc-kpi-box"><div class="rqc-kpi-val" style="color:#16a34a;">{done_item_cards}</div><div class="rqc-kpi-lbl">Siap Kirim</div></div>
            <div class="rqc-kpi-box"><div class="rqc-kpi-val" style="color:#d97706;">{wait_item_cards}</div><div class="rqc-kpi-lbl">Perlu QC</div></div>
            <div class="rqc-kpi-box"><div class="rqc-kpi-val" style="color:#dc2626;">{short_item_cards}</div><div class="rqc-kpi-lbl">Stok Kurang</div></div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    grouped_items = []
    for key_g, grp_g in grouped_items_all:
        all_ok = (grp_g['Status_Live'] == 'QC_APPROVED').all()
        any_short = (grp_g['Status_Live'] == 'QC_SHORTAGE').any()
        if filter_status_pill == "✅ Siap Kirim" and not all_ok:
            continue
        if filter_status_pill == "🚨 Stok Kurang" and not any_short:
            continue
        if filter_status_pill == "⏳ Perlu QC" and all_ok:
            continue
        grouped_items.append((key_g, grp_g))

    if not grouped_items:
        st.info(f"Tidak ada item pada filter **{filter_status_pill}**.")
        st.stop()

    for idx_card, ((jk_card, pn_card), grp_i) in enumerate(grouped_items):
        nm_card = grp_i.iloc[0]['Nama Produk']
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
            badge_html = "<span class='rqc-badge bg-green'>✅ Siap Kirim</span>"
        elif short_cust_i > 0:
            badge_html = f"<span class='rqc-badge bg-red'>🚨 Stok Kurang ({done_cust_i}/{tot_cust_i})</span>"
        elif done_cust_i > 0 or (grp_i['Approved_Lots'] != "-").any():
            badge_html = f"<span class='rqc-badge bg-yellow'>🟡 Sebagian ({done_cust_i}/{tot_cust_i})</span>"
        else:
            badge_html = f"<span class='rqc-badge bg-gray'>⏳ Menunggu QC (0/{tot_cust_i})</span>"

        with st.container(border=True):
            st.markdown(
                f"**{nm_card}** `{pn_card}`   {badge_html}",
                unsafe_allow_html=True
            )
            st.caption(
                f"📅 **{jk_card}** • Order Kirim: **{format_qty_ringkas(sum_tgt_p, sum_tgt_d, sat_card, sum_tgt_pcs)}** • "
                f"Target Siap QC (1,5×): **{format_qty_ringkas(sum_c150_p, sum_c150_d, sat_card, sum_c150_pcs)}** • "
                f"Stok Bebas Rak: **{format_qty_ringkas(free_rak_p, free_rak_d, sat_card, free_rak_pcs)}**"
            )

            cust_lines_html = []
            for _, r in grp_i.iterrows():
                st_lbl, _, row_cls = format_status_ui(r['Status_Live'])
                sortir_tags = extract_oke_sortir_tags(r['Catatan'])
                sortir_html = ""
                if sortir_tags:
                    sortir_html = f"<br><span class='rqc-sortir-tag'>✨ {' • '.join(sortir_tags)}</span>"
                lot_info = f" • Lot: <code>{r['Approved_Lots']}</code>" if r['Approved_Lots'] != "-" else ""
                cust_lines_html.append(
                    f"<div class='rqc-cust-row {row_cls}'>"
                    f"<strong>{r['Target Penerima']}</strong> — {st_lbl}<br>"
                    f"Order Kirim: <strong>{format_qty_ringkas(r['Target_P'], r['Target_D'], sat_card, r['Target_Pcs'])}</strong> "
                    f"(Target 1,5×: {format_qty_ringkas(r['Contig150_P'], r['Contig150_D'], sat_card, r['Contig150_Pcs'])}){lot_info}"
                    f"{sortir_html}"
                    f"</div>"
                )
            st.markdown("".join(cust_lines_html), unsafe_allow_html=True)

            if st.button(
                "🔍 Periksa & Release Lot",
                key=f"btn_open_item_{idx_card}_{jk_card}_{pn_card}",
                type="primary" if done_cust_i < tot_cust_i else "secondary",
                use_container_width=True
            ):
                st.session_state['selected_jk'] = jk_card
                st.session_state['selected_pn'] = pn_card
                st.session_state['rqc_slide'] = 2
                st.rerun()

# ==========================================================
# SLIDE 2: PEMERIKSAAN LOT STRICT FIFO, OKE SORTIR & VENN CUSTOMER
# ==========================================================
else:
    sel_jk = st.session_state.get('selected_jk', '')
    sel_pn = st.session_state.get('selected_pn', '')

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
    sat_item = get_satuan_kemasan(sel_pn)

    st.markdown(f"#### 📦 {nm_item} `{sel_pn}`")
    st.caption(f"📅 Jadwal Kirim: **{sel_jk}**")

    all_lot_fifo = agregasi_stok_bebas_per_lot(df_rak_all, sel_pn)
    lot_pool_map = {x["Lot Number"]: x for x in all_lot_fifo}

    customer_rows = [r.to_dict() for _, r in df_item_customers.iterrows()]
    all_customer_names = [clean_str(r["Target Penerima"]) for r in customer_rows]
    cust_row_by_name = {clean_str(r["Target Penerima"]): r for r in customer_rows}

    # ----------------------------------------------------------
    # BAGIAN A: RINGKASAN ORDER KIRIM & TARGET SIAP QC PER CUSTOMER
    # ----------------------------------------------------------
    cust_cov_map = {}
    with st.container(border=True):
        st.markdown("**🎯 Ringkasan Order per Customer**")
        cust_cards_html = []
        for crow in customer_rows:
            tp_c = clean_str(crow["Target Penerima"])
            cov_c = hitung_cakupan_customer(crow, lot_pool_map, all_lot_fifo)
            cust_cov_map[tp_c] = cov_c
            st_lbl, _, row_cls = format_status_ui(cov_c["status_live"])
            c150_txt = "✅ Target 1,5× Terpenuhi" if cov_c["is_contig_150_met"] else "⏳ Target 1,5× Belum Penuh"
            app_lots_txt = ", ".join(cov_c["approved_lot_names"]) if cov_c["approved_lot_names"] else "-"
            skip_lots_txt = ", ".join(sorted(cov_c["skipped_lot_names"])) if cov_c["skipped_lot_names"] else ""

            sortir_tags = extract_oke_sortir_tags(crow.get("Catatan"))
            sortir_badge = f"<br><span class='rqc-sortir-tag'>✨ {' • '.join(sortir_tags)}</span>" if sortir_tags else ""
            skip_line = f"<br>Skip Lot: <code>{skip_lots_txt}</code>" if skip_lots_txt else ""

            cust_cards_html.append(
                f"<div class='rqc-cust-row {row_cls}'>"
                f"<strong>{tp_c}</strong> • {st_lbl} <span style='font-size:0.78rem;'>({c150_txt})</span><br>"
                f"Order Kirim: <strong>{format_qty_ringkas(cov_c['target_p'], cov_c['target_d'], sat_item, cov_c['target_pcs'])}</strong><br>"
                f"Target Siap QC (1,5× Cadangan): <strong>{format_qty_ringkas(cov_c['contig_150_p'], cov_c['contig_150_d'], sat_item, cov_c['contig_150_pcs'])}</strong><br>"
                f"Lot Approved: <code>{app_lots_txt}</code> ({format_qty_ringkas(cov_c['approved_p'], cov_c['approved_d'], sat_item, cov_c['approved_pcs'])})"
                f"{skip_line}{sortir_badge}"
                f"</div>"
            )
        st.markdown("".join(cust_cards_html), unsafe_allow_html=True)

    # ----------------------------------------------------------
    # BAGIAN B: SISIPKAN STOK OKE SORTIR (POTONG ORDER DARI RAK)
    # ----------------------------------------------------------
    chk_sortir = st.checkbox(
        "☑️ Sisipkan Stok Oke Sortir (Kurangi Tarikan dari Rak)",
        value=False,
        key=f"chk_oke_sortir_{sel_jk}_{sel_pn}"
    )

    if chk_sortir:
        with st.container(border=True):
            st.markdown("**✨ Input Stok Lulus Area Oke Sortir**")
            st.caption(
                f"Item: **{nm_item}** (`{sel_pn}`) — jumlah yang diinput otomatis memotong **Order Kirim** "
                f"customer dari rak utama dan menandai jadwal untuk `LTOut2`."
            )

            if len(all_customer_names) == 1:
                pilih_cust_sortir = all_customer_names[0]
                st.info(f"Customer Tujuan: **{pilih_cust_sortir}**")
            elif len(all_customer_names) <= 6:
                pilih_cust_sortir = mobile_pills_single(
                    "Pilih Customer Tujuan:",
                    options=all_customer_names,
                    default=all_customer_names[0],
                    key=f"pill_sortir_cust_{sel_jk}_{sel_pn}"
                )
            else:
                pilih_cust_sortir = st.selectbox(
                    "Pilih Customer Tujuan:",
                    options=all_customer_names,
                    key=f"sel_sortir_cust_{sel_jk}_{sel_pn}"
                )

            lot_oke_sortir = st.text_input(
                "No. Lot Oke Sortir (Wajib diisi):",
                placeholder="Contoh: 1051226",
                key=f"in_lot_sortir_{sel_jk}_{sel_pn}"
            )

            qty_dus_sortir = st.number_input(
                f"Jumlah dari Oke Sortir ({sat_item.title()}):",
                min_value=1,
                step=1,
                value=1,
                key=f"in_qty_sortir_{sel_jk}_{sel_pn}"
            )

            if pilih_cust_sortir and pilih_cust_sortir in cust_row_by_name:
                target_crow_prev = cust_row_by_name[pilih_cust_sortir]
                calc_prev = hitung_pemotongan_oke_sortir(sel_pn, target_crow_prev, safe_int(qty_dus_sortir, 1))
                if calc_prev["valid"]:
                    st.caption(
                        f"📉 Sisa Order Kirim dari Rak untuk **{pilih_cust_sortir}** setelah dipotong: "
                        f"**{format_qty_ringkas(calc_prev['sisa_p'], calc_prev['sisa_d'], sat_item, calc_prev['sisa_pcs'])}**"
                    )
                else:
                    st.warning(f"⚠️ {calc_prev['error']}")

            if st.button(
                "➕ Submit Sisipkan Oke Sortir",
                type="primary",
                use_container_width=True,
                key=f"btn_submit_sortir_{sel_jk}_{sel_pn}"
            ):
                if not pilih_cust_sortir or pilih_cust_sortir not in cust_row_by_name:
                    st.error("⚠️ Pilih customer tujuan terlebih dahulu.")
                elif not clean_str(lot_oke_sortir):
                    st.error("⚠️ No. Lot Oke Sortir wajib diisi agar detail barang tercatat!")
                else:
                    try:
                        snap_j_sortir = terapkan_sisipkan_oke_sortir(
                            jk=sel_jk,
                            pn=sel_pn,
                            nm_produk=nm_item,
                            target_crow=cust_row_by_name[pilih_cust_sortir],
                            lot_sortir=lot_oke_sortir,
                            qty_dus_sortir=safe_int(qty_dus_sortir, 1),
                            pic_stamp=pic_audit_stamp,
                            all_lot_fifo=all_lot_fifo,
                            lot_pool_map=lot_pool_map,
                        )
                        clear_rqc_caches()
                        st.session_state.update({
                            'undo_rak_dict': {},
                            'undo_jadwal_rows': snap_j_sortir,
                            'action_msg': (
                                f"Sisipkan Oke Sortir {safe_int(qty_dus_sortir, 1)} {sat_item} "
                                f"(Lot {clean_str(lot_oke_sortir)}) untuk {pilih_cust_sortir}."
                            ),
                            'action_status': 'DONE',
                        })
                        st.rerun()
                    except Exception as e:
                        st.error(f"❌ Gagal menyisipkan Oke Sortir: {e}")

    # ----------------------------------------------------------
    # BAGIAN C: DAFTAR LOT STRICT FIFO + AKSI MOBILE 1-TAP & PILLS
    # ----------------------------------------------------------
    st.markdown("**🧪 Pemeriksaan Lot Rak (Urutan Strict FIFO)**")
    show_all_lots = st.checkbox(
        "Tampilkan semua Lot bebas di rak",
        value=False,
        key=f"chk_all_lots_{sel_jk}_{sel_pn}"
    )

    kandidat_lots = pilih_lot_fifo_untuk_item(all_lot_fifo, customer_rows, tampilkan_semua=show_all_lots)

    if not kandidat_lots:
        st.warning(f"⚠️ Tidak ditemukan stok bebas untuk `{sel_pn}` di rak Kolom A–G.")
        st.stop()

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

        campur_badge_html = (
            " <span class='rqc-badge bg-blue'>🔀 Palet Campur</span>"
            if lot_obj.get("Is Campur")
            else ""
        )

        with st.container(border=True):
            st.markdown(
                f"#### #{idx_lot} • Lot `{lt_name}`  "
                f"<span class='rqc-badge bg-gray'>{lot_obj['Akses Lorong']}</span>"
                f"{campur_badge_html}",
                unsafe_allow_html=True
            )
            st.markdown(
                f"📦 Stok: **{format_qty_ringkas(lot_obj['Stok Palet'], lot_obj['Stok Pecahan'], sat_item, lot_obj['Total Pcs'])}** "
                f"• Prod: **{lot_obj['Tgl Prod']}**"
            )
            if lot_obj.get("Campur Detail"):
                st.markdown(f"🔀 Komposisi: **{lot_obj['Campur Detail']}**")
            st.caption(f"📍 Rak: {lot_obj['Lokasi Detail']}")

            app_badge_txt = ", ".join(approved_by_custs) if approved_by_custs else "Belum ada"
            skip_badge_txt = ", ".join(skipped_by_custs) if skipped_by_custs else "-"
            st.markdown(
                f"✅ Approved: **{app_badge_txt}**  |  ⏭️ Skip: **{skip_badge_txt}**"
            )

            # --- TOMBOL 1-TAP APPROVE UNTUK SEMUA YANG BUTUH ---
            if unfulfilled_non_skip_custs:
                label_quick = (
                    f"✅ Approve Lot {lt_name} ({unfulfilled_non_skip_custs[0]})"
                    if len(unfulfilled_non_skip_custs) == 1
                    else f"✅ Approve Semua ({', '.join(unfulfilled_non_skip_custs)})"
                )
                if st.button(
                    label_quick,
                    type="primary",
                    use_container_width=True,
                    key=f"btn_quick_app_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                ):
                    with st.spinner("Menyimpan approval QC..."):
                        try:
                            snap_r, snap_j = terapkan_aksi_venn_lot(
                                jk=sel_jk,
                                pn=sel_pn,
                                nm_produk=nm_item,
                                lot_obj=lot_obj,
                                customer_rows=customer_rows,
                                aksi="APPROVE",
                                target_customers=unfulfilled_non_skip_custs,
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
                                'action_msg': f"Lot '{lt_name}' di-APPROVE untuk {', '.join(unfulfilled_non_skip_custs)}.",
                                'action_status': 'DONE',
                            })
                            st.rerun()
                        except Exception as e:
                            st.error(f"❌ Gagal menyimpan approval: {e}")

            # --- DIAGRAM VENN: PILIH CUSTOMER SPESIFIK / SKIP (TANPA KEYBOARD) ---
            with st.expander("⚙️ Atur Per Customer / Skip Lot Ini", expanded=False):
                mode_venn = mobile_pills_single(
                    "Pilih Tindakan:",
                    options=["✅ Approve Pilihan", "⏭️ Skip Pilihan"],
                    default="⏭️ Skip Pilihan" if not unfulfilled_non_skip_custs else "✅ Approve Pilihan",
                    key=f"pill_mode_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                ) or "✅ Approve Pilihan"

                if mode_venn == "✅ Approve Pilihan":
                    sel_cust_approve = mobile_pills_multi(
                        "Tap Customer yang di-Approve:",
                        options=all_customer_names,
                        default=unfulfilled_non_skip_custs,
                        key=f"ms_app_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                    )
                    if st.button(
                        f"Simpan Approve Lot {lt_name}",
                        type="primary",
                        use_container_width=True,
                        key=f"btn_app_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                    ):
                        if not sel_cust_approve:
                            st.warning("Tap minimal 1 customer terlebih dahulu.")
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
                                        'action_msg': f"Lot '{lt_name}' di-APPROVE untuk {', '.join(sel_cust_approve)}.",
                                        'action_status': 'DONE',
                                    })
                                    st.rerun()
                                except Exception as e:
                                    st.error(f"❌ Gagal menyimpan approval: {e}")

                else:
                    sel_cust_skip = mobile_pills_multi(
                        "Tap Customer yang di-Skip:",
                        options=all_customer_names,
                        default=all_customer_names if len(all_customer_names) == 1 else [],
                        key=f"ms_skip_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                    )
                    preset_skip = mobile_pills_single(
                        "Alasan Skip:",
                        options=["Static", "Lainnya..."],
                        default="Static",
                        key=f"pill_skip_reason_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                    ) or "Static"

                    if preset_skip == "Lainnya...":
                        alasan_skip_final = st.text_input(
                            "Tulis Alasan Skip:",
                            placeholder="Ketik alasan singkat...",
                            key=f"in_skip_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                        )
                    else:
                        alasan_skip_final = preset_skip

                    if st.button(
                        f"⏭️ Simpan Skip Lot {lt_name}",
                        type="secondary",
                        use_container_width=True,
                        key=f"btn_skip_{sel_jk}_{sel_pn}_{idx_lot}_{lt_name}"
                    ):
                        if not sel_cust_skip:
                            st.warning("Tap minimal 1 customer terlebih dahulu.")
                        elif not clean_str(alasan_skip_final):
                            st.error("⚠️ Alasan skip wajib diisi.")
                        else:
                            with st.spinner("Menyimpan status skip..."):
                                try:
                                    snap_r, snap_j = terapkan_aksi_venn_lot(
                                        jk=sel_jk,
                                        pn=sel_pn,
                                        nm_produk=nm_item,
                                        lot_obj=lot_obj,
                                        customer_rows=customer_rows,
                                        aksi="SKIP",
                                        target_customers=sel_cust_skip,
                                        alasan_skip=alasan_skip_final,
                                        pic_stamp=pic_audit_stamp,
                                        df_jadwal_semua=df_jadwal_all,
                                        all_lot_fifo=all_lot_fifo,
                                        lot_pool_map=lot_pool_map,
                                    )
                                    clear_rqc_caches()
                                    st.session_state.update({
                                        'undo_rak_dict': snap_r,
                                        'undo_jadwal_rows': snap_j,
                                        'action_msg': f"Lot '{lt_name}' di-SKIP ({clean_str(alasan_skip_final)}) untuk {', '.join(sel_cust_skip)}.",
                                        'action_status': 'DONE',
                                    })
                                    st.rerun()
                                except Exception as e:
                                    st.error(f"❌ Gagal menyimpan status skip: {e}")

                tagged_custs_this_lot = list(dict.fromkeys(approved_by_custs + skipped_by_custs))
                if tagged_custs_this_lot:
                    if st.button(
                        f"🔄 Reset Status Lot {lt_name}",
                        use_container_width=True,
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
