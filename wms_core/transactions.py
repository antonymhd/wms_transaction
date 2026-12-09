# wms_core/transactions.py
import copy
import re
from .config import NAMA_DATABASE, supabase
from .db_store import (
    _fetch_kolom_rows,
    _resolve_kolom_id,
    _sync_kolom_to_supabase,
    catat_log_mutasi,
    get_all_racking_data,
    get_jadwal_pengiriman,
    get_qc_approval_map,
    get_status_qc_lot,
)
from .rules import (
    get_max_slot,
    is_rak_ada_secara_fisik,
    is_rak_valid_untuk_produk,
    update_bayangan_baris,
)
from .utils import (
    _safe_int_val,
    clean_str,
    format_keterangan,
    get_satuan_kemasan,
    parse_keterangan,
)


def _norm_baris(val) -> int:
    return _safe_int_val(val, 0)


def _norm_pallet_ke(val) -> int:
    return _safe_int_val(val, 0)


def _sort_slots_baris(slots: list) -> list:
    return sorted(slots, key=lambda x: _norm_pallet_ke(x.get("Pallet Ke")))


def _reindex_kolom_s(kolom_s_records: list) -> list:
    """Memastikan seluruh slot pada Kolom S (Staging) memiliki nomor urut Pallet Ke yang rapat 1..N."""
    sorted_s = sorted(
        kolom_s_records,
        key=lambda x: (_norm_baris(x.get("Baris")), _norm_pallet_ke(x.get("Pallet Ke"))),
    )
    hasil = []
    for idx, orig in enumerate(sorted_s, start=1):
        item = copy.deepcopy(orig)
        item["Kolom"] = "S"
        item["Baris"] = 1.0
        item["Pallet Ke"] = float(idx)
        hasil.append(item)
    return hasil


def _append_pool_recipient(existing_tp: str, new_tp: str, detail_str: str = "") -> str:
    """Menggabungkan penerima pada slot yang sama menjadi format POOL: yang rapi tanpa duplikasi."""
    tp_lama = clean_str(existing_tp)
    tp_baru = clean_str(new_tp)
    if not tp_lama:
        return tp_baru
    if tp_lama.upper() == tp_baru.upper() and not detail_str:
        return tp_lama

    entries = []
    if tp_lama.upper().startswith("POOL:"):
        entries.extend([p.strip() for p in tp_lama[5:].split("|") if p.strip()])
    else:
        entries.append(tp_lama)

    label_baru = f"{tp_baru} ({detail_str})" if detail_str else tp_baru
    if label_baru not in entries:
        entries.append(label_baru)
    return f"POOL: {' | '.join(entries)}"


def _ambil_label_qc_lot(qc_map: dict, part_num: str, lot_num: str) -> str:
    st_qc = get_status_qc_lot(qc_map, part_num, lot_num)
    if st_qc["status"] in {"APPROVED", "SKIPPED"}:
        detail_parts = []
        if clean_str(st_qc.get("peruntukan")):
            detail_parts.append(f"Untuk: {clean_str(st_qc['peruntukan'])}")
        if clean_str(st_qc.get("catatan")):
            detail_parts.append(clean_str(st_qc["catatan"]))
        suffix = f" - {' | '.join(detail_parts)}" if detail_parts else ""
        return f"{st_qc['status']} ({st_qc.get('qc_by', '-')} | {str(st_qc.get('waktu', '-'))[5:16]}){suffix}"
    return ""


# ==========================================================
# 1. TRANSAKSI INBOUND (SINGLE & MULTI-ITEM)
# ==========================================================
def proses_inbound_batch_transaction(
    transaction,
    doc_ref,
    kolom_str: str,
    baris_int: int,
    sisi_masuk: str,
    batch_list: list,
    part_num: str,
    nama_produk: str,
    catatan_op: str = "",
):
    kol_id = _resolve_kolom_id(doc_ref or kolom_str)
    bar_int = _norm_baris(baris_int)
    pn_clean = clean_str(part_num).upper()
    nama_clean = clean_str(nama_produk)
    cat_clean = clean_str(catatan_op)
    sisi_clean = clean_str(sisi_masuk).upper() or "DEPAN"

    if kol_id != "S":
        if not is_rak_ada_secara_fisik(kol_id, bar_int):
            raise ValueError(f"Lokasi rak {kol_id}-{bar_int} tidak tersedia secara fisik.")
        if not is_rak_valid_untuk_produk(kol_id, bar_int, pn_clean):
            raise ValueError(f"Part Number {pn_clean} tidak diizinkan masuk ke zona {kol_id}-{bar_int}.")

    all_kolom = _fetch_kolom_rows(kol_id)
    if kol_id == "S":
        baris_lama = _reindex_kolom_s(all_kolom)
        other_rows = []
    else:
        baris_lama = _sort_slots_baris([r for r in all_kolom if _norm_baris(r.get("Baris")) == bar_int])
        other_rows = [r for r in all_kolom if _norm_baris(r.get("Baris")) != bar_int]

    qc_map = get_qc_approval_map()
    satuan = get_satuan_kemasan(pn_clean)
    palet_baru = []

    for b in (batch_list or []):
        lot_clean = clean_str(b.get("lot")).upper()
        utuh = max(0, _safe_int_val(b.get("utuh"), 0))
        pecahan = max(0, _safe_int_val(b.get("pecahan"), 0))
        eceran = max(0, _safe_int_val(b.get("eceran"), 0))
        label_qc = _ambil_label_qc_lot(qc_map, pn_clean, lot_clean)

        for _ in range(utuh):
            palet_baru.append({
                "Kolom": kol_id,
                "Baris": float(1 if kol_id == "S" else bar_int),
                "Pallet Ke": 0.0,
                "Part Number": pn_clean,
                "Nama Produk": nama_clean,
                "Lot Number": lot_clean,
                "Keterangan": "Utuh",
                "Catatan": cat_clean,
                "Approval QC": label_qc,
                "Jadwal Kirim": "",
                "Target Penerima": "",
                "Status": "Terisi",
            })

        if pecahan > 0 or eceran > 0:
            palet_baru.append({
                "Kolom": kol_id,
                "Baris": float(1 if kol_id == "S" else bar_int),
                "Pallet Ke": 0.0,
                "Part Number": pn_clean,
                "Nama Produk": nama_clean,
                "Lot Number": lot_clean,
                "Keterangan": format_keterangan(pecahan, eceran, satuan),
                "Catatan": cat_clean,
                "Approval QC": label_qc,
                "Jadwal Kirim": "",
                "Target Penerima": "",
                "Status": "Terisi",
            })

    if not palet_baru:
        raise ValueError("Tidak ada palet valid untuk diproses inbound.")

    if kol_id == "S":
        gabungan = _reindex_kolom_s(baris_lama + palet_baru)
        _sync_kolom_to_supabase(kol_id, gabungan)
    else:
        if sisi_clean == "BELAKANG":
            gabungan = baris_lama + palet_baru
        else:
            gabungan = palet_baru + baris_lama
        updated_baris = update_bayangan_baris(gabungan, kol_id, bar_int)
        _sync_kolom_to_supabase(kol_id, other_rows + updated_baris)

    get_all_racking_data.clear()
    return copy.deepcopy(all_kolom)


def proses_inbound_multi_transaction(
    transaction,
    doc_ref,
    kolom_str: str,
    baris_int: int,
    sisi_masuk: str,
    items_list: list,
    catatan_op: str = "",
):
    kol_id = _resolve_kolom_id(doc_ref or kolom_str)
    bar_int = _norm_baris(baris_int)
    cat_clean = clean_str(catatan_op)
    sisi_clean = clean_str(sisi_masuk).upper() or "DEPAN"

    if kol_id != "S" and not is_rak_ada_secara_fisik(kol_id, bar_int):
        raise ValueError(f"Lokasi rak {kol_id}-{bar_int} tidak tersedia secara fisik.")

    all_kolom = _fetch_kolom_rows(kol_id)
    if kol_id == "S":
        baris_lama = _reindex_kolom_s(all_kolom)
        other_rows = []
    else:
        baris_lama = _sort_slots_baris([r for r in all_kolom if _norm_baris(r.get("Baris")) == bar_int])
        other_rows = [r for r in all_kolom if _norm_baris(r.get("Baris")) != bar_int]

    qc_map = get_qc_approval_map()
    palet_baru = []

    for it in (items_list or []):
        pn_clean = clean_str(it.get("part_num")).upper()
        nama_clean = clean_str(it.get("nama_produk"))
        if not pn_clean:
            continue
        if kol_id != "S" and not is_rak_valid_untuk_produk(kol_id, bar_int, pn_clean):
            raise ValueError(f"Part Number {pn_clean} tidak diizinkan masuk ke zona {kol_id}-{bar_int}.")

        satuan = get_satuan_kemasan(pn_clean)
        batches = it.get("batches") or [
            {
                "lot": it.get("lot"),
                "utuh": it.get("utuh", 0),
                "pecahan": it.get("pecahan", 0),
                "eceran": it.get("eceran", 0),
            }
        ]
        for b in batches:
            lot_clean = clean_str(b.get("lot")).upper()
            utuh = max(0, _safe_int_val(b.get("utuh"), 0))
            pecahan = max(0, _safe_int_val(b.get("pecahan"), 0))
            eceran = max(0, _safe_int_val(b.get("eceran"), 0))
            label_qc = _ambil_label_qc_lot(qc_map, pn_clean, lot_clean)

            for _ in range(utuh):
                palet_baru.append({
                    "Kolom": kol_id,
                    "Baris": float(1 if kol_id == "S" else bar_int),
                    "Pallet Ke": 0.0,
                    "Part Number": pn_clean,
                    "Nama Produk": nama_clean,
                    "Lot Number": lot_clean,
                    "Keterangan": "Utuh",
                    "Catatan": cat_clean,
                    "Approval QC": label_qc,
                    "Jadwal Kirim": "",
                    "Target Penerima": "",
                    "Status": "Terisi",
                })

            if pecahan > 0 or eceran > 0:
                palet_baru.append({
                    "Kolom": kol_id,
                    "Baris": float(1 if kol_id == "S" else bar_int),
                    "Pallet Ke": 0.0,
                    "Part Number": pn_clean,
                    "Nama Produk": nama_clean,
                    "Lot Number": lot_clean,
                    "Keterangan": format_keterangan(pecahan, eceran, satuan),
                    "Catatan": cat_clean,
                    "Approval QC": label_qc,
                    "Jadwal Kirim": "",
                    "Target Penerima": "",
                    "Status": "Terisi",
                })

    if not palet_baru:
        raise ValueError("Tidak ada item palet valid pada daftar multi-inbound.")

    if kol_id == "S":
        gabungan = _reindex_kolom_s(baris_lama + palet_baru)
        _sync_kolom_to_supabase(kol_id, gabungan)
    else:
        gabungan = (baris_lama + palet_baru) if sisi_clean == "BELAKANG" else (palet_baru + baris_lama)
        updated_baris = update_bayangan_baris(gabungan, kol_id, bar_int)
        _sync_kolom_to_supabase(kol_id, other_rows + updated_baris)

    get_all_racking_data.clear()
    return copy.deepcopy(all_kolom)


# ==========================================================
# 2. TRANSAKSI OUTBOUND / PENGAMBILAN STOK
# ==========================================================
def proses_pengambilan_stok(
    kolom_str: str,
    baris_int: int,
    part_num: str,
    nama_produk: str,
    lot_num: str,
    target_slot_ke: int,
    ambil_utuh: int = 0,
    sisa_pecahan: int = 0,
    sisa_eceran: int = 0,
    is_pecahan_mode: bool = False,
    jenis_transaksi: str = "OUTBOUND",
    keterangan_log: str = "",
):
    kol_id = clean_str(kolom_str).upper()
    bar_int = _norm_baris(baris_int)
    pn_clean = clean_str(part_num).upper()
    lot_clean = clean_str(lot_num).upper()
    slot_ke = _norm_pallet_ke(target_slot_ke)
    satuan = get_satuan_kemasan(pn_clean)

    all_kolom = _fetch_kolom_rows(kol_id)
    backup_kolom = copy.deepcopy(all_kolom)

    if kol_id == "S":
        baris_slots = _reindex_kolom_s(all_kolom)
        other_rows = []
    else:
        baris_slots = _sort_slots_baris([r for r in all_kolom if _norm_baris(r.get("Baris")) == bar_int])
        other_rows = [r for r in all_kolom if _norm_baris(r.get("Baris")) != bar_int]

    if is_pecahan_mode:
        target_idx = next(
            (i for i, s in enumerate(baris_slots) if _norm_pallet_ke(s.get("Pallet Ke")) == slot_ke),
            -1,
        )
        if target_idx < 0:
            raise ValueError(f"Slot #{slot_ke} pada {kol_id}-{bar_int} tidak ditemukan (mungkin sudah termutasi).")

        slot_obj = baris_slots[target_idx]
        if clean_str(slot_obj.get("Part Number")).upper() != pn_clean:
            raise ValueError(f"Isi slot #{slot_ke} berubah menjadi {slot_obj.get('Part Number')}, mutasi dibatalkan.")

        if _safe_int_val(sisa_pecahan, 0) <= 0 and _safe_int_val(sisa_eceran, 0) <= 0:
            baris_slots.pop(target_idx)
        else:
            slot_obj["Keterangan"] = format_keterangan(sisa_pecahan, sisa_eceran, satuan)
            slot_obj["Jadwal Kirim"] = ""
            slot_obj["Target Penerima"] = ""
            slot_obj["Status"] = "Terisi"
    else:
        qty_keluar = max(1, _safe_int_val(ambil_utuh, 1))
        kandidat_idx = [
            i for i, s in enumerate(baris_slots)
            if clean_str(s.get("Part Number")).upper() == pn_clean
            and (not lot_clean or clean_str(s.get("Lot Number")).upper() == lot_clean)
            and "pecahan" not in clean_str(s.get("Keterangan")).lower()
            and "eceran" not in clean_str(s.get("Keterangan")).lower()
        ]
        if len(kandidat_idx) < qty_keluar:
            raise ValueError(
                f"Stok palet utuh {pn_clean} (Lot {lot_clean}) di {kol_id}-{bar_int} tersisa {len(kandidat_idx)} palet, "
                f"tidak cukup untuk mengeluarkan {qty_keluar} palet."
            )
        # Prioritaskan urutan berdasarkan kedekatan ke target_slot_ke
        kandidat_idx.sort(key=lambda i: abs(_norm_pallet_ke(baris_slots[i].get("Pallet Ke")) - slot_ke))
        hapus_set = set(kandidat_idx[:qty_keluar])
        baris_slots = [s for i, s in enumerate(baris_slots) if i not in hapus_set]

    if kol_id == "S":
        _sync_kolom_to_supabase(kol_id, _reindex_kolom_s(baris_slots))
    else:
        updated_baris = update_bayangan_baris(baris_slots, kol_id, bar_int)
        _sync_kolom_to_supabase(kol_id, other_rows + updated_baris)

    get_all_racking_data.clear()
    return backup_kolom


# ==========================================================
# 3. TURUNKAN STOK KE STAGING (KOLOM S)
# ==========================================================
def proses_turun_ke_staging(
    kolom_sumber: str,
    baris_sumber: int,
    daftar_slot_ke: list,
    catatan_staging: str = "",
):
    kol_src = clean_str(kolom_sumber).upper()
    bar_src = _norm_baris(baris_sumber)
    if kol_src == "S":
        raise ValueError("Lokasi sumber sudah berada di Staging (Kolom S).")

    target_set = {_norm_pallet_ke(x) for x in (daftar_slot_ke or []) if _norm_pallet_ke(x) > 0}
    if not target_set:
        raise ValueError("Pilih minimal 1 slot untuk diturunkan ke Staging.")

    all_src = _fetch_kolom_rows(kol_src)
    all_stg = _fetch_kolom_rows("S")
    backup_map = {kol_src: copy.deepcopy(all_src), "S": copy.deepcopy(all_stg)}

    baris_src = _sort_slots_baris([r for r in all_src if _norm_baris(r.get("Baris")) == bar_src])
    other_src = [r for r in all_src if _norm_baris(r.get("Baris")) != bar_src]

    dipindah = []
    sisa_src = []
    for s in baris_src:
        if _norm_pallet_ke(s.get("Pallet Ke")) in target_set:
            item_stg = copy.deepcopy(s)
            item_stg["Kolom"] = "S"
            item_stg["Baris"] = 1.0
            cat_lama = clean_str(item_stg.get("Catatan"))
            cat_baru = clean_str(catatan_staging)
            if cat_baru:
                item_stg["Catatan"] = f"{cat_baru} | {cat_lama}" if cat_lama else cat_baru
            dipindah.append(item_stg)
        else:
            sisa_src.append(s)

    if not dipindah:
        raise ValueError("Slot yang dipilih tidak ditemukan pada lorong sumber.")

    updated_src = update_bayangan_baris(sisa_src, kol_src, bar_src)
    updated_stg = _reindex_kolom_s(_reindex_kolom_s(all_stg) + dipindah)

    _sync_kolom_to_supabase(kol_src, other_src + updated_src)
    _sync_kolom_to_supabase("S", updated_stg)
    get_all_racking_data.clear()
    return backup_map, dipindah


# ==========================================================
# 4. PLOTTING JADWAL KIRIM KE SLOT RAK & TURUN STAGING MULTI
# ==========================================================
def proses_plotting_jadwal_rak(
    daftar_plot_slots: list,
    jadwal_kirim: str,
    target_penerima: str,
    operator_name: str = "Admin PPIC",
):
    jk_clean = clean_str(jadwal_kirim)
    tp_clean = clean_str(target_penerima)
    if not daftar_plot_slots:
        raise ValueError("Tidak ada slot yang dipilih untuk di-plotting.")

    by_kolom = {}
    for p in daftar_plot_slots:
        kol = clean_str(p.get("Kolom")).upper()
        by_kolom.setdefault(kol, []).append(p)

    backup_map = {}
    for kol, items in by_kolom.items():
        all_kol = _fetch_kolom_rows(kol)
        backup_map[kol] = copy.deepcopy(all_kol)

        idx_lookup = {
            (_norm_baris(r.get("Baris")), _norm_pallet_ke(r.get("Pallet Ke"))): i
            for i, r in enumerate(all_kol)
        }

        for p in items:
            bar = _norm_baris(p.get("Baris"))
            plt_ke = _norm_pallet_ke(p.get("Pallet Ke"))
            i_row = idx_lookup.get((bar, plt_ke))
            if i_row is None:
                raise ValueError(f"Slot {kol}-{bar} #{plt_ke} tidak ditemukan saat proses plotting.")

            row_obj = all_kol[i_row]
            existing_jk = clean_str(row_obj.get("Jadwal Kirim"))
            existing_tp = clean_str(row_obj.get("Target Penerima"))
            detail_plot = clean_str(p.get("Detail_Plot"))

            if existing_jk and existing_jk != jk_clean:
                raise ValueError(
                    f"Slot {kol}-{bar} #{plt_ke} sudah ter-plot untuk jadwal berbeda ({existing_jk} - {existing_tp})."
                )

            row_obj["Jadwal Kirim"] = jk_clean
            if existing_tp:
                row_obj["Target Penerima"] = _append_pool_recipient(existing_tp, tp_clean, detail_plot)
            else:
                row_obj["Target Penerima"] = tp_clean
            row_obj["Status"] = "Terplot"

        _sync_kolom_to_supabase(kol, all_kol)

    get_all_racking_data.clear()
    return backup_map


def proses_turun_plotting_ke_staging_multi(
    jadwal_kirim: str,
    target_penerima: str,
    part_num: str,
    lot_num: str = "",
    catatan_staging: str = "",
):
    jk_clean = clean_str(jadwal_kirim)
    tp_clean = clean_str(target_penerima)
    pn_clean = clean_str(part_num).upper()
    lot_clean = clean_str(lot_num).upper()

    res_match = (
        supabase.table(NAMA_DATABASE)
        .select("kolom,baris,pallet_ke")
        .neq("kolom", "S")
        .eq("jadwal_kirim", jk_clean)
        .eq("part_number", pn_clean)
        .execute()
    )
    kolom_terlibat = sorted(list({clean_str(r.get("kolom")).upper() for r in (res_match.data or []) if clean_str(r.get("kolom"))}))
    if not kolom_terlibat:
        raise ValueError("Tidak ditemukan slot ter-plot pada rak utama untuk kriteria tersebut.")

    all_stg = _fetch_kolom_rows("S")
    backup_map = {"S": copy.deepcopy(all_stg)}
    dipindah_total = []

    for kol in kolom_terlibat:
        all_kol = _fetch_kolom_rows(kol)
        backup_map[kol] = copy.deepcopy(all_kol)

        baris_terdampak = sorted(list({_norm_baris(r.get("Baris")) for r in all_kol}))
        rebuilt_kol = []
        for bar in baris_terdampak:
            b_slots = _sort_slots_baris([r for r in all_kol if _norm_baris(r.get("Baris")) == bar])
            sisa_b = []
            for s in b_slots:
                match_jk = clean_str(s.get("Jadwal Kirim")) == jk_clean
                match_pn = clean_str(s.get("Part Number")).upper() == pn_clean
                match_lot = (not lot_clean) or (clean_str(s.get("Lot Number")).upper() == lot_clean)
                tp_slot = clean_str(s.get("Target Penerima"))
                match_tp = (not tp_clean) or (tp_slot == tp_clean) or (tp_clean in tp_slot)

                if match_jk and match_pn and match_lot and match_tp:
                    item_stg = copy.deepcopy(s)
                    item_stg["Kolom"] = "S"
                    item_stg["Baris"] = 1.0
                    cat_lama = clean_str(item_stg.get("Catatan"))
                    cat_baru = clean_str(catatan_staging)
                    if cat_baru:
                        item_stg["Catatan"] = f"{cat_baru} | {cat_lama}" if cat_lama else cat_baru
                    dipindah_total.append(item_stg)
                else:
                    sisa_b.append(s)

            rebuilt_kol.extend(update_bayangan_baris(sisa_b, kol, bar))

        _sync_kolom_to_supabase(kol, rebuilt_kol)

    if not dipindah_total:
        raise ValueError("Tidak ada slot cocok yang berhasil dipindahkan ke Staging.")

    updated_stg = _reindex_kolom_s(_reindex_kolom_s(all_stg) + dipindah_total)
    _sync_kolom_to_supabase("S", updated_stg)
    get_all_racking_data.clear()
    return backup_map, dipindah_total


def proses_batal_plotting_jadwal(
    jadwal_kirim: str,
    target_penerima: str,
    part_num: str = "",
    lot_num: str = "",
):
    jk_clean = clean_str(jadwal_kirim)
    tp_clean = clean_str(target_penerima)
    pn_clean = clean_str(part_num).upper()
    lot_clean = clean_str(lot_num).upper()

    q = supabase.table(NAMA_DATABASE).select("kolom").eq("jadwal_kirim", jk_clean)
    if pn_clean:
        q = q.eq("part_number", pn_clean)
    res_k = q.execute()
    kolom_terlibat = sorted(list({clean_str(r.get("kolom")).upper() for r in (res_k.data or []) if clean_str(r.get("kolom"))}))

    jumlah_dilepas = 0
    for kol in kolom_terlibat:
        all_kol = _fetch_kolom_rows(kol)
        ada_ubah = False
        for s in all_kol:
            if clean_str(s.get("Jadwal Kirim")) != jk_clean:
                continue
            if pn_clean and clean_str(s.get("Part Number")).upper() != pn_clean:
                continue
            if lot_clean and clean_str(s.get("Lot Number")).upper() != lot_clean:
                continue

            tp_slot = clean_str(s.get("Target Penerima"))
            if tp_clean and tp_slot != tp_clean and tp_clean not in tp_slot:
                continue

            if tp_slot.upper().startswith("POOL:") and tp_clean:
                parts = [p.strip() for p in tp_slot[5:].split("|") if p.strip()]
                sisa_parts = [p for p in parts if not p.startswith(tp_clean)]
                if sisa_parts:
                    s["Target Penerima"] = sisa_parts[0] if len(sisa_parts) == 1 else f"POOL: {' | '.join(sisa_parts)}"
                else:
                    s["Jadwal Kirim"] = ""
                    s["Target Penerima"] = ""
                    s["Status"] = "Terisi"
            else:
                s["Jadwal Kirim"] = ""
                s["Target Penerima"] = ""
                s["Status"] = "Terisi"

            ada_ubah = True
            jumlah_dilepas += 1

        if ada_ubah:
            _sync_kolom_to_supabase(kol, all_kol)

    get_all_racking_data.clear()
    get_jadwal_pengiriman.clear()
    return jumlah_dilepas
