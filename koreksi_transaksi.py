"""
Alat bantu UNDO & REVERSAL untuk app.py (Admin) dan rx_2d.py.

1. UNDO per lorong: yang dipulihkan hanya lorong yang diubah aksi itu, dan hanya bila lorong tersebut belum
   diubah transaksi lain sejak aksi disimpan. Lorong lain di kolom yang sama tidak disentuh.
2. Log transaksi yang di-UNDO diubah menjadi arus KOREKSI dengan tanda `[DIBATALKAN UNDO]`
   (jejak audit tetap ada; tidak lagi terbaca sebagai pengiriman / tidak bisa di-reversal).
3. Log yang sudah di-reversal diberi tanda `[SUDAH DIREVERSAL]` agar tidak bisa di-reversal dua kali.
4. Reversal outbound jadwal (LTOut2) ikut mengurangi realisasi jadwal pengiriman.

Modul ini tidak memakai Streamlit: semua fungsi menerima client Supabase & nama tabel.
"""
import copy
import re
from datetime import datetime, timezone

TAG_UNDO = "[DIBATALKAN UNDO]"
TAG_DIREVERSAL = "[SUDAH DIREVERSAL]"
ARUS_BISA_DIBATALKAN = ("MASUK", "KELUAR", "PINDAH")
POLA_LORONG = re.compile(r"\b([A-GS])-(\d{1,2})\b")
POLA_JADWAL_LOG = re.compile(r"Jadwal\s+([^|]+?)\s*(?:\||$)")
POLA_REVERSAL_ASAL = re.compile(r"Membalikkan transaksi \[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]")

KOLOM_SIDIK = (
    "Pallet Ke", "Part Number", "Lot Number", "Nama Produk", "Keterangan", "Catatan",
    "Approval QC", "Jadwal Kirim", "Target Penerima", "Status",
)


def _s(v) -> str:
    if v is None:
        return ""
    t = str(v).strip()
    return "" if t.lower() in ("nan", "none", "<na>") else t


def _i(v, default=0) -> int:
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return default


# ----------------------------------------------------------
# UNDO PER LORONG
# ----------------------------------------------------------
def _valid(d) -> bool:
    return bool(_s(d.get("Part Number")) or _s(d.get("Nama Produk")))


def kelompok_lorong(records: list) -> dict:
    """{baris: [slot, ...]} hanya slot terisi; baris <= 0 diabaikan."""
    hasil = {}
    for d in records or []:
        b = _i(d.get("Baris"), 0)
        if b > 0 and _valid(d):
            hasil.setdefault(b, []).append(d)
    return hasil


def sidik_lorong(slot_list: list) -> tuple:
    urut = sorted(slot_list or [], key=lambda d: float(d.get("Pallet Ke") or 0))
    return tuple(
        tuple(str(_i(d.get(k))) if k == "Pallet Ke" else _s(d.get(k)) for k in KOLOM_SIDIK)
        for d in urut
    )


def hitung_lorong_berubah(snapshot_kolom: dict, sesudah_kolom: dict) -> dict:
    """
    snapshot_kolom / sesudah_kolom: {kolom: [slot, ...]} sebelum & sesudah aksi.
    Return {kolom: {baris: {"sebelum": [slot...], "sidik_sesudah": tuple}}} untuk lorong yang berubah.
    """
    hasil = {}
    for kol, sebelum in (snapshot_kolom or {}).items():
        lor_seb = kelompok_lorong(sebelum)
        lor_ses = kelompok_lorong(sesudah_kolom.get(kol, []))
        for b in set(lor_seb) | set(lor_ses):
            sid_seb = sidik_lorong(lor_seb.get(b, []))
            sid_ses = sidik_lorong(lor_ses.get(b, []))
            if sid_seb != sid_ses:
                hasil.setdefault(kol, {})[b] = {
                    "sebelum": copy.deepcopy(lor_seb.get(b, [])),
                    "sidik_sesudah": sid_ses,
                }
    return hasil


def susun_kolom_undo(kolom_sekarang: list, info_lorong: dict) -> tuple:
    """
    info_lorong: {baris: {"sebelum", "sidik_sesudah"}} untuk 1 kolom.
    Return (kolom_baru, daftar_baris_berubah). Bila ada lorong yang sudah berubah, kolom_baru = None.
    """
    lor_now = kelompok_lorong(kolom_sekarang)
    berubah = [b for b, inf in info_lorong.items() if sidik_lorong(lor_now.get(b, [])) != tuple(map(tuple, inf["sidik_sesudah"]))]
    if berubah:
        return None, sorted(berubah)
    baris_undo = set(info_lorong)
    baru = [d for d in kolom_sekarang if _i(d.get("Baris"), 0) not in baris_undo]
    for b in sorted(baris_undo):
        baru.extend(copy.deepcopy(info_lorong[b]["sebelum"]))
    return baru, []


def lorong_dari_lokasi(lokasi: str) -> set:
    return {f"{k}-{int(b)}" for k, b in POLA_LORONG.findall(_s(lokasi).upper())}


# ----------------------------------------------------------
# PENANDAAN LOG
# ----------------------------------------------------------
def tandai_log_dibatalkan(sb, tbl_log: str, log_ids: list, lorong_valid: set = None) -> int:
    """
    Log MASUK/KELUAR/PINDAH milik aksi yang di-UNDO -> arus KOREKSI + `[DIBATALKAN UNDO]`.
    lorong_valid (opsional, mis. {"C-28"}): hanya log yang lokasinya menyentuh lorong yang dipulihkan.
    """
    ids = [i for i in (log_ids or []) if i is not None]
    n = 0
    for i in range(0, len(ids), 100):
        res = sb.table(tbl_log).select("id,arus,jenis_transaksi,lokasi_rak").in_("id", ids[i:i + 100]).execute()
        for r in (res.data or []):
            jenis = _s(r.get("jenis_transaksi"))
            if TAG_UNDO in jenis.upper() or _s(r.get("arus")).upper() not in ARUS_BISA_DIBATALKAN:
                continue
            if lorong_valid is not None and not (lorong_dari_lokasi(r.get("lokasi_rak")) & set(lorong_valid)):
                continue
            sb.table(tbl_log).update({"arus": "KOREKSI", "jenis_transaksi": f"{jenis} {TAG_UNDO}"}).eq("id", r["id"]).execute()
            n += 1
    return n


def tandai_sudah_direversal(sb, tbl_log: str, log_id) -> bool:
    if log_id is None:
        return False
    res = sb.table(tbl_log).select("id,jenis_transaksi").eq("id", log_id).execute()
    for r in (res.data or []):
        jenis = _s(r.get("jenis_transaksi"))
        if TAG_DIREVERSAL not in jenis:
            sb.table(tbl_log).update({"jenis_transaksi": f"{jenis} {TAG_DIREVERSAL}"}).eq("id", log_id).execute()
        return True
    return False


def lepas_tanda_direversal(sb, tbl_log: str, log_id) -> bool:
    if log_id is None:
        return False
    res = sb.table(tbl_log).select("id,jenis_transaksi").eq("id", log_id).execute()
    for r in (res.data or []):
        jenis = _s(r.get("jenis_transaksi"))
        if TAG_DIREVERSAL in jenis:
            sb.table(tbl_log).update({"jenis_transaksi": jenis.replace(f" {TAG_DIREVERSAL}", "").replace(TAG_DIREVERSAL, "").strip()}).eq("id", log_id).execute()
        return True
    return False


def kunci_log(waktu_wib: str, lokasi, pn, lot) -> tuple:
    return (_s(waktu_wib)[:19], _s(lokasi).upper(), _s(pn).upper(), _s(lot))


def kunci_sudah_direversal(records: list) -> set:
    """
    Dari daftar log (format tampilan app: 'Jenis Transaksi', 'Detail Sistem', 'Lokasi Rak', 'Part Number', 'No Lot'),
    kumpulkan kunci transaksi asli yang sudah dibalik oleh REVERSAL yang masih berlaku (bukan yang di-UNDO).
    """
    kunci = set()
    for r in records or []:
        jenis = _s(r.get("Jenis Transaksi")).upper()
        if not jenis.startswith("REVERSAL") or TAG_UNDO in jenis:
            continue
        m = POLA_REVERSAL_ASAL.search(f"{_s(r.get('Detail Sistem'))} {_s(r.get('Keterangan'))}")
        if m:
            kunci.add(kunci_log(m.group(1), r.get("Lokasi Rak"), r.get("Part Number"), r.get("No Lot")))
    return kunci


def bisa_direversal(r_log: dict, kunci_direversal: set) -> bool:
    jenis = _s(r_log.get("Jenis Transaksi")).upper()
    if "REVERSAL" in jenis or TAG_UNDO in jenis:
        return False
    k = kunci_log(r_log.get("Waktu Transaksi"), r_log.get("Lokasi Rak"), r_log.get("Part Number"), r_log.get("No Lot"))
    return k not in kunci_direversal


# ----------------------------------------------------------
# JADWAL PENGIRIMAN (REVERSAL OUTBOUND LTOut2)
# ----------------------------------------------------------
def jadwal_dari_log(r_log: dict):
    """(jadwal_kirim, customer) bila log ini outbound jadwal LTOut2 (`OUTBOUND: <cust>` + `Jadwal <jk>`), selain itu None."""
    tujuan = _s(r_log.get("Tujuan / Kategori") or r_log.get("tujuan_kategori"))
    if not tujuan.upper().startswith("OUTBOUND:"):
        return None
    cust = tujuan.split(":", 1)[1].strip()
    m = POLA_JADWAL_LOG.search(_s(r_log.get("Detail Sistem") or r_log.get("detail_sistem")))
    if not (cust and m):
        return None
    return m.group(1).strip(), cust


def kurangi_realisasi_jadwal(sb, tbl_jadwal: str, jadwal_kirim: str, customer: str, part_number: str,
                             kurang_p: int, kurang_d: int, kurang_pcs: int, unit_per_pallet: int = 0) -> list:
    """
    Realisasi jadwal dikurangi sejumlah barang yang dikembalikan ke rak.
    Status: realisasi 0 -> QC_APPROVED (siap muat lagi), sebagian -> PARTIAL_OUTBOUND, penuh -> COMPLETED.
    Return snapshot baris jadwal sebelum diubah (untuk UNDO).
    """
    res = (
        sb.table(tbl_jadwal).select("*")
        .eq("jadwal_kirim", _s(jadwal_kirim)).eq("target_penerima", _s(customer))
        .eq("part_number", _s(part_number).upper()).execute()
    )
    rows = [r for r in (res.data or []) if _s(r.get("status")).upper() not in ("CANCELLED", "BATAL")]
    if not rows:
        return []
    rj = rows[0]
    snapshot = [copy.deepcopy(rj)]
    u = _i(unit_per_pallet, 0)
    real_p, real_d = _i(rj.get("realisasi_pallet")), _i(rj.get("realisasi_pecahan"))
    tgt_p, tgt_d = _i(rj.get("qty_pallet")), _i(rj.get("qty_pecahan"))
    new_pcs = max(0, _i(rj.get("realisasi_pcs")) - _i(kurang_pcs))
    if u > 0:
        new_u = max(0, real_p * u + real_d - (_i(kurang_p) * u + _i(kurang_d)))
        new_p, new_d = divmod(new_u, u)
        tgt_u = tgt_p * u + tgt_d
        penuh = tgt_u > 0 and new_u >= tgt_u
        kosong = new_u == 0
    else:
        new_p, new_d = max(0, real_p - _i(kurang_p)), max(0, real_d - _i(kurang_d))
        penuh = (tgt_p > 0 or tgt_d > 0) and new_p >= tgt_p and new_d >= tgt_d
        kosong = new_p == 0 and new_d == 0
    status = "COMPLETED" if penuh else ("QC_APPROVED" if kosong and new_pcs == 0 else "PARTIAL_OUTBOUND")
    sb.table(tbl_jadwal).update({
        "realisasi_pallet": int(new_p), "realisasi_pecahan": int(new_d), "realisasi_pcs": int(new_pcs),
        "status": status, "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", rj["id"]).execute()
    return snapshot


def pulihkan_jadwal(sb, tbl_jadwal: str, snapshot_rows: list):
    """Kembalikan realisasi & status jadwal (approval QC dll. tidak ditimpa)."""
    for r in snapshot_rows or []:
        if r.get("id") is None:
            continue
        payload = {k: r.get(k) for k in ("realisasi_pallet", "realisasi_pecahan", "realisasi_pcs", "status") if k in r}
        payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        sb.table(tbl_jadwal).update(payload).eq("id", r["id"]).execute()
