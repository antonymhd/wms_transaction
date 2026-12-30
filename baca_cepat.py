# baca_cepat.py — MEMBACA STOK RAK DENGAN CEPAT (dipakai semua aplikasi)
# Server aplikasi ada di Amerika, database di Singapura: setiap permintaan makan sekitar 0,2-0,4 detik.
# Dulu stok dibaca per 1.000 baris BERGANTIAN (6 permintaan antre, sekitar 2-4 detik).
# Sekarang tiap kolom rak diminta BERSAMAAN, jadi lamanya kira-kira sama dengan 1 permintaan saja.
# Bila cara cepat gagal, otomatis kembali ke cara lama: aplikasi tetap jalan.
from concurrent.futures import ThreadPoolExecutor

import catatan_error as _err

KOLOM_RAK = ("A", "B", "C", "D", "E", "F", "G", "S")
BATCH = 1000
_pool = ThreadPoolExecutor(max_workers=9, thread_name_prefix="rms-baca")
_kirim = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rms-kirim")  # 1 antrean: urutan pesan terjaga
_klien = None


def _ambil_klien():
    global _klien
    if _klien is None:
        import httpx
        _klien = httpx.Client(timeout=20.0, limits=httpx.Limits(max_connections=9, max_keepalive_connections=9, keepalive_expiry=120))
    return _klien


def _minta(url: str, kepala: dict, saring: str) -> list:
    """Semua baris untuk 1 saringan kolom, urut baris & palet."""
    hasil, awal = [], 0
    while True:
        r = _ambil_klien().get(url, headers=kepala, params={
            "select": "*", "kolom": saring, "order": "kolom.asc,baris.asc,pallet_ke.asc",
            "offset": str(awal), "limit": str(BATCH),
        })
        r.raise_for_status()
        data = r.json()
        hasil.extend(data)
        if len(data) < BATCH:
            return hasil
        awal += BATCH


def _cara_lama(sb, tabel: str, kolom) -> list:
    hasil, awal = [], 0
    while True:
        q = sb.table(tabel).select("*")
        if kolom:
            q = q.in_("kolom", list(kolom))
        data = (q.order("kolom", desc=False).order("baris", desc=False).order("pallet_ke", desc=False)
                .range(awal, awal + BATCH - 1).execute().data or [])
        hasil.extend(data)
        if len(data) < BATCH:
            return hasil
        awal += BATCH


def muat_rak(sb, tabel: str, kolom=None) -> list:
    """
    Baris tabel stok rak, urut kolom - baris - palet. kolom=None -> semua; kolom=("A","S") -> hanya kolom itu.
    """
    try:
        url = f"{str(sb.supabase_url).rstrip('/')}/rest/v1/{tabel}"
        kunci = str(sb.supabase_key)
        kepala = {"apikey": kunci, "Authorization": f"Bearer {kunci}", "Accept": "application/json"}
        saringan = [f"eq.{k}" for k in (kolom or KOLOM_RAK)]
        if not kolom:
            saringan.append(f"not.in.({','.join(KOLOM_RAK)})")  # kolom lain bila suatu saat ditambah
        bagian = list(_pool.map(lambda s: _minta(url, kepala, s), saringan))
    except Exception as e:
        _err.catat("baca_cepat.py · muat_rak (kembali ke cara biasa)", e)
        return _cara_lama(sb, tabel, kolom)
    hasil = [r for b in bagian for r in b]
    hasil.sort(key=lambda r: (str(r.get("kolom") or ""), r.get("baris") or 0, r.get("pallet_ke") or 0))
    return hasil


def di_belakang(nama: str, fungsi, *a, **k) -> None:
    """Jalankan tanpa membuat operator menunggu (mis. kirim Telegram). Gagal -> tercatat di log."""
    def _aman():
        try:
            fungsi(*a, **k)
        except Exception as e:
            _err.catat(nama, e)
    _kirim.submit(_aman)
