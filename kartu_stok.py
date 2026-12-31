# kartu_stok.py — KARTU STOK PER RAK (cetak A4 tegak) untuk dicoret & ditulis sisanya di lapangan
#   - 1 kartu = 1 rak, selebar kertas; tinggi kartu mengikuti isi supaya hemat kertas
#   - baris atas = palet paling DEPAN; 1 palet campur 2 lot = 1 baris abu-abu, dihitung 1 palet
#   - 3 kolom "Sisa" untuk barang turun, 1-2 baris kosong untuk barang naik
import html
import re

_LOT = re.compile(r"^\s*(\d)([A-Za-z])(\d)(\d{2})(\d{2})(\d{2})\s*$")
_CAMPUR = re.compile(r"\[CAMPUR 2 LOT:([^\]]+)\]", re.I)
_KOL = (("Mesin", 14), ("Grup", 13), ("Shift", 13), ("Tgl", 13), ("Bln", 13), ("Thn", 13),
        ("Sak/Dus", 22), ("Palet", 19), ("Sisa", 26), ("Sisa", 26), ("Sisa", 26))
T_JUDUL, T_KEPALA, T_ITEM, T_BARIS, T_JARAK, T_HALAMAN = 9.0, 5.4, 6.2, 7.6, 4.5, 275.0  # mm


def _s(v) -> str:
    t = "" if v is None else str(v).strip()
    return "" if t.lower() in ("nan", "none", "<na>") else t


def _int(v) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _huruf(satuan: str) -> str:
    return {"sak": "S", "dus": "D"}.get(_s(satuan).lower(), (_s(satuan) or "D")[:1].upper())


def susun(records: list, satuan_dari_pn) -> list:
    """[{nama, pn, lot: [baris]}]; baris = {lot: [(lot, 'isi')], palet, qty, sat, pcs, campur}. Urut palet 1 = depan."""
    item = []
    for r in sorted(records, key=lambda x: _int(x.get("Pallet Ke"))):
        pn = _s(r.get("Part Number")).upper()
        if not pn:
            continue
        if not item or item[-1]["pn"] != pn:
            item.append({"pn": pn, "nama": _s(r.get("Nama Produk")) or pn, "lot": []})
        baris, sat = item[-1]["lot"], _huruf(satuan_dari_pn(pn))
        lot, ket = _s(r.get("Lot Number")), _s(r.get("Keterangan"))
        m_p, m_e = re.search(r"Pecahan\s*:\s*(\d+)", ket, re.I), re.search(r"Eceran\s*:\s*(\d+)", ket, re.I)
        pecah = bool(m_p or m_e)
        qty, pcs = (int(m_p.group(1)) if m_p else 0), (int(m_e.group(1)) if m_e else 0)
        tag = _CAMPUR.search(_s(r.get("Catatan")))
        bagian = [x.rsplit("=", 1) for x in re.split(r"\s*[+|]\s*", tag.group(1).strip()) if "=" in x] if tag else []
        if len(bagian) < 2 and "+" in lot:
            bagian = [(x.strip(), "") for x in lot.split("+")]
        if len(bagian) >= 2:
            baris.append({"lot": [(_s(a), f"{_s(q)}{sat}" if _s(q) else "") for a, q in bagian[:2]],
                          "palet": 0 if pecah else 1, "qty": qty, "sat": sat, "pcs": pcs, "campur": True})
            continue
        akhir = baris[-1] if baris and not baris[-1]["campur"] and baris[-1]["lot"][0][0] == lot else None
        if pecah:
            if akhir and not akhir["qty"] and not akhir["pcs"]:
                akhir["qty"], akhir["pcs"] = qty, pcs
            else:
                baris.append({"lot": [(lot, "")], "palet": 0, "qty": qty, "sat": sat, "pcs": pcs, "campur": False})
        elif akhir:
            akhir["palet"] += 1
        else:
            baris.append({"lot": [(lot, "")], "palet": 1, "qty": 0, "sat": sat, "pcs": 0, "campur": False})
    return item


def _teks_qty(b: dict) -> str:
    return " + ".join(x for x in (f"{b['qty']}{b['sat']}" if b["qty"] else "", f"{b['pcs']}pcs" if b["pcs"] else "") if x)


def _tinggi(item: list, kosong: int) -> float:
    return T_JUDUL + T_KEPALA + sum(T_ITEM + T_BARIS * len(i["lot"]) for i in item) + T_BARIS * kosong


def perkiraan_halaman(rak_list: list) -> int:
    hal, sisa = 0, 0.0
    for _, item, penuh in rak_list:
        t = _tinggi(item, 1 if penuh else 2)
        if hal == 0 or t > sisa:
            hal, sisa = hal + 1, T_HALAMAN
        sisa -= t + T_JARAK
    return hal


def _kartu(nama_rak: str, item: list, penuh: bool, waktu: str) -> str:
    e = lambda v: html.escape(_s(v))
    palet, pecahan, tr = 0, {}, []
    for it in item:
        tr.append(f"<tr class='it'><td colspan='11'><div>{e(it['nama'])}</div></td></tr>")
        for b in it["lot"]:
            palet += b["palet"]
            if b["qty"]:
                pecahan[b["sat"]] = pecahan.get(b["sat"], 0) + b["qty"]
            urai = [_LOT.match(a) for a, _ in b["lot"]]
            if all(urai):
                sel = "".join("<td>" + "<br>".join(e(u.group(i).upper()) for u in urai) + "</td>" for i in range(1, 7))
            else:
                sel = "<td colspan='6'>" + "<br>".join(e(a) or "-" for a, _ in b["lot"]) + "</td>"
            isi = "<br>".join(e(q) for _, q in b["lot"]) if b["campur"] and b["palet"] else _teks_qty(b)
            tr.append(f"<tr class='{'cp' if b['campur'] else ''}'>{sel}<td class='q{" kc" if len(isi) > 6 and not b['campur'] else ''}'>{isi}</td>"
                      f"<td class='p'>{b['palet'] or '-'}</td><td class='k'></td><td class='k'></td><td class='k'></td></tr>")
    tr += ["<tr>" + "<td></td>" * 11 + "</tr>"] * (1 if penuh else 2)
    total = f"{palet} palet" + "".join(f" + {v}{k}" for k, v in pecahan.items())
    return (
        f"<div class='kartu'><div class='jd'><b class='rk'>{e(nama_rak)}</b><span class='wk'>Dicetak {e(waktu)}</span><b class='tt'>{total}</b></div>"
        "<table><colgroup>" + "".join(f"<col style='width:{w / 1.98:.2f}%'>" for _, w in _KOL) + "</colgroup>"
        "<tr class='kp'>" + "".join(f"<th>{k}</th>" for k, _ in _KOL) + "</tr>" + "".join(tr) + "</table></div>"
    )


def render_html(rak_list: list, waktu: str) -> str:
    """rak_list = [(nama rak, susun(...), penuh?), ...]"""
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Kartu Stok</title><style>
* {{ box-sizing:border-box; }}
body {{ font-family:Arial,Helvetica,sans-serif; color:#000; background:#fff; margin:0 auto; width:198mm;
        -webkit-print-color-adjust:exact; print-color-adjust:exact; }}
.bar {{ display:flex; justify-content:space-between; align-items:center; padding:8px 0; }}
.bar button {{ background:#0f172a; color:#fff; border:0; border-radius:4px; padding:8px 16px; font-weight:bold; cursor:pointer; }}
.ket {{ font-size:8.5pt; margin:0 0 2mm; }}
.kartu {{ border:1.3pt solid #000; margin-bottom:{T_JARAK}mm; break-inside:avoid; page-break-inside:avoid; }}
.jd {{ height:{T_JUDUL}mm; display:flex; align-items:center; padding:0 1.5mm; }}
.rk {{ font-size:21pt; line-height:1; }} .wk {{ font-size:8pt; margin-left:4mm; }} .tt {{ font-size:13pt; margin-left:auto; }}
table {{ width:100%; border-collapse:collapse; table-layout:fixed; }}
td,th {{ border:.45pt solid #000; padding:0; text-align:center; vertical-align:middle; overflow:hidden; }}
tr>:first-child {{ border-left:0; }} tr>:last-child {{ border-right:0; }} tr:last-child td {{ border-bottom:0; }}
tr {{ height:{T_BARIS}mm; font-size:12.5pt; line-height:1; }}
tr.kp {{ height:{T_KEPALA}mm; }} .kp th {{ background:#d9d9d9; font-size:9.5pt; }}
tr.it {{ height:{T_ITEM}mm; }} .it td {{ text-align:left; padding:0 1.5mm; }}
.it div {{ font-weight:bold; font-size:11.5pt; white-space:nowrap; overflow:hidden; font-family:"Arial Narrow",Arial,sans-serif; }}
.q {{ font-weight:bold; }} .kc {{ font-size:9.5pt; }} .p {{ font-weight:bold; font-size:15pt; }}
.cp td {{ background:#e6e6e6; font-size:9.5pt; line-height:1.05; }} .cp td.p {{ font-size:15pt; }} .cp td.k {{ background:#fff; }}
@page {{ size:A4 portrait; margin:8mm 6mm; }}
@media print {{ .bar {{ display:none; }} }}
</style></head><body>
<div class="bar"><b>{len(rak_list)} rak</b><button onclick="window.print()">🖨️ Cetak / Simpan PDF</button></div>
<div class="ket">Baris atas = depan. Abu-abu = 1 palet campur 2 lot. Barang turun: tulis di Sisa. Barang naik: tulis di baris kosong.</div>
{"".join(_kartu(n, i, p, waktu) for n, i, p in rak_list)}
</body></html>"""
