# wms_core/utils.py
import html
import math
import re
import time
from datetime import datetime
import pandas as pd
import requests
import streamlit as st

from .config import WIB_TZ

_NULL_STRINGS = {"nan", "none", "<na>", "null", "nat"}


# ==========================================================
# 1. WAKTU, SANITASI & PARSER TANGGAL
# ==========================================================
def get_waktu_jkt() -> datetime:
    return datetime.now(WIB_TZ)


def _parse_dt_wib(dt_val):
    if not dt_val:
        return None
    if isinstance(dt_val, datetime):
        return dt_val.astimezone(WIB_TZ) if dt_val.tzinfo else dt_val.replace(tzinfo=WIB_TZ)
    s = str(dt_val).strip()
    if not s or s.lower() in _NULL_STRINGS:
        return None
    try:
        dt_parsed = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt_parsed.astimezone(WIB_TZ) if dt_parsed.tzinfo else dt_parsed.replace(tzinfo=WIB_TZ)
    except Exception:
        pass
    try:
        return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=WIB_TZ)
    except Exception:
        return None


def clean_str(val) -> str:
    if val is None or isinstance(val, bool):
        return ""
    if isinstance(val, float) and (pd.isna(val) or not math.isfinite(val)):
        return ""
    s = str(val).strip()
    if s.lower() in _NULL_STRINGS:
        return ""
    if "|" in s:
        parts = [p.strip() for p in s.split("|") if p.strip() and p.strip().lower() not in _NULL_STRINGS]
        return " | ".join(parts)
    return s


def escape_html(text) -> str:
    return html.escape(str(text or ""), quote=False)


def _safe_int_val(val, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return int(default)
    num = pd.to_numeric(val, errors="coerce")
    if pd.isna(num):
        return int(default)
    f_val = float(num)
    if not math.isfinite(f_val):
        return int(default)
    return int(round(f_val))


def format_compact_number(num) -> str:
    val = float(_safe_int_val(num, 0))
    if val >= 1_000_000:
        return f"{val / 1_000_000:.1f}M".replace(".0M", "M")
    if val >= 1_000:
        return f"{val / 1_000:.1f}k".replace(".0k", "k")
    return str(int(round(val)))


# ==========================================================
# 2. PARSER KETERANGAN SLOT, LOT FIFO & TANGGAL KIRIM
# ==========================================================
def parse_keterangan(ket_str) -> tuple[int, int]:
    ket_lower = clean_str(ket_str).lower()
    m_pec = re.search(r"pecahan:\s*(\d+)", ket_lower)
    m_ec = re.search(r"eceran:\s*(\d+)", ket_lower)
    return (int(m_pec.group(1)) if m_pec else 0, int(m_ec.group(1)) if m_ec else 0)


def parse_keterangan_stok(row_ket) -> tuple[int, int, int]:
    """Mengembalikan (palet_utuh, pecahan_dus_sak, eceran_pcs) untuk 1 baris slot."""
    ket_str = clean_str(row_ket).lower()
    if not ket_str or ket_str in {"-", "utuh", "full"}:
        return 1, 0, 0
    if not any(k in ket_str for k in ("pecahan", "eceran", "dus", "sak", "sac", "box", "pcs")):
        return 1, 0, 0
    pec, ec = parse_keterangan(ket_str)
    return 0, pec, ec


def format_keterangan(pecahan: int, eceran: int = 0, satuan: str = "qty") -> str:
    parts = []
    if _safe_int_val(pecahan) > 0:
        parts.append(f"Pecahan: {_safe_int_val(pecahan)} {satuan}")
    if _safe_int_val(eceran) > 0:
        parts.append(f"Eceran: {_safe_int_val(eceran)} pcs")
    return " | ".join(parts) if parts else "Utuh"


def _is_valid_ddmmyy(dd: str, mm: str, yy: str) -> bool:
    try:
        datetime(2000 + int(yy), int(mm), int(dd))
        return True
    except ValueError:
        return False


def parse_fifo_key(lot_str) -> str:
    s = clean_str(lot_str)
    m_shift = re.search(r"([123])(\d{2})(\d{2})(\d{2})$", s)
    if m_shift:
        sh, dd, mm, yy = m_shift.groups()
        if _is_valid_ddmmyy(dd, mm, yy):
            return f"{yy}{mm}{dd}{sh}"
    m_date = re.search(r"(\d{2})(\d{2})(\d{2})$", s)
    if m_date:
        dd, mm, yy = m_date.groups()
        if _is_valid_ddmmyy(dd, mm, yy):
            return f"{yy}{mm}{dd}0"
    return "9999999"


def parse_lifo_rank(lot_str) -> int:
    s = clean_str(lot_str)
    m_shift = re.search(r"([123])(\d{2})(\d{2})(\d{2})$", s)
    if m_shift:
        sh, dd, mm, yy = m_shift.groups()
        if _is_valid_ddmmyy(dd, mm, yy):
            return int(f"{yy}{mm}{dd}{sh}")
    m_date = re.search(r"(\d{2})(\d{2})(\d{2})$", s)
    if m_date:
        dd, mm, yy = m_date.groups()
        if _is_valid_ddmmyy(dd, mm, yy):
            return int(f"{yy}{mm}{dd}0")
    return 0


def parse_tgl_kirim_sort(tgl_str) -> datetime:
    s = clean_str(tgl_str)
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt)
        except Exception:
            continue
    return datetime(2099, 12, 31)


# ==========================================================
# 3. PARSER POOL PENERIMA & DETAIL STATUS QC
# ==========================================================
def parse_pool_recipients(target_penerima: str) -> list:
    tp = clean_str(target_penerima)
    if not tp.upper().startswith("POOL:"):
        return []
    isi = tp[5:].strip()
    parts = [p.strip() for p in isi.split("|") if p.strip()]
    hasil = []
    for p in parts:
        nama_bersih = re.sub(r"\s*\([^)]*\)\s*$", "", p).strip()
        if nama_bersih and nama_bersih not in hasil:
            hasil.append(nama_bersih)
    return hasil


def parse_qc_detail_label(raw_qc_str: str) -> dict:
    raw = clean_str(raw_qc_str)
    up = raw.upper()
    if up.startswith("APPROVED"):
        status = "APPROVED"
    elif up.startswith("SKIPPED"):
        status = "SKIPPED"
    else:
        status = "PENDING"

    detail = raw.split(" - ", 1)[1].strip() if " - " in raw else ""
    peruntukan = ""
    catatan = detail

    if detail.startswith("Untuk:"):
        if " | " in detail:
            p_part, c_part = detail.split(" | ", 1)
            peruntukan = p_part.replace("Untuk:", "", 1).strip()
            catatan = c_part.strip()
        else:
            peruntukan = detail.replace("Untuk:", "", 1).strip()
            catatan = ""

    return {
        "status": status,
        "peruntukan": peruntukan,
        "catatan": catatan,
        "raw": raw,
    }


# ==========================================================
# 4. KLASIFIKASI PRODUK & KONVERSI MASTER PCS <-> PALET
# ==========================================================
def get_satuan_kemasan(part_num) -> str:
    p = clean_str(part_num).upper()
    if p.endswith("C"):
        return "Sak"
    if p.endswith("A"):
        return "Nictainer"
    return "Dus"


def ekstrak_gramasi(nama_produk) -> str:
    match = re.search(r"(\d+[.,]\d+)\s*(?:gr|GR)", clean_str(nama_produk), re.IGNORECASE)
    if match:
        return f"{float(match.group(1).replace(',', '.')):.2f} gr"
    return "Lainnya"


def set_kategori(nama) -> str:
    nama_str = clean_str(nama).upper()
    for prefix in ("PREFORM", "CUP NATURAL", "CUP PRINTING", "CUP COLOR", "CAP"):
        if nama_str.startswith(prefix):
            return prefix
    return "LAINNYA"


def format_nama_warna_bold(nama_barang) -> str:
    s = clean_str(nama_barang)
    parts = s.rsplit(",", 1)
    if len(parts) == 2 and parts[1].strip():
        return f"{parts[0]}, **{parts[1].strip()}**"
    return s


def get_master_konversi(df_master: pd.DataFrame, part_num: str) -> tuple[int, int]:
    pn = clean_str(part_num).upper()
    if df_master is None or df_master.empty or "Part Number" not in df_master.columns:
        return 0, 0

    sub = df_master[df_master["Part Number"].astype(str).str.strip().str.upper() == pn]
    if sub.empty:
        return 0, 0

    m_row = sub.iloc[0]
    isi_pallet = _safe_int_val(m_row.get("Total_Pcs_Pallet", m_row.get("Isi 1 Pallet (pcs)", 0)), 0)
    if pn.endswith("C"):
        pcs_per_satuan = _safe_int_val(m_row.get("Pcs_Per_Sac", m_row.get("Sac / Pallet", 0)), 0)
    else:
        pcs_per_satuan = _safe_int_val(m_row.get("Pcs_Per_Box", m_row.get("Box / Pallet", 0)), 0)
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
    for d in (records_list or []):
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
# 5. NOTIFIKASI TELEGRAM (MULTI CHAT & FORUM THREAD)
# ==========================================================
def kirim_notif_telegram(pesan_html: str) -> bool:
    try:
        tele_cfg = st.secrets.get("telegram")
        if not tele_cfg:
            st.toast("⚠️ Secrets [telegram] belum dikonfigurasi pada aplikasi ini.", icon="⚠️")
            return False

        token = str(tele_cfg.get("bot_token", "")).strip()
        raw_chat_ids = tele_cfg.get("chat_id", "")
        if isinstance(raw_chat_ids, (list, tuple)):
            daftar_id = [str(cid).strip() for cid in raw_chat_ids if str(cid).strip()]
        else:
            daftar_id = [cid.strip() for cid in str(raw_chat_ids).split(",") if cid.strip()]

        if not token or not daftar_id:
            st.toast("⚠️ bot_token / chat_id Telegram kosong di Secrets.", icon="⚠️")
            return False

        thread_id = str(tele_cfg.get("message_thread_id", "")).strip()
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        sukses_semua = True

        for cid in daftar_id:
            payload = {"chat_id": cid, "text": pesan_html, "parse_mode": "HTML"}
            if thread_id.isdigit():
                payload["message_thread_id"] = int(thread_id)

            terkirim = False
            for attempt in range(2):
                try:
                    resp = requests.post(url, json=payload, timeout=8)
                    if resp.ok:
                        terkirim = True
                        break
                    if resp.status_code in {429, 500, 502, 503, 504} and attempt == 0:
                        time.sleep(1.0)
                        continue
                    st.toast(f"⚠️ Telegram gagal ({resp.status_code}) [ID: {cid}]: {resp.text[:90]}", icon="⚠️")
                    break
                except requests.RequestException:
                    if attempt == 0:
                        time.sleep(0.8)
                        continue
                    break

            if not terkirim:
                sukses_semua = False

        return sukses_semua
    except Exception as e:
        st.toast(f"⚠️ Gagal kirim Telegram: {e}", icon="⚠️")
        return False
