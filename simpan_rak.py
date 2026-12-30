# simpan_rak.py — SATU PINTU SIMPAN ISI RAK (dipakai Admin, Peta Rak, Inbound, Outbound)
# Dulu: menyimpan 1 rak = menulis ulang 1 KOLOM penuh (mis. A-1 s/d A-28). Akibatnya:
#   - transaksi di A-1 dan A-26 dianggap bentrok, atau yang satu menimpa yang lain;
#   - relokasi antar kolom bisa berhenti di tengah: rak asal sudah berkurang, rak tujuan belum bertambah.
# Sekarang:
#   1. Hanya LORONG yang berubah yang ditulis. Lorong lain di kolom yang sama tidak disentuh.
#   2. Semua lorong dicek dulu. Bila satu saja sudah diubah orang lain, TIDAK ADA yang ditulis.
#   3. Bila koneksi putus di tengah, lorong yang sempat tertulis dikembalikan.
import time
from datetime import datetime, timezone

import catatan_error as _err

ISI = ("part_number", "nama_produk", "lot_number", "keterangan", "catatan",
       "approval_qc", "jadwal_kirim", "target_penerima", "status")
JEDA = (0.5, 1.2, 2.5)


def _t(v) -> str:
    return "" if v is None else str(v).strip()


def _isi(r: dict) -> tuple:
    bawaan = {"keterangan": "Utuh", "status": "Terisi"}
    return tuple(_t(r.get(k)) or bawaan.get(k, "") for k in ISI)


def ringkas(rows_db: list) -> dict:
    """[baris tabel] -> {baris rak: {palet ke: isi}}. Baris tanpa part number diabaikan."""
    hasil = {}
    for r in rows_db or []:
        b, p = int(r.get("baris") or 0), int(r.get("pallet_ke") or 0)
        if b > 0 and p > 0 and _t(r.get("part_number")):
            hasil.setdefault(b, {})[p] = _isi(r)
    return hasil


def _ulang(aksi):
    """Isi yang ditulis selalu sama, jadi aman diulang bila koneksi putus."""
    for ke in range(len(JEDA) + 1):
        try:
            return aksi()
        except Exception:
            if ke == len(JEDA):
                raise
            time.sleep(JEDA[ke])


def _baca(sb, tabel, kol, daftar_baris) -> list:
    semua, awal = [], 0
    while True:
        def aksi(a=awal):
            return (sb.table(tabel).select("*").eq("kolom", kol).in_("baris", daftar_baris)
                    .order("baris", desc=False).order("pallet_ke", desc=False).range(a, a + 999).execute())
        data = _ulang(aksi).data or []
        semua.extend(data)
        if len(data) < 1000:
            return semua
        awal += 1000


def _tulis(sb, tabel, kol, baris, isi_baru: dict, rows_kini: list) -> int:
    """Tulis 1 lorong: isi baru dulu, baru buang palet yang sudah tidak ada. Return jumlah baris yang ditulis."""
    kini = datetime.now(timezone.utc).isoformat()
    payload = [
        {"kolom": kol, "baris": baris, "pallet_ke": p, **dict(zip(ISI, isi)), "updated_at": kini}
        for p, isi in sorted(isi_baru.items())
    ]
    for i in range(0, len(payload), 500):
        _ulang(lambda a=i: sb.table(tabel).upsert(payload[a:a + 500], on_conflict="kolom,baris,pallet_ke").execute())
    buang = [r["id"] for r in rows_kini if int(r["baris"]) == baris and int(r["pallet_ke"]) not in isi_baru]
    for i in range(0, len(buang), 200):
        _ulang(lambda a=i: sb.table(tabel).delete().in_("id", buang[a:a + 200]).execute())
    return len(payload)


def simpan(sb, tabel: str, daftar: list, bersih=None) -> list:
    """
    daftar = [(kolom, sebelum, sesudah), ...] ; sebelum / sesudah = hasil ringkas().
    'sebelum' = isi yang dibaca aplikasi saat menghitung. bersih(row) = perapihan baris tabel khas aplikasi.
    Return daftar lorong yang ditulis, mis. ['A-1', 'S-2'].
    """
    bersih = bersih or (lambda r: r)
    rencana = []
    for kol, sebelum, sesudah in daftar:
        ubah = [b for b in sorted(set(sebelum) | set(sesudah)) if sebelum.get(b, {}) != sesudah.get(b, {})]
        if not ubah:
            continue
        rows = _baca(sb, tabel, kol, ubah)
        kini = ringkas([bersih(r) for r in rows])
        bentrok = [b for b in ubah if kini.get(b, {}) != sebelum.get(b, {})]
        if bentrok:
            raise ValueError(  # ValueError = ditolak sebelum ada yang ditulis (bukan masalah koneksi)
                "Rak " + ", ".join(f"{b}{kol}" for b in bentrok) + " baru saja diubah orang lain. "
                "Tidak ada data yang diubah. Muat ulang data rak, lalu ulangi."
            )
        for b in ubah:
            rencana.append((kol, b, sebelum.get(b, {}), sesudah.get(b, {}), rows))

    dikerjakan, ditulis = [], {}
    try:
        for kol, b, lama, baru, rows in rencana:
            dikerjakan.append((kol, b, lama))
            ditulis[kol] = ditulis.get(kol, 0) + _tulis(sb, tabel, kol, b, baru, rows)
    except Exception as e:
        _err.catat("simpan_rak.py · simpan", e)
        gagal = []
        for kol, b, lama in reversed(dikerjakan):
            try:
                _tulis(sb, tabel, kol, b, lama, _baca(sb, tabel, kol, [b]))
            except Exception as e2:
                _err.catat("simpan_rak.py · kembalikan", e2)
                gagal.append(f"{b}{kol}")
        if gagal:
            raise RuntimeError(
                "Koneksi putus saat menyimpan. CEK ISI RAK " + ", ".join(gagal) + " sebelum mengulang."
            ) from e
        raise RuntimeError("Koneksi putus saat menyimpan. Isi rak sudah dikembalikan, silakan ulangi.") from e

    # Lorong yang hanya dikosongkan tidak meninggalkan jejak waktu; tandai supaya aplikasi lain tahu kolomnya berubah
    for kol, n in ditulis.items():
        if n == 0:
            try:
                sisa = sb.table(tabel).select("id").eq("kolom", kol).limit(1).execute().data or []
                if sisa:
                    sb.table(tabel).update({"updated_at": datetime.now(timezone.utc).isoformat()}).eq("id", sisa[0]["id"]).execute()
            except Exception as e:
                _err.catat("simpan_rak.py · tanda waktu", e)
    return [f"{kol}-{b}" for kol, b, *_ in rencana]
