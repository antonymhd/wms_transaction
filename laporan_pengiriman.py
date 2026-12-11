import streamlit as st
import pandas as pd
from supabase import create_client, Client
import io
import re
from datetime import datetime, timedelta, timezone

# ==========================================================
# 1. KONFIGURASI HALAMAN & KONEKSI SUPABASE
# ==========================================================
st.set_page_config(
    page_title="Laporan Pengiriman & Data COA - Hokkan Deltapack",
    page_icon="🚚",
    layout="wide"
)

TBL_LOG_MUTASI = 'log_mutasi_rak'


@st.cache_resource
def init_supabase() -> Client:
    url = str(st.secrets["supabase"]["url"]).strip().rstrip("/")
    key = str(st.secrets["supabase"]["key"]).strip()
    return create_client(url, key)


supabase = init_supabase()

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
        st.toast(f"Gagal memuat Master_Produk.csv: {e}", icon="🚨")
        return pd.DataFrame()


def get_master_konversi(df_master, part_num):
    pn = clean_str(part_num).upper()
    if df_master.empty or 'Part Number Clean' not in df_master.columns or pn not in df_master['Part Number Clean'].values:
        return 0, 0
    m_row = df_master[df_master['Part Number Clean'] == pn].iloc[0]
    isi_pallet = safe_int(m_row.get('Isi 1 Pallet (pcs)'), 0)
    col_satuan = 'Sac / Pallet' if pn.endswith('C') else 'Box / Pallet'
    pcs_per_satuan = safe_int(m_row.get(col_satuan), 0)
    return isi_pallet, pcs_per_satuan


def get_satuan_kemasan(part_number):
    pn = clean_str(part_number).upper()
    if pn.endswith(('D', 'G')):
        return "dus"
    if pn.endswith('C'):
        return "sak"
    if pn.endswith('A'):
        return "nictainer"
    return "qty"


def parse_shift_romawi(lot_str: str) -> str:
    """
    Mengekstrak Shift (I, II, III) dari nomor lot produksi Hokkan:
    - Pola umum: [Kode Mesin/Line][Shift 1/2/3][DDMMYY] -> cth: 1A1121126 (Shift I), 1B2121126 (Shift II), 1C3121126 (Shift III)
    - Pola alternatif: [Shift 1/2/3][Kode Mesin][DDMMYY] -> cth: 1A010126 (Shift I), 2A010126 (Shift II)
    """
    s = clean_str(lot_str).upper()
    if not s or s == "-":
        return "-"
    # Cek digit tepat sebelum 6 digit tanggal DDMMYY (misal 1A[1]121126)
    m_mid = re.search(r'([123])(\d{6})$', s)
    if m_mid:
        sh = m_mid.group(1)
        return {"1": "I", "2": "II", "3": "III"}.get(sh, "-")
    # Cek digit pertama (misal [1]A010126)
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


def parse_campur_dari_detail(detail_str: str) -> list:
    """
    Mengekstrak komposisi 2 lot dari detail_sistem log mutasi:
    - Format 1: Campur: LOT1 (10 sak) + LOT2 (15 sak)
    - Format 2: [CAMPUR 2 LOT: LOT1=10 + LOT2=15]
    Mengembalikan list [(lot1, qty_dus1), (lot2, qty_dus2)] atau [] jika bukan palet campur.
    """
    s = clean_str(detail_str)
    if not s:
        return []
    m1 = re.search(
        r'Campur:\s*([^(\|]+?)\s*\((\d+)\s*(?:Dus|Sak|Box|Sac|Nictainer|Qty)\)\s*\+\s*([^(\|]+?)\s*\((\d+)\s*(?:Dus|Sak|Box|Sac|Nictainer|Qty)\)',
        s,
        flags=re.IGNORECASE,
    )
    if m1:
        return [
            (clean_str(m1.group(1)), safe_int(m1.group(2), 0)),
            (clean_str(m1.group(3)), safe_int(m1.group(4), 0)),
        ]
    m2 = re.search(
        r'\[CAMPUR 2 LOT:\s*([^=\]]+)=\s*(\d+)\s*\+\s*([^=\]]+)=\s*(\d+)\s*\]',
        s,
        flags=re.IGNORECASE,
    )
    if m2:
        return [
            (clean_str(m2.group(1)), safe_int(m2.group(2), 0)),
            (clean_str(m2.group(3)), safe_int(m2.group(4), 0)),
        ]
    return []


def is_transaksi_pengiriman(row: dict) -> bool:
    """Menyaring hanya transaksi pengeluaran pengiriman customer/DO yang valid."""
    arus = clean_str(row.get('arus')).upper()
    jenis = clean_str(row.get('jenis_transaksi')).upper()
    tujuan = clean_str(row.get('tujuan_kategori')).upper()

    if arus != "KELUAR":
        return False
    # Kecualikan mutasi internal / koreksi / reversal inbound
    exclude_keywords = ["WIP", "ERROR CORRECTION", "EC:", "REVERSAL", "KOREKSI"]
    if any(kw in jenis for kw in exclude_keywords) or any(kw in tujuan for kw in exclude_keywords):
        return False
    return True


def fetch_pengiriman_logs(tgl_mulai, tgl_selesai) -> list:
    """Mengambil catatan pengiriman selesai dari Supabase pada rentang tanggal WIB."""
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
            .order("waktu_transaksi", desc=True)
            .range(start, start + step - 1)
            .execute()
        )
        batch = res.data or []
        semua.extend(batch)
        if len(batch) < step:
            break
        start += step

    df_master = load_master_produk()
    hasil = []
    for r in semua:
        if not is_transaksi_pengiriman(r):
            continue
        dt_utc = pd.to_datetime(r.get('waktu_transaksi'), utc=True, errors='coerce')
        if pd.notna(dt_utc):
            dt_wib = dt_utc + timedelta(hours=7)
            tgl_str = dt_wib.strftime("%Y-%m-%d")
            jam_str = dt_wib.strftime("%H:%M:%S")
        else:
            tgl_str = ""
            jam_str = ""

        pn = clean_str(r.get('part_number')).upper()
        nama = clean_str(r.get('nama_produk'))
        lot = clean_str(r.get('lot_number')) or "-"
        tujuan = clean_str(r.get('tujuan_kategori')) or clean_str(r.get('keterangan')) or "OUT (Tanpa Nama)"
        detail = clean_str(r.get('detail_sistem'))
        lok = clean_str(r.get('lokasi_rak'))

        m_pal = safe_int(r.get('mutasi_pallet'), 0)
        m_pec = safe_int(r.get('mutasi_pecahan'), 0)
        m_ec = safe_int(r.get('mutasi_eceran'), 0)
        raw_tot_pcs = safe_int(r.get('total_pcs'), 0)

        isi_p, pcs_s = get_master_konversi(df_master, pn)
        if isi_p > 0 and (m_pal > 0 or m_pec > 0):
            # Jika mutasi_eceran menyimpan total_pcs di log lama, hitung sisa pcs eceran murni
            rem_ec = m_ec if m_ec < pcs_s else 0
            tot_pcs = (m_pal * isi_p) + (m_pec * pcs_s) + rem_ec
        else:
            tot_pcs = raw_tot_pcs if raw_tot_pcs > 0 else m_ec

        hasil.append({
            'id': r.get('id'),
            'Tanggal Kirim': tgl_str,
            'Jam Outbound': jam_str,
            'Customer / Tujuan': tujuan,
            'Part Number': pn,
            'Nama Produk': nama,
            'Lot Number': lot,
            'Lokasi Asal': lok,
            'Pallet Utuh': m_pal,
            'Pecahan (Dus/Sak)': m_pec,
            'Total Pcs': int(tot_pcs),
            'Detail Sistem': detail,
            'Jenis Transaksi': clean_str(r.get('jenis_transaksi')),
        })
    return hasil


def generate_coa_breakdown(rows_selected: list, df_master: pd.DataFrame) -> pd.DataFrame:
    """
    Memecah transaksi pengiriman terpilih menjadi tabel COA per (Shift, Production Lot):
    - Jika palet campur 2 lot, otomatis dipecah menjadi 2 lot terpisah menggunakan konversi Master_Produk.csv.
    - Mengagregasi Delivery Quantity (pcs) per Production Lot & mengurutkan FIFO.
    """
    lot_qty_map = {}  # key: lot_clean -> total_pcs

    for r in rows_selected:
        pn = clean_str(r.get('Part Number')).upper()
        lot_raw = clean_str(r.get('Lot Number'))
        detail_raw = clean_str(r.get('Detail Sistem'))
        m_pal = safe_int(r.get('Pallet Utuh'), 0)
        m_pec = safe_int(r.get('Pecahan (Dus/Sak)'), 0)
        tot_pcs_row = safe_int(r.get('Total Pcs'), 0)

        isi_p, pcs_s = get_master_konversi(df_master, pn)
        pairs_campur = parse_campur_dari_detail(detail_raw)

        # Kasus 1: Transaksi melibatkan Palet Campur 2 Lot (memiliki tag komposisi jumlah dus/sak per lot)
        if len(pairs_campur) == 2 and pcs_s > 0:
            (l1, q_dus1), (l2, q_dus2) = pairs_campur
            pcs_1 = q_dus1 * pcs_s
            pcs_2 = q_dus2 * pcs_s

            # Jika dalam baris log yang sama juga ikut keluar palet utuh dari salah satu lot
            sisa_pcs_utuh = max(0, tot_pcs_row - (pcs_1 + pcs_2))
            if sisa_pcs_utuh > 0:
                pcs_1 += sisa_pcs_utuh

            lot_qty_map[l1] = lot_qty_map.get(l1, 0) + pcs_1
            lot_qty_map[l2] = lot_qty_map.get(l2, 0) + pcs_2

        # Kasus 2: Lot Number berisi '+' namun tanpa tag jumlah spesifik -> bagi proporsional atau tampilkan apa adanya
        elif "+" in lot_raw and len([x.strip() for x in lot_raw.split("+") if x.strip()]) == 2:
            parts = [x.strip() for x in lot_raw.split("+") if x.strip()]
            half_1 = tot_pcs_row // 2
            half_2 = tot_pcs_row - half_1
            lot_qty_map[parts[0]] = lot_qty_map.get(parts[0], 0) + half_1
            lot_qty_map[parts[1]] = lot_qty_map.get(parts[1], 0) + half_2

        # Kasus 3: Lot Tunggal Standar
        else:
            lot_clean = lot_raw if lot_raw else "-"
            lot_qty_map[lot_clean] = lot_qty_map.get(lot_clean, 0) + tot_pcs_row

    # Susun DataFrame COA terurut FIFO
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

    return pd.DataFrame(coa_records)


# ==========================================================
# 3. ANTARMUKA UTAMA LAPORAN PENGIRIMAN & TARIK DATA COA
# ==========================================================
st.title("🚚 Laporan Pengiriman Selesai & Data COA (QC)")
st.caption("Menampilkan rekap jadwal pengiriman yang telah selesai dieksekusi Outbound serta generator rincian Lot untuk **Certificate of Analysis (COA)**.")

hari_ini_wib = get_waktu_jkt().date()

with st.container(border=True):
    f_col1, f_col2, f_col3, f_col4 = st.columns([1.1, 1.1, 1.5, 1])
    with f_col1:
        tgl_awal = st.date_input("Dari Tanggal Kirim", value=hari_ini_wib, max_value=hari_ini_wib)
    with f_col2:
        tgl_akhir = st.date_input("Sampai Tanggal Kirim", value=hari_ini_wib, min_value=tgl_awal, max_value=hari_ini_wib)
    with f_col3:
        cari_teks = st.text_input("Filter Customer / Produk / Lot (Opsional)", placeholder="Ketik nama customer atau item...")
    with f_col4:
        st.write("")
        st.write("")
        btn_muat = st.button("🔄 Muat Pengiriman", type="primary", use_container_width=True)

if btn_muat or 'pengiriman_logs_cache' not in st.session_state or st.session_state.get('pengiriman_range') != (tgl_awal, tgl_akhir):
    with st.spinner("Mengambil data pengiriman selesai dari Supabase..."):
        st.session_state['pengiriman_logs_cache'] = fetch_pengiriman_logs(tgl_awal, tgl_akhir)
        st.session_state['pengiriman_range'] = (tgl_awal, tgl_akhir)

raw_logs = st.session_state.get('pengiriman_logs_cache', [])

if not raw_logs:
    st.info("Belum ada catatan pengiriman (Outbound) yang selesai pada rentang tanggal tersebut.")
    st.stop()

df_all = pd.DataFrame(raw_logs)

if clean_str(cari_teks):
    kw = clean_str(cari_teks).lower()
    mask = (
        df_all['Customer / Tujuan'].str.lower().str.contains(kw, na=False)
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
# 4. TABEL REKAP PENGIRIMAN PER JADWAL (CUSTOMER + PRODUK)
# ==========================================================
st.subheader("1. Daftar Jadwal Pengiriman Selesai Outbound")

grouped_list = []
for (tgl_k, cust_k, pn_k, nama_k), grp in df_filtered.groupby(
    ['Tanggal Kirim', 'Customer / Tujuan', 'Part Number', 'Nama Produk'], sort=False
):
    sat_k = get_satuan_kemasan(pn_k)
    tot_pal = int(grp['Pallet Utuh'].sum())
    tot_pec = int(grp['Pecahan (Dus/Sak)'].sum())
    tot_pcs = int(grp['Total Pcs'].sum())
    jml_lot_unik = grp['Lot Number'].nunique()
    jam_awal = grp['Jam Outbound'].min()
    jam_akhir = grp['Jam Outbound'].max()
    rentang_jam = jam_awal if jam_awal == jam_akhir else f"{jam_awal} - {jam_akhir}"

    grouped_list.append({
        'Tanggal Kirim': tgl_k,
        'Waktu Outbound': rentang_jam,
        'Customer / Tujuan': cust_k,
        'Part Number': pn_k,
        'Nama Produk': nama_k,
        'Pallet Utuh': tot_pal,
        'Pecahan': f"{tot_pec} {sat_k}" if tot_pec > 0 else "-",
        'Total Terkirim (Pcs)': tot_pcs,
        'Jumlah Lot': jml_lot_unik,
        'Baris Rak Diambil': ", ".join(sorted(grp['Lokasi Asal'].unique()))
    })

df_rekap_kirim = pd.DataFrame(grouped_list)

m1, m2, m3 = st.columns(3)
m1.metric("Total Pengiriman (Item-Customer)", f"{len(df_rekap_kirim)} Pengiriman")
m2.metric("Total Pallet Utuh Terkirim", f"{int(df_rekap_kirim['Pallet Utuh'].sum()):,} Pallet")
m3.metric("Grand Total Terkirim", f"{int(df_rekap_kirim['Total Terkirim (Pcs)'].sum()):,} Pcs")

st.dataframe(
    df_rekap_kirim,
    hide_index=True,
    use_container_width=True,
    column_config={
        'Total Terkirim (Pcs)': st.column_config.NumberColumn("Total Terkirim (Pcs)", format="%d"),
        'Pallet Utuh': st.column_config.NumberColumn("Pallet Utuh", format="%d"),
    }
)

# ==========================================================
# 5. TARIK DATA UNTUK COA (CERTIFICATE OF ANALYSIS)
# ==========================================================
st.divider()
st.subheader("2. Tarik Data Rincian Lot untuk COA (QC)")
st.caption("Pilih satu jadwal pengiriman selesai di bawah ini untuk menghasilkan tabel **Shift | Production Lot | Delivery Quantity | Water Content %**.")

opsi_pengiriman = []
for idx, r in df_rekap_kirim.iterrows():
    lbl = (
        f"[{r['Tanggal Kirim']}] {r['Customer / Tujuan']} — "
        f"{r['Nama Produk']} ({r['Part Number']}) | Total: {r['Total Terkirim (Pcs)']:,} pcs"
    )
    opsi_pengiriman.append((lbl, r))

pilih_lbl = st.selectbox(
    "Pilih Jadwal Pengiriman Selesai:",
    options=[x[0] for x in opsi_pengiriman],
    key="sel_jadwal_coa"
)
sel_meta = next(x[1] for x in opsi_pengiriman if x[0] == pilih_lbl)

rows_for_coa = df_filtered[
    (df_filtered['Tanggal Kirim'] == sel_meta['Tanggal Kirim'])
    & (df_filtered['Customer / Tujuan'] == sel_meta['Customer / Tujuan'])
    & (df_filtered['Part Number'] == sel_meta['Part Number'])
    & (df_filtered['Nama Produk'] == sel_meta['Nama Produk'])
].to_dict('records')

df_master_coa = load_master_produk()
df_coa = generate_coa_breakdown(rows_for_coa, df_master_coa)

with st.container(border=True):
    h_c1, h_c2, h_c3, h_c4 = st.columns(4)
    h_c1.markdown(f"**Customer:**\n\n{sel_meta['Customer / Tujuan']}")
    h_c2.markdown(f"**Tanggal Pengiriman:**\n\n{sel_meta['Tanggal Kirim']}")
    h_c3.markdown(f"**Produk / Part Number:**\n\n{sel_meta['Nama Produk']} (`{sel_meta['Part Number']}`)")
    h_c4.markdown(f"**Total Delivery Quantity:**\n\n**{int(df_coa['Delivery Quantity (Pcs)'].sum()):,} pcs**")

    st.divider()
    st.markdown("**Tabel Rincian Lot Produksi untuk COA** *(Kolom Shift & Water Content % dapat langsung diedit sebelum disalin/diunduh)*")

    df_coa_view = df_coa[['Shift', 'Production Lot', 'Delivery Quantity', 'Water Content %']].copy()
    edited_coa = st.data_editor(
        df_coa_view,
        hide_index=True,
        use_container_width=True,
        num_rows="fixed",
        column_config={
            'Shift': st.column_config.SelectboxColumn("Shift", options=["I", "II", "III", "-"], required=True),
            'Production Lot': st.column_config.TextColumn("Production Lot", disabled=True),
            'Delivery Quantity': st.column_config.TextColumn("Delivery Quantity", disabled=True),
            'Water Content %': st.column_config.TextColumn("Water Content % (Isi QC)", placeholder="Cth: 0.12%")
        },
        key=f"editor_coa_{sel_meta['Tanggal Kirim']}_{sel_meta['Customer / Tujuan']}_{sel_meta['Part Number']}"
    )

    # Blok Copy-Paste Cepat ke Excel / Word Template COA
    tsv_lines = ["Shift\tProduction Lot\tDelivery Quantity\tWater Content %"]
    for _, r_c in edited_coa.iterrows():
        tsv_lines.append(
            f"{clean_str(r_c['Shift'])}\t{clean_str(r_c['Production Lot'])}\t{clean_str(r_c['Delivery Quantity'])}\t{clean_str(r_c['Water Content %'])}"
        )
    tsv_text = "\n".join(tsv_lines)

    b_col1, b_col2 = st.columns([1, 1])
    with b_col1:
        with st.expander("📋 Copy-Paste Cepat ke Excel / Word Template COA"):
            st.caption("Klik ikon copy di pojok kanan atas kotak di bawah, lalu tempel (`Ctrl+V`) langsung di tabel COA:")
            st.code(tsv_text, language="text")
    with b_col2:
        csv_coa_buf = io.StringIO()
        edited_coa.to_csv(csv_coa_buf, index=False, sep=";")
        safe_cust_fn = re.sub(r'[^A-Za-z0-9_-]+', '_', sel_meta['Customer / Tujuan'])
        st.download_button(
            label="⬇️ Unduh Data COA (.CSV)",
            data=csv_coa_buf.getvalue(),
            file_name=f"COA_{safe_cust_fn}_{sel_meta['Part Number']}_{sel_meta['Tanggal Kirim']}.csv",
            mime="text/csv",
            use_container_width=True
        )

    with st.expander("🔍 Lihat Detail Sumber Log Outbound (Audit Trail Rak)"):
        df_src_audit = pd.DataFrame(rows_for_coa)[
            ['Tanggal Kirim', 'Jam Outbound', 'Lokasi Asal', 'Lot Number', 'Pallet Utuh', 'Pecahan (Dus/Sak)', 'Total Pcs', 'Detail Sistem']
        ]
        st.dataframe(df_src_audit, hide_index=True, use_container_width=True)
