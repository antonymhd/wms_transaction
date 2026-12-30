# wms_core/algorithms.py
from datetime import date
import math
import re
import pandas as pd

import aturan_ambil as _ambil
import aturan_kemasan as _ak

from .config import BARIS_RAK_UTAMA
from .db_store import (
    simpan_perubahan_kolom,
    get_all_racking_data,
    get_qc_approval_map,
    get_status_qc_lot,
)
from .rules import (
    _kapasitas_baris,
    get_kolom_valid_baris,
    has_tag_bayangan,
    hitung_zone_penalty,
    is_zona_jdo,
    jenis_zona_produk,
    kunci_posisi_tingkat,
    TINGKAT_BAWAH,
    is_rak_valid_untuk_produk,
)
from .utils import (
    _safe_int_val,
    clean_str,
    format_tag_campur_2_lot,
    get_satuan_kemasan,
    get_waktu_jkt,
    has_tag_retur_wip,
    parse_fifo_key,
    parse_keterangan,
    parse_lifo_rank,
    parse_qc_detail_label,
    parse_tag_campur_2_lot,
    potong_stok_palet_campur,
    split_lot_numbers,
    strip_tag_campur_2_lot,
)


def _ekstrak_kronologi_single(txt: str):
    """Mengekstrak (tanggal_produksi, shift_int) dari satu token lot tunggal."""
    # Cek pola 8 digit (DDMMYYYY atau YYYYMMDD) dengan opsional 1 digit shift di depannya
    for m8 in re.finditer(r"(?<!\d)([123])?(\d{8})(?!\d)", txt):
        shift_char = m8.group(1) or ""
        s8 = m8.group(2)
        shift_val = int(shift_char) if shift_char in {"1", "2", "3"} else 0
        try:
            return (date(int(s8[4:8]), int(s8[2:4]), int(s8[0:2])), shift_val)
        except ValueError:
            pass
        try:
            return (date(int(s8[0:4]), int(s8[4:6]), int(s8[6:8])), shift_val)
        except ValueError:
            pass

    # Cek pola standar lot pabrik: [Shift 1/2/3][DDMMYY] atau [DDMMYY]
    for m6 in re.finditer(r"(?<!\d)([123])?(\d{6})(?!\d)", txt):
        shift_char = m6.group(1) or ""
        s6 = m6.group(2)
        shift_val = int(shift_char) if shift_char in {"1", "2", "3"} else 0
        dd, mm, yy = int(s6[0:2]), int(s6[2:4]), int(s6[4:6])
        try:
            return (date(2000 + yy, mm, dd), shift_val)
        except ValueError:
            pass

    return None


def _ekstrak_tanggal_lot(lot_str: str):
    krono = _ekstrak_kronologi_lot(lot_str)
    return krono[0] if krono is not None else None


def _ekstrak_kronologi_lot(lot_str: str):
    """
    Mengembalikan tuple (tanggal_produksi, shift_int) tertua dari kode Lot tunggal
    maupun gabungan 2 lot (LOT_LAMA + LOT_BARU) untuk perbandingan umur kronologis FIFO.
    """
    parts = split_lot_numbers(lot_str)
    if not parts:
        txt = clean_str(lot_str).upper()
        return _ekstrak_kronologi_single(txt) if txt else None

    krono_list = []
    for p in parts:
        k = _ekstrak_kronologi_single(clean_str(p).upper())
        if k is not None:
            krono_list.append(k)
    return min(krono_list) if krono_list else None


def _jarak_hari_dari_hari_ini(lot_str: str, hari_ini: date) -> int:
    tgl_lot = _ekstrak_tanggal_lot(lot_str)
    if tgl_lot is None:
        return 999999
    return abs((hari_ini - tgl_lot).days)


def _lot_punya_irisan(lot_a: str, lot_b: str) -> bool:
    a_up = clean_str(lot_a).upper()
    b_up = clean_str(lot_b).upper()
    if not a_up or not b_up:
        return False
    if a_up == b_up:
        return True
    parts_a = {p.upper() for p in split_lot_numbers(a_up)}
    parts_b = {p.upper() for p in split_lot_numbers(b_up)}
    return bool(parts_a and parts_b and (parts_a & parts_b))


# Zona "pilihan terakhir" per jenis produk (lihat rules.hitung_zone_penalty)
ZONA_TERAKHIR = {"CUP": 3, "PREFORM": 2, "JDO": 3, "LAIN": 1}


def _is_palet_bongkaran(p: dict) -> bool:
    pn, lot = clean_str(p.get("Part Number")).upper(), clean_str(p.get("Lot Number")).upper()
    return lot.startswith(("BONGKARAN", "BNGKARAN")) or (bool(pn) and not pn.startswith("MJS"))


def _zona_bongkaran(k: str, b: int, jenis: str) -> int:
    """
    Urutan lorong bongkaran plant lain (makin kecil makin dulu):
      CAP     : F5-16 -> E1-4 -> G17-28 -> E/F di bawahnya -> A-D
      CUP     : G17-28 -> E1-4 -> F5-16 (tempat utama JDO, terakhir) -> E/F di bawahnya -> A-D
      PREFORM : A-D baris 1-16 -> A-D baris 17-28 -> E/F -> level teratas
    """
    bawah, teratas = k in TINGKAT_BAWAH, is_zona_jdo(k, b)
    if jenis == "PREFORM":
        return 3 if teratas else ((0 if b <= 16 else 1) if bawah else 2)
    if teratas:
        urut = {"F": 0, "E": 1, "G": 2} if jenis != "CUP" else {"G": 0, "E": 1, "F": 2}
        return urut.get(k, 2)
    return 3 if not bawah else (4 if b >= 17 else 5)


def kandidat_rak_bongkaran(semua_data, target_item, part_num, sisi_masuk="DEPAN", target_lot="", qty_butuh=0,
                           lorong_ditutup=None) -> pd.DataFrame:
    """
    1. Lorong yang ujungnya item sejenis (preform: hanya A-D, lalu lorong kosong A-D, baru E/F).
    2. Cap / cup: gabung ke lorong berisi 1 jenis bongkaran lain (maks 2 jenis: masing-masing punya 1 sisi ambil),
       bila muat semua; bila tidak ada, lorong kosong. Preform: lorong kosong dulu, gabung hanya bila tidak ada yang kosong.
    3. Zona mengikuti _zona_bongkaran.
    """
    tutup = set(lorong_ditutup or ())
    part = clean_str(part_num).upper()
    keluarga = _ak.kode_keluarga(part) or clean_str(target_item).upper()
    jenis = jenis_zona_produk(target_item, part)
    if jenis == "JDO":
        jenis = "CUP"
    sak = _ak.is_satuan_sak(part)
    depan = clean_str(sisi_masuk).upper() == "DEPAN"
    tgl_baru = _ambil.tanggal_bongkaran(target_lot)
    slot_map = {}
    for d in semua_data or []:
        if clean_str(d.get("Part Number")):
            slot_map.setdefault((clean_str(d.get("Kolom")).upper(), _safe_int_val(d.get("Baris"), 0)), []).append(d)
    kandidat = []
    for b in BARIS_RAK_UTAMA:
        for k in get_kolom_valid_baris(b):
            loc = f"{k}-{b}"
            if loc in tutup or not is_rak_valid_untuk_produk(k, b, part):
                continue
            isi = sorted(slot_map.get((k, b), []), key=lambda x: _safe_int_val(x.get("Pallet Ke"), 0))
            kap_sak, kap_dus = _kapasitas_baris(b)
            maks = kap_sak if sak else kap_dus
            ada_sak = any(_ak.is_satuan_sak(clean_str(p.get("Part Number")).upper()) for p in isi)
            terpakai = sum(1.0 / (kap_sak if _ak.is_satuan_sak(clean_str(p.get("Part Number")).upper()) else kap_dus) for p in isi)
            sisa = int(math.floor(max(0.0, 1.0001 - terpakai) * maks))
            if sisa <= 0 or ((sak or ada_sak) and sisa <= 1):
                continue
            zona = _zona_bongkaran(k, b, jenis)
            muat = qty_butuh <= 0 or sisa >= qty_butuh
            kel = [_ak.kode_keluarga(p.get("Part Number")) or clean_str(p.get("Nama Produk")).upper() for p in isi]
            ket_bl = ""
            if not isi:
                kelas, status, info = "kosong", "⚪ Lorong Kosong", f"Kosong (Kapasitas {maks} Pallet)"
            elif (kel[0] if depan else kel[-1]) == keluarga and len(set(kel)) <= 2:
                if depan and not all(_is_palet_bongkaran(p) for p, kx in zip(isi, kel) if kx == keluarga):
                    continue  # lorong produksi sendiri: bagian depan milik lot terlama, tidak boleh tertutup
                ujung = isi[0] if depan else isi[-1]
                # Urutan tanggal datang harus tetap searah, supaya yang terlama selalu di satu ujung
                tgl_isi = [_ambil.tanggal_bongkaran(p.get("Lot Number")) for p, kx in zip(isi, kel) if kx == keluarga]
                urut = tgl_isi if depan else tgl_isi[::-1]
                searah = bool(tgl_baru) and all(urut) and tgl_baru >= urut[0] and all(x >= y for x, y in zip(urut, urut[1:]))
                kelas = "sejenis"
                status = "🟢 Gabung Item Sejenis" + ("" if searah or not tgl_baru else " ⚠️ cek urutan tanggal datang")
                info = f"{kel.count(keluarga)} palet sejenis di ujung {'depan' if depan else 'belakang'} (Lot {clean_str(ujung.get('Lot Number')) or '-'})"
                ket_bl = 0 if searah else 1
            elif len(set(kel)) == 1 and all(_is_palet_bongkaran(p) for p in isi):
                kelas, status = "gabung", "🟠 Gabung Bongkaran (jadi 2 jenis)"
                info = f"{len(isi)} palet {clean_str(isi[0].get('Nama Produk'))[:40]}"
            else:
                continue
            if kelas == "sejenis" and not muat and ket_bl:
                urutan = (5, zona, 0, 0)
            elif jenis == "PREFORM":
                # Berat: A-D dulu (sejenis, lalu kosong), baru naik ke E/F; gabung 2 jenis sebelum terpaksa ke level teratas
                urutan = {"sejenis": (0 if zona <= 1 and muat else 2, 0 if muat else 1, zona, ket_bl or 0),
                          "kosong": (1, zona, 0, 0) if zona <= 1 else ((2, 2, zona, 0) if zona == 2 else (4, zona, 0, 0)),
                          "gabung": (3 if muat and zona <= 2 else 4, zona, 1, 0)}[kelas]
            elif kelas == "sejenis":
                urutan = (0, 0 if muat else 1, zona, ket_bl or 0)
            else:
                urutan = (1, zona, (0 if muat else 2) if kelas == "gabung" else 1, 0)
            if not muat:
                info += f" | sisa {sisa} slot"
            if jenis == "PREFORM" and k not in TINGKAT_BAWAH:
                status += " ⚠️ Preform di tingkat atas (hati-hati, berat)"
            kandidat.append({
                "Loc": loc, "Kolom": k, "Baris": b, "UrutTingkat": kunci_posisi_tingkat(k, b, target_item, part), "Priority": urutan[0],
                "ZonePenalty": zona, "Status": status, "IsiEksisting": info, "UsedCap": terpakai,
                "SubSort": urutan + (sisa if kelas == "gabung" else 0, ord(k), b), "MaxTarget": maks, "SisaSlot": sisa, "Sambung": 0,
                "TidakMuat": 0 if muat else 1, "UrutSambung": 1,
            })
    df = pd.DataFrame(kandidat)
    if not df.empty:
        df = df.sort_values("SubSort").reset_index(drop=True)
    df.attrs["lanjutan_dilewati"] = []
    return df


def hitung_kandidat_rak_inbound(
    semua_data,
    target_item,
    part_num,
    sisi_masuk: str = "BELAKANG",
    target_lot: str = "",
    mode_fifo_retur: bool = False,
    qty_butuh: int = 0,
    mode_retur_wip: bool = False,
    mode_bongkaran: bool = False,
    lorong_ditutup=None,
) -> pd.DataFrame:
    """
    Urutan rekomendasi (Priority -> SubSort):
      ZonePenalty : berat di bawah, ringan di atas (lihat rules.hitung_zone_penalty):
                    Preform A-D (baris 1-16 dulu), Cup tingkat atas dulu, JDO hanya tingkat teratas.
                    Lorong Sambung Shift & lorong Cup A-D (baris 17-28) yang ujungnya Cup sejenis = zona 0.
      1 = lorong yang UJUNG pintunya item sejenis (keluarga Part Number). Murni dulu, lalu lorong campur.
          Di dalamnya: urutan lot tidak terbalik -> lot sama -> tanggal lot terdekat ->
          MUAT seluruh qty (lot tidak terpecah) -> lorong terpenuh.
      2 = lorong kosong (tingkat rendah dulu: A sebelum B, lalu nomor baris).
      4 = TOLERANSI 2 JENIS: lorong berisi tepat 1 jenis item lain; yang muat seluruh qty & sisanya paling pas.
    qty_butuh: jumlah slot palet yang akan masuk (untuk aturan lot tidak terpecah). 0 = abaikan.
    mode_retur_wip (Pengembalian WIP): 1 = ujung lot sama, 2 = ujung item sejenis lot BERAPA PUN
          (urutan umur lot tidak dicek; palet ditandai [RETUR WIP] agar diambil dulu saat Ambil WIP),
          3 = lorong kosong. OK Treatment & Bongkaran tetap memakai aturan umur lot.
    """
    qty_butuh = max(0, int(qty_butuh or 0))
    lorong_ditutup = set(lorong_ditutup or ())   # ditandai operator: terisi, belum diinput
    if mode_bongkaran:
        return kandidat_rak_bongkaran(semua_data, target_item, part_num, sisi_masuk, target_lot, qty_butuh, lorong_ditutup)
    slot_map = {
        f"{k}-{b}": []
        for b in BARIS_RAK_UTAMA
        for k in get_kolom_valid_baris(b)
    }

    for d in (semua_data or []):
        k = clean_str(d.get("Kolom")).upper()
        b = _safe_int_val(d.get("Baris"), 0)
        if f"{k}-{b}" in slot_map:
            slot_map[f"{k}-{b}"].append(d)

    part_clean = clean_str(part_num).upper()
    in_is_sac = _ak.is_satuan_sak(part_clean)
    target_item_clean = clean_str(target_item)
    # Identitas "sejenis" = keluarga Part Number (barang sama beda plant MJS/CK1 tetap sejenis), bukan nama
    target_keluarga = _ak.kode_keluarga(part_clean) or target_item_clean.upper()
    target_lot_clean = clean_str(target_lot).upper()
    krono_target = _ekstrak_kronologi_lot(target_lot_clean)
    sisi_clean = "DEPAN" if clean_str(sisi_masuk).upper() == "DEPAN" else "BELAKANG"
    hari_ini = get_waktu_jkt().date()

    kandidat_rak = []

    # ------------------------------------------------------------------
    # LORONG LANJUTAN SHIFT SEBELUMNYA (dicari SEBELUM rak lain / rak baru)
    # = lorong yang ujung pintunya item sejenis dengan lot yang sama, atau lot TERBARU item ini
    #   yang sudah ada di rak (produksi terakhir sebelum lot yang masuk). Lorong ini dipenuhi dulu.
    # ------------------------------------------------------------------
    lot_ujung_sejenis = {}
    for loc_u, pallets_u in slot_map.items():
        if not pallets_u:
            continue
        urut_u = sorted(pallets_u, key=lambda x: _safe_int_val(x.get("Pallet Ke"), 0))
        ujung_u = urut_u[0] if sisi_clean == "DEPAN" else urut_u[-1]
        kel_u = _ak.kode_keluarga(ujung_u.get("Part Number")) or clean_str(ujung_u.get("Nama Produk")).upper()
        if kel_u == target_keluarga:
            lot_ujung_sejenis[loc_u] = clean_str(ujung_u.get("Lot Number"))
    krono_ujung_map = {loc_u: _ekstrak_kronologi_lot(l) for loc_u, l in lot_ujung_sejenis.items()}
    # Batas 3 hari: lot sejenis yang jauh lebih lama bukan "shift sebelumnya" (diperlakukan sebagai lorong sejenis biasa)
    krono_valid = [
        kr for kr in krono_ujung_map.values()
        if kr is not None and (krono_target is None or (kr <= krono_target and (krono_target[0] - kr[0]).days <= 3))
    ]
    krono_terbaru = max(krono_valid) if krono_valid else None
    lorong_lanjutan = set()
    if not mode_fifo_retur:
        for loc_u, l in lot_ujung_sejenis.items():
            if (target_lot_clean and _lot_punya_irisan(target_lot_clean, l)) or (
                krono_terbaru is not None and krono_ujung_map.get(loc_u) == krono_terbaru
            ):
                lorong_lanjutan.add(loc_u)
    lanjutan_dilewati = []  # (lokasi, alasan) -> ditampilkan ke operator agar tidak bingung

    for loc, pallets in slot_map.items():
        k, b_str = loc.split("-")
        b = int(b_str)

        if loc in lorong_ditutup:
            if loc in lorong_lanjutan:
                lanjutan_dilewati.append((loc, "ditandai terisi, barangnya belum diinput"))
            continue
        if not is_rak_valid_untuk_produk(k, b, part_clean):
            if loc in lorong_lanjutan:
                lanjutan_dilewati.append((loc, "lorong ini tidak diizinkan untuk item ini"))
            continue

        zone_penalty = hitung_zone_penalty(k, b, target_item_clean, part_clean)
        if zone_penalty >= 99:
            if loc in lorong_lanjutan:
                lanjutan_dilewati.append((loc, "tingkat khusus JDO, tidak boleh untuk item ini"))
            continue
        pos_tk = kunci_posisi_tingkat(k, b, target_item_clean, part_clean)
        max_sac, max_dus = _kapasitas_baris(b)
        max_target = max_sac if in_is_sac else max_dus

        pallets_sorted = sorted(
            pallets,
            key=lambda x: _safe_int_val(x.get("Pallet Ke"), 0),
        )

        used_cap = 0.0
        distinct_items = set()
        sejenis_lots = []
        has_sac = False
        jml_sejenis = 0

        for p in pallets_sorted:
            p_name = _ak.kode_keluarga(p.get("Part Number")) or clean_str(p.get("Nama Produk")).upper()
            p_lot = clean_str(p.get("Lot Number"))
            if p_name:
                distinct_items.add(p_name)
                if p_name == target_keluarga:
                    jml_sejenis += 1
                    if p_lot:
                        sejenis_lots.append(p_lot)

            p_part = clean_str(p.get("Part Number")).upper()
            if _ak.is_satuan_sak(p_part):
                has_sac = True
                used_cap += 1.0 / max_sac
            else:
                used_cap += 1.0 / max_dus

        sisa_cap = max(0.0, 1.0001 - used_cap)
        sisa_slot_pallet = int(math.floor(sisa_cap * max_target))

        if sisa_slot_pallet <= 0:
            if loc in lorong_lanjutan:
                lanjutan_dilewati.append((loc, f"penuh di sistem ({len(pallets)} palet tercatat, kapasitas {max_target})"))
            continue
        if (in_is_sac or has_sac) and sisa_slot_pallet <= 1:
            if loc in lorong_lanjutan:
                lanjutan_dilewati.append((loc, "barang sak dengan sisa 1 slot (toleransi panjang fisik)"))
            continue

        # Lorong Kosong
        if len(distinct_items) == 0:
            prio = 3 if mode_fifo_retur else 2
            status = "⚪ Lorong Kosong"
            isi_eksisting = f"Kosong (Kapasitas {max_target} Pallet)"
            pos_sort = (b, pos_tk[0]) if (mode_fifo_retur and sisi_clean == "DEPAN") else pos_tk
            sub_sort = (0, 0, 0, 0, 0.0, pos_sort)

        # Rak Terisi: wajib item ujung di sisi pintu masuk sejenis
        else:
            pallet_ujung = pallets_sorted[0] if sisi_clean == "DEPAN" else pallets_sorted[-1]
            item_ujung = _ak.kode_keluarga(pallet_ujung.get("Part Number")) or clean_str(pallet_ujung.get("Nama Produk")).upper()
            if item_ujung != target_keluarga:
                # TOLERANSI 2 JENIS (hanya inbound reguler): lorong berisi tepat 1 jenis item lain
                if mode_fifo_retur or len(distinct_items) != 1:
                    continue
                muat_semua = (qty_butuh <= 0) or (sisa_slot_pallet >= qty_butuh)
                nama_lain = clean_str(pallet_ujung.get("Nama Produk")) or item_ujung
                kandidat_rak.append(
                    {
                        "Loc": loc,
                        "Kolom": k,
                        "Baris": b,
                        "Priority": 4,
                        # Toleransi 2 jenis baru dipakai setelah SEMUA lorong kosong/sejenis di zona layak habis,
                        # tetapi tetap sebelum zona "pilihan terakhir" (Cup: zona JDO, Preform: tingkat atas).
                        "ZonePenalty": (
                            (ZONA_TERAKHIR.get(jenis_zona_produk(target_item_clean, part_clean), 3) - 0.5)
                            if zone_penalty < ZONA_TERAKHIR.get(jenis_zona_produk(target_item_clean, part_clean), 3)
                            else zone_penalty + 0.5
                        ),
                        "Status": "🟠 Toleransi 2 Jenis" + ("" if muat_semua else " (tidak muat semua)") + (
                            " ⚠️ Preform di tingkat atas (hati-hati, berat)"
                            if jenis_zona_produk(target_item_clean, part_clean) == "PREFORM" and k not in TINGKAT_BAWAH
                            else ""
                        ),
                        "IsiEksisting": f"1 jenis lain: {nama_lain[:40]} | sisa {sisa_slot_pallet} slot",
                        "UsedCap": used_cap,
                        "SubSort": (0 if muat_semua else 1, sisa_slot_pallet, 0, 0, 0.0, pos_tk),  # muat & paling pas dulu
                        "UrutTingkat": pos_tk,
                        "MaxTarget": max_target,
                        "SisaSlot": sisa_slot_pallet,
                    }
                )
                continue

            # Cup boleh MELANJUTKAN lorong A-D baris 17-28 yang ujungnya Cup sejenis (setara tingkat atas)
            if jenis_zona_produk(target_item_clean, part_clean) == "CUP" and k in TINGKAT_BAWAH and 17 <= b <= 28:
                zone_penalty = 0

            lot_ujung = clean_str(pallet_ujung.get("Lot Number"))
            sama_lot_ujung = _lot_punya_irisan(target_lot_clean, lot_ujung)
            sama_lot_any = (
                (sama_lot_ujung or any(_lot_punya_irisan(target_lot_clean, l) for l in sejenis_lots))
                if target_lot_clean
                else False
            )

            # Mode Re-Inbound (Pengembalian WIP & OK Treatment): jaga urutan FIFO berdasarkan umur Lot
            if mode_fifo_retur:
                if sama_lot_ujung:
                    prio = 1
                    if len(distinct_items) == 1:
                        status = "🟢 Gabung Lot Sama"
                        isi_eksisting = f"{jml_sejenis} Pallet (Lot {target_lot_clean})"
                    else:
                        status = f"🟢 Gabung Lot Sama (Ujung {sisi_clean.title()})"
                        isi_eksisting = f"{len(distinct_items)} jenis item | Lot {target_lot_clean} di ujung {sisi_clean.lower()}"
                    pos_sort = (b, pos_tk[0]) if sisi_clean == "DEPAN" else pos_tk
                    sub_sort = (0 if len(distinct_items) == 1 else 1, 0, 0, -used_cap, 0.0, pos_sort)
                elif mode_retur_wip:
                    # Pengembalian WIP: cukup item sejenis di ujung pintu, lot berapa pun (tanpa cek umur lot)
                    prio = 2
                    if len(distinct_items) == 1:
                        status = "🟢 Gabung Item Sejenis (♻️ ditandai Retur WIP)"
                        isi_eksisting = f"{jml_sejenis} Pallet (Lot {lot_ujung or '-'})"
                    else:
                        status = f"🟡 Lanjut Ekor {sisi_clean.title()} (♻️ ditandai Retur WIP)"
                        isi_eksisting = f"{len(distinct_items)} jenis item | Ujung {sisi_clean.lower()}: Lot {lot_ujung or '-'}"
                    pos_sort = (b, pos_tk[0]) if sisi_clean == "DEPAN" else pos_tk
                    sub_sort = (0 if len(distinct_items) == 1 else 1, 0, 0, -used_cap, 0.0, pos_sort)
                else:
                    krono_ujung = _ekstrak_kronologi_lot(lot_ujung)
                    if krono_target is None or krono_ujung is None:
                        continue

                    if sisi_clean == "BELAKANG":
                        # Dari belakang: Lot eksisting di bagian belakang wajib lebih tua (atau setara) dari barang kembali
                        if krono_ujung > krono_target:
                            continue
                        umur_key = -krono_ujung[0].toordinal()
                        shift_key = -krono_ujung[1]
                        ket_umur = "Lot Lebih Tua" if krono_ujung < krono_target else "Lot Setara"
                        pos_sort = pos_tk
                    else:
                        # Dari depan: Lot eksisting di bagian paling depan wajib lebih muda (atau setara) dari barang kembali
                        if krono_ujung < krono_target:
                            continue
                        umur_key = krono_ujung[0].toordinal()
                        shift_key = krono_ujung[1]
                        ket_umur = "Lot Lebih Muda" if krono_ujung > krono_target else "Lot Setara"
                        pos_sort = (b, pos_tk[0])

                    prio = 2
                    if len(distinct_items) == 1:
                        status = f"🟢 Gabung Item Sejenis ({ket_umur})"
                        isi_eksisting = f"{jml_sejenis} Pallet (Lot {lot_ujung or '-'})"
                    else:
                        status = f"🟡 Lanjut Ekor {sisi_clean.title()} ({ket_umur})"
                        isi_eksisting = f"{len(distinct_items)} jenis item | Ujung {sisi_clean.lower()}: Lot {lot_ujung or '-'}"

                    sub_sort = (
                        0 if len(distinct_items) == 1 else 1,
                        umur_key,
                        shift_key,
                        -used_cap,
                        0.0,
                        pos_sort,
                    )

            # Mode Inbound Reguler (Produksi Baru)
            else:
                prio = 1
                # Lot tidak terpecah: lorong yang muat seluruh qty didahulukan
                tidak_muat = 0 if (qty_butuh <= 0 or sisa_slot_pallet >= qty_butuh) else 1
                # Urutan lot terbalik: lot masuk LEBIH TUA dari lot di ujung pintu masuk
                # (BELAKANG) / LEBIH MUDA dari ujung (DEPAN) -> FIFO terbalik, diturunkan prioritasnya
                krono_ujung_r = _ekstrak_kronologi_lot(lot_ujung) if lot_ujung else None
                # SAMBUNG SHIFT SEBELUMNYA: ujung lorong = item sejenis dari lot yang sama / shift sebelumnya
                # (maks 1 hari lebih tua). Lorong ini TIDAK boleh dilewati walau sisa slot sedikit.
                sambung = 1 if (sama_lot_ujung or loc in lorong_lanjutan) else 0
                terbalik = 0
                if krono_target is not None and krono_ujung_r is not None and not sama_lot_ujung:
                    if sisi_clean == "BELAKANG" and krono_ujung_r > krono_target:
                        terbalik = 1
                    elif sisi_clean == "DEPAN" and krono_ujung_r < krono_target:
                        terbalik = 1
                kandidat_lots = [lot_ujung] if lot_ujung else []
                kandidat_lots.extend(sejenis_lots)
                min_jarak_hari = min(
                    (_jarak_hari_dari_hari_ini(l, hari_ini) for l in kandidat_lots),
                    default=999999,
                )
                newest_rank = max([parse_lifo_rank(l) for l in kandidat_lots], default=0)

                if len(distinct_items) == 1:
                    if sama_lot_any:
                        status = "🟢 Gabung Lot Sama"
                        isi_eksisting = f"{jml_sejenis} Pallet (Lot {target_lot_clean or lot_ujung})"
                    else:
                        status = "🟢 Gabung Item Sama (Beda Lot)"
                        isi_eksisting = f"{jml_sejenis} Pallet (Lot {lot_ujung or 'lain'})"
                    # (bentuk tuple 6 elemen dijaga sama dgn kandidat lain agar bisa diurutkan bersama)
                    sub_sort = (terbalik * 2 + 0, 0 if sama_lot_any else 1, min_jarak_hari, -newest_rank, tidak_muat * 10.0 - used_cap, pos_tk)
                else:
                    status = f"🟡 Lanjut Ekor {sisi_clean.title()} ({len(distinct_items)} Item)"
                    isi_eksisting = f"{len(distinct_items)} jenis item | {jml_sejenis}P sejenis di ujung {sisi_clean.lower()}"
                    sub_sort = (terbalik * 2 + 1, 0 if sama_lot_any else 1, min_jarak_hari, -newest_rank, tidak_muat * 10.0 - used_cap, pos_tk)
                if sambung:
                    status = "🔗 Lanjutan Shift Sebelumnya (penuhi dulu) • " + status
                    zone_penalty = 0  # lorong sambung tetap diutamakan walau di luar zona utama
                if terbalik:
                    status += " ⚠️ Lot lebih tua dari ujung"
                if tidak_muat:
                    isi_eksisting += f" | sisa {sisa_slot_pallet} slot (tidak muat {qty_butuh})"
                # LORONG ≥3 JENIS ITEM: pilihan terakhir. Menambah palet di ekornya membuat item di tengah
                # lorong makin terkubur (rx_2d: "Rak Kritis, hindari inbound"). Baru direkomendasikan setelah
                # semua lorong kosong / sejenis yang lebih bersih di zona layak habis (sebelum toleransi 2 jenis).
                # Pengecualian: lorong sambung shift (lot sama / shift sebelumnya) tetap diutamakan.
                if len(distinct_items) >= 3 and not sambung:
                    zona_akhir = ZONA_TERAKHIR.get(jenis_zona_produk(target_item_clean, part_clean), 3)
                    prio = 3
                    zone_penalty = (zona_akhir - 0.5) if zone_penalty < zona_akhir else zone_penalty + 0.5
                    status += " • pilihan terakhir (lorong ≥3 jenis)"

        if jenis_zona_produk(target_item_clean, part_clean) == "PREFORM" and k not in TINGKAT_BAWAH:
            status += " ⚠️ Preform di tingkat atas (hati-hati, berat)"

        kandidat_rak.append(
            {
                "Loc": loc,
                "Kolom": k,
                "Baris": b,
                "UrutTingkat": pos_tk,
                "Priority": prio,
                "ZonePenalty": zone_penalty,
                "Status": status,
                "IsiEksisting": isi_eksisting,
                "UsedCap": used_cap,
                "SubSort": sub_sort,
                "MaxTarget": max_target,
                "SisaSlot": sisa_slot_pallet,
                "Sambung": (sambung if (not mode_fifo_retur and prio == 1) else 0),
            }
        )

    if not kandidat_rak:
        df_kosong = pd.DataFrame()
        df_kosong.attrs["lanjutan_dilewati"] = lanjutan_dilewati
        return df_kosong

    df_kand = pd.DataFrame(kandidat_rak)
    # Lorong yang MUAT seluruh hasil produksi didahulukan dari lorong yang hanya sisa sedikit slot
    # (lorong sisa 1-3 slot butuh banyak dorong/rapatkan palet di lapangan -> dulu sering di-"Lewati").
    # Mode Retur/OK Treatment tidak memakai aturan ini (urutan kronologi lot lebih penting).
    # PENGECUALIAN: lorong "Sambung Shift Sebelumnya" selalu di paling atas walau sisa slot sedikit
    # (diisi penuh dulu, sisanya baru ke lorong berikutnya).
    if "Sambung" not in df_kand.columns:
        df_kand["Sambung"] = 0
    df_kand["Sambung"] = df_kand["Sambung"].fillna(0).astype(int)
    if qty_butuh > 0 and not mode_fifo_retur:
        df_kand["TidakMuat"] = ((df_kand["SisaSlot"] < qty_butuh) & (df_kand["Sambung"] == 0)).astype(int)
    else:
        df_kand["TidakMuat"] = 0
    df_kand["UrutSambung"] = 1 - df_kand["Sambung"]
    # Lorong lanjutan shift sebelumnya SELALU paling atas (sebelum zona & aturan muat semua),
    # lalu yang paling penuh dulu, supaya dipenuhi sampai habis sebelum pindah rak.
    df_hasil = (
        df_kand
        .sort_values(
            by=["UrutSambung", "ZonePenalty", "TidakMuat", "Priority", "SubSort", "UrutTingkat"],
            ascending=[True, True, True, True, True, True],
        )
        .reset_index(drop=True)
    )
    df_hasil.attrs["lanjutan_dilewati"] = lanjutan_dilewati
    return df_hasil


def cari_lokasi_stok_hibrida(
    semua_data,
    target_item,
    exclude_staging: bool = False,
    exclude_plotted: bool = False,
    part_num: str = "",
    utamakan_retur_wip: bool = False,
) -> pd.DataFrame:
    if not semua_data:
        return pd.DataFrame()

    df_all = pd.DataFrame(semua_data)
    if exclude_staging:
        df_all = df_all[df_all["Kolom"].apply(clean_str).str.upper() != "S"].copy()

    df_all["Kolom_Clean"] = df_all["Kolom"].apply(clean_str).str.upper()
    df_all["Baris_Int"] = df_all["Baris"].apply(lambda v: _safe_int_val(v, 0))
    df_all["Pallet_Ke_Num"] = df_all["Pallet Ke"].apply(lambda v: _safe_int_val(v, 0))
    df_all["Nama_Clean"] = df_all["Nama Produk"].apply(clean_str)
    df_all["Lot_Clean"] = df_all["Lot Number"].apply(clean_str)
    df_all["Part_Clean"] = df_all["Part Number"].apply(clean_str).str.upper()
    df_all["Catatan"] = df_all["Catatan"].apply(clean_str) if "Catatan" in df_all.columns else ""
    df_all["Approval QC"] = df_all["Approval QC"].apply(clean_str) if "Approval QC" in df_all.columns else ""
    df_all["Jadwal_Clean"] = df_all["Jadwal Kirim"].apply(clean_str) if "Jadwal Kirim" in df_all.columns else ""
    df_all["Target_Clean"] = df_all["Target Penerima"].apply(clean_str) if "Target Penerima" in df_all.columns else ""

    target_upper = clean_str(target_item).upper()
    part_target = _ak.bersihkan_part(part_num)
    if part_target:
        # Part Number adalah kunci unik (nama produk bisa sama untuk part berbeda)
        mask_target = df_all["Part_Clean"].apply(_ak.bersihkan_part) == part_target
    else:
        mask_target = (df_all["Nama_Clean"].str.upper() == target_upper) & (df_all["Part_Clean"] != "")
    if exclude_plotted:
        mask_target = mask_target & (df_all["Jadwal_Clean"] == "") & (df_all["Target_Clean"] == "")

    df_target = df_all[mask_target].copy()
    if df_target.empty:
        return pd.DataFrame()

    df_target["Group_Key"] = (
        df_target["Kolom_Clean"] + "_" + df_target["Baris_Int"].astype(str) + "_" + df_target["Lot_Clean"]
    )

    rekap_lokasi = []
    for _, df_group in df_target.groupby("Group_Key"):
        kol = str(df_group.iloc[0]["Kolom_Clean"])
        bar = int(df_group.iloc[0]["Baris_Int"])
        lot = str(df_group.iloc[0]["Lot_Clean"])
        catatan_list = [c for c in df_group["Catatan"].tolist() if c]
        catatan = catatan_list[-1] if catatan_list else ""
        app_qc_col = str(df_group.iloc[0]["Approval QC"])
        part_num = str(df_group.iloc[0]["Part_Clean"])
        satuan_str = get_satuan_kemasan(part_num)

        is_pec_mask = df_group["Keterangan"].astype(str).str.contains("Pecahan|Eceran", case=False, na=False)
        jml_utuh = int((~is_pec_mask).sum())
        parsed_pec = [parse_keterangan(k) for k in df_group.loc[is_pec_mask, "Keterangan"]]
        jml_dus = sum(x[0] for x in parsed_pec)
        jml_pcs = sum(x[1] for x in parsed_pec)

        min_pos_target = df_group["Pallet_Ke_Num"].min()
        max_pos_target = df_group["Pallet_Ke_Num"].max()
        df_aisle = df_all[(df_all["Kolom_Clean"] == kol) & (df_all["Baris_Int"] == bar)]
        aisle_has_bayangan = any(has_tag_bayangan(c) for c in df_aisle["Catatan"].tolist())

        if part_target:
            is_other = ~((df_aisle["Part_Clean"].apply(_ak.bersihkan_part) == part_target) & (df_aisle["Lot_Clean"] == lot))
        else:
            is_other = ~((df_aisle["Nama_Clean"].str.upper() == target_upper) & (df_aisle["Lot_Clean"] == lot))
        df_penghalang_depan = df_aisle[is_other & (df_aisle["Pallet_Ke_Num"] < min_pos_target)]
        df_penghalang_belakang = df_aisle[is_other & (df_aisle["Pallet_Ke_Num"] > max_pos_target)]

        jml_depan = len(df_penghalang_depan)
        jml_belakang = len(df_penghalang_belakang)

        if jml_depan == 0:
            akses_rank, min_penghalang, sisi_akses, info_penghalang = 0, 0, "DEPAN", ""
        elif jml_belakang == 0:
            akses_rank, min_penghalang, sisi_akses, info_penghalang = 1, 0, "BELAKANG", ""
        else:
            akses_rank = 2
            if jml_depan <= jml_belakang:
                min_penghalang, sisi_akses, df_blok = jml_depan, "TERHALANG_DEPAN", df_penghalang_depan
            else:
                min_penghalang, sisi_akses, df_blok = jml_belakang, "TERHALANG_BELAKANG", df_penghalang_belakang

            item_blok = [x for x in df_blok["Nama_Clean"].tolist() if x]
            item_blok_uniq = list(dict.fromkeys(item_blok))
            if len(item_blok_uniq) == 1 and item_blok_uniq[0].upper() == target_upper:
                lot_blok = list(dict.fromkeys([x for x in df_blok["Lot_Clean"].tolist() if x]))
                info_penghalang = f"Lot {', '.join(lot_blok[:2])}"
            else:
                nama_blok = [x.split(",")[-1].strip() if "," in x else x[:16] for x in item_blok_uniq[:2]]
                info_penghalang = ", ".join(nama_blok)

        rekap_lokasi.append(
            {
                "Kolom": kol,
                "Baris": bar,
                "Lot Number": lot,
                "FIFO_Key": parse_fifo_key(lot),
                "Pallet": jml_utuh,
                "Dus": jml_dus,
                "Pcs": jml_pcs,
                "Satuan": satuan_str,
                "Catatan": catatan,
                "HasBayangan": aisle_has_bayangan,
                "Approval QC": app_qc_col,
                "Part": part_num,
                "AksesRank": akses_rank,
                "MinPenghalang": min_penghalang,
                "SisiAkses": sisi_akses,
                "InfoPenghalang": info_penghalang,
                # Palet Pengembalian WIP yang bisa langsung dijangkau (tanpa penghalang)
                "ReturWIP": int(akses_rank in (0, 1) and any(has_tag_retur_wip(c) for c in df_group["Catatan"].tolist())),
            }
        )

    kolom_urut = ["MinPenghalang", "HasBayangan", "FIFO_Key", "Pallet", "Dus", "AksesRank", "Lot Number", "Kolom", "Baris"]
    arah_urut = [True, False, True, True, True, True, True, True, True]
    if utamakan_retur_wip:
        # Ambil WIP: palet retur yang menyelip di belakang lot lain diambil lebih dulu
        kolom_urut, arah_urut = ["ReturWIP"] + kolom_urut, [False] + arah_urut
    return (
        pd.DataFrame(rekap_lokasi)
        .sort_values(by=kolom_urut, ascending=arah_urut)
        .reset_index(drop=True)
    )


def cari_lokasi_stok_outbound_qc(semua_data, target_item, qc_map, part_num: str = ""):
    df_all_loc = cari_lokasi_stok_hibrida(semua_data, target_item, exclude_staging=True, part_num=part_num)
    if df_all_loc.empty:
        return pd.DataFrame(), pd.DataFrame()

    qc_map = qc_map or {}
    qc_statuses, qc_bys, qc_notes = [], [], []
    for _, row in df_all_loc.iterrows():
        info = get_status_qc_lot(qc_map, row["Part"], row["Lot Number"], row.get("Approval QC", ""))
        qc_statuses.append(info.get("status", "PENDING"))
        qc_bys.append(info.get("qc_by", "-"))
        qc_notes.append(info.get("catatan", ""))

    df_all_loc["QC_Status"] = qc_statuses
    df_all_loc["QC_By"] = qc_bys
    df_all_loc["QC_Catatan"] = qc_notes

    return (
        df_all_loc[df_all_loc["QC_Status"] == "APPROVED"].reset_index(drop=True),
        df_all_loc[df_all_loc["QC_Status"] != "APPROVED"].reset_index(drop=True),
    )


def scan_plotting_untuk_outbound(semua_data, jadwal_kirim, target_penerima, qc_map=None):
    if not semua_data:
        return pd.DataFrame(), pd.DataFrame()

    jk_target = clean_str(jadwal_kirim)
    tp_target = clean_str(target_penerima)
    qc_map = qc_map or {}

    df_all = pd.DataFrame(semua_data)
    for col_opt in ["Jadwal Kirim", "Target Penerima", "Approval QC", "Keterangan", "Catatan"]:
        df_all[col_opt] = df_all[col_opt].apply(clean_str) if col_opt in df_all.columns else ""

    df_all["Kolom_Clean"] = df_all["Kolom"].apply(clean_str).str.upper()
    df_all["Baris_Int"] = df_all["Baris"].apply(lambda v: _safe_int_val(v, 0))
    df_all["Pallet_Ke_Num"] = df_all["Pallet Ke"].apply(lambda v: _safe_int_val(v, 0))
    df_all["Part_Clean"] = df_all["Part Number"].apply(clean_str).str.upper()
    df_all["Nama_Clean"] = df_all["Nama Produk"].apply(clean_str)
    df_all["Lot_Clean"] = df_all["Lot Number"].apply(clean_str)

    df_rak = df_all[df_all["Kolom_Clean"] != "S"].copy()
    df_plot = df_rak[(df_rak["Jadwal Kirim"] == jk_target) & (df_rak["Target Penerima"] == tp_target)].copy()
    if df_plot.empty:
        return pd.DataFrame(), pd.DataFrame()

    df_plot["Group_Key"] = (
        df_plot["Kolom_Clean"]
        + "_"
        + df_plot["Baris_Int"].astype(str)
        + "_"
        + df_plot["Part_Clean"]
        + "_"
        + df_plot["Lot_Clean"]
    )

    rekap_rows = []
    for _, grp in df_plot.groupby("Group_Key"):
        kol = str(grp.iloc[0]["Kolom_Clean"])
        bar = int(grp.iloc[0]["Baris_Int"])
        pn = str(grp.iloc[0]["Part_Clean"])
        nama = str(grp.iloc[0]["Nama_Clean"])
        lot = str(grp.iloc[0]["Lot_Clean"])
        cat_list = [c for c in grp["Catatan"].tolist() if c]
        cat_rak = cat_list[-1] if cat_list else ""
        raw_qc = str(grp.iloc[0]["Approval QC"])
        satuan_str = get_satuan_kemasan(pn)

        info_qc = get_status_qc_lot(qc_map, pn, lot, raw_qc)
        st_qc = info_qc.get("status", "PENDING")

        is_pec_mask = grp["Keterangan"].str.contains("Pecahan|Eceran", case=False, na=False)
        jml_utuh = int((~is_pec_mask).sum())
        parsed_pec = [parse_keterangan(k) for k in grp.loc[is_pec_mask, "Keterangan"]]
        jml_dus = sum(x[0] for x in parsed_pec)
        jml_pcs = sum(x[1] for x in parsed_pec)

        min_pos = grp["Pallet_Ke_Num"].min()
        max_pos = grp["Pallet_Ke_Num"].max()

        df_aisle = df_rak[(df_rak["Kolom_Clean"] == kol) & (df_rak["Baris_Int"] == bar)].sort_values("Pallet_Ke_Num")
        aisle_has_bayangan = any(has_tag_bayangan(c) for c in df_aisle["Catatan"].tolist())
        is_penghalang_fisik = ~((df_aisle["Jadwal Kirim"] == jk_target) & (df_aisle["Target Penerima"] == tp_target))
        is_rombongan_depan = (~is_penghalang_fisik) & (df_aisle["Pallet_Ke_Num"] < min_pos)

        depan_blk = int((is_penghalang_fisik & (df_aisle["Pallet_Ke_Num"] < min_pos)).sum())
        belakang_blk = int((is_penghalang_fisik & (df_aisle["Pallet_Ke_Num"] > max_pos)).sum())

        if depan_blk == 0:
            akses_rank, min_blk = 0, 0
            sisi_akses = "DEPAN (FIFO - Lanjut Antrean)" if int(is_rombongan_depan.sum()) > 0 else "DEPAN (FIFO)"
        elif belakang_blk == 0:
            akses_rank, min_blk, sisi_akses = 1, 0, "BELAKANG (LIFO)"
        else:
            akses_rank = 2
            if depan_blk <= belakang_blk:
                min_blk, sisi_akses = depan_blk, f"TERHALANG DEPAN ({depan_blk}P)"
            else:
                min_blk, sisi_akses = belakang_blk, f"TERHALANG BELAKANG ({belakang_blk}P)"

        rekap_rows.append(
            {
                "Kolom": kol,
                "Baris": bar,
                "Lokasi": f"{kol}-{bar}",
                "Part Number": pn,
                "Nama Produk": nama,
                "Lot Number": lot,
                "FIFO_Key": parse_fifo_key(lot),
                "Pallet": jml_utuh,
                "Dus": jml_dus,
                "Pcs": jml_pcs,
                "Satuan": satuan_str,
                "AksesPintu": sisi_akses,
                "AksesRank": akses_rank,
                "MinPenghalang": min_blk,
                "Catatan": cat_rak,
                "HasBayangan": aisle_has_bayangan,
                "RawQC": raw_qc,
                "QC_Status": st_qc,
                "QC_Peruntukan": info_qc.get("peruntukan", ""),
                "QC_Catatan": info_qc.get("catatan", ""),
            }
        )

    df_res = (
        pd.DataFrame(rekap_rows)
        .sort_values(
            by=["HasBayangan", "FIFO_Key", "Part Number", "AksesRank", "Kolom", "Baris", "Lot Number"],
            ascending=[False, True, True, True, True, True, True],
        )
        .reset_index(drop=True)
    )

    return (
        df_res[df_res["QC_Status"] == "APPROVED"].reset_index(drop=True),
        df_res[df_res["QC_Status"] != "APPROVED"].reset_index(drop=True),
    )


def auto_substitusi_fifo_skip(
    jadwal_kirim,
    target_penerima,
    part_num,
    lot_skip,
    alasan_skip: str = "",
    qc_map=None,
    semua_data_override=None,
    persist_changes: bool = True,
) -> dict:
    jk_target = clean_str(jadwal_kirim)
    tp_target = clean_str(target_penerima)
    pn_target = clean_str(part_num).upper()
    lot_skip_clean = clean_str(lot_skip).upper()
    alasan_clean = clean_str(alasan_skip)
    qc_map = qc_map if qc_map is not None else (get_qc_approval_map() or {})
    satuan_str = get_satuan_kemasan(pn_target)

    semua_data = semua_data_override if semua_data_override is not None else (get_all_racking_data() or [])
    if not semua_data:
        return {
            "butuh_utuh": 0,
            "butuh_pecahan": 0,
            "terpenuhi_utuh": 0,
            "terpenuhi_pecahan": 0,
            "kurang_utuh": 0,
            "kurang_pecahan": 0,
            "alasan_skip": alasan_clean,
            "pengganti_list": [],
            "kolom_terdampak": [],
            "updated_data": semua_data,
        }

    kolom_map = {}
    for d in semua_data:
        k = clean_str(d.get("Kolom")).upper()
        if k:
            kolom_map.setdefault(k, []).append(d.copy())

    butuh_utuh = 0
    butuh_pecahan = 0
    kolom_berubah = set()

    for k, slots in kolom_map.items():
        if k == "S":
            continue
        for s in slots:
            if (
                clean_str(s.get("Jadwal Kirim")) == jk_target
                and clean_str(s.get("Target Penerima")) == tp_target
                and clean_str(s.get("Part Number")).upper() == pn_target
                and _lot_punya_irisan(s.get("Lot Number"), lot_skip_clean)
            ):
                if not alasan_clean:
                    parsed_s = parse_qc_detail_label(clean_str(s.get("Approval QC")))
                    alasan_clean = parsed_s.get("catatan", "")

                ket_s = clean_str(s.get("Keterangan")).lower()
                if "pecahan" in ket_s or "eceran" in ket_s:
                    butuh_pecahan += parse_keterangan(ket_s)[0]
                else:
                    butuh_utuh += 1
                s["Jadwal Kirim"] = ""
                s["Target Penerima"] = ""
                kolom_berubah.add(k)

    if butuh_utuh == 0 and butuh_pecahan == 0:
        return {
            "butuh_utuh": 0,
            "butuh_pecahan": 0,
            "terpenuhi_utuh": 0,
            "terpenuhi_pecahan": 0,
            "kurang_utuh": 0,
            "kurang_pecahan": 0,
            "alasan_skip": alasan_clean,
            "pengganti_list": [],
            "kolom_terdampak": [],
            "updated_data": semua_data,
        }

    kandidat_utuh = []
    kandidat_pecahan = []

    for k, slots in kolom_map.items():
        if k == "S":
            continue
        by_baris = {}
        for idx_s, s in enumerate(slots):
            b_int = _safe_int_val(s.get("Baris"), 0)
            by_baris.setdefault(b_int, []).append((idx_s, s))

        for b_int, aisle_items in by_baris.items():
            aisle_sorted = sorted(aisle_items, key=lambda x: _safe_int_val(x[1].get("Pallet Ke"), 0))
            for pos_idx, (orig_idx, s) in enumerate(aisle_sorted):
                if clean_str(s.get("Part Number")).upper() != pn_target:
                    continue
                if clean_str(s.get("Jadwal Kirim")) != "" or clean_str(s.get("Target Penerima")) != "":
                    continue
                lot_s = clean_str(s.get("Lot Number"))
                if _lot_punya_irisan(lot_s, lot_skip_clean):
                    continue

                info_qc = get_status_qc_lot(qc_map, pn_target, lot_s, clean_str(s.get("Approval QC")))
                st_qc = info_qc.get("status", "PENDING")
                if st_qc == "SKIPPED":
                    continue

                depan_blk = sum(
                    1
                    for _, p_other in aisle_sorted[:pos_idx]
                    if clean_str(p_other.get("Part Number")).upper() != pn_target
                    or clean_str(p_other.get("Lot Number")) != lot_s
                )
                belakang_blk = sum(
                    1
                    for _, p_other in aisle_sorted[pos_idx + 1:]
                    if clean_str(p_other.get("Part Number")).upper() != pn_target
                    or clean_str(p_other.get("Lot Number")) != lot_s
                )
                akses_rank = 0 if depan_blk == 0 else (1 if belakang_blk == 0 else 2)
                plt_ke = float(_safe_int_val(s.get("Pallet Ke"), 0))

                ket_s = clean_str(s.get("Keterangan")).lower()
                is_pec = "pecahan" in ket_s or "eceran" in ket_s
                entry = {
                    "kolom": k,
                    "baris": b_int,
                    "orig_idx": orig_idx,
                    "pallet_ke": plt_ke,
                    "lot": lot_s,
                    "fifo_key": parse_fifo_key(lot_s),
                    "qc_prio": 0 if st_qc == "APPROVED" else 1,
                    "akses_rank": akses_rank,
                    "qc_status": st_qc,
                    "qty_pec": parse_keterangan(ket_s)[0] if is_pec else 0,
                }
                if is_pec:
                    kandidat_pecahan.append(entry)
                else:
                    kandidat_utuh.append(entry)

    kandidat_utuh.sort(
        key=lambda x: (x["fifo_key"], x["qc_prio"], x["akses_rank"], x["kolom"], x["baris"], x["pallet_ke"], x["lot"])
    )
    kandidat_pecahan.sort(
        key=lambda x: (x["fifo_key"], x["qc_prio"], x["akses_rank"], x["kolom"], x["baris"], x["pallet_ke"], x["lot"])
    )

    terpenuhi_utuh = 0
    terpenuhi_pecahan = 0
    rekap_pengganti = {}

    def _catat_pengganti(k_id, b_id, lot_id, qc_st, add_p=0, add_d=0):
        key_g = (k_id, b_id, lot_id, qc_st)
        if key_g not in rekap_pengganti:
            rekap_pengganti[key_g] = {"Pallet": 0, "Dus": 0}
        rekap_pengganti[key_g]["Pallet"] += add_p
        rekap_pengganti[key_g]["Dus"] += add_d

    for cand in kandidat_utuh:
        if terpenuhi_utuh >= butuh_utuh:
            break
        k_c = cand["kolom"]
        slot_target = kolom_map[k_c][cand["orig_idx"]]
        slot_target["Jadwal Kirim"] = jk_target
        slot_target["Target Penerima"] = tp_target
        kolom_berubah.add(k_c)
        terpenuhi_utuh += 1
        _catat_pengganti(k_c, cand["baris"], cand["lot"], cand["qc_status"], add_p=1)

    if butuh_pecahan > 0:
        sisa_butuh_pec = butuh_pecahan
        pec_splits_to_insert = []

        for cand in kandidat_pecahan:
            if sisa_butuh_pec <= 0:
                break
            k_c = cand["kolom"]
            slot_target = kolom_map[k_c][cand["orig_idx"]]
            qty_slot = cand["qty_pec"]
            if qty_slot <= 0:
                continue

            if qty_slot <= sisa_butuh_pec:
                slot_target["Jadwal Kirim"] = jk_target
                slot_target["Target Penerima"] = tp_target
                kolom_berubah.add(k_c)
                terpenuhi_pecahan += qty_slot
                sisa_butuh_pec -= qty_slot
                _catat_pengganti(k_c, cand["baris"], cand["lot"], cand["qc_status"], add_d=qty_slot)
            else:
                sisa_slot = qty_slot - sisa_butuh_pec
                cat_slot_awal = clean_str(slot_target.get("Catatan"))
                komp_c = parse_tag_campur_2_lot(cat_slot_awal)

                slot_target["Keterangan"] = f"Pecahan: {sisa_butuh_pec} {satuan_str}"
                slot_target["Jadwal Kirim"] = jk_target
                slot_target["Target Penerima"] = tp_target

                slot_sisa_bebas = slot_target.copy()
                slot_sisa_bebas.pop("id", None)
                slot_sisa_bebas["Keterangan"] = f"Pecahan: {sisa_slot} {satuan_str}"
                slot_sisa_bebas["Jadwal Kirim"] = ""
                slot_sisa_bebas["Target Penerima"] = ""

                lot_pengganti_dicatat = cand["lot"]
                if len(komp_c) >= 2:
                    (l1, q1), (l2, q2) = komp_c[0], komp_c[1]
                    a1 = min(q1, sisa_butuh_pec)
                    a2 = min(q2, max(0, sisa_butuh_pec - a1))
                    cat_dasar_c = strip_tag_campur_2_lot(cat_slot_awal)
                    if a1 > 0 and a2 > 0:
                        lot_pengganti_dicatat = f"{l1} + {l2}"
                        tag_a = format_tag_campur_2_lot(l1, a1, l2, a2)
                        slot_target["Lot Number"] = lot_pengganti_dicatat
                        slot_target["Catatan"] = f"{tag_a} | {cat_dasar_c}".strip(" |") if cat_dasar_c else tag_a
                    else:
                        lot_pengganti_dicatat = l1 if a1 > 0 else l2
                        slot_target["Lot Number"] = lot_pengganti_dicatat
                        slot_target["Catatan"] = cat_dasar_c

                    res_sisa_c = potong_stok_palet_campur(
                        lot_str=cand["lot"],
                        catatan_str=cat_slot_awal,
                        qty_ambil=sisa_butuh_pec,
                        satuan=satuan_str,
                    )
                    slot_sisa_bebas["Lot Number"] = res_sisa_c["lot_number"]
                    slot_sisa_bebas["Catatan"] = res_sisa_c["catatan"]

                pec_splits_to_insert.append((k_c, cand["baris"], cand["orig_idx"], slot_sisa_bebas))
                kolom_berubah.add(k_c)
                terpenuhi_pecahan += sisa_butuh_pec
                _catat_pengganti(k_c, cand["baris"], lot_pengganti_dicatat, cand["qc_status"], add_d=sisa_butuh_pec)
                sisa_butuh_pec = 0

        if pec_splits_to_insert:
            by_col_insert = {}
            for k_c, b_c, idx_c, new_s in pec_splits_to_insert:
                by_col_insert.setdefault(k_c, []).append((idx_c, new_s))

            for k_c, ins_list in by_col_insert.items():
                for idx_c, new_s in sorted(ins_list, key=lambda x: x[0], reverse=True):
                    kolom_map[k_c].insert(idx_c + 1, new_s)

                by_b = {}
                for s in kolom_map[k_c]:
                    by_b.setdefault(_safe_int_val(s.get("Baris"), 0), []).append(s)
                rebuilt = []
                for b_id in sorted(by_b.keys()):
                    b_sorted = sorted(by_b[b_id], key=lambda x: _safe_int_val(x.get("Pallet Ke"), 0))
                    for i_p, item_s in enumerate(b_sorted, 1):
                        item_s["Pallet Ke"] = float(i_p)
                    rebuilt.extend(b_sorted)
                kolom_map[k_c] = rebuilt

    if persist_changes:
        simpan_perubahan_kolom([
            (k_upd, [d for d in semua_data if clean_str(d.get("Kolom")).upper() == k_upd], kolom_map[k_upd])
            for k_upd in sorted(kolom_berubah)
        ])
        if kolom_berubah:
            get_all_racking_data.clear()

    updated_data = []
    for k_all, slots_all in kolom_map.items():
        updated_data.extend(slots_all)

    pengganti_list = []
    for (k_g, b_g, lot_g, qc_g), qty_g in sorted(
        rekap_pengganti.items(), key=lambda x: (parse_fifo_key(x[0][2]), x[0][0], x[0][1])
    ):
        pengganti_list.append(
            {
                "Kolom": k_g,
                "Baris": b_g,
                "Lokasi": f"{k_g}-{b_g}",
                "Lot Number": lot_g,
                "Pallet": qty_g["Pallet"],
                "Dus": qty_g["Dus"],
                "Satuan": satuan_str,
                "QC_Status": qc_g,
            }
        )

    return {
        "butuh_utuh": butuh_utuh,
        "butuh_pecahan": butuh_pecahan,
        "terpenuhi_utuh": terpenuhi_utuh,
        "terpenuhi_pecahan": terpenuhi_pecahan,
        "kurang_utuh": max(0, butuh_utuh - terpenuhi_utuh),
        "kurang_pecahan": max(0, butuh_pecahan - terpenuhi_pecahan),
        "alasan_skip": alasan_clean,
        "pengganti_list": pengganti_list,
        "kolom_terdampak": sorted(list(kolom_berubah)),
        "updated_data": updated_data,
    }


def sinkronkan_auto_substitusi_jadwal(jadwal_kirim, target_penerima, qc_map=None) -> list:
    jk_target = clean_str(jadwal_kirim)
    tp_target = clean_str(target_penerima)
    qc_map = qc_map if qc_map is not None else (get_qc_approval_map() or {})
    semua_data = get_all_racking_data() or []

    skip_pairs = {}
    for d in semua_data:
        if clean_str(d.get("Kolom")).upper() == "S":
            continue
        if clean_str(d.get("Jadwal Kirim")) == jk_target and clean_str(d.get("Target Penerima")) == tp_target:
            pn = clean_str(d.get("Part Number")).upper()
            lot = clean_str(d.get("Lot Number"))
            raw_qc = clean_str(d.get("Approval QC"))
            info_qc = get_status_qc_lot(qc_map, pn, lot, raw_qc)
            if info_qc.get("status") == "SKIPPED":
                skip_pairs[(pn, lot)] = info_qc.get("catatan", "")

    hasil_all = []
    ada_perubahan_db = False
    working_data = [d.copy() for d in semua_data]

    for (pn_s, lot_s), alasan_s in sorted(skip_pairs.items()):
        res_sub = auto_substitusi_fifo_skip(
            jk_target,
            tp_target,
            pn_s,
            lot_s,
            alasan_skip=alasan_s,
            qc_map=qc_map,
            semua_data_override=working_data,
            persist_changes=True,
        )
        if res_sub["butuh_utuh"] > 0 or res_sub["butuh_pecahan"] > 0:
            if res_sub["kolom_terdampak"]:
                ada_perubahan_db = True
                working_data = res_sub["updated_data"]
            res_sub.pop("updated_data", None)
            res_sub["part_num"] = pn_s
            res_sub["lot_skip"] = lot_s
            hasil_all.append(res_sub)

    if ada_perubahan_db:
        get_all_racking_data.clear()

    return hasil_all
