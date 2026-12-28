# qc_app.py — APLIKASI QC (satu tautan, satu login)
# Menggabungkan 3 halaman:
#   ✅ Approval QC     -> RQC.py
#   📄 Laporan & COA   -> laporan_pengiriman.py
#   📚 Riwayat COA     -> riwayat_coa.py (laporan bulanan COA)
#   🛑 Hold Lot        -> hold_lot_qc.py (hold / lepas hold lot di rak)
# Login memakai PIN RQC; menu Laporan & COA ikut terkunci sampai login.
# Hanya halaman yang dipilih yang dijalankan (lebih ringan daripada st.tabs).
import streamlit as st

st.set_page_config(
    page_title="Approval & COA",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="auto",
)

# Penanda agar RQC.py & laporan_pengiriman.py tidak memanggil st.set_page_config lagi
st.session_state["_qc_app_shell"] = True

halaman = st.navigation(
    [
        st.Page("RQC.py", title="Approval QC", icon="✅", default=True),
        st.Page("laporan_pengiriman.py", title="Laporan & COA", icon="📄"),
        st.Page("riwayat_coa.py", title="Riwayat COA", icon="📚"),
        st.Page("hold_lot_qc.py", title="Hold Lot", icon="🛑"),
    ]
)

if st.session_state.get("rqc_authenticated"):
    with st.sidebar:
        nama = st.session_state.get("rqc_nama", "")
        peran = st.session_state.get("rqc_role_label", "-")
        st.caption(f"👤 **{nama}** · {peran}" if nama else f"👤 **{peran}**")

halaman.run()
