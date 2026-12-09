# RQC_2.py
import copy
import json
import math
import re
from datetime import datetime, timezone
import pandas as pd
import streamlit as st
from supabase import Client, create_client
import wms_core as core

st.set_page_config(
    page_title="Release & Approval QC (RQC) - Rack Navigator",
    layout="centered",
    initial_sidebar_state="collapsed"
)
core.inject_custom_css(
    accent_color="#10B981",
    accent_border="#059669",
    accent_bg_rgba="rgba(16, 185, 129, 0.12)"
)

PREFIX_APP = "RQC"
CONTINGENCY_RATIO = 1.5
OPERATOR_RQC = ["RQC-1", "RQC-2", "RQC-3", "Supervisor QC"]
TBL_STOK_RAK = "uji_coba_rak"
TBL_JADWAL_PENGIRIMAN = "jadwal_pengiriman"
TBL_LOG_MUTASI = "log_mutasi_rak"
KOLOM_RACKING_AG = ["A", "B", "C", "D", "E", "F", "G"]

df_master = core.load_master_data()

DEFAULT_STATE = {
    'slide': 0,
    'operator': None,
    'rqc_jadwal_pilih': None,
    'rqc_customer_pilih': None,
    'rqc_last_summary': None,
    'rqc_undo_payload': None,
}
for k, v in DEFAULT_STATE.items():
    if k not in st.session_state:
        st.session_state[k] = copy.deepcopy(v)

RESET_KEYS_ALL = [
    'rqc_jadwal_pilih',
    'rqc_customer_pilih',
    'rqc_last_summary',
    'rqc_undo_payload',
    f'_login_selected_user_{PREFIX_APP}',
]


@st.cache_resource
def init_supabase_rqc() -> Client:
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


supabase = init_supabase_rqc()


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


def hitung_kontinjensi_lot_150(sisa_p: int, sisa_d: int, sisa_pcs: int = 0) -> dict:
    """
    Menghitung kebutuhan kontinjensi lot sebesar 150% dari sisa kebutuhan
    agar pool lot yang di-approve RQC memiliki cadangan 50% (total 150%)
    untuk mengantisipasi selisih fisik rak atau sisa buffer/batal muat.
    """
    sp = max(0, safe_int(sisa_p, 0))
    sd = max(0, safe_int(sisa_d, 0))
    spcs = max(0, safe_int(sisa_pcs, 0))
    return {
        "contig_p": int(math.ceil(sp * CONTINGENCY_RATIO)) if sp > 0 else 0,
        "contig_d": int(math.ceil(sd * CONTINGENCY_RATIO)) if sd > 0 else 0,
        "contig_pcs": int(math.ceil(spcs * CONTINGENCY_RATIO)) if spcs > 0 else 0,
    }


def catat_log_rqc_supabase(
    kolom: str,
    baris: int,
    produk: str,
    part_num: str,
    no_lot: str,
    tujuan_kategori: str,
    detail_sistem: str,
    operator_name: str,
    keterangan: str
):
    bar_int = safe_int(baris, 0)
    kol_clean = core.clean_str(kolom).upper()
    lok_str = f"{kol_clean}-{bar_int}" if bar_int > 0 else kol_clean
    row_insert = {
        "waktu_transaksi": datetime.now(timezone.utc).isoformat(),
        "arus": "APPROVAL_QC",
        "jenis_transaksi": "RELEASE & APPROVAL LOT RQC",
        "lokasi_rak": lok_str,
        "kolom": kol_clean,
        "baris": bar_int,
        "part_number": core.clean_str(part_num).upper(),
        "nama_produk": core.clean_str(produk),
        "lot_number": core.clean_str(no_lot) or "-",
        "mutasi_pallet": 0,
        "mutasi_pecahan": 0,
        "mutasi_eceran": 0,
        "total_pcs": 0,
        "tujuan_kategori": core.clean_str(tujuan_kategori),
        "detail_sistem": core.clean_str(detail_sistem),
        "operator": core.clean_str(operator_name) or "PIC RQC",
        "keterangan": core.clean_str(keterangan),
    }
    try:
        supabase.table(TBL_LOG_MUTASI).insert(row_insert).execute()
    except Exception:
        pass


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


def load_kolom_supabase(kolom_id: str) -> list:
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
    return semua


def save_kolom_supabase(kolom_id: str, records_list: list):
    kol = core.clean_str(kolom_id).upper()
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


def ringkas_target_customer_rqc(df_jadwal_ppic: pd.DataFrame, jk_target: str, cust_target: str) -> dict:
    """
    Menyusun ringkasan kebutuhan PPIC, sisa kebutuhan, target kontinjensi lot 150%,
    serta daftar lot yang sudah di-approve / di-skip per Part Number.
    """
    res_map = {}
    if df_jadwal_ppic.empty:
        return res_map

    sub = df_jadwal_ppic[
        (df_jadwal_ppic["Jadwal Kirim"] == core.clean_str(jk_target)) &
        (df_jadwal_ppic["Target Penerima"] == core.clean_str(cust_target)) &
        (~df_jadwal_ppic.get("Status", pd.Series("", index=df_jadwal_ppic.index)).str.upper().isin(
            ["CANCELLED", "BATAL", "COMPLETED", "IN_STAGING"]
        ))
    ].copy()

    if sub.empty:
        return res_map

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
        contig = hitung_kontinjensi_lot_150(sisa_p, sisa_d, sisa_pcs)

        approved_lots = []
        skipped_lots = []
        row_ids = []
        for _, r in grp.iterrows():
            if "id" in r and pd.notna(r["id"]):
                row_ids.append(r["id"])
            for ent in parse_json_list(r.get("approved_lots")):
                lt = core.clean_str(ent.get("lot_number"))
                if lt and lt not in approved_lots:
                    approved_lots.append(lt)
            for ent in parse_json_list(r.get("skipped_lots")):
                lt = core.clean_str(ent.get("lot_number"))
                if lt and lt not in skipped_lots:
                    skipped_lots.append(lt)

        res_map[pn_u] = {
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
            "Contig_150_P": contig["contig_p"],
            "Contig_150_D": contig["contig_d"],
            "Contig_150_Pcs": contig["contig_pcs"],
            "Approved_Lots": approved_lots,
            "Skipped_Lots": skipped_lots,
            "Row_IDs": row_ids,
        }

    return res_map


def scan_kandidat_lot_fifo(semua_data: list, target_map: dict) -> pd.DataFrame:
    """
    Memindai stok bebas (belum di-plot) di uji_coba_rak (Kolom A-G) untuk Part Number
    yang ada pada jadwal customer, diurutkan secara Strict FIFO berdasarkan tanggal lot.
    """
    if not semua_data or not target_map:
        return pd.DataFrame()

    df_raw = pd.DataFrame(semua_data)
    for c in ["Kolom", "Part Number", "Nama Produk", "Lot Number", "Keterangan", "Catatan", "Approval QC", "Jadwal Kirim", "Target Penerima"]:
        df_raw[c] = df_raw[c].apply(core.clean_str) if c in df_raw.columns else ""
    df_raw["Kolom"] = df_raw["Kolom"].str.upper()
    df_raw["Part Number"] = df_raw["Part Number"].str.upper()
    df_raw["Baris"] = pd.to_numeric(df_raw["Baris"], errors="coerce").fillna(0).astype(int)
    df_raw["Pallet Ke"] = pd.to_numeric(df_raw["Pallet Ke"], errors="coerce").fillna(0).astype(int)

    pn_target_set = set(target_map.keys())
    df_sub = df_raw[
        (df_raw["Kolom"].isin(KOLOM_RACKING_AG)) &
        (df_raw["Part Number"].isin(pn_target_set)) &
        (df_raw["Jadwal Kirim"] == "") &
        (df_raw["Target Penerima"] == "")
    ].copy()
    if df_sub.empty:
        return pd.DataFrame()

    rows_lot = []
    for (pn, lot), grp in df_sub.groupby(["Part Number", "Lot Number"], dropna=False):
        lot_clean = core.clean_str(lot) or "-"
        u, d_val, e_val = 0, 0, 0
        locs = set()
        for _, r in grp.iterrows():
            du, dd, de = parse_keterangan_stok(r.get("Keterangan", ""))
            u += du
            d_val += dd
            e_val += de
            locs.add(f"{r['Kolom']}-{int(r['Baris'])}")

        if u == 0 and d_val == 0 and e_val == 0:
            continue

        tinfo = target_map.get(pn, {})
        isi_pal, pcs_pec = get_konversi_pcs_item(pn, tinfo.get("Nama Produk", ""))
        avail_pcs = (u * isi_pal) + (d_val * pcs_pec) + e_val if isi_pal > 0 else 0

        rows_lot.append({
            "Part Number": pn,
            "Nama Produk": tinfo.get("Nama Produk") or core.clean_str(grp["Nama Produk"].iloc[0]) or pn,
            "Satuan": tinfo.get("Satuan") or core.get_satuan_kemasan(pn),
            "Lot Number": lot_clean,
            "Tgl_Sort": parse_lot_date_fifo(lot_clean),
            "Avail_P": int(u),
            "Avail_D": int(d_val),
            "Avail_E": int(e_val),
            "Avail_Pcs": int(avail_pcs),
            "Lokasi_List": sorted(locs),
            "Sudah_Approved": lot_clean in set(tinfo.get("Approved_Lots", [])),
            "Sudah_Skipped": lot_clean in set(tinfo.get("Skipped_Lots", [])),
        })

    if not rows_lot:
        return pd.DataFrame()

    df_lot = pd.DataFrame(rows_lot).sort_values(
        by=["Part Number", "Tgl_Sort", "Lot Number"],
        ascending=[True, True, True]
    ).reset_index(drop=True)
    return df_lot


def terapkan_approval_lot_rqc(
    jk_aktif: str,
    cust_aktif: str,
    target_map: dict,
    approved_lot_map: dict,
    skipped_lot_map: dict,
    catatan_rqc: str,
    pic_rqc: str
) -> tuple:
    """
    Menyimpan whitelist lot yang di-approve (dengan cakupan 150% lot contingency)
    ke jadwal_pengiriman.approved_lots dan menandai label RELEASED QC pada stok rak
    untuk lot terkait, sambil mengembalikan snapshot backup untuk Undo.
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    backup_jadwal = []
    backup_kolom = {}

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

    for rj in rows_j:
        j_id = rj.get("id")
        if j_id is None:
            continue
        pn_r = core.clean_str(rj.get("part_number")).upper()
        if pn_r not in target_map:
            continue

        backup_jadwal.append(copy.deepcopy(rj))
        tinfo = target_map[pn_r]

        chosen_lots = approved_lot_map.get(pn_r, [])
        skipped_lots = skipped_lot_map.get(pn_r, [])

        app_entries = [
            {
                "lot_number": lt,
                "pic": pic_rqc,
                "waktu": now_iso,
                "contingency_ratio": CONTINGENCY_RATIO,
                "contig_150_p": tinfo["Contig_150_P"],
                "contig_150_d": tinfo["Contig_150_D"],
                "catatan": catatan_rqc.strip(),
            }
            for lt in chosen_lots
        ]
        skip_entries = [
            {
                "lot_number": lt,
                "pic": pic_rqc,
                "waktu": now_iso,
                "catatan": catatan_rqc.strip(),
            }
            for lt in skipped_lots
        ]

        st_lama = core.clean_str(rj.get("status")).upper()
        if st_lama not in ["PARTIAL_OUTBOUND", "COMPLETED", "IN_STAGING"]:
            st_baru = "QC_APPROVED" if chosen_lots else core.clean_str(rj.get("status")) or "PLOTTED"
        else:
            st_baru = core.clean_str(rj.get("status"))

        cat_lama = core.clean_str(rj.get("catatan"))
        info_c150 = f"C150:{tinfo['Contig_150_P']}P+{tinfo['Contig_150_D']}"
        cat_gab = " | ".join([x for x in [cat_lama, info_c150, catatan_rqc.strip()] if x])

        supabase.table(TBL_JADWAL_PENGIRIMAN).update({
            "approved_lots": app_entries,
            "skipped_lots": skip_entries,
            "status": st_baru,
            "catatan": cat_gab,
            "updated_at": now_iso,
        }).eq("id", j_id).execute()

    # Sinkronisasi label RELEASED QC pada stok rak Kolom A-G per lot yang di-approve
    all_approved_pairs = set()
    for pn_k, lots_k in approved_lot_map.items():
        for lt_k in lots_k:
            all_approved_pairs.add((pn_k, lt_k))

    if all_approved_pairs:
        df_j_all = muat_df_jadwal_pengiriman()
        df_j_aktif = (
            df_j_all[
                ~df_j_all.get("Status", pd.Series("", index=df_j_all.index)).str.upper().isin(
                    ["CANCELLED", "BATAL", "COMPLETED", "IN_STAGING"]
                )
            ].copy()
            if not df_j_all.empty
            else pd.DataFrame()
        )

        for kol in KOLOM_RACKING_AG:
            arr = load_kolom_supabase(kol)
            if not arr:
                continue
            backup_kolom[kol] = copy.deepcopy(arr)
            changed = False
            for slot in arr:
                pn_s = core.clean_str(slot.get("Part Number")).upper()
                lt_s = core.clean_str(slot.get("Lot Number")) or "-"
                if (pn_s, lt_s) not in all_approved_pairs:
                    continue
                if core.clean_str(slot.get("Jadwal Kirim")) == "" and core.clean_str(slot.get("Target Penerima")) == "":
                    tags = []
                    if not df_j_aktif.empty:
                        sub_j = df_j_aktif[df_j_aktif["Part Number"] == pn_s]
                        for _, jr in sub_j.iterrows():
                            for ent in parse_json_list(jr.get("approved_lots")):
                                if (core.clean_str(ent.get("lot_number")) or "-") == lt_s:
                                    jk_e = core.clean_str(jr.get("Jadwal Kirim"))
                                    tp_e = core.clean_str(jr.get("Target Penerima"))
                                    pic_e = core.clean_str(ent.get("pic")) or pic_rqc
                                    tags.append(f"{jk_e}:{tp_e} [{pic_e}]")
                                    break
                    new_lbl = ("RELEASED QC | " + ", ".join(dict.fromkeys(tags))) if tags else f"RELEASED QC | {jk_aktif}:{cust_aktif} [{pic_rqc}]"
                    if core.clean_str(slot.get("Approval QC")) != new_lbl:
                        slot["Approval QC"] = new_lbl
                        changed = True
            if changed:
                save_kolom_supabase(kol, arr)

    return backup_jadwal, backup_kolom


# ==========================================================
# SLIDE 0: LOGIN PIC RQC
# ==========================================================
if st.session_state.slide == 0:
    core.render_login_operator(
        app_title="Release & Approval QC (RQC) - Rack Navigator",
        subtitle="Persetujuan Lot FIFO dengan Cadangan Kontinjensi 150%",
        accent_color="#10B981",
        prefix_app=PREFIX_APP,
        operator_list=OPERATOR_RQC,
        slide_tujuan=1,
    )
    st.stop()

# ==========================================================
# HEADER & UNDO RQC
# ==========================================================
core.render_header_dan_undo(
    app_title="Release & Approval QC (RQC) - Rack Navigator",
    accent_color="#10B981",
    prefix_app=PREFIX_APP,
    mode_badge="  |  <span style='color:#10B981;font-weight:bold;'>🛡️ RQC LOT APPROVAL (150% CONTINGENCY)</span>",
    reset_keys=RESET_KEYS_ALL
)

undo_rqc = st.session_state.get("rqc_undo_payload")
if undo_rqc:
    with st.container(border=True):
        st.success(f"✅ **Transaksi RQC Terakhir:** {undo_rqc.get('msg', '')}")
        cu1, cu2 = st.columns([1.4, 1])
        with cu1:
            if st.button("🔙 UNDO APPROVAL RQC TERAKHIR", type="primary", use_container_width=True, key="btn_undo_rqc_supa"):
                with st.spinner("Mengembalikan status jadwal & label QC rak..."):
                    try:
                        bak_jdw = undo_rqc.get("backup_jadwal") or []
                        bak_kol = undo_rqc.get("backup_kolom") or {}
                        for rj_res in bak_jdw:
                            j_id_res = rj_res.get("id")
                            if j_id_res is not None:
                                payload_res = copy.deepcopy(rj_res)
                                payload_res.pop("id", None)
                                payload_res["updated_at"] = datetime.now(timezone.utc).isoformat()
                                supabase.table(TBL_JADWAL_PENGIRIMAN).update(payload_res).eq("id", j_id_res).execute()
                        for k_res, recs_res in bak_kol.items():
                            save_kolom_supabase(k_res, recs_res)

                        if hasattr(core.get_all_racking_data, "clear"):
                            core.get_all_racking_data.clear()
                        st.cache_data.clear()
                        st.session_state.rqc_undo_payload = None
                        st.toast("⏪ Approval RQC terakhir dibatalkan.", icon="⏪")
                        st.rerun()
                    except Exception as e_u:
                        st.error(f"❌ Gagal Undo RQC: {e_u}")
        with cu2:
            if st.button("Tutup Notifikasi", use_container_width=True, key="btn_close_undo_rqc"):
                st.session_state.rqc_undo_payload = None
                st.rerun()

semua_data = core.get_all_racking_data() or []
df_jadwal_ppic = muat_df_jadwal_pengiriman()

# ==========================================================
# SLIDE 1: PILIH JADWAL KIRIM & CUSTOMER
# ==========================================================
if st.session_state.slide == 1:
    st.markdown("### 📅 1. Pilih Jadwal Kirim & Customer (Lot Contingency 150%)")

    if df_jadwal_ppic.empty:
        st.info("📭 Belum ada jadwal pengiriman aktif dari PPIC.")
    else:
        df_aktif = df_jadwal_ppic[
            ~df_jadwal_ppic.get("Status", pd.Series("", index=df_jadwal_ppic.index)).str.upper().isin(
                ["CANCELLED", "BATAL", "COMPLETED", "IN_STAGING"]
            )
        ].copy()

        jadwal_list = sorted(
            [j for j in df_aktif["Jadwal Kirim"].unique().tolist() if j],
            key=core.parse_tgl_kirim_sort
        )
        if not jadwal_list:
            st.info("📭 Tidak ada jadwal pengiriman aktif yang memerlukan approval RQC.")
        else:
            idx_j = jadwal_list.index(st.session_state.rqc_jadwal_pilih) if st.session_state.rqc_jadwal_pilih in jadwal_list else 0
            pilih_jk = st.selectbox("📆 Tanggal Jadwal Kirim:", options=jadwal_list, index=idx_j)

            sub_jk = df_aktif[df_aktif["Jadwal Kirim"] == pilih_jk]
            cust_list = sorted([c for c in sub_jk["Target Penerima"].unique().tolist() if c])

            for idx_c, cust_nm in enumerate(cust_list):
                t_map = ringkas_target_customer_rqc(df_aktif, pilih_jk, cust_nm)
                df_lots_c = scan_kandidat_lot_fifo(semua_data, t_map)

                tot_sisa_p = sum(v["Sisa_P"] for v in t_map.values())
                tot_c150_p = sum(v["Contig_150_P"] for v in t_map.values())
                jml_app_lot = sum(len(v["Approved_Lots"]) for v in t_map.values())

                with st.container(border=True):
                    st.markdown(f"**🏢 {core.escape_html(cust_nm)}**")
                    st.caption(
                        f"🎯 Sisa Permintaan: **{tot_sisa_p} Palet**  |  "
                        f"🛡️ Target Lot Contingency (150%): **{tot_c150_p} Palet**  |  "
                        f"✅ Lot Approved: **{jml_app_lot} Lot**"
                    )
                    if st.button(
                        "🛡️ REVIEW & APPROVE LOT (150% CONTINGENCY) ➔",
                        type="primary",
                        use_container_width=True,
                        key=f"btn_rqc_cust_{idx_c}"
                    ):
                        st.session_state.rqc_jadwal_pilih = pilih_jk
                        st.session_state.rqc_customer_pilih = cust_nm
                        pindah_slide(2)
                        st.rerun()

# ==========================================================
# SLIDE 2: APPROVAL LOT PER ITEM (TARGET CAKUPAN 150% LOT CONTINGENCY)
# ==========================================================
elif st.session_state.slide == 2:
    jk_aktif = st.session_state.rqc_jadwal_pilih
    cust_aktif = st.session_state.rqc_customer_pilih

    if st.button("🔙 GANTI JADWAL / CUSTOMER"):
        pindah_slide(1)
        st.rerun()

    st.markdown("### 🛡️ 2. Approval Lot FIFO (Kontinjensi 150%)")
    st.info(
        f"📅 **Jadwal Kirim:** `{jk_aktif}`  |  🏢 **Customer:** **{cust_aktif}**  \n"
        f"💡 *Rekomendasi cakupan lot dihitung **150%** dari sisa permintaan untuk cadangan selisih fisik / sisa buffer, "
        f"sementara eksekusi keluar di `LTOut2` tetap dibatasi sesuai sisa permintaan customer.*"
    )

    target_map = ringkas_target_customer_rqc(df_jadwal_ppic, jk_aktif, cust_aktif)
    df_lots = scan_kandidat_lot_fifo(semua_data, target_map)

    if not target_map or df_lots.empty:
        st.warning("⚠️ Tidak ada kandidat lot tersedia di rak A-G untuk item pada jadwal & customer ini.")
    else:
        approved_lot_map = {}
        skipped_lot_map = {}

        for pn_u, tinfo in target_map.items():
            sat_u = tinfo["Satuan"]
            sisa_p = tinfo["Sisa_P"]
            sisa_d = tinfo["Sisa_D"]
            c150_p = tinfo["Contig_150_P"]
            c150_d = tinfo["Contig_150_D"]

            sub_l = df_lots[df_lots["Part Number"] == pn_u].copy()

            with st.container(border=True):
                st.markdown(f"#### 📦 {core.format_nama_warna_bold(tinfo['Nama Produk'])} (`{pn_u}`)", unsafe_allow_html=True)
                st.markdown(
                    f"🎯 **Sisa Kebutuhan:** **{sisa_p}P" + (f"+{sisa_d}{sat_u}" if sisa_d > 0 else "") + "**  |  "
                    f"🛡️ **Target Lot Contingency (150%):** **{c150_p}P" + (f"+{c150_d}{sat_u}" if c150_d > 0 else "") + "**"
                )

                lot_options = sub_l["Lot Number"].tolist()
                default_app = [
                    lt for lt in tinfo["Approved_Lots"]
                    if lt in lot_options
                ]
                if not default_app and not tinfo["Approved_Lots"]:
                    # Auto-pilih lot FIFO berurutan hingga memenuhi 150% lot contingency jika tersedia
                    acc_p = 0
                    acc_d = 0
                    for _, lr in sub_l.iterrows():
                        if c150_p > 0 and acc_p >= c150_p and (c150_d == 0 or acc_d >= c150_d):
                            break
                        default_app.append(lr["Lot Number"])
                        acc_p += int(lr["Avail_P"])
                        acc_d += int(lr["Avail_D"])

                pilih_app_lots = st.multiselect(
                    f"✅ Lot yang Di-Approve (Lot-Level Approval — {pn_u}):",
                    options=lot_options,
                    default=default_app,
                    key=f"ms_app_{jk_aktif}_{cust_aktif}_{pn_u}"
                )

                sisa_opts = [lt for lt in lot_options if lt not in pilih_app_lots]
                default_skip = [lt for lt in tinfo["Skipped_Lots"] if lt in sisa_opts]
                pilih_skip_lots = st.multiselect(
                    f"⏭️ Lot Dilewati / Hold QC ({pn_u}):",
                    options=sisa_opts,
                    default=default_skip,
                    key=f"ms_skip_{jk_aktif}_{cust_aktif}_{pn_u}"
                )

                approved_lot_map[pn_u] = pilih_app_lots
                skipped_lot_map[pn_u] = pilih_skip_lots

                sel_df = sub_l[sub_l["Lot Number"].isin(pilih_app_lots)]
                pool_p = int(sel_df["Avail_P"].sum()) if not sel_df.empty else 0
                pool_d = int(sel_df["Avail_D"].sum()) if not sel_df.empty else 0
                rasio_pct = (pool_p / c150_p * 100.0) if c150_p > 0 else (150.0 if pool_p > 0 else 0.0)

                for _, lr in sub_l.iterrows():
                    flag_a = "✅ APPROVED" if lr["Lot Number"] in pilih_app_lots else ("⏭️ SKIP/HOLD" if lr["Lot Number"] in pilih_skip_lots else "⏳ BELUM DIPILIH")
                    st.caption(
                        f"- Lot `{lr['Lot Number']}` | Stok Bebas: **{lr['Avail_P']}P"
                        + (f"+{lr['Avail_D']}{sat_u}" if lr['Avail_D'] > 0 else "")
                        + f"** | Rak: `{', '.join(lr['Lokasi_List'])}` — {flag_a}"
                    )

                if pool_p >= c150_p and (c150_d == 0 or pool_d >= c150_d):
                    st.success(f"🛡️ Cakupan Lot Terpenuhi: **{pool_p}P" + (f"+{pool_d}{sat_u}" if pool_d > 0 else "") + f"** (≥ 150% contingency: {c150_p}P)")
                elif pool_p >= sisa_p and (sisa_d == 0 or pool_d >= sisa_d):
                    st.warning(
                        f"⚠️ Memenuhi sisa kebutuhan (**{pool_p}P**), namun di bawah target kontinjensi 150% (**{c150_p}P**, tercapai {rasio_pct:.0f}%)."
                    )
                else:
                    st.error(
                        f"🚫 Stok lot approved (**{pool_p}P**) masih kurang dari sisa kebutuhan (**{sisa_p}P**) / kontinjensi 150% (**{c150_p}P**)."
                    )

        st.divider()
        catatan_rqc = st.text_input(
            "📝 Catatan RQC (Opsional):",
            placeholder="Cth: Release lot FIFO sesuai COA & kontinjensi 150%",
            key="rqc_catatan_input"
        )

        if st.button("🛡️ SIMPAN APPROVAL LOT RQC (150% CONTINGENCY)", type="primary", use_container_width=True):
            with st.spinner("Menyimpan whitelist lot & label RELEASED QC ke database..."):
                try:
                    bak_jdw, bak_kol = terapkan_approval_lot_rqc(
                        jk_aktif=jk_aktif,
                        cust_aktif=cust_aktif,
                        target_map=target_map,
                        approved_lot_map=approved_lot_map,
                        skipped_lot_map=skipped_lot_map,
                        catatan_rqc=catatan_rqc,
                        pic_rqc=st.session_state.operator
                    )

                    for pn_k, lots_k in approved_lot_map.items():
                        for lt_k in lots_k:
                            catat_log_rqc_supabase(
                                kolom="-",
                                baris=0,
                                produk=target_map[pn_k]["Nama Produk"],
                                part_num=pn_k,
                                no_lot=lt_k,
                                tujuan_kategori=f"RQC: {cust_aktif}",
                                detail_sistem=f"Jadwal {jk_aktif} | Contingency 150% ({target_map[pn_k]['Contig_150_P']}P)",
                                operator_name=st.session_state.operator,
                                keterangan=f"Approve Lot {lt_k} untuk {cust_aktif} ({jk_aktif}) | {catatan_rqc.strip()}"
                            )

                    pesan_tele = (
                        f"🛡️ <b>RELEASE & APPROVAL LOT RQC - RACK NAVIGATOR</b>\n"
                        f"━━━━━━━━━━━━━━━━━━\n"
                        f"📅 <b>Jadwal Kirim:</b> {core.escape_html(jk_aktif)}\n"
                        f"🏢 <b>Customer:</b> {core.escape_html(cust_aktif)}\n"
                        f"👤 <b>PIC RQC:</b> {core.escape_html(st.session_state.operator)}\n"
                    )
                    for pn_k, lots_k in approved_lot_map.items():
                        ti_k = target_map[pn_k]
                        lots_txt = ", ".join(lots_k) if lots_k else "-"
                        pesan_tele += (
                            f"• <b>{core.escape_html(ti_k['Nama Produk'])}</b> (<code>{pn_k}</code>): "
                            f"Sisa <b>{ti_k['Sisa_P']}P</b> | Target 150%: <b>{ti_k['Contig_150_P']}P</b> | "
                            f"Lot Approved: <code>{core.escape_html(lots_txt)}</code>\n"
                        )
                    core.kirim_notif_telegram(pesan_tele)

                    if hasattr(core.get_all_racking_data, "clear"):
                        core.get_all_racking_data.clear()
                    st.cache_data.clear()

                    msg_ok = f"Approval Lot RQC (150% contingency) untuk {cust_aktif} ({jk_aktif}) tersimpan."
                    st.session_state.rqc_undo_payload = {
                        "msg": msg_ok,
                        "backup_jadwal": bak_jdw,
                        "backup_kolom": bak_kol,
                    }
                    st.session_state.rqc_last_summary = {
                        "jadwal_kirim": jk_aktif,
                        "target_penerima": cust_aktif,
                        "approved_lot_map": approved_lot_map,
                        "target_map": target_map,
                    }
                    pindah_slide(3)
                    st.rerun()
                except Exception as err_rqc:
                    st.error(f"❌ Gagal menyimpan approval RQC: {err_rqc}")

# ==========================================================
# SLIDE 3: RINGKASAN APPROVAL RQC
# ==========================================================
elif st.session_state.slide == 3:
    last_rqc = st.session_state.get("rqc_last_summary") or {}
    st.success(
        f"✅ **Approval Lot RQC untuk `{last_rqc.get('target_penerima', '-')}` "
        f"(Jadwal `{last_rqc.get('jadwal_kirim', '-')}`) telah disimpan.**"
    )
    app_m = last_rqc.get("approved_lot_map") or {}
    t_m = last_rqc.get("target_map") or {}
    for pn_s, l_s in app_m.items():
        ti_s = t_m.get(pn_s, {})
        st.markdown(
            f"- **{ti_s.get('Nama Produk', pn_s)}** (`{pn_s}`): "
            f"Lot Approved: `{', '.join(l_s) if l_s else '-'}` "
            f"*(Target 150%: {ti_s.get('Contig_150_P', 0)}P)*"
        )
    st.write("")
    if st.button("🏠 KEMBALI KE DAFTAR JADWAL RQC", use_container_width=True):
        st.session_state.rqc_last_summary = None
        pindah_slide(1)
        st.rerun()
