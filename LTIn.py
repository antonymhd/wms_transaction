import streamlit as st
import wms_core as core

st.set_page_config(page_title="Inbound & WIP", layout="wide", initial_sidebar_state="collapsed")
core.inject_custom_css(accent_color="#10B981", accent_border="#059669", accent_bg_rgba="rgba(16, 185, 129, 0.1)")

PREFIX_APP = "IN"
OPERATOR_INBOUND = ["Fahmi", "Adip", "Didik", "Agung"]
df_master = core.load_master_data()

keys_state = [
    'slide', 'mode_transaksi', 'kategori', 'gramasi', 'item', 'pilih_part', 'in_cart',
    'in_jenis_inbound', 'in_palet_campur',
    'in_lot', 'in_qty_p', 'in_qty_c', 'in_tipe_c', 'in_sisi_masuk', 'in_rak_skip', 'alokasi_terpilih',
    'wip_kolom', 'wip_baris', 'wip_lot', 'wip_catatan_rak', 'wip_max_pallet', 'wip_max_dus',
    'operator', 'undo_record', 'inbound_draft'
]
for key in keys_state:
    if key not in st.session_state:
        st.session_state[key] = 0 if key == 'slide' else None

# Atur lebar halaman dinamis: melebar saat 2 item di Slide 6/7, ramping di tengah untuk lainnya
is_side_by_side = (
    st.session_state.get("mode_transaksi") in ("INBOUND", "BONGKARAN")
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


def pulihkan_draft_ke_session(draft):
    st.session_state.mode_transaksi = "INBOUND"
    cart_draft = draft.get("in_cart")
    if not cart_draft and draft.get("item"):
        cart_draft = [
            {
                "kategori": draft.get("kategori") or "",
                "gramasi": draft.get("gramasi") or "",
                "item": draft.get("item") or "",
                "pilih_part": draft.get("pilih_part") or "",
                "jenis_inbound": draft.get("jenis_inbound") or "REGULER",
                "in_lot": draft.get("in_lot") or "",
                "in_qty_p": int(draft.get("in_qty_p") or 0),
                "in_qty_c": int(draft.get("in_qty_c") or 0),
                "in_tipe_c": draft.get("in_tipe_c") or "Dus",
                "in_sisi_masuk": draft.get("in_sisi_masuk") or "BELAKANG",
                "palet_campur": draft.get("palet_campur"),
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
    st.session_state.in_jenis_inbound = first.get("jenis_inbound") or "REGULER"
    st.session_state.in_lot = first.get("in_lot") or ""
    st.session_state.in_palet_campur = first.get("palet_campur")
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
            <div style="font-size: 18px; font-weight: bold; color: #10B981;">
                🧭 RMS HDI MJS · Inbound & WIP
            </div>
            <div style="font-size: 13px; opacity: 0.8; margin-top: 4px;">
                Pilih Operator Forklift yang Bertugas
            </div>
        </div>
    """, unsafe_allow_html=True)

    st.markdown('<div class="btn-center">', unsafe_allow_html=True)
    for i in range(0, len(OPERATOR_INBOUND), 2):
        cols = st.columns(2)
        with cols[0]:
            op1 = OPERATOR_INBOUND[i]
            if st.button(f"👤 {op1}", key=f"op_{PREFIX_APP}_{op1}", use_container_width=True):
                masuk_operator_tanpa_pin(op1)
        if i + 1 < len(OPERATOR_INBOUND):
            with cols[1]:
                op2 = OPERATOR_INBOUND[i + 1]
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
if st.session_state.mode_transaksi == "INBOUND":
    mode_badge = "  |  <span style='color:#10B981;font-weight:bold;'>📥 INBOUND</span>"
elif st.session_state.mode_transaksi == "WIP":
    mode_badge = "  |  <span style='color:#F59E0B;font-weight:bold;'>🏭 AMBIL WIP</span>"
elif st.session_state.mode_transaksi == "SUMMARY_INBOUND":
    mode_badge = "  |  <span style='color:#3B82F6;font-weight:bold;'>📊 SUMMARY INBOUND</span>"

core.render_header_dan_undo(
    app_title="RMS HDI MJS · Inbound & WIP",
    accent_color="#10B981",
    prefix_app=PREFIX_APP,
    mode_badge=mode_badge,
    reset_keys=[
        'mode_transaksi', 'inbound_draft', '_last_draft_sig',
        'summary_shift_pilih', 'in_jenis_inbound', 'in_palet_campur'
    ]
)
core.render_progress_bar(st.session_state.slide, st.session_state.mode_transaksi)

# ==========================================================
# SLIDE 1: PILIH AKSI UTAMA (TASK-FIRST) + BANNER DRAFT INBOUND
# ==========================================================
if st.session_state.slide == 1:
    st.session_state.mode_transaksi = None

    # Pastikan draft terbaru selalu ditarik dari Supabase jika session state kosong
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
            pc_d = it_d.get("palet_campur")
            camp_d = f" + 1 Palet Campur ({pc_d['lot_number']})" if isinstance(pc_d, dict) and pc_d.get("lot_number") else ""
            prefix_d = f"{idx_d}. " if len(cart_list) > 1 else ""
            baris_info_draft.append(
                f"📦 **{prefix_d}{it_d.get('item')}** | Lot: `{it_d.get('in_lot')}`\n"
                f"📊 Total: **{it_d.get('in_qty_p', 0)} Pallet{pec_d}{camp_d}** ➔ Rak **{rak_d}**"
            )

        with st.container(border=True):
            st.warning(
                f"📋 **DRAFT INBOUND BELUM SELESAI** *(Disimpan {draft.get('saved_at', '')[-8:]} WIB | Tahap: {tahap_label})*\n\n"
                + "\n\n".join(baris_info_draft)
            )
            c_dr1, c_dr2 = st.columns([2.6, 1.4])
            with c_dr1:
                if st.button("➡️ LANJUTKAN DRAFT INBOUND", type="primary", use_container_width=True, key="btn_resume_draft_in"):
                    pulihkan_draft_ke_session(draft)
                    st.rerun()
            with c_dr2:
                st.markdown('<div class="btn-compact">', unsafe_allow_html=True)
                if st.button("🗑️ Hapus Draft", use_container_width=True, key="btn_del_draft_in"):
                    core.hapus_draft_inbound(PREFIX_APP, st.session_state.operator)
                    st.session_state.pop("_last_draft_sig", None)
                    st.rerun()
                st.markdown('</div>', unsafe_allow_html=True)
        st.write("")

    st.markdown("### Pilih Jenis Aktivitas")

    st.write("")
    if st.button("📥 INBOUND (Simpan Barang Masuk ke Rak)\nMemasukkan palet baru hasil produksi / datang ke dalam rak", type="primary", use_container_width=True):
        st.session_state.mode_transaksi = "INBOUND"
        st.session_state.in_cart = []
        st.session_state.in_jenis_inbound = None
        st.session_state.in_palet_campur = None
        pindah_slide(2)
        st.rerun()

    st.write("")
    if st.button("🏭 AMBIL WIP (Suplai Bahan ke Produksi)\nMengeluarkan stok dari rak berdasarkan akses 2 pintu (Depan FIFO / Belakang LIFO)", use_container_width=True):
        st.session_state.mode_transaksi = "WIP"
        st.session_state.in_cart = []
        pindah_slide(2)
        st.rerun()

    st.write("")
    if st.button("📊 SUMMARY HASIL INBOUND (Unduh Gambar Tabel)\nLihat & unduh rekap barang masuk hari ini per Shift (1, 2, 3)", use_container_width=True):
        st.session_state.mode_transaksi = "SUMMARY_INBOUND"
        pindah_slide(10)
        st.rerun()

# ==========================================================
# SLIDE 2 - 4: PEMILIHAN PRODUK (KATEGORI -> GRAMASI -> ITEM)
# ==========================================================
elif st.session_state.slide in [2, 3, 4]:
    core.render_pemilihan_produk(df_master)

# ==========================================================
# CABANG SUMMARY HASIL INBOUND (UNDUH PNG PER SHIFT)
# ==========================================================
elif st.session_state.mode_transaksi == "SUMMARY_INBOUND":
    core.render_summary_inbound_harian()

# ==========================================================
# CABANG A: PROSES INBOUND (SLIDE 5 -> 6 -> 7)
# ==========================================================
elif st.session_state.mode_transaksi == "INBOUND":
    core.render_alur_inbound_terpadu(
        prefix_app=PREFIX_APP,
        judul_inbound="Detail Barang Masuk (Inbound)",
        default_sisi_masuk="BELAKANG",
        jenis_log="INBOUND (Remote)",
        judul_tele="RMS · INBOUND",
        mode_undo_label="INBOUND",
        reset_keys=['in_jenis_inbound', 'in_palet_campur'],
        df_master=df_master,
    )

# ==========================================================
# CABANG B: PROSES AMBIL WIP (SLIDE 5 -> 6, 2 PINTU SHUTTLE)
# ==========================================================
elif st.session_state.mode_transaksi == "WIP":
    if st.session_state.slide == 5:
        if st.button("🔙 GANTI ITEM"):
            pindah_slide(4)
            st.rerun()
        st.markdown("### Lokasi Target WIP (Akses 2 Pintu)")
        st.info(core.format_nama_warna_bold(st.session_state.item))

        with st.spinner("🔍 Memindai posisi lorong depan & belakang..."):
            semua_data = core.get_all_racking_data()
            df_rekap = core.cari_lokasi_stok_hibrida(semua_data, st.session_state.item, exclude_staging=True, utamakan_retur_wip=True)

            if df_rekap.empty:
                st.error("❌ Stok WIP untuk item ini tidak ditemukan di rak A sampai G!")
            else:
                for idx, row in df_rekap.iterrows():
                    sisi_akses = row.get('SisiAkses', 'DEPAN')
                    if sisi_akses == "DEPAN":
                        akses_badge = "✅ AKSES DEPAN (FIFO)"
                        prioritas_label = "🌟 REKOMENDASI UTAMA" if idx == 0 else f"⭐ URUTAN {idx + 1}"
                    elif sisi_akses == "BELAKANG":
                        akses_badge = "✅ AKSES BELAKANG (LIFO)"
                        prioritas_label = "🌟 REKOMENDASI UTAMA" if idx == 0 else f"⭐ URUTAN {idx + 1}"
                    else:
                        sisi_str = "Depan" if sisi_akses == "TERHALANG_DEPAN" else "Belakang"
                        akses_badge = f"⚠️ TERHALANG {row.get('MinPenghalang', 0)} PALET ({sisi_str})"
                        prioritas_label = f"🚧 PERLU LANGSIR ({row.get('InfoPenghalang', '-')})"

                    if int(row.get('ReturWIP', 0) or 0):
                        prioritas_label = "♻️ AMBIL DULU — PALET RETUR WIP"
                    catatan_raw = row.get('Catatan') or ""
                    satuan_row = row.get('Satuan', '')
                    komp_cmp = core.parse_tag_campur_2_lot(catatan_raw) if hasattr(core, "parse_tag_campur_2_lot") else []
                    catatan_bersih = core.strip_tag_campur_2_lot(catatan_raw) if hasattr(core, "strip_tag_campur_2_lot") else catatan_raw
                    campur_label = (
                        f"\n🔀 Palet Campur: {' + '.join(f'{l} ({q} {satuan_row})' for l, q in komp_cmp)}"
                        if len(komp_cmp) >= 2
                        else ""
                    )
                    catatan_bersih = catatan_bersih.replace("[RETUR WIP]", "").strip(" |")  # sudah tampil sebagai label
                    catatan_label = f"\n🔖 Catatan: {catatan_bersih}" if catatan_bersih else ""

                    btn_label = f"📍 RAK {row['Kolom']}-{row['Baris']}  |  🏷️ Lot: {row['Lot Number']}\n"
                    btn_label += f"Stok: {row['Pallet']} Pallet, {row['Dus']} {satuan_row}  |  {akses_badge}\n"
                    btn_label += f"{prioritas_label}{campur_label}{catatan_label}"

                    if st.button(btn_label, use_container_width=True, key=f"btn_wip_loc_{idx}"):
                        st.session_state.wip_kolom = row['Kolom']
                        st.session_state.wip_baris = row['Baris']
                        st.session_state.wip_lot = row['Lot Number']
                        st.session_state.pilih_part = row['Part']
                        st.session_state.wip_catatan_rak = row['Catatan']
                        st.session_state.wip_max_pallet = row['Pallet']
                        st.session_state.wip_max_dus = row['Dus']
                        pindah_slide(6)
                        st.rerun()

    elif st.session_state.slide == 6:
        if st.button("🔙 BATAL"):
            pindah_slide(5)
            st.rerun()
        core.render_alur_pengambilan_terpadu(
            prefix_app=PREFIX_APP,
            df_master=df_master,
            judul_ambil="Ambil WIP (Suplai Produksi)",
            label_tombol_eksekusi="🏭 KONFIRMASI AMBIL WIP",
            jenis_log="AMBIL WIP (Remote)",
            judul_tele="RMS · AMBIL WIP",
            mode_undo_label="AMBIL WIP",
            reset_keys={
                'kolom': 'wip_kolom',
                'baris': 'wip_baris',
                'lot': 'wip_lot',
                'catatan': 'wip_catatan_rak',
                'max_p': 'wip_max_pallet',
                'max_d': 'wip_max_dus'
            }
        )
