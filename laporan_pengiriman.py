import catatan_error as _err
import streamlit as st
import aturan_kemasan as _ak
import plot_jadwal as _plot
import pandas as pd
from supabase import create_client, Client
import io
import re
import zipfile
from datetime import date, datetime, timedelta, timezone

try:
    import coa_engine as ce
except Exception as _e_coa:  # file coa_engine.py belum ada di repo / openpyxl belum terpasang
    ce = None
    _COA_IMPORT_ERROR = str(_e_coa)

# ==========================================================
# 1. KONFIGURASI HALAMAN & KONEKSI SUPABASE
# ==========================================================
if not st.session_state.get("_qc_app_shell"):
    # Dibuka mandiri. Bila lewat Aplikasi QC (qc_app.py), konfigurasi halaman diatur oleh qc_app.py.
    st.set_page_config(
        page_title="Laporan Pengiriman & Data COA - Hokkan Deltapack",
        page_icon="🚚",
        layout="wide"
    )
elif not st.session_state.get("rqc_authenticated", False):
    # Di Aplikasi QC, menu ini memakai login yang sama dengan menu Approval QC
    st.info("🔒 Silakan login terlebih dahulu di menu **✅ Approval QC**.")
    if hasattr(st, "page_link"):
        st.page_link("RQC.py", label="➡️ Ke halaman login (Approval QC)")
    st.stop()

TBL_LOG_MUTASI = 'log_mutasi_rak'
BUCKET_COA_MASTER = 'coa-master'      # Supabase Storage (private bucket) berisi file master COA QC (.xlsx)
TBL_COA_SHEET_MAP = 'coa_sheet_map'   # pemetaan Part Number + Customer -> file & sheet master COA
TBL_SISIPAN_PRODUKSI = 'wms_sisipan_produksi'  # sisipan hasil produksi (approval QC susulan, dari LTOut2)
TBL_COA_RIWAYAT = 'coa_riwayat'        # database COA: nomor certificate otomatis + laporan bulanan


@st.cache_resource
def init_supabase() -> Client:
    url = str(st.secrets["supabase"]["url"]).strip().rstrip("/")
    key = str(st.secrets["supabase"]["key"]).strip()
    return create_client(url, key)


supabase = init_supabase()


# ==========================================================
# 1b. MASTER COA RESMI (SUPABASE STORAGE) & PEMETAAN SHEET
# ==========================================================
def nama_file_aman(nama: str) -> str:
    dasar = re.sub(r'[^A-Za-z0-9._-]+', '_', str(nama or '').strip()).strip('._') or 'master_coa'
    return dasar if dasar.lower().endswith('.xlsx') else f"{dasar}.xlsx"


@st.cache_data(ttl=600, show_spinner=False)
def list_master_coa() -> list:
    """Daftar file master COA di bucket: [{'name', 'versi', 'size_kb'}]."""
    res = supabase.storage.from_(BUCKET_COA_MASTER).list("", {"limit": 500, "sortBy": {"column": "name", "order": "asc"}})
    hasil = []
    for x in (res or []):
        nm = x.get('name') or ''
        if not nm.lower().endswith('.xlsx'):
            continue
        meta = x.get('metadata') or {}
        hasil.append({
            'name': nm,
            'versi': str(x.get('updated_at') or x.get('created_at') or ''),
            'size_kb': int((meta.get('size') or 0) / 1024),
        })
    return hasil


@st.cache_data(ttl=6 * 3600, show_spinner=False, max_entries=12)
def download_master_coa(nama: str, versi: str) -> bytes:
    """Unduh sekali lalu di-cache; `versi` (updated_at) membuat cache otomatis diperbarui saat QC mengganti file."""
    return supabase.storage.from_(BUCKET_COA_MASTER).download(nama)


@st.cache_data(ttl=6 * 3600, show_spinner=False, max_entries=12)
def indeks_sheet_master(nama: str, versi: str) -> list:
    return ce.daftar_sheet_coa(download_master_coa(nama, versi))


@st.cache_data(ttl=6 * 3600, show_spinner=False, max_entries=64)
def isian_master_cached(nama: str, versi: str, sheet: str) -> dict:
    """Nilai bawaan master (mis. nama customer resmi). Hanya sheet terpilih yang dibuka (cepat) -> di-cache."""
    return ce.baca_isian_master(download_master_coa(nama, versi), sheet)


@st.cache_data(ttl=6 * 3600, show_spinner=False, max_entries=64)
def isian_sheet_cached(nama: str, versi: str, sheet: str) -> dict:
    """Isian COA yang ADA di sheet (form adaptif) + nilai bawaan master."""
    return ce.baca_isian_sheet(download_master_coa(nama, versi), sheet)


@st.cache_data(ttl=6 * 3600, show_spinner=False, max_entries=64)
def risiko_sheet_cached(nama: str, versi: str, sheet: str) -> list:
    return ce.cek_risiko_sheet(download_master_coa(nama, versi), sheet)


def unggah_master_coa(nama: str, data: bytes):
    supabase.storage.from_(BUCKET_COA_MASTER).upload(
        path=nama,
        file=data,
        file_options={
            "content-type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "upsert": "true",
        },
    )
    list_master_coa.clear()


def hapus_master_coa(nama: str):
    supabase.storage.from_(BUCKET_COA_MASTER).remove([nama])
    list_master_coa.clear()


def nama_dasar_customer(nama: str) -> str:
    """'TSP Pandaan 261226' / 'TRMS Kletek 2' -> nama customer tanpa tanggal kirim & nomor truk (untuk cetakan & ingatan format COA)."""
    n = clean_str(nama)
    for _ in range(2):
        n = re.sub(r'\s+(?:\d{6}|\d{1,2})$', '', n)
    return n


def kunci_customer(nama: str) -> str:
    return re.sub(r'\s+', ' ', nama_dasar_customer(nama)).upper()


@st.cache_data(ttl=600, show_spinner=False)
def ambil_peta_sheet(part_number: str, customer: str):
    """Pemetaan tersimpan untuk Part+Customer; bila belum ada, saran dari Part yang sama (customer lain)."""
    pn = clean_str(part_number).upper()
    try:
        res = (
            supabase.table(TBL_COA_SHEET_MAP).select("*")
            .eq("part_number", pn).eq("customer", kunci_customer(customer)).limit(1).execute()
        )
        if res.data:
            return res.data[0], "tersimpan"
        res2 = (
            supabase.table(TBL_COA_SHEET_MAP).select("*")
            .eq("part_number", pn).order("updated_at", desc=True).limit(1).execute()
        )
        if res2.data:
            return res2.data[0], "saran"
    except Exception:
        pass
    return None, ""


def simpan_peta_sheet(part_number: str, customer: str, file_master: str, sheet_name: str):
    supabase.table(TBL_COA_SHEET_MAP).upsert({
        "part_number": clean_str(part_number).upper(),
        "customer": kunci_customer(customer),
        "file_master": file_master,
        "sheet_name": sheet_name,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }, on_conflict="part_number,customer").execute()
    ambil_peta_sheet.clear()


# ==========================================================
# 1c. DATABASE COA & NOMOR CERTIFICATE OTOMATIS (MJS/QC/YY/MM/NNN)
# ==========================================================
# Aturan nomor:
#   - 1 tanggal produksi = 1 COA = 1 nomor (2 COA bisa dicetak kiri-kanan dalam 1 lembar, nomor masing-masing).
#     Urut per bulan pembuatan, kembali ke 001 setiap ganti bulan. Nomor otomatis = nomor terbesar bulan itu + 1.
#   - QC boleh mengetik nomor sendiri (mis. melanjutkan master manual), asal format benar dan BELUM PERNAH ada
#     di riwayat (termasuk yang BATAL / DIKOREKSI). Nomor otomatis berikutnya melanjutkan dari nomor terbesar.
#   - Cetak ulang dengan isi COA yang SAMA -> nomor yang sama. Delivery date, nama customer tercetak & note
#     tidak dianggap isi COA: diubah pun nomor tetap sama (riwayat ikut diperbarui).
#   - Isi COA DIUBAH (lot, qty, production date, hasil uji / isian master) -> nomor baru; nomor lama BATAL.
#   - Koreksi nomor COA yang sudah tercetak: Admin QC di menu Riwayat COA (nomor lama berstatus DIKOREKSI).
@st.cache_data(ttl=300, show_spinner=False)
def riwayat_coa_siap() -> tuple:
    try:
        supabase.table(TBL_COA_RIWAYAT).select("id").limit(1).execute()
        return True, ""
    except Exception as e:
        return False, str(e)


def format_nomor_coa(tahun: int, bulan: int, urut: int) -> str:
    return f"MJS/QC/{int(tahun) % 100:02d}/{int(bulan):02d}/{int(urut):03d}"


def sidik_coa(isi: dict) -> str:
    import hashlib
    import json

    def _ubah(v):
        if isinstance(v, (date, datetime)):
            return v.isoformat()
        if isinstance(v, dict):
            return {str(k): _ubah(x) for k, x in sorted(v.items())}
        if isinstance(v, (list, tuple)):
            return [_ubah(x) for x in v]
        return v
    teks = json.dumps(_ubah(isi), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(teks.encode("utf8")).hexdigest()


def riwayat_aktif_pengiriman(kunci_kirim: str) -> list:
    res = (
        supabase.table(TBL_COA_RIWAYAT)
        .select("id,certificate_no,halaman_ke,sidik,dibuat_oleh,dibuat_at,jumlah_cetak")
        .eq("kunci_kirim", kunci_kirim).eq("status", "AKTIF").order("halaman_ke").execute()
    )
    return res.data or []


def cari_coa_sidik(sidik: str):
    res = (
        supabase.table(TBL_COA_RIWAYAT).select("id,certificate_no,jumlah_cetak")
        .eq("sidik", sidik).eq("status", "AKTIF").limit(1).execute()
    )
    return (res.data or [None])[0]


POLA_NOMOR_COA = re.compile(r"^MJS/QC/(\d{2})/(\d{2})/(\d{3})$")
KUNCI_DATA_KIRIM_COA = ("delivery_date", "customer", "note")  # diubah -> nomor tetap sama


def urai_nomor_coa(teks: str):
    """'MJS/QC/27/01/012' -> (2027, 1, 12) atau None bila format salah."""
    m = POLA_NOMOR_COA.match(re.sub(r"\s+", "", str(teks or "")).upper())
    if not m:
        return None
    th, bl, urut = 2000 + int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= bl <= 12) or urut < 1:
        return None
    return th, bl, urut


def nomor_coa_berikutnya(tahun: int, bulan: int) -> int:
    res = (
        supabase.table(TBL_COA_RIWAYAT).select("nomor_urut")
        .eq("tahun", tahun).eq("bulan", bulan).order("nomor_urut", desc=True).limit(1).execute()
    )
    return int((res.data or [{}])[0].get("nomor_urut") or 0) + 1


def cek_nomor_coa_dipakai(certificate_no: str):
    """Rekaman COA yang sudah memakai nomor ini (status apa pun), atau None."""
    res = (
        supabase.table(TBL_COA_RIWAYAT).select("certificate_no,status,customer_cetak,customer,dibuat_at")
        .eq("certificate_no", certificate_no).limit(1).execute()
    )
    return (res.data or [None])[0]


def daftarkan_coa_baru(rekaman: dict, nomor_manual: str = "") -> str:
    """
    Simpan COA baru. Tanpa nomor_manual: nomor urut berikutnya di bulan berjalan. Dengan nomor_manual: nomor yang
    diketik QC (sudah dicek formatnya). Nomor unik dijaga database (aman bila 2 QC bersamaan).
    """
    if clean_str(nomor_manual):
        nomor = re.sub(r"\s+", "", nomor_manual).upper()
        th, bl, urut = urai_nomor_coa(nomor)
        try:
            supabase.table(TBL_COA_RIWAYAT).insert({
                **rekaman, "certificate_no": nomor, "tahun": th, "bulan": bl, "nomor_urut": urut, "status": "AKTIF",
            }).execute()
            return nomor
        except Exception as e:
            if "duplicate" in str(e).lower() or "23505" in str(e):
                raise ValueError(
                    f"Nomor {nomor} sudah dipakai di riwayat. Nomor kosong berikutnya: "
                    f"{format_nomor_coa(th, bl, nomor_coa_berikutnya(th, bl))}"
                )
            raise
    sekarang = get_waktu_jkt()
    th, bl = sekarang.year, sekarang.month
    galat = None
    for _ in range(6):
        res = (
            supabase.table(TBL_COA_RIWAYAT).select("nomor_urut")
            .eq("tahun", th).eq("bulan", bl).order("nomor_urut", desc=True).limit(1).execute()
        )
        urut = int((res.data or [{}])[0].get("nomor_urut") or 0) + 1
        nomor = format_nomor_coa(th, bl, urut)
        try:
            supabase.table(TBL_COA_RIWAYAT).insert({
                **rekaman, "certificate_no": nomor, "tahun": th, "bulan": bl, "nomor_urut": urut, "status": "AKTIF",
            }).execute()
            return nomor
        except Exception as e:
            galat = e
            if "duplicate" not in str(e).lower() and "23505" not in str(e):
                raise
    raise RuntimeError(f"Nomor certificate gagal dibuat, coba lagi. {galat}")


def tandai_cetak_ulang(id_rek: int, jumlah: int):
    supabase.table(TBL_COA_RIWAYAT).update({
        "jumlah_cetak": int(jumlah or 1) + 1, "terakhir_cetak_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", id_rek).execute()


def batalkan_coa(certificate_no: str, alasan: str, diganti_oleh: str = ""):
    supabase.table(TBL_COA_RIWAYAT).update({
        "status": "BATAL", "alasan_batal": alasan, "diganti_oleh": diganti_oleh or None,
        "dibatalkan_at": datetime.now(timezone.utc).isoformat(),
    }).eq("certificate_no", certificate_no).execute()

# ==========================================================
# 2. FUNGSI SANITASI, MASTER PRODUK & PARSING LOT / SHIFT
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


@st.cache_data(ttl=300)
def load_master_produk():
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
        _err.catat("laporan_pengiriman.py · load_master_produk", e)
        st.toast(f"Gagal memuat Master_Produk.csv: {e}", icon="🚨")
        return pd.DataFrame()


def get_master_konversi(df_master, part_num):
    pn = clean_str(part_num).upper()
    if df_master.empty or 'Part Number Clean' not in df_master.columns or pn not in df_master['Part Number Clean'].values:
        return 0, 0
    m_row = df_master[df_master['Part Number Clean'] == pn].iloc[0]
    isi_pallet = safe_int(m_row.get('Isi 1 Pallet (pcs)'), 0)
    col_satuan = _ak.kolom_isi_satuan(pn)
    pcs_per_satuan = safe_int(m_row.get(col_satuan), 0)
    return isi_pallet, pcs_per_satuan


def get_satuan_kemasan(part_number):
    # Aturan tunggal di aturan_kemasan.py (D/G=dus, C=sak, A=nictainer, K=impraboard; varian "1P=xxB" ikut kode inti)
    return _ak.get_satuan_kemasan(part_number).lower()


def parse_shift_romawi(lot_str: str) -> str:
    """Mengekstrak Shift (I, II, III) secara otomatis dari nomor lot produksi Hokkan."""
    s = clean_str(lot_str).upper()
    if not s or s == "-":
        return "-"
    m_mid = re.search(r'([123])(\d{6})$', s)
    if m_mid:
        sh = m_mid.group(1)
        return {"1": "I", "2": "II", "3": "III"}.get(sh, "-")
    if s[0] in ["1", "2", "3"]:
        return {"1": "I", "2": "II", "3": "III"}.get(s[0], "-")
    return "-"


def parse_fifo_lot_key(lot_str: str) -> str:
    """Kunci urut kronologis berdasarkan tanggal DDMMYY + Shift."""
    s = clean_str(lot_str).upper()
    m_sh = re.search(r'([123])(\d{2})(\d{2})(\d{2})$', s)
    if m_sh:
        sh, dd, mm, yy = m_sh.groups()
        return f"{yy}{mm}{dd}{sh}"
    m_dt = re.search(r'(\d{2})(\d{2})(\d{2})$', s)
    if m_dt:
        dd, mm, yy = m_dt.groups()
        return f"{yy}{mm}{dd}0"
    return "9999999"


def _pasangan_lot_qty(isi: str) -> list:
    """Membaca 'LOT_A=x + LOT_B=y' (pemisah '+' standar maupun '|' format lama)."""
    hasil = []
    for seg in re.split(r'\s*[|+]\s*', clean_str(isi)):
        if "=" in seg:
            lot_part, qty_part = seg.rsplit("=", 1)
            lot_c = clean_str(lot_part)
            if lot_c:
                hasil.append((lot_c, safe_int(qty_part, 0)))
    return hasil


def parse_porsi_lot_log(teks: str) -> list:
    """Porsi per lot yang BENAR-BENAR dimuat (tag `[PORSI LOT: A=5 + B=5]`, ditulis LTOut/LTOut2 sejak standarisasi)."""
    m = re.search(r'\[PORSI\s*LOT\s*:\s*([^\]]+)\]', clean_str(teks), flags=re.IGNORECASE)
    return _pasangan_lot_qty(m.group(1)) if m else []


def parse_campur_dari_detail(detail_str: str) -> list:
    """Komposisi 2 lot dari log lama (isi palet di rak, BUKAN porsi yang dimuat)."""
    s = clean_str(detail_str)
    if not s:
        return []
    m1 = re.search(
        r'(?:Campur|Komposisi Rak):\s*([^(\|]+?)\s*\((\d+)\s*(?:Dus|Sak|Box|Sac|Nictainer|Qty)\)\s*\+\s*([^(\|]+?)\s*\((\d+)\s*(?:Dus|Sak|Box|Sac|Nictainer|Qty)\)',
        s,
        flags=re.IGNORECASE,
    )
    if m1:
        return [
            (clean_str(m1.group(1)), safe_int(m1.group(2), 0)),
            (clean_str(m1.group(3)), safe_int(m1.group(4), 0)),
        ]
    m2 = re.search(r'\[CAMPUR\s*2\s*LOT\s*:\s*([^\]]+)\]', s, flags=re.IGNORECASE)
    if m2:
        pasangan = _pasangan_lot_qty(m2.group(1))
        if len(pasangan) >= 2:
            return pasangan[:2]
    return []


def is_transaksi_pengiriman(row: dict) -> bool:
    """Menyaring ketat hanya transaksi pengiriman yang terikat dengan jadwal / nama Customer."""
    arus = clean_str(row.get('arus')).upper()
    jenis = clean_str(row.get('jenis_transaksi')).upper()
    tujuan = clean_str(row.get('tujuan_kategori'))
    tujuan_up = tujuan.upper()

    if arus != "KELUAR":
        return False

    # JADWAL = rencana PPIC dari rx_2d (log lama sempat tersimpan sebagai KELUAR), bukan barang terkirim.
    exclude_jenis = [
        "WIP", "ERROR CORRECTION", "REVERSAL", "KOREKSI",
        "BELUM TERJADWAL", "RELOKASI", "UNDO", "JADWAL", "HOLD"
    ]
    if any(kw in jenis for kw in exclude_jenis):
        return False
    # "EC" dicek sebagai kata utuh agar tidak salah menyaring jenis lain yang kebetulan mengandung huruf "EC"
    if re.search(r'\bEC\b', jenis):
        return False

    if not tujuan_up or tujuan_up in ["-", "OUT", "WIP", "EC"]:
        return False
    invalid_tujuan_prefixes = (
        "OUT (", "WIP", "EC:", "EC ", "KOREKSI", "REVERSAL", "POOL:",
        "JADWAL", "BATAL JADWAL", "UNDO", "OKE SORTIR", "HOLD"
    )
    if tujuan_up.startswith(invalid_tujuan_prefixes):
        return False

    return True


def bersihkan_nama_customer(tujuan: str, keterangan: str = "") -> str:
    """`OUTBOUND: PT ABC` -> `PT ABC`. Outbound tanpa jadwal (LTOut) diberi label jelas + catatan operator."""
    t = clean_str(tujuan)
    if t.upper().startswith("OUTBOUND:"):
        return clean_str(t.split(":", 1)[1]) or t
    if t.upper().startswith("OUTBOUND LANGSUNG"):
        m_cat = re.search(r'Catatan:\s*([^|\[]+)', clean_str(keterangan), flags=re.IGNORECASE)
        cat_op = clean_str(m_cat.group(1)) if m_cat else ""
        return f"Tanpa Jadwal (LTOut) — {cat_op}" if cat_op else "Tanpa Jadwal (LTOut)"
    return t


def tentukan_sumber_barang(row: dict) -> str:
    lok = clean_str(row.get('lokasi_rak')).upper()
    jenis = clean_str(row.get('jenis_transaksi')).upper()
    if lok == "PRODUKSI" or "PRODUKSI LANGSUNG" in jenis:
        return "Produksi Langsung"
    return "Luar Rak" if (lok == "LUAR-RAK" or "LUAR RAK" in jenis) else "Rak"


def ambil_id_sisipan_dari_rows(rows: list) -> list:
    """Mengambil ID sisipan produksi dari tag `[SISIPAN PRODUKSI: S12]` di detail log."""
    ids = []
    for r in rows or []:
        teks = f"{clean_str(r.get('Detail Sistem'))} | {clean_str(r.get('Keterangan Log'))}"
        for m in re.finditer(r'\[SISIPAN PRODUKSI:\s*S(\d+)\]', teks, flags=re.IGNORECASE):
            s_id = int(m.group(1))
            if s_id not in ids:
                ids.append(s_id)
    return ids


def cek_status_sisipan(ids: list) -> dict:
    """{id: {status, lot_number, approved_by}} untuk sisipan produksi. Gagal baca -> dict kosong (tidak mengunci)."""
    if not ids:
        return {}
    try:
        res = supabase.table(TBL_SISIPAN_PRODUKSI).select("id,status,lot_number,approved_by").in_("id", ids).execute()
        return {r["id"]: r for r in (res.data or [])}
    except Exception:
        return {}


def lisan_belum_sah(rows: list) -> list:
    """Verifikasi QC lisan (order tambahan) untuk pengiriman ini yang belum disahkan di aplikasi QC -> COA terkunci."""
    kunci = {}
    for r in rows or []:
        kunci.setdefault((clean_str(r.get("Customer")).upper(), clean_str(r.get("Part Number")).upper()), set()).add(clean_str(r.get("Tanggal Kirim"))[:10])
    if not kunci:
        return []
    try:
        data = supabase.table("jadwal_pengiriman").select("*").ilike("catatan", "%[LISAN:%").order("id", desc=True).limit(200).execute().data or []
    except Exception:
        return []
    hasil = []
    for j in data:
        info = _plot.baca_lisan(j.get("catatan"))
        tgl_set = kunci.get((clean_str(j.get("target_penerima")).upper(), clean_str(j.get("part_number")).upper()))
        if not info or not tgl_set or clean_str(j.get("status")).upper() in ("CANCELLED", "BATAL"):
            continue
        tgl_j = pd.to_datetime(clean_str(j.get("jadwal_kirim")), format="%d-%m-%Y", errors="coerce")
        dekat = [t for t in (pd.to_datetime(x, errors="coerce") for x in tgl_set) if pd.isna(t) or pd.isna(tgl_j) or abs((t - tgl_j).days) <= 2]
        if dekat:
            hasil.append(info)
    return hasil


def _kunci_transaksi(waktu_wib_str: str, lokasi: str, pn: str, lot: str) -> tuple:
    return (clean_str(waktu_wib_str), clean_str(lokasi).upper(), clean_str(pn).upper(), clean_str(lot) or "-")


def ambil_kunci_outbound_direversal(start_utc: str) -> set:
    """
    rx_2d mencatat Reversal sebagai log baru (`REVERSAL OUTBOUND ...`, arus MASUK) yang merujuk
    waktu transaksi asli di `detail_sistem`: "Membalikkan transaksi [YYYY-mm-dd HH:MM:SS] ...".
    Transaksi KELUAR asli yang sudah dibalikkan tidak boleh ikut dihitung sebagai pengiriman.
    """
    kunci = set()
    try:
        res = (
            supabase.table(TBL_LOG_MUTASI)
            .select("lokasi_rak,part_number,lot_number,detail_sistem,keterangan,jenis_transaksi")
            .ilike("jenis_transaksi", "REVERSAL OUTBOUND%")
            .gte("waktu_transaksi", start_utc)
            .limit(5000)
            .execute()
        )
        for r in (res.data or []):
            # Reversal yang kemudian di-UNDO tidak berlaku: pengiriman aslinya tetap dihitung
            if "DIBATALKAN UNDO" in clean_str(r.get('jenis_transaksi')).upper():
                continue
            teks = f"{clean_str(r.get('detail_sistem'))} {clean_str(r.get('keterangan'))}"
            m = re.search(r'Membalikkan transaksi \[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]', teks)
            if m:
                kunci.add(_kunci_transaksi(m.group(1), r.get('lokasi_rak'), r.get('part_number'), r.get('lot_number')))
    except Exception:
        pass
    return kunci


def tanggal_pengiriman(customer: str, detail: str, tgl_muat: str) -> str:
    """
    Tanggal kirim (yyyy-mm-dd) mengikuti penamaan, bukan jam muat: tanggal di belakang nama ("TSP Pandaan 261226"),
    lalu jadwal di Outbound ("Jadwal 28-12-2026"), terakhir tanggal muat.
    """
    m = re.search(r'\s(\d{2})(\d{2})(\d{2})$', clean_str(customer))
    if m:
        try:
            tgl_n = date(2000 + int(m.group(3)), int(m.group(2)), int(m.group(1)))
            if not tgl_muat or abs((tgl_n - date.fromisoformat(tgl_muat)).days) <= 60:
                return tgl_n.isoformat()
        except ValueError:
            pass
    m = re.search(r'Jadwal\s+(\d{2})-(\d{2})-(\d{4})', clean_str(detail))
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    return tgl_muat


def ambil_pengiriman(tgl_mulai, tgl_selesai) -> list:
    """Pengiriman yang tanggal kirim ATAU tanggal muatnya di rentang ini, lengkap walau muatnya berjam-jam / lewat tengah malam."""
    logs = fetch_pengiriman_logs(tgl_mulai - timedelta(days=2), tgl_selesai + timedelta(days=5))
    kunci = lambda h: (h['Tanggal Kirim'], h['Customer'], h['Part Number'])
    a, z = tgl_mulai.isoformat(), tgl_selesai.isoformat()
    masuk = {kunci(h) for h in logs if a <= h['Tanggal Kirim'] <= z or a <= h['Tanggal Muat'] <= z}
    return [h for h in logs if kunci(h) in masuk]


def fetch_pengiriman_logs(tgl_mulai, tgl_selesai) -> list:
    """Mengambil catatan pengiriman Customer selesai dari Supabase pada rentang tanggal WIB."""
    start_utc = (datetime.combine(tgl_mulai, datetime.min.time(), tzinfo=timezone.utc) - timedelta(hours=7)).isoformat()
    end_utc = (datetime.combine(tgl_selesai, datetime.max.time(), tzinfo=timezone.utc) - timedelta(hours=7)).isoformat()

    semua = []
    step = 1000
    start = 0
    while True:
        res = (
            supabase.table(TBL_LOG_MUTASI)
            .select("*")
            .eq("arus", "KELUAR")
            .gte("waktu_transaksi", start_utc)
            .lte("waktu_transaksi", end_utc)
            .order("waktu_transaksi", desc=False)
            .range(start, start + step - 1)
            .execute()
        )
        batch = res.data or []
        semua.extend(batch)
        if len(batch) < step:
            break
        start += step

    df_master = load_master_produk()
    kunci_direversal = ambil_kunci_outbound_direversal(start_utc)
    hasil = []
    for r in semua:
        if not is_transaksi_pengiriman(r):
            continue
        dt_utc = pd.to_datetime(r.get('waktu_transaksi'), utc=True, errors='coerce')
        if pd.notna(dt_utc):
            dt_wib = dt_utc + timedelta(hours=7)
            tgl_str = dt_wib.strftime("%Y-%m-%d")
            jam_str = dt_wib.strftime("%H:%M:%S")
            ts_epoch = dt_wib.timestamp()
            waktu_wib_full = dt_wib.strftime("%Y-%m-%d %H:%M:%S")
        else:
            tgl_str = ""
            jam_str = ""
            ts_epoch = 0.0
            waktu_wib_full = ""

        if waktu_wib_full and _kunci_transaksi(
            waktu_wib_full, r.get('lokasi_rak'), r.get('part_number'), r.get('lot_number')
        ) in kunci_direversal:
            continue

        pn = clean_str(r.get('part_number')).upper()
        nama = clean_str(r.get('nama_produk'))
        lot = clean_str(r.get('lot_number')) or "-"
        tujuan = bersihkan_nama_customer(r.get('tujuan_kategori'), r.get('keterangan'))
        detail = clean_str(r.get('detail_sistem'))
        lok = clean_str(r.get('lokasi_rak'))

        m_pal = safe_int(r.get('mutasi_pallet'), 0)
        m_pec = safe_int(r.get('mutasi_pecahan'), 0)
        m_ec = safe_int(r.get('mutasi_eceran'), 0)
        raw_tot_pcs = safe_int(r.get('total_pcs'), 0)

        isi_p, pcs_s = get_master_konversi(df_master, pn)
        if isi_p > 0 and (m_pal > 0 or m_pec > 0):
            rem_ec = m_ec if m_ec < pcs_s else 0
            tot_pcs = (m_pal * isi_p) + (m_pec * pcs_s) + rem_ec
        else:
            tot_pcs = raw_tot_pcs if raw_tot_pcs > 0 else m_ec

        hasil.append({
            'id': r.get('id'),
            'ts_epoch': ts_epoch,
            'Tanggal Kirim': tanggal_pengiriman(tujuan, detail, tgl_str),
            'Tanggal Muat': tgl_str,
            'Jam Outbound': jam_str,
            'Customer': tujuan,
            # Dokumen resmi memakai kode & nama asli (tanpa siasat varian palet 1P=xxB / 1P=xxS);
            # Total Pcs di atas sudah dihitung dengan konversi Part Number varian yang sebenarnya.
            'Part Number': _ak.kode_resmi(pn) or pn,
            'Nama Produk': _ak.nama_resmi(nama) or nama,
            'Part Number Asli': pn,
            'Lot Number': lot,
            'Lokasi Asal': lok,
            'Sumber': tentukan_sumber_barang(r),
            'Pallet Utuh': m_pal,
            'Pecahan (Dus/Sak)': m_pec,
            'Total Pcs': int(tot_pcs),
            'Detail Sistem': detail,
            'Keterangan Log': clean_str(r.get('keterangan')),
            'Jenis Transaksi': clean_str(r.get('jenis_transaksi')),
        })
    # 'Batal muat' tercatat sebagai barang MASUK kembali ke rak, jadi dibaca terpisah
    res_b = (
        supabase.table(TBL_LOG_MUTASI).select("*").eq("arus", "MASUK").ilike("jenis_transaksi", "BATAL MUAT%")
        .gte("waktu_transaksi", start_utc).limit(5000).execute()
    )
    return terapkan_batal_muat(hasil, res_b.data or [], df_master)


def terapkan_batal_muat(hasil: list, semua_log: list, df_master: pd.DataFrame) -> list:
    """
    Palet yang sudah dicatat KELUAR lalu dikembalikan lewat 'Batal Muat' (LTOut2) mengurangi qty kirim
    pada baris pengiriman yang sama (customer + Part Number + Lot), dimulai dari baris terakhir sebelum batal.
    """
    batal_list = []
    for r in semua_log:
        if clean_str(r.get('arus')).upper() != "MASUK":
            continue
        jenis_b = clean_str(r.get('jenis_transaksi')).upper()
        if "BATAL MUAT" not in jenis_b or "DIREVERSAL" in jenis_b:
            continue
        dt_b = pd.to_datetime(r.get('waktu_transaksi'), utc=True, errors='coerce')
        tujuan_b = clean_str(r.get('tujuan_kategori'))
        cust_b = re.sub(r'^BATAL MUAT:\s*', '', tujuan_b, flags=re.IGNORECASE).strip()
        batal_list.append({
            'ts': (dt_b + timedelta(hours=7)).timestamp() if pd.notna(dt_b) else float('inf'),
            'cust': cust_b,
            'tgl': tanggal_pengiriman(cust_b, r.get('detail_sistem'), ""),
            'pn': clean_str(r.get('part_number')).upper(),
            'lot': clean_str(r.get('lot_number')) or "-",
            'pcs': safe_int(r.get('total_pcs'), 0),
            'p': safe_int(r.get('mutasi_pallet'), 0),
            'd': safe_int(r.get('mutasi_pecahan'), 0),
        })
    if not batal_list:
        return hasil

    for b in sorted(batal_list, key=lambda x: x['ts']):
        kandidat = sorted(
            [
                h for h in hasil
                if clean_str(h.get('Customer')) == b['cust']
                and (not b['tgl'] or h.get('Tanggal Kirim') == b['tgl'])
                and clean_str(h.get('Part Number Asli')).upper() == b['pn']
                and clean_str(h.get('Lot Number')) == b['lot']
                and h.get('ts_epoch', 0) <= b['ts']
                and h.get('Total Pcs', 0) > 0
            ],
            key=lambda h: h.get('ts_epoch', 0),
            reverse=True,
        )
        sisa_pcs, sisa_p, sisa_d = b['pcs'], b['p'], b['d']
        for h in kandidat:
            if sisa_pcs <= 0:
                break
            kurang = min(h['Total Pcs'], sisa_pcs)
            h['Total Pcs'] = int(h['Total Pcs'] - kurang)
            kp = min(h.get('Pallet Utuh', 0), sisa_p)
            kd = min(h.get('Pecahan (Dus/Sak)', 0), sisa_d)
            h['Pallet Utuh'] = h.get('Pallet Utuh', 0) - kp
            h['Pecahan (Dus/Sak)'] = h.get('Pecahan (Dus/Sak)', 0) - kd
            sisa_p -= kp
            sisa_d -= kd
            sisa_pcs -= kurang
            h['Detail Sistem'] = f"{clean_str(h.get('Detail Sistem'))} | Dikurangi Batal Muat {kurang:,} pcs".strip(" |")
    return [h for h in hasil if h.get('Total Pcs', 0) > 0]


def tandai_pengiriman(df_logs: pd.DataFrame) -> pd.DataFrame:
    """
    1 pengiriman = nama customer + tanggal kirim + produk, berapa jam pun muatnya. Truk kedua di hari yang sama
    dibedakan lewat namanya sejak di jadwal (mis. "CS2 Sukabumi 1", "CS2 Sukabumi 2").
    Kolom Rit dipertahankan ("Rit #1") hanya agar kunci COA yang sudah pernah dibuat tetap cocok.
    """
    df = df_logs.sort_values('ts_epoch', ascending=True).copy()
    df['Rit'] = "Rit #1"
    return df


def generate_coa_breakdown(rows_selected: list, df_master: pd.DataFrame) -> pd.DataFrame:
    """Memecah transaksi pengiriman terpilih menjadi tabel COA per (Shift, Production Lot)."""
    lot_qty_map = {}
    lot_perkiraan = set()

    for r in rows_selected:
        pn = clean_str(r.get('Part Number Asli') or r.get('Part Number')).upper()
        lot_raw = clean_str(r.get('Lot Number'))
        teks_log = f"{clean_str(r.get('Detail Sistem'))} | {clean_str(r.get('Keterangan Log'))}"
        tot_pcs_row = safe_int(r.get('Total Pcs'), 0)

        _, pcs_s = get_master_konversi(df_master, pn)
        porsi_kirim = parse_porsi_lot_log(teks_log)
        pairs_campur = parse_campur_dari_detail(teks_log)
        lot_parts = [x.strip() for x in lot_raw.split("+") if x.strip()]

        if porsi_kirim and pcs_s > 0:
            # (1) Log baru: porsi per lot yang benar-benar dimuat -> tepat
            sisa_pcs = tot_pcs_row
            for i_p, (l_p, q_p) in enumerate(porsi_kirim):
                pcs_p = q_p * pcs_s if i_p < len(porsi_kirim) - 1 else max(0, sisa_pcs)
                pcs_p = min(pcs_p, max(0, sisa_pcs))
                lot_qty_map[l_p] = lot_qty_map.get(l_p, 0) + pcs_p
                sisa_pcs -= pcs_p

        elif len(pairs_campur) == 2 and pcs_s > 0:
            # (2) Log lama berisi komposisi palet di rak: lot lama dihabiskan dulu (FIFO)
            (l1, q_dus1), (l2, q_dus2) = pairs_campur
            pcs_1 = min(tot_pcs_row, q_dus1 * pcs_s)
            pcs_2 = max(0, tot_pcs_row - pcs_1)
            lot_qty_map[l1] = lot_qty_map.get(l1, 0) + pcs_1
            if pcs_2 > 0:
                lot_qty_map[l2] = lot_qty_map.get(l2, 0) + pcs_2

        elif len(lot_parts) == 2:
            # (3) Komposisi tidak tercatat di log -> perkiraan 50:50, wajib dicek QC
            half_1 = tot_pcs_row // 2
            half_2 = tot_pcs_row - half_1
            lot_qty_map[lot_parts[0]] = lot_qty_map.get(lot_parts[0], 0) + half_1
            lot_qty_map[lot_parts[1]] = lot_qty_map.get(lot_parts[1], 0) + half_2
            lot_perkiraan.update(lot_parts)

        else:
            lot_clean = lot_raw if lot_raw else "-"
            lot_qty_map[lot_clean] = lot_qty_map.get(lot_clean, 0) + tot_pcs_row

    coa_records = []
    for lot_k in sorted(lot_qty_map.keys(), key=parse_fifo_lot_key):
        qty_pcs = int(lot_qty_map[lot_k])
        if qty_pcs <= 0:
            continue
        coa_records.append({
            'Shift': parse_shift_romawi(lot_k),
            'Production Lot': lot_k,
            'Delivery Quantity (Pcs)': qty_pcs,
            'Delivery Quantity': f"{qty_pcs:,} pcs",
            'Water Content %': ""
        })

    df_hasil = pd.DataFrame(coa_records)
    df_hasil.attrs['lot_perkiraan'] = sorted(lot_perkiraan)
    return df_hasil



def render_lot_area_sortir(rows_coa: list, lot_qty: list, df_master: pd.DataFrame, ks: str) -> tuple:
    """
    Barang dari Area Oke Sortir dimuat tanpa lot (operator hanya konfirmasi jumlah). QC mengisi lot-nya di sini
    dari Lembar Pengajuan COA: 1 kotak = 1 lot (No. Lot + jumlah dus/sak). Lot yang diterapkan menggantikan
    bagian "-" di data COA, lalu otomatis terbagi ke lembar per tanggal produksi.
    Return (lot_qty_baru, lengkap).
    """
    rows_s = [
        r for r in rows_coa
        if clean_str(r.get("Sumber")) == "Luar Rak" and clean_str(r.get("Lot Number")) in ("", "-")
    ]
    if not rows_s:
        return lot_qty, True
    pn_s = clean_str(rows_s[0].get("Part Number Asli") or rows_s[0].get("Part Number")).upper()
    sat_s = get_satuan_kemasan(pn_s)
    isi_plt_s, pcs_sat = get_master_konversi(df_master, pn_s)
    upp_s = int(round(isi_plt_s / pcs_sat)) if isi_plt_s > 0 and pcs_sat > 0 else 0
    pcs_sortir = sum(safe_int(r.get("Total Pcs"), 0) for r in rows_s)
    n_sat = (pcs_sortir // pcs_sat) if pcs_sat > 0 else 0
    k_s = f"coa_sortir_{ks}"
    if f"{k_s}_lot" not in st.session_state:
        # Cetak ulang / revisi: lot yang pernah diisi QC diambil dari COA aktif pengiriman ini
        lot_lama = []
        try:
            res_l = (supabase.table(TBL_COA_RIWAYAT).select("data_json")
                     .eq("kunci_kirim", ks).eq("status", "AKTIF").execute())
            for r_l in (res_l.data or []):
                lot_lama = [(clean_str(x[0]).upper(), safe_int(x[1], 0)) for x in ((r_l.get("data_json") or {}).get("lot_luar_rak") or [])]
                if lot_lama:
                    break
        except Exception:
            lot_lama = []
        st.session_state[f"{k_s}_lot"] = lot_lama
    tersimpan = st.session_state.get(f"{k_s}_lot") or []

    with st.container(border=True):
        st.markdown(
            f"**📦 Dari Luar Rak (Area Oke Sortir / Botol) — {n_sat:,} {sat_s}** ({pcs_sortir:,} pcs) · lot diisi QC"
            if pcs_sat > 0 else f"**📦 Dari Luar Rak (Area Oke Sortir / Botol) — {pcs_sortir:,} pcs** · lot diisi QC"
        )
        st.caption("Isi lot sesuai **Lembar Pengajuan COA**. 1 kotak = 1 lot (palet + " + sat_s.lower() + "). "
                   "Lembar COA per tanggal produksi terbentuk otomatis."
                   + (f" 1 palet = {upp_s} {sat_s.lower()}." if upp_s else ""))
        n_kotak = st.number_input("Jumlah lot", min_value=1, max_value=40, step=1,
                                  value=max(1, len(tersimpan)), key=f"{k_s}_n")
        with st.form(key=f"{k_s}_form", border=False):
            isian = []
            kol = st.columns(2)
            for i in range(int(n_kotak)):
                awal = tersimpan[i] if i < len(tersimpan) else ("", 0)
                with kol[i % 2]:
                    with st.container(border=True):
                        st.markdown(f"**Lot {i + 1}**")
                        lot_i = st.text_input("No. Lot", value=awal[0], key=f"{k_s}_l{i}", placeholder="mis. 3B3231226")
                        p_awal, d_awal = divmod(int(awal[1]), upp_s) if upp_s else (0, int(awal[1]))
                        c1, c2 = st.columns(2)
                        p_i = c1.number_input("Palet", min_value=0, step=1, value=int(p_awal), key=f"{k_s}_p{i}",
                                              disabled=not upp_s)
                        q_i = c2.number_input(sat_s.title(), min_value=0, step=1, value=int(d_awal), key=f"{k_s}_q{i}")
                        isian.append((re.sub(r"\s+", "", clean_str(lot_i)).upper(), int(p_i) * upp_s + int(q_i)))
            terapkan = st.form_submit_button("✔ Terapkan lot", width="stretch")
        if terapkan:
            st.session_state[f"{k_s}_lot"] = [(l, q) for l, q in isian if l or q]
            st.rerun()

        tersimpan = st.session_state.get(f"{k_s}_lot") or []
        salah = [l for l, q in tersimpan if q > 0 and (not l or not ce.POLA_LOT.match(l))]
        tot_isi = sum(q for _, q in tersimpan)
        if salah:
            st.error("❌ No. Lot kosong / tidak sesuai format baku (mis. 3B3231226): "
                     + ", ".join(f"`{l or '(kosong)'}`" for l in salah))
        if tersimpan and pcs_sat > 0:
            if tot_isi == n_sat and not salah:
                st.success(f"✅ Lot lengkap: {tot_isi:,} dari {n_sat:,} {sat_s} — sudah dibagi ke lembar COA di bawah.")
            else:
                st.warning(f"⏳ Terisi {tot_isi:,} dari {n_sat:,} {sat_s}. COA bisa dibuat setelah jumlahnya sama.")
        elif not tersimpan:
            st.info("Isi kotak lot lalu tekan **✔ Terapkan**.")

    lengkap = bool(tersimpan) and pcs_sat > 0 and tot_isi == n_sat and not salah
    if not lengkap:
        return lot_qty, False
    # Ganti porsi "-" milik Area Oke Sortir dengan lot yang diisi QC
    baru, sisa_kurang = [], pcs_sortir
    for lot_k, q_k in lot_qty:
        if lot_k in ("", "-") and sisa_kurang > 0:
            pakai = min(q_k, sisa_kurang)
            sisa_kurang -= pakai
            if q_k - pakai > 0:
                baru.append((lot_k, q_k - pakai))
        else:
            baru.append((lot_k, q_k))
    gabung = {}
    for lot_i, q_i in tersimpan:
        if q_i > 0:
            gabung[lot_i] = gabung.get(lot_i, 0) + q_i * pcs_sat
    for lot_b, pcs_b in gabung.items():
        ada = next((i for i, (lk, _) in enumerate(baru) if lk == lot_b), None)
        if ada is None:
            baru.append((lot_b, pcs_b))
        else:
            baru[ada] = (lot_b, baru[ada][1] + pcs_b)
    return baru, True

# ==========================================================
# 2b. PERINGATAN COA: PENGIRIMAN BERUBAH / DIBATALKAN SETELAH COA DIBUAT
# ==========================================================
PERAN_TANPA_BATAL_COA = ("", "qc_delivery", "qc_outgoing")


@st.cache_data(ttl=300, show_spinner=False)
def coa_aktif_untuk_cek(hari: int = 60) -> list:
    """COA AKTIF yang dibuat dalam `hari` terakhir (pengiriman per jadwal/rit, bukan pilih manual)."""
    batas = (datetime.now(timezone.utc) - timedelta(days=hari)).isoformat()
    try:
        res = (
            supabase.table(TBL_COA_RIWAYAT)
            .select("id,certificate_no,kunci_kirim,halaman_ke,lot,qty_pcs,customer,customer_cetak,part_number,nama_produk,dibuat_at")
            .eq("status", "AKTIF").gte("dibuat_at", batas).limit(3000).execute()
        )
    except Exception:
        return []
    return [r for r in (res.data or []) if re.match(r"^\d{4}-\d{2}-\d{2}_", clean_str(r.get("kunci_kirim")))]


@st.cache_data(ttl=300, show_spinner=False)
def _logs_pengiriman_cek(tgl_1: date, tgl_2: date) -> list:
    return ambil_pengiriman(tgl_1, tgl_2)


def _urai_kunci_kirim(ks: str) -> tuple:
    """'2026-12-23_Awi Sengon_Rit #1_MJSCN0302804D' -> (tanggal, customer, rit, part_number)."""
    awal, pn = ks.rsplit("_", 1)
    awal, rit = awal.rsplit("_", 1)
    tgl, cust = awal[:10], awal[11:]
    return tgl, cust, rit, pn


def periksa_coa_vs_pengiriman() -> dict:
    """
    Bandingkan COA AKTIF dengan data pengiriman SEKARANG (setelah UNDO / reversal, termasuk yang dilakukan
    berhari-hari kemudian). Return {"hilang": [rekaman COA], "berubah": {kunci_kirim: info}}.
    """
    coas = coa_aktif_untuk_cek()
    if not coas:
        return {"hilang": [], "berubah": {}}
    tgls = sorted({c["kunci_kirim"][:10] for c in coas})
    logs = _logs_pengiriman_cek(date.fromisoformat(tgls[0]), date.fromisoformat(tgls[-1]))
    df_cek = tandai_pengiriman(pd.DataFrame(logs)) if logs else pd.DataFrame()
    df_master_cek = load_master_produk()

    isi_kirim, tgl_muat = {}, {}
    if not df_cek.empty:
        for (tgl_c, cust_c, rit_c, pn_c), grp_c in df_cek.groupby(['Tanggal Kirim', 'Customer', 'Rit', 'Part Number'], sort=False):
            br = generate_coa_breakdown(grp_c.to_dict('records'), df_master_cek)
            lots_mentah = {clean_str(x) for x in br['Production Lot']} if not br.empty else set()
            lots_c = lots_mentah - {"", "-"}
            qty_c = int(br['Delivery Quantity (Pcs)'].sum()) if not br.empty else 0
            # Barang luar rak tanpa lot (lot dilengkapi QC di COA): tandai agar lot COA tidak dianggap berubah
            ks_c = f"{tgl_c}_{cust_c}_{rit_c}_{pn_c}"
            isi_kirim[ks_c] = (lots_c, qty_c, bool(lots_mentah & {"", "-"}))
            tgl_muat[ks_c] = set(grp_c['Tanggal Muat']) | {tgl_c}

    per_kunci = {}
    for c in coas:
        per_kunci.setdefault(c["kunci_kirim"], []).append(c)

    def _cocok(kirim, lots_coa, qty_coa) -> bool:
        lots_k, qty_k, ada_tanpa_lot = kirim
        if ada_tanpa_lot:
            return qty_k == qty_coa and lots_k <= lots_coa
        return (lots_k, qty_k) == (lots_coa, qty_coa)

    hilang, berubah = [], {}
    for ks, rows in per_kunci.items():
        lots_coa = {l.strip() for r in rows for l in clean_str(r.get("lot")).split(",")} - {"", "-"}
        qty_coa = sum(safe_int(r.get("qty_pcs"), 0) for r in rows)
        # COA lama memakai tanggal muat & pemisahan rit menurut jeda waktu: dicocokkan ke pengiriman yang sama
        # (customer + produk) lewat tanggal kirim atau tanggal muatnya.
        tgl_k, cust_k, rit_k, pn_k = _urai_kunci_kirim(ks)
        alt = [v for k, v in isi_kirim.items()
               if (lambda u: (u[1], u[3]) == (cust_k, pn_k) and tgl_k in tgl_muat[k])(_urai_kunci_kirim(k))]
        if not alt:
            hilang.extend(rows)
            continue
        gabungan = (set().union(*[a[0] for a in alt]), sum(a[1] for a in alt), any(a[2] for a in alt))
        kandidat = ([isi_kirim[ks]] if ks in isi_kirim else []) + alt + [gabungan]
        if any(_cocok(a, lots_coa, qty_coa) for a in kandidat):
            continue
        if rit_k != "Rit #1" and any(lots_coa <= a[0] and qty_coa <= a[1] for a in alt):
            continue   # COA lama untuk sebagian muatan (rit terpecah): isinya masih ada di pengiriman
        skrg = isi_kirim.get(ks) or max(alt, key=lambda a: len(a[0] & lots_coa))
        if not _cocok(skrg, lots_coa, qty_coa):
            berubah[ks] = {
                "rows": sorted(rows, key=lambda r: safe_int(r.get("halaman_ke"), 1)),
                "lot_hilang": sorted(lots_coa - skrg[0]) if not skrg[2] else [],
                "lot_baru": sorted(skrg[0] - lots_coa),
                "qty_coa": qty_coa,
                "qty_kirim": skrg[1],
            }
    return {"hilang": hilang, "berubah": berubah}


def teks_perubahan_coa(info: dict) -> str:
    bagian = []
    if info["lot_hilang"]:
        bagian.append(f"lot {', '.join(info['lot_hilang'])} dibatalkan")
    if info["lot_baru"]:
        bagian.append(f"lot {', '.join(info['lot_baru'])} bertambah")
    if info["qty_coa"] != info["qty_kirim"]:
        bagian.append(f"qty {info['qty_coa']:,} → {info['qty_kirim']:,} pcs")
    return "; ".join(bagian) or "isi pengiriman berbeda"


def render_peringatan_coa(cek: dict):
    """Ditampilkan ke semua akun QC. Tombol Batalkan COA hanya untuk PIC QC & Admin QC."""
    hilang, berubah = cek.get("hilang") or [], cek.get("berubah") or {}
    if not hilang and not berubah:
        return
    boleh_batal = clean_str(st.session_state.get("rqc_role_key")) not in PERAN_TANPA_BATAL_COA
    with st.container(border=True):
        if hilang:
            st.warning(f"⚠️ **{len(hilang)} COA aktif, pengirimannya sudah dibatalkan** (di-UNDO / di-reversal).")
            for c in sorted(hilang, key=lambda r: clean_str(r.get("certificate_no"))):
                tgl_h, cust_h, rit_h, _pn_h = _urai_kunci_kirim(c["kunci_kirim"])
                try:
                    tgl_h = date.fromisoformat(tgl_h).strftime("%d-%m-%Y")
                except ValueError:
                    pass
                baris_h = (f"**{c['certificate_no']}** — {clean_str(c.get('customer_cetak')) or cust_h}, {tgl_h} ({rit_h}) · "
                           f"{clean_str(c.get('nama_produk'))} · Lot {clean_str(c.get('lot'))}")
                if boleh_batal:
                    b1, b2, b3 = st.columns([3.2, 2, 1.1])
                    b1.markdown(baris_h)
                    alasan_h = b2.text_input("Alasan", key=f"alasan_batal_coa_{c['id']}", label_visibility="collapsed",
                                             placeholder="Alasan (wajib)")
                    if b3.button("Batalkan COA", key=f"btn_batal_coa_{c['id']}", disabled=not clean_str(alasan_h),
                                 width="stretch"):
                        oleh_h = clean_str(st.session_state.get("rqc_nama"))
                        batalkan_coa(c["certificate_no"], f"Pengiriman dibatalkan: {clean_str(alasan_h)}"
                                     + (f" (oleh {oleh_h})" if oleh_h else ""))
                        coa_aktif_untuk_cek.clear()
                        st.toast(f"COA {c['certificate_no']} dibatalkan.", icon="🗑️")
                        st.rerun()
                else:
                    st.markdown(f"- {baris_h}")
            if not boleh_batal:
                st.caption("Pembatalan COA dilakukan oleh PIC QC atau Admin QC.")
        if berubah:
            daftar_b = []
            for ks, info in berubah.items():
                tgl_b, cust_b, rit_b, _pn_b = _urai_kunci_kirim(ks)
                nomor_b = ", ".join(clean_str(r.get("certificate_no")) for r in info["rows"])
                daftar_b.append(f"- **{nomor_b}** — {cust_b}, {tgl_b} ({rit_b}): {teks_perubahan_coa(info)}")
            st.info(
                f"✏️ **{len(berubah)} pengiriman berubah setelah COA dibuat.** "
                "Pilih pengirimannya di bagian 2, lalu buat COA lagi (revisi).\n\n" + "\n".join(daftar_b)
            )


# ==========================================================
# 3. ANTARMUKA UTAMA LAPORAN PENGIRIMAN & TARIK DATA COA
# ==========================================================
st.title("🚚 Laporan Pengiriman Selesai & Data COA (QC)")
st.caption("Rekap jadwal pengiriman Customer yang telah selesai dieksekusi Outbound serta generator rincian Lot untuk **Certificate of Analysis (COA)**.")

hari_ini_wib = get_waktu_jkt().date()

with st.container(border=True):
    f_col1, f_col2, f_col3, f_col5 = st.columns([1.0, 1.0, 1.8, 0.9])
    with f_col1:
        tgl_awal = st.date_input("Dari Tanggal Kirim", value=hari_ini_wib, max_value=hari_ini_wib)
    with f_col2:
        tgl_akhir = st.date_input("Sampai Tanggal Kirim", value=hari_ini_wib, min_value=tgl_awal, max_value=hari_ini_wib)
    with f_col3:
        cari_teks = st.text_input("Filter Customer / Produk / Lot", placeholder="Ketik nama customer / item...")
    with f_col5:
        st.write("")
        st.write("")
        btn_muat = st.button("🔄 Muat Data", type="primary", width="stretch")

if btn_muat or 'pengiriman_logs_cache' not in st.session_state or st.session_state.get('pengiriman_range') != (tgl_awal, tgl_akhir):
    with st.spinner("Mengambil data pengiriman Customer dari Supabase..."):
        st.session_state['pengiriman_logs_cache'] = ambil_pengiriman(tgl_awal, tgl_akhir)
        st.session_state['pengiriman_range'] = (tgl_awal, tgl_akhir)

raw_logs = st.session_state.get('pengiriman_logs_cache', [])

if btn_muat:
    coa_aktif_untuk_cek.clear()
    _logs_pengiriman_cek.clear()
cek_coa = {"hilang": [], "berubah": {}}
if riwayat_coa_siap()[0]:
    try:
        cek_coa = periksa_coa_vs_pengiriman()
    except Exception as e_cek:
        st.caption(f"⚠️ Pemeriksaan COA vs pengiriman gagal: {e_cek}")
render_peringatan_coa(cek_coa)

if not raw_logs:
    st.info("Belum ada jadwal pengiriman Customer yang selesai Outbound pada rentang tanggal tersebut.")
    st.stop()

df_all = tandai_pengiriman(pd.DataFrame(raw_logs))

# Dibatasi per PIC (sama dengan Approval QC): PIC hanya melihat kategori produk miliknya, Admin QC melihat semua.
kategori_pic = list(st.session_state.get("rqc_allowed_categories") or [])
if st.session_state.get("_qc_app_shell") and kategori_pic and not df_all.empty:
    df_all["Kategori QC"] = df_all.apply(
        lambda r: _ak.kategori_qc(r.get("Part Number Asli") or r.get("Part Number"), r.get("Nama Produk")), axis=1
    )
    df_all = df_all[df_all["Kategori QC"].isin(kategori_pic)].copy()
    if set(kategori_pic) != set(_ak.KATEGORI_QC):
        st.caption(f"🔐 Menampilkan produk kategori: **{', '.join(kategori_pic)}** (sesuai PIC yang login).")
    if df_all.empty:
        st.info("Tidak ada pengiriman untuk kategori produk Anda pada rentang tanggal ini.")
        st.stop()

if clean_str(cari_teks):
    kw = clean_str(cari_teks).lower()
    mask = (
        df_all['Customer'].str.lower().str.contains(kw, na=False)
        | df_all['Nama Produk'].str.lower().str.contains(kw, na=False)
        | df_all['Part Number'].str.lower().str.contains(kw, na=False)
        | df_all['Lot Number'].str.lower().str.contains(kw, na=False)
    )
    df_filtered = df_all[mask].copy()
else:
    df_filtered = df_all.copy()

if df_filtered.empty:
    st.warning("Tidak ada pengiriman yang cocok dengan kata kunci filter Anda.")
    st.stop()

# ==========================================================
# 4. TABEL REKAP PENGIRIMAN (NAMA CUSTOMER + TANGGAL KIRIM + PRODUK)
# ==========================================================
st.subheader("1. Daftar Jadwal Pengiriman Customer Selesai Outbound")

grouped_list = []
for (tgl_k, cust_k, rit_k, pn_k, nama_k), grp in df_filtered.groupby(
    ['Tanggal Kirim', 'Customer', 'Rit', 'Part Number', 'Nama Produk'], sort=False
):
    sat_k = get_satuan_kemasan(pn_k)
    tot_pal = int(grp['Pallet Utuh'].sum())
    tot_pec = int(grp['Pecahan (Dus/Sak)'].sum())
    tot_pcs = int(grp['Total Pcs'].sum())
    pcs_luar = int(grp.loc[grp['Sumber'] == "Luar Rak", 'Total Pcs'].sum())
    pcs_produksi = int(grp.loc[grp['Sumber'] == "Produksi Langsung", 'Total Pcs'].sum())
    jml_lot_unik = grp['Lot Number'].nunique()
    grp_u = grp.sort_values('ts_epoch')
    teks_w = lambda r: (r['Jam Outbound'][:5] if r['Tanggal Muat'] == tgl_k else f"{r['Tanggal Muat'][8:]}/{r['Tanggal Muat'][5:7]} {r['Jam Outbound'][:5]}")
    jam_awal, jam_akhir = teks_w(grp_u.iloc[0]), teks_w(grp_u.iloc[-1])
    rentang_jam = jam_awal if jam_awal == jam_akhir else f"{jam_awal} - {jam_akhir}"

    grouped_list.append({
        'Tanggal Kirim': tgl_k,
        'Rit': rit_k,
        '_ts': float(grp['ts_epoch'].max()),
        'Waktu Outbound': rentang_jam,
        'Customer': cust_k,
        'Part Number': pn_k,
        'Nama Produk': nama_k,
        'Pallet Utuh': tot_pal,
        'Pecahan': f"{tot_pec} {sat_k}" if tot_pec > 0 else "-",
        'Total Terkirim (Pcs)': tot_pcs,
        'Dari Luar Rak (Pcs)': pcs_luar,
        'Dari Produksi (Pcs)': pcs_produksi,
        'Jumlah Lot': jml_lot_unik,
        'Baris Rak Diambil': ", ".join(sorted(grp['Lokasi Asal'].unique()))
    })

df_rekap_kirim = pd.DataFrame(grouped_list).sort_values('_ts', ascending=False).reset_index(drop=True)

m1, m2, m3 = st.columns(3)
m1.metric("Total Terkirim", f"{len(df_rekap_kirim)} Pengiriman")
m2.metric("Total Pallet Utuh Terkirim", f"{int(df_rekap_kirim['Pallet Utuh'].sum()):,} Pallet")
m3.metric("Grand Total Terkirim", f"{int(df_rekap_kirim['Total Terkirim (Pcs)'].sum()):,} Pcs")

st.dataframe(
    df_rekap_kirim,
    hide_index=True,
    width="stretch",
    column_config={
        'Rit': None,
        '_ts': None,
        'Total Terkirim (Pcs)': st.column_config.NumberColumn("Total Terkirim (Pcs)", format="%d"),
        'Dari Luar Rak (Pcs)': st.column_config.NumberColumn("Dari Luar Rak (Pcs)", format="%d", help="Bagian dari Total Terkirim yang berasal dari barang treatment/sortir di luar racking."),
        'Dari Produksi (Pcs)': st.column_config.NumberColumn("Dari Produksi (Pcs)", format="%d", help="Bagian dari Total Terkirim yang berasal dari Sisipan Hasil Produksi Baru (langsung muat dari produksi)."),
        'Pallet Utuh': st.column_config.NumberColumn("Pallet Utuh", format="%d"),
    }
)

# ==========================================================
# 5. TARIK DATA UNTUK COA (PER PENGIRIMAN / PILIH MANUAL PER BARIS)
# ==========================================================
st.divider()
st.subheader("2. Pilih Pengiriman untuk COA (QC)")

mode_tarik_coa = st.radio(
    "Mode Penarikan COA:",
    [
        "📦 Per Pengiriman (Otomatis)",
        "☑️ Pilih Manual per Baris (2 truk dengan nama customer yang sama)"
    ],
    horizontal=True,
    key="mode_tarik_coa"
)

rows_for_coa = []
coa_header_info = {}

if mode_tarik_coa.startswith("📦"):
    opsi_pengiriman = []
    for _, r in df_rekap_kirim.iterrows():
        lbl = (
            f"[{r['Tanggal Kirim']} • {r['Waktu Outbound']}] {r['Customer']} — "
            f"{r['Nama Produk']} ({r['Part Number']}) | Total: {r['Total Terkirim (Pcs)']:,} pcs"
        )
        opsi_pengiriman.append((lbl, r))

    pilih_lbl = st.selectbox(
        "Pilih Pengiriman Customer:",
        options=[x[0] for x in opsi_pengiriman],
        key="sel_jadwal_coa"
    )
    sel_meta = next(x[1] for x in opsi_pengiriman if x[0] == pilih_lbl)
    info_ubah = cek_coa["berubah"].get(
        f"{sel_meta['Tanggal Kirim']}_{sel_meta['Customer']}_{sel_meta['Rit']}_{sel_meta['Part Number']}"
    )
    if info_ubah:
        st.warning(
            f"⚠️ Pengiriman ini berubah setelah COA **{', '.join(clean_str(r.get('certificate_no')) for r in info_ubah['rows'])}** "
            f"dibuat: {teks_perubahan_coa(info_ubah)}. Buat COA lagi = revisi, nomor lama otomatis BATAL."
        )

    rows_for_coa = df_filtered[
        (df_filtered['Tanggal Kirim'] == sel_meta['Tanggal Kirim'])
        & (df_filtered['Customer'] == sel_meta['Customer'])
        & (df_filtered['Rit'] == sel_meta['Rit'])
        & (df_filtered['Part Number'] == sel_meta['Part Number'])
        & (df_filtered['Nama Produk'] == sel_meta['Nama Produk'])
    ].to_dict('records')

    coa_header_info = {
        'Customer': sel_meta['Customer'],
        'Tanggal': f"{sel_meta['Tanggal Kirim']} ({sel_meta['Waktu Outbound']})",
        'Produk': sel_meta['Nama Produk'],
        'Part Number': sel_meta['Part Number'],
        'KeySuffix': f"{sel_meta['Tanggal Kirim']}_{sel_meta['Customer']}_{sel_meta['Rit']}_{sel_meta['Part Number']}"
    }
else:
    st.caption("Centang baris-baris mutasi (rak maupun luar rak) yang masuk ke dalam **1 truk / 1 dokumen COA** yang sama:")
    df_manual_pick = df_filtered[[
        'id', 'Tanggal Kirim', 'Jam Outbound', 'Customer', 'Part Number', 'Nama Produk',
        'Lot Number', 'Lokasi Asal', 'Sumber', 'Pallet Utuh', 'Pecahan (Dus/Sak)', 'Total Pcs'
    ]].sort_values(['Tanggal Kirim', 'Jam Outbound'], ascending=[False, False]).copy()
    df_manual_pick.insert(0, 'Pilih COA', False)

    edited_pick = st.data_editor(
        df_manual_pick,
        hide_index=True,
        width="stretch",
        column_config={
            'id': None,
            'Pilih COA': st.column_config.CheckboxColumn("Pilih COA", default=False),
            'Tanggal Kirim': st.column_config.TextColumn("Tanggal", disabled=True),
            'Jam Outbound': st.column_config.TextColumn("Jam", disabled=True),
            'Customer': st.column_config.TextColumn("Customer", disabled=True),
            'Part Number': st.column_config.TextColumn("Part Number", disabled=True),
            'Nama Produk': st.column_config.TextColumn("Nama Produk", disabled=True),
            'Lot Number': st.column_config.TextColumn("Lot Number", disabled=True),
            'Lokasi Asal': st.column_config.TextColumn("Rak", disabled=True),
            'Sumber': st.column_config.TextColumn("Sumber", disabled=True),
            'Pallet Utuh': st.column_config.NumberColumn("Palet", disabled=True),
            'Pecahan (Dus/Sak)': st.column_config.NumberColumn("Pecahan", disabled=True),
            'Total Pcs': st.column_config.NumberColumn("Total Pcs", format="%d", disabled=True),
        },
        key="editor_manual_pick_coa"
    )

    picked_ids = edited_pick[edited_pick['Pilih COA'] == True]['id'].tolist()
    if picked_ids:
        rows_for_coa = df_filtered[df_filtered['id'].isin(picked_ids)].to_dict('records')
        first_r = rows_for_coa[0]
        coa_header_info = {
            'Customer': ", ".join(sorted({clean_str(x['Customer']) for x in rows_for_coa})),
            'Tanggal': ", ".join(sorted({clean_str(x['Tanggal Kirim']) for x in rows_for_coa})),
            'Produk': ", ".join(sorted({clean_str(x['Nama Produk']) for x in rows_for_coa})),
            'Part Number': ", ".join(sorted({clean_str(x['Part Number']) for x in rows_for_coa})),
            'KeySuffix': f"manual_{'_'.join(str(i) for i in sorted(picked_ids))}"
        }
    else:
        st.info("Centang minimal 1 baris transaksi di atas untuk menyusun tabel COA.")

if rows_for_coa:
    df_master_coa = load_master_produk()
    df_coa = generate_coa_breakdown(rows_for_coa, df_master_coa)

    with st.container(border=True):
        h_c1, h_c2, h_c3, h_c4 = st.columns(4)
        h_c1.markdown(f"**Customer:**\n\n{coa_header_info['Customer']}")
        h_c2.markdown(f"**Tanggal Kirim:**\n\n{coa_header_info['Tanggal']}")
        h_c3.markdown(f"**Produk / Part Number:**\n\n{coa_header_info['Produk']} (`{coa_header_info['Part Number']}`)")
        h_c4.markdown(f"**Total Delivery Quantity:**\n\n**{int(df_coa['Delivery Quantity (Pcs)'].sum()):,} pcs**")

        with st.expander("🔍 Lihat Detail Sumber Log Outbound (Audit Trail Rak)"):
            df_src_audit = pd.DataFrame(rows_for_coa)[
                ['Tanggal Muat', 'Jam Outbound', 'Sumber', 'Lokasi Asal', 'Lot Number', 'Pallet Utuh', 'Pecahan (Dus/Sak)', 'Total Pcs', 'Detail Sistem']
            ]
            st.dataframe(df_src_audit, hide_index=True, width="stretch")

    lot_perkiraan_coa = df_coa.attrs.get('lot_perkiraan') or []
    if lot_perkiraan_coa:
        st.warning(
            "⚠️ **Qty per lot palet campur berikut masih PERKIRAAN (dibagi rata 50:50):** "
            + ", ".join(f"`{l}`" for l in lot_perkiraan_coa)
            + ". Pengiriman ini tercatat sebelum standarisasi palet campur, sehingga komposisi yang dimuat "
            "tidak tersimpan di log. Mohon QC mencocokkan qty per lot dengan fisik/surat jalan sebelum mencetak COA."
        )

    # Sisipan hasil produksi yang belum di-approve QC -> COA terkunci
    ids_sisipan_coa = ambil_id_sisipan_dari_rows(rows_for_coa)
    status_sisipan_coa = cek_status_sisipan(ids_sisipan_coa)
    sisipan_belum_qc = [
        v for v in status_sisipan_coa.values() if clean_str(v.get("status")).upper() == "MENUNGGU_QC"
    ]

    # ======================================================
    # 6. CETAK COA RESMI (FORMAT MASTER EXCEL QC)
    # ======================================================
    st.divider()
    st.subheader("3. Cetak COA Resmi (Format Master QC)")

    lisan_belum = lisan_belum_sah(rows_for_coa)
    if lisan_belum:
        st.error(
            "🔒 **COA terkunci.** Barang ini dimuat dengan pemeriksaan QC langsung yang belum disahkan: "
            + ", ".join(f"**{x['qc']}** ({x['oleh']}, {x['waktu']})" for x in lisan_belum)
            + ". Sahkan dulu di menu **✅ Approval QC**."
        )
        if st.session_state.get("_qc_app_shell") and hasattr(st, "page_link"):
            st.page_link("RQC.py", label="➡️ Buka Approval QC")
    elif sisipan_belum_qc:
        st.error(
            "🔒 **COA terkunci.** Pengiriman ini memuat Sisipan Hasil Produksi yang belum di-approve QC: "
            + ", ".join(f"Lot `{clean_str(v.get('lot_number'))}`" for v in sisipan_belum_qc)
            + ". Approve dulu di menu **✅ Approval QC** (bagian *Sisipan Hasil Produksi Menunggu QC*)."
        )
        if st.session_state.get("_qc_app_shell") and hasattr(st, "page_link"):
            st.page_link("RQC.py", label="➡️ Buka Approval QC")
    elif ce is None:
        st.error(
            "Modul `coa_engine.py` belum bisa dimuat. Pastikan file `coa_engine.py` ada di folder yang sama "
            f"dan `openpyxl` tercantum di `requirements.txt`. Detail: {_COA_IMPORT_ERROR}"
        )
    else:
        # ---------- Kelola file master (QC) ----------
        try:
            files_master = list_master_coa()
            err_storage = ""
        except Exception as e_ls:
            files_master, err_storage = [], str(e_ls)

        # Di Aplikasi QC hanya Admin QC yang boleh mengunggah / menghapus file master
        boleh_kelola_master = (not st.session_state.get("_qc_app_shell")
                               or st.session_state.get("rqc_role_key") == "admin_qc")
        if boleh_kelola_master:
            with st.expander(f"⚙️ Kelola File Master COA (QC) — {len(files_master)} file tersimpan", expanded=not files_master):
                if err_storage:
                    st.error(
                        f"Tidak bisa membaca bucket Storage `{BUCKET_COA_MASTER}`. Pastikan bucket & policy sudah dibuat "
                        f"(lihat SQL setup). Detail: {err_storage}"
                    )
                if files_master:
                    st.dataframe(
                        pd.DataFrame([{"File Master": f["name"], "Ukuran (KB)": f["size_kb"], "Diperbarui": f["versi"][:19].replace("T", " ")} for f in files_master]),
                        hide_index=True, width="stretch",
                    )
                up_files = st.file_uploader(
                    "Unggah / ganti file master COA (.xlsx). Nama file sama = menggantikan versi lama.",
                    type=["xlsx"], accept_multiple_files=True, key="up_master_coa",
                )
                if up_files and st.button("⬆️ Simpan ke Supabase Storage", type="primary", key="btn_up_master_coa"):
                    for uf in up_files:
                        data_up = uf.getvalue()
                        try:
                            lst_cek = ce.daftar_sheet_coa(data_up)
                            n_ok = sum(1 for x in lst_cek if x["didukung"])
                            if n_ok == 0:
                                st.error(f"❌ `{uf.name}`: tidak ditemukan sheet COA standar yang aktif (visible). Tidak diunggah.")
                                continue
                            nm_simpan = nama_file_aman(uf.name)
                            unggah_master_coa(nm_simpan, data_up)
                            st.success(f"✅ `{nm_simpan}` tersimpan — {n_ok} sheet COA siap pakai (dari {len(lst_cek)} sheet aktif).")
                        except Exception as e_up:
                            _err.catat("laporan_pengiriman.py · gagal mengunggah", e_up)
                            st.error(f"❌ Gagal mengunggah `{uf.name}`: {e_up}")
                if files_master:
                    c_del1, c_del2 = st.columns([3, 1])
                    with c_del1:
                        f_hapus = st.selectbox("Hapus file master:", ["-"] + [f["name"] for f in files_master], key="sel_hapus_master_coa")
                    with c_del2:
                        st.write("")
                        st.write("")
                        if st.button("🗑️ Hapus", key="btn_hapus_master_coa", disabled=(f_hapus == "-"), width="stretch"):
                            try:
                                hapus_master_coa(f_hapus)
                                st.success(f"`{f_hapus}` dihapus.")
                                st.rerun()
                            except Exception as e_del:
                                _err.catat("laporan_pengiriman.py · gagal menghapus", e_del)
                                st.error(f"Gagal menghapus: {e_del}")
        elif err_storage:
            st.error(f"Tidak bisa membaca file master COA. Lapor Admin QC. Detail: {err_storage}")

        if not ce.cari_libreoffice():
            st.error(
                "❌ LibreOffice belum terpasang di server, sehingga COA PDF belum bisa dibuat. "
                "Tambahkan file `packages.txt` berisi `libreoffice-calc-nogui`, `fonts-liberation`, "
                "`fonts-crosextra-carlito` di repo, lalu reboot aplikasi dari menu Manage app."
            )

        # ---------- Validasi pilihan pengiriman ----------
        parts_coa = sorted({clean_str(x.get('Part Number')).upper() for x in rows_for_coa})
        custs_coa = sorted({clean_str(x.get('Customer')) for x in rows_for_coa})
        if not files_master:
            st.info("Unggah minimal 1 file master COA di panel ⚙️ di atas untuk mulai mencetak COA resmi."
                    if boleh_kelola_master else "File master COA belum ada. Minta Admin QC mengunggahnya.")
        elif len(parts_coa) != 1 or len(custs_coa) != 1:
            st.warning("COA resmi dibuat untuk **1 produk & 1 customer**. Pilih baris dari satu produk dan satu customer saja.")
        else:
            pn_coa = parts_coa[0]
            cust_coa = custs_coa[0]

            peta_db, status_peta = ambil_peta_sheet(pn_coa, cust_coa)
            cust_up = kunci_customer(cust_coa)

            st.markdown(f"**Produk:** `{pn_coa}`  |  **Customer (data kirim):** {cust_coa}")
            if status_peta == "tersimpan":
                st.caption("📌 Format COA untuk produk & customer ini sudah pernah dipilih — otomatis terpilih (tetap bisa diganti).")
            elif status_peta == "saran":
                st.caption(f"💡 Belum ada pilihan untuk customer ini. Saran dari pengiriman produk yang sama: `{peta_db.get('sheet_name')}`.")
            else:
                st.caption("🆕 Pertama kali untuk produk & customer ini — pilih File Master lalu Sheet format COA yang sesuai.")

            # ---------- Dropdown 1: File Master ----------
            nama_files = [f["name"] for f in files_master]
            idx_file_def = nama_files.index(peta_db["file_master"]) if (peta_db and peta_db.get("file_master") in nama_files) else 0
            c_f1, c_f2 = st.columns([1, 1])
            with c_f1:
                file_pilih_nm = st.selectbox(
                    "1️⃣ File Master COA", nama_files, index=idx_file_def,
                    key=f"sel_file_coa_{pn_coa}_{cust_up}",
                )
            file_pilih = next(f for f in files_master if f["name"] == file_pilih_nm)

            # Hanya file terpilih yang dibaca (cepat; hasil tersimpan di cache sampai file diganti QC)
            with st.spinner(f"Membaca daftar sheet `{file_pilih_nm}`..."):
                try:
                    indeks = [{**x, "file": file_pilih["name"], "versi": file_pilih["versi"]}
                              for x in indeks_sheet_master(file_pilih["name"], file_pilih["versi"])]
                except Exception as e_idx:
                    _err.catat("laporan_pengiriman.py · utama", e_idx)
                    indeks = []
                    st.error(f"File `{file_pilih_nm}` tidak bisa dibaca: {e_idx}")
            indeks_ok = [x for x in indeks if x["didukung"]]
            n_tidak = len(indeks) - len(indeks_ok)

            def _lbl_sheet(x):
                desk = x.get('product_description') or x.get('customer_master') or ""
                return f"{x['sheet'].strip()}  —  {desk}" if desk else x['sheet'].strip()

            # Urutan sheet: pilihan tersimpan dulu, lalu yang nama customer di master-nya mirip, lalu sisanya (A-Z)
            def _skor(x):
                if peta_db and x["file"] == peta_db.get("file_master") and x["sheet"] == peta_db.get("sheet_name"):
                    return 0
                cm = kunci_customer(x.get("customer_master"))
                if cm and (cm in cust_up or cust_up in cm or any(t in cm for t in cust_up.split() if len(t) > 3 and t not in ("PT.", "PT"))):
                    return 1
                return 2
            indeks_ok = sorted(indeks_ok, key=lambda x: (_skor(x), x["sheet"].strip().upper()))

            if not indeks_ok:
                st.error(f"Tidak ada sheet COA standar yang bisa dipakai di `{file_pilih_nm}`. Pilih file master lain.")
            else:
                # ---------- Dropdown 2: Sheet / format COA ----------
                with c_f2:
                    opsi_lbl = [_lbl_sheet(x) for x in indeks_ok]
                    sel_lbl = st.selectbox(
                        "2️⃣ Sheet / Format COA", opsi_lbl, index=0,
                        help="Bisa diketik untuk mencari (nama sheet atau Product Description). Teks setelah tanda — adalah Product Description di master.",
                        key=f"sel_sheet_coa_{pn_coa}_{cust_up}_{file_pilih_nm}",
                    )
                    if n_tidak:
                        st.caption(f"{len(indeks_ok)} sheet siap pakai • {n_tidak} sheet format khusus (mis. AWI) belum didukung.")
                sheet_pilih = indeks_ok[opsi_lbl.index(sel_lbl)]

                with st.container(border=True):
                    st.markdown(f"📄 **Format terpilih:** `{sheet_pilih['sheet'].strip()}`  dari  `{file_pilih_nm}`")
                    ingat_peta = st.checkbox(
                        f"Ingat pilihan ini untuk `{pn_coa}` → {cust_coa}", value=True, key=f"chk_ingat_coa_{pn_coa}_{cust_up}"
                    )

                    for w_r in risiko_sheet_cached(sheet_pilih["file"], sheet_pilih["versi"], sheet_pilih["sheet"]):
                        st.warning(f"⚠️ {w_r} Cek ulang hasilnya sebelum dikirim.")
                    with st.spinner("Membaca isian bawaan master (sekali saja per sheet)..."):
                        isian_master = isian_master_cached(sheet_pilih["file"], sheet_pilih["versi"], sheet_pilih["sheet"])
                        isian_sheet = isian_sheet_cached(sheet_pilih["file"], sheet_pilih["versi"], sheet_pilih["sheet"])
                    # Form adaptif: hanya isian yang barisnya ADA di sheet master yang ditampilkan.
                    # Sel berisi rumus Excel (mis. VLOOKUP kode material) terisi otomatis -> tidak dijadikan isian.
                    is_preform_coa = "PREFORM" in str(sheet_pilih["file"]).upper() or "PREFORM" in clean_str(coa_header_info.get("Produk", "")).upper()
                    isian_rumus = set(isian_sheet.get("rumus", []))
                    isian_tersedia = [
                        (k_i, lbl_i, cak_i)
                        for k_i, lbl_i, cak_i in ce.ISIAN_EDIT
                        if k_i in isian_sheet.get("tersedia", []) and k_i not in isian_rumus
                    ]
                    isian_kirim_def = [x for x in isian_tersedia if x[2] == "kirim"]
                    isian_coa_def = [x for x in isian_tersedia if x[2] == "coa"]

                    # ---------- Data lot dari laporan: 1 COA per tanggal produksi ----------
                    lot_qty_coa = [
                        (r_c['Production Lot'], int(r_c['Delivery Quantity (Pcs)']))
                        for _, r_c in df_coa.iterrows()
                    ]
                    total_kirim = int(df_coa['Delivery Quantity (Pcs)'].sum()) if not df_coa.empty else 0
                    ks = coa_header_info['KeySuffix']

                    # ---------- Barang Area Oke Sortir (luar rak, lot belum tercatat): lot diisi QC ----------
                    lot_qty_coa, sortir_lengkap = render_lot_area_sortir(rows_for_coa, lot_qty_coa, df_master_coa, ks)
                    grup_tanggal = ce.kelompokkan_per_tanggal_produksi(lot_qty_coa)

                    riwayat_ok, riwayat_err = riwayat_coa_siap()
                    if not riwayat_ok:
                        st.warning(
                            f"⚠️ Tabel database COA `{TBL_COA_RIWAYAT}` belum ada, jadi Certificate No. masih diketik manual "
                            "dan COA belum tercatat di Riwayat. Jalankan `setup_coa_riwayat.sql` di Supabase sekali."
                        )
                    try:
                        coa_sudah_ada = riwayat_aktif_pengiriman(ks) if riwayat_ok else []
                    except Exception:
                        coa_sudah_ada = []

                    saran_nomor = []
                    if riwayat_ok:
                        try:
                            _skr = get_waktu_jkt()
                            _berikut = nomor_coa_berikutnya(_skr.year, _skr.month)
                            saran_nomor = [format_nomor_coa(_skr.year, _skr.month, _berikut + i) for i in range(12)]
                        except Exception:
                            saran_nomor = []
                    # Lembar tambahan (kosong) untuk revisi cepat: mis. lot Area Sortir dari tanggal produksi lain.
                    # Di luar form agar jumlah kartu langsung bertambah saat angka diubah.
                    n_tambah = st.number_input(
                        "➕ Tambah lembar COA", min_value=0, max_value=10, value=0, step=1,
                        key=f"coa_tambah_{ks}",
                        help="Lembar kosong untuk tanggal produksi lain. Isi lot & qty-nya, lalu kurangi qty yang sama "
                             "dari lembar asal, agar total COA tetap sama dengan total terkirim.",
                    )
                    grup_tanggal = list(grup_tanggal) + [("TAMBAHAN", [])] * int(n_tambah)
                    with st.form(key=f"form_coa_{ks}_{sheet_pilih['sheet']}", border=False):
                        # ---------- Isian bersama (berlaku untuk semua COA pengiriman ini) ----------
                        tgl_kirim_opsi = sorted({
                            tanggal_pengiriman(x.get('Customer'), "", clean_str(x.get('Tanggal Muat')))
                            for x in rows_for_coa if clean_str(x.get('Tanggal Muat'))}, reverse=True)
                        c_i1, c_i2, c_i3 = st.columns([1.4, 0.8, 1.2])
                        with c_i1:
                            cust_default = clean_str(isian_master.get("customer")) or nama_dasar_customer(cust_coa)
                            cust_cetak = st.text_input(
                                "Customer Name (tercetak)", value=cust_default,
                                help="Default memakai nama resmi yang sudah tertulis di master (bila ada), selain itu nama dari data kirim.",
                                key=f"coa_cust_{ks}_{sheet_pilih['sheet']}",
                            )
                        with c_i2:
                            tgl_muat_default = (
                                datetime.strptime(tgl_kirim_opsi[0], "%Y-%m-%d").date() if tgl_kirim_opsi
                                else get_waktu_jkt().date()
                            )
                            tgl_kirim_val = st.date_input(
                                "Delivery Date", value=tgl_muat_default, format="DD/MM/YYYY", key=f"coa_deliv_{ks}",
                                help="Otomatis tanggal muat. Ganti bila truk berangkat di tanggal lain (mis. muat malam, berangkat besok).",
                            )
                        with c_i3:
                            note_coa = st.text_input("Note (opsional, untuk semua COA)", key=f"coa_note_{ks}")
                        nama_pembuat = clean_str(st.session_state.get("rqc_nama"))  # nama dari login Aplikasi QC
                        if riwayat_ok and not nama_pembuat:
                            nama_pembuat = st.text_input(
                                "Nama pembuat COA * (untuk pendataan, tidak tercetak di COA)",
                                value=st.session_state.get("coa_nama_pembuat", ""),
                                placeholder="mis. Rosi (QC Delivery)",
                                key=f"coa_pembuat_{ks}",
                            )

                        # ---------- Isian kepala sesuai master (per pengiriman) ----------
                        # Yang KOSONG di master -> tampil untuk diisi QC.
                        # Yang SUDAH TERISI di master -> otomatis tercetak; bisa diubah lewat expander bila perlu.
                        isian_kirim_nilai = {}
                        nilai_master = isian_sheet.get("nilai", {})
                        kirim_kosong = [x for x in isian_kirim_def if not clean_str(nilai_master.get(x[0]))]
                        kirim_terisi = [x for x in isian_kirim_def if clean_str(nilai_master.get(x[0]))]
                        if kirim_kosong:
                            st.markdown("**⚠️ Isian yang kosong di master** — isi di sini (berlaku untuk semua COA pengiriman ini)")
                            kol_isian = st.columns(min(3, len(kirim_kosong)))
                            for i_k, (k_i, lbl_i, _) in enumerate(kirim_kosong):
                                with kol_isian[i_k % len(kol_isian)]:
                                    isian_kirim_nilai[k_i] = st.text_input(
                                        lbl_i, value="",
                                        placeholder=("mis. PET 14 + Holcobatch" if k_i == "composition" else "Ketik di sini"),
                                        key=f"coa_isi_{k_i}_{ks}_{sheet_pilih['sheet']}",
                                    )
                            st.caption("Sebaiknya QC juga melengkapi baris ini di file master agar berikutnya terisi otomatis.")
                        if kirim_terisi:
                            st.caption("✅ Sudah terisi dari master: " + " · ".join(
                                f"{lbl} = **{clean_str(nilai_master.get(k))}**" for k, lbl, _ in kirim_terisi))
                            with st.expander("✏️ Ubah isian yang sudah terisi di master (jarang perlu)"):
                                kol_isian2 = st.columns(min(3, len(kirim_terisi)))
                                for i_k, (k_i, lbl_i, _) in enumerate(kirim_terisi):
                                    with kol_isian2[i_k % len(kol_isian2)]:
                                        isian_kirim_nilai[k_i] = st.text_input(
                                            lbl_i, value=clean_str(nilai_master.get(k_i)),
                                            key=f"coa_isi_{k_i}_{ks}_{sheet_pilih['sheet']}",
                                        )
                        if isian_rumus:
                            st.caption("🔢 Terisi otomatis oleh rumus di master: " + ", ".join(
                                lbl for k, lbl, _ in ce.ISIAN_EDIT if k in isian_rumus))
                        tidak_ada = [lbl for k_i, lbl, _ in ce.ISIAN_EDIT if k_i in ("product_code", "product_number") and k_i not in isian_sheet.get("tersedia", [])]
                        if tidak_ada:
                            st.caption("ℹ️ Format COA ini tidak memiliki baris " + " / ".join(tidak_ada) + ", jadi tidak ditampilkan.")
                        pcode_cetak = isian_kirim_nilai.get("product_code", "")
                        pnum_cetak = isian_kirim_nilai.get("product_number", "")

                        n_coa = len(grup_tanggal)
                        # 1 lembar COA memuat 1 tanggal produksi (salinan kiri) atau 2 tanggal berdampingan (kiri & kanan)
                        salinan = 2 if int(isian_sheet.get("salinan") or 1) >= 2 else 1
                        n_lembar = (n_coa + salinan - 1) // salinan
                        if n_coa > 1:
                            if salinan == 2:
                                st.info(
                                    f"📑 Pengiriman ini berisi lot dari **{n_coa} tanggal produksi** → **{n_coa} COA** "
                                    f"(masing-masing punya Certificate No.), dicetak dalam **{n_lembar} lembar**: "
                                    "2 COA berdampingan kiri & kanan per lembar."
                                )
                            else:
                                st.info(f"📑 Pengiriman ini berisi lot dari **{n_coa} tanggal produksi** → **{n_lembar} lembar COA** terpisah.")

                        # ---------- Kartu per tanggal produksi ----------
                        rencana_coa = []
                        for i_g, (tgl_g, lots_g) in enumerate(grup_tanggal, start=1):
                            hal_g = (i_g - 1) // salinan + 1
                            sisi_g = "kiri" if (i_g - 1) % salinan == 0 else "kanan"
                            ket_lembar = f"Lembar {hal_g}" + (f" ({sisi_g})" if salinan == 2 and n_coa > 1 else "")
                            tabel_g, tanpa_shift_g = ce.susun_tabel_shift(lots_g)
                            total_g = sum(v["qty"] for v in tabel_g.values())
                            tak_baku_g = [
                                (re.sub(r'\s+', '', str(lt)).upper(), ce.shift_dari_lot(lt))
                                for lt, _ in lots_g
                                if not ce.POLA_LOT.match(re.sub(r'\s+', '', str(lt)).upper()) and ce.shift_dari_lot(lt) != "-"
                            ]
                            cert_g = ""
                            with st.container(border=True):
                                if tgl_g == "TAMBAHAN":
                                    st.markdown(f"**{ket_lembar}** — ➕ Lembar tambahan")
                                    tgl_prod_g = st.date_input("Production Date lembar ini:", value=tgl_kirim_val,
                                                               format="DD/MM/YYYY", key=f"coa_prod_tambah_{ks}_{i_g}")
                                elif tgl_g is not None:
                                    st.markdown(f"**{ket_lembar}** — Production Date **{tgl_g.strftime('%d-%m-%Y')}**  |  {total_g:,} pcs")
                                    tgl_prod_g = tgl_g
                                else:
                                    st.markdown(f"**{ket_lembar}** — ⚠️ tanggal produksi tidak terbaca dari No. Lot")
                                    tgl_prod_g = st.date_input("Tentukan Production Date untuk lot ini:", value=tgl_kirim_val, key=f"coa_prod_manual_{ks}_{i_g}")
                                c_g1, c_g2 = st.columns([1, 2])
                                with c_g1:
                                    if riwayat_ok:
                                        cert_g = st.text_input(
                                            "Certificate No. (kosongkan = otomatis)",
                                            placeholder=f"Otomatis: {saran_nomor[i_g - 1] if i_g - 1 < len(saran_nomor) else 'nomor berikutnya'}",
                                            help="Boleh diketik sendiri (mis. melanjutkan nomor master manual). "
                                                 "Format MJS/QC/YY/MM/NNN dan belum pernah dipakai. "
                                                 "Diabaikan bila COA ini hanya cetak ulang (nomor tetap).",
                                            key=f"coa_cert_auto_{ks}_{i_g}",
                                        )
                                    else:
                                        cert_g = st.text_input(
                                            "Certificate No. *", placeholder="Diketik QC",
                                            key=f"coa_cert_{ks}_{tgl_g.isoformat() if hasattr(tgl_g, 'isoformat') else i_g}",
                                        )
                                    # Isian per COA (mis. data bahan baku) — bisa beda tiap tanggal produksi
                                    isian_coa_nilai = {}
                                    if is_preform_coa and n_coa > 1 and any(x[0] == "composition" for x in isian_kirim_def):
                                        komp_g = st.text_input(
                                            "Composition COA ini (opsional)",
                                            placeholder="Kosongkan = sama dengan isian di atas",
                                            help="Isi hanya bila resin tanggal produksi ini berbeda.",
                                            key=f"coa_komp_{ks}_{i_g}_{sheet_pilih['sheet']}",
                                        )
                                        if clean_str(komp_g):
                                            isian_coa_nilai["composition"] = komp_g
                                    for k_i, lbl_i, _ in isian_coa_def:
                                        nilai_m = clean_str(isian_sheet.get("nilai", {}).get(k_i))
                                        isian_coa_nilai[k_i] = st.text_input(
                                            lbl_i + ("" if nilai_m else " ⚠️"), value=nilai_m,
                                            placeholder="Kosong di master — ketik di sini",
                                            key=f"coa_isi_{k_i}_{ks}_{i_g}_{sheet_pilih['sheet']}",
                                        )
                                with c_g2:
                                    # Tabel bisa diedit QC (mis. barang Bongkaran tanpa No. Lot: isi lot, shift & qty
                                    # dari catatan manual delivery). Beberapa lot dalam 1 shift dipisah koma.
                                    df_tabel_awal = pd.DataFrame([
                                        {"Shift": sh, "Production Lot": ", ".join(v["lots"]), "Delivery Quantity (pcs)": int(v["qty"])}
                                        for sh, v in tabel_g.items()
                                    ])
                                    df_tabel_edit = st.data_editor(
                                        df_tabel_awal,
                                        hide_index=True,
                                        width="stretch",
                                        num_rows="fixed",
                                        disabled=["Shift"],
                                        column_config={
                                            "Production Lot": st.column_config.TextColumn(
                                                "Production Lot", help="Beberapa lot dalam 1 shift pisahkan dengan koma"
                                            ),
                                            "Delivery Quantity (pcs)": st.column_config.NumberColumn(
                                                "Delivery Quantity (pcs)", min_value=0, step=1, format="%d"
                                            ),
                                        },
                                        key=f"coa_tabel_{ks}_{i_g}",
                                    )
                                    tabel_g = {}
                                    for _, r_t in df_tabel_edit.iterrows():
                                        lots_t = [x.strip().upper() for x in str(r_t.get("Production Lot") or "").split(",") if x.strip()]
                                        tabel_g[str(r_t["Shift"])] = {
                                            "lots": lots_t,
                                            "qty": int(pd.to_numeric(r_t.get("Delivery Quantity (pcs)"), errors="coerce") or 0),
                                        }
                                    total_g = sum(v["qty"] for v in tabel_g.values())
                                    st.caption(f"TOTAL tanggal produksi ini: **{total_g:,} pcs** — tabel bisa diedit (lot, qty).")
                                if tak_baku_g:
                                    st.warning(
                                        "⚠️ Lot tidak sesuai format baku 9 karakter (Mesin 1–6, Grup A–D, Shift 1–3, DDMMYY), "
                                        "kemungkinan salah ketik saat inbound — cek label fisik: "
                                        + ", ".join(f"`{l}` → Shift {sh}" for l, sh in tak_baku_g)
                                    )
                                if tanpa_shift_g and not sortir_lengkap:
                                    st.info("📦 Barang **luar rak**: isi lot-nya di kotak 📦 di atas (bukan di tabel ini), lalu tekan ✔ Terapkan.")
                                elif tanpa_shift_g:
                                    st.warning(
                                        "✍️ Lot/shift tidak terbaca otomatis (mis. barang Bongkaran): "
                                        + ", ".join(f"`{l}` ({q:,} pcs)" for l, q in tanpa_shift_g)
                                        + ". Isi **Production Lot** & **Delivery Quantity** pada baris shift yang sesuai "
                                        "di tabel, berdasarkan catatan manual delivery."
                                    )
                            rencana_coa.append({"tgl": tgl_prod_g, "cert": clean_str(cert_g), "tabel": tabel_g, "total": total_g,
                                                "hal": hal_g, "sisi": sisi_g, "idx": i_g,
                                                "isian_coa": {k: clean_str(v) for k, v in isian_coa_nilai.items() if clean_str(v)}})

                        total_semua = sum(x["total"] for x in rencana_coa)
                        if total_semua != total_kirim:
                            st.error(f"❌ Total di COA {total_semua:,} pcs ≠ total terkirim {total_kirim:,} pcs. Periksa lot yang ditandai di atas.")

                        if riwayat_ok:
                            with st.container(border=True):
                                st.markdown(
                                    "ℹ️ **Nomor Certificate** — format `MJS/QC/YY/MM/NNN`, urut kembali ke 001 tiap ganti bulan. "
                                    "Kosongkan = otomatis; boleh diketik asal belum pernah dipakai.  \n"
                                    "• **Cetak ulang** atau hanya ganti **Delivery Date / nama customer / note** → nomor **tetap sama**.  \n"
                                    "• **Lot, qty, production date, atau hasil uji diubah** → **nomor baru**, nomor lama otomatis **BATAL**.  \n"
                                    "• Salah nomor setelah tercetak → **Admin QC** mengoreksi di menu **📚 Riwayat COA**."
                                )
                                if coa_sudah_ada:
                                    st.caption("📌 Pengiriman ini sudah punya COA: " + " · ".join(
                                        f"**{r['certificate_no']}** (COA ke-{r.get('halaman_ke') or 1}, oleh {r.get('dibuat_oleh') or '-'})"
                                        for r in coa_sudah_ada))

                        st.caption("Isian di atas baru diproses saat tombol ditekan, jadi mengetik tidak membuat halaman memuat ulang.")
                        btn_kirim = st.form_submit_button(
                            f"🧾 Buat {n_coa} COA Resmi (PDF, {n_lembar} lembar)" if n_coa > 1 else "🧾 Buat COA Resmi (PDF)",
                            type="primary", width="stretch",
                        )

                    # Susun lembar: tiap lembar = 1 atau 2 tanggal produksi
                    lembar_coa = []
                    for rc in rencana_coa:
                        if rc["sisi"] == "kiri":
                            lembar_coa.append({"hal": rc["hal"], "isi": [rc]})
                        else:
                            lembar_coa[-1]["isi"].append(rc)
                    certs = [re.sub(r"\s+", "", x["cert"]).upper() for x in rencana_coa]
                    cert_kosong = (not riwayat_ok) and any(not c for c in certs)
                    cert_dobel = len(set(c for c in certs if c)) < len([c for c in certs if c])
                    cert_salah_format = [c for c in certs if c and riwayat_ok and urai_nomor_coa(c) is None]
                    btn_buat = False
                    if btn_kirim:
                        if riwayat_ok and not clean_str(nama_pembuat):
                            st.error("❌ Isi **Nama pembuat COA** terlebih dahulu (untuk pendataan, tidak tercetak di COA).")
                        elif cert_kosong:
                            st.error("❌ Isi **Certificate No.** di setiap COA terlebih dahulu.")
                        elif total_semua != total_kirim:
                            st.error(
                                f"❌ Total di tabel COA {total_semua:,} pcs belum sama dengan total terkirim {total_kirim:,} pcs. "
                                "Lengkapi / koreksi qty di tabel shift."
                            )
                        elif any(rc["total"] <= 0 for rc in rencana_coa):
                            st.error(
                                "❌ Ada lembar COA yang masih kosong (0 pcs): "
                                + ", ".join(f"Lembar {rc['hal']}" + (f" ({rc['sisi']})" if salinan == 2 else "") for rc in rencana_coa if rc["total"] <= 0)
                                + ". Isi tabelnya atau kurangi angka **➕ Tambah lembar COA**."
                            )
                        elif any(v["qty"] > 0 and not v["lots"] for rc in rencana_coa for v in rc["tabel"].values()):
                            st.error("❌ Ada baris shift berisi qty tetapi Production Lot kosong.")
                        elif cert_dobel:
                            st.error("❌ Certificate No. tidak boleh sama antar COA.")
                        elif cert_salah_format:
                            st.error(
                                "❌ Format Certificate No. salah: " + ", ".join(f"`{c}`" for c in cert_salah_format)
                                + ". Contoh yang benar: `MJS/QC/27/01/012`."
                            )
                        else:
                            # Nomor yang diketik harus belum pernah ada di riwayat (AKTIF / BATAL / DIKOREKSI)
                            sudah_dipakai = []
                            if riwayat_ok:
                                for c in [c for c in certs if c]:
                                    try:
                                        d_c = cek_nomor_coa_dipakai(c)
                                    except Exception:
                                        d_c = None
                                    if d_c:
                                        th_c, bl_c, _u = urai_nomor_coa(c)
                                        sudah_dipakai.append(
                                            f"`{c}` sudah dipakai ({d_c.get('status')}, {d_c.get('customer_cetak') or d_c.get('customer') or '-'}) "
                                            f"— nomor kosong berikutnya `{format_nomor_coa(th_c, bl_c, nomor_coa_berikutnya(th_c, bl_c))}`"
                                        )
                            if sudah_dipakai:
                                st.error("❌ " + "  \n".join(sudah_dipakai))
                            else:
                                btn_buat = True

                    key_hasil = f"coa_hasil_{ks}"
                    if btn_buat:
                        if clean_str(nama_pembuat):
                            st.session_state["coa_nama_pembuat"] = clean_str(nama_pembuat)
                        hasil_list = []
                        fn_cust = re.sub(r'[^A-Za-z0-9_-]+', '_', clean_str(cust_cetak)).strip('_')
                        master_bytes_gen = download_master_coa(sheet_pilih["file"], sheet_pilih["versi"])
                        data_bersama = {
                            "customer": clean_str(cust_cetak),
                            "delivery_date": tgl_kirim_val,
                            "note": clean_str(note_coa),
                            "product_code": clean_str(pcode_cetak),
                            "product_number": clean_str(pnum_cetak),
                            **{k: clean_str(v) for k, v in isian_kirim_nilai.items() if k not in ("product_code", "product_number")},
                        }
                        try:
                            aktif_lama = riwayat_aktif_pengiriman(ks) if riwayat_ok else []
                        except Exception:
                            aktif_lama = []
                        cert_terpakai = set()
                        komp_bersama = clean_str(isian_kirim_nilai.get("composition")) or clean_str(nilai_master.get("composition"))

                        def _data_sisi(rc_s, lb_s):
                            """Isian 1 COA (1 tanggal produksi)."""
                            d = {"production_date": rc_s["tgl"], "tabel_shift": rc_s["tabel"], **rc_s.get("isian_coa", {})}
                            if any(x.get("isian_coa", {}).get("composition") for x in lb_s["isi"]):
                                # Resin beda per tanggal produksi: kiri & kanan ditulis masing-masing
                                d["composition"] = rc_s.get("isian_coa", {}).get("composition") or komp_bersama
                            return d

                        def _nomor_coa(rc_s, d_sisi):
                            """Return (nomor, jenis, rekaman_lama_cetak_ulang, nomor_baru?) untuk 1 COA."""
                            if not riwayat_ok:
                                return rc_s["cert"], "manual", None, False
                            # Delivery date, nama customer tercetak & note bukan isi sertifikat: tidak ikut sidik,
                            # sehingga mengubahnya tetap memakai nomor yang sama.
                            bersama_sidik = {k: v for k, v in data_bersama.items() if k not in KUNCI_DATA_KIRIM_COA}
                            sidik = sidik_coa({"kirim": ks, "file": sheet_pilih["file"], "sheet": sheet_pilih["sheet"],
                                               "bersama": bersama_sidik, "coa": d_sisi})
                            ada = cari_coa_sidik(sidik)
                            if ada:
                                try:
                                    supabase.table(TBL_COA_RIWAYAT).update({
                                        "delivery_date": tgl_kirim_val.isoformat(),
                                        "customer_cetak": clean_str(cust_cetak),
                                    }).eq("id", ada["id"]).execute()
                                except Exception:
                                    pass
                                return ada["certificate_no"], "cetak_ulang", ada, False
                            lama = [r for r in aktif_lama if int(r.get("halaman_ke") or 1) == rc_s["idx"]]
                            lots_s = [l for sh in ce.SHIFT_ROMAWI for l in rc_s["tabel"].get(sh, {}).get("lots", [])]
                            nomor_ketik = re.sub(r"\s+", "", rc_s.get("cert") or "").upper()
                            if nomor_ketik:
                                dipakai = cek_nomor_coa_dipakai(nomor_ketik)
                                if dipakai:
                                    th_k, bl_k, _u = urai_nomor_coa(nomor_ketik)
                                    raise ValueError(
                                        f"Nomor {nomor_ketik} sudah dipakai ({dipakai.get('status')}, "
                                        f"{dipakai.get('customer_cetak') or dipakai.get('customer') or '-'}). "
                                        f"Nomor kosong berikutnya: {format_nomor_coa(th_k, bl_k, nomor_coa_berikutnya(th_k, bl_k))}"
                                    )
                            nomor = daftarkan_coa_baru({
                                "dibuat_oleh": clean_str(nama_pembuat),
                                "login_role": clean_str(st.session_state.get("rqc_role_label")),
                                "customer": cust_coa, "customer_cetak": clean_str(cust_cetak),
                                "part_number": pn_coa, "nama_produk": clean_str(coa_header_info.get("Produk")),
                                "delivery_date": tgl_kirim_val.isoformat(),
                                "production_dates": rc_s["tgl"].strftime("%d-%m-%Y") if rc_s["tgl"] else "",
                                "lot": ", ".join(lots_s), "qty_pcs": int(rc_s["total"]),
                                "file_master": sheet_pilih["file"], "sheet_name": sheet_pilih["sheet"],
                                "kunci_kirim": ks, "halaman_ke": rc_s["idx"], "sidik": sidik,
                                "data_json": {
                                    **{k: (v.isoformat() if isinstance(v, (date, datetime)) else v) for k, v in data_bersama.items()},
                                    **{k: (v.isoformat() if isinstance(v, (date, datetime)) else v)
                                       for k, v in d_sisi.items() if k != "tabel_shift"},
                                    "tabel": rc_s["tabel"],
                                    # Lot barang luar rak yang diisi QC (tidak ikut sidik): dipakai lagi saat cetak ulang
                                    "lot_luar_rak": [list(x) for x in (st.session_state.get(f"coa_sortir_{ks}_lot") or [])],
                                },
                            }, nomor_manual=nomor_ketik)
                            for r in lama:
                                batalkan_coa(r["certificate_no"], "Revisi: isian COA diubah", nomor)
                            return nomor, ("revisi" if lama else "baru"), None, True

                        with st.spinner(f"Membuat {n_coa} COA ({n_lembar} lembar)..."):
                            for lb in lembar_coa:
                                nomor_baru = []
                                try:
                                    sisi_data, info_nomor = [], []
                                    for rc_s in lb["isi"]:
                                        d_sisi = _data_sisi(rc_s, lb)
                                        nomor, jenis, ada, baru = _nomor_coa(rc_s, d_sisi)
                                        if baru:
                                            nomor_baru.append(nomor)
                                        d_sisi["certificate_no"] = nomor
                                        sisi_data.append(d_sisi)
                                        info_nomor.append((nomor, jenis, ada, rc_s["tgl"]))
                                    data_coa = {**data_bersama, **sisi_data[0]}
                                    if len(sisi_data) > 1:
                                        data_coa["kanan"] = sisi_data[1]
                                    xlsx_bytes, lap_coa = ce.buat_coa(master_bytes_gen, sheet_pilih["sheet"], data_coa)
                                    # Render ke PDF (LibreOffice): ringan (~100 KB), tidak bisa diubah, rumus sudah terhitung
                                    hasil_bytes = ce.ke_pdf(xlsx_bytes)
                                    for nomor, jenis, ada, _t in info_nomor:
                                        cert_terpakai.add(nomor)
                                        if jenis == "cetak_ulang":
                                            try:
                                                tandai_cetak_ulang(ada["id"], ada.get("jumlah_cetak"))
                                            except Exception:
                                                pass
                                    fn_cert = "_".join(re.sub(r'[^A-Za-z0-9_-]+', '_', n).strip('_') for n, *_ in info_nomor)
                                    jenis_lembar = [j for _n, j, *_ in info_nomor]
                                    hasil_list.append({
                                        "bytes": hasil_bytes,
                                        "nama": f"COA_{fn_cert}_{fn_cust}.pdf",
                                        "label": " & ".join(f"{n} (prod {t.strftime('%d-%m-%Y') if t else '-'})" for n, _j, _a, t in info_nomor),
                                        "jenis": jenis_lembar[0] if len(set(jenis_lembar)) == 1 else "campur",
                                        "catatan": [x for x in lap_coa if "berisi rumus" not in x and "disalin utuh" not in x],
                                    })
                                except Exception as e_coa:
                                    _err.catat("laporan_pengiriman.py · gagal membuat COA lembar", e_coa)
                                    st.error(f"❌ Gagal membuat COA lembar {lb['hal']}: {e_coa}")
                                    for nomor in nomor_baru:
                                        try:
                                            batalkan_coa(nomor, "Gagal dibuat (PDF tidak jadi)")
                                        except Exception:
                                            pass
                        if riwayat_ok and hasil_list and len(hasil_list) == len(lembar_coa):
                            # COA lama yang tidak ada lagi (mis. jumlah tanggal produksi berkurang) ikut dibatalkan
                            for r in aktif_lama:
                                if r["certificate_no"] not in cert_terpakai and int(r.get("halaman_ke") or 1) > n_coa:
                                    try:
                                        batalkan_coa(r["certificate_no"], "Revisi: jumlah COA berubah")
                                    except Exception:
                                        pass
                        if hasil_list:
                            st.session_state[key_hasil] = hasil_list
                            if ingat_peta:
                                try:
                                    simpan_peta_sheet(pn_coa, cust_coa, sheet_pilih["file"], sheet_pilih["sheet"])
                                except Exception as e_map:
                                    _err.catat("laporan_pengiriman.py · utama", e_map)
                                    st.warning(f"COA jadi, tetapi pemetaan sheet gagal disimpan (cek tabel `{TBL_COA_SHEET_MAP}`): {e_map}")

                    hasil_list = st.session_state.get(key_hasil)
                    if hasil_list:
                        st.success(f"✅ {len(hasil_list)} lembar COA resmi (PDF) siap cetak & arsip — tiap COA punya Certificate No. sendiri. Format, hasil uji, tanda tangan & stempel mengikuti master QC.")
                        ket_jenis = {
                            "baru": "🆕 nomor baru",
                            "cetak_ulang": "🔁 cetak ulang, nomor sama",
                            "revisi": "✏️ revisi, nomor lama dibatalkan",
                            "campur": "sebagian nomor baru / revisi",
                        }
                        for i_h, h in enumerate(hasil_list):
                            for cat in h["catatan"]:
                                st.warning(f"⚠️ {h['label']}: {cat}")
                            tambahan = f" · {ket_jenis[h['jenis']]}" if h.get("jenis") in ket_jenis else ""
                            st.download_button(
                                f"⬇️ Unduh COA {h['label']} (PDF, {len(h['bytes']) // 1024} KB){tambahan}", data=h["bytes"], file_name=h["nama"],
                                mime="application/pdf",
                                width="stretch", key=f"dl_{key_hasil}_{i_h}",
                            )
                        if len(hasil_list) > 1:
                            buf_zip = io.BytesIO()
                            with zipfile.ZipFile(buf_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                                for h in hasil_list:
                                    zf.writestr(h["nama"], h["bytes"])
                            st.download_button(
                                f"📦 Unduh Semua {len(hasil_list)} COA PDF (.zip)", data=buf_zip.getvalue(),
                                file_name=f"COA_{re.sub(r'[^A-Za-z0-9_-]+', '_', clean_str(cust_cetak)).strip('_') or 'pengiriman'}_{tgl_kirim_val.strftime('%Y%m%d')}.zip",
                                mime="application/zip", width="stretch", key=f"dlzip_{key_hasil}",
                            )
