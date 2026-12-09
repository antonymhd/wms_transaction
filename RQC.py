# RQC.py
import copy
import re
from datetime import datetime, timezone
import pandas as pd
import streamlit as st
from supabase import Client, create_client
import wms_core as core

st.set_page_config(
    page_title="Release & Approval QC - Rack Navigator",
    layout="centered",
    initial_sidebar_state="collapsed"
)
core.inject_custom_css(
    accent_color="#059669",
    accent_border="#047857",
    accent_bg_rgba="rgba(5, 150, 105, 0.12)"
)

PREFIX_APP = "RQC"
OPERATOR_QC = ["Rina", "Sari", "Dewi", "Budi", "Andi", "Admin QC"]
TBL_STOK_RAK = "uji_coba_rak"
TBL_JADWAL_PENGIRIMAN = "jadwal_pengiriman"
TBL_LOG_MUTASI = "log_mutasi_rak"
KOLOM_RACKING_AG = ["A", "B", "C", "D", "E", "F", "G"]

PRESET_SAMPEL_QC = [
    "Sample per Lot - Kadar Air",
    "Sample Dimensi / Oval",
    "Sample Uji Statik",
    "Sample Drop Test / Visual",
]

PRESET_SYARAT_MUAT = [
    "Hati-hati saat muat (Issue Penyok)",
    "Beda material sekat — Wajib Foto",
    "Lampirkan ceklis kendaraan",
    "Cek label & Qty",
]

ALASAN_SKIP_QC = [
    "Statik",
    "Issue Penyok",
    "Beda Material",
    "Dimensi / Oval",
    "Hold QC / Sortir",
    "Lainnya",
]

df_master = core.load_master_data()

DEFAULT_STATE = {
    'slide': 0,
    'mode_transaksi': "QC_APPROVAL",
    'operator': None,
    'undo_record': None,
    'rqc_jadwal_pilih': None,
    'rqc_decisions': {},
    'rqc_undo_payload': None,
}
for k, v in DEFAULT_STATE.items():
    if k not in st.session_state:
        st.session_state[k] = copy.deepcopy(v)

RESET_KEYS_ALL = [
    'rqc_jadwal_pilih',
    'rqc_decisions',
    'rqc_undo_payload',
    'mode_transaksi',
    f'_login_selected_user_{PREFIX_APP}',
]


@st.cache_resource
def init_supabase_rqc() -> Client:
    if hasattr(core, "supabase") and core.supabase is not None:
        return core.supabase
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


def pindah_slide(tujuan: int):
    st.session_state.slide = tujuan


def safe_float(val, default=0.0) -> float:
    if val is None or isinstance(val, bool):
        return float(default)
    num = pd.to_numeric(val, errors="coerce")
    return float(default) if pd.isna(num) else float(num)


def safe_int(val, default=0) -> int:
    return int(round(safe_float(val, float(default))))


def get_konversi_pcs_item(part_num: str, item_name: str = "") -> tuple[int, int]:
    pn_c = core.clean_str(part_num).upper()
    nm_c = core.clean_str(item_name)
    if df_master.empty:
        return 1, 1
    sub = df_master[df_master['Part Number'].astype(str).str.strip().str.upper() == pn_c]
    if sub.empty and nm_c:
        sub = df_master[df_master['Nama Barang'].astype(str).str.strip() == nm_c]
    if sub.empty:
        return 1, 1
    r = sub.iloc[0]
    isi_pal = safe_int(r.get('Total_Pcs_Pallet'), 0)
    if isi_pal <= 0:
        isi_pal = safe_int(r.get('Isi 1 Pallet (pcs)'), 1)
    isi_pal = max(1, isi_pal)

    satuan = core.get_satuan_kemasan(pn_c).lower()
    if satuan == "sak":
        pcs_pec = safe_int(r.get('Pcs_Per_Sac'), 0)
        if pcs_pec <= 0:
            pcs_pec = safe_int(r.get('Sac / Pallet'), 1)
    else:
        pcs_pec = safe_int(r.get('Pcs_Per_Box'), 0)
        if pcs_pec <= 0:
            pcs_pec = safe_int(r.get('Box / Pallet'), 1)
    pcs_pec = max(1, pcs_pec)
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


def parse_keterangan_stok(row_ket) -> tuple[int, int, int]:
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


def build_approval_qc_string(
    pic_qc: str,
    kode_oke: str = "",
    sample_info: str = "",
    syarat_list: list = None,
    custom_note: str = ""
) -> str:
    """
    Menyusun string Approval QC terstruktur:
    APPROVED | PIC | [KODE: ...] | [SAMPLE: ...] | [SYARAT: ...]
    """
    segs = ["APPROVED", core.clean_str(pic_qc) or "QC"]
    if core.clean_str(kode_oke):
        segs.append(f"KODE: {core.clean_str(kode_oke).upper()}")
    if core.clean_str(sample_info):
        segs.append(f"SAMPLE: {core.clean_str(sample_info)}")

    syarat_parts = [core.clean_str(s) for s in (syarat_list or []) if core.clean_str(s)]
    if core.clean_str(custom_note):
        syarat_parts.append(core.clean_str(custom_note))
    if syarat_parts:
        segs.append(f"SYARAT: {' ; '.join(syarat_parts)}")

    return " | ".join(segs)


# ==========================================================
# ADAPTER SUPABASE
# ==========================================================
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
    return {
        "kolom": core.clean_str(item.get("Kolom") or kolom_fallback).upper(),
        "baris": safe_int(item.get("Baris"), 0),
        "pallet_ke": safe_int(item.get("Pallet Ke"), 0),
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


def load_kolom_supabase(kolom_id: str) -> tuple[list, str]:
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
    stamps = [core.clean_str(r.get("Updated At")) for r in semua if core.clean_str(r.get("Updated At"))]
    ver = max(stamps) if stamps else ""
    return semua, ver


def save_kolom_supabase(kolom_id: str, records_list: list, expected_version: str = None):
    kol = core.clean_str(kolom_id).upper()
    if expected_version is not None:
        chk = (
            supabase.table(TBL_STOK_RAK)
            .select("updated_at")
            .eq("kolom", kol)
            .order("updated_at", desc=True)
            .limit(1)
            .execute()
        )
        cur_rows = chk.data or []
        cur_ver = core.clean_str(cur_rows[0].get("updated_at")) if cur_rows else ""
        if current_ver := cur_ver:
            if expected_version and current_ver != expected_version:
                raise RuntimeError(
                    f"Konflik konkuren pada Kolom {kol}: data rak baru saja diubah user lain. Muat ulang halaman."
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

    for i in range(0, len(payload), 500):
        supabase.table(TBL_STOK_RAK).upsert(payload[i:i + 500], on_conflict="kolom,baris,pallet_ke").execute()

    ex_res = supabase.table(TBL_STOK_RAK).select("id,baris,pallet_ke").eq("kolom", kol).execute()
    ids_to_delete = [
        r["id"] for r in (ex_res.data or [])
        if (safe_int(r["baris"]), safe_int(r["pallet_ke"])) not in rows_map
    ]
    for i in range(0, len(ids_to_delete), 200):
        supabase.table(TBL_STOK_RAK).delete().in_("id", ids_to_delete[i:i + 200]).execute()


def kumpulkan_kandidat_lot_fifo(semua_data: list, part_num: str, jk_aktif: str, custs_pool: list) -> list:
    """
    Mengumpulkan semua kandidat lot di Kolom A-G untuk Part Number tertentu
    yang bebas ATAU sudah ter-plot untuk (jk_aktif, custs_pool), diurutkan Strict FIFO.
    """
    if not semua_data:
        return []
    pn_target = core.clean_str(part_num).upper()
    jk_clean = core.clean_str(jk_aktif)
    cust_set = {core.clean_str(c) for c in custs_pool}

    df_raw = pd.DataFrame(semua_data)
    for c in ["Kolom", "Part Number", "Nama Produk", "Lot Number", "Keterangan", "Catatan", "Approval QC", "Jadwal Kirim", "Target Penerima"]:
        df_raw[c] = df_raw[c].apply(core.clean_str) if c in df_raw.columns else ""
    df_raw["Kolom"] = df_raw["Kolom"].str.upper()
    df_raw["Part Number"] = df_raw["Part Number"].str.upper()
    df_raw["Baris"] = pd.to_numeric(df_raw["Baris"], errors="coerce").fillna(0).astype(int)
    df_raw["Pallet Ke"] = pd.to_numeric(df_raw["Pallet Ke"], errors="coerce").fillna(0).astype(int)

    df_ag = df_raw[(df_raw["Kolom"].isin(KOLOM_RACKING_AG)) & (df_raw["Part Number"] == pn_target)].copy()
    if df_ag.empty:
        return []

    max_plt_map = df_ag.groupby(["Kolom", "Baris"])["Pallet Ke"].max().to_dict()

    def is_eligible_slot(row) -> bool:
        jk_r = core.clean_str(row["Jadwal Kirim"])
        cust_r = core.clean_str(row["Target Penerima"])
        app_r = core.clean_str(row["Approval QC"]).upper()
        if app_r.startswith("HOLD_GLOBAL"):
            return False
        if jk_r == "" and cust_r == "":
            return True
        if jk_r == jk_clean and cust_r in cust_set:
            return True
        return False

    df_elig = df_ag[df_ag.apply(is_eligible_slot, axis=1)].copy()
    if df_elig.empty:
        return []

    kandidat_list = []
    for (kol, bar, lot), grp in df_elig.groupby(["Kolom", "Baris", "Lot Number"], dropna=False):
        u, p_val, e_val = 0, 0, 0
        cat_set = set()
        existing_app_list = []
        for _, r in grp.iterrows():
            du, dp, de = parse_keterangan_stok(r.get("Keterangan", ""))
            u += du
            p_val += dp
            e_val += de
            if core.clean_str(r.get("Catatan")):
                cat_set.add(core.clean_str(r.get("Catatan")))
            if core.clean_str(r.get("Approval QC")):
                existing_app_list.append(core.clean_str(r.get("Approval QC")))

        if u == 0 and p_val == 0 and e_val == 0:
            continue

        pallets = sorted(grp["Pallet Ke"].tolist())
        max_grp_plt = max(pallets)
        max_rak_plt = safe_int(max_plt_map.get((kol, bar), max_grp_plt), max_grp_plt)
        terhalang = max(0, max_rak_plt - max_grp_plt)
        lot_clean = core.clean_str(lot) or "-"
        tgl_sort = parse_lot_date_fifo(lot_clean)

        kandidat_list.append({
            "uid": f"{kol}-{int(bar)}_{pn_target}_{lot_clean}",
            "Kolom": kol,
            "Baris": int(bar),
            "Lokasi": f"{kol}-{int(bar)}",
            "Part Number": pn_target,
            "Lot Number": lot_clean,
            "Avail_P": int(u),
            "Avail_D": int(p_val),
            "Avail_E": int(e_val),
            "Terhalang": int(terhalang),
            "Catatan_Rak": ", ".join(sorted(cat_set)),
            "Existing_App_QC": existing_app_list[0] if existing_app_list else "",
            "Tgl_Sort": tgl_sort,
        })

    # Strict FIFO: Tanggal Lot tertua -> Shift awal -> Kolom -> Baris
    kandidat_list.sort(key=lambda x: (x["Tgl_Sort"], x["Kolom"], x["Baris"]))
    return kandidat_list


def hitung_alokasi_fifo_dengan_skip(
    orders_pool: list,
    kandidat_lots: list,
    decisions_map: dict,
    pool_key: str
) -> tuple[list, list]:
    """
    Solver FIFO Greedy:
    - Mengalokasikan stok dari kandidat_lots (Strict FIFO) ke orders_pool secara berurutan.
    - Melewati lot yang berstatus WIP atau SKIP_ALL.
    - Melewati customer tertentu jika lot berstatus SKIP_CUST.
    - Otomatis menarik lot FIFO pengganti berikutnya sampai kebutuhan seluruh customer terpenuhi.
    """
    rem_orders = []
    for ord_row in orders_pool:
        need_p = max(0, safe_int(ord_row["Qty_Pallet"]) - safe_int(ord_row.get("Realisasi_Pallet", 0)))
        need_d = max(0, safe_int(ord_row["Qty_Pecahan"]) - safe_int(ord_row.get("Realisasi_Pecahan", 0)))
        rem_orders.append({
            "id": ord_row.get("id"),
            "cust": ord_row["Target Penerima"],
            "need_p": need_p,
            "need_d": need_d,
            "orig_need_p": need_p,
            "orig_need_d": need_d,
        })

    evaluated_lots = []
    for lot_item in kandidat_lots:
        dec_key = f"{pool_key}||{lot_item['uid']}"
        dec = decisions_map.get(dec_key, {})
        mode_dec = dec.get("mode", "APPROVE")  # APPROVE | SKIP_CUST | SKIP_ALL | WIP
        skip_custs = set(dec.get("skip_custs") or [])

        avail_p = lot_item["Avail_P"]
        avail_d = lot_item["Avail_D"]
        alloc_breakdown = []  # [{"cust": ..., "order_id": ..., "p": ..., "d": ...}]
        tot_alloc_p = 0
        tot_alloc_d = 0

        if mode_dec in ("APPROVE", "SKIP_CUST"):
            for ro in rem_orders:
                if ro["need_p"] <= 0 and ro["need_d"] <= 0:
                    continue
                if mode_dec == "SKIP_CUST" and ro["cust"] in skip_custs:
                    continue

                take_p = min(avail_p, ro["need_p"])
                take_d = min(avail_d, ro["need_d"])
                if take_p > 0 or take_d > 0:
                    avail_p -= take_p
                    avail_d -= take_d
                    ro["need_p"] -= take_p
                    ro["need_d"] -= take_d
                    tot_alloc_p += take_p
                    tot_alloc_d += take_d
                    alloc_breakdown.append({
                        "order_id": ro["id"],
                        "cust": ro["cust"],
                        "p": take_p,
                        "d": take_d,
                    })

        lot_eval = copy.deepcopy(lot_item)
        lot_eval["dec_key"] = dec_key
        lot_eval["mode_dec"] = mode_dec
        lot_eval["alloc_p"] = tot_alloc_p
        lot_eval["alloc_d"] = tot_alloc_d
        lot_eval["alloc_breakdown"] = alloc_breakdown
        evaluated_lots.append(lot_eval)

    return evaluated_lots, rem_orders


def simpan_approval_qc_ke_supabase(
    jk_aktif: str,
    pool_records: list,
    operator_qc: str
) -> dict:
    """
    Menerapkan hasil keputusan QC ke tabel uji_coba_rak dan jadwal_pengiriman,
    sekaligus mengembalikan backup snapshot untuk Undo.
    """
    kolom_terlibat = set()
    for pr in pool_records:
        for ev in pr["evaluated_lots"]:
            kolom_terlibat.add(ev["Kolom"])
        for slot in pr.get("existing_locked_slots", []):
            kolom_terlibat.add(core.clean_str(slot.get("Kolom")).upper())

    kolom_sorted = sorted(k for k in kolom_terlibat if k)
    backup_kolom = {}
    working_kolom = {}
    versions_kolom = {}

    for kol in kolom_sorted:
        recs, ver = load_kolom_supabase(kol)
        backup_kolom[kol] = copy.deepcopy(recs)
        working_kolom[kol] = copy.deepcopy(recs)
        versions_kolom[kol] = ver

    now_iso = datetime.now(timezone.utc).isoformat()
    backup_jadwal = []

    for pr in pool_records:
        pn = pr["Part Number"]
        cust_set_pool = {o["Target Penerima"] for o in pr["orders"]}

        # 1. Lepas lock lama pada (jk_aktif, cust_set_pool, pn) sebelum menerapkan alokasi baru
        for kol in kolom_sorted:
            for slot in working_kolom[kol]:
                if (
                    core.clean_str(slot.get("Part Number")).upper() == pn
                    and core.clean_str(slot.get("Jadwal Kirim")) == core.clean_str(jk_aktif)
                    and core.clean_str(slot.get("Target Penerima")) in cust_set_pool
                ):
                    slot["Jadwal Kirim"] = ""
                    slot["Target Penerima"] = ""
                    slot["Approval QC"] = ""

        # 2. Terapkan keputusan per lot
        for ev in pr["evaluated_lots"]:
            kol = ev["Kolom"]
            bar = ev["Baris"]
            lot = ev["Lot Number"]
            mode_dec = ev["mode_dec"]
            dec = ev["dec_obj"]

            matching_slots = [
                s for s in working_kolom[kol]
                if safe_int(s.get("Baris")) == bar
                and core.clean_str(s.get("Part Number")).upper() == pn
                and (core.clean_str(s.get("Lot Number")) or "-") == lot
                and core.clean_str(s.get("Jadwal Kirim")) == ""
                and core.clean_str(s.get("Target Penerima")) == ""
            ]
            # Urutkan dari Pallet Ke terbesar (posisi terdepan lorong)
            matching_slots.sort(key=lambda x: safe_float(x.get("Pallet Ke"), 0.0), reverse=True)

            if mode_dec == "WIP":
                wip_tag = core.clean_str(dec.get("wip_note")) or "WIP RQC"
                for s in matching_slots:
                    s["Approval QC"] = f"WIP | {operator_qc} | {wip_tag}"
                continue

            if mode_dec == "SKIP_ALL":
                skip_rsn = core.clean_str(dec.get("skip_reason")) or "Skip QC"
                skip_dtl = core.clean_str(dec.get("skip_note"))
                rsn_full = f"{skip_rsn}: {skip_dtl}" if skip_dtl else skip_rsn
                if dec.get("lock_global_hold"):
                    for s in matching_slots:
                        s["Approval QC"] = f"HOLD_GLOBAL | {operator_qc} | {rsn_full}"
                continue

            if ev["alloc_p"] <= 0 and ev["alloc_d"] <= 0:
                continue

            kode_oke = core.clean_str(dec.get("kode_oke"))
            sample_txt = ""
            if dec.get("need_sample"):
                s_preset = core.clean_str(dec.get("sample_preset"))
                s_detail = core.clean_str(dec.get("sample_detail"))
                sample_txt = f"{s_preset} ({s_detail})" if (s_preset and s_detail) else (s_preset or s_detail or "Ambil Sampel QC")

            app_qc_str = build_approval_qc_string(
                pic_qc=operator_qc,
                kode_oke=kode_oke,
                sample_info=sample_txt,
                syarat_list=dec.get("syarat_tags") or [],
                custom_note=dec.get("custom_note") or "",
            )

            utuh_slots = [s for s in matching_slots if parse_keterangan_stok(s.get("Keterangan", ""))[0] > 0]
            pec_slots = [s for s in matching_slots if parse_keterangan_stok(s.get("Keterangan", ""))[1] > 0]

            idx_u = 0
            idx_p = 0
            for ab in ev["alloc_breakdown"]:
                cust_target = ab["cust"]
                need_p = ab["p"]
                need_d = ab["d"]

                for _ in range(need_p):
                    if idx_u < len(utuh_slots):
                        utuh_slots[idx_u]["Jadwal Kirim"] = core.clean_str(jk_aktif)
                        utuh_slots[idx_u]["Target Penerima"] = cust_target
                        utuh_slots[idx_u]["Approval QC"] = app_qc_str
                        idx_u += 1

                rem_d_assign = need_d
                while rem_d_assign > 0 and idx_p < len(pec_slots):
                    _, d_avail_slot, _ = parse_keterangan_stok(pec_slots[idx_p].get("Keterangan", ""))
                    pec_slots[idx_p]["Jadwal Kirim"] = core.clean_str(jk_aktif)
                    pec_slots[idx_p]["Target Penerima"] = cust_target
                    pec_slots[idx_p]["Approval QC"] = app_qc_str
                    rem_d_assign -= d_avail_slot
                    idx_p += 1

        # 3. Sinkronkan status jadwal_pengiriman untuk setiap order di pool ini
        rem_map = {ro["id"]: ro for ro in pr["rem_orders"]}
        for ord_row in pr["orders"]:
            oid = ord_row.get("id")
            if oid is None:
                continue
            ro_now = rem_map.get(oid, {})
            is_full = (ro_now.get("need_p", 0) == 0 and ro_now.get("need_d", 0) == 0)
            has_any = (
                ro_now.get("need_p", 0) < ro_now.get("orig_need_p", 0)
                or ro_now.get("need_d", 0) < ro_now.get("orig_need_d", 0)
            )
            new_status = "QC_APPROVED" if is_full else ("PARTIAL_QC" if has_any else "PLOTTED")
            backup_jadwal.append({
                "id": oid,
                "status": ord_row.get("Status", "PLOTTED"),
            })
            supabase.table(TBL_JADWAL_PENGIRIMAN).update({
                "status": new_status,
                "updated_at": now_iso,
            }).eq("id", oid).execute()

    for kol in kolom_sorted:
        save_kolom_supabase(kol, working_kolom[kol], expected_version=versions_kolom[kol])

    return {
        "backup_kolom": backup_kolom,
        "backup_jadwal": backup_jadwal,
    }


# ==========================================================
# SLIDE 0: LOGIN PIC QC
# ==========================================================
if st.session_state.slide == 0:
    core.render_login_operator(
        app_title="Release & Approval QC - Rack Navigator",
        subtitle="Validasi Kualitas, Skip Lot & Instruksi Muat Outbound",
        accent_color="#059669",
        prefix_app=PREFIX_APP,
        operator_list=OPERATOR_QC,
        slide_tujuan=1,
        default_mode="QC_APPROVAL",
    )
    st.stop()

# ==========================================================
# HEADER & UNDO BANNER
# ==========================================================
core.render_header_dan_undo(
    app_title="Release & Approval QC - Rack Navigator",
    accent_color="#059669",
    prefix_app=PREFIX_APP,
    mode_badge="  |  <span style='color:#059669;font-weight:bold;'>🛡️ RELEASE & APPROVAL QC</span>",
    reset_keys=RESET_KEYS_ALL,
)

undo_rqc = st.session_state.get("rqc_undo_payload")
if undo_rqc:
    with st.container(border=True):
        st.success(f"✅ **Approval QC Tersimpan:** {undo_rqc.get('msg', '')}")
        cu1, cu2 = st.columns([1.4, 1])
        with cu1:
            if st.button("🔙 UNDO APPROVAL QC TERAKHIR", type="primary", use_container_width=True, key="btn_undo_rqc"):
                with st.spinner("Membatalkan penguncian Approval QC..."):
                    try:
                        bak_kol = undo_rqc.get("backup_kolom") or {}
                        bak_jdw = undo_rqc.get("backup_jadwal") or []
                        for k_res, recs_res in bak_kol.items():
                            save_kolom_supabase(k_res, recs_res)
                        for rj_res in bak_jdw:
                            supabase.table(TBL_JADWAL_PENGIRIMAN).update({
                                "status": rj_res["status"],
                                "updated_at": datetime.now(timezone.utc).isoformat(),
                            }).eq("id", rj_res["id"]).execute()
                        if hasattr(core.get_all_racking_data, "clear"):
                            core.get_all_racking_data.clear()
                        st.session_state.rqc_undo_payload = None
                        st.toast("⏪ Approval QC berhasil dibatalkan.", icon="⏪")
                        st.rerun()
                    except Exception as err_u:
                        st.error(f"❌ Gagal Undo: {err_u}")
        with cu2:
            if st.button("Tutup Notifikasi", use_container_width=True, key="btn_close_undo_rqc"):
                st.session_state.rqc_undo_payload = None
                st.rerun()

df_jadwal_all = muat_df_jadwal_pengiriman()
semua_data_rak = core.get_all_racking_data() or []

# ==========================================================
# SLIDE 1: PILIH JADWAL PENGIRIMAN
# ==========================================================
if st.session_state.slide == 1:
    st.markdown("### 📅 1. Pilih Jadwal Pengiriman untuk Review QC")

    if df_jadwal_all.empty:
        st.info("📭 Belum ada data jadwal pengiriman dari PPIC.")
    else:
        df_aktif = df_jadwal_all[
            ~df_jadwal_all["Status"].str.upper().isin(["CANCELLED", "BATAL", "COMPLETED"])
        ].copy()

        if df_aktif.empty:
            st.success("✅ Seluruh jadwal pengiriman aktif sudah selesai atau di-approve.")
        else:
            daftar_jk = sorted(
                [j for j in df_aktif["Jadwal Kirim"].unique().tolist() if j],
                key=core.parse_tgl_kirim_sort
            )
            for idx_j, jk_val in enumerate(daftar_jk):
                sub_j = df_aktif[df_aktif["Jadwal Kirim"] == jk_val]
                jml_cust = sub_j["Target Penerima"].nunique()
                jml_item = len(sub_j)
                jml_app = int((sub_j["Status"].str.upper() == "QC_APPROVED").sum())

                with st.container(border=True):
                    st.markdown(
                        f"<div style='display:flex;justify-content:space-between;align-items:center;'>"
                        f"<span style='font-size:18px;font-weight:bold;'>📆 {core.escape_html(jk_val)}</span>"
                        f"<span style='background:#059669;color:white;padding:3px 10px;border-radius:6px;font-size:12px;font-weight:bold;'>"
                        f"{jml_app}/{jml_item} Order Approved</span></div>",
                        unsafe_allow_html=True
                    )
                    st.caption(f"🏢 {jml_cust} Customer  |  📦 {jml_item} Baris Permintaan Produk")
                    if st.button("🛡️ BUKA REVIEW & APPROVAL QC ➔", type="primary", use_container_width=True, key=f"btn_open_rqc_{idx_j}"):
                        st.session_state.rqc_jadwal_pilih = jk_val
                        pindah_slide(2)
                        st.rerun()

# ==========================================================
# SLIDE 2: REVIEW & APPROVAL QC PER PRODUK (DEMAND POOLING + SKIP)
# ==========================================================
elif st.session_state.slide == 2:
    jk_aktif = st.session_state.rqc_jadwal_pilih

    if st.button("🔙 GANTI TANGGAL JADWAL KIRIM"):
        pindah_slide(1)
        st.rerun()

    st.markdown(f"### 🛡️ 2. Review & Release Lot QC — `{jk_aktif}`")
    st.caption(
        "Permintaan customer dengan produk yang sama digabung otomatis secara **Strict FIFO**. "
        "Jika sebuah lot di-**Skip** (misal isu statik/penyok), sistem otomatis menarik lot FIFO berikutnya sebagai pengganti."
    )

    df_jk = df_jadwal_all[
        (df_jadwal_all["Jadwal Kirim"] == jk_aktif) &
        (~df_jadwal_all["Status"].str.upper().isin(["CANCELLED", "BATAL", "COMPLETED"]))
    ].copy()

    if df_jk.empty:
        st.info("Tidak ada order aktif pada jadwal kirim ini.")
        st.stop()

    # Kelompokkan order berdasarkan (Part Number, Varian Spesifikasi di Catatan)
    # Catatan tetap dipisah jika mengandung spesifikasi berbeda (misal 'Ada Tg' vs 'Tidak ada TG')
    df_jk["Spec_Key"] = df_jk.apply(
        lambda r: f"{r['Part Number']}||{core.clean_str(r.get('Catatan', '')).upper()}",
        axis=1
    )

    pool_records_to_save = []

    for spec_key, grp_pool in df_jk.groupby("Spec_Key", sort=False):
        pn_now = core.clean_str(grp_pool.iloc[0]["Part Number"]).upper()
        nama_now = core.clean_str(grp_pool.iloc[0]["Nama Produk"]) or pn_now
        spec_note = core.clean_str(grp_pool.iloc[0].get("Catatan", ""))
        satuan_now = core.get_satuan_kemasan(pn_now)
        isi_pal, pcs_pec = get_konversi_pcs_item(pn_now, nama_now)

        orders_list = grp_pool.to_dict("records")
        custs_in_pool = [o["Target Penerima"] for o in orders_list]
        pool_uid = f"{jk_aktif}||{spec_key}"

        tot_need_p = sum(max(0, safe_int(o["Qty_Pallet"]) - safe_int(o.get("Realisasi_Pallet", 0))) for o in orders_list)
        tot_need_d = sum(max(0, safe_int(o["Qty_Pecahan"]) - safe_int(o.get("Realisasi_Pecahan", 0))) for o in orders_list)
        tot_need_pcs = (tot_need_p * isi_pal) + (tot_need_d * pcs_pec)

        kandidat_lots = kumpulkan_kandidat_lot_fifo(semua_data_rak, pn_now, jk_aktif, custs_in_pool)
        evaluated_lots, rem_orders = hitung_alokasi_fifo_dengan_skip(
            orders_pool=orders_list,
            kandidat_lots=kandidat_lots,
            decisions_map=st.session_state.rqc_decisions,
            pool_key=pool_uid,
        )

        tot_covered_p = sum(ev["alloc_p"] for ev in evaluated_lots if ev["mode_dec"] in ("APPROVE", "SKIP_CUST"))
        tot_covered_d = sum(ev["alloc_d"] for ev in evaluated_lots if ev["mode_dec"] in ("APPROVE", "SKIP_CUST"))
        is_pool_fulfilled = all(ro["need_p"] == 0 and ro["need_d"] == 0 for ro in rem_orders)

        with st.container(border=True):
            status_hdr = (
                "<span style='background:#059669;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>✅ KUOTA TERPENUHI</span>"
                if is_pool_fulfilled
                else "<span style='background:#F59E0B;color:black;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>⚠️ KURANG / MENUNGGU LOT</span>"
            )
            st.markdown(
                f"<div style='display:flex;justify-content:space-between;align-items:center;'>"
                f"<span style='font-size:18px;font-weight:bold;'>📦 {core.format_nama_warna_bold(nama_now)} (<code>{pn_now}</code>)</span>"
                f"{status_hdr}</div>",
                unsafe_allow_html=True
            )
            if spec_note:
                st.info(f"🔖 **Spesifikasi Order:** `{spec_note}`")

            # Rincian Customer dalam Pool Produk ini
            cust_badges = []
            for o_it in orders_list:
                np_c = max(0, safe_int(o_it["Qty_Pallet"]) - safe_int(o_it.get("Realisasi_Pallet", 0)))
                nd_c = max(0, safe_int(o_it["Qty_Pecahan"]) - safe_int(o_it.get("Realisasi_Pecahan", 0)))
                pec_c_s = f"+{nd_c}{satuan_now}" if nd_c > 0 else ""
                cust_badges.append(f"🏢 **{o_it['Target Penerima']}**: `{np_c}P{pec_c_s}`")
            pec_tot_s = f" + {tot_need_d} {satuan_now}" if tot_need_d > 0 else ""
            st.markdown(
                "  |  ".join(cust_badges)
                + f"  ➔  **Total Kebutuhan: `{tot_need_p} Palet{pec_tot_s}` ({tot_need_pcs:,} Pcs)**"
            )

            if not evaluated_lots:
                st.error(f"🚫 Tidak ditemukan stok tersedia di Rak A–G untuk `{pn_now}`.")
                continue

            # Tampilkan lot yang teralokasi ATAU yang sedang di-Skip/WIP oleh QC
            visible_lots = [
                ev for ev in evaluated_lots
                if (ev["alloc_p"] > 0 or ev["alloc_d"] > 0 or ev["mode_dec"] in ("SKIP_ALL", "SKIP_CUST", "WIP"))
            ]

            for idx_l, ev in enumerate(visible_lots):
                dec_key = ev["dec_key"]
                cur_dec = st.session_state.rqc_decisions.get(dec_key, {})
                cur_mode = cur_dec.get("mode", "APPROVE")

                pec_av_s = f" + {ev['Avail_D']} {satuan_now}" if ev["Avail_D"] > 0 else ""
                pec_al_s = f" + {ev['alloc_d']} {satuan_now}" if ev["alloc_d"] > 0 else ""
                terhalang_txt = (
                    f"🔄 Terhalang {ev['Terhalang']} Plt (Bongkar-Pasang)"
                    if ev["Terhalang"] > 0
                    else "🚪 Posisi Depan"
                )

                with st.container(border=True):
                    c_l1, c_l2 = st.columns([2.2, 1.8])
                    with c_l1:
                        st.markdown(
                            f"**#{idx_l+1} 🏷️ Lot `{ev['Lot Number']}`** — 📍 **Rak {ev['Lokasi']}**  \n"
                            f"<span style='font-size:13px;'>Stok Rak: <b>{ev['Avail_P']}P{pec_av_s}</b> | "
                            f"Terpakai: <b>{ev['alloc_p']}P{pec_al_s}</b> | {terhalang_txt}</span>",
                            unsafe_allow_html=True
                        )
                        if ev["Catatan_Rak"]:
                            st.caption(f"📌 Catatan Rak: {ev['Catatan_Rak']}")
                    with c_l2:
                        opsi_mode = ["APPROVE", "SKIP_CUST", "SKIP_ALL", "WIP"]
                        label_mode = {
                            "APPROVE": "✅ Approve Lot",
                            "SKIP_CUST": "⏭️ Skip Customer Tertentu",
                            "SKIP_ALL": "🚫 Skip Semua Customer",
                            "WIP": "⏳ Tahan WIP",
                        }
                        sel_mode = st.selectbox(
                            "Keputusan QC",
                            options=opsi_mode,
                            index=opsi_mode.index(cur_mode) if cur_mode in opsi_mode else 0,
                            format_func=lambda x: label_mode[x],
                            label_visibility="collapsed",
                            key=f"sel_dec_{dec_key}"
                        )
                        cur_dec["mode"] = sel_mode

                    if sel_mode == "SKIP_CUST":
                        c_sc1, c_sc2 = st.columns([1.4, 1])
                        with c_sc1:
                            def_sc = [c for c in (cur_dec.get("skip_custs") or []) if c in custs_in_pool]
                            if not def_sc and custs_in_pool:
                                def_sc = [custs_in_pool[0]]
                            sel_skip_custs = st.multiselect(
                                "Skip untuk Customer:",
                                options=custs_in_pool,
                                default=def_sc,
                                key=f"msc_{dec_key}"
                            )
                            cur_dec["skip_custs"] = sel_skip_custs
                        with c_sc2:
                            sel_rsn = st.selectbox(
                                "Alasan Skip:",
                                options=ALASAN_SKIP_QC,
                                index=ALASAN_SKIP_QC.index(cur_dec.get("skip_reason", "Statik"))
                                if cur_dec.get("skip_reason") in ALASAN_SKIP_QC else 0,
                                key=f"rsn_sc_{dec_key}"
                            )
                            cur_dec["skip_reason"] = sel_rsn

                    elif sel_mode == "SKIP_ALL":
                        c_sa1, c_sa2 = st.columns([1, 1.5])
                        with c_sa1:
                            sel_rsn_all = st.selectbox(
                                "Alasan Skip Global:",
                                options=ALASAN_SKIP_QC,
                                index=ALASAN_SKIP_QC.index(cur_dec.get("skip_reason", "Statik"))
                                if cur_dec.get("skip_reason") in ALASAN_SKIP_QC else 0,
                                key=f"rsn_sa_{dec_key}"
                            )
                            cur_dec["skip_reason"] = sel_rsn_all
                        with c_sa2:
                            cur_dec["skip_note"] = st.text_input(
                                "Keterangan Skip:",
                                value=cur_dec.get("skip_note", ""),
                                placeholder="Cth: Riwayat statik / penyok",
                                key=f"note_sa_{dec_key}"
                            )
                        cur_dec["lock_global_hold"] = st.checkbox(
                            "🔒 Kunci lot ini sebagai HOLD_GLOBAL di rak (jangan ditawarkan ke jadwal lain)",
                            value=bool(cur_dec.get("lock_global_hold", False)),
                            key=f"hold_sa_{dec_key}"
                        )

                    elif sel_mode == "WIP":
                        cur_dec["wip_note"] = st.text_input(
                            "Status WIP:",
                            value=cur_dec.get("wip_note", "wip mjs 14++"),
                            placeholder="Cth: wip mjs 14++",
                            key=f"wip_{dec_key}"
                        )

                    # Opsi Kode Rilis, Sampel QC & Syarat Muat untuk lot yang teralokasi
                    if sel_mode in ("APPROVE", "SKIP_CUST") and (ev["alloc_p"] > 0 or ev["alloc_d"] > 0):
                        alloc_str = ", ".join(
                            f"{a['cust']} ({a['p']}P" + (f"+{a['d']}{satuan_now}" if a['d'] > 0 else "") + ")"
                            for a in ev["alloc_breakdown"]
                        )
                        st.caption(f"🎯 **Pembagian Alokasi:** {alloc_str}")

                        c_ap1, c_ap2 = st.columns([1, 1.6])
                        with c_ap1:
                            cur_dec["kode_oke"] = st.text_input(
                                "Kode Rilis / OKE:",
                                value=cur_dec.get("kode_oke", ""),
                                placeholder="Cth: OKE 14 / OKE SORTIR",
                                key=f"kode_{dec_key}"
                            )
                        with c_ap2:
                            cur_dec["syarat_tags"] = st.multiselect(
                                "⚠️ Syarat / Instruksi Muat:",
                                options=PRESET_SYARAT_MUAT,
                                default=[t for t in (cur_dec.get("syarat_tags") or []) if t in PRESET_SYARAT_MUAT],
                                key=f"syr_{dec_key}"
                            )

                        c_sp1, c_sp2 = st.columns([1.1, 1.9])
                        with c_sp1:
                            need_smp = st.checkbox(
                                "🧪 Wajib Ambil Sampel QC",
                                value=bool(cur_dec.get("need_sample", False)),
                                key=f"chk_smp_{dec_key}"
                            )
                            cur_dec["need_sample"] = need_smp
                        with c_sp2:
                            if need_smp:
                                cur_dec["sample_preset"] = st.selectbox(
                                    "Jenis Uji Sampel:",
                                    options=PRESET_SAMPEL_QC,
                                    index=PRESET_SAMPEL_QC.index(cur_dec.get("sample_preset", PRESET_SAMPEL_QC[0]))
                                    if cur_dec.get("sample_preset") in PRESET_SAMPEL_QC else 0,
                                    key=f"pr_smp_{dec_key}"
                                )

                        if need_smp:
                            cur_dec["sample_detail"] = st.text_input(
                                "Detail Pengambilan Sampel (Shift / Palet / Parameter):",
                                value=cur_dec.get("sample_detail", ""),
                                placeholder="Cth: tgl 2 s.2,3 - Tgl 3 s.1 kadar air",
                                key=f"dtl_smp_{dec_key}"
                            )

                        cur_dec["custom_note"] = st.text_input(
                            "Catatan Tambahan Lot (Opsional):",
                            value=cur_dec.get("custom_note", ""),
                            placeholder="Cth: PET 13 Palet 1-10 -> PET 09 Palet 11-end shift",
                            key=f"cnote_{dec_key}"
                        )

                    st.session_state.rqc_decisions[dec_key] = cur_dec
                    ev["dec_obj"] = cur_dec

            # Simpan struktur pool untuk eksekusi simpan
            for ev in evaluated_lots:
                if "dec_obj" not in ev:
                    ev["dec_obj"] = st.session_state.rqc_decisions.get(ev["dec_key"], {"mode": "APPROVE"})

            pool_records_to_save.append({
                "Part Number": pn_now,
                "Nama Produk": nama_now,
                "Satuan": satuan_now,
                "orders": orders_list,
                "evaluated_lots": evaluated_lots,
                "rem_orders": rem_orders,
            })

    st.write("")
    if st.button("🛡️ SIMPAN & KUNCI APPROVAL QC UNTUK OUTBOUND", type="primary", use_container_width=True):
        with st.spinner("Mengunci alokasi lot Approved QC & menyinkronkan jadwal..."):
            try:
                undo_bak = simpan_approval_qc_ke_supabase(
                    jk_aktif=jk_aktif,
                    pool_records=pool_records_to_save,
                    operator_qc=st.session_state.operator,
                )

                # Susun notifikasi ringkas ke Telegram Outbound & PPIC
                tele_lines = []
                total_lot_app = 0
                for pr in pool_records_to_save:
                    app_evs = [
                        e for e in pr["evaluated_lots"]
                        if e["mode_dec"] in ("APPROVE", "SKIP_CUST") and (e["alloc_p"] > 0 or e["alloc_d"] > 0)
                    ]
                    if not app_evs:
                        continue
                    total_lot_app += len(app_evs)
                    tele_lines.append(f"\n📦 <b>{core.escape_html(pr['Nama Produk'])}</b>")
                    for ae in app_evs:
                        dec_o = ae["dec_obj"]
                        pec_s = f"+{ae['alloc_d']}{pr['Satuan']}" if ae["alloc_d"] > 0 else ""
                        kode_s = f" [{core.escape_html(dec_o.get('kode_oke', '').upper())}]" if dec_o.get("kode_oke") else ""
                        smp_s = " | 🧪 <b>WAJIB SAMPEL QC</b>" if dec_o.get("need_sample") else ""
                        syr_s = (
                            f" | ⚠️ <i>{core.escape_html(', '.join(dec_o.get('syarat_tags') or []))}</i>"
                            if dec_o.get("syarat_tags") else ""
                        )
                        tele_lines.append(
                            f"  • Rak <b>{ae['Lokasi']}</b> | Lot <code>{core.escape_html(ae['Lot Number'])}</code>: "
                            f"<b>{ae['alloc_p']}P{pec_s}</b>{kode_s}{smp_s}{syr_s}"
                        )

                if tele_lines:
                    pesan_tele = (
                        f"🛡️ <b>RELEASE & APPROVAL QC - RACK NAVIGATOR</b>\n"
                        f"━━━━━━━━━━━━━━━━━━\n"
                        f"📅 <b>Jadwal Kirim:</b> {core.escape_html(jk_aktif)}\n"
                        f"👤 <b>PIC QC:</b> {core.escape_html(st.session_state.operator)}\n"
                        f"✅ <b>Daftar Lot Siap Outbound:</b>" + "\n".join(tele_lines)
                    )
                    core.kirim_notif_telegram(pesan_tele)

                if hasattr(core.get_all_racking_data, "clear"):
                    core.get_all_racking_data.clear()

                msg_ok = f"Approval QC ({total_lot_app} lot) untuk jadwal {jk_aktif} berhasil dikunci."
                st.session_state.rqc_undo_payload = {
                    "msg": msg_ok,
                    "backup_kolom": undo_bak["backup_kolom"],
                    "backup_jadwal": undo_bak["backup_jadwal"],
                }
                st.toast(msg_ok, icon="✅")
                pindah_slide(1)
                st.rerun()

            except Exception as err_save:
                st.error(f"❌ Gagal menyimpan Approval QC: {err_save}")
