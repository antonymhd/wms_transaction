# hold_lot_qc.py — HOLD LOT DI RAK (halaman di Aplikasi QC)
# Hak akses:
#   Hold lot  : PIC QC (kategori produknya), QC Delivery, QC Outgoing, Admin QC
#   Lepas hold: PIC QC (kategori produknya), Admin QC   (QC lapangan tidak bisa melepas)
# PPIC melakukan hal yang sama dari rx_2d (tab Hold Lot · PPIC).
import streamlit as st
from supabase import create_client, Client

import aturan_kemasan as _ak
import hold_lot as _hold

if not st.session_state.get("_qc_app_shell"):
    st.set_page_config(page_title="Hold Lot - Hokkan Deltapack", page_icon="🛑", layout="wide")
if not st.session_state.get("rqc_authenticated", False):
    st.info("🔒 Silakan login terlebih dahulu di menu **✅ Approval QC**.")
    if hasattr(st, "page_link"):
        st.page_link("RQC.py", label="➡️ Ke halaman login (Approval QC)")
    st.stop()


@st.cache_resource
def init_supabase() -> Client:
    url = str(st.secrets["supabase"]["url"]).strip().rstrip("/")
    key = str(st.secrets["supabase"]["key"]).strip()
    return create_client(url, key)


supabase = init_supabase()

peran_key = st.session_state.get("rqc_role_key", "")
peran_label = st.session_state.get("rqc_role_label", "QC")
kategori_pic = set(st.session_state.get("rqc_allowed_categories") or [])
QC_LAPANGAN = {"qc_delivery", "qc_outgoing"}


def _kategori_cocok(pn, nama) -> bool:
    return _ak.kategori_qc(pn, nama) in kategori_pic


def boleh_hold(pn, nama) -> bool:
    # QC lapangan & Admin QC: semua kategori; PIC: hanya kategorinya
    return peran_key in QC_LAPANGAN or peran_key == "admin_qc" or _kategori_cocok(pn, nama)


def boleh_lepas(pn, nama) -> bool:
    if peran_key in QC_LAPANGAN:
        return False  # QC lapangan boleh menahan, tetapi melepas diputuskan PIC kategori / Admin QC / PPIC
    return peran_key == "admin_qc" or _kategori_cocok(pn, nama)


st.title("🛑 Hold Lot di Rak")
aktor = str(st.session_state.get("rqc_nama") or "").strip()  # QC Delivery & QC Outgoing: nama dari login
if not aktor:
    aktor = st.text_input(
        "Nama Anda (dicatat di riwayat hold)", value=st.session_state.get("hold_nama_qc", ""),
        placeholder="mis. Rina", key="hold_nama_qc_input",
    ).strip()
    if not aktor:
        st.info("Isi nama Anda dulu.")
        st.stop()
    st.session_state["hold_nama_qc"] = aktor

_hold.render_menu_hold(
    supabase, aktor=f"{aktor} ({peran_label})", peran=peran_label,
    boleh_hold=boleh_hold, boleh_lepas=boleh_lepas, key_prefix="hold_qc",
)
