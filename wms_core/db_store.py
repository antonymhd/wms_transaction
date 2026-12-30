# wms_core/db_store.py
import baca_cepat as _cepat
import catatan_error as _err
import simpan_rak as _simpan
import copy
import json
import re
import time
from datetime import datetime, timedelta, timezone
import pandas as pd
import streamlit as st
import aturan_kemasan as _ak

from .config import (
    DB_DRAFT_INBOUND,
    DB_DRAFT_OUTBOUND,
    DB_JADWAL_KIRIM,
    DB_LOG_MUTASI,
    DB_QC_APPROVAL,
    DB_UNDO_STATE,
    NAMA_DATABASE,
    PART_WIP_CUP_NATURAL,
    supabase,
)
from .utils import (
    _parse_dt_wib,
    grup_dari_pola,
    _parse_pasangan_lot_qty,
    parse_tag_porsi_lot,
    _safe_int_val,
    clean_str,
    ekstrak_gramasi,
    get_waktu_jkt,
    parse_qc_detail_label,
    set_kategori,
    split_lot_numbers,
)


def _row_db_to_slot_dict(r: dict) -> dict:
    bar_num = pd.to_numeric(r.get("baris", 0), errors="coerce")
    plt_num = pd.to_numeric(r.get("pallet_ke", 0), errors="coerce")
    return {
        "id": r.get("id"),
        "Kolom": clean_str(r.get("kolom")).upper(),
        "Baris": float(0 if pd.isna(bar_num) else int(bar_num)),
        "Pallet Ke": float(0 if pd.isna(plt_num) else int(plt_num)),
        "Part Number": clean_str(r.get("part_number")).upper(),
        "Nama Produk": clean_str(r.get("nama_produk")),
        "Lot Number": clean_str(r.get("lot_number")),
        "Keterangan": clean_str(r.get("keterangan")) or "Utuh",
        "Catatan": clean_str(r.get("catatan")),
        "Approval QC": clean_str(r.get("approval_qc")),
        "Jadwal Kirim": clean_str(r.get("jadwal_kirim")),
        "Target Penerima": clean_str(r.get("target_penerima")),
        "Status": clean_str(r.get("status")) or "Terisi",
    }


def _resolve_kolom_id(doc_ref_or_kolom) -> str:
    if isinstance(doc_ref_or_kolom, str):
        return doc_ref_or_kolom.replace("Kolom_", "").strip().upper()
    if hasattr(doc_ref_or_kolom, "id"):
        return str(doc_ref_or_kolom.id).replace("Kolom_", "").strip().upper()
    return clean_str(doc_ref_or_kolom).upper()


def _fetch_kolom_rows(kolom_id: str) -> list:
    kol = clean_str(kolom_id).upper()
    semua = []
    step = 1000
    start = 0
    while True:
        res = (
            supabase.table(NAMA_DATABASE)
            .select("*")
            .eq("kolom", kol)
            .order("baris", desc=False)
            .order("pallet_ke", desc=False)
            .range(start, start + step - 1)
            .execute()
        )
        batch = res.data or []
        semua.extend(_row_db_to_slot_dict(r) for r in batch)
        if len(batch) < step:
            break
        start += step
    return semua


def _slot_ke_baris_db(kol: str, item: dict) -> dict:
    return {
        "kolom": kol,
        "baris": int(float(item.get("Baris", 0) or 0)),
        "pallet_ke": int(float(item.get("Pallet Ke", 0) or 0)),
        "part_number": clean_str(item.get("Part Number")).upper(),
        "nama_produk": clean_str(item.get("Nama Produk")),
        "lot_number": clean_str(item.get("Lot Number")),
        "keterangan": clean_str(item.get("Keterangan")) or "Utuh",
        "catatan": clean_str(item.get("Catatan")),
        "approval_qc": clean_str(item.get("Approval QC")),
        "jadwal_kirim": clean_str(item.get("Jadwal Kirim")),
        "target_penerima": clean_str(item.get("Target Penerima")),
        "status": clean_str(item.get("Status")) or "Terisi",
    }


def simpan_perubahan_kolom(daftar: list) -> list:
    """
    daftar = [(kolom, slot_sebelum, slot_sesudah), ...]; slot_sebelum = isi kolom saat dibaca (backup transaksi).
    Hanya lorong yang berubah yang ditulis, semua kolom sekaligus: berhasil semua atau tidak ada yang berubah.
    """
    siap = []
    for kolom_id, sebelum, sesudah in daftar:
        kol = clean_str(kolom_id).upper()
        siap.append((
            kol,
            _simpan.ringkas([_slot_ke_baris_db(kol, d) for d in sebelum or []]),
            _simpan.ringkas([_slot_ke_baris_db(kol, d) for d in sesudah or []]),
        ))
    return _simpan.simpan(
        supabase, NAMA_DATABASE, siap,
        bersih=lambda r: _slot_ke_baris_db(clean_str(r.get("kolom")).upper(), _row_db_to_slot_dict(r)),
    )


def _upsert_json_doc(table_name: str, doc_id: str, data_dict: dict):
    supabase.table(table_name).upsert(
        {
            "doc_id": doc_id,
            "data": data_dict,
            "migrated_at": datetime.now(timezone.utc).isoformat(),
        },
        on_conflict="doc_id",
    ).execute()


def _read_json_doc(table_name: str, doc_ids: list):
    res = supabase.table(table_name).select("*").in_("doc_id", doc_ids).execute()
    hasil = []
    for rec in res.data or []:
        data = rec.get("data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                data = None
        if isinstance(data, dict):
            hasil.append(data)
    return hasil


@st.cache_data(ttl=300)
def grup_produksi_shift(shift: str, tgl_ddmmyy: str) -> str:
    """
    Grup kerja pada 1 shift & tanggal produksi. Dalam 1 shift semua mesin memakai grup yang sama, jadi grup
    diambil dari lot-lot shift itu yang sudah ada (stok rak + log): grup yang dipakai paling banyak lot berbeda.
    '' bila belum ada data.
    """
    s_c, d_c = str(shift or "").strip(), str(tgl_ddmmyy or "").strip()
    if s_c not in ("1", "2", "3") or not re.fullmatch(r"\d{6}", d_c):
        return ""
    pola = re.compile(rf"^[1-9]([A-Z]){s_c}{d_c}$")
    lot_unik = set()
    for tabel in (NAMA_DATABASE, DB_LOG_MUTASI):
        try:
            res = supabase.table(tabel).select("lot_number").ilike("lot_number", f"%{s_c}{d_c}%").limit(3000).execute()
            for r in res.data or []:
                for bagian in str(r.get("lot_number") or "").upper().split("+"):
                    if pola.match(bagian.strip()):
                        lot_unik.add(bagian.strip())
        except Exception:
            continue
    hitung = {}
    for lot in lot_unik:
        hitung[lot[1]] = hitung.get(lot[1], 0) + 1
    return max(hitung.items(), key=lambda kv: kv[1])[0] if hitung else ""


def tebak_grup_shift(shift, tanggal):
    """
    Grup kerja untuk lot produksi (shift, tanggal): dari data lot shift itu di database; bila belum ada,
    dari pola rotasi grup. Return (grup, sumber) dengan sumber 'data' / 'pola' / ''.
    """
    try:
        g_data = grup_produksi_shift(str(shift), tanggal.strftime("%d%m%y"))
    except Exception:
        g_data = ""
    if g_data:
        return g_data, "data"
    g_pola = grup_dari_pola(shift, tanggal)
    return (g_pola, "pola") if g_pola else ("", "")


@st.cache_data(ttl=300)
def get_all_racking_data() -> list:
    return [_row_db_to_slot_dict(r) for r in _cepat.muat_rak(supabase, NAMA_DATABASE)]


@st.cache_data(ttl=3600)
def load_master_data() -> pd.DataFrame:
    try:
        df = pd.read_csv("Master_Produk.csv", sep=";", dtype=str)
        df = df.dropna(subset=["Nama Barang"])
        df.columns = df.columns.str.strip()
        if "Part Number" not in df.columns:
            df["Part Number"] = ""

        df["Part Number"] = df["Part Number"].fillna("").astype(str).str.strip()
        df["Nama Barang"] = df["Nama Barang"].fillna("").astype(str).str.strip()
        df = df.drop_duplicates(subset=["Part Number", "Nama Barang"]).reset_index(drop=True)

        df["Kategori"] = df["Nama Barang"].apply(set_kategori)
        df["Gramasi"] = df["Nama Barang"].apply(ekstrak_gramasi)

        def clean_num(val):
            c = re.sub(r"[^\d]", "", str(val))
            return int(c) if c else 0

        col_isi = next(
            (c for c in ("Isi 1 Pallet (pcs)", "Isi 1 Pallet (Pcs)", "Total_Pcs_Pallet") if c in df.columns),
            None,
        )
        col_box = next(
            (c for c in ("Box / Pallet", "Box atau Sac / Pallet", "Pcs_Per_Box") if c in df.columns),
            None,
        )
        col_sac = next(
            (c for c in ("Sac / Pallet", "Box atau Sac / Pallet", "Pcs_Per_Sac") if c in df.columns),
            None,
        )

        df["Total_Pcs_Pallet"] = df[col_isi].apply(clean_num) if col_isi else 0
        df["Pcs_Per_Box"] = df[col_box].apply(clean_num) if col_box else 0
        df["Pcs_Per_Sac"] = df[col_sac].apply(clean_num) if col_sac else 0
        return df
    except Exception:
        return pd.DataFrame(
            columns=[
                "Nama Barang",
                "Kategori",
                "Gramasi",
                "Part Number",
                "Total_Pcs_Pallet",
                "Pcs_Per_Box",
                "Pcs_Per_Sac",
            ]
        )


def get_df_master_terfilter(df_master: pd.DataFrame) -> pd.DataFrame:
    if df_master.empty:
        return df_master
    # Botol (kemasan Ball) disimpan di area luar racking -> tidak boleh dipilih untuk transaksi rak
    df_master = df_master[~df_master["Part Number"].apply(_ak.is_luar_rak)].copy()
    if st.session_state.get("mode_transaksi") == "WIP":
        part_clean = df_master["Part Number"].astype(str).str.strip().str.upper()
        return df_master[
            (df_master["Kategori"].isin(["PREFORM", "CUP COLOR"])) | (part_clean.isin(PART_WIP_CUP_NATURAL))
        ].copy()
    return df_master


@st.cache_data(ttl=120)
def get_qc_approval_map() -> dict:
    try:
        res = supabase.table(DB_QC_APPROVAL).select("*").execute()
        lots_map = {}
        for r in res.data or []:
            doc_id = clean_str(r.get("doc_id"))
            data_json = r.get("data") if isinstance(r.get("data"), dict) else None
            if doc_id == "status_lot" and data_json is not None:
                nested_lots = data_json.get("lots")
                if isinstance(nested_lots, dict):
                    for k_lot, v_info in nested_lots.items():
                        if isinstance(v_info, dict):
                            lots_map[clean_str(k_lot).upper()] = v_info
            elif doc_id and data_json is not None:
                lots_map[doc_id.upper()] = data_json
        return lots_map
    except Exception:
        return {}


def make_qc_lot_key(part_num, lot_num) -> str:
    return f"{str(part_num).strip().upper()}_{str(lot_num).strip().upper()}"


def _evaluasi_qc_gabungan(qc_map: dict, part_num: str, sub_lots: list[str]) -> dict:
    """Mengevaluasi status QC gabungan untuk palet 2 lot (LOT_LAMA + LOT_BARU)."""
    infos = []
    for sl in sub_lots:
        key = make_qc_lot_key(part_num, sl)
        info = qc_map.get(key) or {"status": "PENDING", "qc_by": "-", "waktu": "-", "peruntukan": "", "catatan": ""}
        infos.append((sl, info))

    statuses = [clean_str(inf.get("status")).upper() or "PENDING" for _, inf in infos]
    if any(st_val == "SKIPPED" for st_val in statuses):
        skip_items = [(sl, inf) for sl, inf in infos if (clean_str(inf.get("status")).upper() == "SKIPPED")]
        first_sl, first_inf = skip_items[0]
        cat_gab = " | ".join(
            f"{sl}: {clean_str(inf.get('catatan'))}"
            for sl, inf in skip_items
            if clean_str(inf.get("catatan"))
        )
        per_gab = " | ".join(
            dict.fromkeys(clean_str(inf.get("peruntukan")) for _, inf in skip_items if clean_str(inf.get("peruntukan")))
        )
        return {
            "status": "SKIPPED",
            "qc_by": first_inf.get("qc_by", "-"),
            "waktu": first_inf.get("waktu", "-"),
            "peruntukan": per_gab,
            "catatan": cat_gab or f"Lot {first_sl} SKIPPED",
        }

    if all(st_val == "APPROVED" for st_val in statuses):
        last_inf = infos[-1][1]
        per_gab = " | ".join(
            dict.fromkeys(clean_str(inf.get("peruntukan")) for _, inf in infos if clean_str(inf.get("peruntukan")))
        )
        cat_gab = " | ".join(
            dict.fromkeys(clean_str(inf.get("catatan")) for _, inf in infos if clean_str(inf.get("catatan")))
        )
        return {
            "status": "APPROVED",
            "qc_by": last_inf.get("qc_by", "-"),
            "waktu": last_inf.get("waktu", "-"),
            "peruntukan": per_gab,
            "catatan": cat_gab,
        }

    return {"status": "PENDING", "qc_by": "-", "waktu": "-", "peruntukan": "", "catatan": ""}


def get_status_qc_lot(qc_map: dict, part_num, lot_num, fallback_col_val: str = "") -> dict:
    fb = clean_str(fallback_col_val)
    if fb:
        parsed = parse_qc_detail_label(fb)
        if parsed["status"] in {"APPROVED", "SKIPPED"}:
            return {
                "status": parsed["status"],
                "qc_by": "-",
                "waktu": "-",
                "peruntukan": parsed["peruntukan"],
                "catatan": parsed["catatan"],
            }

    sub_lots = split_lot_numbers(lot_num)
    if len(sub_lots) > 1:
        return _evaluasi_qc_gabungan(qc_map, part_num, sub_lots)

    key = make_qc_lot_key(part_num, lot_num)
    info = qc_map.get(key)
    if info:
        return {
            "status": info.get("status", "PENDING"),
            "qc_by": info.get("qc_by", "-"),
            "waktu": info.get("waktu", "-"),
            "peruntukan": info.get("peruntukan", ""),
            "catatan": info.get("catatan", ""),
        }
    return {"status": "PENDING", "qc_by": "-", "waktu": "-", "peruntukan": "", "catatan": ""}


def _build_qc_rak_label(status_baru: str, qc_by: str, waktu_str: str, peruntukan_clean: str, cat_clean: str) -> str:
    if status_baru == "PENDING":
        return ""
    detail_parts = []
    if peruntukan_clean:
        detail_parts.append(f"Untuk: {peruntukan_clean}")
    if cat_clean:
        detail_parts.append(cat_clean)
    detail_suffix = f" - {' | '.join(detail_parts)}" if detail_parts else ""
    return f"{status_baru} ({qc_by} | {waktu_str[5:16]}){detail_suffix}"


def _sync_qc_master_entry(
    part_clean: str, item_name: str, lot_clean: str, status_baru: str,
    qc_by: str, cat_clean: str, waktu_str: str, peruntukan_clean: str = ""
):
    key = make_qc_lot_key(part_clean, lot_clean)
    lots_dict = dict(get_qc_approval_map())
    if status_baru == "PENDING":
        lots_dict.pop(key, None)
    else:
        lots_dict[key] = {
            "status": status_baru,
            "part_num": part_clean,
            "item_name": str(item_name).strip(),
            "lot_num": lot_clean,
            "qc_by": qc_by,
            "waktu": waktu_str,
            "peruntukan": peruntukan_clean,
            "catatan": cat_clean,
        }
    _upsert_json_doc(DB_QC_APPROVAL, "status_lot", {"lots": lots_dict, "updated_at": waktu_str})
    return lots_dict


def simpan_approval_qc_lot(part_num, item_name, lot_num, status_baru, qc_by, catatan_qc: str = "", peruntukan_qc: str = ""):
    part_clean = str(part_num).strip().upper()
    lot_clean = str(lot_num).strip().upper()
    cat_clean = clean_str(catatan_qc)
    peruntukan_clean = clean_str(peruntukan_qc)
    waktu_str = get_waktu_jkt().strftime("%Y-%m-%d %H:%M:%S")

    label_kolom_rak = _build_qc_rak_label(status_baru, qc_by, waktu_str, peruntukan_clean, cat_clean)
    lots_dict_terbaru = _sync_qc_master_entry(
        part_clean, item_name, lot_clean, status_baru, qc_by, cat_clean, waktu_str, peruntukan_clean
    )

    now_iso = datetime.now(timezone.utc).isoformat()
    res_match = (
        supabase.table(NAMA_DATABASE)
        .select("id,kolom,lot_number")
        .eq("part_number", part_clean)
        .ilike("lot_number", f"%{lot_clean}%")
        .execute()
    )

    kolom_set = set()
    exact_ids = []
    mixed_updates = {}

    for r in (res_match.data or []):
        row_lot_raw = clean_str(r.get("lot_number"))
        sub_lots = [sl.upper() for sl in split_lot_numbers(row_lot_raw)]
        if lot_clean not in sub_lots:
            continue

        kol_r = clean_str(r.get("kolom")).upper()
        if kol_r:
            kolom_set.add(kol_r)

        if len(sub_lots) == 1:
            exact_ids.append(r["id"])
        else:
            eval_gab = _evaluasi_qc_gabungan(lots_dict_terbaru, part_clean, sub_lots)
            lbl_gab = _build_qc_rak_label(
                eval_gab["status"],
                eval_gab.get("qc_by", qc_by),
                waktu_str,
                eval_gab.get("peruntukan", ""),
                eval_gab.get("catatan", ""),
            )
            mixed_updates.setdefault(lbl_gab, []).append(r["id"])

    for i in range(0, len(exact_ids), 500):
        (
            supabase.table(NAMA_DATABASE)
            .update({"approval_qc": label_kolom_rak, "updated_at": now_iso})
            .in_("id", exact_ids[i:i + 500])
            .execute()
        )

    for lbl_gab, ids_gab in mixed_updates.items():
        for i in range(0, len(ids_gab), 500):
            (
                supabase.table(NAMA_DATABASE)
                .update({"approval_qc": lbl_gab, "updated_at": now_iso})
                .in_("id", ids_gab[i:i + 500])
                .execute()
            )

    kolom_terupdate = sorted(list(kolom_set))
    get_qc_approval_map.clear()
    get_all_racking_data.clear()
    return kolom_terupdate, label_kolom_rak


def update_qc_slot_terplot(
    jadwal_kirim, target_penerima, part_num, lot_num, status_qc, operator_qc,
    catatan_qc: str = "", peruntukan_qc: str = ""
):
    jk_target = clean_str(jadwal_kirim)
    tp_target = clean_str(target_penerima)
    pn_target = clean_str(part_num).upper()
    lot_target = clean_str(lot_num)
    lot_target_up = lot_target.upper()
    cat_clean = clean_str(catatan_qc)
    peruntukan_clean = clean_str(peruntukan_qc)
    waktu_str = get_waktu_jkt().strftime("%Y-%m-%d %H:%M:%S")

    if status_qc == "SKIPPED" and not cat_clean:
        raise ValueError("Alasan SKIP dari QC wajib diisi!")

    label_qc = _build_qc_rak_label(status_qc, operator_qc, waktu_str, peruntukan_clean, cat_clean)

    res_slots = (
        supabase.table(NAMA_DATABASE)
        .select("id,kolom,nama_produk,lot_number")
        .neq("kolom", "S")
        .eq("jadwal_kirim", jk_target)
        .eq("target_penerima", tp_target)
        .eq("part_number", pn_target)
        .ilike("lot_number", f"%{lot_target}%")
        .execute()
    )
    rows_found = [
        r for r in (res_slots.data or [])
        if lot_target_up == clean_str(r.get("lot_number")).upper()
        or lot_target_up in [sl.upper() for sl in split_lot_numbers(r.get("lot_number"))]
    ]
    kolom_terdampak = sorted(list({clean_str(r.get("kolom")).upper() for r in rows_found if clean_str(r.get("kolom"))}))
    nama_item_found = next((clean_str(r.get("nama_produk")) for r in rows_found if clean_str(r.get("nama_produk"))), "")

    if rows_found:
        ids_upd = [r["id"] for r in rows_found]
        now_iso = datetime.now(timezone.utc).isoformat()
        for i in range(0, len(ids_upd), 500):
            (
                supabase.table(NAMA_DATABASE)
                .update({"approval_qc": label_qc, "updated_at": now_iso})
                .in_("id", ids_upd[i:i + 500])
                .execute()
            )

    try:
        for sl in (split_lot_numbers(lot_target) or [lot_target]):
            _sync_qc_master_entry(
                pn_target, nama_item_found, sl.upper(), status_qc, operator_qc, cat_clean, waktu_str, peruntukan_clean
            )
    except Exception:
        pass

    get_qc_approval_map.clear()
    get_all_racking_data.clear()
    return kolom_terdampak


def buat_baris_log(jenis, kolom, baris, produk, part_num, no_lot, pallet_utuh, pecahan, eceran, keterangan: str = "") -> dict:
    """Menyusun 1 baris log mutasi (belum ditulis ke database)."""
    kol_str = clean_str(kolom)
    bar_int = _safe_int_val(baris, 0)
    if bar_int > 0:
        lok_str = f"{kol_str}-{bar_int}"
    elif clean_str(baris) and clean_str(baris).upper() not in {"ALL", "NONE", "PLOT", "LOT"}:
        lok_str = clean_str(baris)
    else:
        lok_str = kol_str

    j_up = str(jenis).upper()
    arus = "KELUAR" if any(x in j_up for x in ("KELUAR", "OUTBOUND", "WIP", "STAGING")) else "MASUK"
    if "PENGEMBALIAN WIP" in j_up or "RETUR" in j_up:
        arus = "MASUK"  # retur WIP = barang kembali MASUK ke rak
    if "UNDO" in j_up or "PEMBATALAN" in j_up:
        arus = "KOREKSI"

    op_name = clean_str(st.session_state.get("operator")) or "Operator Lapangan"
    ec_int = _safe_int_val(eceran, 0)
    return {
        "waktu_transaksi": datetime.now(timezone.utc).isoformat(),
        "arus": arus,
        "jenis_transaksi": str(jenis),
        "lokasi_rak": lok_str,
        "kolom": kol_str,
        "baris": bar_int,
        "part_number": clean_str(part_num),
        "nama_produk": clean_str(produk),
        "lot_number": str(no_lot).strip() or "-",
        "mutasi_pallet": _safe_int_val(pallet_utuh, 0),
        "mutasi_pecahan": _safe_int_val(pecahan, 0),
        "mutasi_eceran": ec_int,
        "total_pcs": ec_int,
        "tujuan_kategori": str(jenis),
        "detail_sistem": str(keterangan),
        "operator": op_name,
        "keterangan": str(keterangan),
    }


def _log_sudah_ada(rows: list) -> bool:
    """True bila baris log ini (operator + waktu persis) sudah ada di database."""
    waktu = [r["waktu_transaksi"] for r in rows]
    res = (
        supabase.table(DB_LOG_MUTASI).select("id")
        .eq("operator", rows[0]["operator"]).in_("waktu_transaksi", waktu).execute()
    )
    return len(res.data or []) > 0


def tulis_baris_log(rows: list, percobaan: int = 3) -> bool:
    """Menulis semua baris log sekaligus (semua masuk atau tidak sama sekali). Gagal -> dicoba lagi tanpa menulis dobel."""
    if not rows:
        return True
    for ke in range(percobaan):
        try:
            if ke > 0 and _log_sudah_ada(rows):
                return True
            supabase.table(DB_LOG_MUTASI).insert(rows).execute()
            return True
        except Exception:
            time.sleep(0.6 * (ke + 1))
    try:
        return _log_sudah_ada(rows)
    except Exception:
        return False


JENIS_TANDA_TERISI, JENIS_TANDA_LEPAS = "TANDA RAK TERISI", "TANDA RAK DILEPAS"
HARI_TANDA_TERISI = 14


def _tulis_tanda_rak(jenis: str, kolom: str, baris: int, produk: str, palet: int, detail: str, operator: str):
    kol, b = clean_str(kolom).upper(), _safe_int_val(baris, 0)
    supabase.table(DB_LOG_MUTASI).insert({
        "waktu_transaksi": datetime.now(timezone.utc).isoformat(), "arus": "KOREKSI", "jenis_transaksi": jenis,
        "lokasi_rak": f"{kol}-{b}", "kolom": kol, "baris": b, "part_number": "-", "nama_produk": clean_str(produk) or "-", "lot_number": "-",
        "mutasi_pallet": 0, "mutasi_pecahan": 0, "mutasi_eceran": 0, "total_pcs": 0,
        "tujuan_kategori": "BELUM DIINPUT" if jenis == JENIS_TANDA_TERISI else "TANDA DILEPAS",
        "detail_sistem": f"Perkiraan: {_safe_int_val(palet, 0)} palet | {detail}".strip(" |"),
        "operator": clean_str(operator) or "Operator", "keterangan": clean_str(detail) or "-",
    }).execute()
    lorong_ditandai.clear()


def tandai_rak_terisi(kolom, baris, barang, palet, sisi, tgl_datang, operator):
    """Barang sudah naik rak tetapi belum bisa diinput (part number belum terdaftar): lorong tidak ditawarkan ke Inbound."""
    _tulis_tanda_rak(JENIS_TANDA_TERISI, kolom, baris, barang, palet, f"Masuk dari: {sisi} | Datang: {tgl_datang}", operator)


def lepas_tanda_rak(kolom, baris, operator):
    _tulis_tanda_rak(JENIS_TANDA_LEPAS, kolom, baris, "-", 0, "Tanda dilepas", operator)


@st.cache_data(ttl=120, show_spinner=False)
def lorong_ditandai() -> dict:
    """
    {"F-14": {"barang", "palet", "detail", "operator", "waktu"}} lorong yang masih ditandai terisi.
    Tanda hilang sendiri begitu barang bongkaran diinput ke lorong itu, atau dilepas.
    """
    try:
        sejak = (datetime.now(timezone.utc) - timedelta(days=HARI_TANDA_TERISI)).isoformat()
        rows = (supabase.table(DB_LOG_MUTASI).select("*").in_("jenis_transaksi", [JENIS_TANDA_TERISI, JENIS_TANDA_LEPAS])
                .gte("waktu_transaksi", sejak).order("waktu_transaksi", desc=False).limit(500).execute().data or [])
        aktif = {}
        for r in rows:
            loc = clean_str(r.get("lokasi_rak"))
            aktif.pop(loc, None)
            if clean_str(r.get("jenis_transaksi")) == JENIS_TANDA_TERISI:
                m = re.search(r"Perkiraan:\s*(\d+)", clean_str(r.get("detail_sistem")))
                aktif[loc] = {"barang": clean_str(r.get("nama_produk")), "palet": int(m.group(1)) if m else 0,
                              "detail": clean_str(r.get("keterangan")), "operator": clean_str(r.get("operator")),
                              "waktu": clean_str(r.get("waktu_transaksi")), "kolom": clean_str(r.get("kolom")), "baris": _safe_int_val(r.get("baris"), 0)}
        if not aktif:
            return {}
        awal = min(x["waktu"] for x in aktif.values())
        masuk = (supabase.table(DB_LOG_MUTASI).select("lokasi_rak,lot_number,waktu_transaksi").eq("arus", "MASUK")
                 .gte("waktu_transaksi", awal).ilike("lot_number", "%ngkaran%").order("waktu_transaksi", desc=True).limit(1000).execute().data or [])
        for r in masuk:
            loc = clean_str(r.get("lokasi_rak"))
            if loc in aktif and _parse_dt_wib(r.get("waktu_transaksi")) > _parse_dt_wib(aktif[loc]["waktu"]):
                aktif.pop(loc)
        return aktif
    except Exception:
        return {}


def catat_log_mutasi(jenis, kolom, baris, produk, part_num, no_lot, pallet_utuh, pecahan, eceran, keterangan: str = ""):
    row = buat_baris_log(jenis, kolom, baris, produk, part_num, no_lot, pallet_utuh, pecahan, eceran, keterangan)
    if not tulis_baris_log([row]):
        st.toast("⚠️ Stok sudah tersimpan tetapi LOG gagal ditulis. Lapor administrator.", icon="⚠️")


# ----------------------------------------------------------
# JURNAL SIMPAN INBOUND: catatan "sedang menyimpan" ditulis SEBELUM stok berubah dan dihapus setelah log masuk.
# Bila proses terputus di tengah (sinyal, refresh, ketuk dua kali), aplikasi memeriksa rak lalu melengkapi log sendiri.
# ----------------------------------------------------------
def _id_jurnal(operator_name: str) -> str:
    return f"JURNAL_INBOUND_{clean_str(operator_name)}"


def _isi_produk_lorong(kolom: str, baris: int, part_num: str) -> list:
    pn = clean_str(part_num).upper()
    return sorted(
        f"{clean_str(d.get('Lot Number'))}|{clean_str(d.get('Keterangan')) or 'Utuh'}"
        for d in ambil_isi_lorong(kolom, baris) if clean_str(d.get("Part Number")).upper() == pn
    )


def mulai_jurnal_inbound(operator_name: str, rows_log: list, sidik: str = ""):
    """Dipanggil tepat sebelum stok disimpan. Error dibiarkan naik: stok belum berubah, operator bisa mengulang."""
    lorong = {}
    for r in rows_log:
        kunci = f"{r['lokasi_rak']}|{r['part_number']}"
        if kunci not in lorong:
            lorong[kunci] = _isi_produk_lorong(r["kolom"], r["baris"], r["part_number"])
    _upsert_json_doc(DB_DRAFT_INBOUND, _id_jurnal(operator_name), {
        "jurnal": True, "mulai": datetime.now(timezone.utc).isoformat(), "sidik": sidik,
        "sebelum": lorong, "rows": rows_log,
    })


def _id_draft_inbound(prefix_app: str, op_clean: str) -> list:
    return list(dict.fromkeys([f"INBOUND_{op_clean}", f"{prefix_app}_{op_clean}", f"INB_{op_clean}", f"IN_{op_clean}"]))


def tutup_jurnal_inbound(operator_name: str, draft_app: str = ""):
    """draft_app diisi bila simpan sudah lengkap: draft operator ikut dihapus dalam permintaan yang sama."""
    ids = [_id_jurnal(operator_name)]
    if draft_app:
        ids += _id_draft_inbound(draft_app, clean_str(operator_name))
    try:
        supabase.table(DB_DRAFT_INBOUND).delete().in_("doc_id", ids).execute()
        if draft_app:
            st.session_state.inbound_draft = None
            st.session_state["_draft_kosong"] = (clean_str(operator_name), time.time())
    except Exception:
        pass  # jurnal tersisa tidak berbahaya: pemeriksaan berikutnya melihat log sudah ada


def pulihkan_jurnal_inbound(operator_name: str):
    """
    Memeriksa simpanan inbound yang terputus. Return None bila tidak ada, atau
    {"status": "TUNGGU" | "MASUK" | "SEBAGIAN" | "BELUM" | "LOG_GAGAL", "jam", "masuk": [teks], "belum": [teks]}.
    """
    if not clean_str(operator_name):
        return None
    data = _read_json_doc(DB_DRAFT_INBOUND, [_id_jurnal(operator_name)])
    if not data or not data[0].get("rows"):
        return None
    j = data[0]
    rows = j["rows"]
    if _log_sudah_ada(rows):
        tutup_jurnal_inbound(operator_name)
        return None  # tersimpan lengkap, hanya jurnalnya yang belum terhapus
    mulai = pd.to_datetime(j.get("mulai"), utc=True, errors="coerce")
    if not pd.isna(mulai) and (datetime.now(timezone.utc) - mulai.to_pydatetime()).total_seconds() < 15:
        return {"status": "TUNGGU"}

    berubah = {}
    for kunci, isi_lama in (j.get("sebelum") or {}).items():
        lok, pn = kunci.split("|", 1)
        kol, bar = lok.split("-", 1)
        berubah[kunci] = _isi_produk_lorong(kol, int(bar), pn) != list(isi_lama or [])
    masuk = [r for r in rows if berubah.get(f"{r['lokasi_rak']}|{r['part_number']}")]
    belum = [r for r in rows if r not in masuk]

    def _teks(r):
        jml = f"{r['mutasi_pallet']} palet" + (f" + {r['mutasi_pecahan']} pecahan" if r["mutasi_pecahan"] else "")
        return f"{r['nama_produk']} • Lot {r['lot_number']} • {jml} → Rak {r['lokasi_rak']}"

    hasil = {
        "jam": (mulai + timedelta(hours=7)).strftime("%H:%M") if not pd.isna(mulai) else "-",
        "masuk": [_teks(r) for r in masuk], "belum": [_teks(r) for r in belum],
    }
    if masuk:
        for r in masuk:
            r["detail_sistem"] = f"{r['detail_sistem']} | Log dilengkapi otomatis (simpan terputus)"
            r["keterangan"] = r["detail_sistem"]
        if not tulis_baris_log(masuk):
            return {**hasil, "status": "LOG_GAGAL"}
    tutup_jurnal_inbound(operator_name)
    return {**hasil, "status": "BELUM" if not masuk else ("SEBAGIAN" if belum else "MASUK")}


def lot_sudah_di_lorong(in_cart: list) -> list:
    """
    Pengaman kedua, melihat ISI RAK (bukan log): lot yang sama sudah ada di lorong tujuan dengan jumlah >= yang akan
    disimpan. Berlaku juga bila yang menginput sebelumnya orang lain / admin.
    """
    hasil = []
    for it in in_cart or []:
        pn, lot = clean_str(it.get("pilih_part")).upper(), clean_str(it.get("in_lot")).upper()
        for al in it.get("alokasi_terpilih") or []:
            q = _safe_int_val(al.get("qty_p"), 0)
            if q <= 0:
                continue
            ada = sum(
                1 for d in ambil_isi_lorong(al["Kolom"], al["Baris"])
                if clean_str(d.get("Part Number")).upper() == pn and clean_str(d.get("Lot Number")).upper() == lot
            )
            if ada >= q:
                hasil.append(f"Lot **{lot}** sudah ada **{ada} palet** di rak **{al['Kolom']}-{al['Baris']}**")
    return hasil


def cari_inbound_serupa(operator_name: str, in_cart: list, menit: int = 15):
    """
    Pengaman INPUT ULANG (dicek ke database, bukan sesi): cari simpanan inbound operator ini dalam `menit`
    terakhir yang ISINYA SAMA dengan keranjang sekarang (produk, lot, jumlah palet utuh, pecahan, palet campur).
    Lokasi rak tidak ikut dibandingkan: setelah simpan pertama, rekomendasi rak bisa berubah.
    Return {"waktu": "HH:MM:SS", "lokasi": "C-21", "palet": n} atau None.
    """
    op = clean_str(operator_name)
    if not op or not in_cart:
        return None

    def _ringkas(it):
        alok = [
            x for x in (it.get("alokasi_terpilih") or [])
            if int(x.get("qty_p") or 0) > 0 or int(x.get("qty_c") or 0) > 0 or x.get("palet_campur")
        ]
        return (
            clean_str(it.get("pilih_part")).upper(),
            clean_str(it.get("in_lot")) or "-",
            sum(int(x.get("qty_p") or 0) for x in alok),
            sum(int(x.get("qty_c") or 0) for x in alok),
            sum(1 for x in alok if x.get("palet_campur")),
        )

    target = [_ringkas(it) for it in in_cart]
    if not any(t[2] or t[3] or t[4] for t in target):
        return None
    sejak = (datetime.now(timezone.utc) - timedelta(minutes=int(menit))).isoformat()
    try:
        res = (
            supabase.table(DB_LOG_MUTASI)
            .select("waktu_transaksi,lokasi_rak,part_number,lot_number,mutasi_pallet,mutasi_pecahan")
            .eq("operator", op).eq("arus", "MASUK")
            .in_("part_number", sorted({t[0] for t in target}))
            .gte("waktu_transaksi", sejak)
            .order("waktu_transaksi").limit(500).execute()
        )
    except Exception:
        return None
    rows = res.data or []
    if not rows:
        return None

    # Satu kali simpan menulis beberapa log dalam hitungan detik: kelompokkan per simpan (jeda <= 10 detik)
    klaster, cur, t_prev = [], [], None
    for r in rows:
        t_r = pd.to_datetime(r.get("waktu_transaksi"), utc=True, errors="coerce")
        if pd.isna(t_r):
            continue
        if t_prev is not None and (t_r - t_prev).total_seconds() > 10:
            klaster.append(cur)
            cur = []
        cur.append(r)
        t_prev = t_r
    if cur:
        klaster.append(cur)

    for kl in reversed(klaster):
        cocok = True
        for pn, lot, tp, tc, tcmp in target:
            lp = [r for r in kl if clean_str(r.get("part_number")).upper() == pn]
            lot_sama = [r for r in lp if clean_str(r.get("lot_number")) == lot]
            n_p = sum(_safe_int_val(r.get("mutasi_pallet"), 0) for r in lot_sama)
            n_c = sum(_safe_int_val(r.get("mutasi_pecahan"), 0) for r in lot_sama)
            n_cmp = sum(1 for r in lp if "+" in clean_str(r.get("lot_number")) and lot in clean_str(r.get("lot_number")))
            if not lp or (n_p, n_c, n_cmp) != (tp, tc, tcmp):
                cocok = False
                break
        if cocok:
            t0 = pd.to_datetime(kl[0]["waktu_transaksi"], utc=True).tz_convert("Asia/Jakarta")
            return {
                "waktu": t0.strftime("%H:%M:%S"),
                "lokasi": ", ".join(dict.fromkeys(clean_str(r.get("lokasi_rak")) for r in kl)),
                "palet": sum(t[2] + t[4] for t in target),
            }
    return None

def _rentang_shift_utc(tanggal_target, shift_num: str):
    wib_tz = timezone(timedelta(hours=7))
    s_clean = str(shift_num).strip()
    jam_mulai = {"1": 6, "2": 14}.get(s_clean, 22)
    start_wib = datetime(tanggal_target.year, tanggal_target.month, tanggal_target.day, jam_mulai, 0, 0, tzinfo=wib_tz)
    end_wib = start_wib + timedelta(hours=8)
    return start_wib.astimezone(timezone.utc).isoformat(), end_wib.astimezone(timezone.utc).isoformat()


_RE_KOMPOSISI_CAMPUR_LOG = re.compile(r"Campur\s*2\s*Lot\s*:\s*([^|\]]+)", re.IGNORECASE)
_KOLOM_SUMMARY = ["Lokasi Rak", "Nama Item", "Part Number", "No. Lot", "Qty Palet", "Qty Pecahan", "Komposisi"]


def komposisi_lot_dari_log(keterangan) -> list:
    """
    Rincian isi per lot pada log palet campur 2 lot:
    - inbound   : '... | Campur 2 Lot: A=4 + B=17'
    - pengambilan: '... [PORSI LOT: A=4 + B=6]' (porsi yang benar-benar diambil)
    """
    teks = str(keterangan or "")
    porsi = parse_tag_porsi_lot(teks)
    if porsi:
        return porsi
    m = _RE_KOMPOSISI_CAMPUR_LOG.search(teks)
    return _parse_pasangan_lot_qty(m.group(1)) if m else []


def _rekap_log_operator_shift(tanggal_target, shift_num: str, arus_wajib: str, cocok_jenis) -> pd.DataFrame:
    """Rekap log input operator lapangan (berlabel "(Remote)") pada 1 shift; log Admin, UNDO & batal tidak ikut."""
    start_utc, end_utc = _rentang_shift_utc(tanggal_target, shift_num)
    try:
        res = (
            supabase.table(DB_LOG_MUTASI)
            .select("*")
            .gte("waktu_transaksi", start_utc)
            .lt("waktu_transaksi", end_utc)
            .order("waktu_transaksi", desc=False)
            .execute()
        )
        rows = res.data or []
    except Exception:
        rows = []

    rekap_map = {}
    for r in rows:
        arus = clean_str(r.get("arus")).upper()
        jenis = clean_str(r.get("jenis_transaksi")).upper()
        if arus != arus_wajib or "UNDO" in jenis or "BATAL" in jenis or "REVERSAL" in jenis:
            continue
        if "(REMOTE)" not in jenis or not cocok_jenis(jenis):
            continue

        lok = clean_str(r.get("lokasi_rak")) or "-"
        nama = clean_str(r.get("nama_produk")) or "-"
        pn = clean_str(r.get("part_number")).upper() or "-"
        lot = clean_str(r.get("lot_number")).upper() or "-"
        key = (lok, nama, pn, lot)
        if key not in rekap_map:
            rekap_map[key] = {
                "Lokasi Rak": lok, "Nama Item": nama, "Part Number": pn, "No. Lot": lot,
                "Qty Palet": 0, "Qty Pecahan": 0, "Komposisi": [],
            }
        rekap_map[key]["Qty Palet"] += _safe_int_val(r.get("mutasi_pallet"), 0)
        rekap_map[key]["Qty Pecahan"] += _safe_int_val(r.get("mutasi_pecahan"), 0)
        if "+" in lot:
            komp = komposisi_lot_dari_log(r.get("keterangan") or r.get("detail_sistem"))
            if komp:
                rekap_map[key]["Komposisi"].append(komp)

    if not rekap_map:
        return pd.DataFrame(columns=_KOLOM_SUMMARY)
    return pd.DataFrame(list(rekap_map.values()))


def get_log_inbound_shift_hari_ini(tanggal_target, shift_num: str) -> pd.DataFrame:
    # Khusus input operator lapangan (LTIn / LTIn2): inbound reguler, retur WIP, OK treatment, bongkaran.
    return _rekap_log_operator_shift(
        tanggal_target, shift_num, "MASUK",
        lambda jenis: "INBOUND" in jenis or "PENGEMBALIAN WIP" in jenis,
    )


def get_log_ambil_wip_shift(tanggal_target, shift_num: str) -> pd.DataFrame:
    # Pengambilan WIP oleh operator lapangan (LTIn / LTIn2).
    return _rekap_log_operator_shift(tanggal_target, shift_num, "KELUAR", lambda jenis: "AMBIL WIP" in jenis)


def simpan_draft_inbound(prefix_app: str, operator_name: str, draft_payload: dict) -> bool:
    op_clean = clean_str(operator_name)
    if not op_clean:
        return False
    payload_copy = copy.deepcopy(draft_payload)
    payload_copy["saved_at"] = get_waktu_jkt().strftime("%Y-%m-%d %H:%M:%S")
    payload_copy["source_app"] = prefix_app
    st.session_state.inbound_draft = payload_copy
    st.session_state.pop("_draft_kosong", None)
    try:
        _upsert_json_doc(DB_DRAFT_INBOUND, f"INBOUND_{op_clean}", payload_copy)
        return True
    except Exception as e:
        _err.catat("wms_core/db_store.py · simpan_draft_inbound", e)
        st.error(f"❌ Gagal menyimpan draft ke Supabase: {e}")
        return False


def muat_draft_inbound(prefix_app: str, operator_name: str):
    op_clean = clean_str(operator_name)
    if not op_clean:
        st.session_state.inbound_draft = None
        return None
    op_kosong, jam_kosong = st.session_state.get("_draft_kosong") or ("", 0)
    if op_kosong == op_clean and time.time() - jam_kosong < 120:
        st.session_state.inbound_draft = None
        return None  # baru saja dipastikan tidak ada draft: tidak perlu bertanya ke database di setiap klik
    try:
        kandidat_ids = _id_draft_inbound(prefix_app, op_clean)
        for data in _read_json_doc(DB_DRAFT_INBOUND, kandidat_ids):
            if data.get("item") or data.get("in_cart"):
                saved_dt = _parse_dt_wib(data.get("saved_at"))
                if saved_dt is not None and (get_waktu_jkt() - saved_dt) > timedelta(hours=12):
                    continue
                st.session_state.inbound_draft = data
                return data
    except Exception as e:
        _err.catat("wms_core/db_store.py · muat_draft_inbound", e)
        st.warning(f"⚠️ Gagal membaca draft: {e}")
        st.session_state.inbound_draft = None
        return None
    st.session_state.inbound_draft = None
    st.session_state["_draft_kosong"] = (op_clean, time.time())
    return None


def hapus_draft_inbound(prefix_app: str, operator_name: str):
    st.session_state.inbound_draft = None
    op_clean = clean_str(operator_name)
    if not op_clean:
        return
    op_kosong, jam_kosong = st.session_state.get("_draft_kosong") or ("", 0)
    if op_kosong == op_clean and time.time() - jam_kosong < 120:
        return  # sudah terhapus bersama jurnal
    try:
        supabase.table(DB_DRAFT_INBOUND).delete().in_("doc_id", _id_draft_inbound(prefix_app, op_clean)).execute()
        st.session_state["_draft_kosong"] = (op_clean, time.time())
    except Exception:
        pass


def simpan_draft_outbound(prefix_app: str, operator_name: str, draft_payload: dict):
    if not operator_name:
        return
    payload_copy = copy.deepcopy(draft_payload)
    payload_copy["saved_at"] = get_waktu_jkt().strftime("%Y-%m-%d %H:%M:%S")
    st.session_state.outbound_draft = payload_copy
    try:
        _upsert_json_doc(DB_DRAFT_OUTBOUND, f"{prefix_app}_{operator_name}", payload_copy)
    except Exception as e:
        _err.catat("wms_core/db_store.py · simpan_draft_outbound", e)
        st.toast(f"⚠️ Gagal simpan draft outbound: {e}", icon="⚠️")


def muat_draft_outbound(prefix_app: str, operator_name: str):
    if not operator_name:
        st.session_state.outbound_draft = None
        return
    try:
        for data in _read_json_doc(DB_DRAFT_OUTBOUND, [f"{prefix_app}_{operator_name}"]):
            saved_dt = _parse_dt_wib(data.get("saved_at"))
            if saved_dt is None or (get_waktu_jkt() - saved_dt) <= timedelta(hours=12):
                st.session_state.outbound_draft = data
                return
    except Exception:
        pass
    st.session_state.outbound_draft = None


def hapus_draft_outbound(prefix_app: str, operator_name: str):
    st.session_state.outbound_draft = None
    if not operator_name:
        return
    try:
        supabase.table(DB_DRAFT_OUTBOUND).delete().eq("doc_id", f"{prefix_app}_{operator_name}").execute()
    except Exception:
        pass


# ----------------------------------------------------------
# UNDO PER LORONG (aman bila ada transaksi lain di kolom yang sama)
# ----------------------------------------------------------
# UNDO lama memulihkan SELURUH kolom (mis. D-1 s/d D-28) ke kondisi saat transaksi disimpan, sehingga
# transaksi operator lain di kolom yang sama dalam 30 menit itu ikut terhapus diam-diam.
# Sekarang UNDO hanya memulihkan lorong yang disentuh transaksi, dan DITOLAK bila lorong itu
# sudah berubah sejak disimpan (ada transaksi lain / label QC / hold).
_KOLOM_SIDIK_LORONG = ("Part Number", "Lot Number", "Keterangan", "Catatan", "Approval QC", "Jadwal Kirim", "Target Penerima")


def ambil_isi_lorong(kolom_id, baris) -> list:
    kol = clean_str(kolom_id).upper()
    b_int = _safe_int_val(baris, 0)
    res = (
        supabase.table(NAMA_DATABASE).select("*")
        .eq("kolom", kol).eq("baris", b_int)
        .order("pallet_ke", desc=False)
        .execute()
    )
    return [_row_db_to_slot_dict(r) for r in (res.data or [])]


def sidik_lorong(slot_dicts: list) -> list:
    """Ringkasan isi 1 lorong (urutan palet + isi + label) untuk mendeteksi perubahan."""
    hasil = []
    for d in slot_dicts or []:
        if not clean_str(d.get("Part Number")):
            continue
        hasil.append("|".join(
            [str(_safe_int_val(d.get("Pallet Ke"), 0))]
            + [
                (clean_str(d.get(k)) or ("Utuh" if k == "Keterangan" else "")).upper()
                for k in _KOLOM_SIDIK_LORONG
            ]
        ))
    return sorted(hasil)


def siapkan_undo_dari_backup(backup_kolom: dict) -> dict:
    """
    Untuk transaksi yang hanya menyimpan snapshot kolom (LTOut, LTOut2): dipanggil SETELAH transaksi tersimpan.
    Lorong yang isinya berbeda antara snapshot dan kondisi sekarang = lorong yang diubah transaksi ini.
    """
    hasil = {}
    for kol_key, rows_sebelum in (backup_kolom or {}).items():
        kol = clean_str(kol_key).replace("Kolom_", "").upper()
        if not kol:
            continue
        sebelum_per_baris, sekarang_per_baris = {}, {}
        for d in rows_sebelum or []:
            if clean_str(d.get("Part Number")):
                sebelum_per_baris.setdefault(_safe_int_val(d.get("Baris"), 0), []).append(d)
        for d in _fetch_kolom_rows(kol):
            if clean_str(d.get("Part Number")):
                sekarang_per_baris.setdefault(_safe_int_val(d.get("Baris"), 0), []).append(d)
        for b_int in sorted(set(sebelum_per_baris) | set(sekarang_per_baris)):
            if b_int <= 0:
                continue
            sidik_skr = sidik_lorong(sekarang_per_baris.get(b_int, []))
            if sidik_lorong(sebelum_per_baris.get(b_int, [])) != sidik_skr:
                hasil[f"{kol}-{b_int}"] = {
                    "kolom": kol,
                    "baris": b_int,
                    "sebelum": sebelum_per_baris.get(b_int, []),
                    "sesudah": sidik_skr,
                }
    return hasil


def siapkan_undo_lorong(backup_kolom: dict, daftar_lorong) -> dict:
    """
    Dipanggil SETELAH transaksi tersimpan. daftar_lorong = [(kolom, baris), ...] yang disentuh transaksi.
    Menyimpan isi lorong SEBELUM transaksi (dari backup kolom) + sidik lorong SESUDAH transaksi (dibaca ulang dari DB).
    """
    hasil = {}
    for kol, bar in daftar_lorong or []:
        kol = clean_str(kol).upper()
        b_int = _safe_int_val(bar, 0)
        kunci = f"{kol}-{b_int}"
        if not kol or b_int <= 0 or kunci in hasil:
            continue
        sebelum = [
            d for d in (backup_kolom.get(kol) or [])
            if _safe_int_val(d.get("Baris"), 0) == b_int and clean_str(d.get("Part Number"))
        ]
        hasil[kunci] = {
            "kolom": kol,
            "baris": b_int,
            "sebelum": sebelum,
            "sesudah": sidik_lorong(ambil_isi_lorong(kol, b_int)),
        }
    return hasil


def _sync_lorong_to_supabase(kolom_id: str, baris, slot_dicts: list):
    """Menulis ulang isi SATU lorong saja (lorong lain di kolom yang sama tidak disentuh)."""
    kol = clean_str(kolom_id).upper()
    b_int = _safe_int_val(baris, 0)
    now_iso = datetime.now(timezone.utc).isoformat()
    payload_map = {}
    for item in slot_dicts or []:
        pn = clean_str(item.get("Part Number")).upper()
        plt_ke = _safe_int_val(item.get("Pallet Ke"), 0)
        if not pn or plt_ke <= 0 or _safe_int_val(item.get("Baris"), b_int) != b_int:
            continue
        payload_map[plt_ke] = {
            "kolom": kol,
            "baris": b_int,
            "pallet_ke": plt_ke,
            "part_number": pn,
            "nama_produk": clean_str(item.get("Nama Produk")),
            "lot_number": clean_str(item.get("Lot Number")),
            "keterangan": clean_str(item.get("Keterangan")) or "Utuh",
            "catatan": clean_str(item.get("Catatan")),
            "approval_qc": clean_str(item.get("Approval QC")),
            "jadwal_kirim": clean_str(item.get("Jadwal Kirim")),
            "target_penerima": clean_str(item.get("Target Penerima")),
            "status": clean_str(item.get("Status")) or "Terisi",
            "updated_at": now_iso,
        }
    if payload_map:
        supabase.table(NAMA_DATABASE).upsert(list(payload_map.values()), on_conflict="kolom,baris,pallet_ke").execute()
    res_ex = (
        supabase.table(NAMA_DATABASE).select("id,pallet_ke")
        .eq("kolom", kol).eq("baris", b_int)
        .execute()
    )
    ids_hapus = [r["id"] for r in (res_ex.data or []) if _safe_int_val(r.get("pallet_ke"), 0) not in payload_map]
    if ids_hapus:
        supabase.table(NAMA_DATABASE).delete().in_("id", ids_hapus).execute()


def jalankan_undo_lorong(lorong_undo: dict):
    """
    Return (berhasil, lorong_berubah). Lorong dipulihkan HANYA bila semuanya belum berubah sejak transaksi disimpan;
    bila satu saja berubah, tidak ada yang dipulihkan.
    """
    berubah = [
        kunci for kunci, v in (lorong_undo or {}).items()
        if sidik_lorong(ambil_isi_lorong(v["kolom"], v["baris"])) != list(v.get("sesudah") or [])
    ]
    if berubah:
        return False, berubah
    for v in (lorong_undo or {}).values():
        _sync_lorong_to_supabase(v["kolom"], v["baris"], v.get("sebelum") or [])
    return True, []


def tandai_log_dibatalkan(daftar_lokasi, operator_name: str, sejak_iso: str) -> int:
    """Log MASUK/KELUAR transaksi yang di-UNDO diubah jadi arus KOREKSI `[DIBATALKAN UNDO]` (jejak audit tetap ada)."""
    lokasi_set = {clean_str(x).upper() for x in (daftar_lokasi or []) if clean_str(x)}
    op = clean_str(operator_name)
    if not lokasi_set or not op or not clean_str(sejak_iso):
        return 0
    try:
        res = (
            supabase.table(DB_LOG_MUTASI).select("id,jenis_transaksi,arus,lokasi_rak,operator")
            .gte("waktu_transaksi", sejak_iso)
            .execute()
        )
    except Exception:
        return 0
    jumlah = 0
    for r in res.data or []:
        jenis_lama = clean_str(r.get("jenis_transaksi"))
        if (
            clean_str(r.get("operator")) == op
            and clean_str(r.get("lokasi_rak")).upper() in lokasi_set
            and clean_str(r.get("arus")).upper() in {"MASUK", "KELUAR"}
            and "UNDO" not in jenis_lama.upper()
        ):
            try:
                supabase.table(DB_LOG_MUTASI).update({
                    "arus": "KOREKSI",
                    "jenis_transaksi": f"{jenis_lama} [DIBATALKAN UNDO]",
                }).eq("id", r["id"]).execute()
                jumlah += 1
            except Exception:
                pass
    return jumlah


def simpan_undo_firestore(prefix_app: str, operator_name: str, undo_dict: dict, action_msg: str, mode_label: str,
                          lorong_undo: dict = None, log_sejak: str = ""):
    payload = {
        "status": "DONE",
        "mode": mode_label,
        # Versi per lorong: snapshot kolom penuh tidak disimpan lagi (UNDO kolom penuh berbahaya)
        "undo_dict": {} if lorong_undo else undo_dict,
        "lorong_undo": lorong_undo or {},
        "log_sejak": log_sejak or "",
        "action_msg": action_msg,
        "created_at": get_waktu_jkt().strftime("%Y-%m-%d %H:%M:%S"),
    }
    st.session_state.undo_record = payload
    try:
        _upsert_json_doc(DB_UNDO_STATE, f"{prefix_app}_{operator_name}", payload)
    except Exception as e:
        _err.catat("wms_core/db_store.py · simpan_undo_firestore", e)
        st.toast(f"⚠️ Gagal simpan state undo: {e}", icon="⚠️")


def muat_undo_firestore(prefix_app: str, operator_name: str):
    try:
        for data in _read_json_doc(DB_UNDO_STATE, [f"{prefix_app}_{operator_name}"]):
            if data.get("status") == "DONE" and data.get("created_at"):
                created_dt = _parse_dt_wib(data["created_at"])
                if created_dt is not None and (get_waktu_jkt() - created_dt) <= timedelta(minutes=30):
                    st.session_state.undo_record = data
                    return
    except Exception:
        pass
    st.session_state.undo_record = None


def tutup_undo_firestore(prefix_app: str, operator_name: str, new_status: str = "CLOSED"):
    current_data = copy.deepcopy(st.session_state.get("undo_record") or {})
    current_data["status"] = new_status
    st.session_state.undo_record = {"status": new_status} if new_status == "UNDONE" else None
    try:
        _upsert_json_doc(DB_UNDO_STATE, f"{prefix_app}_{operator_name}", current_data)
    except Exception:
        pass


# ==========================================================
# 8. JADWAL PENGIRIMAN (PPIC -> QC -> FORKLIFT OUTBOUND)
# ==========================================================
@st.cache_data(ttl=60)
def get_jadwal_pengiriman(status_filter: tuple = ("OPEN", "PARTIAL")) -> list:
    """Membaca daftar jadwal pengiriman aktif dari tabel jadwal_pengiriman."""
    try:
        q = supabase.table(DB_JADWAL_KIRIM).select("*")
        if status_filter:
            q = q.in_("status", list(status_filter))
        res = q.order("id", desc=False).execute()
        hasil = []
        for r in res.data or []:
            hasil.append({
                "id": r.get("id"),
                "tanggal_kirim": clean_str(r.get("tanggal_kirim")),
                "target_penerima": clean_str(r.get("target_penerima")),
                "part_number": clean_str(r.get("part_number")).upper(),
                "nama_produk": clean_str(r.get("nama_produk")),
                "qty_pcs": _safe_int_val(r.get("qty_pcs"), 0),
                "terpenuhi_pcs": _safe_int_val(r.get("terpenuhi_pcs"), 0),
                "status": clean_str(r.get("status")).upper() or "OPEN",
                "catatan_ppic": clean_str(r.get("catatan_ppic")),
                "created_by": clean_str(r.get("created_by")),
                "created_at": clean_str(r.get("created_at")),
            })
        return hasil
    except Exception:
        return []


def simpan_jadwal_pengiriman(
    tanggal_kirim: str,
    target_penerima: str,
    part_number: str,
    nama_produk: str,
    qty_pcs: int,
    catatan_ppic: str = "",
    created_by: str = "Admin PPIC",
) -> dict:
    now_iso = datetime.now(timezone.utc).isoformat()
    payload = {
        "tanggal_kirim": clean_str(tanggal_kirim),
        "target_penerima": clean_str(target_penerima),
        "part_number": clean_str(part_number).upper(),
        "nama_produk": clean_str(nama_produk),
        "qty_pcs": _safe_int_val(qty_pcs, 0),
        "terpenuhi_pcs": 0,
        "status": "OPEN",
        "catatan_ppic": clean_str(catatan_ppic),
        "created_by": clean_str(created_by) or "Admin PPIC",
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    res = supabase.table(DB_JADWAL_KIRIM).insert(payload).execute()
    get_jadwal_pengiriman.clear()
    return (res.data or [payload])[0]


def update_realisasi_jadwal_pengiriman(jadwal_id, tambahan_pcs: int, operator: str = "") -> dict:
    res_cur = supabase.table(DB_JADWAL_KIRIM).select("*").eq("id", jadwal_id).limit(1).execute()
    rows = res_cur.data or []
    if not rows:
        return {}
    cur = rows[0]
    qty_target = _safe_int_val(cur.get("qty_pcs"), 0)
    terpenuhi_baru = _safe_int_val(cur.get("terpenuhi_pcs"), 0) + max(0, _safe_int_val(tambahan_pcs, 0))
    status_baru = "SELESAI" if terpenuhi_baru >= qty_target else ("PARTIAL" if terpenuhi_baru > 0 else "OPEN")

    upd = {
        "terpenuhi_pcs": terpenuhi_baru,
        "status": status_baru,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if clean_str(operator):
        upd["updated_by"] = clean_str(operator)

    res_upd = supabase.table(DB_JADWAL_KIRIM).update(upd).eq("id", jadwal_id).execute()
    get_jadwal_pengiriman.clear()
    return (res_upd.data or [upd])[0]


def update_status_jadwal_pengiriman(jadwal_id, status_baru: str, catatan_tambahan: str = ""):
    upd = {
        "status": clean_str(status_baru).upper(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if clean_str(catatan_tambahan):
        upd["catatan_ppic"] = clean_str(catatan_tambahan)
    supabase.table(DB_JADWAL_KIRIM).update(upd).eq("id", jadwal_id).execute()
    get_jadwal_pengiriman.clear()


def hapus_jadwal_pengiriman(jadwal_id):
    supabase.table(DB_JADWAL_KIRIM).delete().eq("id", jadwal_id).execute()
    get_jadwal_pengiriman.clear()
