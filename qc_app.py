# qc_app.py — APLIKASI QC (satu tautan, satu login)
# Menggabungkan 3 halaman:
#   ✅ Approval QC     -> RQC.py
#   📄 Laporan & COA   -> laporan_pengiriman.py
#   📚 Riwayat COA     -> riwayat_coa.py (laporan bulanan COA)
#   🛑 Hold Lot        -> hold_lot_qc.py (hold / lepas hold lot di rak)
# Login memakai PIN RQC; menu Laporan & COA ikut terkunci sampai login.
# Hanya halaman yang dipilih yang dijalankan (lebih ringan daripada st.tabs).
# QC Delivery & QC Outgoing: orangnya berganti tiap shift -> login ulang otomatis setelah jam ganti shift
# (ada kelonggaran 30 menit untuk menyelesaikan pekerjaan).
from datetime import datetime, timedelta, timezone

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

PERAN_GANTI_SHIFT = ("qc_delivery", "qc_outgoing")
MENIT_KELONGGARAN = 30
KUNCI_SESI_LOGIN = (
    "rqc_authenticated", "rqc_role_key", "rqc_role_label", "rqc_nama", "rqc_allowed_categories", "rqc_slide",
    "selected_jk", "selected_pn", "kolom_versions", "undo_rak_dict", "undo_jadwal_rows", "action_msg",
    "action_status", "plot_approved_png", "rqc_shift_masuk",
)


def kunci_shift(menit_lalu: int = 0) -> str:
    """Shift 1 = 06.00-14.00, 2 = 14.00-22.00, 3 = 22.00-06.00 WIB. Cth '2026-12-28/3' (tanggal mulai shift)."""
    t = datetime.now(timezone.utc) + timedelta(hours=7) - timedelta(hours=6, minutes=menit_lalu)
    return f"{t:%Y-%m-%d}/{t.hour // 8 + 1}"


def keluar_login():
    for k in KUNCI_SESI_LOGIN:
        st.session_state.pop(k, None)


if not st.session_state.get("rqc_authenticated"):
    st.session_state.pop("rqc_shift_masuk", None)
elif st.session_state.get("rqc_role_key") in PERAN_GANTI_SHIFT:
    shift_masuk = st.session_state.setdefault("rqc_shift_masuk", kunci_shift())
    if shift_masuk not in (kunci_shift(), kunci_shift(MENIT_KELONGGARAN)):
        keluar_login()
        st.session_state["rqc_shift_berganti"] = True
    elif shift_masuk != kunci_shift():
        with st.container(border=True):
            st.markdown("🔄 **Shift sudah berganti.** Selesaikan pekerjaan, lalu tekan Ganti PIC.")
            if st.button("🚪 Ganti PIC", key="btn_ganti_pic_shift", use_container_width=True):
                keluar_login()
                st.rerun()

if st.session_state.get("rqc_authenticated"):
    st.session_state.pop("rqc_shift_berganti", None)
elif st.session_state.get("rqc_shift_berganti"):
    st.warning("🔄 **Shift sudah berganti.** Masuk lagi dengan nama Anda. Tombol yang terakhir ditekan belum tersimpan, jadi ulangi.")

if st.session_state.get("rqc_authenticated"):
    with st.sidebar:
        nama = st.session_state.get("rqc_nama", "")
        peran = st.session_state.get("rqc_role_label", "-")
        st.caption(f"👤 **{nama}** · {peran}" if nama else f"👤 **{peran}**")

halaman.run()
