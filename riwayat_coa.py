# riwayat_coa.py — RIWAYAT / LAPORAN BULANAN COA (halaman di Aplikasi QC)
# Sumber data: tabel coa_riwayat (diisi otomatis setiap QC menekan "Buat COA" di menu Laporan & COA).
import catatan_error as _err
import io
import re
from datetime import datetime, timedelta, timezone

import pandas as pd
import streamlit as st
from supabase import create_client, Client

import aturan_kemasan as _ak

if not st.session_state.get("_qc_app_shell"):
    st.set_page_config(page_title="Riwayat COA - Hokkan Deltapack", page_icon="📚", layout="wide")
elif not st.session_state.get("rqc_authenticated", False):
    st.info("🔒 Silakan login terlebih dahulu di menu **✅ Approval QC**.")
    if hasattr(st, "page_link"):
        st.page_link("RQC.py", label="➡️ Ke halaman login (Approval QC)")
    st.stop()

TBL_COA_RIWAYAT = "coa_riwayat"
NAMA_BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
              "Agustus", "September", "Oktober", "November", "Desember"]


@st.cache_resource
def init_supabase() -> Client:
    url = str(st.secrets["supabase"]["url"]).strip().rstrip("/")
    key = str(st.secrets["supabase"]["key"]).strip()
    return create_client(url, key)


supabase = init_supabase()


def waktu_wib():
    return datetime.now(timezone.utc) + timedelta(hours=7)


@st.cache_data(ttl=60, show_spinner=False)
def ambil_riwayat(tahun: int, bulan: int) -> list:
    hasil, mulai = [], 0
    while True:
        res = (
            supabase.table(TBL_COA_RIWAYAT).select("*")
            .eq("tahun", tahun).eq("bulan", bulan).order("nomor_urut")
            .range(mulai, mulai + 999).execute()
        )
        data = res.data or []
        hasil.extend(data)
        if len(data) < 1000:
            return hasil
        mulai += 1000


def ke_wib(ts) -> str:
    try:
        t = pd.to_datetime(ts, utc=True) + pd.Timedelta(hours=7)
        return t.strftime("%d-%m-%Y %H:%M")
    except Exception:
        return ""


st.title("📚 Riwayat COA (Laporan Bulanan)")
st.caption("Semua COA yang dibuat di menu **📄 Laporan & COA** tercatat di sini otomatis, lengkap dengan nomor certificate dan pembuatnya.")

with st.expander("ℹ️ Cara membaca status & nomor COA", expanded=False):
    st.markdown(
        "- **Nomor certificate** otomatis: `MJS/QC/YY/MM/urut` — urut kembali ke **001** setiap ganti bulan.\n"
        "- **1 tanggal produksi = 1 COA = 1 nomor.** Bila 2 COA dicetak berdampingan dalam 1 lembar (kiri & kanan), "
        "masing-masing tetap punya nomor sendiri.\n"
        "- **AKTIF** = COA yang berlaku.\n"
        "- **Cetak ulang** dengan isian yang sama memakai **nomor yang sama** (kolom *Jumlah Cetak* bertambah).\n"
        "- **DIKOREKSI** = nomor COA diganti oleh Admin QC (salah nomor); nomor lama tidak dipakai lagi.\n"
        "- **BATAL** = COA lama yang isiannya direvisi; kolom *Diganti Oleh* menunjukkan nomor penggantinya. "
        "Nomor yang sudah BATAL **tidak dipakai lagi**, sehingga urutan nomor bisa terlihat melompat — itu wajar.\n"
        "- **Dibuat Oleh** adalah nama yang diisi saat membuat COA (tidak tercetak di lembar COA)."
    )

sekarang = waktu_wib()
opsi_bulan = []
th, bl = sekarang.year, sekarang.month
for _ in range(24):
    opsi_bulan.append((th, bl))
    bl -= 1
    if bl == 0:
        th, bl = th - 1, 12

with st.container(border=True):
    c1, c2, c3, c4 = st.columns([1.2, 1.0, 1.6, 0.7])
    with c1:
        pilih = st.selectbox("Bulan", opsi_bulan, format_func=lambda x: f"{NAMA_BULAN[x[1] - 1]} {x[0]}")
    with c2:
        status_pilih = st.selectbox("Status", ["Semua", "AKTIF", "BATAL", "DIKOREKSI"])
    with c3:
        cari = st.text_input("Cari (nomor / customer / produk / lot / pembuat)")
    with c4:
        st.write("")
        st.write("")
        if st.button("🔄 Muat ulang", width="stretch"):
            ambil_riwayat.clear()

try:
    data = ambil_riwayat(pilih[0], pilih[1])
except Exception as e:
    _err.catat("riwayat_coa.py · utama", e)
    st.error(
        f"Tabel `{TBL_COA_RIWAYAT}` belum bisa dibaca. Jalankan `setup_coa_riwayat.sql` di Supabase sekali. Detail: {e}"
    )
    st.stop()

if not data:
    st.info("Belum ada COA yang tercatat pada bulan ini.")
    st.stop()

df = pd.DataFrame(data)

# PIC kategori hanya melihat produk kategorinya (sama dengan Approval QC); QC lapangan & Admin QC melihat semua
kategori_pic = list(st.session_state.get("rqc_allowed_categories") or [])
if st.session_state.get("_qc_app_shell") and kategori_pic and set(kategori_pic) != set(_ak.KATEGORI_QC):
    df["_kat"] = df.apply(lambda r: _ak.kategori_qc(r.get("part_number"), r.get("nama_produk")), axis=1)
    df = df[df["_kat"].isin(kategori_pic)].copy()
    st.caption(f"🔐 Menampilkan produk kategori: **{', '.join(kategori_pic)}** (sesuai PIC yang login).")

if status_pilih != "Semua":
    df = df[df["status"] == status_pilih]
if cari.strip():
    kw = cari.strip().lower()
    kolom_cari = ["certificate_no", "customer", "customer_cetak", "part_number", "nama_produk", "lot", "dibuat_oleh"]
    mask = pd.Series(False, index=df.index)
    for k in kolom_cari:
        if k in df.columns:
            mask |= df[k].astype(str).str.lower().str.contains(kw, na=False, regex=False)
    df = df[mask]

if df.empty:
    st.warning("Tidak ada COA yang cocok dengan filter.")
    st.stop()

aktif = df[df["status"] == "AKTIF"]
m1, m2, m3, m4 = st.columns(4)
m1.metric("COA aktif", f"{len(aktif):,}")
m2.metric("COA batal / dikoreksi", f"{int(df['status'].isin(['BATAL', 'DIKOREKSI']).sum()):,}")
m3.metric("Total qty COA aktif", f"{int(pd.to_numeric(aktif['qty_pcs'], errors='coerce').fillna(0).sum()):,} pcs")
m4.metric("Customer", f"{aktif['customer_cetak'].fillna(aktif['customer']).nunique():,}")


def _keterangan(r):
    if r.get("status") in ("BATAL", "DIKOREKSI"):
        teks = str(r.get("alasan_batal") or "Dibatalkan")
        if r.get("diganti_oleh"):
            teks += f" → diganti {r['diganti_oleh']}"
        return teks
    return ""


tabel = pd.DataFrame({
    "Certificate No.": df["certificate_no"],
    "Tanggal Dibuat": df["dibuat_at"].map(ke_wib),
    "Dibuat Oleh": df["dibuat_oleh"],
    "Customer": df["customer_cetak"].fillna(df["customer"]),
    "Part Number": df["part_number"],
    "Produk": df["nama_produk"],
    "Delivery Date": pd.to_datetime(df["delivery_date"], errors="coerce").dt.strftime("%d-%m-%Y"),
    "Production Date": df["production_dates"],
    "Lot": df["lot"],
    "Qty (pcs)": pd.to_numeric(df["qty_pcs"], errors="coerce").fillna(0).astype(int),
    "Status": df["status"],
    "Keterangan": df.apply(_keterangan, axis=1),
    "Jumlah Cetak": pd.to_numeric(df["jumlah_cetak"], errors="coerce").fillna(1).astype(int),
    "Format (Sheet)": df["sheet_name"],
})

st.dataframe(
    tabel, hide_index=True, width="stretch",
    column_config={"Qty (pcs)": st.column_config.NumberColumn(format="%d")},
)

with st.expander("📊 Rekap per customer (COA aktif)"):
    if aktif.empty:
        st.caption("Tidak ada COA aktif.")
    else:
        rekap = (
            tabel[tabel["Status"] == "AKTIF"]
            .groupby("Customer", as_index=False)
            .agg(**{"Jumlah COA": ("Certificate No.", "count"), "Total Qty (pcs)": ("Qty (pcs)", "sum")})
            .sort_values("Jumlah COA", ascending=False)
        )
        st.dataframe(rekap, hide_index=True, width="stretch")

# ---------- Koreksi nomor COA (Admin QC) ----------
POLA_NOMOR_COA = re.compile(r"^MJS/QC/(\d{2})/(\d{2})/(\d{3})$")
if st.session_state.get("rqc_role_key") == "admin_qc":
    with st.expander("✏️ Koreksi Nomor COA (Admin QC)", expanded=False):
        st.caption(
            "Untuk COA yang terlanjur tercetak dengan nomor salah. Nomor lama berstatus **DIKOREKSI** dan tidak dipakai lagi. "
            "Setelah dikoreksi, cetak ulang COA itu di menu **📄 Laporan & COA** (isian sama) agar PDF memakai nomor baru."
        )
        aktif_opsi = df[df["status"] == "AKTIF"]
        if aktif_opsi.empty:
            st.caption("Tidak ada COA aktif pada filter ini.")
        else:
            lbl_opsi = {
                f"{r['certificate_no']} — {r.get('customer_cetak') or r.get('customer') or '-'} · {r.get('nama_produk') or '-'}": r
                for _, r in aktif_opsi.iterrows()
            }
            k1, k2 = st.columns([1.4, 1])
            with k1:
                pilih_lbl = st.selectbox("COA yang dikoreksi", list(lbl_opsi.keys()), key="kor_coa_pilih")
            with k2:
                nomor_baru = st.text_input("Nomor baru *", placeholder="MJS/QC/27/01/012", key="kor_coa_baru")
            alasan_kor = st.text_input("Alasan koreksi *", placeholder="mis. salah ketik, seharusnya melanjutkan master", key="kor_coa_alasan")
            if st.button("✏️ Simpan Koreksi Nomor", type="primary", key="kor_coa_simpan"):
                nb = re.sub(r"\s+", "", nomor_baru or "").upper()
                m_nb = POLA_NOMOR_COA.match(nb)
                rek = lbl_opsi[pilih_lbl]
                if not m_nb or not (1 <= int(m_nb.group(2)) <= 12) or int(m_nb.group(3)) < 1:
                    st.error("❌ Format nomor salah. Contoh: `MJS/QC/27/01/012`.")
                elif not str(alasan_kor or "").strip():
                    st.error("❌ Alasan koreksi wajib diisi.")
                else:
                    dipakai = (supabase.table(TBL_COA_RIWAYAT).select("certificate_no,status")
                               .eq("certificate_no", nb).limit(1).execute().data or [])
                    if dipakai:
                        st.error(f"❌ Nomor {nb} sudah pernah dipakai ({dipakai[0]['status']}). Pilih nomor lain.")
                    else:
                        def _asli(v):
                            if v is None or (isinstance(v, float) and pd.isna(v)):
                                return None
                            return v.item() if hasattr(v, "item") and not isinstance(v, (dict, list, str)) else v
                        baru = {k: _asli(v) for k, v in rek.to_dict().items()
                                if k not in ("id", "_kat", "certificate_no", "tahun", "bulan", "nomor_urut", "status",
                                             "diganti_oleh", "alasan_batal", "dibatalkan_at", "dibuat_at")}
                        baru.update({
                            "certificate_no": nb, "tahun": 2000 + int(m_nb.group(1)), "bulan": int(m_nb.group(2)),
                            "nomor_urut": int(m_nb.group(3)), "status": "AKTIF",
                        })
                        try:
                            supabase.table(TBL_COA_RIWAYAT).insert(baru).execute()
                            supabase.table(TBL_COA_RIWAYAT).update({
                                "status": "DIKOREKSI", "diganti_oleh": nb,
                                "alasan_batal": f"Koreksi nomor ({st.session_state.get('rqc_nama') or 'Admin QC'}): {alasan_kor.strip()}",
                                "dibatalkan_at": datetime.now(timezone.utc).isoformat(),
                            }).eq("id", int(rek["id"])).execute()
                            ambil_riwayat.clear()
                            st.success(f"✅ {rek['certificate_no']} dikoreksi menjadi {nb}. Cetak ulang COA-nya di menu Laporan & COA.")
                        except Exception as e_kor:
                            _err.catat("riwayat_coa.py · utama", e_kor)
                            st.error(f"❌ Koreksi gagal: {e_kor}")

buf = io.BytesIO()
with pd.ExcelWriter(buf, engine="openpyxl") as xw:
    tabel.to_excel(xw, sheet_name="Riwayat COA", index=False)
    ws = xw.sheets["Riwayat COA"]
    for i, kol in enumerate(tabel.columns, start=1):
        lebar = max(len(str(kol)), *(len(str(v)) for v in tabel[kol].head(300))) + 2
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = min(60, lebar)
    ws.freeze_panes = "A2"
nama_bulan = f"{pilih[0]}-{pilih[1]:02d}"
st.download_button(
    f"⬇️ Unduh Excel Riwayat COA {NAMA_BULAN[pilih[1] - 1]} {pilih[0]}",
    data=buf.getvalue(), file_name=f"Riwayat_COA_{nama_bulan}.xlsx",
    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    type="primary", width="stretch",
)
