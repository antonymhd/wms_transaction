import streamlit as st
import pandas as pd
from datetime import datetime, date
from supabase import create_client, Client
import wms_core as core

st.set_page_config(
    page_title="Delivery Scheduler - HDI",
    page_icon="🚚",
    layout="wide",
)

@st.cache_resource
def init_db():
    return core.init_supabase()

supabase = init_db()

st.title("🚚 Penjadwalan Pengiriman Customer")

with st.sidebar:
    st.write("## Filter Data")
    min_date = datetime.now().date()
    max_date = date(min_date.year + 1, min_date.month, min_date.day)
    start_date = st.date_input("Dari Tanggal", min_value=min_date, max_value=max_date, value=min_date)
    end_date = st.date_input("Sampai Tanggal", min_value=start_date, max_value=max_date, value=max_date)
    prod_filter = st.text_input("Cari Nama Produk")

def load_jadwal():
    query = supabase.table("jadwal_pengiriman").select("*") \
        .gte("tanggal_kirim", start_date.isoformat()) \
        .lte("tanggal_kirim", end_date.isoformat()) \
        .order("tanggal_kirim", desc=True)
    
    if prod_filter:
        query = query.ilike("nama_produk", f"%{prod_filter}%")
    
    return query.execute().data or []

def save_jadwal(data):
    return supabase.table("jadwal_pengiriman").insert(data).execute()

jadwal_table = load_jadwal()
df_display = pd.DataFrame(jadwal_table)

st.write("## 📅 Daftar Jadwal Pengiriman")
st.dataframe(df_display)

st.write("---")
st.write("## ➕ Input Jadwal Baru")
with st.form(key="jadwal_form"):
    nama = st.text_input("Nama Customer", key="f_nama")
    kode = st.text_input("Kode Produk", key="f_kode").strip().upper()
    
    df_prod = core.load_master_produk()
    prod_info = df_prod[df_prod['Part Number'].apply(core.clean_str).str.upper() == kode]
    pcs_per_box, pcs_per_sac = core.get_master_konversi(df_prod, kode)
    
    tipe_dus, qty_dus = st.columns(2)
    with tipe_dus:
        satuan = core.get_satuan_kemasan(kode)
        st.write(f"Tipe Kemasan: **{satuan}**")
    with qty_dus:
        qty_dus_dari_rak = st.number_input("Jumlah Kemasan dari Rak", min_value=0, value=0, key="f_dus")
    
    st.write("Sisipkan Produk dari Luar Rak")
    qty_non_rak = st.number_input("Jumlah Kemasan dari Luar Rak", min_value=0, value=0, key="f_nonrak")
    
    qty_pcs = (qty_dus_dari_rak + qty_non_rak) * (pcs_per_sac if satuan.lower() == "sak" else pcs_per_box)
    st.write(f"Total Quantity: **{qty_pcs:,} pcs**")
    
    tanggal = st.date_input("Tanggal Kirim", value=datetime.now().date(), key="f_tanggal")
    keterangan = st.text_area("Keterangan", key="f_ket")
    
    submitted = st.form_submit_button("💾 Simpan Jadwal")
    if submitted:
        data = {
            "nama_customer": nama,
            "kode_produk": kode,
            "qty_dus_rak": qty_dus_dari_rak,
            "qty_dus_non_rak": qty_non_rak, 
            "qty_dus_total": qty_dus_dari_rak + qty_non_rak,
            "qty_pcs_total": qty_pcs,
            "tanggal_kirim": tanggal.isoformat(),
            "keterangan": keterangan,
        }
        save_jadwal(data)
        st.success("✅ Jadwal pengiriman berhasil disimpan!")
        st.experimental_rerun()
