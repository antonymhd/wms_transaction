"""
MESIN PRODUKSI vs DELIVERY (per hari produksi 06:00-06:00)
==========================================================
Dipakai rx_2d tab "Produksi vs Delivery". Tanpa Streamlit agar mudah diuji.

Sumber data:
  * Produksi : blok laporan "Hasil Produksi" yang di-copy dari Excel (kolom MC ... Penyerahan hasil produksi ke WH).
  * Delivery : blok sheet jadwal CSD (Pelanggan | Spesifikasi | Spesifikasi 1 (ml) | Spesifikasi 2 (gr) | Quantity),
               atau log KELUAR WMS (tabel log_mutasi_rak) yang terikat customer.
Pencocokan teks -> Part Number memakai ml, gram, jenis barang, kata kunci (toleran salah ketik) dan kode T140/T120.
Botol: akhiran L (pengemasan otomatis, dipakai) didahulukan dari E (pengemasan manual, tidak dipakai lagi).
"""
import difflib
import re
from datetime import date, datetime, timedelta

import aturan_kemasan as _ak

KATEGORI_URUT = ["Cup natural", "Cup color", "Cup printing", "Preform", "Botol", "Cap", "Lainnya"]


# ---------------------------------------------------------------- angka & teks
def qty_id(teks):
    """'1.134.000' / '569,100' / '9600' -> int; '-' -> 0; bukan angka -> None."""
    s = str(teks or "").strip()
    if s in ("-", "–", "—"):
        return 0
    d = re.sub(r"[.,\s]", "", s)
    return int(d) if d.isdigit() else None


def _bersih(teks) -> str:
    return re.sub(r"\s+", " ", str(teks or "").replace('"', " ")).strip()


def kunci_teks(teks) -> str:
    return re.sub(r"[^a-z0-9.]", "", str(teks or "").lower().replace(",", "."))


def kunci_csd(produk, ml, gr) -> str:
    """Sama persis dengan rx_2d.kunci_alias_csd -> kamus pencocokan CSD dipakai bersama."""
    return re.sub(r"[^a-z0-9.]", "", f"{produk}{ml}{gr}".lower().replace(",", "."))


def _angka(teks):
    t = str(teks or "").lower().replace(",", ".")
    m_ml = re.search(r"(\d+(?:\.\d+)?)\s*ml", t)
    m_gr = re.search(r"(\d+(?:\.\d+)?)\s*gr", t)
    gr = float(m_gr.group(1)) if m_gr else None
    if gr is None:
        # gram tanpa "gr" (mis. "Abstrak 10.8 Blue"); diameter 70.5 / 73.5 dan ukuran mm diabaikan
        for m in re.finditer(r"(\d{1,2}\.\d{1,2})(?!\d)(?!\s*m[lm])", t):
            v = float(m.group(1))
            if 0.5 <= v <= 30:
                gr = v
                break
    return (float(m_ml.group(1)) if m_ml else None), gr


# ---------------------------------------------------------------- pengurai
_POLA_KAT = re.compile(r"^(PRINTING|PREFORM|BLOW|CUP)\b", re.IGNORECASE)
_POLA_MESIN = re.compile(
    r"^(PRINTING|PREFORM|BLOW|CUP)\s+(MC\s?\d+|FT\d+\w*(\s+NEW)?(\s+\d+\s*cav)?|EM\s+\S+|OPTIMA\s+\d+|RIBO)?\s*",
    re.IGNORECASE,
)


def urai_produksi(teks: str) -> list:
    """[{kat, mesin, teks, pcs}] dari blok laporan Hasil Produksi (tab-separated)."""
    hasil = []
    for baris in str(teks or "").replace("\r", "").split("\n"):
        sel = [x.strip().strip('"') for x in baris.split("\t")]
        if not any(sel):
            continue
        i_q = -1
        for i in range(len(sel) - 1, -1, -1):
            if sel[i] == "":
                continue
            if qty_id(sel[i]) is not None:
                i_q = i
            break
        if i_q < 0:
            continue
        pcs = qty_id(sel[i_q])
        gabung = _bersih(" ".join(x for x in sel[:i_q] if x))
        if not gabung or re.search(r"penyerahan|hasil produksi", gabung, re.IGNORECASE):
            continue
        m_kat = _POLA_KAT.match(gabung)
        desk = _POLA_MESIN.sub("", gabung, count=1)
        desk = re.sub(r"^(Vandam|Longxing)\s*", "", desk, flags=re.IGNORECASE).strip()
        if not desk and not pcs:
            continue
        hasil.append({
            "kat": m_kat.group(1).upper() if m_kat else "",
            "mesin": gabung[: len(gabung) - len(desk)].strip() if desk else gabung,
            "teks": desk or gabung,
            "pcs": pcs or 0,
        })
    return hasil


_POLA_GR = re.compile(r"^\d+(?:[.,]\d+)?\s*gr?$", re.IGNORECASE)
_POLA_ML = re.compile(r"^\d+(?:[.,]\d+)?\s*ml$", re.IGNORECASE)


def urai_jadwal_csd(teks: str, kolom_qty: int = 1) -> list:
    """
    [{customer, produk, ml, gr, teks, pcs, catatan}] dari blok sheet CSD.
    Patokan = sel gram (Spesifikasi 2); kiri: Spesifikasi 1, Spesifikasi Produk, Pelanggan; kanan: Quantity.
    kolom_qty = 1 atau 2 (sheet CSD punya dua kolom Quantity).
    """
    hasil, cust = [], ""
    for baris in str(teks or "").replace("\r", "").split("\n"):
        sel = [x.strip().strip('"') for x in baris.split("\t")]
        if not any(sel):
            continue
        idx = next((i for i, v in enumerate(sel) if _POLA_GR.match(v)), None)
        if idx is None:
            i_ml = next((i for i, v in enumerate(sel) if _POLA_ML.match(v)), None)
            idx = i_ml + 1 if i_ml is not None else None
        if idx is None or idx < 2:
            isi = _bersih(" ".join(v for v in sel if v))
            if hasil and isi and not re.search(r"pelanggan|spesifikasi|quantity", isi, re.IGNORECASE):
                hasil[-1]["catatan"] = (hasil[-1]["catatan"] + "; " + isi).strip("; ")
            continue
        produk, ml, gr = sel[idx - 2], sel[idx - 1], sel[idx]
        c = sel[idx - 3] if idx >= 3 else ""
        qs = [q for q in (qty_id(v) for v in sel[idx + 1: idx + 5]) if q]
        if not produk or not qs:
            continue
        pcs = qs[kolom_qty - 1] if len(qs) >= kolom_qty else qs[0]
        if c:
            cust = c
        hasil.append({
            "customer": c or cust, "produk": produk, "ml": ml, "gr": gr,
            "teks": _bersih(f"{produk} {ml} {gr}"), "pcs": pcs, "catatan": "",
        })
    return hasil


# ---------------------------------------------------------------- pencocokan
_STOP = {
    "cup", "amdk", "sak", "box", "dus", "ml", "gr", "new", "dia", "mm", "sisa", "space", "stok", "cav",
    "vandam", "longxing", "printing", "preform", "blow", "botol", "bottle", "the", "and", "dan", "before",
    "em", "optima", "ribo", "all", "md", "pcs", "natural",
}
_SINONIM = {"sn": "shortneck", "ln": "longneck", "cler": "clear"}


def _jenis(t: str, kat: str = "") -> str:
    if re.search(r"preform|\bpf\b", t) or kat == "PREFORM":
        return "preform"
    if re.search(r"botol|bottle", t) or kat == "BLOW":
        return "bottle"
    if re.search(r"\bcap\b|tutup", t):
        return "cap"
    if "printing" in t or kat == "PRINTING":
        return "printing"
    if re.search(r"\bcup\b", t) or kat == "CUP":
        return "cup"
    return ""


def _mirip(w: str, rapat: str) -> float:
    if len(w) < 5 or not rapat:
        return 0.0
    return max(
        (difflib.SequenceMatcher(None, w, rapat[i:i + len(w)]).ratio() for i in range(0, max(1, len(rapat) - len(w) + 1))),
        default=0.0,
    )


def kandidat_pn(teks: str, master_list: list, kat_baris: str = "") -> list:
    """[(skor, pn, nama)] urut terbaik dulu. master_list = [(pn, nama)]."""
    t = str(teks or "").lower().replace(",", ".")
    ml, gr = _angka(t)
    jenis = _jenis(t, kat_baris)
    kode_t = set(re.findall(r"\bt\s?(\d{2,3})\b", t))
    kata = []
    for w in re.findall(r"[a-z0-9]+", t):
        if (len(w) < 2 or w.isdigit() or re.fullmatch(r"\d+(ml|gr|mm|m)", w) or re.fullmatch(r"mc\d+", w)
                or w.startswith("ft") and w[2:3].isdigit() or w in _STOP):
            continue
        w = _SINONIM.get(w, w)
        if w not in kata:
            kata.append(w)
    sak, box = bool(re.search(r"\bsak\b", t)), bool(re.search(r"\b(box|dus)\b", t))

    out = []
    for pn, nama in master_list:
        nm = str(nama).lower().replace(",", ".")
        if jenis == "preform" and "preform" not in nm:
            continue
        if jenis == "bottle" and "bottle" not in nm:
            continue
        if jenis == "cap" and not re.search(r"\bcap\b", nm):
            continue
        if jenis == "printing" and "printing" not in nm:
            continue
        if jenis == "cup" and ("cup" not in nm or "printing" in nm):
            continue
        m_ml, m_gr = _angka(nm)
        if ml is not None and (m_ml is None or abs(m_ml - ml) > 0.01):
            continue
        if gr is not None and (m_gr is None or abs(m_gr - gr) > 0.001):
            continue
        rapat = re.sub(r"[^a-z0-9]", "", nm)
        skor = 0.0
        for w in kata:
            if w in rapat:
                skor += 1.0
            else:
                r = _mirip(w, rapat)
                if r >= 0.8:
                    skor += r
        kode_nm = set(re.findall(r"\bt\s?(\d{2,3})\b", nm))
        if kode_t and (kode_t & kode_nm):
            skor += 2
        elif kode_t and kode_nm:
            continue
        elif kode_nm and not kode_t:
            skor -= 1
        huruf = _ak.huruf_kemasan(pn)
        if sak and huruf == "C":
            skor += 1
        if box and huruf == "D":
            skor += 1
        if huruf == "L":
            skor += 0.6  # botol pengemasan otomatis (dipakai); E = manual, tidak dipakai lagi
        if " 1p=" in f" {nm}" or " 1P=" in f" {pn}":
            skor -= 0.5
        skor -= 0.01 * len(nm)
        out.append((skor, pn, nama))
    out.sort(key=lambda x: (-x[0], x[1]))
    return out


def status_cocok(kand: list):
    """(pn_terpilih, status_teks)."""
    if not kand:
        return "", "❌ Belum cocok"
    if len(kand) == 1 or kand[0][0] - kand[1][0] >= 0.5:
        return kand[0][1], "🟡 Tebakan"
    n = sum(1 for k in kand if kand[0][0] - k[0] < 0.5)
    return kand[0][1], f"🟡 {n} kandidat mirip"


# ---------------------------------------------------------------- WMS & waktu
def is_pengiriman(row: dict) -> bool:
    """Sama dengan laporan_pengiriman.is_transaksi_pengiriman: hanya KELUAR yang terikat customer."""
    arus = str(row.get("arus") or "").strip().upper()
    jenis = str(row.get("jenis_transaksi") or "").strip().upper()
    tujuan = str(row.get("tujuan_kategori") or "").strip().upper()
    if arus != "KELUAR":
        return False
    if any(k in jenis for k in ("WIP", "ERROR CORRECTION", "REVERSAL", "KOREKSI", "BELUM TERJADWAL", "RELOKASI", "UNDO", "JADWAL", "HOLD")):
        return False
    if re.search(r"\bEC\b", jenis):
        return False
    if not tujuan or tujuan in ("-", "OUT", "WIP", "EC"):
        return False
    return not tujuan.startswith(("OUT (", "WIP", "EC:", "EC ", "KOREKSI", "REVERSAL", "POOL:", "JADWAL", "BATAL JADWAL", "UNDO", "OKE SORTIR", "HOLD"))


def jendela_hari_produksi(tgl: date):
    """(mulai, selesai) WIB untuk hari produksi tgl: 06:00 tgl s/d 06:00 hari berikutnya."""
    mulai = datetime.combine(tgl, datetime.min.time()) + timedelta(hours=6)
    return mulai, mulai + timedelta(days=1)


# ---------------------------------------------------------------- konversi & rekap
def kategori(pn: str, nama: str) -> str:
    t = str(nama or "").lower()
    if "preform" in t:
        return "Preform"
    if "bottle" in t or _ak.is_luar_rak(pn):
        return "Botol"
    if "printing" in t:
        return "Cup printing"
    if re.search(r"\bcap\b", t):
        return "Cap"
    if "color" in t or "colour" in t or ("mountea" in t and re.search(r"2[.,]9|3[.,]1", t)):
        return "Cup color"
    if "cup" in t:
        return "Cup natural"
    return "Lainnya"


def konversi(pcs: float, isi_palet: float, isi_unit: float, satuan: str) -> str:
    """pcs -> '22P + 7 dus + 300 pcs'."""
    pcs = int(round(pcs or 0))
    if pcs <= 0:
        return "0"
    if not isi_palet or isi_palet <= 0:
        return f"{pcs:,} pcs".replace(",", ".")
    p, sisa = divmod(pcs, int(isi_palet))
    u, e = (divmod(sisa, int(isi_unit)) if isi_unit and isi_unit > 0 else (0, sisa))
    bag = [f"{p}P" if p else "", f"{u} {satuan.lower()}" if u else "", f"{e:,} pcs".replace(",", ".") if e else ""]
    return " + ".join(b for b in bag if b) or "0P"


def rekap(baris: list, info_pn) -> list:
    """
    baris: [{"sumber": "Produksi"|"Delivery", "pn", "pcs"}]  (pn kosong / "-" = dilewati)
    info_pn(pn) -> (nama, isi_palet, isi_unit, satuan)
    Return per PN: {pn, nama, kategori, prod, deliv, selisih, palet_prod, palet_deliv, *_teks}, urut kategori.
    """
    agg = {}
    for b in baris:
        pn = str(b.get("pn") or "").strip().upper()
        if not pn or pn == "-" or not b.get("pcs"):
            continue
        a = agg.setdefault(pn, {"pn": pn, "prod": 0, "deliv": 0})
        a["prod" if b.get("sumber") == "Produksi" else "deliv"] += int(b["pcs"])
    hasil = []
    for pn, a in agg.items():
        nama, ip, iu, sat = info_pn(pn)
        sel = a["prod"] - a["deliv"]
        hasil.append({
            **a, "nama": nama, "kategori": kategori(pn, nama), "selisih": sel,
            "palet_prod": a["prod"] / ip if ip else 0.0, "palet_deliv": a["deliv"] / ip if ip else 0.0,
            "prod_teks": konversi(a["prod"], ip, iu, sat), "deliv_teks": konversi(a["deliv"], ip, iu, sat),
            "selisih_teks": ("−" if sel < 0 else "+" if sel > 0 else "") + konversi(abs(sel), ip, iu, sat) if sel else "seimbang",
        })
    hasil.sort(key=lambda r: (KATEGORI_URUT.index(r["kategori"]), -abs(r["selisih"])))
    return hasil
