# wms_core/ui.py
import copy
import io
import textwrap
from datetime import datetime, timedelta
import pandas as pd
import streamlit as st
from PIL import Image, ImageDraw, ImageFont

from .algorithms import (
    cari_lokasi_stok_hibrida,
    hitung_kandidat_rak_inbound,
)
from .db_store import (
    _sync_kolom_to_supabase,
    catat_log_mutasi,
    get_all_racking_data,
    get_df_master_terfilter,
    get_log_inbound_shift_hari_ini,
    hapus_draft_inbound,
    hapus_draft_outbound,
    muat_draft_inbound,
    muat_draft_outbound,
    muat_undo_firestore,
    simpan_draft_inbound,
    simpan_draft_outbound,
    simpan_undo_firestore,
    tutup_undo_firestore,
)
from .rules import (
    KOLOM_RAK_UTAMA,
    get_kolom_valid_baris,
    is_rak_ada_secara_fisik,
    is_rak_valid_untuk_produk,
)
from .transactions import (
    proses_inbound_batch_transaction,
    proses_inbound_multi_transaction,
    proses_pengambilan_stok,
    proses_turun_ke_staging,
)
from .utils import (
    _safe_int_val,
    clean_str,
    escape_html,
    format_keterangan,
    format_nama_warna_bold,
    get_master_konversi,
    get_satuan_kemasan,
    get_waktu_jkt,
    hitung_konversi_mutasi_pcs,
    kirim_notif_telegram,
    parse_keterangan,
)


# ==========================================================
# 1. CSS & IDENTITAS OPERATOR / SHIFT
# ==========================================================
def inject_custom_css():
    st.markdown(
        """
        <style>
        .block-container { padding-top: 1.1rem; padding-bottom: 2.5rem; max-width: 960px; }
        div[data-testid="stMetricValue"] { font-size: 1.45rem !important; font-weight: 700 !important; }
        .wms-card {
            background: rgba(255, 255, 255, 0.04);
            border: 1px solid rgba(148, 163, 184, 0.25);
            border-radius: 12px;
            padding: 12px 15px;
            margin-bottom: 10px;
        }
        .wms-badge {
            display: inline-block;
            padding: 2px 9px;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 600;
            background: rgba(59, 130, 246, 0.16);
            color: #60a5fa;
            border: 1px solid rgba(59, 130, 246, 0.35);
        }
        .stButton > button { border-radius: 10px !important; font-weight: 600 !important; }
        </style>
        """,
        unsafe_allow_html=True,
    )


def get_daftar_akun_operator() -> dict:
    try:
        op_sec = st.secrets.get("operators", {})
        if isinstance(op_sec, dict) and op_sec:
            return {clean_str(k): clean_str(v) for k, v in op_sec.items() if clean_str(k)}
    except Exception:
        pass
    return {
        "Operator Shift 1": "1111",
        "Operator Shift 2": "2222",
        "Operator Shift 3": "3333",
        "Admin PPIC": "1234",
    }


def verifikasi_login_operator(nama_operator: str, pin_input: str) -> bool:
    akun = get_daftar_akun_operator()
    op_clean = clean_str(nama_operator)
    pin_clean = clean_str(pin_input)
    if not op_clean or op_clean not in akun:
        return False
    return akun[op_clean] == pin_clean


def render_login_operator(judul_app: str = "WMS Shuttle Racking", prefix_app: str = "WMS") -> bool:
    if clean_str(st.session_state.get("operator")):
        return True

    st.markdown(f"### 🔐 Login Operator — {escape_html(judul_app)}")
    akun = get_daftar_akun_operator()
    daftar_nama = list(akun.keys())

    with st.form(key=f"form_login_{prefix_app}"):
        op_pilih = st.selectbox("Nama Operator / Petugas", daftar_nama)
        pin_in = st.text_input("PIN Akses", type="password", max_chars=12)
        submitted = st.form_submit_button("Masuk Sistem", use_container_width=True, type="primary")
        if submitted:
            if verifikasi_login_operator(op_pilih, pin_in):
                st.session_state.operator = op_pilih
                muat_undo_firestore(prefix_app, op_pilih)
                st.rerun()
            else:
                st.error("❌ PIN tidak sesuai. Silakan periksa kembali.")
    return False


def get_shift_aktif_sekarang() -> tuple[datetime.date, str]:
    now_wib = get_waktu_jkt()
    jam = now_wib.hour
    if 6 <= jam < 14:
        return now_wib.date(), "1"
    if 14 <= jam < 22:
        return now_wib.date(), "2"
    if jam >= 22:
        return now_wib.date(), "3"
    # Jam 00:00 - 05:59 masuk ke Shift 3 hari kalender sebelumnya
    return (now_wib - timedelta(days=1)).date(), "3"


def hitung_lot_terkunci_wib() -> str:
    tgl_shift, shift_num = get_shift_aktif_sekarang()
    return f"{shift_num}{tgl_shift.strftime('%d%m%y')}"


# ==========================================================
# 2. HEADER, PROGRESS BAR & UNDO TRANSAKSI
# ==========================================================
def render_progress_bar(step_sekarang: int, daftar_label: list):
    total = max(1, len(daftar_label))
    step_clamped = max(1, min(step_sekarang, total))
    st.progress(step_clamped / total)
    cols = st.columns(total)
    for idx, lbl in enumerate(daftar_label, start=1):
        with cols[idx - 1]:
            if idx < step_clamped:
                st.caption(f"✅ {idx}. {lbl}")
            elif idx == step_clamped:
                st.markdown(f"**🔵 {idx}. {lbl}**")
            else:
                st.caption(f"⚪ {idx}. {lbl}")


def render_header_dan_undo(judul_app: str, prefix_app: str):
    op_aktif = clean_str(st.session_state.get("operator")) or "Operator"
    tgl_s, sh_s = get_shift_aktif_sekarang()

    c_title, c_user = st.columns([3, 1.4])
    with c_title:
        st.markdown(f"### 🏭 {escape_html(judul_app)}")
        st.caption(f"👤 **{escape_html(op_aktif)}** · Shift **{sh_s}** ({tgl_s.strftime('%d-%m-%Y')})")
    with c_user:
        if st.button("🚪 Ganti Akun", key=f"btn_logout_{prefix_app}", use_container_width=True):
            st.session_state.operator = ""
            st.session_state.undo_record = None
            st.rerun()

    undo_rec = st.session_state.get("undo_record")
    if isinstance(undo_rec, dict) and undo_rec.get("status") == "DONE" and undo_rec.get("undo_dict"):
        msg = clean_str(undo_rec.get("action_msg")) or "Transaksi terakhir berhasil disimpan."
        with st.container(border=True):
            cu1, cu2, cu3 = st.columns([3.2, 1.2, 0.8])
            with cu1:
                st.info(f"🕒 **Terakhir:** {msg}")
            with cu2:
                if st.button("↩️ Undo", key=f"btn_undo_{prefix_app}", use_container_width=True, type="secondary"):
                    try:
                        u_data = undo_rec["undo_dict"]
                        backups = u_data.get("kolom_backups", {})
                        for kol_id, old_rows in backups.items():
                            _sync_kolom_to_supabase(kol_id, old_rows)
                        get_all_racking_data.clear()
                        catat_log_mutasi(
                            jenis=f"UNDO {u_data.get('jenis', 'MUTASI')}",
                            kolom=u_data.get("kolom", "-"),
                            baris=u_data.get("baris", 0),
                            produk=u_data.get("produk", "-"),
                            part_num=u_data.get("part_num", "-"),
                            no_lot=u_data.get("lot", "-"),
                            pallet_utuh=0,
                            pecahan=0,
                            eceran=0,
                            keterangan=f"Pembatalan transaksi oleh {op_aktif}: {msg}",
                        )
                        tutup_undo_firestore(prefix_app, op_aktif, "UNDONE")
                        st.toast("✅ Transaksi berhasil dibatalkan (Undo)!", icon="↩️")
                        st.rerun()
                    except Exception as e:
                        st.error(f"❌ Gagal melakukan Undo: {e}")
            with cu3:
                if st.button("✖️", key=f"btn_close_undo_{prefix_app}", use_container_width=True, help="Tutup banner undo"):
                    tutup_undo_firestore(prefix_app, op_aktif, "CLOSED")
                    st.rerun()


# ==========================================================
# 3. PEMILIHAN PRODUK MASTER TERSTRUKTUR
# ==========================================================
def render_pemilihan_produk(df_master: pd.DataFrame, key_prefix: str = "prod") -> dict | None:
    df_aktif = get_df_master_terfilter(df_master)
    if df_aktif is None or df_aktif.empty:
        st.warning("⚠️ Data Master Produk kosong atau tidak sesuai filter mode aktif.")
        return None

    kategori_list = ["SEMUA"] + sorted(list(df_aktif["Kategori"].dropna().unique()))
    c_kat, c_cari = st.columns([1.2, 2])
    with c_kat:
        kat_pilih = st.selectbox("Kategori", kategori_list, key=f"{key_prefix}_kat")
    with c_cari:
        kata_kunci = st.text_input("Cari Nama / Part Number", placeholder="Ketik kata kunci...", key=f"{key_prefix}_search")

    df_sub = df_aktif.copy()
    if kat_pilih != "SEMUA":
        df_sub = df_sub[df_sub["Kategori"] == kat_pilih]
    if clean_str(kata_kunci):
        kw = clean_str(kata_kunci).lower()
        mask = (
            df_sub["Nama Barang"].str.lower().str.contains(kw, na=False)
            | df_sub["Part Number"].str.lower().str.contains(kw, na=False)
        )
        df_sub = df_sub[mask]

    if df_sub.empty:
        st.info("🔍 Tidak ada produk yang cocok dengan filter pencarian.")
        return None

    df_sub = df_sub.reset_index(drop=True)
    opsi_idx = list(range(len(df_sub)))
    idx_pilih = st.selectbox(
        f"Pilih Item ({len(df_sub)} tersedia)",
        opsi_idx,
        format_func=lambda i: f"{df_sub.loc[i, 'Nama Barang']} [{df_sub.loc[i, 'Part Number']}]",
        key=f"{key_prefix}_item_idx",
    )
    row = df_sub.loc[idx_pilih]
    return {
        "part_num": clean_str(row.get("Part Number")).upper(),
        "nama_produk": clean_str(row.get("Nama Barang")),
        "kategori": clean_str(row.get("Kategori")),
        "gramasi": clean_str(row.get("Gramasi")),
        "isi_pallet": _safe_int_val(row.get("Total_Pcs_Pallet"), 0),
        "pcs_per_box": _safe_int_val(row.get("Pcs_Per_Box"), 0),
        "pcs_per_sac": _safe_int_val(row.get("Pcs_Per_Sac"), 0),
    }


# ==========================================================
# 4. SUMMARY INBOUND HARIAN & GENERATOR GAMBAR LAPORAN
# ==========================================================
def buat_gambar_summary_inbound(df_rekap: pd.DataFrame, tanggal_str: str, shift_num: str, operator_name: str) -> bytes:
    width = 1040
    row_h = 46
    header_h = 135
    footer_h = 55
    n_rows = max(1, len(df_rekap))
    height = header_h + (n_rows + 1) * row_h + footer_h

    img = Image.new("RGB", (width, height), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)

    def _load_font(size: int, bold: bool = False):
        candidates = (
            ["arialbd.ttf", "DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
            if bold
            else ["arial.ttf", "DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
        )
        for path in candidates:
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
        return ImageFont.load_default()

    f_title = _load_font(24, bold=True)
    f_sub = _load_font(15, bold=False)
    f_th = _load_font(15, bold=True)
    f_td = _load_font(14, bold=False)

    # Banner Header
    draw.rectangle([(0, 0), (width, 105)], fill=(15, 23, 42))
    draw.text((28, 20), "LAPORAN RINGKASAN INBOUND SHIFT", fill=(255, 255, 255), font=f_title)
    draw.text(
        (28, 60),
        f"Tanggal: {tanggal_str}   |   Shift: {shift_num}   |   Operator: {operator_name}",
        fill=(148, 163, 184),
        font=f_sub,
    )

    col_x = [24, 130, 520, 685, 835, 945]
    headers = ["Lokasi", "Nama Produk", "Part Number", "No. Lot", "Palet", "Pecahan"]
    y_th = header_h - 15
    draw.rectangle([(20, y_th), (width - 20, y_th + row_h)], fill=(30, 58, 138))
    for cx, h_txt in zip(col_x, headers):
        draw.text((cx, y_th + 13), h_txt, fill=(255, 255, 255), font=f_th)

    tot_palet = 0
    tot_pec = 0
    for idx, r in df_rekap.reset_index(drop=True).iterrows():
        y = y_th + (idx + 1) * row_h
        bg = (255, 255, 255) if idx % 2 == 0 else (241, 245, 249)
        draw.rectangle([(20, y), (width - 20, y + row_h)], fill=bg, outline=(226, 232, 240))

        lok = clean_str(r.get("Lokasi Rak"))
        nama = textwrap.shorten(clean_str(r.get("Nama Item")), width=44, placeholder="...")
        pn = clean_str(r.get("Part Number"))
        lot = clean_str(r.get("No. Lot"))
        qp = _safe_int_val(r.get("Qty Palet"), 0)
        qd = _safe_int_val(r.get("Qty Pecahan"), 0)
        tot_palet += qp
        tot_pec += qd

        vals = [lok, nama, pn, lot, str(qp), str(qd)]
        for cx, val in zip(col_x, vals):
            draw.text((cx, y + 14), val, fill=(15, 23, 42), font=f_td)

    y_tot = y_th + (n_rows + 1) * row_h
    draw.rectangle([(20, y_tot), (width - 20, y_tot + row_h)], fill=(219, 234, 254))
    draw.text((28, y_tot + 13), f"TOTAL INBOUND SHIFT {shift_num}", fill=(30, 58, 138), font=f_th)
    draw.text((835, y_tot + 13), str(tot_palet), fill=(30, 58, 138), font=f_th)
    draw.text((945, y_tot + 13), str(tot_pec), fill=(30, 58, 138), font=f_th)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_summary_inbound_harian(prefix_app: str = "INB"):
    tgl_def, sh_def = get_shift_aktif_sekarang()
    op_aktif = clean_str(st.session_state.get("operator")) or "Operator"

    c1, c2 = st.columns([1.5, 1])
    with c1:
        tgl_pilih = st.date_input("Tanggal Laporan", value=tgl_def, key=f"sum_tgl_{prefix_app}")
    with c2:
        sh_pilih = st.selectbox("Shift", ["1", "2", "3"], index=["1", "2", "3"].index(sh_def), key=f"sum_sh_{prefix_app}")

    df_rekap = get_log_inbound_shift_hari_ini(tgl_pilih, sh_pilih)
    if df_rekap.empty:
        st.info(f"📭 Belum ada catatan inbound pada {tgl_pilih.strftime('%d-%m-%Y')} Shift {sh_pilih}.")
        return

    m1, m2, m3 = st.columns(3)
    m1.metric("Total Baris Rekap", len(df_rekap))
    m2.metric("Total Palet Utuh", int(df_rekap["Qty Palet"].sum()))
    m3.metric("Total Pecahan (Dus/Sak)", int(df_rekap["Qty Pecahan"].sum()))

    st.dataframe(df_rekap, use_container_width=True, hide_index=True)

    img_bytes = buat_gambar_summary_inbound(df_rekap, tgl_pilih.strftime("%d-%m-%Y"), sh_pilih, op_aktif)
    st.download_button(
        label="🖼️ Download Gambar Laporan Shift (PNG)",
        data=img_bytes,
        file_name=f"Summary_Inbound_{tgl_pilih.strftime('%Y%m%d')}_Shift{sh_pilih}.png",
        mime="image/png",
        use_container_width=True,
        key=f"dl_sum_{prefix_app}",
    )


# ==========================================================
# 5. ALUR INBOUND TERPADU (SINGLE & MULTI-ITEM)
# ==========================================================
def render_alur_inbound_terpadu(df_master: pd.DataFrame, prefix_app: str = "LTIn"):
    op_aktif = clean_str(st.session_state.get("operator")) or "Operator"
    if "inb_cart" not in st.session_state:
        draft = muat_draft_inbound(prefix_app, op_aktif)
        st.session_state.inb_cart = copy.deepcopy(draft.get("in_cart", [])) if isinstance(draft, dict) else []

    tab_input, tab_rekap = st.tabs(["📥 Input Inbound ke Rak", "📊 Ringkasan Shift"])

    with tab_input:
        prod = render_pemilihan_produk(df_master, key_prefix=f"{prefix_app}_inb")
        if prod:
            satuan = get_satuan_kemasan(prod["part_num"])
            lot_default = hitung_lot_terkunci_wib()

            with st.form(key=f"form_add_cart_{prefix_app}"):
                c_lot, c_u, c_p, c_e = st.columns([1.4, 1, 1, 1])
                with c_lot:
                    lot_in = st.text_input("Nomor Lot", value=lot_default)
                with c_u:
                    utuh_in = st.number_input("Palet Utuh", min_value=0, max_value=60, value=1, step=1)
                with c_p:
                    pec_in = st.number_input(f"Pecahan ({satuan})", min_value=0, max_value=500, value=0, step=1)
                with c_e:
                    ec_in = st.number_input("Eceran (pcs)", min_value=0, max_value=50000, value=0, step=1)

                if st.form_submit_button("➕ Tambah ke Daftar Muat", use_container_width=True):
                    if utuh_in == 0 and pec_in == 0 and ec_in == 0:
                        st.warning("⚠️ Isi minimal 1 palet utuh, pecahan, atau eceran.")
                    else:
                        st.session_state.inb_cart.append({
                            "part_num": prod["part_num"],
                            "nama_produk": prod["nama_produk"],
                            "lot": clean_str(lot_in).upper() or lot_default,
                            "utuh": int(utuh_in),
                            "pecahan": int(pec_in),
                            "eceran": int(ec_in),
                        })
                        simpan_draft_inbound(prefix_app, op_aktif, {"in_cart": st.session_state.inb_cart})
                        st.toast("✅ Item ditambahkan ke daftar muat.", icon="➕")
                        st.rerun()

        cart = st.session_state.inb_cart
        if not cart:
            st.info("🛒 Daftar muat inbound masih kosong. Tambahkan item di atas terlebih dahulu.")
            return

        st.markdown("#### 📋 Daftar Item Siap Masuk Rak")
        total_palet_all = 0
        for idx, item in enumerate(cart):
            p_slot = item["utuh"] + (1 if (item["pecahan"] > 0 or item["eceran"] > 0) else 0)
            total_palet_all += p_slot
            sat = get_satuan_kemasan(item["part_num"])
            c_info, c_del = st.columns([4.5, 0.8])
            with c_info:
                st.markdown(
                    f"**{idx + 1}. {format_nama_warna_bold(item['nama_produk'])}** (`{item['part_num']}`)  \n"
                    f"Lot: `{item['lot']}` · **{item['utuh']}** Palet Utuh"
                    + (f" + **{item['pecahan']}** {sat}" if item["pecahan"] > 0 else "")
                    + (f" + **{item['eceran']}** pcs" if item["eceran"] > 0 else "")
                )
            with c_del:
                if st.button("🗑️", key=f"del_cart_{prefix_app}_{idx}", use_container_width=True):
                    st.session_state.inb_cart.pop(idx)
                    if st.session_state.inb_cart:
                        simpan_draft_inbound(prefix_app, op_aktif, {"in_cart": st.session_state.inb_cart})
                    else:
                        hapus_draft_inbound(prefix_app, op_aktif)
                    st.rerun()

        st.divider()
        all_rak = get_all_racking_data()
        first_it = cart[0]
        kandidat = hitung_kandidat_rak_inbound(
            all_rak_data=all_rak,
            part_num=first_it["part_num"],
            nama_produk=first_it["nama_produk"],
            total_palet_masuk=total_palet_all,
        )

        if kandidat:
            top_rek = kandidat[:5]
            st.success(
                f"💡 **Rekomendasi Utama:** `{top_rek[0]['Lokasi']}` (Sisi **{top_rek[0]['Sisi']}**) — {top_rek[0]['Alasan']}"
            )

        mode_lok = st.radio(
            "Penentuan Lokasi Tujuan",
            ["Gunakan Rekomendasi Sistem", "Pilih Manual (Rak / Staging S)"],
            horizontal=True,
            key=f"mode_lok_{prefix_app}",
        )

        kol_tujuan = "A"
        bar_tujuan = 1
        sisi_tujuan = "DEPAN"

        if mode_lok == "Gunakan Rekomendasi Sistem" and kandidat:
            pilihan_rek = st.selectbox(
                "Pilih Lorong Rekomendasi",
                kandidat[:12],
                format_func=lambda k: f"{k['Lokasi']} ({k['Sisi']}) — {k['Alasan']}",
                key=f"sel_rek_{prefix_app}",
            )
            kol_tujuan = pilihan_rek["Kolom"]
            bar_tujuan = pilihan_rek["Baris"]
            sisi_tujuan = pilihan_rek["Sisi"]
        else:
            c_k, c_b, c_s = st.columns([1, 1, 1.2])
            with c_k:
                kol_tujuan = st.selectbox("Kolom", ["S"] + KOLOM_RAK_UTAMA, key=f"man_kol_{prefix_app}")
            with c_b:
                if kol_tujuan == "S":
                    bar_tujuan = 1
                    st.text_input("Baris", value="Staging (S)", disabled=True, key=f"man_bar_s_{prefix_app}")
                else:
                    bar_tujuan = st.number_input("Baris (1-28)", min_value=1, max_value=28, value=1, step=1, key=f"man_bar_{prefix_app}")
            with c_s:
                sisi_tujuan = st.selectbox("Sisi Masuk", ["DEPAN", "BELAKANG"], key=f"man_sisi_{prefix_app}")

        catatan_inb = st.text_input("Catatan Operator (Opsional)", key=f"cat_inb_{prefix_app}")

        if st.button("✅ SIMPAN INBOUND KE DATABASE", type="primary", use_container_width=True, key=f"exec_inb_{prefix_app}"):
            try:
                if len(cart) == 1:
                    it0 = cart[0]
                    backup_kol = proses_inbound_batch_transaction(
                        transaction=None,
                        doc_ref=kol_tujuan,
                        kolom_str=kol_tujuan,
                        baris_int=bar_tujuan,
                        sisi_masuk=sisi_tujuan,
                        batch_list=[it0],
                        part_num=it0["part_num"],
                        nama_produk=it0["nama_produk"],
                        catatan_op=catatan_inb,
                    )
                else:
                    backup_kol = proses_inbound_multi_transaction(
                        transaction=None,
                        doc_ref=kol_tujuan,
                        kolom_str=kol_tujuan,
                        baris_int=bar_tujuan,
                        sisi_masuk=sisi_tujuan,
                        items_list=cart,
                        catatan_op=catatan_inb,
                    )

                lok_label = "Staging (S)" if kol_tujuan == "S" else f"{kol_tujuan}-{bar_tujuan}"
                for it in cart:
                    catat_log_mutasi(
                        jenis="INBOUND",
                        kolom=kol_tujuan,
                        baris=bar_tujuan,
                        produk=it["nama_produk"],
                        part_num=it["part_num"],
                        no_lot=it["lot"],
                        pallet_utuh=it["utuh"],
                        pecahan=it["pecahan"],
                        eceran=it["eceran"],
                        keterangan=f"Inbound sisi {sisi_tujuan} oleh {op_aktif}. {catatan_inb}".strip(),
                    )

                msg_ok = f"Inbound {total_palet_all} palet ke {lok_label} ({sisi_tujuan})"
                simpan_undo_firestore(
                    prefix_app=prefix_app,
                    operator_name=op_aktif,
                    undo_dict={
                        "jenis": "INBOUND",
                        "kolom": kol_tujuan,
                        "baris": bar_tujuan,
                        "produk": first_it["nama_produk"],
                        "part_num": first_it["part_num"],
                        "lot": first_it["lot"],
                        "kolom_backups": {kol_tujuan: backup_kol},
                    },
                    action_msg=msg_ok,
                    mode_label="INBOUND",
                )
                hapus_draft_inbound(prefix_app, op_aktif)
                st.session_state.inb_cart = []
                kirim_notif_telegram(
                    f"📥 <b>INBOUND BARU</b>\nLokasi: <b>{escape_html(lok_label)}</b> ({sisi_tujuan})\n"
                    f"Total: <b>{total_palet_all} palet</b>\nOperator: {escape_html(op_aktif)}"
                )
                st.success(f"✅ {msg_ok} berhasil disimpan!")
                st.rerun()
            except Exception as e:
                st.error(f"❌ Gagal menyimpan inbound: {e}")

    with tab_rekap:
        render_summary_inbound_harian(prefix_app=prefix_app)


# ==========================================================
# 6. ALUR PENGAMBILAN / OUTBOUND TERPADU
# ==========================================================
def render_alur_pengambilan_terpadu(df_master: pd.DataFrame, prefix_app: str = "LTOut"):
    op_aktif = clean_str(st.session_state.get("operator")) or "Operator"
    prod = render_pemilihan_produk(df_master, key_prefix=f"{prefix_app}_out")
    if not prod:
        return

    all_rak = get_all_racking_data()
    kandidat = cari_lokasi_stok_hibrida(
        all_rak_data=all_rak,
        part_num=prod["part_num"],
        nama_produk=prod["nama_produk"],
        prioritas_pecahan=True,
        sertakan_staging=True,
        abaikan_terplot=False,
    )

    if not kandidat:
        st.warning(f"📭 Stok untuk **{prod['nama_produk']}** (`{prod['part_num']}`) tidak ditemukan di rak maupun staging.")
        return

    st.markdown(f"#### 📦 Lokasi Stok Tersedia ({len(kandidat)} slot)")
    pilihan_slot = st.selectbox(
        "Pilih Slot Sumber Pengambilan",
        kandidat,
        format_func=lambda k: (
            f"{k['Lokasi']} #{k['Pallet_Ke']} [{k['Akses']}] · Lot {k['Lot_Number']} · "
            f"{k['Keterangan']} ({k['Status_QC']})"
            + (f" · 🔒 {k['Target_Penerima']}" if k["Jadwal_Kirim"] else "")
        ),
        key=f"sel_slot_out_{prefix_app}",
    )

    aksi = st.radio(
        "Jenis Tindakan",
        ["Keluarkan Stok (Outbound)", "Turunkan ke Staging (Kolom S)"],
        horizontal=True,
        key=f"aksi_out_{prefix_app}",
    )

    satuan = get_satuan_kemasan(prod["part_num"])
    catatan_out = st.text_input("Keterangan / Tujuan Pengambilan", key=f"cat_out_{prefix_app}")

    if aksi == "Turunkan ke Staging (Kolom S)":
        if pilihan_slot["Kolom"] == "S":
            st.info("ℹ️ Slot ini sudah berada di Staging (Kolom S).")
            return
        if st.button("⬇️ TURUNKAN KE STAGING (S)", type="primary", use_container_width=True, key=f"exec_stg_{prefix_app}"):
            try:
                backup_map, dipindah = proses_turun_ke_staging(
                    kolom_sumber=pilihan_slot["Kolom"],
                    baris_sumber=pilihan_slot["Baris"],
                    daftar_slot_ke=[pilihan_slot["Pallet_Ke"]],
                    catatan_staging=catatan_out,
                )
                catat_log_mutasi(
                    jenis="STAGING",
                    kolom=pilihan_slot["Kolom"],
                    baris=pilihan_slot["Baris"],
                    produk=prod["nama_produk"],
                    part_num=prod["part_num"],
                    no_lot=pilihan_slot["Lot_Number"],
                    pallet_utuh=pilihan_slot["Utuh"],
                    pecahan=pilihan_slot["Pecahan"],
                    eceran=pilihan_slot["Eceran"],
                    keterangan=f"Turun ke Staging oleh {op_aktif}. {catatan_out}".strip(),
                )
                msg_ok = f"Turunkan {pilihan_slot['Lokasi']} #{pilihan_slot['Pallet_Ke']} ke Staging (S)"
                simpan_undo_firestore(
                    prefix_app=prefix_app,
                    operator_name=op_aktif,
                    undo_dict={
                        "jenis": "STAGING",
                        "kolom": pilihan_slot["Kolom"],
                        "baris": pilihan_slot["Baris"],
                        "produk": prod["nama_produk"],
                        "part_num": prod["part_num"],
                        "lot": pilihan_slot["Lot_Number"],
                        "kolom_backups": backup_map,
                    },
                    action_msg=msg_ok,
                    mode_label="STAGING",
                )
                st.success(f"✅ {msg_ok} berhasil!")
                st.rerun()
            except Exception as e:
                st.error(f"❌ Gagal menurunkan ke staging: {e}")
        return

    # Mode Keluarkan Stok (Outbound)
    is_pec_slot = bool(pilihan_slot["Is_Pecahan"])
    if is_pec_slot:
        st.info(f"Slot pecahan terpilih: **{pilihan_slot['Keterangan']}**. Masukkan sisa stok setelah diambil:")
        c_sp, c_se = st.columns(2)
        with c_sp:
            sisa_pec = st.number_input(
                f"Sisa Pecahan ({satuan})",
                min_value=0,
                max_value=max(0, int(pilihan_slot["Pecahan"])),
                value=0,
                step=1,
                key=f"sisa_pec_{prefix_app}",
            )
        with c_se:
            sisa_ec = st.number_input(
                "Sisa Eceran (pcs)",
                min_value=0,
                max_value=max(0, int(pilihan_slot["Eceran"])),
                value=0,
                step=1,
                key=f"sisa_ec_{prefix_app}",
            )
        ambil_utuh = 0
    else:
        max_utuh_lot = sum(
            1 for k in kandidat
            if k["Lokasi"] == pilihan_slot["Lokasi"]
            and k["Lot_Number"] == pilihan_slot["Lot_Number"]
            and not k["Is_Pecahan"]
        )
        ambil_utuh = st.number_input(
            f"Jumlah Palet Utuh Diambil (Tersedia di lorong ini: {max_utuh_lot})",
            min_value=1,
            max_value=max(1, max_utuh_lot),
            value=1,
            step=1,
            key=f"ambil_u_{prefix_app}",
        )
        sisa_pec = 0
        sisa_ec = 0

    if st.button("📤 KONFIRMASI PENGELUARAN STOK", type="primary", use_container_width=True, key=f"exec_out_{prefix_app}"):
        try:
            backup_kol = proses_pengambilan_stok(
                kolom_str=pilihan_slot["Kolom"],
                baris_int=pilihan_slot["Baris"],
                part_num=prod["part_num"],
                nama_produk=prod["nama_produk"],
                lot_num=pilihan_slot["Lot_Number"],
                target_slot_ke=pilihan_slot["Pallet_Ke"],
                ambil_utuh=int(ambil_utuh),
                sisa_pecahan=int(sisa_pec),
                sisa_eceran=int(sisa_ec),
                is_pecahan_mode=is_pec_slot,
                jenis_transaksi="OUTBOUND",
                keterangan_log=catatan_out,
            )

            if is_pec_slot:
                kel_p, kel_d, kel_ec, tot_pcs = hitung_konversi_mutasi_pcs(
                    df_master,
                    prod["part_num"],
                    0,
                    pilihan_slot["Pecahan"],
                    pilihan_slot["Eceran"],
                    0,
                    int(sisa_pec),
                    int(sisa_ec),
                )
                kel_p = kel_p or 0
                kel_d = kel_d if kel_d is not None else max(0, pilihan_slot["Pecahan"] - int(sisa_pec))
                kel_ec = kel_ec if kel_ec is not None else max(0, pilihan_slot["Eceran"] - int(sisa_ec))
            else:
                kel_p = int(ambil_utuh)
                kel_d = 0
                kel_ec = 0

            catat_log_mutasi(
                jenis="OUTBOUND",
                kolom=pilihan_slot["Kolom"],
                baris=pilihan_slot["Baris"],
                produk=prod["nama_produk"],
                part_num=prod["part_num"],
                no_lot=pilihan_slot["Lot_Number"],
                pallet_utuh=kel_p,
                pecahan=kel_d,
                eceran=kel_ec,
                keterangan=f"Outbound oleh {op_aktif}. {catatan_out}".strip(),
            )
            msg_ok = f"Outbound {prod['nama_produk']} dari {pilihan_slot['Lokasi']} (Lot {pilihan_slot['Lot_Number']})"
            simpan_undo_firestore(
                prefix_app=prefix_app,
                operator_name=op_aktif,
                undo_dict={
                    "jenis": "OUTBOUND",
                    "kolom": pilihan_slot["Kolom"],
                    "baris": pilihan_slot["Baris"],
                    "produk": prod["nama_produk"],
                    "part_num": prod["part_num"],
                    "lot": pilihan_slot["Lot_Number"],
                    "kolom_backups": {pilihan_slot["Kolom"]: backup_kol},
                },
                action_msg=msg_ok,
                mode_label="OUTBOUND",
            )
            hapus_draft_outbound(prefix_app, op_aktif)
            st.success(f"✅ {msg_ok} berhasil dicatat!")
            st.rerun()
        except Exception as e:
            st.error(f"❌ Gagal mencatat outbound: {e}")
