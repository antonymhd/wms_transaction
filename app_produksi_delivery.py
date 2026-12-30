"""
APLIKASI PRODUKSI vs DELIVERY (Streamlit terpisah dari rx_2d agar rx_2d tetap ringan)
=====================================================================================
Membandingkan hasil produksi yang diserahkan ke gudang dengan delivery pada hari produksi yang sama (06:00-06:00).
Logika ada di produksi_delivery.py; kamus pencocokan memakai tabel Supabase `alias_produk_csd`
(sama dengan fitur Tempel Jadwal CSD di rx_2d).

Cukup Master_Produk.csv: TANPA Secrets/TOML pun app ini jalan (data produksi & delivery ditempel dari luar).
Kamus pencocokan disimpan di file repo `kamus_produksi_delivery.csv` (unduh dari app, lalu push ke repo).

Opsional (bila nanti diisi di Secrets, fitur ini aktif otomatis):
    ppic_password = "..."          # layar login
    [supabase]                     # kamus bersama rx_2d (tabel alias_produk_csd) + delivery dari log WMS
    url = "..."
    key = "..."
"""
import catatan_error as _err
import os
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


FILE_KAMUS = "kamus_produksi_delivery.csv"


def _secret(*kunci):
    """Baca Secrets tanpa error bila TOML tidak ada."""
    try:
        v = st.secrets
        for k in kunci:
            v = v[k]
        return v
    except Exception:
        return None


@st.cache_resource
def init_supabase():
    url, key = _secret("supabase", "url"), _secret("supabase", "key")
    if not url or not key:
        return None
    try:
        return create_client(str(url).strip().rstrip("/"), str(key).strip())
    except Exception:
        return None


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
def _kamus_db():
    try:
        res = supabase.table(TBL_ALIAS_CSD).select("kunci,part_number").limit(5000).execute()
        return {clean_str(r.get("kunci")): clean_str(r.get("part_number")).upper() for r in (res.data or [])}
    except Exception:
        return None


def _kamus_file():
    if not os.path.exists(FILE_KAMUS):
        return {}
    try:
        df_k = pd.read_csv(FILE_KAMUS, sep=";", dtype=str).fillna("")
        return {clean_str(r["kunci"]): clean_str(r["part_number"]).upper() for _, r in df_k.iterrows() if clean_str(r["kunci"])}
    except Exception:
        return {}


def load_alias_csd():
    """{kunci: part_number}. Sumber: Supabase (bila Secrets ada) atau file repo, ditambah pilihan sesi ini."""
    dasar = (_kamus_db() if supabase is not None else None)
    if dasar is None:
        dasar = _kamus_file()
    return {**dasar, **st.session_state.setdefault("pvd_kamus_sesi", {})}


load_alias_csd.clear = lambda: _kamus_db.clear()


def simpan_alias_csd(pasangan: dict, contoh: dict):
    if not pasangan:
        return
    st.session_state.setdefault("pvd_kamus_sesi", {}).update(pasangan)
    st.session_state.setdefault("pvd_kamus_contoh", {}).update(contoh)
    if supabase is None:
        return
    try:
        supabase.table(TBL_ALIAS_CSD).upsert(
            [{"kunci": k, "part_number": v, "teks_contoh": contoh.get(k, ""),
              "updated_at": datetime.now(timezone.utc).isoformat()} for k, v in pasangan.items()],
            on_conflict="kunci",
        ).execute()
        load_alias_csd.clear()
    except Exception as e:
        _err.catat("app_produksi_delivery.py · simpan_alias_csd", e)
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
        sumber = st.radio(
            "Sumber delivery:",
            ["Tempel jadwal CSD", "Log WMS (otomatis)"] if supabase is not None else ["Tempel jadwal CSD"],
            key="pvd_sumber",
        )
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
            _err.catat("app_produksi_delivery.py · render_produksi_vs_delivery", e)
            st.error(f"❌ Gagal membaca log WMS: {e}")

    if not baris:
        st.info("Tempel laporan produksi dan data delivery untuk mulai.")
        return

    kamus = load_alias_csd()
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
        hide_index=True, width="stretch",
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
        if supabase is not None:
            st.success(f"✅ {len(baru)} pilihan disimpan ke kamus bersama (Supabase).")
        else:
            st.success(f"✅ {len(baru)} pilihan diingat selama app terbuka. Unduh kamus di bawah lalu push ke repo agar permanen.")
    if supabase is None:
        semua_kamus = load_alias_csd()
        df_kms = pd.DataFrame(
            [{"kunci": k, "part_number": v, "teks_contoh": st.session_state.get("pvd_kamus_contoh", {}).get(k, "")}
             for k, v in sorted(semua_kamus.items())]
        )
        st.download_button(
            f"⬇️ Unduh {FILE_KAMUS} ({len(df_kms)} pasangan) untuk di-push ke repo",
            df_kms.to_csv(index=False, sep=";").encode("utf-8"), file_name=FILE_KAMUS, mime="text/csv", key="pvd_unduh_kamus",
        )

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
        import plotly.graph_objects as go

        # Grafik batang mendatar + label angka di ujung setiap batang (nilai 0 tidak diberi label)
        fig_kat = go.Figure()
        for kol_nilai, warna in (("Produksi (palet)", "#4fc1c6"), ("Delivery (palet)", "#e0b800")):
            nilai = [float(v) for v in df_kat[kol_nilai].fillna(0)]
            fig_kat.add_trace(go.Bar(
                y=list(df_kat.index), x=nilai, name=kol_nilai, orientation="h", marker_color=warna,
                text=[f"{v:.1f}" if abs(v) >= 0.05 else "" for v in nilai],
                textposition="outside", cliponaxis=False,
                hovertemplate="%{y}: %{x:.1f} palet<extra>" + kol_nilai + "</extra>",
            ))
        nilai_maks = float(df_kat.max().max() or 0)
        fig_kat.update_layout(
            barmode="group", height=max(260, 70 * len(df_kat) + 80),
            margin=dict(l=10, r=10, t=10, b=10),
            legend=dict(orientation="h", yanchor="top", y=-0.08, xanchor="left", x=0),
            xaxis=dict(range=[0, nilai_maks * 1.12 if nilai_maks > 0 else 1], gridcolor="#eeeeee"),
            yaxis=dict(autorange="reversed"),
            plot_bgcolor="white",
        )
        st.plotly_chart(fig_kat, width="stretch", config={"displayModeBar": False})
    except Exception:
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
    st.dataframe(df_hasil, hide_index=True, width="stretch",
                 column_config={c: st.column_config.NumberColumn(format="%d") for c in ["Produksi (pcs)", "Delivery (pcs)", "Selisih (pcs)"]})
    st.download_button(
        "⬇️ Unduh hasil (CSV)", df_hasil.to_csv(index=False, sep=";").encode("utf-8-sig"),
        file_name=f"Produksi_vs_Delivery_{tgl:%Y%m%d}.csv", mime="text/csv", key="pvd_unduh",
    )



# ==========================================================
# HALAMAN
# ==========================================================
st.title("⚖️ Produksi vs Delivery")
_pwd_set = str(_secret("ppic_password") or _secret("wms_password") or "").strip()
if _pwd_set and not st.session_state.get("pvd_login"):
    with st.form("pvd_form_login"):
        pwd = st.text_input("Password PPIC", type="password")
        if st.form_submit_button("Masuk", type="primary"):
            if hmac.compare_digest(str(pwd or "").strip(), _pwd_set):
                st.session_state["pvd_login"] = True
                st.rerun()
            else:
                st.error("❌ Password salah.")
    st.stop()

render_produksi_vs_delivery()
