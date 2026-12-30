# cek_master.py — CEK MASTER PRODUK (dipakai rx_2d, menu "Cek Master Produk")
# Admin Warehouse mencentang produk yang sudah cocok dengan kemasan di lapangan, atau mengubah datanya.
#   - Koreksi TIDAK langsung mengubah Master_Produk.csv: angka master dipakai semua aplikasi untuk menghitung pcs,
#     jadi administrator RMS memeriksa, mengunduh file master baru, lalu menggantinya di repo.
#   - Disimpan di tabel wms_app_state, 1 baris per Part Number (state_key "master:<PN>").
#   - Setelah master diganti, koreksi yang sudah sama dengan master otomatis dianggap selesai.
import catatan_error as _err
import re
from datetime import datetime, timedelta, timezone

import pandas as pd
import streamlit as st

import aturan_kemasan as _ak

TBL_STATE = "wms_app_state"
PREFIKS = "master:"
FILE_MASTER = "Master_Produk.csv"
KATEGORI = ["Preform", "Bottle", "Cup Natural", "Cup Color", "Cup Printing", "Cap"]
K_PALET, K_NAMA, K_PN = "Isi 1 Pallet (pcs)", "Nama Barang", "Part Number"


# ----------------------------------------------------------
# ATURAN (tanpa streamlit)
# ----------------------------------------------------------
def _s(v) -> str:
    try:
        if v is None or pd.isna(v):
            return ""
    except (TypeError, ValueError):
        pass
    return " ".join(str(v).split())


def _i(v) -> int:
    n = pd.to_numeric(v, errors="coerce")
    return 0 if pd.isna(n) else int(round(float(n)))


def kategori_produk(pn: str, nama: str) -> str:
    n, kode = _s(nama).upper(), _ak.kode_inti(pn)[3:5]
    if _ak.is_luar_rak(pn) or re.search(r"\b(BOTTLE|BOTOL)\b", n):
        return "Bottle"
    for kata, kat in (("PREFORM", "Preform"), ("CUP PRINTING", "Cup Printing"), ("CUP COLOR", "Cup Color"), ("CUP NATURAL", "Cup Natural")):
        if kata in n:
            return kat
    if re.match(r"CAP\b", n) or kode in ("TP", "TL"):
        return "Cap"
    return {"CP": "Cup Printing", "CC": "Cup Color", "CN": "Cup Natural"}.get(kode, "Preform" if kode.startswith("P") else "Cup Natural")


def tanda_periksa(pn: str, nama: str, palet: int, isi: int) -> str:
    """Kejanggalan yang bisa dibaca dari datanya sendiri; "" bila tidak ada."""
    hasil, sat, inti, n = [], _ak.get_satuan_kemasan(pn).lower(), _ak.kode_inti(pn), _s(nama).upper()
    if palet <= 0 or isi <= 0:
        hasil.append("isi belum lengkap")
    elif palet % isi:
        hasil.append(f"isi palet bukan kelipatan isi {sat}")
    else:
        v = re.search(r"=(\d+)", _ak.varian_palet(pn))
        if v and int(v.group(1)) != palet // isi:
            hasil.append(f"kode {_ak.varian_palet(pn)}, hitungannya {palet // isi} {sat}")
    gr, kd = re.search(r"(\d+(?:[.,]\d+)?)\s*GR", n), re.match(r"^.{3}(CN|CC|CP|PS|PL|PB|TP|TL)\d{2}(\d{3})", inti)
    if gr and kd and abs(float(gr.group(1).replace(",", ".")) - int(kd.group(2)) / 10) > 0.06:
        hasil.append(f"nama {gr.group(1)} gr, kode {int(kd.group(2)) / 10:g} gr")
    if (inti[3:5] == "PS" and "LONG NECK" in n) or (inti[3:5] == "PL" and "SHORT NECK" in n):
        hasil.append("short/long neck beda dengan kode")
    return "; ".join(hasil)


def baca_master(teks: str) -> list:
    """Isi Master_Produk.csv -> [{pn, nama, palet, isi}] (isi = pcs per dus / sak / ball sesuai kemasan PN)."""
    baris = [b.split(";") for b in teks.lstrip("\ufeff").splitlines()]
    if not baris:
        return []
    kol = [k.strip() for k in baris[0]]
    hasil = []
    for b in baris[1:]:
        r = dict(zip(kol, b))
        pn = _ak.bersihkan_part(r.get(K_PN))
        if pn:
            hasil.append({"pn": pn, "nama": _s(r.get(K_NAMA)), "palet": _i(r.get(K_PALET)), "isi": _i(r.get(_ak.kolom_isi_satuan(pn)))})
    return hasil


def _nilai(x: dict) -> dict:
    return {"nama": _s(x.get("nama")), "palet": _i(x.get("palet")), "isi": _i(x.get("isi"))}


def status_produk(master: dict, catatan: dict) -> tuple:
    """
    ("belum" | "dicek" | "koreksi", nilai yang ditampilkan)
    catatan: payload tersimpan {cek, nama, palet, isi, dasar: nilai master saat diperiksa, ...}
    """
    kini = _nilai(master)
    if not catatan:
        return "belum", kini
    usul, dasar = _nilai(catatan), _nilai(catatan.get("dasar") or {})
    if usul == kini:
        return ("dicek" if catatan.get("cek") or dasar != kini else "belum"), kini
    if dasar == kini:
        return "koreksi", usul
    return "belum", kini        # master sudah diganti dengan angka lain -> perlu dicek ulang


def terapkan_ke_csv(teks: str, koreksi: list, baru: list) -> str:
    """Hanya baris yang dikoreksi yang berubah; baris lain, urutan, dan format file tetap."""
    bom, isi = ("\ufeff", teks[1:]) if teks.startswith("\ufeff") else ("", teks)
    nl = "\r\n" if "\r\n" in isi else "\n"
    baris = isi.split(nl)
    kol = [k.strip() for k in baris[0].split(";")]
    peta = {k["pn"]: k for k in koreksi}
    angka = lambda v: str(_i(v))
    for n in range(1, len(baris)):
        b = baris[n].split(";")
        k = peta.get(_ak.bersihkan_part(b[kol.index(K_PN)])) if len(b) >= len(kol) else None
        if k:
            lama = dict(zip(kol, b))
            kolom_isi = _ak.kolom_isi_satuan(k["pn"])
            for nama_kol, baru_v in ((K_NAMA, k["nama"]), (K_PALET, angka(k["palet"])), (kolom_isi, angka(k["isi"]))):
                sama = _s(lama.get(nama_kol)) == baru_v if nama_kol == K_NAMA else _i(lama.get(nama_kol)) == _i(baru_v)
                if not sama:
                    b[kol.index(nama_kol)] = baru_v
            baris[n] = ";".join(b)
    ekor = 0
    while baris and not baris[-1].strip():
        baris.pop()
        ekor += 1
    for k in baru:
        r = {K_PN: k["pn"], K_NAMA: k["nama"], K_PALET: angka(k["palet"]), _ak.kolom_isi_satuan(k["pn"]): angka(k["isi"])}
        baris.append(";".join(r.get(x, "") for x in kol))
    return bom + nl.join(baris) + nl * max(ekor, 1)


# ----------------------------------------------------------
# DATABASE
# ----------------------------------------------------------
def _muat_catatan(supabase) -> dict:
    data = (supabase.table(TBL_STATE).select("*").like("state_key", f"{PREFIKS}%").limit(1000).execute().data or [])
    return {str(r["state_key"])[len(PREFIKS):]: (r.get("payload") or {}) for r in data}


def _simpan_catatan(supabase, isi: dict):
    waktu = datetime.now(timezone.utc).isoformat()
    supabase.table(TBL_STATE).upsert(
        [{"state_key": PREFIKS + pn, "payload": p, "updated_at": waktu} for pn, p in isi.items()], on_conflict="state_key").execute()


def _hapus_catatan(supabase, daftar_pn: list):
    supabase.table(TBL_STATE).delete().in_("state_key", [PREFIKS + pn for pn in daftar_pn]).execute()


# ----------------------------------------------------------
# TAMPILAN
# ----------------------------------------------------------
def _bersihkan_layar():
    for k in ("_cm_catatan", "_cm_dasar"):
        st.session_state.pop(k, None)
    st.session_state["_cm_ke"] = st.session_state.get("_cm_ke", 0) + 1


def _pilih(label, opsi, key, fmt):
    # Label tombol memuat hitungan yang berubah setelah simpan, jadi pilihan terakhir diingat sendiri
    ingat = f"_ingat_{key}"
    awal = st.session_state.get(ingat)
    awal = awal if awal in opsi else opsi[0]
    kw = {"label_visibility": "collapsed", "key": key, "format_func": fmt}
    try:
        hasil = st.segmented_control(label, opsi, default=awal, **kw)
    except AttributeError:
        hasil = st.radio(label, opsi, horizontal=True, index=opsi.index(awal), **kw)
    st.session_state[ingat] = hasil if hasil in opsi else awal
    return st.session_state[ingat]


def _angka(n) -> str:
    return f"{_i(n):,}".replace(",", ".")


def _teks_nilai(pn, v) -> str:
    return f"{v['nama']} · {_angka(v['palet'])}/palet · {_angka(v['isi'])}/{_ak.get_satuan_kemasan(pn).lower()}"


def render_cek_master(supabase, lokasi_rak: dict):
    """lokasi_rak: {part_number: "24B, 10A"} supaya Admin tahu di mana kemasannya bisa dilihat."""
    st.markdown("### 📋 Cek Master Produk")
    try:
        teks = open(FILE_MASTER, "rb").read().decode("utf-8-sig")
        teks_asli = open(FILE_MASTER, "rb").read().decode("utf-8")
        master = {m["pn"]: m for m in baca_master(teks)}
    except Exception as e:
        _err.catat("cek_master.py · render_cek_master", e)
        st.error(f"❌ {FILE_MASTER} tidak terbaca: {e}")
        return
    try:
        if "_cm_catatan" not in st.session_state:
            st.session_state["_cm_catatan"] = _muat_catatan(supabase)
    except Exception as e:
        _err.catat("cek_master.py · render_cek_master", e)
        st.error(f"❌ Data pemeriksaan belum bisa dimuat: {e}. Muat ulang halaman ini.")
        return
    catatan = st.session_state["_cm_catatan"]
    pesan = st.session_state.pop("_cm_pesan", None)
    if pesan:
        st.success(pesan)

    data = []
    for pn, m in master.items():
        stat, v = status_produk(m, catatan.get(pn))
        data.append({"pn": pn, "kat": kategori_produk(pn, m["nama"]), "plant": _ak.kode_plant(pn), "status": stat, **v,
                     "catatan": _s((catatan.get(pn) or {}).get("catatan")), "tanda": tanda_periksa(pn, v["nama"], v["palet"], v["isi"])})
    beres = sum(d["status"] != "belum" for d in data)
    st.progress(beres / max(len(data), 1), text=f"{beres} dari {len(data)} produk sudah dicek")
    st.caption("Cocokkan dengan label dan kemasan. Benar: centang. Salah: ubah datanya di tabel. Lalu simpan.")

    hit = lambda baris: f"{sum(b['status'] != 'belum' for b in baris)}/{len(baris)}"
    kat = _pilih("Kategori", [k for k in KATEGORI if any(d["kat"] == k for d in data)], "cm_kat",
                 lambda k: f"{k} {hit([d for d in data if d['kat'] == k])}")
    d_kat = [d for d in data if d["kat"] == kat]
    plant = _pilih("Plant", ["Semua"] + sorted({d["plant"] for d in d_kat}, key=lambda p: (p != "MJS", p)), f"cm_plant_{kat}",
                   lambda p: f"{p} {hit([d for d in d_kat if p in ('Semua', d['plant'])])}")
    c1, c2 = st.columns([3, 2])
    tampil = c1.radio("Tampilkan", ["Semua", "Belum dicek", "Perlu dilihat", "Dikoreksi"], horizontal=True, key="cm_tampil")
    oleh = _s(c2.text_input("Diperiksa oleh", key="cm_oleh", placeholder="Nama"))
    lolos = {"Semua": lambda d: True, "Belum dicek": lambda d: d["status"] == "belum", "Perlu dilihat": lambda d: bool(d["tanda"]),
             "Dikoreksi": lambda d: d["status"] == "koreksi"}[tampil]
    d_lihat = sorted((d for d in d_kat if plant in ("Semua", d["plant"]) and lolos(d)), key=lambda d: d["nama"].upper())

    satuan = sorted({_ak.get_satuan_kemasan(d["pn"]).lower() for d in d_kat})
    kol_isi = "Isi per " + " / ".join(satuan) + " (pcs)"
    kol_palet = "Isi per palet (pcs)"
    # Isi tabel dibekukan selama belum disimpan, supaya ketikan Admin tidak bergeser
    kunci = f"{kat}|{plant}|{tampil}|{st.session_state.get('_cm_ke', 0)}"
    dasar = st.session_state.setdefault("_cm_dasar", {})
    if kunci not in dasar:
        dasar[kunci] = pd.DataFrame([{
            "Dicek": d["status"] != "belum", "Nama produk": d["nama"], "Part number": d["pn"], kol_palet: d["palet"], kol_isi: d["isi"],
            "Susunan palet": (f"{d['palet'] // d['isi']} {_ak.get_satuan_kemasan(d['pn']).lower()}" if d["isi"] > 0 and not d["palet"] % d["isi"] else "?"),
            "Perlu dilihat": d["tanda"], "Lokasi rak": lokasi_rak.get(d["pn"], "-"), "Catatan": d["catatan"]} for d in d_lihat])
    df = dasar[kunci]
    if df.empty:
        st.info("Tidak ada produk di pilihan ini.")
    else:
        cc = st.column_config
        edit = st.data_editor(
            df, key=f"cm_tabel_{kunci}", hide_index=True, width="stretch", num_rows="fixed",
            height=min(38 + 35 * len(df), 640), disabled=["Part number", "Susunan palet", "Perlu dilihat", "Lokasi rak"],
            column_config={
                "Dicek": cc.CheckboxColumn("Dicek", width="small"), "Nama produk": cc.TextColumn(width="large", required=True),
                kol_palet: cc.NumberColumn(min_value=0, step=1, format="localized"), kol_isi: cc.NumberColumn(min_value=0, step=1, format="localized"),
                "Catatan": cc.TextColumn(help="Untuk hal yang tidak bisa diubah di tabel, misalnya part number salah")})
        simpan, salah = {}, []
        for i in range(len(df)):
            a, b = df.iloc[i], edit.iloc[i]
            lama = (bool(a["Dicek"]), _s(a["Nama produk"]), _i(a[kol_palet]), _i(a[kol_isi]), _s(a["Catatan"]))
            baru = (bool(b["Dicek"]), _s(b["Nama produk"]), _i(b[kol_palet]), _i(b[kol_isi]), _s(b["Catatan"]))
            if lama == baru:
                continue
            pn = a["Part number"]
            kini = _nilai(master[pn])
            if lama[0] and not baru[0] and lama[1:4] == baru[1:4]:     # centang dilepas = koreksi / pemeriksaan dibatalkan
                baru = (False, kini["nama"], kini["palet"], kini["isi"], baru[4])
                simpan[pn] = {"cek": False, **kini, "catatan": baru[4], "dasar": kini}
                continue
            ubah = baru[1:4] != tuple(kini.values())
            if not baru[1].replace(";", "").strip() or ((ubah or baru[0]) and (baru[2] <= 0 or baru[3] <= 0)):
                salah.append(f"**{pn}**: nama dan isi harus terisi")
            elif ubah and baru[2] % baru[3]:
                salah.append(f"**{pn}**: isi palet {_angka(baru[2])} bukan kelipatan {_angka(baru[3])}")
            else:
                simpan[pn] = {"cek": baru[0] or ubah, "nama": baru[1].replace(";", ","), "palet": baru[2], "isi": baru[3], "catatan": baru[4],
                              "dasar": kini}
        if salah:
            st.warning("Belum bisa disimpan. " + "; ".join(salah) + ".")
        n = len(simpan)
        ket = f"💾 SIMPAN {n} PRODUK" if n else "💾 SIMPAN"
        if n and len(oleh) < 3:
            st.caption("Isi nama di **Diperiksa oleh** dulu.")
        if st.button(ket, type="primary", width="stretch", disabled=not n or bool(salah) or len(oleh) < 3, key="cm_simpan"):
            jam = datetime.now(timezone(timedelta(hours=7))).strftime("%d/%m/%Y %H:%M")
            try:
                _simpan_catatan(supabase, {pn: {**p, "oleh": oleh, "waktu": jam} for pn, p in simpan.items()})
            except Exception as e:
                _err.catat("cek_master.py · render_cek_master", e)
                st.error(f"❌ Belum tersimpan: {e}. Tekan simpan lagi.")
                return
            _bersihkan_layar()
            st.session_state["_cm_pesan"] = f"{n} produk tersimpan."
            st.rerun()
        st.caption("Simpan dulu sebelum pindah kategori.")

    _render_produk_baru(supabase, master, catatan, oleh)
    _render_untuk_administrator(supabase, master, catatan, data, teks_asli)
    if st.button("🔄 Muat ulang", key="cm_refresh"):
        _bersihkan_layar()
        st.rerun()


def _produk_baru(master: dict, catatan: dict) -> dict:
    return {pn: c for pn, c in catatan.items() if c.get("baru") and pn not in master}


def _render_produk_baru(supabase, master: dict, catatan: dict, oleh: str):
    with st.expander("➕ Produk belum ada di master"):
        ke = st.session_state.get("_cm_ke", 0)
        pn = _ak.bersihkan_part(st.text_input("Part number", key=f"cm_b_pn_{ke}"))
        nama = _s(st.text_input("Nama produk", key=f"cm_b_nama_{ke}")).replace(";", ",")
        sat = _ak.get_satuan_kemasan(pn).lower() if pn else "dus / sak / ball"
        c1, c2 = st.columns(2)
        palet = _i(c1.number_input("Isi per palet (pcs)", min_value=0, step=1, key=f"cm_b_palet_{ke}"))
        isi = _i(c2.number_input(f"Isi per {sat} (pcs)", min_value=0, step=1, key=f"cm_b_isi_{ke}"))
        salah = ""
        if pn and pn in master:
            salah = "Part number ini sudah ada di master."
        elif pn and not re.match(r"^[A-Z0-9]{3}[A-Z]{2}\d{5,9}[A-Z]( \d+P=\d+[A-Z])?$", pn):
            salah = "Format part number tidak biasa. Contoh: MJSCN0302412D atau CK1CN0302412D 1P=15B."
        elif palet and isi and palet % isi:
            salah = f"Isi palet {_angka(palet)} bukan kelipatan {_angka(isi)}."
        if salah:
            st.warning(salah)
        lengkap = pn and nama and palet and isi and not salah and len(oleh) >= 3
        if len(oleh) < 3:
            st.caption("Isi nama di **Diperiksa oleh** dulu.")
        if st.button("AJUKAN PRODUK", width="stretch", disabled=not lengkap, key="cm_b_simpan"):
            jam = datetime.now(timezone(timedelta(hours=7))).strftime("%d/%m/%Y %H:%M")
            try:
                _simpan_catatan(supabase, {pn: {"baru": True, "cek": True, "nama": nama, "palet": palet, "isi": isi, "catatan": "", "dasar": {}, "oleh": oleh, "waktu": jam}})
            except Exception as e:
                _err.catat("cek_master.py · _render_produk_baru", e)
                st.error(f"❌ Belum tersimpan: {e}. Tekan lagi.")
                return
            _bersihkan_layar()
            st.session_state["_cm_pesan"] = f"{pn} diajukan. Produk bisa dipakai setelah administrator RMS memasukkannya ke master."
            st.rerun()
        for p, c in _produk_baru(master, catatan).items():
            st.markdown(f"⏳ `{p}` {_teks_nilai(p, _nilai(c))} · {c.get('oleh', '-')}, {c.get('waktu', '-')}")


def _render_untuk_administrator(supabase, master: dict, catatan: dict, data: list, teks_asli: str):
    baru = _produk_baru(master, catatan)
    kor = [d["pn"] for d in data if d["status"] == "koreksi"]
    cat_saja = [d for d in data if d["catatan"] and d["status"] != "koreksi"]
    total = len(baru) + len(kor)
    with st.expander(f"📥 Untuk administrator RMS ({total} koreksi)" if total else "📥 Untuk administrator RMS"):
        for d in cat_saja:
            st.markdown(f"📝 `{d['pn']}` {d['nama']}: {d['catatan']} · {(catatan.get(d['pn']) or {}).get('oleh', '-')}")
        if not total:
            st.caption("Belum ada koreksi angka atau nama.")
            return
        st.caption("Hilangkan centang bila koreksinya tidak dipakai. Unduh filenya, lalu ganti Master_Produk.csv di repo. "
                   "Perubahan isi palet juga mengubah hitungan pcs di log lama.")
        df = pd.DataFrame(
            [{"Pakai": True, "Part number": pn, "Sekarang": _teks_nilai(pn, _nilai(master[pn])), "Koreksi": _teks_nilai(pn, _nilai(catatan[pn])),
              "Catatan": _s(catatan[pn].get("catatan")), "Oleh": f"{catatan[pn].get('oleh', '-')}, {catatan[pn].get('waktu', '-')}"} for pn in kor]
            + [{"Pakai": True, "Part number": pn, "Sekarang": "belum ada", "Koreksi": _teks_nilai(pn, _nilai(c)), "Catatan": _s(c.get("catatan")),
                "Oleh": f"{c.get('oleh', '-')}, {c.get('waktu', '-')}"} for pn, c in baru.items()])
        pilih = st.data_editor(df, key=f"cm_admin_{st.session_state.get('_cm_ke', 0)}", hide_index=True, width="stretch",
                               disabled=[c for c in df.columns if c != "Pakai"])
        pakai = [pn for pn, p in zip(pilih["Part number"], pilih["Pakai"]) if p]
        buang = [pn for pn in df["Part number"] if pn not in pakai]
        ambil = lambda daftar: [{"pn": pn, **_nilai(catatan[pn])} for pn in daftar if pn in pakai]
        st.download_button(f"⬇️ UNDUH MASTER BARU ({len(pakai)} perubahan)", terapkan_ke_csv(teks_asli, ambil(kor), ambil(baru)).encode("utf-8"),
                           file_name=FILE_MASTER, mime="text/csv", type="primary", width="stretch", disabled=not pakai, key="cm_unduh")
        if buang and st.button(f"Hapus {len(buang)} koreksi yang tidak dipakai", width="stretch", key="cm_buang"):
            _hapus_catatan(supabase, buang)
            _bersihkan_layar()
            st.session_state["_cm_pesan"] = f"{len(buang)} koreksi dihapus. Produknya kembali menjadi belum dicek."
            st.rerun()
