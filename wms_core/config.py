# wms_core/config.py
from datetime import timedelta, timezone
import streamlit as st
from supabase import Client, create_client

NAMA_DATABASE = "uji_coba_rak"
DB_RAK = NAMA_DATABASE
DB_LOG_MUTASI = "log_mutasi_rak"
DB_UNDO_STATE = "wms_undo_state"
DB_DRAFT_INBOUND = "wms_inbound_drafts"
DB_DRAFT_OUTBOUND = "wms_outbound_drafts"
DB_QC_APPROVAL = "wms_qc_approval"
DB_JADWAL_KIRIM = "jadwal_pengiriman"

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
    url = str(st.secrets["supabase"]["url"]).strip().rstrip("/")
    key = str(st.secrets["supabase"]["key"]).strip()
    return create_client(url, key)


supabase = init_supabase()
db = _DummySupabaseShim()
