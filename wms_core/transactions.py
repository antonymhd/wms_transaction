# wms_core/transactions.py
import pandas as pd

import aturan_kemasan as _ak

from .db_store import (
    _fetch_kolom_rows,
    _resolve_kolom_id,
    simpan_perubahan_kolom,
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
    format_tag_campur_2_lot,
    get_master_konversi,
    get_satuan_kemasan,
    TAG_RETUR_WIP,
    parse_keterangan,
    parse_qc_detail_label,
    parse_tag_campur_2_lot,
    potong_stok_palet_campur,
    strip_tag_campur_2_lot,
)


def _build_pallets_inbound_alokasi(
    k_pilih: str,
    b_pilih: float,
    item_name: str,
    part_num: str,
    lot_pilih: str,
    qty_p: int,
    qty_c: int,
    tipe_pecahan: str,
    catatan: str,
    approval_qc: str,
    palet_campur: dict | None = None,
) -> list:
    """
    Menyusun daftar slot palet baru dari urutan DEPAN (pintu keluar) ke BELAKANG (pintu masuk):
    1. Palet Campur (LOT_LAMA + LOT_BARU) -> paling depan (DEPAN)
    2. Palet Utuh Murni (Lot Shift Sekarang) -> di tengah
    3. Palet Pecahan Akhir Jadwal (Lot Shift Sekarang) -> paling belakang (BELAKANG)
    """
    pallets_baru = []

    if isinstance(palet_campur, dict) and clean_str(palet_campur.get("lot_number")):
        cat_campur = clean_str(palet_campur.get("catatan"))
        cat_dasar = clean_str(catatan)
        if cat_campur and cat_dasar and cat_dasar not in cat_campur:
            cat_gab = f"{cat_campur} | {cat_dasar}"
        else:
            cat_gab = cat_campur or cat_dasar

        pallets_baru.append(
            {
                "Kolom": k_pilih,
                "Baris": b_pilih,
                "Nama Produk": item_name,
                "Part Number": part_num,
                "Lot Number": clean_str(palet_campur.get("lot_number")),
                "Keterangan": clean_str(palet_campur.get("keterangan")) or "Utuh",
                "Catatan": cat_gab,
                "Approval QC": clean_str(palet_campur.get("approval_qc")) or approval_qc,
                "Jadwal Kirim": "",
                "Target Penerima": "",
                "Pallet Ke": float(len(pallets_baru) + 1),
            }
        )

    for _ in range(qty_p):
        pallets_baru.append(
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
                "Pallet Ke": float(len(pallets_baru) + 1),
            }
        )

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
                "Pallet Ke": float(len(pallets_baru) + 1),
            }
        )

    return pallets_baru


def _split_porsi_campur_keluar(lot_str: str, catatan_str: str, qty_ambil: int, satuan: str) -> dict:
    """
    Memisahkan porsi yang diambil keluar/di-plot (mendahulukan LOT_LAMA)
    dengan porsi sisa di rak pada palet gabungan 2 lot.
    """
    komp = parse_tag_campur_2_lot(catatan_str)
    cat_dasar = strip_tag_campur_2_lot(catatan_str)
    if len(komp) < 2:
        return {
            "is_campur": False,
            "ambil_lot": clean_str(lot_str),
            "ambil_tag": "",
            "sisa_lot": clean_str(lot_str),
            "sisa_catatan": clean_str(catatan_str),
            "sisa_qty": 0,
        }

    (l_lama, q_lama), (l_baru, q_baru) = komp[0], komp[1]
    ambil_lama = min(q_lama, max(0, _safe_int_val(qty_ambil, 0)))
    rem_ambil = max(0, _safe_int_val(qty_ambil, 0)) - ambil_lama
    ambil_baru = min(q_baru, rem_ambil)

    sisa_lama = q_lama - ambil_lama
    sisa_baru = q_baru - ambil_baru

    if ambil_lama > 0 and ambil_baru > 0:
        ambil_lot = f"{l_lama} + {l_baru}"
        ambil_tag = format_tag_campur_2_lot(l_lama, ambil_lama, l_baru, ambil_baru)
    elif ambil_lama > 0:
        ambil_lot = l_lama
        ambil_tag = ""
    else:
        ambil_lot = l_baru
        ambil_tag = ""

    res_sisa = potong_stok_palet_campur(
        lot_str=lot_str,
        catatan_str=catatan_str,
        qty_ambil=qty_ambil,
        satuan=satuan,
    )
    return {
        "is_campur": True,
        "ambil_lot": ambil_lot,
        "ambil_tag": ambil_tag,
        "sisa_lot": res_sisa["lot_number"],
        "sisa_catatan": res_sisa["catatan"] if not res_sisa["depleted"] else cat_dasar,
        "sisa_qty": sisa_lama + sisa_baru,
    }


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

    target_clean = _ak.kode_keluarga(part_num) or str(item_name).strip()

    for idx_alok, item_alok in enumerate(alokasi_list):
        k_pilih = clean_str(item_alok["Kolom"]).upper()
        b_int = int(item_alok["Baris"])
        b_pilih = float(b_int)
        qty_p = int(item_alok["qty_p"])
        qty_c = int(item_alok["qty_c"])
        palet_campur = item_alok.get("palet_campur")

        if qty_p == 0 and qty_c == 0 and not palet_campur:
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
            _ak.kode_keluarga(p.get("Part Number")) or str(p.get("Nama Produk", "")).strip()
            for p in rak_ini
            if str(p.get("Part Number", "")).strip() or str(p.get("Nama Produk", "")).strip()
        }
        if len(existing_items) >= 2 and not item_alok.get("override"):
            if target_clean not in existing_items:
                raise ValueError(
                    f"Rak {k_pilih}-{b_int} sudah terisi {len(existing_items)} jenis item lain. Tidak boleh menambah item baru berbeda!"
                )
            p_ujung = rak_ini[0] if sisi_masuk == "DEPAN" else rak_ini[-1]
            item_ujung = _ak.kode_keluarga(p_ujung.get("Part Number")) or str(p_ujung.get("Nama Produk", "")).strip()
            if item_ujung != target_clean:
                raise ValueError(
                    f"Rak {k_pilih}-{b_int} memiliki item lain di posisi {sisi_masuk.lower()}, tidak boleh dikunci dari sisi {sisi_masuk.lower()}!"
                )

        pallets_baru = _build_pallets_inbound_alokasi(
            k_pilih=k_pilih,
            b_pilih=b_pilih,
            item_name=item_name,
            part_num=part_num,
            lot_pilih=lot_pilih,
            qty_p=qty_p,
            qty_c=qty_c,
            tipe_pecahan=tipe_pecahan,
            catatan=catatan,
            approval_qc=approval_qc,
            palet_campur=palet_campur,
        )

        gabungan_rak = (pallets_baru + rak_ini) if sisi_masuk == "DEPAN" else (rak_ini + pallets_baru)
        gabungan_rak = update_bayangan_baris(gabungan_rak, k_pilih, b_int)

        data_per_kolom[k_pilih] = rak_lain + gabungan_rak

    simpan_perubahan_kolom([(kol, backup_kolom[kol], data_per_kolom[kol]) for kol in kolom_list])

    return backup_kolom


def proses_inbound_batch_transaction(transaction, doc_refs_dict, batch_items: list):
    """
    Menyimpan 1 atau lebih item inbound sekaligus dalam satu snapshot backup kolom
    agar fitur Undo aman meskipun beberapa item masuk ke kolom yang sama.
    """
    kolom_set = {_resolve_kolom_id(k) for k in doc_refs_dict.keys()}
    for b_item in batch_items:
        for al in b_item.get("alokasi_list", []):
            if int(al.get("qty_p", 0)) > 0 or int(al.get("qty_c", 0)) > 0 or al.get("palet_campur"):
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
        target_clean = _ak.kode_keluarga(part_num) or str(item_name).strip()

        for idx_alok, item_alok in enumerate(alokasi_list):
            k_pilih = clean_str(item_alok["Kolom"]).upper()
            b_int = int(item_alok["Baris"])
            b_pilih = float(b_int)
            qty_p = int(item_alok["qty_p"])
            qty_c = int(item_alok["qty_c"])
            palet_campur = item_alok.get("palet_campur") or (
                b_item.get("palet_campur") if idx_alok == 0 else None
            )

            if qty_p == 0 and qty_c == 0 and not palet_campur:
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
                _ak.kode_keluarga(p.get("Part Number")) or str(p.get("Nama Produk", "")).strip()
                for p in rak_ini
                if str(p.get("Part Number", "")).strip() or str(p.get("Nama Produk", "")).strip()
            }
            if len(existing_items) >= 2 and not item_alok.get("override"):
                if target_clean not in existing_items:
                    raise ValueError(
                        f"Rak {k_pilih}-{b_int} sudah terisi {len(existing_items)} jenis item lain. Tidak boleh menambah item baru berbeda!"
                    )
                p_ujung = rak_ini[0] if sisi_masuk == "DEPAN" else rak_ini[-1]
                item_ujung = _ak.kode_keluarga(p_ujung.get("Part Number")) or str(p_ujung.get("Nama Produk", "")).strip()
                if item_ujung != target_clean:
                    raise ValueError(
                        f"Rak {k_pilih}-{b_int} memiliki item lain di posisi {sisi_masuk.lower()}, tidak boleh dikunci dari sisi {sisi_masuk.lower()}!"
                    )

            catatan_alok = catatan
            if b_item.get("retur_wip") and rak_ini:
                # Pengembalian WIP yang ditaruh di belakang lot LAIN: tandai agar diambil dulu saat Ambil WIP
                p_ujung_r = rak_ini[0] if sisi_masuk == "DEPAN" else rak_ini[-1]
                lot_ujung_r = {x.strip().upper() for x in str(p_ujung_r.get("Lot Number", "")).split("+") if x.strip()}
                if clean_str(lot_pilih).upper() not in lot_ujung_r:
                    catatan_alok = f"{TAG_RETUR_WIP} | {catatan}".strip(" |") if clean_str(catatan) else TAG_RETUR_WIP

            pallets_baru = _build_pallets_inbound_alokasi(
                k_pilih=k_pilih,
                b_pilih=b_pilih,
                item_name=item_name,
                part_num=part_num,
                lot_pilih=lot_pilih,
                qty_p=qty_p,
                qty_c=qty_c,
                tipe_pecahan=tipe_pecahan,
                catatan=catatan_alok,
                approval_qc=approval_qc,
                palet_campur=palet_campur,
            )

            gabungan_rak = (pallets_baru + rak_ini) if sisi_masuk == "DEPAN" else (rak_ini + pallets_baru)
            gabungan_rak = update_bayangan_baris(gabungan_rak, k_pilih, b_int)

            data_per_kolom[k_pilih] = rak_lain + gabungan_rak

    simpan_perubahan_kolom([(kol, backup_kolom[kol], data_per_kolom[kol]) for kol in kolom_list])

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
    cat_db_awal = clean_str(lot_records[0].get("Catatan", "")) if lot_records else ""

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

    cat_sumber = cat_db_awal if parse_tag_campur_2_lot(cat_db_awal) else clean_str(catatan_lama)
    komp_campur = parse_tag_campur_2_lot(cat_sumber)

    lot_sisa_final = lot_pilih
    catatan_sisa_final = catatan_lama

    if len(komp_campur) >= 2 and final_dus > 0:
        total_unit_campur = sum(q for _, q in komp_campur)
        total_awal_unit = init_dus if init_dus > 0 else total_unit_campur
        ambil_unit = max(0, total_awal_unit - final_dus)
        hasil_potong = potong_stok_palet_campur(
            lot_str=lot_pilih,
            catatan_str=cat_sumber,
            qty_ambil=ambil_unit,
            satuan=satuan_kemasan,
        )
        if not hasil_potong["depleted"]:
            lot_sisa_final = hasil_potong["lot_number"]
            cat_tambahan = strip_tag_campur_2_lot(catatan_lama)
            if hasil_potong["is_campur"] and parse_tag_campur_2_lot(hasil_potong["catatan"]):
                tag_only = hasil_potong["catatan"].split(" | ")[0]
                catatan_sisa_final = f"{tag_only} | {cat_tambahan}".strip(" |") if cat_tambahan else tag_only
            else:
                catatan_sisa_final = cat_tambahan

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
                "Lot Number": lot_sisa_final,
                "Keterangan": f"Pecahan: {final_dus} {satuan_kemasan}",
                "Catatan": catatan_sisa_final,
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

    simpan_perubahan_kolom([(kol, data_lama_sebelum_update, rak_lain + updated_rak_ini)])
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
    cat_db_awal = clean_str(lot_records[0].get("Catatan", "")) if lot_records else ""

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

    cat_sumber = cat_db_awal if parse_tag_campur_2_lot(cat_db_awal) else clean_str(catatan_rak_lama)
    split_campur = _split_porsi_campur_keluar(lot_pilih, cat_sumber, turun_dus, satuan_kemasan)

    lot_sisa_asal = split_campur["sisa_lot"] if (split_campur["is_campur"] and final_dus > 0) else lot_pilih
    if split_campur["is_campur"] and final_dus > 0:
        cat_dasar_asal = strip_tag_campur_2_lot(catatan_rak_lama)
        if parse_tag_campur_2_lot(split_campur["sisa_catatan"]):
            tag_sisa = split_campur["sisa_catatan"].split(" | ")[0]
            cat_sisa_asal = f"{tag_sisa} | {cat_dasar_asal}".strip(" |") if cat_dasar_asal else tag_sisa
        else:
            cat_sisa_asal = cat_dasar_asal
    else:
        cat_sisa_asal = catatan_rak_lama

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
                "Lot Number": lot_sisa_asal,
                "Keterangan": f"Pecahan: {final_dus} {satuan_kemasan}",
                "Catatan": cat_sisa_asal,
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

    cat_stg_utuh = catatan_staging
    if parse_tag_campur_2_lot(cat_db_awal) and turun_pallet > 0:
        tag_utuh = cat_db_awal.split(" | ")[0] if " | " in cat_db_awal else cat_db_awal
        if tag_utuh not in cat_stg_utuh:
            cat_stg_utuh = f"{tag_utuh} | {cat_stg_utuh}".strip(" |")

    pallets_ke_staging = [
        {
            "Kolom": "S",
            "Baris": 1.0,
            "Nama Produk": item_name,
            "Part Number": part_num,
            "Lot Number": lot_pilih,
            "Keterangan": "Utuh",
            "Catatan": cat_stg_utuh,
            "Approval QC": app_qc_lama,
            "Jadwal Kirim": "",
            "Target Penerima": "",
            "Pallet Ke": 0.0,
        }
        for _ in range(turun_pallet)
    ]
    if turun_dus > 0:
        lot_stg_pec = split_campur["ambil_lot"] if split_campur["is_campur"] else lot_pilih
        cat_stg_pec = catatan_staging
        if split_campur["is_campur"] and split_campur["ambil_tag"]:
            cat_stg_pec = f"{split_campur['ambil_tag']} | {cat_stg_pec}".strip(" |")
        pallets_ke_staging.append(
            {
                "Kolom": "S",
                "Baris": 1.0,
                "Nama Produk": item_name,
                "Part Number": part_num,
                "Lot Number": lot_stg_pec,
                "Keterangan": f"Pecahan: {turun_dus} {satuan_kemasan}",
                "Catatan": cat_stg_pec,
                "Approval QC": app_qc_lama,
                "Jadwal Kirim": "",
                "Target Penerima": "",
                "Pallet Ke": 0.0,
            }
        )

    gabungan_s1 = update_bayangan_baris(staging_s1 + pallets_ke_staging, "S", 1)

    simpan_perubahan_kolom([
        ("S", backup_staging, staging_lain + gabungan_s1),
        (kol, backup_asal, rak_lain + updated_rak_asal),
    ])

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
        utuh_tags_terambil = []
        pecahan_terambil_list = []
        diambil_p = 0
        diambil_d_total = 0
        app_qc_ref = ""

        for idx_s in idx_kandidat:
            slot_d = rak_ini[idx_s]
            if not app_qc_ref:
                app_qc_ref = clean_str(slot_d.get("Approval QC"))

            ket_s = clean_str(slot_d.get("Keterangan")).lower()
            is_pec = "pecahan" in ket_s or "eceran" in ket_s
            cat_slot = clean_str(slot_d.get("Catatan"))

            if not is_pec and diambil_p < turun_p:
                idx_hapus.add(idx_s)
                komp_u = parse_tag_campur_2_lot(cat_slot)
                utuh_tags_terambil.append(
                    format_tag_campur_2_lot(komp_u[0][0], komp_u[0][1], komp_u[1][0], komp_u[1][1])
                    if len(komp_u) >= 2
                    else ""
                )
                diambil_p += 1
            elif is_pec and diambil_d_total < turun_d:
                qty_slot_pec = parse_keterangan(ket_s)[0]
                butuh_d = turun_d - diambil_d_total
                if qty_slot_pec <= butuh_d:
                    idx_hapus.add(idx_s)
                    komp_p = parse_tag_campur_2_lot(cat_slot)
                    tag_p = (
                        format_tag_campur_2_lot(komp_p[0][0], komp_p[0][1], komp_p[1][0], komp_p[1][1])
                        if len(komp_p) >= 2
                        else ""
                    )
                    pecahan_terambil_list.append((qty_slot_pec, lot, tag_p))
                    diambil_d_total += qty_slot_pec
                else:
                    sisa_pec_slot = qty_slot_pec - butuh_d
                    split_res = _split_porsi_campur_keluar(lot, cat_slot, butuh_d, satuan)
                    pecahan_sisa_map[idx_s] = {
                        "qty_sisa": sisa_pec_slot,
                        "lot_sisa": split_res["sisa_lot"] if split_res["is_campur"] else lot,
                        "catatan_sisa": split_res["sisa_catatan"] if split_res["is_campur"] else cat_slot,
                    }
                    pecahan_terambil_list.append(
                        (
                            butuh_d,
                            split_res["ambil_lot"] if split_res["is_campur"] else lot,
                            split_res["ambil_tag"] if split_res["is_campur"] else "",
                        )
                    )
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
                info_sisa = pecahan_sisa_map[idx_s]
                slot_d["Lot Number"] = info_sisa["lot_sisa"]
                slot_d["Catatan"] = info_sisa["catatan_sisa"]
                slot_d["Keterangan"] = f"Pecahan: {info_sisa['qty_sisa']} {satuan}"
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

        for idx_u in range(turun_p):
            tag_u = utuh_tags_terambil[idx_u] if idx_u < len(utuh_tags_terambil) else ""
            cat_u_final = f"{tag_u} | {cat_stg}".strip(" |") if tag_u else cat_stg
            pallets_ke_staging.append(
                {
                    "Kolom": "S",
                    "Baris": 1.0,
                    "Nama Produk": nama,
                    "Part Number": pn,
                    "Lot Number": lot,
                    "Keterangan": "Utuh",
                    "Catatan": cat_u_final,
                    "Approval QC": app_qc_ref,
                    "Jadwal Kirim": jk_target,
                    "Target Penerima": tp_target,
                    "Pallet Ke": 0.0,
                }
            )
        if turun_d > 0:
            if len(pecahan_terambil_list) == 1:
                _, lot_pec_stg, tag_pec_stg = pecahan_terambil_list[0]
            else:
                lot_pec_stg = lot
                tag_pec_stg = next((t for _, _, t in pecahan_terambil_list if t), "")
            cat_p_final = f"{tag_pec_stg} | {cat_stg}".strip(" |") if tag_pec_stg else cat_stg
            pallets_ke_staging.append(
                {
                    "Kolom": "S",
                    "Baris": 1.0,
                    "Nama Produk": nama,
                    "Part Number": pn,
                    "Lot Number": lot_pec_stg,
                    "Keterangan": f"Pecahan: {turun_d} {satuan}",
                    "Catatan": cat_p_final,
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

    simpan_perubahan_kolom(
        [("S", backup_dict["S"], staging_lain + gabungan_s1)]
        + [(k_id, backup_dict[k_id], work_asal[k_id]) for k_id in kolom_asal_list]
    )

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
                    cat_slot_awal = clean_str(slot_d.get("Catatan"))
                    split_plot = _split_porsi_campur_keluar(lot, cat_slot_awal, butuh_d, satuan)

                    slot_d["Keterangan"] = f"Pecahan: {butuh_d} {satuan}"
                    slot_d["Jadwal Kirim"] = jk_target
                    slot_d["Target Penerima"] = tp_target
                    if split_plot["is_campur"]:
                        cat_dasar_plot = strip_tag_campur_2_lot(cat_slot_awal)
                        slot_d["Lot Number"] = split_plot["ambil_lot"]
                        slot_d["Catatan"] = (
                            f"{split_plot['ambil_tag']} | {cat_dasar_plot}".strip(" |")
                            if split_plot["ambil_tag"]
                            else cat_dasar_plot
                        )

                    slot_baru_bebas = slot_d.copy()
                    slot_baru_bebas.pop("id", None)
                    slot_baru_bebas["Keterangan"] = f"Pecahan: {sisa_bebas} {satuan}"
                    slot_baru_bebas["Jadwal Kirim"] = ""
                    slot_baru_bebas["Target Penerima"] = ""
                    if split_plot["is_campur"]:
                        slot_baru_bebas["Lot Number"] = split_plot["sisa_lot"]
                        slot_baru_bebas["Catatan"] = split_plot["sisa_catatan"]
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

    simpan_perubahan_kolom([(kol, backup_dict[kol], work_data[kol]) for kol in kolom_terlibat])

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
        simpan_perubahan_kolom([(kol, backup_dict[kol], updated_rows)])

    if kolom_terdampak:
        get_all_racking_data.clear()

    return backup_dict, total_dilepas
