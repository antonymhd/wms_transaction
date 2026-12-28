"""
ATURAN AMBIL BARANG DARI RAK (dipakai bersama: LTOut2 = urutan ambil, RQC = rekomendasi approval)
====================================================================================================
Satuan ambil = BLOK PRODUKSI BERSAMBUNG di satu lorong:
  * Lot berurutan shift 1 -> 2 -> 3 -> shift 1 hari berikutnya -> ... (boleh lintas hari) = satu blok.
  * Begitu urutannya melompat (ada shift terlewat), itu mass production berikutnya -> blok baru.
Urutan pengambilan:
  1. Lorong yang tidak terhalang barang lain dulu (sama seperti sebelumnya).
  2. Blok dengan lot TERTUA dulu (FIFO), di lorong mana pun. Di dalam lorong hanya blok terdepan
     yang bisa diambil; blok di belakangnya baru boleh setelah blok depan habis.
  3. Bila lot awalnya sama persis: blok yang isinya lebih banyak dulu (pindah lorong sesedikit mungkin).
  4. Blok dihabiskan; hanya blok terakhir yang diambil sebagian
     (pecahan dulu, lalu palet utuh, lalu membongkar 1 palet).
"""
import re
from datetime import date, datetime

_POLA_LOT = re.compile(r'^\s*\d([A-Z])([1-3])(\d{2})(\d{2})(\d{2})\s*$', re.IGNORECASE)


def urutan_produksi(lot):
    """Nomor urut shift produksi dari Lot `MGSDDMMYY` (mis. 2A1071226). None bila bukan format lot produksi."""
    m = _POLA_LOT.match(str(lot or ""))
    if not m:
        return None
    try:
        tgl = date(2000 + int(m.group(5)), int(m.group(4)), int(m.group(3)))
    except ValueError:
        return None
    return tgl.toordinal() * 3 + (int(m.group(2)) - 1)


def rentang_produksi(lot):
    """
    (urut_awal, urut_akhir) sebuah lot. Palet campur 2 lot (`4B2151226 + 4D3151226`, transisi shift)
    mencakup kedua shift-nya, sehingga tetap menyambung dengan lot sebelum & sesudahnya.
    None bila tidak ada bagian yang berformat lot produksi.
    """
    nilai = [u for u in (urutan_produksi(p) for p in str(lot or "").split("+")) if u is not None]
    return (min(nilai), max(nilai)) if nilai else None


def tanggal_bongkaran(lot):
    """'Bongkaran Cikarang 171226' -> date(2026, 12, 17). None bila bukan lot bongkaran bertanggal."""
    s = str(lot or "").strip()
    m = re.search(r"(\d{2})(\d{2})(\d{2})\s*$", s)
    if not m or not s.upper().startswith(("BONGKARAN", "BNGKARAN")):
        return None
    try:
        return date(2000 + int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def lorong_terbalik(isi: list) -> bool:
    """
    isi: [(pallet_ke, lot)] seluruh palet 1 lorong. True = lorong bongkaran yang diisi dari DEPAN:
    kedatangan terbaru ada di depan, terlama di belakang -> lorong 1 jenis diambil dari BELAKANG agar FIFO.
    """
    tgl = [tanggal_bongkaran(lot) for _, lot in sorted(isi, key=lambda x: x[0])]
    return len(tgl) >= 2 and all(tgl) and tgl[0] > tgl[-1]


def _kunci_urut(lot, tgl_sort) -> int:
    r = rentang_produksi(lot)
    if r is not None:
        return r[0]  # palet campur diurutkan menurut lot tertuanya
    if isinstance(tgl_sort, datetime):
        tgl_sort = tgl_sort.date()
    if isinstance(tgl_sort, date) and tgl_sort.year < 2090:
        return tgl_sort.toordinal() * 3
    return 10 ** 9


def bersambung(lot_depan, lot_belakang) -> bool:
    """True bila lot_belakang masih satu periode produksi dengan lot_depan (sama, atau shift berikutnya)."""
    if str(lot_depan or "").replace(" ", "") == str(lot_belakang or "").replace(" ", ""):
        return True
    a, b = rentang_produksi(lot_depan), rentang_produksi(lot_belakang)
    if a is None or b is None:
        return False
    # Dua arah: diambil dari depan urutannya maju (FIFO), dari belakang urutannya mundur (LIFO);
    # keduanya tetap satu periode produksi selama jarak ujung terdekatnya maksimal 1 shift.
    # Palet campur (rentang 2 shift) menjembatani lot sebelum & sesudahnya.
    jarak = max(0, max(a[0], b[0]) - min(a[1], b[1]))
    return jarak <= 1


def alokasi_blok_produksi(baris: list, target_unit: int, unit_per_palet: int) -> dict:
    """
    baris: [{uid, lokasi, posisi, terhalang, lot, tgl_sort, palet, pecahan}]  (1 baris = 1 lot di 1 lorong;
           posisi kecil = lebih dekat ke sisi ambil)
    Return: {uid: {"ambil_p", "ambil_d", "urutan_lorong", "urutan_blok"}} hanya untuk baris yang diambil.
    """
    hasil = {}
    upp = int(unit_per_palet or 0)
    rem = max(0, int(target_unit or 0))
    if upp <= 0 or rem <= 0 or not baris:
        return hasil

    per_lorong = {}
    for b in baris:
        per_lorong.setdefault(str(b.get("lokasi")), []).append(b)

    blok_lorong = {}
    for lok, rows in per_lorong.items():
        rows = sorted(rows, key=lambda r: (r.get("posisi", 0), _kunci_urut(r.get("lot"), r.get("tgl_sort"))))
        # Terhalang dihitung per lorong (palet barang lain / lot yang tidak diambil di depan). Palet item ini
        # di blok depan tidak dianggap menghalangi, karena blok depan selalu diambil lebih dulu.
        halang_lorong = min(int(r.get("terhalang", 0) or 0) for r in rows)
        daftar = []
        for r in rows:
            unit = int(r.get("palet", 0)) * upp + int(r.get("pecahan", 0))
            if unit <= 0:
                continue
            if daftar and bersambung(daftar[-1]["rows"][-1]["lot"], r.get("lot")):
                daftar[-1]["rows"].append(r)
                daftar[-1]["unit"] += unit
                # Umur blok = lot tertua di dalamnya (blok yang diambil dari belakang urutannya mundur).
                daftar[-1]["awal"] = min(daftar[-1]["awal"], _kunci_urut(r.get("lot"), r.get("tgl_sort")))
            else:
                daftar.append({
                    "lokasi": lok, "rows": [r], "unit": unit,
                    "awal": _kunci_urut(r.get("lot"), r.get("tgl_sort")),
                    "terhalang": halang_lorong,
                })
        if daftar:
            blok_lorong[lok] = daftar

    ptr = {lok: 0 for lok in blok_lorong}
    urutan_lorong = {}
    n_blok = 0
    while rem > 0:
        calon = [blok_lorong[lok][i] for lok, i in ptr.items() if i < len(blok_lorong[lok])]
        if not calon:
            break
        calon.sort(key=lambda k: (k["terhalang"], k["awal"], -k["unit"], k["lokasi"]))
        blk = calon[0]
        ptr[blk["lokasi"]] += 1
        n_blok += 1
        urutan_lorong.setdefault(blk["lokasi"], len(urutan_lorong) + 1)
        no_lor = urutan_lorong[blk["lokasi"]]

        def _catat(r, p, d):
            h = hasil.setdefault(r["uid"], {"ambil_p": 0, "ambil_d": 0, "urutan_lorong": no_lor, "urutan_blok": n_blok})
            h["ambil_p"] += p
            h["ambil_d"] += d

        if rem >= blk["unit"]:
            for r in blk["rows"]:
                _catat(r, int(r.get("palet", 0)), int(r.get("pecahan", 0)))
            rem -= blk["unit"]
            continue

        # Blok terakhir: sebagian. Pecahan dulu, lalu palet utuh, lalu bongkar 1 palet.
        sisa_p = {r["uid"]: int(r.get("palet", 0)) for r in blk["rows"]}
        for r in blk["rows"]:
            if rem <= 0:
                break
            d = min(int(r.get("pecahan", 0)), rem)
            if d > 0:
                _catat(r, 0, d)
                rem -= d
        for r in blk["rows"]:
            if rem < upp:
                break
            p = min(sisa_p[r["uid"]], rem // upp)
            if p > 0:
                _catat(r, p, 0)
                sisa_p[r["uid"]] -= p
                rem -= p * upp
        if rem > 0:
            for r in blk["rows"]:
                if sisa_p[r["uid"]] > 0:
                    _catat(r, 0, rem)
                    rem = 0
                    break
        break
    return hasil
