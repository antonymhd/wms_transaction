# LTOut2.py
import inspect
import pandas as pd
import streamlit as st
import wms_core as core
from wms_core.db_store import hapus_draft_inbound, muat_draft_inbound
from wms_core.ui import render_alur_inbound_terpadu, render_pemilihan_produk

st.set_page_config(
    page_title="Outbound Plotting & QC - Rack Navigator",
    layout="centered",
    initial_sidebar_state="collapsed"
)
core.inject_custom_css(
    accent_color="#F59E0B",
    accent_border="#D97706",
    accent_bg_rgba="rgba(245, 158, 11, 0.12)"
)

PREFIX_APP = "OUTB"
OPERATOR_OUTBOUND = ["Maheswara", "Amir", "Bakir", "Danny", "Joko", "Abdul"]
df_master = core.load_master_data()

DEFAULT_STATE = {
    'slide': 0,
    'mode_transaksi': "OUTBOUND_PLOT",
    'operator': None,
    'undo_record': None,
    'outbound_draft': None,
    'out_jadwal_pilih': None,
    'out_customer_pilih': None,
    'out_last_summary': None,
    'inbound_draft': None,
    'kategori': None,
    'gramasi': None,
    'item': None,
    'pilih_part': None,
    'in_cart': [],
    'in_jenis_inbound': None,
    'in_lot': None,
    'in_qty_p': None,
    'in_qty_c': None,
    'in_tipe_c': None,
    'in_sisi_masuk': "BELAKANG",
    'in_rak_skip': [],
    'alokasi_terpilih': None,
}
for k, v in DEFAULT_STATE.items():
    if k not in st.session_state:
        st.session_state[k] = v

RESET_KEYS_ALL = [
    'out_jadwal_pilih',
    'out_customer_pilih',
    'out_last_summary',
    'outbound_draft',
    '_last_out_draft_sig',
    'kategori',
    'gramasi',
    'item',
    'pilih_part',
    'mode_transaksi',
    'in_cart',
    'in_jenis_inbound',
    'in_lot',
    'in_qty_p',
    'in_qty_c',
    'in_tipe_c',
    'in_sisi_masuk',
    'in_rak_skip',
    'alokasi_terpilih',
    'inbound_draft',
    '_last_draft_sig',
    f'_login_selected_user_{PREFIX_APP}',
]


def pindah_slide(tujuan):
    st.session_state.slide = tujuan


def get_konversi_pcs_item(part_num, item_name):
    pn_c = core.clean_str(part_num).upper()
    nm_c = core.clean_str(item_name)
    if df_master.empty:
        return 0, 0
    sub = df_master[df_master['Part Number'].astype(str).str.strip().str.upper() == pn_c]
    if sub.empty:
        sub = df_master[df_master['Nama Barang'].astype(str).str.strip() == nm_c]
    if sub.empty:
        return 0, 0
    r = sub.iloc[0]
    isi_pal = int(r.get('Total_Pcs_Pallet', 0) or 0)
    satuan = core.get_satuan_kemasan(pn_c)
    pcs_pec = int(r.get('Pcs_Per_Sac', 0) or 0) if satuan == "Sak" else int(r.get('Pcs_Per_Box', 0) or 0)
    return isi_pal, pcs_pec


def muat_df_jadwal_pengiriman() -> pd.DataFrame:
    if not hasattr(core, "get_jadwal_pengiriman"):
        return pd.DataFrame()
    try:
        raw_j = core.get_jadwal_pengiriman()
        if isinstance(raw_j, pd.DataFrame):
            df_j = raw_j.copy()
        elif raw_j:
            df_j = pd.DataFrame(raw_j)
        else:
            return pd.DataFrame()
        if df_j.empty:
            return df_j
        for col_s in ["Jadwal Kirim", "Target Penerima", "Part Number", "Nama Produk", "Status"]:
            if col_s in df_j.columns:
                df_j[col_s] = df_j[col_s].apply(core.clean_str)
        if "Part Number" in df_j.columns:
            df_j["Part Number"] = df_j["Part Number"].str.upper()
        return df_j
    except Exception:
        return pd.DataFrame()


def sinkronkan_realisasi_ke_jadwal_db(jk_aktif: str, cust_aktif: str, ringkasan_eks: list, operator_nama: str):
    """Menyinkronkan jumlah palet/pecahan yang turun ke S-1 ke tabel jadwal_pengiriman."""
    if not ringkasan_eks:
        return
    try:
        df_j = muat_df_jadwal_pengiriman()
        if df_j.empty or "Jadwal Kirim" not in df_j.columns or "Target Penerima" not in df_j.columns:
            return

        sub_j = df_j[
            (df_j["Jadwal Kirim"] == core.clean_str(jk_aktif)) &
            (df_j["Target Penerima"] == core.clean_str(cust_aktif))
        ].copy()
        if sub_j.empty:
            return

        # Agregasi hasil turun per Part Number
        agg_turun = {}
        for item in ringkasan_eks:
            pn = core.clean_str(item.get("Part Number")).upper()
            if not pn:
                continue
            isi_pal, pcs_pec = get_konversi_pcs_item(pn, item.get("Nama Produk", ""))
            tp = int(item.get("Turun_P", 0) or 0)
            td = int(item.get("Turun_D", 0) or 0)
            tpcs = (tp * isi_pal) + (td * pcs_pec)
            if pn not in agg_turun:
                agg_turun[pn] = {"p": 0, "d": 0, "pcs": 0}
            agg_turun[pn]["p"] += tp
            agg_turun[pn]["d"] += td
            agg_turun[pn]["pcs"] += tpcs

        fn_real = getattr(core, "update_realisasi_jadwal_pengiriman", None)
        fn_stat = getattr(core, "update_status_jadwal_pengiriman", None)

        for _, rj in sub_j.iterrows():
            pn_row = core.clean_str(rj.get("Part Number")).upper()
            if pn_row not in agg_turun:
                continue

            j_id = rj.get("id") or rj.get("ID") or rj.get("jadwal_id")
            prev_p = int(pd.to_numeric(rj.get("Realisasi_Pallet", rj.get("realisasi_pallet", 0)), errors="coerce") or 0)
            prev_d = int(pd.to_numeric(rj.get("Realisasi_Pecahan", rj.get("realisasi_pecahan", 0)), errors="coerce") or 0)
            prev_pcs = int(pd.to_numeric(rj.get("Realisasi_Pcs", rj.get("realisasi_pcs", 0)), errors="coerce") or 0)

            new_p = prev_p + agg_turun[pn_row]["p"]
            new_d = prev_d + agg_turun[pn_row]["d"]
            new_pcs = prev_pcs + agg_turun[pn_row]["pcs"]

            tgt_p = int(pd.to_numeric(rj.get("Qty_Pallet", rj.get("qty_pallet", 0)), errors="coerce") or 0)
            tgt_d = int(pd.to_numeric(rj.get("Qty_Pecahan", rj.get("qty_pecahan", 0)), errors="coerce") or 0)
            status_baru = "IN_STAGING" if (new_p >= tgt_p and new_d >= tgt_d and (tgt_p > 0 or tgt_d > 0)) else "PARTIAL_STAGING"

            if callable(fn_real):
                sig = inspect.signature(fn_real)
                params = sig.parameters
                if "jadwal_id" in params and j_id is not None:
                    fn_real(
                        jadwal_id=j_id,
                        realisasi_pallet=new_p,
                        realisasi_pecahan=new_d,
                        realisasi_pcs=new_pcs,
                        status=status_baru,
                        updated_by=operator_nama,
                    )
                elif "id" in params and j_id is not None:
                    fn_real(
                        id=j_id,
                        realisasi_pallet=new_p,
                        realisasi_pecahan=new_d,
                        realisasi_pcs=new_pcs,
                        status=status_baru,
                    )
                else:
                    kwargs_call = {}
                    cand_map = {
                        "jadwal_kirim": jk_aktif,
                        "target_penerima": cust_aktif,
                        "part_number": pn_row,
                        "qty_pallet": agg_turun[pn_row]["p"],
                        "qty_pecahan": agg_turun[pn_row]["d"],
                        "qty_pcs": agg_turun[pn_row]["pcs"],
                        "realisasi_pallet": new_p,
                        "realisasi_pecahan": new_d,
                        "realisasi_pcs": new_pcs,
                        "status": status_baru,
                        "operator": operator_nama,
                    }
                    for pk in params:
                        if pk in cand_map:
                            kwargs_call[pk] = cand_map[pk]
                    fn_real(**kwargs_call)

            elif callable(fn_stat) and j_id is not None:
                fn_stat(j_id, status_baru)

        if hasattr(core.get_jadwal_pengiriman, "clear"):
            core.get_jadwal_pengiriman.clear()
    except Exception:
        pass


# ==========================================================
# SLIDE 0: LOGIN OPERATOR BERTUGAS (USERNAME + PIN/PASSWORD)
# ==========================================================
if st.session_state.slide == 0:
    core.render_login_operator(
        app_title="Outbound Plotting & QC - Rack Navigator",
        subtitle="Pengeluaran Barang Ter-Plot PPIC & Approved QC ke Staging (S-1)",
        accent_color="#F59E0B",
        prefix_app=PREFIX_APP,
        operator_list=OPERATOR_OUTBOUND,
        slide_tujuan=1,
        default_mode="OUTBOUND_PLOT",
        load_draft_type="OUTBOUND"
    )
    st.stop()

# ==========================================================
# HEADER STATUS, NOTIFIKASI UNDO & PROGRESS BAR
# ==========================================================
if st.session_state.slide == 1 or not st.session_state.get("mode_transaksi"):
    st.session_state.mode_transaksi = "OUTBOUND_PLOT"

is_bongkaran_mode = (st.session_state.get("mode_transaksi") == "BONGKARAN")
badge_aktif = (
    "  |  <span style='color:#0284C7;font-weight:bold;'>🚛 INBOUND BONGKARAN</span>"
    if is_bongkaran_mode
    else "  |  <span style='color:#F59E0B;font-weight:bold;'>🚚 OUTBOUND STAGING</span>"
)

core.render_header_dan_undo(
    app_title="Outbound Plotting & QC - Rack Navigator",
    accent_color="#F59E0B",
    prefix_app=PREFIX_APP,
    mode_badge=badge_aktif,
    reset_keys=RESET_KEYS_ALL
)
core.render_progress_bar(
    st.session_state.slide,
    "BONGKARAN" if is_bongkaran_mode else "OUTBOUND_PLOT"
)

# ==========================================================
# AUTO-RELOAD & BANNER PEMULIHAN DRAFT (OUTBOUND & BONGKARAN)
# ==========================================================
if st.session_state.slide == 1 and st.session_state.get("operator"):
    if not st.session_state.get("outbound_draft"):
        core.muat_draft_outbound(PREFIX_APP, st.session_state.operator)
    if not st.session_state.get("inbound_draft"):
        muat_draft_inbound(PREFIX_APP, st.session_state.operator)

draft_out = st.session_state.get("outbound_draft")
if draft_out and st.session_state.slide == 1:
    with st.container(border=True):
        st.info(
            f"💾 **Ditemukan Draft Penurunan Barang Tertunda** *(disimpan {draft_out.get('saved_at', '-')[-8:]} WIB)*:\n\n"
            f"📅 Jadwal: **{draft_out.get('jadwal_kirim', '-')}** | 🏢 Customer: **{draft_out.get('target_penerima', '-')}**"
        )
        c_dr1, c_dr2 = st.columns(2)
        with c_dr1:
            if st.button("▶️ LANJUTKAN DRAFT", type="primary", use_container_width=True, key="btn_resume_out_draft"):
                st.session_state.out_jadwal_pilih = draft_out.get('jadwal_kirim')
                st.session_state.out_customer_pilih = draft_out.get('target_penerima')
                st.session_state.pop("_last_out_draft_sig", None)
                pindah_slide(2)
                st.rerun()
        with c_dr2:
            if st.button("🗑️ Hapus Draft", use_container_width=True, key="btn_del_out_draft"):
                core.hapus_draft_outbound(PREFIX_APP, st.session_state.operator)
                st.session_state.outbound_draft = None
                st.session_state.pop("_last_out_draft_sig", None)
                st.rerun()

draft_inb = st.session_state.get("inbound_draft")
if draft_inb and st.session_state.slide == 1:
    with st.container(border=True):
        st.info(
            f"💾 **Ada Draft Inbound Bongkaran Belum Selesai:** "
            f"**{draft_inb.get('item', '-')}** (Lot: `{draft_inb.get('in_lot', '-')}`)"
        )
        c_bi1, c_bi2 = st.columns([2.5, 1.2])
        with c_bi1:
            if st.button("▶️ LANJUTKAN BONGKARAN", type="primary", use_container_width=True, key="btn_resume_bongkaran_ltout2"):
                st.session_state.mode_transaksi = "BONGKARAN"
                st.session_state.in_jenis_inbound = "BONGKARAN"
                st.session_state.in_cart = draft_inb.get("in_cart") or []
                st.session_state.kategori = draft_inb.get("kategori")
                st.session_state.gramasi = draft_inb.get("gramasi")
                st.session_state.item = draft_inb.get("item")
                st.session_state.pilih_part = draft_inb.get("pilih_part")
                st.session_state.in_lot = draft_inb.get("in_lot")
                st.session_state.in_qty_p = draft_inb.get("in_qty_p")
                st.session_state.in_qty_c = draft_inb.get("in_qty_c")
                st.session_state.in_tipe_c = draft_inb.get("in_tipe_c")
                st.session_state.in_sisi_masuk = draft_inb.get("in_sisi_masuk") or "BELAKANG"
                st.session_state.in_rak_skip = draft_inb.get("in_rak_skip") or []
                st.session_state.alokasi_terpilih = draft_inb.get("alokasi_terpilih") or []
                pindah_slide(int(draft_inb.get("last_slide") or 6))
                st.rerun()
        with c_bi2:
            if st.button("🗑️ Hapus", use_container_width=True, key="btn_del_draft_bongkaran_ltout2"):
                hapus_draft_inbound(PREFIX_APP, st.session_state.operator)
                st.session_state.inbound_draft = None
                st.rerun()

# Muat data rak, QC map & jadwal pengiriman PPIC
semua_data = core.get_all_racking_data() or []
qc_map = core.get_qc_approval_map() or {}
df_jadwal_ppic = muat_df_jadwal_pengiriman()

df_all = pd.DataFrame(semua_data) if semua_data else pd.DataFrame()
if not df_all.empty:
    for col_opt in ['Jadwal Kirim', 'Target Penerima', 'Approval QC', 'Keterangan', 'Catatan']:
        df_all[col_opt] = df_all[col_opt].apply(core.clean_str) if col_opt in df_all.columns else ""
    df_all['Kolom_Clean'] = df_all['Kolom'].apply(core.clean_str).str.upper()
    df_all['Baris_Int'] = pd.to_numeric(df_all['Baris'], errors='coerce').fillna(0).astype(int)
    df_plotted_rak = df_all[
        (df_all['Kolom_Clean'] != 'S') &
        (df_all['Jadwal Kirim'] != "") &
        (df_all['Target Penerima'] != "")
    ].copy()
else:
    df_plotted_rak = pd.DataFrame()

# ==========================================================
# SLIDE 1: TOMBOL BONGKARAN + PILIH JADWAL KIRIM & CUSTOMER
# ==========================================================
if st.session_state.slide == 1:
    if st.button("📥 INBOUND BONGKARAN (PLANT LAIN)", use_container_width=True, key="btn_start_bongkaran_ltout2"):
        st.session_state.mode_transaksi = "BONGKARAN"
        st.session_state.in_jenis_inbound = "BONGKARAN"
        st.session_state.in_cart = []
        st.session_state.in_sisi_masuk = "BELAKANG"
        for k_rst in [
            "kategori", "gramasi", "item", "pilih_part",
            "in_lot", "in_qty_p", "in_qty_c", "in_tipe_c",
            "in_rak_skip", "alokasi_terpilih",
        ]:
            st.session_state[k_rst] = None
        pindah_slide(2)
        st.rerun()

    st.divider()
    st.markdown("### 📅 1. Pilih Jadwal Kirim & Customer")

    jadwal_set = set()
    if not df_plotted_rak.empty:
        jadwal_set.update(df_plotted_rak['Jadwal Kirim'].unique().tolist())
    if not df_jadwal_ppic.empty and "Jadwal Kirim" in df_jadwal_ppic.columns:
        df_j_aktif = df_jadwal_ppic[
            ~df_jadwal_ppic.get("Status", pd.Series("", index=df_jadwal_ppic.index)).str.upper().isin(["CANCELLED", "BATAL", "SELESAI", "COMPLETED"])
        ]
        jadwal_set.update([j for j in df_j_aktif["Jadwal Kirim"].unique().tolist() if j])

    if not jadwal_set:
        st.info("📭 Saat ini belum ada jadwal pengiriman yang di-plot PPIC di rak gudang (A–G).")
    else:
        daftar_jadwal = sorted(list(jadwal_set), key=core.parse_tgl_kirim_sort)
        idx_def = daftar_jadwal.index(st.session_state.out_jadwal_pilih) if st.session_state.out_jadwal_pilih in daftar_jadwal else 0
        pilih_jadwal = st.selectbox("📆 Tanggal Jadwal Kirim:", options=daftar_jadwal, index=idx_def)

        df_by_jk = df_plotted_rak[df_plotted_rak['Jadwal Kirim'] == pilih_jadwal].copy() if not df_plotted_rak.empty else pd.DataFrame()
        df_j_by_jk = df_jadwal_ppic[df_jadwal_ppic['Jadwal Kirim'] == pilih_jadwal].copy() if (not df_jadwal_ppic.empty and "Jadwal Kirim" in df_jadwal_ppic.columns) else pd.DataFrame()

        cust_set = set()
        if not df_by_jk.empty:
            cust_set.update(df_by_jk['Target Penerima'].unique().tolist())
        if not df_j_by_jk.empty and "Target Penerima" in df_j_by_jk.columns:
            cust_set.update([c for c in df_j_by_jk['Target Penerima'].unique().tolist() if c])

        daftar_cust = sorted(list(cust_set))
        st.markdown(f"**Daftar Pengiriman Tanggal `{pilih_jadwal}`:**")

        for idx_c, cust_name in enumerate(daftar_cust):
            df_app_c, df_blk_c = core.scan_plotting_untuk_outbound(semua_data, pilih_jadwal, cust_name, qc_map)
            tot_app_p = int(df_app_c['Pallet'].sum()) if not df_app_c.empty else 0
            tot_app_d = int(df_app_c['Dus'].sum()) if not df_app_c.empty else 0
            tot_blk_lot = len(df_blk_c)

            # Hitung target dari tabel jadwal_pengiriman jika tersedia
            info_target_ppic = ""
            if not df_j_by_jk.empty and "Target Penerima" in df_j_by_jk.columns:
                sub_jc = df_j_by_jk[df_j_by_jk["Target Penerima"] == cust_name]
                if not sub_jc.empty:
                    tgt_p_sum = int(pd.to_numeric(sub_jc.get("Qty_Pallet", sub_jc.get("qty_pallet", 0)), errors="coerce").fillna(0).sum())
                    tgt_d_sum = int(pd.to_numeric(sub_jc.get("Qty_Pecahan", sub_jc.get("qty_pecahan", 0)), errors="coerce").fillna(0).sum())
                    pec_t_str = f" + {tgt_d_sum} Pecahan" if tgt_d_sum > 0 else ""
                    info_target_ppic = f"🎯 Target PPIC: **{tgt_p_sum} Palet{pec_t_str}**  |  "

            with st.container(border=True):
                if not df_app_c.empty and tot_blk_lot == 0:
                    badge_html = "<span style='background:#10B981;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>✅ SIAP TURUN (ALL APPROVED)</span>"
                elif not df_app_c.empty and tot_blk_lot > 0:
                    badge_html = f"<span style='background:#F59E0B;color:black;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>⚠️ PARSIAL ({tot_blk_lot} Lot Belum QC)</span>"
                elif tot_blk_lot > 0:
                    badge_html = "<span style='background:#DC2626;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>🔒 MENUNGGU APPROVAL QC</span>"
                else:
                    badge_html = "<span style='background:#6B7280;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>⏳ BELUM TER-PLOT DI RAK</span>"

                st.markdown(
                    f"<div style='display:flex;justify-content:space-between;align-items:center;'>"
                    f"<span style='font-size:17px;font-weight:bold;'>🏢 {core.escape_html(cust_name)}</span>"
                    f"{badge_html}</div>",
                    unsafe_allow_html=True
                )
                pec_info = f" + {tot_app_d} Pecahan" if tot_app_d > 0 else ""
                st.caption(
                    f"{info_target_ppic}"
                    f"📦 Siap Turun (Approved QC): **{tot_app_p} Palet{pec_info}** ({len(df_app_c)} Lokasi/Lot)  |  "
                    f"Terkunci QC: **{tot_blk_lot} Lot**"
                )

                if st.button(
                    "🚚 BUKA DAFTAR PENGAMBILAN ➔" if not df_app_c.empty else "🔍 LIHAT DETAIL STATUS QC",
                    type="primary" if not df_app_c.empty else "secondary",
                    use_container_width=True,
                    key=f"btn_cust_outb_{idx_c}"
                ):
                    st.session_state.out_jadwal_pilih = pilih_jadwal
                    st.session_state.out_customer_pilih = cust_name
                    pindah_slide(2)
                    st.rerun()

# ==========================================================
# ALUR INBOUND BONGKARAN (SLIDE 2 - 7)
# ==========================================================
elif is_bongkaran_mode:
    if st.session_state.slide in (2, 3, 4):
        render_pemilihan_produk(
            df_master,
            allow_back_to_slide1=True,
            back_label="🔙 KEMBALI KE JADWAL PENGIRIMAN",
        )
    elif st.session_state.slide in (5, 6, 7):
        render_alur_inbound_terpadu(
            prefix_app=PREFIX_APP,
            judul_inbound="Inbound Bongkaran (Plant Lain)",
            default_sisi_masuk="BELAKANG",
            jenis_log="INBOUND BONGKARAN (Remote)",
            judul_tele="INBOUND BONGKARAN - RACK NAVIGATOR",
            mode_undo_label="INBOUND BONGKARAN",
            reset_keys=RESET_KEYS_ALL,
            max_items=2,
        )

# ==========================================================
# SLIDE 2: DAFTAR LOKASI APPROVED QC & KONFIRMASI TURUN KE S-1
# ==========================================================
elif st.session_state.slide == 2:
    jk_aktif = st.session_state.out_jadwal_pilih
    cust_aktif = st.session_state.out_customer_pilih

    if st.button("🔙 GANTI CUSTOMER / JADWAL"):
        pindah_slide(1)
        st.rerun()

    st.markdown("### 🚚 2. Turunkan Barang ke Staging (S-1)")
    st.info(f"📅 **Jadwal Kirim:** `{jk_aktif}`  \n🏢 **Target Penerima:** **{cust_aktif}**")

    # Tampilkan ringkasan target jadwal dari PPIC jika ada
    if not df_jadwal_ppic.empty and "Jadwal Kirim" in df_jadwal_ppic.columns and "Target Penerima" in df_jadwal_ppic.columns:
        df_j_detail = df_jadwal_ppic[
            (df_jadwal_ppic["Jadwal Kirim"] == jk_aktif) &
            (df_jadwal_ppic["Target Penerima"] == cust_aktif)
        ]
        if not df_j_detail.empty:
            with st.expander("📋 Rincian Target Order Jadwal PPIC", expanded=False):
                for _, rjd in df_j_detail.iterrows():
                    nm_j = core.clean_str(rjd.get("Nama Produk", "-"))
                    pn_j = core.clean_str(rjd.get("Part Number", "-")).upper()
                    sat_j = core.get_satuan_kemasan(pn_j)
                    qp_j = int(pd.to_numeric(rjd.get("Qty_Pallet", rjd.get("qty_pallet", 0)), errors="coerce") or 0)
                    qd_j = int(pd.to_numeric(rjd.get("Qty_Pecahan", rjd.get("qty_pecahan", 0)), errors="coerce") or 0)
                    st_j = core.clean_str(rjd.get("Status", "-"))
                    pec_j = f" + {qd_j} {sat_j}" if qd_j > 0 else ""
                    st.markdown(f"- **{nm_j}** (`{pn_j}`): Target **{qp_j} Palet{pec_j}** — Status: `{st_j}`")

    # Otomatis alihkan plot jika ada lot SKIPPED dari QC
    hasil_auto_sub = core.sinkronkan_auto_substitusi_jadwal(jk_aktif, cust_aktif, qc_map)
    if hasil_auto_sub:
        semua_data = core.get_all_racking_data() or []
        qc_map = core.get_qc_approval_map() or {}
        for sub_it in hasil_auto_sub:
            alasan_txt = f" (Alasan QC: *{sub_it['alasan_skip']}*)" if sub_it.get("alasan_skip") else ""
            if sub_it["pengganti_list"]:
                ringkas_pg = ", ".join(
                    f"Rak {p['Lokasi']} (Lot {p['Lot Number']}: {p['Pallet']}P"
                    + (f"+{p['Dus']}{p['Satuan']}" if p['Dus'] > 0 else "") + ")"
                    for p in sub_it["pengganti_list"]
                )
                st.info(
                    f"🔄 **Auto-Substitusi FIFO:** Lot `{sub_it['lot_skip']}` di-SKIP QC{alasan_txt} "
                    f"dan otomatis dialihkan ke **{ringkas_pg}**."
                )
            if sub_it["kurang_utuh"] > 0 or sub_it["kurang_pecahan"] > 0:
                st.warning(
                    f"⚠️ Stok bebas tidak mencukupi seluruh penggantian Lot `{sub_it['lot_skip']}`{alasan_txt} "
                    f"(masih kurang {sub_it['kurang_utuh']} Palet"
                    + (f" + {sub_it['kurang_pecahan']} Pecahan" if sub_it["kurang_pecahan"] > 0 else "") + ")."
                )

    df_approved, df_blocked = core.scan_plotting_untuk_outbound(semua_data, jk_aktif, cust_aktif, qc_map)

    if not df_blocked.empty:
        with st.expander(f"🔒 {len(df_blocked)} Lokasi/Lot Belum Approved QC / Di-Skip (Terkunci)", expanded=df_approved.empty):
            st.caption("Barang di bawah ini TIDAK BOLEH diturunkan sebelum berstatus APPROVED QC:")
            for _, rb in df_blocked.iterrows():
                cat_qc_b = core.clean_str(rb.get("QC_Catatan", ""))
                st_lbl = f"⏭️ SKIPPED QC ({cat_qc_b})" if rb['QC_Status'] == "SKIPPED" else "⏳ Menunggu QC"
                pec_b = f" + {rb['Dus']} {rb['Satuan']}" if rb['Dus'] > 0 else ""
                st.markdown(
                    f"- **Rak {rb['Lokasi']}** | {rb['Nama Produk']} | Lot `{rb['Lot Number']}` "
                    f"({rb['Pallet']}P{pec_b}) — **{st_lbl}**"
                )

    if df_approved.empty:
        st.error("🚫 Belum ada palet berstatus **APPROVED QC** untuk customer ini. Hubungi petugas QC terlebih dahulu.")
    else:
        st.caption(
            "📋 *Urutan Strict FIFO. Perhatikan peruntukan penerima & syarat khusus dari QC pada masing-masing lot "
            "sebelum menurunkan barang ke Staging (S-1).*"
        )

        saved_items_map = {}
        saved_lot_actual_map = {}
        if (draft_out
                and draft_out.get("jadwal_kirim") == jk_aktif
                and draft_out.get("target_penerima") == cust_aktif):
            saved_items_map = draft_out.get("items_state", {})
            saved_lot_actual_map = draft_out.get("lot_actual_state", {})

        daftar_eksekusi = []
        draft_items_to_save = {}

        for idx, r in df_approved.iterrows():
            loc_str = r['Lokasi']
            pn_now = r['Part Number']
            nama_now = r['Nama Produk']
            lot_now = r['Lot Number']
            satuan = r['Satuan']
            max_p = int(r['Pallet'])
            max_d = int(r['Dus'])
            akses_str = r['AksesPintu']
            qc_peruntukan = core.clean_str(r.get('QC_Peruntukan', ''))
            qc_syarat = core.clean_str(r.get('QC_Catatan', ''))
            row_uid = f"{loc_str}_{pn_now}_{lot_now}"

            prev_st = saved_items_map.get(row_uid, {})
            def_chk = prev_st.get("checked", True)
            def_tp = min(max_p, int(prev_st.get("turun_p", max_p)))
            def_td = min(max_d, int(prev_st.get("turun_d", max_d)))

            with st.container(border=True):
                c_top1, c_top2 = st.columns([3.2, 1.3])
                with c_top1:
                    st.markdown(
                        f"<div style='font-size:19px;font-weight:bold;'>#{idx+1}  📍 RAK {loc_str}  |  🏷️ <code>{lot_now}</code></div>",
                        unsafe_allow_html=True
                    )
                with c_top2:
                    ikut_turun = st.checkbox(
                        "✅ Ambil",
                        value=def_chk,
                        key=f"chk_take_{jk_aktif}_{cust_aktif}_{row_uid}"
                    )

                st.markdown(f"📦 {core.format_nama_warna_bold(nama_now)} (`{pn_now}`)", unsafe_allow_html=True)

                if qc_peruntukan:
                    st.markdown(
                        f"<span style='background:#1D4ED8;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>"
                        f"🎯 Peruntukan QC: {core.escape_html(qc_peruntukan)}</span>",
                        unsafe_allow_html=True
                    )
                if qc_syarat:
                    st.warning(f"📋 **Syarat Khusus QC:** {qc_syarat}")

                akses_color = "#10B981" if "DEPAN" in akses_str or "BELAKANG (" in akses_str else "#F59E0B"
                st.markdown(
                    f"🚪 **Akses:** <span style='color:{akses_color};font-weight:bold;'>{akses_str}</span>  |  "
                    f"📊 **Plot Tersedia:** **{max_p} Palet**" + (f" + **{max_d} {satuan}**" if max_d > 0 else ""),
                    unsafe_allow_html=True
                )
                if r.get('Catatan'):
                    st.caption(f"🔖 Catatan Rak: {r['Catatan']}")

                c_q1, c_q2 = st.columns(2)
                with c_q1:
                    val_tp = st.number_input(
                        "Palet Utuh Turun ke S-1",
                        min_value=0,
                        max_value=max_p,
                        value=def_tp if ikut_turun else 0,
                        step=1,
                        disabled=not ikut_turun,
                        key=f"tp_{jk_aktif}_{cust_aktif}_{row_uid}"
                    )
                with c_q2:
                    val_td = st.number_input(
                        f"Pecahan Turun ({satuan})",
                        min_value=0,
                        max_value=max_d,
                        value=def_td if ikut_turun else 0,
                        step=1,
                        disabled=not ikut_turun or max_d == 0,
                        key=f"td_{jk_aktif}_{cust_aktif}_{row_uid}"
                    )

                draft_items_to_save[row_uid] = {
                    "checked": bool(ikut_turun),
                    "turun_p": int(val_tp),
                    "turun_d": int(val_td)
                }

                if ikut_turun and (val_tp > 0 or val_td > 0):
                    daftar_eksekusi.append({
                        'Kolom': r['Kolom'],
                        'Baris': int(r['Baris']),
                        'Lokasi': loc_str,
                        'Part Number': pn_now,
                        'Nama Produk': nama_now,
                        'Lot Number': lot_now,
                        'Satuan': satuan,
                        'AksesPintu': akses_str,
                        'QC_Peruntukan': qc_peruntukan,
                        'QC_Syarat': qc_syarat,
                        'Plot_P': max_p,
                        'Plot_D': max_d,
                        'Turun_P': int(val_tp),
                        'Turun_D': int(val_td)
                    })

        # ==========================================================
        # CHECKLIST VERIFIKASI STOK AKTUAL SETIAP LOT (AKHIR KONFIRMASI)
        # ==========================================================
        st.divider()
        st.markdown("#### ✅ Checklist Verifikasi Stok Aktual per Lot")
        st.caption(
            "Pastikan kesesuaian fisik setiap lot yang diturunkan sebelum konfirmasi. "
            "Hilangkan centang jika ditemukan selisih/ketidaksesuaian fisik di lapangan."
        )

        lot_actual_state_to_save = {}
        lot_actual_status_map = {}

        if not daftar_eksekusi:
            st.info("Belum ada lot terpilih untuk diverifikasi.")
        else:
            lot_groups = {}
            for item_ek in daftar_eksekusi:
                l_key = f"{item_ek['Part Number']}_{item_ek['Lot Number']}"
                if l_key not in lot_groups:
                    lot_groups[l_key] = {
                        "Part Number": item_ek["Part Number"],
                        "Nama Produk": item_ek["Nama Produk"],
                        "Lot Number": item_ek["Lot Number"],
                        "Satuan": item_ek["Satuan"],
                        "QC_Peruntukan": item_ek.get("QC_Peruntukan", ""),
                        "Lokasi_List": [],
                        "Plot_P": 0,
                        "Plot_D": 0,
                        "Turun_P": 0,
                        "Turun_D": 0,
                    }
                lot_groups[l_key]["Lokasi_List"].append(item_ek["Lokasi"])
                lot_groups[l_key]["Plot_P"] += item_ek["Plot_P"]
                lot_groups[l_key]["Plot_D"] += item_ek["Plot_D"]
                lot_groups[l_key]["Turun_P"] += item_ek["Turun_P"]
                lot_groups[l_key]["Turun_D"] += item_ek["Turun_D"]

            for l_key, lg in lot_groups.items():
                prev_lot_st = saved_lot_actual_map.get(l_key, {})
                auto_sesuai = (lg["Turun_P"] == lg["Plot_P"]) and (lg["Turun_D"] == lg["Plot_D"])
                def_lot_ok = prev_lot_st.get("is_aktual", auto_sesuai)
                def_lot_note = prev_lot_st.get("catatan", "")

                pec_turun_s = f" + {lg['Turun_D']} {lg['Satuan']}" if lg["Turun_D"] > 0 else ""
                pec_plot_s = f" + {lg['Plot_D']} {lg['Satuan']}" if lg["Plot_D"] > 0 else ""
                lok_unik_s = ", ".join(sorted(set(lg["Lokasi_List"])))
                tag_u_lg = f" | Untuk: <b>{core.escape_html(lg['QC_Peruntukan'])}</b>" if lg["QC_Peruntukan"] else ""

                with st.container(border=True):
                    c_ck1, c_ck2 = st.columns([2.6, 1.4])
                    with c_ck1:
                        st.markdown(
                            f"🏷️ **Lot `{lg['Lot Number']}`** — {lg['Nama Produk']}  \n"
                            f"<span style='font-size:12px;opacity:0.85;'>"
                            f"Rak: <b>{lok_unik_s}</b> | Turun: <b>{lg['Turun_P']}P{pec_turun_s}</b> "
                            f"(Plot: {lg['Plot_P']}P{pec_plot_s}){tag_u_lg}"
                            f"</span>",
                            unsafe_allow_html=True
                        )
                    with c_ck2:
                        is_aktual = st.checkbox(
                            "Stok Aktual",
                            value=bool(def_lot_ok),
                            key=f"chk_akt_lot_{jk_aktif}_{cust_aktif}_{l_key}"
                        )

                    cat_lot_akt = ""
                    if not is_aktual:
                        st.warning(f"⚠️ Lot `{lg['Lot Number']}` ditandai **TIDAK AKTUAL** (selisih fisik akan dilaporkan ke PPIC & Log).")
                        cat_lot_akt = st.text_input(
                            f"Keterangan Selisih Fisik Lot {lg['Lot Number']}:",
                            value=def_lot_note,
                            placeholder="Cth: Fisik di rak kurang 1 palet / kemasan rusak",
                            key=f"note_akt_lot_{jk_aktif}_{cust_aktif}_{l_key}"
                        )

                    lot_actual_status_map[l_key] = {
                        "is_aktual": bool(is_aktual),
                        "catatan": cat_lot_akt.strip()
                    }
                    lot_actual_state_to_save[l_key] = {
                        "is_aktual": bool(is_aktual),
                        "catatan": cat_lot_akt.strip()
                    }

            for item_ek in daftar_eksekusi:
                l_key = f"{item_ek['Part Number']}_{item_ek['Lot Number']}"
                st_info = lot_actual_status_map.get(l_key, {"is_aktual": True, "catatan": ""})
                item_ek["Stok_Aktual"] = st_info["is_aktual"]
                item_ek["Catatan_Aktual"] = st_info["catatan"]

        draft_sig = f"{jk_aktif}|{cust_aktif}|{draft_items_to_save}|{lot_actual_state_to_save}"
        if st.session_state.get("_last_out_draft_sig") != draft_sig:
            core.simpan_draft_outbound(PREFIX_APP, st.session_state.operator, {
                "jadwal_kirim": jk_aktif,
                "target_penerima": cust_aktif,
                "items_state": draft_items_to_save,
                "lot_actual_state": lot_actual_state_to_save
            })
            st.session_state["_last_out_draft_sig"] = draft_sig

        catatan_muat = st.text_input(
            "📝 Catatan Pengiriman / No. Polisi Truk (Opsional):",
            placeholder="Cth: Truk B 9123 KLA / Sopir Pak Hendra",
            key="cat_outbound_staging"
        )

        tot_turun_p = sum(x['Turun_P'] for x in daftar_eksekusi)
        tot_turun_d = sum(x['Turun_D'] for x in daftar_eksekusi)
        jml_lot_tidak_aktual = sum(1 for v in lot_actual_status_map.values() if not v["is_aktual"])

        if not daftar_eksekusi:
            st.warning("⚠️ Centang minimal 1 lokasi dengan kuantitas > 0 untuk diturunkan ke Staging (S-1).")
        else:
            status_akt_ringkas = (
                "✅ Seluruh lot terverifikasi **Stok Aktual**."
                if jml_lot_tidak_aktual == 0
                else f"⚠️ Terdapat **{jml_lot_tidak_aktual} lot** ditandai **Tidak Aktual**."
            )
            st.success(
                f"📋 **Ringkasan Siap Turun ke Staging (S-1):** **{tot_turun_p} Palet Utuh**"
                + (f" + **{tot_turun_d} Pecahan**" if tot_turun_d > 0 else "")
                + f" dari **{len(daftar_eksekusi)} lokasi rak**.  \n{status_akt_ringkas}"
            )

            if st.button("🚚 KONFIRMASI TURUNKAN KE STAGING (S-1)", type="primary", use_container_width=True):
                with st.spinner("Memindahkan palet terpilih ke Staging (S-1)..."):
                    kolom_unik = sorted({x['Kolom'] for x in daftar_eksekusi})
                    doc_refs_asal = {
                        k: core.db.collection(core.NAMA_DATABASE).document(f"Kolom_{k}")
                        for k in kolom_unik
                    }
                    doc_ref_staging = core.db.collection(core.NAMA_DATABASE).document("Kolom_S")
                    transaction = core.db.transaction()

                    try:
                        backup_dict, ringkasan_eks = core.proses_turun_plotting_ke_staging_multi(
                            transaction,
                            doc_refs_asal,
                            doc_ref_staging,
                            daftar_eksekusi,
                            jk_aktif,
                            cust_aktif,
                            st.session_state.operator,
                            catatan_muat
                        )

                        # Sinkronkan realisasi penurunan ke tabel jadwal_pengiriman
                        sinkronkan_realisasi_ke_jadwal_db(
                            jk_aktif,
                            cust_aktif,
                            ringkasan_eks,
                            st.session_state.operator
                        )

                        tele_lines = []
                        for re_it in ringkasan_eks:
                            isi_pal, pcs_pec = get_konversi_pcs_item(re_it['Part Number'], re_it['Nama Produk'])
                            tot_pcs_it = (re_it['Turun_P'] * isi_pal) + (re_it['Turun_D'] * pcs_pec)
                            pec_s = f" + {re_it['Turun_D']} {re_it['Satuan']}" if re_it['Turun_D'] > 0 else ""
                            is_akt_it = bool(re_it.get('Stok_Aktual', True))
                            cat_akt_it = core.clean_str(re_it.get('Catatan_Aktual', ''))
                            qc_peruntukan_it = core.clean_str(re_it.get('QC_Peruntukan', ''))
                            qc_syarat_it = core.clean_str(re_it.get('QC_Syarat', ''))

                            tag_akt_tele = "✅ Aktual" if is_akt_it else f"⚠️ <b>TIDAK AKTUAL</b>{f' ({core.escape_html(cat_akt_it)})' if cat_akt_it else ''}"
                            tag_u_tele = f" | 🎯 <b>{core.escape_html(qc_peruntukan_it)}</b>" if qc_peruntukan_it else ""
                            tag_sy_tele = f" | 📋 <i>{core.escape_html(qc_syarat_it)}</i>" if qc_syarat_it else ""

                            ket_lg = (
                                f"Customer: {cust_aktif} ({jk_aktif}) | Op: {st.session_state.operator} | "
                                f"Turun ke S-1: {re_it['Turun_P']}P{pec_s} | "
                                f"Stok Fisik: {'AKTUAL' if is_akt_it else 'TIDAK AKTUAL'}"
                            )
                            if qc_peruntukan_it:
                                ket_lg += f" | Untuk: {qc_peruntukan_it}"
                            if qc_syarat_it:
                                ket_lg += f" | Syarat QC: {qc_syarat_it}"
                            if cat_akt_it:
                                ket_lg += f" ({cat_akt_it})"
                            if catatan_muat.strip():
                                ket_lg += f" | Catatan: {catatan_muat.strip()}"

                            core.catat_log_mutasi(
                                "TURUN KE STAGING (OUTBOUND)",
                                re_it['Kolom'],
                                re_it['Baris'],
                                re_it['Nama Produk'],
                                re_it['Part Number'],
                                re_it['Lot Number'],
                                re_it['Turun_P'],
                                re_it['Turun_D'],
                                tot_pcs_it,
                                ket_lg
                            )

                            tele_lines.append(
                                f"• Rak <b>{re_it['Kolom']}-{re_it['Baris']}</b> | "
                                f"{core.escape_html(re_it['Nama Produk'])} (Lot <code>{core.escape_html(re_it['Lot Number'])}</code>): "
                                f"<b>{re_it['Turun_P']}P{pec_s}</b> [{tag_akt_tele}]{tag_u_tele}{tag_sy_tele}"
                            )

                        pesan_tele = (
                            f"🚚 <b>TURUN KE STAGING (S-1) - RACK NAVIGATOR</b>\n"
                            f"━━━━━━━━━━━━━━━━━━\n"
                            f"📅 <b>Jadwal Kirim:</b> {core.escape_html(jk_aktif)}\n"
                            f"🏢 <b>Customer:</b> {core.escape_html(cust_aktif)}\n"
                            f"👤 <b>Operator Forklift:</b> {core.escape_html(st.session_state.operator)}\n"
                            f"📦 <b>Rincian Barang di Staging S-1:</b>\n" + "\n".join(tele_lines) + "\n"
                        )
                        if catatan_muat.strip():
                            pesan_tele += f"📝 <b>Catatan:</b> <i>{core.escape_html(catatan_muat.strip())}</i>\n"
                        core.kirim_notif_telegram(pesan_tele)

                        core.hapus_draft_outbound(PREFIX_APP, st.session_state.operator)
                        st.session_state.outbound_draft = None
                        st.session_state.pop("_last_out_draft_sig", None)
                        core.get_all_racking_data.clear()

                        msg_sukses = (
                            f"Berhasil menurunkan {tot_turun_p}P"
                            + (f" + {tot_turun_d} Pecahan" if tot_turun_d > 0 else "")
                            + f" untuk {cust_aktif} ke Staging (S-1)."
                        )
                        core.simpan_undo_firestore(
                            PREFIX_APP,
                            st.session_state.operator,
                            backup_dict,
                            msg_sukses,
                            mode_label="OUTBOUND STAGING"
                        )

                        st.session_state.out_last_summary = {
                            "jadwal_kirim": jk_aktif,
                            "target_penerima": cust_aktif,
                            "items": ringkasan_eks
                        }
                        st.toast(msg_sukses, icon="✅")
                        pindah_slide(3)
                        st.rerun()

                    except ValueError as err:
                        st.error(f"❌ Validasi Stok: {err}")
                    except Exception as err:
                        st.error(f"❌ Kesalahan Sistem: {err}")

# ==========================================================
# SLIDE 3: SELESAI & LAPOR SISA BUFFER DI STAGING (S-1)
# ==========================================================
elif st.session_state.slide == 3:
    last_sum = st.session_state.get("out_last_summary") or {}
    jk_done = last_sum.get("jadwal_kirim", "-")
    cust_done = last_sum.get("target_penerima", "-")
    items_done = last_sum.get("items", [])

    st.success(f"✅ **Barang untuk `{cust_done}` (Jadwal `{jk_done}`) sudah berada di Staging (`S-1`).**")

    items_tidak_aktual = [x for x in items_done if not x.get("Stok_Aktual", True)]
    if items_tidak_aktual:
        with st.container(border=True):
            st.warning("⚠️ **Catatan Verifikasi Stok Tidak Aktual:**")
            for x_na in items_tidak_aktual:
                ket_na = f" — *{x_na['Catatan_Aktual']}*" if x_na.get("Catatan_Aktual") else ""
                st.markdown(f"- Rak **{x_na['Kolom']}-{x_na['Baris']}** | {x_na['Nama Produk']} | Lot `{x_na['Lot Number']}`{ket_na}")

    with st.container(border=True):
        st.markdown("#### 🛡️ Lapor Sisa Buffer di Staging (`S-1`) ke Admin PPIC")
        st.caption(
            "Jika setelah muat ke truk selesai ternyata ada palet cadangan/buffer yang tersisa di Staging `S-1`, "
            "laporkan di sini agar Admin PPIC mendapat notifikasi Telegram beserta rekomendasi rak masuk kembali."
        )

        if not items_done:
            st.info("Tidak ada daftar item dari transaksi terakhir.")
        else:
            opsi_buf_items = [
                f"{x['Nama Produk']} | Lot {x['Lot Number']} ({x['Part Number']})"
                for x in items_done
            ]
            pilih_buf_lbl = st.selectbox("Pilih Item & Lot yang Tersisa di S-1:", options=opsi_buf_items)
            idx_buf = opsi_buf_items.index(pilih_buf_lbl)
            it_buf = items_done[idx_buf]
            satuan_buf = it_buf['Satuan']

            c_b1, c_b2 = st.columns(2)
            with c_b1:
                sisa_buf_p = st.number_input("Sisa Palet Utuh di S-1:", min_value=0, value=1, step=1, key="buf_sisa_p")
            with c_b2:
                sisa_buf_d = st.number_input(f"Sisa Pecahan ({satuan_buf}):", min_value=0, value=0, step=1, key="buf_sisa_d")

            ket_buf = st.text_input(
                "Keterangan Tambahan (Opsional):",
                placeholder="Cth: Muatan truk penuh, sisa 1 palet buffer di S-1",
                key="buf_ket_input"
            )

            if st.button("📲 KIRIM LAPORAN SISA BUFFER KE TELEGRAM PPIC", type="primary", use_container_width=True):
                if sisa_buf_p == 0 and sisa_buf_d == 0:
                    st.warning("⚠️ Isi minimal 1 palet atau pecahan yang tersisa di Staging S-1.")
                else:
                    with st.spinner("Mencari rekomendasi rak kembalinya & mengirim laporan..."):
                        fresh_data = core.get_all_racking_data() or []
                        df_rek_kembali = core.hitung_kandidat_rak_inbound(
                            fresh_data,
                            it_buf['Nama Produk'],
                            it_buf['Part Number'],
                            sisi_masuk="DEPAN",
                            target_lot=it_buf['Lot Number']
                        )
                        saran_rak_str = "-"
                        if not df_rek_kembali.empty:
                            top_raks = [
                                f"{rk['Loc']} ({rk['Status']})"
                                for _, rk in df_rek_kembali.head(3).iterrows()
                            ]
                            saran_rak_str = ", ".join(top_raks)

                        pec_b_str = f" + {sisa_buf_d} {satuan_buf}" if sisa_buf_d > 0 else ""
                        pesan_buf = (
                            f"🛡️ <b>LAPORAN SISA BUFFER STAGING (S-1) - RACK NAVIGATOR</b>\n"
                            f"━━━━━━━━━━━━━━━━━━\n"
                            f"🏢 <b>Ex Customer:</b> {core.escape_html(cust_done)} ({core.escape_html(jk_done)})\n"
                            f"📦 <b>Item:</b> {core.escape_html(it_buf['Nama Produk'])}\n"
                            f"🏷️ <b>Lot:</b> <code>{core.escape_html(it_buf['Lot Number'])}</code>\n"
                            f"📊 <b>Sisa Buffer di S-1:</b> <b>{sisa_buf_p} Palet{pec_b_str}</b>\n"
                            f"📍 <b>Saran Rak Masuk Kembali (Depan):</b> {core.escape_html(saran_rak_str)}\n"
                            f"👤 <b>Pelapor:</b> {core.escape_html(st.session_state.operator)}\n"
                        )
                        if ket_buf.strip():
                            pesan_buf += f"📝 <b>Catatan:</b> <i>{core.escape_html(ket_buf.strip())}</i>\n"

                        core.kirim_notif_telegram(pesan_buf)
                        st.success(f"📲 Laporan sisa buffer terkirim ke Telegram PPIC! (Saran rak: **{saran_rak_str}**)")

    st.write("")
    if st.button("🏠 KEMBALI KE DAFTAR JADWAL PENGIRIMAN", use_container_width=True):
        st.session_state.out_last_summary = None
        pindah_slide(1)
        st.rerun()
