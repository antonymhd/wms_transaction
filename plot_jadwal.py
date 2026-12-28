"""
PLOT JADWAL PENGIRIMAN (dipakai bersama: rx_2d = plot RENCANA admin, RQC = plot APPROVED QC, LTOut2 = label lokasi)
=====================================================================================================================
* Lokasi format lapangan: kolom G baris 20 -> "20G"; diambil dari sisi belakang -> "20G BL".
* Barang Cikarang (CK) dikenali dari lot "Bongkaran Cikarang ...", catatan "Bongkaran Cikarang", atau nama "(CK)".
* Tag luar rak di catatan jadwal: [OKE SORTIR: 11 sak | Lot: - | Area: Depan Lab QC | QC: Nama 26/12 11:05]
  (Lot / Area / QC opsional, format lama `[OKE SORTIR: 11 sak | Lot: -]` tetap terbaca).
* Gambar PNG blok per customer x produk, mirip plot Excel yang dibagikan di grup.
"""
import io
import re

import aturan_ambil as _ambil

KOLOM_RAK = ("A", "B", "C", "D", "E", "F", "G")

# ----------------------------------------------------------------------------------------------
# LOKASI, CK, QTY
# ----------------------------------------------------------------------------------------------
def lokasi_lapangan(kolom, baris, sisi: str = "") -> str:
    """('G', 20) -> '20G'; sisi BELAKANG -> '20G BL'."""
    k = str(kolom or "").strip().upper()
    try:
        b = int(float(baris))
    except (TypeError, ValueError):
        b = str(baris or "").strip()
    teks = f"{b}{k}"
    return f"{teks} BL" if str(sisi or "").upper().startswith("BELAKANG") else teks


def lokasi_lapangan_dari_teks(lokasi: str, sisi: str = "") -> str:
    """'G-20' -> '20G' (teks lain dikembalikan apa adanya)."""
    m = re.match(r"^\s*([A-Za-z])\s*-\s*(\d+)\s*$", str(lokasi or ""))
    if not m:
        return str(lokasi or "")
    return lokasi_lapangan(m.group(1), m.group(2), sisi)


def is_produk_ck(lot="", catatan="", nama="") -> bool:
    lot_u = str(lot or "").upper()
    if "CIKARANG" in lot_u or lot_u.startswith("BONGKARAN"):
        return True
    if "CIKARANG" in str(catatan or "").upper():
        return True
    return "(CK)" in str(nama or "").upper()


def label_lot(lot, catatan="", nama="") -> str:
    return "Produk CK" if is_produk_ck(lot, catatan, nama) else (str(lot or "").strip() or "-")


def fmt_pcs(n) -> str:
    try:
        return f"{int(round(float(n))):,}".replace(",", ".")
    except (TypeError, ValueError):
        return "0"


def satuan_label(satuan: str = "") -> str:
    """Satuan pecahan seperti tulisan lapangan: Dus/Box -> 'box', lainnya huruf kecil (sak, ball, ...)."""
    sat = str(satuan or "").strip().lower()
    return "box" if sat in ("dus", "box", "") else sat


def fmt_qty(palet: int, pecahan: int, satuan: str = "") -> str:
    """7, 20 -> '7P + 20 box'; 6, 0 -> '6P'; 0, 1 -> '1 box'."""
    p, d = int(palet or 0), int(pecahan or 0)
    sat = satuan_label(satuan)
    if p and d:
        return f"{p}P + {d} {sat}"
    if p:
        return f"{p}P"
    return f"{d} {sat}"


# ----------------------------------------------------------------------------------------------
# TAG LUAR RAK
# ----------------------------------------------------------------------------------------------
POLA_TAG_LUAR_RAK = re.compile(
    r"\[OKE SORTIR:\s*(\d+)\s*([A-Za-z]+)"
    r"(?:\s*\|\s*Lot:\s*([^\]|]*?))?"
    r"(?:\s*\|\s*Area:\s*([^\]|]*?))?"
    r"(?:\s*\|\s*QC:\s*([^\]|]*?))?\s*\]",
    flags=re.IGNORECASE,
)
AREA_LUAR_RAK = ["Area Oke Sortir", "Depan Lab QC", "Samping Lab QC", "Depan MC3", "Area Hold", "Area Botol"]


def is_tag_botol(tag: dict) -> bool:
    return "BOTOL" in str(tag.get("area") or "").upper() or str(tag.get("satuan") or "").lower() == "ball"


AREA_SAMPEL = "Sampel QC"          # sak sampel dari lot rak: approve / skip-nya otomatis mengikuti lotnya


def is_tag_sampel(tag: dict) -> bool:
    return str(tag.get("area") or "").strip().upper() == AREA_SAMPEL.upper()


def label_sumber_luar(tag: dict) -> str:
    if is_tag_sampel(tag):
        return f"SAMPEL {tag.get('lot') or ''}".strip()
    return "BOTOL" if is_tag_botol(tag) else "OKE SORTIR"


def is_skip_luar(tag: dict) -> bool:
    """QC memutuskan barang luar rak ini tidak ikut dikirim (approval dengan jumlah 0)."""
    return bool(tag.get("qc")) and int(tag.get("qty") or 0) <= 0


def tanda_qc_luar(tag: dict) -> str:
    return "🚫 skip" if is_skip_luar(tag) else ("✅" if tag.get("qc") else "⏳")


# Jenis qty jadwal: "" = pasti, SISA SPACE = perkiraan (isi sisa ruang truk), ALL STOK = semua stok dikirim
MODE_SISA = "SISA SPACE"
MODE_ALL = "ALL STOK"
LABEL_MODE = {"": "Pasti", MODE_SISA: "Sisa space", MODE_ALL: "All stok"}
KELIPATAN_SISA_SPACE = 2          # sisa space boleh dimuat sampai 2x qty jadwal (sebatas lot yang di-approve)
TANPA_BATAS = 10 ** 9
_POLA_SISA = re.compile(r"\(?\s*sisa\s*space\s*\)?", re.IGNORECASE)
_POLA_ALL = re.compile(r"\(?\s*(?:all|semua)\s*sto(?:c?k)s?\b\s*\)?", re.IGNORECASE)


def deteksi_mode(teks: str) -> str:
    if _POLA_ALL.search(str(teks or "")):
        return MODE_ALL
    return MODE_SISA if _POLA_SISA.search(str(teks or "")) else ""


def tanpa_kata_mode(teks: str) -> str:
    return _POLA_ALL.sub(" ", _POLA_SISA.sub(" ", str(teks or ""))).strip()


def buat_tag_mode(mode: str) -> str:
    return f"[QTY: {mode}]" if mode else ""


def baca_mode(catatan: str) -> str:
    m = re.findall(r"\[QTY:\s*(SISA SPACE|ALL STOK)\s*\]", str(catatan or ""), flags=re.IGNORECASE)
    m = [x.upper() for x in m]
    return MODE_ALL if MODE_ALL in m else (MODE_SISA if m else "")


def batas_unit(mode: str, target_unit: int) -> int:
    """Jumlah maksimal yang boleh dimuat / di-approve untuk satu target."""
    if mode == MODE_ALL:
        return TANPA_BATAS
    return int(target_unit or 0) * (KELIPATAN_SISA_SPACE if mode == MODE_SISA else 1)


def teks_order(pcs, mode: str = "") -> str:
    if mode == MODE_ALL:
        return "ALL STOK"
    return ("± " if mode else "") + f"{fmt_pcs(pcs)} pcs"


def buat_tag_luar_rak(qty_unit, satuan, lot="-", area="", qc="") -> str:
    teks = f"[OKE SORTIR: {int(qty_unit or 0)} {str(satuan or 'dus').strip().lower() or 'dus'} | Lot: {str(lot or '').strip() or '-'}"
    area_c = re.sub(r"[\[\]|]", " ", str(area or "")).strip()
    if area_c:
        teks += f" | Area: {area_c}"
    qc_c = re.sub(r"[\[\]|]", " ", str(qc or "")).strip()
    if qc_c:
        teks += f" | QC: {qc_c}"
    return teks + "]"


# Instruksi QC untuk operator, mis. [CATATAN QC: Muat di atas jam 14.00, Hati-hati penyok]
_POLA_CATATAN_QC = re.compile(r"\s*\|?\s*\[CATATAN QC:\s*([^\]]*)\]", re.IGNORECASE)
PILIHAN_CATATAN_QC = ["Hati-hati penyok", "Tanpa tukar guling", "Ada tukar guling"]
CATATAN_BOTOL = "WIP MJS, muat di atas jam 14.00"


def baca_catatan_qc(catatan: str) -> str:
    m = _POLA_CATATAN_QC.findall(str(catatan or ""))
    return m[-1].strip() if m else ""


def pasang_catatan_qc(catatan: str, teks: str) -> str:
    """Ganti (atau hapus bila teks kosong) catatan QC pada kolom catatan jadwal."""
    dasar = _POLA_CATATAN_QC.sub("", str(catatan or "")).strip(" |")
    t = re.sub(r"\s+", " ", re.sub(r"[\[\]|]", " ", str(teks or ""))).strip()[:120]
    if not t:
        return dasar
    return f"{dasar} | [CATATAN QC: {t}]" if dasar else f"[CATATAN QC: {t}]"


def baca_tag_luar_rak(catatan: str) -> list:
    """-> [{'qty', 'satuan', 'lot', 'area', 'qc', 'raw'}] sesuai urutan di catatan."""
    hasil = []
    for m in POLA_TAG_LUAR_RAK.finditer(str(catatan or "")):
        hasil.append({
            "qty": int(m.group(1) or 0),
            "satuan": (m.group(2) or "dus").strip().lower(),
            "lot": (m.group(3) or "").strip() or "-",
            "area": (m.group(4) or "").strip(),
            "qc": (m.group(5) or "").strip(),
            "raw": m.group(0),
        })
    return hasil


# ----------------------------------------------------------------------------------------------
# STOK RAK PER ITEM (urutan ambil sama dengan LTOut2 / RQC)
# ----------------------------------------------------------------------------------------------
def _tgl_bongkaran(lot):
    """'Bongkaran Cikarang 171226' -> date(2026,12,17) (FIFO barang plant lain = tanggal datang)."""
    from datetime import date
    m = re.search(r"(\d{2})(\d{2})(\d{2})\s*$", str(lot or ""))
    if not m or not str(lot or "").upper().startswith("BONGKARAN"):
        return None
    try:
        return date(2000 + int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def _parse_ket(ket) -> tuple:
    s = str(ket or "").strip().lower()
    if not s or s in ("nan", "none", "-", "utuh", "full"):
        return 1, 0
    if not any(x in s for x in ("pecahan", "eceran", "dus", "sak", "pcs", "box")):
        return 1, 0
    m = re.search(r"pecahan\s*:?\s*(\d+)", s) or re.search(r"(\d+)\s*(?:dus|box|sak|sac|impraboard|impra)", s)
    return 0, (int(m.group(1)) if m else 0)


def _sisi_ambil(lorong: list, grup: list, terbalik: bool = False) -> tuple:
    """Sama dengan tentukan_sisi_ambil: (sisi, jumlah palet penghalang)."""
    grup = sorted(grup)
    if not grup:
        return "DEPAN", 0
    sg = set(grup)
    campur = len({pn for _, pn in lorong}) >= 2
    depan = sum(1 for p, _ in lorong if p < grup[0] and p not in sg)
    belakang = sum(1 for p, _ in lorong if p > grup[-1] and p not in sg)
    if (terbalik and not campur) or (campur and belakang < depan):
        return "BELAKANG", belakang
    return "DEPAN", depan


def stok_rak_item(records: list, pn: str, upp: int, boleh=None) -> list:
    """
    records: baris rak [{Kolom, Baris, Pallet Ke, Part Number, Lot Number, Keterangan, Catatan, Nama Produk, ...}]
    boleh(row) -> bool : filter palet yang boleh ditawarkan (stok bebas / bukan HOLD / approved, dst.)
    Return baris per (lorong, lot) dalam URUTAN AMBIL:
      [{lokasi, kolom, baris, sisi, lot, catatan, nama, palet, pecahan, unit}]
    """
    pn_c = str(pn or "").strip().upper()
    lorong = {}
    for r in records:
        k = str(r.get("Kolom") or "").strip().upper()
        if k not in KOLOM_RAK or not str(r.get("Part Number") or "").strip():
            continue
        try:
            b = int(float(r.get("Baris")))
            pk = int(float(r.get("Pallet Ke") or 0))
        except (TypeError, ValueError):
            continue
        lorong.setdefault((k, b), []).append((pk, str(r.get("Part Number")).strip().upper(), r))

    baris = []
    for (k, b), isi in lorong.items():
        peta = [(pk, p) for pk, p, _ in isi]
        terbalik = _ambil.lorong_terbalik([(pk, r.get("Lot Number")) for pk, _, r in isi])
        grup = {}
        for pk, p, r in isi:
            if p != pn_c or (boleh is not None and not boleh(r)):
                continue
            lot = str(r.get("Lot Number") or "").strip() or "-"
            g = grup.setdefault(lot, {"pk": [], "palet": 0, "pecahan": 0, "catatan": set(), "nama": ""})
            u, d = _parse_ket(r.get("Keterangan"))
            g["pk"].append(pk)
            g["palet"] += u
            g["pecahan"] += d
            if str(r.get("Catatan") or "").strip():
                g["catatan"].add(str(r.get("Catatan")).strip())
            g["nama"] = g["nama"] or str(r.get("Nama Produk") or "")
        for lot, g in grup.items():
            sisi, halang = _sisi_ambil(peta, g["pk"], terbalik)
            unit = g["palet"] * max(upp, 0) + g["pecahan"]
            if unit <= 0 and g["palet"] <= 0:
                continue
            baris.append({
                "uid": f"{k}-{b}|{lot}", "lokasi": f"{k}-{b}", "kolom": k, "baris": b, "sisi": sisi,
                "terhalang": halang, "posisi": (min(g["pk"]) if sisi == "DEPAN" else -max(g["pk"])),
                "lot": lot, "catatan": " ".join(sorted(g["catatan"])), "nama": g["nama"],
                "palet": g["palet"], "pecahan": g["pecahan"], "unit": unit,
            })
    if not baris:
        return []
    # Urutan ambil = aturan_ambil (dipakai LTOut2 & RQC): alokasikan seluruh stok, lalu urutkan per blok
    if upp > 0:
        total = sum(x["unit"] for x in baris)
        hasil = _ambil.alokasi_blok_produksi(
            [{"uid": x["uid"], "lokasi": x["lokasi"], "posisi": x["posisi"], "terhalang": x["terhalang"],
              "lot": x["lot"], "tgl_sort": _tgl_bongkaran(x["lot"]), "palet": x["palet"], "pecahan": x["pecahan"]}
             for x in baris],
            total, upp,
        )
        for x in baris:
            h = hasil.get(x["uid"])
            x["urut"] = (h["urutan_blok"], x["posisi"]) if h else (10 ** 6, x["posisi"])
    else:
        for x in baris:
            x["urut"] = (x["terhalang"], x["lokasi"])
    baris.sort(key=lambda x: x["urut"])
    # 1 lorong = 1 sisi ambil (sama dengan instruksi Outbound): mengikuti lot yang pertama diambil di lorong itu
    sisi_lorong = {}
    for x in baris:
        x["sisi"] = sisi_lorong.setdefault(x["lokasi"], x["sisi"])
    return baris


# ----------------------------------------------------------------------------------------------
# MUAT TAMBAHAN (order yang masuk setelah jadwal dibuat) & VERIFIKASI QC LISAN
#   [TAMBAHAN: CSD Rina | Op Agung | 28/12 22:10]      -> order tambahan, dibuat dari Outbound / Admin
#   [LISAN: Dewi | Op Agung | 28/12 22:15]             -> QC memeriksa langsung, COA terkunci
#   [LISAN SAH: Dewi | Rina (QC Outgoing) 29/12 07:00] -> sudah disahkan di aplikasi QC
# ----------------------------------------------------------------------------------------------
_POLA_TAMBAHAN = re.compile(r"\[TAMBAHAN:\s*([^\]]*)\]", re.IGNORECASE)
_POLA_LISAN = re.compile(r"\[LISAN:\s*([^\]]*)\]", re.IGNORECASE)


def _isi_tag(*bagian) -> str:
    return " | ".join(re.sub(r"\s+", " ", re.sub(r"[\[\]|]", " ", str(x or ""))).strip() or "-" for x in bagian)


def buat_tag_tambahan(csd: str, pembuat: str, waktu: str) -> str:
    return f"[TAMBAHAN: {_isi_tag('CSD ' + str(csd or '-').strip(), pembuat, waktu)}]"


def baca_tambahan(catatan: str) -> dict:
    """{} bila bukan order tambahan; selain itu {'csd', 'oleh', 'waktu'} dari tag terakhir."""
    m = _POLA_TAMBAHAN.findall(str(catatan or ""))
    if not m:
        return {}
    b = [x.strip() for x in m[-1].split("|")] + ["", "", ""]
    return {"csd": re.sub(r"^CSD\s*", "", b[0]).strip(" -"), "oleh": b[1], "waktu": b[2]}


def buat_tag_lisan(qc: str, operator: str, waktu: str) -> str:
    return f"[LISAN: {_isi_tag(qc, 'Op ' + str(operator), waktu)}]"


def baca_lisan(catatan: str) -> dict:
    """Verifikasi lisan yang BELUM disahkan QC di aplikasi: {'qc', 'oleh', 'waktu'} atau {}."""
    m = _POLA_LISAN.findall(str(catatan or ""))
    if not m:
        return {}
    b = [x.strip() for x in m[-1].split("|")] + ["", "", ""]
    return {"qc": b[0], "oleh": b[1], "waktu": b[2]}


def sahkan_lisan(catatan: str, pic: str) -> str:
    return _POLA_LISAN.sub(lambda m: f"[LISAN SAH: {_isi_tag(m.group(1).split('|')[0], pic)}]", str(catatan or ""))


def nama_truk_berikutnya(nama: str, sudah: list) -> str:
    """Truk tambahan setelah jadwal pertama tersimpan: "CS2 Sukabumi" sudah ada -> "CS2 Sukabumi 2"."""
    dasar = re.sub(r"\s+\d{1,2}$", "", str(nama or "").strip())
    pakai = [1]
    for x in sudah:
        m = re.fullmatch(re.escape(dasar) + r"(?:\s+(\d{1,2}))?", str(x or "").strip(), flags=re.IGNORECASE)
        if m:
            pakai.append(int(m.group(1) or 1))
    return f"{dasar} {max(pakai) + 1}"


def lot_dipesan_lain(jadwal: list, pn: str, upp: int, stok_lot: dict, kecuali=(), sejak=None) -> tuple:
    """
    Bagian lot yang sudah di-approve QC untuk customer lain tetapi belum dimuat.
    jadwal: [{id, pn, cust, tgl (date|None), status, qty_p, qty_d, real_p, real_d, approved: [lot, ...]}]
    Return ({lot: unit}, {lot: [customer]}).
    """
    sisa, dipesan, milik = dict(stok_lot), {}, {}
    for j in sorted(jadwal, key=lambda x: (str(x.get("tgl") or "9999"), x.get("id") or 0)):
        if j.get("id") in kecuali or str(j.get("pn")).upper() != str(pn).upper():
            continue
        if str(j.get("status")).upper() in ("COMPLETED", "CANCELLED", "BATAL", "IN_STAGING"):
            continue
        if sejak and j.get("tgl") and j["tgl"] < sejak:
            continue
        butuh = (int(j.get("qty_p") or 0) - int(j.get("real_p") or 0)) * upp + int(j.get("qty_d") or 0) - int(j.get("real_d") or 0)
        for lot in j.get("approved") or []:
            if butuh <= 0:
                break
            ambil = min(butuh, sisa.get(lot, 0))
            if ambil > 0:
                sisa[lot] -= ambil
                butuh -= ambil
                dipesan[lot] = dipesan.get(lot, 0) + ambil
                milik.setdefault(lot, [])
                if j.get("cust") not in milik[lot]:
                    milik[lot].append(j.get("cust"))
    return dipesan, milik


def saran_rak(records: list, pn: str, upp: int, butuh: int, jadwal: list = (), kecuali=(), sejak=None, boleh=None, lewati_lot=()) -> dict:
    """
    Rak yang disarankan untuk order tambahan, urutan ambil sama dengan Outbound. Lot yang sudah disiapkan untuk
    customer lain dilewati; dipakai hanya bila stok lain tidak cukup (ditandai).
    Return {"baris": [{lokasi, sisi, lot, unit, dipakai_juga: [cust]}], "lots": [...], "kurang": unit}
    """
    baris = [x for x in stok_rak_item(records, pn, upp, boleh) if x["lot"] not in set(lewati_lot)]
    stok_lot = {}
    for x in baris:
        stok_lot[x["lot"]] = stok_lot.get(x["lot"], 0) + x["unit"]
    dipesan, milik = lot_dipesan_lain(list(jadwal), pn, upp, stok_lot, kecuali, sejak)
    hasil, sisa_butuh, tertahan = [], int(butuh or 0), []
    for x in baris:
        tahan = min(x["unit"], dipesan.get(x["lot"], 0))
        if tahan:
            dipesan[x["lot"]] -= tahan
            tertahan.append((x, tahan))
        ambil = min(sisa_butuh, x["unit"] - tahan)
        if ambil > 0:
            hasil.append({"lokasi": x["lokasi"], "sisi": x["sisi"], "lot": x["lot"], "unit": ambil, "dipakai_juga": []})
            sisa_butuh -= ambil
    for x, tahan in tertahan:
        ambil = min(sisa_butuh, tahan)
        if ambil > 0:
            hasil.append({"lokasi": x["lokasi"], "sisi": x["sisi"], "lot": x["lot"], "unit": ambil, "dipakai_juga": milik.get(x["lot"], [])})
            sisa_butuh -= ambil
    return {"baris": hasil, "lots": list(dict.fromkeys(h["lot"] for h in hasil)), "kurang": sisa_butuh}


def pilih_baris_rencana(baris: list, butuh_unit: int, cadangan: int = 2) -> list:
    """Lokasi berurutan sampai stoknya menutup kebutuhan, ditambah beberapa lokasi cadangan (untuk dipilih QC)."""
    if not baris:
        return []
    out, tot = [], 0
    for x in baris:
        if tot >= butuh_unit > 0 or (butuh_unit <= 0 and out):
            break
        out.append(x)
        tot += x["unit"]
    sisa = baris[len(out):len(out) + max(0, int(cadangan or 0))]
    return out + sisa


# ----------------------------------------------------------------------------------------------
# GAMBAR PNG
# ----------------------------------------------------------------------------------------------
WARNA_HEADER = (255, 192, 0)          # oranye judul (seperti Excel)
WARNA_BLOK = [(255, 204, 255), (255, 255, 102), (102, 255, 255), (198, 239, 206),
              (252, 228, 214), (189, 215, 238), (226, 239, 218), (217, 210, 233)]
WARNA_GARIS = (0, 0, 0)


def _font(size: int):
    from PIL import ImageFont
    for nama in ("DejaVuSans.ttf", "Arial.ttf", "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(nama, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _aman(teks) -> str:
    """Buang emoji / simbol yang tidak ada di font server supaya tidak menjadi kotak kosong di gambar."""
    t = str(teks).replace("→", "->").replace("⚠", "!").replace("\ufe0f", "")
    return re.sub(r"\s+", " ", re.sub(r"[^\u0020-\u00ff\u2013\u2014\u2022\u2026]", "", t)).strip()


def _lebar(draw, teks, font) -> int:
    try:
        return int(draw.textlength(str(teks), font=font))
    except Exception:
        return len(str(teks)) * 8


def _potong(draw, teks, font, maks) -> str:
    teks = str(teks)
    if _lebar(draw, teks, font) <= maks:
        return teks
    while teks and _lebar(draw, teks + "…", font) > maks:
        teks = teks[:-1]
    return teks + "…"


def gabung_blok_per_produk(blok_list: list) -> list:
    """
    Blok dengan "kunci" sama (produk & keputusan QC sama) digabung: header semua customer di atas, satu daftar lokasi.
    Baris boleh berisi elemen ke-4 {"unit", "upp", "sat"}: lokasi & lot yang sama dijumlahkan; tanpa itu cukup ditulis sekali.
    """
    grup, urut = {}, []
    for i, b in enumerate(blok_list):
        k = b.get("kunci") or ("_", i)
        if k not in grup:
            grup[k] = []
            urut.append(k)
        grup[k].append(b)
    hasil = []
    for k in urut:
        isi = grup[k]
        if len(isi) == 1:
            hasil.append(isi[0])
            continue
        luar, rak, produksi, catatan = [], {}, None, []
        for b in isi:
            for r in b["baris"]:
                info = r[3] if len(r) > 3 else {}
                if info.get("jenis") == "luar":
                    luar.append((r[0], f"{r[1]} ({b['customer']})", r[2]))
                elif info.get("jenis") == "produksi":
                    produksi = dict(info, unit=info["unit"] + (produksi["unit"] if produksi else 0))
                elif (r[0], r[1]) not in rak:
                    rak[(r[0], r[1])] = [r[2], dict(info)]
                elif info.get("unit"):
                    rak[(r[0], r[1])][1]["unit"] += info["unit"]
            if b.get("catatan") and b["catatan"] not in catatan:
                catatan.append(b["catatan"])

        def _teks(q, info):
            if not info.get("unit"):
                return q
            p, d = divmod(info["unit"], info["upp"]) if info.get("upp") else (0, info["unit"])
            return fmt_qty(p, d, info.get("sat", ""))

        baris = luar + [(lo, lt, _teks(q, info)) for (lo, lt), (q, info) in rak.items()]
        if produksi:
            baris.append(("Produksi", "HASIL PRODUKSI", _teks("", produksi)))
        cat_qc = {b.get("catatan_qc") or "" for b in isi}
        if len(cat_qc) == 1:
            cat_qc = cat_qc.pop()
        else:
            cat_qc = [f"{b['customer']}: {b['catatan_qc']}" for b in isi if b.get("catatan_qc")]
        hasil.append(dict(isi[0], catatan_qc=cat_qc, kepala=[(b["customer"], b["qty"]) for b in isi], baris=baris, catatan=catatan))
    return hasil


def gambar_plot_png(blok_list: list, judul: str, subjudul: str = "", cap: str = "", warna_cap=(0, 128, 0)) -> bytes:
    """
    blok_list: [{"customer", "qty", "produk", "warna_idx", "baris": [(lokasi, lot, qty)], "catatan": ""}]
    Return bytes PNG (2 kolom blok, seperti plot yang dibagikan di grup).
    """
    from PIL import Image, ImageDraw

    f_judul, f_head, f_isi, f_kecil = _font(30), _font(22), _font(20), _font(16)
    LB, TINGGI_H, TINGGI_R, PAD, JARAK = 700, 40, 34, 24, 22
    kol_w = (190, 300, 210)

    blok_list = gabung_blok_per_produk(blok_list)

    def kepala(b):
        return b.get("kepala") or [(b["customer"], b["qty"])]

    def daftar_catatan(b, nama="catatan"):
        c = b.get(nama)
        return c if isinstance(c, list) else ([c] if c else [])

    def tinggi_blok(b):
        return TINGGI_H * (1 + len(kepala(b))) + TINGGI_R * (max(1, len(b["baris"])) + len(daftar_catatan(b))
                                                          + len(daftar_catatan(b, "catatan_qc")))

    kolom = [[], []]
    tinggi = [0, 0]
    for b in blok_list:
        i = 0 if tinggi[0] <= tinggi[1] else 1
        kolom[i].append(b)
        tinggi[i] += tinggi_blok(b) + JARAK
    atas = PAD + 46 + (30 if subjudul else 0) + (44 if cap else 0) + 10
    H = atas + max(tinggi + [TINGGI_H]) + PAD
    W = PAD * 3 + LB * 2
    img = Image.new("RGB", (W, H), "white")
    dr = ImageDraw.Draw(img)

    y = PAD
    dr.text((PAD, y), judul, fill="black", font=f_judul, stroke_width=1, stroke_fill="black")
    y += 46
    if subjudul:
        dr.text((PAD, y), subjudul, fill=(80, 80, 80), font=f_kecil)
        y += 30
    if cap:
        w_cap = _lebar(dr, cap, f_head) + 30
        dr.rectangle([PAD, y, PAD + w_cap, y + 36], fill=warna_cap)
        dr.text((PAD + 15, y + 7), cap, fill="white", font=f_head, stroke_width=1, stroke_fill="white")
        y += 44

    def sel(x0, y0, w, h, teks, isi, font, tebal=False, rata="kiri", warna_teks="black"):
        dr.rectangle([x0, y0, x0 + w, y0 + h], fill=isi, outline=WARNA_GARIS, width=1)
        ukuran = getattr(font, "size", 20)
        while ukuran > 14 and _lebar(dr, _aman(teks), font) > w - 12:  # teks panjang: kecilkan huruf dulu
            ukuran -= 1
            font = _font(int(ukuran))
        t = _potong(dr, _aman(teks), font, w - 12)
        tw = _lebar(dr, t, font)
        tx = x0 + 6 if rata == "kiri" else x0 + (w - tw) // 2
        ty = y0 + (h - font.size) // 2 - 1 if hasattr(font, "size") else y0 + 8
        dr.text((tx, ty), t, fill=warna_teks, font=font, stroke_width=1 if tebal else 0, stroke_fill=warna_teks)

    for i_k, isi_kolom in enumerate(kolom):
        x = PAD + i_k * (LB + PAD)
        yy = atas
        for b in isi_kolom:
            w_cust = int(LB * 0.68)
            for nama_c, qty_c in kepala(b):
                sel(x, yy, w_cust, TINGGI_H, nama_c, WARNA_HEADER, f_head, True, "tengah")
                sel(x + w_cust, yy, LB - w_cust, TINGGI_H, qty_c, WARNA_HEADER, f_head, True, "tengah")
                yy += TINGGI_H
            sel(x, yy, LB, TINGGI_H, b["produk"], WARNA_HEADER, f_head, True, "tengah")
            yy += TINGGI_H
            for teks_c in daftar_catatan(b, "catatan_qc"):
                sel(x, yy, LB, TINGGI_R, f"CATATAN QC: {teks_c}", "white", f_isi, True, "tengah", (200, 0, 0))
                yy += TINGGI_R
            warna = WARNA_BLOK[int(b.get("warna_idx", 0)) % len(WARNA_BLOK)]
            rows = b["baris"] or [("-", "Belum ada stok di rak", "-")]
            for lok, lot, qty in (r[:3] for r in rows):
                sel(x, yy, kol_w[0], TINGGI_R, lok, warna, f_isi)
                sel(x + kol_w[0], yy, kol_w[1], TINGGI_R, lot, warna, f_isi, rata="tengah")
                sel(x + kol_w[0] + kol_w[1], yy, LB - kol_w[0] - kol_w[1], TINGGI_R, qty, warna, f_isi, rata="tengah")
                yy += TINGGI_R
            for teks_c in daftar_catatan(b):
                sel(x, yy, LB, TINGGI_R, teks_c, (255, 235, 235), f_kecil, warna_teks=(180, 0, 0))
                yy += TINGGI_R
            yy += JARAK

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
