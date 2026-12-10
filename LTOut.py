# LTOut.py
import re
import pandas as pd
import streamlit as st
import wms_core as core

st.set_page_config(
    page_title="Outbound Langsung & Bongkaran - Rack Navigator",
    layout="wide",
    initial_sidebar_state="collapsed"
)
core.inject_custom_css(
    accent_color="#F59E0B",
    accent_border="#D97706",
    accent_bg_rgba="rgba(245, 158, 11, 0.12)"
)

PREFIX_APP = "OUT"
OPERATOR_OUTBOUND = ["Maheswara", "Amir", "Bakir", "Danny", "Joko", "Abdul"]
KOLOM_OUTBOUND_AG = ["A", "B", "C", "D", "E", "F", "G"]
df_master = core.load_master_data()

keys_state = [
    'slide', 'mode_transaksi', 'kategori', 'gramasi', 'item', 'pilih_part',
    'in_cart', 'in_jenis_inbound', 'in_lot', 'in_qty_p', 'in_qty_c', 'in_tipe_c',
    'in_sisi_masuk', 'in_rak_skip', 'alokasi_terpilih',
    'out_kolom', 'out_baris', 'out_lot', 'out_catatan_rak', 'out_max_pallet', 'out_max_dus',
    'operator', 'undo_record', 'inbound_draft'
]
for key in keys_state:
    if key not in st.session_state:
        if key == 'slide':
            st.session_state[key] = 0
        elif key in ('in_cart', 'in_rak_skip'):
            st.session_state[key] = []
        elif key == 'in_sisi_masuk':
            st.session_state[key] = "BELAKANG"
        else:
            st.session_state[key] = None

RESET_KEYS_ALL = [
    'mode_transaksi', 'kategori', 'gramasi', 'item', 'pilih_part',
    'in_cart', 'in_jenis_inbound', 'in_lot', 'in_qty_p', 'in_qty_c', 'in_tipe_c',
    'in_sisi_masuk', 'in_rak_skip', 'alokasi_terpilih',
    'out_kolom', 'out_baris', 'out_lot', 'out_catatan_rak', 'out_max_pallet', 'out_max_dus',
    'inbound_draft', '_last_draft_sig'
]

# Atur lebar halaman dinamis: melebar saat 2 item Bongkaran di Slide 6/7, ramping di tengah untuk lainnya
is_side_by_side = (
    st.session_state.get("mode_transaksi") == "BONGKARAN"
    and st.session_state.get("slide") in (6, 7)
    and len(st.session_state.get("in_cart") or []) >= 2
)
max_w_css = "1320px" if is_side_by_side else "760px"
st.markdown(
    f"""
    <style>
        .block-container {{
            max-width: {max_w_css} !important;
            padding-top: 1.5rem !important;
            margin: 0 auto !important;
        }}
    </style>
    """,
    unsafe_allow_html=True,
)


def pindah_slide(tujuan):
    st.session_state.slide = tujuan


def parse_keterangan_slot(row_ket):
    fn_core = getattr(core, "parse_keterangan_stok", None)
    if callable(fn_core):
        return fn_core(row_ket)
    ket_str = core.clean_str(row_ket).lower()
    if not ket_str or ket_str in ["nan", "none", "-", "utuh", "full"]:
        return 1, 0, 0
    if not any(k in ket_str for k in ["pecahan", "eceran", "dus", "sak", "pcs"]):
        return 1, 0, 0

    val_pecahan = 0
    val_eceran = 0
    mp = re.search(r"pecahan\s*:?\s*(\d+)", ket_str)
    if mp:
        val_pecahan += int(mp.group(1))
    else:
        mp_unit = re.search(r"(\d+)\s*(?:dus|box|sak|sac)", ket_str)
        if mp_unit:
            val_pecahan += int(mp_unit.group(1))

    me = re.search(r"eceran\s*:?\s*(\d+)", ket_str)
    if me:
        val_eceran += int(me.group(1))
    else:
        me_unit = re.search(r"(\d+)\s*pcs", ket_str)
        if me_unit:
            val_eceran += int(me_unit.group(1))

    if val_pecahan == 0 and val_eceran == 0 and "pecahan" in ket_str:
        nums = re.findall(r"\d+", ket_str)
        if nums:
            val_pecahan += int(nums[0])

    return 0, val_pecahan, val_eceran


def pulihkan_draft_bongkaran(draft):
    st.session_state.mode_transaksi = "BONGKARAN"
    st.session_state.in_jenis_inbound = "BONGKARAN"
    cart_draft = draft.get("in_cart")
    if not cart_draft and draft.get("item"):
        cart_draft = [
            {
                "kategori": draft.get("kategori") or "",
                "gramasi": draft.get("gramasi") or "",
                "item": draft.get("item") or "",
                "pilih_part": draft.get("pilih_part") or "",
                "jenis_inbound": "BONGKARAN",
                "in_lot": draft.get("in_lot") or "",
                "in_qty_p": int(draft.get("in_qty_p") or 0),
                "in_qty_c": int(draft.get("in_qty_c") or 0),
                "in_tipe_c": draft.get("in_tipe_c") or "Dus",
                "in_sisi_masuk": draft.get("in_sisi_masuk") or "BELAKANG",
                "in_rak_skip": draft.get("in_rak_skip") or [],
                "alokasi_terpilih": draft.get("alokasi_terpilih") or [],
            }
        ]
    st.session_state.in_cart = cart_draft or []
    first = st.session_state.in_cart[0] if st.session_state.in_cart else draft
    st.session_state.kategori = first.get("kategori") or ""
    st.session_state.gramasi = first.get("gramasi") or ""
    st.session_state.item = first.get("item") or ""
    st.session_state.pilih_part = first.get("pilih_part") or ""
    st.session_state.in_lot = first.get("in_lot") or ""
    st.session_state.in_qty_p = int(first.get("in_qty_p") or 0)
    st.session_state.in_qty_c = int(first.get("in_qty_c") or 0)
    st.session_state.in_tipe_c = first.get("in_tipe_c") or "Dus"
    st.session_state.in_sisi_masuk = first.get("in_sisi_masuk") or "BELAKANG"
    st.session_state.in_rak_skip = first.get("in_rak_skip") or []
    st.session_state.alokasi_terpilih = first.get("alokasi_terpilih") or []
    st.session_state.pop("_last_draft_sig", None)
    st.session_state.slide = int(draft.get("last_slide") or 6)


def masuk_operator_tanpa_pin(nama_op):
    st.session_state.operator = nama_op
    core.muat_undo_firestore(PREFIX_APP, nama_op)
    core.muat_draft_inbound(PREFIX_APP, nama_op)
    pindah_slide(1)
    st.rerun()


# ==========================================================
# SLIDE 0: PILIH OPERATOR BERTUGAS (1-TAP TANPA PIN)
# ==========================================================
if st.session_state.slide == 0:
    st.markdown("""
        <div class="db-info-box" style="text-align: center;">
            <div style="font-size: 18px; font-weight: bold; color: #F59E0B;">
                🚚 Outbound Langsung & Bongkaran - Rack Navigator
            </div>
            <div style="font-size: 13px; opacity: 0.8; margin-top: 4px;">
                Pilih Operator Forklift yang Bertugas
            </div>
        </div>
    """, unsafe_allow_html=True)

    st.markdown('<div class="btn-center">', unsafe_allow_html=True)
    for i in range(0, len(OPERATOR_OUTBOUND), 2):
        cols = st.columns(2)
        with cols[0]:
            op1 = OPERATOR_OUTBOUND[i]
            if st.button(f"👤 {op1}", key=f"op_{PREFIX_APP}_{op1}", use_container_width=True):
                masuk_operator_tanpa_pin(op1)
        if i + 1 < len(OPERATOR_OUTBOUND):
            with cols[1]:
                op2 = OPERATOR_OUTBOUND[i + 1]
                if st.button(f"👤 {op2}", key=f"op_{PREFIX_APP}_{op2}", use_container_width=True):
                    masuk_operator_tanpa_pin(op2)
    st.markdown('</div>', unsafe_allow_html=True)

    st.write("")
    with st.expander("➕ Operator Pengganti / Lainnya"):
        op_manual = st.text_input("Ketik Nama Operator", placeholder="Masukkan nama...")
        if st.button("MASUK DENGAN NAMA INI", type="primary", use_container_width=True):
            if op_manual.strip():
                masuk_operator_tanpa_pin(op_manual.strip().title())
            else:
                st.warning("Nama operator tidak boleh kosong.")
    st.stop()

# ==========================================================
# HEADER STATUS, NOTIFIKASI UNDO & PROGRESS BAR
# ==========================================================
mode_badge = ""
if st.session_state.mode_transaksi == "OUTBOUND":
    mode_badge = "  |  <span style='color:#F59E0B;font-weight:bold;'>🚚 OUTBOUND LANGSUNG</span>"
elif st.session_state.mode_transaksi == "BONGKARAN":
    mode_badge = "  |  <span style='color:#0284C7;font-weight:bold;'>📥 INBOUND BONGKARAN</span>"

core.render_header_dan_undo(
    app_title="Outbound Langsung & Bongkaran - Rack Navigator",
    accent_color="#F59E0B",
    prefix_app=PREFIX_APP,
    mode_badge=mode_badge,
    reset_keys=RESET_KEYS_ALL
)
core.render_progress_bar(st.session_state.slide, st.session_state.mode_transaksi)

# ==========================================================
# SLIDE 1: PILIH AKSI UTAMA (2 MENU UTAMA) + BANNER DRAFT
# ==========================================================
if st.session_state.slide == 1:
    st.session_state.mode_transaksi = None

    if st.session_state.get("operator") and not st.session_state.get("inbound_draft"):
        core.muat_draft_inbound(PREFIX_APP, st.session_state.operator)

    draft = st.session_state.get("inbound_draft")
    if draft and (draft.get("in_cart") or draft.get("item")):
        cart_list = draft.get("in_cart") or [draft]
        slide_tujuan_draft = int(draft.get("last_slide") or 6)
        tahap_label = "Konfirmasi Aktual" if slide_tujuan_draft == 7 else "Rekomendasi Lokasi"

        baris_info_draft = []
        for idx_d, it_d in enumerate(cart_list, 1):
            alok_d = it_d.get("alokasi_terpilih") or []
            rak_d = ", ".join(f"{a['Kolom']}-{a['Baris']}" for a in alok_d) or "-"
            pec_d = f" + {it_d.get('in_qty_c', 0)} {it_d.get('in_tipe_c', '')}" if int(it_d.get("in_qty_c") or 0) > 0 else ""
            prefix_d = f"{idx_d}. " if len(cart_list) > 1 else ""
            baris_info_draft.append(
                f"📦 **{prefix_d}{it_d.get('item')}** | Lot: `{it_d.get('in_lot')}`\n"
                f"📊 Total: **{it_d.get('in_qty_p', 0)} Pallet{pec_d}** ➔ Rak **{rak_d}**"
            )

        with st.container(border=True):
            st.warning(
                f"📋 **DRAFT INBOUND BONGKARAN BELUM SELESAI** *(Disimpan {draft.get('saved_at', '')[-8:]} WIB | Tahap: {tahap_label})*\n\n"
                + "\n\n".join(baris_info_draft)
            )
            c_dr1, c_dr2 = st.columns([2.6, 1.4])
            with c_dr1:
                if st.button("➡️ LANJUTKAN DRAFT BONGKARAN", type="primary", use_container_width=True, key="btn_resume_draft_out"):
                    pulihkan_draft_bongkaran(draft)
                    st.rerun()
            with c_dr2:
                st.markdown('<div class="btn-compact">', unsafe_allow_html=True)
                if st.button("🗑️ Hapus Draft", use_container_width=True, key="btn_del_draft_out"):
                    core.hapus_draft_inbound(PREFIX_APP, st.session_state.operator)
                    st.session_state.pop("_last_draft_sig", None)
                    st.rerun()
                st.markdown('</div>', unsafe_allow_html=True)
        st.write("")

    st.markdown("### Pilih Jenis Aktivitas")

    st.write("")
    if st.button("🚚 OUTBOUND LANGSUNG (Ambil Barang Keluar)\nPilih Nomor Rak (1-28) & Kolom (A-G) untuk pengeluaran barang", type="primary", use_container_width=True):
        st.session_state.mode_transaksi = "OUTBOUND"
        st.session_state.out_baris = None
        st.session_state.out_kolom = None
        st.session_state.out_lot = None
        st.session_state.item = None
        st.session_state.pilih_part = None
        pindah_slide(2)
        st.rerun()

    st.write("")
    if st.button("📥 INBOUND BONGKARAN (Plant Lain)\nMemasukkan palet bongkaran dari plant lain ke dalam rak", use_container_width=True):
        st.session_state.mode_transaksi = "BONGKARAN"
        st.session_state.in_jenis_inbound = "BONGKARAN"
        st.session_state.in_cart = []
        st.session_state.in_sisi_masuk = "BELAKANG"
        for k_rst in ["kategori", "gramasi", "item", "pilih_part", "in_lot", "in_qty_p", "in_qty_c", "in_tipe_c", "in_rak_skip", "alokasi_terpilih"]:
            st.session_state[k_rst] = None
        pindah_slide(2)
        st.rerun()

# ==========================================================
# CABANG A: PROSES OUTBOUND LANGSUNG (RAK 1-28 -> KOLOM A-G -> ITEM -> KELUAR)
# ==========================================================
elif st.session_state.mode_transaksi == "OUTBOUND":
    # SLIDE 2: PILIH NOMOR RAK (1-28) LALU KOLOM (A-G)
    if st.session_state.slide == 2:
        if st.button("🔙 KEMBALI KE MENU UTAMA"):
            st.session_state.out_baris = None
            st.session_state.out_kolom = None
            pindah_slide(1)
            st.rerun()

        st.markdown("### 📍 1. Pilih Nomor Rak (1 - 28)")
        baris_terpilih = st.session_state.get("out_baris")

        # Grid 4 kolom x 7 baris = Nomor Rak 1 s.d. 28
        for start_num in range(1, 29, 4):
            cols_r = st.columns(4)
            for offset in range(4):
                no_rak = start_num + offset
                if no_rak <= 28:
                    is_selected = (baris_terpilih == no_rak)
                    lbl_rak = f"✅ Rak {no_rak}" if is_selected else f"Rak {no_rak}"
                    with cols_r[offset]:
                        if st.button(
                            lbl_rak,
                            key=f"btn_out_baris_{no_rak}",
                            type="primary" if is_selected else "secondary",
                            use_container_width=True,
                        ):
                            st.session_state.out_baris = no_rak
                            st.session_state.out_kolom = None
                            st.rerun()

        # Munculkan tombol Kolom A-G (hanya A-G saja) setelah Nomor Rak 1-28 dipilih
        if baris_terpilih is not None:
            st.divider()
            st.markdown(f"### 🔤 2. Pilih Kolom untuk **Rak {baris_terpilih}** (A - G)")

            cols_k1 = st.columns(4)
            for idx_k in range(4):
                kol_huruf = KOLOM_OUTBOUND_AG[idx_k]
                with cols_k1[idx_k]:
                    if st.button(
                        f"Kolom {kol_huruf}",
                        key=f"btn_out_kolom_{baris_terpilih}_{kol_huruf}",
                        type="primary",
                        use_container_width=True,
                    ):
                        st.session_state.out_kolom = kol_huruf
                        pindah_slide(3)
                        st.rerun()

            cols_k2 = st.columns(4)
            for idx_k in range(4, len(KOLOM_OUTBOUND_AG)):
                kol_huruf = KOLOM_OUTBOUND_AG[idx_k]
                with cols_k2[idx_k - 4]:
                    if st.button(
                        f"Kolom {kol_huruf}",
                        key=f"btn_out_kolom_{baris_terpilih}_{kol_huruf}",
                        type="primary",
                        use_container_width=True,
                    ):
                        st.session_state.out_kolom = kol_huruf
                        pindah_slide(3)
                        st.rerun()

    # SLIDE 3: PILIH ITEM & LOT DI RAK TERPILIH
    elif st.session_state.slide == 3:
        kol_aktif = core.clean_str(st.session_state.out_kolom).upper()
        bar_aktif = int(st.session_state.out_baris or 0)

        if st.button("🔙 GANTI NOMOR RAK / KOLOM"):
            pindah_slide(2)
            st.rerun()

        st.markdown(f"### 📦 Stok di **Rak {kol_aktif}-{bar_aktif}**")

        with st.spinner(f"🔍 Memeriksa isi Rak {kol_aktif}-{bar_aktif}..."):
            semua_data = core.get_all_racking_data() or []
            df_raw = pd.DataFrame(semua_data) if semua_data else pd.DataFrame()

            if df_raw.empty:
                st.error("❌ Data stok gudang kosong atau gagal dimuat.")
            else:
                df_raw["Kolom_C"] = df_raw["Kolom"].apply(core.clean_str).str.upper()
                df_raw["Baris_C"] = pd.to_numeric(df_raw["Baris"], errors="coerce").fillna(0).astype(int)
                df_raw["Part_C"] = df_raw["Part Number"].apply(core.clean_str).str.upper()

                df_rak = df_raw[
                    (df_raw["Kolom_C"] == kol_aktif)
                    & (df_raw["Baris_C"] == bar_aktif)
                    & (df_raw["Part_C"] != "")
                ].copy()

                if df_rak.empty:
                    st.warning(f"📭 **Rak {kol_aktif}-{bar_aktif}** saat ini kosong (tidak ada palet tersimpan).")
                else:
                    df_rak["Nama_C"] = df_rak["Nama Produk"].apply(core.clean_str)
                    df_rak["Lot_C"] = df_rak["Lot Number"].apply(lambda x: core.clean_str(x) or "-")

                    daftar_lot_rak = []
                    for (pn_g, nm_g, lot_g), grp in df_rak.groupby(["Part_C", "Nama_C", "Lot_C"], sort=False):
                        tot_p, tot_d = 0, 0
                        cat_set = set()
                        for _, r in grp.iterrows():
                            du, dp, _ = parse_keterangan_slot(r.get("Keterangan", ""))
                            tot_p += du
                            tot_d += dp
                            c_txt = core.clean_str(r.get("Catatan"))
                            if c_txt:
                                cat_set.add(c_txt)

                        if tot_p == 0 and tot_d == 0:
                            continue

                        daftar_lot_rak.append({
                            "Part": pn_g,
                            "Nama": nm_g or pn_g,
                            "Lot": lot_g,
                            "Pallet": int(tot_p),
                            "Dus": int(tot_d),
                            "Satuan": core.get_satuan_kemasan(pn_g),
                            "Catatan": ", ".join(sorted(cat_set)),
                        })

                    if not daftar_lot_rak:
                        st.warning(f"📭 Tidak ada stok siap keluar di **Rak {kol_aktif}-{bar_aktif}**.")
                    else:
                        for idx_it, info_it in enumerate(daftar_lot_rak):
                            pec_str = f", {info_it['Dus']} {info_it['Satuan']}" if info_it["Dus"] > 0 else ""
                            cat_str = f"\n🔖 Catatan: {info_it['Catatan']}" if info_it["Catatan"] else ""
                            btn_lbl = (
                                f"📦 {info_it['Nama']} ({info_it['Part']})\n"
                                f"🏷️ Lot: {info_it['Lot']}  |  📊 Stok: {info_it['Pallet']} Pallet{pec_str}"
                                f"{cat_str}"
                            )
                            if st.button(btn_lbl, key=f"btn_pick_rak_item_{idx_it}", use_container_width=True):
                                st.session_state.item = info_it["Nama"]
                                st.session_state.pilih_part = info_it["Part"]
                                st.session_state.out_lot = info_it["Lot"]
                                st.session_state.out_catatan_rak = info_it["Catatan"]
                                st.session_state.out_max_pallet = info_it["Pallet"]
                                st.session_state.out_max_dus = info_it["Dus"]
                                pindah_slide(4)
                                st.rerun()

    # SLIDE 4: KONFIRMASI PENGELUARAN BARANG (ARUS KELUAR)
    elif st.session_state.slide == 4:
        if st.button("🔙 GANTI ITEM / LOT"):
            pindah_slide(3)
            st.rerun()
        core.render_alur_pengambilan_terpadu(
            prefix_app=PREFIX_APP,
            df_master=df_master,
            judul_ambil="Outbound Langsung (Barang Keluar)",
            label_tombol_eksekusi="🚚 KONFIRMASI BARANG KELUAR",
            jenis_log="OUTBOUND LANGSUNG (Remote)",
            judul_tele="OUTBOUND LANGSUNG - RACK NAVIGATOR",
            mode_undo_label="OUTBOUND",
            reset_keys={
                'kolom': 'out_kolom',
                'baris': 'out_baris',
                'lot': 'out_lot',
                'catatan': 'out_catatan_rak',
                'max_p': 'out_max_pallet',
                'max_d': 'out_max_dus',
            },
        )

# ==========================================================
# CABANG B: PROSES INBOUND BONGKARAN (SLIDE 2 - 4 PRODUK, 5 - 7 INBOUND)
# ==========================================================
elif st.session_state.mode_transaksi == "BONGKARAN":
    if st.session_state.slide in [2, 3, 4]:
        core.render_pemilihan_produk(df_master)
    elif st.session_state.slide in [5, 6, 7]:
        core.render_alur_inbound_terpadu(
            prefix_app=PREFIX_APP,
            judul_inbound="Inbound Bongkaran (Plant Lain)",
            default_sisi_masuk="BELAKANG",
            jenis_log="INBOUND BONGKARAN (Remote)",
            judul_tele="INBOUND BONGKARAN - RACK NAVIGATOR",
            mode_undo_label="INBOUND BONGKARAN",
            reset_keys=RESET_KEYS_ALL,
            max_items=2,
        )
