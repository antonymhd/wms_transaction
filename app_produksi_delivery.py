"""
APLIKASI PRODUKSI vs DELIVERY (Streamlit terpisah dari rx_2d agar rx_2d tetap ringan)
=====================================================================================
Membandingkan hasil produksi yang diserahkan ke gudang dengan delivery pada hari produksi yang sama (06:00-06:00).
Logika ada di produksi_delivery.py; kamus pencocokan memakai tabel Supabase `alias_produk_csd`
(sama dengan fitur Tempel Jadwal CSD di rx_2d).

Secrets (Streamlit Cloud > App settings > Secrets), sama seperti rx_2d:
    ppic_password = "..."          # atau wms_password
    [supabase]
    url = "..."
    key = "..."
"""
import hmac
import re
from datetime import datetime, timedelta, timezone

import pandas as pd
import streamlit as st
from supabase import create_client

import aturan_kemasan as _ak
import produksi_delivery as pvd

st.set_page_config(page_title="Produksi vs Delivery", page_icon="⚖️", layout="wide")

TBL_LOG_MUTASI = "log_mutasi_rak"
TBL_ALIAS_CSD = "alias_produk_csd"


@st.cache_resource
def init_supabase():
    if "supabase" in st.secrets:
        url, key = st.secrets["supabase"]["url"], st.secrets["supabase"]["key"]
    else:
        url, key = st.secrets["SUPABASE_URL"], st.secrets["SUPABASE_KEY"]
    return create_client(str(url).strip().rstrip("/"), str(key).strip())


supabase = init_supabase()


def get_waktu_jkt():
    return datetime.now(timezone.utc) + timedelta(hours=7)


def clean_str(val):
    if val is None:
        return ""
    try:
        if pd.isna(val):
            return ""
    except Exception:
        pass
    s = str(val).strip()
    return "" if s.lower() in ("nan", "none", "null") else s


def safe_int(val, default=0):
    try:
        return int(float(str(val).replace(",", ".")))
    except Exception:
        return default


@st.cache_data(ttl=3600)
def load_master_produk():
    try:
        try:
            df = pd.read_csv("Master_Produk.csv", sep=";", encoding="utf-8-sig")
        except Exception:
            df = pd.read_csv("Master_Produk.csv", sep=",", encoding="utf-8-sig")
        df.columns = df.columns.str.strip()
        df["Part Number Clean"] = df["Part Number"].apply(clean_str).str.upper()
        return df
    except Exception:
        return pd.DataFrame()


def get_master_konversi(df_master, part_num):
    pn = clean_str(part_num).upper()
    if df_master.empty or pn not in df_master["Part Number Clean"].values:
        return 0, 0
    r = df_master[df_master["Part Number Clean"] == pn].iloc[0]
    return safe_int(r.get("Isi 1 Pallet (pcs)"), 0), safe_int(r.get(_ak.kolom_isi_satuan(pn)), 0)


def get_satuan_kemasan(pn):
    return _ak.get_satuan_kemasan(pn)


@st.cache_data(ttl=300)
def load_alias_csd():
    """{kunci: part_number}; None bila tabel belum dibuat."""
    try:
        res = supabase.table(TBL_ALIAS_CSD).select("kunci,part_number").limit(5000).execute()
        return {clean_str(r.get("kunci")): clean_str(r.get("part_number")).upper() for r in (res.data or [])}
    except Exception:
        return None


def simpan_alias_csd(pasangan: dict, contoh: dict):
    if not pasangan:
        return
    try:
        supabase.table(TBL_ALIAS_CSD).upsert(
            [{"kunci": k, "part_number": v, "teks_contoh": contoh.get(k, ""),
              "updated_at": datetime.now(timezone.utc).isoformat()} for k, v in pasangan.items()],
            on_conflict="kunci",
        ).execute()
        load_alias_csd.clear()
    except Exception as e:
        st.error(f"⚠️ Kamus belum tersimpan: {e}")

# ----------------------------------------------------------
# PRODUKSI vs DELIVERY (mesin: produksi_delivery.py)
# ----------------------------------------------------------
def render_produksi_vs_delivery():
    st.caption(
        "Tempel tabel laporan Hasil Produksi dan jadwal CSD (copy tabel dari Excel/Google Sheets, bukan gambar). "
        "Teks dicocokkan ke Part Number, pcs dikonversi ke palet + kemasan, lalu dihitung selisih stok gudang."
    )
    df_m = load_master_produk()
    if df_m.empty:
        st.error("❌ Master_Produk.csv tidak ditemukan.")
        return
    df_m = df_m.dropna(subset=['Nama Barang', 'Part Number']).copy()
    df_m['PN'] = df_m['Part Number'].apply(clean_str).str.upper()
    df_m = df_m.drop_duplicates(subset=['PN'])
    master_list = list(zip(df_m['PN'], df_m['Nama Barang'].apply(clean_str)))
    nama_pn = dict(master_list)
    LEWATI = "— lewati (bukan stok gudang) —"
    opsi = [LEWATI] + sorted(f"{pn} — {nm}" for pn, nm in master_list)
    tampil = lambda pn: (LEWATI if pn == "-" else f"{pn} — {nama_pn[pn]}") if (pn == "-" or pn in nama_pn) else None

    def info_pn(pn):
        ip, ps = get_master_konversi(df_m, pn)
        return nama_pn.get(pn, pn), ip, ps, get_satuan_kemasan(pn)

    c1, c2 = st.columns([1, 2])
    with c1:
        tgl = st.date_input("Hari produksi:", value=get_waktu_jkt().date() - timedelta(days=1), format="DD/MM/YYYY", key="pvd_tgl")
        sumber = st.radio("Sumber delivery:", ["Tempel jadwal CSD", "Log WMS (otomatis)"], key="pvd_sumber")
        kolom_qty = 1
        if sumber == "Tempel jadwal CSD":
            kolom_qty = 1 if st.radio("Kolom Quantity CSD:", ["Quantity 1", "Quantity 2"], horizontal=True, key="pvd_qty") == "Quantity 1" else 2
    with c2:
        t_prod = st.text_area("1. Tempel laporan Hasil Produksi (kolom MC s/d Penyerahan ke WH):", height=160, key="pvd_prod")
        t_del = ""
        if sumber == "Tempel jadwal CSD":
            t_del = st.text_area("2. Tempel jadwal CSD tab tanggal yang sama (jam muat 00:00–06:00 ikut hari ini):", height=160, key="pvd_del")

    baris = []
    for b in pvd.urai_produksi(t_prod):
        if b["pcs"]:
            baris.append({"Sumber": "Produksi", "Keterangan": b["mesin"], "Teks": b["teks"], "Pcs": b["pcs"],
                          "_kunci": "PRD|" + pvd.kunci_teks(b["teks"]), "_kat": b["kat"], "_pn_pasti": ""})
    if sumber == "Tempel jadwal CSD":
        for b in pvd.urai_jadwal_csd(t_del, kolom_qty):
            baris.append({"Sumber": "Delivery", "Keterangan": b["customer"], "Teks": b["teks"], "Pcs": b["pcs"],
                          "_kunci": pvd.kunci_csd(b["produk"], b["ml"], b["gr"]), "_kat": "", "_pn_pasti": ""})
    else:
        mulai, selesai = pvd.jendela_hari_produksi(tgl)
        try:
            res = (
                supabase.table(TBL_LOG_MUTASI)
                .select("waktu_transaksi,arus,jenis_transaksi,part_number,nama_produk,total_pcs,tujuan_kategori")
                .gte("waktu_transaksi", (mulai - timedelta(hours=7)).replace(tzinfo=timezone.utc).isoformat())
                .lt("waktu_transaksi", (selesai - timedelta(hours=7)).replace(tzinfo=timezone.utc).isoformat())
                .eq("arus", "KELUAR")
                .limit(5000)
                .execute()
            )
            for r in (res.data or []):
                if pvd.is_pengiriman(r) and safe_int(r.get("total_pcs"), 0) > 0:
                    pn_r = clean_str(r.get("part_number")).upper()
                    baris.append({"Sumber": "Delivery", "Keterangan": clean_str(r.get("tujuan_kategori")),
                                  "Teks": clean_str(r.get("nama_produk")) or pn_r, "Pcs": safe_int(r.get("total_pcs"), 0),
                                  "_kunci": "", "_kat": "", "_pn_pasti": pn_r})
            st.caption(f"Log WMS {mulai:%d-%m %H:%M} s/d {selesai:%d-%m %H:%M} WIB: "
                       f"{sum(1 for b in baris if b['Sumber'] == 'Delivery')} transaksi pengiriman.")
        except Exception as e:
            st.error(f"❌ Gagal membaca log WMS: {e}")

    if not baris:
        st.info("Tempel laporan produksi dan data delivery untuk mulai.")
        return

    kamus = load_alias_csd()
    if kamus is None:
        st.caption("ℹ️ Tabel kamus `alias_produk_csd` belum dibuat (setup_kamus_csd.sql), pilihan belum diingat.")
        kamus = {}
    for b in baris:
        if b["_pn_pasti"]:
            b["Produk WMS"], b["Status"] = tampil(b["_pn_pasti"]) or b["_pn_pasti"], "✅ Dari WMS"
        elif b["_kunci"] in kamus and (kamus[b["_kunci"]] == "-" or kamus[b["_kunci"]] in nama_pn):
            b["Produk WMS"], b["Status"] = tampil(kamus[b["_kunci"]]), "✅ Sudah dikenal"
        else:
            pn, st_c = pvd.status_cocok(pvd.kandidat_pn(b["Teks"], master_list, b["_kat"]))
            b["Produk WMS"], b["Status"] = tampil(pn), st_c

    st.markdown("##### Pencocokan produk")
    st.caption("Cek baris 🟡/❌, ganti di kolom Produk WMS bila perlu, lalu tekan Simpan ke kamus agar besok langsung dikenal.")
    df_awal = pd.DataFrame(baris)
    df_ed = st.data_editor(
        df_awal,
        column_config={
            "Sumber": st.column_config.TextColumn(width="small"),
            "Keterangan": st.column_config.TextColumn("Mesin / Customer", width="medium"),
            "Teks": st.column_config.TextColumn("Teks laporan", width="large"),
            "Pcs": st.column_config.NumberColumn(format="%d"),
            "Produk WMS": st.column_config.SelectboxColumn(options=opsi, width="large"),
            "Status": st.column_config.TextColumn(width="medium"),
            "_kunci": None, "_kat": None, "_pn_pasti": None,
        },
        disabled=["Sumber", "Keterangan", "Teks", "Pcs", "Status"],
        hide_index=True, use_container_width=True,
        key=f"pvd_ed_{abs(hash(t_prod + '|' + t_del + '|' + sumber + str(kolom_qty))) % 10**8}",
    )

    def pn_dari(v):
        v = clean_str(v)
        return "-" if (not v or v == LEWATI) else v.split(" — ")[0].upper()

    if st.button("💾 Simpan pilihan ke kamus", key="pvd_simpan"):
        baru, contoh = {}, {}
        for _, r in df_ed.iterrows():
            k = clean_str(r.get("_kunci"))
            if k and kamus.get(k) != pn_dari(r.get("Produk WMS")):
                baru[k], contoh[k] = pn_dari(r.get("Produk WMS")), clean_str(r.get("Teks"))
        simpan_alias_csd(baru, contoh)
        st.success(f"✅ {len(baru)} pilihan disimpan ke kamus.")

    hasil = pvd.rekap(
        [{"sumber": r["Sumber"], "pn": pn_dari(r.get("Produk WMS")), "pcs": safe_int(r.get("Pcs"), 0)} for _, r in df_ed.iterrows()],
        info_pn,
    )
    if not hasil:
        st.warning("Belum ada baris yang cocok ke master.")
        return

    tot_p = sum(r["palet_prod"] for r in hasil)
    tot_d = sum(r["palet_deliv"] for r in hasil)
    st.markdown(f"#### {tgl:%d-%m-%Y}: stok gudang {'bertambah' if tot_p >= tot_d else 'berkurang'} {abs(tot_p - tot_d):.1f} palet")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Produksi ke gudang", f"{tot_p:.1f} P")
    m2.metric("Delivery", f"{tot_d:.1f} P")
    m3.metric("Selisih", f"{tot_p - tot_d:+.1f} P")
    m4.metric("Produk naik / turun", f"{sum(1 for r in hasil if r['selisih'] > 0)} / {sum(1 for r in hasil if r['selisih'] < 0)}")

    df_kat = (
        pd.DataFrame([{"Kategori": r["kategori"], "Produksi (palet)": r["palet_prod"], "Delivery (palet)": r["palet_deliv"]} for r in hasil])
        .groupby("Kategori", sort=False).sum().reindex([k for k in pvd.KATEGORI_URUT if k in {r["kategori"] for r in hasil}])
    )
    try:
        st.bar_chart(df_kat, horizontal=True, stack=False, color=["#4fc1c6", "#e0b800"])
    except TypeError:
        st.bar_chart(df_kat)

    df_hasil = pd.DataFrame([{
        "Kategori": r["kategori"], "Part Number": r["pn"], "Produk": r["nama"],
        "Produksi (pcs)": r["prod"], "Produksi": r["prod_teks"],
        "Delivery (pcs)": r["deliv"], "Delivery": r["deliv_teks"],
        "Selisih (pcs)": r["selisih"], "Selisih": r["selisih_teks"],
    } for r in hasil])
    st.dataframe(df_hasil, hide_index=True, use_container_width=True,
                 column_config={c: st.column_config.NumberColumn(format="%d") for c in ["Produksi (pcs)", "Delivery (pcs)", "Selisih (pcs)"]})
    st.download_button(
        "⬇️ Unduh hasil (CSV)", df_hasil.to_csv(index=False, sep=";").encode("utf-8-sig"),
        file_name=f"Produksi_vs_Delivery_{tgl:%Y%m%d}.csv", mime="text/csv", key="pvd_unduh",
    )



# ==========================================================
# HALAMAN
# ==========================================================
st.title("⚖️ Produksi vs Delivery")
if not st.session_state.get("pvd_login"):
    with st.form("pvd_form_login"):
        pwd = st.text_input("Password PPIC", type="password")
        if st.form_submit_button("Masuk", type="primary"):
            try:
                benar = str(st.secrets.get("ppic_password", "") or st.secrets.get("wms_password", "")).strip()
            except Exception:
                benar = ""
            if not benar:
                st.error("❌ Password belum diatur di Secrets (ppic_password).")
            elif hmac.compare_digest(str(pwd or "").strip(), benar):
                st.session_state["pvd_login"] = True
                st.rerun()
            else:
                st.error("❌ Password salah.")
    st.stop()

render_produksi_vs_delivery()
