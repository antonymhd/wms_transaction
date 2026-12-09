# wms_core/config.py
from datetime import timedelta, timezone
import streamlit as st
from supabase import Client, ClientOptions, create_client

def _get_table_name(secret_key: str, default_name: str) -> str:
    try:
        tables_cfg = st.secrets.get("supabase_tables", {})
        val = str(tables_cfg.get(secret_key, "")).strip()
        return val if val else default_name
    except Exception:
        return default_name

NAMA_DATABASE = _get_table_name("rak", "uji_coba_rak")
DB_RAK = NAMA_DATABASE
DB_LOG_MUTASI = _get_table_name("log_mutasi", "log_mutasi_rak")
DB_UNDO_STATE = _get_table_name("undo_state", "wms_undo_state")
DB_DRAFT_INBOUND = _get_table_name("draft_inbound", "wms_inbound_drafts")
DB_DRAFT_OUTBOUND = _get_table_name("draft_outbound", "wms_outbound_drafts")
DB_QC_APPROVAL = _get_table_name("qc_approval", "wms_qc_approval")
DB_JADWAL_KIRIM = _get_table_name("jadwal_kirim", "jadwal_pengiriman")

WIB_TZ = timezone(timedelta(hours=7))
KOLOM_RAK_UTAMA = ["A", "B", "C", "D", "E", "F", "G"]
BARIS_RAK_UTAMA = list(range(1, 29))

MAX_TAIL_PALLETS_MULTI_ITEM = 10
PART_KHUSUS_TOP_TIER = {"MJSCN3802703D", "MJSCN3802901D"}
PART_WIP_CUP_NATURAL = {"MJSCN3902902G", "MJSCN3903101D", "MJSCN3204303D", "MJSCN3205004D"}


class _DummySupabaseShim:
    class _DummyDocRef:
        def __init__(self, table_name: str, doc_id: str):
            self.table_name = table_name
            self.id = doc_id

    class _DummyCollection:
        def __init__(self, table_name: str):
            self.table_name = table_name

        def document(self, doc_id: str):
            return _DummySupabaseShim._DummyDocRef(self.table_name, doc_id)

    def collection(self, table_name: str):
        return self._DummyCollection(table_name)

    def transaction(self):
        return None


@st.cache_resource
def init_supabase() -> Client:
    if "supabase" not in st.secrets:
        st.error("❌ Konfigurasi [supabase] tidak ditemukan di Streamlit Secrets.")
        st.stop()
    url = str(st.secrets["supabase"]["url"]).strip().rstrip("/")
    key = str(st.secrets["supabase"]["key"]).strip()
    options = ClientOptions(postgrest_client_timeout=15)
    return create_client(url, key, options=options)


supabase = init_supabase()
db = _DummySupabaseShim()
