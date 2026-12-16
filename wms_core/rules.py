import copy
import re

from .config import PART_KHUSUS_TOP_TIER

import aturan_kemasan as _ak

TAG_BAYANGAN = "[BAYANGAN - OVERCAPACITY]"


def get_kolom_valid_baris(baris_int: int) -> list:
    if 1 <= baris_int <= 4:
        return ["A", "B", "C", "D", "E"]
    if 5 <= baris_int <= 16:
        return ["A", "B", "C", "D", "E", "F"]
    if 17 <= baris_int <= 28:
        return ["A", "B", "C", "D", "E", "F", "G"]
    return []


def is_rak_ada_secara_fisik(kolom, baris_int: int) -> bool:
    k = str(kolom).strip().upper()
    return k in get_kolom_valid_baris(baris_int)


def is_zona_jdo(kolom, baris_int: int) -> bool:
    k = str(kolom).strip().upper()
    return (
        (k == "E" and 1 <= baris_int <= 4)
        or (k == "F" and 5 <= baris_int <= 16)
        or (k == "G" and 17 <= baris_int <= 28)
    )


def is_rak_valid_untuk_produk(kolom, baris_int: int, part_num) -> bool:
    if not is_rak_ada_secara_fisik(kolom, baris_int):
        return False
    p = str(part_num).strip().upper()
    if p in PART_KHUSUS_TOP_TIER:
        return is_zona_jdo(kolom, baris_int)
    return True


TINGKAT_BAWAH = ("A", "B", "C", "D")


def jenis_zona_produk(target_item, part_num) -> str:
    """JDO / PREFORM / CUP / LAIN. JDO ditentukan dari daftar Part Number khusus; sisanya dari nama barang."""
    p = str(part_num).strip().upper()
    if p in PART_KHUSUS_TOP_TIER:
        return "JDO"
    nama_upper = str(target_item).strip().upper()
    if nama_upper.startswith("PREFORM"):
        return "PREFORM"
    if nama_upper.startswith("CUP"):
        return "CUP"
    return "LAIN"


def hitung_zone_penalty(kolom, baris_int: int, target_item, part_num) -> int:
    """
    ATURAN ZONA (makin kecil makin diutamakan). Prinsip: barang BERAT di BAWAH, barang RINGAN di ATAS.
      PREFORM (berat)  : 0 = A-D baris 1-16 | 1 = A-D baris 17-28 | 2 = tingkat atas non-JDO (peringatan)
                         | 99 = tingkat teratas (zona JDO) -> tidak direkomendasikan
      CUP (ringan)     : 0 = tingkat atas non-JDO (E/F) | 1 = A-D baris 17-28 | 2 = A-D baris 1-16
                         | 3 = tingkat teratas (zona JDO), paling akhir karena JDO tidak punya tempat lain
      JDO              : hanya tingkat teratas (F5-16, lalu E1-4, lalu G17-28)
    Pengecualian (diatur di algoritma): lorong Sambung Shift, dan lorong Cup A-D baris 17-28
    yang ujungnya Cup sejenis, diperlakukan sebagai zona 0.
    """
    if not is_rak_ada_secara_fisik(kolom, baris_int):
        return 999

    k = str(kolom).strip().upper()
    jenis = jenis_zona_produk(target_item, part_num)

    if jenis == "JDO":
        if k == "F" and 5 <= baris_int <= 16:
            return 0
        if k == "E" and 1 <= baris_int <= 4:
            return 1
        if k == "G" and 17 <= baris_int <= 28:
            return 2
        return 99

    di_jdo = is_zona_jdo(k, baris_int)
    di_bawah = k in TINGKAT_BAWAH

    if jenis == "PREFORM":
        if di_jdo:
            return 99
        if di_bawah:
            return 0 if baris_int <= 16 else 1
        return 2

    if jenis == "CUP":
        if di_jdo:
            return 3
        if not di_bawah:
            return 0
        return 1 if baris_int >= 17 else 2

    return 1 if di_jdo else 0


def kunci_posisi_tingkat(kolom, baris_int: int, target_item, part_num) -> tuple:
    """
    Urutan pengisian di dalam zona yang sama -> (kunci_tingkat, baris).
    Preform & lainnya mengisi dari BAWAH ke atas (A, B, C, D).
    Cup yang turun ke tingkat A-D mengisi dari ATAS ke bawah (D, C, B, A),
    sehingga tingkat paling bawah tetap tersedia untuk Preform.
    """
    k = str(kolom).strip().upper()
    kunci = ord(k[0]) if k else 0
    if jenis_zona_produk(target_item, part_num) == "CUP" and k in TINGKAT_BAWAH:
        kunci = -kunci
    return (kunci, int(baris_int))


def hitung_blok_ujung(pallets_sorted: list, target_item_clean: str, sisi_masuk: str) -> int:
    seq = pallets_sorted if sisi_masuk == "DEPAN" else list(reversed(pallets_sorted))
    count = 0
    for p in seq:
        if str(p.get("Nama Produk", "")).strip() == target_item_clean:
            count += 1
        else:
            break
    return count


def _kapasitas_baris(baris_int: int):
    return (31, 32) if baris_int <= 16 else (44, 46)


def get_max_slot(kolom_id: str, baris_num: int, records_baris: list, extra_part: str = "") -> int:
    """Menghitung kapasitas maksimal fisik 1 lorong (1A - 28G)."""
    kol = str(kolom_id).strip().upper()
    if kol == "S":
        return 999

    b_int = int(float(baris_num or 0))
    max_sac, max_dus = _kapasitas_baris(b_int)

    valid_parts = [
        str(d.get("Part Number", "")).strip().upper()
        for d in (records_baris or [])
        if str(d.get("Part Number", "")).strip() != ""
    ]
    if str(extra_part).strip():
        valid_parts.append(str(extra_part).strip().upper())

    is_all_box = bool(valid_parts) and all(_ak.is_kapasitas_dus(pn) for pn in valid_parts)
    return max_dus if is_all_box else max_sac


def has_tag_bayangan(catatan_str: str) -> bool:
    """Mengecek apakah string catatan memiliki penanda palet bayangan."""
    return "BAYANGAN - OVERCAPACITY" in str(catatan_str or "").upper()


def update_bayangan_baris(records_baris: list, kolom_id: str, baris_num: int) -> list:
    """
    Menyusun ulang Pallet Ke (1..N) dan menyematkan/mencabut tag [BAYANGAN - OVERCAPACITY]
    secara otomatis saat mutasi masuk maupun keluar.
    """
    kol = str(kolom_id).strip().upper()
    b_int = int(float(baris_num or 0))
    max_slot = get_max_slot(kol, b_int, records_baris)
    result = []

    for idx, orig_item in enumerate(records_baris, start=1):
        item = copy.deepcopy(orig_item)
        item["Pallet Ke"] = float(idx)

        cat_lama = str(item.get("Catatan", "") or "").strip()
        cat_bersih = cat_lama.replace(TAG_BAYANGAN, "")
        cat_bersih = re.sub(r"\s*\|\s*", " | ", cat_bersih).strip(" |")

        if kol != "S" and idx > max_slot:
            item["Catatan"] = f"{TAG_BAYANGAN} | {cat_bersih}".strip(" |")
        else:
            item["Catatan"] = cat_bersih

        result.append(item)

    return result


def get_daftar_lorong_overcapacity(all_rak_records: list) -> list:
    """
    Memindai seluruh rak (1A - 28G) yang memiliki slot [BAYANGAN - OVERCAPACITY]
    sebagai sinyal audit outbound yang belum terinput di LTOut / LTOut2.
    """
    flagged = {}
    for d in (all_rak_records or []):
        kol = str(d.get("Kolom", "")).strip().upper()
        if kol == "S" or not has_tag_bayangan(d.get("Catatan", "")):
            continue

        bar = int(float(d.get("Baris", 0) or 0))
        if not is_rak_ada_secara_fisik(kol, bar):
            continue

        lok = f"{kol}-{bar}"
        pn = str(d.get("Part Number", "")).strip().upper()
        nama = str(d.get("Nama Produk", "")).strip()
        lot = str(d.get("Lot Number", "")).strip()

        if lok not in flagged:
            flagged[lok] = {
                "Lokasi": lok,
                "Kolom": kol,
                "Baris": bar,
                "Jumlah_Palet_Bayangan": 0,
                "Part_Number": pn,
                "Nama_Produk": nama,
                "Lot_List": [],
            }
        flagged[lok]["Jumlah_Palet_Bayangan"] += 1
        if lot and lot not in flagged[lok]["Lot_List"]:
            flagged[lok]["Lot_List"].append(lot)

    return sorted(flagged.values(), key=lambda x: (x["Baris"], x["Kolom"]))
