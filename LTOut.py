# LTOut2.py
import copy
import json
import re
from datetime import datetime, timezone
import pandas as pd
import streamlit as st
from supabase import Client, create_client
import wms_core as core
from wms_core.db_store import hapus_draft_inbound, muat_draft_inbound
from wms_core.ui import render_alur_inbound_terpadu, render_pemilihan_produk

st.set_page_config(
    page_title="Outbound Pengiriman & QC - Rack Navigator",
    layout="centered",
    initial_sidebar_state="collapsed"
)
core.inject_custom_css(
    accent_color="#F59E0B",
    accent_border="#D97706",
    accent_bg_rgba="rgba(245, 158, 11, 0.12)"
)

PREFIX_APP = "OUTB"
OPERATOR_OUTBOUND = ["Maheswara", "Amir", "Bakir", "Danny", "Joko", "Abdul"]
TBL_STOK_RAK = "uji_coba_rak"
TBL_JADWAL_PENGIRIMAN = "jadwal_pengiriman"
TBL_LOG_MUTASI = "log_mutasi_rak"
KOLOM_RACKING_AG = ["A", "B", "C", "D", "E", "F", "G"]

df_master = core.load_master_data()

DEFAULT_STATE = {
    'slide': 0,
    'mode_transaksi': "OUTBOUND_PLOT",
    'operator': None,
    'undo_record': None,
    'ltout2_undo_payload': None,
    'outbound_draft': None,
    'out_jadwal_pilih': None,
    'out_customer_pilih': None,
    'out_last_summary': None,
    'inbound_draft': None,
    'kategori': None,
    'gramasi': None,
    'item': None,
    'pilih_part': None,
    'in_cart': [],
    'in_jenis_inbound': None,
    'in_lot': None,
    'in_qty_p': None,
    'in_qty_c': None,
    'in_tipe_c': None,
    'in_sisi_masuk': "BELAKANG",
    'in_rak_skip': [],
    'alokasi_terpilih': None,
}
for k, v in DEFAULT_STATE.items():
    if k not in st.session_state:
        st.session_state[k] = copy.deepcopy(v)

RESET_KEYS_ALL = [
    'out_jadwal_pilih',
    'out_customer_pilih',
    'out_last_summary',
    'ltout2_undo_payload',
    'outbound_draft',
    '_last_out_draft_sig',
    'kategori',
    'gramasi',
    'item',
    'pilih_part',
    'mode_transaksi',
    'in_cart',
    'in_jenis_inbound',
    'in_lot',
    'in_qty_p',
    'in_qty_c',
    'in_tipe_c',
    'in_sisi_masuk',
    'in_rak_skip',
    'alokasi_terpilih',
    'inbound_draft',
    '_last_draft_sig',
    f'_login_selected_user_{PREFIX_APP}',
]


@st.cache_resource
def init_supabase_ltout2() -> Client:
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


supabase = init_supabase_ltout2()


def pindah_slide(tujuan):
    st.session_state.slide = tujuan


def safe_float(val, default=0.0) -> float:
    if val is None or isinstance(val, bool):
        return float(default)
    num = pd.to_numeric(val, errors="coerce")
    return float(default) if pd.isna(num) else float(num)


def safe_int(val, default=0) -> int:
    return int(round(safe_float(val, float(default))))


def parse_json_list(val) -> list:
    """Membaca kolom jsonb atau text JSON menjadi list Python secara aman."""
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return []
    if isinstance(val, list):
        return copy.deepcopy(val)
    if isinstance(val, dict):
        return [copy.deepcopy(val)]
    s = core.clean_str(val)
    if not s:
        return []
    try:
        parsed = json.loads(s)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict):
            return [parsed]
    except Exception:
        pass
    return []


def get_konversi_pcs_item(part_num, item_name):
    pn_c = core.clean_str(part_num).upper()
    nm_c = core.clean_str(item_name)
    if df_master.empty:
        return 0, 0
    sub = df_master[df_master['Part Number'].astype(str).str.strip().str.upper() == pn_c]
    if sub.empty:
        sub = df_master[df_master['Nama Barang'].astype(str).str.strip() == nm_c]
    if sub.empty:
        return 0, 0
    r = sub.iloc[0]
    isi_pal = safe_int(r.get('Total_Pcs_Pallet', r.get('Isi 1 Pallet (pcs)', 0)), 0)
    satuan = core.get_satuan_kemasan(pn_c).lower()
    if satuan == "sak":
        pcs_pec = safe_int(r.get('Pcs_Per_Sac', r.get('Sac / Pallet', 0)), 0)
    else:
        pcs_pec = safe_int(r.get('Pcs_Per_Box', r.get('Box / Pallet', 0)), 0)
    return isi_pal, pcs_pec


def parse_lot_date_fifo(lot_str: str) -> datetime:
    cleaned = core.clean_str(lot_str)
    if len(cleaned) >= 6:
        date_str = cleaned[-6:]
        shift_char = cleaned[-7] if len(cleaned) >= 7 and cleaned[-7].isdigit() else "9"
        shift_num = int(shift_char)
        try:
            day = int(date_str[0:2])
            month = int(date_str[2:4])
            year = int("20" + date_str[4:6])
            return datetime(year, month, day, hour=shift_num)
        except Exception:
            return datetime(2099, 12, 31, hour=23)
    return datetime(2099, 12, 31, hour=23)


def parse_keterangan_stok(row_ket):
    ket_str = core.clean_str(row_ket).lower()
    if not ket_str or ket_str in ["nan", "none", "-", "utuh", "full"]:
        return 1, 0, 0
    if not any(k in ket_str for k in ["pecahan", "eceran", "dus", "sak", "pcs"]):
        return 1, 0, 0

    val_pecahan = 0
    val_eceran = 0

    mp = re.search(r"pecahan\s*:?\s*(\d+)", ket_str)
    if mp:
        val_pecahan += int(mp.group(1))
    else:
        mp_unit = re.search(r"(\d+)\s*(?:dus|box|sak|sac)", ket_str)
        if mp_unit:
            val_pecahan += int(mp_unit.group(1))

    me = re.search(r"eceran\s*:?\s*(\d+)", ket_str)
    if me:
        val_eceran += int(me.group(1))
    else:
        me_unit = re.search(r"(\d+)\s*pcs", ket_str)
        if me_unit:
            val_eceran += int(me_unit.group(1))

    if val_pecahan == 0 and val_eceran == 0 and "pecahan" in ket_str:
        nums = re.findall(r"\d+", ket_str)
        if nums:
            val_pecahan += int(nums[0])

    return 0, val_pecahan, val_eceran


def format_keterangan(pecahan: int, eceran: int) -> str:
    parts = []
    if safe_int(pecahan) > 0:
        parts.append(f"Pecahan: {safe_int(pecahan)} qty")
    if safe_int(eceran) > 0:
        parts.append(f"Eceran: {safe_int(eceran)} pcs")
    return " | ".join(parts)


def parse_approval_qc_meta(app_qc_str: str) -> tuple:
    """Mengurai string approval_qc (format baru 'RELEASED QC | ...' maupun format lama 'APPROVED | ...')."""
    raw = core.clean_str(app_qc_str)
    upper_raw = raw.upper()
    if upper_raw.startswith("RELEASED QC"):
        parts = [p.strip() for p in raw.split("|")]
        detail = " | ".join(parts[1:]) if len(parts) >= 2 else ""
        return True, detail, ""
    if upper_raw.startswith("APPROVED"):
        parts = [p.strip() for p in raw.split("|")]
        pic_info = parts[1] if len(parts) >= 2 else ""
        syarat_info = " | ".join(parts[2:]) if len(parts) >= 3 else ""
        return True, pic_info, syarat_info
    return False, "", ""


# ==========================================================
# ADAPTER SUPABASE: JADWAL PENGIRIMAN, STOK RAK & LOG KELUAR
# ==========================================================
def catat_log_outbound_supabase(
    arus: str,
    jenis: str,
    kolom: str,
    baris: int,
    produk: str,
    part_num: str,
    no_lot: str,
    pallet_utuh: int,
    pecahan: int,
    total_pcs: int,
    tujuan_kategori: str,
    detail_sistem: str,
    operator_name: str,
    keterangan: str
):
    """Mencatat transaksi langsung ke log_mutasi_rak."""
    bar_int = safe_int(baris, 0)
    kol_clean = core.clean_str(kolom).upper()
    lok_str = f"{kol_clean}-{bar_int}" if bar_int > 0 else kol_clean
    row_insert = {
        "waktu_transaksi": datetime.now(timezone.utc).isoformat(),
        "arus": core.clean_str(arus).upper(),
        "jenis_transaksi": core.clean_str(jenis),
        "lokasi_rak": lok_str,
        "kolom": kol_clean,
        "baris": bar_int,
        "part_number": core.clean_str(part_num).upper(),
        "nama_produk": core.clean_str(produk),
        "lot_number": core.clean_str(no_lot) or "-",
        "mutasi_pallet": safe_int(pallet_utuh, 0),
        "mutasi_pecahan": safe_int(pecahan, 0),
        "mutasi_eceran": 0,
        "total_pcs": safe_int(total_pcs, 0),
        "tujuan_kategori": core.clean_str(tujuan_kategori),
        "detail_sistem": core.clean_str(detail_sistem),
        "operator": core.clean_str(operator_name) or "Operator Outbound",
        "keterangan": core.clean_str(keterangan),
    }
    try:
        supabase.table(TBL_LOG_MUTASI).insert(row_insert).execute()
    except Exception:
        core.catat_log_mutasi(
            jenis,
            kol_clean,
            bar_int,
            produk,
            part_num,
            no_lot,
            pallet_utuh,
            pecahan,
            total_pcs,
            keterangan
        )


def muat_df_jadwal_pengiriman() -> pd.DataFrame:
    try:
        res = (
            supabase.table(TBL_JADWAL_PENGIRIMAN)
            .select("*")
            .order("id", desc=False)
            .limit(1000)
            .execute()
        )
        rows = res.data or []
        if not rows:
            return pd.DataFrame()
        df_j = pd.DataFrame(rows)

        if "jadwal_kirim" not in df_j.columns:
            df_j["jadwal_kirim"] = ""
        if "tanggal_kirim" in df_j.columns:
            mask_jk_empty = df_j["jadwal_kirim"].apply(core.clean_str) == ""
            if mask_jk_empty.any():
                tgl_fb = (
                    pd.to_datetime(df_j.loc[mask_jk_empty, "tanggal_kirim"], errors="coerce")
                    .dt.strftime("%d-%m-%Y")
                    .fillna("")
                )
                df_j.loc[mask_jk_empty, "jadwal_kirim"] = tgl_fb

        if "target_penerima" not in df_j.columns:
            df_j["target_penerima"] = ""
        if "tujuan_kirim" in df_j.columns:
            mask_tp_empty = df_j["target_penerima"].apply(core.clean_str) == ""
            if mask_tp_empty.any():
                df_j.loc[mask_tp_empty, "target_penerima"] = df_j.loc[mask_tp_empty, "tujuan_kirim"].apply(core.clean_str)

        rename_map = {
            "jadwal_kirim": "Jadwal Kirim",
            "target_penerima": "Target Penerima",
            "part_number": "Part Number",
            "nama_produk": "Nama Produk",
            "qty_pallet": "Qty_Pallet",
            "qty_pecahan": "Qty_Pecahan",
            "qty_pcs": "Qty_Pcs",
            "realisasi_pallet": "Realisasi_Pallet",
            "realisasi_pecahan": "Realisasi_Pecahan",
            "realisasi_pcs": "Realisasi_Pcs",
            "status": "Status",
            "catatan": "Catatan",
        }
        df_j.rename(columns={c: rename_map[c] for c in df_j.columns if c in rename_map}, inplace=True)
        for col_s in ["Jadwal Kirim", "Target Penerima", "Part Number", "Nama Produk", "Status", "Catatan"]:
            if col_s in df_j.columns:
                df_j[col_s] = df_j[col_s].apply(core.clean_str)
        if "Part Number" in df_j.columns:
            df_j["Part Number"] = df_j["Part Number"].str.upper()
        for col_n in ["Qty_Pallet", "Qty_Pecahan", "Qty_Pcs", "Realisasi_Pallet", "Realisasi_Pecahan", "Realisasi_Pcs"]:
            if col_n in df_j.columns:
                df_j[col_n] = pd.to_numeric(df_j[col_n], errors="coerce").fillna(0).astype(int)

        if "approved_lots" not in df_j.columns:
            df_j["approved_lots"] = [[] for _ in range(len(df_j))]
        else:
            df_j["approved_lots"] = df_j["approved_lots"].apply(parse_json_list)

        if "skipped_lots" not in df_j.columns:
            df_j["skipped_lots"] = [[] for _ in range(len(df_j))]
        else:
            df_j["skipped_lots"] = df_j["skipped_lots"].apply(parse_json_list)

        return df_j
    except Exception:
        return pd.DataFrame()


def db_row_to_app_dict(row: dict) -> dict:
    return {
        "Kolom": core.clean_str(row.get("kolom")).upper(),
        "Baris": safe_float(row.get("baris"), 0.0),
        "Pallet Ke": safe_float(row.get("pallet_ke"), 0.0),
        "Part Number": core.clean_str(row.get("part_number")).upper(),
        "Lot Number": core.clean_str(row.get("lot_number")),
        "Nama Produk": core.clean_str(row.get("nama_produk")),
        "Keterangan": core.clean_str(row.get("keterangan")),
        "Catatan": core.clean_str(row.get("catatan")),
        "Approval QC": core.clean_str(row.get("approval_qc")),
        "Jadwal Kirim": core.clean_str(row.get("jadwal_kirim")),
        "Target Penerima": core.clean_str(row.get("target_penerima")),
        "Status": core.clean_str(row.get("status")) or "Terisi",
        "Updated At": core.clean_str(row.get("updated_at")),
    }


def app_dict_to_db_row(item: dict, kolom_fallback: str = "") -> dict:
    kol = core.clean_str(item.get("Kolom") or kolom_fallback).upper()
    bar = safe_int(item.get("Baris"), 0)
    plt_ke = safe_int(item.get("Pallet Ke"), 0)
    return {
        "kolom": kol,
        "baris": bar,
        "pallet_ke": plt_ke,
        "part_number": core.clean_str(item.get("Part Number")).upper(),
        "nama_produk": core.clean_str(item.get("Nama Produk")),
        "lot_number": core.clean_str(item.get("Lot Number")),
        "keterangan": core.clean_str(item.get("Keterangan")),
        "catatan": core.clean_str(item.get("Catatan")),
        "approval_qc": core.clean_str(item.get("Approval QC")),
        "jadwal_kirim": core.clean_str(item.get("Jadwal Kirim")),
        "target_penerima": core.clean_str(item.get("Target Penerima")),
        "status": core.clean_str(item.get("Status")) or "Terisi",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _extract_max_updated_at(records: list) -> str:
    stamps = [
        core.clean_str(r.get("Updated At") or r.get("updated_at"))
        for r in records
        if core.clean_str(r.get("Updated At") or r.get("updated_at"))
    ]
    return max(stamps) if stamps else ""


def get_kolom_db_version(kolom_id: str) -> str:
    kol = core.clean_str(kolom_id).upper()
    res = (
        supabase.table(TBL_STOK_RAK)
        .select("updated_at")
        .eq("kolom", kol)
        .order("updated_at", desc=True)
        .limit(1)
        .execute()
    )
    rows = res.data or []
    return core.clean_str(rows[0].get("updated_at")) if rows else ""


def load_kolom_supabase(kolom_id: str) -> tuple:
    kol = core.clean_str(kolom_id).upper()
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
    return semua, _extract_max_updated_at(semua)


def get_max_slot_rak(kolom_id: str, baris_num: int, records_baris: list) -> int:
    if kolom_id == "S":
        return 999
    valid_parts = [
        core.clean_str(d.get("Part Number")).upper()
        for d in records_baris
        if core.clean_str(d.get("Part Number")) != ""
    ]
    is_all_box = bool(valid_parts) and all(pn.endswith(("D", "G")) for pn in valid_parts)
    if is_all_box:
        return 32 if baris_num <= 16 else 46
    return 31 if baris_num <= 16 else 44


def reindex_dan_update_bayangan(records_baris: list, kolom_id: str, baris_num: int) -> list:
    max_slot = get_max_slot_rak(kolom_id, baris_num, records_baris)
    sorted_rec = sorted(records_baris, key=lambda x: safe_float(x.get("Pallet Ke"), 0.0))
    result = []
    for idx, orig in enumerate(sorted_rec, start=1):
        item = copy.deepcopy(orig)
        item["Pallet Ke"] = float(idx)
        cat_lama = core.clean_str(item.get("Catatan"))
        if kolom_id != "S" and idx > max_slot and "BAYANGAN" not in cat_lama.upper():
            item["Catatan"] = f"[BAYANGAN - OVERCAPACITY] {cat_lama}".strip()
        elif (kolom_id == "S" or idx <= max_slot) and "BAYANGAN" in cat_lama.upper():
            item["Catatan"] = cat_lama.replace("[BAYANGAN - OVERCAPACITY]", "").strip()
        else:
            item["Catatan"] = cat_lama
        result.append(item)
    return result


def save_kolom_supabase(kolom_id: str, records_list: list, expected_version: str = None):
    kol = core.clean_str(kolom_id).upper()
    if expected_version is not None:
        current_ver = get_kolom_db_version(kol)
        if current_ver and expected_version and current_ver != expected_version:
            raise RuntimeError(
                f"Konflik konkuren pada Kolom {kol}: data rak baru saja diubah oleh user lain. "
                f"Muat ulang halaman sebelum menyimpan."
            )

    rows_map = {}
    for item in records_list:
        if core.clean_str(item.get("Part Number")) == "":
            continue
        db_row = app_dict_to_db_row(item, kol)
        if db_row["baris"] > 0 and db_row["pallet_ke"] > 0:
            rows_map[(db_row["baris"], db_row["pallet_ke"])] = db_row

    payload = list(rows_map.values())
    if not payload:
        supabase.table(TBL_STOK_RAK).delete().eq("kolom", kol).execute()
        return

    BATCH_SIZE = 500
    for i in range(0, len(payload), BATCH_SIZE):
        supabase.table(TBL_STOK_RAK).upsert(
            payload[i : i + BATCH_SIZE],
            on_conflict="kolom,baris,pallet_ke"
        ).execute()

    existing_res = (
        supabase.table(TBL_STOK_RAK)
        .select("id,baris,pallet_ke")
        .eq("kolom", kol)
        .execute()
    )
    ids_to_delete = [
        r["id"] for r in (existing_res.data or [])
        if (safe_int(r["baris"]), safe_int(r["pallet_ke"])) not in rows_map
    ]
    if ids_to_delete:
        for i in range(0, len(ids_to_delete), 200):
            supabase.table(TBL_STOK_RAK).delete().in_("id", ids_to_delete[i : i + 200]).execute()


def get_sisa_target_customer_map(df_jadwal_ppic: pd.DataFrame, jk_target: str, cust_target: str) -> dict:
    """
    Menghitung sisa target (Hard Cap) serta whitelist Lot yang di-approve RQC
    per Part Number untuk (jk_target, cust_target).
    """
    result = {}
    if df_jadwal_ppic.empty or "Jadwal Kirim" not in df_jadwal_ppic.columns or "Target Penerima" not in df_jadwal_ppic.columns:
        return result

    jk_c = core.clean_str(jk_target)
    tp_c = core.clean_str(cust_target)

    sub = df_jadwal_ppic[
        (df_jadwal_ppic["Jadwal Kirim"] == jk_c) &
        (df_jadwal_ppic["Target Penerima"] == tp_c) &
        (~df_jadwal_ppic.get("Status", pd.Series("", index=df_jadwal_ppic.index)).str.upper().isin(
            ["CANCELLED", "BATAL", "COMPLETED", "IN_STAGING"]
        ))
    ].copy()

    if sub.empty:
        return result

    for pn, grp in sub.groupby("Part Number", sort=False):
        pn_u = core.clean_str(pn).upper()
        if not pn_u:
            continue
        nm_prod = core.clean_str(grp["Nama Produk"].iloc[0]) or pn_u
        isi_pal, pcs_pec = get_konversi_pcs_item(pn_u, nm_prod)

        tgt_p = int(grp["Qty_Pallet"].sum())
        tgt_d = int(grp["Qty_Pecahan"].sum())
        tgt_pcs = int(grp["Qty_Pcs"].sum())
        if tgt_pcs <= 0 and isi_pal > 0:
            tgt_pcs = (tgt_p * isi_pal) + (tgt_d * pcs_pec)

        real_p = int(grp.get("Realisasi_Pallet", pd.Series(0, index=grp.index)).sum())
        real_d = int(grp.get("Realisasi_Pecahan", pd.Series(0, index=grp.index)).sum())
        real_pcs = int(grp.get("Realisasi_Pcs", pd.Series(0, index=grp.index)).sum())
        if real_pcs <= 0 and isi_pal > 0:
            real_pcs = (real_p * isi_pal) + (real_d * pcs_pec)

        sisa_p = max(0, tgt_p - real_p)
        sisa_d = max(0, tgt_d - real_d)
        sisa_pcs = max(0, tgt_pcs - real_pcs)

        approved_lot_order = []
        lot_meta_map = {}
        for _, r in grp.iterrows():
            for ent in parse_json_list(r.get("approved_lots")):
                lt = core.clean_str(ent.get("lot_number"))
                if lt:
                    if lt not in approved_lot_order:
                        approved_lot_order.append(lt)
                    lot_meta_map[lt] = {
                        "pic": core.clean_str(ent.get("pic")),
                        "waktu": core.clean_str(ent.get("waktu")),
                    }

        result[pn_u] = {
            "Part Number": pn_u,
            "Nama Produk": nm_prod,
            "Satuan": core.get_satuan_kemasan(pn_u),
            "Tgt_P": tgt_p,
            "Tgt_D": tgt_d,
            "Tgt_Pcs": tgt_pcs,
            "Real_P": real_p,
            "Real_D": real_d,
            "Real_Pcs": real_pcs,
            "Sisa_P": sisa_p,
            "Sisa_D": sisa_d,
            "Sisa_Pcs": sisa_pcs,
            "Approved_Lot_Order": approved_lot_order,
            "Approved_Lot_Set": set(approved_lot_order),
            "Lot_Meta_Map": lot_meta_map,
            "Status_List": grp["Status"].tolist(),
        }

    return result


def scan_stok_approved_untuk_outbound(
    semua_data: list,
    df_jadwal_ppic: pd.DataFrame,
    jk_target: str,
    cust_target: str
) -> pd.DataFrame:
    """
    Memindai stok di uji_coba_rak (Kolom A-G) berdasarkan daftar Lot yang di-approve
    untuk (jk_target, cust_target) di jadwal_pengiriman.approved_lots (Diagram Venn RQC),
    mengurutkannya secara Strict FIFO, dan membatasi default alokasi keluar
    sesuai sisa permintaan customer (Hard Cap).
    """
    if not semua_data:
        return pd.DataFrame()

    df_raw = pd.DataFrame(semua_data)
    for c in ["Kolom", "Part Number", "Nama Produk", "Lot Number", "Keterangan", "Catatan", "Approval QC", "Jadwal Kirim", "Target Penerima"]:
        df_raw[c] = df_raw[c].apply(core.clean_str) if c in df_raw.columns else ""
    df_raw["Kolom"] = df_raw["Kolom"].str.upper()
    df_raw["Part Number"] = df_raw["Part Number"].str.upper()
    df_raw["Baris"] = pd.to_numeric(df_raw["Baris"], errors="coerce").fillna(0).astype(int)
    df_raw["Pallet Ke"] = pd.to_numeric(df_raw["Pallet Ke"], errors="coerce").fillna(0).astype(int)

    df_ag = df_raw[(df_raw["Kolom"].isin(KOLOM_RACKING_AG)) & (df_raw["Part Number"] != "")].copy()
    if df_ag.empty:
        return pd.DataFrame()

    max_plt_map = df_ag.groupby(["Kolom", "Baris"])["Pallet Ke"].max().to_dict()
    target_map = get_sisa_target_customer_map(df_jadwal_ppic, jk_target, cust_target)

    jk_c = core.clean_str(jk_target)
    tp_c = core.clean_str(cust_target)

    matched_frames = []

    for pn_u, tinfo in target_map.items():
        if tinfo["Sisa_P"] <= 0 and tinfo["Sisa_D"] <= 0 and tinfo["Sisa_Pcs"] <= 0:
            continue
        app_lot_set = tinfo["Approved_Lot_Set"]
        if app_lot_set:
            sub_free = df_ag[
                (df_ag["Part Number"] == pn_u) &
                (df_ag["Jadwal Kirim"] == "") &
                (df_ag["Target Penerima"] == "") &
                (df_ag["Lot Number"].apply(lambda x: core.clean_str(x) or "-").isin(app_lot_set))
            ].copy()
            if not sub_free.empty:
                sub_free["_MatchMode"] = "VENN_POOL"
                matched_frames.append(sub_free)

    sub_legacy = df_ag[
        (df_ag["Jadwal Kirim"] == jk_c) &
        (df_ag["Target Penerima"] == tp_c)
    ].copy()
    if not sub_legacy.empty:
        sub_legacy["_MatchMode"] = "LEGACY_LOCKED"
        matched_frames.append(sub_legacy)

    if not matched_frames:
        return pd.DataFrame()

    df_match = pd.concat(matched_frames, ignore_index=True)

    rows_out = []
    for (kol, bar, pn, lot, app_qc, match_mode), grp in df_match.groupby(
        ["Kolom", "Baris", "Part Number", "Lot Number", "Approval QC", "_MatchMode"], dropna=False
    ):
        lot_clean = core.clean_str(lot) or "-"
        tinfo = target_map.get(pn, {})
        lot_meta = tinfo.get("Lot_Meta_Map", {}).get(lot_clean, {})

        if match_mode == "LEGACY_LOCKED":
            is_app, pic_qc, syarat_qc = parse_approval_qc_meta(app_qc)
            if not is_app:
                continue
        else:
            is_app_rak, detail_rak, syarat_qc = parse_approval_qc_meta(app_qc)
            pic_qc = lot_meta.get("pic", "") or (detail_rak if is_app_rak else "PIC RQC")

        u, p_val, e_val = 0, 0, 0
        cat_set = set()
        for _, r in grp.iterrows():
            du, dp, de = parse_keterangan_stok(r.get("Keterangan", ""))
            u += du
            p_val += dp
            e_val += de
            c_txt = core.clean_str(r.get("Catatan"))
            if c_txt:
                cat_set.add(c_txt)

        if u == 0 and p_val == 0 and e_val == 0:
            continue

        pallets = sorted(grp["Pallet Ke"].tolist())
        max_grp_plt = max(pallets)
        max_rak_plt = safe_int(max_plt_map.get((kol, bar), max_grp_plt), max_grp_plt)
        terhalang = max(0, max_rak_plt - max_grp_plt)
        akses_str = "DEPAN (Siap Ambil)" if terhalang == 0 else f"Terhalang {terhalang} Plt"

        nama_prod = core.clean_str(grp["Nama Produk"].iloc[0]) or tinfo.get("Nama Produk") or pn
        tgl_sort = parse_lot_date_fifo(lot_clean)

        rows_out.append({
            "Kolom": kol,
            "Baris": int(bar),
            "Lokasi": f"{kol}-{int(bar)}",
            "Part Number": pn,
            "Nama Produk": nama_prod,
            "Lot Number": lot_clean,
            "Satuan": core.get_satuan_kemasan(pn),
            "Pallet": int(u),
            "Dus": int(p_val),
            "Eceran": int(e_val),
            "Terhalang": int(terhalang),
            "AksesPintu": akses_str,
            "Approval_QC_Raw": app_qc or f"RELEASED QC | {jk_c}:{tp_c}",
            "QC_PIC": pic_qc,
            "QC_Catatan": syarat_qc,
            "Catatan": ", ".join(sorted(cat_set)),
            "Match_Mode": match_mode,
            "Tgl_Sort": tgl_sort,
        })

    if not rows_out:
        return pd.DataFrame()

    df_res = pd.DataFrame(rows_out)
    df_res = df_res.sort_values(
        by=["Tgl_Sort", "Terhalang", "Kolom", "Baris"],
        ascending=[True, True, True, True]
    ).reset_index(drop=True)

    rem_p_tracker = {pn_k: v["Sisa_P"] for pn_k, v in target_map.items()}
    rem_d_tracker = {pn_k: v["Sisa_D"] for pn_k, v in target_map.items()}

    def_chk_list = []
    def_tp_list = []
    def_td_list = []

    for _, row in df_res.iterrows():
        pn_r = row["Part Number"]
        avail_p = int(row["Pallet"])
        avail_d = int(row["Dus"])

        if pn_r in rem_p_tracker:
            need_p = rem_p_tracker[pn_r]
            need_d = rem_d_tracker[pn_r]
            take_p = min(avail_p, max(0, need_p))
            take_d = min(avail_d, max(0, need_d))
            rem_p_tracker[pn_r] = max(0, need_p - take_p)
            rem_d_tracker[pn_r] = max(0, need_d - take_d)
        else:
            take_p = avail_p
            take_d = avail_d

        def_tp_list.append(int(take_p))
        def_td_list.append(int(take_d))
        def_chk_list.append(bool(take_p > 0 or take_d > 0))

    df_res["Default_Checked"] = def_chk_list
    df_res["Default_Turun_P"] = def_tp_list
    df_res["Default_Turun_D"] = def_td_list
    return df_res


def hitung_alokasi_aktual_cascade(
    df_approved: pd.DataFrame,
    target_map: dict,
    saved_items_map: dict,
    jk_aktif: str,
    cust_aktif: str
) -> tuple:
    """
    Menghitung alokasi FIFO secara dinamis per lokasi berdasarkan status Aktual vs Tidak Aktual:
    - Jika lokasi ditandai Tidak Aktual dan stok fisiknya kurang dari catatan sistem,
      kapasitas lokasi dibatasi sebesar stok aktual dan sisa kekurangan dialirkan (cascade)
      ke lokasi/lot Approved QC berikutnya.
    - Jika stok fisik aktual lebih banyak dan diambil lebih, jatah lot berikutnya otomatis berkurang
      agar total tetap mematuhi Hard Cap customer.
    Mengembalikan (allocated_rows: list, shortage_alerts: list).
    """
    if df_approved.empty:
        return [], []

    rem_need_p = {pn_k: int(v["Sisa_P"]) for pn_k, v in target_map.items()}
    rem_need_d = {pn_k: int(v["Sisa_D"]) for pn_k, v in target_map.items()}

    allocated_rows = []
    for idx, r in df_approved.iterrows():
        loc_str = r["Lokasi"]
        pn_now = r["Part Number"]
        lot_now = r["Lot Number"]
        sys_p = int(r["Pallet"])
        sys_d = int(r["Dus"])
        row_uid = f"{loc_str}_{pn_now}_{lot_now}"

        key_akt = f"akt_loc_{jk_aktif}_{cust_aktif}_{row_uid}"
        key_ap = f"act_p_{jk_aktif}_{cust_aktif}_{row_uid}"
        key_ad = f"act_d_{jk_aktif}_{cust_aktif}_{row_uid}"
        key_anote = f"note_loc_{jk_aktif}_{cust_aktif}_{row_uid}"
        key_chk = f"chk_take_{jk_aktif}_{cust_aktif}_{row_uid}"
        key_tp = f"tp_{jk_aktif}_{cust_aktif}_{row_uid}"
        key_td = f"td_{jk_aktif}_{cust_aktif}_{row_uid}"

        prev_st = saved_items_map.get(row_uid, {})

        is_aktual = (
            bool(st.session_state[key_akt])
            if key_akt in st.session_state
            else bool(prev_st.get("is_aktual", True))
        )

        if is_aktual:
            avail_p = sys_p
            avail_d = sys_d
            cat_selisih = ""
        else:
            avail_p = (
                safe_int(st.session_state[key_ap], sys_p)
                if key_ap in st.session_state
                else safe_int(prev_st.get("aktual_p", sys_p), sys_p)
            )
            avail_d = (
                safe_int(st.session_state[key_ad], sys_d)
                if key_ad in st.session_state
                else safe_int(prev_st.get("aktual_d", sys_d), sys_d)
            )
            cat_selisih = (
                core.clean_str(st.session_state[key_anote])
                if key_anote in st.session_state
                else core.clean_str(prev_st.get("catatan_aktual", ""))
            )

        need_p = rem_need_p.get(pn_now, avail_p)
        need_d = rem_need_d.get(pn_now, avail_d)

        cap_p = min(avail_p, max(0, need_p)) if pn_now in target_map else avail_p
        cap_d = min(avail_d, max(0, need_d)) if pn_now in target_map else avail_d

        # Jika user belum meng-override manual atau baru saja menandai Tidak Aktual,
        # auto-alokasi mengikuti kebutuhan FIFO (cascade otomatis dari lot cadangan).
        user_touched_chk = key_chk in st.session_state
        if not is_aktual:
            take_p = cap_p
            take_d = cap_d
            checked = bool(take_p > 0 or take_d > 0)
            st.session_state[key_chk] = checked
            st.session_state[key_tp] = int(take_p)
            st.session_state[key_td] = int(take_d)
        elif user_touched_chk:
            checked = bool(st.session_state[key_chk])
            if checked:
                raw_tp = safe_int(st.session_state.get(key_tp, cap_p), cap_p)
                raw_td = safe_int(st.session_state.get(key_td, cap_d), cap_d)
                # Jika slot cadangan sebelumnya bernilai 0 lalu ikut terbuka oleh cascade, isi sesuai kebutuhan
                if raw_tp == 0 and raw_td == 0 and (cap_p > 0 or cap_d > 0) and prev_st.get("checked") is False:
                    take_p, take_d = cap_p, cap_d
                else:
                    take_p = min(cap_p, max(0, raw_tp))
                    take_d = min(cap_d, max(0, raw_td))
            else:
                take_p, take_d = 0, 0
            st.session_state[key_tp] = int(take_p)
            st.session_state[key_td] = int(take_d)
        elif prev_st:
            checked = bool(prev_st.get("checked", cap_p > 0 or cap_d > 0))
            take_p = min(cap_p, max(0, safe_int(prev_st.get("turun_p", cap_p), cap_p))) if checked else 0
            take_d = min(cap_d, max(0, safe_int(prev_st.get("turun_d", cap_d), cap_d))) if checked else 0
        else:
            take_p = cap_p
            take_d = cap_d
            checked = bool(take_p > 0 or take_d > 0)

        if pn_now in rem_need_p:
            rem_need_p[pn_now] = max(0, rem_need_p[pn_now] - take_p)
            rem_need_d[pn_now] = max(0, rem_need_d[pn_now] - take_d)

        row_dict = r.to_dict()
        row_dict.update({
            "row_uid": row_uid,
            "is_aktual": is_aktual,
            "sys_p": sys_p,
            "sys_d": sys_d,
            "avail_p": avail_p,
            "avail_d": avail_d,
            "cap_p": cap_p,
            "cap_d": cap_d,
            "checked": checked,
            "take_p": int(take_p),
            "take_d": int(take_d),
            "cat_selisih": cat_selisih,
            "sisa_need_p_sebelum": max(0, need_p),
            "sisa_need_d_sebelum": max(0, need_d),
        })
        allocated_rows.append(row_dict)

    shortage_alerts = []
    for pn_k, tinfo in target_map.items():
        kurang_p = rem_need_p.get(pn_k, 0)
        kurang_d = rem_need_d.get(pn_k, 0)
        if kurang_p > 0 or kurang_d > 0:
            sat_k = tinfo["Satuan"]
            bagian_kurang = []
            if kurang_p > 0:
                bagian_kurang.append(f"{kurang_p} Palet")
            if kurang_d > 0:
                bagian_kurang.append(f"{kurang_d} {sat_k}")
            kurang_txt = " + ".join(bagian_kurang)
            shortage_alerts.append(
                f"⚠️ Kekurangan {kurang_txt} ({tinfo['Nama Produk']} / `{pn_k}`) tidak dapat ditutup otomatis "
                f"karena seluruh Lot Approved QC sudah teralokasi. Hubungi PIC QC untuk merilis Lot tambahan."
            )

    return allocated_rows, shortage_alerts


def eksekusi_outbound_keluar_supabase(
    daftar_eksekusi: list,
    jk_aktif: str,
    cust_aktif: str,
    target_map: dict,
    selisih_opname_list: list = None
) -> tuple:
    """
    Mengeluarkan stok APPROVED terpilih langsung dari Rak A-G (memotong stok gudang)
    dengan validasi Hard Cap, sekaligus membersihkan selisih kurang fisik di rak
    agar tidak menjadi stok hantu.
    """
    selisih_opname_list = selisih_opname_list or []

    # 1. Validasi Hard Cap per Part Number sebelum menyentuh database
    sum_by_pn = {}
    for it in daftar_eksekusi:
        pn_i = core.clean_str(it["Part Number"]).upper()
        if pn_i not in sum_by_pn:
            sum_by_pn[pn_i] = {"p": 0, "d": 0}
        sum_by_pn[pn_i]["p"] += safe_int(it.get("Turun_P"), 0)
        sum_by_pn[pn_i]["d"] += safe_int(it.get("Turun_D"), 0)

    for pn_i, totals in sum_by_pn.items():
        if pn_i in target_map:
            tinfo = target_map[pn_i]
            sat_i = tinfo["Satuan"]
            if totals["p"] > tinfo["Sisa_P"]:
                raise ValueError(
                    f"Melebihi permintaan PPIC untuk {tinfo['Nama Produk']} ({pn_i}): "
                    f"maksimal keluar {tinfo['Sisa_P']} Palet (dipilih {totals['p']} Palet)."
                )
            if totals["d"] > tinfo["Sisa_D"]:
                raise ValueError(
                    f"Melebihi permintaan PPIC untuk {tinfo['Nama Produk']} ({pn_i}): "
                    f"maksimal keluar {tinfo['Sisa_D']} {sat_i} (dipilih {totals['d']} {sat_i})."
                )

    kolom_asal_unik = sorted(
        {core.clean_str(x["Kolom"]).upper() for x in daftar_eksekusi}
        | {core.clean_str(x["Kolom"]).upper() for x in selisih_opname_list if safe_int(x.get("Kurang_P"), 0) > 0 or safe_int(x.get("Kurang_D"), 0) > 0}
    )

    backup_kolom = {}
    working_kolom = {}
    versions_kolom = {}

    for kol in kolom_asal_unik:
        recs, ver = load_kolom_supabase(kol)
        backup_kolom[kol] = copy.deepcopy(recs)
        working_kolom[kol] = copy.deepcopy(recs)
        versions_kolom[kol] = ver

    ringkasan_eks = []
    baris_terdampak_per_kolom = {k: set() for k in kolom_asal_unik}

    def _potong_slot_baris(kol_t: str, bar_t: int, pn_t: str, lot_t: str, match_mode_t: str, qty_p_cut: int, qty_d_cut: int, label_aksi: str):
        baris_records = [d for d in working_kolom[kol_t] if safe_int(d.get("Baris")) == bar_t]
        lain_records = [d for d in working_kolom[kol_t] if safe_int(d.get("Baris")) != bar_t]

        utuh_candidates = []
        pecahan_candidates = []
        for idx_r, slot in enumerate(baris_records):
            slot_pn = core.clean_str(slot.get("Part Number")).upper()
            slot_lot = core.clean_str(slot.get("Lot Number")) or "-"
            slot_jk = core.clean_str(slot.get("Jadwal Kirim"))
            slot_tp = core.clean_str(slot.get("Target Penerima"))
            slot_app = core.clean_str(slot.get("Approval QC")).upper()

            if slot_pn != pn_t or slot_lot != lot_t:
                continue

            if match_mode_t == "LEGACY_LOCKED":
                is_eligible_slot = (
                    slot_jk == core.clean_str(jk_aktif) and
                    slot_tp == core.clean_str(cust_aktif) and
                    slot_app.startswith("APPROVED")
                )
            else:
                is_eligible_slot = (slot_jk == "" and slot_tp == "")

            if is_eligible_slot:
                u, p_val, _ = parse_keterangan_stok(slot.get("Keterangan", ""))
                if u > 0:
                    utuh_candidates.append((safe_float(slot.get("Pallet Ke"), 0.0), idx_r))
                elif p_val > 0:
                    pecahan_candidates.append((safe_float(slot.get("Pallet Ke"), 0.0), idx_r, p_val))

        utuh_candidates.sort(key=lambda x: x[0], reverse=True)
        pecahan_candidates.sort(key=lambda x: x[0], reverse=True)

        if len(utuh_candidates) < qty_p_cut:
            raise ValueError(
                f"Stok palet utuh di Rak {kol_t}-{bar_t} (Lot {lot_t}) tersisa {len(utuh_candidates)} Plt, "
                f"kurang dari {qty_p_cut} Plt ({label_aksi})."
            )
        tot_pecahan_avail = sum(x[2] for x in pecahan_candidates)
        if tot_pecahan_avail < qty_d_cut:
            raise ValueError(
                f"Stok pecahan di Rak {kol_t}-{bar_t} (Lot {lot_t}) tersisa {tot_pecahan_avail}, "
                f"kurang dari {qty_d_cut} ({label_aksi})."
            )

        indices_to_remove = set()
        for i_u in range(qty_p_cut):
            indices_to_remove.add(utuh_candidates[i_u][1])

        sisa_need_d = qty_d_cut
        for _, idx_p, avail_d in pecahan_candidates:
            if sisa_need_d <= 0:
                break
            if avail_d <= sisa_need_d:
                indices_to_remove.add(idx_p)
                sisa_need_d -= avail_d
            else:
                sisa_slot_d = avail_d - sisa_need_d
                _, ec_orig = parse_keterangan_stok(baris_records[idx_p].get("Keterangan", ""))[1:]
                baris_records[idx_p]["Keterangan"] = format_keterangan(sisa_slot_d, ec_orig)
                sisa_need_d = 0

        sisa_baris = [s for idx_s, s in enumerate(baris_records) if idx_s not in indices_to_remove]
        working_kolom[kol_t] = lain_records + sisa_baris
        baris_terdampak_per_kolom[kol_t].add(bar_t)

    # 2. Potong stok keluar untuk customer
    for item in daftar_eksekusi:
        kol = core.clean_str(item["Kolom"]).upper()
        bar = safe_int(item["Baris"], 0)
        pn = core.clean_str(item["Part Number"]).upper()
        lot = core.clean_str(item["Lot Number"]) or "-"
        turun_p = safe_int(item.get("Turun_P"), 0)
        turun_d = safe_int(item.get("Turun_D"), 0)
        match_mode = core.clean_str(item.get("Match_Mode")) or "VENN_POOL"

        if turun_p <= 0 and turun_d <= 0:
            continue

        allowed_lots_pn = target_map.get(pn, {}).get("Approved_Lot_Set", set())
        if match_mode != "LEGACY_LOCKED" and allowed_lots_pn and lot not in allowed_lots_pn:
            raise ValueError(
                f"Lot '{lot}' pada {pn} tidak terdaftar dalam daftar Approved RQC untuk {cust_aktif}."
            )

        _potong_slot_baris(kol, bar, pn, lot, match_mode, turun_p, turun_d, "Outbound Keluar")
        ringkasan_eks.append(copy.deepcopy(item))

    # 3. Hapus selisih kurang fisik di rak (agar stok hantu tidak muncul kembali)
    for sel_it in selisih_opname_list:
        kurang_p = safe_int(sel_it.get("Kurang_P"), 0)
        kurang_d = safe_int(sel_it.get("Kurang_D"), 0)
        if kurang_p <= 0 and kurang_d <= 0:
            continue
        kol_s = core.clean_str(sel_it["Kolom"]).upper()
        bar_s = safe_int(sel_it["Baris"], 0)
        pn_s = core.clean_str(sel_it["Part Number"]).upper()
        lot_s = core.clean_str(sel_it["Lot Number"]) or "-"
        mm_s = core.clean_str(sel_it.get("Match_Mode")) or "VENN_POOL"
        _potong_slot_baris(kol_s, bar_s, pn_s, lot_s, mm_s, kurang_p, kurang_d, "Koreksi Selisih Kurang Fisik")

    # 4. Re-index & update bayangan tiap baris terdampak pada kolom asal
    for kol in kolom_asal_unik:
        rebuilt = []
        baris_set = baris_terdampak_per_kolom[kol]
        rebuilt.extend([d for d in working_kolom[kol] if safe_int(d.get("Baris")) not in baris_set])
        for b_num in sorted(baris_set):
            b_recs = [d for d in working_kolom[kol] if safe_int(d.get("Baris")) == b_num]
            rebuilt.extend(reindex_dan_update_bayangan(b_recs, kol, b_num))
        save_kolom_supabase(kol, rebuilt, expected_version=versions_kolom[kol])

    return backup_kolom, ringkasan_eks


def sinkronkan_realisasi_ke_jadwal_db(jk_aktif: str, cust_aktif: str, ringkasan_eks: list) -> list:
    """
    Menambahkan realisasi outbound keluar pada tabel jadwal_pengiriman
    dan mengembalikan snapshot baris lama untuk keperluan Undo.
    """
    if not ringkasan_eks:
        return []
    prev_rows_snapshot = []
    try:
        res_j = (
            supabase.table(TBL_JADWAL_PENGIRIMAN)
            .select("*")
            .eq("jadwal_kirim", core.clean_str(jk_aktif))
            .eq("target_penerima", core.clean_str(cust_aktif))
            .order("id", desc=False)
            .execute()
        )
        rows_j = [
            r for r in (res_j.data or [])
            if core.clean_str(r.get("status")).upper() not in ["CANCELLED", "BATAL", "COMPLETED", "IN_STAGING"]
        ]
        if not rows_j:
            return []

        agg_turun = {}
        for item in ringkasan_eks:
            pn = core.clean_str(item.get("Part Number")).upper()
            if not pn:
                continue
            isi_pal, pcs_pec = get_konversi_pcs_item(pn, item.get("Nama Produk", ""))
            tp = safe_int(item.get("Turun_P"), 0)
            td = safe_int(item.get("Turun_D"), 0)
            tpcs = (tp * isi_pal) + (td * pcs_pec)
            if pn not in agg_turun:
                agg_turun[pn] = {"p": 0, "d": 0, "pcs": 0}
            agg_turun[pn]["p"] += tp
            agg_turun[pn]["d"] += td
            agg_turun[pn]["pcs"] += tpcs

        now_iso = datetime.now(timezone.utc).isoformat()
        for rj in rows_j:
            pn_row = core.clean_str(rj.get("part_number")).upper()
            if pn_row not in agg_turun:
                continue
            rem_pn = agg_turun[pn_row]
            if rem_pn["p"] <= 0 and rem_pn["d"] <= 0 and rem_pn["pcs"] <= 0:
                continue

            j_id = rj.get("id")
            if j_id is None:
                continue
            prev_rows_snapshot.append(copy.deepcopy(rj))

            tgt_p = safe_int(rj.get("qty_pallet"), 0)
            tgt_d = safe_int(rj.get("qty_pecahan"), 0)
            cur_p = safe_int(rj.get("realisasi_pallet"), 0)
            cur_d = safe_int(rj.get("realisasi_pecahan"), 0)
            cur_pcs = safe_int(rj.get("realisasi_pcs"), 0)

            sisa_row_p = max(0, tgt_p - cur_p)
            sisa_row_d = max(0, tgt_d - cur_d)

            add_p = min(rem_pn["p"], sisa_row_p) if sisa_row_p > 0 else rem_pn["p"]
            add_d = min(rem_pn["d"], sisa_row_d) if sisa_row_d > 0 else rem_pn["d"]

            isi_pal, pcs_pec = get_konversi_pcs_item(pn_row, rj.get("nama_produk", ""))
            add_pcs = (add_p * isi_pal) + (add_d * pcs_pec) if isi_pal > 0 else rem_pn["pcs"]

            rem_pn["p"] = max(0, rem_pn["p"] - add_p)
            rem_pn["d"] = max(0, rem_pn["d"] - add_d)
            rem_pn["pcs"] = max(0, rem_pn["pcs"] - add_pcs)

            new_p = cur_p + add_p
            new_d = cur_d + add_d
            new_pcs = cur_pcs + add_pcs

            status_baru = (
                "COMPLETED"
                if (new_p >= tgt_p and new_d >= tgt_d and (tgt_p > 0 or tgt_d > 0))
                else "PARTIAL_OUTBOUND"
            )

            supabase.table(TBL_JADWAL_PENGIRIMAN).update({
                "realisasi_pallet": new_p,
                "realisasi_pecahan": new_d,
                "realisasi_pcs": new_pcs,
                "status": status_baru,
                "updated_at": now_iso,
            }).eq("id", j_id).execute()
    except Exception:
        pass
    return prev_rows_snapshot


def rapikan_label_qc_rak_pasca_outbound(ringkasan_eks: list, backup_kolom_acc: dict) -> dict:
    """
    Memperbarui atau membersihkan label 'RELEASED QC | ...' pada sisa stok bebas di uji_coba_rak
    untuk Lot yang baru saja dikeluarkan, berdasarkan daftar jadwal aktif yang masih membutuhkan Lot tersebut.
    """
    if not ringkasan_eks:
        return backup_kolom_acc

    pairs_unik = sorted({
        (core.clean_str(x.get("Part Number")).upper(), core.clean_str(x.get("Lot Number")) or "-")
        for x in ringkasan_eks
        if core.clean_str(x.get("Part Number"))
    })
    if not pairs_unik:
        return backup_kolom_acc

    df_j_now = muat_df_jadwal_pengiriman()
    df_j_aktif = (
        df_j_now[
            ~df_j_now.get("Status", pd.Series("", index=df_j_now.index)).str.upper().isin(
                ["CANCELLED", "BATAL", "COMPLETED", "IN_STAGING"]
            )
        ].copy()
        if not df_j_now.empty
        else pd.DataFrame()
    )

    for pn_u, lot_u in pairs_unik:
        approved_tags = []
        if not df_j_aktif.empty:
            sub_j = df_j_aktif[df_j_aktif["Part Number"] == pn_u]
            for _, jr in sub_j.iterrows():
                for ent in parse_json_list(jr.get("approved_lots")):
                    if (core.clean_str(ent.get("lot_number")) or "-") == lot_u:
                        jk_e = core.clean_str(jr.get("Jadwal Kirim"))
                        tp_e = core.clean_str(jr.get("Target Penerima"))
                        pic_e = core.clean_str(ent.get("pic")) or "PIC QC"
                        approved_tags.append(f"{jk_e}:{tp_e} [{pic_e}]")
                        break

        new_qc_label = ("RELEASED QC | " + ", ".join(approved_tags)) if approved_tags else ""

        for kol in KOLOM_RACKING_AG:
            res_chk = (
                supabase.table(TBL_STOK_RAK)
                .select("id")
                .eq("kolom", kol)
                .eq("part_number", pn_u)
                .eq("lot_number", lot_u)
                .limit(1)
                .execute()
            )
            if not (res_chk.data or []):
                continue

            arr, ver_k = load_kolom_supabase(kol)
            if kol not in backup_kolom_acc:
                backup_kolom_acc[kol] = copy.deepcopy(arr)
            changed = False
            for slot in arr:
                if (
                    core.clean_str(slot.get("Part Number")).upper() == pn_u and
                    (core.clean_str(slot.get("Lot Number")) or "-") == lot_u and
                    core.clean_str(slot.get("Jadwal Kirim")) == "" and
                    core.clean_str(slot.get("Target Penerima")) == ""
                ):
                    if core.clean_str(slot.get("Approval QC")) != new_qc_label:
                        slot["Approval QC"] = new_qc_label
                        changed = True
            if changed:
                save_kolom_supabase(kol, arr, expected_version=ver_k)

    return backup_kolom_acc


# ==========================================================
# SLIDE 0: LOGIN OPERATOR BERTUGAS (USERNAME + PIN/PASSWORD)
# ==========================================================
if st.session_state.slide == 0:
    core.render_login_operator(
        app_title="Outbound Pengiriman & QC - Rack Navigator",
        subtitle="Pengeluaran Barang Approved QC (Tercatat KELUAR)",
        accent_color="#F59E0B",
        prefix_app=PREFIX_APP,
        operator_list=OPERATOR_OUTBOUND,
        slide_tujuan=1,
        default_mode="OUTBOUND_PLOT",
        load_draft_type="OUTBOUND"
    )
    st.stop()

# ==========================================================
# HEADER STATUS, NOTIFIKASI UNDO & PROGRESS BAR
# ==========================================================
if st.session_state.slide == 1 or not st.session_state.get("mode_transaksi"):
    st.session_state.mode_transaksi = "OUTBOUND_PLOT"

is_bongkaran_mode = (st.session_state.get("mode_transaksi") == "BONGKARAN")
badge_aktif = (
    "  |  <span style='color:#0284C7;font-weight:bold;'>🚛 INBOUND BONGKARAN</span>"
    if is_bongkaran_mode
    else "  |  <span style='color:#F59E0B;font-weight:bold;'>🚚 OUTBOUND KELUAR</span>"
)

core.render_header_dan_undo(
    app_title="Outbound Pengiriman & QC - Rack Navigator",
    accent_color="#F59E0B",
    prefix_app=PREFIX_APP,
    mode_badge=badge_aktif,
    reset_keys=RESET_KEYS_ALL
)
core.render_progress_bar(
    st.session_state.slide,
    "BONGKARAN" if is_bongkaran_mode else "OUTBOUND_PLOT"
)

# Banner Undo Khusus Transaksi Outbound Keluar (Supabase)
undo_lt2 = st.session_state.get("ltout2_undo_payload")
if undo_lt2:
    with st.container(border=True):
        st.success(f"✅ **Transaksi Terakhir:** {undo_lt2.get('msg', '')}")
        cu1, cu2 = st.columns([1.4, 1])
        with cu1:
            if st.button("🔙 UNDO OUTBOUND KELUAR TERAKHIR", type="primary", use_container_width=True, key="btn_undo_ltout2_supa"):
                with st.spinner("Mengembalikan stok ke rak asal..."):
                    try:
                        bak_kol = undo_lt2.get("backup_kolom") or {}
                        bak_jdw = undo_lt2.get("backup_jadwal") or []
                        for k_res, recs_res in bak_kol.items():
                            save_kolom_supabase(k_res, recs_res)
                        for rj_res in bak_jdw:
                            j_id_res = rj_res.get("id")
                            if j_id_res is not None:
                                payload_res = copy.deepcopy(rj_res)
                                payload_res.pop("id", None)
                                payload_res["updated_at"] = datetime.now(timezone.utc).isoformat()
                                supabase.table(TBL_JADWAL_PENGIRIMAN).update(payload_res).eq("id", j_id_res).execute()

                        catat_log_outbound_supabase(
                            arus="KOREKSI",
                            jenis="UNDO OUTBOUND KELUAR",
                            kolom=",".join(sorted(bak_kol.keys())),
                            baris=0,
                            produk="Pembatalan Outbound Keluar",
                            part_num="-",
                            no_lot="-",
                            pallet_utuh=0,
                            pecahan=0,
                            total_pcs=0,
                            tujuan_kategori="UNDO OUTBOUND",
                            detail_sistem=undo_lt2.get("msg", ""),
                            operator_name=st.session_state.operator,
                            keterangan=f"Undo oleh {st.session_state.operator}: {undo_lt2.get('msg', '')}"
                        )
                        if hasattr(core.get_all_racking_data, "clear"):
                            core.get_all_racking_data.clear()
                        st.cache_data.clear()
                        st.session_state.ltout2_undo_payload = None
                        st.toast("⏪ Transaksi Outbound Keluar berhasil dibatalkan.", icon="⏪")
                        st.rerun()
                    except Exception as e_undo:
                        st.error(f"❌ Gagal melakukan Undo: {e_undo}")
        with cu2:
            if st.button("Tutup Notifikasi", use_container_width=True, key="btn_close_undo_ltout2"):
                st.session_state.ltout2_undo_payload = None
                st.rerun()

# ==========================================================
# AUTO-RELOAD & BANNER PEMULIHAN DRAFT (OUTBOUND & BONGKARAN)
# ==========================================================
if st.session_state.slide == 1 and st.session_state.get("operator"):
    if not st.session_state.get("outbound_draft"):
        core.muat_draft_outbound(PREFIX_APP, st.session_state.operator)
    if not st.session_state.get("inbound_draft"):
        muat_draft_inbound(PREFIX_APP, st.session_state.operator)

draft_out = st.session_state.get("outbound_draft")
if draft_out and st.session_state.slide == 1:
    with st.container(border=True):
        st.info(
            f"💾 **Ditemukan Draft Pengeluaran Barang Tertunda** *(disimpan {draft_out.get('saved_at', '-')[-8:]} WIB)*:\n\n"
            f"📅 Jadwal: **{draft_out.get('jadwal_kirim', '-')}** | 🏢 Customer: **{draft_out.get('target_penerima', '-')}**"
        )
        c_dr1, c_dr2 = st.columns(2)
        with c_dr1:
            if st.button("▶️ LANJUTKAN DRAFT", type="primary", use_container_width=True, key="btn_resume_out_draft"):
                st.session_state.out_jadwal_pilih = draft_out.get('jadwal_kirim')
                st.session_state.out_customer_pilih = draft_out.get('target_penerima')
                st.session_state.pop("_last_out_draft_sig", None)
                pindah_slide(2)
                st.rerun()
        with c_dr2:
            if st.button("🗑️ Hapus Draft", use_container_width=True, key="btn_del_out_draft"):
                core.hapus_draft_outbound(PREFIX_APP, st.session_state.operator)
                st.session_state.outbound_draft = None
                st.session_state.pop("_last_out_draft_sig", None)
                st.rerun()

draft_inb = st.session_state.get("inbound_draft")
if draft_inb and st.session_state.slide == 1:
    with st.container(border=True):
        st.info(
            f"💾 **Ada Draft Inbound Bongkaran Belum Selesai:** "
            f"**{draft_inb.get('item', '-')}** (Lot: `{draft_inb.get('in_lot', '-')}`)"
        )
        c_bi1, c_bi2 = st.columns([2.5, 1.2])
        with c_bi1:
            if st.button("▶️ LANJUTKAN BONGKARAN", type="primary", use_container_width=True, key="btn_resume_bongkaran_ltout2"):
                st.session_state.mode_transaksi = "BONGKARAN"
                st.session_state.in_jenis_inbound = "BONGKARAN"
                st.session_state.in_cart = draft_inb.get("in_cart") or []
                st.session_state.kategori = draft_inb.get("kategori")
                st.session_state.gramasi = draft_inb.get("gramasi")
                st.session_state.item = draft_inb.get("item")
                st.session_state.pilih_part = draft_inb.get("pilih_part")
                st.session_state.in_lot = draft_inb.get("in_lot")
                st.session_state.in_qty_p = draft_inb.get("in_qty_p")
                st.session_state.in_qty_c = draft_inb.get("in_qty_c")
                st.session_state.in_tipe_c = draft_inb.get("in_tipe_c")
                st.session_state.in_sisi_masuk = draft_inb.get("in_sisi_masuk") or "BELAKANG"
                st.session_state.in_rak_skip = draft_inb.get("in_rak_skip") or []
                st.session_state.alokasi_terpilih = draft_inb.get("alokasi_terpilih") or []
                pindah_slide(int(draft_inb.get("last_slide") or 6))
                st.rerun()
        with c_bi2:
            if st.button("🗑️ Hapus", use_container_width=True, key="btn_del_draft_bongkaran_ltout2"):
                hapus_draft_inbound(PREFIX_APP, st.session_state.operator)
                st.session_state.inbound_draft = None
                st.rerun()

# Muat data rak & jadwal pengiriman PPIC
semua_data = core.get_all_racking_data() or []
df_jadwal_ppic = muat_df_jadwal_pengiriman()

df_all = pd.DataFrame(semua_data) if semua_data else pd.DataFrame()
if not df_all.empty:
    for col_opt in ['Jadwal Kirim', 'Target Penerima', 'Approval QC', 'Keterangan', 'Catatan']:
        df_all[col_opt] = df_all[col_opt].apply(core.clean_str) if col_opt in df_all.columns else ""
    df_all['Kolom_Clean'] = df_all['Kolom'].apply(core.clean_str).str.upper()
    df_locked_rak = df_all[
        (df_all['Kolom_Clean'].isin(KOLOM_RACKING_AG)) &
        (df_all['Jadwal Kirim'] != "") &
        (df_all['Target Penerima'] != "") &
        (df_all['Approval QC'].str.upper().str.startswith("APPROVED"))
    ].copy()
else:
    df_locked_rak = pd.DataFrame()

# ==========================================================
# SLIDE 1: TOMBOL BONGKARAN + PILIH JADWAL KIRIM & CUSTOMER
# ==========================================================
if st.session_state.slide == 1:
    if st.button("📥 INBOUND BONGKARAN (PLANT LAIN)", use_container_width=True, key="btn_start_bongkaran_ltout2"):
        st.session_state.mode_transaksi = "BONGKARAN"
        st.session_state.in_jenis_inbound = "BONGKARAN"
        st.session_state.in_cart = []
        st.session_state.in_sisi_masuk = "BELAKANG"
        for k_rst in [
            "kategori", "gramasi", "item", "pilih_part",
            "in_lot", "in_qty_p", "in_qty_c", "in_tipe_c",
            "in_rak_skip", "alokasi_terpilih",
        ]:
            st.session_state[k_rst] = None
        pindah_slide(2)
        st.rerun()

    st.divider()
    st.markdown("### 📅 1. Pilih Jadwal Kirim & Customer")

    jadwal_set = set()
    if not df_locked_rak.empty:
        jadwal_set.update(df_locked_rak['Jadwal Kirim'].unique().tolist())
    if not df_jadwal_ppic.empty and "Jadwal Kirim" in df_jadwal_ppic.columns:
        df_j_aktif = df_jadwal_ppic[
            ~df_jadwal_ppic.get("Status", pd.Series("", index=df_jadwal_ppic.index)).str.upper().isin(
                ["CANCELLED", "BATAL", "SELESAI", "COMPLETED", "IN_STAGING"]
            )
        ]
        jadwal_set.update([j for j in df_j_aktif["Jadwal Kirim"].unique().tolist() if j])

    if not jadwal_set:
        st.info("📭 Saat ini belum ada jadwal pengiriman aktif dari PPIC / QC.")
    else:
        daftar_jadwal = sorted(list(jadwal_set), key=core.parse_tgl_kirim_sort)
        idx_def = daftar_jadwal.index(st.session_state.out_jadwal_pilih) if st.session_state.out_jadwal_pilih in daftar_jadwal else 0
        pilih_jadwal = st.selectbox("📆 Tanggal Jadwal Kirim:", options=daftar_jadwal, index=idx_def)

        df_by_jk = df_locked_rak[df_locked_rak['Jadwal Kirim'] == pilih_jadwal].copy() if not df_locked_rak.empty else pd.DataFrame()
        df_j_by_jk = (
            df_jadwal_ppic[
                (df_jadwal_ppic['Jadwal Kirim'] == pilih_jadwal) &
                (~df_jadwal_ppic.get("Status", pd.Series("", index=df_jadwal_ppic.index)).str.upper().isin(["CANCELLED", "BATAL"]))
            ].copy()
            if (not df_jadwal_ppic.empty and "Jadwal Kirim" in df_jadwal_ppic.columns)
            else pd.DataFrame()
        )

        cust_set = set()
        if not df_by_jk.empty:
            cust_set.update(df_by_jk['Target Penerima'].unique().tolist())
        if not df_j_by_jk.empty and "Target Penerima" in df_j_by_jk.columns:
            cust_set.update([c for c in df_j_by_jk['Target Penerima'].unique().tolist() if c])

        daftar_cust = sorted(list(cust_set))
        st.markdown(f"**Daftar Pengiriman Tanggal `{pilih_jadwal}`:**")

        for idx_c, cust_name in enumerate(daftar_cust):
            df_app_c = scan_stok_approved_untuk_outbound(semua_data, df_jadwal_ppic, pilih_jadwal, cust_name)
            tot_siap_p = int(df_app_c['Default_Turun_P'].sum()) if not df_app_c.empty else 0
            tot_siap_d = int(df_app_c['Default_Turun_D'].sum()) if not df_app_c.empty else 0
            jml_lot_unik = int(df_app_c['Lot Number'].nunique()) if not df_app_c.empty else 0

            tgt_p_sum, tgt_d_sum = 0, 0
            real_p_sum, real_d_sum = 0, 0
            jml_item_belum_qc = 0

            if not df_j_by_jk.empty and "Target Penerima" in df_j_by_jk.columns:
                sub_jc = df_j_by_jk[df_j_by_jk["Target Penerima"] == cust_name]
                if not sub_jc.empty:
                    tgt_p_sum = int(sub_jc["Qty_Pallet"].sum())
                    tgt_d_sum = int(sub_jc["Qty_Pecahan"].sum())
                    real_p_sum = int(sub_jc.get("Realisasi_Pallet", pd.Series(0, index=sub_jc.index)).sum())
                    real_d_sum = int(sub_jc.get("Realisasi_Pecahan", pd.Series(0, index=sub_jc.index)).sum())
                    jml_item_belum_qc = int(
                        (~sub_jc["Status"].str.upper().isin(["QC_APPROVED", "PARTIAL_OUTBOUND", "IN_STAGING", "COMPLETED"])).sum()
                    )

            with st.container(border=True):
                if tgt_p_sum > 0 and real_p_sum >= tgt_p_sum and real_d_sum >= tgt_d_sum and df_app_c.empty:
                    badge_html = "<span style='background:#0284C7;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>🏁 SELESAI KELUAR (COMPLETED)</span>"
                elif not df_app_c.empty and jml_item_belum_qc == 0:
                    badge_html = "<span style='background:#10B981;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>✅ SIAP KELUAR (ALL QC APPROVED)</span>"
                elif not df_app_c.empty and jml_item_belum_qc > 0:
                    badge_html = f"<span style='background:#F59E0B;color:black;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>⚠️ PARSIAL ({jml_item_belum_qc} Item Menunggu QC)</span>"
                else:
                    badge_html = "<span style='background:#DC2626;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>🔒 MENUNGGU APPROVAL RQC</span>"

                st.markdown(
                    f"<div style='display:flex;justify-content:space-between;align-items:center;'>"
                    f"<span style='font-size:17px;font-weight:bold;'>🏢 {core.escape_html(cust_name)}</span>"
                    f"{badge_html}</div>",
                    unsafe_allow_html=True
                )

                info_target = (
                    f"🎯 Target PPIC: **{tgt_p_sum}P" + (f"+{tgt_d_sum}" if tgt_d_sum > 0 else "") + "**  |  "
                    if (tgt_p_sum > 0 or tgt_d_sum > 0)
                    else ""
                )
                info_keluar = (
                    f"🏁 Sudah Keluar: **{real_p_sum}P" + (f"+{real_d_sum}" if real_d_sum > 0 else "") + "**  |  "
                    if (real_p_sum > 0 or real_d_sum > 0)
                    else ""
                )
                pec_info = f" + {tot_siap_d} Pecahan" if tot_siap_d > 0 else ""
                st.caption(
                    f"{info_target}{info_keluar}"
                    f"📦 Siap Keluar (Sesuai Permintaan): **{tot_siap_p} Palet{pec_info}** ({jml_lot_unik} Lot Approved)"
                )

                if st.button(
                    "🚚 BUKA DAFTAR PENGELUARAN ➔" if not df_app_c.empty else "🔍 LIHAT STATUS JADWAL & QC",
                    type="primary" if not df_app_c.empty else "secondary",
                    use_container_width=True,
                    key=f"btn_cust_outb_{idx_c}"
                ):
                    st.session_state.out_jadwal_pilih = pilih_jadwal
                    st.session_state.out_customer_pilih = cust_name
                    pindah_slide(2)
                    st.rerun()

# ==========================================================
# ALUR INBOUND BONGKARAN (SLIDE 2 - 7)
# ==========================================================
elif is_bongkaran_mode:
    if st.session_state.slide in (2, 3, 4):
        render_pemilihan_produk(
            df_master,
            allow_back_to_slide1=True,
            back_label="🔙 KEMBALI KE JADWAL PENGIRIMAN",
        )
    elif st.session_state.slide in (5, 6, 7):
        render_alur_inbound_terpadu(
            prefix_app=PREFIX_APP,
            judul_inbound="Inbound Bongkaran (Plant Lain)",
            default_sisi_masuk="BELAKANG",
            jenis_log="INBOUND BONGKARAN (Remote)",
            judul_tele="INBOUND BONGKARAN - RACK NAVIGATOR",
            mode_undo_label="INBOUND BONGKARAN",
            reset_keys=RESET_KEYS_ALL,
            max_items=2,
        )

# ==========================================================
# SLIDE 2: DAFTAR LOKASI APPROVED RQC & KONFIRMASI OUTBOUND KELUAR
# ==========================================================
elif st.session_state.slide == 2:
    jk_aktif = st.session_state.out_jadwal_pilih
    cust_aktif = st.session_state.out_customer_pilih

    if st.button("🔙 GANTI CUSTOMER / JADWAL"):
        pindah_slide(1)
        st.rerun()

    st.markdown("### 🚚 2. Konfirmasi Pengeluaran Barang (Outbound Keluar)")
    st.info(f"📅 **Jadwal Kirim:** `{jk_aktif}`  \n🏢 **Target Penerima:** **{cust_aktif}**")

    target_map = get_sisa_target_customer_map(df_jadwal_ppic, jk_aktif, cust_aktif)
    df_approved = scan_stok_approved_untuk_outbound(semua_data, df_jadwal_ppic, jk_aktif, cust_aktif)

    # Ringkasan Status Target PPIC vs Approved RQC vs Realisasi Keluar
    df_j_detail = pd.DataFrame()
    if not df_jadwal_ppic.empty and "Jadwal Kirim" in df_jadwal_ppic.columns and "Target Penerima" in df_jadwal_ppic.columns:
        df_j_detail = df_jadwal_ppic[
            (df_jadwal_ppic["Jadwal Kirim"] == jk_aktif) &
            (df_jadwal_ppic["Target Penerima"] == cust_aktif) &
            (~df_jadwal_ppic.get("Status", pd.Series("", index=df_jadwal_ppic.index)).str.upper().isin(["CANCELLED", "BATAL"]))
        ].copy()

    if not df_j_detail.empty:
        belum_qc_list = []
        with st.expander("📋 Rincian Target Jadwal PPIC & Whitelist Lot RQC", expanded=df_approved.empty):
            for _, rjd in df_j_detail.iterrows():
                nm_j = core.clean_str(rjd.get("Nama Produk", "-"))
                pn_j = core.clean_str(rjd.get("Part Number", "-")).upper()
                sat_j = core.get_satuan_kemasan(pn_j)
                qp_j = safe_int(rjd.get("Qty_Pallet"), 0)
                qd_j = safe_int(rjd.get("Qty_Pecahan"), 0)
                rp_j = safe_int(rjd.get("Realisasi_Pallet"), 0)
                rd_j = safe_int(rjd.get("Realisasi_Pecahan"), 0)
                st_j = core.clean_str(rjd.get("Status", "PLOTTED"))

                app_lots_j = [
                    core.clean_str(x.get("lot_number"))
                    for x in parse_json_list(rjd.get("approved_lots"))
                    if core.clean_str(x.get("lot_number"))
                ]
                lots_j_str = ", ".join(dict.fromkeys(app_lots_j)) if app_lots_j else "-"

                app_sub = df_approved[df_approved["Part Number"] == pn_j] if not df_approved.empty else pd.DataFrame()
                ap_pool = int(app_sub["Pallet"].sum()) if not app_sub.empty else 0
                ad_pool = int(app_sub["Dus"].sum()) if not app_sub.empty else 0

                pec_t = f"+{qd_j}{sat_j}" if qd_j > 0 else ""
                pec_a = f"+{ad_pool}{sat_j}" if ad_pool > 0 else ""
                pec_r = f"+{rd_j}{sat_j}" if rd_j > 0 else ""

                st.markdown(
                    f"- **{nm_j}** (`{pn_j}`): Permintaan **{qp_j}P{pec_t}** | "
                    f"Sudah Keluar: **{rp_j}P{pec_r}** | "
                    f"Lot Approved RQC: `{lots_j_str}` *(Stok Rak: {ap_pool}P{pec_a})* — Status: `{st_j}`"
                )
                if st_j.upper() not in ["COMPLETED", "IN_STAGING", "QC_APPROVED", "PARTIAL_OUTBOUND"]:
                    belum_qc_list.append(f"{nm_j} (`{pn_j}`) — Status `{st_j}`")

        if belum_qc_list:
            st.warning(
                "⏳ **Item berikut belum penuh di-Approve oleh PIC RQC (tunggu rilis QC sebelum dikeluarkan):**\n\n"
                + "\n".join(f"- {b_it}" for b_it in belum_qc_list)
            )

    if df_approved.empty:
        st.error("🚫 Belum ada palet berstatus **APPROVED RQC** yang siap dikeluarkan untuk customer ini.")
    else:
        st.caption(
            "📋 *Urutan Strict FIFO. Jika fisik di rak **Tidak Aktual** (kurang/lebih), hilangkan centang **Stok Aktual** "
            "dan isi stok sebenarnya—sistem otomatis mengalihkan kekurangan ke rak/lot Approved QC berikutnya atau "
            "mengurangi kebutuhan lot berikutnya.*"
        )

        saved_items_map = {}
        if (draft_out
                and draft_out.get("jadwal_kirim") == jk_aktif
                and draft_out.get("target_penerima") == cust_aktif):
            saved_items_map = draft_out.get("items_state", {})

        allocated_rows, shortage_alerts = hitung_alokasi_aktual_cascade(
            df_approved=df_approved,
            target_map=target_map,
            saved_items_map=saved_items_map,
            jk_aktif=jk_aktif,
            cust_aktif=cust_aktif
        )

        for alert_msg in shortage_alerts:
            st.error(alert_msg)

        daftar_eksekusi = []
        selisih_opname_list = []
        draft_items_to_save = {}
        missing_note_locs = []

        for idx, r in enumerate(allocated_rows):
            loc_str = r['Lokasi']
            pn_now = r['Part Number']
            nama_now = r['Nama Produk']
            lot_now = r['Lot Number']
            satuan = r['Satuan']
            sys_p = int(r['sys_p'])
            sys_d = int(r['sys_d'])
            avail_p = int(r['avail_p'])
            avail_d = int(r['avail_d'])
            cap_p = int(r['cap_p'])
            cap_d = int(r['cap_d'])
            akses_str = r['AksesPintu']
            qc_pic = core.clean_str(r.get('QC_PIC', ''))
            qc_syarat = core.clean_str(r.get('QC_Catatan', ''))
            app_raw = core.clean_str(r.get('Approval_QC_Raw', 'RELEASED QC'))
            match_mode = core.clean_str(r.get('Match_Mode')) or "VENN_POOL"
            row_uid = r['row_uid']
            is_aktual_now = bool(r['is_aktual'])

            tinfo_now = target_map.get(pn_now, {})
            sisa_tgt_p_now = tinfo_now.get("Sisa_P", avail_p)
            sisa_tgt_d_now = tinfo_now.get("Sisa_D", avail_d)

            with st.container(border=True):
                c_top1, c_top2, c_top3 = st.columns([2.5, 1.15, 1.15])
                with c_top1:
                    st.markdown(
                        f"<div style='font-size:18px;font-weight:bold;'>#{idx+1}  📍 RAK {loc_str}  |  🏷️ <code>{lot_now}</code></div>",
                        unsafe_allow_html=True
                    )
                with c_top2:
                    ikut_turun = st.checkbox(
                        "✅ Ambil",
                        value=bool(r['checked']),
                        key=f"chk_take_{jk_aktif}_{cust_aktif}_{row_uid}"
                    )
                with c_top3:
                    is_aktual_chk = st.checkbox(
                        "Stok Aktual",
                        value=is_aktual_now,
                        key=f"akt_loc_{jk_aktif}_{cust_aktif}_{row_uid}"
                    )

                st.markdown(f"📦 {core.format_nama_warna_bold(nama_now)} (`{pn_now}`)", unsafe_allow_html=True)

                if qc_pic:
                    st.markdown(
                        f"<span style='background:#059669;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>"
                        f"🛡️ Approved RQC: {core.escape_html(qc_pic)}</span>",
                        unsafe_allow_html=True
                    )
                if qc_syarat:
                    st.warning(f"📋 **Syarat Khusus RQC:** {qc_syarat}")

                akses_color = "#10B981" if "DEPAN" in akses_str else "#F59E0B"
                cap_info_str = (
                    f"  |  🎯 **Total Target:** **{sisa_tgt_p_now}P"
                    + (f"+{sisa_tgt_d_now}{satuan}" if sisa_tgt_d_now > 0 else "")
                    + "**"
                    if pn_now in target_map
                    else ""
                )
                st.markdown(
                    f"🚪 **Akses:** <span style='color:{akses_color};font-weight:bold;'>{akses_str}</span>  |  "
                    f"📊 **Catatan Sistem:** **{sys_p} Palet**" + (f" + **{sys_d} {satuan}**" if sys_d > 0 else "")
                    + cap_info_str,
                    unsafe_allow_html=True
                )
                if r.get('Catatan'):
                    st.caption(f"🔖 Catatan Rak: {r['Catatan']}")

                # Panel Input Stok Fisik Aktual jika operator menandai Tidak Aktual
                cat_selisih_val = ""
                if not is_aktual_chk:
                    st.warning(
                        f"⚠️ **Stok Tidak Aktual di Rak {loc_str} (Lot `{lot_now}`):** "
                        f"Isi stok fisik sebenarnya. Jika kurang, kekurangannya otomatis ditarik dari rak/lot Approved QC berikutnya."
                    )
                    ca1, ca2 = st.columns(2)
                    with ca1:
                        in_act_p = st.number_input(
                            "Stok Fisik Aktual (Palet Utuh)",
                            min_value=0,
                            max_value=max(sys_p + 10, 50),
                            value=avail_p,
                            step=1,
                            key=f"act_p_{jk_aktif}_{cust_aktif}_{row_uid}"
                        )
                    with ca2:
                        in_act_d = st.number_input(
                            f"Stok Fisik Aktual ({satuan})",
                            min_value=0,
                            max_value=max(sys_d + 50, 200),
                            value=avail_d,
                            step=1,
                            key=f"act_d_{jk_aktif}_{cust_aktif}_{row_uid}"
                        )
                    cat_selisih_val = st.text_input(
                        f"Keterangan Selisih Fisik Rak {loc_str}:",
                        value=r.get('cat_selisih', ''),
                        placeholder="Cth: Fisik di rak kurang 1 palet / lebih 1 palet",
                        key=f"note_loc_{jk_aktif}_{cust_aktif}_{row_uid}"
                    ).strip()
                    if not cat_selisih_val:
                        missing_note_locs.append(f"Rak **{loc_str}** (Lot `{lot_now}`)")
                else:
                    in_act_p = sys_p
                    in_act_d = sys_d

                # Hitung selisih antara catatan sistem vs fisik aktual
                kurang_p = max(0, sys_p - in_act_p) if not is_aktual_chk else 0
                kurang_d = max(0, sys_d - in_act_d) if not is_aktual_chk else 0
                lebih_p = max(0, in_act_p - sys_p) if not is_aktual_chk else 0
                lebih_d = max(0, in_act_d - sys_d) if not is_aktual_chk else 0

                if not is_aktual_chk and (kurang_p > 0 or kurang_d > 0 or lebih_p > 0 or lebih_d > 0):
                    selisih_opname_list.append({
                        "Kolom": r["Kolom"],
                        "Baris": int(r["Baris"]),
                        "Lokasi": loc_str,
                        "Part Number": pn_now,
                        "Nama Produk": nama_now,
                        "Lot Number": lot_now,
                        "Satuan": satuan,
                        "Match_Mode": match_mode,
                        "Sys_P": sys_p,
                        "Sys_D": sys_d,
                        "Akt_P": int(in_act_p),
                        "Akt_D": int(in_act_d),
                        "Kurang_P": int(kurang_p),
                        "Kurang_D": int(kurang_d),
                        "Lebih_P": int(lebih_p),
                        "Lebih_D": int(lebih_d),
                        "Catatan_Aktual": cat_selisih_val,
                    })

                c_q1, c_q2 = st.columns(2)
                with c_q1:
                    init_tp = min(int(r['take_p']), cap_p) if ikut_turun else 0
                    val_tp = st.number_input(
                        "Palet Utuh Keluar",
                        min_value=0,
                        max_value=cap_p,
                        value=init_tp,
                        step=1,
                        disabled=not ikut_turun or cap_p == 0,
                        key=f"tp_{jk_aktif}_{cust_aktif}_{row_uid}"
                    )
                with c_q2:
                    init_td = min(int(r['take_d']), cap_d) if ikut_turun else 0
                    val_td = st.number_input(
                        f"Pecahan Keluar ({satuan})",
                        min_value=0,
                        max_value=cap_d,
                        value=init_td,
                        step=1,
                        disabled=not ikut_turun or cap_d == 0,
                        key=f"td_{jk_aktif}_{cust_aktif}_{row_uid}"
                    )

                draft_items_to_save[row_uid] = {
                    "checked": bool(ikut_turun),
                    "turun_p": int(val_tp),
                    "turun_d": int(val_td),
                    "is_aktual": bool(is_aktual_chk),
                    "aktual_p": int(in_act_p),
                    "aktual_d": int(in_act_d),
                    "catatan_aktual": cat_selisih_val,
                }

                if ikut_turun and (val_tp > 0 or val_td > 0):
                    daftar_eksekusi.append({
                        'Kolom': r['Kolom'],
                        'Baris': int(r['Baris']),
                        'Lokasi': loc_str,
                        'Part Number': pn_now,
                        'Nama Produk': nama_now,
                        'Lot Number': lot_now,
                        'Satuan': satuan,
                        'AksesPintu': akses_str,
                        'Approval_QC_Raw': app_raw,
                        'QC_PIC': qc_pic,
                        'QC_Syarat': qc_syarat,
                        'Match_Mode': match_mode,
                        'Plot_P': sys_p,
                        'Plot_D': sys_d,
                        'Aktual_P': int(in_act_p),
                        'Aktual_D': int(in_act_d),
                        'Turun_P': int(val_tp),
                        'Turun_D': int(val_td),
                        'Stok_Aktual': bool(is_aktual_chk),
                        'Catatan_Aktual': cat_selisih_val,
                    })

        # Validasi Hard Cap Lintas Lot per Part Number
        over_cap_errors = []
        picked_by_pn = {}
        for x_ek in daftar_eksekusi:
            pn_e = x_ek['Part Number']
            if pn_e not in picked_by_pn:
                picked_by_pn[pn_e] = {"p": 0, "d": 0}
            picked_by_pn[pn_e]["p"] += x_ek['Turun_P']
            picked_by_pn[pn_e]["d"] += x_ek['Turun_D']

        for pn_e, tot_e in picked_by_pn.items():
            if pn_e in target_map:
                ti = target_map[pn_e]
                if tot_e["p"] > ti["Sisa_P"]:
                    over_cap_errors.append(
                        f"**{ti['Nama Produk']} (`{pn_e}`)**: dipilih **{tot_e['p']} Palet**, "
                        f"maksimal sesuai permintaan customer adalah **{ti['Sisa_P']} Palet**."
                    )
                if tot_e["d"] > ti["Sisa_D"]:
                    over_cap_errors.append(
                        f"**{ti['Nama Produk']} (`{pn_e}`)**: dipilih **{tot_e['d']} {ti['Satuan']}**, "
                        f"maksimal sesuai permintaan customer adalah **{ti['Sisa_D']} {ti['Satuan']}**."
                    )

        draft_sig = f"{jk_aktif}|{cust_aktif}|{draft_items_to_save}"
        if st.session_state.get("_last_out_draft_sig") != draft_sig:
            core.simpan_draft_outbound(PREFIX_APP, st.session_state.operator, {
                "jadwal_kirim": jk_aktif,
                "target_penerima": cust_aktif,
                "items_state": draft_items_to_save,
            })
            st.session_state["_last_out_draft_sig"] = draft_sig

        st.divider()
        catatan_muat = st.text_input(
            "📝 Catatan Pengiriman / No. Polisi Truk (Opsional):",
            placeholder="Cth: Truk B 9123 KLA / Sopir Pak Hendra",
            key="cat_outbound_staging"
        )

        tot_turun_p = sum(x['Turun_P'] for x in daftar_eksekusi)
        tot_turun_d = sum(x['Turun_D'] for x in daftar_eksekusi)
        jml_loc_tidak_aktual = len(selisih_opname_list)

        if over_cap_errors:
            st.error(
                "🚫 **Total pilihan melebihi batas permintaan customer (Hard Cap):**\n\n"
                + "\n".join(f"- {err_c}" for err_c in over_cap_errors)
            )
        elif missing_note_locs:
            st.warning(
                "⚠️ **Isi Keterangan Selisih Fisik terlebih dahulu pada lokasi Tidak Aktual berikut:**\n\n"
                + "\n".join(f"- {m_loc}" for m_loc in missing_note_locs)
            )
        elif not daftar_eksekusi and not selisih_opname_list:
            st.warning("⚠️ Centang minimal 1 lokasi dengan kuantitas > 0 untuk dikeluarkan.")
        else:
            status_akt_ringkas = (
                "✅ Seluruh lokasi terverifikasi **Stok Aktual**."
                if jml_loc_tidak_aktual == 0
                else f"⚠️ Terdapat **{jml_loc_tidak_aktual} lokasi** ditandai **Tidak Aktual** (selisih fisik otomatis disesuaikan & dilaporkan)."
            )
            st.success(
                f"📋 **Ringkasan Siap Keluar (Outbound):** **{tot_turun_p} Palet Utuh**"
                + (f" + **{tot_turun_d} Pecahan**" if tot_turun_d > 0 else "")
                + f" dari **{len(daftar_eksekusi)} lokasi rak**.  \n{status_akt_ringkas}"
            )

            if st.button("🚚 KONFIRMASI BARANG KELUAR (OUTBOUND)", type="primary", use_container_width=True):
                with st.spinner("Memotong stok rak & mencatat transaksi KELUAR..."):
                    try:
                        backup_kolom, ringkasan_eks = eksekusi_outbound_keluar_supabase(
                            daftar_eksekusi=daftar_eksekusi,
                            jk_aktif=jk_aktif,
                            cust_aktif=cust_aktif,
                            target_map=target_map,
                            selisih_opname_list=selisih_opname_list
                        )

                        backup_jadwal_rows = sinkronkan_realisasi_ke_jadwal_db(
                            jk_aktif=jk_aktif,
                            cust_aktif=cust_aktif,
                            ringkasan_eks=ringkasan_eks
                        )

                        backup_kolom = rapikan_label_qc_rak_pasca_outbound(
                            ringkasan_eks=ringkasan_eks + selisih_opname_list,
                            backup_kolom_acc=backup_kolom
                        )

                        tele_lines = []
                        for re_it in ringkasan_eks:
                            isi_pal, pcs_pec = get_konversi_pcs_item(re_it['Part Number'], re_it['Nama Produk'])
                            tot_pcs_it = (re_it['Turun_P'] * isi_pal) + (re_it['Turun_D'] * pcs_pec)
                            pec_s = f" + {re_it['Turun_D']} {re_it['Satuan']}" if re_it['Turun_D'] > 0 else ""
                            is_akt_it = bool(re_it.get('Stok_Aktual', True))
                            cat_akt_it = core.clean_str(re_it.get('Catatan_Aktual', ''))
                            qc_pic_it = core.clean_str(re_it.get('QC_PIC', ''))
                            qc_syarat_it = core.clean_str(re_it.get('QC_Syarat', ''))

                            tag_akt_tele = (
                                "✅ Aktual"
                                if is_akt_it
                                else f"⚠️ <b>TIDAK AKTUAL</b> (Sistem {re_it['Plot_P']}P → Aktual {re_it['Aktual_P']}P{f' | {core.escape_html(cat_akt_it)}' if cat_akt_it else ''})"
                            )
                            tag_u_tele = f" | 🛡️ <b>{core.escape_html(qc_pic_it)}</b>" if qc_pic_it else ""
                            tag_sy_tele = f" | 📋 <i>{core.escape_html(qc_syarat_it)}</i>" if qc_syarat_it else ""

                            ket_lg = (
                                f"Customer: {cust_aktif} ({jk_aktif}) | Op: {st.session_state.operator} | "
                                f"Keluar: {re_it['Turun_P']}P{pec_s} | "
                                f"Stok Fisik: {'AKTUAL' if is_akt_it else f'TIDAK AKTUAL (Sys {re_it[\"Plot_P\"]}P / Akt {re_it[\"Aktual_P\"]}P)'}"
                            )
                            if qc_pic_it:
                                ket_lg += f" | RQC: {qc_pic_it}"
                            if qc_syarat_it:
                                ket_lg += f" | Syarat QC: {qc_syarat_it}"
                            if cat_akt_it:
                                ket_lg += f" ({cat_akt_it})"
                            if catatan_muat.strip():
                                ket_lg += f" | Catatan: {catatan_muat.strip()}"

                            detail_sys = (
                                f"Jadwal {jk_aktif} | Fisik: {'AKTUAL' if is_akt_it else 'TIDAK AKTUAL'}"
                                + (f" | {catatan_muat.strip()}" if catatan_muat.strip() else "")
                            )

                            catat_log_outbound_supabase(
                                arus="KELUAR",
                                jenis="OUTBOUND PENGIRIMAN",
                                kolom=re_it['Kolom'],
                                baris=re_it['Baris'],
                                produk=re_it['Nama Produk'],
                                part_num=re_it['Part Number'],
                                no_lot=re_it['Lot Number'],
                                pallet_utuh=re_it['Turun_P'],
                                pecahan=re_it['Turun_D'],
                                total_pcs=tot_pcs_it,
                                tujuan_kategori=f"OUTBOUND: {cust_aktif}",
                                detail_sistem=detail_sys,
                                operator_name=st.session_state.operator,
                                keterangan=ket_lg
                            )

                            tele_lines.append(
                                f"• Rak <b>{re_it['Kolom']}-{re_it['Baris']}</b> | "
                                f"{core.escape_html(re_it['Nama Produk'])} (Lot <code>{core.escape_html(re_it['Lot Number'])}</code>): "
                                f"<b>{re_it['Turun_P']}P{pec_s}</b> [{tag_akt_tele}]{tag_u_tele}{tag_sy_tele}"
                            )

                        # Catat log KOREKSI untuk selisih opname fisik (kurang maupun lebih)
                        selisih_tele_lines = []
                        for s_op in selisih_opname_list:
                            isi_pal_s, pcs_pec_s = get_konversi_pcs_item(s_op['Part Number'], s_op['Nama Produk'])
                            if s_op['Kurang_P'] > 0 or s_op['Kurang_D'] > 0:
                                tot_pcs_k = (s_op['Kurang_P'] * isi_pal_s) + (s_op['Kurang_D'] * pcs_pec_s)
                                ket_k = (
                                    f"Selisih Kurang Outbound {cust_aktif} ({jk_aktif}) | "
                                    f"Sistem: {s_op['Sys_P']}P+{s_op['Sys_D']} → Aktual: {s_op['Akt_P']}P+{s_op['Akt_D']} | "
                                    f"Ket: {s_op['Catatan_Aktual']}"
                                )
                                catat_log_outbound_supabase(
                                    arus="KOREKSI",
                                    jenis="SELISIH OPNAME OUTBOUND - KURANG FISIK",
                                    kolom=s_op['Kolom'],
                                    baris=s_op['Baris'],
                                    produk=s_op['Nama Produk'],
                                    part_num=s_op['Part Number'],
                                    no_lot=s_op['Lot Number'],
                                    pallet_utuh=-s_op['Kurang_P'],
                                    pecahan=-s_op['Kurang_D'],
                                    total_pcs=-tot_pcs_k,
                                    tujuan_kategori="KOREKSI SELISIH OUTBOUND",
                                    detail_sistem=f"Jadwal {jk_aktif} | {cust_aktif}",
                                    operator_name=st.session_state.operator,
                                    keterangan=ket_k
                                )
                                selisih_tele_lines.append(
                                    f"• Rak <b>{s_op['Lokasi']}</b> | Lot <code>{core.escape_html(s_op['Lot Number'])}</code>: "
                                    f"<b>KURANG {s_op['Kurang_P']}P+{s_op['Kurang_D']}</b> (Sistem {s_op['Sys_P']}P → Aktual {s_op['Akt_P']}P) — <i>{core.escape_html(s_op['Catatan_Aktual'])}</i>"
                                )
                            if s_op['Lebih_P'] > 0 or s_op['Lebih_D'] > 0:
                                tot_pcs_l = (s_op['Lebih_P'] * isi_pal_s) + (s_op['Lebih_D'] * pcs_pec_s)
                                ket_l = (
                                    f"Selisih Lebih Outbound {cust_aktif} ({jk_aktif}) | "
                                    f"Sistem: {s_op['Sys_P']}P+{s_op['Sys_D']} → Aktual: {s_op['Akt_P']}P+{s_op['Akt_D']} | "
                                    f"Ket: {s_op['Catatan_Aktual']}"
                                )
                                catat_log_outbound_supabase(
                                    arus="KOREKSI",
                                    jenis="SELISIH OPNAME OUTBOUND - LEBIH FISIK",
                                    kolom=s_op['Kolom'],
                                    baris=s_op['Baris'],
                                    produk=s_op['Nama Produk'],
                                    part_num=s_op['Part Number'],
                                    no_lot=s_op['Lot Number'],
                                    pallet_utuh=s_op['Lebih_P'],
                                    pecahan=s_op['Lebih_D'],
                                    total_pcs=tot_pcs_l,
                                    tujuan_kategori="KOREKSI SELISIH OUTBOUND",
                                    detail_sistem=f"Jadwal {jk_aktif} | {cust_aktif}",
                                    operator_name=st.session_state.operator,
                                    keterangan=ket_l
                                )
                                selisih_tele_lines.append(
                                    f"• Rak <b>{s_op['Lokasi']}</b> | Lot <code>{core.escape_html(s_op['Lot Number'])}</code>: "
                                    f"<b>LEBIH +{s_op['Lebih_P']}P+{s_op['Lebih_D']}</b> (Sistem {s_op['Sys_P']}P → Aktual {s_op['Akt_P']}P) — <i>{core.escape_html(s_op['Catatan_Aktual'])}</i>"
                                )

                        pesan_tele = (
                            f"🚚 <b>OUTBOUND PENGIRIMAN (KELUAR) - RACK NAVIGATOR</b>\n"
                            f"━━━━━━━━━━━━━━━━━━\n"
                            f"📅 <b>Jadwal Kirim:</b> {core.escape_html(jk_aktif)}\n"
                            f"🏢 <b>Customer:</b> {core.escape_html(cust_aktif)}\n"
                            f"👤 <b>Operator Forklift:</b> {core.escape_html(st.session_state.operator)}\n"
                            f"📦 <b>Rincian Barang Keluar:</b>\n" + "\n".join(tele_lines) + "\n"
                        )
                        if selisih_tele_lines:
                            pesan_tele += (
                                f"\n⚠️ <b>Laporan Selisih Stok Fisik (Tidak Aktual):</b>\n"
                                + "\n".join(selisih_tele_lines) + "\n"
                            )
                        if catatan_muat.strip():
                            pesan_tele += f"📝 <b>Catatan:</b> <i>{core.escape_html(catatan_muat.strip())}</i>\n"
                        core.kirim_notif_telegram(pesan_tele)

                        core.hapus_draft_outbound(PREFIX_APP, st.session_state.operator)
                        st.session_state.outbound_draft = None
                        st.session_state.pop("_last_out_draft_sig", None)
                        if hasattr(core.get_all_racking_data, "clear"):
                            core.get_all_racking_data.clear()
                        st.cache_data.clear()

                        msg_sukses = (
                            f"Berhasil mencatat KELUAR {tot_turun_p}P"
                            + (f" + {tot_turun_d} Pecahan" if tot_turun_d > 0 else "")
                            + f" untuk {cust_aktif}."
                        )
                        st.session_state.ltout2_undo_payload = {
                            "msg": msg_sukses,
                            "backup_kolom": backup_kolom,
                            "backup_jadwal": backup_jadwal_rows,
                        }

                        st.session_state.out_last_summary = {
                            "jadwal_kirim": jk_aktif,
                            "target_penerima": cust_aktif,
                            "items": ringkasan_eks,
                            "selisih_items": selisih_opname_list,
                        }
                        st.toast(msg_sukses, icon="✅")
                        pindah_slide(3)
                        st.rerun()

                    except ValueError as err:
                        st.error(f"❌ Validasi Stok / Permintaan: {err}")
                    except Exception as err:
                        st.error(f"❌ Kesalahan Sistem: {err}")

# ==========================================================
# SLIDE 3: SELESAI & LAPOR SISA BUFFER / BATAL MUAT
# ==========================================================
elif st.session_state.slide == 3:
    last_sum = st.session_state.get("out_last_summary") or {}
    jk_done = last_sum.get("jadwal_kirim", "-")
    cust_done = last_sum.get("target_penerima", "-")
    items_done = last_sum.get("items", [])
    selisih_done = last_sum.get("selisih_items", [])

    st.success(f"✅ **Barang untuk `{cust_done}` (Jadwal `{jk_done}`) telah dicatat sebagai KELUAR dari stok gudang.**")

    if selisih_done:
        with st.container(border=True):
            st.warning("⚠️ **Catatan Verifikasi Stok Tidak Aktual:**")
            for x_na in selisih_done:
                ket_na = f" — *{x_na['Catatan_Aktual']}*" if x_na.get("Catatan_Aktual") else ""
                st.markdown(
                    f"- Rak **{x_na['Kolom']}-{x_na['Baris']}** | {x_na['Nama Produk']} | Lot `{x_na['Lot Number']}` "
                    f"(Sistem: {x_na['Sys_P']}P → Aktual: {x_na['Akt_P']}P){ket_na}"
                )

    with st.container(border=True):
        st.markdown("#### 🛡️ Lapor Sisa Buffer / Batal Muat ke Admin PPIC")
        st.caption(
            "Jika setelah muat ke truk selesai ternyata ada palet cadangan/buffer yang tidak jadi naik truk, "
            "laporkan di sini agar Admin PPIC mendapat notifikasi Telegram beserta rekomendasi rak masuk kembali."
        )

        if not items_done:
            st.info("Tidak ada daftar item dari transaksi terakhir.")
        else:
            opsi_buf_items = [
                f"{x['Nama Produk']} | Lot {x['Lot Number']} ({x['Part Number']})"
                for x in items_done
            ]
            pilih_buf_lbl = st.selectbox("Pilih Item & Lot yang Tersisa / Batal Muat:", options=opsi_buf_items)
            idx_buf = opsi_buf_items.index(pilih_buf_lbl)
            it_buf = items_done[idx_buf]
            satuan_buf = it_buf['Satuan']

            c_b1, c_b2 = st.columns(2)
            with c_b1:
                sisa_buf_p = st.number_input("Sisa Palet Utuh:", min_value=0, value=1, step=1, key="buf_sisa_p")
            with c_b2:
                sisa_buf_d = st.number_input(f"Sisa Pecahan ({satuan_buf}):", min_value=0, value=0, step=1, key="buf_sisa_d")

            ket_buf = st.text_input(
                "Keterangan Tambahan (Opsional):",
                placeholder="Cth: Muatan truk penuh, sisa 1 palet masuk kembali ke rak",
                key="buf_ket_input"
            )

            if st.button("📲 KIRIM LAPORAN SISA BUFFER KE TELEGRAM PPIC", type="primary", use_container_width=True):
                if sisa_buf_p == 0 and sisa_buf_d == 0:
                    st.warning("⚠️ Isi minimal 1 palet atau pecahan yang tersisa.")
                else:
                    with st.spinner("Mencari rekomendasi rak kembalinya & mengirim laporan..."):
                        fresh_data = core.get_all_racking_data() or []
                        saran_rak_str = "-"
                        fn_kand = getattr(core, "hitung_kandidat_rak_inbound", None)
                        if callable(fn_kand):
                            df_rek_kembali = fn_kand(
                                fresh_data,
                                it_buf['Nama Produk'],
                                it_buf['Part Number'],
                                sisi_masuk="DEPAN",
                                target_lot=it_buf['Lot Number']
                            )
                            if df_rek_kembali is not None and not df_rek_kembali.empty:
                                top_raks = [
                                    f"{rk['Loc']} ({rk['Status']})"
                                    for _, rk in df_rek_kembali.head(3).iterrows()
                                ]
                                saran_rak_str = ", ".join(top_raks)

                        pec_b_str = f" + {sisa_buf_d} {satuan_buf}" if sisa_buf_d > 0 else ""
                        pesan_buf = (
                            f"🛡️ <b>LAPORAN SISA BUFFER / BATAL MUAT - RACK NAVIGATOR</b>\n"
                            f"━━━━━━━━━━━━━━━━━━\n"
                            f"🏢 <b>Ex Customer:</b> {core.escape_html(cust_done)} ({core.escape_html(jk_done)})\n"
                            f"📦 <b>Item:</b> {core.escape_html(it_buf['Nama Produk'])}\n"
                            f"🏷️ <b>Lot:</b> <code>{core.escape_html(it_buf['Lot Number'])}</code>\n"
                            f"📊 <b>Sisa Buffer:</b> <b>{sisa_buf_p} Palet{pec_b_str}</b>\n"
                            f"📍 <b>Saran Rak Masuk Kembali (Depan):</b> {core.escape_html(saran_rak_str)}\n"
                            f"👤 <b>Pelapor:</b> {core.escape_html(st.session_state.operator)}\n"
                        )
                        if ket_buf.strip():
                            pesan_buf += f"📝 <b>Catatan:</b> <i>{core.escape_html(ket_buf.strip())}</i>\n"

                        core.kirim_notif_telegram(pesan_buf)
                        st.success(f"📲 Laporan sisa buffer terkirim ke Telegram PPIC! (Saran rak: **{saran_rak_str}**)")

    st.write("")
    if st.button("🏠 KEMBALI KE DAFTAR JADWAL PENGIRIMAN", use_container_width=True):
        st.session_state.out_last_summary = None
        pindah_slide(1)
        st.rerun()
