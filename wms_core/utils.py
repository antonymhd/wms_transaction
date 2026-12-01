import html
import re
from datetime import datetime
import pandas as pd
import requests
import streamlit as st

from .config import WIB_TZ


def get_waktu_jkt() -> datetime:
    return datetime.now(WIB_TZ)


def _parse_dt_wib(dt_val):
    if not dt_val:
        return None
    if isinstance(dt_val, datetime):
        return dt_val.astimezone(WIB_TZ) if dt_val.tzinfo else dt_val.replace(tzinfo=WIB_TZ)
    s = str(dt_val).strip()
    if not s:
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
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    s = str(val).strip()
    if s.lower() in {"nan", "none", "<na>", "null"}:
        return ""
    s = re.sub(r"(\s*\|\s*nan\b|\bnan\s*\|\s*)", "", s, flags=re.IGNORECASE)
    return s.strip(" |").strip()


def escape_html(text) -> str:
    return html.escape(str(text), quote=False)


def _safe_int_val(val, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return int(default)
    num = pd.to_numeric(val, errors="coerce")
    return int(default) if pd.isna(num) else int(round(float(num)))


def parse_keterangan(ket_str):
    ket_str = str(ket_str).lower()
    m_pec = re.search(r"pecahan:\s*(\d+)", ket_str)
    m_ec = re.search(r"eceran:\s*(\d+)", ket_str)
    return (int(m_pec.group(1)) if m_pec else 0, int(m_ec.group(1)) if m_ec else 0)


def parse_fifo_key(lot_str) -> str:
    s = str(lot_str).strip()
    m_shift = re.search(r"([123])(\d{2})(\d{2})(\d{2})$", s)
    if m_shift:
        sh, dd, mm, yy = m_shift.groups()
        return f"{yy}{mm}{dd}{sh}"
    m_date = re.search(r"(\d{2})(\d{2})(\d{2})$", s)
    if m_date:
        dd, mm, yy = m_date.groups()
        return f"{yy}{mm}{dd}0"
    return "9999999"


def parse_lifo_rank(lot_str) -> int:
    s = str(lot_str).strip()
    m_shift = re.search(r"([123])(\d{2})(\d{2})(\d{2})$", s)
    if m_shift:
        sh, dd, mm, yy = m_shift.groups()
        return int(f"{yy}{mm}{dd}{sh}")
    m_date = re.search(r"(\d{2})(\d{2})(\d{2})$", s)
    if m_date:
        dd, mm, yy = m_date.groups()
        return int(f"{yy}{mm}{dd}0")
    return 0


def parse_tgl_kirim_sort(tgl_str) -> datetime:
    try:
        return datetime.strptime(clean_str(tgl_str), "%d-%m-%Y")
    except Exception:
        return datetime(2099, 12, 31)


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


def get_satuan_kemasan(part_num) -> str:
    p = str(part_num).strip().upper()
    if p.endswith("C"):
        return "Sak"
    if p.endswith("A"):
        return "Nictainer"
    return "Dus"


def ekstrak_gramasi(nama_produk) -> str:
    match = re.search(r"(\d+[.,]\d+)\s*(?:gr|GR)", str(nama_produk), re.IGNORECASE)
    if match:
        return f"{float(match.group(1).replace(',', '.')):.2f} gr"
    return "Lainnya"


def set_kategori(nama) -> str:
    nama_str = str(nama).strip().upper()
    for prefix in ("PREFORM", "CUP NATURAL", "CUP PRINTING", "CUP COLOR", "CAP"):
        if nama_str.startswith(prefix):
            return prefix
    return "LAINNYA"


def format_nama_warna_bold(nama_barang) -> str:
    parts = str(nama_barang).rsplit(",", 1)
    if len(parts) == 2:
        return f"{parts[0]}, **{parts[1].strip()}**"
    return str(nama_barang)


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
            resp = requests.post(url, json=payload, timeout=8)
            if not resp.ok:
                sukses_semua = False
                st.toast(f"⚠️ Telegram gagal ({resp.status_code}) [ID: {cid}]: {resp.text[:90]}", icon="⚠️")
        return sukses_semua
    except Exception as e:
        st.toast(f"⚠️ Gagal kirim Telegram: {e}", icon="⚠️")
        return False
