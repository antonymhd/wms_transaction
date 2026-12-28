import copy
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
import pandas as pd
from postgrest.exceptions import APIError
import streamlit as st
import aturan_kemasan as _ak
import hold_lot as _hold
import aturan_ambil as _ambil
import plot_jadwal as _plot
from supabase import Client, create_client

# ==========================================================
# 1. KONFIGURASI HALAMAN, CSS MOBILE-FIRST & SESSION STATE
# ==========================================================
if not st.session_state.get("_qc_app_shell"):
    # Dibuka mandiri. Bila lewat Aplikasi QC (qc_app.py), konfigurasi halaman diatur oleh qc_app.py.
    st.set_page_config(
        page_title="RQC — Release & Approval QC",
        page_icon="🛡️",
        layout="wide",
        initial_sidebar_state="collapsed"
    )

DEFAULT_SESSION_STATE = {
    'rqc_authenticated': False,
    'rqc_role_key': "",
    'rqc_role_label': "",
    'rqc_nama': "",  # nama orang yang login (hanya QC Delivery & QC Outgoing; dicatat di approval, hold, COA)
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

# ----------------------------------------------------------
# PENGUKUR LATENSI: jumlah & lama panggilan database per proses (ditampilkan untuk Admin QC)
# ----------------------------------------------------------
import time as _time
try:
    import httpx as _httpx
    if not getattr(_httpx.Client.send, "_rqc_ukur", False):
        _send_asli = _httpx.Client.send

        def _send_terukur(self, *a, **k):
            t_a = _time.perf_counter()
            try:
                return _send_asli(self, *a, **k)
            finally:
                try:
                    lat = st.session_state.get("_lat_now")
                    if lat is not None:
                        lat["n"] += 1
                        lat["db"] += _time.perf_counter() - t_a
                        lat["akhir"] = _time.perf_counter()
                except Exception:
                    pass

        _send_terukur._rqc_ukur = True
        _httpx.Client.send = _send_terukur
except Exception:
    pass
if st.session_state.get("_lat_now"):
    st.session_state["_lat_prev"] = st.session_state["_lat_now"]
_t_proses = _time.perf_counter()
st.session_state["_lat_now"] = {"mulai": _t_proses, "akhir": _t_proses, "n": 0, "db": 0.0}


def inject_mobile_css():
    """Menyesuaikan tata letak agar ringkas, terbaca jelas, dan nyaman untuk satu jempol di layar Android."""
    st.markdown(
        """
        <style>
        .block-container {
            padding-top: 3.2rem !important;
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
        "label": "Admin QC",
        "categories": ["Cup Natural", "Cup Color", "Cup Printing", "All Preform"],
        "badge": "🛡️ Semua Kategori",
    },
    # QC lapangan: melihat semua kategori (Approval, Laporan & COA). Opsional: hanya muncul di login
    # bila PIN-nya sudah ditambahkan di [rqc_pins] (qc_delivery / qc_outgoing).
    "qc_delivery": {
        "label": "QC Delivery",
        "categories": ["Cup Natural", "Cup Color", "Cup Printing", "All Preform"],
        "badge": "🚚 Semua Kategori",
        "opsional": True,
        "wajib_nama": True,  # orangnya berganti tiap shift -> nama diisi setiap masuk
    },
    "qc_outgoing": {
        "label": "QC Outgoing Production",
        "categories": ["Cup Natural", "Cup Color", "Cup Printing", "All Preform"],
        "badge": "🏭 Semua Kategori",
        "opsional": True,
        "wajib_nama": True,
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
        if meta.get("opsional") and not pin_str:
            continue  # peran opsional belum diberi PIN -> tidak ditampilkan di login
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


def badge_mode_qty(catatan: str) -> str:
    mode = _plot.baca_mode(catatan)
    tb = _plot.baca_tambahan(catatan)
    label_tb = (f" <span class='rqc-badge' style='background:#7C3AED;color:#fff'>TAMBAHAN</span> "
                f"<small>{tb['oleh']}, {tb['waktu']}" + (f", CSD {tb['csd']}" if tb["csd"] else "") + "</small>") if tb else ""
    if not mode:
        return label_tb
    teks = ("🚚 Sisa space: perkiraan, boleh approve sampai 2x" if mode == _plot.MODE_SISA
            else "🚚 All stok: approve semua lot yang layak")
    return label_tb + f" <b style='color:#B45309'>{teks}</b>"


def extract_oke_sortir_tags(catatan_str: str) -> list:
    """
    Membaca sisipan barang Luar Rak dari tag `[OKE SORTIR: X dus/sak | Lot: Y]` di kolom catatan
    (sekarang diisi PPIC lewat rx_2d) dan mengembalikan label ringkas untuk ditampilkan saja.
    """
    s = clean_str(catatan_str)
    if not s:
        return []
    labels = []
    for e in _plot.baca_tag_luar_rak(s):
        labels.append(
            f"{e['qty']} {e['satuan']}" + (f" @{e['area']}" if e["area"] else "")
            + (f" (Lot {e['lot']})" if e["lot"] != "-" else "")
            + (f" {_plot.tanda_qc_luar(e)}" if e["qc"] else " ⏳ tunggu verifikasi QC")
        )
    return labels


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
    # Aturan lokasi khusus Approval QC: baris 1-16 tanpa kata CUP dianggap Preform
    if 1 <= safe_int(baris, 0) <= 16 and "CUP" not in combined:
        return "All Preform"
    # Selebihnya satu sumber aturan (aturan_kemasan.kategori_qc), sama dengan Laporan & COA
    return _ak.kategori_qc(pn, prod, meta)


def get_satuan_kemasan(part_number: str) -> str:
    # Aturan tunggal di aturan_kemasan.py (D/G=dus, C=sak, A=nictainer, K=impraboard; varian "1P=xxB" ikut kode inti)
    return _ak.get_satuan_kemasan(part_number).lower()


def get_master_konversi(part_num: str):
    pn = clean_str(part_num).upper()
    info = master_dict.get(pn)
    if not info:
        return 0, 0
    isi_pallet = safe_int(info.get('ip'), 0)
    pcs_per_satuan = safe_int(info.get('pb') if not _ak.is_satuan_sak(pn) else info.get('ps'), 0)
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
    if not any(k in ket_str for k in ['pecahan', 'eceran', 'dus', 'sak', 'impra', 'pcs']):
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


def ringkas_aksi_lot(aksi: str, nm_item: str, pn: str, sat: str, lot_obj: dict, customers: list, jk: str, alasan: str = "") -> str:
    """Pesan notifikasi aksi QC yang lengkap: item, Part Number, lot, qty, lokasi, customer, jadwal."""
    qty_txt = format_qty_ringkas(
        safe_int(lot_obj.get("Stok Palet")), safe_int(lot_obj.get("Stok Pecahan")), sat, safe_int(lot_obj.get("Total Pcs"))
    )
    lokasi_txt = clean_str(lot_obj.get("Lokasi Detail"))
    if len(lokasi_txt) > 80:
        lokasi_txt = lokasi_txt[:80] + "…"
    alasan_txt = f" — alasan: {clean_str(alasan)}" if clean_str(alasan) else ""
    return (
        f"**{aksi}** • {nm_item} (`{pn}`)  \n"
        f"🏷️ Lot **`{clean_str(lot_obj.get('Lot Number'))}`** • {qty_txt}"
        + (f" • 📍 {lokasi_txt}" if lokasi_txt else "")
        + f"  \n🏢 Untuk: **{', '.join(customers) if customers else '-'}** • 📅 Jadwal {jk}{alasan_txt}"
    )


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
    # Hanya cache milik RQC (agar cache file master COA di menu Laporan & COA tidak ikut terhapus)
    for fn_c in (load_all_rak_ag, load_jadwal_aktif, load_sisipan_menunggu_qc):
        try:
            fn_c.clear()
        except Exception:
            pass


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


@st.cache_data(ttl=120)  # stok rak dimuat ulang tiap 2 menit / tombol Refresh (memuat ribuan baris itu lambat)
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
        # 1000 baris TERBARU (jadwal lama yang sudah selesai tidak perlu); diurutkan kembali naik per id
        res = (
            supabase.table(TBL_JADWAL_PENGIRIMAN)
            .select("*")
            .order("id", desc=True)
            .limit(1000)
            .execute()
        )
        rows = list(reversed(res.data or []))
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
# 5. ENGINE STRICT FIFO & DIAGRAM VENN
# ==========================================================
# ==========================================================
# SISIPAN HASIL PRODUKSI (APPROVAL QC SUSULAN)
# ==========================================================
TBL_SISIPAN_PRODUKSI = "wms_sisipan_produksi"


@st.cache_data(ttl=15)
def load_sisipan_menunggu_qc() -> tuple:
    """Return (list_baris, pesan_error). Tabel belum dibuat -> list kosong + pesan."""
    try:
        res = (
            supabase.table(TBL_SISIPAN_PRODUKSI)
            .select("*")
            .eq("status", "MENUNGGU_QC")
            .order("created_at", desc=False)
            .limit(500)
            .execute()
        )
        return (res.data or []), ""
    except Exception as e_sp:
        return [], str(e_sp)


def approve_sisipan_produksi(rows: list, pic_stamp: str) -> int:
    """Approval QC susulan untuk sisipan hasil produksi (barang sudah dimuat). Return jumlah baris di-approve."""
    now_iso = datetime.now(timezone.utc).isoformat()
    n_ok = 0
    for r in rows:
        s_id = r.get("id")
        if s_id is None:
            continue
        res_u = (
            supabase.table(TBL_SISIPAN_PRODUKSI)
            .update({"status": "APPROVED", "approved_by": clean_str(pic_stamp), "approved_at": now_iso})
            .eq("id", s_id)
            .eq("status", "MENUNGGU_QC")
            .execute()
        )
        if not res_u.data:
            continue
        n_ok += 1
        jam_muat = clean_str(r.get("created_at"))
        try:
            jam_muat = (datetime.fromisoformat(jam_muat.replace("Z", "+00:00")) + timedelta(hours=7)).strftime("%d-%m-%Y %H:%M WIB")
        except Exception:
            jam_muat = jam_muat[:16]
        catat_log_mutasi(
            "APPROVAL QC SUSULAN (PRODUKSI LANGSUNG)", "PRODUKSI", "0",
            clean_str(r.get("nama_produk")), clean_str(r.get("part_number")), clean_str(r.get("lot_number")),
            safe_int(r.get("qty_pallet")), safe_int(r.get("qty_pecahan")), 0,
            keterangan=(
                f"Approve susulan Lot {clean_str(r.get('lot_number'))} untuk {clean_str(r.get('target_penerima'))} "
                f"({clean_str(r.get('jadwal_kirim'))})"
            ),
            tujuan_kategori=f"APPROVE QC SUSULAN: {clean_str(r.get('target_penerima'))}",
            detail_sistem=f"[SISIPAN PRODUKSI: S{s_id}] | Jam muat: {jam_muat} | Operator muat: {clean_str(r.get('operator'))}",
            total_pcs=safe_int(r.get("total_pcs")),
            operator_name=pic_stamp,
        )
    return n_ok


@st.cache_data(ttl=15)
def load_lisan_menunggu() -> list:
    """Jadwal dengan verifikasi QC lisan yang belum disahkan, termasuk yang sudah selesai dimuat."""
    try:
        res = (supabase.table(TBL_JADWAL_PENGIRIMAN).select("*").ilike("catatan", "%[LISAN:%").order("id", desc=True).limit(100).execute())
        return [r for r in (res.data or []) if clean_str(r.get("status")).upper() not in ("CANCELLED", "BATAL") and _plot.baca_lisan(r.get("catatan"))]
    except Exception:
        return []


def sahkan_lisan_rqc(row: dict, pic_stamp: str):
    res = supabase.table(TBL_JADWAL_PENGIRIMAN).select("id,catatan").eq("id", row["id"]).execute()
    cat = clean_str((res.data or [{}])[0].get("catatan"))
    cap = f"{pic_stamp} {get_waktu_jkt().strftime('%d/%m %H:%M')}"
    supabase.table(TBL_JADWAL_PENGIRIMAN).update({"catatan": _plot.sahkan_lisan(cat, cap)}).eq("id", row["id"]).execute()
    catat_log_mutasi(
        "APPROVAL QC (LISAN DISAHKAN)", "RQC", "0", clean_str(row.get("nama_produk")), clean_str(row.get("part_number")), "-", 0, 0, 0,
        keterangan=f"Verifikasi lisan {_plot.baca_lisan(cat).get('qc', '-')} disahkan {pic_stamp}",
        tujuan_kategori=f"APPROVE QC: {clean_str(row.get('target_penerima'))}", detail_sistem=clean_str(row.get("jadwal_kirim")),
        total_pcs=0, operator_name=pic_stamp)
    load_lisan_menunggu.clear()
    clear_cache_jadwal()


def tampilkan_tautan_cetak_coa(key_suffix: str = ""):
    """Tombol ke menu Laporan & COA (hanya aktif bila RQC dibuka lewat Aplikasi QC / qc_app.py)."""
    if st.session_state.get("_qc_app_shell") and hasattr(st, "page_link"):
        st.page_link("laporan_pengiriman.py", label="📄 Cetak COA (Laporan & COA)", use_container_width=True)


# Aturan sisi ambil (selaras wms_core): lorong 1 item -> DEPAN (FIFO); lorong campur -> sisi penghalang tersedikit
def tentukan_sisi_ambil(pallet_lorong: list, pallet_grup: list, terbalik: bool = False) -> dict:
    lorong = [(safe_int(p, 0), clean_str(pn).upper()) for p, pn in (pallet_lorong or []) if clean_str(pn)]
    grup = sorted(safe_int(p, 0) for p in (pallet_grup or []))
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
    else:
        ket = "Lorong Campur" if lorong_campur else "Terlama di belakang"
        label = f"BELAKANG ({ket})" if terhalang == 0 else f"BELAKANG — Terhalang {terhalang} Plt ({ket})"
    return {"sisi": sisi, "terhalang": terhalang, "lorong_campur": lorong_campur, "label": label}


@st.cache_data(ttl=30, show_spinner=False)
def daftar_hold_aktif_rqc() -> list:
    """Hold lot aktif (komplain / instruksi QC). Lot ini tidak ditawarkan untuk approval."""
    return _hold.muat_hold_aktif(supabase)


def agregasi_stok_bebas_per_lot(df_rak: pd.DataFrame, pn: str) -> list:
    """Mengelompokkan semua stok bebas di Kolom A-G per Lot Number secara Strict FIFO."""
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

    lorong_map = {
        key: list(zip(g_l['Pallet Ke'].tolist(), g_l['Part Number'].tolist()))
        for key, g_l in df_rak[df_rak['Part Number'] != ""].groupby(['Kolom', 'Baris'])
    }
    # Lorong bongkaran yang diisi dari depan: terlama di belakang
    lorong_terbalik = {
        key: _ambil.lorong_terbalik(list(zip(g_l['Pallet Ke'].tolist(), g_l['Lot Number'].tolist())))
        for key, g_l in df_rak[df_rak['Part Number'] != ""].groupby(['Kolom', 'Baris'])
    }

    isi_p, pcs_s = get_master_konversi(pn_clean)
    sat_lbl = get_satuan_kemasan(pn_clean)
    lot_records = []

    kunci_hold_rqc = _hold.kunci_hold(daftar_hold_aktif_rqc())
    for lot, grp_lot in sub.groupby('Lot Number', dropna=False):
        lot_clean = clean_str(lot) or "-"
        if _hold.lot_dihold(pn_clean, lot_clean, kunci_hold_rqc):
            continue  # lot HOLD tidak boleh di-approve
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
            info_sisi = tentukan_sisi_ambil(lorong_map.get((kol, bar), []), pallets, lorong_terbalik.get((kol, bar), False))
            terhalang = int(info_sisi['terhalang'])
            min_terhalang = min(min_terhalang, terhalang)

            qty_parts = []
            if u_loc > 0:
                qty_parts.append(f"{u_loc} Plt")
            if p_loc > 0:
                qty_parts.append(f"{p_loc} {sat_lbl}")
            if e_loc > 0:
                qty_parts.append(f"{e_loc} pcs")
            akses_tag = info_sisi['label']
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
            "Akses Lorong": "✅ Siap Ambil" if min_terhalang == 0 else f"⚠️ Terhalang {min_terhalang} Plt",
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
    Menghitung cakupan Order Kirim (sisa kebutuhan dari rak) dan status live customer
    (QC_APPROVED, QC_PARTIAL, QC_SHORTAGE, PLOTTED).
    """
    pn = clean_str(j_row.get("Part Number")).upper()
    tgt_p = safe_int(j_row.get("Qty_Pallet"), 0)
    tgt_d = safe_int(j_row.get("Qty_Pecahan"), 0)
    tgt_pcs = safe_int(j_row.get("Qty_Pcs"), 0)
    isi_p, pcs_s = get_master_konversi(pn)

    if isi_p > 0 and (tgt_p > 0 or tgt_d > 0):
        tgt_pcs = (tgt_p * isi_p) + (tgt_d * pcs_s)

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
        # 100% luar rak: approved hanya bila semua barang luar raknya sudah diputuskan QC (approve / skip)
        is_approved_enough = all(e["qc"] for e in _plot.baca_tag_luar_rak(j_row.get("Catatan")))
    elif tgt_pcs > 0 and isi_p > 0:
        is_approved_enough = app_pcs >= tgt_pcs
    else:
        is_approved_enough = (tgt_p + tgt_d) > 0 and app_p >= tgt_p and app_d >= tgt_d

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

    # Sisa space / all stok: qty jadwal hanya perkiraan -> stok kurang dari perkiraan bukan kekurangan
    mode_qty = _plot.baca_mode(j_row.get("Catatan"))
    if mode_qty and not zero_rack_needed:
        is_approved_enough = bool(app_lots) and app_pcs >= min(tgt_pcs, non_skip_pcs) if isi_p > 0 else bool(app_lots)
        is_shortage = False

    if is_approved_enough:
        status_live = "QC_APPROVED"
    elif is_shortage:
        status_live = "QC_SHORTAGE"
    elif len(app_lots) > 0:
        status_live = "QC_PARTIAL"
    else:
        status_live = "PLOTTED"

    return {
        "mode_qty": mode_qty,
        "target_p": tgt_p,
        "target_d": tgt_d,
        "target_pcs": tgt_pcs,
        "is_approved_enough": is_approved_enough,
        "is_shortage": is_shortage,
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


def hitung_kekurangan_total_item(target_pcs_list: list, approved_lots_list: list, lot_pool_map: dict) -> int:
    """
    Cek GABUNGAN untuk 1 item di 1 tanggal kirim: total kebutuhan semua customer vs total stok
    lot yang sudah di-approve (lot yang sama tidak dihitung dobel walau di-approve untuk banyak customer).
    Return kekurangan dalam Pcs (0 = cukup). Bila konversi Pcs tidak diketahui -> 0 (tidak dinilai).
    """
    tot_target = sum(safe_int(x, 0) for x in target_pcs_list)
    if tot_target <= 0:
        return 0
    lot_union = set()
    for lots in approved_lots_list:
        lot_union.update(lots or [])
    tot_approved = sum(safe_int(lot_pool_map[l]["Total Pcs"], 0) for l in lot_union if l in lot_pool_map)
    return max(0, tot_target - tot_approved)


def sinkronkan_approval_rak_banyak_lot(
    jk: str,
    pn: str,
    lot_list: list,
    all_jadwal_df: pd.DataFrame,
    snapshot_kolom_acc: dict = None
) -> dict:
    """
    Versi borongan sinkronkan_approval_rak_untuk_lot: label 'Approval QC' banyak lot diperbarui dengan
    1 kali baca stok rak item ini + 1 kali tulis per kelompok label (bukan 2 panggilan per lot).
    """
    if snapshot_kolom_acc is None:
        snapshot_kolom_acc = {}
    pn_clean = clean_str(pn).upper()
    lot_set = {clean_str(x) for x in lot_list if clean_str(x)}
    if not lot_set:
        return snapshot_kolom_acc

    label_lot = {}
    for lot_clean in lot_set:
        tags = []
        if not all_jadwal_df.empty:
            sub_j = all_jadwal_df[all_jadwal_df['Part Number'] == pn_clean]
            for _, jr in sub_j.iterrows():
                for ent in parse_json_list(jr.get('approved_lots')):
                    if clean_str(ent.get('lot_number')) == lot_clean:
                        tags.append(
                            f"{clean_str(jr.get('Jadwal Kirim'))}:{clean_str(jr.get('Target Penerima'))} "
                            f"[{clean_str(ent.get('pic')) or 'PIC QC'}]"
                        )
                        break
        label_lot[lot_clean] = ("RELEASED QC | " + ", ".join(dict.fromkeys(tags))) if tags else ""

    res = (
        supabase.table(TBL_STOK_RAK)
        .select("id,kolom,lot_number,approval_qc,jadwal_kirim,target_penerima")
        .eq("part_number", pn_clean)
        .in_("kolom", KOLOM_RACKING_AG)
        .limit(5000)
        .execute()
    )
    per_label = {}
    snap_list = snapshot_kolom_acc.setdefault("__label__", [])
    sudah_snap = {x["id"] for x in snap_list}
    for r in (res.data or []):
        lot_r = clean_str(r.get("lot_number")) or "-"
        if lot_r not in lot_set:
            continue
        if clean_str(r.get("jadwal_kirim")) or clean_str(r.get("target_penerima")):
            continue
        lbl_baru = label_lot[lot_r]
        if clean_str(r.get("approval_qc")) == lbl_baru:
            continue
        per_label.setdefault(lbl_baru, []).append(r["id"])
        if r["id"] not in sudah_snap:
            snap_list.append({"id": r["id"], "approval_qc": clean_str(r.get("approval_qc"))})
            sudah_snap.add(r["id"])

    for lbl_baru, ids in per_label.items():
        for i in range(0, len(ids), 200):
            supabase.table(TBL_STOK_RAK).update({"approval_qc": lbl_baru}).in_("id", ids[i:i + 200]).execute()
    return snapshot_kolom_acc



# ==========================================================
# APPROVAL BARANG LUAR RAK (jumlah yang boleh dimuat). Sisa yang tidak di-approve -> ditambahkan ke target rak.
# ==========================================================
def _kunci_tag_baru(catatan: str, tag_lama: str, tag_baru: str) -> str:
    return clean_str(catatan).replace(tag_lama, tag_baru, 1)


def luar_rak_sudah_dimuat(j_id, catatan: str, raw: str) -> bool:
    """True bila tag luar rak ini sudah tercatat KELUAR oleh Outbound (dan belum di-undo)."""
    urutan = [e["raw"] for e in _plot.baca_tag_luar_rak(catatan)]
    if raw not in urutan:
        return False
    ref = f"REF:J{j_id}-T{urutan.index(raw) + 1}"
    res = (supabase.table(TBL_LOG_MUTASI).select("detail_sistem")
           .eq("jenis_transaksi", "OUTBOUND PENGIRIMAN (LUAR RAK)")
           .like("detail_sistem", f"%{ref}%").limit(50).execute())
    return any(f"{ref} " in f"{clean_str(r.get('detail_sistem'))} " for r in (res.data or []))


def tambah_luar_rak_qc(j_id, qty: int, satuan: str, area: str, lot: str, pic: str):
    """
    QC menambahkan oke sortir yang tidak ada di jadwal (langsung approved).
    Qty pasti: target rak dikurangi sebanyak itu supaya total kiriman tetap sesuai order.
    Sisa space / all stok: target rak tidak berubah (mengikuti ruang truk / semua stok). Return (ok, pesan).
    """
    res = (supabase.table(TBL_JADWAL_PENGIRIMAN)
           .select("id,part_number,catatan,qty_pallet,qty_pecahan,qty_pcs,realisasi_pallet,realisasi_pecahan,status")
           .eq("id", j_id).execute())
    if not res.data:
        return False, "Jadwal tidak ditemukan."
    row = res.data[0]
    if clean_str(row.get("status")).upper() in ("COMPLETED", "CANCELLED", "BATAL"):
        return False, "Jadwal ini sudah selesai atau dibatalkan."
    qty = safe_int(qty, 0)
    if qty <= 0:
        return False, "Isi jumlahnya dulu."
    cat = clean_str(row.get("catatan"))
    isi_p, pcs_s = get_master_konversi(clean_str(row.get("part_number")).upper())
    upp = int(round(isi_p / pcs_s)) if isi_p > 0 and pcs_s > 0 else 0
    stempel = f"{pic} {get_waktu_jkt().strftime('%d/%m %H:%M')} (jadwal 0)"
    tag = _plot.buat_tag_luar_rak(qty, satuan, lot, area, stempel)
    payload = {"catatan": f"{cat} | {tag}" if cat else tag}
    pesan = ""
    if not _plot.baca_mode(cat):
        if upp <= 0:
            return False, "Isi per palet produk ini belum ada di master produk."
        tgt = safe_int(row.get("qty_pallet"), 0) * upp + safe_int(row.get("qty_pecahan"), 0)
        real = safe_int(row.get("realisasi_pallet"), 0) * upp + safe_int(row.get("realisasi_pecahan"), 0)
        if qty > tgt - real:
            p_s, d_s = divmod(max(0, tgt - real), upp)
            return False, f"Melebihi order. Sisa yang belum dikirim dari rak: {_plot.fmt_qty(p_s, d_s, satuan)}."
        payload["qty_pallet"], payload["qty_pecahan"] = divmod(tgt - qty, upp)
        payload["qty_pcs"] = max(0, safe_int(row.get("qty_pcs"), 0) - qty * pcs_s)
        if tgt - qty == 0 and all(e["qc"] for e in _plot.baca_tag_luar_rak(payload["catatan"])):
            payload["status"] = "QC_APPROVED"
        pesan = " Jatah rak dikurangi sebanyak itu."
    update_jadwal_pengiriman_fields(j_id, payload)
    load_jadwal_aktif.clear()
    tutup_undo_lama()
    return True, f"Oke sortir {qty} {satuan} ditambahkan." + pesan


def hapus_tambahan_luar_rak(row: dict, tag: dict, upp: int, pcs_s: int, mode_j: str):
    """Membatalkan oke sortir yang ditambahkan QC: jatah rak dikembalikan seperti semula."""
    cat = clean_str(row.get("catatan"))
    semua = _plot.baca_tag_luar_rak(cat)
    if semua and semua[-1]["raw"] == tag["raw"]:
        i = cat.rfind(tag["raw"])
        cat_baru = (cat[:i].rstrip(" |") + cat[i + len(tag["raw"]):]).strip(" |")
    else:  # bukan tag terakhir: nomor urut tag lain tidak boleh bergeser, cukup jadikan 0
        cat_baru = _kunci_tag_baru(cat, tag["raw"], _plot.buat_tag_luar_rak(0, tag["satuan"], tag["lot"], tag["area"], tag["qc"]))
    payload = {"catatan": cat_baru}
    if not mode_j and upp > 0:
        tgt = safe_int(row.get("qty_pallet"), 0) * upp + safe_int(row.get("qty_pecahan"), 0)
        payload["qty_pallet"], payload["qty_pecahan"] = divmod(tgt + tag["qty"], upp)
        payload["qty_pcs"] = safe_int(row.get("qty_pcs"), 0) + tag["qty"] * pcs_s
        if tgt == 0 and tag["qty"] > 0 and clean_str(row.get("status")).upper() == "QC_APPROVED":
            payload["status"] = "PLOTTED"
    update_jadwal_pengiriman_fields(row["id"], payload)
    load_jadwal_aktif.clear()
    tutup_undo_lama()
    return True, "Tambahan oke sortir dibatalkan."


def tutup_undo_lama():
    """Undo aksi sebelumnya ditutup: snapshot lamanya akan menimpa perubahan yang baru disimpan."""
    st.session_state.update({"undo_rak_dict": {}, "undo_jadwal_rows": [], "action_status": None})


def simpan_catatan_qc(ids: list, teks: str) -> int:
    n = 0
    for j_id in ids:
        res = supabase.table(TBL_JADWAL_PENGIRIMAN).select("id,catatan").eq("id", j_id).execute()
        if res.data:
            update_jadwal_pengiriman_fields(j_id, {"catatan": _plot.pasang_catatan_qc(clean_str(res.data[0].get("catatan")), teks)})
            n += 1
    load_jadwal_aktif.clear()
    tutup_undo_lama()
    return n


def render_catatan_qc(customer_rows: list):
    """Instruksi muat dari QC, tampil di layar Outbound dan di gambar APPROVED."""
    if not customer_rows:
        return
    pn = clean_str(customer_rows[0].get("Part Number")).upper()
    kf = f"{pn}_{customer_rows[0].get('id')}"
    ada = [(c.get("id"), clean_str(c.get("Target Penerima")), _plot.baca_catatan_qc(c.get("Catatan"))) for c in customer_rows]
    with st.expander("📝 Catatan QC untuk operator" + (f" ({sum(1 for x in ada if x[2])})" if any(x[2] for x in ada) else "")):
        for j_id, tp, isi in ada:
            if isi:
                c1, c2 = st.columns([3.2, 1])
                c1.markdown(f"**{tp}**: {isi}")
                if c2.button("Hapus", key=f"btn_hapus_catqc_{j_id}", use_container_width=True):
                    simpan_catatan_qc([j_id], "")
                    st.rerun()
        nama = {j_id: tp for j_id, tp, _ in ada}
        pilih = st.multiselect("Customer", list(nama), default=list(nama), format_func=lambda i: nama.get(i, "-"),
                               key=f"catqc_cust_{kf}")
        opsi = ([_plot.CATATAN_BOTOL] if _ak.is_luar_rak(pn) else []) + _plot.PILIHAN_CATATAN_QC
        cepat = mobile_pills_multi("Pilih", opsi, default=[], key=f"catqc_cepat_{kf}") or []
        lain = st.text_input("Catatan lain", key=f"catqc_teks_{kf}", max_chars=80)
        if st.button("Simpan Catatan", type="primary", use_container_width=True, key=f"btn_simpan_catqc_{kf}"):
            teks = ", ".join(list(cepat) + ([clean_str(lain)] if clean_str(lain) else []))
            if not teks or not pilih:
                st.error("Pilih customer dan isi catatannya dulu.")
            else:
                simpan_catatan_qc(pilih, teks)
                for k in ("catqc_cepat_", "catqc_teks_", "catqc_cust_"):
                    st.session_state.pop(f"{k}{kf}", None)
                st.toast("Catatan QC disimpan.", icon="📝")
                st.rerun()


def render_tambah_luar_rak(customer_rows: list, pic: str):
    """Form QC: ikutkan oke sortir yang tidak ada di jadwal."""
    if not customer_rows or _ak.is_luar_rak(clean_str(customer_rows[0].get("Part Number")).upper()):
        return  # botol sudah selalu dari area botol
    pn = clean_str(customer_rows[0].get("Part Number")).upper()
    isi_p, pcs_s = get_master_konversi(pn)
    upp = int(round(isi_p / pcs_s)) if isi_p > 0 and pcs_s > 0 else 0
    sat = clean_str(get_satuan_kemasan(pn)).lower() or "dus"
    opsi = {c.get("id"): clean_str(c.get("Target Penerima")) for c in customer_rows}
    kf = f"{pn}_{customer_rows[0].get('id')}"
    with st.expander("➕ Tambah oke sortir (tidak ada di jadwal)"):
        c1, c2 = st.columns(2)
        j_id = c1.selectbox("Customer", list(opsi), format_func=lambda i: opsi.get(i, "-"), key=f"tl_cust_{kf}")
        area = c2.selectbox("Area", [a for a in _plot.AREA_LUAR_RAK if a != "Area Botol"], key=f"tl_area_{kf}")
        c3, c4, c5 = st.columns(3)
        q_p = c3.number_input("Palet", min_value=0, value=0, step=1, key=f"tl_plt_{kf}", disabled=upp <= 0)
        q_d = c4.number_input(sat.title(), min_value=0, value=0, step=1, key=f"tl_dus_{kf}")
        lot = c5.text_input("No. Lot (boleh kosong)", key=f"tl_lot_{kf}")
        if st.button("Tambah & Approve", type="primary", use_container_width=True, key=f"btn_tambah_luar_{kf}"):
            lot_c = re.sub(r"[\s\[\]|]+", "", clean_str(lot)).upper()
            ok, msg = tambah_luar_rak_qc(j_id, int(q_p) * upp + int(q_d), sat, area, lot_c or "-", pic)
            (st.toast if ok else st.error)(msg)
            if ok:
                for k in ("tl_plt_", "tl_dus_", "tl_lot_"):
                    st.session_state.pop(f"{k}{kf}", None)
                st.rerun()


def terapkan_approval_luar_rak(j_id, tag_lama: dict, qty_approve: int, pic: str, batal: bool = False):
    """
    Approve (atau batalkan approval) 1 tag luar rak di jadwal j_id.
    Return (ok, pesan).
    """
    res = (supabase.table(TBL_JADWAL_PENGIRIMAN)
           .select("id,part_number,catatan,qty_pallet,qty_pecahan,qty_pcs,status").eq("id", j_id).execute())
    if not res.data:
        return False, "Jadwal tidak ditemukan."
    row = res.data[0]
    cat = clean_str(row.get("catatan"))
    if tag_lama["raw"] not in cat:
        return False, "Data jadwal baru saja berubah. Muat ulang halaman lalu ulangi."
    pn = clean_str(row.get("part_number")).upper()
    isi_p, pcs_s = get_master_konversi(pn)
    upp = int(round(isi_p / pcs_s)) if isi_p > 0 and pcs_s > 0 else 0
    qp, qd, qpcs = safe_int(row.get("qty_pallet"), 0), safe_int(row.get("qty_pecahan"), 0), safe_int(row.get("qty_pcs"), 0)
    tgt_lama = qp * upp + qd if upp > 0 else qd

    mode_j = _plot.baca_mode(cat)
    m_asal = re.search(r"\(jadwal\s*(\d+)\)", tag_lama.get("qc") or "")
    if batal:
        if luar_rak_sudah_dimuat(j_id, cat, tag_lama["raw"]):
            return False, "Barang ini sudah dimuat Outbound, approval tidak bisa dibatalkan."
        qty_asal = safe_int(m_asal.group(1), tag_lama["qty"]) if m_asal else tag_lama["qty"]
        if m_asal and qty_asal == 0:
            return hapus_tambahan_luar_rak(row, tag_lama, upp, pcs_s, mode_j)
        selisih = -max(0, qty_asal - tag_lama["qty"])    # kembalikan tambahan target rak
        tag_baru = _plot.buat_tag_luar_rak(qty_asal, tag_lama["satuan"], tag_lama["lot"], tag_lama["area"], "")
    else:
        qty_asal = tag_lama["qty"]
        q_ok = max(0, min(int(qty_approve), _plot.batas_unit(mode_j, qty_asal)))
        selisih = max(0, qty_asal - q_ok)                 # tambahan target rak
        stempel = f"{pic} {get_waktu_jkt().strftime('%d/%m %H:%M')}" + (f" (jadwal {qty_asal})" if q_ok != qty_asal else "")
        tag_baru = _plot.buat_tag_luar_rak(q_ok, tag_lama["satuan"], tag_lama["lot"], tag_lama["area"], stempel)

    if mode_j == _plot.MODE_ALL:
        selisih = 0                                       # all stok: rak memang dikirim semua, target tidak perlu berubah
    payload = {"catatan": _kunci_tag_baru(cat, tag_lama["raw"], tag_baru)}
    pesan_botol = ""
    if selisih and _ak.is_luar_rak(pn):
        pesan_botol = " Botol dimuat & dicatat sesuai jumlah yang di-approve (tidak dialihkan ke rak)."
    elif selisih and upp > 0:
        tgt_baru = max(0, tgt_lama + selisih)
        payload["qty_pallet"], payload["qty_pecahan"] = divmod(tgt_baru, upp)
        payload["qty_pcs"] = max(0, qpcs + selisih * pcs_s)
    tgt_akhir = (safe_int(payload.get("qty_pallet"), qp) * upp + safe_int(payload.get("qty_pecahan"), qd)) if upp > 0 else 0
    st_lama = clean_str(row.get("status")).upper()
    semua_luar_ok = all(
        e["qc"] for e in _plot.baca_tag_luar_rak(payload["catatan"])
    )
    if tgt_akhir == 0 and st_lama not in ("COMPLETED", "CANCELLED"):
        payload["status"] = "QC_APPROVED" if (semua_luar_ok and not batal) else "PLOTTED"
    elif tgt_lama == 0 and tgt_akhir > 0 and st_lama == "QC_APPROVED":
        payload["status"] = "PLOTTED"                     # target rak baru muncul -> perlu approval lot rak
    update_jadwal_pengiriman_fields(j_id, payload)
    load_jadwal_aktif.clear()
    tutup_undo_lama()
    if batal:
        return True, "Approval luar rak dibatalkan." + pesan_botol
    tambah = f" Sisa {selisih} {tag_lama['satuan']} ditambahkan ke target rak." if (selisih and not pesan_botol) else ""
    if q_ok <= 0:
        return True, "Luar rak di-skip, tidak ikut dikirim." + tambah
    return True, f"Luar rak di-approve {q_ok} {tag_lama['satuan']}." + tambah + pesan_botol


def ikutkan_sampel_ke_lot(customer_rows: list, pic: str):
    """
    Sak sampel mengikuti keputusan lotnya: lot di-approve -> sampel ikut dikirim; lot di-skip -> sampel ikut di-skip
    dan jumlahnya kembali ke target rak (diambil dari lot lain); lot netral -> sampel menunggu.
    """
    def _n(x):
        return re.sub(r"\s+", "", clean_str(x)).upper()

    for crow in customer_rows:
        j_id = crow.get("id")
        res = (supabase.table(TBL_JADWAL_PENGIRIMAN).select("id,catatan,approved_lots,skipped_lots").eq("id", j_id).execute())
        if not res.data:
            continue
        row = res.data[0]
        lots_ok = {_n(x.get("lot_number")) for x in parse_json_list(row.get("approved_lots"))}
        lots_skip = {_n(x.get("lot_number")) for x in parse_json_list(row.get("skipped_lots"))}
        for i, tag in enumerate(_plot.baca_tag_luar_rak(row.get("catatan"))):
            if not _plot.is_tag_sampel(tag):
                continue
            mau = "ok" if _n(tag["lot"]) in lots_ok else ("skip" if _n(tag["lot"]) in lots_skip else "")
            kini = "" if not tag["qc"] else ("skip" if _plot.is_skip_luar(tag) else "ok")
            if mau == kini:
                continue
            if kini:
                ok, _ = terapkan_approval_luar_rak(j_id, tag, tag["qty"], pic, batal=True)
                if not ok:
                    continue  # sudah dimuat Outbound
                baru = supabase.table(TBL_JADWAL_PENGIRIMAN).select("catatan").eq("id", j_id).execute()
                tag = _plot.baca_tag_luar_rak((baru.data or [{}])[0].get("catatan"))[i]
            if mau:
                terapkan_approval_luar_rak(j_id, tag, tag["qty"] if mau == "ok" else 0, pic)


def pilihan_catatan_botol(pn: str, kf: str) -> list:
    """Botol: 'muat di atas jam 14.00' sudah tercentang; catatan lain dicentang QC bila perlu."""
    if not _ak.is_luar_rak(pn):
        return []
    dipilih = []
    for i, teks in enumerate([_plot.CATATAN_BOTOL] + _plot.PILIHAN_CATATAN_QC):
        if st.checkbox(teks, value=(i == 0), key=f"cat_botol_{kf}_{i}"):
            dipilih.append(teks)
    return dipilih


def render_approval_luar_rak(customer_rows: list, pic: str):
    daftar = [(c, e) for c in customer_rows for e in _plot.baca_tag_luar_rak(c.get("Catatan"))]
    if not daftar:
        return
    with st.container(border=True):
        st.markdown("**📦 Approval Barang Luar Rak**")
        st.caption("Approve = ikut dikirim sesuai jumlah. Skip = tidak ikut dikirim. Kekurangannya otomatis diambil dari rak "
                   "(kecuali botol).")
        belum_putus = any(not e["qc"] for _, e in daftar)
        cat_botol = pilihan_catatan_botol(clean_str(customer_rows[0].get("Part Number")).upper(),
                                          str(customer_rows[0].get("id"))) if belum_putus else []
        for i_l, (c, e) in enumerate(daftar):
            kunci = f"{c.get('id')}_{i_l}"
            if _plot.is_tag_sampel(e):
                st.markdown(f"{_plot.tanda_qc_luar(e)} **{clean_str(c.get('Target Penerima'))}** · 🧪 Sampel lot **{e['lot']}**"
                            + (f": **{e['qty']} {e['satuan']}**" if e["qty"] else "") + " — mengikuti keputusan lotnya")
                continue
            mode_e = _plot.baca_mode(c.get("Catatan"))
            lbl = (f"**{clean_str(c.get('Target Penerima'))}** · {e['area'] or 'Luar rak'}: "
                   f"**{e['qty']} {e['satuan']}**"
                   + (f" · 🚚 {_plot.LABEL_MODE[mode_e]}, boleh approve lebih" if mode_e and not e["qc"] else ""))
            if e["qc"]:
                c1, c2 = st.columns([3.2, 1])
                c1.markdown(
                    f"🚫 **{clean_str(c.get('Target Penerima'))}** · {e['area'] or 'Luar rak'}: **SKIP** — {e['qc']}"
                    if _plot.is_skip_luar(e) else f"✅ {lbl} — approved {e['qc']}"
                )
                if c2.button("↩️ Batal", key=f"btn_batal_luar_{kunci}", use_container_width=True,
                             help="Batalkan approval (hanya bila barang belum dimuat)."):
                    ok, msg = terapkan_approval_luar_rak(c.get("id"), e, e["qty"], pic, batal=True)
                    (st.toast if ok else st.error)(msg)
                    if ok:
                        st.rerun()
            else:
                c1, c2, c3, c4 = st.columns([2.2, 1, 0.9, 0.9])
                c1.markdown(f"⏳ {lbl}")
                maks_q = _plot.batas_unit(_plot.baca_mode(c.get("Catatan")), int(e["qty"]))
                q = c2.number_input("Approve", min_value=0, max_value=maks_q, value=int(e["qty"]), step=1,
                                    key=f"num_luar_{kunci}", label_visibility="collapsed")
                klik_app = c3.button("Approve", key=f"btn_app_luar_{kunci}", type="primary", use_container_width=True)
                klik_skip = c4.button("Skip", key=f"btn_skip_luar_{kunci}", use_container_width=True,
                                      help="Barang luar rak ini tidak ikut dikirim.")
                if klik_app or klik_skip:
                    ok, msg = terapkan_approval_luar_rak(c.get("id"), e, 0 if klik_skip else int(q), pic)
                    (st.toast if ok else st.error)(msg)
                    if ok and klik_app and int(q) > 0 and cat_botol:
                        lama = [x.strip() for x in _plot.baca_catatan_qc(c.get("Catatan")).split(",") if x.strip()]
                        catatan_baru = ", ".join(dict.fromkeys(lama + [y.strip() for x in cat_botol for y in x.split(",")]))
                        simpan_catatan_qc([c.get("id")], catatan_baru)
                    if ok:
                        st.rerun()


# ==========================================================
# GAMBAR PLOT APPROVED QC (dibagikan QC ke operator sebagai acuan ambil)
# ==========================================================
def susun_blok_plot_approved(df_jadwal: pd.DataFrame, jk: str, df_rak: pd.DataFrame) -> list:
    sub = df_jadwal[(df_jadwal["Jadwal Kirim"] == jk)
                    & (~df_jadwal["Status"].str.upper().isin(["CANCELLED", "BATAL", "COMPLETED"]))].copy()
    if sub.empty:
        return []
    urut_cust = {}
    for _, r in sub.sort_values("id").iterrows():
        urut_cust.setdefault(clean_str(r["Target Penerima"]).upper(), len(urut_cust))
    sub["_u"] = sub["Target Penerima"].apply(lambda c: urut_cust.get(clean_str(c).upper(), 999))
    records = df_rak.to_dict("records") if not df_rak.empty else []
    kunci_hold = _hold.kunci_hold(daftar_hold_aktif_rqc())
    terpakai, warna_pn, blok = {}, {}, []
    for r in sorted(sub.sort_values(["_u", "id"]).to_dict("records"),
                    key=lambda x: bool(_plot.baca_mode(x.get("Catatan")))):  # jadwal pasti didahulukan
        pn = clean_str(r.get("Part Number")).upper()
        cust = clean_str(r.get("Target Penerima"))
        isi_p, pcs_s = get_master_konversi(pn)
        upp = int(round(isi_p / pcs_s)) if isi_p > 0 and pcs_s > 0 else 0
        sat = get_satuan_kemasan(pn)
        warna_pn.setdefault(pn, len(warna_pn))
        lots_ok = {clean_str(x.get("lot_number")) for x in parse_json_list(r.get("approved_lots")) if clean_str(x.get("lot_number"))}

        def _boleh(row, _pn=pn, _lots=lots_ok, _jk=jk, _c=cust):
            jk_s, tp_s = clean_str(row.get("Jadwal Kirim")), clean_str(row.get("Target Penerima"))
            if not ((jk_s == "" and tp_s == "") or (jk_s == _jk and tp_s == _c)):
                return False
            lot_r = clean_str(row.get("Lot Number"))
            return lot_r in _lots and not _hold.lot_dihold(_pn, lot_r, kunci_hold)

        luar = _plot.baca_tag_luar_rak(r.get("Catatan"))
        rows = []
        for e in luar:
            if _plot.is_tag_sampel(e) and _plot.is_skip_luar(e):
                continue
            if _plot.is_skip_luar(e):
                rows.append((e["area"] or "Luar Rak", f"TANPA {_plot.label_sumber_luar(e)}", "-", {"jenis": "luar"}))
            elif e["qc"]:
                rows.append((e["area"] or "Luar Rak", _plot.label_sumber_luar(e), _plot.fmt_qty(0, e["qty"], e["satuan"]),
                             {"jenis": "luar"}))
            else:
                rows.append((e["area"] or "Luar Rak", "TUNGGU VERIFIKASI QC", _plot.fmt_qty(0, e["qty"], e["satuan"]),
                             {"jenis": "luar"}))
        tgt_u = safe_int(r.get("Qty_Pallet"), 0) * upp + safe_int(r.get("Qty_Pecahan"), 0)
        real_u = safe_int(r.get("Realisasi_Pallet"), 0) * upp + safe_int(r.get("Realisasi_Pecahan"), 0)
        mode_b = _plot.baca_mode(r.get("Catatan"))
        butuh = max(0, _plot.batas_unit(mode_b, tgt_u) - real_u) if tgt_u > 0 else 0
        tutup = 0
        if butuh > 0 and lots_ok:
            for x in _plot.stok_rak_item(records, pn, upp, boleh=_boleh):
                if tutup >= butuh:
                    break
                sisa_x = x["unit"] - terpakai.get(x["uid"], 0)
                if sisa_x <= 0:
                    continue
                ambil = min(sisa_x, butuh - tutup)
                terpakai[x["uid"]] = terpakai.get(x["uid"], 0) + ambil
                tutup += ambil
                p_a, d_a = (divmod(ambil, upp) if upp > 0 else (0, ambil))
                rows.append((_plot.lokasi_lapangan(x["kolom"], x["baris"], x["sisi"]),
                             _plot.label_lot(x["lot"], x["catatan"], x["nama"]),
                             _plot.fmt_qty(p_a, d_a, sat), {"unit": ambil, "upp": upp, "sat": sat}))
        catatan = ""
        if mode_b and (lots_ok or tgt_u == 0):
            catatan = ("Sisa space: muat paling akhir, isi sampai truk penuh (qty = batas maksimal)"
                       if mode_b == _plot.MODE_SISA else "All stok: muat semua yang di-approve")
        elif butuh > tutup:
            kurang = max(0, tgt_u - real_u) if mode_b else butuh - tutup
            p_k, d_k = (divmod(kurang, upp) if upp > 0 else (0, kurang))
            # Masih ada lot rak yang belum diputuskan QC -> tunggu verifikasi; semua sudah diputuskan -> dari produksi fresh
            lots_putus = lots_ok | {clean_str(x.get("lot_number")) for x in parse_json_list(r.get("skipped_lots"))}
            belum_putus = _plot.stok_rak_item(records, pn, upp, boleh=lambda row: (
                clean_str(row.get("Jadwal Kirim")) == "" and clean_str(row.get("Target Penerima")) == ""
                and clean_str(row.get("Lot Number")) not in lots_putus
                and not _hold.lot_dihold(pn, row.get("Lot Number", ""), kunci_hold)))
            if belum_putus:
                catatan = f"TUNGGU VERIFIKASI QC ({cust}): {_plot.fmt_qty(p_k, d_k, sat)} belum di-approve"
            else:
                rows.append(("Produksi", "HASIL PRODUKSI", _plot.fmt_qty(p_k, d_k, sat),
                             {"jenis": "produksi", "unit": kurang, "upp": upp, "sat": sat}))
        order_pcs = safe_int(r.get("Qty_Pcs"), 0) + sum(e["qty"] for e in luar) * pcs_s
        nama = clean_str(r.get("Nama Produk")) or pn
        blok.append({
            "customer": cust.upper(), "qty": _plot.teks_order(order_pcs, mode_b),
            "kunci": (pn, mode_b, tuple(sorted(lots_ok))),  # lot approved berbeda antar customer -> blok terpisah
            "produk": nama.upper() + (f"  @{upp} {_plot.satuan_label(sat)}/P" if upp else ""),
            "warna_idx": warna_pn[pn], "baris": rows, "catatan": catatan,
            "catatan_qc": _plot.baca_catatan_qc(r.get("Catatan")),
            "pn": pn, "kategori": clean_str(r.get("Kategori")),
            "belum": catatan.startswith("TUNGGU VERIFIKASI") or any(b[1] == "TUNGGU VERIFIKASI QC" for b in rows),
        })
    return blok


def teks_belum_selesai_qc(blok: list) -> str:
    """'Preform (2 item), Cup Printing (1 item)' untuk item yang keputusannya belum lengkap; kosong bila sudah semua."""
    per_kat = {}
    for b in blok:
        if b["belum"]:
            per_kat.setdefault(b["kategori"].replace("All ", "") or "Lainnya", set()).add(b["pn"])
    return ", ".join(f"{k} ({len(v)} item)" for k, v in per_kat.items())


def render_plot_approved(df_jadwal: pd.DataFrame, df_rak: pd.DataFrame, daftar_tgl: list, pic: str):
    with st.expander("🖼️ Gambar Plot APPROVED QC (untuk dibagikan ke operator)", expanded=False):
        if not daftar_tgl:
            st.info("Belum ada jadwal aktif.")
            return
        jk = st.selectbox("Tanggal kirim", daftar_tgl, key="plot_app_tgl")
        st.caption("Dikirim ke grup oleh QC Delivery atau QC Outgoing, setelah semua item selesai.")
        blok = susun_blok_plot_approved(df_jadwal, jk, df_rak)
        belum = teks_belum_selesai_qc(blok)
        if belum:
            st.warning(f"⏳ **Belum selesai:** {belum}")
        elif blok:
            st.success("✅ Semua item sudah diputuskan QC. Gambar siap dikirim.")
        if st.button("🖼️ Buat Gambar APPROVED", type="primary", use_container_width=True, key="btn_plot_approved"):
            if not blok:
                st.session_state.pop("plot_approved_png", None)
                st.warning("Tidak ada jadwal aktif di tanggal ini.")
            else:
                st.session_state["plot_approved_png"] = (jk, _plot.gambar_plot_png(
                    blok, f"PLOT PENGAMBILAN — Kirim {jk}",
                    "Qty = jumlah yang diambil • BL = ambil dari belakang, tanpa BL = dari depan • Acuan: aplikasi Outbound",
                    f"{'BELUM LENGKAP' if belum else 'APPROVED QC'} • {pic} • {get_waktu_jkt().strftime('%d-%m-%Y %H:%M')} WIB",
                    (200, 90, 0) if belum else (0, 128, 0),
                ))
        hasil = st.session_state.get("plot_approved_png")
        if hasil and hasil[0] == jk:
            st.image(hasil[1], use_container_width=True)
            st.download_button("⬇️ Unduh Gambar (PNG)", data=hasil[1], file_name=f"Plot_Approved_QC_{jk}.png",
                               mime="image/png", use_container_width=True, key="dl_plot_approved")

def segarkan_baris_jadwal(customer_rows: list) -> list:
    """
    Membaca ulang approved_lots / skipped_lots / status langsung dari database sebelum diubah,
    agar approval dua orang dalam selang cache (60 dtk) tidak saling menimpa.
    """
    ids = [r.get("id") for r in customer_rows if r.get("id") is not None]
    if not ids:
        return customer_rows
    try:
        res = (
            supabase.table(TBL_JADWAL_PENGIRIMAN)
            .select("id,approved_lots,skipped_lots,status")
            .in_("id", ids)
            .execute()
        )
        segar = {r["id"]: r for r in (res.data or [])}
    except Exception:
        return customer_rows
    hasil = []
    for r in customer_rows:
        r2 = copy.deepcopy(r)
        f = segar.get(r.get("id"))
        if f:
            r2["approved_lots"] = parse_json_list(f.get("approved_lots"))
            r2["skipped_lots"] = parse_json_list(f.get("skipped_lots"))
            if clean_str(f.get("status")):
                r2["Status"] = clean_str(f.get("status"))
        hasil.append(r2)
    return hasil


def sinkronkan_approval_rak_untuk_lot(
    jk: str,
    pn: str,
    lot_number: str,
    all_jadwal_df: pd.DataFrame,
    snapshot_kolom_acc: dict = None
) -> dict:
    """
    Memperbarui label 'Approval QC' HANYA pada baris palet lot tsb (1 query baca + 1 query update),
    bukan membaca & menulis ulang seluruh kolom rak. Label ini sifatnya informasi; whitelist outbound
    tetap dari approved_lots di jadwal. updated_at sengaja TIDAK diubah agar tidak memicu
    'data diperbarui operator lain' di LTOut/LTOut2.
    Snapshot UNDO disimpan di snapshot_kolom_acc['__label__'] = [{id, approval_qc}, ...].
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

    res = (
        supabase.table(TBL_STOK_RAK)
        .select("id,kolom,lot_number,approval_qc,jadwal_kirim,target_penerima")
        .eq("part_number", pn_clean)
        .in_("kolom", KOLOM_RACKING_AG)
        .limit(5000)
        .execute()
    )
    ids_ubah = []
    snap_list = snapshot_kolom_acc.setdefault("__label__", [])
    sudah_snap = {x["id"] for x in snap_list}
    for r in (res.data or []):
        if (clean_str(r.get("lot_number")) or "-") != lot_clean:
            continue
        if clean_str(r.get("jadwal_kirim")) or clean_str(r.get("target_penerima")):
            continue
        if clean_str(r.get("approval_qc")) == new_qc_label:
            continue
        ids_ubah.append(r["id"])
        if r["id"] not in sudah_snap:
            snap_list.append({"id": r["id"], "approval_qc": clean_str(r.get("approval_qc"))})
            sudah_snap.add(r["id"])

    for i in range(0, len(ids_ubah), 200):
        supabase.table(TBL_STOK_RAK).update({"approval_qc": new_qc_label}).in_("id", ids_ubah[i:i + 200]).execute()

    return snapshot_kolom_acc


def pulihkan_snapshot_rak(rak_snap: dict):
    """UNDO: format baru (label per baris) dipulihkan per id; format lama (seluruh kolom) tetap didukung."""
    for kol_u, dat_u in (rak_snap or {}).items():
        if kol_u == "__label__":
            per_label = {}
            for ent in dat_u:
                per_label.setdefault(ent.get("approval_qc", ""), []).append(ent["id"])
            for lbl, ids in per_label.items():
                for i in range(0, len(ids), 200):
                    supabase.table(TBL_STOK_RAK).update({"approval_qc": lbl}).in_("id", ids[i:i + 200]).execute()
        else:
            save_kolom_to_supabase(kol_u, dat_u)


def clear_cache_jadwal():
    """Setelah approve/skip/reset: stok rak tidak berubah, cukup muat ulang jadwal (jauh lebih cepat)."""
    try:
        load_jadwal_aktif.clear()
    except Exception:
        pass


# ==========================================================
# SAMPLING QC (TERMASUK QTY ORDER CUSTOMER)
# ==========================================================
# QC mengambil 1-3 dus/sak dari palet lot yang di-approve, sebelum muat. Sampel itu tetap bagian
# dari order customer, jadi:
#   1) stok slot rak berkurang N dus/sak,
#   2) target tarikan RAK di jadwal customer berkurang N, dan sampel ditempel sebagai barang
#      LUAR RAK `[OKE SORTIR: N sak | Lot: X]` -> LTOut2 mewajibkannya ikut dimuat & mencatatnya
#      KELUAR saat truk berangkat (laporan & COA terhitung di hari muat, bukan hari sampling),
#   3) log KOREKSI "RELOKASI SAMPLING QC" (bukan pengiriman) untuk jejak audit.
def kirim_telegram_rqc(pesan_html: str):
    """Notifikasi ke grup gudang bila Secrets [telegram] tersedia di aplikasi ini (diam bila tidak)."""
    try:
        import urllib.parse
        import urllib.request
        cfg = st.secrets.get("telegram")
        if not cfg:
            return
        token = str(cfg.get("bot_token", "")).strip()
        ids = cfg.get("chat_id", "")
        ids = [str(x).strip() for x in ids] if isinstance(ids, (list, tuple)) else [x.strip() for x in str(ids).split(",")]
        thread_id = str(cfg.get("message_thread_id", "")).strip()
        for cid in [x for x in ids if x]:
            data = {"chat_id": cid, "text": pesan_html, "parse_mode": "HTML"}
            if thread_id.isdigit():
                data["message_thread_id"] = thread_id
            urllib.request.urlopen(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data=urllib.parse.urlencode(data).encode(), timeout=8,
            )
    except Exception:
        pass


def slot_sampling_tersedia(df_rak: pd.DataFrame, pn: str, lot: str) -> list:
    """Palet bebas (bukan campur) milik lot ini yang masih bisa diambil sampel, palet paling mudah dijangkau dulu."""
    pn_c, lot_c = clean_str(pn).upper(), clean_str(lot)
    if df_rak.empty:
        return []
    sub = df_rak[
        (df_rak['Part Number'] == pn_c) & (df_rak['Lot Number'].apply(clean_str) == lot_c) &
        (df_rak['Jadwal Kirim'] == "") & (df_rak['Target Penerima'] == "")
    ]
    isi_p, pcs_s = get_master_konversi(pn_c)
    u_per_p = int(round(isi_p / pcs_s)) if isi_p > 0 and pcs_s > 0 else 0
    if u_per_p <= 0:
        return []
    hasil = []
    for _, r in sub.iterrows():
        if parse_tag_campur_2_lot(r.get('Catatan', '')) or "+" in lot_c:
            continue
        du, dp, _ = parse_keterangan_stok(r.get('Keterangan', ''))
        unit = du * u_per_p + dp
        if unit < 2:
            continue
        kol, bar, plt = clean_str(r['Kolom']).upper(), safe_int(r['Baris']), safe_int(r['Pallet Ke'])
        lorong = df_rak[(df_rak['Kolom'] == kol) & (df_rak['Baris'] == bar) & (df_rak['Part Number'] != "")]
        akses = tentukan_sisi_ambil(list(zip(lorong['Pallet Ke'], lorong['Part Number'])), [plt],
                                    _ambil.lorong_terbalik(list(zip(lorong['Pallet Ke'], lorong['Lot Number']))))
        hasil.append({"kol": kol, "bar": bar, "plt": plt, "unit": unit, "akses": akses["label"],
                      "terhalang": int(akses["terhalang"])})
    hasil.sort(key=lambda x: (x["terhalang"], x["kol"], x["bar"], x["plt"]))
    return hasil


def terapkan_sampling_qc(jk: str, pn: str, nm_produk: str, crow: dict, lot: str, slot: dict,
                         n_unit: int, pic_stamp: str, no_bppb: str = ""):
    """Return (snapshot_rak, snapshot_jadwal) untuk tombol UNDO RQC."""
    pn_c = clean_str(pn).upper()
    lot_c = clean_str(lot)
    sat = get_satuan_kemasan(pn_c)
    isi_p, pcs_s = get_master_konversi(pn_c)
    u_per_p = int(round(isi_p / pcs_s)) if isi_p > 0 and pcs_s > 0 else 0
    n_unit = safe_int(n_unit, 0)
    if u_per_p <= 0 or n_unit <= 0:
        raise ValueError("Konversi kemasan item ini belum lengkap di Master_Produk.")

    # --- 1) Jadwal customer: cek dulu target rak masih cukup (dibaca langsung dari DB) ---
    j_id = crow.get("id")
    res_j = supabase.table(TBL_JADWAL_PENGIRIMAN).select("*").eq("id", j_id).limit(1).execute()
    if not res_j.data:
        raise ValueError("Jadwal customer tidak ditemukan.")
    rj = res_j.data[0]
    tgt_u = safe_int(rj.get("qty_pallet"), 0) * u_per_p + safe_int(rj.get("qty_pecahan"), 0)
    real_u = safe_int(rj.get("realisasi_pallet"), 0) * u_per_p + safe_int(rj.get("realisasi_pecahan"), 0)
    if tgt_u - real_u < n_unit:
        raise ValueError(f"Sisa target rak customer ini tinggal {max(0, tgt_u - real_u)} {sat}, lebih kecil dari sampel.")

    # --- 2) Rak: kurangi N dus/sak pada palet terpilih ---
    kol, bar, plt = slot["kol"], safe_int(slot["bar"]), safe_int(slot["plt"])
    recs = load_kolom_from_supabase(kol)
    ver = st.session_state['kolom_versions'].get(kol)
    backup = copy.deepcopy(recs)
    target = None
    for d in recs:
        if (safe_int(d.get('Baris')) == bar and safe_int(d.get('Pallet Ke')) == plt
                and clean_str(d.get('Part Number')).upper() == pn_c and clean_str(d.get('Lot Number')) == lot_c
                and not clean_str(d.get('Jadwal Kirim')) and not clean_str(d.get('Target Penerima'))):
            target = d
            break
    if target is None:
        raise ValueError(f"Palet {kol}-{bar} ke-{plt} lot {lot_c} sudah berubah. Refresh lalu ulangi.")
    du, dp, de = parse_keterangan_stok(target.get('Keterangan', ''))
    sisa_u = du * u_per_p + dp - n_unit
    if sisa_u < 1:
        raise ValueError("Palet ini terlalu sedikit isinya. Pilih palet lain.")
    bagian = [f"Pecahan: {sisa_u} {sat}"]
    if de > 0:
        bagian.append(f"Eceran: {de} pcs")
    target['Keterangan'] = " | ".join(bagian)
    save_kolom_to_supabase(kol, recs, expected_version=ver)

    # --- 3) Jadwal: target rak -N, sampel jadi barang luar rak wajib muat ---
    sisa_tgt = tgt_u - n_unit
    new_p, new_d = divmod(sisa_tgt, u_per_p)
    waktu = get_waktu_jkt().strftime("%d-%m %H:%M")
    ket_sampel = f"Sampel QC {n_unit} {sat.lower()} lot {lot_c} rak {kol}-{bar} ({pic_stamp}, {waktu})"
    if clean_str(no_bppb):
        ket_sampel += f" BPPB {clean_str(no_bppb)}"
    tag = _plot.buat_tag_luar_rak(n_unit, sat, lot_c, _plot.AREA_SAMPEL)
    cat_baru = f"{clean_str(rj.get('catatan'))} | {ket_sampel} | {tag}".strip(" |")
    update_jadwal_pengiriman_fields(j_id, {
        "qty_pallet": new_p,
        "qty_pecahan": new_d,
        "qty_pcs": new_p * isi_p + new_d * pcs_s,
        "catatan": cat_baru,
    })

    # --- 4) Log audit (KOREKSI, tidak terbaca sebagai pengiriman) + notifikasi gudang ---
    cust = clean_str(crow.get("Target Penerima"))
    catat_log_mutasi(
        "RELOKASI SAMPLING QC (RAK -> LUAR RAK)", kol, bar, nm_produk, pn_c, lot_c, 0, n_unit, 0,
        keterangan=f"Sampling QC {n_unit} {sat} untuk {cust} ({jk}) | Palet ke-{plt}",
        tujuan_kategori=f"OKE SORTIR: SAMPEL QC {cust} ({jk})",
        detail_sistem=ket_sampel, total_pcs=n_unit * pcs_s, operator_name=pic_stamp,
    )
    kirim_telegram_rqc(
        f"🧪 <b>SAMPLING QC</b>\n"
        f"{nm_produk} (<code>{pn_c}</code>)\n"
        f"Lot <code>{lot_c}</code> • Rak <b>{kol}-{bar}</b> palet ke-{plt}: <b>{n_unit} {sat}</b>\n"
        f"Untuk: <b>{cust}</b> ({jk}) — ikut dimuat, termasuk qty order\n"
        f"PIC: {pic_stamp}" + (f"\nBPPB: {clean_str(no_bppb)}" if clean_str(no_bppb) else "")
    )
    ikutkan_sampel_ke_lot([crow], pic_stamp)
    return {kol: backup}, [copy.deepcopy(crow)]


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
    cadangan: bool = False,
):
    lot_name = lot_obj["Lot Number"]
    target_set = set(target_customers)
    now_str = get_waktu_jkt().strftime("%Y-%m-%d %H:%M:%S")

    customer_rows = segarkan_baris_jadwal(customer_rows)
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
                "pic": pic_stamp,
                "waktu": now_str,
                "cadangan": bool(cadangan),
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
        ket_log = f"Approve Lot {lot_name}{' sebagai LOT CADANGAN' if cadangan else ''} untuk [{cust_joined}] ({jk})"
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
    ikutkan_sampel_ke_lot(customer_rows, pic_stamp)
    return snap_rak, snap_jadwal_sebelum


def _jadwal_tanggal_lain(df_j: pd.DataFrame, jk: str) -> list:
    """Jadwal tanggal lain yang masih terbuka, untuk tahu lot mana yang sudah disiapkan bagi customer lain."""
    hasil = []
    for _, r in df_j[df_j['Jadwal Kirim'] != jk].iterrows():
        tgl = pd.to_datetime(r['Jadwal Kirim'], format="%d-%m-%Y", errors="coerce")
        hasil.append({"id": r.get("id"), "pn": r['Part Number'], "cust": r['Target Penerima'], "tgl": tgl.date() if pd.notna(tgl) else None,
                      "status": r['Status'], "qty_p": r['Qty_Pallet'], "qty_d": r['Qty_Pecahan'], "real_p": r.get('Realisasi_Pallet', 0),
                      "real_d": r.get('Realisasi_Pecahan', 0), "approved": [clean_str(x.get("lot_number")) for x in parse_json_list(r.get("approved_lots"))]})
    return hasil


def rekomendasi_lot_urutan_ambil(df_rak: pd.DataFrame, pn: str, customer_rows: list, skip_lots: set, jadwal_lain: list = None) -> dict:
    """
    Lot yang AKAN diambil LTOut2 untuk menutup order semua customer item ini (aturan_ambil.py:
    blok produksi bersambung per lorong, FIFO). Return {"lots": [...urut ambil], "baris": [teks], "kurang": unit, "satuan"}.
    """
    pn_c = clean_str(pn).upper()
    isi_p, pcs_s = get_master_konversi(pn_c)
    upp = int(round(isi_p / pcs_s)) if isi_p > 0 and pcs_s > 0 else 0
    sat = get_satuan_kemasan(pn_c)
    kosong = {"lots": [], "baris": [], "kurang": 0, "satuan": sat, "berbagi": ""}
    if upp <= 0 or df_rak.empty:
        return kosong
    target_u, wajib_u = 0, 0
    for cr in customer_rows:
        t_u = safe_int(cr.get("Qty_Pallet"), 0) * upp + safe_int(cr.get("Qty_Pecahan"), 0)
        r_u = safe_int(cr.get("Realisasi_Pallet"), 0) * upp + safe_int(cr.get("Realisasi_Pecahan"), 0)
        mode_c = _plot.baca_mode(cr.get("Catatan"))
        # Sisa space: rekomendasi sampai 2x qty jadwal; all stok: semua lot
        target_u += max(0, _plot.batas_unit(mode_c, t_u) - r_u) if t_u > 0 else 0
        wajib_u += 0 if mode_c else max(0, t_u - r_u)
    if target_u <= 0:
        return kosong
    sub = df_rak[(df_rak['Part Number'] == pn_c) & (df_rak['Jadwal Kirim'] == "") & (df_rak['Target Penerima'] == "")]
    lorong_map = {
        key: list(zip(g_l['Pallet Ke'].tolist(), g_l['Part Number'].tolist()))
        for key, g_l in df_rak[df_rak['Part Number'] != ""].groupby(['Kolom', 'Baris'])
    }
    # Lorong bongkaran yang diisi dari depan: terlama di belakang
    lorong_terbalik = {
        key: _ambil.lorong_terbalik(list(zip(g_l['Pallet Ke'].tolist(), g_l['Lot Number'].tolist())))
        for key, g_l in df_rak[df_rak['Part Number'] != ""].groupby(['Kolom', 'Baris'])
    }
    baris = []
    kunci_hold_rek = _hold.kunci_hold(daftar_hold_aktif_rqc())
    for (kol, bar, lot), grp in sub.groupby(['Kolom', 'Baris', 'Lot Number']):
        lot_c = clean_str(lot) or "-"
        if lot_c in skip_lots or _hold.lot_dihold(pn_c, lot_c, kunci_hold_rek):
            continue  # lot HOLD tidak boleh diambil -> tidak dihitung sebagai stok rekomendasi
        p_tot, d_tot = 0, 0
        for _, r in grp.iterrows():
            du, dp, _ = parse_keterangan_stok(r.get('Keterangan', ''))
            p_tot += du
            d_tot += dp
        if p_tot <= 0 and d_tot <= 0:
            continue
        pallets = sorted(grp['Pallet Ke'].tolist())
        sisi = tentukan_sisi_ambil(lorong_map.get((kol, bar), []), pallets, lorong_terbalik.get((kol, bar), False))
        baris.append({
            "uid": f"{kol}-{int(bar)}|{lot_c}", "lokasi": f"{kol}-{int(bar)}",
            "posisi": pallets[0] if sisi["sisi"] == "DEPAN" else -pallets[-1],
            "terhalang": int(sisi["terhalang"]), "lot": lot_c, "tgl_sort": parse_lot_date(lot_c),
            "palet": p_tot, "pecahan": d_tot, "sisi": sisi["sisi"],
        })
    hasil = _ambil.alokasi_blok_produksi(baris, target_u, upp)
    # Lot yang sudah disiapkan untuk customer di tanggal lain tidak dipakai, kecuali stok lain tidak cukup
    berbagi = ""
    if jadwal_lain:
        stok_lot = {}
        for b in baris:
            stok_lot[b["lot"]] = stok_lot.get(b["lot"], 0) + b["palet"] * upp + b["pecahan"]
        dipesan, milik = _plot.lot_dipesan_lain(jadwal_lain, pn_c, upp, stok_lot, sejak=get_waktu_jkt().date() - timedelta(days=1))
        if dipesan:
            sisa_pesan, bebas = dict(dipesan), []
            for b in sorted(baris, key=lambda x: (hasil.get(x["uid"], {}).get("urutan_blok", 10 ** 6), x["posisi"])):
                u = b["palet"] * upp + b["pecahan"]
                tahan = min(u, sisa_pesan.get(b["lot"], 0))
                sisa_pesan[b["lot"]] = sisa_pesan.get(b["lot"], 0) - tahan
                if u - tahan > 0:
                    bebas.append({**b, "palet": (u - tahan) // upp, "pecahan": (u - tahan) % upp} if tahan else b)
            hasil_bebas = _ambil.alokasi_blok_produksi(bebas, target_u, upp) if bebas else {}
            if sum(h["ambil_p"] * upp + h["ambil_d"] for h in hasil_bebas.values()) >= wajib_u and (hasil_bebas or not wajib_u):
                baris, hasil = bebas, hasil_bebas
            else:
                dipakai = {uid.split("|", 1)[1] for uid in hasil} & set(dipesan)
                berbagi = "; ".join(f"{l} (juga untuk {', '.join(milik[l])})" for l in sorted(dipakai))
    # Di dalam lorong: urut posisi palet dari sisi ambil (bukan abjad lot), sama dengan urutan di Outbound
    info = {b["uid"]: b for b in baris}
    diambil = sorted(
        ((h["urutan_blok"], uid, h) for uid, h in hasil.items()),
        key=lambda x: (x[0], info[x[1]]["posisi"]),
    )
    lots, per_lorong, sisi_lorong = [], {}, {}
    for _, uid, h in diambil:
        lok, lot_c = uid.split("|", 1)
        if lot_c not in lots:
            lots.append(lot_c)
        q = " + ".join(([f"{h['ambil_p']}P"] if h["ambil_p"] else []) + ([f"{h['ambil_d']} {sat}"] if h["ambil_d"] else []))
        sisi_lorong.setdefault(lok, info[uid]["sisi"])  # 1 lorong = 1 sisi, mengikuti lot yang pertama diambil
        per_lorong.setdefault((h["urutan_lorong"], lok), []).append(f"{lot_c} ({q})")
    teks = [f"{no}. Rak {lok}, ambil dari **{sisi_lorong[lok]}**: " + ", ".join(isi) for (no, lok), isi in sorted(per_lorong.items())]
    total_ambil = sum(h["ambil_p"] * upp + h["ambil_d"] for h in hasil.values())
    return {"lots": lots, "baris": teks, "kurang": max(0, wajib_u - total_ambil), "satuan": sat, "berbagi": berbagi}


def terapkan_approve_semua_lot(
    jk: str,
    pn: str,
    nm_produk: str,
    lots: list,
    customer_rows: list,
    pic_stamp: str,
    df_jadwal_semua: pd.DataFrame,
    all_lot_fifo: list,
    lot_pool_map: dict,
    label_aksi: str = "Approve semua lot",
):
    """
    Approve SEKALIGUS semua lot bebas untuk semua customer item ini pada jadwal ini.
    Lot yang sudah di-SKIP oleh customer tertentu tidak disentuh untuk customer tsb.
    Return (snap_rak, snap_jadwal, jumlah_lot_baru).
    """
    now_str = get_waktu_jkt().strftime("%Y-%m-%d %H:%M:%S")
    customer_rows = segarkan_baris_jadwal(customer_rows)
    snap_jadwal_sebelum = [copy.deepcopy(r) for r in customer_rows]
    df_jadwal_sim = df_jadwal_semua.copy()
    lot_tersentuh = set()

    for crow in customer_rows:
        j_id = crow.get("id")
        app_list = parse_json_list(crow.get("approved_lots"))
        skip_list = parse_json_list(crow.get("skipped_lots"))
        sudah = {clean_str(x.get("lot_number")) for x in app_list} | {clean_str(x.get("lot_number")) for x in skip_list}
        tambah = 0
        for lo in lots:
            ln = clean_str(lo["Lot Number"])
            if ln in sudah:
                continue
            app_list.append({
                "lot_number": ln,
                "lokasi": lo["Lokasi Detail"],
                "stok_palet": lo["Stok Palet"],
                "stok_pecahan": lo["Stok Pecahan"],
                "total_pcs": lo["Total Pcs"],
                "pic": pic_stamp,
                "waktu": now_str,
                "cadangan": False,
            })
            lot_tersentuh.add(ln)
            tambah += 1
        if tambah == 0:
            continue
        crow_updated = copy.deepcopy(crow)
        crow_updated["approved_lots"] = app_list
        cov = hitung_cakupan_customer(crow_updated, lot_pool_map, all_lot_fifo)
        update_jadwal_pengiriman_fields(j_id, {"status": cov["status_live"], "approved_lots": app_list})
        mask_sim = df_jadwal_sim['id'] == j_id
        for idx_s in df_jadwal_sim[mask_sim].index:
            df_jadwal_sim.at[idx_s, 'approved_lots'] = app_list
            df_jadwal_sim.at[idx_s, 'Status'] = cov["status_live"]

    snap_rak = {}
    snap_rak = sinkronkan_approval_rak_banyak_lot(jk, pn, sorted(lot_tersentuh), df_jadwal_sim, snap_rak)

    if lot_tersentuh:
        cust_joined = ", ".join(clean_str(r.get("Target Penerima")) for r in customer_rows)
        catat_log_mutasi(
            "APPROVAL QC (SEMUA LOT)", "RQC", "0", nm_produk, pn, f"{len(lot_tersentuh)} lot",
            0, 0, 0,
            keterangan=f"{label_aksi} ({', '.join(sorted(lot_tersentuh))}) untuk [{cust_joined}] ({jk})",
            tujuan_kategori=f"APPROVE QC: {cust_joined}",
            detail_sistem="Approve Semua Lot (lot yang di-skip customer tidak disentuh)",
            total_pcs=0,
            operator_name=pic_stamp,
        )
        ikutkan_sampel_ke_lot(customer_rows, pic_stamp)
    return snap_rak, snap_jadwal_sebelum, len(lot_tersentuh)


def terapkan_reset_semua_lot(
    jk: str,
    pn: str,
    nm_produk: str,
    customer_rows: list,
    pic_stamp: str,
    df_jadwal_semua: pd.DataFrame,
    all_lot_fifo: list,
    lot_pool_map: dict,
):
    """Mengembalikan SEMUA lot item ini (approve & skip) ke status netral untuk semua customer jadwal ini."""
    customer_rows = segarkan_baris_jadwal(customer_rows)
    snap_jadwal_sebelum = [copy.deepcopy(r) for r in customer_rows]
    df_jadwal_sim = df_jadwal_semua.copy()
    lot_tersentuh = set()
    for crow in customer_rows:
        app_list = parse_json_list(crow.get("approved_lots"))
        skip_list = parse_json_list(crow.get("skipped_lots"))
        if not app_list and not skip_list:
            continue
        lot_tersentuh.update(clean_str(x.get("lot_number")) for x in app_list + skip_list)
        crow_updated = copy.deepcopy(crow)
        crow_updated["approved_lots"] = []
        crow_updated["skipped_lots"] = []
        cov = hitung_cakupan_customer(crow_updated, lot_pool_map, all_lot_fifo)
        update_jadwal_pengiriman_fields(crow.get("id"), {
            "status": cov["status_live"], "approved_lots": [], "skipped_lots": [],
        })
        for idx_s in df_jadwal_sim[df_jadwal_sim['id'] == crow.get("id")].index:
            df_jadwal_sim.at[idx_s, 'approved_lots'] = []
            df_jadwal_sim.at[idx_s, 'skipped_lots'] = []
            df_jadwal_sim.at[idx_s, 'Status'] = cov["status_live"]

    snap_rak = {}
    snap_rak = sinkronkan_approval_rak_banyak_lot(jk, pn, sorted(x for x in lot_tersentuh if x), df_jadwal_sim, snap_rak)

    if lot_tersentuh:
        cust_joined = ", ".join(clean_str(r.get("Target Penerima")) for r in customer_rows)
        catat_log_mutasi(
            "RESET STATUS LOT QC (SEMUA)", "RQC", "0", nm_produk, pn, f"{len(lot_tersentuh)} lot",
            0, 0, 0,
            keterangan=f"Reset semua status lot ({', '.join(sorted(lot_tersentuh))}) untuk [{cust_joined}] ({jk})",
            tujuan_kategori=f"RESET QC: {cust_joined}",
            detail_sistem="Semua approve & skip item ini dikembalikan netral",
            total_pcs=0,
            operator_name=pic_stamp,
        )
        ikutkan_sampel_ke_lot(customer_rows, pic_stamp)
    return snap_rak, snap_jadwal_sebelum, len(lot_tersentuh)


# ==========================================================
# 6. GERBANG LOGIN 3 PIC RQC (PIN 4 DIGIT DARI TOML STREAMLIT)
# ==========================================================
ROLES_CONFIG = get_rqc_roles_config()

if not st.session_state.get('rqc_authenticated', False):
    st.markdown("<h2 style='margin-top:0; padding-top:0.2rem;'>🛡️ RQC — Release QC</h2>", unsafe_allow_html=True)
    # Peran di luar form supaya kolom nama langsung muncul begitu QC Delivery / QC Outgoing dipilih
    role_keys = list(ROLES_CONFIG.keys())
    pilih_role_key = st.selectbox(
        "Peran:",
        options=role_keys,
        format_func=lambda k: f"{ROLES_CONFIG[k]['label']} ({ROLES_CONFIG[k]['badge']})",
        key="login_rqc_role_sel"
    )
    wajib_nama = bool(ROLES_CONFIG[pilih_role_key].get("wajib_nama"))

    with st.form("form_rqc_login", border=True, clear_on_submit=False):
        nama_input = ""
        if wajib_nama:
            nama_input = st.text_input("Nama Anda:", placeholder="mis. Rina", max_chars=30, key="login_rqc_nama")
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
        # Hanya huruf, spasi, titik, petik, strip: karakter seperti | ] , merusak format cap QC di jadwal & rak
        nama_clean = " ".join(re.sub(r"[^A-Za-zÀ-ÿ .'\-]", " ", str(nama_input or "")).split()).title()
        expected_pin = ROLES_CONFIG[pilih_role_key]["pin"]
        if wajib_nama and len(re.sub(r"[^A-Za-zÀ-ÿ]", "", nama_clean)) < 3:
            st.error("❌ Isi nama Anda, minimal 3 huruf.")
        elif len(pin_clean) != 4 or not pin_clean.isdigit():
            st.error("❌ PIN harus 4 digit angka.")
        elif hmac.compare_digest(pin_clean, expected_pin):
            role_obj = ROLES_CONFIG[pilih_role_key]
            st.session_state['rqc_authenticated'] = True
            st.session_state['rqc_role_key'] = pilih_role_key
            st.session_state['rqc_role_label'] = role_obj['label']
            st.session_state['rqc_nama'] = nama_clean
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
nama_login = clean_str(st.session_state.get('rqc_nama'))
pic_audit_stamp = f"{nama_login} ({active_role_info['label']})" if nama_login else active_role_info['label']

st.markdown(
    f"<h3 style='margin-top:0; padding-top:0.2rem;'>🛡️ Release QC <span class='rqc-badge bg-blue'>{active_role_info['badge']}</span></h3>",
    unsafe_allow_html=True,
)
st.caption(f"Login: **{pic_audit_stamp}**")
if active_role_key == "admin_qc" and st.session_state.get("_lat_prev"):
    _lp = st.session_state["_lat_prev"]
    _tot = max(_lp["akhir"] - _lp["mulai"], _lp["db"])
    st.caption(
        f"⏱️ Proses sebelumnya: **{_tot:.1f} dtk** · {_lp['n']} panggilan database "
        f"({_lp['db']:.1f} dtk, rata-rata {(_lp['db'] / _lp['n'] if _lp['n'] else 0) * 1000:.0f} ms) · "
        f"hitungan di aplikasi ±{max(0.0, _tot - _lp['db']):.1f} dtk"
    )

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
    st.toast(f"Berhasil: {st.session_state['action_msg'].split('  ')[0].replace('**', '')}", icon="✅")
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
                    pesan_batal = st.session_state['action_msg'].replace('**', '').replace('`', '').replace('  \n', ' | ')

                    pulihkan_snapshot_rak(rak_snap)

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
# 7B. ANTREAN APPROVAL QC SUSULAN — SISIPAN HASIL PRODUKSI
# ==========================================================
sisipan_menunggu, err_sisipan_tbl = load_sisipan_menunggu_qc()
# PIC hanya melihat & meng-approve sisipan produk kategorinya (sama dengan jadwal)
sisipan_menunggu = [
    r_sp for r_sp in sisipan_menunggu
    if klasifikasi_kategori_palet(r_sp.get("part_number"), r_sp.get("nama_produk")) in allowed_categories
]
if sisipan_menunggu:
    with st.container(border=True):
        st.markdown(
            f"**🏭 Sisipan Hasil Produksi Menunggu QC** "
            f"<span class='rqc-badge bg-yellow'>⏳ {len(sisipan_menunggu)} lot</span>",
            unsafe_allow_html=True,
        )
        st.caption(
            "Barang fresh yang sudah dimuat operator untuk menutup kekurangan jadwal. "
            "COA lot ini terkunci sampai di-approve."
        )
        for r_sp in sisipan_menunggu:
            jam_sp = clean_str(r_sp.get("created_at"))
            try:
                jam_sp = (
                    datetime.fromisoformat(jam_sp.replace("Z", "+00:00")) + timedelta(hours=7)
                ).strftime("%d-%m-%Y %H:%M")
            except Exception:
                jam_sp = jam_sp[:16]
            sat_sp = clean_str(r_sp.get("satuan")) or "dus"
            c_sp_a, c_sp_b = st.columns([3, 1])
            with c_sp_a:
                st.markdown(
                    f"**{clean_str(r_sp.get('nama_produk'))}** `{clean_str(r_sp.get('part_number'))}` — "
                    f"Lot **`{clean_str(r_sp.get('lot_number'))}`** • "
                    f"**{safe_int(r_sp.get('qty_pallet'))}P {safe_int(r_sp.get('qty_pecahan'))} {sat_sp}** "
                    f"({safe_int(r_sp.get('total_pcs')):,} pcs)  \n"
                    f"🏢 {clean_str(r_sp.get('target_penerima'))} • 📅 {clean_str(r_sp.get('jadwal_kirim'))} • "
                    f"🚚 dimuat {jam_sp} oleh {clean_str(r_sp.get('operator'))}"
                )
            with c_sp_b:
                if st.button("✅ Approve", key=f"btn_app_sp_{r_sp.get('id')}", use_container_width=True):
                    n_app = approve_sisipan_produksi([r_sp], pic_audit_stamp)
                    load_sisipan_menunggu_qc.clear()
                    st.toast(f"Lot {clean_str(r_sp.get('lot_number'))} di-approve (susulan).", icon="✅")
                    st.rerun()
        if len(sisipan_menunggu) > 1:
            if st.button(
                f"✅ Approve Semua ({len(sisipan_menunggu)} lot)",
                type="primary",
                use_container_width=True,
                key="btn_app_sp_all",
            ):
                n_app = approve_sisipan_produksi(sisipan_menunggu, pic_audit_stamp)
                load_sisipan_menunggu_qc.clear()
                st.toast(f"{n_app} lot sisipan produksi di-approve (susulan).", icon="✅")
                st.rerun()
        tampilkan_tautan_cetak_coa("sisipan")

# ==========================================================
# 7C. VERIFIKASI LISAN YANG BELUM DISAHKAN (order tambahan, dicatat operator Outbound)
# ==========================================================
lisan_menunggu = [
    r_l for r_l in load_lisan_menunggu()
    if klasifikasi_kategori_palet(r_l.get("part_number"), r_l.get("nama_produk")) in allowed_categories
]
if lisan_menunggu:
    with st.container(border=True):
        st.markdown(f"**🗣️ Diperiksa langsung, belum disahkan** <span class='rqc-badge bg-yellow'>⏳ {len(lisan_menunggu)}</span>", unsafe_allow_html=True)
        st.caption("Operator mencatat QC sudah memeriksa di lapangan. COA terkunci sampai disahkan. Bila tidak benar, jangan disahkan dan hubungi operatornya.")
        for r_l in lisan_menunggu:
            info_l = _plot.baca_lisan(r_l.get("catatan"))
            lot_l = ", ".join(clean_str(x.get("lot_number")) for x in parse_json_list(r_l.get("approved_lots"))) or "-"
            c_l1, c_l2 = st.columns([3, 1])
            c_l1.markdown(
                f"**{clean_str(r_l.get('target_penerima'))}** · {clean_str(r_l.get('jadwal_kirim'))}  \n{clean_str(r_l.get('nama_produk'))} · lot `{lot_l}`  \n"
                f"QC: **{info_l.get('qc', '-')}** · {info_l.get('oleh', '')} · {info_l.get('waktu', '')}")
            if c_l2.button("✅ Sahkan", key=f"btn_sah_lisan_{r_l.get('id')}", use_container_width=True):
                sahkan_lisan_rqc(r_l, pic_audit_stamp)
                st.toast("Disahkan, COA sudah bisa dibuat.", icon="✅")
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

    render_plot_approved(df_jadwal_all, df_rak_all, daftar_tgl, pic_audit_stamp)

    pilih_tgl_filter = st.selectbox(
        "📅 Tanggal Jadwal Kirim:",
        options=["Semua Tanggal Aktif"] + daftar_tgl,
        index=(daftar_tgl.index(get_waktu_jkt().strftime('%d-%m-%Y')) + 1) if get_waktu_jkt().strftime('%d-%m-%Y') in daftar_tgl else 1,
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
            "Target_Pasti": 0 if cov_v["mode_qty"] else cov_v["target_pcs"],
            "Approved_P": cov_v["approved_p"],
            "Approved_D": cov_v["approved_d"],
            "Approved_Pcs": cov_v["approved_pcs"],
            "Approved_Lots": ", ".join(cov_v["approved_lot_names"]) if cov_v["approved_lot_names"] else "-",
            "Approved_Lot_List": list(cov_v["approved_lot_names"]),
            "Status_Live": cov_v["status_live"],
        })

    df_cust_stat = pd.DataFrame(cust_status_rows)

    # Cek GABUNGAN: lot yang sama di-approve untuk beberapa customer tidak boleh dihitung dobel
    kurang_total_map = {}
    for (jk_g, pn_g), g_g in df_cust_stat.groupby(['Jadwal Kirim', 'Part Number'], sort=False):
        if len(g_g) < 2:
            continue
        _, lot_map_g = lot_cache_by_pn[pn_g]
        kurang_g = hitung_kekurangan_total_item(
            g_g['Target_Pasti'].tolist(), g_g['Approved_Lot_List'].tolist(), lot_map_g
        )
        if kurang_g > 0:
            kurang_total_map[(jk_g, pn_g)] = kurang_g
            idx_turun = g_g.index[g_g['Status_Live'] == 'QC_APPROVED']
            df_cust_stat.loc[idx_turun, 'Status_Live'] = 'QC_PARTIAL'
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
                f"**{nm_card}** `{pn_card}`   {badge_html}",
                unsafe_allow_html=True
            )
            st.caption(
                f"📅 **{jk_card}** • Order Kirim: **{format_qty_ringkas(sum_tgt_p, sum_tgt_d, sat_card, sum_tgt_pcs)}** • "
                f"Stok Bebas Rak: **{format_qty_ringkas(free_rak_p, free_rak_d, sat_card, free_rak_pcs)}**"
            )
            if (jk_card, pn_card) in kurang_total_map:
                st.warning(
                    f"⚠️ Lot yang di-approve dipakai bersama beberapa customer dan **totalnya belum cukup** "
                    f"(kurang **{kurang_total_map[(jk_card, pn_card)]:,} pcs**). Approve lot berikutnya."
                )

            cust_lines_html = []
            for _, r in grp_i.iterrows():
                st_lbl, _, row_cls = format_status_ui(r['Status_Live'])
                sortir_tags = extract_oke_sortir_tags(r['Catatan'])
                sortir_html = ""
                if sortir_tags:
                    sortir_html = f"<br><span class='rqc-sortir-tag'>📦 Luar Rak / Sampel QC (wajib muat): {' • '.join(sortir_tags)}</span>"
                lot_info = f" • Lot: <code>{r['Approved_Lots']}</code>" if r['Approved_Lots'] != "-" else ""
                cust_lines_html.append(
                    f"<div class='rqc-cust-row {row_cls}'>"
                    f"<strong>{r['Target Penerima']}</strong> — {st_lbl}<br>"
                    f"Order Kirim: <strong>{format_qty_ringkas(r['Target_P'], r['Target_D'], sat_card, r['Target_Pcs'])}</strong>{badge_mode_qty(r['Catatan'])}{lot_info}"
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
# SLIDE 2: PEMERIKSAAN LOT STRICT FIFO & VENN CUSTOMER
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
    hold_item_rqc = [h for h in daftar_hold_aktif_rqc() if clean_str(h.get("part_number")).upper() == clean_str(sel_pn).upper()]
    if hold_item_rqc:
        st.error(
            "🛑 **Lot HOLD (tidak ditampilkan & tidak bisa di-approve):** "
            + "; ".join(f"`{clean_str(h.get('lot_number'))}` — {clean_str(h.get('alasan'))}" for h in hold_item_rqc)
        )

    customer_rows = [r.to_dict() for _, r in df_item_customers.iterrows()]
    all_customer_names = [clean_str(r["Target Penerima"]) for r in customer_rows]
    cust_row_by_name = {clean_str(r["Target Penerima"]): r for r in customer_rows}

    # ----------------------------------------------------------
    # BAGIAN A: RINGKASAN ORDER KIRIM PER CUSTOMER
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
            app_lots_txt = ", ".join(cov_c["approved_lot_names"]) if cov_c["approved_lot_names"] else "-"
            skip_lots_txt = ", ".join(sorted(cov_c["skipped_lot_names"])) if cov_c["skipped_lot_names"] else ""

            sortir_tags = extract_oke_sortir_tags(crow.get("Catatan"))
            sortir_badge = f"<br><span class='rqc-sortir-tag'>📦 Luar Rak / Sampel QC (wajib muat): {' • '.join(sortir_tags)}</span>" if sortir_tags else ""
            skip_line = f"<br>Skip Lot: <code>{skip_lots_txt}</code>" if skip_lots_txt else ""

            cust_cards_html.append(
                f"<div class='rqc-cust-row {row_cls}'>"
                f"<strong>{tp_c}</strong> • {st_lbl}<br>"
                f"Order Kirim: <strong>{format_qty_ringkas(cov_c['target_p'], cov_c['target_d'], sat_item, cov_c['target_pcs'])}</strong>{badge_mode_qty(crow.get('Catatan'))}<br>"
                f"Lot Approved: <code>{app_lots_txt}</code> ({format_qty_ringkas(cov_c['approved_p'], cov_c['approved_d'], sat_item, cov_c['approved_pcs'])})"
                f"{skip_line}{sortir_badge}"
                f"</div>"
            )
        st.markdown("".join(cust_cards_html), unsafe_allow_html=True)

    render_approval_luar_rak(customer_rows, pic_audit_stamp)
    render_tambah_luar_rak(customer_rows, pic_audit_stamp)
    render_catatan_qc(customer_rows)

    # Cek GABUNGAN semua customer item ini (lot yang sama tidak dihitung dobel)
    kurang_total_item = hitung_kekurangan_total_item(
        [0 if cv["mode_qty"] else cv["target_pcs"] for cv in cust_cov_map.values()],
        [cv["approved_lot_names"] for cv in cust_cov_map.values()],
        lot_pool_map,
    ) if len(cust_cov_map) > 1 else 0
    if kurang_total_item > 0:
        st.warning(
            f"⚠️ **Approval gabungan belum cukup.** Setiap customer tampak tercukupi, tetapi lot yang sama dipakai "
            f"bersama sehingga total stok approved masih **kurang {kurang_total_item:,} pcs** untuk semua customer. "
            "Approve lot berikutnya (urutan FIFO di bawah) untuk customer yang membutuhkan."
        )

    # ----------------------------------------------------------
    # 🎯 APPROVE SESUAI URUTAN AMBIL (aturan yang sama dengan LTOut2)
    # ----------------------------------------------------------
    skip_semua = set()
    for tp_s in all_customer_names:
        skip_semua |= set(cust_cov_map[tp_s]["skipped_lot_names"])
    rek = rekomendasi_lot_urutan_ambil(df_rak_all, sel_pn, customer_rows, skip_semua, _jadwal_tanggal_lain(df_jadwal_all, sel_jk))
    if rek["lots"]:
        rek_lot_obj = [lot_pool_map[ln] for ln in rek["lots"] if ln in lot_pool_map]
        rek_belum = [
            lo for lo in rek_lot_obj
            if any(
                lo["Lot Number"] not in cust_cov_map[tp]["approved_lot_names"]
                and lo["Lot Number"] not in cust_cov_map[tp]["skipped_lot_names"]
                for tp in all_customer_names
            )
        ]
        with st.container(border=True):
            st.markdown("**🎯 Approve Sesuai Urutan Ambil** — lot yang akan diambil operator Outbound")
            st.caption(
                "Per lorong, dihabiskan satu periode produksi yang bersambung (shift 1-2-3, boleh lintas hari). "
                "Bila lot di lorong melompat ke mass production berikutnya, pindah ke rak dengan lot tertua."
            )
            st.markdown("  \n".join(rek["baris"]))
            if rek["berbagi"]:
                st.warning(f"⚠️ Stok lain tidak cukup, lot ini sudah disiapkan untuk jadwal lain: {rek['berbagi']}.")
            if rek["kurang"] > 0:
                st.warning(f"⚠️ Stok bebas belum cukup: kurang {rek['kurang']} {rek['satuan']} untuk semua customer item ini.")
            if not rek_belum:
                st.success("✅ Semua lot rekomendasi sudah di-approve.")
            elif st.button(
                f"✅ APPROVE SESUAI URUTAN AMBIL ({len(rek_belum)} LOT)",
                type="primary", use_container_width=True, key=f"btn_app_rek_{sel_jk}_{sel_pn}",
            ):
                with st.spinner("Meng-approve lot rekomendasi..."):
                    try:
                        snap_r, snap_j, n_lot = terapkan_approve_semua_lot(
                            jk=sel_jk, pn=sel_pn, nm_produk=nm_item, lots=rek_belum,
                            customer_rows=customer_rows, pic_stamp=pic_audit_stamp,
                            df_jadwal_semua=df_jadwal_all, all_lot_fifo=all_lot_fifo,
                            lot_pool_map=lot_pool_map, label_aksi="Approve sesuai urutan ambil",
                        )
                        clear_cache_jadwal()
                        st.session_state.update({
                            'undo_rak_dict': snap_r,
                            'undo_jadwal_rows': snap_j,
                            'action_msg': (
                                f"**APPROVE SESUAI URUTAN AMBIL** • {nm_item} (`{sel_pn}`)  \n"
                                f"🏷️ {n_lot} lot: " + ", ".join(lo["Lot Number"] for lo in rek_belum[:6])
                                + (" …" if len(rek_belum) > 6 else "")
                                + f"  \n🏢 Untuk: **{', '.join(all_customer_names)}** • 📅 Jadwal {sel_jk}"
                            ),
                            'action_status': 'DONE',
                        })
                        st.rerun()
                    except Exception as e_rek:
                        st.error(f"❌ Gagal approve: {e_rek}")

    # ----------------------------------------------------------
    # ✅ APPROVE SEMUA LOT (QC cukup SKIP pengecualian)
    # ----------------------------------------------------------
    lots_belum_semua = [
        lo for lo in all_lot_fifo
        if any(
            lo["Lot Number"] not in cust_cov_map[tp]["approved_lot_names"]
            and lo["Lot Number"] not in cust_cov_map[tp]["skipped_lot_names"]
            for tp in all_customer_names
        )
    ]
    if lots_belum_semua:
        with st.container(border=True):
            st.markdown(f"**✅ Approve Semua Lot** — {len(lots_belum_semua)} lot belum di-approve (termasuk lot di luar urutan ambil)")
            st.caption(
                "Semua lot bebas item ini di-approve untuk semua customer jadwal ini sekaligus. "
                "Lot yang sudah di-SKIP tidak berubah. Setelah itu cukup SKIP lot yang bermasalah di daftar bawah."
            )
            yakin_semua = st.checkbox(
                "Saya sudah memeriksa lot-lot ini dan semuanya layak kirim",
                key=f"chk_app_semua_{sel_jk}_{sel_pn}",
            )
            if st.button(
                f"✅ APPROVE SEMUA ({len(lots_belum_semua)} LOT)",
                type="primary",
                use_container_width=True,
                disabled=not yakin_semua,
                key=f"btn_app_semua_{sel_jk}_{sel_pn}",
            ):
                with st.spinner("Meng-approve semua lot..."):
                    try:
                        snap_r, snap_j, n_lot = terapkan_approve_semua_lot(
                            jk=sel_jk,
                            pn=sel_pn,
                            nm_produk=nm_item,
                            lots=lots_belum_semua,
                            customer_rows=customer_rows,
                            pic_stamp=pic_audit_stamp,
                            df_jadwal_semua=df_jadwal_all,
                            all_lot_fifo=all_lot_fifo,
                            lot_pool_map=lot_pool_map,
                        )
                        clear_cache_jadwal()
                        tot_pal_semua = sum(safe_int(lo["Stok Palet"]) for lo in lots_belum_semua)
                        tot_pcs_semua = sum(safe_int(lo["Total Pcs"]) for lo in lots_belum_semua)
                        st.session_state.update({
                            'undo_rak_dict': snap_r,
                            'undo_jadwal_rows': snap_j,
                            'action_msg': (
                                f"**APPROVE SEMUA LOT** • {nm_item} (`{sel_pn}`)  \n"
                                f"🏷️ {n_lot} lot • ±{tot_pal_semua} Plt ({tot_pcs_semua:,} pcs): "
                                + ", ".join(lo["Lot Number"] for lo in lots_belum_semua[:6])
                                + (" …" if len(lots_belum_semua) > 6 else "")
                                + f"  \n🏢 Untuk: **{', '.join(all_customer_names)}** • 📅 Jadwal {sel_jk}"
                            ),
                            'action_status': 'DONE',
                        })
                        st.rerun()
                    except Exception as e_all:
                        st.error(f"❌ Gagal approve semua lot: {e_all}")

    # ----------------------------------------------------------
    # 🔄 RESET SEMUA APPROVAL & SKIP ITEM INI
    # ----------------------------------------------------------
    ada_status_item = any(
        cust_cov_map[tp]["approved_lot_names"] or cust_cov_map[tp]["skipped_lot_names"]
        for tp in all_customer_names
    )
    if ada_status_item:
        with st.expander("🔄 Reset Semua Approval / Skip Item Ini", expanded=False):
            st.caption(
                "Semua lot item ini (approve maupun skip) dikembalikan netral untuk semua customer jadwal ini. "
                "Untuk 1 lot saja, pakai tombol 🔄 Reset di kartu lot-nya."
            )
            yakin_reset = st.checkbox("Ya, reset semua status lot item ini", key=f"chk_reset_semua_{sel_jk}_{sel_pn}")
            if st.button("🔄 RESET SEMUA", use_container_width=True, disabled=not yakin_reset,
                         key=f"btn_reset_semua_{sel_jk}_{sel_pn}"):
                with st.spinner("Mereset semua status lot..."):
                    try:
                        snap_r, snap_j, n_rs = terapkan_reset_semua_lot(
                            jk=sel_jk, pn=sel_pn, nm_produk=nm_item, customer_rows=customer_rows,
                            pic_stamp=pic_audit_stamp, df_jadwal_semua=df_jadwal_all,
                            all_lot_fifo=all_lot_fifo, lot_pool_map=lot_pool_map,
                        )
                        clear_cache_jadwal()
                        st.session_state.update({
                            'undo_rak_dict': snap_r,
                            'undo_jadwal_rows': snap_j,
                            'action_msg': (
                                f"**RESET SEMUA** • {nm_item} (`{sel_pn}`)  \n"
                                f"🔄 {n_rs} lot dikembalikan netral  \n"
                                f"🏢 Untuk: **{', '.join(all_customer_names)}** • 📅 Jadwal {sel_jk}"
                            ),
                            'action_status': 'DONE',
                        })
                        st.rerun()
                    except Exception as e_rs:
                        st.error(f"❌ Gagal mereset: {e_rs}")

    # ----------------------------------------------------------
    # 🧪 SAMPLING QC (TERMASUK QTY ORDER CUSTOMER)
    # ----------------------------------------------------------
    if all_customer_names and all_lot_fifo and not _ak.is_luar_rak(sel_pn):
        with st.expander(f"🧪 Ambil Sampel QC ({sat_item.lower()} utuh, termasuk qty order customer)", expanded=False):
            st.caption(
                "Sampel tetap terhitung dalam order. Setelah dicek, cukup putuskan lotnya: lot di-approve = sampel ikut "
                "dikirim, lot di-skip = sampel tidak ikut dan diganti dari lot lain."
            )
            ks = f"{sel_jk}_{sel_pn}"
            c_s1, c_s2 = st.columns(2)
            with c_s1:
                cust_s = st.selectbox("Customer:", all_customer_names, key=f"smp_cust_{ks}")
            lot_opsi = [
                lo["Lot Number"] for lo in all_lot_fifo
                if not lo["Is Campur"] and lo["Lot Number"] not in cust_cov_map[cust_s]["skipped_lot_names"]
            ]
            with c_s2:
                lot_s = st.selectbox("Lot:", lot_opsi or ["-"], key=f"smp_lot_{ks}_{cust_s}")
            slot_opsi = slot_sampling_tersedia(df_rak_all, sel_pn, lot_s) if lot_opsi else []
            if not slot_opsi:
                st.info("Tidak ada palet lot ini yang bisa diambil sampel (palet campur / isi terlalu sedikit).")
            else:
                lbl_slot = {
                    f"{s['kol']}-{s['bar']} palet ke-{s['plt']}: {s['unit']} {sat_item} • {s['akses']}": s
                    for s in slot_opsi
                }
                c_s3, c_s4 = st.columns([3, 1])
                with c_s3:
                    pilih_slot = st.selectbox("Palet yang diambil sampelnya:", list(lbl_slot), key=f"smp_slot_{ks}_{lot_s}")
                slot_s = lbl_slot.get(pilih_slot) or slot_opsi[0]
                with c_s4:
                    n_s = st.number_input(f"Jumlah ({sat_item})", min_value=1, max_value=max(1, slot_s["unit"] - 1),
                                          value=1, step=1, key=f"smp_n_{ks}_{pilih_slot}")
                bppb_s = st.text_input("No. BPPB (opsional):", key=f"smp_bppb_{ks}")
                tanda_s = f"{ks}|{cust_s}|{lot_s}|{pilih_slot}|{n_s}"
                kunci_s = st.session_state.get("_smp_kunci")
                terkunci_s = bool(kunci_s and kunci_s[0] == tanda_s and (datetime.now().timestamp() - kunci_s[1]) < 90)
                if terkunci_s:
                    st.info("⏳ Sampel yang sama baru saja dicatat. Tombol dikunci 90 detik untuk mencegah dobel input.")
                yakin_s = st.checkbox(
                    f"Sampel {n_s} {sat_item.lower()} lot {lot_s} sudah saya ambil dari rak {slot_s['kol']}-{slot_s['bar']}",
                    key=f"smp_yakin_{ks}",
                )
                if st.button("🧪 CATAT SAMPEL", type="primary", use_container_width=True,
                             disabled=not yakin_s or terkunci_s, key=f"btn_smp_{ks}"):
                    st.session_state["_smp_kunci"] = (tanda_s, datetime.now().timestamp())
                    with st.spinner("Mencatat sampel..."):
                        try:
                            snap_r, snap_j = terapkan_sampling_qc(
                                jk=sel_jk, pn=sel_pn, nm_produk=nm_item, crow=cust_row_by_name[cust_s],
                                lot=lot_s, slot=slot_s, n_unit=n_s, pic_stamp=pic_audit_stamp, no_bppb=bppb_s,
                            )
                            clear_rqc_caches()
                            st.session_state.update({
                                'undo_rak_dict': snap_r,
                                'undo_jadwal_rows': snap_j,
                                'action_msg': (
                                    f"**SAMPEL QC** • {nm_item} (`{sel_pn}`)  \n"
                                    f"🧪 {n_s} {sat_item.lower()} lot {lot_s} dari rak {slot_s['kol']}-{slot_s['bar']} "
                                    f"(palet ke-{slot_s['plt']})  \n"
                                    f"🏢 Untuk: **{cust_s}** • 📅 Jadwal {sel_jk} • mengikuti keputusan lotnya"
                                ),
                                'action_status': 'DONE',
                            })
                            st.rerun()
                        except Exception as e_s:
                            st.session_state.pop("_smp_kunci", None)
                            st.error(f"❌ Gagal mencatat sampel: {e_s}")

    # ----------------------------------------------------------
    # 🛟 LOT CADANGAN (1 LOT PER ITEM PER JADWAL)
    # ----------------------------------------------------------
    lots_cadangan_ada = []
    for crow_c in customer_rows:
        for ent_c in parse_json_list(crow_c.get("approved_lots")):
            if ent_c.get("cadangan") and clean_str(ent_c.get("lot_number")) not in lots_cadangan_ada:
                lots_cadangan_ada.append(clean_str(ent_c.get("lot_number")))
    semua_customer_cukup = (
        bool(cust_cov_map)
        and all(cv["is_approved_enough"] for cv in cust_cov_map.values())
        and kurang_total_item == 0
    )

    if semua_customer_cukup:
        with st.container(border=True):
            st.markdown("**🛟 Lot Cadangan** — antisipasi selisih fisik / data tidak akurat saat muat")
            if lots_cadangan_ada:
                st.success(f"Lot cadangan sudah disiapkan: **{', '.join(lots_cadangan_ada)}**")
            else:
                lot_terapprove = set()
                for cv in cust_cov_map.values():
                    lot_terapprove.update(cv["approved_lot_names"])
                kandidat_cadangan = next(
                    (
                        lo for lo in all_lot_fifo
                        if lo["Lot Number"] not in lot_terapprove
                        and not all(lo["Lot Number"] in cust_cov_map[tp]["skipped_lot_names"] for tp in all_customer_names)
                    ),
                    None,
                )
                if kandidat_cadangan is None:
                    st.caption("Tidak ada lot lain di rak yang bisa dijadikan cadangan.")
                else:
                    st.markdown(
                        f"Saran (urutan FIFO berikutnya): Lot **`{kandidat_cadangan['Lot Number']}`** — "
                        f"{format_qty_ringkas(kandidat_cadangan['Stok Palet'], kandidat_cadangan['Stok Pecahan'], sat_item, kandidat_cadangan['Total Pcs'])} "
                        f"• Prod {kandidat_cadangan['Tgl Prod']}  \n📍 {kandidat_cadangan['Lokasi Detail']}"
                    )
                    st.caption("Lot cadangan hanya dipakai operator bila lot utama kurang / tidak sesuai fisik, dan pemakaiannya tercatat.")
                    if st.button(
                        f"🛟 Approve Lot {kandidat_cadangan['Lot Number']} sebagai Cadangan",
                        use_container_width=True,
                        key=f"btn_cadangan_{sel_jk}_{sel_pn}_{kandidat_cadangan['Lot Number']}",
                    ):
                        with st.spinner("Menyimpan lot cadangan..."):
                            try:
                                snap_r, snap_j = terapkan_aksi_venn_lot(
                                    jk=sel_jk,
                                    pn=sel_pn,
                                    nm_produk=nm_item,
                                    lot_obj=kandidat_cadangan,
                                    customer_rows=customer_rows,
                                    aksi="APPROVE",
                                    target_customers=all_customer_names,
                                    alasan_skip="",
                                    pic_stamp=pic_audit_stamp,
                                    df_jadwal_semua=df_jadwal_all,
                                    all_lot_fifo=all_lot_fifo,
                                    lot_pool_map=lot_pool_map,
                                    cadangan=True,
                                )
                                clear_cache_jadwal()
                                st.session_state.update({
                                    'undo_rak_dict': snap_r,
                                    'undo_jadwal_rows': snap_j,
                                    'action_msg': ringkas_aksi_lot("🛟 LOT CADANGAN", nm_item, sel_pn, sat_item, kandidat_cadangan, all_customer_names, sel_jk),
                                    'action_status': 'DONE',
                                })
                                st.rerun()
                            except Exception as e_cad:
                                st.error(f"❌ Gagal menyimpan lot cadangan: {e_cad}")
            tampilkan_tautan_cetak_coa("cadangan")

    # ----------------------------------------------------------
    # BAGIAN B: SEMUA LOT BEBAS DI RAK (URUTAN STRICT FIFO)
    # ----------------------------------------------------------
    free_total_p = sum(x["Stok Palet"] for x in all_lot_fifo)
    free_total_d = sum(x["Stok Pecahan"] for x in all_lot_fifo)
    free_total_pcs = sum(x["Total Pcs"] for x in all_lot_fifo)

    st.markdown(
        f"**🧪 Daftar Semua Lot Bebas di Rak (Strict FIFO)**  \n"
        f"<span style='font-size:0.84rem; color:#475569;'>Total tersedia di rak: "
        f"<strong>{format_qty_ringkas(free_total_p, free_total_d, sat_item, free_total_pcs)}</strong> "
        f"({len(all_lot_fifo)} Lot)</span>",
        unsafe_allow_html=True,
    )

    if not all_lot_fifo:
        st.warning(f"⚠️ Tidak ditemukan stok bebas untuk `{sel_pn}` di rak Kolom A–G.")
        st.stop()

    for idx_lot, lot_obj in enumerate(all_lot_fifo, start=1):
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
            and (not cust_cov_map[tp]["is_approved_enough"] or kurang_total_item > 0)
        ]

        campur_badge_html = (
            " <span class='rqc-badge bg-blue'>🔀 Palet Campur</span>"
            if lot_obj.get("Is Campur")
            else ""
        )
        if lt_name in lots_cadangan_ada:
            campur_badge_html += " <span class='rqc-badge bg-yellow'>🛟 Cadangan</span>"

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
                            clear_cache_jadwal()
                            st.session_state.update({
                                'undo_rak_dict': snap_r,
                                'undo_jadwal_rows': snap_j,
                                'action_msg': ringkas_aksi_lot("APPROVE", nm_item, sel_pn, sat_item, lot_obj, unfulfilled_non_skip_custs, sel_jk),
                                'action_status': 'DONE',
                            })
                            st.rerun()
                        except Exception as e:
                            st.error(f"❌ Gagal menyimpan approval: {e}")

            tagged_custs_this_lot = list(dict.fromkeys(approved_by_custs + skipped_by_custs))
            if tagged_custs_this_lot:
                if st.button(
                    f"🔄 Reset Lot {lt_name} (kembali netral)",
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
                            clear_cache_jadwal()
                            st.session_state.update({
                                'undo_rak_dict': snap_r,
                                'undo_jadwal_rows': snap_j,
                                'action_msg': ringkas_aksi_lot("RESET (netral)", nm_item, sel_pn, sat_item, lot_obj, all_customer_names, sel_jk),
                                'action_status': 'DONE',
                            })
                            st.rerun()
                        except Exception as e:
                            st.error(f"❌ Gagal mereset status Lot: {e}")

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
                                    clear_cache_jadwal()
                                    st.session_state.update({
                                        'undo_rak_dict': snap_r,
                                        'undo_jadwal_rows': snap_j,
                                        'action_msg': ringkas_aksi_lot("APPROVE", nm_item, sel_pn, sat_item, lot_obj, sel_cust_approve, sel_jk),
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
                                    clear_cache_jadwal()
                                    st.session_state.update({
                                        'undo_rak_dict': snap_r,
                                        'undo_jadwal_rows': snap_j,
                                        'action_msg': ringkas_aksi_lot("SKIP", nm_item, sel_pn, sat_item, lot_obj, sel_cust_skip, sel_jk, alasan_skip_final),
                                        'action_status': 'DONE',
                                    })
                                    st.rerun()
                                except Exception as e:
                                    st.error(f"❌ Gagal menyimpan status skip: {e}")
