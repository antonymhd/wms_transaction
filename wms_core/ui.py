# wms_core/ui.py
import copy
import io
import textwrap
from datetime import datetime, timedelta
import pandas as pd
import streamlit as st
from PIL import Image, ImageDraw, ImageFont

from .algorithms import hitung_kandidat_rak_inbound
from .config import BARIS_RAK_UTAMA, KOLOM_RAK_UTAMA
from .db_store import (
    _fetch_kolom_rows,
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
    parse_fifo_key,
    parse_keterangan_stok,
)


# ==========================================================
# 1. CSS & IDENTITAS OPERATOR / SHIFT
# ==========================================================
def inject_custom_css(
    accent_color: str = "#3B82F6",
    accent_border: str = "#2563EB",
    accent_bg_rgba: str = "rgba(59, 130, 246, 0.1)",
):
    st.markdown(
        f"""
        <style>
        .block-container {{ padding-top: 1.1rem; padding-bottom: 2.5rem; }}
        div[data-testid="stMetricValue"] {{ font-size: 1.45rem !important; font-weight: 700 !important; }}
        .db-info-box {{
            background: {accent_bg_rgba};
            border: 1.5px solid {accent_border};
            border-radius: 14px;
            padding: 14px 16px;
            margin-bottom: 14px;
        }}
        .wms-card {{
            background: rgba(255, 255, 255, 0.04);
            border: 1px solid rgba(148, 163, 184, 0.25);
            border-radius: 12px;
            padding: 12px 15px;
            margin-bottom: 10px;
        }}
        .wms-badge {{
            display: inline-block;
            padding: 2px 9px;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 600;
            background: {accent_bg_rgba};
            color: {accent_color};
            border: 1px solid {accent_border};
        }}
        .btn-center .stButton > button {{
            min-height: 54px !important;
            font-size: 1.05rem !important;
        }}
        .btn-compact .stButton > button {{
            min-height: 38px !important;
            padding: 0.25rem 0.65rem !important;
        }}
        .stButton > button {{
            border-radius: 10px !important;
            font-weight: 600 !important;
        }}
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
    return (now_wib - timedelta(days=1)).date(), "3"


def hitung_lot_terkunci_wib() -> str:
    tgl_shift, shift_num = get_shift_aktif_sekarang()
    return f"{shift_num}{tgl_shift.strftime('%d%m%y')}"


# ==========================================================
# 2. HEADER, PROGRESS BAR & UNDO TRANSAKSI
# ==========================================================
def render_progress_bar(slide: int, mode_transaksi=None):
    if isinstance(mode_transaksi, list):
        daftar_label = mode_transaksi
        step_clamped = max(1, min(int(slide or 1), len(daftar_label)))
        st.progress(step_clamped / max(1, len(daftar_label)))
        cols = st.columns(len(daftar_label))
        for idx, lbl in enumerate(daftar_label, start=1):
            with cols[idx - 1]:
                if idx < step_clamped:
                    st.caption(f"✅ {idx}. {lbl}")
                elif idx == step_clamped:
                    st.markdown(f"**🔵 {idx}. {lbl}**")
                else:
                    st.caption(f"⚪ {idx}. {lbl}")
        return

    mode = clean_str(mode_transaksi).upper()
    if mode == "INBOUND":
        steps = [
            (2, "Kategori"),
            (3, "Gramasi"),
            (4, "Item"),
            (5, "Detail & Qty"),
            (6, "Lokasi Rak"),
            (7, "Konfirmasi"),
        ]
    elif mode == "WIP":
        steps = [
            (2, "Kategori"),
            (3, "Gramasi"),
            (4, "Item"),
            (5, "Lokasi 2 Pintu"),
            (6, "Konfirmasi"),
        ]
    elif mode == "SUMMARY_INBOUND":
        st.progress(1.0)
        st.caption("📊 **Rekap Hasil Inbound Harian per Shift**")
        return
    else:
        st.progress(0.15)
        st.caption("🧭 **Menu Utama — Pilih Aktivitas**")
        return

    s_now = int(slide or 1)
    idx_aktif = 0
    for i, (s_num, _) in enumerate(steps):
        if s_now >= s_num:
            idx_aktif = i

    st.progress((idx_aktif + 1) / len(steps))
    cols = st.columns(len(steps))
    for i, (s_num, lbl) in enumerate(steps):
        with cols[i]:
            if i < idx_aktif:
                st.caption(f"✅ {lbl}")
            elif i == idx_aktif:
                st.markdown(f"**🔵 {lbl}**")
            else:
                st.caption(f"⚪ {lbl}")


def render_header_dan_undo(
    app_title: str = "",
    accent_color: str = "#3B82F6",
    prefix_app: str = "WMS",
    mode_badge: str = "",
    reset_keys: list = None,
    judul_app: str = "",
):
    title_show = clean_str(app_title or judul_app) or "WMS Shuttle Racking"
    op_aktif = clean_str(st.session_state.get("operator")) or "Operator"
    tgl_s, sh_s = get_shift_aktif_sekarang()

    c_title, c_user = st.columns([3.2, 1.3])
    with c_title:
        st.markdown(
            f"<div style='font-size:1.25rem;font-weight:700;color:{accent_color};'>"
            f"🧭 {escape_html(title_show)}</div>",
            unsafe_allow_html=True,
        )
        st.markdown(
            f"<div style='font-size:0.86rem;opacity:0.9;'>"
            f"👤 <b>{escape_html(op_aktif)}</b> · Shift <b>{sh_s}</b> ({tgl_s.strftime('%d-%m-%Y')}){mode_badge}"
            f"</div>",
            unsafe_allow_html=True,
        )
    with c_user:
        st.markdown('<div class="btn-compact">', unsafe_allow_html=True)
        if st.button("🔄 Ganti Operator", key=f"btn_logout_{prefix_app}", use_container_width=True):
            for rk in (reset_keys or []):
                st.session_state[rk] = [] if rk == "in_cart" else None
            st.session_state.operator = None
            st.session_state.undo_record = None
            st.session_state.slide = 0
            st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    undo_rec = st.session_state.get("undo_record")
    if isinstance(undo_rec, dict) and undo_rec.get("status") == "DONE" and undo_rec.get("undo_dict"):
        msg = clean_str(undo_rec.get("action_msg")) or "Transaksi terakhir berhasil disimpan."
        with st.container(border=True):
            cu1, cu2, cu3 = st.columns([3.2, 1.3, 0.7])
            with cu1:
                st.info(f"🕒 **Transaksi Terakhir:** {msg}")
            with cu2:
                if st.button("↩️ UNDO", key=f"btn_undo_{prefix_app}", use_container_width=True):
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
# 3. PEMILIHAN PRODUK BERTINGKAT (SLIDE 2 -> 3 -> 4 -> 5)
# ==========================================================
def render_pemilihan_produk(df_master: pd.DataFrame, key_prefix: str = "prod"):
    df_aktif = get_df_master_terfilter(df_master)
    if df_aktif is None or df_aktif.empty:
        st.warning("⚠️ Data Master Produk kosong atau tidak sesuai filter mode aktif.")
        if st.button("🔙 KEMBALI KE MENU UTAMA", key=f"{key_prefix}_back_empty"):
            st.session_state.slide = 1
            st.session_state.mode_transaksi = None
            st.rerun()
        return None

    slide_now = int(st.session_state.get("slide") or 2)

    # SLIDE 2: PILIH KATEGORI
    if slide_now == 2:
        if st.button("🔙 MENU UTAMA", key=f"{key_prefix}_s2_menu"):
            st.session_state.slide = 1
            st.session_state.mode_transaksi = None
            st.rerun()

        st.markdown("### 1️⃣ Pilih Kategori Produk")
        urutan_kat = ["PREFORM", "CUP NATURAL", "CUP PRINTING", "CUP COLOR", "CAP", "LAINNYA"]
        kat_tersedia = [k for k in urutan_kat if k in set(df_aktif["Kategori"].dropna())]
        for k_extra in sorted(set(df_aktif["Kategori"].dropna()) - set(kat_tersedia)):
            kat_tersedia.append(k_extra)

        for i in range(0, len(kat_tersedia), 2):
            cols = st.columns(2)
            for j in range(2):
                if i + j < len(kat_tersedia):
                    kat = kat_tersedia[i + j]
                    jml = int((df_aktif["Kategori"] == kat).sum())
                    with cols[j]:
                        if st.button(
                            f"📦 {kat}\n({jml} item)",
                            key=f"{key_prefix}_kat_{kat}",
                            use_container_width=True,
                        ):
                            st.session_state.kategori = kat
                            st.session_state.gramasi = None
                            st.session_state.item = None
                            st.session_state.pilih_part = None
                            st.session_state.slide = 3
                            st.rerun()
        return None

    # SLIDE 3: PILIH GRAMASI
    if slide_now == 3:
        if st.button("🔙 GANTI KATEGORI", key=f"{key_prefix}_s3_back"):
            st.session_state.slide = 2
            st.rerun()

        kat_sel = clean_str(st.session_state.get("kategori"))
        df_kat = df_aktif[df_aktif["Kategori"] == kat_sel]
        if df_kat.empty:
            st.session_state.slide = 2
            st.rerun()

        def _gram_sort_key(g_str: str):
            try:
                return (0, float(str(g_str).lower().replace("gr", "").strip()))
            except Exception:
                return (1, str(g_str))

        gram_list = sorted(df_kat["Gramasi"].dropna().unique().tolist(), key=_gram_sort_key)
        if len(gram_list) == 1:
            st.session_state.gramasi = gram_list[0]
            st.session_state.slide = 4
            st.rerun()

        st.markdown(f"### 2️⃣ Pilih Gramasi — `{kat_sel}`")
        for i in range(0, len(gram_list), 2):
            cols = st.columns(2)
            for j in range(2):
                if i + j < len(gram_list):
                    gr = gram_list[i + j]
                    jml = int((df_kat["Gramasi"] == gr).sum())
                    with cols[j]:
                        if st.button(
                            f"⚖️ {gr}\n({jml} varian)",
                            key=f"{key_prefix}_gr_{kat_sel}_{gr}",
                            use_container_width=True,
                        ):
                            st.session_state.gramasi = gr
                            st.session_state.item = None
                            st.session_state.pilih_part = None
                            st.session_state.slide = 4
                            st.rerun()
        return None

    # SLIDE 4: PILIH ITEM PRODUK
    if st.button("🔙 GANTI GRAMASI", key=f"{key_prefix}_s4_back"):
        st.session_state.slide = 3
        st.rerun()

    kat_sel = clean_str(st.session_state.get("kategori"))
    gram_sel = clean_str(st.session_state.get("gramasi"))
    df_sub = df_aktif[(df_aktif["Kategori"] == kat_sel) & (df_aktif["Gramasi"] == gram_sel)].copy()
    if df_sub.empty:
        df_sub = df_aktif[df_aktif["Kategori"] == kat_sel].copy()

    st.markdown(f"### 3️⃣ Pilih Item — `{kat_sel}` ({gram_sel})")
    kw = st.text_input(
        "🔍 Filter Cepat Nama / Part Number",
        placeholder="Ketik warna, volume, atau kode part...",
        key=f"{key_prefix}_filter_item",
    )
    if clean_str(kw):
        kw_low = clean_str(kw).lower()
        df_sub = df_sub[
            df_sub["Nama Barang"].str.lower().str.contains(kw_low, na=False)
            | df_sub["Part Number"].str.lower().str.contains(kw_low, na=False)
        ]

    if df_sub.empty:
        st.info("Tidak ada item yang cocok dengan kata kunci tersebut.")
        return None

    df_sub = df_sub.sort_values("Nama Barang").reset_index(drop=True)
    for idx, row in df_sub.iterrows():
        nama_brg = clean_str(row.get("Nama Barang"))
        part_num = clean_str(row.get("Part Number")).upper()
        if st.button(
            f"📦 {nama_brg}\nKode: {part_num}",
            key=f"{key_prefix}_pick_item_{idx}_{part_num}",
            use_container_width=True,
        ):
            st.session_state.item = nama_brg
            st.session_state.pilih_part = part_num
            st.session_state.slide = 5
            st.rerun()
    return None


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
    if st.button("🔙 MENU UTAMA", key=f"back_sum_{prefix_app}"):
        st.session_state.slide = 1
        st.session_state.mode_transaksi = None
        st.rerun()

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
# 5. ALUR INBOUND TERPADU (SLIDE 5 -> 6 -> 7, MULTI-CART)
# ==========================================================
def _simpan_draft_otomatis(prefix_app: str, op_aktif: str, last_slide: int):
    cart = st.session_state.get("in_cart") or []
    if not cart:
        return
    first = cart[0]
    payload = {
        "kategori": first.get("kategori", ""),
        "gramasi": first.get("gramasi", ""),
        "item": first.get("item", ""),
        "pilih_part": first.get("pilih_part", ""),
        "in_jenis_inbound": first.get("in_jenis_inbound", "REGULER"),
        "in_lot": first.get("in_lot", ""),
        "in_qty_p": int(first.get("in_qty_p") or 0),
        "in_qty_c": int(first.get("in_qty_c") or 0),
        "in_tipe_c": first.get("in_tipe_c", "Dus"),
        "in_sisi_masuk": first.get("in_sisi_masuk", "DEPAN"),
        "in_rak_skip": first.get("in_rak_skip") or [],
        "alokasi_terpilih": first.get("alokasi_terpilih") or [],
        "in_cart": copy.deepcopy(cart),
        "last_slide": int(last_slide),
    }
    sig = repr((last_slide, cart))
    if st.session_state.get("_last_draft_sig") != sig:
        if simpan_draft_inbound(prefix_app, op_aktif, payload):
            st.session_state["_last_draft_sig"] = sig


def render_alur_inbound_terpadu(
    prefix_app: str = "IN",
    judul_inbound: str = "Detail Barang Masuk (Inbound)",
    default_sisi_masuk: str = "DEPAN",
    jenis_log: str = "INBOUND (Remote)",
    judul_tele: str = "INBOUND - RACK NAVIGATOR",
    mode_undo_label: str = "INBOUND",
):
    op_aktif = clean_str(st.session_state.get("operator")) or "Operator"
    slide_now = int(st.session_state.get("slide") or 5)
    if st.session_state.get("in_cart") is None:
        st.session_state.in_cart = []

    # ----------------------------------------------------------
    # SLIDE 5: INPUT QTY, LOT & KERANJANG MULTI-ITEM
    # ----------------------------------------------------------
    if slide_now == 5:
        if st.button("🔙 GANTI ITEM", key=f"inb_s5_back_{prefix_app}"):
            st.session_state.slide = 4
            st.rerun()

        st.markdown(f"### {escape_html(judul_inbound)}")

        existing_cart = st.session_state.in_cart
        if existing_cart:
            with st.container(border=True):
                st.markdown(f"**🛒 Item Sudah di Keranjang ({len(existing_cart)} item):**")
                for idx_c, it_c in enumerate(existing_cart):
                    c_i1, c_i2 = st.columns([4.5, 0.7])
                    with c_i1:
                        pec_txt = (
                            f" + {it_c['in_qty_c']} {it_c['in_tipe_c']}"
                            if int(it_c.get("in_qty_c") or 0) > 0
                            else ""
                        )
                        st.markdown(
                            f"{idx_c + 1}. **{it_c['item']}** | Lot `{it_c['in_lot']}` | "
                            f"**{it_c['in_qty_p']} Pallet{pec_txt}**"
                        )
                    with c_i2:
                        if st.button("🗑️", key=f"del_pre_cart_{prefix_app}_{idx_c}", use_container_width=True):
                            st.session_state.in_cart.pop(idx_c)
                            st.rerun()

                if len(existing_cart) >= 1 and st.button(
                    f"➡️ LANGSUNG REKOMENDASI LOKASI ({len(existing_cart)} ITEM DI CART)",
                    use_container_width=True,
                    key=f"skip_add_to_s6_{prefix_app}",
                ):
                    _simpan_draft_otomatis(prefix_app, op_aktif, 6)
                    st.session_state.slide = 6
                    st.rerun()

        item_aktif = clean_str(st.session_state.get("item"))
        part_aktif = clean_str(st.session_state.get("pilih_part")).upper()
        if not item_aktif or not part_aktif:
            st.session_state.slide = 2
            st.rerun()

        st.info(f"📦 {format_nama_warna_bold(item_aktif)} (`{part_aktif}`)")
        satuan = get_satuan_kemasan(part_aktif)
        lot_default = clean_str(st.session_state.get("in_lot")) or hitung_lot_terkunci_wib()

        jenis_opts = ["REGULER", "RETUR", "REWORK"]
        def_jenis = clean_str(st.session_state.get("in_jenis_inbound")).upper()
        idx_jenis = jenis_opts.index(def_jenis) if def_jenis in jenis_opts else 0

        jenis_in = st.radio(
            "Jenis Inbound",
            jenis_opts,
            index=idx_jenis,
            horizontal=True,
            key=f"inb_jenis_{prefix_app}",
        )

        c1, c2 = st.columns([1.4, 1])
        with c1:
            lot_in = st.text_input("Nomor Lot", value=lot_default, key=f"inb_lot_{prefix_app}")
        with c2:
            sisi_opts = ["DEPAN", "BELAKANG"]
            sisi_def = clean_str(st.session_state.get("in_sisi_masuk")).upper() or default_sisi_masuk
            idx_sisi = sisi_opts.index(sisi_def) if sisi_def in sisi_opts else 0
            sisi_in = st.selectbox("Sisi Masuk Default", sisi_opts, index=idx_sisi, key=f"inb_sisi_{prefix_app}")

        c3, c4 = st.columns(2)
        with c3:
            qty_p = st.number_input(
                "Jumlah Palet Utuh",
                min_value=0,
                max_value=60,
                value=int(st.session_state.get("in_qty_p") or 1),
                step=1,
                key=f"inb_qtyp_{prefix_app}",
            )
        with c4:
            qty_c = st.number_input(
                f"Pecahan ({satuan})",
                min_value=0,
                max_value=500,
                value=int(st.session_state.get("in_qty_c") or 0),
                step=1,
                key=f"inb_qtyc_{prefix_app}",
            )

        def _buat_entry_saat_ini() -> dict:
            return {
                "kategori": clean_str(st.session_state.get("kategori")),
                "gramasi": clean_str(st.session_state.get("gramasi")),
                "item": item_aktif,
                "pilih_part": part_aktif,
                "in_jenis_inbound": jenis_in,
                "in_lot": clean_str(lot_in).upper() or lot_default,
                "in_qty_p": int(qty_p),
                "in_qty_c": int(qty_c),
                "in_tipe_c": satuan,
                "in_sisi_masuk": sisi_in,
                "in_rak_skip": [],
                "alokasi_terpilih": [],
            }

        st.write("")
        col_b1, col_b2 = st.columns(2)
        with col_b1:
            if st.button("➕ TAMBAH ITEM LAIN", use_container_width=True, key=f"btn_add_more_{prefix_app}"):
                if int(qty_p) == 0 and int(qty_c) == 0:
                    st.warning("⚠️ Isi minimal 1 Palet Utuh atau Pecahan.")
                else:
                    st.session_state.in_cart.append(_buat_entry_saat_ini())
                    _simpan_draft_otomatis(prefix_app, op_aktif, 2)
                    st.session_state.kategori = None
                    st.session_state.gramasi = None
                    st.session_state.item = None
                    st.session_state.pilih_part = None
                    st.session_state.in_qty_p = 1
                    st.session_state.in_qty_c = 0
                    st.session_state.slide = 2
                    st.rerun()
        with col_b2:
            if st.button(
                "➡️ REKOMENDASI LOKASI",
                type="primary",
                use_container_width=True,
                key=f"btn_to_s6_{prefix_app}",
            ):
                if int(qty_p) == 0 and int(qty_c) == 0:
                    st.warning("⚠️ Isi minimal 1 Palet Utuh atau Pecahan.")
                else:
                    st.session_state.in_cart.append(_buat_entry_saat_ini())
                    _simpan_draft_otomatis(prefix_app, op_aktif, 6)
                    st.session_state.slide = 6
                    st.rerun()
        return

    # ----------------------------------------------------------
    # SLIDE 6: REKOMENDASI LOKASI RAK (SIDE-BY-SIDE JIKA >= 2 ITEM)
    # ----------------------------------------------------------
    if slide_now == 6:
        cart = st.session_state.in_cart or []
        if not cart:
            st.session_state.slide = 5
            st.rerun()

        if st.button("🔙 KEMBALI KE DETAIL ITEM", key=f"inb_s6_back_{prefix_app}"):
            st.session_state.slide = 5
            st.rerun()

        st.markdown("### 📍 Rekomendasi & Penentuan Lokasi Rak")
        all_rak = get_all_racking_data()

        cols = st.columns(len(cart)) if len(cart) >= 2 else [st.container()]
        for idx, it in enumerate(cart):
            with cols[idx]:
                with st.container(border=True):
                    pec_str = (
                        f" + **{it['in_qty_c']} {it['in_tipe_c']}**"
                        if int(it.get("in_qty_c") or 0) > 0
                        else ""
                    )
                    st.markdown(f"#### Item {idx + 1}: {format_nama_warna_bold(it['item'])}")
                    st.caption(
                        f"Kode: `{it['pilih_part']}` · Lot: `{it['in_lot']}` · "
                        f"Total: **{it['in_qty_p']} Pallet**{pec_str}"
                    )

                    total_palet_masuk = int(it.get("in_qty_p") or 0) + (
                        1 if int(it.get("in_qty_c") or 0) > 0 else 0
                    )
                    skip_set = set(it.get("in_rak_skip") or [])
                    kandidat = hitung_kandidat_rak_inbound(
                        all_rak_data=all_rak,
                        part_num=it["pilih_part"],
                        nama_produk=it["item"],
                        total_palet_masuk=total_palet_masuk,
                        exclude_lokasi=skip_set,
                    )

                    mode_lok = st.radio(
                        "Metode Lokasi",
                        ["Rekomendasi Sistem", "Manual (Rak / Staging S)"],
                        horizontal=True,
                        key=f"s6_mode_{prefix_app}_{idx}",
                    )

                    if mode_lok == "Rekomendasi Sistem" and kandidat:
                        rek_pilih = st.selectbox(
                            "Pilih Lorong Rekomendasi",
                            kandidat[:12],
                            format_func=lambda k: f"📍 {k['Lokasi']} (Sisi {k['Sisi']}) — {k['Alasan']}",
                            key=f"s6_rek_{prefix_app}_{idx}",
                        )
                        kol_sel = rek_pilih["Kolom"]
                        bar_sel = int(rek_pilih["Baris"])
                        sisi_sel = (
                            rek_pilih["Sisi"]
                            if rek_pilih.get("Prioritas") == 3
                            else (clean_str(it.get("in_sisi_masuk")).upper() or default_sisi_masuk)
                        )

                        c_sk1, c_sk2 = st.columns(2)
                        with c_sk1:
                            if st.button(
                                f"⏭️ Skip {rek_pilih['Lokasi']}",
                                key=f"s6_skip_{prefix_app}_{idx}",
                                use_container_width=True,
                            ):
                                it.setdefault("in_rak_skip", []).append(rek_pilih["Lokasi"])
                                st.rerun()
                        with c_sk2:
                            if skip_set and st.button(
                                f"🔄 Reset Skip ({len(skip_set)})",
                                key=f"s6_unskip_{prefix_app}_{idx}",
                                use_container_width=True,
                            ):
                                it["in_rak_skip"] = []
                                st.rerun()
                    else:
                        if mode_lok == "Rekomendasi Sistem" and not kandidat:
                            st.warning("⚠️ Tidak ada lorong otomatis tersisa. Gunakan input manual / Staging (S).")
                        ck, cb, cs = st.columns(3)
                        with ck:
                            kol_sel = st.selectbox(
                                "Kolom",
                                ["S"] + KOLOM_RAK_UTAMA,
                                key=f"s6_mkol_{prefix_app}_{idx}",
                            )
                        with cb:
                            if kol_sel == "S":
                                bar_sel = 1
                                st.text_input("Baris", value="Staging", disabled=True, key=f"s6_mbar_s_{prefix_app}_{idx}")
                            else:
                                valid_bars = [b for b in BARIS_RAK_UTAMA if kol_sel in get_kolom_valid_baris(b)]
                                bar_sel = st.selectbox("Baris", valid_bars, key=f"s6_mbar_{prefix_app}_{idx}")
                        with cs:
                            sisi_opts = ["DEPAN", "BELAKANG"]
                            s_def = clean_str(it.get("in_sisi_masuk")).upper() or default_sisi_masuk
                            sisi_sel = st.selectbox(
                                "Sisi Masuk",
                                sisi_opts,
                                index=sisi_opts.index(s_def) if s_def in sisi_opts else 0,
                                key=f"s6_msisi_{prefix_app}_{idx}",
                            )

                    sisi_final = st.radio(
                        "Arah Masuk Forklift",
                        ["DEPAN", "BELAKANG"],
                        index=0 if sisi_sel == "DEPAN" else 1,
                        horizontal=True,
                        key=f"s6_sisi_final_{prefix_app}_{idx}",
                    )
                    it["in_sisi_masuk"] = sisi_final
                    it["alokasi_terpilih"] = [
                        {
                            "Kolom": kol_sel,
                            "Baris": int(bar_sel),
                            "Sisi": sisi_final,
                            "Qty_Palet": total_palet_masuk,
                        }
                    ]

        _simpan_draft_otomatis(prefix_app, op_aktif, 6)
        st.write("")
        if st.button(
            "➡️ LANJUT KE KONFIRMASI AKTUAL",
            type="primary",
            use_container_width=True,
            key=f"btn_to_s7_{prefix_app}",
        ):
            _simpan_draft_otomatis(prefix_app, op_aktif, 7)
            st.session_state.slide = 7
            st.rerun()
        return

    # ----------------------------------------------------------
    # SLIDE 7: KONFIRMASI AKTUAL & EKSEKUSI SIMPAN
    # ----------------------------------------------------------
    cart = st.session_state.in_cart or []
    if not cart:
        st.session_state.slide = 5
        st.rerun()

    if st.button("🔙 UBAH LOKASI RAK", key=f"inb_s7_back_{prefix_app}"):
        st.session_state.slide = 6
        st.rerun()

    st.markdown("### ✅ Konfirmasi Aktual Inbound")
    cols = st.columns(len(cart)) if len(cart) >= 2 else [st.container()]

    for idx, it in enumerate(cart):
        alok = (it.get("alokasi_terpilih") or [{"Kolom": "S", "Baris": 1, "Sisi": "DEPAN"}])[0]
        lok_disp = "Staging (S)" if alok["Kolom"] == "S" else f"{alok['Kolom']}-{alok['Baris']}"
        pec_disp = f" + {it['in_qty_c']} {it['in_tipe_c']}" if int(it.get("in_qty_c") or 0) > 0 else ""
        with cols[idx]:
            with st.container(border=True):
                st.markdown(f"**{idx + 1}. {format_nama_warna_bold(it['item'])}**")
                st.markdown(
                    f"- Part Number: `{it['pilih_part']}`\n"
                    f"- Lot Number: `{it['in_lot']}` ({it.get('in_jenis_inbound', 'REGULER')})\n"
                    f"- Jumlah: **{it['in_qty_p']} Pallet{pec_disp}**\n"
                    f"- Lokasi Aktual: **{lok_disp}** (Sisi **{alok['Sisi']}**)"
                )

    catatan_op = st.text_input(
        "Catatan Operator (Opsional)",
        placeholder="Contoh: Palet bawah sedikit penyok / titip staging...",
        key=f"inb_s7_cat_{prefix_app}",
    )

    if st.button(
        "📥 SIMPAN & KONFIRMASI INBOUND",
        type="primary",
        use_container_width=True,
        key=f"btn_exec_inb_{prefix_app}",
    ):
        try:
            kolom_backups = {}
            grouped_exec = {}
            for it in cart:
                alok = (it.get("alokasi_terpilih") or [{"Kolom": "S", "Baris": 1, "Sisi": default_sisi_masuk}])[0]
                g_key = (clean_str(alok["Kolom"]).upper(), int(alok["Baris"]), clean_str(alok["Sisi"]).upper())
                grouped_exec.setdefault(g_key, []).append(it)

            for (kol_t, bar_t, sisi_t), items_grp in grouped_exec.items():
                if kol_t not in kolom_backups:
                    kolom_backups[kol_t] = copy.deepcopy(_fetch_kolom_rows(kol_t))

                if len(items_grp) == 1:
                    it0 = items_grp[0]
                    proses_inbound_batch_transaction(
                        transaction=None,
                        doc_ref=kol_t,
                        kolom_str=kol_t,
                        baris_int=bar_t,
                        sisi_masuk=sisi_t,
                        batch_list=[
                            {
                                "lot": it0["in_lot"],
                                "utuh": int(it0.get("in_qty_p") or 0),
                                "pecahan": int(it0.get("in_qty_c") or 0),
                                "eceran": 0,
                            }
                        ],
                        part_num=it0["pilih_part"],
                        nama_produk=it0["item"],
                        catatan_op=catatan_op,
                    )
                else:
                    multi_payload = [
                        {
                            "part_num": x["pilih_part"],
                            "nama_produk": x["item"],
                            "lot": x["in_lot"],
                            "utuh": int(x.get("in_qty_p") or 0),
                            "pecahan": int(x.get("in_qty_c") or 0),
                            "eceran": 0,
                        }
                        for x in items_grp
                    ]
                    proses_inbound_multi_transaction(
                        transaction=None,
                        doc_ref=kol_t,
                        kolom_str=kol_t,
                        baris_int=bar_t,
                        sisi_masuk=sisi_t,
                        items_list=multi_payload,
                        catatan_op=catatan_op,
                    )

            ringkasan_tele = []
            for it in cart:
                alok = (it.get("alokasi_terpilih") or [{"Kolom": "S", "Baris": 1, "Sisi": default_sisi_masuk}])[0]
                kol_t = clean_str(alok["Kolom"]).upper()
                bar_t = int(alok["Baris"])
                sisi_t = clean_str(alok["Sisi"]).upper()
                lok_str = "Staging (S)" if kol_t == "S" else f"{kol_t}-{bar_t}"
                jenis_inb = clean_str(it.get("in_jenis_inbound")) or "REGULER"

                catat_log_mutasi(
                    jenis=jenis_log,
                    kolom=kol_t,
                    baris=bar_t,
                    produk=it["item"],
                    part_num=it["pilih_part"],
                    no_lot=it["in_lot"],
                    pallet_utuh=int(it.get("in_qty_p") or 0),
                    pecahan=int(it.get("in_qty_c") or 0),
                    eceran=0,
                    keterangan=f"[{jenis_inb}] Sisi {sisi_t} oleh {op_aktif}. {catatan_op}".strip(),
                )
                pec_t = f" + {it['in_qty_c']} {it['in_tipe_c']}" if int(it.get("in_qty_c") or 0) > 0 else ""
                ringkasan_tele.append(
                    f"• <b>{escape_html(it['item'])}</b>\n"
                    f"  Lot: <code>{escape_html(it['in_lot'])}</code> | {it['in_qty_p']} Pallet{pec_t} ➔ <b>{lok_str}</b> ({sisi_t})"
                )

            first_it = cart[0]
            first_alok = (first_it.get("alokasi_terpilih") or [{"Kolom": "S", "Baris": 1}])[0]
            msg_undo = (
                f"Inbound {len(cart)} item ({first_it['item']}"
                + (f" +{len(cart)-1} lainnya" if len(cart) > 1 else "")
                + ")"
            )
            simpan_undo_firestore(
                prefix_app=prefix_app,
                operator_name=op_aktif,
                undo_dict={
                    "jenis": mode_undo_label,
                    "kolom": first_alok["Kolom"],
                    "baris": first_alok["Baris"],
                    "produk": first_it["item"],
                    "part_num": first_it["pilih_part"],
                    "lot": first_it["in_lot"],
                    "kolom_backups": kolom_backups,
                },
                action_msg=msg_undo,
                mode_label=mode_undo_label,
            )

            hapus_draft_inbound(prefix_app, op_aktif)
            st.session_state.pop("_last_draft_sig", None)
            kirim_notif_telegram(
                f"📥 <b>{escape_html(judul_tele)}</b>\n"
                f"👤 Operator: <b>{escape_html(op_aktif)}</b>\n\n"
                + "\n".join(ringkasan_tele)
            )

            st.session_state.in_cart = []
            st.session_state.mode_transaksi = None
            st.session_state.slide = 1
            st.toast("✅ Inbound berhasil disimpan ke database!", icon="📥")
            st.rerun()
        except Exception as e:
            st.error(f"❌ Gagal menyimpan inbound: {e}")


# ==========================================================
# 6. PEMINDAIAN WIP 2 PINTU SHUTTLE & KONFIRMASI PENGAMBILAN
# ==========================================================
def cari_lokasi_stok_wip_2pintu(all_rak_data: list, item_name: str, part_num: str = "") -> pd.DataFrame:
    cols_out = [
        "Kolom",
        "Baris",
        "Lot Number",
        "Part",
        "Pallet",
        "Dus",
        "Satuan",
        "Catatan",
        "SisiAkses",
        "MinPenghalang",
        "InfoPenghalang",
    ]
    nama_target = clean_str(item_name)
    pn_target = clean_str(part_num).upper()
    if not nama_target and not pn_target:
        return pd.DataFrame(columns=cols_out)

    grouped_lane = {}
    for d in (all_rak_data or []):
        kol = clean_str(d.get("Kolom")).upper()
        if not kol or kol == "S":
            continue
        bar = _safe_int_val(d.get("Baris"), 0)
        if not is_rak_ada_secara_fisik(kol, bar):
            continue
        grouped_lane.setdefault((kol, bar), []).append(d)

    for key in grouped_lane:
        grouped_lane[key].sort(key=lambda x: _safe_int_val(x.get("Pallet Ke"), 0))

    rekap_rows = []
    for (kol, bar), slots in grouped_lane.items():
        n_total = len(slots)
        lot_groups = {}
        for idx, s in enumerate(slots):
            pn_s = clean_str(s.get("Part Number")).upper()
            nama_s = clean_str(s.get("Nama Produk"))
            match_item = (pn_target and pn_s == pn_target) or (nama_target and nama_s == nama_target)
            if not match_item:
                continue
            if clean_str(s.get("Jadwal Kirim")):
                continue

            lot_s = clean_str(s.get("Lot Number")).upper() or "-"
            utuh, pec, _ = parse_keterangan_stok(s.get("Keterangan"))
            grp = lot_groups.setdefault(
                lot_s,
                {
                    "Part": pn_s,
                    "Pallet": 0,
                    "Dus": 0,
                    "Catatan": [],
                    "Indices": [],
                },
            )
            grp["Pallet"] += utuh
            grp["Dus"] += pec
            grp["Indices"].append(idx)
            cat_s = clean_str(s.get("Catatan"))
            if cat_s and cat_s not in grp["Catatan"]:
                grp["Catatan"].append(cat_s)

        for lot_s, grp in lot_groups.items():
            idx_list = grp["Indices"]
            first_idx = min(idx_list)
            last_idx = max(idx_list)

            penghalang_depan = sum(
                1
                for i in range(0, first_idx)
                if clean_str(slots[i].get("Part Number")).upper() != grp["Part"]
                or clean_str(slots[i].get("Lot Number")).upper() != lot_s
            )
            penghalang_belakang = sum(
                1
                for i in range(last_idx + 1, n_total)
                if clean_str(slots[i].get("Part Number")).upper() != grp["Part"]
                or clean_str(slots[i].get("Lot Number")).upper() != lot_s
            )

            if penghalang_depan == 0:
                sisi_akses = "DEPAN"
                min_peng = 0
                info_peng = "-"
            elif penghalang_belakang == 0:
                sisi_akses = "BELAKANG"
                min_peng = 0
                info_peng = "-"
            elif penghalang_depan <= penghalang_belakang:
                sisi_akses = "TERHALANG_DEPAN"
                min_peng = penghalang_depan
                info_peng = f"{penghalang_depan} palet di depan"
            else:
                sisi_akses = "TERHALANG_BELAKANG"
                min_peng = penghalang_belakang
                info_peng = f"{penghalang_belakang} palet di belakang"

            rekap_rows.append(
                {
                    "Kolom": kol,
                    "Baris": bar,
                    "Lot Number": lot_s,
                    "Part": grp["Part"],
                    "Pallet": grp["Pallet"],
                    "Dus": grp["Dus"],
                    "Satuan": get_satuan_kemasan(grp["Part"]),
                    "Catatan": " | ".join(grp["Catatan"]),
                    "SisiAkses": sisi_akses,
                    "MinPenghalang": min_peng,
                    "InfoPenghalang": info_peng,
                    "_fifo": parse_fifo_key(lot_s),
                }
            )

    if not rekap_rows:
        return pd.DataFrame(columns=cols_out)

    rekap_rows.sort(
        key=lambda r: (
            0 if r["MinPenghalang"] == 0 else 1,
            r["MinPenghalang"],
            r["_fifo"],
            r["Baris"],
            r["Kolom"],
        )
    )
    df_res = pd.DataFrame(rekap_rows)
    return df_res[cols_out]


def render_alur_pengambilan_terpadu(
    prefix_app: str = "IN",
    df_master: pd.DataFrame = None,
    judul_ambil: str = "Ambil WIP (Suplai Produksi)",
    label_tombol_eksekusi: str = "🏭 KONFIRMASI AMBIL WIP",
    jenis_log: str = "AMBIL WIP (Remote)",
    judul_tele: str = "AMBIL WIP - RACK NAVIGATOR",
    mode_undo_label: str = "AMBIL WIP",
    reset_keys: dict = None,
):
    op_aktif = clean_str(st.session_state.get("operator")) or "Operator"
    rk = reset_keys or {}

    kol_t = clean_str(st.session_state.get(rk.get("kolom", "wip_kolom"))).upper()
    bar_t = _safe_int_val(st.session_state.get(rk.get("baris", "wip_baris")), 0)
    lot_t = clean_str(st.session_state.get(rk.get("lot", "wip_lot"))).upper()
    cat_rak = clean_str(st.session_state.get(rk.get("catatan", "wip_catatan_rak")))
    max_p = _safe_int_val(st.session_state.get(rk.get("max_p", "wip_max_pallet")), 0)
    max_d = _safe_int_val(st.session_state.get(rk.get("max_d", "wip_max_dus")), 0)
    item_t = clean_str(st.session_state.get("item"))
    part_t = clean_str(st.session_state.get("pilih_part")).upper()
    satuan = get_satuan_kemasan(part_t)

    st.markdown(f"### {escape_html(judul_ambil)}")
    st.info(
        f"📍 Rak **{kol_t}-{bar_t}** | {format_nama_warna_bold(item_t)} (`{part_t}`)\n\n"
        f"🏷️ Lot: `{lot_t}` · Stok tersedia: **{max_p} Pallet, {max_d} {satuan}**"
        + (f"\n\n🔖 Catatan: {cat_rak}" if cat_rak else "")
    )

    opsi_ambil = []
    if max_p > 0:
        opsi_ambil.append("Ambil Palet Utuh")
    if max_d > 0:
        opsi_ambil.append(f"Ambil / Buka Pecahan ({satuan})")
    if not opsi_ambil:
        st.error("❌ Stok pada slot ini sudah kosong.")
        return

    mode_ambil = st.radio("Jenis Pengambilan", opsi_ambil, horizontal=True, key=f"wip_mode_{prefix_app}")
    is_pec_mode = mode_ambil != "Ambil Palet Utuh"

    if is_pec_mode:
        sisa_pec = st.number_input(
            f"Sisa Pecahan di Rak setelah diambil ({satuan})",
            min_value=0,
            max_value=max(0, max_d - 1),
            value=0,
            step=1,
            key=f"wip_sisa_pec_{prefix_app}",
        )
        ambil_utuh = 0
    else:
        ambil_utuh = st.number_input(
            "Jumlah Palet Utuh Diambil",
            min_value=1,
            max_value=max(1, max_p),
            value=1,
            step=1,
            key=f"wip_ambil_u_{prefix_app}",
        )
        sisa_pec = 0

    cat_op = st.text_input("Catatan Pengambilan (Opsional)", key=f"wip_cat_op_{prefix_app}")

    if st.button(label_tombol_eksekusi, type="primary", use_container_width=True, key=f"exec_wip_{prefix_app}"):
        try:
            all_kol = _fetch_kolom_rows(kol_t)
            matching_slots = [
                s
                for s in all_kol
                if _safe_int_val(s.get("Baris"), 0) == bar_t
                and clean_str(s.get("Part Number")).upper() == part_t
                and clean_str(s.get("Lot Number")).upper() == lot_t
            ]
            if not matching_slots:
                raise ValueError(f"Slot {kol_t}-{bar_t} untuk Lot {lot_t} sudah tidak ditemukan.")

            if is_pec_mode:
                pec_slot = next(
                    (
                        s
                        for s in matching_slots
                        if "pecahan" in clean_str(s.get("Keterangan")).lower()
                        or "eceran" in clean_str(s.get("Keterangan")).lower()
                    ),
                    matching_slots[0],
                )
                target_slot_ke = _safe_int_val(pec_slot.get("Pallet Ke"), 1)
            else:
                utuh_slot = next(
                    (
                        s
                        for s in matching_slots
                        if "pecahan" not in clean_str(s.get("Keterangan")).lower()
                        and "eceran" not in clean_str(s.get("Keterangan")).lower()
                    ),
                    matching_slots[0],
                )
                target_slot_ke = _safe_int_val(utuh_slot.get("Pallet Ke"), 1)

            backup_kol = proses_pengambilan_stok(
                kolom_str=kol_t,
                baris_int=bar_t,
                part_num=part_t,
                nama_produk=item_t,
                lot_num=lot_t,
                target_slot_ke=target_slot_ke,
                ambil_utuh=int(ambil_utuh),
                sisa_pecahan=int(sisa_pec),
                sisa_eceran=0,
                is_pecahan_mode=is_pec_mode,
                jenis_transaksi=jenis_log,
                keterangan_log=cat_op,
            )

            kel_p = 0 if is_pec_mode else int(ambil_utuh)
            kel_d = max(0, max_d - int(sisa_pec)) if is_pec_mode else 0

            catat_log_mutasi(
                jenis=jenis_log,
                kolom=kol_t,
                baris=bar_t,
                produk=item_t,
                part_num=part_t,
                no_lot=lot_t,
                pallet_utuh=kel_p,
                pecahan=kel_d,
                eceran=0,
                keterangan=f"Ambil WIP oleh {op_aktif}. {cat_op}".strip(),
            )

            msg_ok = f"Ambil WIP {item_t} dari {kol_t}-{bar_t} (Lot {lot_t})"
            simpan_undo_firestore(
                prefix_app=prefix_app,
                operator_name=op_aktif,
                undo_dict={
                    "jenis": mode_undo_label,
                    "kolom": kol_t,
                    "baris": bar_t,
                    "produk": item_t,
                    "part_num": part_t,
                    "lot": lot_t,
                    "kolom_backups": {kol_t: backup_kol},
                },
                action_msg=msg_ok,
                mode_label=mode_undo_label,
            )

            kirim_notif_telegram(
                f"🏭 <b>{escape_html(judul_tele)}</b>\n"
                f"👤 Operator: <b>{escape_html(op_aktif)}</b>\n"
                f"📦 <b>{escape_html(item_t)}</b>\n"
                f"📍 Rak <b>{kol_t}-{bar_t}</b> | Lot <code>{escape_html(lot_t)}</code>\n"
                f"📊 Keluar: <b>{kel_p} Pallet, {kel_d} {satuan}</b>"
            )

            for k_state in rk.values():
                st.session_state[k_state] = None
            st.session_state.mode_transaksi = None
            st.session_state.slide = 1
            st.toast("✅ Pengambilan WIP berhasil dicatat!", icon="🏭")
            st.rerun()
        except Exception as e:
            st.error(f"❌ Gagal mencatat pengambilan WIP: {e}")
