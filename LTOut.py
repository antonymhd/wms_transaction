# LTOut.py
import catatan_error as _err
import simpan_rak as _simpan
import streamlit as st
import aturan_kemasan as _ak
import pandas as pd
import re
import copy
from datetime import datetime, timedelta, timezone
import json
import time
from supabase import create_client
import wms_core as core
import hold_lot as _hold
from wms_core.db_store import hapus_draft_inbound, muat_draft_inbound
from wms_core.ui import render_alur_inbound_terpadu, render_pemilihan_produk

st.set_page_config(
    page_title="Outbound",
    layout="wide",
    initial_sidebar_state="collapsed"
)
core.inject_custom_css(
    accent_color="#2563EB",
    accent_border="#3B82F6",
    accent_bg_rgba="rgba(37, 99, 235, 0.1)"
)

st.markdown("""
    <style>
        div[data-testid="stNumberInput"] input {
            font-size: 26px !important;
            font-weight: 700 !important;
            text-align: center !important;
            min-height: 56px !important;
        }
    </style>
""", unsafe_allow_html=True)

PREFIX_APP = "OUT"
OPERATOR_OUTBOUND = ["Maheswara", "Amir", "Bakir", "Danny", "Joko", "Abdul"]
KOLOM_RAK = ["A", "B", "C", "D", "E", "F", "G"]
TBL_STOK_RAK = getattr(core, "TBL_STOK_RAK", getattr(core, "NAMA_TABEL", "uji_coba_rak"))

df_master = core.load_master_data()

DEFAULT_STATE = {
    'slide': 0,
    'mode_transaksi': "OUTBOUND",
    'input_baris_temp': 1,
    'pilih_kolom': None,
    'pilih_baris': None,
    'kategori': None,
    'gramasi': None,
    'item': None,
    'pilih_part': None,
    'pilih_lot': None,
    'pilih_catatan_rak': None,
    'pilih_campur_detail': None,
    'pilih_campur_pairs': None,
    'pilih_akses': None,
    'max_pallet': None,
    'max_dus': None,
    'max_eceran': None,
    'operator': None,
    'undo_record': None,
    'inbound_draft': None,
    '_draft_checked_out': False,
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
for key, def_val in DEFAULT_STATE.items():
    if key not in st.session_state:
        st.session_state[key] = def_val

RESET_KEYS_ALL = [
    'pilih_kolom', 'pilih_baris', 'kategori', 'gramasi', 'item', 'pilih_part',
    'pilih_lot', 'pilih_catatan_rak', 'pilih_campur_detail', 'pilih_campur_pairs', 'pilih_akses',
    'max_pallet', 'max_dus', 'max_eceran',
    'mode_transaksi', 'in_cart', 'in_jenis_inbound', 'in_lot', 'in_qty_p',
    'in_qty_c', 'in_tipe_c', 'in_sisi_masuk', 'in_rak_skip', 'alokasi_terpilih',
    'inbound_draft', '_draft_checked_out', '_last_draft_sig'
]

# Lebar halaman dinamis: melebar saat 2 item Bongkaran di Slide 6/7, ramping (centered) untuk lainnya
is_side_by_side = (
    st.session_state.get("mode_transaksi") == "BONGKARAN"
    and st.session_state.get("slide") in (6, 7)
    and len(st.session_state.get("in_cart") or []) >= 2
)
max_w_css = "1320px" if is_side_by_side else "760px"
st.markdown(
    f"""
    <style>
        .block-container {{
            max-width: {max_w_css} !important;
            padding-top: 1.5rem !important;
            margin: 0 auto !important;
        }}
    </style>
    """,
    unsafe_allow_html=True,
)


# ==========================================================
# HELPER SUPABASE UNTUK OUTBOUND LANGSUNG (ARUS KELUAR)
# ==========================================================
def get_sb_client():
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


def safe_int(val, default=0):
    if val is None or isinstance(val, bool):
        return int(default)
    num = pd.to_numeric(val, errors="coerce")
    return int(default) if pd.isna(num) else int(round(float(num)))


def safe_float(val, default=0.0):
    if val is None or isinstance(val, bool):
        return float(default)
    num = pd.to_numeric(val, errors="coerce")
    return float(default) if pd.isna(num) else float(num)


def is_rack_exist(kolom: str, baris: int) -> bool:
    if kolom == "F" and baris < 5:
        return False
    if kolom == "G" and baris < 17:
        return False
    return True


def strip_bayangan_tag(cat_str) -> str:
    return re.sub(
        r"\[BAYANGAN\s*-\s*OVERCAPACITY\]\s*",
        "",
        core.clean_str(cat_str),
        flags=re.IGNORECASE,
    ).strip()


def parse_tag_campur_2_lot(catatan_str: str) -> list:
    """Mengekstrak komposisi [(lot_lama, qty_lama), (lot_baru, qty_baru)] dari tag `[CAMPUR 2 LOT: ...]`."""
    s = core.clean_str(catatan_str)
    if not s:
        return []
    # Format standar: [CAMPUR 2 LOT: A=x + B=y]; format lama hasil inbound: [CAMPUR 2 LOT: A=x | B=y]
    m = re.search(r'\[CAMPUR\s*2\s*LOT\s*:\s*([^\]]+)\]', s, flags=re.IGNORECASE)
    if not m:
        return []
    hasil = []
    for seg in re.split(r'\s*[|+]\s*', m.group(1)):
        if "=" in seg:
            lot_part, qty_part = seg.rsplit("=", 1)
            lot_c = core.clean_str(lot_part)
            if lot_c:
                hasil.append((lot_c, safe_int(qty_part, 0)))
    return hasil


def strip_tag_campur_2_lot(catatan_str: str) -> str:
    """Menghapus tag `[CAMPUR 2 LOT: ...]` dari teks catatan rak."""
    s = core.clean_str(catatan_str)
    if not s:
        return ""
    cleaned = re.sub(r'\[CAMPUR 2 LOT:[^\]]+\]', '', s, flags=re.IGNORECASE)
    return re.sub(r'\s*\|\s*\|\s*', ' | ', cleaned).strip(" |").strip()


def _sesuaikan_sisa_slot_campur_2_lot(slot: dict, qty_diambil: int, sisa_slot_d: int):
    """Memperbarui Lot Number & tag `[CAMPUR 2 LOT: ...]` jika palet campur hanya diambil sebagian."""
    cat_lama = core.clean_str(slot.get("Catatan"))
    pairs = parse_tag_campur_2_lot(cat_lama)
    if len(pairs) != 2:
        return

    (lot_1, qty_1), (lot_2, qty_2) = pairs
    if qty_diambil >= qty_1:
        # Lot terlama habis; sisa pecahan sepenuhnya berasal dari lot kedua
        slot["Lot Number"] = lot_2
        slot["Catatan"] = strip_tag_campur_2_lot(cat_lama)
    else:
        sisa_1 = max(0, qty_1 - qty_diambil)
        sisa_2 = max(0, sisa_slot_d - sisa_1)
        tag_baru = f"[CAMPUR 2 LOT: {lot_1}={sisa_1} + {lot_2}={sisa_2}]"
        slot["Catatan"] = re.sub(
            r'\[CAMPUR 2 LOT:[^\]]+\]',
            tag_baru,
            cat_lama,
            flags=re.IGNORECASE,
        )


def parse_ket_detail(ket_str):
    s = core.clean_str(ket_str).lower()
    m_pec = re.search(r'pecahan\s*:?\s*(\d+)', s)
    if not m_pec:
        m_pec = re.search(r'(\d+)\s*(?:dus|box|sak|sac|impraboard|impra)', s)
    m_ec = re.search(r'eceran\s*:?\s*(\d+)', s)
    if not m_ec:
        m_ec = re.search(r'(\d+)\s*pcs', s)
    return (int(m_pec.group(1)) if m_pec else 0, int(m_ec.group(1)) if m_ec else 0)


def parse_slot_qty(ket_str):
    """Mengembalikan (is_utuh, jml_pecahan, jml_eceran) secara konsisten untuk 1 slot palet."""
    s = core.clean_str(ket_str).lower()
    if not s or s in ("nan", "none", "-", "utuh", "full"):
        return 1, 0, 0
    pec, ec = parse_ket_detail(s)
    if pec > 0 or ec > 0 or "pecahan" in s or "eceran" in s:
        return 0, pec, ec
    return 1, 0, 0


def format_ket_detail(pecahan: int, eceran: int, satuan: str = "qty") -> str:
    parts = []
    if pecahan > 0:
        parts.append(f"Pecahan: {safe_int(pecahan)} {satuan}")
    if eceran > 0:
        parts.append(f"Eceran: {safe_int(eceran)} pcs")
    return " | ".join(parts)


def get_max_slot_baris(kolom_id: str, baris_num: int, records_baris: list) -> int:
    if kolom_id == "S":
        return 999
    valid_parts = [
        core.clean_str(d.get("Part Number")).upper()
        for d in records_baris
        if core.clean_str(d.get("Part Number")) != ""
    ]
    is_all_box = bool(valid_parts) and all(_ak.is_kapasitas_dus(pn) for pn in valid_parts)
    if is_all_box:
        return 32 if baris_num <= 16 else 46
    return 31 if baris_num <= 16 else 44


def reindex_baris_dan_bayangan(records_baris: list, kolom_id: str, baris_num: int) -> list:
    max_slot = get_max_slot_baris(kolom_id, baris_num, records_baris)
    result = []
    for idx, orig in enumerate(records_baris, start=1):
        item = copy.deepcopy(orig)
        item["Kolom"] = kolom_id
        item["Baris"] = float(baris_num)
        item["Pallet Ke"] = float(idx)
        item["Keterangan"] = core.clean_str(item.get("Keterangan"))
        item["Approval QC"] = core.clean_str(item.get("Approval QC"))
        item["Jadwal Kirim"] = core.clean_str(item.get("Jadwal Kirim"))
        item["Target Penerima"] = core.clean_str(item.get("Target Penerima"))
        cat_lama = core.clean_str(item.get("Catatan"))
        if idx > max_slot and "BAYANGAN" not in cat_lama.upper():
            item["Catatan"] = f"[BAYANGAN - OVERCAPACITY] {cat_lama}".strip()
        elif idx <= max_slot and "BAYANGAN" in cat_lama.upper():
            item["Catatan"] = strip_bayangan_tag(cat_lama)
        else:
            item["Catatan"] = cat_lama
        result.append(item)
    return result


def db_row_to_app(row: dict) -> dict:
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


def app_to_db_row(item: dict, kolom_fallback: str) -> dict:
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


def load_kolom_sb(sb, kolom_id: str) -> tuple[list, str]:
    kol = core.clean_str(kolom_id).upper()
    semua = []
    step = 1000
    start = 0
    while True:
        res = (
            sb.table(TBL_STOK_RAK)
            .select("*")
            .eq("kolom", kol)
            .order("baris", desc=False)
            .order("pallet_ke", desc=False)
            .range(start, start + step - 1)
            .execute()
        )
        batch = res.data or []
        semua.extend(db_row_to_app(r) for r in batch)
        if len(batch) < step:
            break
        start += step
    stamps = [core.clean_str(d.get("Updated At")) for d in semua if core.clean_str(d.get("Updated At"))]
    ver = max(stamps) if stamps else ""
    return semua, ver


def save_kolom_sb(sb, kolom_id: str, records_list: list, expected_ver: str = None):
    kol = core.clean_str(kolom_id).upper()
    if expected_ver is not None:
        chk = (
            sb.table(TBL_STOK_RAK)
            .select("updated_at")
            .eq("kolom", kol)
            .order("updated_at", desc=True)
            .limit(1)
            .execute()
        )
        cur_rows = chk.data or []
        cur_ver = core.clean_str(cur_rows[0].get("updated_at")) if cur_rows else ""
        if cur_ver and expected_ver and cur_ver != expected_ver:
            raise ValueError(
                f"Data pada Kolom {kol} baru saja diperbarui oleh operator lain. Silakan muat ulang dan coba lagi."
            )

    rows_map = {}
    for item in records_list:
        if core.clean_str(item.get("Part Number")) == "":
            continue
        db_r = app_to_db_row(item, kol)
        if db_r["baris"] > 0 and db_r["pallet_ke"] > 0:
            rows_map[(db_r["baris"], db_r["pallet_ke"])] = db_r

    payload = list(rows_map.values())
    if not payload:
        sb.table(TBL_STOK_RAK).delete().eq("kolom", kol).execute()
        return

    for i in range(0, len(payload), 500):
        sb.table(TBL_STOK_RAK).upsert(payload[i:i + 500], on_conflict="kolom,baris,pallet_ke").execute()

    ex_res = sb.table(TBL_STOK_RAK).select("id,baris,pallet_ke").eq("kolom", kol).execute()
    ids_del = [
        r["id"] for r in (ex_res.data or [])
        if (safe_int(r["baris"]), safe_int(r["pallet_ke"])) not in rows_map
    ]
    for i in range(0, len(ids_del), 200):
        sb.table(TBL_STOK_RAK).delete().in_("id", ids_del[i:i + 200]).execute()


def proses_outbound_langsung_supabase(
    k_asal: str,
    b_asal: int,
    lot_target: str,
    part_target: str,
    nama_item: str,
    sisa_p: int,
    sisa_d: int,
    sisa_ec: int,
    catatan_rak_lama: str,
    satuan: str = "Dus",
    qty_unit_diambil: int = 0,
    info_out: dict = None,
) -> dict:
    """Memotong stok langsung pada rak asal (A-G) untuk arus KELUAR tanpa melalui Staging S-1."""
    sb = get_sb_client()
    fresh_asal, ver_asal = load_kolom_sb(sb, k_asal)

    work_asal = copy.deepcopy(fresh_asal)
    baris_records = [
        d for d in work_asal
        if safe_int(d.get("Baris")) == safe_int(b_asal)
        and core.clean_str(d.get("Part Number")) != ""
    ]
    lain_asal = [d for d in work_asal if safe_int(d.get("Baris")) != safe_int(b_asal)]

    part_clean = core.clean_str(part_target).upper()
    lot_clean = core.clean_str(lot_target)
    cat_base_clean = strip_bayangan_tag(catatan_rak_lama)

    matching_slots = [
        d for d in baris_records
        if core.clean_str(d.get("Part Number")).upper() == part_clean
        and core.clean_str(d.get("Lot Number")) == lot_clean
        and strip_bayangan_tag(d.get("Catatan")) == cat_base_clean
    ]
    if not matching_slots:
        matching_slots = [
            d for d in baris_records
            if core.clean_str(d.get("Part Number")).upper() == part_clean
            and core.clean_str(d.get("Lot Number")) == lot_clean
        ]

    if not matching_slots:
        raise ValueError(f"Stok {nama_item} (Lot {lot_clean}) tidak lagi ditemukan di Rak {k_asal}-{b_asal}.")

    # Aturan sisi ambil (wms_core): lorong 1 jenis item -> DEPAN (FIFO);
    # lorong campur -> sisi dengan penghalang paling sedikit (BELAKANG ditoleransi selama transisi)
    info_sisi = core.tentukan_sisi_ambil(
        [(d.get("Pallet Ke"), d.get("Part Number")) for d in baris_records],
        [d.get("Pallet Ke") for d in matching_slots],
    )
    if info_out is not None:
        info_out.update(info_sisi)
    dari_belakang = info_sisi["sisi"] == "BELAKANG"
    # Urutan slot yang DIKELUARKAN lebih dulu: dari sisi ambil
    matching_sorted = sorted(
        matching_slots,
        key=lambda x: safe_float(x.get("Pallet Ke"), 0.0),
        reverse=dari_belakang,
    )
    slot_pecahan_sisa = 1 if (sisa_d > 0 or sisa_ec > 0) else 0
    total_slot_sisa = int(sisa_p) + slot_pecahan_sisa

    target_ids = {id(x) for x in matching_slots}
    updated_baris = []

    if total_slot_sisa <= 0:
        # Seluruh stok lot ini habis dikeluarkan
        for slot in sorted(baris_records, key=lambda x: safe_float(x.get("Pallet Ke"), 0.0)):
            if id(slot) not in target_ids:
                updated_baris.append(slot)
    elif total_slot_sisa <= len(matching_sorted):
        # Sebagian stok dikeluarkan dari sisi luar lorong
        out_qty = len(matching_sorted) - total_slot_sisa
        pallets_to_remove = {safe_float(x.get("Pallet Ke"), 0.0) for x in matching_sorted[:out_qty]}
        remaining_matching = [
            x for x in matching_sorted if safe_float(x.get("Pallet Ke"), 0.0) not in pallets_to_remove
        ]
        # Slot sisa yang menjadi pecahan = slot sisa terdekat dengan sisi ambil
        if dari_belakang:
            max_sisa_pallet_ke = max((safe_float(x.get("Pallet Ke"), 0.0) for x in remaining_matching), default=None)
        else:
            max_sisa_pallet_ke = min((safe_float(x.get("Pallet Ke"), 0.0) for x in remaining_matching), default=None)

        for slot in sorted(baris_records, key=lambda x: safe_float(x.get("Pallet Ke"), 0.0)):
            if id(slot) in target_ids:
                p_ke = safe_float(slot.get("Pallet Ke"), 0.0)
                if p_ke in pallets_to_remove:
                    continue
                if slot_pecahan_sisa == 1 and max_sisa_pallet_ke is not None and p_ke == max_sisa_pallet_ke:
                    slot["Keterangan"] = format_ket_detail(sisa_d, sisa_ec, satuan)
                    if qty_unit_diambil > 0:
                        _sesuaikan_sisa_slot_campur_2_lot(slot, qty_unit_diambil, sisa_d)
                else:
                    slot["Keterangan"] = ""
            updated_baris.append(slot)
    else:
        # Koreksi fisik sisa menghasilkan jumlah palet/pecahan lebih banyak daripada catatan awal
        inserted_group = False
        template_slot = copy.deepcopy(matching_sorted[-1])
        new_group_slots = []
        for _ in range(int(sisa_p)):
            s_utuh = copy.deepcopy(template_slot)
            s_utuh["Keterangan"] = ""
            new_group_slots.append(s_utuh)
        if slot_pecahan_sisa == 1:
            s_pec = copy.deepcopy(template_slot)
            s_pec["Keterangan"] = format_ket_detail(sisa_d, sisa_ec, satuan)
            if qty_unit_diambil > 0:
                _sesuaikan_sisa_slot_campur_2_lot(s_pec, qty_unit_diambil, sisa_d)
            new_group_slots.append(s_pec)

        for slot in sorted(baris_records, key=lambda x: safe_float(x.get("Pallet Ke"), 0.0)):
            if id(slot) in target_ids:
                if not inserted_group:
                    updated_baris.extend(new_group_slots)
                    inserted_group = True
                continue
            updated_baris.append(slot)

    final_baris_asal = reindex_baris_dan_bayangan(updated_baris, k_asal, b_asal)
    # Hanya lorong ini yang ditulis; ditolak bila isinya sudah diubah orang lain sejak dibaca
    def _db(records):
        return _simpan.ringkas([app_to_db_row(d, k_asal) for d in records if core.clean_str(d.get("Part Number"))])
    _simpan.simpan(
        sb, TBL_STOK_RAK, [(core.clean_str(k_asal).upper(), _db(fresh_asal), _db(lain_asal + final_baris_asal))],
        bersih=lambda r: app_to_db_row(db_row_to_app(r), r.get("kolom")),
    )

    return {
        k_asal: copy.deepcopy(fresh_asal),
    }


# ==========================================================
# SISIPKAN DARI LUAR RAK (BARANG LANGSUNG DARI PRODUKSI, TANPA INBOUND)
# ==========================================================
# Sama sifatnya dengan outbound LTOut biasa: TANPA approval QC & tanpa jadwal.
# Barang dimuat langsung dari produksi (tidak pernah masuk rak), jadi stok rak TIDAK berubah.
# Tercatat KELUAR dengan lokasi "PRODUKSI" -> di laporan pengiriman sumbernya "Produksi Langsung"
# dan tujuannya "Tanpa Jadwal (LTOut) — <catatan>", sama seperti outbound LTOut biasa.
JENIS_LOG_SISIPAN_LTOUT = "OUTBOUND LANGSUNG (PRODUKSI LANGSUNG)"
ZONA_WIB_LTOUT = timezone(timedelta(hours=7))
def konversi_item_ltout(part_number: str, nama_item: str) -> dict:
    """Konversi palet/pecahan/pcs dari Master Produk (rumus sama dengan slide 3 LTOut)."""
    pn = core.clean_str(part_number).upper()
    row_m = pd.DataFrame()
    if not df_master.empty:
        if 'Part Number' in df_master.columns and pn:
            row_m = df_master[df_master['Part Number'].apply(core.clean_str).str.upper() == pn]
        if row_m.empty and 'Nama Barang' in df_master.columns:
            row_m = df_master[df_master['Nama Barang'].apply(core.clean_str) == core.clean_str(nama_item)]
    r0 = row_m.iloc[0] if not row_m.empty else {}
    total_pcs_pallet = safe_int(r0.get('Total_Pcs_Pallet'), 0) if len(row_m) else 0
    if total_pcs_pallet <= 0 and len(row_m):
        total_pcs_pallet = safe_int(r0.get('Isi 1 Pallet (pcs)'), 1)
    total_pcs_pallet = max(1, total_pcs_pallet)
    pcs_per_box = safe_int(r0.get('Pcs_Per_Box'), 0) if len(row_m) else 0
    if pcs_per_box <= 0 and len(row_m):
        pcs_per_box = safe_int(r0.get('Box / Pallet'), 1)
    pcs_per_sac = safe_int(r0.get('Pcs_Per_Sac'), 0) if len(row_m) else 0
    if pcs_per_sac <= 0 and len(row_m):
        pcs_per_sac = safe_int(r0.get('Sac / Pallet'), 1)
    satuan = core.get_satuan_kemasan(pn) or "Dus"
    pcs_per_pecahan = max(1, pcs_per_sac if satuan.lower() == "sak" else pcs_per_box)
    return {
        "satuan": satuan,
        "pcs_pallet": total_pcs_pallet,
        "pcs_pecahan": pcs_per_pecahan,
        "unit_per_palet": max(1, total_pcs_pallet // pcs_per_pecahan),
    }


def catat_sisipan_ltout(entries: list, catatan: str, operator_name: str) -> list:
    """Catat KELUAR langsung dari produksi (tanpa inbound, tanpa QC). Return: daftar log_id."""
    sb = get_sb_client()
    log_ids = []
    for ent in entries:
        sat_k = (core.clean_str(ent.get("Satuan")) or "dus")[0].upper()
        teks = (
            f"Op: {operator_name} | Sisipan Langsung dari Produksi (tanpa inbound): "
            f"{safe_int(ent.get('Turun_P'), 0)}P {safe_int(ent.get('Turun_D'), 0)}{sat_k} "
            f"(Lot {ent.get('Lot Number', '-')})"
            + (f" | Catatan: {core.clean_str(catatan)}" if core.clean_str(catatan) else "")
        )
        row_log = {
            "waktu_transaksi": datetime.now(timezone.utc).isoformat(),
            "arus": "KELUAR",
            "jenis_transaksi": JENIS_LOG_SISIPAN_LTOUT,
            "lokasi_rak": "PRODUKSI",
            "kolom": "PRODUKSI",
            "baris": 0,
            "part_number": core.clean_str(ent.get("Part Number")).upper(),
            "nama_produk": core.clean_str(ent.get("Nama Produk")),
            "lot_number": core.clean_str(ent.get("Lot Number")) or "-",
            "mutasi_pallet": safe_int(ent.get("Turun_P"), 0),
            "mutasi_pecahan": safe_int(ent.get("Turun_D"), 0),
            "mutasi_eceran": 0,
            "total_pcs": safe_int(ent.get("Total_Pcs"), 0),
            "tujuan_kategori": "OUTBOUND LANGSUNG",
            "detail_sistem": teks,
            "operator": core.clean_str(operator_name) or "Operator Outbound",
            "keterangan": teks,
        }
        res_l = sb.table(core.DB_LOG_MUTASI).insert(row_log).execute()
        log_id = (res_l.data or [{}])[0].get("id")
        if log_id is not None:
            log_ids.append(log_id)
    return log_ids


def batalkan_sisipan_ltout(log_ids: list):
    """Batal: log diubah jadi arus KOREKSI [DIBATALKAN UNDO] (jejak audit tetap ada)."""
    sb = get_sb_client()
    for lid in [i for i in (log_ids or []) if i is not None]:
        res = sb.table(core.DB_LOG_MUTASI).select("id,jenis_transaksi").eq("id", lid).execute()
        for r in (res.data or []):
            jenis_lama = core.clean_str(r.get("jenis_transaksi"))
            if "DIBATALKAN UNDO" not in jenis_lama.upper():
                sb.table(core.DB_LOG_MUTASI).update({
                    "arus": "KOREKSI", "jenis_transaksi": f"{jenis_lama} [DIBATALKAN UNDO]",
                }).eq("id", lid).execute()


def render_sisipan_luar_rak_ltout():
    """Layar: barang dimuat langsung dari produksi (tidak lewat rak)."""
    if st.button("🔙 KEMBALI KE MENU OUTBOUND", key="btn_back_sisipan_ltout"):
        st.session_state.mode_transaksi = "OUTBOUND"
        pindah_slide(1)
        st.rerun()

    st.markdown("### 🏭 Sisipkan dari Luar Rak (Langsung dari Produksi)")
    st.caption(
        "Untuk barang yang dimuat **langsung dari produksi tanpa inbound** (tidak pernah masuk rak). "
        "**Stok rak tidak berubah.** Sama seperti outbound LTOut biasa: tanpa jadwal & tanpa approval QC."
    )

    hasil = st.session_state.get("sisipan_ltout_terakhir")
    if hasil:
        with st.container(border=True):
            st.success(hasil["msg"])
            if st.button("↩️ BATALKAN SISIPAN INI (salah input)", key="btn_batal_sisipan_ltout"):
                try:
                    batalkan_sisipan_ltout(hasil.get("log_ids"))
                    core.kirim_notif_telegram(
                        f"↩️ <b>SISIPAN LUAR RAK DIBATALKAN</b>\n👤 {core.escape_html(st.session_state.operator)}\n"
                        f"{core.escape_html(hasil['msg'])}"
                    )
                    st.session_state.sisipan_ltout_terakhir = None
                    st.toast("Sisipan dibatalkan.", icon="↩️")
                    st.rerun()
                except Exception as e_bt:
                    _err.catat("LTOut.py · render_sisipan_luar_rak_ltout", e_bt)
                    st.error(f"❌ Gagal membatalkan: {e_bt}")

    hari_ini = datetime.now(ZONA_WIB_LTOUT).date()
    peta_item = {}
    if not df_master.empty and 'Part Number' in df_master.columns:
        for _, r_m in df_master.iterrows():
            pn_m = _ak.bersihkan_part(r_m.get('Part Number'))
            nm_m = core.clean_str(r_m.get('Nama Barang'))
            if pn_m and nm_m:
                peta_item[_ak.label_part(pn_m, nm_m)] = (pn_m, nm_m, core.clean_str(r_m.get('Kategori')))

    with st.container(border=True):
        st.markdown("**1. Item & Lot Produksi**")
        pilih_lbl = st.selectbox("Item", ["-- Pilih Item --"] + sorted(peta_item.keys()), key="sisip_lt_item")
        if pilih_lbl not in peta_item:
            st.info("Pilih item yang dimuat langsung dari produksi.")
            return
        pn_k, nm_k, kat_k = peta_item[pilih_lbl]
        kv = konversi_item_ltout(pn_k, nm_k)
        sat_k, upp_k = kv["satuan"], kv["unit_per_palet"]
        st.caption(f"{_ak.badge_kemasan(pn_k)} | 1 palet = {upp_k} {sat_k} = {kv['pcs_pallet']:,} pcs")

        jml_lot = st.radio("Jumlah lot berbeda", [1, 2, 3], horizontal=True, key="sisip_lt_jml_lot")
        entri, err = [], []
        for i_l in range(int(jml_lot)):
            kp = f"sisip_lt_{i_l}"
            st.markdown(f"**Lot {i_l + 1}**")
            c1, c2, c3, c4 = st.columns(4)
            mesin = c1.selectbox("Mesin", ["1", "2", "3", "4", "5", "6"], key=f"{kp}_m")
            grup = c2.selectbox("Grup", ["A", "B", "C", "D"], key=f"{kp}_g")
            shift = c3.selectbox("Shift", ["1", "2", "3"], key=f"{kp}_s")
            tgl_p = c4.date_input("Tgl Produksi", value=hari_ini, max_value=hari_ini, key=f"{kp}_t")
            lot_l = f"{mesin}{grup}{shift}{tgl_p.strftime('%d%m%y')}"
            st.markdown(core.badge_hari_produksi_html(lot_l), unsafe_allow_html=True)
            if (hari_ini - tgl_p).days > 1:
                st.warning("⚠️ Tanggal produksi lebih lama dari kemarin. Barang lama seharusnya sudah ada di rak — pastikan ini memang hasil produksi baru.")
            q1, q2 = st.columns(2)
            qp = int(q1.number_input("Palet Utuh", min_value=0, step=1, value=0, key=f"{kp}_p"))
            qd = int(q2.number_input(f"Pecahan ({sat_k})", min_value=0, max_value=max(upp_k - 1, 0), step=1, value=0, key=f"{kp}_d"))
            if qp > 0 or qd > 0:
                entri.append({
                    "Part Number": pn_k, "Nama Produk": nm_k, "Kategori": kat_k, "Lot Number": lot_l,
                    "Turun_P": qp, "Turun_D": qd, "Satuan": sat_k,
                    "Total_Pcs": qp * kv["pcs_pallet"] + qd * kv["pcs_pecahan"],
                })
        lots = [e["Lot Number"] for e in entri]
        if len(lots) != len(set(lots)):
            err.append("Ada lot yang sama diinput lebih dari sekali.")
        if not entri:
            err.append("Isi qty palet/pecahan minimal pada 1 lot.")

    catatan_sp = core.clean_str(st.text_input(
        "Nama Customer / Keterangan (wajib)", placeholder="Cth: PT Dalwa — DO 12345", key="sisip_lt_catatan"
    ))
    if not catatan_sp:
        err.append("Isi Nama Customer / Keterangan (tampil di laporan pengiriman).")

    for e_msg in err:
        st.error(f"❌ {e_msg}") if e_msg != "Isi qty palet/pecahan minimal pada 1 lot." else st.info(e_msg)

    sig = json.dumps([catatan_sp, entri], sort_keys=True, default=str)
    kunci = st.session_state.get("_sisip_lt_kunci") or {}
    baru_dikirim = kunci.get("sig") == sig and (time.time() - float(kunci.get("waktu", 0))) < 90
    if baru_dikirim:
        st.warning("⏳ Sisipan yang sama baru saja dicatat. Cek pesan di atas agar tidak tercatat DOBEL.")

    if st.button("✅ CATAT SISIPAN DARI LUAR RAK", type="primary", width="stretch",
                 disabled=bool(err) or baru_dikirim, key="btn_catat_sisipan_ltout") and not err and not baru_dikirim:
        st.session_state["_sisip_lt_kunci"] = {"sig": sig, "waktu": time.time()}
        with st.spinner("Mencatat sisipan dari luar rak..."):
            try:
                log_ids = catat_sisipan_ltout(entri, catatan_sp, st.session_state.operator)
                baris = [
                    f"{e['Nama Produk']} ({e['Part Number']}) • Lot {e['Lot Number']} • "
                    f"{e['Turun_P']} Palet" + (f" + {e['Turun_D']} {e['Satuan']}" if e['Turun_D'] else "")
                    + f" ({e['Total_Pcs']:,} pcs)"
                    for e in entri
                ]
                msg = (
                    f"🏭 **Sisipan langsung dari produksi tercatat KELUAR**"
                    + (f" — {catatan_sp}" if catatan_sp else "") + "  \n"
                    + "  \n".join(f"• {b}" for b in baris)
                    + f"  \n👤 {st.session_state.operator}"
                )
                core.kirim_notif_telegram(
                    f"🏭 <b>OUTBOUND LANGSUNG DARI PRODUKSI (LTOut, tanpa inbound)</b>\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    + (f"🏢 <b>Customer / Keterangan:</b> {core.escape_html(catatan_sp)}\n" if catatan_sp else "")
                    + f"👤 <b>Operator:</b> {core.escape_html(st.session_state.operator)}\n"
                    + "\n".join(f"• {core.escape_html(b)}" for b in baris)
                )
                st.session_state.sisipan_ltout_terakhir = {"msg": msg, "log_ids": log_ids}
                for i_l in range(3):
                    for suf in ("_p", "_d"):
                        st.session_state.pop(f"sisip_lt_{i_l}{suf}", None)
                st.rerun()
            except Exception as e_sp:
                _err.catat("LTOut.py · render_sisipan_luar_rak_ltout", e_sp)
                st.session_state["_sisip_lt_kunci"] = None
                st.error(f"❌ Gagal mencatat sisipan: {e_sp}")


def pindah_slide(tujuan):
    st.session_state.slide = tujuan


def masuk_operator_tanpa_pin(nama_op):
    st.session_state.operator = nama_op
    st.session_state.mode_transaksi = "OUTBOUND"
    core.muat_undo_firestore(PREFIX_APP, nama_op)
    muat_draft_inbound(PREFIX_APP, nama_op)
    st.session_state._draft_checked_out = True
    pindah_slide(1)
    st.rerun()


# ==========================================================
# SLIDE 0: PILIH OPERATOR BERTUGAS (1-TAP TANPA PIN)
# ==========================================================
if st.session_state.slide == 0:
    st.markdown("""
        <div class="db-info-box" style="text-align: center;">
            <div style="font-size: 18px; font-weight: bold; color: #2563EB;">
                🧭 Outbound Racking HDI
            </div>
            <div style="font-size: 13px; opacity: 0.8; margin-top: 4px;">
                Pilih Operator Forklift yang Bertugas
            </div>
        </div>
    """, unsafe_allow_html=True)

    st.markdown('<div class="btn-center">', unsafe_allow_html=True)
    for i in range(0, len(OPERATOR_OUTBOUND), 2):
        cols = st.columns(2)
        with cols[0]:
            op1 = OPERATOR_OUTBOUND[i]
            if st.button(f"👤 {op1}", key=f"op_{PREFIX_APP}_{op1}", width="stretch"):
                masuk_operator_tanpa_pin(op1)
        if i + 1 < len(OPERATOR_OUTBOUND):
            with cols[1]:
                op2 = OPERATOR_OUTBOUND[i + 1]
                if st.button(f"👤 {op2}", key=f"op_{PREFIX_APP}_{op2}", width="stretch"):
                    masuk_operator_tanpa_pin(op2)
    st.markdown('</div>', unsafe_allow_html=True)

    st.write("")
    with st.expander("➕ Operator Pengganti / Lainnya"):
        op_manual = st.text_input("Ketik Nama Operator", placeholder="Masukkan nama...")
        if st.button("MASUK DENGAN NAMA INI", type="primary", width="stretch"):
            if op_manual.strip():
                masuk_operator_tanpa_pin(op_manual.strip().title())
            else:
                st.warning("Nama operator tidak boleh kosong.")
    st.stop()

# ==========================================================
# HEADER STATUS, NOTIFIKASI UNDO & PROGRESS BAR
# ==========================================================
if st.session_state.slide == 1:
    st.session_state.mode_transaksi = "OUTBOUND"

is_bongkaran_mode = (st.session_state.get("mode_transaksi") == "BONGKARAN")
badge_aktif = (
    "  |  <span style='color:#0284C7;font-weight:bold;'>🚛 INBOUND BONGKARAN</span>"
    if is_bongkaran_mode
    else "  |  <span style='color:#2563EB;font-weight:bold;'>📤 OUTBOUND LANGSUNG</span>"
)

core.render_header_dan_undo(
    app_title="RMS HDI MJS · Outbound",
    accent_color="#2563EB",
    prefix_app=PREFIX_APP,
    mode_badge=badge_aktif,
    reset_keys=RESET_KEYS_ALL
)
core.render_progress_bar(
    st.session_state.slide,
    "BONGKARAN" if is_bongkaran_mode else "OUTBOUND"
)

# ==========================================================
# SLIDE 1: MENU BONGKARAN + INPUT NOMOR BARIS (1-28) & PILIH KOLOM (A-G)
# ==========================================================
if st.session_state.slide == 1:
    if st.session_state.get("operator") and not st.session_state.get("_draft_checked_out"):
        muat_draft_inbound(PREFIX_APP, st.session_state.operator)
        st.session_state._draft_checked_out = True

    draft_inb = st.session_state.get("inbound_draft")
    if draft_inb and (draft_inb.get("in_cart") or draft_inb.get("item")):
        cart_list = draft_inb.get("in_cart") or [draft_inb]
        first_item = cart_list[0]
        item_label_dr = first_item.get("item") or draft_inb.get("item") or "-"
        lot_label_dr = first_item.get("in_lot") or draft_inb.get("in_lot") or "-"
        extra_dr = f" (+{len(cart_list) - 1} item lain)" if len(cart_list) > 1 else ""

        with st.container(border=True):
            st.info(
                f"💾 **Ada Draft Inbound Bongkaran Belum Selesai:** "
                f"**{item_label_dr}**{extra_dr} (Lot: `{lot_label_dr}`)"
            )
            c_dr1, c_dr2 = st.columns([2.5, 1.2])
            with c_dr1:
                if st.button("▶️ LANJUTKAN BONGKARAN", type="primary", width="stretch", key="btn_resume_bongkaran_ltout"):
                    st.session_state.mode_transaksi = "BONGKARAN"
                    st.session_state.in_jenis_inbound = "BONGKARAN"
                    st.session_state.in_cart = draft_inb.get("in_cart") or []
                    st.session_state.kategori = first_item.get("kategori") or draft_inb.get("kategori")
                    st.session_state.gramasi = first_item.get("gramasi") or draft_inb.get("gramasi")
                    st.session_state.item = first_item.get("item") or draft_inb.get("item")
                    st.session_state.pilih_part = first_item.get("pilih_part") or draft_inb.get("pilih_part")
                    st.session_state.in_lot = first_item.get("in_lot") or draft_inb.get("in_lot")
                    st.session_state.in_qty_p = first_item.get("in_qty_p") if first_item.get("in_qty_p") is not None else draft_inb.get("in_qty_p")
                    st.session_state.in_qty_c = first_item.get("in_qty_c") if first_item.get("in_qty_c") is not None else draft_inb.get("in_qty_c")
                    st.session_state.in_tipe_c = first_item.get("in_tipe_c") or draft_inb.get("in_tipe_c")
                    st.session_state.in_sisi_masuk = first_item.get("in_sisi_masuk") or draft_inb.get("in_sisi_masuk") or "BELAKANG"
                    st.session_state.in_rak_skip = first_item.get("in_rak_skip") or draft_inb.get("in_rak_skip") or []
                    st.session_state.alokasi_terpilih = first_item.get("alokasi_terpilih") or draft_inb.get("alokasi_terpilih") or []
                    pindah_slide(int(draft_inb.get("last_slide") or 6))
                    st.rerun()
            with c_dr2:
                if st.button("🗑️ Hapus", width="stretch", key="btn_del_draft_bongkaran_ltout"):
                    hapus_draft_inbound(PREFIX_APP, st.session_state.operator)
                    st.session_state.inbound_draft = None
                    st.session_state.pop("_last_draft_sig", None)
                    st.rerun()

    if st.button("📥 INBOUND BONGKARAN (PLANT LAIN)", width="stretch", key="btn_start_bongkaran_ltout"):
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

    if st.button("🏭 SISIPKAN DARI LUAR RAK (LANGSUNG DARI PRODUKSI)", width="stretch", key="btn_start_sisipan_ltout"):
        st.session_state.mode_transaksi = "SISIPAN"
        pindah_slide(2)
        st.rerun()

    st.divider()
    st.markdown("### 1. Pilih Lokasi Rak")

    with st.container(border=True):
        st.markdown("**Langkah A — Masukkan Nomor Baris (1 – 28):**")
        baris_input = st.number_input(
            "Nomor Baris (1 - 28)",
            min_value=1,
            max_value=28,
            step=1,
            value=int(st.session_state.input_baris_temp or 1),
            label_visibility="collapsed",
            key="entry_nomor_baris_out"
        )
        st.session_state.input_baris_temp = int(baris_input)

    semua_data = core.get_all_racking_data() or []
    df_all = pd.DataFrame(semua_data) if semua_data else pd.DataFrame()

    kolom_berisi = set()
    if not df_all.empty and 'Kolom' in df_all.columns and 'Baris' in df_all.columns:
        df_all['Baris_Int'] = pd.to_numeric(df_all['Baris'], errors='coerce').fillna(0).astype(int)
        df_bar = df_all[
            (df_all['Baris_Int'] == int(baris_input)) &
            (df_all['Part Number'].apply(core.clean_str) != "")
        ]
        if not df_bar.empty:
            kolom_berisi = set(df_bar['Kolom'].apply(core.clean_str).str.upper().unique())

    st.markdown(f"**Langkah B — Pilih Kolom pada Baris `{int(baris_input)}`:**")
    for i in range(0, len(KOLOM_RAK), 2):
        cols = st.columns(2)
        for j in range(2):
            if i + j < len(KOLOM_RAK):
                kol = KOLOM_RAK[i + j]
                rak_ada = is_rack_exist(kol, int(baris_input))
                ada_isi = kol in kolom_berisi
                with cols[j]:
                    if not rak_ada:
                        st.button(
                            f"🚫 KOLOM {kol} (Tidak Tersedia)",
                            key=f"kol_btn_{kol}",
                            disabled=True,
                            width="stretch"
                        )
                    else:
                        ikon = "📦" if ada_isi else "⚪"
                        ket_isi = f"Rak {kol}-{int(baris_input)}" if ada_isi else "Kosong"
                        if st.button(f"{ikon} KOLOM {kol} ({ket_isi})", key=f"kol_btn_{kol}", width="stretch"):
                            st.session_state.pilih_baris = int(baris_input)
                            st.session_state.pilih_kolom = kol
                            pindah_slide(2)
                            st.rerun()

# ==========================================================
# ALUR INBOUND BONGKARAN (SLIDE 2 - 7)
# ==========================================================
elif st.session_state.get("mode_transaksi") == "SISIPAN":
    render_sisipan_luar_rak_ltout()

elif is_bongkaran_mode:
    if st.session_state.slide in (2, 3, 4):
        render_pemilihan_produk(
            df_master,
            allow_back_to_slide1=True,
            back_label="🔙 KEMBALI KE PILIH RAK (OUTBOUND)",
        )
    elif st.session_state.slide in (5, 6, 7):
        render_alur_inbound_terpadu(
            prefix_app=PREFIX_APP,
            judul_inbound="Inbound Bongkaran (Plant Lain)",
            default_sisi_masuk="BELAKANG",
            jenis_log="INBOUND BONGKARAN (Remote)",
            judul_tele="RMS · INBOUND BONGKARAN",
            mode_undo_label="INBOUND BONGKARAN",
            reset_keys=RESET_KEYS_ALL,
            max_items=2,
        )

# ==========================================================
# SLIDE 2: PILIH NAMA PRODUK & NOMOR LOT DI RAK TERPILIH
# ==========================================================
elif st.session_state.slide == 2:
    kol_aktif = st.session_state.pilih_kolom
    bar_aktif = int(st.session_state.pilih_baris)

    if st.button("🔙 GANTI BARIS / KOLOM"):
        st.session_state.pilih_kolom = None
        st.session_state.pilih_baris = None
        pindah_slide(1)
        st.rerun()

    st.markdown(f"### 2. Pilih Produk & Lot di Rak `{kol_aktif}-{bar_aktif}`")

    semua_data = core.get_all_racking_data() or []
    df_all = pd.DataFrame(semua_data) if semua_data else pd.DataFrame()

    daftar_lot_rak = []
    if not df_all.empty:
        df_all['Baris_Int'] = pd.to_numeric(df_all['Baris'], errors='coerce').fillna(0).astype(int)
        df_all['Pallet_Ke_Num'] = pd.to_numeric(df_all['Pallet Ke'], errors='coerce').fillna(0)
        df_all['Catatan_Base'] = df_all['Catatan'].apply(strip_bayangan_tag) if 'Catatan' in df_all.columns else ""

        df_rak = df_all[
            (df_all['Kolom'].apply(core.clean_str).str.upper() == kol_aktif) &
            (df_all['Baris_Int'] == bar_aktif) &
            (df_all['Part Number'].apply(core.clean_str) != "")
        ].copy()

        if not df_rak.empty:
            df_rak['Group_Key'] = (
                df_rak['Part Number'].apply(core.clean_str).str.upper() + "||" +
                df_rak['Lot Number'].apply(core.clean_str) + "||" +
                df_rak['Catatan_Base']
            )
            for _, grp in df_rak.groupby('Group_Key', sort=False):
                nama_prod = core.clean_str(grp.iloc[0]['Nama Produk'])
                lot_num = core.clean_str(grp.iloc[0]['Lot Number'])
                part_num = core.clean_str(grp.iloc[0].get('Part Number', '')).upper()
                catatan_rak = core.clean_str(grp.iloc[0]['Catatan_Base'])
                satuan_str = core.get_satuan_kemasan(part_num) or "Dus"

                jml_utuh, jml_pec, jml_ec = 0, 0, 0
                campur_totals = {}
                cat_clean_set = set()

                for _, r_slot in grp.iterrows():
                    u_v, p_v, e_v = parse_slot_qty(r_slot.get('Keterangan', ''))
                    jml_utuh += u_v
                    jml_pec += p_v
                    jml_ec += e_v

                    c_raw = core.clean_str(r_slot.get('Catatan_Base', ''))
                    for l_part, q_part in parse_tag_campur_2_lot(c_raw):
                        campur_totals[l_part] = campur_totals.get(l_part, 0) + q_part
                    c_stripped = strip_tag_campur_2_lot(c_raw)
                    if c_stripped:
                        cat_clean_set.add(c_stripped)

                lot_parts = [p.strip() for p in lot_num.split("+") if p.strip()]
                is_campur = bool(campur_totals) or (len(lot_parts) > 1)
                campur_detail = (
                    " + ".join(f"{l_k} ({q_v} {satuan_str})" for l_k, q_v in campur_totals.items())
                    if campur_totals
                    else ""
                )
                catatan_display = ", ".join(sorted(cat_clean_set))
                min_pos = grp['Pallet_Ke_Num'].min()
                info_sisi_grp = core.tentukan_sisi_ambil(
                    list(zip(df_rak['Pallet_Ke_Num'].tolist(), df_rak['Part Number'].tolist())),
                    grp['Pallet_Ke_Num'].tolist(),
                )

                daftar_lot_rak.append({
                    'Nama Produk': nama_prod,
                    'Lot Number': lot_num,
                    'Part Number': part_num,
                    'Catatan': catatan_rak,
                    'Catatan_Display': catatan_display,
                    'Is_Campur': is_campur,
                    'Campur_Detail': campur_detail,
                    'Campur_Pairs': list(campur_totals.items()),
                    'Pallet': jml_utuh,
                    'Dus': jml_pec,
                    'Eceran': jml_ec,
                    'Satuan': satuan_str,
                    'MinPos': min_pos,
                    'Akses': info_sisi_grp['label'],
                })

    if not daftar_lot_rak:
        st.error(f"❌ Rak {kol_aktif}-{bar_aktif} kosong! Tidak ada barang yang dapat dikeluarkan.")
    else:
        daftar_lot_rak = sorted(daftar_lot_rak, key=lambda x: x['MinPos'])
        for idx, item_rak in enumerate(daftar_lot_rak):
            teks_pec = f", {item_rak['Dus']} {item_rak['Satuan']}" if item_rak['Dus'] > 0 else ""
            teks_ec = f", {item_rak['Eceran']} pcs" if item_rak['Eceran'] > 0 else ""
            campur_badge = "  |  🔀 PALET CAMPUR" if item_rak.get('Is_Campur') else ""
            campur_txt = f"\n🔀 Komposisi: {item_rak['Campur_Detail']}" if item_rak.get('Campur_Detail') else ""
            catatan_txt = f"\n🔖 Catatan Rak: {item_rak['Catatan_Display']}" if item_rak.get('Catatan_Display') else ""
            catatan_txt += f"\n🚪 Ambil dari: {item_rak.get('Akses', 'DEPAN')}"
            info_tgl = core.info_hari_produksi(item_rak['Lot Number'])
            ikon_tgl = "📦" if info_tgl["jenis"] == "BONGKARAN" else ("📅" if info_tgl["tanggal"] else "❔")
            btn_label = (
                f"☑️ {item_rak['Nama Produk']}\n"
                f"🏷️ Lot: {item_rak['Lot Number']}{campur_badge}  |  Stok: {item_rak['Pallet']} Pallet{teks_pec}{teks_ec}\n"
                f"{ikon_tgl} {info_tgl['label']}{campur_txt}{catatan_txt}"
            )
            if st.button(btn_label, key=f"sel_prod_lot_{idx}", width="stretch"):
                st.session_state.item = item_rak['Nama Produk']
                st.session_state.pilih_part = item_rak['Part Number']
                st.session_state.pilih_lot = item_rak['Lot Number']
                st.session_state.pilih_catatan_rak = item_rak['Catatan']
                st.session_state.pilih_campur_detail = item_rak.get('Campur_Detail', '')
                st.session_state.pilih_campur_pairs = item_rak.get('Campur_Pairs') or []
                st.session_state.pilih_akses = item_rak.get('Akses', 'DEPAN (Siap Ambil)')
                st.session_state.max_pallet = item_rak['Pallet']
                st.session_state.max_dus = item_rak['Dus']
                st.session_state.max_eceran = item_rak['Eceran']
                pindah_slide(3)
                st.rerun()

# ==========================================================
# SLIDE 3: KONFIRMASI OUTBOUND LANGSUNG + CEK FISIK SISA
# ==========================================================
elif st.session_state.slide == 3:
    if st.button("🔙 GANTI PRODUK / LOT"):
        pindah_slide(2)
        st.rerun()

    k_pilih = st.session_state.pilih_kolom
    b_pilih = int(st.session_state.pilih_baris)
    lot_pilih = st.session_state.pilih_lot
    part_pilih = core.clean_str(st.session_state.pilih_part).upper()
    init_p = int(st.session_state.max_pallet or 0)
    init_d = int(st.session_state.max_dus or 0)
    init_e = int(st.session_state.max_eceran or 0)
    catatan_rak_lama = st.session_state.pilih_catatan_rak or ""
    campur_detail_pilih = core.clean_str(st.session_state.get("pilih_campur_detail", ""))

    row_m = pd.DataFrame()
    if not df_master.empty:
        if 'Part Number' in df_master.columns and part_pilih:
            row_m = df_master[df_master['Part Number'].apply(core.clean_str).str.upper() == part_pilih]
        if row_m.empty and 'Nama Barang' in df_master.columns:
            row_m = df_master[df_master['Nama Barang'].apply(core.clean_str) == core.clean_str(st.session_state.item)]

    total_pcs_pallet = safe_int(row_m.iloc[0].get('Total_Pcs_Pallet'), 0) if not row_m.empty else 0
    if total_pcs_pallet <= 0 and not row_m.empty:
        total_pcs_pallet = safe_int(row_m.iloc[0].get('Isi 1 Pallet (pcs)'), 1)
    total_pcs_pallet = max(1, total_pcs_pallet)

    pcs_per_box = safe_int(row_m.iloc[0].get('Pcs_Per_Box'), 0) if not row_m.empty else 0
    if pcs_per_box <= 0 and not row_m.empty:
        pcs_per_box = safe_int(row_m.iloc[0].get('Box / Pallet'), 1)
    pcs_per_box = max(1, pcs_per_box)

    pcs_per_sac = safe_int(row_m.iloc[0].get('Pcs_Per_Sac'), 0) if not row_m.empty else 0
    if pcs_per_sac <= 0 and not row_m.empty:
        pcs_per_sac = safe_int(row_m.iloc[0].get('Sac / Pallet'), 1)
    pcs_per_sac = max(1, pcs_per_sac)

    satuan = core.get_satuan_kemasan(part_pilih) or "Dus"
    sat_kode = satuan[0].upper() if satuan else "D"
    pcs_per_pecahan = pcs_per_sac if satuan.lower() == "sak" else pcs_per_box
    pecahan_per_pallet = max(1, total_pcs_pallet // pcs_per_pecahan) if pcs_per_pecahan > 0 else 1
    total_pcs_init = (init_p * total_pcs_pallet) + (init_d * pcs_per_pecahan) + init_e

    st.markdown("### 3. Jumlah Outbound Barang")
    with st.container(border=True):
        st.markdown(core.format_nama_warna_bold(st.session_state.item))
        st.markdown(f"**Lokasi Rak:** `{k_pilih}-{b_pilih}`  |  **Lot:** `{lot_pilih}`")
        st.markdown(core.badge_hari_produksi_html(lot_pilih), unsafe_allow_html=True)
        if campur_detail_pilih:
            st.caption(f"🔀 Komposisi Palet Campur: **{campur_detail_pilih}**")
        akses_pilih = core.clean_str(st.session_state.get("pilih_akses")) or "DEPAN (Siap Ambil)"
        if akses_pilih.startswith("BELAKANG"):
            st.warning(f"🚪 **Ambil dari: {akses_pilih}** — lorong ini berisi lebih dari 1 jenis item, pengambilan dari belakang ditoleransi selama masa transisi.")
        else:
            st.success(f"🚪 **Ambil dari: {akses_pilih}** — lorong 1 jenis item wajib FIFO dari depan.")
        info_ec = f", **{init_e} pcs**" if init_e > 0 else ""
        st.info(f"📦 **Stok Tercatat di Rak {k_pilih}-{b_pilih}:** **{init_p} Pallet**, **{init_d} {satuan}**{info_ec} ({total_pcs_init:,} Pcs)")

    st.markdown("**Berapa yang Dikeluarkan dari Rak?**")

    teks_semua_pec = f", {init_d} {satuan}" if init_d > 0 else ""
    teks_semua_ec = f", {init_e} pcs" if init_e > 0 else ""
    turun_semua = st.checkbox(
        f"☑️ Keluarkan Semua ({init_p} Pallet{teks_semua_pec}{teks_semua_ec})",
        value=False,
        key=f"chk_turun_all_{k_pilih}_{b_pilih}_{lot_pilih}"
    )

    if turun_semua:
        turun_p = init_p
        turun_d = init_d
        turun_e = init_e
        c_t1, c_t2 = st.columns(2)
        with c_t1:
            st.number_input(
                "Pallet Utuh Keluar", min_value=0, max_value=init_p, step=1,
                value=init_p, disabled=True, key=f"tr_p_all_{k_pilih}_{b_pilih}_{lot_pilih}"
            )
        with c_t2:
            st.number_input(
                f"Pecahan Keluar ({satuan})", min_value=0, max_value=max(init_d, 1), step=1,
                value=init_d, disabled=True, key=f"tr_d_all_{k_pilih}_{b_pilih}_{lot_pilih}"
            )
    else:
        default_turun_p = 1 if init_p > 0 else 0
        default_turun_d = init_d if init_p == 0 else 0
        turun_e = init_e if (init_p == 0 and init_d == 0) else 0

        c_t1, c_t2 = st.columns(2)
        with c_t1:
            turun_p = st.number_input(
                "Pallet Utuh Keluar", min_value=0, max_value=init_p, step=1,
                value=default_turun_p, key=f"tr_p_{k_pilih}_{b_pilih}_{lot_pilih}"
            )
        with c_t2:
            max_turun_d = init_d if init_p == 0 else max(init_d, pecahan_per_pallet - 1)
            turun_d = st.number_input(
                f"Pecahan Keluar ({satuan})", min_value=0, max_value=max_turun_d, step=1,
                value=default_turun_d, key=f"tr_d_{k_pilih}_{b_pilih}_{lot_pilih}"
            )

    pcs_turun_input = (turun_p * total_pcs_pallet) + (turun_d * pcs_per_pecahan) + turun_e
    pcs_sisa_hitung = max(0, total_pcs_init - pcs_turun_input)
    sisa_p_hitung = pcs_sisa_hitung // total_pcs_pallet if total_pcs_pallet > 0 else max(0, init_p - turun_p)
    sisa_pcs_rem = pcs_sisa_hitung % total_pcs_pallet if total_pcs_pallet > 0 else 0
    sisa_d_hitung = sisa_pcs_rem // pcs_per_pecahan if pcs_per_pecahan > 0 else max(0, init_d - turun_d)
    sisa_e_hitung = sisa_pcs_rem % pcs_per_pecahan if pcs_per_pecahan > 0 else max(0, init_e - turun_e)

    sisa_ec_txt = f", {sisa_e_hitung} pcs" if sisa_e_hitung > 0 else ""
    st.markdown(f"""
        <div class="cek-fisik-box">
            <div style="font-size: 13px; opacity: 0.85;">👀 <strong>CEK FISIK LORONG RAK {k_pilih}-{b_pilih}:</strong></div>
            <div style="font-size: 20px; font-weight: bold; margin-top: 4px;">
                Sisa di rak harus tinggal: <u>{sisa_p_hitung} Pallet, {sisa_d_hitung} {satuan}{sisa_ec_txt}</u>
            </div>
            <div style="font-size: 12px; opacity: 0.8; margin-top: 2px;">
                ({pcs_sisa_hitung:,} Pcs) — Pastikan sisa palet di dalam lorong sesuai!
            </div>
        </div>
    """, unsafe_allow_html=True)

    with st.expander("🛠️ Tidak aktual? Koreksi disini"):
        st.caption("Ubah angka di bawah jika sisa fisik di lorong rak tidak sama dengan hitungan di atas:")
        max_sisa_d_kor = max(init_d, pecahan_per_pallet - 1) if pecahan_per_pallet > 1 else max(init_d, 100)
        c_kor1, c_kor2 = st.columns(2)
        with c_kor1:
            sisa_pallet_final = st.number_input(
                "Sisa Pallet Utuh Aktual", min_value=0, max_value=max(init_p, 1), step=1,
                value=int(sisa_p_hitung), key=f"kor_st_p_{k_pilih}_{b_pilih}_{lot_pilih}_{turun_p}_{turun_d}"
            )
        with c_kor2:
            sisa_dus_final = st.number_input(
                f"Sisa Pecahan Aktual ({satuan})", min_value=0, max_value=max_sisa_d_kor, step=1,
                value=int(sisa_d_hitung), key=f"kor_st_d_{k_pilih}_{b_pilih}_{lot_pilih}_{turun_p}_{turun_d}"
            )
        if init_e > 0 or sisa_e_hitung > 0:
            sisa_eceran_final = st.number_input(
                "Sisa Eceran Aktual (Pcs)", min_value=0, max_value=max(init_e, pcs_per_pecahan), step=1,
                value=int(sisa_e_hitung), key=f"kor_st_e_{k_pilih}_{b_pilih}_{lot_pilih}_{turun_p}_{turun_d}"
            )
        else:
            sisa_eceran_final = 0

    total_pcs_final = (sisa_pallet_final * total_pcs_pallet) + (sisa_dus_final * pcs_per_pecahan) + sisa_eceran_final
    selisih_pcs_total = total_pcs_init - total_pcs_final
    turun_pallet_eq = selisih_pcs_total // total_pcs_pallet if total_pcs_pallet > 0 else 0
    sisa_pcs_temp = selisih_pcs_total % total_pcs_pallet if total_pcs_pallet > 0 else selisih_pcs_total
    turun_dus_eq = sisa_pcs_temp // pcs_per_pecahan if pcs_per_pecahan > 0 else 0
    turun_ec_eq = sisa_pcs_temp % pcs_per_pecahan if pcs_per_pecahan > 0 else 0

    ada_koreksi_fisik = (
        (sisa_pallet_final != sisa_p_hitung)
        or (sisa_dus_final != sisa_d_hitung)
        or (sisa_eceran_final != sisa_e_hitung)
    )
    if ada_koreksi_fisik and selisih_pcs_total > 0:
        st.warning(
            f"⚠️ **Koreksi Sisa Aktif:** Tercatat keluar **{turun_pallet_eq} Pallet, {turun_dus_eq} {satuan}** "
            f"({selisih_pcs_total:,} Pcs), sisa akhir Rak {k_pilih}-{b_pilih} menjadi **{sisa_pallet_final} Pallet, {sisa_dus_final} {satuan}**."
        )
    elif pcs_turun_input > total_pcs_init:
        st.error("❌ Jumlah dikeluarkan melebihi stok yang tersedia di rak!")
    elif selisih_pcs_total <= 0:
        st.warning("⚠️ Masukkan minimal 1 Pallet atau Pecahan yang dikeluarkan.")

    # Lot yang sedang HOLD (komplain / instruksi QC) hanya boleh keluar ke QC
    hold_rows_lt = _hold.muat_hold_aktif(get_sb_client())
    lot_ini_dihold = _hold.lot_dihold(part_pilih, lot_pilih, _hold.kunci_hold(hold_rows_lt))
    if lot_ini_dihold:
        st.error("🛑 Lot ini sedang **HOLD** — tidak boleh dikirim ke customer. Hanya bisa dikeluarkan ke QC untuk treatment.")

    # Tujuan keluar: ke customer, atau HOLD QC (lot yang di-hold untuk treatment / temuan QC)
    tujuan_lt = st.radio(
        "🎯 Tujuan keluar", ["Hold (ke QC)"] if lot_ini_dihold else ["Customer", "Hold (ke QC)"], horizontal=True,
        key=f"tujuan_lt_{k_pilih}_{b_pilih}_{lot_pilih}_{int(lot_ini_dihold)}",
    )
    is_hold_lt = tujuan_lt.startswith("Hold")
    hold_alasan_lt = hold_qc_lt = ""
    if is_hold_lt:
        c_hl1, c_hl2 = st.columns(2)
        with c_hl1:
            hold_alasan_lt = st.selectbox(
                "Alasan hold", ["Hold lot (komplain / instruksi QC)", "Jatuh / peyok", "Kotor", "Kemasan / label rusak", "Lainnya"],
                key=f"hold_alasan_lt_{k_pilih}_{b_pilih}_{lot_pilih}",
            )
        with c_hl2:
            hold_qc_lt = st.text_input("Diserahkan ke QC (nama)", key=f"hold_qc_lt_{k_pilih}_{b_pilih}_{lot_pilih}").strip()
        st.caption("Barang keluar dari rak dengan tujuan **HOLD QC** (tidak terkirim ke customer). "
                   "Formulir kertas Bukti Penyerahan Barang tetap diisi.")

    catatan_operator = st.text_input(
        "📝 CATATAN (Opsional)" if not is_hold_lt else "📝 KETERANGAN HOLD" + (" (wajib)" if hold_alasan_lt == "Lainnya" else " (opsional)"),
        placeholder="Cth: Muat DO / Kirim Customer" if not is_hold_lt else "Cth: komplain PT A lot ini, treatment sortir",
        key=f"cat_op_{k_pilih}_{b_pilih}_{lot_pilih}"
    )
    st.write("")

    hold_belum_lengkap = is_hold_lt and (not hold_qc_lt or (hold_alasan_lt == "Lainnya" and not catatan_operator.strip()))
    if hold_belum_lengkap:
        st.warning("⚠️ Hold: isi nama QC penerima" + (" dan keterangan hold." if hold_alasan_lt == "Lainnya" else "."))

    if selisih_pcs_total > 0 and pcs_turun_input <= total_pcs_init and not hold_belum_lengkap:
        if st.button("📤 KONFIRMASI BARANG KELUAR", type="primary", width="stretch"):
            with st.spinner("Menyimpan transaksi outbound ke Supabase..."):
                try:
                    qty_unit_keluar = (turun_pallet_eq * pecahan_per_pallet) + turun_dus_eq
                    info_sisi_eks = {}
                    log_sejak_undo = datetime.now(timezone.utc).isoformat()
                    backup_dict = proses_outbound_langsung_supabase(
                        k_asal=k_pilih,
                        b_asal=b_pilih,
                        lot_target=lot_pilih,
                        part_target=part_pilih,
                        nama_item=st.session_state.item,
                        sisa_p=sisa_pallet_final,
                        sisa_d=sisa_dus_final,
                        sisa_ec=sisa_eceran_final,
                        catatan_rak_lama=catatan_rak_lama,
                        satuan=satuan,
                        qty_unit_diambil=qty_unit_keluar,
                        info_out=info_sisi_eks,
                    )

                    teks_keterangan = (
                        (f"HOLD QC: {hold_alasan_lt} | Diserahkan ke QC: {hold_qc_lt} | " if is_hold_lt else "")
                        + f"Op: {st.session_state.operator} | Rak {k_pilih}-{b_pilih} -> KELUAR | "
                        f"Keluar: {turun_pallet_eq}P {turun_dus_eq}{sat_kode} | "
                        f"Sisa Rak: {sisa_pallet_final}P {sisa_dus_final}{sat_kode}"
                    )
                    sisi_eks = info_sisi_eks.get("sisi", "DEPAN")
                    teks_keterangan += f" | Sisi Ambil: {sisi_eks}" + (" (Lorong Campur)" if sisi_eks == "BELAKANG" else "")
                    # Porsi per lot yang benar-benar keluar dari palet campur (lot lama dihabiskan dulu) -> dasar COA
                    pairs_campur_pilih = st.session_state.get("pilih_campur_pairs") or []
                    porsi_keluar = []
                    if len(pairs_campur_pilih) >= 2:
                        tag_komp_tmp = core.format_tag_campur_2_lot(
                            pairs_campur_pilih[0][0], pairs_campur_pilih[0][1],
                            pairs_campur_pilih[1][0], pairs_campur_pilih[1][1],
                        )
                        porsi_keluar = core.hitung_porsi_ambil_campur(tag_komp_tmp, qty_unit_keluar)["ambil"]
                    tag_porsi_keluar = core.format_tag_porsi_lot(porsi_keluar)
                    if campur_detail_pilih:
                        teks_keterangan += f" | Komposisi Rak: {campur_detail_pilih}"
                    if tag_porsi_keluar:
                        teks_keterangan += f" | Dimuat per Lot: {tag_porsi_keluar}"
                    if ada_koreksi_fisik:
                        teks_keterangan += f" [Koreksi Fisik dari {sisa_p_hitung}P {sisa_d_hitung}{sat_kode}]"
                    if catatan_operator.strip():
                        teks_keterangan += f" | Catatan: {catatan_operator.strip()}"

                    core.catat_log_mutasi(
                        "KELUAR HOLD QC" if is_hold_lt else "OUTBOUND LANGSUNG", k_pilih, b_pilih,
                        st.session_state.item, part_pilih, lot_pilih,
                        turun_pallet_eq, turun_dus_eq, selisih_pcs_total, teks_keterangan
                    )

                    pesan_tele = (
                        (f"🛑 <b>KELUAR HOLD QC</b> — {core.escape_html(hold_alasan_lt)} → QC {core.escape_html(hold_qc_lt)}\n"
                         if is_hold_lt else f"📤 <b>OUTBOUND LANGSUNG (KELUAR)</b>\n")
                        + f"━━━━━━━━━━━━━━━━━━\n"
                        f"📦 <b>Item:</b> {core.escape_html(st.session_state.item)}\n"
                        f"📍 <b>Asal Rak:</b> {k_pilih}-{b_pilih} ➔ <b>KELUAR GUDANG</b>\n"
                        f"🏷️ <b>Lot:</b> <code>{core.escape_html(lot_pilih)}</code>\n"
                    )
                    if porsi_keluar:
                        porsi_txt = " + ".join(f"{l_p} ({q_p} {satuan})" for l_p, q_p in porsi_keluar)
                        pesan_tele += f"🔀 <b>Keluar per Lot (Palet Campur):</b> <i>{core.escape_html(porsi_txt)}</i>\n"
                    elif campur_detail_pilih:
                        pesan_tele += f"🔀 <b>Komposisi Palet Campur:</b> <i>{core.escape_html(campur_detail_pilih)}</i>\n"
                    pesan_tele += (
                        f"📊 <b>Keluar:</b> <b>{selisih_pcs_total:,} Pcs</b> ({turun_pallet_eq} Pallet, {turun_dus_eq} {satuan})\n"
                        f"📉 <b>Sisa Rak {k_pilih}-{b_pilih}:</b> <b>{sisa_pallet_final}P {sisa_dus_final}{satuan}</b>\n"
                        f"👤 <b>Operator:</b> {core.escape_html(st.session_state.operator)}\n"
                    )
                    if ada_koreksi_fisik:
                        pesan_tele += f"⚠️ <i>Koreksi sisa fisik (hitungan awal: {sisa_p_hitung}P {sisa_d_hitung}{satuan})</i>\n"
                    if catatan_operator.strip():
                        pesan_tele += f"📝 <b>Catatan:</b> <i>{core.escape_html(catatan_operator.strip())}</i>\n"
                    core.kirim_notif_telegram(pesan_tele)

                    core.get_all_racking_data.clear()
                    porsi_msg = (
                        "  \n🔀 Keluar per lot: " + " + ".join(f"{l_p} ({q_p} {satuan})" for l_p, q_p in porsi_keluar)
                        if porsi_keluar else ""
                    )
                    catatan_msg = f"  \n📝 {catatan_operator.strip()}" if catatan_operator.strip() else ""
                    msg_sukses = (
                        f"📦 {st.session_state.item} ({part_pilih}) • Lot {lot_pilih}  \n"
                        f"📤 Keluar {turun_pallet_eq} Plt {turun_dus_eq} {satuan} ({selisih_pcs_total:,} pcs) "
                        f"dari Rak {k_pilih}-{b_pilih} (sisi {sisi_eks})  \n"
                        f"📉 Sisa rak: {sisa_pallet_final} Plt {sisa_dus_final} {satuan} • 👤 {st.session_state.operator}"
                        f"{porsi_msg}{catatan_msg}"
                    )
                    core.simpan_undo_firestore(
                        PREFIX_APP, st.session_state.operator, backup_dict, msg_sukses, mode_label="OUTBOUND",
                        lorong_undo=core.siapkan_undo_lorong(backup_dict, [(k_pilih, b_pilih)]), log_sejak=log_sejak_undo,
                    )

                    st.toast(
                        f"{st.session_state.item} • Lot {lot_pilih}: keluar {turun_pallet_eq} Plt {turun_dus_eq} {satuan} dari {k_pilih}-{b_pilih}",
                        icon="✅",
                    )
                    for k in [
                        'pilih_kolom', 'pilih_baris', 'item', 'pilih_part',
                        'pilih_lot', 'pilih_catatan_rak', 'pilih_campur_detail', 'pilih_campur_pairs', 'pilih_akses',
                        'max_pallet', 'max_dus', 'max_eceran'
                    ]:
                        st.session_state[k] = None
                    pindah_slide(1)
                    st.rerun()

                except ValueError as err:
                    _err.catat("LTOut.py · utama", err)
                    st.error(f"❌ Transaksi Dibatalkan: {err}")
                except Exception as err:
                    _err.catat("LTOut.py · utama", err)
                    st.error(f"❌ Kesalahan Sistem: {err}")
