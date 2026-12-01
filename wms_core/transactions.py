import pandas as pd

from .db_store import _fetch_kolom_rows, _resolve_kolom_id, _sync_kolom_to_supabase
from .rules import _kapasitas_baris, is_rak_ada_secara_fisik, is_rak_valid_untuk_produk
from .utils import clean_str, parse_keterangan, parse_qc_detail_label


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

    in_is_sac = str(part_num).strip().upper().endswith("C")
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
                f"Rak {k_pilih}-{b_int} bukan zona khusus untuk {item_name} (wajib Kolom F baris 5-16 atau Kolom G baris 17-28)."
            )

        all_col = data_per_kolom[k_pilih]
        rak_ini = sorted(
            [d for d in all_col if int(float(d.get("Baris", 0) or 0)) == b_int],
            key=lambda x: pd.to_numeric(x.get("Pallet Ke", 0), errors="coerce"),
        )
        rak_lain = [d for d in all_col if int(float(d.get("Baris", 0) or 0)) != b_int]

        existing_items = {str(p.get("Nama Produk", "")).strip() for p in rak_ini if str(p.get("Nama Produk", "")).strip()}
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

        max_sac, max_dus = _kapasitas_baris(b_int)
        used_cap = sum(
            (1.0 / max_sac) if str(p.get("Part Number", "")).strip().upper().endswith("C") else (1.0 / max_dus)
            for p in rak_ini
        )

        slot_masuk = qty_p + (1 if qty_c > 0 else 0)
        inc_cap = (slot_masuk / max_sac) if in_is_sac else (slot_masuk / max_dus)
        if used_cap + inc_cap > 1.0001:
            raise ValueError(
                f"Rak {k_pilih}-{b_int} melebihi kapasitas maksimal baris ({max_sac if in_is_sac else max_dus} palet)."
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
        for idx_p, d in enumerate(gabungan_rak, 1):
            d["Pallet Ke"] = float(idx_p)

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

    for i, d in enumerate(updated_rak_ini, 1):
        d["Pallet Ke"] = float(i)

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

    for i, d in enumerate(updated_rak_asal, 1):
        d["Pallet Ke"] = float(i)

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

    gabungan_s1 = staging_s1 + pallets_ke_staging
    for i, d in enumerate(gabungan_s1, 1):
        d["Pallet Ke"] = float(i)

    _sync_kolom_to_supabase(kol, rak_lain + updated_rak_asal)
    _sync_kolom_to_supabase("S", staging_lain + gabungan_s1)

    return {kol: backup_asal, "S": backup_staging}


def proses_turun_plotting_ke_staging_multi(
    transaction, doc_refs_asal_dict, doc_ref_staging,
    item_turun_list, jadwal_kirim, target_penerima, operator_name, catatan_umum: str = ""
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

        for i_pos, d in enumerate(updated_rak_ini, 1):
            d["Pallet Ke"] = float(i_pos)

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

    gabungan_s1 = staging_s1 + pallets_ke_staging
    for i_pos, d in enumerate(gabungan_s1, 1):
        d["Pallet Ke"] = float(i_pos)

    for k_id in kolom_asal_list:
        _sync_kolom_to_supabase(k_id, work_asal[k_id])

    _sync_kolom_to_supabase("S", staging_lain + gabungan_s1)
    return backup_dict, ringkasan_eksekusi
