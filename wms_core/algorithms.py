# wms_core/algorithms.py
import copy
import math
import pandas as pd

from .config import (
    BARIS_RAK_UTAMA,
    KOLOM_RAK_UTAMA,
    MAX_TAIL_PALLETS_MULTI_ITEM,
    NAMA_DATABASE,
    supabase,
)
from .db_store import (
    _fetch_kolom_rows,
    _sync_kolom_to_supabase,
    catat_log_mutasi,
    get_all_racking_data,
    get_jadwal_pengiriman,
    get_qc_approval_map,
    get_status_qc_lot,
)
from .rules import (
    get_max_slot,
    hitung_blok_ujung,
    hitung_zone_penalty,
    is_rak_ada_secara_fisik,
    is_rak_valid_untuk_produk,
)
from .utils import (
    _safe_int_val,
    clean_str,
    get_master_konversi,
    get_satuan_kemasan,
    hitung_kebutuhan_palet_dus,
    parse_fifo_key,
    parse_keterangan,
    parse_keterangan_stok,
    parse_lifo_rank,
)


def _group_rak_by_lokasi(all_rak_data: list) -> dict:
    """Mengelompokkan record rak utama (1A-28G) per (Kolom, Baris) terurut berdasarkan Pallet Ke."""
    grouped = {}
    for d in (all_rak_data or []):
        kol = clean_str(d.get("Kolom")).upper()
        if not kol or kol == "S":
            continue
        bar = _safe_int_val(d.get("Baris"), 0)
        if not is_rak_ada_secara_fisik(kol, bar):
            continue
        grouped.setdefault((kol, bar), []).append(d)

    for key in grouped:
        grouped[key].sort(key=lambda x: _safe_int_val(x.get("Pallet Ke"), 0))
    return grouped


def _hitung_pcs_slot(slot: dict, isi_pallet: int, pcs_per_satuan: int) -> int:
    utuh, pec, ec = parse_keterangan_stok(slot.get("Keterangan"))
    if isi_pallet > 0:
        return (utuh * isi_pallet) + (pec * pcs_per_satuan) + ec
    return ec if ec > 0 else (pec if pec > 0 else 1)


# ==========================================================
# 1. ALGORITMA REKOMENDASI LOKASI INBOUND
# ==========================================================
def hitung_kandidat_rak_inbound(
    all_rak_data: list,
    part_num: str,
    nama_produk: str,
    total_palet_masuk: int,
    exclude_lokasi: set = None,
) -> list:
    pn_clean = clean_str(part_num).upper()
    nama_clean = clean_str(nama_produk)
    qty_in = max(1, _safe_int_val(total_palet_masuk, 1))
    excluded = {clean_str(x).upper() for x in (exclude_lokasi or set()) if clean_str(x)}

    grouped = _group_rak_by_lokasi(all_rak_data)
    kandidat = []

    for bar in BARIS_RAK_UTAMA:
        for kol in KOLOM_RAK_UTAMA:
            lok_str = f"{kol}-{bar}"
            if lok_str in excluded:
                continue
            if not is_rak_valid_untuk_produk(kol, bar, pn_clean):
                continue

            slots = grouped.get((kol, bar), [])
            max_slot = get_max_slot(kol, bar, slots, extra_part=pn_clean)
            terisi = len(slots)
            sisa_kapasitas = max_slot - terisi

            if sisa_kapasitas <= 0:
                continue

            zone_pen = hitung_zone_penalty(kol, bar, nama_clean, pn_clean)

            if terisi == 0:
                # Lorong kosong: sangat ideal untuk batch besar
                if qty_in > max_slot:
                    continue
                prioritas = 2
                sisi_saran = "DEPAN"
                blok_ujung = 0
                alasan = f"Lorong Kosong (Kapasitas {max_slot} palet)"
                score = (prioritas * 1000) + (zone_pen * 100) + bar
            else:
                distinct_parts = {clean_str(s.get("Part Number")).upper() for s in slots if clean_str(s.get("Part Number"))}
                distinct_names = {clean_str(s.get("Nama Produk")) for s in slots if clean_str(s.get("Nama Produk"))}
                is_pure_same = (distinct_parts == {pn_clean}) or (distinct_names == {nama_clean} and len(distinct_parts) <= 1)

                if is_pure_same:
                    if sisa_kapasitas < qty_in:
                        continue
                    prioritas = 1
                    sisi_saran = "DEPAN"
                    blok_ujung = terisi
                    alasan = f"Konsolidasi 1 Item ({terisi}/{max_slot} terisi, sisa {sisa_kapasitas})"
                    # Prioritaskan lorong yang paling mendekati penuh setelah diisi
                    sisa_setelah = sisa_kapasitas - qty_in
                    score = (prioritas * 1000) + (zone_pen * 100) + sisa_setelah
                else:
                    # Lorong multi-item: cek apakah ujung DEPAN atau BELAKANG memiliki item yang sama
                    if sisa_kapasitas < qty_in:
                        continue
                    blok_depan = hitung_blok_ujung(slots, nama_clean, "DEPAN")
                    blok_belakang = hitung_blok_ujung(slots, nama_clean, "BELAKANG")

                    if blok_depan > 0 or blok_belakang > 0:
                        if blok_depan >= blok_belakang:
                            sisi_saran = "DEPAN"
                            blok_ujung = blok_depan
                        else:
                            sisi_saran = "BELAKANG"
                            blok_ujung = blok_belakang
                        prioritas = 3
                        alasan = f"Ujung {sisi_saran} Sejenis ({blok_ujung} palet, sisa {sisa_kapasitas})"
                        score = (prioritas * 1000) + (zone_pen * 100) - min(blok_ujung, 20)
                    else:
                        # Lorong campur baru: hindari menaruh ekor panjang pada lorong multi-item
                        if qty_in > MAX_TAIL_PALLETS_MULTI_ITEM:
                            continue
                        prioritas = 4
                        sisi_saran = "DEPAN"
                        blok_ujung = 0
                        alasan = f"Lorong Campur (Sisa {sisa_kapasitas}/{max_slot} palet)"
                        score = (prioritas * 1000) + (zone_pen * 100) + (50 - sisa_kapasitas)

            kandidat.append({
                "Lokasi": lok_str,
                "Kolom": kol,
                "Baris": bar,
                "Sisi": sisi_saran,
                "Prioritas": prioritas,
                "Zone_Penalty": zone_pen,
                "Terisi": terisi,
                "Max_Slot": max_slot,
                "Sisa_Kapasitas": sisa_kapasitas,
                "Blok_Ujung": blok_ujung,
                "Alasan": alasan,
                "Score": score,
            })

    kandidat.sort(key=lambda x: (x["Score"], x["Baris"], x["Kolom"]))
    return kandidat


# ==========================================================
# 2. ALGORITMA PENCARIAN STOK OUTBOUND HIBRIDA (FIFO / LIFO AKSES)
# ==========================================================
def cari_lokasi_stok_hibrida(
    all_rak_data: list,
    part_num: str,
    nama_produk: str = "",
    lot_filter: str = "",
    prioritas_pecahan: bool = False,
    sertakan_staging: bool = True,
    abaikan_terplot: bool = True,
) -> list:
    pn_clean = clean_str(part_num).upper()
    lot_clean = clean_str(lot_filter).upper()
    qc_map = get_qc_approval_map()

    grouped_rak = _group_rak_by_lokasi(all_rak_data)
    hasil = []

    # 1. Cek Staging (Kolom S) jika diizinkan
    if sertakan_staging:
        stg_slots = [
            d for d in (all_rak_data or [])
            if clean_str(d.get("Kolom")).upper() == "S"
            and clean_str(d.get("Part Number")).upper() == pn_clean
        ]
        for s in sorted(stg_slots, key=lambda x: _safe_int_val(x.get("Pallet Ke"), 0)):
            lot_s = clean_str(s.get("Lot Number")).upper()
            if lot_clean and lot_s != lot_clean:
                continue
            if abaikan_terplot and clean_str(s.get("Jadwal Kirim")):
                continue

            st_qc = get_status_qc_lot(qc_map, pn_clean, lot_s, clean_str(s.get("Approval QC")))
            if st_qc["status"] == "SKIPPED":
                continue

            utuh, pec, ec = parse_keterangan_stok(s.get("Keterangan"))
            is_pec = (utuh == 0)
            hasil.append({
                "Lokasi": "Staging (S)",
                "Kolom": "S",
                "Baris": 1,
                "Pallet_Ke": _safe_int_val(s.get("Pallet Ke"), 1),
                "Akses": "STAGING",
                "Kedalaman": 0,
                "Lot_Number": lot_s,
                "FIFO_Key": parse_fifo_key(lot_s),
                "LIFO_Rank": parse_lifo_rank(lot_s),
                "Is_Pecahan": is_pec,
                "Utuh": utuh,
                "Pecahan": pec,
                "Eceran": ec,
                "Keterangan": clean_str(s.get("Keterangan")) or "Utuh",
                "Status_QC": st_qc["status"],
                "Jadwal_Kirim": clean_str(s.get("Jadwal Kirim")),
                "Target_Penerima": clean_str(s.get("Target Penerima")),
            })

    # 2. Pindai seluruh lorong rak utama (1A - 28G)
    for (kol, bar), slots in grouped_rak.items():
        n_total = len(slots)
        for idx, s in enumerate(slots):
            if clean_str(s.get("Part Number")).upper() != pn_clean:
                continue
            lot_s = clean_str(s.get("Lot Number")).upper()
            if lot_clean and lot_s != lot_clean:
                continue
            if abaikan_terplot and clean_str(s.get("Jadwal Kirim")):
                continue

            st_qc = get_status_qc_lot(qc_map, pn_clean, lot_s, clean_str(s.get("Approval QC")))
            if st_qc["status"] == "SKIPPED":
                continue

            dist_depan = idx
            dist_belakang = (n_total - 1) - idx
            if dist_depan <= dist_belakang:
                akses = "DEPAN"
                kedalaman = dist_depan
            else:
                akses = "BELAKANG"
                kedalaman = dist_belakang

            utuh, pec, ec = parse_keterangan_stok(s.get("Keterangan"))
            is_pec = (utuh == 0)
            hasil.append({
                "Lokasi": f"{kol}-{bar}",
                "Kolom": kol,
                "Baris": bar,
                "Pallet_Ke": _safe_int_val(s.get("Pallet Ke"), idx + 1),
                "Akses": akses,
                "Kedalaman": kedalaman,
                "Lot_Number": lot_s,
                "FIFO_Key": parse_fifo_key(lot_s),
                "LIFO_Rank": parse_lifo_rank(lot_s),
                "Is_Pecahan": is_pec,
                "Utuh": utuh,
                "Pecahan": pec,
                "Eceran": ec,
                "Keterangan": clean_str(s.get("Keterangan")) or "Utuh",
                "Status_QC": st_qc["status"],
                "Jadwal_Kirim": clean_str(s.get("Jadwal Kirim")),
                "Target_Penerima": clean_str(s.get("Target Penerima")),
            })

    def _sort_key(item: dict):
        # Prioritas:
        # 1. Jika prioritas_pecahan=True, dahulukan palet pecahan/eceran
        pec_prio = 0 if (prioritas_pecahan and item["Is_Pecahan"]) else (1 if prioritas_pecahan else 0)
        # 2. FIFO berdasarkan tanggal lot tertua
        fifo = item["FIFO_Key"]
        # 3. Kedalaman minimal (0 = langsung di bibir lorong / Staging)
        depth = item["Kedalaman"]
        return (pec_prio, fifo, depth, item["Baris"], item["Kolom"], item["Pallet_Ke"])

    hasil.sort(key=_sort_key)
    return hasil


# ==========================================================
# 3. PENCARIAN KANDIDAT PLOTTING JADWAL KIRIM (PPIC / QC)
# ==========================================================
def cari_lokasi_stok_outbound_qc(
    all_rak_data: list,
    df_master: pd.DataFrame,
    part_num: str,
    kebutuhan_pcs: int,
    hanya_approved_qc: bool = False,
) -> dict:
    pn_clean = clean_str(part_num).upper()
    target_pcs = max(0, _safe_int_val(kebutuhan_pcs, 0))
    isi_pallet, pcs_per_satuan = get_master_konversi(df_master, pn_clean)
    qc_map = get_qc_approval_map()

    kandidat_bebas = cari_lokasi_stok_hibrida(
        all_rak_data=all_rak_data,
        part_num=pn_clean,
        prioritas_pecahan=True,
        sertakan_staging=True,
        abaikan_terplot=True,
    )

    kandidat_valid = []
    for k in kandidat_bebas:
        st_qc = get_status_qc_lot(qc_map, pn_clean, k["Lot_Number"])
        if st_qc["status"] == "SKIPPED":
            continue
        if hanya_approved_qc and st_qc["status"] != "APPROVED":
            continue

        pcs_slot = (
            (k["Utuh"] * isi_pallet) + (k["Pecahan"] * pcs_per_satuan) + k["Eceran"]
            if isi_pallet > 0
            else (k["Eceran"] or k["Pecahan"] or 1)
        )
        item_k = copy.deepcopy(k)
        item_k["Status_QC"] = st_qc["status"]
        item_k["Pcs_Slot"] = max(0, _safe_int_val(pcs_slot, 0))
        kandidat_valid.append(item_k)

    # Urutkan: APPROVED dulu (jika mode campuran), lalu FIFO tertua, lalu kedalaman akses termudah
    kandidat_valid.sort(
        key=lambda x: (
            0 if x["Status_QC"] == "APPROVED" else 1,
            x["FIFO_Key"],
            x["Kedalaman"],
            x["Baris"],
            x["Kolom"],
        )
    )

    terpilih = []
    akumulasi_pcs = 0
    for k in kandidat_valid:
        if akumulasi_pcs >= target_pcs and target_pcs > 0:
            break
        terpilih.append(k)
        akumulasi_pcs += k["Pcs_Slot"]

    kebutuhan_konversi = hitung_kebutuhan_palet_dus(target_pcs, isi_pallet, pcs_per_satuan)
    return {
        "part_number": pn_clean,
        "kebutuhan_pcs": target_pcs,
        "isi_pallet": isi_pallet,
        "pcs_per_satuan": pcs_per_satuan,
        "estimasi_kebutuhan": kebutuhan_konversi,
        "kandidat_terpilih": terpilih,
        "kandidat_semua": kandidat_valid,
        "total_pcs_terpilih": akumulasi_pcs,
        "kurang_pcs": max(0, target_pcs - akumulasi_pcs),
    }


def scan_plotting_untuk_outbound(all_rak_data: list, jadwal_kirim: str = "", target_penerima: str = "") -> list:
    jk_filter = clean_str(jadwal_kirim)
    tp_filter = clean_str(target_penerima)
    hasil = []

    for d in (all_rak_data or []):
        jk = clean_str(d.get("Jadwal Kirim"))
        if not jk:
            continue
        if jk_filter and jk != jk_filter:
            continue
        tp = clean_str(d.get("Target Penerima"))
        if tp_filter and tp != tp_filter and tp_filter not in tp:
            continue

        kol = clean_str(d.get("Kolom")).upper()
        bar = _safe_int_val(d.get("Baris"), 0)
        plt_ke = _safe_int_val(d.get("Pallet Ke"), 0)
        utuh, pec, ec = parse_keterangan_stok(d.get("Keterangan"))

        hasil.append({
            "id": d.get("id"),
            "Lokasi": "Staging (S)" if kol == "S" else f"{kol}-{bar}",
            "Kolom": kol,
            "Baris": bar,
            "Pallet_Ke": plt_ke,
            "Part_Number": clean_str(d.get("Part Number")).upper(),
            "Nama_Produk": clean_str(d.get("Nama Produk")),
            "Lot_Number": clean_str(d.get("Lot Number")).upper(),
            "Keterangan": clean_str(d.get("Keterangan")) or "Utuh",
            "Approval_QC": clean_str(d.get("Approval QC")),
            "Jadwal_Kirim": jk,
            "Target_Penerima": tp,
            "Utuh": utuh,
            "Pecahan": pec,
            "Eceran": ec,
        })

    hasil.sort(key=lambda x: (x["Jadwal_Kirim"], x["Target_Penerima"], x["Part_Number"], x["Kolom"], x["Baris"], x["Pallet_Ke"]))
    return hasil


# ==========================================================
# 4. AUTO-SUBSTITUSI LOT SAAT QC SKIPPED
# ==========================================================
def auto_substitusi_fifo_skip(
    df_master: pd.DataFrame,
    jadwal_kirim: str,
    target_penerima: str,
    part_num: str,
    lot_skipped: str,
    operator_qc: str = "QC",
) -> dict:
    """
    Melepas slot yang ter-plot pada lot berstatus SKIPPED dan secara otomatis
    menggantinya dengan lot FIFO berikutnya yang valid (multi-lot jika perlu).
    """
    jk_clean = clean_str(jadwal_kirim)
    tp_clean = clean_str(target_penerima)
    pn_clean = clean_str(part_num).upper()
    lot_skip_clean = clean_str(lot_skipped).upper()
    isi_pallet, pcs_per_satuan = get_master_konversi(df_master, pn_clean)

    all_rak = get_all_racking_data()
    kolom_terdampak = sorted(list({
        clean_str(d.get("Kolom")).upper()
        for d in all_rak
        if clean_str(d.get("Jadwal Kirim")) == jk_clean
        and clean_str(d.get("Part Number")).upper() == pn_clean
        and clean_str(d.get("Lot Number")).upper() == lot_skip_clean
    }))

    pcs_dilepas = 0
    slot_dilepas = []

    for kol in kolom_terdampak:
        all_kol = _fetch_kolom_rows(kol)
        ada_ubah = False
        for s in all_kol:
            if (
                clean_str(s.get("Jadwal Kirim")) == jk_clean
                and clean_str(s.get("Part Number")).upper() == pn_clean
                and clean_str(s.get("Lot Number")).upper() == lot_skip_clean
            ):
                tp_slot = clean_str(s.get("Target Penerima"))
                if tp_clean and tp_slot != tp_clean and tp_clean not in tp_slot:
                    continue

                pcs_dilepas += _hitung_pcs_slot(s, isi_pallet, pcs_per_satuan)
                slot_dilepas.append(f"{kol}-{_safe_int_val(s.get('Baris'))}#{_safe_int_val(s.get('Pallet Ke'))}")
                s["Jadwal Kirim"] = ""
                s["Target Penerima"] = ""
                s["Status"] = "Terisi"
                ada_ubah = True

        if ada_ubah:
            _sync_kolom_to_supabase(kol, all_kol)

    if pcs_dilepas <= 0:
        return {"dilepas": 0, "pengganti": [], "kurang_pcs": 0}

    get_all_racking_data.clear()
    rak_segar = get_all_racking_data()
    hasil_cari = cari_lokasi_stok_outbound_qc(
        all_rak_data=rak_segar,
        df_master=df_master,
        part_num=pn_clean,
        kebutuhan_pcs=pcs_dilepas,
        hanya_approved_qc=False,
    )

    kandidat_baru = [
        k for k in hasil_cari["kandidat_terpilih"]
        if clean_str(k.get("Lot Number")).upper() != lot_skip_clean
    ]

    by_kol_new = {}
    for k in kandidat_baru:
        by_kol_new.setdefault(k["Kolom"], []).append(k)

    slot_pengganti = []
    pcs_terganti = 0
    for kol, items in by_kol_new.items():
        all_kol = _fetch_kolom_rows(kol)
        lookup = {
            (_safe_int_val(r.get("Baris")), _safe_int_val(r.get("Pallet Ke"))): r
            for r in all_kol
        }
        for k in items:
            row_target = lookup.get((_safe_int_val(k["Baris"]), _safe_int_val(k["Pallet_Ke"])))
            if row_target and not clean_str(row_target.get("Jadwal Kirim")):
                row_target["Jadwal Kirim"] = jk_clean
                row_target["Target Penerima"] = tp_clean
                row_target["Status"] = "Terplot"
                pcs_terganti += k["Pcs_Slot"]
                slot_pengganti.append(f"{kol}-{k['Baris']}#{k['Pallet_Ke']} (Lot {k['Lot_Number']})")
        _sync_kolom_to_supabase(kol, all_kol)

    get_all_racking_data.clear()
    return {
        "dilepas": len(slot_dilepas),
        "slot_dilepas": slot_dilepas,
        "pengganti": slot_pengganti,
        "pcs_dilepas": pcs_dilepas,
        "pcs_terganti": pcs_terganti,
        "kurang_pcs": max(0, pcs_dilepas - pcs_terganti),
    }


def sinkronkan_auto_substitusi_jadwal(df_master: pd.DataFrame, operator_qc: str = "QC") -> list:
    """
    Memindai seluruh jadwal aktif; jika terdapat slot ter-plot yang lot-nya sudah berstatus
    SKIPPED di master QC, otomatis menjalankan substitusi ke lot FIFO berikutnya.
    """
    all_rak = get_all_racking_data()
    qc_map = get_qc_approval_map()
    pasangan_skip = set()

    for d in all_rak:
        jk = clean_str(d.get("Jadwal Kirim"))
        if not jk:
            continue
        pn = clean_str(d.get("Part Number")).upper()
        lot = clean_str(d.get("Lot Number")).upper()
        tp = clean_str(d.get("Target Penerima"))
        st_qc = get_status_qc_lot(qc_map, pn, lot, clean_str(d.get("Approval QC")))
        if st_qc["status"] == "SKIPPED":
            pasangan_skip.add((jk, tp, pn, lot))

    laporan = []
    for jk, tp, pn, lot in sorted(pasangan_skip):
        res_sub = auto_substitusi_fifo_skip(
            df_master=df_master,
            jadwal_kirim=jk,
            target_penerima=tp,
            part_num=pn,
            lot_skipped=lot,
            operator_qc=operator_qc,
        )
        if res_sub.get("dilepas", 0) > 0:
            laporan.append({
                "jadwal_kirim": jk,
                "target_penerima": tp,
                "part_number": pn,
                "lot_skipped": lot,
                **res_sub,
            })
    return laporan
