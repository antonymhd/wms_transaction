# wms_core/transactions.py
import pandas as pd

from .db_store import (
    _fetch_kolom_rows,
    _resolve_kolom_id,
    _sync_kolom_to_supabase,
    get_all_racking_data,
    get_qc_approval_map,
    get_status_qc_lot,
    update_realisasi_jadwal_pengiriman,
)
from .rules import (
    is_rak_ada_secara_fisik,
    is_rak_valid_untuk_produk,
    update_bayangan_baris,
)
from .utils import (
    _safe_int_val,
    clean_str,
    get_master_konversi,
    get_satuan_kemasan,
    parse_keterangan,
    parse_qc_detail_label,
)


def proses_inbound_multi_transaction(
    transaction, doc_refs_dict, alokasi_list, lot_pilih, part_num,
    item_name, tipe_pecahan, catatan, sisi_masuk: str = "BELAKANG", approval_qc: str = ""
):
    kolom_list = [_resolve_kolom_id(k) for k in doc_refs_dict.keys()]
    backup_kolom = {}
    data_per_kolom = {}

    for kol in kolom_list:
        existing = _fetch_kolom_rows(kol)
        backup_kolom[kol] = [d.copy() for d in existing]
        data_per_kolom[kol] = [d.copy() for d in existing]

    target_clean = str(item_name).strip()

    for item_alok in alokasi_list:
        k_pilih = clean_str(item_alok["Kolom"]).upper()
        b_int = int(item_alok["Baris"])
        b_pilih = float(b_int)
        qty_p = int(item_alok["qty_p"])
        qty_c = int(item_alok["qty_c"])

        if qty_p == 0 and qty_c == 0:
            continue

        if not is_rak_ada_secara_fisik(k_pilih, b_int):
            raise ValueError(
                f"Rak {k_pilih}-{b_int} tidak tersedia secara fisik (Baris 1-4: A-E, Baris 5-16: A-F, Baris 17-28: A-G)."
            )

        if not is_rak_valid_untuk_produk(k_pilih, b_int, part_num):
            raise ValueError(
                f"Rak {k_pilih}-{b_int} bukan zona khusus untuk {item_name} (wajib Kolom E 1-4, F 5-16, atau G 17-28)."
            )

        all_col = data_per_kolom[k_pilih]
        rak_ini = sorted(
            [d for d in all_col if int(float(d.get("Baris", 0) or 0)) == b_int],
            key=lambda x: pd.to_numeric(x.get("Pallet Ke", 0), errors="coerce"),
        )
        rak_lain = [d for d in all_col if int(float(d.get("Baris", 0) or 0)) != b_int]

        existing_items = {
            str(p.get("Nama Produk", "")).strip()
            for p in rak_ini
            if str(p.get("Nama Produk", "")).strip()
        }
        if len(existing_items) >= 2:
            if target_clean not in existing_items:
                raise ValueError(
                    f"Rak {k_pilih}-{b_int} sudah terisi {len(existing_items)} jenis item lain. Tidak boleh menambah item baru berbeda!"
                )
            item_ujung = str((rak_ini[0] if sisi_masuk == "DEPAN" else rak_ini[-1]).get("Nama Produk", "")).strip()
            if item_ujung != target_clean:
                raise ValueError(
                    f"Rak {k_pilih}-{b_int} memiliki item lain di posisi {sisi_masuk.lower()}, tidak boleh dikunci dari sisi {sisi_masuk.lower()}!"
                )

        pallets_baru = [
            {
                "Kolom": k_pilih,
                "Baris": b_pilih,
                "Nama Produk": item_name,
                "Part Number": part_num,
                "Lot Number": lot_pilih,
                "Keterangan": "Utuh",
                "Catatan": catatan,
                "Approval QC": approval_qc,
                "Jadwal Kirim": "",
                "Target Penerima": "",
                "Pallet Ke": float(i + 1),
            }
            for i in range(qty_p)
        ]

        if qty_c > 0:
            pallets_baru.append(
                {
                    "Kolom": k_pilih,
                    "Baris": b_pilih,
                    "Nama Produk": item_name,
                    "Part Number": part_num,
                    "Lot Number": lot_pilih,
                    "Keterangan": f"Pecahan: {qty_c} {tipe_pecahan}",
                    "Catatan": catatan,
                    "Approval QC": approval_qc,
                    "Jadwal Kirim": "",
                    "Target Penerima": "",
                    "Pallet Ke": float(qty_p + 1),
                }
            )

        gabungan_rak = (pallets_baru + rak_ini) if sisi_masuk == "DEPAN" else (rak_ini + pallets_baru)
        gabungan_rak = update_bayangan_baris(gabungan_rak, k_pilih, b_int)

        data_per_kolom[k_pilih] = rak_lain + gabungan_rak

    for kol in kolom_list:
        _sync_kolom_to_supabase(kol, data_per_kolom[kol])

    return backup_kolom


def proses_inbound_batch_transaction(transaction, doc_refs_dict, batch_items: list):
    """
    Menyimpan 1 atau lebih item inbound sekaligus dalam satu snapshot backup kolom
    agar fitur Undo aman meskipun beberapa item masuk ke kolom yang sama.
    """
    kolom_set = {_resolve_kolom_id(k) for k in doc_refs_dict.keys()}
    for b_item in batch_items:
        for al in b_item.get("alokasi_list", []):
            if int(al.get("qty_p", 0)) > 0 or int(al.get("qty_c", 0)) > 0:
                kolom_set.add(clean_str(al["Kolom"]).upper())

    kolom_list = sorted(kolom_set)
    backup_kolom = {}
    data_per_kolom = {}

    for kol in kolom_list:
        existing = _fetch_kolom_rows(kol)
        backup_kolom[kol] = [d.copy() for d in existing]
        data_per_kolom[kol] = [d.copy() for d in existing]

    for b_item in batch_items:
        alokasi_list = b_item.get("alokasi_list", [])
        lot_pilih = b_item["lot_pilih"]
        part_num = b_item["part_num"]
        item_name = b_item["item_name"]
        tipe_pecahan = b_item["tipe_pecahan"]
        catatan = b_item.get("catatan", "")
        sisi_masuk = b_item.get("sisi_masuk", "BELAKANG")
        approval_qc = b_item.get("approval_qc", "")
        target_clean = str(item_name).strip()

        for item_alok in alokasi_list:
            k_pilih = clean_str(item_alok["Kolom"]).upper()
            b_int = int(item_alok["Baris"])
            b_pilih = float(b_int)
            qty_p = int(item_alok["qty_p"])
            qty_c = int(item_alok["qty_c"])

            if qty_p == 0 and qty_c == 0:
                continue

            if not is_rak_ada_secara_fisik(k_pilih, b_int):
                raise ValueError(
                    f"Rak {k_pilih}-{b_int} tidak tersedia secara fisik (Baris 1-4: A-E, Baris 5-16: A-F, Baris 17-28: A-G)."
                )

            if not is_rak_valid_untuk_produk(k_pilih, b_int, part_num):
                raise ValueError(
                    f"Rak {k_pilih}-{b_int} bukan zona khusus untuk {item_name} (wajib Kolom E 1-4, F 5-16, atau G 17-28)."
                )

            all_col = data_per_kolom[k_pilih]
            rak_ini = sorted(
                [d for d in all_col if int(float(d.get("Baris", 0) or 0)) == b_int],
                key=lambda x: pd.to_numeric(x.get("Pallet Ke", 0), errors="coerce"),
            )
            rak_lain = [d for d in all_col if int(float(d.get("Baris", 0) or 0)) != b_int]

            existing_items = {
                str(p.get("Nama Produk", "")).strip()
                for p in rak_ini
                if str(p.get("Nama Produk", "")).strip()
            }
            if len(existing_items) >= 2:
                if target_clean not in existing_items:
                    raise ValueError(
                        f"Rak {k_pilih}-{b_int} sudah terisi {len(existing_items)} jenis item lain. Tidak boleh menambah item baru berbeda!"
                    )
                item_ujung = str((rak_ini[0] if sisi_masuk == "DEPAN" else rak_ini[-1]).get("Nama Produk", "")).strip()
                if item_ujung != target_clean:
                    raise ValueError(
                        f"Rak {k_pilih}-{b_int} memiliki item lain di posisi {sisi_masuk.lower()}, tidak boleh dikunci dari sisi {sisi_masuk.lower()}!"
                    )

            pallets_baru = [
                {
                    "Kolom": k_pilih,
                    "Baris": b_pilih,
                    "Nama Produk": item_name,
                    "Part Number": part_num,
                    "Lot Number": lot_pilih,
                    "Keterangan": "Utuh",
                    "Catatan": catatan,
                    "Approval QC": approval_qc,
                    "Jadwal Kirim": "",
                    "Target Penerima": "",
                    "Pallet Ke": float(i + 1),
                }
                for i in range(qty_p)
            ]

            if qty_c > 0:
                pallets_baru.append(
                    {
                        "Kolom": k_pilih,
                        "Baris": b_pilih,
                        "Nama Produk": item_name,
                        "Part Number": part_num,
                        "Lot Number": lot_pilih,
                        "Keterangan": f"Pecahan: {qty_c} {tipe_pecahan}",
                        "Catatan": catatan,
                        "Approval QC": approval_qc,
                        "Jadwal Kirim": "",
                        "Target Penerima": "",
                        "Pallet Ke": float(qty_p + 1),
                    }
                )

            gabungan_rak = (pallets_baru + rak_ini) if sisi_masuk == "DEPAN" else (rak_ini + pallets_baru)
            gabungan_rak = update_bayangan_baris(gabungan_rak, k_pilih, b_int)

            data_per_kolom[k_pilih] = rak_lain + gabungan_rak

    for kol in kolom_list:
        _sync_kolom_to_supabase(kol, data_per_kolom[kol])

    return backup_kolom


def proses_pengambilan_stok(
    transaction, doc_ref, k_pilih, b_pilih, lot_pilih, part_num, item_name,
    init_pallet, init_dus, final_pallet, final_dus, satuan_kemasan, catatan_lama
):
    kol = _resolve_kolom_id(doc_ref) if doc_ref is not None else clean_str(k_pilih).upper()
    b_int = int(float(b_pilih))

    all_col_data = _fetch_kolom_rows(kol)
    if not all_col_data:
        raise ValueError("Data Kolom tidak ditemukan di database.")

    data_lama_sebelum_update = [d.copy() for d in all_col_data]
    rak_ini = sorted(
        [d for d in all_col_data if int(float(d.get("Baris", 0) or 0)) == b_int],
        key=lambda x: pd.to_numeric(x.get("Pallet Ke", 0)),
    )
    rak_lain = [d for d in all_col_data if int(float(d.get("Baris", 0) or 0)) != b_int]

    lot_records = [
        d for d in rak_ini if str(d.get("Lot Number", "")) == lot_pilih and str(d.get("Nama Produk", "")) == item_name
    ]
    db_utuh = sum(
        1
        for d in lot_records
        if "pecahan" not in str(d.get("Keterangan", "")).lower() and "eceran" not in str(d.get("Keterangan", "")).lower()
    )
    db_dus = sum(
        parse_keterangan(d.get("Keterangan", ""))[0]
        for d in lot_records
        if "pecahan" in str(d.get("Keterangan", "")).lower() or "eceran" in str(d.get("Keterangan", "")).lower()
    )
    app_qc_lama = str(lot_records[0].get("Approval QC", "")) if lot_records else ""
    jk_lama = clean_str(lot_records[0].get("Jadwal Kirim", "")) if lot_records else ""
    tp_lama = clean_str(lot_records[0].get("Target Penerima", "")) if lot_records else ""

    if db_utuh != init_pallet or db_dus != init_dus:
        raise ValueError(
            f"Stok di database baru saja berubah ({db_utuh} Pallet, {db_dus} {satuan_kemasan}). Silakan tekan 'Sinkronkan Stok'."
        )

    first_target_idx = next(
        (
            idx
            for idx, d in enumerate(rak_ini)
            if str(d.get("Lot Number", "")) == lot_pilih and str(d.get("Nama Produk", "")) == item_name
        ),
        len(rak_ini),
    )

    records_baru = [
        {
            "Kolom": kol,
            "Baris": float(b_int),
            "Nama Produk": item_name,
            "Part Number": part_num,
            "Lot Number": lot_pilih,
            "Keterangan": "Utuh",
            "Catatan": catatan_lama,
            "Approval QC": app_qc_lama,
            "Jadwal Kirim": jk_lama,
            "Target Penerima": tp_lama,
            "Pallet Ke": 0.0,
        }
        for _ in range(final_pallet)
    ]

    if final_dus > 0:
        records_baru.append(
            {
                "Kolom": kol,
                "Baris": float(b_int),
                "Nama Produk": item_name,
                "Part Number": part_num,
                "Lot Number": lot_pilih,
                "Keterangan": f"Pecahan: {final_dus} {satuan_kemasan}",
                "Catatan": catatan_lama,
                "Approval QC": app_qc_lama,
                "Jadwal Kirim": jk_lama,
                "Target Penerima": tp_lama,
                "Pallet Ke": 0.0,
            }
        )

    updated_rak_ini = []
    inserted = False
    for idx, d in enumerate(rak_ini):
        if idx == first_target_idx and not inserted:
            updated_rak_ini.extend(records_baru)
            inserted = True
        if not (str(d.get("Lot Number", "")) == lot_pilih and str(d.get("Nama Produk", "")) == item_name):
            updated_rak_ini.append(d)
    if not inserted:
        updated_rak_ini.extend(records_baru)

    updated_rak_ini = update_bayangan_baris(updated_rak_ini, kol, b_int)

    _sync_kolom_to_supabase(kol, rak_lain + updated_rak_ini)
    return data_lama_sebelum_update


def proses_turun_ke_staging(
    transaction, doc_ref_asal, doc_ref_staging,
    k_pilih, b_pilih, lot_pilih, part_num, item_name,
    init_pallet, init_dus, final_pallet, final_dus,
    turun_pallet, turun_dus, satuan_kemasan,
    catatan_rak_lama, catatan_staging
):
    kol = clean_str(k_pilih).upper()
    b_int = int(float(b_pilih))

    all_col_asal = _fetch_kolom_rows(kol)
    if not all_col_asal:
        raise ValueError(f"Data Kolom {kol} tidak ditemukan di database.")

    all_col_staging = _fetch_kolom_rows("S")
    backup_asal = [d.copy() for d in all_col_asal]
    backup_staging = [d.copy() for d in all_col_staging]

    rak_ini = sorted(
        [d for d in all_col_asal if int(float(d.get("Baris", 0) or 0)) == b_int],
        key=lambda x: pd.to_numeric(x.get("Pallet Ke", 0)),
    )
    rak_lain = [d for d in all_col_asal if int(float(d.get("Baris", 0) or 0)) != b_int]

    lot_records = [
        d for d in rak_ini if str(d.get("Lot Number", "")) == lot_pilih and str(d.get("Nama Produk", "")) == item_name
    ]
    db_utuh = sum(
        1
        for d in lot_records
        if "pecahan" not in str(d.get("Keterangan", "")).lower() and "eceran" not in str(d.get("Keterangan", "")).lower()
    )
    db_dus = sum(
        parse_keterangan(d.get("Keterangan", ""))[0]
        for d in lot_records
        if "pecahan" in str(d.get("Keterangan", "")).lower() or "eceran" in str(d.get("Keterangan", "")).lower()
    )
    app_qc_lama = str(lot_records[0].get("Approval QC", "")) if lot_records else ""

    if db_utuh != init_pallet or db_dus != init_dus:
        raise ValueError(
            f"Stok di Rak {kol}-{b_int} baru saja berubah ({db_utuh} Pallet, {db_dus} {satuan_kemasan}). Silakan tekan 'Sinkronkan Stok'."
        )

    first_target_idx = next(
        (
            idx
            for idx, d in enumerate(rak_ini)
            if str(d.get("Lot Number", "")) == lot_pilih and str(d.get("Nama Produk", "")) == item_name
        ),
        len(rak_ini),
    )

    sisa_records_asal = [
        {
            "Kolom": kol,
            "Baris": float(b_int),
            "Nama Produk": item_name,
            "Part Number": part_num,
            "Lot Number": lot_pilih,
            "Keterangan": "Utuh",
            "Catatan": catatan_rak_lama,
            "Approval QC": app_qc_lama,
            "Jadwal Kirim": "",
            "Target Penerima": "",
            "Pallet Ke": 0.0,
        }
        for _ in range(final_pallet)
    ]
    if final_dus > 0:
        sisa_records_asal.append(
            {
                "Kolom": kol,
                "Baris": float(b_int),
                "Nama Produk": item_name,
                "Part Number": part_num,
                "Lot Number": lot_pilih,
                "Keterangan": f"Pecahan: {final_dus} {satuan_kemasan}",
                "Catatan": catatan_rak_lama,
                "Approval QC": app_qc_lama,
                "Jadwal Kirim": "",
                "Target Penerima": "",
                "Pallet Ke": 0.0,
            }
        )

    updated_rak_asal = []
    inserted = False
    for idx, d in enumerate(rak_ini):
        if idx == first_target_idx and not inserted:
            updated_rak_asal.extend(sisa_records_asal)
            inserted = True
        if not (str(d.get("Lot Number", "")) == lot_pilih and str(d.get("Nama Produk", "")) == item_name):
            updated_rak_asal.append(d)
    if not inserted:
        updated_rak_asal.extend(sisa_records_asal)

    updated_rak_asal = update_bayangan_baris(updated_rak_asal, kol, b_int)

    staging_s1 = sorted(
        [d.copy() for d in all_col_staging if int(float(d.get("Baris", 0) or 0)) == 1],
        key=lambda x: pd.to_numeric(x.get("Pallet Ke", 0)),
    )
    staging_lain = [d.copy() for d in all_col_staging if int(float(d.get("Baris", 0) or 0)) != 1]

    pallets_ke_staging = [
        {
            "Kolom": "S",
            "Baris": 1.0,
            "Nama Produk": item_name,
            "Part Number": part_num,
            "Lot Number": lot_pilih,
            "Keterangan": "Utuh",
            "Catatan": catatan_staging,
            "Approval QC": app_qc_lama,
            "Jadwal Kirim": "",
            "Target Penerima": "",
            "Pallet Ke": 0.0,
        }
        for _ in range(turun_pallet)
    ]
    if turun_dus > 0:
        pallets_ke_staging.append(
            {
                "Kolom": "S",
                "Baris": 1.0,
                "Nama Produk": item_name,
                "Part Number": part_num,
                "Lot Number": lot_pilih,
                "Keterangan": f"Pecahan: {turun_dus} {satuan_kemasan}",
                "Catatan": catatan_staging,
                "Approval QC": app_qc_lama,
                "Jadwal Kirim": "",
                "Target Penerima": "",
                "Pallet Ke": 0.0,
            }
        )

    gabungan_s1 = update_bayangan_baris(staging_s1 + pallets_ke_staging, "S", 1)

    _sync_kolom_to_supabase(kol, rak_lain + updated_rak_asal)
    _sync_kolom_to_supabase("S", staging_lain + gabungan_s1)

    return {kol: backup_asal, "S": backup_staging}


def proses_turun_plotting_ke_staging_multi(
    transaction, doc_refs_asal_dict, doc_ref_staging,
    item_turun_list, jadwal_kirim, target_penerima, operator_name,
    catatan_umum: str = "", jadwal_id=None, df_master=None
):
    jk_target = clean_str(jadwal_kirim)
    tp_target = clean_str(target_penerima)

    kolom_asal_list = [_resolve_kolom_id(k) for k in doc_refs_asal_dict.keys()]
    backup_dict = {}
    work_asal = {}

    for k in kolom_asal_list:
        arr = _fetch_kolom_rows(k)
        if not arr:
            raise ValueError(f"Data Kolom {k} tidak ditemukan.")
        backup_dict[k] = [d.copy() for d in arr]
        work_asal[k] = [d.copy() for d in arr]

    all_staging = _fetch_kolom_rows("S")
    backup_dict["S"] = [d.copy() for d in all_staging]

    staging_s1 = sorted(
        [d.copy() for d in all_staging if int(float(d.get("Baris", 0) or 0)) == 1],
        key=lambda x: pd.to_numeric(x.get("Pallet Ke", 0)),
    )
    staging_lain = [d.copy() for d in all_staging if int(float(d.get("Baris", 0) or 0)) != 1]

    pallets_ke_staging = []
    ringkasan_eksekusi = []
    total_pcs_turun = 0

    for it in item_turun_list:
        k_id = clean_str(it["Kolom"]).upper()
        b_num = int(it["Baris"])
        pn = clean_str(it["Part Number"]).upper()
        nama = clean_str(it["Nama Produk"])
        lot = clean_str(it["Lot Number"])
        satuan = clean_str(it["Satuan"])
        turun_p = int(it["Turun_P"])
        turun_d = int(it["Turun_D"])
        stok_aktual_ok = bool(it.get("Stok_Aktual", True))
        catatan_aktual = clean_str(it.get("Catatan_Aktual", ""))
        dari_belakang = "BELAKANG" in clean_str(it.get("AksesPintu", "")).upper()

        if turun_p <= 0 and turun_d <= 0:
            continue

        all_col = work_asal[k_id]
        rak_ini = sorted(
            [d for d in all_col if int(float(d.get("Baris", 0) or 0)) == b_num],
            key=lambda x: pd.to_numeric(x.get("Pallet Ke", 0)),
        )
        rak_lain = [d for d in all_col if int(float(d.get("Baris", 0) or 0)) != b_num]

        idx_kandidat = [
            idx
            for idx, d in enumerate(rak_ini)
            if clean_str(d.get("Part Number")).upper() == pn
            and clean_str(d.get("Lot Number")) == lot
            and clean_str(d.get("Jadwal Kirim")) == jk_target
            and clean_str(d.get("Target Penerima")) == tp_target
        ]
        if dari_belakang:
            idx_kandidat = list(reversed(idx_kandidat))

        for idx_s in idx_kandidat:
            if not clean_str(rak_ini[idx_s].get("Approval QC")).upper().startswith("APPROVED"):
                raise ValueError(f"Rak {k_id}-{b_num} (Lot {lot}) belum berstatus APPROVED QC!")

        idx_hapus = set()
        pecahan_sisa_map = {}
        diambil_p = 0
        diambil_d_total = 0
        app_qc_ref = ""

        for idx_s in idx_kandidat:
            slot_d = rak_ini[idx_s]
            if not app_qc_ref:
                app_qc_ref = clean_str(slot_d.get("Approval QC"))

            ket_s = clean_str(slot_d.get("Keterangan")).lower()
            is_pec = "pecahan" in ket_s or "eceran" in ket_s

            if not is_pec and diambil_p < turun_p:
                idx_hapus.add(idx_s)
                diambil_p += 1
            elif is_pec and diambil_d_total < turun_d:
                qty_slot_pec = parse_keterangan(ket_s)[0]
                butuh_d = turun_d - diambil_d_total
                if qty_slot_pec <= butuh_d:
                    idx_hapus.add(idx_s)
                    diambil_d_total += qty_slot_pec
                else:
                    sisa_pec_slot = qty_slot_pec - butuh_d
                    pecahan_sisa_map[idx_s] = sisa_pec_slot
                    diambil_d_total += butuh_d

        if diambil_p < turun_p or diambil_d_total < turun_d:
            raise ValueError(
                f"Stok ter-plot di Rak {k_id}-{b_num} (Lot {lot}) berubah "
                f"({diambil_p}P {diambil_d_total}{satuan} tersedia vs {turun_p}P {turun_d}{satuan}). Silakan Sinkronkan Stok."
            )

        updated_rak_ini = []
        for idx_s, slot_d in enumerate(rak_ini):
            if idx_s in idx_hapus:
                continue
            if idx_s in pecahan_sisa_map:
                slot_d["Keterangan"] = f"Pecahan: {pecahan_sisa_map[idx_s]} {satuan}"
                slot_d["Jadwal Kirim"] = ""
                slot_d["Target Penerima"] = ""
            elif (
                clean_str(slot_d.get("Part Number")).upper() == pn
                and clean_str(slot_d.get("Lot Number")) == lot
                and clean_str(slot_d.get("Jadwal Kirim")) == jk_target
                and clean_str(slot_d.get("Target Penerima")) == tp_target
            ):
                slot_d["Jadwal Kirim"] = ""
                slot_d["Target Penerima"] = ""
            updated_rak_ini.append(slot_d)

        updated_rak_ini = update_bayangan_baris(updated_rak_ini, k_id, b_num)
        work_asal[k_id] = rak_lain + updated_rak_ini

        parsed_qc = parse_qc_detail_label(app_qc_ref)
        qc_peruntukan = parsed_qc.get("peruntukan", "")
        qc_syarat = parsed_qc.get("catatan", "")

        cat_stg = f"Customer: {tp_target} ({jk_target}) | Dari: {k_id}-{b_num} | Op: {operator_name}"
        if qc_peruntukan:
            cat_stg += f" | Untuk: {qc_peruntukan}"
        if qc_syarat:
            cat_stg += f" | Syarat QC: {qc_syarat}"
        if not stok_aktual_ok:
            cat_stg += " | [STOK TIDAK AKTUAL]"
        if catatan_aktual:
            cat_stg += f" | Ket. Fisik: {catatan_aktual}"
        if catatan_umum.strip():
            cat_stg += f" | {catatan_umum.strip()}"

        for _ in range(turun_p):
            pallets_ke_staging.append(
                {
                    "Kolom": "S",
                    "Baris": 1.0,
                    "Nama Produk": nama,
                    "Part Number": pn,
                    "Lot Number": lot,
                    "Keterangan": "Utuh",
                    "Catatan": cat_stg,
                    "Approval QC": app_qc_ref,
                    "Jadwal Kirim": jk_target,
                    "Target Penerima": tp_target,
                    "Pallet Ke": 0.0,
                }
            )
        if turun_d > 0:
            pallets_ke_staging.append(
                {
                    "Kolom": "S",
                    "Baris": 1.0,
                    "Nama Produk": nama,
                    "Part Number": pn,
                    "Lot Number": lot,
                    "Keterangan": f"Pecahan: {turun_d} {satuan}",
                    "Catatan": cat_stg,
                    "Approval QC": app_qc_ref,
                    "Jadwal Kirim": jk_target,
                    "Target Penerima": tp_target,
                    "Pallet Ke": 0.0,
                }
            )

        if df_master is not None:
            isi_p, pcs_s = get_master_konversi(df_master, pn)
            total_pcs_turun += (turun_p * isi_p) + (turun_d * pcs_s)

        ringkasan_eksekusi.append(
            {
                "Kolom": k_id,
                "Baris": b_num,
                "Part Number": pn,
                "Nama Produk": nama,
                "Lot Number": lot,
                "Satuan": satuan,
                "Turun_P": turun_p,
                "Turun_D": turun_d,
                "QC_Peruntukan": qc_peruntukan,
                "QC_Syarat": qc_syarat,
                "Stok_Aktual": stok_aktual_ok,
                "Catatan_Aktual": catatan_aktual,
            }
        )

    gabungan_s1 = update_bayangan_baris(staging_s1 + pallets_ke_staging, "S", 1)

    for k_id in kolom_asal_list:
        _sync_kolom_to_supabase(k_id, work_asal[k_id])

    _sync_kolom_to_supabase("S", staging_lain + gabungan_s1)

    if jadwal_id is not None and total_pcs_turun > 0:
        try:
            update_realisasi_jadwal_pengiriman(jadwal_id, total_pcs_turun, operator_name)
        except Exception:
            pass

    return backup_dict, ringkasan_eksekusi


# ==========================================================
# PLOTTING & UNPLOT JADWAL PENGIRIMAN (PPIC PADA RX_2D)
# ==========================================================
def proses_plotting_jadwal_rak(
    alokasi_plot_list: list,
    jadwal_kirim: str,
    target_penerima: str,
    qc_map: dict | None = None,
) -> dict:
    """
    Menyematkan Jadwal Kirim & Target Penerima pada slot rak bebas (termasuk auto-split pecahan)
    dan mengembalikan backup_dict per kolom untuk mendukung fitur Undo.
    """
    jk_target = clean_str(jadwal_kirim)
    tp_target = clean_str(target_penerima)
    if not jk_target or not tp_target:
        raise ValueError("Jadwal Kirim dan Target Penerima wajib diisi.")

    qc_map = qc_map if qc_map is not None else (get_qc_approval_map() or {})
    kolom_terlibat = sorted({clean_str(it.get("Kolom")).upper() for it in alokasi_plot_list if clean_str(it.get("Kolom"))})
    backup_dict = {}
    work_data = {}

    for kol in kolom_terlibat:
        rows = _fetch_kolom_rows(kol)
        backup_dict[kol] = [d.copy() for d in rows]
        work_data[kol] = [d.copy() for d in rows]

    for it in alokasi_plot_list:
        k_id = clean_str(it.get("Kolom")).upper()
        b_num = _safe_int_val(it.get("Baris"), 0)
        pn = clean_str(it.get("Part Number")).upper()
        lot = clean_str(it.get("Lot Number"))
        plot_p = _safe_int_val(it.get("Plot_P"), 0)
        plot_d = _safe_int_val(it.get("Plot_D"), 0)
        dari_belakang = "BELAKANG" in clean_str(it.get("AksesPintu", "")).upper()
        satuan = get_satuan_kemasan(pn)

        if plot_p <= 0 and plot_d <= 0:
            continue

        all_col = work_data[k_id]
        rak_ini = sorted(
            [d for d in all_col if _safe_int_val(d.get("Baris"), 0) == b_num],
            key=lambda x: _safe_int_val(x.get("Pallet Ke"), 0),
        )
        rak_lain = [d for d in all_col if _safe_int_val(d.get("Baris"), 0) != b_num]

        idx_kandidat = [
            idx
            for idx, d in enumerate(rak_ini)
            if clean_str(d.get("Part Number")).upper() == pn
            and clean_str(d.get("Lot Number")) == lot
            and clean_str(d.get("Jadwal Kirim")) == ""
            and clean_str(d.get("Target Penerima")) == ""
        ]
        if dari_belakang:
            idx_kandidat = list(reversed(idx_kandidat))

        terplot_p = 0
        terplot_d = 0
        pecahan_splits = []

        for idx_s in idx_kandidat:
            slot_d = rak_ini[idx_s]
            info_qc = get_status_qc_lot(qc_map, pn, lot, clean_str(slot_d.get("Approval QC")))
            if info_qc.get("status") == "SKIPPED":
                continue

            ket_s = clean_str(slot_d.get("Keterangan")).lower()
            is_pec = "pecahan" in ket_s or "eceran" in ket_s

            if not is_pec and terplot_p < plot_p:
                slot_d["Jadwal Kirim"] = jk_target
                slot_d["Target Penerima"] = tp_target
                terplot_p += 1
            elif is_pec and terplot_d < plot_d:
                qty_slot = parse_keterangan(ket_s)[0]
                butuh_d = plot_d - terplot_d
                if qty_slot <= butuh_d:
                    slot_d["Jadwal Kirim"] = jk_target
                    slot_d["Target Penerima"] = tp_target
                    terplot_d += qty_slot
                else:
                    sisa_bebas = qty_slot - butuh_d
                    slot_d["Keterangan"] = f"Pecahan: {butuh_d} {satuan}"
                    slot_d["Jadwal Kirim"] = jk_target
                    slot_d["Target Penerima"] = tp_target

                    slot_baru_bebas = slot_d.copy()
                    slot_baru_bebas.pop("id", None)
                    slot_baru_bebas["Keterangan"] = f"Pecahan: {sisa_bebas} {satuan}"
                    slot_baru_bebas["Jadwal Kirim"] = ""
                    slot_baru_bebas["Target Penerima"] = ""
                    pecahan_splits.append((idx_s, slot_baru_bebas))
                    terplot_d += butuh_d

        if terplot_p < plot_p or terplot_d < plot_d:
            raise ValueError(
                f"Stok bebas di Rak {k_id}-{b_num} (Lot {lot}) tidak mencukupi "
                f"({terplot_p}P {terplot_d}{satuan} tersedia vs {plot_p}P {plot_d}{satuan} diminta)."
            )

        for idx_ins, new_slot in sorted(pecahan_splits, key=lambda x: x[0], reverse=True):
            rak_ini.insert(idx_ins + 1, new_slot)

        rak_ini = update_bayangan_baris(rak_ini, k_id, b_num)
        work_data[k_id] = rak_lain + rak_ini

    for kol in kolom_terlibat:
        _sync_kolom_to_supabase(kol, work_data[kol])

    if kolom_terlibat:
        get_all_racking_data.clear()

    return backup_dict


def proses_batal_plotting_jadwal(
    jadwal_kirim: str,
    target_penerima: str,
    part_num: str = "",
    lot_num: str = "",
) -> tuple[dict, int]:
    """
    Melepas plotting Jadwal Kirim & Target Penerima pada rak utama (non-Staging)
    kembali menjadi stok bebas.
    """
    jk_target = clean_str(jadwal_kirim)
    tp_target = clean_str(target_penerima)
    pn_filter = clean_str(part_num).upper()
    lot_filter = clean_str(lot_num)

    semua_data = get_all_racking_data() or []
    kolom_terdampak = sorted({
        clean_str(d.get("Kolom")).upper()
        for d in semua_data
        if clean_str(d.get("Kolom")).upper() != "S"
        and clean_str(d.get("Jadwal Kirim")) == jk_target
        and clean_str(d.get("Target Penerima")) == tp_target
        and (not pn_filter or clean_str(d.get("Part Number")).upper() == pn_filter)
        and (not lot_filter or clean_str(d.get("Lot Number")) == lot_filter)
    })

    backup_dict = {}
    total_dilepas = 0

    for kol in kolom_terdampak:
        rows = _fetch_kolom_rows(kol)
        backup_dict[kol] = [d.copy() for d in rows]
        updated_rows = []
        for r in rows:
            item = r.copy()
            if (
                clean_str(item.get("Jadwal Kirim")) == jk_target
                and clean_str(item.get("Target Penerima")) == tp_target
                and (not pn_filter or clean_str(item.get("Part Number")).upper() == pn_filter)
                and (not lot_filter or clean_str(item.get("Lot Number")) == lot_filter)
            ):
                item["Jadwal Kirim"] = ""
                item["Target Penerima"] = ""
                total_dilepas += 1
            updated_rows.append(item)
        _sync_kolom_to_supabase(kol, updated_rows)

    if kolom_terdampak:
        get_all_racking_data.clear()

    return backup_dict, total_dilepas
