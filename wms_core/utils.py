# wms_core/utils.py
import copy
import html
import json
import math
import re
import urllib.request
from datetime import datetime, timezone
import pandas as pd
import streamlit as st

from .config import WIB_TZ

KAPASITAS_BOX_AREA_1 = 32      # Suffix D / G, Baris 1-16
KAPASITAS_BOX_AREA_2 = 46      # Suffix D / G, Baris 17-28
KAPASITAS_NON_BOX_AREA_1 = 31  # Suffix C / lainnya, Baris 1-16
KAPASITAS_NON_BOX_AREA_2 = 44  # Suffix C / lainnya, Baris 17-28
KAPASITAS_STAGING = 999        # Kolom S


# ==========================================================
# 1. WAKTU, SANITASI DASAR & PARSER TANGGAL
# ==========================================================
def get_waktu_jkt() -> datetime:
    return datetime.now(timezone.utc).astimezone(WIB_TZ)


def clean_str(val) -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    s = str(val).strip()
    if s.lower() in {"nan", "none", "<na>", "null"}:
        return ""
    return re.sub(r'(\s*\|\s*nan\b|\bnan\s*\|\s*)', '', s, flags=re.IGNORECASE).strip()


def safe_float(val, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return float(default)
    num = pd.to_numeric(val, errors="coerce")
    return float(default) if pd.isna(num) else float(num)


def safe_int(val, default: int = 0) -> int:
    return int(round(safe_float(val, float(default))))


# Alias yang dipanggil oleh db_store.py & modul transaksi lama
_safe_int_val = safe_int


def _parse_dt_wib(dt_str) -> datetime | None:
    s = clean_str(dt_str)
    if not s:
        return None
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%d-%m-%Y %H:%M:%S",
        "%d/%m/%Y %H:%M:%S",
    ):
        try:
            return datetime.strptime(s[:19], fmt).replace(tzinfo=WIB_TZ)
        except Exception:
            continue
    try:
        dt_iso = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt_iso.astimezone(WIB_TZ) if dt_iso.tzinfo else dt_iso.replace(tzinfo=WIB_TZ)
    except Exception:
        return None


def escape_html(text) -> str:
    return html.escape(clean_str(text))


def format_compact_number(num) -> str:
    val = safe_float(num, 0.0)
    if val >= 1_000_000:
        return f"{val / 1_000_000:.1f}M".replace(".0M", "M")
    if val >= 1_000:
        return f"{val / 1_000:.1f}k".replace(".0k", "k")
    return str(int(round(val)))


def format_nama_warna_bold(nama_produk: str) -> str:
    txt = escape_html(nama_produk)
    warna_list = [
        "MERAH", "BIRU", "HIJAU", "KUNING", "COKLAT", "COKELAT", "PUTIH",
        "HITAM", "ORANGE", "UNGU", "PINK", "GOLD", "SILVER", "TOSCA",
        "MAROON", "NATURAL", "CLEAR", "RED", "BLUE", "GREEN", "YELLOW", "WHITE", "BLACK"
    ]
    pattern = r"\b(" + "|".join(warna_list) + r")\b"
    return re.sub(pattern, r"<b>\1</b>", txt, flags=re.IGNORECASE)


# ==========================================================
# 2. KLASIFIKASI PRODUK MASTER (KATEGORI & GRAMASI)
# ==========================================================
def set_kategori(nama_barang: str) -> str:
    nama_up = clean_str(nama_barang).upper()
    if "PREFORM" in nama_up:
        return "PREFORM"
    if "BOTTLE" in nama_up or "BOTOL" in nama_up:
        return "BOTTLE"
    if "CUP" in nama_up:
        if "NATURAL" in nama_up or "CLEAR" in nama_up or "TRANSPARAN" in nama_up:
            return "CUP NATURAL"
        return "CUP COLOR"
    if any(k in nama_up for k in ("CAP", "LID", "TUTUP", "CLOSURE")):
        return "CAP / LID"
    return "LAINNYA"


def ekstrak_gramasi(nama_barang: str) -> float:
    s = clean_str(nama_barang).lower().replace(",", ".")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:gr|gram|g)\b", s)
    if m:
        try:
            return float(m.group(1))
        except Exception:
            return 0.0
    return 0.0


# ==========================================================
# 3. PARSER SATUAN, KETERANGAN SLOT & LOT FIFO
# ==========================================================
def get_satuan_kemasan(part_number: str) -> str:
    pn = clean_str(part_number).upper()
    if pn.endswith(("D", "G")):
        return "Dus"
    if pn.endswith("C"):
        return "Sak"
    if pn.endswith("A"):
        return "Nictainer"
    return "Qty"


def parse_keterangan(ket_str: str) -> tuple[int, int]:
    s = clean_str(ket_str).lower()
    m_pec = re.search(r"pecahan\s*:?\s*(\d+)", s)
    m_ec = re.search(r"eceran\s*:?\s*(\d+)", s)
    pec = int(m_pec.group(1)) if m_pec else 0
    ec = int(m_ec.group(1)) if m_ec else 0

    if pec == 0 and ec == 0:
        m_unit = re.search(r"(\d+)\s*(?:dus|box|sak|sac)", s)
        if m_unit:
            pec = int(m_unit.group(1))
        m_pcs = re.search(r"(\d+)\s*pcs", s)
        if m_pcs:
            ec = int(m_pcs.group(1))
    return pec, ec


def parse_keterangan_stok(row_ket: str) -> tuple[int, int, int]:
    ket_str = clean_str(row_ket).lower()
    if not ket_str or ket_str in {"-", "utuh", "full"}:
        return 1, 0, 0
    if not any(k in ket_str for k in ("pecahan", "eceran", "dus", "sak", "sac", "box", "pcs")):
        return 1, 0, 0

    pec, ec = parse_keterangan(ket_str)
    if pec == 0 and ec == 0 and "pecahan" in ket_str:
        nums = re.findall(r"\d+", ket_str)
        if nums:
            pec = int(nums[0])
    return 0, pec, ec


def format_keterangan(pecahan: int, eceran: int = 0) -> str:
    parts = []
    if safe_int(pecahan) > 0:
        parts.append(f"Pecahan: {safe_int(pecahan)} qty")
    if safe_int(eceran) > 0:
        parts.append(f"Eceran: {safe_int(eceran)} pcs")
    return " | ".join(parts) if parts else "Utuh"


def parse_fifo_key(lot_str: str) -> str:
    s = clean_str(lot_str)
    m_sh = re.search(r"([123])(\d{2})(\d{2})(\d{2})$", s)
    if m_sh:
        sh, dd, mm, yy = m_sh.groups()
        return f"{yy}{mm}{dd}{sh}"
    m_dt = re.search(r"(\d{2})(\d{2})(\d{2})$", s)
    if m_dt:
        dd, mm, yy = m_dt.groups()
        return f"{yy}{mm}{dd}0"
    return "9999999"


parse_fifo_lot_key = parse_fifo_key


def parse_lot_date(lot_str: str) -> datetime:
    cleaned = clean_str(lot_str)
    if len(cleaned) >= 6:
        date_str = cleaned[-6:]
        shift_char = cleaned[-7] if len(cleaned) >= 7 and cleaned[-7].isdigit() else "9"
        try:
            day = int(date_str[0:2])
            month = int(date_str[2:4])
            year = int("20" + date_str[4:6])
            return datetime(year, month, day, hour=int(shift_char))
        except Exception:
            return datetime(2099, 12, 31, hour=23)
    return datetime(2099, 12, 31, hour=23)


def parse_tgl_kirim_sort(tgl_str: str) -> datetime:
    s = clean_str(tgl_str)
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt)
        except Exception:
            continue
    return datetime(2099, 12, 31)


# ==========================================================
# 4. KONVERSI MASTER PCS <-> PALET & DUS/SAK
# ==========================================================
def get_master_konversi(df_master: pd.DataFrame, part_num: str) -> tuple[int, int]:
    pn = clean_str(part_num).upper()
    if df_master is None or df_master.empty:
        return 0, 0
    col_pn = "Part Number Clean" if "Part Number Clean" in df_master.columns else "Part Number"
    if col_pn not in df_master.columns:
        return 0, 0

    sub = df_master[df_master[col_pn].astype(str).str.strip().str.upper() == pn]
    if sub.empty:
        return 0, 0

    m_row = sub.iloc[0]
    isi_pallet = safe_int(m_row.get("Total_Pcs_Pallet", m_row.get("Isi 1 Pallet (pcs)", 0)), 0)
    if pn.endswith("C"):
        pcs_per_satuan = safe_int(m_row.get("Pcs_Per_Sac", m_row.get("Sac / Pallet", 0)), 0)
    else:
        pcs_per_satuan = safe_int(m_row.get("Pcs_Per_Box", m_row.get("Box / Pallet", 0)), 0)
    return isi_pallet, pcs_per_satuan


def hitung_kebutuhan_palet_dus(kebutuhan_pcs: int, isi_pallet: int, pcs_per_satuan: int) -> dict:
    if kebutuhan_pcs <= 0 or isi_pallet <= 0:
        return {"palet_utuh": 0, "dus_sak": 0, "total_pcs_plot": 0, "selisih_pcs": 0}

    palet_utuh = kebutuhan_pcs // isi_pallet
    sisa_pcs = kebutuhan_pcs % isi_pallet

    if sisa_pcs > 0:
        if pcs_per_satuan > 0:
            dus_sak = int(math.ceil(sisa_pcs / pcs_per_satuan))
            unit_per_palet = isi_pallet // pcs_per_satuan
            if unit_per_palet > 0 and dus_sak >= unit_per_palet:
                palet_utuh += 1
                dus_sak = 0
        else:
            palet_utuh += 1
            dus_sak = 0
    else:
        dus_sak = 0

    total_pcs_plot = (palet_utuh * isi_pallet) + (dus_sak * pcs_per_satuan)
    return {
        "palet_utuh": int(palet_utuh),
        "dus_sak": int(dus_sak),
        "total_pcs_plot": int(total_pcs_plot),
        "selisih_pcs": int(total_pcs_plot - kebutuhan_pcs),
    }


def hitung_konversi_mutasi_pcs(df_master, part_num, awal_p, awal_d, awal_pcs, sisa_p, sisa_d, sisa_pcs):
    isi_pallet, pcs_per_satuan = get_master_konversi(df_master, part_num)
    if isi_pallet > 0 and pcs_per_satuan > 0:
        tot_awal = (awal_p * isi_pallet) + (awal_d * pcs_per_satuan) + awal_pcs
        tot_sisa = (sisa_p * isi_pallet) + (sisa_d * pcs_per_satuan) + sisa_pcs
        diff_pcs = tot_awal - tot_sisa
        if diff_pcs < 0:
            return None, None, None, -1
        kel_p = diff_pcs // isi_pallet
        rem = diff_pcs % isi_pallet
        kel_d = rem // pcs_per_satuan
        kel_pcs = rem % pcs_per_satuan
        return int(kel_p), int(kel_d), int(kel_pcs), int(diff_pcs)

    diff_p = int(awal_p - sisa_p)
    diff_d = int(awal_d - sisa_d)
    diff_ec = int(awal_pcs - sisa_pcs)
    if diff_p < 0 or (diff_p == 0 and diff_d < 0) or (diff_p == 0 and diff_d == 0 and diff_ec < 0):
        return None, None, None, -1
    return diff_p, diff_d, diff_ec, 0


def hitung_ringkasan_stok_lot(records_list: list, df_master: pd.DataFrame) -> dict:
    summary = {}
    for d in records_list:
        pn = clean_str(d.get("Part Number")).upper()
        if not pn:
            continue
        lot = clean_str(d.get("Lot Number")) or "-"
        nama = clean_str(d.get("Nama Produk"))
        key = (pn, lot)
        if key not in summary:
            summary[key] = {"nama": nama, "utuh": 0, "dus": 0, "pcs_ec": 0, "tot_pcs": 0}
        elif nama and not summary[key]["nama"]:
            summary[key]["nama"] = nama

        ket = clean_str(d.get("Keterangan")).lower()
        if "pecahan" in ket or "eceran" in ket:
            p_val, e_val = parse_keterangan(ket)
            summary[key]["dus"] += p_val
            summary[key]["pcs_ec"] += e_val
        else:
            summary[key]["utuh"] += 1

    for (pn, _), vals in summary.items():
        isi_p, pcs_s = get_master_konversi(df_master, pn)
        if isi_p > 0:
            vals["tot_pcs"] = (vals["utuh"] * isi_p) + (vals["dus"] * pcs_s) + vals["pcs_ec"]
        else:
            vals["tot_pcs"] = vals["pcs_ec"]
    return summary


# ==========================================================
# 5. PARSER POOL PENERIMA & DETAIL STATUS QC
# ==========================================================
def parse_pool_recipients(target_penerima: str) -> list[str]:
    tp = clean_str(target_penerima)
    if not tp:
        return []
    if tp.upper().startswith("POOL:"):
        body = tp[5:].strip()
        raw_parts = [p.strip() for p in body.split("|") if p.strip()]
        hasil = []
        for part in raw_parts:
            nama_only = re.sub(r"\s*\([^()]*\)\s*$", "", part).strip()
            if nama_only:
                hasil.append(nama_only)
        return hasil
    if "|" in tp:
        return [re.sub(r"\s*\([^()]*\)\s*$", "", p).strip() for p in tp.split("|") if p.strip()]
    return [tp]


def parse_qc_detail_label(raw_qc_str: str) -> dict:
    raw = clean_str(raw_qc_str)
    if not raw:
        return {"status": "PENDING", "peruntukan": "", "catatan": ""}

    up = raw.upper()
    if up.startswith("APPROVED"):
        status = "APPROVED"
    elif up.startswith("SKIPPED"):
        status = "SKIPPED"
    else:
        status = "PENDING"

    peruntukan = ""
    catatan_parts = []
    # Mendukung format "STATUS (...) - Untuk: X | Catatan" maupun "STATUS (...) | Untuk: X | Catatan: Y"
    body = raw.split(")", 1)[1].lstrip(" -|").strip() if ")" in raw else ""
    if body:
        segments = [seg.strip() for seg in body.split("|") if seg.strip()]
        for seg in segments:
            if seg.lower().startswith("untuk:"):
                peruntukan = seg.split(":", 1)[1].strip()
            elif seg.lower().startswith("catatan:"):
                catatan_parts.append(seg.split(":", 1)[1].strip())
            else:
                catatan_parts.append(seg)

    return {
        "status": status,
        "peruntukan": peruntukan,
        "catatan": " | ".join(catatan_parts),
    }


# ==========================================================
# 6. HELPER RECORD RACKING, KAPASITAS & BAYANGAN
# ==========================================================
def is_valid_item(d: dict) -> bool:
    return clean_str(d.get("Part Number")) != ""


def is_same_baris(d: dict, baris_num: int) -> bool:
    return safe_int(d.get("Baris"), 0) == safe_int(baris_num, 0)


def get_baris_records(data_list: list, baris_num: int, only_valid: bool = True) -> list:
    return [
        copy.deepcopy(d)
        for d in data_list
        if is_same_baris(d, baris_num) and (not only_valid or is_valid_item(d))
    ]


def is_rack_exist(kolom: str, baris: int) -> bool:
    k = clean_str(kolom).upper()
    b = safe_int(baris, 0)
    if k == "F" and b < 5:
        return False
    if k == "G" and b < 17:
        return False
    return 1 <= b <= 28


def get_max_slot(kolom_id: str, baris_num: int, records_baris: list, extra_part: str = "") -> int:
    if clean_str(kolom_id).upper() == "S":
        return KAPASITAS_STAGING
    valid_parts = [clean_str(d.get("Part Number")).upper() for d in records_baris if is_valid_item(d)]
    if clean_str(extra_part):
        valid_parts.append(clean_str(extra_part).upper())
    is_all_box = bool(valid_parts) and all(pn.endswith(("D", "G")) for pn in valid_parts)
    if is_all_box:
        return KAPASITAS_BOX_AREA_1 if baris_num <= 16 else KAPASITAS_BOX_AREA_2
    return KAPASITAS_NON_BOX_AREA_1 if baris_num <= 16 else KAPASITAS_NON_BOX_AREA_2


def update_bayangan_baris(records_baris: list, kolom_id: str, baris_num: int) -> list:
    max_slot = get_max_slot(kolom_id, baris_num, records_baris)
    result = []
    for idx, orig_item in enumerate(records_baris, start=1):
        item = copy.deepcopy(orig_item)
        item["Pallet Ke"] = float(idx)
        item["Keterangan"] = clean_str(item.get("Keterangan")) or "Utuh"
        item["Approval QC"] = clean_str(item.get("Approval QC"))
        item["Jadwal Kirim"] = clean_str(item.get("Jadwal Kirim"))
        item["Target Penerima"] = clean_str(item.get("Target Penerima"))
        cat_lama = clean_str(item.get("Catatan"))
        if idx > max_slot and "BAYANGAN" not in cat_lama.upper():
            item["Catatan"] = f"[BAYANGAN - OVERCAPACITY] {cat_lama}".strip()
        elif idx <= max_slot and "BAYANGAN" in cat_lama.upper():
            item["Catatan"] = cat_lama.replace("[BAYANGAN - OVERCAPACITY]", "").strip()
        else:
            item["Catatan"] = cat_lama
        result.append(item)
    return result


def make_g_key(lot, prod, cat, jk="", tp="") -> str:
    return f"{clean_str(lot)}_{clean_str(prod)}_{clean_str(cat)}_{clean_str(jk)}_{clean_str(tp)}"


def match_g_key(d: dict, target_key: str) -> bool:
    return (
        make_g_key(
            d.get("Lot Number"),
            d.get("Nama Produk"),
            d.get("Catatan"),
            d.get("Jadwal Kirim"),
            d.get("Target Penerima"),
        )
        == target_key
    )


# ==========================================================
# 7. NOTIFIKASI TELEGRAM
# ==========================================================
def kirim_notif_telegram(pesan: str) -> bool:
    try:
        token, chat_id = "", ""
        if "telegram" in st.secrets:
            token = str(st.secrets["telegram"].get("bot_token", "")).strip()
            chat_id = str(st.secrets["telegram"].get("chat_id", "")).strip()
        else:
            token = str(st.secrets.get("TELEGRAM_BOT_TOKEN", "")).strip()
            chat_id = str(st.secrets.get("TELEGRAM_CHAT_ID", "")).strip()

        if not token or not chat_id:
            return False

        url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = json.dumps({
            "chat_id": chat_id,
            "text": pesan,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }).encode("utf-8")

        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=6):
            return True
    except Exception:
        return False
