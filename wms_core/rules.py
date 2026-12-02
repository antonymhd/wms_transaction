from .config import PART_KHUSUS_TOP_TIER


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


def hitung_zone_penalty(kolom, baris_int: int, target_item, part_num) -> int:
    if not is_rak_ada_secara_fisik(kolom, baris_int):
        return 999

    k = str(kolom).strip().upper()
    p = str(part_num).strip().upper()
    nama_upper = str(target_item).strip().upper()

    if p in PART_KHUSUS_TOP_TIER:
        if k == "F" and 5 <= baris_int <= 16:
            return 0
        if k == "E" and 1 <= baris_int <= 4:
            return 1
        if k == "G" and 17 <= baris_int <= 28:
            return 2
        return 99

    in_jdo_zone = is_zona_jdo(k, baris_int)
    if nama_upper.startswith("PREFORM"):
        if not in_jdo_zone and 1 <= baris_int <= 16:
            return 0
        return 1 if (not in_jdo_zone and 17 <= baris_int <= 28) else 2

    if nama_upper.startswith("CUP"):
        if not in_jdo_zone and 17 <= baris_int <= 28:
            return 0
        return 1 if (not in_jdo_zone and 1 <= baris_int <= 16) else 2

    return 1 if in_jdo_zone else 0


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
