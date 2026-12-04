# wms_core/db_store.py
import copy
import re
from datetime import datetime, timedelta, timezone
import pandas as pd
import streamlit as st
from supabase import Client, create_client

from .config import (
    KOLOM_ALL,
    KOLOM_RACKING_AG,
    MASTER_PRODUK_CSV,
    TBL_LOG_MUTASI,
    TBL_STOK_RAK,
    TZ_WIB,
)

# ==========================================================
# 1. INISIALISASI CLIENT SUPABASE
# ==========================================================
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


supabase: Client = init_supabase()

# ==========================================================
# 2. HELPER SANITASI & ADAPTER BARIS DB <-> APP DICT
# ==========================================================
def _clean(val) -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    s = str(val).strip()
    if s.lower() in ["nan", "none", "<na>"]:
        return ""
    return re.sub(r'(\s*\|\s*nan\b|\bnan\s*\|\s*)', '', s, flags=re.IGNORECASE).strip()


def _safe_float(val, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return float(default)
    num = pd.to_numeric(val, errors="coerce")
    return float(default) if pd.isna(num) else float(num)


def _safe_int(val, default: int = 0) -> int:
    return int(round(_safe_float(val, float(default))))


def db_row_to_app_dict(row: dict) -> dict:
    return {
        "Kolom": _clean(row.get("kolom")).upper(),
        "Baris": _safe_float(row.get("baris"), 0.0),
        "Pallet Ke": _safe_float(row.get("pallet_ke"), 0.0),
        "Part Number": _clean(row.get("part_number")).upper(),
        "Lot Number": _clean(row.get("lot_number")),
        "Nama Produk": _clean(row.get("nama_produk")),
        "Keterangan": _clean(row.get("keterangan")),
        "Catatan": _clean(row.get("catatan")),
        "Approval QC": _clean(row.get("approval_qc")),
        "Jadwal Kirim": _clean(row.get("jadwal_kirim")),
        "Target Penerima": _clean(row.get("target_penerima")),
        "Status": _clean(row.get("status")) or "Terisi",
        "Updated At": _clean(row.get("updated_at")),
    }


def app_dict_to_db_row(item: dict, kolom_fallback: str = "") -> dict:
    kol = _clean(item.get("Kolom") or kolom_fallback).upper()
    bar = _safe_int(item.get("Baris"), 0)
    plt_ke = _safe_int(item.get("Pallet Ke"), 0)
    return {
        "kolom": kol,
        "baris": bar,
        "pallet_ke": plt_ke,
        "part_number": _clean(item.get("Part Number")).upper(),
        "nama_produk": _clean(item.get("Nama Produk")),
        "lot_number": _clean(item.get("Lot Number")),
        "keterangan": _clean(item.get("Keterangan")),
        "catatan": _clean(item.get("Catatan")),
        "approval_qc": _clean(item.get("Approval QC")),
        "jadwal_kirim": _clean(item.get("Jadwal Kirim")),
        "target_penerima": _clean(item.get("Target Penerima")),
        "status": _clean(item.get("Status")) or "Terisi",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _extract_max_updated_at(records: list) -> str:
    stamps = [
        _clean(r.get("Updated At") or r.get("updated_at"))
        for r in records
        if _clean(r.get("Updated At") or r.get("updated_at"))
    ]
    return max(stamps) if stamps else ""


# ==========================================================
# 3. OPERASI RACKING (READ, WRITE, VERSIONING & CACHE)
# ==========================================================
def get_kolom_db_version(kolom_id: str) -> str:
    kol = _clean(kolom_id).upper()
    res = (
        supabase.table(TBL_STOK_RAK)
        .select("updated_at")
        .eq("kolom", kol)
        .order("updated_at", desc=True)
        .limit(1)
        .execute()
    )
    rows = res.data or []
    return _clean(rows[0].get("updated_at")) if rows else ""


def load_kolom_from_supabase(kolom_id: str) -> list:
    kol = _clean(kolom_id).upper()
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

    if "kolom_versions" in st.session_state:
        st.session_state["kolom_versions"][kol] = _extract_max_updated_at(semua)
    return semua


def load_all_rak_from_supabase() -> list:
    semua = []
    step = 1000
    start = 0
    while True:
        res = (
            supabase.table(TBL_STOK_RAK)
            .select("*")
            .order("kolom", desc=False)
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

    if "kolom_versions" in st.session_state:
        by_kol = {k: [] for k in KOLOM_ALL}
        for d in semua:
            if d["Kolom"] in by_kol:
                by_kol[d["Kolom"]].append(d)
        for k, arr in by_kol.items():
            st.session_state["kolom_versions"][k] = _extract_max_updated_at(arr)
    return semua


@st.cache_data(ttl=120, show_spinner=False)
def get_all_racking_data() -> list:
    """Wrapper cached agar pemanggilan core.get_all_racking_data() & .clear() tetap kompatibel."""
    return load_all_rak_from_supabase()


def save_kolom_to_supabase(kolom_id: str, records_list: list, expected_version: str = None):
    kol = _clean(kolom_id).upper()
    if expected_version is not None:
        current_ver = get_kolom_db_version(kol)
        if current_ver and expected_version and current_ver != expected_version:
            raise RuntimeError(
                f"Konflik konkuren pada Kolom {kol}: data baru saja diubah oleh user/modul lain. "
                "Muat ulang data rak terlebih dahulu sebelum menyimpan."
            )

    rows_map = {}
    for item in records_list:
        if not _clean(item.get("Part Number")):
            continue
        db_row = app_dict_to_db_row(item, kol)
        if db_row["baris"] > 0 and db_row["pallet_ke"] > 0:
            rows_map[(db_row["baris"], db_row["pallet_ke"])] = db_row

    payload = list(rows_map.values())
    if not payload:
        supabase.table(TBL_STOK_RAK).delete().eq("kolom", kol).execute()
        if "kolom_versions" in st.session_state:
            st.session_state["kolom_versions"][kol] = ""
        get_all_racking_data.clear()
        return

    batch_size = 500
    for i in range(0, len(payload), batch_size):
        supabase.table(TBL_STOK_RAK).upsert(
            payload[i : i + batch_size],
            on_conflict="kolom,baris,pallet_ke",
        ).execute()

    existing_res = (
        supabase.table(TBL_STOK_RAK)
        .select("id,baris,pallet_ke")
        .eq("kolom", kol)
        .execute()
    )
    ids_to_delete = [
        r["id"]
        for r in (existing_res.data or [])
        if (_safe_int(r["baris"]), _safe_int(r["pallet_ke"])) not in rows_map
    ]
    if ids_to_delete:
        for i in range(0, len(ids_to_delete), 200):
            supabase.table(TBL_STOK_RAK).delete().in_("id", ids_to_delete[i : i + 200]).execute()

    if "kolom_versions" in st.session_state:
        converted = [db_row_to_app_dict(r) for r in payload]
        st.session_state["kolom_versions"][kol] = _extract_max_updated_at(converted)
    get_all_racking_data.clear()


# ==========================================================
# 4. MASTER PRODUK CSV (DUAL-SCHEMA NORMALIZATION)
# ==========================================================
@st.cache_data(ttl=3600, show_spinner=False)
def load_master_data() -> pd.DataFrame:
    try:
        try:
            df = pd.read_csv(MASTER_PRODUK_CSV, sep=";", encoding="utf-8-sig")
            if len(df.columns) <= 1:
                df = pd.read_csv(MASTER_PRODUK_CSV, sep=",", encoding="utf-8-sig")
        except Exception:
            df = pd.read_csv(MASTER_PRODUK_CSV, sep=",", encoding="utf-8-sig")

        df.columns = df.columns.str.strip()
        if "Part Number" in df.columns:
            df["Part Number"] = df["Part Number"].apply(_clean).str.upper()
            df["Part Number Clean"] = df["Part Number"]
        if "Nama Barang" not in df.columns and "Nama Produk" in df.columns:
            df["Nama Barang"] = df["Nama Produk"]
        if "Nama Barang" in df.columns:
            df["Nama Barang"] = df["Nama Barang"].apply(_clean)

        # Alias kolom agar kompatibel dengan LTIn/LTOut/LTOut2 sekaligus rx_2d
        if "Isi 1 Pallet (pcs)" in df.columns and "Total_Pcs_Pallet" not in df.columns:
            df["Total_Pcs_Pallet"] = pd.to_numeric(df["Isi 1 Pallet (pcs)"], errors="coerce").fillna(0).astype(int)
        elif "Total_Pcs_Pallet" in df.columns and "Isi 1 Pallet (pcs)" not in df.columns:
            df["Isi 1 Pallet (pcs)"] = pd.to_numeric(df["Total_Pcs_Pallet"], errors="coerce").fillna(0).astype(int)

        if "Box / Pallet" in df.columns and "Pcs_Per_Box" not in df.columns:
            df["Pcs_Per_Box"] = pd.to_numeric(df["Box / Pallet"], errors="coerce").fillna(0).astype(int)
        elif "Pcs_Per_Box" in df.columns and "Box / Pallet" not in df.columns:
            df["Box / Pallet"] = pd.to_numeric(df["Pcs_Per_Box"], errors="coerce").fillna(0).astype(int)

        if "Sac / Pallet" in df.columns and "Pcs_Per_Sac" not in df.columns:
            df["Pcs_Per_Sac"] = pd.to_numeric(df["Sac / Pallet"], errors="coerce").fillna(0).astype(int)
        elif "Pcs_Per_Sac" in df.columns and "Sac / Pallet" not in df.columns:
            df["Sac / Pallet"] = pd.to_numeric(df["Pcs_Per_Sac"], errors="coerce").fillna(0).astype(int)

        return df
    except Exception:
        return pd.DataFrame()


# ==========================================================
# 5. QC APPROVAL MAP & UPDATE STATUS QC DI SUPABASE
# ==========================================================
@st.cache_data(ttl=60, show_spinner=False)
def get_qc_approval_map() -> dict:
    """
    Mengembalikan mapping {(jadwal_kirim, target_penerima, part_number, lot_number): raw_approval_qc}
    langsung dari slot rak yang sedang ter-plot.
    """
    semua = get_all_racking_data() or []
    qc_map = {}
    for row in semua:
        jk = _clean(row.get("Jadwal Kirim"))
        tp = _clean(row.get("Target Penerima"))
        pn = _clean(row.get("Part Number")).upper()
        lot = _clean(row.get("Lot Number"))
        app_qc = _clean(row.get("Approval QC"))
        if jk and tp and pn and lot and app_qc:
            qc_map[(jk, tp, pn, lot)] = app_qc
    return qc_map


def update_qc_slot_terplot(
    jadwal_kirim: str,
    target_penerima: str,
    part_number: str,
    lot_number: str,
    status_qc: str,
    petugas_qc: str,
    catatan_qc: str = "",
    peruntukan_qc: str = "",
):
    """Memperbarui kolom approval_qc pada seluruh slot rak yang ter-plot untuk lot & jadwal terkait."""
    jk_c = _clean(jadwal_kirim)
    tp_c = _clean(target_penerima)
    pn_c = _clean(part_number).upper()
    lot_c = _clean(lot_number)
    st_up = _clean(status_qc).upper()

    if st_up == "PENDING":
        label_qc = ""
    else:
        waktu_str = datetime.now(TZ_WIB).strftime("%d/%m %H:%M")
        parts = [f"{st_up} ({_clean(petugas_qc)} {waktu_str})"]
        if _clean(peruntukan_qc):
            parts.append(f"Untuk: {_clean(peruntukan_qc)}")
        if _clean(catatan_qc):
            parts.append(f"Catatan: {_clean(catatan_qc)}")
        label_qc = " | ".join(parts)

    (
        supabase.table(TBL_STOK_RAK)
        .update({
            "approval_qc": label_qc,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        .eq("jadwal_kirim", jk_c)
        .eq("target_penerima", tp_c)
        .eq("part_number", pn_c)
        .eq("lot_number", lot_c)
        .neq("kolom", "S")
        .execute()
    )
    get_all_racking_data.clear()
    get_qc_approval_map.clear()


# ==========================================================
# 6. PENCATATAN LOG MUTASI KE SUPABASE
# ==========================================================
def tentukan_arus_log(jenis_transaksi: str) -> str:
    jt = _clean(jenis_transaksi).upper()
    if any(k in jt for k in ["REVERSAL OUTBOUND", "INBOUND", "RESTORE", "MASUK (KOREKSI)"]):
        return "MASUK"
    if any(k in jt for k in ["REVERSAL INBOUND", "OUTBOUND", "WIP", "STAGING", "KELUAR (KOREKSI)"]):
        return "KELUAR"
    if "RELOKASI" in jt:
        return "PINDAH"
    return "KOREKSI"


def catat_log_mutasi(
    jenis: str,
    kolom: str,
    baris,
    produk: str,
    part_num: str,
    no_lot: str,
    pallet_utuh: int,
    pecahan: int,
    eceran: int,
    keterangan: str = "",
    tujuan_kategori: str = "",
    detail_sistem: str = "",
    total_pcs: int = None,
    operator: str = "",
):
    b_str = _clean(baris)
    bar_int = _safe_int(b_str, 0)
    if bar_int > 0:
        lok_str = f"{_clean(kolom)}-{bar_int}"
    elif b_str and b_str.upper() not in ["ALL", "NONE", "PLOT", "LOT"]:
        lok_str = b_str
    else:
        lok_str = _clean(kolom)

    tujuan_clean = _clean(tujuan_kategori) or _clean(keterangan)
    detail_clean = _clean(detail_sistem)
    ket_gabungan = f"{tujuan_clean} | {detail_clean}".strip(" |") if detail_clean else tujuan_clean

    ec_int = _safe_int(eceran, 0)
    tot_pcs_int = _safe_int(total_pcs, ec_int) if total_pcs is not None else ec_int
    op_clean = _clean(operator) or _clean(st.session_state.get("operator")) or "Sistem WMS"

    row_insert = {
        "waktu_transaksi": datetime.now(timezone.utc).isoformat(),
        "arus": tentukan_arus_log(jenis),
        "jenis_transaksi": _clean(jenis),
        "lokasi_rak": lok_str,
        "kolom": _clean(kolom),
        "baris": bar_int,
        "part_number": _clean(part_num),
        "nama_produk": _clean(produk),
        "lot_number": _clean(no_lot) or "-",
        "mutasi_pallet": _safe_int(pallet_utuh, 0),
        "mutasi_pecahan": _safe_int(pecahan, 0),
        "mutasi_eceran": ec_int,
        "total_pcs": tot_pcs_int,
        "tujuan_kategori": tujuan_clean,
        "detail_sistem": detail_clean,
        "operator": op_clean,
        "keterangan": ket_gabungan,
    }
    try:
        supabase.table(TBL_LOG_MUTASI).insert(row_insert).execute()
    except Exception as e:
        st.toast(f"⚠️ Peringatan: Gagal mencatat log mutasi ({e})", icon="⚠️")


# ==========================================================
# 7. DRAFT OUTBOUND & UNDO STATE (SUPABASE + SESSION FALLBACK)
# ==========================================================
TBL_APP_STATE = "wms_app_state"


def simpan_draft_outbound(prefix_app: str, operator: str, payload_dict: dict):
    key_id = f"DRAFT_{_clean(prefix_app)}_{_clean(operator)}"
    data_save = copy.deepcopy(payload_dict)
    data_save["saved_at"] = datetime.now(TZ_WIB).strftime("%Y-%m-%d %H:%M:%S")
    st.session_state["outbound_draft"] = data_save
    try:
        supabase.table(TBL_APP_STATE).upsert(
            {"state_key": key_id, "payload": data_save, "updated_at": datetime.now(timezone.utc).isoformat()},
            on_conflict="state_key",
        ).execute()
    except Exception:
        pass


def muat_draft_outbound(prefix_app: str, operator: str):
    key_id = f"DRAFT_{_clean(prefix_app)}_{_clean(operator)}"
    try:
        res = supabase.table(TBL_APP_STATE).select("payload").eq("state_key", key_id).limit(1).execute()
        if res.data:
            st.session_state["outbound_draft"] = res.data[0].get("payload")
            return st.session_state["outbound_draft"]
    except Exception:
        pass
    return st.session_state.get("outbound_draft")


def hapus_draft_outbound(prefix_app: str, operator: str):
    key_id = f"DRAFT_{_clean(prefix_app)}_{_clean(operator)}"
    st.session_state["outbound_draft"] = None
    try:
        supabase.table(TBL_APP_STATE).delete().eq("state_key", key_id).execute()
    except Exception:
        pass


def simpan_undo_firestore(prefix_app: str, operator: str, backup_dict: dict, pesan: str, mode_label: str = ""):
    """Nama fungsi dipertahankan demi kompatibilitas LTIn/LTOut/LTOut2, penyimpanan diarahkan ke Supabase."""
    key_id = f"UNDO_{_clean(prefix_app)}_{_clean(operator)}"
    record = {
        "backup_dict": copy.deepcopy(backup_dict),
        "pesan": pesan,
        "mode_label": mode_label,
        "saved_at": datetime.now(TZ_WIB).strftime("%Y-%m-%d %H:%M:%S"),
    }
    st.session_state["undo_record"] = record
    try:
        supabase.table(TBL_APP_STATE).upsert(
            {"state_key": key_id, "payload": record, "updated_at": datetime.now(timezone.utc).isoformat()},
            on_conflict="state_key",
        ).execute()
    except Exception:
        pass
