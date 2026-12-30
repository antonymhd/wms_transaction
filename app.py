import baca_cepat as _cepat
import catatan_error as _err
import simpan_rak as _simpan
import streamlit as st
import aturan_kemasan as _ak
import hmac
import streamlit.components.v1 as components
import pandas as pd
from supabase import create_client, Client
import io
import copy
import koreksi_transaksi as kt
import re
import html
from datetime import datetime, timedelta, timezone

# ==========================================================
# 1. KONFIGURASI WEB, STATE & SISTEM LOGIN
# ==========================================================
st.set_page_config(page_title="Admin", page_icon="📝", layout="wide")

DEFAULT_SESSION_STATE = {
    'logged_in': False,
    'sb_usage': {'read': 0, 'write': 0, 'delete': 0},
    'doc_sizes': {},
    'kolom_versions': {},
    'undo_dict': {},
    'action_msg': "",
    'action_status': None,
    'last_reindex': "Belum pernah",
    'form_reset_counter': 0,
    'in_lokasi_dicari': False, 'in_k_pilih': "A", 'in_b_pilih': 1,
    'out_lokasi_dicari': False, 'out_k_pilih': "A", 'out_b_pilih': 1,
    'relok_dicari': False, 'relok_ak': "A", 'relok_ab': 1,
    'kor_dicari': False, 'kor_k': "A", 'kor_b': 1,
    'print_rak_cache': {},
    'print_ready': False,
    'log_loaded_records': [],
    'in_rek_cache': None,
    'undo_meta': None,
    '_log_ids_aksi': [],
}
for k, v in DEFAULT_SESSION_STATE.items():
    if k not in st.session_state:
        st.session_state[k] = copy.deepcopy(v)


def log_sb_usage(op_type, count=1):
    if op_type in st.session_state['sb_usage']:
        st.session_state['sb_usage'][op_type] += count


if not st.session_state['logged_in']:
    st.title("🔒 RMS HDI MJS · Login Admin")
    st.caption("Silakan masukkan kata sandi untuk mengakses form mutasi gudang.")

    # Kata sandi WAJIB diatur di Secrets (TOML): wms_password = "..."; tanpa itu login ditolak.
    correct_password = str(st.secrets.get("wms_password", "") or "").strip()
    if not correct_password:
        st.error(
            "🔒 Kata sandi admin belum diatur. Tambahkan `wms_password = \"...\"` di Settings → Secrets "
            "aplikasi ini pada Streamlit Cloud, lalu muat ulang halaman."
        )
        st.stop()
    with st.form("login_form"):
        pwd_input = st.text_input("Kata Sandi", type="password")
        if st.form_submit_button("Login", type="primary"):
            if hmac.compare_digest(str(pwd_input or ""), correct_password):
                st.session_state['logged_in'] = True
                st.rerun()
            else:
                st.error("Kata sandi salah!")
    st.stop()

# ==========================================================
# 2. KONSTANTA & INISIALISASI DATABASE (SUPABASE)
# ==========================================================
TBL_STOK_RAK = 'uji_coba_rak'
TBL_LOG_MUTASI = 'log_mutasi_rak'
TBL_JADWAL_PENGIRIMAN = 'jadwal_pengiriman'
KOLOM_OPTIONS = ["A", "B", "C", "D", "E", "F", "G", "S (Staging)"]
KOLOM_IDS = ["A", "B", "C", "D", "E", "F", "G", "S"]
KOLOM_RACKING_AG = ["A", "B", "C", "D", "E", "F", "G"]
LIMIT_SUPABASE_BYTES = 524_288_000  # 500 MiB Free Plan Supabase


@st.cache_resource
def init_supabase() -> Client:
    url = str(st.secrets["supabase"]["url"]).strip().rstrip("/")
    key = str(st.secrets["supabase"]["key"]).strip()
    return create_client(url, key)


supabase = init_supabase()

# ==========================================================
# 3. FUNGSI SANITASI & ADAPTER SUPABASE ANTI-NaN
# ==========================================================
def get_waktu_jkt():
    """Mendapatkan waktu saat ini di zona WIB (UTC+7)."""
    return datetime.now(timezone.utc) + timedelta(hours=7)


def clean_str(val):
    """Membersihkan nilai None/NaN maupun tempelan '| nan' secara konsisten."""
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    s = str(val).strip()
    if s.lower() in ["nan", "none", "<na>"]:
        return ""
    return re.sub(r'(\s*\|\s*nan\b|\bnan\s*\|\s*)', '', s, flags=re.IGNORECASE).strip()


def safe_float(val, default=0.0):
    """Konversi aman ke float tanpa jebakan np.nan truthiness."""
    if val is None or isinstance(val, bool):
        return float(default)
    num = pd.to_numeric(val, errors='coerce')
    return float(default) if pd.isna(num) else float(num)


def safe_int(val, default=0):
    """Konversi aman ke integer tanpa risiko ValueError pada NaN/string."""
    return int(round(safe_float(val, float(default))))


def db_row_to_app_dict(row: dict) -> dict:
    """Mengonversi 1 baris tabel PostgreSQL uji_coba_rak ke format dictionary aplikasi."""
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
    """Mengonversi 1 dictionary aplikasi ke format kolom PostgreSQL uji_coba_rak."""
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
    """Mengambil timestamp updated_at terbaru pada 1 kolom di Supabase (untuk deteksi bentrok)."""
    kol = clean_str(kolom_id).upper()
    res = (
        supabase.table(TBL_STOK_RAK)
        .select("updated_at")
        .eq("kolom", kol)
        .order("updated_at", desc=True)
        .limit(1)
        .execute()
    )
    log_sb_usage('read', 1)
    rows = res.data or []
    return clean_str(rows[0].get('updated_at')) if rows else ""


def load_kolom_from_supabase(kolom_id: str) -> list:
    """Mengambil seluruh slot aktif pada 1 Kolom (A-G atau S) dari Supabase."""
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
        log_sb_usage('read', 1)
        batch = res.data or []
        semua.extend(db_row_to_app_dict(r) for r in batch)
        if len(batch) < step:
            break
        start += step
    st.session_state['kolom_versions'][kol] = _extract_max_updated_at(semua)
    _simpan_dasar_kolom(kol, semua)
    record_doc_size(f"Kolom_{kol}", semua)
    return semua


def load_beberapa_kolom(daftar_kolom) -> dict:
    """Membaca beberapa kolom sekaligus (bersamaan, tidak antre). Return {kolom: records}."""
    kols = list(dict.fromkeys(clean_str(k).upper() for k in daftar_kolom))
    if len(kols) < 2:
        return {k: load_kolom_from_supabase(k) for k in kols}
    hasil = {k: [] for k in kols}
    for r in _cepat.muat_rak(supabase, TBL_STOK_RAK, tuple(kols)):
        hasil[clean_str(r.get('kolom')).upper()].append(db_row_to_app_dict(r))
    log_sb_usage('read', len(kols))
    for k, arr in hasil.items():
        st.session_state['kolom_versions'][k] = _extract_max_updated_at(arr)
        _simpan_dasar_kolom(k, arr)
        record_doc_size(f"Kolom_{k}", arr)
    return hasil


def load_all_rak_from_supabase() -> list:
    """Mengambil seluruh slot aktif di seluruh gudang dari Supabase."""
    semua = [db_row_to_app_dict(r) for r in _cepat.muat_rak(supabase, TBL_STOK_RAK)]
    log_sb_usage('read', len(KOLOM_IDS))

    by_kol = {k: [] for k in KOLOM_IDS}
    for d in semua:
        k = d['Kolom']
        if k in by_kol:
            by_kol[k].append(d)
    for k, arr in by_kol.items():
        st.session_state['kolom_versions'][k] = _extract_max_updated_at(arr)
        record_doc_size(f"Kolom_{k}", arr)
    return semua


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
    """
    Menyimpan kondisi terbaru seluruh slot pada 1 Kolom ke Supabase secara atomik:
    1. Validasi optimistic lock jika expected_version diberikan.
    2. Upsert seluruh slot valid terbaru.
    3. Hapus slot sisa lama di kolom tersebut yang sudah keluar/kosong.
    """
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
        log_sb_usage('delete', 1)
        st.session_state['kolom_versions'][kol] = ""
        record_doc_size(f"Kolom_{kol}", [])
        return

    BATCH_SIZE = 500
    for i in range(0, len(payload), BATCH_SIZE):
        batch = payload[i : i + BATCH_SIZE]
        supabase.table(TBL_STOK_RAK).upsert(batch, on_conflict="kolom,baris,pallet_ke").execute()
        log_sb_usage('write', 1)

    existing_res = (
        supabase.table(TBL_STOK_RAK)
        .select("id,baris,pallet_ke")
        .eq("kolom", kol)
        .execute()
    )
    log_sb_usage('read', 1)
    ids_to_delete = [
        r['id'] for r in (existing_res.data or [])
        if (safe_int(r['baris']), safe_int(r['pallet_ke'])) not in rows_map
    ]
    if ids_to_delete:
        for i in range(0, len(ids_to_delete), 200):
            supabase.table(TBL_STOK_RAK).delete().in_("id", ids_to_delete[i : i + 200]).execute()
            log_sb_usage('delete', 1)

    converted = [db_row_to_app_dict(r) for r in payload]
    st.session_state['kolom_versions'][kol] = _extract_max_updated_at(converted)
    record_doc_size(f"Kolom_{kol}", converted)


def make_g_key(lot, prod, cat, jk="", tp=""):
    """Membuat kunci pengelompokan yang 100% identik antara UI dan Transaksi."""
    return f"{clean_str(lot)}_{clean_str(prod)}_{clean_str(cat)}_{clean_str(jk)}_{clean_str(tp)}"


def match_g_key(d, target_key):
    """Mencocokkan dictionary record dengan target Group_Key."""
    return make_g_key(
        d.get('Lot Number'), d.get('Nama Produk'), d.get('Catatan'),
        d.get('Jadwal Kirim'), d.get('Target Penerima')
    ) == target_key


def is_valid_item(d):
    """Mengecek apakah slot memiliki Part Number yang valid."""
    return clean_str(d.get('Part Number')) != ""


def is_same_baris(d, baris_num):
    """Mengecek kesesuaian nomor baris secara aman."""
    return safe_int(d.get('Baris'), 0) == safe_int(baris_num, 0)


def get_baris_records(data_list, baris_num, only_valid=True):
    """Menyaring salinan record pada satu nomor baris tertentu secara aman."""
    return [
        copy.deepcopy(d) for d in data_list
        if is_same_baris(d, baris_num) and (not only_valid or is_valid_item(d))
    ]


def parse_keterangan(ket_str):
    """Membaca jumlah Pecahan (Dus/Sak) dan Eceran (Pcs) dari string Keterangan."""
    s = clean_str(ket_str).lower()
    m_pec = re.search(r'pecahan:\s*(\d+)', s)
    m_ec = re.search(r'eceran:\s*(\d+)', s)
    return (int(m_pec.group(1)) if m_pec else 0, int(m_ec.group(1)) if m_ec else 0)


def format_keterangan(pecahan, eceran):
    """Membentuk string Keterangan standar dari nilai Pecahan dan Eceran."""
    parts = []
    if pecahan > 0:
        parts.append(f"Pecahan: {safe_int(pecahan)} qty")
    if eceran > 0:
        parts.append(f"Eceran: {safe_int(eceran)} pcs")
    return " | ".join(parts)


def get_satuan_kemasan(part_number):
    """Menentukan label satuan pecahan berdasarkan akhiran Part Number."""
    # Aturan tunggal di aturan_kemasan.py (D/G=dus, C=sak, A=nictainer, K=impraboard; varian "1P=xxB" ikut kode inti)
    return _ak.get_satuan_kemasan(part_number).lower()


def set_kategori_produk(nama):
    """Mengelompokkan nama produk ke kategori standar."""
    s = clean_str(nama).upper()
    if s.startswith('PREFORM'):
        return 'PREFORM'
    if s.startswith('CUP NATURAL'):
        return 'CUP NATURAL'
    if s.startswith('CUP PRINTING'):
        return 'CUP PRINTING'
    if s.startswith('CUP COLOR'):
        return 'CUP COLOR'
    if s.startswith('CAP'):
        return 'CAP'
    return 'LAINNYA'


def parse_fifo_lot_key(lot_str):
    """Kunci urut FIFO murni dari nomor lot (YYMMDD + Shift) — mengambil lot tertua jika campur."""
    parts = extract_individual_lots(lot_str)
    targets = parts if parts else [clean_str(lot_str)]
    keys = []
    for s in targets:
        m_sh = re.search(r'([123])(\d{2})(\d{2})(\d{2})$', s)
        if m_sh:
            sh, dd, mm, yy = m_sh.groups()
            keys.append(f"{yy}{mm}{dd}{sh}")
            continue
        m_dt = re.search(r'(\d{2})(\d{2})(\d{2})$', s)
        if m_dt:
            dd, mm, yy = m_dt.groups()
            keys.append(f"{yy}{mm}{dd}0")
            continue
        keys.append("9999999")
    return min(keys) if keys else "9999999"


def get_master_konversi(df_master, part_num):
    """Mengambil (Isi 1 Pallet pcs, Pcs per Dus/Sak) dari Master_Produk.csv."""
    pn = clean_str(part_num).upper()
    if df_master.empty or 'Part Number Clean' not in df_master.columns or pn not in df_master['Part Number Clean'].values:
        return 0, 0
    m_row = df_master[df_master['Part Number Clean'] == pn].iloc[0]
    isi_pallet = safe_int(m_row.get('Isi 1 Pallet (pcs)'), 0)
    col_satuan = _ak.kolom_isi_satuan(pn)
    pcs_per_satuan = safe_int(m_row.get(col_satuan), 0)
    return isi_pallet, pcs_per_satuan


def get_unit_per_pallet(df_master, part_num) -> int:
    """Mengambil kapasitas maksimal Dus/Sak per 1 Palet Utuh dari Master_Produk.csv."""
    isi_p, pcs_s = get_master_konversi(df_master, part_num)
    if isi_p > 0 and pcs_s > 0:
        return int(isi_p // pcs_s)
    return 0


# ==========================================================
# 3B. HELPER PALET CAMPUR 2 LOT (SELARAS DENGAN WMS_CORE)
# ==========================================================
def extract_individual_lots(lot_str: str) -> list:
    """Memecah string Lot Number ('LOT1 + LOT2') menjadi daftar lot individual."""
    s = clean_str(lot_str)
    if not s or s.lower() in ["-", "0"]:
        return []
    return [p.strip() for p in s.split("+") if p.strip() and p.strip() not in ["-", "0"]]


def parse_tag_campur_2_lot(catatan_str: str) -> list:
    """Mengekstrak [(lot_lama, qty_lama), (lot_baru, qty_baru)] dari tag `[CAMPUR 2 LOT: ...]`."""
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
    """Menghapus tag `[CAMPUR 2 LOT: ...]` dari string Catatan sambil mempertahankan catatan lain."""
    s = clean_str(catatan_str)
    if not s:
        return ""
    cleaned = re.sub(r'\[CAMPUR 2 LOT:[^\]]+\]', '', s, flags=re.IGNORECASE)
    return re.sub(r'\s*\|\s*\|\s*', ' | ', cleaned).strip(" |").strip()


def build_tag_campur_2_lot(lot1: str, qty1: int, lot2: str, qty2: int) -> str:
    return f"[CAMPUR 2 LOT: {clean_str(lot1)}={safe_int(qty1)} + {clean_str(lot2)}={safe_int(qty2)}]"


def upsert_tag_campur_in_catatan(catatan_str: str, lot1: str, qty1: int, lot2: str, qty2: int) -> str:
    base_cat = strip_tag_campur_2_lot(catatan_str)
    tag = build_tag_campur_2_lot(lot1, qty1, lot2, qty2)
    return f"{base_cat} | {tag}".strip(" |") if base_cat else tag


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
    """Merekonstruksi tag `[CAMPUR 2 LOT: ...]` dari log mutasi jika transaksi palet campur di-reversal."""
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
        return build_tag_campur_2_lot(l1, q1, l2, q2)
    m = re.search(
        r'Campur:\s*([^(\|]+?)\s*\((\d+)\s*(?:Dus|Sak|Box|Sac|Nictainer|Qty)\)\s*\+\s*([^(\|]+?)\s*\((\d+)\s*(?:Dus|Sak|Box|Sac|Nictainer|Qty)\)',
        combined_txt,
        flags=re.IGNORECASE,
    )
    if m:
        return build_tag_campur_2_lot(m.group(1), safe_int(m.group(2)), m.group(3), safe_int(m.group(4)))
    return ""


def merge_two_lots_into_slot(slot_dict: dict, add_lot: str, add_dus: int, add_eceran: int, unit_per_pallet: int, extra_catatan: str = ""):
    """
    Menggabungkan pecahan lot baru ke dalam 1 slot palet pecahan eksisting (maks 2 lot per palet).
    Mengembalikan (updated_slot_dict, info_ringkas_str, err_msg_str).
    """
    slot = copy.deepcopy(slot_dict)
    ex_lot_raw = clean_str(slot.get('Lot Number'))
    ex_lots = extract_individual_lots(ex_lot_raw)
    ex_pec, ex_ec = parse_keterangan(slot.get('Keterangan'))
    ex_cat = clean_str(slot.get('Catatan'))
    new_lot = clean_str(add_lot)

    if ex_ec > 0 or add_eceran > 0:
        return None, "", "❌ Penggabungan palet hanya berlaku untuk satuan Dus/Sak utuh (tanpa eceran pcs)."

    tot_dus = ex_pec + safe_int(add_dus)
    if unit_per_pallet > 0 and tot_dus > unit_per_pallet:
        return None, "", f"❌ Total gabungan ({tot_dus}) melebihi kapasitas 1 palet penuh ({unit_per_pallet})!"

    # Kasus 1: Lot sama persis -> cukup tambahkan jumlah dus/sak tanpa tag campur
    if len(ex_lots) == 1 and ex_lots[0].upper() == new_lot.upper():
        new_lot_final = ex_lots[0]
        new_cat_final = strip_tag_campur_2_lot(ex_cat)
        info_str = f"{new_lot_final} ({tot_dus})"
    # Kasus 2: Slot eksisting masih 1 lot berbeda -> gabung jadi palet campur 2 lot (FIFO: lot lama + lot baru)
    elif len(ex_lots) == 1 and ex_lots[0].upper() != new_lot.upper():
        l_lama = ex_lots[0]
        q_lama = ex_pec
        l_baru = new_lot
        q_baru = safe_int(add_dus)
        # Urutkan FIFO agar lot lebih lama tetap di kiri
        if parse_fifo_lot_key(l_baru) < parse_fifo_lot_key(l_lama):
            l_lama, q_lama, l_baru, q_baru = l_baru, q_baru, l_lama, q_lama
        new_lot_final = f"{l_lama} + {l_baru}"
        new_cat_final = upsert_tag_campur_in_catatan(ex_cat, l_lama, q_lama, l_baru, q_baru)
        info_str = f"Campur: {l_lama} ({q_lama}) + {l_baru} ({q_baru})"
    # Kasus 3: Slot eksisting sudah campur 2 lot -> hanya boleh tambah jika lot baru cocok dengan salah satu dari 2 lot
    elif len(ex_lots) == 2:
        pairs = parse_tag_campur_2_lot(ex_cat)
        if len(pairs) != 2:
            return None, "", "❌ Tag komposisi 2 lot pada palet eksisting tidak terbaca."
        (l1, q1), (l2, q2) = pairs
        if new_lot.upper() == l1.upper():
            q1 += safe_int(add_dus)
        elif new_lot.upper() == l2.upper():
            q2 += safe_int(add_dus)
        else:
            return None, "", f"❌ Palet ini sudah berisi 2 lot ({l1} & {l2}). Maksimal 2 lot dalam 1 palet!"
        new_lot_final = f"{l1} + {l2}"
        new_cat_final = upsert_tag_campur_in_catatan(ex_cat, l1, q1, l2, q2)
        info_str = f"Campur: {l1} ({q1}) + {l2} ({q2})"
    else:
        return None, "", "❌ Struktur lot palet eksisting tidak mendukung penggabungan."

    if clean_str(extra_catatan) and clean_str(extra_catatan) not in new_cat_final:
        new_cat_final = f"{new_cat_final} | {clean_str(extra_catatan)}".strip(" |")

    slot['Lot Number'] = new_lot_final
    slot['Catatan'] = new_cat_final
    # Jika gabungan pas 1 palet penuh sesuai Master, Keterangan kosong (Utuh), namun Lot & Tag Campur tetap tersimpan
    if unit_per_pallet > 0 and tot_dus == unit_per_pallet:
        slot['Keterangan'] = ""
    else:
        slot['Keterangan'] = format_keterangan(tot_dus, 0)

    return slot, info_str, ""


def hitung_konversi_mutasi_pcs(df_master, part_num, awal_p, awal_d, awal_pcs, sisa_p, sisa_d, sisa_pcs):
    """
    Menghitung selisih keluar berbasis total Pcs lalu memecahnya ke (Pallet, Dus/Sak, Eceran Pcs)
    sehingga mencegah angka minus saat palet utuh dipecah.
    """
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
    """
    Menghitung total stok (Utuh, Dus/Sak, Eceran Pcs, Total Pcs) per (Part Number, Lot Number)
    untuk menjaga keseimbangan mutasi saat koreksi data.
    """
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


def hitung_ulang_pcs_log(df_log, df_master):
    """Menghitung ulang Total Pcs mutasi secara dinamis berdasarkan Master_Produk.csv terbaru."""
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
    """Menentukan kategori arus stok standar (MASUK / KELUAR / PINDAH / KOREKSI)."""
    jt = clean_str(jenis_transaksi).upper()
    # Reversal inbound = stok DITARIK keluar (dicek paling awal: teksnya juga mengandung kata "INBOUND")
    if "REVERSAL INBOUND" in jt:
        return "KELUAR"
    if "PENGEMBALIAN" in jt:
        return "MASUK"
    if "REVERSAL OUTBOUND" in jt or "INBOUND" in jt or "RESTORE" in jt or "MASUK (KOREKSI)" in jt:
        return "MASUK"
    if "REVERSAL INBOUND" in jt or "OUTBOUND" in jt or "WIP" in jt or "STAGING" in jt or "KELUAR (KOREKSI)" in jt:
        return "KELUAR"
    if "RELOKASI" in jt:
        return "PINDAH"
    return "KOREKSI"


# ==========================================================
# 4. CETAK KARTU RACKING / PICKING LIST
# ==========================================================
def build_picking_cards(baris_num, kolom_id, baris_records):
    """Membentuk daftar blok kartu picking list (run-length grouping) untuk 1 lokasi rak."""
    lokasi_label = f"Baris {safe_int(baris_num)}{kolom_id}"
    valid_items = sorted(
        [d for d in baris_records if is_valid_item(d)],
        key=lambda x: safe_float(x.get('Pallet Ke'), 0.0)
    )

    if not valid_items:
        return [{
            'Lokasi': lokasi_label,
            'Nama Item': 'RAK KOSONG',
            'Part Number': '-',
            'Lot Produksi': '-',
            'Komposisi Campur': '-',
            'Palet ke': '-',
            'Jumlah': '-',
            'Status QC': '-',
            'Is_Empty': True
        }]

    runs = []
    for item in valid_items:
        pn = clean_str(item.get('Part Number')).upper()
        lot = clean_str(item.get('Lot Number'))
        nama = clean_str(item.get('Nama Produk'))
        p_idx = safe_int(item.get('Pallet Ke'), 0)
        ket = clean_str(item.get('Keterangan'))
        cat = clean_str(item.get('Catatan'))
        qc_val = clean_str(item.get('Approval QC'))

        if runs and runs[-1]['pn'] == pn and runs[-1]['lot'] == lot:
            runs[-1]['items'].append((p_idx, ket, cat))
            if qc_val and not runs[-1]['qc']:
                runs[-1]['qc'] = qc_val
        else:
            runs.append({'pn': pn, 'lot': lot, 'nama': nama, 'qc': qc_val, 'items': [(p_idx, ket, cat)]})

    cards = []
    for r in runs:
        start_p = r['items'][0][0]
        end_p = r['items'][-1][0]
        palet_range = f"{start_p}" if start_p == end_p else f"{start_p}-{end_p}"

        satuan = get_satuan_kemasan(r['pn'])
        utuh_cnt, dus_sak_cnt, pcs_cnt = 0, 0, 0
        campur_totals = {}
        for _, ket, cat in r['items']:
            if 'pecahan' in ket.lower() or 'eceran' in ket.lower():
                p_val, e_val = parse_keterangan(ket)
                dus_sak_cnt += p_val
                pcs_cnt += e_val
            else:
                utuh_cnt += 1
            for l_part, q_part in parse_tag_campur_2_lot(cat):
                campur_totals[l_part] = campur_totals.get(l_part, 0) + q_part

        qty_parts = []
        if utuh_cnt > 0:
            qty_parts.append(f"{utuh_cnt}P")
        if dus_sak_cnt > 0:
            qty_parts.append(f"{dus_sak_cnt} {satuan}")
        if pcs_cnt > 0:
            qty_parts.append(f"{pcs_cnt} pcs")
        jumlah_str = " + ".join(qty_parts) if qty_parts else "0P"

        campur_str = (
            " + ".join(f"{lk}: {qv} {satuan}" for lk, qv in campur_totals.items())
            if campur_totals
            else ("Palet Campur 2 Lot" if len(extract_individual_lots(r['lot'])) > 1 else "-")
        )

        cards.append({
            'Lokasi': lokasi_label,
            'Nama Item': r['nama'],
            'Part Number': r['pn'],
            'Lot Produksi': r['lot'] or '-',
            'Komposisi Campur': campur_str,
            'Palet ke': palet_range,
            'Jumlah': jumlah_str,
            'Status QC': r['qc'] or 'Pending QC',
            'Is_Empty': False
        })
    return cards



# ----------------------------------------------------------
# KARTU RACKING FORMAT LAPANGAN (sesuai kartu Excel gudang)
# Kolom: Kode Lokasi (palet ke, Baris, Kolom) | Nama Produk |
#        Lot Produksi (No Mesin, Grup, Shift, Tanggal, Bulan, Tahun) | Jumlah (box/sak, Palet, box/sak)
# box/sak KIRI = pecahan di awal lot (sisi depan), KANAN = pecahan di akhir lot (sisi belakang).
# Palet campur 2 lot ditulis seperti kartu manual: isi lot lama di box/sak KANAN baris lot lama,
# isi lot baru di box/sak KIRI baris lot baru (keduanya 1 palet fisik, ditandai warna ungu).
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

def render_print_html(cards_list, judul_cetak, waktu_cetak):
    """Merender HTML siap cetak A4 dengan tombol Print langsung di browser."""
    cards_html = []
    for c in cards_list:
        lok = html.escape(str(c['Lokasi']))
        nama = html.escape(str(c['Nama Item']))
        pn = html.escape(str(c['Part Number']))
        lot = html.escape(str(c['Lot Produksi']))
        campur_val = str(c.get('Komposisi Campur', '-'))
        campur_html = (
            f"<div class='campur-tag'>🔀 {html.escape(campur_val)}</div>"
            if campur_val and campur_val != "-"
            else ""
        )
        palet = html.escape(str(c['Palet ke']))
        jml = html.escape(str(c['Jumlah']))
        qc_st = html.escape(str(c.get('Status QC', '-')))

        row_class = "empty-row" if c['Is_Empty'] else "data-row"
        cards_html.append(f"""
        <div class="card-block">
            <table>
                <thead>
                    <tr class="loc-header">
                        <th colspan="6">{lok}</th>
                    </tr>
                    <tr class="col-header">
                        <th style="width: 31%;">Nama Item</th>
                        <th style="width: 14%;">Part Number</th>
                        <th style="width: 18%;">Lot Produksi</th>
                        <th style="width: 9%;">Palet ke</th>
                        <th style="width: 14%;">Jumlah</th>
                        <th style="width: 14%;">Status QC</th>
                    </tr>
                </thead>
                <tbody>
                    <tr class="{row_class}">
                        <td>{nama}</td>
                        <td>{pn}</td>
                        <td>{lot}{campur_html}</td>
                        <td class="center">{palet}</td>
                        <td class="bold">{jml}</td>
                        <td>{qc_st}</td>
                    </tr>
                </tbody>
            </table>
        </div>
        """)

    return f"""
    <!DOCTYPE html>
    <html>
    <head>
    <meta charset="utf-8">
    <style>
        body {{ font-family: Arial, Helvetica, sans-serif; margin: 12px; color: #000; background: #fff; }}
        .toolbar {{
            display: flex; justify-content: space-between; align-items: center;
            padding: 10px 14px; margin-bottom: 14px;
            background: #f1f5f9; border: 1px solid #cbd5e1; border-radius: 6px;
        }}
        .btn-print {{
            background: #0f172a; color: #fff; border: none; padding: 8px 16px;
            font-size: 13px; font-weight: bold; border-radius: 4px; cursor: pointer;
        }}
        .btn-print:hover {{ background: #334155; }}
        .meta {{ font-size: 12px; color: #334155; }}
        .card-block {{ margin-bottom: 14px; page-break-inside: avoid; break-inside: avoid; }}
        table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
        th, td {{ border: 1px solid #000; padding: 5px 8px; text-align: left; }}
        tr.loc-header th {{ background-color: #e2e8f0; font-size: 13px; font-weight: bold; }}
        tr.col-header th {{ background-color: #f8fafc; font-weight: bold; }}
        tr.empty-row td {{ color: #64748b; font-style: italic; }}
        td.center {{ text-align: center; }}
        td.bold {{ font-weight: bold; }}
        .campur-tag {{ font-size: 10.5px; color: #5b21b6; font-weight: bold; margin-top: 2px; }}
        @media print {{
            .toolbar {{ display: none !important; }}
            body {{ margin: 0; }}
            .card-block {{ margin-bottom: 12px; }}
        }}
    </style>
    </head>
    <body>
        <div class="toolbar">
            <div class="meta">
                <strong>{html.escape(judul_cetak)}</strong> • Dicetak: {html.escape(waktu_cetak)} • Total Kartu: {len(cards_list)}
            </div>
            <button class="btn-print" onclick="window.print()">🖨️ Cetak / Simpan PDF</button>
        </div>
        {"".join(cards_html)}
    </body>
    </html>
    """


# ==========================================================
# 5. OPERASI SLOT RAK, CACHE & MONITOR STORAGE
# ==========================================================
def summarize_lot_groups(baris_records):
    """Meringkas list record satu baris menjadi grup per (Lot, Produk, Catatan, Jadwal Kirim, Target Penerima)."""
    df = pd.DataFrame(baris_records)
    df['Pallet Ke'] = pd.to_numeric(df['Pallet Ke'], errors='coerce')
    df['Catatan_Clean'] = df['Catatan'].apply(clean_str) if 'Catatan' in df.columns else ""
    df['Keterangan_Clean'] = df['Keterangan'].apply(clean_str) if 'Keterangan' in df.columns else ""
    df['Approval_QC_Clean'] = df['Approval QC'].apply(clean_str) if 'Approval QC' in df.columns else ""
    df['Jadwal_Kirim_Clean'] = df['Jadwal Kirim'].apply(clean_str) if 'Jadwal Kirim' in df.columns else ""
    df['Target_Penerima_Clean'] = df['Target Penerima'].apply(clean_str) if 'Target Penerima' in df.columns else ""
    df['Group_Key'] = df.apply(
        lambda r: make_g_key(
            r.get('Lot Number'), r.get('Nama Produk'), r.get('Catatan'),
            r.get('Jadwal Kirim'), r.get('Target Penerima')
        ),
        axis=1
    )

    groups = []
    for _, row in df.drop_duplicates(subset=['Group_Key']).iterrows():
        g_key = str(row['Group_Key'])
        df_lot = df[df['Group_Key'] == g_key]
        is_frac_mask = df_lot['Keterangan_Clean'].str.contains('Pecahan|Eceran', case=False, na=False)
        jml_utuh = int((~is_frac_mask).sum())
        pecahan, eceran = 0, 0
        for ket_val in df_lot.loc[is_frac_mask, 'Keterangan_Clean']:
            p, e = parse_keterangan(ket_val)
            pecahan += p
            eceran += e

        qc_vals = [q for q in df_lot['Approval_QC_Clean'].unique() if q]
        groups.append({
            'Group_Key': g_key,
            'Produk': clean_str(row.get('Nama Produk')),
            'Part Number': clean_str(row.get('Part Number')).upper(),
            'Lot Number': clean_str(row.get('Lot Number')),
            'Catatan': str(row['Catatan_Clean']),
            'Approval QC': qc_vals[0] if qc_vals else "",
            'Jadwal Kirim': str(row['Jadwal_Kirim_Clean']),
            'Target Penerima': str(row['Target_Penerima_Clean']),
            'Utuh': jml_utuh,
            'Dus': int(pecahan),
            'Pcs': int(eceran),
        })
    return groups


def apply_slot_reduction(records_list, baris_num, g_key, sisa_utuh, sisa_dus, sisa_pcs, catatan_tambahan="", unit_per_pallet=0, sisi_ambil=None):
    """
    Mengurangi slot dari baris rak secara immutable.
    Jika grup merupakan palet campur 2 lot (`[CAMPUR 2 LOT: L1=Q1 + L2=Q2]`), pengurangan dus/sak
    otomatis memotong porsi lot lama (FIFO) terlebih dahulu; jika lot lama habis, palet kembali
    menjadi 1 lot tunggal secara otomatis.
    """
    df_lot = pd.DataFrame([
        d for d in records_list
        if match_g_key(d, g_key) and is_same_baris(d, baris_num) and is_valid_item(d)
    ])
    if df_lot.empty:
        return None, "empty"

    df_lot['Pallet Ke'] = pd.to_numeric(df_lot['Pallet Ke'], errors='coerce').fillna(0)
    # Sisi ambil: lorong 1 jenis item -> DEPAN (FIFO); lorong campur -> sisi dengan penghalang paling sedikit
    if sisi_ambil is None:
        lorong_ini = [
            (d.get('Pallet Ke'), d.get('Part Number')) for d in records_list
            if is_same_baris(d, baris_num) and is_valid_item(d)
        ]
        sisi_ambil = tentukan_sisi_ambil(lorong_ini, df_lot['Pallet Ke'].tolist())['sisi']
    dari_belakang = clean_str(sisi_ambil).upper() == "BELAKANG"
    df_lot = df_lot.sort_values('Pallet Ke', ascending=not dari_belakang)

    slot_tambahan = 1 if (sisa_dus > 0 or sisa_pcs > 0) else 0
    total_slot_sisa = sisa_utuh + slot_tambahan
    if total_slot_sisa > len(df_lot):
        return None, f"over:{len(df_lot)}"

    out_qty = len(df_lot) - total_slot_sisa
    pallets_to_remove = df_lot['Pallet Ke'].head(out_qty).tolist() if out_qty > 0 else []
    sisa_pallets = df_lot[~df_lot['Pallet Ke'].isin(pallets_to_remove)]
    # Slot sisa yang menjadi pecahan = slot sisa terdekat dengan sisi ambil
    if sisa_pallets.empty:
        max_sisa_pallet = None
    else:
        max_sisa_pallet = sisa_pallets['Pallet Ke'].max() if dari_belakang else sisa_pallets['Pallet Ke'].min()

    updated_records = []
    for orig_d in records_list:
        d = copy.deepcopy(orig_d)
        if match_g_key(d, g_key) and is_same_baris(d, baris_num):
            p_val = safe_float(d.get('Pallet Ke'), 0.0)
            if p_val in pallets_to_remove:
                continue

            c_lama = clean_str(d.get('Catatan'))
            pairs_campur = parse_tag_campur_2_lot(c_lama)

            # Penyesuaian komposisi FIFO untuk Palet Campur 2 Lot
            if len(pairs_campur) == 2 and (max_sisa_pallet is not None and p_val == max_sisa_pallet):
                (l1, q1), (l2, q2) = pairs_campur
                tot_awal_campur = q1 + q2
                # Total dus yang tersisa pada palet pecahan ini
                sisa_dus_palet = safe_int(sisa_dus) if (sisa_dus > 0 or sisa_pcs > 0) else (unit_per_pallet if unit_per_pallet > 0 else tot_awal_campur)
                keluar_dus_palet = max(0, tot_awal_campur - sisa_dus_palet)

                if keluar_dus_palet >= q1:
                    # Lot pertama (lama) habis terambil -> tinggal Lot kedua saja
                    sisa_q2 = max(0, q2 - (keluar_dus_palet - q1))
                    d['Lot Number'] = l2
                    c_lama = strip_tag_campur_2_lot(c_lama)
                    if sisa_q2 > 0 and (unit_per_pallet == 0 or sisa_q2 < unit_per_pallet):
                        sisa_dus = sisa_q2
                else:
                    # Lot pertama berkurang sebagian -> tetap palet campur 2 lot
                    sisa_q1 = q1 - keluar_dus_palet
                    d['Lot Number'] = f"{l1} + {l2}"
                    c_lama = upsert_tag_campur_in_catatan(c_lama, l1, sisa_q1, l2, q2)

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
    """Menghitung kapasitas maksimal slot pada satu baris rak."""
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
    """Mengevaluasi ulang indeks Pallet Ke (1..N), sanitasi string, dan tag [BAYANGAN - OVERCAPACITY]."""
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


def hitung_estimasi_bytes(val):
    """Menghitung estimasi ukuran byte data tabel PostgreSQL."""
    if val is None or isinstance(val, bool):
        return 1
    if isinstance(val, (int, float, datetime)):
        return 8
    if isinstance(val, str):
        return len(val.encode('utf-8')) + 1
    if isinstance(val, list):
        return sum(hitung_estimasi_bytes(item) for item in val)
    if isinstance(val, dict):
        return sum((len(str(k).encode('utf-8')) + 1) + hitung_estimasi_bytes(v) for k, v in val.items())
    return 0


def record_doc_size(doc_name, data_list):
    """Memperbarui catatan estimasi ukuran byte per kolom di session_state."""
    st.session_state['doc_sizes'][doc_name] = hitung_estimasi_bytes(data_list)


def fetch_kolom_cached(kolom_id, state_key, force_refresh=False):
    """Membaca data Kolom sekali saja saat diminta dari Supabase dan menyimpannya di cache sesi."""
    if force_refresh or state_key not in st.session_state or st.session_state[state_key] is None:
        data_list = load_kolom_from_supabase(kolom_id)
        st.session_state[state_key] = copy.deepcopy(data_list)
    return st.session_state[state_key]


def clear_all_rak_caches():
    """Membersihkan seluruh cache lokal rak setiap kali ada mutasi tersimpan."""
    for k in ['cache_in_data', 'cache_out_data', 'cache_relok_asal', 'cache_kor_data'] + [f'cache_relok_tuj_{x}' for x in KOLOM_IDS]:
        st.session_state[k] = None
    st.session_state['print_rak_cache'] = {}
    st.session_state['print_ready'] = False


@st.cache_data(ttl=300)
def load_master_produk():
    """Memuat Master Data Produk untuk Auto-fill Part Number & Konversi Satuan."""
    try:
        try:
            df = pd.read_csv("Master_Produk.csv", sep=";", encoding='utf-8-sig')
        except Exception:
            df = pd.read_csv("Master_Produk.csv", sep=",", encoding='utf-8-sig')
        df.columns = df.columns.str.strip()
        if 'Part Number' in df.columns:
            df['Part Number Clean'] = df['Part Number'].apply(clean_str).str.upper()
        return df
    except Exception as e:
        _err.catat("app.py · load_master_produk", e)
        st.toast(f"Gagal memuat master produk: {e}", icon="🚨")
        return pd.DataFrame()


def catat_log_mutasi(
    jenis, kolom, baris, produk, part_num, no_lot,
    pallet_utuh, pecahan, eceran, keterangan="",
    tujuan_kategori="", detail_sistem="", total_pcs=None
):
    """Mencatat setiap pergerakan stok ke tabel log_mutasi_rak Supabase secara aman anti-NaN."""
    b_str = clean_str(baris)
    bar_int = safe_int(b_str, 0)
    if bar_int > 0:
        lok_str = f"{clean_str(kolom)}-{bar_int}"
    elif b_str and b_str.upper() not in ["ALL", "NONE"]:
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
        res_ins = supabase.table(TBL_LOG_MUTASI).insert(row_insert).execute()
        log_sb_usage('write', 1)
        id_baru = (res_ins.data or [{}])[0].get('id') if isinstance(res_ins.data, list) else None
        if id_baru is not None:
            st.session_state.setdefault('_log_ids_aksi', []).append(id_baru)
        if 'total_log_bytes' in st.session_state:
            st.session_state['total_log_bytes'] += hitung_estimasi_bytes(row_insert)
            st.session_state['total_log_docs'] += 1
    except Exception as e:
        _err.catat("app.py · catat_log_mutasi", e)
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
    try:
        sesudah = load_beberapa_kolom(list(snap)) if snap else {}
    except Exception as e_i:
        _err.catat("app.py · siapkan UNDO", e_i)
        sesudah = {kol: [] for kol in snap}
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
        _err.catat("app.py · _jalankan_undo_aksi", e_x)
        st.toast(f"⚠️ Sebagian data pendukung gagal dipulihkan: {e_x}", icon="⚠️")
    lorong_set = {f"{k}-{b}" for k, inf in lorong.items() for b in inf}
    try:
        kt.tandai_log_dibatalkan(supabase, TBL_LOG_MUTASI, meta.get('log_ids'), lorong_set)
    except Exception as e_l:
        _err.catat("app.py · _jalankan_undo_aksi", e_l)
        st.toast(f"⚠️ Log transaksi gagal ditandai batal: {e_l}", icon="⚠️")
    return True, ", ".join(sorted(lorong_set)) or "-"

# ==========================================================
# 5a. CEK GRUP LOT (1 shift = 1 grup untuk semua mesin) -> salah ketik lot ketahuan
# ==========================================================
_POLA_LOT_PRODUKSI = re.compile(r"^([1-9])([A-D])([1-3])(\d{6})$")


@st.cache_data(ttl=120, show_spinner=False)
def lot_produksi_shift_dari_data(shift: str, ddmmyy: str) -> list:
    """Semua lot produksi (stok rak + log) pada shift & tanggal itu."""
    lot_unik = set()
    for tbl in (TBL_STOK_RAK, TBL_LOG_MUTASI):
        try:
            res = supabase.table(tbl).select("lot_number").ilike("lot_number", f"%{shift}{ddmmyy}%").limit(3000).execute()
        except Exception:
            continue
        for r in res.data or []:
            for bagian in str(r.get("lot_number") or "").upper().split("+"):
                m = _POLA_LOT_PRODUKSI.match(bagian.strip())
                if m and m.group(3) == shift and m.group(4) == ddmmyy:
                    lot_unik.add(bagian.strip())
    return sorted(lot_unik)


def cek_grup_lot_admin(daftar_lot, key: str) -> bool:
    """
    Dalam 1 shift semua mesin memakai grup yang sama. Bila grup lot yang diisi berbeda dari grup lot lain
    di shift & tanggal itu -> tampilkan peringatan + centang konfirmasi. True = boleh lanjut simpan.
    """
    janggal = []
    for lot in daftar_lot or []:
        for bagian in str(lot or "").upper().split("+"):
            lot_c = re.sub(r"\s+", "", bagian)
            m = _POLA_LOT_PRODUKSI.match(lot_c)
            if not m:
                continue
            _, grup, shift, tgl = m.groups()
            hitung = {}
            for l_ada in lot_produksi_shift_dari_data(shift, tgl):
                if l_ada != lot_c:
                    hitung.setdefault(l_ada[1], []).append(l_ada)
            if not hitung:
                continue
            g_mayor, contoh = max(hitung.items(), key=lambda kv: len(kv[1]))
            if g_mayor != grup and len(hitung.get(grup, [])) < len(contoh):
                janggal.append(
                    f"Lot **{lot_c}**: shift {shift} tanggal {tgl[0:2]}/{tgl[2:4]}/{tgl[4:6]} dikerjakan grup "
                    f"**{g_mayor}** (lot {', '.join(contoh[:3])}). Anda isi grup **{grup}**."
                )
    if not janggal:
        return True
    st.warning("⚠️ **Cek grup lot, mungkin salah ketik.**\n\n" + "\n".join(f"- {j}" for j in janggal))
    return st.checkbox("Sudah dicek, lot sesuai label barang", key=key)


# ==========================================================
# 5b. INBOUND ADMIN DENGAN REKOMENDASI RAK (KONSEP LTIn, TANPA KUNCI SHIFT)
# ==========================================================
JENIS_INBOUND_ADMIN = {
    "🏭 Produksi Baru": {"kode": "REGULER", "jenis_log": "INBOUND (Admin)", "kategori": "INBOUND PRODUKSI", "fifo_retur": False},
    "🚛 Bongkaran Plant Lain": {"kode": "BONGKARAN", "jenis_log": "INBOUND BONGKARAN (Admin)", "kategori": "INBOUND BONGKARAN", "fifo_retur": True},
    "♻️ Pengembalian WIP": {"kode": "RETUR_WIP", "jenis_log": "PENGEMBALIAN WIP (Admin)", "kategori": "PENGEMBALIAN WIP", "fifo_retur": True},
    "🩺 OK Treatment": {"kode": "OK_TREATMENT", "jenis_log": "INBOUND OK TREATMENT (Admin)", "kategori": "INBOUND OK TREATMENT", "fifo_retur": True},
}


def _sidik_lorong(records_baris: list) -> tuple:
    """Sidik isi 1 lorong (urut Pallet Ke) untuk mendeteksi perubahan sejak rekomendasi dimuat."""
    urut = sorted([d for d in records_baris if is_valid_item(d)], key=lambda x: safe_float(x.get('Pallet Ke'), 0.0))
    return tuple(
        (clean_str(d.get('Part Number')).upper(), clean_str(d.get('Lot Number')), clean_str(d.get('Keterangan')))
        for d in urut
    )


def alokasi_greedy_inbound(daftar_rak: list, ada_campur: bool, qty_p: int, ada_pecahan: bool) -> tuple:
    """
    Sama dengan LTIn: isi rak sesuai urutan. Palet campur masuk pertama (rak pertama),
    lalu palet utuh, dan slot pecahan/eceran ikut di rak terakhir yang masih punya 1 slot.
    daftar_rak: [{"Kolom","Baris","SisaSlot",...}] -> (alokasi, sisa_belum_teralokasi_slot)
    """
    alokasi = []
    sisa_campur, sisa_utuh, sisa_pec = bool(ada_campur), int(qty_p), bool(ada_pecahan)
    for r in daftar_rak:
        if not sisa_campur and sisa_utuh == 0 and not sisa_pec:
            break
        kap = int(r.get("SisaSlot") or 0)
        if kap <= 0:
            continue
        ambil_cmp = 1 if sisa_campur else 0
        sisa_campur = False if ambil_cmp else sisa_campur
        kap -= ambil_cmp
        ambil_p = min(sisa_utuh, kap)
        sisa_utuh -= ambil_p
        kap -= ambil_p
        ambil_pec = 1 if (sisa_pec and sisa_utuh == 0 and kap >= 1) else 0
        if ambil_pec:
            sisa_pec = False
        if ambil_cmp or ambil_p or ambil_pec:
            alokasi.append({**r, "campur": bool(ambil_cmp), "qty_p": ambil_p, "pecahan": bool(ambil_pec)})
    kurang = (1 if sisa_campur else 0) + sisa_utuh + (1 if sisa_pec else 0)
    return alokasi, kurang


def format_keterangan_satuan(part_number, pecahan, eceran) -> str:
    """Keterangan pecahan dengan satuan asli (sama dengan tulisan LTIn), cth: 'Pecahan: 15 Dus | Eceran: 20 pcs'."""
    parts = []
    if safe_int(pecahan) > 0:
        parts.append(f"Pecahan: {safe_int(pecahan)} {_ak.get_satuan_kemasan(part_number)}")
    if safe_int(eceran) > 0:
        parts.append(f"Eceran: {safe_int(eceran)} pcs")
    return " | ".join(parts)


def render_inbound_rekomendasi_admin(reset_key: int):
    """Inbound admin: isi item, lot bebas (tanpa kunci shift), sistem merekomendasikan rak seperti LTIn."""
    try:
        from wms_core.algorithms import hitung_kandidat_rak_inbound
        from wms_core.db_store import lorong_ditandai
    except Exception as e_imp:
        _err.catat("app.py · render_inbound_rekomendasi_admin", e_imp)
        st.error(f"❌ Modul rekomendasi (wms_core) gagal dimuat: {e_imp}. Gunakan mode 📍 Pilih Rak Manual.")
        return

    df_master = load_master_produk()
    peta_label_produk = {}
    if not df_master.empty:
        for _, r_m in df_master.dropna(subset=['Nama Barang']).iterrows():
            pn_m = _ak.bersihkan_part(r_m.get('Part Number'))
            if pn_m and not _ak.is_luar_rak(pn_m):
                peta_label_produk[_ak.label_part(pn_m, clean_str(r_m.get('Nama Barang')))] = (
                    clean_str(r_m.get('Nama Barang')), pn_m
                )

    st.markdown("**1. Data Barang Masuk**")
    c_j1, c_j2 = st.columns([1, 2])
    with c_j1:
        jenis_lbl = st.selectbox("Jenis Inbound", list(JENIS_INBOUND_ADMIN.keys()), key=f"rk_jenis_{reset_key}")
    meta_jenis = JENIS_INBOUND_ADMIN[jenis_lbl]
    with c_j2:
        pilihan_barang = st.selectbox("Pilih Produk", ["-- Pilih Produk --"] + list(peta_label_produk.keys()), key=f"rk_produk_{reset_key}")
    if pilihan_barang not in peta_label_produk:
        st.info("Pilih produk terlebih dahulu. Produk di luar master: gunakan mode 📍 Pilih Rak Manual.")
        return
    in_produk, in_part = peta_label_produk[pilihan_barang]
    in_part = clean_str(in_part).upper()
    unit_per_plt = get_unit_per_pallet(df_master, in_part)
    sat = get_satuan_kemasan(in_part)
    isi_p, pcs_s = get_master_konversi(df_master, in_part)
    st.caption(
        f"{_ak.badge_kemasan(in_part)} | Kapasitas: **{unit_per_plt or '-'} {sat}/palet**"
        + (f" | {pcs_s:,} pcs/{sat}" if pcs_s else "")
    )

    # ---- Nomor Lot (bebas tanggal & shift, tidak dikunci jam sekarang) ----
    hari_ini = get_waktu_jkt().date()
    if meta_jenis["kode"] == "REGULER":
        cara_lot = st.radio(
            "Cara isi No. Lot", ["🧩 Rakit dari Mesin/Grup/Shift/Tanggal", "⌨️ Ketik Manual"],
            horizontal=True, key=f"rk_cara_lot_{reset_key}"
        )
        if cara_lot.startswith("🧩"):
            c_l1, c_l2, c_l3, c_l4 = st.columns(4)
            mesin = c_l1.selectbox("Mesin", ["1", "2", "3", "4", "5", "6"], key=f"rk_mesin_{reset_key}")
            grup = c_l2.selectbox("Grup", ["A", "B", "C", "D"], key=f"rk_grup_{reset_key}")
            shift = c_l3.selectbox("Shift", ["1", "2", "3"], key=f"rk_shift_{reset_key}")
            tgl_prod = c_l4.date_input("Tgl Produksi", value=hari_ini, max_value=hari_ini, key=f"rk_tgl_{reset_key}")
            in_lot = f"{mesin}{grup}{shift}{tgl_prod.strftime('%d%m%y')}"
            st.caption(f"No. Lot: **`{in_lot}`**")
        else:
            in_lot = clean_str(st.text_input("No. Lot", placeholder="Cth: 1A1201221", key=f"rk_lot_manual_{reset_key}"))
    elif meta_jenis["kode"] == "BONGKARAN":
        c_b1, c_b2 = st.columns(2)
        plant = clean_str(c_b1.text_input("Asal Plant", placeholder="Cth: Cikarang", key=f"rk_plant_{reset_key}"))
        tgl_dtg = c_b2.date_input("Tanggal Datang (FIFO)", value=hari_ini, max_value=hari_ini, key=f"rk_tgl_dtg_{reset_key}")
        in_lot = f"Bongkaran {plant} {tgl_dtg.strftime('%d%m%y')}" if plant else f"Bongkaran {tgl_dtg.strftime('%d%m%y')}"
        st.caption(f"No. Lot: **`{in_lot}`** (FIFO plant lain berdasarkan tanggal datang)")
    else:
        in_lot = clean_str(st.text_input("No. Lot (sesuai label barang)", placeholder="WAJIB DIISI", key=f"rk_lot_lain_{reset_key}"))

    # ---- Palet campur (opsional) + lanjutan palet murni lot utama ----
    pc = None
    ada_campur = st.checkbox(
        "🔀 Ada 1 Palet Campur 2 Lot (sambungan lot sebelumnya + lot ini)",
        key=f"rk_campur_{reset_key}"
    )
    if ada_campur:
        c_c1, c_c2, c_c3 = st.columns(3)
        lot_lama = clean_str(c_c1.text_input("No. Lot Lama (lot sebelumnya)", placeholder="Cth: 1A3151226", key=f"rk_lot_lama_{reset_key}"))
        max_cmp = max(1, unit_per_plt - 1) if unit_per_plt > 1 else 9999
        q_lama = int(c_c2.number_input(f"Isi Lot Lama ({sat})", min_value=1, max_value=max_cmp, value=1, step=1, key=f"rk_q_lama_{reset_key}"))
        def_baru = max(1, unit_per_plt - q_lama) if unit_per_plt > 1 else 1
        q_baru = int(c_c3.number_input(
            f"Isi Lot Ini ({sat})", min_value=1, value=def_baru, step=1, key=f"rk_q_baru_{reset_key}_{q_lama}"
        ))
        tot_cmp = q_lama + q_baru
        if lot_lama and in_lot and lot_lama.upper() == in_lot.upper():
            st.error("⚠️ Lot lama sama dengan lot ini. Jika 1 lot saja, matikan centang palet campur.")
        elif unit_per_plt > 0 and tot_cmp > unit_per_plt:
            st.error(f"⚠️ Isi palet campur {tot_cmp} {sat} melebihi kapasitas 1 palet ({unit_per_plt} {sat}).")
        elif lot_lama and in_lot:
            if parse_fifo_lot_key(lot_lama) > parse_fifo_lot_key(in_lot):
                st.warning("⚠️ Lot Lama terbaca lebih BARU dari lot ini. Pastikan urutannya benar.")
            penuh = unit_per_plt > 0 and tot_cmp == unit_per_plt
            pc = {
                "lot_lama": lot_lama, "qty_lama": q_lama, "lot_baru": in_lot, "qty_baru": q_baru,
                "lot_number": f"{lot_lama} + {in_lot}",
                "keterangan": "" if penuh else format_keterangan_satuan(in_part, tot_cmp, 0),
                "total": tot_cmp,
            }
            st.caption(f"📦 Palet campur `{pc['lot_number']}` = {q_lama} + {q_baru} = **{tot_cmp} {sat}**" + (" (palet penuh)" if penuh else " (pecahan)"))
        else:
            st.caption("Isi No. Lot Lama dan No. Lot ini.")

    st.markdown("**Palet murni lot ini**" + (" (lanjutan setelah palet campur)" if ada_campur else ""))
    c_q1, c_q2, c_q3 = st.columns(3)
    qty_p = int(c_q1.number_input("Palet UTUH", min_value=0, step=1, value=0 if ada_campur else 1, key=f"rk_qp_{reset_key}"))
    qty_d = int(c_q2.number_input(f"Sisa Pecahan ({sat})", min_value=0, step=1, value=0, key=f"rk_qd_{reset_key}"))
    qty_e = int(c_q3.number_input("Eceran (Pcs)", min_value=0, step=1, value=0, key=f"rk_qe_{reset_key}"))
    if unit_per_plt > 0 and qty_d >= unit_per_plt:
        st.warning(f"⚠️ Pecahan {qty_d} {sat} ≥ 1 palet penuh ({unit_per_plt}). Sebaiknya dihitung sebagai palet utuh.")

    c_s1, c_s2 = st.columns([1, 2])
    is_bk = meta_jenis["kode"] == "BONGKARAN"  # bongkaran di lapangan masuk dari depan
    sisi = c_s1.radio("Masuk dari", ["BELAKANG", "DEPAN"], index=1 if is_bk else 0, horizontal=True,
                      key=f"rk_sisi_{'bk_' if is_bk else ''}{reset_key}",
                      help="BELAKANG = sisi masuk normal. DEPAN = push-back dari sisi pintu keluar (bongkaran plant lain).")
    catatan = clean_str(c_s2.text_input("Catatan Rak (Opsional)", key=f"rk_cat_{reset_key}"))

    ada_pecahan = qty_d > 0 or qty_e > 0
    total_slot = (1 if pc else 0) + qty_p + (1 if ada_pecahan else 0)
    if not in_lot:
        st.info("Isi No. Lot terlebih dahulu.")
        return
    if ada_campur and not pc:
        return
    if total_slot == 0:
        st.info("Masukkan minimal 1 palet / pecahan.")
        return
    if not cek_grup_lot_admin([in_lot] + ([pc["lot_lama"]] if pc else []), key=f"rk_grup_ok_{reset_key}"):
        return

    # ---- 2. Rekomendasi Rak ----
    st.divider()
    st.markdown(f"**2. Rekomendasi Rak** — butuh **{total_slot} slot**, masuk dari **{sisi}**")
    cache_rek = st.session_state.get('in_rek_cache') or {}
    c_r1, c_r2 = st.columns([1, 2])
    with c_r1:
        if st.button("🔍 Muat Data Rak & Rekomendasi" if not cache_rek else "🔄 Muat Ulang Data Rak",
                     width="stretch", key=f"rk_muat_{reset_key}"):
            with st.spinner("Membaca seluruh rak..."):
                cache_rek = {"data": load_all_rak_from_supabase(), "waktu": get_waktu_jkt().strftime("%H:%M:%S")}
                st.session_state['in_rek_cache'] = cache_rek
    with c_r2:
        if cache_rek:
            st.caption(f"Data rak dimuat pukul **{cache_rek['waktu']} WIB**. Sebelum simpan, sistem mengecek ulang lorong tujuan.")
    if not cache_rek:
        st.info("Klik **Muat Data Rak & Rekomendasi** untuk melihat rak yang disarankan.")
        return

    df_kand = hitung_kandidat_rak_inbound(
        cache_rek["data"], in_produk, in_part,
        sisi_masuk=sisi, target_lot=in_lot,
        mode_fifo_retur=meta_jenis["fifo_retur"], qty_butuh=total_slot,
        mode_bongkaran=meta_jenis["kode"] == "BONGKARAN", lorong_ditutup=lorong_ditandai(),
    )
    if df_kand is None or df_kand.empty:
        st.error("❌ Tidak ada rak yang memenuhi aturan untuk item ini. Gunakan mode 📍 Pilih Rak Manual jika fisik masih muat.")
        return

    peta_kand = {r["Loc"]: r for r in df_kand.to_dict("records")}
    urutan_auto = list(peta_kand.keys())
    alok_auto, _ = alokasi_greedy_inbound([peta_kand[l] for l in urutan_auto], bool(pc), qty_p, ada_pecahan)
    loc_auto = [a["Loc"] for a in alok_auto]

    with st.expander("📋 Daftar kandidat rak (urutan prioritas sistem)", expanded=False):
        st.dataframe(
            df_kand[["Loc", "Status", "IsiEksisting", "SisaSlot"]].head(25).rename(
                columns={"Loc": "Rak", "IsiEksisting": "Isi Lorong", "SisaSlot": "Sisa Slot"}
            ),
            hide_index=True, width="stretch",
        )

    sig = f"{in_part}|{in_lot}|{sisi}|{total_slot}|{bool(pc)}|{meta_jenis['kode']}|{cache_rek['waktu']}"
    pilih_loc = st.multiselect(
        "Rak yang dipakai (urutan pilihan = urutan pengisian). Hapus rak untuk melewatinya.",
        options=urutan_auto, default=loc_auto,
        key=f"rk_pilih_{reset_key}_{abs(hash(sig))}",
    )
    alokasi, kurang = alokasi_greedy_inbound([peta_kand[l] for l in pilih_loc], bool(pc), qty_p, ada_pecahan)
    beda_rekomendasi = [a["Loc"] for a in alokasi] != loc_auto

    if not alokasi:
        st.warning("Pilih minimal 1 rak.")
        return
    for i, al in enumerate(alokasi, 1):
        teks = []
        if al["campur"]:
            teks.append("1 Palet Campur")
        if al["qty_p"]:
            teks.append(f"{al['qty_p']} Palet")
        if al["pecahan"]:
            teks.append(" + ".join(x for x in [f"{qty_d} {sat}" if qty_d else "", f"{qty_e} Pcs" if qty_e else ""] if x))
        sisa_setelah = int(al["SisaSlot"]) - (int(al["campur"]) + al["qty_p"] + int(al["pecahan"]))
        st.markdown(
            f"{i}. 📍 **RAK {al['Loc']}** — isi dari {sisi}: **{' + '.join(teks)}**  \n"
            f"<span style='font-size:12px;opacity:0.8'>{al['Status']} | {al['IsiEksisting']} | sisa setelah diisi: {sisa_setelah} slot</span>",
            unsafe_allow_html=True,
        )
    if kurang > 0:
        st.error(f"❌ Rak terpilih kurang {kurang} slot. Tambahkan rak lain di pilihan atas.")
        return
    if beda_rekomendasi:
        st.caption("✋ Urutan/pilihan rak diubah dari rekomendasi sistem — akan dicatat di log.")

    # ---- 3. Simpan ----
    if not st.button("🚀 Simpan Inbound", type="primary", width="stretch", key=f"rk_simpan_{reset_key}"):
        return

    data_lama = cache_rek["data"]
    kolom_terlibat = sorted({clean_str(a["Kolom"]).upper() for a in alokasi})
    backup, tersimpan = {}, []
    try:
        with st.spinner("Menyimpan ke rak (Supabase)..."):
            hasil_per_kolom = {}
            for kol in kolom_terlibat:
                fresh = load_kolom_from_supabase(kol)
                backup[kol] = copy.deepcopy(fresh)
                working = [d for d in copy.deepcopy(fresh) if is_valid_item(d)]
                for al in [a for a in alokasi if clean_str(a["Kolom"]).upper() == kol]:
                    b = safe_int(al["Baris"])
                    lorong_now = [d for d in working if is_same_baris(d, b)]
                    lorong_saat_cari = [d for d in data_lama if clean_str(d.get('Kolom')).upper() == kol and is_same_baris(d, b)]
                    if _sidik_lorong(lorong_now) != _sidik_lorong(lorong_saat_cari):
                        raise RuntimeError(
                            f"Isi Rak {kol}-{b} berubah sejak rekomendasi dimuat (ada transaksi lain). "
                            f"Klik 🔄 Muat Ulang Data Rak lalu simpan lagi."
                        )
                    baru = []
                    if al["campur"]:
                        baru.append({
                            'Kolom': kol, 'Baris': float(b), 'Pallet Ke': 0.0,
                            'Part Number': in_part, 'Lot Number': pc["lot_number"], 'Nama Produk': in_produk,
                            'Status': 'Terisi', 'Keterangan': pc["keterangan"],
                            'Catatan': upsert_tag_campur_in_catatan(catatan, pc["lot_lama"], pc["qty_lama"], pc["lot_baru"], pc["qty_baru"]),
                            'Approval QC': '', 'Jadwal Kirim': '', 'Target Penerima': ''
                        })
                    for _ in range(al["qty_p"]):
                        baru.append({
                            'Kolom': kol, 'Baris': float(b), 'Pallet Ke': 0.0,
                            'Part Number': in_part, 'Lot Number': in_lot, 'Nama Produk': in_produk,
                            'Status': 'Terisi', 'Keterangan': '', 'Catatan': catatan,
                            'Approval QC': '', 'Jadwal Kirim': '', 'Target Penerima': ''
                        })
                    if al["pecahan"]:
                        baru.append({
                            'Kolom': kol, 'Baris': float(b), 'Pallet Ke': 0.0,
                            'Part Number': in_part, 'Lot Number': in_lot, 'Nama Produk': in_produk,
                            'Status': 'Terisi', 'Keterangan': format_keterangan_satuan(in_part, qty_d, qty_e), 'Catatan': catatan,
                            'Approval QC': '', 'Jadwal Kirim': '', 'Target Penerima': ''
                        })
                    lorong_urut = sorted(lorong_now, key=lambda x: safe_float(x.get('Pallet Ke'), 0.0))
                    gabung = (baru + lorong_urut) if sisi == "DEPAN" else (lorong_urut + baru)
                    gabung = update_bayangan_baris(gabung, kol, b)
                    working = [d for d in working if not is_same_baris(d, b)] + gabung
                hasil_per_kolom[kol] = working

            simpan_beberapa_kolom([
                (kol, hasil_per_kolom[kol], st.session_state['kolom_versions'].get(kol)) for kol in kolom_terlibat
            ])
            tersimpan = list(kolom_terlibat)

            # Log per rak: palet campur & palet murni dicatat terpisah (agar Reversal per lot tetap bisa)
            sisi_lbl = "DEPAN (Push-Back)" if sisi == "DEPAN" else "BELAKANG (Normal)"
            ket_dasar = f"Sisi: {sisi_lbl} | Jenis: {jenis_lbl} | Input Admin (rekomendasi sistem)"
            if beda_rekomendasi:
                ket_dasar += " | ✋ Rak dipilih ulang oleh admin"
            if catatan:
                ket_dasar += f" | Catatan: {catatan}"
            ringkas = []
            for al in alokasi:
                k_a, b_a = clean_str(al["Kolom"]).upper(), safe_int(al["Baris"])
                det_awal = f"Masuk Rak {k_a}-{b_a} | {ket_dasar} | Status rak: {al['Status']}"
                bagian = []
                if al["campur"]:
                    penuh = pc["keterangan"] == ""
                    det_c = f"{det_awal} | Campur: {pc['lot_lama']} ({pc['qty_lama']} {sat}) + {pc['lot_baru']} ({pc['qty_baru']} {sat})"
                    catat_log_mutasi(
                        meta_jenis["jenis_log"], k_a, b_a, in_produk, in_part, pc["lot_number"],
                        1 if penuh else 0, 0 if penuh else pc["total"], 0,
                        keterangan=det_c, tujuan_kategori=f"{meta_jenis['kategori']} (Campur 2 Lot)",
                        detail_sistem=det_c, total_pcs=pc["total"] * pcs_s if pcs_s else 0,
                    )
                    bagian.append("1P Campur")
                if al["qty_p"] or al["pecahan"]:
                    d_log = qty_d if al["pecahan"] else 0
                    e_log = qty_e if al["pecahan"] else 0
                    tot_pcs = (al["qty_p"] * isi_p + d_log * pcs_s + e_log) if isi_p > 0 else e_log
                    catat_log_mutasi(
                        meta_jenis["jenis_log"], k_a, b_a, in_produk, in_part, in_lot,
                        al["qty_p"], d_log, e_log,
                        keterangan=det_awal, tujuan_kategori=meta_jenis["kategori"],
                        detail_sistem=det_awal, total_pcs=tot_pcs,
                    )
                    if al["qty_p"]:
                        bagian.append(f"{al['qty_p']}P")
                    if al["pecahan"]:
                        bagian.append(" + ".join(x for x in [f"{qty_d} {sat}" if qty_d else "", f"{qty_e} Pcs" if qty_e else ""] if x))
                ringkas.append(f"{k_a}-{b_a} ({' + '.join(bagian)})")
    except Exception as e:
        st.error(f"❌ Gagal menyimpan inbound: {e}" + (
            " Barang SUDAH masuk rak, tetapi riwayatnya belum lengkap. Jangan simpan ulang." if tersimpan else ""))
        return

    clear_all_rak_caches()
    st.session_state['in_rek_cache'] = None
    teks_campur = f"1 Palet Campur ({pc['lot_number']}) + " if pc else ""
    teks_pec = " + ".join(x for x in [f"{qty_d} {sat}" if qty_d else "", f"{qty_e} Pcs" if qty_e else ""] if x)
    st.session_state.update({
        'undo_dict': backup,
        'action_msg': (
            f"{jenis_lbl} {in_produk} ({in_part}) | Lot {in_lot} | "
            f"{teks_campur}{qty_p} Palet{(' + ' + teks_pec) if teks_pec else ''} | "
            f"Masuk dari {sisi} | Rak: {', '.join(ringkas)}"
        ),
        'action_status': 'DONE',
        'kor_dicari': False,
        'relok_dicari': False,
    })
    st.session_state['form_reset_counter'] += 1
    st.rerun()


# ==========================================================
# 6. SIDEBAR NAVIGASI, KUOTA & MONITOR STORAGE SUPABASE
# ==========================================================
st.sidebar.markdown("### ⚙️ Kontrol Sistem")
if st.sidebar.button("🔄 Reload Master Data CSV", width="stretch"):
    st.cache_data.clear()
    st.toast("Master Data berhasil diperbarui dari GitHub!", icon="✅")
    st.rerun()

st.sidebar.divider()
st.sidebar.markdown("### 📊 Monitor Query Sesi Ini")
u_col1, u_col2, u_col3 = st.sidebar.columns(3)
u_col1.metric("Read", st.session_state['sb_usage']['read'])
u_col2.metric("Write", st.session_state['sb_usage']['write'])
u_col3.metric("Delete", st.session_state['sb_usage']['delete'])
st.sidebar.caption("Supabase Free Plan: **Unlimited API Requests**.")

if st.sidebar.button("Reset Counter Sesi", width="stretch"):
    st.session_state['sb_usage'] = {'read': 0, 'write': 0, 'delete': 0}
    st.rerun()

st.sidebar.divider()
st.sidebar.markdown("### 💾 Monitor Storage (Supabase 500 MB)")

if st.session_state['doc_sizes']:
    for d_name, b_size in sorted(st.session_state['doc_sizes'].items()):
        kb_size = b_size / 1024
        st.sidebar.caption(f"🟢 **{d_name}**: `{b_size:,}` B ({kb_size:.1f} KB)")
else:
    st.sidebar.caption("Belum ada kolom rak yang diakses pada sesi ini.")

if st.sidebar.button("📏 Cek Total Storage (Rak + Log)", width="stretch"):
    load_all_rak_from_supabase()
    total_rak_b = sum(st.session_state['doc_sizes'].values())
    st.session_state['total_rak_bytes'] = total_rak_b

    try:
        cnt_res = supabase.table(TBL_LOG_MUTASI).select("id", count="exact").limit(1).execute()
        log_sb_usage('read', 1)
        jml_log = safe_int(cnt_res.count, 0)
        st.session_state['total_log_docs'] = jml_log
        st.session_state['total_log_bytes'] = jml_log * 450
    except Exception:
        st.session_state['total_log_docs'] = 0
        st.session_state['total_log_bytes'] = 0

    st.rerun()

if 'total_rak_bytes' in st.session_state:
    tot_rak = st.session_state['total_rak_bytes']
    tot_log = st.session_state.get('total_log_bytes', 0)
    jml_log_docs = st.session_state.get('total_log_docs', 0)
    grand_tot_b = tot_rak + tot_log
    persen_sb = (grand_tot_b / LIMIT_SUPABASE_BYTES) * 100

    st.sidebar.info(
        f"**1. Rak Utama (`{TBL_STOK_RAK}`):** `{tot_rak:,}` B ({tot_rak / (1024*1024):.2f} MB)\n\n"
        f"**2. Log Mutasi ({jml_log_docs:,} Baris):** ~`{tot_log:,}` B ({tot_log / (1024*1024):.2f} MB)\n\n"
        f"**Total Gabungan:** `{grand_tot_b / (1024*1024):.2f} MB` (**{persen_sb:.3f}%** dari 500 MB Supabase)"
    )

st.sidebar.divider()
st.sidebar.button("🚪 Logout", on_click=lambda: st.session_state.update({'logged_in': False}), width="stretch")

# ==========================================================
# 7. HEADER & NOTIFIKASI UNDO
# ==========================================================
st.title("📝 RMS HDI MJS · Admin (Inbound, Outbound & Relokasi)")
st.caption(f"Alat khusus PPIC. Terhubung ke database: **Supabase PostgreSQL (`{TBL_STOK_RAK}`)**")

if st.session_state['action_status'] in ['DONE', 'DONE_NO_UNDO']:
    st.toast(f"Berhasil: {st.session_state['action_msg']}", icon="✅")

if st.session_state['action_status'] == 'DONE' and st.session_state.get('undo_dict'):
    meta_u = st.session_state.get('undo_meta')
    if not meta_u or meta_u.get('tanda') != _tanda_undo_aksi():
        _ikat_undo_aksi()
else:
    # Tidak ada aksi yang bisa di-UNDO: id log yang terkumpul tidak dipakai lagi
    st.session_state['_log_ids_aksi'] = []

def render_rak_belum_diinput():
    """Rak yang ditandai operator: barang bongkaran sudah naik, part number / inputnya belum ada."""
    try:
        from wms_core.db_store import lepas_tanda_rak, lorong_ditandai
        tanda = lorong_ditandai()
    except Exception:
        return
    if not tanda:
        return
    with st.expander(f"📌 {len(tanda)} rak terisi, belum diinput", expanded=False):
        st.caption("Tanda hilang sendiri setelah barang bongkarannya diinput ke rak itu.")
        for loc, x in tanda.items():
            c1, c2 = st.columns([5, 1])
            c1.markdown(f"**{x['baris']}{x['kolom']}** · {x['barang']} · ±{x['palet']} palet · {x['detail']} · oleh {x['operator']}")
            if c2.button("Lepas", key=f"lepas_tanda_{loc}", width="stretch"):
                lepas_tanda_rak(x["kolom"], x["baris"], "Admin")
                st.rerun()


# Wadah ini SELALU ada (walau kosong) supaya posisi st.tabs di bawahnya tidak bergeser saat notifikasi
# muncul/hilang. Kalau bergeser, Streamlit membuka lagi tab pertama setiap kali selesai simpan.
with st.container():
    render_rak_belum_diinput()
    if st.session_state['action_status'] == 'DONE' and st.session_state.get('undo_dict'):
        with st.container(border=True):
            st.success(f"✅ **Sukses:** {st.session_state['action_msg']}")
            c1, c2, c3 = st.columns([2, 1, 1])
            with c1:
                st.caption("Jika terjadi kesalahan input, Anda bisa mengembalikan lorong yang diubah aksi ini ke kondisi sebelumnya.")
            with c2:
                if st.button("🔙 UNDO AKSI INI", type="primary", width="stretch"):
                    with st.spinner("Memulihkan data ke kondisi semula..."):
                        pesan_batal = st.session_state['action_msg']
                        ok_undo, info_undo = _jalankan_undo_aksi()
                        if not ok_undo:
                            st.session_state['undo_gagal_msg'] = info_undo
                        else:
                            clear_all_rak_caches()
                            st.session_state['undo_dict'] = {}
                            st.session_state['undo_meta'] = None
                            st.session_state['undo_gagal_msg'] = ""
                            st.session_state['action_status'] = 'UNDONE'
                            catat_log_mutasi(
                                "PEMBATALAN (UNDO)", info_undo, "ALL",
                                "Koreksi Sistem", "-", "-", 0, 0, 0,
                                keterangan=f"Membatalkan: {pesan_batal}",
                                tujuan_kategori="UNDO TRANSAKSI",
                                detail_sistem=f"Membatalkan: {pesan_batal}"
                            )
                        st.rerun()
            with c3:
                if st.button("Tutup & Lanjut Input", width="stretch"):
                    st.session_state['undo_dict'] = {}
                    st.session_state['undo_meta'] = None
                    st.session_state['undo_gagal_msg'] = ""
                    st.session_state['action_status'] = None
                    st.rerun()
            if st.session_state.get('undo_gagal_msg'):
                st.error(st.session_state['undo_gagal_msg'])

    elif st.session_state['action_status'] == 'DONE_NO_UNDO':
        with st.container(border=True):
            st.success(f"✅ **Sukses:** {st.session_state['action_msg']}")
            if st.button("Tutup Pesan Ini"):
                st.session_state['action_status'] = None
                st.rerun()

    elif st.session_state['action_status'] == 'UNDONE':
        with st.container(border=True):
            st.warning("⏪ **Berhasil dibatalkan.** Stok, pecahan dus/sak, dan catatan telah kembali persis seperti semula.")
            if st.button("Tutup Pesan", width="stretch"):
                st.session_state['action_status'] = None
                st.rerun()

# ==========================================================
# 8. TABS MENU UTAMA (8 TAB OPERASIONAL)
# ==========================================================
tab1, tab2, tab3, tab4, tab5, tab6, tab7, tab8 = st.tabs([
    "📥 1. Inbound", "📤 2. Outbound", "⚙️ 3. Audit & Backup",
    "📊 4. Log Mutasi", "🚀 5. Sync CSV", "🔄 6. Relokasi",
    "✏️ 7. Koreksi", "🖨️ 8. Cetak Racking"
])

# ----------------------------------------------------------
# TAB 1: INBOUND (DENGAN CHECKBOX PALET CAMPUR 2 LOT)
# ----------------------------------------------------------
with tab1:
    st.header("Input Barang Masuk")
    reset_key = st.session_state['form_reset_counter']

    mode_inbound_admin = st.radio(
        "Mode Inbound",
        ["🎯 Rekomendasi Sistem", "📍 Pilih Rak Manual"],
        horizontal=True, key="in_mode_admin",
        help="Rekomendasi: isi barang & lot dulu, sistem memilih rak. Manual: pilih rak sendiri dulu (untuk koreksi / kondisi khusus).",
    )
    if mode_inbound_admin.startswith("🎯"):
        render_inbound_rekomendasi_admin(reset_key)
    else:
        col_in1, col_in2 = st.columns([1, 2])
        with col_in1:
            st.markdown("**1. Pilih Lokasi Rak Tujuan**")
            in_kolom = st.selectbox("Lokasi Kolom", KOLOM_OPTIONS, key="in_kolom").split(" ")[0]
            in_baris = st.number_input("Nomor Baris (Inbound)", min_value=1, max_value=29, value=1)
            if st.button("🔍 Cek Status Rak", width="stretch"):
                st.session_state.update({'in_lokasi_dicari': True, 'in_k_pilih': in_kolom, 'in_b_pilih': in_baris})
                fetch_kolom_cached(in_kolom, 'cache_in_data', force_refresh=True)

        with col_in2:
            if st.session_state['in_lokasi_dicari']:
                k_pilih, b_pilih = st.session_state['in_k_pilih'], st.session_state['in_b_pilih']
                all_data_raw = fetch_kolom_cached(k_pilih, 'cache_in_data', force_refresh=False)
                baris_data_preview = get_baris_records(all_data_raw, b_pilih, only_valid=True)

                max_slot_display = get_max_slot(k_pilih, b_pilih, baris_data_preview)
                current_qty = len(baris_data_preview)
                sisa_ruang = max_slot_display - current_qty

                st.markdown(f"**📦 Status Rak {k_pilih}-{b_pilih} | Terisi: `{current_qty}` / `{max_slot_display}` (Sisa Ruang: `{sisa_ruang}` Slot)**")
                if baris_data_preview:
                    df_baris = pd.DataFrame(baris_data_preview)
                    df_baris['Pallet Ke'] = pd.to_numeric(df_baris['Pallet Ke'], errors='coerce')
                    df_baris = df_baris.sort_values('Pallet Ke', ascending=True)
                    kolom_tersedia = [
                        c for c in ['Pallet Ke', 'Part Number', 'Nama Produk', 'Lot Number', 'Keterangan', 'Catatan', 'Approval QC', 'Jadwal Kirim', 'Target Penerima']
                        if c in df_baris.columns
                    ]
                    st.dataframe(df_baris[kolom_tersedia], hide_index=True, height=150)
                else:
                    st.info("Rak ini masih kosong. Siap diisi penuh!")

                st.divider()
                st.markdown(f"**2. Eksekusi Inbound (Tujuan: {k_pilih}-{b_pilih})**")

                df_master = load_master_produk()
                # Pilihan produk selalu memuat Part Number (nama produk bisa sama untuk part berbeda, mis. MJS vs CK1)
                peta_label_produk = {}
                if not df_master.empty:
                    for _, r_m in df_master.dropna(subset=['Nama Barang']).iterrows():
                        pn_m = _ak.bersihkan_part(r_m.get('Part Number'))
                        if pn_m and not _ak.is_luar_rak(pn_m):
                            peta_label_produk[_ak.label_part(pn_m, clean_str(r_m.get('Nama Barang')))] = (
                                clean_str(r_m.get('Nama Barang')), pn_m
                            )
                pilihan_barang = st.selectbox("Pilih Produk", ["-- Ketik Manual --"] + list(peta_label_produk.keys()))

                if pilihan_barang != "-- Ketik Manual --" and pilihan_barang in peta_label_produk:
                    in_produk, part_terpilih = peta_label_produk[pilihan_barang]
                    in_part = st.text_input("Part Number (Auto-fill)", value=part_terpilih, disabled=True)
                else:
                    in_produk = st.text_input("Nama Produk (Ketik Manual)")
                    in_part = st.text_input("Part Number (Ketik Manual)")

                pn_cek_preview = clean_str(in_part).upper()
                unit_per_plt_prev = get_unit_per_pallet(df_master, pn_cek_preview) if pn_cek_preview else 0
                sat_prev = get_satuan_kemasan(pn_cek_preview) if pn_cek_preview else "qty"

                # CHECKBOX EKSPLISIT PALET CAMPUR 2 LOT
                is_palet_campur = st.checkbox(
                    "🔀 Palet Campur 2 Lot (1 Palet fisik berisi gabungan 2 No. Lot berbeda)",
                    value=False,
                    key=f"in_chk_campur_{reset_key}"
                )

                in_lot = ""
                in_lot_1, in_lot_2 = "", ""
                in_qty_1, in_qty_2 = 0, 0
                in_qty, in_pecahan, in_eceran = 0, 0, 0

                if is_palet_campur:
                    st.caption(
                        f"Masukkan komposisi 2 Lot di dalam **1 papan palet** ini"
                        + (f" (Kapasitas penuh: **{unit_per_plt_prev} {sat_prev}/palet**)." if unit_per_plt_prev > 0 else ".")
                    )
                    c_cmp1, c_cmp2 = st.columns(2)
                    with c_cmp1:
                        in_lot_1 = st.text_input("No. Lot 1 (Lot Lama / Pertama)", placeholder="Cth: 1A101226", key=f"in_lot1_{reset_key}")
                        in_qty_1 = st.number_input(f"Jumlah Lot 1 ({sat_prev})", min_value=1, step=1, value=1, key=f"in_qty1_{reset_key}")
                    with c_cmp2:
                        in_lot_2 = st.text_input("No. Lot 2 (Lot Baru / Kedua)", placeholder="Cth: 2A111226", key=f"in_lot2_{reset_key}")
                        in_qty_2 = st.number_input(f"Jumlah Lot 2 ({sat_prev})", min_value=1, step=1, value=1, key=f"in_qty2_{reset_key}")

                    tot_campur_preview = in_qty_1 + in_qty_2
                    if unit_per_plt_prev > 0:
                        if tot_campur_preview > unit_per_plt_prev:
                            st.error(f"⚠️ Total gabungan ({tot_campur_preview} {sat_prev}) melebihi kapasitas 1 palet penuh ({unit_per_plt_prev} {sat_prev})!")
                        elif tot_campur_preview == unit_per_plt_prev:
                            st.success(f"✅ Total gabungan: **{tot_campur_preview} {sat_prev}** (Pas 1 Palet Utuh Campur 2 Lot).")
                        else:
                            st.info(f"📦 Total gabungan: **{tot_campur_preview} / {unit_per_plt_prev} {sat_prev}** (1 Slot Palet Pecahan Campur 2 Lot).")

                    st.markdown("**Lanjutan palet murni Lot Baru (opsional)** — isi jika setelah palet campur masih ada palet lot baru")
                    col_lj1, col_lj2, col_lj3 = st.columns(3)
                    with col_lj1:
                        in_qty = st.number_input("Palet UTUH Lot Baru", min_value=0, step=1, value=0, key=f"in_qty_lanjut_{reset_key}")
                    with col_lj2:
                        in_pecahan = st.number_input("Sisa Pecahan Lot Baru (Dus/Sak)", min_value=0, step=1, value=0, key=f"in_pec_lanjut_{reset_key}")
                    with col_lj3:
                        in_eceran = st.number_input("Eceran Lot Baru (Pcs)", min_value=0, step=1, value=0, key=f"in_ec_lanjut_{reset_key}")
                else:
                    in_lot = st.text_input("No. Lot Produksi / Mesin Shift", placeholder="WAJIB DIISI", key=f"in_lot_input_{reset_key}")

                    col_qty1, col_qty2, col_qty3 = st.columns(3)
                    with col_qty1:
                        in_qty = st.number_input("Pallet Masuk UTUH", min_value=0, step=1, value=1, key=f"in_qty_input_{reset_key}")
                    with col_qty2:
                        in_pecahan = st.number_input("Sisa Pecahan (Dus/Sak)", min_value=0, step=1, value=0, key=f"in_pecahan_input_{reset_key}")
                    with col_qty3:
                        in_eceran = st.number_input("Eceran (Pcs)", min_value=0, step=1, value=0, key=f"in_eceran_input_{reset_key}")

                in_catatan_ops = st.text_input("Catatan Rak (Opsional)", placeholder="Cth: Titipan Produksi / Retur", key=f"in_cat_input_{reset_key}")
                is_bk_man = clean_str(in_lot).upper().startswith(("BONGKARAN", "BNGKARAN"))  # bongkaran masuk dari depan
                in_dari_depan = st.checkbox("📥 Masukkan dari DEPAN Rak (Push-back)", value=is_bk_man,
                                            key=f"in_pushback_{'bk_' if is_bk_man else ''}{reset_key}")

                # Opsi opsional jika di rak tujuan sudah ada palet pecahan & ingin digabung
                kandidat_pecahan_rak = []
                if not is_palet_campur and pn_cek_preview and in_pecahan > 0 and in_eceran == 0 and not in_dari_depan:
                    for d_ex in sorted(baris_data_preview, key=lambda x: safe_float(x.get('Pallet Ke'), 0.0)):
                        if (
                            clean_str(d_ex.get('Part Number')).upper() == pn_cek_preview
                            and clean_str(d_ex.get('Jadwal Kirim')) == ""
                            and 'Pecahan' in clean_str(d_ex.get('Keterangan'))
                            and 'Eceran' not in clean_str(d_ex.get('Keterangan'))
                        ):
                            ex_p_cnt, _ = parse_keterangan(d_ex.get('Keterangan'))
                            ex_lots_list = extract_individual_lots(d_ex.get('Lot Number'))
                            lot_in_clean = clean_str(in_lot)
                            muat_kap = (unit_per_plt_prev == 0) or ((ex_p_cnt + in_pecahan) <= unit_per_plt_prev)
                            muat_lot = (
                                len(ex_lots_list) == 1
                                or (len(ex_lots_list) == 2 and lot_in_clean and any(l.upper() == lot_in_clean.upper() for l in ex_lots_list))
                            )
                            if muat_kap and muat_lot:
                                kandidat_pecahan_rak.append(d_ex)

                gabung_pecahan_target_idx = None
                if kandidat_pecahan_rak:
                    opsi_gabung_labels = ["-- Buat Slot Palet Pecahan Baru (Terpisah) --"] + [
                        f"Gabung ke Palet Ke-{safe_int(x.get('Pallet Ke'))} | Lot: {clean_str(x.get('Lot Number'))} ({parse_keterangan(x.get('Keterangan'))[0]} + {in_pecahan} = {parse_keterangan(x.get('Keterangan'))[0] + in_pecahan} {sat_prev})"
                        for x in kandidat_pecahan_rak
                    ]
                    pilih_gabung_lbl = st.selectbox(
                        "🔀 Ditemukan Palet Pecahan di Rak (Opsional Gabung):",
                        options=opsi_gabung_labels,
                        key=f"in_gabung_pecahan_sel_{reset_key}"
                    )
                    if pilih_gabung_lbl != opsi_gabung_labels[0]:
                        sel_idx = opsi_gabung_labels.index(pilih_gabung_lbl) - 1
                        gabung_pecahan_target_idx = safe_int(kandidat_pecahan_rak[sel_idx].get('Pallet Ke'))

                grup_ok_in = cek_grup_lot_admin(
                    [in_lot_1, in_lot_2] if is_palet_campur else [in_lot], key=f"in_grup_ok_{reset_key}"
                )
                if st.button("🚀 Simpan Inbound", type="primary", width="stretch", disabled=not grup_ok_in):
                    in_part_clean = clean_str(in_part).upper()
                    in_produk_clean = clean_str(in_produk)
                    in_cat_final = clean_str(in_catatan_ops)
                    unit_per_plt_save = get_unit_per_pallet(df_master, in_part_clean)

                    # Validasi berdasarkan mode (Campur 2 Lot vs Normal)
                    valid_input = True
                    if not in_produk_clean or not in_part_clean:
                        st.error("⚠️ Nama Produk dan Part Number wajib diisi!")
                        valid_input = False
                    elif is_palet_campur:
                        l1_c = clean_str(in_lot_1)
                        l2_c = clean_str(in_lot_2)
                        tot_cmp = safe_int(in_qty_1) + safe_int(in_qty_2)
                        if not l1_c or not l2_c or l1_c == "-" or l2_c == "-":
                            st.error("⚠️ Kedua No. Lot (Lot 1 dan Lot 2) wajib diisi!")
                            valid_input = False
                        elif l1_c.upper() == l2_c.upper():
                            st.error("⚠️ Lot 1 dan Lot 2 sama! Jika 1 lot saja, hilangkan centang 'Palet Campur 2 Lot'.")
                            valid_input = False
                        elif unit_per_plt_save > 0 and tot_cmp > unit_per_plt_save:
                            st.error(f"❌ Total gabungan ({tot_cmp}) melebihi kapasitas 1 palet penuh ({unit_per_plt_save})!")
                            valid_input = False
                    else:
                        in_lot_final = clean_str(in_lot)
                        if not in_lot_final or in_lot_final == "-":
                            st.error("⚠️ No. Lot bersifat WAJIB DIISI!")
                            valid_input = False
                        elif in_qty == 0 and in_pecahan == 0 and in_eceran == 0:
                            st.error("⚠️ Masukkan minimal 1 Qty!")
                            valid_input = False

                    if valid_input:
                        with st.spinner("Menyusun data ke dalam rak (Supabase)..."):
                            try:
                                fresh_raw = load_kolom_from_supabase(k_pilih)
                                ver_kol = st.session_state['kolom_versions'].get(k_pilih)
                                working_raw = copy.deepcopy(fresh_raw)

                                all_data = [
                                    d for d in working_raw
                                    if not (is_same_baris(d, b_pilih) and not is_valid_item(d))
                                ]
                                baris_data_actual = get_baris_records(all_data, b_pilih, only_valid=False)
                                lain_data_actual = [d for d in all_data if not is_same_baris(d, b_pilih)]

                                isi_p, pcs_s = get_master_konversi(df_master, in_part_clean)

                                if is_palet_campur:
                                    l_lama, q_lama = clean_str(in_lot_1), safe_int(in_qty_1)
                                    l_baru, q_baru = clean_str(in_lot_2), safe_int(in_qty_2)
                                    # Urutkan FIFO agar lot lebih lama tetap di kiri
                                    if parse_fifo_lot_key(l_baru) < parse_fifo_lot_key(l_lama):
                                        l_lama, q_lama, l_baru, q_baru = l_baru, q_baru, l_lama, q_lama

                                    tot_dus_campur = q_lama + q_baru
                                    lot_gabungan_str = f"{l_lama} + {l_baru}"
                                    cat_gabungan_str = upsert_tag_campur_in_catatan(in_cat_final, l_lama, q_lama, l_baru, q_baru)
                                    ket_gabungan_str = "" if (unit_per_plt_save > 0 and tot_dus_campur == unit_per_plt_save) else format_keterangan(tot_dus_campur, 0)

                                    new_records = [{
                                        'Kolom': k_pilih, 'Baris': float(b_pilih), 'Pallet Ke': 0.0,
                                        'Part Number': in_part_clean, 'Lot Number': lot_gabungan_str, 'Nama Produk': in_produk_clean,
                                        'Status': 'Terisi', 'Keterangan': ket_gabungan_str, 'Catatan': cat_gabungan_str,
                                        'Approval QC': '', 'Jadwal Kirim': '', 'Target Penerima': ''
                                    }]
                                    # Lanjutan palet murni lot baru: setelah palet campur (urutan DEPAN -> BELAKANG)
                                    lj_p, lj_d, lj_e = safe_int(in_qty), safe_int(in_pecahan), safe_int(in_eceran)
                                    for _ in range(lj_p):
                                        new_records.append({
                                            'Kolom': k_pilih, 'Baris': float(b_pilih), 'Pallet Ke': 0.0,
                                            'Part Number': in_part_clean, 'Lot Number': l_baru, 'Nama Produk': in_produk_clean,
                                            'Status': 'Terisi', 'Keterangan': '', 'Catatan': in_cat_final,
                                            'Approval QC': '', 'Jadwal Kirim': '', 'Target Penerima': ''
                                        })
                                    if lj_d > 0 or lj_e > 0:
                                        new_records.append({
                                            'Kolom': k_pilih, 'Baris': float(b_pilih), 'Pallet Ke': 0.0,
                                            'Part Number': in_part_clean, 'Lot Number': l_baru, 'Nama Produk': in_produk_clean,
                                            'Status': 'Terisi', 'Keterangan': format_keterangan(lj_d, lj_e), 'Catatan': in_cat_final,
                                            'Approval QC': '', 'Jadwal Kirim': '', 'Target Penerima': ''
                                        })

                                    baris_sorted = sorted(baris_data_actual, key=lambda x: safe_float(x.get('Pallet Ke'), 0.0))
                                    combined_baris = (new_records + baris_sorted) if in_dari_depan else (baris_sorted + new_records)
                                    combined_baris = update_bayangan_baris(combined_baris, k_pilih, b_pilih)

                                    save_kolom_to_supabase(k_pilih, lain_data_actual + combined_baris, expected_version=ver_kol)

                                    tot_in_pcs = (tot_dus_campur * pcs_s) if pcs_s > 0 else 0
                                    log_pal = 1 if (unit_per_plt_save > 0 and tot_dus_campur == unit_per_plt_save) else 0
                                    log_pec = 0 if log_pal == 1 else tot_dus_campur
                                    sisi_lbl = "Push-Back (Depan)" if in_dari_depan else "Normal (Belakang)"
                                    sat_log = get_satuan_kemasan(in_part_clean)
                                    det_in = (
                                        f"Masuk Rak {k_pilih}-{b_pilih} | Sisi: {sisi_lbl} | "
                                        f"Campur: {l_lama} ({q_lama} {sat_log}) + {l_baru} ({q_baru} {sat_log})"
                                        + (f" | Catatan: {in_cat_final}" if in_cat_final else "")
                                    )
                                    catat_log_mutasi(
                                        "INBOUND (Admin)", k_pilih, b_pilih, in_produk_clean, in_part_clean, lot_gabungan_str,
                                        log_pal, log_pec, 0,
                                        keterangan=det_in,
                                        tujuan_kategori="INBOUND PRODUKSI (Campur 2 Lot)",
                                        detail_sistem=det_in,
                                        total_pcs=tot_in_pcs
                                    )
                                    total_inbound_slots = 1
                                    if lj_p > 0 or lj_d > 0 or lj_e > 0:
                                        det_lj = (
                                            f"Masuk Rak {k_pilih}-{b_pilih} | Sisi: {sisi_lbl} | Lanjutan setelah Palet Campur"
                                            + (f" | Catatan: {in_cat_final}" if in_cat_final else "")
                                        )
                                        catat_log_mutasi(
                                            "INBOUND (Admin)", k_pilih, b_pilih, in_produk_clean, in_part_clean, l_baru,
                                            lj_p, lj_d, lj_e,
                                            keterangan=det_lj,
                                            tujuan_kategori="INBOUND PRODUKSI",
                                            detail_sistem=det_lj,
                                            total_pcs=((lj_p * isi_p) + (lj_d * pcs_s) + lj_e) if isi_p > 0 else lj_e
                                        )
                                        total_inbound_slots += lj_p + (1 if (lj_d > 0 or lj_e > 0) else 0)
                                else:
                                    existing_fraction_row = None
                                    if not in_dari_depan and (in_pecahan > 0 or in_eceran > 0):
                                        if gabung_pecahan_target_idx is not None:
                                            for d in baris_data_actual:
                                                if (
                                                    safe_int(d.get('Pallet Ke')) == gabung_pecahan_target_idx
                                                    and clean_str(d.get('Part Number')).upper() == in_part_clean
                                                ):
                                                    existing_fraction_row = d
                                                    break
                                        if existing_fraction_row is None:
                                            for d in baris_data_actual:
                                                if (
                                                    clean_str(d.get('Part Number')).upper() == in_part_clean
                                                    and clean_str(d.get('Lot Number')) == in_lot_final
                                                    and clean_str(d.get('Jadwal Kirim')) == ""
                                                ):
                                                    ket = clean_str(d.get('Keterangan'))
                                                    if 'Pecahan' in ket or 'Eceran' in ket:
                                                        existing_fraction_row = d
                                                        break

                                    info_campur_log = ""
                                    merged_success = False

                                    if existing_fraction_row and not in_dari_depan and (in_pecahan > 0 or in_eceran > 0):
                                        if clean_str(existing_fraction_row.get('Lot Number')) == in_lot_final and in_eceran > 0:
                                            ex_pec, ex_ec = parse_keterangan(existing_fraction_row.get('Keterangan'))
                                            existing_fraction_row['Keterangan'] = format_keterangan(ex_pec + in_pecahan, ex_ec + in_eceran)
                                            merged_success = True
                                        else:
                                            merged_slot, info_campur_log, err_merge_in = merge_two_lots_into_slot(
                                                existing_fraction_row,
                                                add_lot=in_lot_final,
                                                add_dus=in_pecahan,
                                                add_eceran=in_eceran,
                                                unit_per_pallet=unit_per_plt_save,
                                                extra_catatan=in_cat_final
                                            )
                                            if err_merge_in:
                                                st.error(err_merge_in)
                                                st.stop()
                                            existing_fraction_row.update(merged_slot)
                                            merged_success = True

                                    slot_tambahan_in = 1 if ((in_pecahan > 0 or in_eceran > 0) and not merged_success) else 0
                                    total_inbound_slots = int(in_qty) + slot_tambahan_in

                                    new_records = [
                                        {
                                            'Kolom': k_pilih, 'Baris': float(b_pilih), 'Pallet Ke': 0.0,
                                            'Part Number': in_part_clean, 'Lot Number': in_lot_final, 'Nama Produk': in_produk_clean,
                                            'Status': 'Terisi', 'Keterangan': '', 'Catatan': in_cat_final,
                                            'Approval QC': '', 'Jadwal Kirim': '', 'Target Penerima': ''
                                        }
                                        for _ in range(int(in_qty))
                                    ]

                                    if (in_pecahan > 0 or in_eceran > 0) and not merged_success:
                                        new_records.append({
                                            'Kolom': k_pilih, 'Baris': float(b_pilih), 'Pallet Ke': 0.0,
                                            'Part Number': in_part_clean, 'Lot Number': in_lot_final, 'Nama Produk': in_produk_clean,
                                            'Status': 'Terisi', 'Keterangan': format_keterangan(in_pecahan, in_eceran),
                                            'Catatan': in_cat_final, 'Approval QC': '', 'Jadwal Kirim': '', 'Target Penerima': ''
                                        })

                                    baris_sorted = sorted(baris_data_actual, key=lambda x: safe_float(x.get('Pallet Ke'), 0.0))
                                    combined_baris = (new_records + baris_sorted) if in_dari_depan else (baris_sorted + new_records)
                                    combined_baris = update_bayangan_baris(combined_baris, k_pilih, b_pilih)

                                    save_kolom_to_supabase(k_pilih, lain_data_actual + combined_baris, expected_version=ver_kol)

                                    tot_in_pcs = ((in_qty * isi_p) + (in_pecahan * pcs_s) + in_eceran) if isi_p > 0 else in_eceran
                                    sisi_lbl = "Push-Back (Depan)" if in_dari_depan else "Normal (Belakang)"
                                    det_in = (
                                        f"Masuk Rak {k_pilih}-{b_pilih} | Sisi: {sisi_lbl}"
                                        + (f" | {info_campur_log}" if info_campur_log else "")
                                        + (f" | Catatan: {in_cat_final}" if in_cat_final else "")
                                    )
                                    catat_log_mutasi(
                                        "INBOUND (Admin)", k_pilih, b_pilih, in_produk_clean, in_part_clean, in_lot_final,
                                        in_qty, in_pecahan, in_eceran,
                                        keterangan=det_in,
                                        tujuan_kategori="INBOUND PRODUKSI",
                                        detail_sistem=det_in,
                                        total_pcs=tot_in_pcs
                                    )

                                clear_all_rak_caches()
                                st.session_state.update({
                                    'undo_dict': {k_pilih: copy.deepcopy(fresh_raw)},
                                    'action_msg': f"Inbound {total_inbound_slots} Slot '{in_produk_clean}' ke Rak {k_pilih}-{b_pilih} {'(Push-back)' if in_dari_depan else ''}",
                                    'action_status': 'DONE',
                                    'kor_dicari': False,
                                    'relok_dicari': False
                                })
                                st.session_state['form_reset_counter'] += 1
                                st.rerun()
                            except Exception as e:
                                _err.catat("app.py · gagal menyimpan inbound", e)
                                st.error(f"❌ Gagal menyimpan inbound: {e}")

# ----------------------------------------------------------
# TAB 2: OUTBOUND MULTI-LOT (ANTI-MINUS + PALET CAMPUR 2 LOT)
# ----------------------------------------------------------
with tab2:
    st.header("Penyesuaian Sisa Stok (Outbound Massal)")
    st.caption("Ubah angka sisa fisik pada tabel, pilih Kategori & Tujuan keluar, lalu klik Simpan.")

    st.markdown("**1. Pilih Lokasi Rak**")
    c1, c2, c3 = st.columns([1, 1, 2])
    with c1:
        out_kolom = st.selectbox("Lokasi Kolom", KOLOM_OPTIONS, key="out_kolom_2").split(" ")[0]
    with c2:
        out_baris = st.number_input("Nomor Baris", min_value=1, max_value=29, value=1, key="out_baris_2")
    with c3:
        st.write("")
        st.write("")
        if st.button("🔍 Cari Data Rak", width="stretch"):
            st.session_state.update({'out_lokasi_dicari': True, 'out_k_pilih': out_kolom, 'out_b_pilih': out_baris})
            fetch_kolom_cached(out_kolom, 'cache_out_data', force_refresh=True)

    st.divider()

    if st.session_state['out_lokasi_dicari']:
        k_pilih, b_pilih = st.session_state['out_k_pilih'], st.session_state['out_b_pilih']
        all_out_data = fetch_kolom_cached(k_pilih, 'cache_out_data', force_refresh=False)
        baris_out_data = get_baris_records(all_out_data, b_pilih, only_valid=True)

        if baris_out_data:
            df_master_out = load_master_produk()
            rekap_lot = []
            for g in summarize_lot_groups(baris_out_data):
                jk_g = g.get('Jadwal Kirim', '')
                tp_g = g.get('Target Penerima', '')
                sat_g = get_satuan_kemasan(g['Part Number'])
                pairs_g = parse_tag_campur_2_lot(g['Catatan'])
                cat_clean_g = strip_tag_campur_2_lot(g['Catatan'])

                info_parts = []
                if pairs_g:
                    info_parts.append("🔀 Campur: " + " + ".join(f"{lk}={qv} {sat_g}" for lk, qv in pairs_g))
                if jk_g or tp_g:
                    info_parts.append(f"Plot: {tp_g} ({jk_g})")
                elif cat_clean_g:
                    info_parts.append(cat_clean_g)

                plot_info = " | ".join(info_parts)
                default_tujuan = "" if tp_g.startswith("POOL:") else tp_g
                rekap_lot.append({
                    'Group_Key': g['Group_Key'],
                    'Produk': g['Produk'],
                    'Part Number': g['Part Number'],
                    'Lot Number': g['Lot Number'],
                    'Status / Plot': plot_info,
                    'Awal Utuh': g['Utuh'],
                    'Awal Dus': g['Dus'],
                    'Awal Pcs': g['Pcs'],
                    'Sisa Utuh Baru': g['Utuh'],
                    'Sisa Dus Baru': g['Dus'],
                    'Sisa Pcs Baru': g['Pcs'],
                    'Kategori': 'CUSTOMER',
                    'Tujuan / Alasan': default_tujuan
                })

            df_rekap = pd.DataFrame(rekap_lot)
            st.markdown(f"**2. Edit Sisa Fisik Rak {k_pilih}-{b_pilih} (Konversi Otomatis Anti-Minus)**")
            st.caption("💡 *Kategori: **CUSTOMER** (isi nama tujuan spesifik), **OUT** (tujuan menyusul), **WIP** (suplai produksi), atau **EC** (Error Correction). Pada palet campur 2 lot, pengurangan otomatis memotong Lot Lama (FIFO) terlebih dahulu.*")

            config_kolom = {
                'Group_Key': None,
                'Produk': st.column_config.TextColumn("Produk", disabled=True),
                'Part Number': st.column_config.TextColumn("Part", disabled=True),
                'Lot Number': st.column_config.TextColumn("Lot", disabled=True),
                'Status / Plot': st.column_config.TextColumn("Status / Komposisi", disabled=True),
                'Awal Utuh': st.column_config.NumberColumn("Sistem Utuh", disabled=True),
                'Awal Dus': st.column_config.NumberColumn("Sistem Dus/Sak", disabled=True),
                'Awal Pcs': st.column_config.NumberColumn("Sistem Pcs", disabled=True),
                'Sisa Utuh Baru': st.column_config.NumberColumn("SISA UTUH BARU", min_value=0, required=True),
                'Sisa Dus Baru': st.column_config.NumberColumn("SISA DUS/SAK BARU", min_value=0, required=True),
                'Sisa Pcs Baru': st.column_config.NumberColumn("SISA PCS BARU", min_value=0, required=True),
                'Kategori': st.column_config.SelectboxColumn(
                    "Kategori Keluar",
                    options=["CUSTOMER", "OUT", "WIP", "EC"],
                    required=True
                ),
                'Tujuan / Alasan': st.column_config.TextColumn("Nama Customer / Alasan EC", max_chars=80)
            }

            edited_df = st.data_editor(
                df_rekap, column_config=config_kolom, hide_index=True,
                width="stretch", num_rows="fixed", key=f"editor_out_{k_pilih}_{b_pilih}"
            )

            if st.button("🚜 Simpan Penyesuaian Massal (OUTBOUND)", type="primary", width="stretch"):
                fresh_out_data = load_kolom_from_supabase(k_pilih)
                ver_out = st.session_state['kolom_versions'].get(k_pilih)
                working_out_data = copy.deepcopy(fresh_out_data)

                has_changes = False
                error_msg = ""
                logs_to_write = []

                data_rak_ini = get_baris_records(working_out_data, b_pilih, only_valid=True)
                data_rak_lain = [d for d in working_out_data if not is_same_baris(d, b_pilih)]

                for _, row in edited_df.iterrows():
                    g_key = str(row['Group_Key'])
                    l = clean_str(row['Lot Number'])
                    pn = clean_str(row['Part Number']).upper()
                    sisa_utuh, sisa_dus, sisa_pcs = safe_int(row['Sisa Utuh Baru']), safe_int(row['Sisa Dus Baru']), safe_int(row['Sisa Pcs Baru'])
                    awal_utuh, awal_dus, awal_pcs = safe_int(row['Awal Utuh']), safe_int(row['Awal Dus']), safe_int(row['Awal Pcs'])
                    kat_keluar = clean_str(row['Kategori']) or "OUT"
                    teks_tujuan = clean_str(row['Tujuan / Alasan'])

                    angka_berubah = (sisa_utuh != awal_utuh or sisa_dus != awal_dus or sisa_pcs != awal_pcs)
                    if not angka_berubah and teks_tujuan != "" and f"Plot: {teks_tujuan}" not in clean_str(row['Status / Plot']):
                        error_msg = f"⚠️ Lot {l}: Anda mengisi tujuan '{teks_tujuan}' tetapi angka sisa stok belum diubah."
                        break

                    if angka_berubah:
                        kel_p, kel_d, kel_pcs, diff_pcs = hitung_konversi_mutasi_pcs(
                            df_master_out, pn, awal_utuh, awal_dus, awal_pcs, sisa_utuh, sisa_dus, sisa_pcs
                        )
                        if diff_pcs == -1:
                            error_msg = f"❌ Total stok sisa Lot {l} lebih besar dari stok awal! Gunakan Tab Inbound untuk menambah stok."
                            break
                        if kel_p == 0 and kel_d == 0 and kel_pcs == 0:
                            error_msg = f"⚠️ Lot {l}: Nilai akhir setara dengan stok awal (selisih 0 Pcs)."
                            break

                        # Cek tag campur pada grup ini sebelum dikurangi untuk pencatatan jurnal
                        sample_slot = next((d for d in data_rak_ini if match_g_key(d, g_key)), {})
                        pairs_before = parse_tag_campur_2_lot(sample_slot.get('Catatan', ''))
                        unit_per_plt_out = get_unit_per_pallet(df_master_out, pn)
                        satuan_lbl = get_satuan_kemasan(pn)

                        campur_out_note = ""
                        if len(pairs_before) == 2:
                            (l1, q1), (l2, q2) = pairs_before
                            campur_out_note = f" | Campur: {l1} ({q1} {satuan_lbl}) + {l2} ({q2} {satuan_lbl})"

                        has_changes = True
                        cat_palet = f"{kat_keluar}: {teks_tujuan}" if teks_tujuan else (kat_keluar if kat_keluar in ["WIP", "EC"] else "")
                        lorong_out = [
                            (d.get('Pallet Ke'), d.get('Part Number')) for d in data_rak_ini
                            if is_same_baris(d, b_pilih) and is_valid_item(d)
                        ]
                        pallet_grup_out = [
                            d.get('Pallet Ke') for d in data_rak_ini
                            if match_g_key(d, g_key) and is_same_baris(d, b_pilih) and is_valid_item(d)
                        ]
                        sisi_out = tentukan_sisi_ambil(lorong_out, pallet_grup_out)['sisi']
                        # Porsi per lot palet campur yang keluar (lot lama habis dulu)
                        if len(pairs_before) == 2:
                            unit_keluar = (kel_p * (unit_per_plt_out or (q1 + q2))) + kel_d
                            ambil_l1 = min(q1, unit_keluar)
                            ambil_l2 = min(q2, max(0, unit_keluar - ambil_l1))
                            porsi_isi = " + ".join(f"{lx}={qx}" for lx, qx in ((l1, ambil_l1), (l2, ambil_l2)) if qx > 0)
                            if porsi_isi:
                                campur_out_note += f" | [PORSI LOT: {porsi_isi}]"
                        updated_rak, err_code = apply_slot_reduction(
                            data_rak_ini, b_pilih, g_key, sisa_utuh, sisa_dus, sisa_pcs, cat_palet,
                            unit_per_pallet=unit_per_plt_out, sisi_ambil=sisi_out
                        )
                        if err_code == "empty":
                            error_msg = f"❌ Data Lot {l} tidak ditemukan di rak terkini. Silakan klik 'Cari Data Rak' ulang."
                            break
                        if err_code.startswith("over:"):
                            error_msg = f"❌ Sisa akhir Lot {l} melebihi kapasitas stok terkini ({err_code.split(':')[1]} slot)."
                            break

                        data_rak_ini = updated_rak

                        if kat_keluar == "WIP":
                            jenis_tx = "SUPLAI WIP"
                            tujuan_final = f"WIP{f' ({teks_tujuan})' if teks_tujuan else ''}"
                        elif kat_keluar == "EC":
                            jenis_tx = "ERROR CORRECTION (EC)"
                            tujuan_final = f"EC: {teks_tujuan or 'Penyesuaian Stok Fisik'}"
                        elif kat_keluar == "CUSTOMER" and teks_tujuan:
                            jenis_tx = "OUTBOUND CUSTOMER"
                            tujuan_final = teks_tujuan
                        else:
                            jenis_tx = "OUTBOUND (Belum Terjadwal)"
                            tujuan_final = teks_tujuan if teks_tujuan else "OUT (Tujuan Menyusul)"

                        detail_sys = (
                            f"Awal: {awal_utuh}P {awal_dus}{satuan_lbl} -> "
                            f"Sisa: {sisa_utuh}P {sisa_dus}{satuan_lbl} | "
                            f"Keluar: {kel_p}P {kel_d}{satuan_lbl}"
                            + (f" ({diff_pcs:,} pcs)" if diff_pcs > 0 else "")
                            + campur_out_note
                            + f" | Sisi Ambil: {sisi_out}" + (" (Lorong Campur)" if sisi_out == "BELAKANG" else "")
                        )

                        logs_to_write.append((
                            jenis_tx, k_pilih, b_pilih,
                            clean_str(row['Produk']), pn, l,
                            kel_p, kel_d, kel_pcs,
                            tujuan_final, tujuan_final, detail_sys,
                            diff_pcs if diff_pcs > 0 else kel_pcs
                        ))

                if error_msg:
                    st.error(error_msg)
                elif has_changes:
                    try:
                        data_rak_ini = sorted(data_rak_ini, key=lambda x: safe_float(x.get('Pallet Ke'), 0.0))
                        data_rak_ini = update_bayangan_baris(data_rak_ini, k_pilih, b_pilih)

                        final_kolom_data = data_rak_lain + data_rak_ini
                        save_kolom_to_supabase(k_pilih, final_kolom_data, expected_version=ver_out)
                        for lg in logs_to_write:
                            catat_log_mutasi(*lg[:12], total_pcs=lg[12])
                        clear_all_rak_caches()
                        st.session_state.update({
                            'undo_dict': {k_pilih: copy.deepcopy(fresh_out_data)},
                            'action_msg': f"Penyesuaian Outbound Massal di Rak {k_pilih}-{b_pilih}",
                            'action_status': 'DONE',
                            'kor_dicari': False,
                            'relok_dicari': False
                        })
                        st.rerun()
                    except Exception as e:
                        _err.catat("app.py · gagal menyimpan outbound", e)
                        st.error(f"❌ Gagal menyimpan outbound: {e}")
                else:
                    st.info("Tidak ada perubahan angka pada tabel. Outbound dibatalkan.")
        else:
            st.info("Rak Kosong.")

# ----------------------------------------------------------
# TAB 3: AUDIT STOK & BACKUP
# ----------------------------------------------------------
with tab3:
    st.header("⚙️ Audit Stok & Ekspor Data")
    st.subheader("🔧 Maintenance: Re-Indexing Global")
    st.write("Mengurutkan ulang urutan palet dari nomor 1 serta membersihkan data/tag bayangan di seluruh gudang.")
    st.caption(f"🕒 Terakhir Re-Index: **{st.session_state['last_reindex']}**")

    if st.button("⚙️ Jalankan Re-Indexing Semua Rak Sekarang", type="secondary"):
        with st.spinner("Memperbaiki urutan index pallet di Supabase..."):
            try:
                all_records_reidx = load_all_rak_from_supabase()
                total_koreksi = 0

                for kol_huruf in KOLOM_IDS:
                    valid_records = [
                        d for d in all_records_reidx
                        if d['Kolom'] == kol_huruf and is_valid_item(d)
                    ]
                    if not valid_records:
                        save_kolom_to_supabase(kol_huruf, [])
                        total_koreksi += 1
                        continue

                    df_col = pd.DataFrame(valid_records)
                    df_col['Baris'] = pd.to_numeric(df_col['Baris'], errors='coerce').fillna(0)
                    df_col['Pallet Ke'] = pd.to_numeric(df_col['Pallet Ke'], errors='coerce').fillna(0)
                    new_doc_data = []

                    for baris, group in df_col.groupby('Baris'):
                        group = group.sort_values('Pallet Ke', ascending=True)
                        baris_records = group.to_dict('records')
                        for r in baris_records:
                            r['Kolom'] = kol_huruf
                            r['Baris'] = float(baris)
                            r['Part Number'] = clean_str(r.get('Part Number')).upper()
                            r['Lot Number'] = clean_str(r.get('Lot Number'))
                            r['Nama Produk'] = clean_str(r.get('Nama Produk'))
                            r['Approval QC'] = clean_str(r.get('Approval QC'))
                            r['Jadwal Kirim'] = clean_str(r.get('Jadwal Kirim'))
                            r['Target Penerima'] = clean_str(r.get('Target Penerima'))
                            r['Status'] = 'Terisi'
                        baris_records = update_bayangan_baris(baris_records, kol_huruf, safe_int(baris))
                        new_doc_data.extend(baris_records)

                    save_kolom_to_supabase(kol_huruf, new_doc_data)
                    total_koreksi += 1

                clear_all_rak_caches()
                st.session_state['last_reindex'] = get_waktu_jkt().strftime("%d-%m-%Y %H:%M:%S")
                st.balloons()
                st.session_state.update({
                    'action_msg': f"Re-Indexing & Pembersihan Selesai! {total_koreksi} Kolom diperbarui.",
                    'action_status': 'DONE_NO_UNDO'
                })
                st.rerun()
            except Exception as e:
                _err.catat("app.py · gagal Re-Indexing", e)
                st.error(f"Gagal Re-Indexing: {e}")

    st.divider()
    st.subheader("📥 Tarik Laporan Audit (CSV Super)")
    if st.button("Racik Laporan Audit Stok Sekarang", type="primary"):
        with st.spinner("Membaca database Supabase..."):
            semua_data = load_all_rak_from_supabase()
            st.session_state['total_rak_bytes'] = sum(st.session_state['doc_sizes'].values())

            if semua_data:
                df_export = pd.DataFrame(semua_data)
                df_master = load_master_produk()

                qty_utuh_list, qty_dus_list, qty_pcs_list, grand_total_list = [], [], [], []
                for _, row in df_export.iterrows():
                    part_num_clean = clean_str(row.get('Part Number')).upper()
                    if not part_num_clean:
                        qty_utuh_list.append(0)
                        qty_dus_list.append(0)
                        qty_pcs_list.append(0)
                        grand_total_list.append(0)
                        continue

                    ket = clean_str(row.get('Keterangan')).lower()
                    is_pecahan = 'pecahan' in ket or 'eceran' in ket
                    q_utuh = 0 if is_pecahan else 1
                    q_dus, q_pcs = parse_keterangan(ket) if is_pecahan else (0, 0)

                    qty_utuh_list.append(q_utuh)
                    qty_dus_list.append(q_dus)
                    qty_pcs_list.append(q_pcs)

                    isi_pallet, pcs_per_satuan = get_master_konversi(df_master, part_num_clean)
                    grand_total_list.append((q_utuh * isi_pallet) + (q_dus * pcs_per_satuan) + q_pcs)

                for col_opt in ['Keterangan', 'Catatan', 'Approval QC', 'Jadwal Kirim', 'Target Penerima']:
                    df_export[col_opt] = df_export[col_opt].apply(clean_str) if col_opt in df_export.columns else ""
                df_export['Qty Utuh'] = qty_utuh_list
                df_export['Qty Dus/Sak'] = qty_dus_list
                df_export['Qty Pcs Eceran'] = qty_pcs_list
                df_export['Grand Total Pcs'] = grand_total_list

                kolom_harapan = [
                    'Kolom', 'Baris', 'Pallet Ke', 'Part Number', 'Lot Number', 'Nama Produk',
                    'Keterangan', 'Catatan', 'Approval QC', 'Jadwal Kirim', 'Target Penerima', 'Status',
                    'Qty Utuh', 'Qty Dus/Sak', 'Qty Pcs Eceran', 'Grand Total Pcs'
                ]
                for c in kolom_harapan:
                    if c not in df_export.columns:
                        df_export[c] = ""

                for col in ['Baris', 'Pallet Ke', 'Qty Utuh', 'Qty Dus/Sak', 'Qty Pcs Eceran', 'Grand Total Pcs']:
                    df_export[col] = pd.to_numeric(df_export[col], errors='coerce').fillna(0).astype(int)
                    if col in ['Baris', 'Pallet Ke']:
                        df_export[col] = df_export[col].replace(0, "")

                df_export = df_export[kolom_harapan]
                csv_buffer = io.StringIO()
                df_export.to_csv(csv_buffer, index=False, sep=";")
                st.success("✅ CSV Super berhasil diracik!")
                st.download_button(
                    label="⬇️ Unduh CSV Super",
                    data=csv_buffer.getvalue(),
                    file_name=f"Audit_Stok_WMS_{get_waktu_jkt().strftime('%Y%m%d')}.csv",
                    mime="text/csv"
                )
            else:
                st.warning("Database kosong.")

    # ------------------------------------------------------
    # BACKUP HARIAN SELURUH DATA PENTING (1 FILE EXCEL)
    # ------------------------------------------------------
    st.divider()
    st.subheader("💾 Backup Harian Database")
    st.write(
        "Mengunduh salinan **seluruh data penting** (stok rak, riwayat mutasi, jadwal, approval QC, hold lot, "
        "sisipan, riwayat COA) ke satu file Excel. Tekan **sekali sehari** (pagi sebelum operasional) dan simpan "
        "filenya di komputer/Google Drive kantor. Bila suatu saat data rusak (bug, salah input massal), "
        "file inilah yang dipakai untuk memulihkan."
    )

    TABEL_BACKUP = [
        # (nama tabel, nama sheet, kolom kunci untuk urutan baca)
        (TBL_STOK_RAK, "Stok Rak", "id"),
        (TBL_LOG_MUTASI, "Log Mutasi", "id"),
        ("jadwal_pengiriman", "Jadwal Pengiriman", "id"),
        ("wms_qc_approval", "Approval QC", "doc_id"),
        ("wms_hold_lot", "Hold Lot", "id"),
        ("wms_sisipan_produksi", "Sisipan Produksi", "id"),
        ("wms_reservasi_outbound", "Reservasi Outbound", "id"),
        ("coa_riwayat", "Riwayat COA", "id"),
        ("coa_sheet_map", "Peta Sheet COA", "id"),
        ("alias_produk_csd", "Alias Produk CSD", "kunci"),
    ]

    def _baca_tabel_penuh(nama_tabel: str, kolom_urut: str) -> list:
        """Membaca seluruh baris 1 tabel per 1.000 baris (batas Supabase), urut kolom kunci agar tidak ada yang terlewat."""
        hasil, mulai, langkah = [], 0, 1000
        while True:
            res = (
                supabase.table(nama_tabel).select("*")
                .order(kolom_urut, desc=False)
                .range(mulai, mulai + langkah - 1)
                .execute()
            )
            log_sb_usage('read', 1)
            batch = res.data or []
            hasil.extend(batch)
            if len(batch) < langkah:
                return hasil
            mulai += langkah

    def _nilai_aman_excel(v):
        """jsonb (dict/list) -> teks JSON; teks berawalan '=' diberi petik agar tidak dibaca Excel sebagai rumus."""
        import json as _json
        if isinstance(v, (dict, list)):
            v = _json.dumps(v, ensure_ascii=False)
        if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") and len(v) > 1 and not v[1:2].isdigit():
            v = "'" + v
        return v

    if st.button("💾 Buat File Backup Sekarang", type="primary", key="btn_backup_db"):
        waktu_backup = get_waktu_jkt()
        ringkasan_backup, gagal_backup = [], []
        buf_backup = io.BytesIO()
        with st.spinner("Membaca seluruh tabel dari Supabase..."):
            with pd.ExcelWriter(buf_backup, engine="openpyxl") as penulis:
                data_per_sheet = {}
                for nama_tabel, nama_sheet, kolom_urut in TABEL_BACKUP:
                    try:
                        baris_tabel = _baca_tabel_penuh(nama_tabel, kolom_urut)
                    except Exception as e:
                        gagal_backup.append(f"{nama_tabel}: {e}")
                        continue
                    df_tb = pd.DataFrame(baris_tabel)
                    if not df_tb.empty:
                        df_tb = df_tb.apply(lambda kol: kol.map(_nilai_aman_excel))
                    data_per_sheet[nama_sheet] = df_tb
                    ringkasan_backup.append({"Sheet": nama_sheet, "Tabel Database": nama_tabel, "Jumlah Baris": len(df_tb)})

                df_info = pd.DataFrame(ringkasan_backup)
                df_info.loc[len(df_info)] = {
                    "Sheet": "Dibuat",
                    "Tabel Database": waktu_backup.strftime("%d-%m-%Y %H:%M:%S WIB"),
                    "Jumlah Baris": None,
                }
                df_info.to_excel(penulis, sheet_name="Info Backup", index=False)
                for nama_sheet, df_tb in data_per_sheet.items():
                    df_tb.to_excel(penulis, sheet_name=nama_sheet, index=False)

        if gagal_backup:
            st.error("⚠️ Sebagian tabel GAGAL dibaca, file backup TIDAK lengkap:\n\n- " + "\n- ".join(gagal_backup))
        st.session_state["backup_db_bytes"] = buf_backup.getvalue()
        st.session_state["backup_db_nama"] = f"Backup_WMS_HDI_MJS_{waktu_backup.strftime('%Y%m%d_%H%M')}.xlsx"
        st.session_state["backup_db_ringkas"] = ringkasan_backup
        st.session_state["backup_db_lengkap"] = not gagal_backup

    if st.session_state.get("backup_db_bytes"):
        if st.session_state.get("backup_db_lengkap"):
            st.success("✅ File backup siap. Unduh lalu simpan di tempat yang aman.")
        st.dataframe(pd.DataFrame(st.session_state.get("backup_db_ringkas", [])), hide_index=True, width="stretch")
        st.download_button(
            label="⬇️ Unduh File Backup (.xlsx)",
            data=st.session_state["backup_db_bytes"],
            file_name=st.session_state["backup_db_nama"],
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="dl_backup_db",
        )

# ----------------------------------------------------------
# TAB 4: LAPORAN MUTASI & REVERSAL TRANSAKSI SALAH
# ----------------------------------------------------------
with tab4:
    st.header("📊 Laporan Riwayat Mutasi & Reversal")
    st.caption("Total Pcs otomatis dihitung ulang mengikuti Master_Produk.csv terbaru. Gunakan fitur Reversal untuk membatalkan transaksi outbound/inbound yang keliru.")

    hari_ini_jkt = get_waktu_jkt().date()
    c_tgl1, c_tgl2 = st.columns(2)
    with c_tgl1:
        tgl_mulai = st.date_input("Dari Tanggal", value=hari_ini_jkt, max_value=hari_ini_jkt)
    with c_tgl2:
        tgl_selesai = st.date_input("Sampai Tanggal", value=hari_ini_jkt, min_value=tgl_mulai, max_value=hari_ini_jkt)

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

    if st.button("Racik Laporan Mutasi Sekarang", type="primary"):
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
                log_sb_usage('read', 1)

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
                _err.catat("app.py · gagal memuat log mutasi", e)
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
        st.dataframe(df_log_display, hide_index=True, width="stretch", height=300)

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

                if st.button("⏪ Eksekusi Reversal Sekarang", type="primary"):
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
                                            _err.catat("app.py · utama", e_j)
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
                                    'action_msg': f"Reversal berhasil di Rak {rk_kol}-{rk_baris} ({rk_nama} Lot {rk_lot})",
                                    'action_status': 'DONE'
                                })
                                st.rerun()
                            except Exception as e:
                                _err.catat("app.py · gagal menyimpan reversal", e)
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
        konfirmasi_hapus = st.checkbox(f"Saya sudah backup CSV dan yakin menghapus log sebelum {tgl_batas_hapus.strftime('%d-%m-%Y')}.")

        if st.button("🗑️ Hapus Log Lama", type="secondary", disabled=not konfirmasi_hapus):
            with st.spinner("Menghapus log mutasi lama dari Supabase..."):
                try:
                    cutoff_utc = (datetime.combine(tgl_batas_hapus, datetime.min.time(), tzinfo=timezone.utc) - timedelta(hours=7)).isoformat()
                    del_res = (
                        supabase.table(TBL_LOG_MUTASI)
                        .delete()
                        .lt("waktu_transaksi", cutoff_utc)
                        .execute()
                    )
                    log_sb_usage('delete', 1)
                    jml_terhapus = len(del_res.data or [])
                    st.session_state.pop('total_log_bytes', None)
                    st.session_state.pop('total_log_docs', None)
                    st.success(f"✅ Berhasil menghapus **{jml_terhapus}** baris log mutasi lama.")
                except Exception as e:
                    _err.catat("app.py · gagal menghapus log", e)
                    st.error(f"Gagal menghapus log: {e}")

# ----------------------------------------------------------
# TAB 5: SYNC CSV (RESTORE)
# ----------------------------------------------------------
with tab5:
    st.header("🚀 Restore Data Database dari CSV")
    st.warning("⚠️ **PERINGATAN:** Fitur ini berfungsi sebagai *Disaster Recovery*. Jika dieksekusi, sistem akan **MENGHAPUS SELURUH ISI RAK** dan menimpanya dengan isi dari file CSV yang diunggah.")

    uploaded_file = st.file_uploader("Upload File Backup CSV (.csv)", type=['csv'])
    if uploaded_file is not None:
        if st.button("🚨 SAYA YAKIN, HAPUS DATABASE & TIMPA DENGAN CSV INI", type="primary", width="stretch"):
            with st.spinner("Membaca CSV dan menimpa database Supabase..."):
                try:
                    try:
                        df_sync = pd.read_csv(uploaded_file, sep=";")
                    except Exception:
                        df_sync = pd.read_csv(uploaded_file, sep=",")

                    req_cols = ['Kolom', 'Baris', 'Pallet Ke', 'Part Number', 'Lot Number', 'Nama Produk']
                    if not all(col in df_sync.columns for col in req_cols):
                        st.error("❌ Format CSV tidak valid! Kolom wajib tidak ditemukan.")
                    else:
                        df_sync['Baris_Num'] = pd.to_numeric(df_sync['Baris'], errors='coerce').fillna(0).astype(int)
                        df_sync['Pallet_Num'] = pd.to_numeric(df_sync['Pallet Ke'], errors='coerce').fillna(0).astype(int)

                        for kol in KOLOM_IDS:
                            df_kol = df_sync[df_sync['Kolom'].apply(clean_str).str.upper() == kol]
                            new_data = []
                            if not df_kol.empty:
                                for b_val, grp_b in df_kol.groupby('Baris_Num'):
                                    if b_val <= 0:
                                        continue
                                    grp_b = grp_b.sort_values('Pallet_Num')
                                    baris_items = []
                                    for _, row in grp_b.iterrows():
                                        pn = clean_str(row['Part Number']).upper()
                                        if not pn:
                                            continue
                                        baris_items.append({
                                            'Kolom': kol,
                                            'Baris': float(b_val),
                                            'Pallet Ke': float(row['Pallet_Num']),
                                            'Part Number': pn,
                                            'Lot Number': clean_str(row['Lot Number']),
                                            'Nama Produk': clean_str(row['Nama Produk']),
                                            'Keterangan': clean_str(row.get('Keterangan')),
                                            'Catatan': clean_str(row.get('Catatan')),
                                            'Approval QC': clean_str(row.get('Approval QC')),
                                            'Jadwal Kirim': clean_str(row.get('Jadwal Kirim')),
                                            'Target Penerima': clean_str(row.get('Target Penerima')),
                                            'Status': 'Terisi'
                                        })
                                    new_data.extend(update_bayangan_baris(baris_items, kol, int(b_val)))
                            save_kolom_to_supabase(kol, new_data)

                        clear_all_rak_caches()
                        catat_log_mutasi(
                            "RESTORE CSV", "ALL", "ALL", "Sistem Database", "-", "-", 0, 0, 0,
                            keterangan="Hard Reset via CSV Upload",
                            tujuan_kategori="RESTORE DATABASE",
                            detail_sistem="Hard Reset via CSV Upload"
                        )

                        st.session_state.update({
                            'action_msg': "Database Supabase berhasil di-restore dari file CSV!",
                            'action_status': 'DONE_NO_UNDO'
                        })
                        st.rerun()
                except Exception as e:
                    _err.catat("app.py · utama", e)
                    st.error(f"Terjadi kesalahan saat memproses CSV: {e}")

# ----------------------------------------------------------
# TAB 6: RELOKASI RAK (PUSH-BACK, PECAH PALET & GABUNG PECAHAN)
# ----------------------------------------------------------
with tab6:
    st.header("🔄 Relokasi Pallet (Pindah Rak / Rotasi Push-Back / Gabung Pecahan)")
    st.caption("Pindahkan item antar rak secara presisi (Pallet, Dus/Sak, Pcs) atau gabungkan 2 palet pecahan 1 SKU menjadi 1 palet campur 2 lot.")

    col_r1, col_r2 = st.columns(2)
    with col_r1:
        st.markdown("**Rak ASAL (Sumber)**")
        r_asal_k = st.selectbox("Kolom Asal", KOLOM_OPTIONS, key="r_ak").split(" ")[0]
        r_asal_b = st.number_input("Baris Asal", min_value=1, max_value=29, value=1, key="r_ab")
    with col_r2:
        st.markdown("**Rak TUJUAN (Destinasi)**")
        r_tuj_k = st.selectbox("Kolom Tujuan", KOLOM_OPTIONS, key="r_tk").split(" ")[0]
        r_tuj_b = st.number_input("Baris Tujuan", min_value=1, max_value=29, value=1, key="r_tb")

    if st.button("🔍 Cari Data Rak Asal", type="primary", width="stretch"):
        st.session_state.update({'relok_dicari': True, 'relok_ak': r_asal_k, 'relok_ab': r_asal_b})
        fetch_kolom_cached(r_asal_k, 'cache_relok_asal', force_refresh=True)
        for x in KOLOM_IDS:
            st.session_state[f'cache_relok_tuj_{x}'] = None  # rak tujuan ikut dibaca ulang

    if st.session_state.get('relok_dicari'):
        ak, ab = st.session_state['relok_ak'], st.session_state['relok_ab']
        tk, tb = r_tuj_k, r_tuj_b
        is_same_rack = (ak == tk and ab == tb)

        all_asal_data = fetch_kolom_cached(ak, 'cache_relok_asal', force_refresh=False)
        baris_asal_data = get_baris_records(all_asal_data, ab, only_valid=True)

        if baris_asal_data:
            df_master_relok = load_master_produk()
            rekap_relok = []
            for g in summarize_lot_groups(baris_asal_data):
                pn_g = g['Part Number']
                sat_g = get_satuan_kemasan(pn_g)
                isi_p, pcs_s = get_master_konversi(df_master_relok, pn_g)

                if isi_p > 0 and pcs_s > 0:
                    unit_per_p = isi_p // pcs_s
                    info_kap = f"{unit_per_p} {sat_g} ({isi_p:,} pcs)"
                    tot_pcs_g = (g['Utuh'] * isi_p) + (g['Dus'] * pcs_s) + g['Pcs']
                elif isi_p > 0:
                    info_kap = f"{isi_p:,} pcs"
                    tot_pcs_g = (g['Utuh'] * isi_p) + g['Pcs']
                else:
                    info_kap = "Non-Master"
                    tot_pcs_g = g['Pcs']

                rekap_relok.append({
                    'Group_Key': g['Group_Key'],
                    'Produk': g['Produk'],
                    'Lot Number': g['Lot Number'],
                    'Catatan': g['Catatan'],
                    'Approval QC': g['Approval QC'],
                    'Jadwal Kirim': g['Jadwal Kirim'],
                    'Target Penerima': g['Target Penerima'],
                    'Part Number': pn_g,
                    'Isi 1 Palet': info_kap,
                    'Total Awal (Pcs)': int(tot_pcs_g),
                    'Tersedia Utuh': g['Utuh'],
                    'Tersedia Dus': g['Dus'],
                    'Tersedia Pcs': g['Pcs'],
                    'PINDAH UTUH': 0,
                    'PINDAH DUS': 0,
                    'PINDAH PCS': 0
                })

            df_rekap_relok = pd.DataFrame(rekap_relok)

            st.divider()
            st.markdown(f"**2. Tentukan Jumlah yang Dipindah dari `{ak}-{ab}` ke `{tk}-{tb}`**")
            st.caption("💡 *Anda dapat memindahkan satuan Dus/Sak atau Pcs langsung dari Palet Utuh; sistem otomatis memecah sisa palet di asal dan menggulung (rollover) ke palet utuh di tujuan.*")

            config_kolom = {
                'Group_Key': None, 'Part Number': None, 'Approval QC': None,
                'Jadwal Kirim': None, 'Target Penerima': None,
                'Produk': st.column_config.TextColumn("Produk", disabled=True),
                'Lot Number': st.column_config.TextColumn("Lot", disabled=True),
                'Catatan': st.column_config.TextColumn("Tag / Catatan", disabled=True),
                'Isi 1 Palet': st.column_config.TextColumn("Isi 1 Palet", disabled=True),
                'Total Awal (Pcs)': st.column_config.NumberColumn("Total Pcs", format="%d", disabled=True),
                'Tersedia Utuh': st.column_config.NumberColumn("Stok Utuh", disabled=True),
                'Tersedia Dus': st.column_config.NumberColumn("Stok Dus/Sak", disabled=True),
                'Tersedia Pcs': st.column_config.NumberColumn("Stok Pcs", disabled=True),
                'PINDAH UTUH': st.column_config.NumberColumn("🚚 PINDAH UTUH", min_value=0),
                'PINDAH DUS': st.column_config.NumberColumn("📦 PINDAH DUS/SAK", min_value=0),
                'PINDAH PCS': st.column_config.NumberColumn("🧩 PINDAH PCS", min_value=0)
            }

            edited_relok = st.data_editor(
                df_rekap_relok, column_config=config_kolom, hide_index=True,
                width="stretch", key=f"editor_relok_{ak}_{ab}_{tk}_{tb}"
            )

            relok_dari_depan = st.checkbox(
                "📥 Masukkan ke Rak Tujuan dari DEPAN (Push-back)",
                value=is_same_rack,
                key="relok_dari_depan"
            )

            if is_same_rack:
                if relok_dari_depan:
                    st.info(f"🔄 **Mode Rotasi Lorong ({ak}-{ab}):** Item terpilih akan ditarik keluar dan dimasukkan kembali dari pintu depan (**Pallet Ke-1**), mendorong slot lainnya ke belakang.")
                else:
                    st.warning("⚠️ Rak Asal dan Tujuan sama. Centang opsi **Push-back** di atas jika ingin memindahkan item ke posisi terdepan (Pallet Ke-1).")

            if st.button("🚀 Eksekusi Pindah Rak", type="primary", width="stretch"):
                if is_same_rack and not relok_dari_depan:
                    st.error("❌ Rak asal dan tujuan sama! Aktifkan checkbox Push-back jika ingin memutar posisi Lot ke depan.")
                else:
                    dua_kolom = load_beberapa_kolom([ak, tk])
                    fresh_asal = dua_kolom[ak]
                    ver_asal = st.session_state['kolom_versions'].get(ak)
                    fresh_tuj = dua_kolom[tk] if ak != tk else copy.deepcopy(fresh_asal)
                    ver_tuj = st.session_state['kolom_versions'].get(tk)

                    has_changes = False
                    error_msg = ""
                    logs_to_write = []

                    data_rak_asal = copy.deepcopy(fresh_asal)
                    data_rak_tujuan = data_rak_asal if ak == tk else copy.deepcopy(fresh_tuj)

                    undo_dict_setup = {ak: copy.deepcopy(fresh_asal)}
                    if ak != tk:
                        undo_dict_setup[tk] = copy.deepcopy(fresh_tuj)

                    all_moved_records = []

                    for _, row in edited_relok.iterrows():
                        pindah_utuh = safe_int(row['PINDAH UTUH'])
                        pindah_dus = safe_int(row['PINDAH DUS'])
                        pindah_pcs = safe_int(row['PINDAH PCS'])
                        if pindah_utuh == 0 and pindah_dus == 0 and pindah_pcs == 0:
                            continue

                        g_key = str(row['Group_Key'])
                        l = clean_str(row['Lot Number'])
                        nama_prod = clean_str(row['Produk'])
                        part_num = clean_str(row['Part Number']).upper()
                        catatan_awal = clean_str(row['Catatan'])
                        qc_awal = clean_str(row.get('Approval QC'))
                        jk_awal = clean_str(row.get('Jadwal Kirim'))
                        tp_awal = clean_str(row.get('Target Penerima'))

                        awal_utuh = safe_int(row['Tersedia Utuh'])
                        awal_dus = safe_int(row['Tersedia Dus'])
                        awal_pcs = safe_int(row['Tersedia Pcs'])

                        isi_p, pcs_s = get_master_konversi(df_master_relok, part_num)

                        if isi_p > 0 and pcs_s > 0:
                            tot_awal_pcs = (awal_utuh * isi_p) + (awal_dus * pcs_s) + awal_pcs
                            tot_pindah_pcs = (pindah_utuh * isi_p) + (pindah_dus * pcs_s) + pindah_pcs

                            if tot_pindah_pcs > tot_awal_pcs:
                                error_msg = f"❌ Jumlah pindah Lot {l} ({tot_pindah_pcs:,} pcs) melebihi stok tersedia ({tot_awal_pcs:,} pcs)!"
                                break

                            tot_sisa_pcs = tot_awal_pcs - tot_pindah_pcs
                            sisa_utuh = tot_sisa_pcs // isi_p
                            rem_sisa = tot_sisa_pcs % isi_p
                            sisa_dus = rem_sisa // pcs_s
                            sisa_pcs = rem_sisa % pcs_s

                            tuj_utuh = tot_pindah_pcs // isi_p
                            rem_tuj = tot_pindah_pcs % isi_p
                            tuj_dus = rem_tuj // pcs_s
                            tuj_pcs = rem_tuj % pcs_s
                        elif isi_p > 0:
                            if pindah_dus > awal_dus:
                                error_msg = f"❌ Jumlah pindah Dus/Sak Lot {l} melebihi stok pecahan tersedia!"
                                break
                            tot_awal_pcs = (awal_utuh * isi_p) + awal_pcs
                            tot_pindah_pcs = (pindah_utuh * isi_p) + pindah_pcs
                            if tot_pindah_pcs > tot_awal_pcs:
                                error_msg = f"❌ Jumlah pindah Lot {l} ({tot_pindah_pcs:,} pcs) melebihi stok tersedia ({tot_awal_pcs:,} pcs)!"
                                break

                            tot_sisa_pcs = tot_awal_pcs - tot_pindah_pcs
                            sisa_utuh = tot_sisa_pcs // isi_p
                            sisa_dus = awal_dus - pindah_dus
                            sisa_pcs = tot_sisa_pcs % isi_p

                            tuj_utuh = tot_pindah_pcs // isi_p
                            tuj_dus = pindah_dus
                            tuj_pcs = tot_pindah_pcs % isi_p
                        else:
                            sisa_utuh = awal_utuh - pindah_utuh
                            sisa_dus = awal_dus - pindah_dus
                            sisa_pcs = awal_pcs - pindah_pcs
                            if sisa_utuh < 0 or sisa_dus < 0 or sisa_pcs < 0:
                                error_msg = f"❌ Jumlah pindah Lot {l} melebihi stok tersedia!"
                                break
                            tuj_utuh, tuj_dus, tuj_pcs = pindah_utuh, pindah_dus, pindah_pcs
                            tot_pindah_pcs = pindah_pcs

                        has_changes = True
                        unit_per_plt_relok = get_unit_per_pallet(df_master_relok, part_num)
                        updated_asal, err_code = apply_slot_reduction(
                            data_rak_asal, ab, g_key, sisa_utuh, sisa_dus, sisa_pcs,
                            unit_per_pallet=unit_per_plt_relok
                        )
                        if err_code == "empty":
                            error_msg = f"❌ Data Lot {l} di rak asal tidak ditemukan. Silakan klik 'Cari Data Rak Asal' ulang."
                            break
                        if err_code.startswith("over:"):
                            error_msg = f"❌ Stok terkini Lot {l} tidak mencukupi untuk dipindahkan."
                            break

                        data_rak_asal = updated_asal
                        if ak == tk:
                            data_rak_tujuan = data_rak_asal

                        # Jika seluruh palet campur pindah utuh tanpa dipecah, pertahankan tag & lot campur
                        is_full_campur_move = (
                            len(parse_tag_campur_2_lot(catatan_awal)) == 2
                            and sisa_utuh == 0 and sisa_dus == 0 and sisa_pcs == 0
                        )
                        catatan_baru = catatan_awal.replace("[BAYANGAN - OVERCAPACITY]", "").strip()
                        if not is_full_campur_move:
                            catatan_baru = strip_tag_campur_2_lot(catatan_baru)
                        lot_moved_final = l if is_full_campur_move else (extract_individual_lots(l)[0] if extract_individual_lots(l) else l)

                        if tk == 'S' and ak != 'S':
                            cat_bersih = re.sub(r'\[Asal:.*?\]\s*', '', catatan_baru)
                            catatan_baru = f"[Asal: {ak}-{ab}] {cat_bersih}".strip()
                        elif tk != 'S':
                            catatan_baru = re.sub(r'\[Asal:.*?\]\s*', '', catatan_baru).strip()

                        for _ in range(tuj_utuh):
                            all_moved_records.append({
                                'Kolom': tk, 'Baris': float(tb), 'Pallet Ke': 0.0,
                                'Part Number': part_num, 'Lot Number': lot_moved_final, 'Nama Produk': nama_prod,
                                'Status': 'Terisi', 'Keterangan': '', 'Catatan': catatan_baru,
                                'Approval QC': qc_awal, 'Jadwal Kirim': jk_awal, 'Target Penerima': tp_awal
                            })

                        if tuj_dus > 0 or tuj_pcs > 0:
                            all_moved_records.append({
                                'Kolom': tk, 'Baris': float(tb), 'Pallet Ke': 0.0,
                                'Part Number': part_num, 'Lot Number': lot_moved_final, 'Nama Produk': nama_prod,
                                'Status': 'Terisi', 'Keterangan': format_keterangan(tuj_dus, tuj_pcs),
                                'Catatan': catatan_baru, 'Approval QC': qc_awal,
                                'Jadwal Kirim': jk_awal, 'Target Penerima': tp_awal
                            })

                        satuan_lbl = get_satuan_kemasan(part_num)
                        jenis_log = f"RELOKASI{' (Push-Back)' if relok_dari_depan else ''}"
                        rute_relok = f"{ak}-{ab} -> {tk}-{tb}"
                        det_relok = (
                            f"Asal: {ak}-{ab} (Sisa: {sisa_utuh}P {sisa_dus}{satuan_lbl}) | "
                            f"Tujuan: {tk}-{tb} (Masuk: {tuj_utuh}P {tuj_dus}{satuan_lbl}"
                            + (f" = {tot_pindah_pcs:,} pcs" if tot_pindah_pcs > 0 else "")
                            + ")"
                        )
                        logs_to_write.append((
                            jenis_log, rute_relok, "NONE", nama_prod, part_num, lot_moved_final,
                            tuj_utuh, tuj_dus, tuj_pcs,
                            f"Pindah ke {tk}-{tb}", f"Pindah ke {tk}-{tb}",
                            det_relok,
                            tot_pindah_pcs
                        ))

                    if error_msg:
                        st.error(error_msg)
                    elif has_changes:
                        try:
                            if ak == tk and ab == tb:
                                existing_tb = sorted(get_baris_records(data_rak_tujuan, tb), key=lambda x: safe_float(x.get('Pallet Ke'), 0.0))
                                lain_tb = [d for d in data_rak_tujuan if not is_same_baris(d, tb)]
                                combined_tb = update_bayangan_baris((all_moved_records + existing_tb) if relok_dari_depan else (existing_tb + all_moved_records), tk, tb)
                                save_kolom_to_supabase(ak, lain_tb + combined_tb, expected_version=ver_asal)

                            elif ak == tk and ab != tb:
                                baris_asal_sisa = update_bayangan_baris(sorted(get_baris_records(data_rak_asal, ab), key=lambda x: safe_float(x.get('Pallet Ke'), 0.0)), ak, ab)
                                existing_tb = sorted(get_baris_records(data_rak_asal, tb), key=lambda x: safe_float(x.get('Pallet Ke'), 0.0))
                                combined_tb = update_bayangan_baris((all_moved_records + existing_tb) if relok_dari_depan else (existing_tb + all_moved_records), tk, tb)
                                lain_bars = [d for d in data_rak_asal if not (is_same_baris(d, ab) or is_same_baris(d, tb))]
                                save_kolom_to_supabase(ak, lain_bars + baris_asal_sisa + combined_tb, expected_version=ver_asal)

                            else:
                                baris_asal_sisa = update_bayangan_baris(sorted(get_baris_records(data_rak_asal, ab), key=lambda x: safe_float(x.get('Pallet Ke'), 0.0)), ak, ab)
                                lain_asal = [d for d in data_rak_asal if not is_same_baris(d, ab)]

                                existing_tb = sorted(get_baris_records(data_rak_tujuan, tb), key=lambda x: safe_float(x.get('Pallet Ke'), 0.0))
                                combined_tb = update_bayangan_baris((all_moved_records + existing_tb) if relok_dari_depan else (existing_tb + all_moved_records), tk, tb)
                                lain_tuj = [d for d in data_rak_tujuan if not is_same_baris(d, tb)]
                                # Rak tujuan & rak asal disimpan sebagai 1 paket: berhasil dua-duanya atau tidak berubah sama sekali
                                simpan_beberapa_kolom([
                                    (tk, lain_tuj + combined_tb, ver_tuj),
                                    (ak, lain_asal + baris_asal_sisa, ver_asal),
                                ])

                            for lg in logs_to_write:
                                catat_log_mutasi(*lg[:12], total_pcs=lg[12])
                            clear_all_rak_caches()
                            mode_txt = " (Push-Back ke Depan)" if relok_dari_depan else ""
                            st.session_state.update({
                                'undo_dict': copy.deepcopy(undo_dict_setup),
                                'action_msg': f"Berhasil memindahkan item dari Rak {ak}-{ab} ke {tk}-{tb}{mode_txt}",
                                'action_status': 'DONE',
                                'relok_dicari': False,
                                'kor_dicari': False
                            })
                            st.rerun()
                        except Exception as e:
                            _err.catat("app.py · gagal menyimpan relokasi", e)
                            st.error(f"❌ Gagal menyimpan relokasi: {e}")
                    else:
                        st.info("Tidak ada jumlah yang dipindah.")

            # --- FITUR GABUNG MANUAL 2 PALET PECAHAN (1 SKU, MAKS 2 LOT) ---
            st.divider()
            with st.expander(f"🔀 Gabung Manual 2 Palet Pecahan (Rak {ak}-{ab} -> {tk}-{tb})", expanded=False):
                st.caption("Gabungkan 1 palet pecahan dari Rak Asal ke 1 palet pecahan di Rak Tujuan dengan SKU (Part Number) yang sama (maksimal 2 lot dalam 1 palet) untuk menghemat 1 slot rak.")
                pecahan_asal_list = [
                    d for d in sorted(baris_asal_data, key=lambda x: safe_float(x.get('Pallet Ke'), 0.0))
                    if 'Pecahan' in clean_str(d.get('Keterangan')) and 'Eceran' not in clean_str(d.get('Keterangan'))
                ]
                if not pecahan_asal_list:
                    st.info(f"Tidak ada palet pecahan Dus/Sak di Rak Asal {ak}-{ab}.")
                else:
                    opsi_asal_pec = [
                        f"Palet Ke-{safe_int(x.get('Pallet Ke'))} | {clean_str(x.get('Part Number'))} — {clean_str(x.get('Nama Produk'))} | Lot: {clean_str(x.get('Lot Number'))} ({parse_keterangan(x.get('Keterangan'))[0]} {get_satuan_kemasan(x.get('Part Number'))})"
                        for x in pecahan_asal_list
                    ]
                    sel_asal_pec_lbl = st.selectbox("1. Pilih Palet Pecahan Sumber (Akan dikosongkan/digabung):", opsi_asal_pec, key="sel_merge_src_pec")
                    src_slot = pecahan_asal_list[opsi_asal_pec.index(sel_asal_pec_lbl)]
                    src_pn = clean_str(src_slot.get('Part Number')).upper()
                    src_p_ke = safe_int(src_slot.get('Pallet Ke'))
                    src_dus, _ = parse_keterangan(src_slot.get('Keterangan'))
                    src_lots = extract_individual_lots(src_slot.get('Lot Number'))
                    unit_plt_merge = get_unit_per_pallet(df_master_relok, src_pn)
                    sat_merge = get_satuan_kemasan(src_pn)

                    if len(src_lots) != 1:
                        st.warning(f"⚠️ Palet sumber ({clean_str(src_slot.get('Lot Number'))}) sudah berisi lebih dari 1 lot. Pilih palet sumber yang berisi 1 lot tunggal.")
                    else:
                        data_tuj_preview = get_baris_records(all_asal_data, tb, only_valid=True) if ak == tk else get_baris_records(fetch_kolom_cached(tk, f'cache_relok_tuj_{tk}'), tb, only_valid=True)
                        kandidat_tuj_pec = []
                        for dt in sorted(data_tuj_preview, key=lambda x: safe_float(x.get('Pallet Ke'), 0.0)):
                            if ak == tk and ab == tb and safe_int(dt.get('Pallet Ke')) == src_p_ke:
                                continue
                            if (
                                clean_str(dt.get('Part Number')).upper() == src_pn
                                and 'Pecahan' in clean_str(dt.get('Keterangan'))
                                and 'Eceran' not in clean_str(dt.get('Keterangan'))
                            ):
                                t_dus, _ = parse_keterangan(dt.get('Keterangan'))
                                t_lots = extract_individual_lots(dt.get('Lot Number'))
                                muat_k = (unit_plt_merge == 0) or ((t_dus + src_dus) <= unit_plt_merge)
                                muat_l = (len(t_lots) == 1) or (len(t_lots) == 2 and any(x.upper() == src_lots[0].upper() for x in t_lots))
                                if muat_k and muat_l:
                                    kandidat_tuj_pec.append(dt)

                        if not kandidat_tuj_pec:
                            st.info(f"Tidak ada palet pecahan `{src_pn}` yang kompatibel di Rak Tujuan {tk}-{tb} (pastikan total <= {unit_plt_merge or 'kapasitas'} {sat_merge} & maks. 2 lot).")
                        else:
                            opsi_tuj_pec = [
                                f"Palet Ke-{safe_int(x.get('Pallet Ke'))} | Lot: {clean_str(x.get('Lot Number'))} ({parse_keterangan(x.get('Keterangan'))[0]} {sat_merge} -> Gabungan: {parse_keterangan(x.get('Keterangan'))[0] + src_dus} {sat_merge})"
                                for x in kandidat_tuj_pec
                            ]
                            sel_tuj_pec_lbl = st.selectbox("2. Pilih Palet Pecahan Tujuan (Penerima Gabungan):", opsi_tuj_pec, key="sel_merge_dst_pec")
                            dst_slot_prev = kandidat_tuj_pec[opsi_tuj_pec.index(sel_tuj_pec_lbl)]
                            dst_p_ke = safe_int(dst_slot_prev.get('Pallet Ke'))

                            if st.button("🔀 Eksekusi Gabung 2 Palet Pecahan", type="secondary", width="stretch", key="btn_exec_merge_pecahan"):
                                dua_kolom_m = load_beberapa_kolom([ak, tk])
                                fresh_m_asal = dua_kolom_m[ak]
                                ver_m_asal = st.session_state['kolom_versions'].get(ak)
                                fresh_m_tuj = dua_kolom_m[tk] if ak != tk else copy.deepcopy(fresh_m_asal)
                                ver_m_tuj = st.session_state['kolom_versions'].get(tk)

                                work_m_asal = copy.deepcopy(fresh_m_asal)
                                work_m_tuj = work_m_asal if ak == tk else copy.deepcopy(fresh_m_tuj)

                                target_dst = next(
                                    (d for d in work_m_tuj if is_same_baris(d, tb) and safe_int(d.get('Pallet Ke')) == dst_p_ke and clean_str(d.get('Part Number')).upper() == src_pn),
                                    None
                                )
                                target_src = next(
                                    (d for d in work_m_asal if is_same_baris(d, ab) and safe_int(d.get('Pallet Ke')) == src_p_ke and clean_str(d.get('Part Number')).upper() == src_pn),
                                    None
                                )

                                if not target_dst or not target_src:
                                    st.error("❌ Salah satu palet pecahan sudah berubah. Silakan muat ulang.")
                                else:
                                    merged_res, info_m_str, err_m_str = merge_two_lots_into_slot(
                                        target_dst,
                                        add_lot=src_lots[0],
                                        add_dus=src_dus,
                                        add_eceran=0,
                                        unit_per_pallet=unit_plt_merge
                                    )
                                    if err_m_str:
                                        st.error(err_m_str)
                                    else:
                                        try:
                                            target_dst.update(merged_res)
                                            # Hapus slot sumber yang sudah digabung
                                            work_m_asal = [
                                                d for d in work_m_asal
                                                if not (is_same_baris(d, ab) and safe_int(d.get('Pallet Ke')) == src_p_ke)
                                            ]
                                            if ak == tk:
                                                work_m_tuj = work_m_asal

                                            # Re-index bayangan baris terdampak
                                            if ak == tk and ab == tb:
                                                b_upd = update_bayangan_baris(sorted(get_baris_records(work_m_asal, ab), key=lambda x: safe_float(x.get('Pallet Ke'), 0.0)), ak, ab)
                                                lain = [d for d in work_m_asal if not is_same_baris(d, ab)]
                                                save_kolom_to_supabase(ak, lain + b_upd, expected_version=ver_m_asal)
                                            elif ak == tk and ab != tb:
                                                b_a = update_bayangan_baris(sorted(get_baris_records(work_m_asal, ab), key=lambda x: safe_float(x.get('Pallet Ke'), 0.0)), ak, ab)
                                                b_t = update_bayangan_baris(sorted(get_baris_records(work_m_asal, tb), key=lambda x: safe_float(x.get('Pallet Ke'), 0.0)), tk, tb)
                                                lain = [d for d in work_m_asal if not (is_same_baris(d, ab) or is_same_baris(d, tb))]
                                                save_kolom_to_supabase(ak, lain + b_a + b_t, expected_version=ver_m_asal)
                                            else:
                                                b_a = update_bayangan_baris(sorted(get_baris_records(work_m_asal, ab), key=lambda x: safe_float(x.get('Pallet Ke'), 0.0)), ak, ab)
                                                lain_a = [d for d in work_m_asal if not is_same_baris(d, ab)]

                                                b_t = update_bayangan_baris(sorted(get_baris_records(work_m_tuj, tb), key=lambda x: safe_float(x.get('Pallet Ke'), 0.0)), tk, tb)
                                                lain_t = [d for d in work_m_tuj if not is_same_baris(d, tb)]
                                                simpan_beberapa_kolom([
                                                    (tk, lain_t + b_t, ver_m_tuj),
                                                    (ak, lain_a + b_a, ver_m_asal),
                                                ])

                                            _, pcs_s_m = get_master_konversi(df_master_relok, src_pn)
                                            tot_m_pcs = src_dus * pcs_s_m if pcs_s_m > 0 else 0
                                            det_m_log = f"Gabung Pecahan: {ak}-{ab} (Plt #{src_p_ke}) -> {tk}-{tb} (Plt #{dst_p_ke}) | {info_m_str}"
                                            catat_log_mutasi(
                                                "RELOKASI (Gabung Palet Campur)", f"{ak}-{ab} -> {tk}-{tb}", "NONE",
                                                clean_str(src_slot.get('Nama Produk')), src_pn, merged_res['Lot Number'],
                                                0, src_dus, 0,
                                                keterangan=det_m_log,
                                                tujuan_kategori=f"GABUNG PECAHAN ke {tk}-{tb}",
                                                detail_sistem=det_m_log,
                                                total_pcs=tot_m_pcs
                                            )
                                            undo_m = {ak: copy.deepcopy(fresh_m_asal)}
                                            if ak != tk:
                                                undo_m[tk] = copy.deepcopy(fresh_m_tuj)
                                            clear_all_rak_caches()
                                            st.session_state.update({
                                                'undo_dict': undo_m,
                                                'action_msg': f"Berhasil menggabungkan palet pecahan {src_pn} ({info_m_str}) di Rak {tk}-{tb}",
                                                'action_status': 'DONE',
                                                'relok_dicari': False,
                                                'kor_dicari': False
                                            })
                                            st.rerun()
                                        except Exception as e:
                                            _err.catat("app.py · gagal menggabungkan palet pecahan", e)
                                            st.error(f"❌ Gagal menggabungkan palet pecahan: {e}")
        else:
            st.warning("Rak Asal Kosong!")
            st.session_state['relok_dicari'] = False

# ----------------------------------------------------------
# TAB 7: KOREKSI DATA
# ----------------------------------------------------------
with tab7:
    st.header("✏️ Koreksi Data Rak (Konservasi Mutasi Otomatis)")
    st.caption("Edit atribut slot, tambah baris palet yang kurang, atau hapus baris berlebih.")

    c_kor1, c_kor2, c_kor3 = st.columns([1, 1, 2])
    with c_kor1:
        kor_kolom = st.selectbox("Lokasi Kolom", KOLOM_OPTIONS, key="kor_kolom").split(" ")[0]
    with c_kor2:
        kor_baris = st.number_input("Nomor Baris", min_value=1, max_value=29, value=1, key="kor_baris")
    with c_kor3:
        st.write("")
        st.write("")
        if st.button("🔍 Tarik Data untuk Koreksi", width="stretch"):
            st.session_state.update({'kor_dicari': True, 'kor_k': kor_kolom, 'kor_b': kor_baris})
            fetch_kolom_cached(kor_kolom, 'cache_kor_data', force_refresh=True)

    st.divider()

    if st.session_state.get('kor_dicari'):
        kk, kb = st.session_state['kor_k'], st.session_state['kor_b']
        all_kor_data = fetch_kolom_cached(kk, 'cache_kor_data', force_refresh=False)
        baris_kor_data = get_baris_records(all_kor_data, kb, only_valid=True)

        df_kor = pd.DataFrame(baris_kor_data) if baris_kor_data else pd.DataFrame(
            columns=['Kolom', 'Baris', 'Pallet Ke', 'Part Number', 'Lot Number', 'Nama Produk', 'Keterangan', 'Catatan', 'Approval QC', 'Jadwal Kirim', 'Target Penerima', 'Status']
        )
        if not df_kor.empty:
            df_kor['Pallet Ke'] = pd.to_numeric(df_kor['Pallet Ke'], errors='coerce')
            for col in ['Part Number', 'Lot Number', 'Nama Produk', 'Keterangan', 'Catatan', 'Approval QC', 'Jadwal Kirim', 'Target Penerima']:
                df_kor[col] = df_kor[col].apply(clean_str) if col in df_kor.columns else ""
            df_kor = df_kor.sort_values('Pallet Ke', ascending=True).reset_index(drop=True)

        st.markdown(f"**Data Baris {kk}-{kb}** *(Anda dapat menambah/menghapus baris di tabel bawah ini)*")

        config_kor = {
            'Kolom': None, 'Baris': None, 'Status': None, 'Updated At': None,
            'Pallet Ke': st.column_config.NumberColumn("Idx Pallet", disabled=True),
            'Part Number': st.column_config.TextColumn("Part Number", required=True),
            'Lot Number': st.column_config.TextColumn("Lot Number", required=True),
            'Nama Produk': st.column_config.TextColumn("Nama Produk", required=True),
            'Keterangan': st.column_config.TextColumn("Keterangan (Pecahan: X qty)"),
            'Catatan': st.column_config.TextColumn("Catatan / Tag"),
            'Approval QC': st.column_config.TextColumn("Approval QC"),
            'Jadwal Kirim': st.column_config.TextColumn("Jadwal Kirim (DD-MM-YYYY)"),
            'Target Penerima': st.column_config.TextColumn("Target Penerima")
        }

        edited_kor_df = st.data_editor(
            df_kor, column_config=config_kor, hide_index=True,
            width="stretch", num_rows="dynamic", key=f"editor_kor_{kk}_{kb}"
        )

        alasan_koreksi_input = st.text_input(
            "Alasan Koreksi (Dicatat di Jurnal Mutasi):",
            placeholder="Cth: Koreksi salah jumlah outbound customer MAS / Salah tulis No Lot",
            key=f"alasan_kor_{kk}_{kb}"
        )

        lot_sebelum_kor = set(df_kor['Lot Number'].astype(str).str.upper()) if not df_kor.empty else set()
        lot_baru_kor = sorted({
            clean_str(l).upper() for l in edited_kor_df.get('Lot Number', pd.Series(dtype=str)).tolist()
            if clean_str(l) and clean_str(l).upper() not in lot_sebelum_kor
        })
        grup_ok_kor = cek_grup_lot_admin(lot_baru_kor, key=f"kor_grup_ok_{kk}_{kb}")

        if st.button("💾 Simpan Perubahan Koreksi", type="primary", disabled=not grup_ok_kor):
            if not edited_kor_df.equals(df_kor):
                df_master_kor = load_master_produk()
                raw_edited_records = edited_kor_df.to_dict('records')

                invalid_new = [
                    r for r in raw_edited_records
                    if clean_str(r.get('Part Number')) == "" and (
                        clean_str(r.get('Nama Produk')) != "" or clean_str(r.get('Lot Number')) != ""
                    )
                ]
                if invalid_new:
                    st.error("❌ Baris baru wajib memiliki Part Number yang valid!")
                else:
                    with st.spinner("Menyimpan koreksi & menyeimbangkan jurnal mutasi..."):
                        try:
                            new_baris_data = []
                            for d in raw_edited_records:
                                pn_clean = clean_str(d.get('Part Number')).upper()
                                if not pn_clean:
                                    continue
                                nama_clean = clean_str(d.get('Nama Produk'))
                                if not nama_clean and not df_master_kor.empty and 'Part Number Clean' in df_master_kor.columns:
                                    m_nm = df_master_kor[df_master_kor['Part Number Clean'] == pn_clean]['Nama Barang'].values
                                    if len(m_nm) > 0:
                                        nama_clean = clean_str(m_nm[0])

                                new_baris_data.append({
                                    'Kolom': kk,
                                    'Baris': float(kb),
                                    'Pallet Ke': safe_float(d.get('Pallet Ke'), 0.0),
                                    'Status': 'Terisi',
                                    'Part Number': pn_clean,
                                    'Lot Number': clean_str(d.get('Lot Number')) or "-",
                                    'Nama Produk': nama_clean,
                                    'Keterangan': clean_str(d.get('Keterangan')),
                                    'Catatan': clean_str(d.get('Catatan')),
                                    'Approval QC': clean_str(d.get('Approval QC')),
                                    'Jadwal Kirim': clean_str(d.get('Jadwal Kirim')),
                                    'Target Penerima': clean_str(d.get('Target Penerima'))
                                })

                            new_baris_data = update_bayangan_baris(new_baris_data, kk, kb)

                            fresh_kor = load_kolom_from_supabase(kk)
                            ver_kor = st.session_state['kolom_versions'].get(kk)
                            lain_kor_fresh = [d for d in fresh_kor if not is_same_baris(d, kb)]
                            final_kolom_data = lain_kor_fresh + new_baris_data
                            save_kolom_to_supabase(kk, final_kolom_data, expected_version=ver_kor)

                            stok_sebelum = hitung_ringkasan_stok_lot(df_kor.to_dict('records'), df_master_kor)
                            stok_sesudah = hitung_ringkasan_stok_lot(new_baris_data, df_master_kor)
                            semua_kunci_lot = sorted(set(stok_sebelum.keys()) | set(stok_sesudah.keys()))

                            alasan_txt = clean_str(alasan_koreksi_input) or "Penyesuaian Koreksi Rak"
                            jurnal_kuantitas_tercatat = 0

                            for (pn_k, lot_k) in semua_kunci_lot:
                                s_old = stok_sebelum.get((pn_k, lot_k), {'nama': '', 'utuh': 0, 'dus': 0, 'pcs_ec': 0, 'tot_pcs': 0})
                                s_new = stok_sesudah.get((pn_k, lot_k), {'nama': '', 'utuh': 0, 'dus': 0, 'pcs_ec': 0, 'tot_pcs': 0})
                                nama_k = s_new['nama'] or s_old['nama']
                                isi_p_k, pcs_s_k = get_master_konversi(df_master_kor, pn_k)

                                if isi_p_k > 0 and pcs_s_k > 0:
                                    delta_pcs = s_new['tot_pcs'] - s_old['tot_pcs']
                                    if delta_pcs != 0:
                                        jurnal_kuantitas_tercatat += 1
                                        abs_pcs = abs(delta_pcs)
                                        d_pal = abs_pcs // isi_p_k
                                        rem_k = abs_pcs % isi_p_k
                                        d_dus = rem_k // pcs_s_k
                                        d_ec = rem_k % pcs_s_k
                                        sat_k = get_satuan_kemasan(pn_k)
                                        if delta_pcs > 0:
                                            j_jenis = "MASUK (Koreksi / Retur)"
                                            j_tujuan = f"KOREKSI MASUK: {alasan_txt}"
                                        else:
                                            j_jenis = "KELUAR (Koreksi Stok)"
                                            j_tujuan = f"KOREKSI KELUAR: {alasan_txt}"

                                        j_detail = (
                                            f"Awal: {s_old['utuh']}P {s_old['dus']}{sat_k} ({s_old['tot_pcs']:,} pcs) -> "
                                            f"Akhir: {s_new['utuh']}P {s_new['dus']}{sat_k} ({s_new['tot_pcs']:,} pcs) | "
                                            f"Selisih: {delta_pcs:+,} pcs"
                                        )
                                        catat_log_mutasi(
                                            j_jenis, kk, kb, nama_k, pn_k, lot_k,
                                            d_pal, d_dus, d_ec,
                                            keterangan=j_detail,
                                            tujuan_kategori=j_tujuan,
                                            detail_sistem=j_detail,
                                            total_pcs=abs_pcs
                                        )
                                else:
                                    delta_u = s_new['utuh'] - s_old['utuh']
                                    delta_d = s_new['dus'] - s_old['dus']
                                    delta_e = s_new['pcs_ec'] - s_old['pcs_ec']
                                    if delta_u != 0 or delta_d != 0 or delta_e != 0:
                                        jurnal_kuantitas_tercatat += 1
                                        is_plus = (delta_u > 0) or (delta_u == 0 and delta_d > 0) or (delta_u == 0 and delta_d == 0 and delta_e > 0)
                                        j_jenis = "MASUK (Koreksi / Retur)" if is_plus else "KELUAR (Koreksi Stok)"
                                        j_tujuan = f"{'KOREKSI MASUK' if is_plus else 'KOREKSI KELUAR'}: {alasan_txt}"
                                        j_detail = f"Delta: {delta_u:+}P, {delta_d:+} qty, {delta_e:+} pcs"
                                        catat_log_mutasi(
                                            j_jenis, kk, kb, nama_k, pn_k, lot_k,
                                            abs(delta_u), abs(delta_d), abs(delta_e),
                                            keterangan=j_detail,
                                            tujuan_kategori=j_tujuan,
                                            detail_sistem=j_detail
                                        )

                            if jurnal_kuantitas_tercatat == 0:
                                perubahan_atribut = 0
                                min_len = min(len(df_kor), len(new_baris_data))
                                for idx_k in range(min_len):
                                    r_lama = df_kor.iloc[idx_k]
                                    r_baru = new_baris_data[idx_k]
                                    diff_fields = []
                                    for col_cek in ['Part Number', 'Lot Number', 'Nama Produk', 'Keterangan', 'Catatan', 'Approval QC', 'Jadwal Kirim', 'Target Penerima']:
                                        v_lama = clean_str(r_lama.get(col_cek))
                                        v_baru = clean_str(r_baru.get(col_cek))
                                        if v_lama != v_baru:
                                            diff_fields.append(f"{col_cek}: '{v_lama}' -> '{v_baru}'")
                                    if diff_fields:
                                        perubahan_atribut += 1
                                        det_kor = f"Pallet #{safe_int(r_baru.get('Pallet Ke'))} | " + "; ".join(diff_fields)
                                        catat_log_mutasi(
                                            "ERROR CORRECTION (Edit Slot)", kk, kb,
                                            clean_str(r_baru.get('Nama Produk')),
                                            clean_str(r_baru.get('Part Number')),
                                            clean_str(r_baru.get('Lot Number')),
                                            0, 0, 0,
                                            keterangan=det_kor,
                                            tujuan_kategori=f"EC: {alasan_txt}",
                                            detail_sistem=det_kor
                                        )

                                if perubahan_atribut == 0:
                                    catat_log_mutasi(
                                        "KOREKSI DATA", kk, kb, "Koreksi Rak", "-", "-", 0, 0, 0,
                                        keterangan=alasan_txt,
                                        tujuan_kategori=f"EC: {alasan_txt}",
                                        detail_sistem=alasan_txt
                                    )

                            clear_all_rak_caches()
                            st.session_state.update({
                                'undo_dict': {kk: copy.deepcopy(fresh_kor)},
                                'action_msg': f"Koreksi data di Rak {kk}-{kb} tersimpan ({jurnal_kuantitas_tercatat} jurnal kuantitas dicatat).",
                                'action_status': 'DONE'
                            })
                            st.rerun()
                        except Exception as e:
                            _err.catat("app.py · gagal menyimpan koreksi", e)
                            st.error(f"❌ Gagal menyimpan koreksi: {e}")
            else:
                st.info("Tidak ada perubahan yang dilakukan pada tabel.")

# ----------------------------------------------------------
# TAB 8: CETAK RACKING / PICKING LIST (1A - 29G)
# ----------------------------------------------------------
with tab8:
    st.header("🖨️ Cetak Kartu Racking / Petunjuk Pengambilan (1A – 29G)")
    st.caption("Sistem hanya membaca kolom dari lokasi yang dipilih dan menyimpannya di cache sesi.")

    mode_cetak = st.radio(
        "Pilih Mode Cetak:",
        ["🎯 Lokasi Spesifik (Pilih / Ketik Bebas)", "📑 Rentang Massal (Per Kolom & Baris)"],
        horizontal=True,
        key="print_mode_radio"
    )

    daftar_semua_lokasi = [f"{b}{k}" for b in range(1, 30) for k in KOLOM_RACKING_AG]
    target_lokasi_list = []

    if mode_cetak.startswith("🎯"):
        sp_c1, sp_c2 = st.columns([2, 1])
        with sp_c1:
            pilih_lokasi_multi = st.multiselect(
                "Pilih Satu atau Beberapa Lokasi Rak (1A – 29G):",
                options=daftar_semua_lokasi,
                placeholder="Contoh: 1A, 2B, 17C...",
                key="print_multi_loc"
            )
        with sp_c2:
            ketik_lokasi_manual = st.text_input(
                "Atau Ketik Cepat (pisah koma/spasi):",
                placeholder="Cth: 1A, 5C, 12G",
                key="print_manual_loc"
            )

        seen_loc = set()
        for loc in pilih_lokasi_multi:
            if loc not in seen_loc:
                target_lokasi_list.append(loc)
                seen_loc.add(loc)

        if clean_str(ketik_lokasi_manual):
            tokens = re.split(r'[\s,;]+', clean_str(ketik_lokasi_manual).upper())
            for tok in tokens:
                if not tok:
                    continue
                m = re.fullmatch(r'(\d{1,2})([A-G])', tok)
                if m and 1 <= int(m.group(1)) <= 29:
                    norm_loc = f"{int(m.group(1))}{m.group(2)}"
                    if norm_loc not in seen_loc:
                        target_lokasi_list.append(norm_loc)
                        seen_loc.add(norm_loc)
                else:
                    st.warning(f"⚠️ Format lokasi '{tok}' diabaikan (gunakan format 1A s/d 29G).")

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
            baris_awal_cetak = st.number_input("Dari Baris", min_value=1, max_value=29, value=1, key="print_b_start")
        with p_col3:
            baris_akhir_cetak = st.number_input("Sampai Baris", min_value=1, max_value=29, value=29, key="print_b_end")
        with p_col4:
            mode_urutan = st.selectbox(
                "Urutan Cetak",
                ["Per Baris (1A, 1B ... 29G)", "Per Kolom (1A, 2A ... 29G)"],
                key="print_sort_mode"
            )

        if pilih_kolom_cetak and baris_awal_cetak <= baris_akhir_cetak:
            kolom_terurut = [k for k in KOLOM_RACKING_AG if k in pilih_kolom_cetak]
            rentang_baris = range(int(baris_awal_cetak), int(baris_akhir_cetak) + 1)
            if mode_urutan.startswith("Per Baris"):
                target_lokasi_list = [f"{b}{k}" for b in rentang_baris for k in kolom_terurut]
            else:
                target_lokasi_list = [f"{b}{k}" for k in kolom_terurut for b in rentang_baris]
        elif baris_awal_cetak > baris_akhir_cetak:
            st.error("❌ 'Dari Baris' tidak boleh lebih besar dari 'Sampai Baris'.")

    btn_c1, btn_c2 = st.columns([2, 1])
    with btn_c1:
        if st.button("📋 Susun Kartu Racking Sekarang", type="primary", width="stretch"):
            if not target_lokasi_list:
                st.warning("Pilih atau ketik minimal 1 lokasi rak (contoh: 1A) terlebih dahulu.")
            else:
                kolom_dibutuhkan = sorted({re.sub(r'\d+', '', loc) for loc in target_lokasi_list})
                with st.spinner(f"Mengambil data untuk {len(kolom_dibutuhkan)} kolom terkait..."):
                    for kol in kolom_dibutuhkan:
                        if kol not in st.session_state['print_rak_cache']:
                            st.session_state['print_rak_cache'][kol] = load_kolom_from_supabase(kol)
                    st.session_state['print_ready'] = True
    with btn_c2:
        if st.button("🔄 Tarik Ulang Data Terbaru", width="stretch"):
            st.session_state['print_rak_cache'] = {}
            st.session_state['print_ready'] = False
            st.toast("Cache cetak dibersihkan. Klik 'Susun Kartu Racking Sekarang' untuk menarik data terbaru.", icon="🔄")

    format_kartu = st.radio(
        "Format Kartu:",
        ["📋 Format Lapangan (seperti kartu Excel gudang)", "📄 Format Sistem (per lot + Status QC)"],
        horizontal=True,
        key="print_format_kartu",
    )

    if st.session_state.get('print_ready') and target_lokasi_list and format_kartu.startswith("📋"):
        kolom_dibutuhkan = {re.sub(r'\d+', '', loc) for loc in target_lokasi_list}
        if not kolom_dibutuhkan.issubset(st.session_state['print_rak_cache'].keys()):
            st.info("ℹ️ Anda menambahkan lokasi dari kolom baru. Klik **'Susun Kartu Racking Sekarang'** untuk memuat data kolom tersebut.")
        else:
            lorong_list, semua_baris_lap = [], []
            for loc in target_lokasi_list:
                m = re.fullmatch(r'(\d{1,2})([A-G])', loc)
                b_num, k_id = int(m.group(1)), m.group(2)
                raw_kol = st.session_state['print_rak_cache'].get(k_id, [])
                rows_lap = build_kartu_lapangan(b_num, k_id, get_baris_records(raw_kol, b_num, only_valid=True))
                lorong_list.append((b_num, k_id, rows_lap))
                semua_baris_lap.extend(rows_lap)

            st.divider()
            info_l1, info_l2 = st.columns([2, 1])
            with info_l1:
                jml_isi_l = sum(1 for _, _, r in lorong_list if r)
                st.success(f"✅ Siap Cetak: **{len(lorong_list)} lorong** ({jml_isi_l} terisi, {len(lorong_list) - jml_isi_l} kosong).")
            with info_l2:
                if semua_baris_lap:
                    df_lap = pd.DataFrame(semua_baris_lap).drop(columns=["_kiri_campur", "_kanan_campur"], errors="ignore")
                    buf_lap = io.StringIO()
                    df_lap.to_csv(buf_lap, index=False, sep=";")
                    st.download_button(
                        label="⬇️ Unduh Kartu Lapangan (CSV)",
                        data=buf_lap.getvalue(),
                        file_name=f"Kartu_Racking_Lapangan_{get_waktu_jkt().strftime('%Y%m%d_%H%M')}.csv",
                        mime="text/csv",
                        width="stretch",
                    )
            ringkasan_judul_l = ", ".join(target_lokasi_list[:6]) + (f" (+{len(target_lokasi_list)-6} lainnya)" if len(target_lokasi_list) > 6 else "")
            satu_hal = st.checkbox("1 lorong per halaman (untuk ditempel di tiap rak)", value=True, key="print_lap_per_hal")
            html_lap = render_kartu_lapangan_html(
                lorong_list, f"Kartu Racking: {ringkasan_judul_l}", get_waktu_jkt().strftime("%d-%m-%Y %H:%M WIB"),
                satu_per_halaman=satu_hal,
            )
            components.html(html_lap, height=650, scrolling=True)

    elif st.session_state.get('print_ready') and target_lokasi_list:
        kolom_dibutuhkan = {re.sub(r'\d+', '', loc) for loc in target_lokasi_list}
        if not kolom_dibutuhkan.issubset(st.session_state['print_rak_cache'].keys()):
            st.info("ℹ️ Anda menambahkan lokasi dari kolom baru. Klik **'Susun Kartu Racking Sekarang'** untuk memuat data kolom tersebut.")
        else:
            semua_kartu = []
            for loc in target_lokasi_list:
                m = re.fullmatch(r'(\d{1,2})([A-G])', loc)
                b_num, k_id = int(m.group(1)), m.group(2)
                raw_kol = st.session_state['print_rak_cache'].get(k_id, [])
                baris_recs = get_baris_records(raw_kol, b_num, only_valid=True)
                semua_kartu.extend(build_picking_cards(b_num, k_id, baris_recs))

            st.divider()
            info_c1, info_c2 = st.columns([2, 1])
            with info_c1:
                jml_isi = sum(1 for c in semua_kartu if not c['Is_Empty'])
                jml_kosong = sum(1 for c in semua_kartu if c['Is_Empty'])
                st.success(f"✅ Siap Cetak: **{len(semua_kartu)} Kartu** dari **{len(target_lokasi_list)} Lokasi** ({jml_isi} Terisi, {jml_kosong} Kosong).")
            with info_c2:
                df_print_csv = pd.DataFrame(semua_kartu).drop(columns=['Is_Empty'])
                csv_print_buf = io.StringIO()
                df_print_csv.to_csv(csv_print_buf, index=False, sep=";")
                st.download_button(
                    label="⬇️ Unduh Data Picking List (CSV)",
                    data=csv_print_buf.getvalue(),
                    file_name=f"Picking_List_Racking_{get_waktu_jkt().strftime('%Y%m%d_%H%M')}.csv",
                    mime="text/csv",
                    width="stretch"
                )

            ringkasan_judul = ", ".join(target_lokasi_list[:6]) + (f" (+{len(target_lokasi_list)-6} lainnya)" if len(target_lokasi_list) > 6 else "")
            judul_dok = f"Petunjuk Pengambilan Racking: {ringkasan_judul}"
            waktu_skrg = get_waktu_jkt().strftime("%d-%m-%Y %H:%M WIB")
            html_cetak = render_print_html(semua_kartu, judul_dok, waktu_skrg)
            components.html(html_cetak, height=650, scrolling=True)
