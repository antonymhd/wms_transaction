# hold_lot.py — HOLD LOT DI RAK (komplain customer / instruksi QC)
# Dipakai bersama oleh rx_2d (PPIC) dan qc_app (QC). Satu sumber kebenaran: tabel wms_hold_lot.
#   - Lot yang di-hold tidak bisa diplot / di-approve / diambil ke customer (LTOut2, LTOut).
#   - Saat hold dipasang, approval lot itu di jadwal yang masih berjalan dibatalkan otomatis.
#   - Treatment: operator mengambil lewat LTOut dengan tujuan "Hold (ke QC)".
#   - Lepas hold: lot kembali normal (approval QC perlu dilakukan ulang).
import catatan_error as _err
import json
import re
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import streamlit as st

TBL_HOLD = "wms_hold_lot"
TBL_RAK = "uji_coba_rak"
TBL_JADWAL = "jadwal_pengiriman"
TBL_LOG = "log_mutasi_rak"
KOLOM_RAK = ["A", "B", "C", "D", "E", "F", "G"]
STATUS_JADWAL_SELESAI = {"COMPLETED", "CANCELLED", "BATAL", "SELESAI"}
LABEL_HOLD = "HOLD QC"
UMUR_HOLD_CADANGAN = 600  # detik
_HOLD_TERAKHIR = {"rows": None, "jam": 0.0}


def _s(v) -> str:
    if v is None:
        return ""
    try:
        if pd.isna(v):
            return ""
    except (TypeError, ValueError):
        pass
    return str(v).strip()


def _i(v, d=0) -> int:
    n = pd.to_numeric(v, errors="coerce")
    return d if pd.isna(n) else int(round(float(n)))


def bagian_lot(lot_str) -> list:
    """'4B2151226 + 4D3151226' -> ['4B2151226', '4D3151226'] (palet campur ikut ter-hold bila salah satu lotnya di-hold)."""
    return [re.sub(r"\s+", "", p).upper() for p in _s(lot_str).split("+") if re.sub(r"\s+", "", p)]


def _wib():
    return datetime.now(timezone.utc) + timedelta(hours=7)


# ----------------------------------------------------------------- baca
def muat_hold_aktif(sb) -> list:
    """
    Semua hold yang masih aktif.
    Gagal baca TIDAK boleh dianggap "tidak ada hold" (lot komplain bisa lolos ke customer):
    pakai daftar terakhir bila umurnya <= 10 menit; bila tidak ada, halaman berhenti dengan pesan yang jelas.
    """
    try:
        res = sb.table(TBL_HOLD).select("*").eq("aktif", True).order("dibuat_at", desc=True).limit(1000).execute()
        rows = res.data or []
        _HOLD_TERAKHIR.update(rows=rows, jam=time.time())
        return list(rows)
    except Exception as e:
        _err.catat("hold_lot.py · muat_hold_aktif", e)
        if _HOLD_TERAKHIR["rows"] is not None and time.time() - _HOLD_TERAKHIR["jam"] <= UMUR_HOLD_CADANGAN:
            return list(_HOLD_TERAKHIR["rows"])
        st.error("❌ Daftar lot HOLD belum terbaca karena koneksi. Tunggu sebentar, lalu muat ulang halaman ini.")
        st.stop()


def kunci_hold(rows: list) -> set:
    return {(_s(r.get("part_number")).upper(), re.sub(r"\s+", "", _s(r.get("lot_number"))).upper()) for r in rows or []}


def lot_dihold(pn, lot_str, kunci: set) -> bool:
    if not kunci:
        return False
    pn_c = _s(pn).upper()
    return any((pn_c, b) in kunci for b in bagian_lot(lot_str))


def cari_lot_di_rak(sb, lot: str) -> pd.DataFrame:
    """Palet di rak A-G yang memuat lot ini (termasuk palet campur 2 lot)."""
    lot_c = re.sub(r"\s+", "", _s(lot)).upper()
    if not lot_c:
        return pd.DataFrame()
    res = (
        sb.table(TBL_RAK)
        .select("id,kolom,baris,pallet_ke,part_number,nama_produk,lot_number,approval_qc,jadwal_kirim,target_penerima")
        .ilike("lot_number", f"%{lot_c}%").in_("kolom", KOLOM_RAK).limit(2000).execute()
    )
    rows = [r for r in (res.data or []) if lot_c in bagian_lot(r.get("lot_number"))]
    return pd.DataFrame(rows)


def jadwal_terdampak(sb, pn: str, lot: str) -> list:
    """Jadwal yang masih berjalan dan sudah meng-approve lot ini untuk item ini."""
    pn_c, lot_c = _s(pn).upper(), re.sub(r"\s+", "", _s(lot)).upper()
    res = (
        sb.table(TBL_JADWAL).select("id,jadwal_kirim,target_penerima,part_number,status,approved_lots")
        .eq("part_number", pn_c).order("id", desc=True).limit(500).execute()
    )
    hasil = []
    for r in res.data or []:
        if _s(r.get("status")).upper() in STATUS_JADWAL_SELESAI:
            continue
        app = r.get("approved_lots") or []
        if isinstance(app, str):
            try:
                app = json.loads(app)
            except Exception:
                app = []
        if any(lot_c in bagian_lot(x.get("lot_number")) for x in app if isinstance(x, dict)):
            r["_approved"] = app
            hasil.append(r)
    return hasil


# ----------------------------------------------------------------- tulis
def _log(sb, jenis: str, pn: str, nama: str, lot: str, lokasi: str, ket: str, oleh: str):
    try:
        sb.table(TBL_LOG).insert({
            "waktu_transaksi": datetime.now(timezone.utc).isoformat(),
            "arus": "KOREKSI",
            "jenis_transaksi": jenis,
            "lokasi_rak": lokasi or "RAK",
            "kolom": "", "baris": 0,
            "part_number": pn, "nama_produk": nama, "lot_number": lot or "-",
            "mutasi_pallet": 0, "mutasi_pecahan": 0, "mutasi_eceran": 0, "total_pcs": 0,
            "tujuan_kategori": jenis, "detail_sistem": ket, "operator": oleh, "keterangan": ket,
        }).execute()
    except Exception:
        pass


def terapkan_hold(sb, pn: str, nama: str, lot: str, alasan: str, oleh: str, peran: str) -> dict:
    """Pasang hold (pn, lot): catat, batalkan approval di jadwal berjalan, tandai label palet. Return ringkasan."""
    pn_c, lot_c = _s(pn).upper(), re.sub(r"\s+", "", _s(lot)).upper()
    ada = sb.table(TBL_HOLD).select("id").eq("part_number", pn_c).eq("lot_number", lot_c).eq("aktif", True).limit(1).execute()
    if ada.data:
        raise ValueError(f"Lot {lot_c} item ini sudah dalam status HOLD.")
    sb.table(TBL_HOLD).insert({
        "part_number": pn_c, "nama_produk": _s(nama), "lot_number": lot_c, "alasan": _s(alasan),
        "dibuat_oleh": _s(oleh), "peran": _s(peran), "aktif": True,
    }).execute()

    batal = []
    for j in jadwal_terdampak(sb, pn_c, lot_c):
        sisa_app = [x for x in j["_approved"] if not (isinstance(x, dict) and lot_c in bagian_lot(x.get("lot_number")))]
        st_lama = _s(j.get("status")).upper()
        st_baru = "PLOTTED" if not sisa_app else ("QC_PARTIAL" if st_lama == "QC_APPROVED" else (st_lama or "PLOTTED"))
        sb.table(TBL_JADWAL).update({"approved_lots": sisa_app, "status": st_baru}).eq("id", j["id"]).execute()
        lepas = [x for x in j["_approved"] if x not in sisa_app]
        palet_lepas = sum(_i(x.get("stok_palet")) for x in lepas if isinstance(x, dict))
        batal.append({
            "jadwal_kirim": _s(j.get("jadwal_kirim")), "customer": _s(j.get("target_penerima")),
            "palet": palet_lepas, "status_baru": st_baru,
        })

    df_rak = cari_lot_di_rak(sb, lot_c)
    lokasi = []
    if not df_rak.empty:
        df_pn = df_rak[df_rak["part_number"].astype(str).str.upper() == pn_c]
        ids = [r["id"] for _, r in df_pn.iterrows() if not _s(r.get("jadwal_kirim")) and not _s(r.get("target_penerima"))]
        label = f"{LABEL_HOLD} | {_s(alasan)} | {_s(oleh)}"
        for i in range(0, len(ids), 200):
            sb.table(TBL_RAK).update({"approval_qc": label}).in_("id", ids[i:i + 200]).execute()
        lokasi = sorted({f"{_s(r['kolom'])}-{_i(r['baris'])}" for _, r in df_pn.iterrows()})

    ket = (f"HOLD LOT {lot_c} | Alasan: {_s(alasan)} | Oleh: {_s(oleh)} ({_s(peran)})"
           + (f" | Approval dibatalkan: " + "; ".join(f"{b['jadwal_kirim']} {b['customer']}" for b in batal) if batal else ""))
    _log(sb, "HOLD LOT (RAK)", pn_c, _s(nama), lot_c, ", ".join(lokasi), ket, _s(oleh))
    return {"jadwal_batal": batal, "lokasi": lokasi}


def lepas_hold(sb, hold_row: dict, oleh: str, catatan: str = "") -> None:
    pn_c = _s(hold_row.get("part_number")).upper()
    lot_c = _s(hold_row.get("lot_number")).upper()
    sb.table(TBL_HOLD).update({
        "aktif": False, "dilepas_oleh": _s(oleh), "dilepas_at": datetime.now(timezone.utc).isoformat(),
        "catatan_lepas": _s(catatan),
    }).eq("id", hold_row["id"]).execute()
    df_rak = cari_lot_di_rak(sb, lot_c)
    if not df_rak.empty:
        ids = [
            r["id"] for _, r in df_rak.iterrows()
            if _s(r.get("part_number")).upper() == pn_c and _s(r.get("approval_qc")).upper().startswith(LABEL_HOLD)
        ]
        for i in range(0, len(ids), 200):
            sb.table(TBL_RAK).update({"approval_qc": ""}).in_("id", ids[i:i + 200]).execute()
    _log(sb, "LEPAS HOLD LOT (RAK)", pn_c, _s(hold_row.get("nama_produk")), lot_c, "",
         f"LEPAS HOLD {lot_c} | Oleh: {_s(oleh)}" + (f" | Catatan: {_s(catatan)}" if _s(catatan) else ""), _s(oleh))


# ----------------------------------------------------------------- tampilan bersama
def render_menu_hold(sb, aktor: str, peran: str, boleh_hold, boleh_lepas, key_prefix: str = "hold"):
    """
    Menu Hold lot (dipakai rx_2d & qc_app).
    boleh_hold(pn, nama) / boleh_lepas(pn, nama) -> bool : hak per item (mis. PIC QC hanya kategorinya).
    """
    st.caption(
        "Untuk komplain customer / instruksi QC: lot yang sama di rak ditahan. Selama HOLD, lot tidak bisa "
        "diplot, di-approve, atau diambil ke customer. Treatment: operator mengambil lewat **LTOut** dengan "
        "tujuan **Hold (ke QC)**."
    )
    try:
        sb.table(TBL_HOLD).select("id").limit(1).execute()
    except Exception as e:
        _err.catat("hold_lot.py · render_menu_hold", e)
        st.error("❌ Data hold lot belum terbaca. Muat ulang halaman ini.")
        return

    with st.container(border=True):
        st.markdown("**🛑 Hold lot baru**")
        c1, c2 = st.columns([3, 1])
        with c1:
            lot_in = st.text_input("No. lot", key=f"{key_prefix}_lot", placeholder="mis. 1A1161226")
        with c2:
            st.write("")
            st.write("")
            st.button("Cari di rak", key=f"{key_prefix}_cari", width="stretch")
        lot_c = re.sub(r"\s+", "", _s(lot_in)).upper()
        if lot_c:
            df_rak = cari_lot_di_rak(sb, lot_c)
            if df_rak.empty:
                st.info(f"Lot `{lot_c}` tidak ditemukan di rak A–G.")
            else:
                item_opsi = []
                for (pn, nm), g in df_rak.groupby(["part_number", "nama_produk"], dropna=False):
                    item_opsi.append((_s(pn).upper(), _s(nm), g))
                label_item = [f"{nm or pn} ({pn}) · {len(g)} palet" for pn, nm, g in item_opsi]
                pilih = st.selectbox("Item", label_item, key=f"{key_prefix}_item") if len(item_opsi) > 1 else label_item[0]
                pn_sel, nm_sel, g_sel = item_opsi[label_item.index(pilih)]
                ringkas = (
                    g_sel.assign(Rak=g_sel["kolom"].astype(str) + "-" + g_sel["baris"].astype(int).astype(str))
                    .groupby("Rak").size().reset_index(name="Palet")
                )
                ringkas["Rak (lapangan)"] = ringkas["Rak"].apply(lambda x: f"{x.split('-')[1]}{x.split('-')[0]}")
                st.markdown(f"Ditemukan **{len(g_sel)} palet** {nm_sel} di {len(ringkas)} lorong:")
                st.dataframe(ringkas[["Rak (lapangan)", "Palet"]], hide_index=True, width="stretch")
                terdampak = jadwal_terdampak(sb, pn_sel, lot_c)
                if terdampak:
                    st.warning(
                        "Lot ini sudah di-approve untuk jadwal berikut; approval-nya akan **dibatalkan otomatis**: "
                        + "; ".join(f"{_s(j['jadwal_kirim'])} {_s(j['target_penerima'])}" for j in terdampak)
                    )
                alasan = st.text_input("Alasan hold *", key=f"{key_prefix}_alasan", placeholder="mis. Komplain PT A — kontaminasi")
                if not boleh_hold(pn_sel, nm_sel):
                    st.error("Item ini di luar kategori PIC Anda, tidak bisa di-hold dari akun ini.")
                elif st.button(f"🛑 Hold lot {lot_c} ({len(g_sel)} palet)", type="primary", width="stretch",
                               disabled=not _s(alasan), key=f"{key_prefix}_btn"):
                    try:
                        hasil = terapkan_hold(sb, pn_sel, nm_sel, lot_c, alasan, aktor, peran)
                        st.success(f"✅ Lot {lot_c} di-HOLD.")
                        for b in hasil["jadwal_batal"]:
                            st.warning(
                                f"⚠️ Plot **{b['customer']}** ({b['jadwal_kirim']}) kurang **{b['palet']} palet** karena lot "
                                f"{lot_c} di-hold — approval dibatalkan. Ganti dengan lot lain di Penjadwalan / Approval QC."
                            )
                        st.session_state[f"{key_prefix}_hasil"] = hasil
                    except Exception as e:
                        _err.catat("hold_lot.py · render_menu_hold", e)
                        st.error(f"❌ Gagal hold: {e}")

    st.markdown("**Lot yang sedang di-hold**")
    aktif = muat_hold_aktif(sb)
    if not aktif:
        st.caption("Tidak ada lot yang sedang di-hold.")
        return
    for h in aktif:
        with st.container(border=True):
            c1, c2 = st.columns([4, 1.3])
            with c1:
                waktu = pd.to_datetime(h.get("dibuat_at"), utc=True) + pd.Timedelta(hours=7)
                st.markdown(
                    f"**{_s(h.get('lot_number'))}** · {_s(h.get('nama_produk')) or _s(h.get('part_number'))}  \n"
                    f"Alasan: {_s(h.get('alasan'))} · oleh {_s(h.get('dibuat_oleh'))} ({_s(h.get('peran'))}) · "
                    f"{waktu.strftime('%d-%m %H:%M')}"
                )
            with c2:
                if boleh_lepas(_s(h.get("part_number")), _s(h.get("nama_produk"))):
                    if st.button("Lepas hold", key=f"{key_prefix}_lepas_{h['id']}", width="stretch"):
                        try:
                            lepas_hold(sb, h, aktor)
                            st.success("Hold dilepas. Lot perlu di-approve ulang oleh QC.")
                            st.rerun()
                        except Exception as e:
                            _err.catat("hold_lot.py · render_menu_hold", e)
                            st.error(f"❌ Gagal lepas hold: {e}")
                else:
                    st.caption("Lepas hold: PIC QC kategori / Admin QC / Admin Peta Rak")
