# catatan_error.py — PENCATAT ERROR (dipakai semua aplikasi RMS)
# Tujuan: error yang selama ini hanya muncul di layar operator, atau tidak muncul sama sekali,
# ikut tertulis di log Streamlit (Manage app). Cari kata "RMS-" di log:
#   [RMS-DB]     permintaan ke database gagal / ditolak
#   [RMS-ULANG]  baca data gagal lalu dicoba lagi otomatis (operator biasanya tidak merasakan)
#   [RMS-LAMBAT] permintaan ke database lebih dari 5 detik
#   [RMS-ERROR]  proses di aplikasi gagal (simpan, undo, dsb.)
# Hanya permintaan BACA yang diulang otomatis. SIMPAN tidak diulang di sini supaya data tidak masuk dobel.
import functools
import re
import threading
import time
from datetime import datetime, timedelta, timezone

BATAS_LAMBAT = 5.0          # detik
JEDA_ULANG = (0.4, 1.0)     # baca data dicoba lagi maksimal 2x
KODE_ULANG = {502, 503, 504}
_terakhir = {}              # pesan yang sama tidak ditulis berulang dalam 60 detik


def _aman(teks) -> str:
    """Buang token / kunci dari pesan sebelum ditulis."""
    t = " ".join(str(teks).split())
    t = re.sub(r"bot\d+:[\w-]+", "bot***", t)
    t = re.sub(r"eyJ[\w-]+\.[\w-]+\.[\w-]+", "***", t)
    t = re.sub(r"sb_(secret|publishable)_[\w-]+", "***", t)
    return t[:400]


def _operator() -> str:
    try:
        if threading.current_thread().name.startswith("rms-"):
            return "(proses belakang)"
        import streamlit as st
        for k in ("operator", "operator_name", "rqc_nama", "rqc_role_label"):
            v = str(st.session_state.get(k) or "").strip()
            if v:
                return v
    except Exception:
        pass
    return "-"


def tulis(jenis: str, tempat: str, pesan) -> None:
    """Tulis 1 baris ke log. Tidak pernah membuat aplikasi ikut gagal."""
    try:
        isi = _aman(pesan)
        kunci, kini = (jenis, tempat, isi), time.time()
        if kini - _terakhir.get(kunci, 0) < 60:
            return
        if len(_terakhir) > 500:
            _terakhir.clear()
        _terakhir[kunci] = kini
        jam = (datetime.now(timezone.utc) + timedelta(hours=7)).strftime("%d-%m %H:%M:%S")
        print(f"[{jenis}] {jam} WIB | {tempat} | operator: {_operator()} | {isi}", flush=True)
    except Exception:
        pass


def catat(tempat: str, e) -> None:
    """Dipanggil di dalam 'except': mencatat error yang ditampilkan ke operator."""
    tulis("RMS-ERROR", tempat, f"{type(e).__name__}: {e}")


def _alamat(request) -> str:
    """Nama tabel saja (tanpa isi filter & tanpa kunci)."""
    try:
        return f"{request.method} {request.url.path.replace('/rest/v1/', '')}"
    except Exception:
        return "?"


def _pasang(modul) -> None:
    """Mencatat (dan untuk BACA: mengulang) permintaan yang gagal, di satu pintu untuk semua aplikasi."""
    if getattr(modul, "_rms_pantau", False):
        return
    kirim_asli = modul.Client.send

    @functools.wraps(kirim_asli)
    def kirim(self, request, *a, **k):
        baca = str(getattr(request, "method", "")).upper() in ("GET", "HEAD")
        ke = 0
        while True:
            t0 = time.perf_counter()
            boleh_ulang = baca and ke < len(JEDA_ULANG)
            try:
                resp = kirim_asli(self, request, *a, **k)
            except modul.TransportError as e:
                # Lama menunggu jawaban (read timeout) tidak diulang supaya operator tidak menunggu berkali-kali
                if boleh_ulang and not isinstance(e, modul.ReadTimeout):
                    tulis("RMS-ULANG", _alamat(request), f"{type(e).__name__}: {e}")
                    time.sleep(JEDA_ULANG[ke])
                    ke += 1
                    continue
                tulis("RMS-DB", _alamat(request), f"{type(e).__name__}: {e}")
                raise
            lama = time.perf_counter() - t0
            kode = getattr(resp, "status_code", 200)
            if boleh_ulang and kode in KODE_ULANG:
                tulis("RMS-ULANG", _alamat(request), f"HTTP {kode}")
                try:
                    resp.close()
                except Exception:
                    pass
                time.sleep(JEDA_ULANG[ke])
                ke += 1
                continue
            if kode >= 400:
                try:
                    isi = resp.text
                except Exception:
                    isi = ""
                tulis("RMS-DB", _alamat(request), f"HTTP {kode} {isi}")
            elif lama > BATAS_LAMBAT:
                tulis("RMS-LAMBAT", _alamat(request), f"{lama:.0f} detik")
            return resp

    modul.Client.send = kirim
    modul._rms_pantau = True


for _nama in ("httpx", "httpx2"):  # pustaka koneksi yang dipakai supabase (tergantung versinya)
    try:
        _pasang(__import__(_nama))
    except Exception:
        pass
