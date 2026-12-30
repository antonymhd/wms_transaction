import catatan_error as _err
import time
# wms_core/ui.py
import hmac
import re
from datetime import datetime, timedelta, timezone
from io import BytesIO
import pandas as pd
import streamlit as st

import aturan_kemasan as _ak

from .algorithms import hitung_kandidat_rak_inbound
from .config import BARIS_RAK_UTAMA, NAMA_DATABASE, PART_KHUSUS_TOP_TIER, db
from .db_store import (
    cari_inbound_serupa,
    get_log_ambil_wip_shift,
    grup_produksi_shift,
    tebak_grup_shift,
    jalankan_undo_lorong,
    siapkan_undo_lorong,
    tandai_log_dibatalkan,
    buat_baris_log,
    catat_log_mutasi,
    lorong_ditandai,
    lot_sudah_di_lorong,
    mulai_jurnal_inbound,
    pulihkan_jurnal_inbound,
    tulis_baris_log,
    tutup_jurnal_inbound,
    get_all_racking_data,
    get_df_master_terfilter,
    get_jadwal_pengiriman,
    get_log_inbound_shift_hari_ini,
    get_qc_approval_map,
    get_status_qc_lot,
    hapus_draft_inbound,
    muat_draft_inbound,
    muat_draft_outbound,
    muat_undo_firestore,
    simpan_draft_inbound,
    simpan_undo_firestore,
    tutup_undo_firestore,
)
from .rules import (
    _kapasitas_baris,
    get_daftar_lorong_overcapacity,
    get_kolom_valid_baris,
    has_tag_bayangan,
    is_rak_valid_untuk_produk,
)
from .transactions import (
    proses_inbound_batch_transaction,
    proses_inbound_multi_transaction,
    proses_pengambilan_stok,
)
from .utils import (
    _parse_dt_wib,
    clean_str,
    escape_html,
    format_nama_warna_bold,
    label_daerah,
    ikon_buah,
    format_nama_bold,
    format_tag_campur_2_lot,
    get_master_konversi,
    get_satuan_kemasan,
    get_waktu_jkt,
    kirim_notif_telegram,
    parse_tag_campur_2_lot,
    format_tag_porsi_lot,
    hitung_porsi_ambil_campur,
    strip_tag_campur_2_lot,
)


def get_shift_aktif_sekarang(now_dt=None) -> str:
    now_jkt = now_dt or get_waktu_jkt()
    jam = now_jkt.hour
    if 6 <= jam < 14:
        return "1"
    if 14 <= jam < 22:
        return "2"
    return "3"


def hitung_lot_terkunci_wib(now_dt=None):
    now_jkt = now_dt or get_waktu_jkt()
    shift_kerja = get_shift_aktif_sekarang(now_jkt)
    if shift_kerja == "1":
        return shift_kerja, "3", now_jkt.date() - timedelta(days=1)
    if shift_kerja == "2":
        return shift_kerja, "1", now_jkt.date()
    tgl_mulai = (now_jkt.date() - timedelta(days=1)) if now_jkt.hour < 6 else now_jkt.date()
    return shift_kerja, "2", tgl_mulai


def _hitung_shift_sebelumnya(shift_skrg: str, tgl_skrg):
    s = str(shift_skrg or "1").strip()
    if s == "2":
        return "1", tgl_skrg
    if s == "3":
        return "2", tgl_skrg
    return "3", tgl_skrg - timedelta(days=1)


def _get_kapasitas_palet_satuan(part_num: str, df_master=None) -> int:
    df_m = df_master if (df_master is not None and not df_master.empty) else st.session_state.get("_cached_df_master")
    if df_m is None or (hasattr(df_m, "empty") and df_m.empty):
        try:
            from . import db_store as _dbs

            for fn_name in ("load_master_data", "get_df_master"):
                fn_obj = getattr(_dbs, fn_name, None)
                if callable(fn_obj):
                    df_m = fn_obj()
                    if df_m is not None and not df_m.empty:
                        st.session_state["_cached_df_master"] = df_m
                        break
        except Exception:
            df_m = None

    if df_m is None or (hasattr(df_m, "empty") and df_m.empty):
        return 0

    isi_p, pcs_s = get_master_konversi(df_m, part_num)
    if isi_p > 0 and pcs_s > 0:
        return max(1, isi_p // pcs_s)
    return 0


def inject_custom_css(accent_color: str = "#10B981", accent_border: str = "#059669", accent_bg_rgba: str = "rgba(16, 185, 129, 0.1)"):
    st.markdown(
        f"""
        <style>
            #MainMenu {{visibility: hidden;}}
            header {{visibility: hidden;}}
            footer {{visibility: hidden;}}

            .stButton>button {{
                min-height: 70px;
                height: auto;
                font-size: 16px;
                font-weight: 600;
                border-radius: 12px;
                white-space: pre-wrap;
                word-wrap: break-word;
                text-align: left;
                padding: 14px;
                box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1);
                transition: all 0.15s ease-in-out;
            }}

            button[kind="primary"] {{
                background-color: {accent_color} !important;
                border-color: {accent_border} !important;
                color: white !important;
                font-size: 18px !important;
                text-align: center !important;
            }}

            .btn-undo > button {{
                background-color: #DC2626 !important;
                border-color: #EF4444 !important;
                color: white !important;
                text-align: center !important;
            }}

            .btn-center > button {{
                text-align: center !important;
                font-size: 19px !important;
            }}

            .btn-header-action > button {{
                min-height: 58px !important;
                padding: 8px 10px !important;
                font-size: 13px !important;
                text-align: center !important;
            }}

            .btn-compact > button {{
                min-height: 44px !important;
                padding: 8px 12px !important;
                font-size: 14px !important;
                text-align: center !important;
            }}

            .progress-container {{
                font-size: 13px;
                font-weight: 500;
                margin-bottom: 15px;
                padding-bottom: 10px;
                border-bottom: 1px solid var(--border-color);
                text-align: center;
            }}
            .step-active {{ color: {accent_color}; font-weight: bold; background: {accent_bg_rgba}; padding: 4px 8px; border-radius: 6px; }}
            .step-inactive {{ color: var(--text-color); opacity: 0.6; }}

            .db-info-box {{
                background-color: var(--secondary-background-color);
                border: 1px solid var(--border-color);
                padding: 10px 14px;
                border-radius: 10px;
                margin-bottom: 10px;
            }}

            .cek-fisik-box {{
                background-color: var(--secondary-background-color);
                border-left: 5px solid {accent_color};
                padding: 12px 14px;
                border-radius: 8px;
                margin: 10px 0;
            }}

            .btn-gramasi > button {{ font-size: 20px !important; text-align: center !important; }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_progress_bar(current_slide: int, mode_transaksi: str):
    if mode_transaksi == "SUMMARY_INBOUND":
        return

    config_steps = {
        "STAGING": (["Pilih Rak", "Produk & Lot", "Outbound"], {1: 1, 2: 2, 3: 3}),
        "QC": (["Jadwal & Customer", "Approval Lot"], {1: 1, 2: 2}),
        "OUTBOUND_PLOT": (["Jadwal & Customer", "Turun ke Staging", "Selesai"], {1: 1, 2: 2, 3: 3}),
        "OUTBOUND_QC": (["Kategori", "Gramasi", "Item", "Rak Approved", "Staging"], {2: 1, 3: 2, 4: 3, 5: 4, 6: 5}),
        "INBOUND": (["Aksi", "Kategori", "Item", "Input", "Lokasi", "Selesai"], {1: 1, 2: 2, 3: 2, 4: 3, 5: 4, 6: 5, 7: 6}),
        "BONGKARAN": (["Menu", "Kategori", "Item", "Input", "Lokasi", "Selesai"], {1: 1, 2: 2, 3: 2, 4: 3, 5: 4, 6: 5, 7: 6}),
        "INBOUND_SISA": (["Aksi", "Kategori", "Item", "Input", "Lokasi", "Selesai"], {1: 1, 2: 2, 3: 2, 4: 3, 5: 4, 6: 5, 7: 6}),
        "WIP": (["Aksi", "Kategori", "Item", "Lokasi", "Selesai"], {1: 1, 2: 2, 3: 2, 4: 3, 5: 4, 6: 5}),
        "OUTBOUND": (["Aksi", "Kategori", "Item", "Lokasi", "Selesai"], {1: 1, 2: 2, 3: 2, 4: 3, 5: 4, 6: 5}),
    }
    steps, idx_map = config_steps.get(
        mode_transaksi,
        (["Aksi", "Kategori", "Item", "Proses", "Selesai"], {1: 1, 2: 2, 3: 2, 4: 3, 5: 4, 6: 5, 7: 5}),
    )

    curr_step = idx_map.get(current_slide, 1)
    parts = [
        f"<span class='{'step-active' if i == curr_step else 'step-inactive'}'>{s}</span>"
        for i, s in enumerate(steps, 1)
    ]
    st.markdown(
        "<div class='progress-container'>" + " <span style='opacity: 0.5;'>➔</span> ".join(parts) + "</div>",
        unsafe_allow_html=True,
    )


def render_header_dan_undo(app_title, accent_color, prefix_app, mode_badge="", reset_keys=None, show_undo=True):
    shift_aktif = get_shift_aktif_sekarang()
    col_hdr, col_sync, col_op = st.columns([2.6, 1.2, 1.2])
    with col_hdr:
        st.markdown(
            f"""
            <div class="db-info-box">
                <div style="font-size: 14px; font-weight: bold; color: {accent_color};">
                    🧭 {app_title}
                </div>
                <div style="font-size: 12px; opacity: 0.85; margin-top: 2px;">
                    👤 <strong>{st.session_state.operator}</strong> (Shift {shift_aktif})  |  📡 {NAMA_DATABASE}{mode_badge}
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with col_sync:
        st.markdown('<div class="btn-header-action">', unsafe_allow_html=True)
        if st.button("🔄 Sinkronkan\nStok", width="stretch", help="Muat ulang data rak, status QC & jadwal terbaru"):
            get_all_racking_data.clear()
            get_qc_approval_map.clear()
            if hasattr(get_jadwal_pengiriman, "clear"):
                get_jadwal_pengiriman.clear()
            st.toast("Data rak, QC & jadwal berhasil disinkronkan!", icon="🔄")
            st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)
    with col_op:
        st.markdown('<div class="btn-header-action">', unsafe_allow_html=True)
        if st.button("👤 Ganti\nOperator", width="stretch"):
            st.session_state.operator = None
            st.session_state.undo_record = None
            st.session_state.inbound_draft = None
            st.session_state.outbound_draft = None
            if "in_cart" in st.session_state:
                st.session_state.in_cart = []
            if "in_jenis_inbound" in st.session_state:
                st.session_state.in_jenis_inbound = None
            if "in_palet_campur" in st.session_state:
                st.session_state.in_palet_campur = None
            if "mode_transaksi" in st.session_state:
                st.session_state.mode_transaksi = None
            if reset_keys:
                for rk in reset_keys:
                    st.session_state[rk] = None
            st.session_state.slide = 0
            st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    _periksa_simpan_terputus(prefix_app)
    info_simpan = st.session_state.pop("_inb_info_simpan", None)
    if info_simpan:
        st.warning(info_simpan)

    if not show_undo:
        return

    undo_rec = st.session_state.get("undo_record")
    if undo_rec and undo_rec.get("status") == "DONE":
        masih_berlaku = True
        created_dt = _parse_dt_wib(undo_rec.get("created_at"))
        if created_dt is not None and (get_waktu_jkt() - created_dt) > timedelta(minutes=30):
            masih_berlaku = False
            st.session_state.undo_record = None

        if masih_berlaku:
            mode_undo = undo_rec.get("mode", "TRANSAKSI")
            created_txt = str(undo_rec.get("created_at", ""))
            jam_txt = created_txt[-8:] if len(created_txt) >= 8 else created_txt
            with st.container(border=True):
                st.success(f"✅ **BERHASIL ({mode_undo})**  \n{undo_rec.get('action_msg', '')}")
                st.caption(f"⏱️ Opsi Undo tersedia selama 30 menit (Input pukul {jam_txt} WIB)")
                c_u1, c_u2 = st.columns(2)
                with c_u1:
                    st.markdown('<div class="btn-undo">', unsafe_allow_html=True)
                    if st.button("⏪ BATALKAN (UNDO)", width="stretch"):
                        lorong_undo = undo_rec.get("lorong_undo") or {}
                        undo_ok, lorong_berubah = False, []
                        with st.spinner("Memeriksa & memulihkan posisi stok..."):
                            if lorong_undo:
                                undo_ok, lorong_berubah = jalankan_undo_lorong(lorong_undo)
                        if not lorong_undo:
                            st.error(
                                "❌ Data UNDO transaksi ini tersimpan dengan format lama dan tidak bisa dipakai. "
                                "Stok TIDAK diubah. Lapor ke Admin Warehouse untuk koreksi."
                            )
                        elif not undo_ok:
                            st.error(
                                f"❌ UNDO ditolak: lorong **{', '.join(lorong_berubah)}** sudah berubah sejak input Anda "
                                f"(ada transaksi lain, approval QC, atau hold). Stok TIDAK diubah. "
                                f"Lapor ke Admin Warehouse untuk koreksi."
                            )
                        else:
                            kol_terdampak = list(lorong_undo.keys())
                            tandai_log_dibatalkan(kol_terdampak, st.session_state.operator, undo_rec.get("log_sejak", ""))

                            get_all_racking_data.clear()
                            tutup_undo_firestore(prefix_app, st.session_state.operator, "UNDONE")
                            catat_log_mutasi(
                                f"PEMBATALAN (UNDO {mode_undo})",
                                ",".join(kol_terdampak),
                                "ALL",
                                "Koreksi Sistem",
                                "-",
                                "-",
                                0,
                                0,
                                0,
                                f"Dibatalkan oleh: {st.session_state.operator} (Shift {shift_aktif}) | Transaksi: "
                                + str(undo_rec.get("action_msg", "")).replace("  \n", " | "),
                            )
                            pesan_undo = (
                                f"⏪ <b>RMS · UNDO {mode_undo}</b>\n"
                                f"━━━━━━━━━━━━━━━━━━\n"
                                f"🧾 <b>Transaksi Dibatalkan:</b>\n{escape_html(str(undo_rec.get('action_msg', '')).replace('  ' + chr(10), chr(10)))}\n"
                                f"📍 <b>Lorong Dipulihkan:</b> {', '.join(kol_terdampak)}\n"
                                f"👤 <b>Operator:</b> {escape_html(st.session_state.operator)} (Shift {shift_aktif})\n"
                                f"🕒 <b>Waktu:</b> {get_waktu_jkt().strftime('%H:%M:%S WIB')}"
                            )
                            kirim_notif_telegram(pesan_undo)
                            st.rerun()
                    st.markdown("</div>", unsafe_allow_html=True)
                with c_u2:
                    if st.button("TUTUP / LANJUT", width="stretch"):
                        tutup_undo_firestore(prefix_app, st.session_state.operator, "CLOSED")
                        st.rerun()

    elif undo_rec and undo_rec.get("status") == "UNDONE":
        with st.container(border=True):
            st.warning("⏪ **Transaksi dibatalkan.** Stok kembali ke posisi semula.")
            if st.button("TUTUP PESAN", width="stretch"):
                st.session_state.undo_record = None
                st.rerun()


def get_daftar_akun_operator() -> dict:
    try:
        raw_auth = dict(st.secrets["auth_operators"])
        return {str(k).strip(): str(v).strip() for k, v in raw_auth.items() if str(k).strip()}
    except Exception:
        return {}


def verifikasi_login_operator(username_input: str, password_input: str):
    akun_map = get_daftar_akun_operator()
    if not akun_map:
        return False, "Konfigurasi [auth_operators] belum diatur di Streamlit Secrets."

    u_clean = str(username_input).strip()
    p_clean = str(password_input).strip()
    if not u_clean or not p_clean:
        return False, "Username dan PIN/Password wajib diisi."

    for nama_terdaftar, pass_terdaftar in akun_map.items():
        if nama_terdaftar.lower() == u_clean.lower():
            if hmac.compare_digest(p_clean, pass_terdaftar):
                return True, nama_terdaftar
            return False, "PIN / Password salah!"

    return False, f"Username '{u_clean}' tidak terdaftar."


def _selesaikan_login(prefix_app: str, nama_op: str, slide_tujuan: int, default_mode, load_draft_type, sel_key: str):
    st.session_state.operator = nama_op
    if default_mode:
        st.session_state.mode_transaksi = default_mode
    muat_undo_firestore(prefix_app, nama_op)
    if load_draft_type == "INBOUND":
        muat_draft_inbound(prefix_app, nama_op)
    elif load_draft_type == "OUTBOUND":
        muat_draft_outbound(prefix_app, nama_op)
    st.session_state[sel_key] = None
    st.session_state.slide = slide_tujuan
    st.rerun()


def render_login_operator(
    app_title, subtitle, accent_color, prefix_app, operator_list,
    slide_tujuan: int = 1, default_mode=None, load_draft_type=None,
    require_shift: bool = False,
):
    st.markdown(
        f"""
        <div class="db-info-box" style="text-align: center;">
            <div style="font-size: 18px; font-weight: bold; color: {accent_color};">
                🔐 {app_title}
            </div>
            <div style="font-size: 13px; opacity: 0.85; margin-top: 4px;">
                {subtitle}
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    sel_key = f"_login_selected_user_{prefix_app}"
    if sel_key not in st.session_state:
        st.session_state[sel_key] = None

    if st.session_state[sel_key] is None:
        st.markdown("**1. Pilih Nama Operator Bertugas:**")
        st.markdown('<div class="btn-center">', unsafe_allow_html=True)
        for i in range(0, len(operator_list), 2):
            cols = st.columns(2)
            for j in range(2):
                if i + j < len(operator_list):
                    op_now = operator_list[i + j]
                    with cols[j]:
                        if st.button(f"👤 {op_now}", key=f"sel_op_{prefix_app}_{op_now}", width="stretch"):
                            st.session_state[sel_key] = op_now
                            st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

        st.write("")
        with st.expander("➕ Login Username Manual / Operator Pengganti"):
            with st.form(key=f"form_manual_login_{prefix_app}", clear_on_submit=False):
                u_man = st.text_input("Username", placeholder="Cth: Operator_Pengganti")
                p_man = st.text_input("PIN / Password", type="password", placeholder="Masukkan PIN/Password...")
                if st.form_submit_button("🔓 MASUK", type="primary", width="stretch"):
                    ok, res = verifikasi_login_operator(u_man, p_man)
                    if ok:
                        _selesaikan_login(prefix_app, res, slide_tujuan, default_mode, load_draft_type, sel_key)
                    else:
                        st.error(f"❌ {res}")
    else:
        nama_dipilih = st.session_state[sel_key]
        if st.button("🔙 GANTI NAMA OPERATOR", key=f"back_sel_op_{prefix_app}"):
            st.session_state[sel_key] = None
            st.rerun()

        with st.container(border=True):
            st.markdown(
                f"<div style='text-align:center;font-size:17px;margin-bottom:8px;'>"
                f"Login sebagai: <strong style='color:{accent_color};'>👤 {escape_html(nama_dipilih)}</strong>"
                f"</div>",
                unsafe_allow_html=True,
            )
            with st.form(key=f"form_pin_login_{prefix_app}", clear_on_submit=True):
                pin_input = st.text_input("Masukkan PIN / Password:", type="password", placeholder="••••")
                if st.form_submit_button("🔓 VERIFIKASI & MASUK", type="primary", width="stretch"):
                    ok, res = verifikasi_login_operator(nama_dipilih, pin_input)
                    if ok:
                        _selesaikan_login(prefix_app, res, slide_tujuan, default_mode, load_draft_type, sel_key)
                    else:
                        st.error(f"❌ {res}")


def render_cocokkan_label_palet(nama_barang, part_number):
    """Produk yang punya varian per daerah (MTA4/MTB4/MTR4/MTG4 ...): minta operator mencocokkan label palet."""
    daerah = label_daerah(nama_barang)
    if not daerah:
        return
    warna = {"SUMBAWA": ("#1D4ED8", "rgba(29,78,216,0.10)"), "LOMBOK": ("#15803D", "rgba(21,128,61,0.10)")}.get(
        daerah, ("#6B7280", "rgba(107,114,128,0.10)")
    )
    teks_daerah = (
        f"tertulis <b>{daerah}</b>" if daerah != "UMUM" else "<b>TIDAK</b> ada tulisan Sumbawa / Lombok"
    )
    st.markdown(
        f"<div style='border:2px solid {warna[0]}; background:{warna[1]}; border-radius:10px; padding:10px 14px; margin:6px 0;'>"
        f"⚠️ <b>Produk ini punya varian per daerah.</b> Cocokkan dengan label palet sebelum lanjut:<br>"
        f"🔖 Part Number <span style='font-size:19px; font-weight:800; letter-spacing:1px;'>{escape_html(part_number)}</span>"
        f"<br>📍 Label palet {teks_daerah}"
        f"</div>",
        unsafe_allow_html=True,
    )


def render_pemilihan_produk(df_master: pd.DataFrame, allow_back_to_slide1: bool = True, back_label: str = "🔙 GANTI AKSI"):
    if df_master is not None and not df_master.empty:
        st.session_state["_cached_df_master"] = df_master

    mode_now = str(st.session_state.get("mode_transaksi") or "").strip().upper()
    if mode_now == "BONGKARAN":
        df_aktif = df_master.copy() if df_master is not None else pd.DataFrame()
        if not df_aktif.empty and "Part Number" in df_aktif.columns:
            df_aktif = df_aktif[
                ~df_aktif["Part Number"].astype(str).str.strip().str.upper().str.startswith("MJS")
                & ~df_aktif["Part Number"].apply(_ak.is_luar_rak)
            ].copy()
    else:
        df_aktif = get_df_master_terfilter(df_master)

    in_cart = st.session_state.get("in_cart") or []
    sedang_item_2 = mode_now in {"INBOUND", "BONGKARAN"} and len(in_cart) >= 1

    if sedang_item_2:
        it1 = in_cart[0]
        pec1 = f" + {it1['in_qty_c']} {it1['in_tipe_c']}" if int(it1.get("in_qty_c") or 0) > 0 else ""
        camp1 = " + 1 Palet Campur" if it1.get("palet_campur") else ""
        with st.container(border=True):
            st.markdown(
                f"🛒 **Item ke-1 Tersimpan:** {format_nama_warna_bold(it1['item'])}  \n"
                f"🏷️ Lot: `{it1['in_lot']}`  |  📊 Qty: **{it1['in_qty_p']} Pallet{pec1}{camp1}** ({it1['in_sisi_masuk']})"
            )
            if st.button(
                "⏭️ BATAL TAMBAH ITEM KE-2 (Lanjut Rekomendasi 1 Item)",
                key="btn_batal_item2_prod",
                width="stretch",
            ):
                st.session_state.slide = 6
                st.rerun()

    if st.session_state.slide == 2:
        if not sedang_item_2 and allow_back_to_slide1 and st.button(back_label):
            st.session_state.mode_transaksi = None
            st.session_state.in_jenis_inbound = None
            st.session_state.in_palet_campur = None
            st.session_state.in_cart = []
            st.session_state.slide = 1
            st.rerun()

        judul_kat = "### Pilih Kategori Produk (Item ke-2)" if sedang_item_2 else "### Pilih Kategori Produk"
        st.markdown(judul_kat)
        if mode_now == "WIP":
            st.caption("🏭 *Menampilkan khusus item bahan WIP (Seluruh Preform, Cup Color, & Cup Mountea/JDB).*")
        elif mode_now == "BONGKARAN":
            st.caption("🚛 *Inbound Bongkaran: Menampilkan khusus item dari plant lain (Part Number non-MJS).*")
            st.caption("Barangnya tidak ada di daftar? Kembali, lalu pakai **Tandai rak terisi**.")

        if df_aktif.empty:
            st.warning("⚠️ Tidak ada daftar item yang tersedia untuk mode ini pada Master Data.")
            return

        if sedang_item_2 and in_cart[0].get("kategori") and in_cart[0].get("gramasi"):
            kat1 = in_cart[0]["kategori"]
            gram1 = in_cart[0]["gramasi"]
            if st.button(
                f"⚡ Cepat: Sama Kategori & Gramasi ({kat1} | {gram1})",
                key="btn_quick_same_kg",
                width="stretch",
            ):
                st.session_state.kategori = kat1
                st.session_state.gramasi = gram1
                st.session_state.slide = 4
                st.rerun()

        urutan_kategori = ["PREFORM", "CUP NATURAL", "CUP COLOR", "CUP PRINTING", "CAP", "LAINNYA"]
        kategori_unik = set(df_aktif["Kategori"].unique())
        kategori_ada = [k for k in urutan_kategori if k in kategori_unik]
        for k_extra in sorted(kategori_unik):
            if k_extra not in kategori_ada:
                kategori_ada.append(k_extra)

        for i in range(0, len(kategori_ada), 2):
            cols = st.columns(2)
            for j in range(2):
                if i + j < len(kategori_ada):
                    kat = kategori_ada[i + j]
                    lbl = "CAP (TUTUP)" if kat == "CAP" else kat
                    with cols[j]:
                        if st.button(lbl, key=f"kat_{kat}_{len(in_cart)}", width="stretch"):
                            st.session_state.kategori = kat
                            st.session_state.slide = 3
                            st.rerun()

    elif st.session_state.slide == 3:
        if st.button("🔙 KEMBALI", key=f"back_s3_{len(in_cart)}"):
            st.session_state.slide = 2
            st.rerun()
        st.markdown(f"### Gramasi: **{st.session_state.kategori}**" + (" *(Item ke-2)*" if sedang_item_2 else ""))
        list_gramasi = sorted(df_aktif[df_aktif["Kategori"] == st.session_state.kategori]["Gramasi"].unique())

        st.markdown('<div class="btn-gramasi">', unsafe_allow_html=True)
        for i in range(0, len(list_gramasi), 2):
            cols = st.columns(2)
            for j in range(2):
                if i + j < len(list_gramasi):
                    with cols[j]:
                        if st.button(f"{list_gramasi[i + j]}", key=f"g_{i + j}_{len(in_cart)}", width="stretch"):
                            st.session_state.gramasi = list_gramasi[i + j]
                            st.session_state.slide = 4
                            st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    elif st.session_state.slide == 4:
        if st.button("🔙 KEMBALI", key=f"back_s4_{len(in_cart)}"):
            st.session_state.slide = 3
            st.rerun()
        st.markdown("### Pilih Item Spesifik" + (" *(Item ke-2)*" if sedang_item_2 else ""))
        st.caption(f"{st.session_state.kategori} | {st.session_state.gramasi}")

        df_item = df_aktif[(df_aktif["Kategori"] == st.session_state.kategori) & (df_aktif["Gramasi"] == st.session_state.gramasi)]

        # Inbound produksi: hasil Mojosari (MJS) dulu; part number plant lain di bloknya sendiri, paling bawah
        df_plant_lain = df_item.iloc[0:0]
        if mode_now == "INBOUND":
            milik_mjs = df_item["Part Number"].apply(lambda p: _ak.bersihkan_part(p).startswith("MJS")).astype(bool)
            df_item, df_plant_lain = df_item[milik_mjs], df_item[~milik_mjs]

        def _judul_blok(judul, warna, jumlah):
            st.markdown(
                f"<div style='border-left:6px solid {warna}; padding:4px 10px; margin:14px 0 6px 0; "
                f"font-weight:800; font-size:16px;'>{judul} <span style='font-weight:400; opacity:.7;'>"
                f"({jumlah} item)</span></div>",
                unsafe_allow_html=True,
            )

        def _nama_tanpa_badge(nama):
            """Di dalam blok daerah: nama asli tanpa badge daerah (daerah sudah terbaca di judul blok)."""
            teks = format_nama_bold(nama)
            ikon = ikon_buah(nama)
            return f"{ikon} {teks}" if ikon else teks

        def _tombol_item(idx, row, ringkas=False, tanpa_kemasan=False):
            nama_brg = row["Nama Barang"]
            part_num = _ak.bersihkan_part(row["Part Number"])
            # Di blok per kemasan (SAK / BOX) badge kemasan tidak diulang di tombol
            tipe_kemasan = (_ak.badge_kemasan(part_num) + " ") if (part_num and not tanpa_kemasan) else ""
            label_nama = _nama_tanpa_badge(nama_brg) if ringkas else format_nama_warna_bold(nama_brg)
            if st.button(
                # Part Number selalu ditampilkan: nama produk bisa sama untuk part berbeda (mis. MJS vs CK1)
                f"{tipe_kemasan}{label_nama}\n🔖 {part_num}",
                width="stretch",
                key=f"btn_item_{idx}_{len(in_cart)}",
            ):
                st.session_state.item = nama_brg
                st.session_state.pilih_part = part_num
                st.session_state.slide = 5
                st.rerun()

        # Halaman berisi produk bervarian (daerah MTA4/MTB4 ..., atau versi 02 PG) dikelompokkan per blok,
        # lalu diurutkan per ukuran (ml) dan nama. Halaman lain tetap daftar biasa.
        def _dasar_versi(nama):
            return re.sub(r"\s+", " ", re.sub(r"\b0\d\s*(PG|REPLIKA)\b", "", str(nama), flags=re.IGNORECASE)).strip().upper()

        semua_nama = [str(r["Nama Barang"]) for _, r in df_item.iterrows()]
        dasar_02pg = {_dasar_versi(n) for n in semua_nama if re.search(r"\b02\s*PG\b", n, re.IGNORECASE)}

        # Item berkode customer di akhir nama, mis. "Panther Grape (BTU)": dikelompokkan per rasa
        _RE_KODE_AKHIR = re.compile(r"\(\s*[A-Z]{2,4}\s*\)\s*$")
        nama_berkode = [n for n in semua_nama if _RE_KODE_AKHIR.search(n.rsplit(",", 1)[-1])]
        kata_merek = None
        if len(nama_berkode) >= 2:
            kata_pertama = {n.rsplit(",", 1)[-1].strip().split(" ")[0].upper() for n in nama_berkode}
            kata_merek = kata_pertama.pop() if len(kata_pertama) == 1 else None

        def _rasa(nama):
            seg = _RE_KODE_AKHIR.sub("", str(nama).rsplit(",", 1)[-1])
            seg = re.sub(r"\bND\b", "", seg, flags=re.IGNORECASE)
            kata = seg.split()
            if kata_merek and kata and kata[0].upper() == kata_merek:
                kata = kata[1:]
            return " ".join(kata).strip().title()

        # Preform: halaman yang berisi kemasan sak DAN box dikelompokkan per kemasan
        def _satuan_item(row):
            return "SAK" if str(get_satuan_kemasan(_ak.bersihkan_part(row["Part Number"]))).lower() == "sak" else "BOX"

        satuan_item = {idx: _satuan_item(row) for idx, row in df_item.iterrows()}
        per_kemasan = "PREFORM" in str(st.session_state.kategori).upper() and len(set(satuan_item.values())) > 1

        # Cup Combinasi: Non Neck T95, T95, dan biasa sering tertukar -> dipisah per jenis bila halamannya memuat lebih dari satu
        def _jenis_combinasi(nama):
            n = str(nama).upper()
            if "COMBINASI" not in n:
                return ""
            if re.search(r"\bNON?\s*NECK\b", n):
                return "COMB:NONNECK"
            return "COMB:T95" if re.search(r"\bT\s*95\b", n) else "COMB:BIASA"

        ada_combinasi = len({_jenis_combinasi(n) for n in semua_nama} - {""}) > 1

        def _kelompok(nama):
            if ada_combinasi:
                return _jenis_combinasi(nama)
            d = label_daerah(nama)
            if d:
                return d
            if dasar_02pg:
                return "PG02" if re.search(r"\b02\s*PG\b", str(nama), re.IGNORECASE) else "PG_LAMA"
            if len(nama_berkode) >= 2 and _RE_KODE_AKHIR.search(str(nama).rsplit(",", 1)[-1]):
                return "RASA:" + (_rasa(nama) or "Lainnya")
            return ""

        kelompok_item = {
            idx: ("KMS:" + satuan_item[idx]) if per_kemasan else _kelompok(row["Nama Barang"])
            for idx, row in df_item.iterrows()
        }
        if any(kelompok_item.values()):
            def _ml(nama):
                m = re.search(r"(\d+(?:[.,]\d+)?)\s*ml", str(nama), re.IGNORECASE)
                return float(m.group(1).replace(",", ".")) if m else 0.0

            daftar_blok = [
                ("SUMBAWA", "🟦 SUMBAWA — label palet tertulis Sumbawa / SMW", "#1D4ED8"),
                ("LOMBOK", "🟩 LOMBOK — label palet tertulis Lombok / LOB", "#15803D"),
                ("UMUM", "⬜ UMUM — label palet TANPA tulisan Sumbawa / Lombok", "#6B7280"),
                ("PG02", "🆕 02 PG — versi terbaru", "#7C3AED"),
                ("PG_LAMA", "Versi lama", "#9CA3AF"),
                ("KMS:SAK", "👝 SAK", "#B45309"),
                ("KMS:BOX", "📦 BOX", "#92400E"),
                ("COMB:NONNECK", "COMBINASI NON NECK T95", "#7C3AED"),
                ("COMB:BIASA", "COMBINASI BIASA", "#0369A1"),
                ("COMB:T95", "COMBINASI T95 (bukan Non Neck)", "#C2410C"),
            ]
            daftar_blok += [
                (k, k.split(":", 1)[1], "#0F766E")
                for k in sorted({v for v in kelompok_item.values() if v.startswith("RASA:")})
            ]
            daftar_blok.append(("", "Item lainnya", "#6B7280"))
            for kode_b, judul_b, warna_b in daftar_blok:
                anggota = [(idx, row) for idx, row in df_item.iterrows() if kelompok_item.get(idx, "") == kode_b]
                if not anggota:
                    continue
                anggota.sort(key=lambda x: (_ml(x[1]["Nama Barang"]), str(x[1]["Nama Barang"]).upper()))
                if kode_b.startswith("COMB:"):
                    # Isi per dus di judul (bila berbeda antar jenis) untuk dicocokkan dengan label dus
                    isi_jenis = {}
                    for idx_b, r_b in df_item.iterrows():
                        isi_jenis.setdefault(kelompok_item.get(idx_b, ""), set()).add(int(r_b.get("Pcs_Per_Box") or 0))
                    isi_ini = isi_jenis.get(kode_b, set())
                    if len(isi_ini) == 1 and not any(isi_ini & v for k, v in isi_jenis.items() if k.startswith("COMB:") and k != kode_b):
                        judul_b += f" · isi {next(iter(isi_ini)):,}/dus".replace(",", ".")
                _judul_blok(judul_b, warna_b, len(anggota))
                for idx, row in anggota:
                    _tombol_item(idx, row, ringkas=True, tanpa_kemasan=kode_b.startswith("KMS:"))
        else:
            for idx, row in df_item.iterrows():
                _tombol_item(idx, row)

        if not df_plant_lain.empty:
            _judul_blok("DARI PLANT LAIN (bukan Mojosari)", "#B91C1C", len(df_plant_lain))
            for idx, row in df_plant_lain.sort_values(["Part Number", "Nama Barang"], kind="stable").iterrows():
                _tombol_item(idx, row)


def _periksa_simpan_terputus(prefix_app: str):
    """
    Simpan inbound yang terputus (sinyal, refresh, ketuk dua kali) diperiksa ke rak: sudah masuk -> log dilengkapi &
    form dikosongkan; belum masuk -> operator diberi tahu untuk mengulang. Operator tidak perlu menebak.
    """
    op = clean_str(st.session_state.get("operator"))
    if not op or prefix_app not in {"IN", "IN2"}:
        return
    if not st.session_state.get("_inb_proses") and st.session_state.get("_inb_jurnal_dicek") == op:
        return
    hasil = None
    try:
        with st.spinner("Memeriksa simpanan terakhir..."):
            for _ in range(7):
                hasil = pulihkan_jurnal_inbound(op)
                if not hasil or hasil["status"] != "TUNGGU":
                    break
                time.sleep(3)
    except Exception:
        return  # database tidak terjangkau: diperiksa lagi pada klik berikutnya
    if hasil and hasil["status"] == "TUNGGU":
        st.warning("⏳ Simpanan terakhir masih diproses. Tunggu sebentar, jangan input ulang.")
        st.stop()
    if hasil and hasil["status"] == "LOG_GAGAL":
        st.session_state["_inb_proses"] = True
        st.warning("⏳ Barang SUDAH MASUK RAK, catatan log belum tersimpan. Jangan input ulang.")
        st.button("🔄 PERIKSA LAGI", type="primary", width="stretch", key=f"btn_cek_log_{prefix_app}")
        st.stop()
    st.session_state["_inb_jurnal_dicek"] = op
    st.session_state["_inb_proses"] = False
    if not hasil:
        return
    daftar = lambda x: "".join(f"\n- {t}" for t in x)
    if hasil["status"] == "BELUM":
        st.session_state["_inb_kunci_simpan"] = None
        st.session_state["_inb_info_simpan"] = (
            f"❌ Simpanan pukul {hasil['jam']} **BELUM masuk rak** (terputus). Silakan simpan ulang:" + daftar(hasil["belum"])
        )
        return
    info = f"✅ Simpanan pukul {hasil['jam']} **SUDAH MASUK RAK**. Jangan input ulang:" + daftar(hasil["masuk"])
    if hasil["belum"]:
        info += "\n\n❌ Yang ini **BELUM masuk**, input lagi:" + daftar(hasil["belum"])
    info += "\n\nAda yang salah? Lapor administrator (UNDO tidak tersedia untuk simpanan ini)."
    kirim_notif_telegram(
        "🛟 <b>RMS · SIMPAN TERPUTUS DIPULIHKAN</b>\n"
        f"👤 {escape_html(op)} • pukul {hasil['jam']}\n" + "\n".join(escape_html(t) for t in hasil["masuk"])
    )
    _selesaikan_form_inbound(prefix_app, None, info=info)
    st.session_state["mode_transaksi"] = None
    st.rerun()


def _selesaikan_form_inbound(prefix_app: str, reset_keys=None, info: str = ""):
    """Kosongkan form inbound & kembali ke awal (transaksi sudah tersimpan)."""
    hapus_draft_inbound(prefix_app, st.session_state.operator)
    st.session_state.pop("_last_draft_sig", None)
    get_all_racking_data.clear()
    keys_clear = [
        "kategori", "gramasi", "item", "pilih_part", "mode_transaksi", "in_cart",
        "in_jenis_inbound", "in_palet_campur", "in_lot", "in_qty_p", "in_qty_c", "in_tipe_c",
        "in_sisi_masuk", "in_rak_skip", "alokasi_terpilih",
    ] + (list(reset_keys) if reset_keys else [])
    for k in set(keys_clear):
        if k in st.session_state:
            st.session_state[k] = None
    if info:
        st.session_state["_inb_info_simpan"] = info
    st.session_state.slide = 1

def _bangun_payload_draft_inbound(in_cart: list, last_slide: int) -> dict:
    if not in_cart:
        return {}
    first = in_cart[0]
    gabung_alok = []
    for it in in_cart:
        gabung_alok.extend(it.get("alokasi_terpilih") or [])
    ringkas_item = " + ".join(it["item"] for it in in_cart)
    ringkas_lot = " / ".join(it["in_lot"] for it in in_cart)
    tot_p_draft = sum(int(it.get("in_qty_p") or 0) + (1 if it.get("palet_campur") else 0) for it in in_cart)
    return {
        "kategori": first.get("kategori") or "",
        "gramasi": first.get("gramasi") or "",
        "item": ringkas_item,
        "pilih_part": first.get("pilih_part") or "",
        "in_lot": ringkas_lot,
        "in_qty_p": tot_p_draft,
        "in_qty_c": sum(int(it.get("in_qty_c") or 0) for it in in_cart),
        "in_tipe_c": first.get("in_tipe_c") or "Dus",
        "in_sisi_masuk": first.get("in_sisi_masuk") or "BELAKANG",
        "in_rak_skip": first.get("in_rak_skip") or [],
        "alokasi_terpilih": gabung_alok,
        "in_cart": in_cart,
        "last_slide": last_slide,
    }


def _meta_jenis_inbound(kode_jenis: str, default_jenis_log: str) -> dict:
    kode = str(kode_jenis or "REGULER").strip().upper()
    if kode == "BONGKARAN":
        return {
            "kode": "BONGKARAN",
            "label": "🚛 Inbound Bongkaran",
            "badge_html": "<span style='color:#0284C7;font-weight:bold;'>🚛 BONGKARAN</span>",
            "jenis_log": "INBOUND BONGKARAN (Remote)",
            "mode_fifo_retur": True,
        }
    if kode == "RETUR_WIP":
        return {
            "kode": "RETUR_WIP",
            "label": "♻️ Pengembalian WIP",
            "badge_html": "<span style='color:#F59E0B;font-weight:bold;'>♻️ PENGEMBALIAN WIP</span>",
            "jenis_log": "PENGEMBALIAN WIP (Remote)",
            "mode_fifo_retur": True,
        }
    if kode == "OK_TREATMENT":
        return {
            "kode": "OK_TREATMENT",
            "label": "🩺 OK Treatment",
            "badge_html": "<span style='color:#3B82F6;font-weight:bold;'>🩺 OK TREATMENT</span>",
            "jenis_log": "INBOUND OK TREATMENT (Remote)",
            "mode_fifo_retur": True,
        }
    return {
        "kode": "REGULER",
        "label": "🏭 Produksi Baru",
        "badge_html": "",
        "jenis_log": default_jenis_log,
        "mode_fifo_retur": False,
    }


def _parse_lot_bongkaran_awal(lot_str: str, default_date):
    raw = str(lot_str or "").strip()
    if not raw.lower().startswith("bongkaran"):
        return "", default_date
    sisa = raw[len("bongkaran"):].strip()
    m_date = re.search(r"(\d{6})$", sisa)
    tgl_hasil = default_date
    plant_hasil = sisa
    if m_date:
        ddmmyy = m_date.group(1)
        plant_hasil = sisa[:m_date.start()].strip()
        try:
            tgl_hasil = datetime.strptime(ddmmyy, "%d%m%y").date()
        except Exception:
            tgl_hasil = default_date
    return plant_hasil, tgl_hasil


def render_alur_inbound_terpadu(
    prefix_app, judul_inbound, default_sisi_masuk: str = "BELAKANG",
    jenis_log: str = "INBOUND (Remote)", judul_tele: str = "RMS · INBOUND",
    mode_undo_label: str = "INBOUND", reset_keys=None, max_items: int = 2,
    df_master=None,
):
    if st.session_state.get("in_cart") is None:
        st.session_state.in_cart = []
    in_cart = st.session_state.in_cart

    mode_now = str(st.session_state.get("mode_transaksi") or "").strip().upper()
    kode_state_awal = str(st.session_state.get("in_jenis_inbound") or "").strip().upper()
    is_bongkaran_flow = (mode_now == "BONGKARAN") or (kode_state_awal == "BONGKARAN")

    # ==========================================================
    # SLIDE 5: INPUT LOT & QTY (ITEM KE-1 ATAU ITEM KE-2)
    # ==========================================================
    if st.session_state.slide == 5:
        item_ke = len(in_cart) + 1
        c_top1, c_top2 = st.columns([1.4, 2.6])
        with c_top1:
            if st.button("🔙 GANTI ITEM", key=f"btn_ganti_item_s5_{item_ke}", width="stretch"):
                st.session_state.slide = 4 if st.session_state.get("gramasi") else 2
                st.rerun()
        with c_top2:
            if len(in_cart) >= 1:
                if st.button("⏭️ BATAL ITEM KE-2 (Lanjut 1 Item)", key="btn_skip_item2_s5", width="stretch"):
                    st.session_state.slide = 6
                    st.rerun()

        if len(in_cart) >= 1:
            it1 = in_cart[0]
            pec1 = f" + {it1['in_qty_c']} {it1['in_tipe_c']}" if int(it1.get("in_qty_c") or 0) > 0 else ""
            camp1 = " + 1 Palet Campur" if it1.get("palet_campur") else ""
            meta1 = _meta_jenis_inbound(it1.get("jenis_inbound"), jenis_log)
            tag1 = f" | {meta1['label']}" if meta1["kode"] != "REGULER" else ""
            st.success(
                f"🛒 **Item ke-1:** {it1['item']}{tag1} | Lot: `{it1['in_lot']}` | "
                f"**{it1['in_qty_p']} Pallet{pec1}{camp1}** ({it1['in_sisi_masuk']})"
            )

        badge_ke = f" (Item ke-{item_ke} dari {max_items})" if max_items > 1 else ""
        st.markdown(f"### {judul_inbound}{badge_ke}")
        st.info(format_nama_warna_bold(st.session_state.item))
        render_cocokkan_label_palet(st.session_state.item, st.session_state.pilih_part)
        part_aktif_s5 = str(st.session_state.pilih_part).strip().upper()
        if part_aktif_s5 in PART_KHUSUS_TOP_TIER:
            st.caption("🏗️ *Item Zona Khusus: Utama di Rak F5–F16, cadangan di E1–E4 & G17–G28.*")

        satuan_otomatis = get_satuan_kemasan(part_aktif_s5)
        kap_palet_satuan = _get_kapasitas_palet_satuan(part_aktif_s5, df_master=df_master)
        opsi_sisi = [
            "BELAKANG (Normal - Lanjut Antrean Belakang)",
            "DEPAN (Push-Back - Dorong Stok Lama ke Dalam)",
        ]
        sisi_pref = st.session_state.get("in_sisi_masuk") or ("DEPAN" if is_bongkaran_flow else default_sisi_masuk)
        idx_default_sisi = 1 if sisi_pref == "DEPAN" else 0
        now_jkt = get_waktu_jkt()
        shift_kerja_wib, shift_lot_terkunci, tgl_lot_terkunci = hitung_lot_terkunci_wib(now_jkt)

        palet_campur_obj = None
        campur_valid = True

        with st.container(border=True):
            if is_bongkaran_flow:
                jenis_kode_aktif = "BONGKARAN"
                is_mode_retur_fifo = True
                st.markdown("**🚛 Inbound Bongkaran (Barang Datang dari Plant Lain):**")

                default_plant, default_tgl_bongkar = _parse_lot_bongkaran_awal(
                    st.session_state.get("in_lot") or "",
                    now_jkt.date(),
                )
                c_b1, c_b2 = st.columns([1.6, 1.4])
                with c_b1:
                    asal_plant = st.text_input(
                        "Nama Plant Asal (Opsional)",
                        value=default_plant,
                        placeholder="Default: Bongkaran (cth: Cikarang)",
                        key=f"bongkaran_plant_{prefix_app}_{item_ke}",
                    )
                with c_b2:
                    tgl_bongkar = st.date_input(
                        "Tanggal Bongkaran (FIFO)",
                        value=default_tgl_bongkar,
                        format="DD/MM/YYYY",
                        key=f"bongkaran_tgl_{prefix_app}_{item_ke}",
                    )

                plant_clean = re.sub(r"^bongkaran\b\s*", "", asal_plant.strip(), flags=re.IGNORECASE)
                plant_clean = " ".join(plant_clean.split())
                prefix_lot = f"Bongkaran {plant_clean}" if plant_clean else "Bongkaran"
                in_lot = f"{prefix_lot} {tgl_bongkar.strftime('%d%m%y')}"

                st.caption("📅 *Tanggal pembongkaran (`ddmmyy`) digunakan untuk urutan FIFO saat masuk maupun keluar dari rak.*")
                st.markdown(
                    f"<div style='background:rgba(2,132,199,0.12); border:1px solid #0284C7; "
                    f"padding:8px 12px; border-radius:8px; text-align:center; margin-top:4px;'>"
                    f"Hasil Nomor Lot Bongkaran: "
                    f"<span style='font-size:20px; font-weight:bold; letter-spacing:1px;'>{escape_html(in_lot)}</span>"
                    f"</div>",
                    unsafe_allow_html=True,
                )
            else:
                st.markdown("**📋 Jenis Barang Masuk:**")
                opsi_jenis_inb = [
                    "🏭 Produksi Baru (Reguler)",
                    "♻️ Pengembalian WIP (Retur Produksi)",
                    "🩺 OK Treatment (Rilis Treatment QC)",
                ]
                idx_jenis_default = 1 if kode_state_awal == "RETUR_WIP" else (2 if kode_state_awal == "OK_TREATMENT" else 0)
                pilihan_jenis_str = st.radio(
                    "Pilih asal barang masuk:",
                    options=opsi_jenis_inb,
                    index=idx_jenis_default,
                    label_visibility="collapsed",
                    key=f"jenis_inb_{prefix_app}_{item_ke}",
                )

                if pilihan_jenis_str.startswith("♻️"):
                    jenis_kode_aktif = "RETUR_WIP"
                elif pilihan_jenis_str.startswith("🩺"):
                    jenis_kode_aktif = "OK_TREATMENT"
                else:
                    jenis_kode_aktif = "REGULER"

                is_mode_retur_fifo = jenis_kode_aktif in {"RETUR_WIP", "OK_TREATMENT"}

                st.markdown("**🏷️ Susun Nomor Lot Produksi:**")
                lot_awal = str(st.session_state.get("in_lot") or "").strip().upper()

                opsi_mesin = ["1", "2", "3", "4", "5", "6"]
                opsi_grup = ["A", "B", "C", "D"]
                opsi_shift = ["1", "2", "3"]
                idx_m, idx_g = 0, 0
                idx_s = opsi_shift.index(shift_lot_terkunci)
                tgl_default_form = tgl_lot_terkunci

                # Grup lot sekarang (inbound reguler): otomatis dari data produksi / pola rotasi grup
                grup_auto, sumber_grup_auto = ("", "")
                if not is_mode_retur_fifo:
                    grup_auto, sumber_grup_auto = tebak_grup_shift(shift_lot_terkunci, tgl_lot_terkunci)
                    if grup_auto in opsi_grup:
                        idx_g = opsi_grup.index(grup_auto)

                if len(lot_awal) == 9:
                    if lot_awal[0] in opsi_mesin:
                        idx_m = opsi_mesin.index(lot_awal[0])
                    if lot_awal[1] in opsi_grup:
                        idx_g = opsi_grup.index(lot_awal[1])
                    if is_mode_retur_fifo:
                        if lot_awal[2] in opsi_shift:
                            idx_s = opsi_shift.index(lot_awal[2])
                        try:
                            tgl_default_form = datetime.strptime(lot_awal[3:], "%d%m%y").date()
                        except Exception:
                            tgl_default_form = tgl_lot_terkunci

                c_l1, c_l2, c_l3, c_l4 = st.columns([1, 1, 1, 1.8])
                with c_l1:
                    sel_mesin = st.selectbox("Mesin", opsi_mesin, index=idx_m, key=f"lot_m_{prefix_app}_{item_ke}")
                with c_l2:
                    sel_grup = st.selectbox(
                        "Grup", opsi_grup, index=idx_g,
                        key=(
                            f"lot_g_{prefix_app}_{item_ke}" if is_mode_retur_fifo
                            else f"lot_g_{prefix_app}_{item_ke}_{shift_lot_terkunci}{tgl_lot_terkunci.strftime('%d%m%y')}"
                        ),
                    )

                if is_mode_retur_fifo:
                    with c_l3:
                        sel_shift = st.selectbox(
                            "Shift",
                            opsi_shift,
                            index=idx_s,
                            disabled=False,
                            key=f"lot_s_retur_{prefix_app}_{item_ke}",
                        )
                    with c_l4:
                        sel_tgl = st.date_input(
                            "Tanggal",
                            value=tgl_default_form,
                            format="DD/MM/YYYY",
                            disabled=False,
                            key=f"lot_d_retur_{prefix_app}_{item_ke}",
                        )

                    ket_banner_retur = (
                        "Pengembalian WIP — Input Lot asli palet retur agar tergabung ke Lot serupa & terjaga urutan FIFO."
                        if jenis_kode_aktif == "RETUR_WIP"
                        else "OK Treatment — Input Lot asli hasil treatment QC agar tergabung ke Lot serupa & terjaga urutan FIFO."
                    )
                    warna_border_lot = "#F59E0B" if jenis_kode_aktif == "RETUR_WIP" else "#3B82F6"
                    warna_bg_lot = "rgba(245,158,11,0.12)" if jenis_kode_aktif == "RETUR_WIP" else "rgba(59,130,246,0.12)"
                    st.caption(f"🔓 *{ket_banner_retur}*")

                    in_lot = f"{sel_mesin}{sel_grup}{sel_shift}{sel_tgl.strftime('%d%m%y')}"
                    st.markdown(
                        f"<div style='background:{warna_bg_lot}; border:1px solid {warna_border_lot}; "
                        f"padding:8px 12px; border-radius:8px; text-align:center; margin-top:4px;'>"
                        f"Nomor Lot Asli ({'Pengembalian WIP' if jenis_kode_aktif == 'RETUR_WIP' else 'OK Treatment'}): "
                        f"<span style='font-size:20px; font-weight:bold; letter-spacing:1.5px;'>{in_lot}</span>"
                        f"</div>",
                        unsafe_allow_html=True,
                    )
                else:
                    with c_l3:
                        sel_shift = st.selectbox(
                            "Shift",
                            opsi_shift,
                            index=idx_s,
                            disabled=True,
                            key=f"lot_s_{prefix_app}_{item_ke}_{shift_lot_terkunci}",
                        )
                    with c_l4:
                        sel_tgl = st.date_input(
                            "Tanggal",
                            value=tgl_lot_terkunci,
                            format="DD/MM/YYYY",
                            disabled=True,
                            key=f"lot_d_{prefix_app}_{item_ke}_{tgl_lot_terkunci.strftime('%d%m%y')}",
                        )

                    ket_grup_auto = ""
                    if grup_auto:
                        ket_grup_auto = (
                            f" Grup **{grup_auto}** dari "
                            + ("data produksi shift itu" if sumber_grup_auto == "data" else "pola rotasi grup")
                            + ", cocokkan dengan label."
                        )
                    st.caption(
                        f"🔒 *Jam kerja **Shift {shift_kerja_wib}** ({now_jkt.strftime('%H:%M WIB')}): "
                        f"Lot otomatis terkunci ke produksi **Shift {sel_shift}**, tanggal **{sel_tgl.strftime('%d/%m/%Y')}**.*"
                        + ket_grup_auto
                    )

                    in_lot = f"{sel_mesin}{sel_grup}{sel_shift}{sel_tgl.strftime('%d%m%y')}"
                    st.markdown(
                        f"<div style='background:rgba(16,185,129,0.12); border:1px solid #10B981; "
                        f"padding:8px 12px; border-radius:8px; text-align:center; margin-top:4px;'>"
                        f"Hasil Nomor Lot: <span style='font-size:20px; font-weight:bold; letter-spacing:1.5px;'>{in_lot}</span>"
                        f"</div>",
                        unsafe_allow_html=True,
                    )

                    # Opsi 1 Palet Gabungan 2 Lot (Pergantian Shift)
                    pc_prev = st.session_state.get("in_palet_campur")
                    ada_campur = st.checkbox(
                        "🔀 Ada 1 Palet Gabungan 2 Lot (Sisa Shift Sebelumnya + Shift Sekarang)",
                        value=bool(pc_prev),
                        key=f"chk_campur_{prefix_app}_{item_ke}",
                        help="Centang jika 1 palet pertama merupakan gabungan pecahan sisa shift sebelumnya dengan produksi shift ini.",
                    )
                    if ada_campur:
                        shift_prev_def, tgl_prev_def = _hitung_shift_sebelumnya(sel_shift, sel_tgl)
                        idx_m_prev = opsi_mesin.index(sel_mesin)
                        # Grup lama: dari data produksi shift itu (1 shift = 1 grup untuk semua mesin).
                        # Tidak disamakan dengan grup sekarang: saat pergantian shift grupnya hampir selalu berbeda.
                        grup_lama_db, sumber_grup_lama = tebak_grup_shift(shift_prev_def, tgl_prev_def)
                        idx_g_prev = opsi_grup.index(grup_lama_db) if grup_lama_db in opsi_grup else None
                        idx_s_prev = opsi_shift.index(shift_prev_def)
                        qty_lama_def = 1
                        qty_baru_def = max(1, kap_palet_satuan - 1) if kap_palet_satuan > 1 else 1

                        if isinstance(pc_prev, dict):
                            lot_l_saved = clean_str(pc_prev.get("lot_lama")).upper()
                            if len(lot_l_saved) == 9:
                                if lot_l_saved[0] in opsi_mesin:
                                    idx_m_prev = opsi_mesin.index(lot_l_saved[0])
                                if lot_l_saved[1] in opsi_grup:
                                    idx_g_prev = opsi_grup.index(lot_l_saved[1])
                                if lot_l_saved[2] in opsi_shift:
                                    idx_s_prev = opsi_shift.index(lot_l_saved[2])
                                try:
                                    tgl_prev_def = datetime.strptime(lot_l_saved[3:], "%d%m%y").date()
                                except Exception:
                                    pass
                            if int(pc_prev.get("qty_lama") or 0) > 0:
                                qty_lama_def = int(pc_prev["qty_lama"])
                            if int(pc_prev.get("qty_baru") or 0) > 0:
                                qty_baru_def = int(pc_prev["qty_baru"])

                        with st.container(border=True):
                            st.markdown("**🔀 Susun Komposisi 1 Palet Campur (Ditempatkan Paling Depan):**")
                            cp1, cp2, cp3, cp4 = st.columns([1, 1, 1, 1.8])
                            with cp1:
                                prev_m = st.selectbox("Mesin Lama", opsi_mesin, index=idx_m_prev, key=f"cm_m_{prefix_app}_{item_ke}_{in_lot}")
                            with cp2:
                                prev_g = st.selectbox(
                                    "Grup Lama", opsi_grup, index=idx_g_prev, placeholder="Pilih",
                                    key=f"cm_g_{prefix_app}_{item_ke}_{in_lot}",
                                )
                            with cp3:
                                prev_s = st.selectbox("Shift Lama", opsi_shift, index=idx_s_prev, key=f"cm_s_{prefix_app}_{item_ke}_{in_lot}")
                            with cp4:
                                prev_d = st.date_input(
                                    "Tanggal Lama",
                                    value=tgl_prev_def,
                                    format="DD/MM/YYYY",
                                    key=f"cm_d_{prefix_app}_{item_ke}_{in_lot}",
                                )
                            if grup_lama_db:
                                st.caption(
                                    f"Grup lama **{grup_lama_db}** dari "
                                    + ("data produksi" if sumber_grup_lama == "data" else "pola rotasi grup")
                                    + f" Shift {shift_prev_def} tanggal {tgl_prev_def.strftime('%d/%m/%Y')}. Cocokkan dengan label palet."
                                )
                            else:
                                st.caption("Belum ada data grup untuk shift itu. Pilih Grup Lama sesuai label palet.")
                            lot_lama_str = f"{prev_m}{prev_g or '?'}{prev_s}{prev_d.strftime('%d%m%y')}"

                            max_unit_campur = max(1, kap_palet_satuan - 1) if kap_palet_satuan > 1 else 999
                            cq1, cq2 = st.columns(2)
                            with cq1:
                                qty_campur_lama = st.number_input(
                                    f"Isi Lot Lama `{lot_lama_str}` ({satuan_otomatis})",
                                    min_value=1,
                                    max_value=max_unit_campur,
                                    step=1,
                                    value=min(qty_lama_def, max_unit_campur),
                                    key=f"cm_ql_{prefix_app}_{item_ke}",
                                )
                            with cq2:
                                default_qb = (
                                    max(1, kap_palet_satuan - int(qty_campur_lama))
                                    if kap_palet_satuan > 1
                                    else qty_baru_def
                                )
                                qty_campur_baru = st.number_input(
                                    f"Isi Lot Sekarang `{in_lot}` ({satuan_otomatis})",
                                    min_value=1,
                                    max_value=999,
                                    step=1,
                                    value=default_qb,
                                    key=f"cm_qb_{prefix_app}_{item_ke}_{qty_campur_lama}",
                                )

                            tot_isi_campur = int(qty_campur_lama) + int(qty_campur_baru)
                            lot_gab_str = f"{lot_lama_str} + {in_lot}"
                            tag_campur_str = format_tag_campur_2_lot(
                                lot_lama_str, int(qty_campur_lama), in_lot, int(qty_campur_baru)
                            )
                            ket_campur_str = (
                                f"Pecahan: {tot_isi_campur} {satuan_otomatis}"
                                if (kap_palet_satuan > 1 and tot_isi_campur < kap_palet_satuan)
                                else "Utuh"
                            )
                            std_info = f" (Standar 1 palet: {kap_palet_satuan} {satuan_otomatis})" if kap_palet_satuan > 1 else ""

                            if not prev_g:
                                campur_valid = False
                                st.error("⚠️ Pilih Grup Lama sesuai label palet.")
                            elif lot_lama_str == in_lot:
                                campur_valid = False
                                st.error("⚠️ Nomor Lot Lama dan Lot Sekarang identik! Jika lot sama, matikan opsi palet campur.")
                            else:
                                st.info(
                                    f"📦 **Palet Campur:** `{lot_gab_str}` — Total **{tot_isi_campur} {satuan_otomatis}** "
                                    f"({qty_campur_lama} + {qty_campur_baru}){std_info}"
                                )
                                palet_campur_obj = {
                                    "lot_lama": lot_lama_str,
                                    "lot_baru": in_lot,
                                    "qty_lama": int(qty_campur_lama),
                                    "qty_baru": int(qty_campur_baru),
                                    "lot_number": lot_gab_str,
                                    "keterangan": ket_campur_str,
                                    "catatan": tag_campur_str,
                                }

        with st.container(border=True):
            c_q1, c_q2 = st.columns(2)
            default_p_val = (
                st.session_state.get("in_qty_p")
                if st.session_state.get("in_qty_p") is not None
                else (0 if palet_campur_obj else 1)
            )
            lbl_p_input = (
                "Pallet Utuh MURNI (Lot Shift Sekarang)"
                if palet_campur_obj
                else "Berapa Pallet Utuh?"
            )
            lbl_c_input = (
                f"Pecahan Akhir Jadwal ({satuan_otomatis})"
                if palet_campur_obj
                else f"Qty Pecahan ({satuan_otomatis})"
            )
            with c_q1:
                in_qty_p = st.number_input(
                    lbl_p_input,
                    min_value=0,
                    value=int(default_p_val),
                    key=f"in_qty_p_{prefix_app}_{item_ke}",
                )
            with c_q2:
                in_qty_c = st.number_input(
                    lbl_c_input,
                    min_value=0,
                    value=int(st.session_state.get("in_qty_c") or 0),
                    key=f"in_qty_c_{prefix_app}_{item_ke}",
                )
            sisi_pilihan = st.radio(
                "🚪 Pintu Masuk Shuttle Racking:",
                options=opsi_sisi,
                index=idx_default_sisi,
                key=f"sisi_masuk_{prefix_app}_{item_ke}",
            )

        def _rakit_entry_item_sekarang():
            sisi_val = "DEPAN" if sisi_pilihan.startswith("DEPAN") else "BELAKANG"
            lot_final = in_lot.strip() if jenis_kode_aktif == "BONGKARAN" else in_lot.strip().upper()
            return {
                "kategori": st.session_state.get("kategori") or "",
                "gramasi": st.session_state.get("gramasi") or "",
                "item": st.session_state.item,
                "pilih_part": part_aktif_s5,
                "jenis_inbound": jenis_kode_aktif,
                "mode_fifo_retur": is_mode_retur_fifo,
                "in_lot": lot_final,
                "in_qty_p": int(in_qty_p),
                "in_qty_c": int(in_qty_c),
                "in_tipe_c": satuan_otomatis,
                "in_sisi_masuk": sisi_val,
                "palet_campur": palet_campur_obj,
                "in_rak_skip": [],
                "alokasi_terpilih": [],
            }

        st.write("")
        if len(in_cart) + 1 < max_items:
            c_act1, c_act2 = st.columns(2)
            with c_act1:
                if st.button("➕ SIMPAN & TAMBAH ITEM KE-2", width="stretch", key=f"btn_add_item2_{prefix_app}"):
                    if not in_lot.strip():
                        st.error("⚠️ Nomor Lot wajib diisi!")
                    elif not campur_valid:
                        st.error("⚠️ Perbaiki komposisi Lot pada Palet Campur!")
                    elif in_qty_p == 0 and in_qty_c == 0 and not palet_campur_obj:
                        st.error("⚠️ Masukkan minimal 1 kuantitas!")
                    else:
                        st.session_state.in_cart = in_cart + [_rakit_entry_item_sekarang()]
                        for k_rst in [
                            "item", "pilih_part", "in_lot", "in_palet_campur",
                            "in_qty_p", "in_qty_c", "in_tipe_c", "in_rak_skip", "alokasi_terpilih",
                        ]:
                            st.session_state[k_rst] = None
                        if not is_bongkaran_flow:
                            st.session_state.in_jenis_inbound = None
                        st.session_state.slide = 2
                        st.rerun()
            with c_act2:
                if st.button("🔍 HITUNG ALOKASI (1 ITEM)", type="primary", width="stretch", key=f"btn_calc_1_{prefix_app}"):
                    if not in_lot.strip():
                        st.error("⚠️ Nomor Lot wajib diisi!")
                    elif not campur_valid:
                        st.error("⚠️ Perbaiki komposisi Lot pada Palet Campur!")
                    elif in_qty_p == 0 and in_qty_c == 0 and not palet_campur_obj:
                        st.error("⚠️ Masukkan minimal 1 kuantitas!")
                    else:
                        entry_now = _rakit_entry_item_sekarang()
                        st.session_state.in_cart = [entry_now]
                        st.session_state.in_jenis_inbound = entry_now["jenis_inbound"]
                        st.session_state.in_lot = entry_now["in_lot"]
                        st.session_state.in_palet_campur = entry_now["palet_campur"]
                        st.session_state.in_qty_p = entry_now["in_qty_p"]
                        st.session_state.in_qty_c = entry_now["in_qty_c"]
                        st.session_state.in_tipe_c = entry_now["in_tipe_c"]
                        st.session_state.in_sisi_masuk = entry_now["in_sisi_masuk"]
                        st.session_state.in_rak_skip = []
                        get_all_racking_data.clear()  # rekomendasi dari data rak TERBARU
                        st.session_state.slide = 6
                        st.rerun()
        else:
            lbl_calc = f"🔍 HITUNG ALOKASI RAK ({len(in_cart) + 1} ITEM)" if len(in_cart) >= 1 else "🔍 HITUNG ALOKASI RAK OTOMATIS"
            if st.button(lbl_calc, type="primary", width="stretch", key=f"btn_calc_final_{prefix_app}"):
                if not in_lot.strip():
                    st.error("⚠️ Nomor Lot wajib diisi!")
                elif not campur_valid:
                    st.error("⚠️ Perbaiki komposisi Lot pada Palet Campur!")
                elif in_qty_p == 0 and in_qty_c == 0 and not palet_campur_obj:
                    st.error("⚠️ Masukkan minimal 1 kuantitas!")
                else:
                    entry_now = _rakit_entry_item_sekarang()
                    st.session_state.in_cart = in_cart + [entry_now]
                    st.session_state.in_jenis_inbound = entry_now["jenis_inbound"]
                    st.session_state.in_lot = entry_now["in_lot"]
                    st.session_state.in_palet_campur = entry_now["palet_campur"]
                    st.session_state.in_qty_p = entry_now["in_qty_p"]
                    st.session_state.in_qty_c = entry_now["in_qty_c"]
                    st.session_state.in_tipe_c = entry_now["in_tipe_c"]
                    st.session_state.in_sisi_masuk = entry_now["in_sisi_masuk"]
                    st.session_state.in_rak_skip = []
                    get_all_racking_data.clear()  # rekomendasi dari data rak TERBARU
                    st.session_state.slide = 6
                    st.rerun()

    # ==========================================================
    # SLIDE 6: REKOMENDASI LOKASI RAK (SIMULASI BERURUTAN 1..2 ITEM)
    # ==========================================================
    elif st.session_state.slide == 6:
        if not in_cart and st.session_state.get("item"):
            kode_fallback = "BONGKARAN" if is_bongkaran_flow else str(st.session_state.get("in_jenis_inbound") or "REGULER").strip().upper()
            in_cart = [
                {
                    "kategori": st.session_state.get("kategori") or "",
                    "gramasi": st.session_state.get("gramasi") or "",
                    "item": st.session_state.item,
                    "pilih_part": str(st.session_state.pilih_part).strip().upper(),
                    "jenis_inbound": kode_fallback,
                    "mode_fifo_retur": kode_fallback in {"RETUR_WIP", "OK_TREATMENT", "BONGKARAN"},
                    "in_lot": str(st.session_state.in_lot or "").strip(),
                    "in_qty_p": int(st.session_state.in_qty_p or 0),
                    "in_qty_c": int(st.session_state.in_qty_c or 0),
                    "in_tipe_c": st.session_state.in_tipe_c or "Dus",
                    "in_sisi_masuk": st.session_state.get("in_sisi_masuk", default_sisi_masuk),
                    "palet_campur": st.session_state.get("in_palet_campur"),
                    "in_rak_skip": st.session_state.get("in_rak_skip") or [],
                    "alokasi_terpilih": st.session_state.get("alokasi_terpilih") or [],
                }
            ]
            st.session_state.in_cart = in_cart

        if st.button("🔙 UBAH INPUT", key=f"btn_back_s6_{prefix_app}"):
            if in_cart:
                last_it = in_cart.pop()
                st.session_state.in_cart = in_cart
                st.session_state.kategori = last_it.get("kategori") or ""
                st.session_state.gramasi = last_it.get("gramasi") or ""
                st.session_state.item = last_it["item"]
                st.session_state.pilih_part = last_it["pilih_part"]
                st.session_state.in_jenis_inbound = last_it.get("jenis_inbound") or ("BONGKARAN" if is_bongkaran_flow else "REGULER")
                st.session_state.in_lot = last_it["in_lot"]
                st.session_state.in_palet_campur = last_it.get("palet_campur")
                st.session_state.in_qty_p = last_it["in_qty_p"]
                st.session_state.in_qty_c = last_it["in_qty_c"]
                st.session_state.in_tipe_c = last_it["in_tipe_c"]
                st.session_state.in_sisi_masuk = last_it["in_sisi_masuk"]
                st.session_state.in_rak_skip = []
            st.session_state.slide = 5
            st.rerun()

        st.markdown(f"### Rekomendasi Lokasi Rak ({len(in_cart)} Item)" if len(in_cart) > 1 else "### Rekomendasi Lokasi Rak")

        with st.spinner("📐 Mencari lorong rak terbaik..."):
            semua_data = get_all_racking_data() or []
            simulasi_data = [d.copy() for d in semua_data]
            semua_item_siap = True
            rencana_per_item = []

            cols_s6 = st.columns(len(in_cart), gap="medium") if len(in_cart) > 1 else None

            for idx_it, it_data in enumerate(in_cart):
                col_ctx = cols_s6[idx_it] if cols_s6 else st.container()
                with col_ctx:
                    sisi_masuk = it_data.get("in_sisi_masuk", default_sisi_masuk)
                    sisi_label = "Depan" if sisi_masuk == "DEPAN" else "Belakang"
                    sisi_color = "#3B82F6" if sisi_masuk == "DEPAN" else "#10B981"
                    part_aktif = str(it_data["pilih_part"]).strip().upper()
                    lot_aktif = str(it_data["in_lot"]).strip()
                    pc_it = it_data.get("palet_campur")
                    qty_p_in = int(it_data["in_qty_p"] or 0)
                    qty_c_in = int(it_data["in_qty_c"] or 0)
                    satuan_c = it_data["in_tipe_c"]
                    total_slot_butuh = (1 if pc_it else 0) + qty_p_in + (1 if qty_c_in > 0 else 0)
                    rak_skip_list = list(it_data.get("in_rak_skip") or [])
                    meta_it = _meta_jenis_inbound(it_data.get("jenis_inbound"), jenis_log)
                    is_retur_fifo = bool(it_data.get("mode_fifo_retur")) or meta_it["mode_fifo_retur"]

                    if len(in_cart) > 1:
                        sisi_kartu = "Kiri" if idx_it == 0 else "Kanan"
                        st.markdown(f"#### 📦 Item ke-{idx_it + 1} ({sisi_kartu})")

                    teks_pec_hdr = f" + {qty_c_in} {satuan_c}" if qty_c_in > 0 else ""
                    teks_camp_hdr = f" + 1 Palet Campur ({pc_it['lot_number']})" if pc_it else ""
                    badge_jenis_hdr = f"  |  {meta_it['badge_html']}" if meta_it["badge_html"] else ""
                    with st.container(border=True):
                        st.markdown(f"📦 {format_nama_warna_bold(it_data['item'])}")
                        st.markdown(
                            f"<div style='font-size:13px; opacity:0.9;'>Lot: <strong>{escape_html(lot_aktif)}</strong>  |  "
                            f"Total: <strong>{qty_p_in} Pallet{teks_pec_hdr}{teks_camp_hdr}</strong>  |  "
                            f"Masuk: <span style='color:{sisi_color}; font-weight:bold;'>{sisi_label.upper()}</span>"
                            f"{badge_jenis_hdr}</div>",
                            unsafe_allow_html=True,
                        )

                    rencana_alokasi = []

                    if it_data.get("_manual_override") and it_data.get("alokasi_terpilih"):
                        rencana_alokasi = it_data["alokasi_terpilih"]
                        for i_alok, al in enumerate(rencana_alokasi, 1):
                            loc_str = f"{al['Kolom']}-{al['Baris']}"
                            teks_pec = f" + {al['qty_c']} {satuan_c}" if al["qty_c"] > 0 else ""
                            teks_cmp = "1 Palet Campur + " if al.get("palet_campur") else ""
                            with st.container(border=True):
                                if len(in_cart) > 1:
                                    st.markdown(f"<div style='font-size:20px; font-weight:bold;'>{i_alok}. 📍 RAK {loc_str}</div>", unsafe_allow_html=True)
                                    st.markdown(f"➡️ **Isi dari {sisi_label} ± {teks_cmp}{al['qty_p']} Pallet{teks_pec}** *(Pilihan Manual)*")
                                    st.markdown('<div class="btn-compact">', unsafe_allow_html=True)
                                    if st.button("↩️ Otomatis", key=f"btn_reset_man_{prefix_app}_{idx_it}", width="stretch"):
                                        it_data.pop("_manual_override", None)
                                        it_data["alokasi_terpilih"] = []
                                        st.rerun()
                                    st.markdown("</div>", unsafe_allow_html=True)
                                else:
                                    c_info, c_rst_man = st.columns([3.3, 1.3])
                                    with c_info:
                                        st.markdown(f"<div style='font-size:20px; font-weight:bold;'>{i_alok}. 📍 RAK {loc_str}</div>", unsafe_allow_html=True)
                                        st.markdown(f"➡️ **Isi dari {sisi_label} ± {teks_cmp}{al['qty_p']} Pallet{teks_pec}** *(Pilihan Manual)*")
                                    with c_rst_man:
                                        st.markdown('<div class="btn-compact">', unsafe_allow_html=True)
                                        if st.button("↩️ Otomatis", key=f"btn_reset_man_{prefix_app}_{idx_it}", width="stretch"):
                                            it_data.pop("_manual_override", None)
                                            it_data["alokasi_terpilih"] = []
                                            st.rerun()
                                        st.markdown("</div>", unsafe_allow_html=True)
                    else:
                        df_kandidat = hitung_kandidat_rak_inbound(
                            simulasi_data,
                            it_data["item"],
                            part_aktif,
                            sisi_masuk=sisi_masuk,
                            target_lot=lot_aktif,
                            mode_fifo_retur=is_retur_fifo,
                            qty_butuh=total_slot_butuh,
                            mode_retur_wip=str(it_data.get("jenis_inbound") or "").upper() == "RETUR_WIP",
                            mode_bongkaran=meta_it["kode"] == "BONGKARAN",
                            lorong_ditutup=lorong_ditandai(),
                        )
                        in_is_sac = _ak.is_satuan_sak(part_aktif)
                        for loc_lw, alasan_lw in (df_kandidat.attrs.get("lanjutan_dilewati") or []):
                            st.info(
                                f"ℹ️ Rak **{loc_lw}** berisi shift sebelumnya item ini, tetapi tidak direkomendasikan: {alasan_lw}. "
                                f"Bila fisik masih muat, pakai *Rak Aktual Lain / Input Susulan*."
                            )

                        if df_kandidat.empty:
                            semua_item_siap = False
                            st.error(
                                "❌ Seluruh rak zona khusus JDO (E1–E4, F5–F16 & G17–G28) tercatat penuh di sistem! "
                                "Pilih lorong manual di bawah jika aktual lapangan masih muat."
                                if part_aktif in PART_KHUSUS_TOP_TIER
                                else "❌ Tidak ada rak kosong atau rak sejenis yang memenuhi aturan urutan FIFO dari sisi pintu ini! "
                                "Pilih lorong manual di bawah jika aktual lapangan masih muat."
                            )
                        else:
                            if in_is_sac:
                                st.caption("🛡️ *Rak Sak sisa ≤ 1 slot otomatis dilewati (toleransi panjang fisik).*")

                            if rak_skip_list:
                                df_kandidat = df_kandidat[~df_kandidat["Loc"].isin(rak_skip_list)].reset_index(drop=True)

                            # Pilihan rak operator (dropdown): ditukar posisinya dengan rak alternatif.
                            # Rak asal tidak hilang, hanya pindah ke posisi rak pengganti.
                            daftar_tukar = list(it_data.get("in_rak_tukar") or [])
                            if daftar_tukar and not df_kandidat.empty:
                                urutan_loc = list(df_kandidat["Loc"])
                                for loc_asal, loc_ganti in daftar_tukar:
                                    if loc_asal in urutan_loc and loc_ganti in urutan_loc:
                                        i_a, i_g = urutan_loc.index(loc_asal), urutan_loc.index(loc_ganti)
                                        urutan_loc[i_a], urutan_loc[i_g] = urutan_loc[i_g], urutan_loc[i_a]
                                df_kandidat = (
                                    df_kandidat.set_index("Loc").loc[urutan_loc].reset_index()
                                )
                            peta_sambung = (
                                {r["Loc"]: int(r.get("Sambung") or 0) for r in df_kandidat.to_dict("records")}
                                if not df_kandidat.empty else {}
                            )
                            sambung_ditukar = {
                                loc_ganti: loc_asal for loc_asal, loc_ganti in daftar_tukar
                                if peta_sambung.get(loc_asal) and loc_asal in peta_sambung and loc_ganti in peta_sambung
                            }

                            total_kapasitas_gudang = int(df_kandidat["SisaSlot"].sum()) if not df_kandidat.empty else 0
                            if total_kapasitas_gudang < total_slot_butuh:
                                semua_item_siap = False
                                zona_teks = "zona khusus JDO (E1–E4, F5–F16 & G17–G28)" if part_aktif in PART_KHUSUS_TOP_TIER else "gudang"
                                st.warning(
                                    f"⚠️ Total sisa kapasitas {zona_teks} ({total_kapasitas_gudang} palet) kurang dari kebutuhan ({total_slot_butuh} palet). "
                                    f"Pilih lorong manual di bawah jika aktual lapangan muat."
                                )
                            else:
                                has_campur_sisa = bool(pc_it)
                                sisa_utuh, sisa_pecahan = qty_p_in, qty_c_in
                                for _, row in df_kandidat.iterrows():
                                    if not has_campur_sisa and sisa_utuh == 0 and sisa_pecahan == 0:
                                        break
                                    kap = int(row["SisaSlot"])
                                    ambil_campur = 1 if (has_campur_sisa and kap >= 1) else 0
                                    if ambil_campur:
                                        has_campur_sisa = False
                                    kap_sisa = kap - ambil_campur

                                    ambil_p = min(sisa_utuh, kap_sisa)
                                    sisa_utuh -= ambil_p
                                    kap_sisa -= ambil_p

                                    ambil_c = (
                                        sisa_pecahan
                                        if (not has_campur_sisa and sisa_utuh == 0 and sisa_pecahan > 0 and kap_sisa >= 1)
                                        else 0
                                    )
                                    if ambil_c > 0:
                                        sisa_pecahan = 0

                                    if ambil_campur > 0 or ambil_p > 0 or ambil_c > 0:
                                        alok_item = {
                                            "Kolom": row["Kolom"],
                                            "Baris": int(row["Baris"]),
                                            "qty_p": ambil_p,
                                            "qty_c": ambil_c,
                                            "Status": row["Status"],
                                            "IsiEksisting": row["IsiEksisting"],
                                            "SisaSlot": int(row["SisaSlot"]),
                                        }
                                        if ambil_campur > 0 and pc_it:
                                            alok_item["palet_campur"] = pc_it.copy()
                                        rencana_alokasi.append(alok_item)

                                loc_terpakai = {f"{a['Kolom']}-{a['Baris']}" for a in rencana_alokasi}
                                loc_alternatif = [l for l in df_kandidat["Loc"] if l not in loc_terpakai][:3]
                                peta_kand_info = {r["Loc"]: r for r in df_kandidat.to_dict("records")}

                                def _render_ganti_rak(loc_now, i_alok_now):
                                    """Dropdown 'Ganti Rak': hanya rak rekomendasi (maks. 3 alternatif berikutnya)."""
                                    if loc_now in sambung_ditukar:
                                        st.error(
                                            f"⚠️ Rak {sambung_ditukar[loc_now]} adalah lorong SAMBUNG SHIFT SEBELUMNYA "
                                            f"(lot shift sebelumnya ada di sana). Sebaiknya jangan diganti."
                                        )
                                    if not loc_alternatif:
                                        return
                                    def _lbl(l):
                                        inf = peta_kand_info.get(l) or {}
                                        if l == loc_now:
                                            return f"📍 {l} (dipakai sekarang)"
                                        return f"🔁 {l} · sisa {int(inf.get('SisaSlot') or 0)} slot · {inf.get('IsiEksisting', '')}"
                                    pilih = st.selectbox(
                                        "🔁 Ganti Rak (rekomendasi lain)",
                                        options=[loc_now] + loc_alternatif,
                                        format_func=_lbl,
                                        key=f"ganti_{prefix_app}_{idx_it}_{i_alok_now}_{loc_now}",
                                    )
                                    if peta_sambung.get(loc_now) and pilih == loc_now:
                                        st.caption("🔗 Lorong sambung shift sebelumnya — diutamakan agar lot tidak tercecer.")
                                    if pilih != loc_now:
                                        it_data.setdefault("in_rak_tukar", []).append([loc_now, pilih])
                                        st.rerun()

                                for i_alok, al in enumerate(rencana_alokasi, 1):
                                    loc_str = f"{al['Kolom']}-{al['Baris']}"
                                    teks_pec = f" + {al['qty_c']} {satuan_c}" if al["qty_c"] > 0 else ""
                                    teks_cmp = "1 Palet Campur + " if al.get("palet_campur") else ""
                                    slot_dipakai = (1 if al.get("palet_campur") else 0) + al["qty_p"] + (1 if al["qty_c"] > 0 else 0)
                                    sisa_setelah = al["SisaSlot"] - slot_dipakai
                                    instruksi_baris = (
                                        f"Isi dari {sisi_label} sampai penuh ± {teks_cmp}{al['qty_p']} Pallet{teks_pec}"
                                        if sisa_setelah == 0
                                        else f"Isi dari {sisi_label} ± {teks_cmp}{al['qty_p']} Pallet{teks_pec}"
                                    )

                                    with st.container(border=True):
                                        if len(in_cart) > 1:
                                            st.markdown(f"<div style='font-size:20px; font-weight:bold;'>{i_alok}. 📍 RAK {loc_str}</div>", unsafe_allow_html=True)
                                            st.markdown(f"➡️ **{instruksi_baris}**")
                                            if al.get("palet_campur"):
                                                st.caption(f"🔀 Urutan depan: Palet Campur `{al['palet_campur']['lot_number']}`")
                                            st.caption(f"Kondisi rak: {al['IsiEksisting']}")
                                            _render_ganti_rak(loc_str, i_alok)
                                            st.markdown('<div class="btn-compact">', unsafe_allow_html=True)
                                            if st.button("🚫 Lewati Rak Ini", key=f"skip_{prefix_app}_{idx_it}_{loc_str}_{i_alok}", width="stretch"):
                                                it_data.setdefault("in_rak_skip", []).append(loc_str)
                                                st.rerun()
                                            st.markdown("</div>", unsafe_allow_html=True)
                                        else:
                                            c_info, c_skip = st.columns([3.3, 1.3])
                                            with c_info:
                                                st.markdown(f"<div style='font-size:20px; font-weight:bold;'>{i_alok}. 📍 RAK {loc_str}</div>", unsafe_allow_html=True)
                                                st.markdown(f"➡️ **{instruksi_baris}**")
                                                if al.get("palet_campur"):
                                                    st.caption(f"🔀 Urutan depan: Palet Campur `{al['palet_campur']['lot_number']}`")
                                                st.caption(f"Kondisi rak: {al['IsiEksisting']}")
                                                _render_ganti_rak(loc_str, i_alok)
                                            with c_skip:
                                                st.markdown('<div class="btn-compact">', unsafe_allow_html=True)
                                                if st.button("🚫 Lewati", key=f"skip_{prefix_app}_{idx_it}_{loc_str}_{i_alok}", width="stretch"):
                                                    it_data.setdefault("in_rak_skip", []).append(loc_str)
                                                    st.rerun()
                                                st.markdown("</div>", unsafe_allow_html=True)

                        daftar_tukar_aktif = list(it_data.get("in_rak_tukar") or [])
                        if rak_skip_list or daftar_tukar_aktif:
                            c_sk1, c_sk2 = st.columns([3.0, 1.6])
                            with c_sk1:
                                info_reset = []
                                if rak_skip_list:
                                    info_reset.append(f"🚫 Dilewati: **{', '.join(rak_skip_list)}**")
                                if daftar_tukar_aktif:
                                    info_reset.append("🔁 Diganti: " + ", ".join(f"**{a} → {b}**" for a, b in daftar_tukar_aktif))
                                st.caption("  \n".join(info_reset))
                            with c_sk2:
                                st.markdown('<div class="btn-compact">', unsafe_allow_html=True)
                                if st.button("↩️ Reset", key=f"reset_skip_{prefix_app}_{idx_it}", width="stretch"):
                                    it_data["in_rak_skip"] = []
                                    it_data["in_rak_tukar"] = []
                                    st.rerun()
                                st.markdown("</div>", unsafe_allow_html=True)

                        # Pilih lorong manual SELALU tersedia (sementara), terutama untuk input susulan:
                        # palet sudah ditaruh operator sehingga rak aktual sudah pasti -> tidak perlu Lewati berkali-kali.
                        if True:
                            judul_manual = (
                                "✋ Rak Aktual Lain / Input Susulan (Pilih Rak Sendiri)"
                                if rencana_alokasi
                                else "👻 Pilih Lorong Manual / Paksa Masuk"
                            )
                            with st.expander(f"{judul_manual}{' (Item ' + str(idx_it + 1) + ')' if len(in_cart) > 1 else ''}"):
                                st.caption(
                                    "Gunakan jika palet SUDAH ditaruh di rak tertentu (input susulan), atau lorong yang di sistem "
                                    "terlihat penuh tetapi fisik masih muat (1A–28G). Tercatat OVERRIDE di log & Telegram."
                                )
                                c_m1, c_m2 = st.columns(2)
                                with c_m1:
                                    # Dimulai kosong: dulu otomatis 1, sehingga 25B tersimpan sebagai 1B bila lupa diganti
                                    man_baris = st.selectbox(
                                        "Baris (1–28)", options=BARIS_RAK_UTAMA, index=None, placeholder="Pilih baris",
                                        key=f"man_b_{prefix_app}_{idx_it}",
                                    )
                                if man_baris is not None:
                                    with c_m2:
                                        kol_valid = [
                                            k for k in get_kolom_valid_baris(int(man_baris))
                                            if is_rak_valid_untuk_produk(k, int(man_baris), part_aktif)
                                        ]
                                        man_kolom = st.selectbox("Kolom", options=kol_valid, key=f"man_k_{prefix_app}_{idx_it}_{man_baris}")

                                    # Isi lorong saat ini (untuk peringatan & catatan OVERRIDE)
                                    isi_lorong_man = sorted(
                                        [d for d in simulasi_data
                                         if clean_str(d.get("Kolom")).upper() == man_kolom
                                         and int(float(d.get("Baris", 0) or 0)) == int(man_baris)
                                         and clean_str(d.get("Part Number"))],
                                        key=lambda d: float(d.get("Pallet Ke", 0) or 0),
                                    )
                                    jenis_man = {}
                                    for d_m in isi_lorong_man:
                                        kel_m = _ak.kode_keluarga(d_m.get("Part Number"))
                                        jenis_man.setdefault(kel_m, clean_str(d_m.get("Nama Produk")) or kel_m)
                                    kel_target_man = _ak.kode_keluarga(part_aktif)
                                    jenis_lain_man = {k: v for k, v in jenis_man.items() if k != kel_target_man}
                                    if isi_lorong_man:
                                        p_ujung_man = isi_lorong_man[0] if sisi_masuk == "DEPAN" else isi_lorong_man[-1]
                                        ujung_beda = _ak.kode_keluarga(p_ujung_man.get("Part Number")) != kel_target_man
                                    else:
                                        ujung_beda = False
                                    info_lorong_man = (
                                        f"{len(isi_lorong_man)} palet, {len(jenis_man)} jenis item"
                                        + (f" ({', '.join(list(jenis_lain_man.values())[:3])} dll)" if jenis_lain_man else "")
                                    ) if isi_lorong_man else "kosong"
                                    st.caption(f"📦 Isi Rak {man_kolom}-{man_baris} saat ini: {info_lorong_man}")
                                    tanda_man = lorong_ditandai().get(f"{man_kolom}-{man_baris}")
                                    if tanda_man:
                                        st.warning(f"📌 Rak ini ditandai terisi, belum diinput: {tanda_man['barang']} ± {tanda_man['palet']} palet.")
                                    perlu_override = len(jenis_lain_man) >= 2 or (len(jenis_lain_man) >= 1 and ujung_beda)
                                    if perlu_override:
                                        st.warning(
                                            "⚠️ Rak ini di luar aturan rekomendasi (sudah berisi item lain / ujung pintu bukan item sejenis). "
                                            "Transaksi akan ditandai **OVERRIDE** di log & Telegram."
                                        )
                                    yakin_man = st.checkbox(
                                        "Saya paham ini di luar rekomendasi sistem",
                                        key=f"chk_man_{prefix_app}_{idx_it}_{man_kolom}_{man_baris}",
                                    )
                                    if st.button(f"➡️ PAKAI RAK {man_kolom}-{man_baris}", width="stretch",
                                                 disabled=not yakin_man, key=f"btn_man_{prefix_app}_{idx_it}"):
                                        man_entry = {
                                            "Kolom": man_kolom,
                                            "Baris": int(man_baris),
                                            "qty_p": qty_p_in,
                                            "qty_c": qty_c_in,
                                            "Status": "👻 Manual / Palet Bayangan",
                                            "override": True,
                                            "info_lorong": info_lorong_man,
                                        }
                                        if pc_it:
                                            man_entry["palet_campur"] = pc_it.copy()
                                        it_data["alokasi_terpilih"] = [man_entry]
                                        it_data["_manual_override"] = True
                                        if len(in_cart) == 1:
                                            it_data.pop("_manual_override", None)
                                            st.session_state.alokasi_terpilih = it_data["alokasi_terpilih"]
                                            st.session_state.slide = 7
                                        st.rerun()

                rencana_per_item.append(rencana_alokasi)

                # Simulasi slot item ini ke memori sebelum menghitung rekomendasi item berikutnya
                for al_sim in rencana_alokasi:
                    plt_ke_sim = 0.0 if sisi_masuk == "DEPAN" else 999.0
                    if al_sim.get("palet_campur"):
                        simulasi_data.append(
                            {
                                "Kolom": al_sim["Kolom"],
                                "Baris": float(al_sim["Baris"]),
                                "Pallet Ke": plt_ke_sim,
                                "Nama Produk": it_data["item"],
                                "Part Number": part_aktif,
                                "Lot Number": al_sim["palet_campur"]["lot_number"],
                                "Keterangan": al_sim["palet_campur"].get("keterangan", "Utuh"),
                            }
                        )
                    jml_sim = int(al_sim["qty_p"]) + (1 if int(al_sim["qty_c"]) > 0 else 0)
                    for _ in range(jml_sim):
                        simulasi_data.append(
                            {
                                "Kolom": al_sim["Kolom"],
                                "Baris": float(al_sim["Baris"]),
                                "Pallet Ke": plt_ke_sim,
                                "Nama Produk": it_data["item"],
                                "Part Number": part_aktif,
                                "Lot Number": lot_aktif,
                                "Keterangan": "Utuh",
                            }
                        )

            if semua_item_siap and all(len(r) > 0 for r in rencana_per_item):
                for idx_it, r_alok in enumerate(rencana_per_item):
                    in_cart[idx_it]["alokasi_terpilih"] = r_alok
                st.session_state.alokasi_terpilih = rencana_per_item[0]

                draft_sig = "S6|" + "|".join(
                    f"{it.get('jenis_inbound', 'REGULER')}:{it['item']}:{it['in_lot']}:{it['in_qty_p']}:{it['in_qty_c']}:{bool(it.get('palet_campur'))}:"
                    + ",".join(f"{x['Kolom']}-{x['Baris']}:{x['qty_p']}:{x['qty_c']}:{bool(x.get('palet_campur'))}" for x in (it.get("alokasi_terpilih") or []))
                    for it in in_cart
                )
                if st.session_state.get("_last_draft_sig") != draft_sig:
                    simpan_draft_inbound(
                        prefix_app,
                        st.session_state.operator,
                        _bangun_payload_draft_inbound(in_cart, last_slide=6),
                    )
                    st.session_state["_last_draft_sig"] = draft_sig

                st.info("💾 **Draft tersimpan otomatis.** Layar HP/tablet aman dimatikan selama proses muat ke rak.")
                st.write("")
                st.caption("Tekan setelah palet BENAR-BENAR masuk ke rak persis sesuai daftar di atas.")
                if st.button("💾 SIMPAN SESUAI REKOMENDASI", type="primary", width="stretch", key=f"btn_simpan_rek_{prefix_app}"):
                    for it_clean in in_cart:
                        it_clean.pop("_manual_override", None)
                    st.session_state["_inb_auto_simpan"] = True  # layar 7 langsung menyimpan dengan angka rencana
                    st.session_state.slide = 7
                    st.rerun()
                if st.button("✏️ ADA PERUBAHAN (Ubah Jumlah / Rak Aktual)", width="stretch", key=f"btn_to_s7_{prefix_app}"):
                    for it_clean in in_cart:
                        it_clean.pop("_manual_override", None)
                    st.session_state.pop("_inb_auto_simpan", None)
                    st.session_state.slide = 7
                    st.rerun()

    # ==========================================================
    # SLIDE 7: KONFIRMASI AKTUAL & SIMPAN KE SUPABASE (1..2 ITEM)
    # ==========================================================
    elif st.session_state.slide == 7:
        # Dipicu tombol "SIMPAN SESUAI REKOMENDASI": dipakai sekali, lalu hilang
        auto_simpan_rek = bool(st.session_state.pop("_inb_auto_simpan", False))
        if st.button("🔙 BATAL (UBAH ALOKASI)", key=f"btn_back_s7_{prefix_app}"):
            st.session_state.slide = 6
            st.rerun()

        if not in_cart and st.session_state.get("item"):
            kode_fallback = "BONGKARAN" if is_bongkaran_flow else str(st.session_state.get("in_jenis_inbound") or "REGULER").strip().upper()
            in_cart = [
                {
                    "kategori": st.session_state.get("kategori") or "",
                    "gramasi": st.session_state.get("gramasi") or "",
                    "item": st.session_state.item,
                    "pilih_part": str(st.session_state.pilih_part).strip().upper(),
                    "jenis_inbound": kode_fallback,
                    "mode_fifo_retur": kode_fallback in {"RETUR_WIP", "OK_TREATMENT", "BONGKARAN"},
                    "in_lot": str(st.session_state.in_lot or "").strip(),
                    "in_qty_p": int(st.session_state.in_qty_p or 0),
                    "in_qty_c": int(st.session_state.in_qty_c or 0),
                    "in_tipe_c": st.session_state.in_tipe_c or "Dus",
                    "in_sisi_masuk": st.session_state.get("in_sisi_masuk", default_sisi_masuk),
                    "palet_campur": st.session_state.get("in_palet_campur"),
                    "in_rak_skip": st.session_state.get("in_rak_skip") or [],
                    "alokasi_terpilih": st.session_state.get("alokasi_terpilih") or [],
                }
            ]
            st.session_state.in_cart = in_cart

        st.markdown(f"### Konfirmasi Aktual {judul_inbound}" + (f" ({len(in_cart)} Item)" if len(in_cart) > 1 else ""))
        semua_data_cek = get_all_racking_data() or []
        semua_item_valid = True
        slot_rencana_per_baris = {}

        cols_s7 = st.columns(len(in_cart), gap="medium") if len(in_cart) > 1 else None

        for idx_it, it_data in enumerate(in_cart):
            col_ctx7 = cols_s7[idx_it] if cols_s7 else st.container()
            with col_ctx7:
                alokasi = it_data.get("alokasi_terpilih") or []
                sisi_masuk = it_data.get("in_sisi_masuk", default_sisi_masuk)
                sisi_str = "DEPAN (Push-Back)" if sisi_masuk == "DEPAN" else "BELAKANG (Normal)"
                target_p_awal = int(it_data["in_qty_p"] or 0)
                target_c_awal = int(it_data["in_qty_c"] or 0)
                pc_it = it_data.get("palet_campur")
                satuan_c = it_data["in_tipe_c"]
                part_aktif = str(it_data["pilih_part"]).strip().upper()
                in_is_sac = _ak.is_satuan_sak(part_aktif)
                lot_aktif = str(it_data["in_lot"] or "").strip()
                meta_it = _meta_jenis_inbound(it_data.get("jenis_inbound"), jenis_log)
                is_retur_fifo = bool(it_data.get("mode_fifo_retur")) or meta_it["mode_fifo_retur"]

                if len(in_cart) > 1:
                    sisi_kartu = "Kiri" if idx_it == 0 else "Kanan"
                    st.markdown(f"#### 📦 Item ke-{idx_it + 1} ({sisi_kartu}):")

                badge_jenis_s7 = f"  |  {meta_it['label']}" if meta_it["kode"] != "REGULER" else ""
                with st.container(border=True):
                    st.markdown(format_nama_warna_bold(it_data["item"]))
                    st.markdown(f"**Lot:** `{lot_aktif}`  |  **Pintu:** {sisi_str}{badge_jenis_s7}")
                    teks_pec_target = f", {target_c_awal} {satuan_c}" if target_c_awal > 0 else ""
                    teks_camp_target = f" + 1 Palet Campur (`{pc_it['lot_number']}`)" if pc_it else ""
                    st.caption(
                        f"Rencana Awal: {target_p_awal} Pallet Utuh{teks_pec_target}{teks_camp_target} "
                        f"*(Ubah angka di bawah jika aktual lapangan berbeda)*"
                    )

                alokasi_aktual = []
                indeks_hapus = None

                for idx_a, al in enumerate(alokasi):
                    b_int = int(al["Baris"])
                    k_str = str(al["Kolom"]).strip().upper()
                    max_sac, max_dus = _kapasitas_baris(b_int)
                    max_fisik_baris = max_sac if in_is_sac else max_dus
                    eksisting_baris = sum(
                        1 for d in semua_data_cek
                        if str(d.get("Kolom", "")).strip().upper() == k_str
                        and int(float(d.get("Baris", 0) or 0)) == b_int
                    ) + slot_rencana_per_baris.get((k_str, b_int), 0)

                    with st.container(border=True):
                        c_hdr1, c_hdr2 = st.columns([3.5, 1.2])
                        with c_hdr1:
                            st.markdown(f"📍 **Rak {k_str}-{b_int}**  |  <span style='font-size:12px;'>{al['Status']}</span>", unsafe_allow_html=True)
                        with c_hdr2:
                            if len(alokasi) > 1:
                                st.markdown('<div class="btn-compact">', unsafe_allow_html=True)
                                if st.button("🗑️ Hapus", key=f"del_alok_{prefix_app}_{idx_it}_{idx_a}", width="stretch"):
                                    indeks_hapus = idx_a
                                st.markdown("</div>", unsafe_allow_html=True)

                        pc_alok = al.get("palet_campur")
                        pc_aktif_alok = None
                        if pc_alok:
                            ikut_campur = st.checkbox(
                                f"🔀 1 Palet Campur ({pc_alok['lot_number']} — {pc_alok['qty_lama']}+{pc_alok['qty_baru']} {satuan_c})",
                                value=True,
                                key=f"akt_cmp_{prefix_app}_{idx_it}_{k_str}_{b_int}_{idx_a}",
                            )
                            if ikut_campur:
                                pc_aktif_alok = pc_alok

                        c_in1, c_in2 = st.columns(2)
                        with c_in1:
                            val_p = st.number_input(
                                "Pallet Utuh Murni" if pc_alok else "Pallet Utuh Aktual",
                                min_value=0,
                                max_value=99,
                                step=1,
                                value=int(al["qty_p"]),
                                key=f"akt_p_{prefix_app}_{idx_it}_{k_str}_{b_int}_{idx_a}",
                            )
                        with c_in2:
                            val_c = st.number_input(
                                f"Pecahan Aktual ({satuan_c})",
                                min_value=0,
                                step=1,
                                value=int(al["qty_c"]),
                                key=f"akt_c_{prefix_app}_{idx_it}_{k_str}_{b_int}_{idx_a}",
                            )

                        tambahan_slot = (1 if pc_aktif_alok else 0) + val_p + (1 if val_c > 0 else 0)
                        slot_rencana_per_baris[(k_str, b_int)] = slot_rencana_per_baris.get((k_str, b_int), 0) + tambahan_slot
                        total_akhir_baris = eksisting_baris + tambahan_slot
                        if total_akhir_baris > max_fisik_baris:
                            jml_ov = total_akhir_baris - max_fisik_baris
                            st.caption(
                                f"👻 *Total isi rak menjadi **{total_akhir_baris}/{max_fisik_baris} palet** — "
                                f"**{jml_ov} palet** akan ditandai `[BAYANGAN - OVERCAPACITY]` untuk audit Outbound.*"
                            )

                        alok_upd = {
                            "Kolom": k_str,
                            "Baris": b_int,
                            "qty_p": val_p,
                            "qty_c": val_c,
                            "Status": al["Status"],
                        }
                        if al.get("override"):
                            alok_upd["override"] = True
                            alok_upd["info_lorong"] = al.get("info_lorong", "")
                        if pc_aktif_alok:
                            alok_upd["palet_campur"] = pc_aktif_alok
                        alokasi_aktual.append(alok_upd)

                if indeks_hapus is not None:
                    alokasi.pop(indeks_hapus)
                    it_data["alokasi_terpilih"] = alokasi
                    st.rerun()

                it_data["alokasi_terpilih"] = alokasi_aktual

                total_p_aktual = sum(x["qty_p"] for x in alokasi_aktual)
                total_c_aktual = sum(x["qty_c"] for x in alokasi_aktual)
                sisa_p_belum = target_p_awal - total_p_aktual
                sisa_c_belum = target_c_awal - total_c_aktual

                if sisa_p_belum > 0 or sisa_c_belum > 0:
                    st.warning(
                        f"⚠️ **Sisa {it_data['item']} belum ditempatkan:** **{max(0, sisa_p_belum)} Pallet**"
                        + (f", **{max(0, sisa_c_belum)} {satuan_c}**" if sisa_c_belum > 0 else "")
                    )
                    df_kandidat_sisa = hitung_kandidat_rak_inbound(
                        semua_data_cek,
                        it_data["item"],
                        part_aktif,
                        sisi_masuk=sisi_masuk,
                        target_lot=lot_aktif,
                        mode_fifo_retur=is_retur_fifo,
                        qty_butuh=max(0, sisa_p_belum) + (1 if sisa_c_belum > 0 else 0),
                        mode_retur_wip=str(it_data.get("jenis_inbound") or "").upper() == "RETUR_WIP",
                        mode_bongkaran=meta_it["kode"] == "BONGKARAN",
                        lorong_ditutup=lorong_ditandai(),
                    )
                    rak_sudah_dipakai = {f"{x['Kolom']}-{x['Baris']}" for x in alokasi_aktual}

                    opsi_label, opsi_meta = [], []
                    if not df_kandidat_sisa.empty:
                        df_opsi_tambah = df_kandidat_sisa[~df_kandidat_sisa["Loc"].isin(rak_sudah_dipakai)].reset_index(drop=True)
                        for _, r in df_opsi_tambah.head(15).iterrows():
                            opsi_label.append(f"{r['Loc']} | {r['Status']} (Sisa {r['SisaSlot']} slot)")
                            opsi_meta.append((r["Kolom"], int(r["Baris"]), r["Status"]))

                    if not opsi_label:
                        for b_opt in BARIS_RAK_UTAMA:
                            for k_opt in get_kolom_valid_baris(b_opt):
                                loc_opt = f"{k_opt}-{b_opt}"
                                if loc_opt in rak_sudah_dipakai or not is_rak_valid_untuk_produk(k_opt, b_opt, part_aktif):
                                    continue
                                opsi_label.append(f"{loc_opt} | 👻 Palet Bayangan (Lorong Terisi Penuh di DB)")
                                opsi_meta.append((k_opt, b_opt, "👻 Palet Bayangan"))

                    # Pilihan terakhir: rak lain yang dipilih manual (palet terlanjur di rak di luar rekomendasi)
                    LBL_RAK_MANUAL = "✍️ Rak lain (pilih manual)"
                    opsi_label.append(LBL_RAK_MANUAL)
                    opsi_meta.append(None)

                    if opsi_label:
                        c_add1, c_add2 = st.columns([2.6, 1.4])
                        with c_add1:
                            pilih_rak_tambahan = st.selectbox(
                                "Pilih Rak Berikutnya:",
                                options=opsi_label,
                                label_visibility="collapsed",
                                key=f"sel_add_rak_{prefix_app}_{idx_it}_{len(alokasi_aktual)}",
                            )
                        if pilih_rak_tambahan == LBL_RAK_MANUAL:
                            with st.container(border=True):
                                st.caption("Untuk palet yang sudah ditaruh di rak selain rekomendasi. Tercatat **OVERRIDE** di log & Telegram.")
                                c_mb, c_mk = st.columns(2)
                                with c_mb:
                                    tb_baris = st.selectbox(
                                        "Baris (1–28)", options=BARIS_RAK_UTAMA, index=None, placeholder="Pilih baris",
                                        key=f"tb_man_b_{prefix_app}_{idx_it}_{len(alokasi_aktual)}",
                                    )
                                if tb_baris is not None:
                                    with c_mk:
                                        tb_kol_valid = [
                                            k for k in get_kolom_valid_baris(int(tb_baris))
                                            if is_rak_valid_untuk_produk(k, int(tb_baris), part_aktif)
                                            and f"{k}-{int(tb_baris)}" not in rak_sudah_dipakai
                                        ]
                                        tb_kolom = st.selectbox(
                                            "Kolom", options=tb_kol_valid or ["-"],
                                            key=f"tb_man_k_{prefix_app}_{idx_it}_{len(alokasi_aktual)}_{tb_baris}",
                                        )
                                    if tb_kolom == "-":
                                        st.warning("Tidak ada kolom yang bisa dipakai di baris ini (sudah dipakai di daftar atas / tidak sesuai produk).")
                                    else:
                                        isi_tb = sorted(
                                            [d for d in semua_data_cek
                                             if clean_str(d.get("Kolom")).upper() == tb_kolom
                                             and int(float(d.get("Baris", 0) or 0)) == int(tb_baris)
                                             and clean_str(d.get("Part Number"))],
                                            key=lambda d: float(d.get("Pallet Ke", 0) or 0),
                                        )
                                        jenis_tb = {}
                                        for d_t in isi_tb:
                                            kel_t = _ak.kode_keluarga(d_t.get("Part Number"))
                                            jenis_tb.setdefault(kel_t, clean_str(d_t.get("Nama Produk")) or kel_t)
                                        jenis_lain_tb = {k: v for k, v in jenis_tb.items() if k != _ak.kode_keluarga(part_aktif)}
                                        info_lorong_tb = (
                                            f"{len(isi_tb)} palet, {len(jenis_tb)} jenis item"
                                            + (f" ({', '.join(list(jenis_lain_tb.values())[:3])} dll)" if jenis_lain_tb else "")
                                        ) if isi_tb else "kosong"
                                        st.caption(f"📦 Isi Rak {tb_kolom}-{tb_baris} saat ini: {info_lorong_tb}")
                                        yakin_tb = st.checkbox(
                                            "Saya paham ini di luar rekomendasi sistem",
                                            key=f"tb_man_chk_{prefix_app}_{idx_it}_{tb_kolom}_{tb_baris}",
                                        )
                                        if st.button(
                                            f"➕ Tambah Rak {tb_kolom}-{tb_baris}", width="stretch", disabled=not yakin_tb,
                                            key=f"tb_man_btn_{prefix_app}_{idx_it}_{len(alokasi_aktual)}",
                                        ):
                                            alokasi_aktual.append(
                                                {
                                                    "Kolom": tb_kolom,
                                                    "Baris": int(tb_baris),
                                                    "qty_p": max(0, sisa_p_belum),
                                                    "qty_c": max(0, sisa_c_belum),
                                                    "Status": "✍️ Manual (Rak Aktual Lain)",
                                                    "override": True,
                                                    "info_lorong": info_lorong_tb,
                                                }
                                            )
                                            it_data["alokasi_terpilih"] = alokasi_aktual
                                            st.rerun()
                        with c_add2:
                            st.markdown('<div class="btn-compact">', unsafe_allow_html=True)
                            if pilih_rak_tambahan != LBL_RAK_MANUAL and st.button(
                                "➕ Tambah Rak", width="stretch", key=f"btn_add_rak_{prefix_app}_{idx_it}"
                            ):
                                k_t, b_t, st_t = opsi_meta[opsi_label.index(pilih_rak_tambahan)]
                                alokasi_aktual.append(
                                    {
                                        "Kolom": k_t,
                                        "Baris": b_t,
                                        "qty_p": max(0, sisa_p_belum),
                                        "qty_c": max(0, sisa_c_belum),
                                        "Status": st_t,
                                    }
                                )
                                it_data["alokasi_terpilih"] = alokasi_aktual
                                st.rerun()
                            st.markdown("</div>", unsafe_allow_html=True)
                elif sisa_p_belum < 0 or sisa_c_belum < 0:
                    st.info(
                        f"ℹ️ **Aktual {it_data['item']} lebih besar dari rencana awal:** Total terinput **{total_p_aktual} Pallet**"
                        + (f", **{total_c_aktual} {satuan_c}**" if total_c_aktual > 0 else "")
                        + ". Pastikan angka fisik sudah sesuai sebelum menyimpan."
                    )

                if not any(x["qty_p"] > 0 or x["qty_c"] > 0 or x.get("palet_campur") for x in alokasi_aktual):
                    semua_item_valid = False

        draft_sig_s7 = "S7|" + "|".join(
            f"{it.get('jenis_inbound', 'REGULER')}:{it['item']}:{it['in_lot']}:"
            + ",".join(f"{x['Kolom']}-{x['Baris']}:{x['qty_p']}:{x['qty_c']}:{bool(x.get('palet_campur'))}" for x in (it.get("alokasi_terpilih") or []))
            for it in in_cart
        )
        if not auto_simpan_rek and st.session_state.get("_last_draft_sig") != draft_sig_s7:  # simpan langsung: draft langkah 6 sudah ada
            simpan_draft_inbound(
                prefix_app,
                st.session_state.operator,
                _bangun_payload_draft_inbound(in_cart, last_slide=7),
            )
            st.session_state["_last_draft_sig"] = draft_sig_s7

        st.write("")
        catatan_operator = st.text_input("📝 CATATAN (Opsional)", placeholder="Cth: Aktual muat sesuai rekomendasi")
        st.write("")

        if not semua_item_valid:
            if auto_simpan_rek:
                st.warning("Simpan otomatis dibatalkan: periksa kuantitas di bawah, lalu simpan manual.")
            st.error("⚠️ Pastikan setiap item memiliki minimal 1 kuantitas aktual pada rak tujuan.")
        else:
            # PENGAMAN DOBEL SIMPAN
            # 1) Sesi: transaksi identik yang baru dikirim (< 90 detik). Ketukan kedua di Streamlit bisa MEMOTONG
            #    proses simpan pertama (stok & log sudah masuk, tapi form belum dikosongkan).
            # 2) Database: simpanan operator ini dengan isi SAMA dalam 15 menit terakhir. Tetap berlaku setelah
            #    refresh / pindah HP. Operator tidak diminta menebak apakah transaksi sudah masuk.
            kunci_simpan = st.session_state.get("_inb_kunci_simpan") or {}
            baru_dikirim = (
                kunci_simpan.get("sig") == draft_sig_s7
                and (time.time() - float(kunci_simpan.get("waktu", 0))) < 90
            )
            serupa = cari_inbound_serupa(st.session_state.operator, in_cart)
            konfirmasi_beda = False
            ada_di_rak = False
            if serupa:
                with st.container(border=True):
                    st.success(
                        f"✅ **Transaksi ini SUDAH TERSIMPAN** pukul **{serupa['waktu']}** di **{serupa['lokasi']}** "
                        f"({serupa['palet']} palet). Tidak perlu dikirim lagi."
                    )
                    if st.button("✔️ SELESAI, KEMBALI KE AWAL", type="primary", width="stretch",
                                 key=f"btn_selesai_serupa_{prefix_app}"):
                        _selesaikan_form_inbound(prefix_app, reset_keys)
                        st.rerun()
                    konfirmasi_beda = st.checkbox(
                        "Ini palet BERBEDA (produksi baru, bukan input ulang)",
                        key=f"chk_palet_beda_{prefix_app}_{serupa['waktu']}",
                    )
                if not konfirmasi_beda:
                    auto_simpan_rek = False
            elif baru_dikirim:
                st.warning(
                    "⏳ Transaksi yang sama baru saja dikirim. Tunggu pesan BERHASIL atau cek Log sebelum mengirim ulang, "
                    "agar palet tidak tercatat DOBEL."
                )
                if st.button("Saya sudah cek, transaksi BELUM masuk → izinkan kirim ulang",
                             key=f"btn_buka_kunci_inb_{prefix_app}"):
                    st.session_state["_inb_kunci_simpan"] = None
                    st.rerun()
            if not serupa and not baru_dikirim:
                # Pengaman isi rak: tetap bekerja walaupun log simpanan sebelumnya tidak ada
                cek_rak = st.session_state.get("_inb_cek_rak") or {}
                if cek_rak.get("sig") != draft_sig_s7 or (time.time() - float(cek_rak.get("waktu", 0))) > 30:
                    try:
                        cek_rak = {"sig": draft_sig_s7, "waktu": time.time(), "ada": lot_sudah_di_lorong(in_cart)}
                    except Exception:
                        cek_rak = {"sig": draft_sig_s7, "waktu": 0, "ada": []}
                    st.session_state["_inb_cek_rak"] = cek_rak
                if cek_rak["ada"]:
                    st.warning("⚠️ " + "  \n".join(cek_rak["ada"]) + ".  \nCek dulu, mungkin **sudah pernah diinput**.")
                    ada_di_rak = not st.checkbox("Ini palet BERBEDA (tambahan)", key=f"chk_rak_beda_{prefix_app}_{draft_sig_s7}")
            terkunci = (bool(serupa) and not konfirmasi_beda) or (baru_dikirim and not serupa) or ada_di_rak
            if terkunci and auto_simpan_rek:
                auto_simpan_rek = False  # transaksi identik baru saja dikirim -> jangan simpan otomatis lagi
            if konfirmasi_beda and serupa:
                catatan_operator = (
                    f"{catatan_operator.strip()} | " if catatan_operator.strip() else ""
                ) + f"Dikonfirmasi palet BERBEDA dari input {serupa['waktu']}"
            tekan_simpan = st.button("📥 MASUKKAN KE DATABASE SEKARANG", type="primary", width="stretch",
                                     key=f"btn_exec_inb_{prefix_app}", disabled=terkunci)
            if (tekan_simpan or auto_simpan_rek) and not terkunci:
                st.session_state["_inb_kunci_simpan"] = {"sig": draft_sig_s7, "waktu": time.time()}
                with st.spinner("Memasukkan data aktual ke rak..."):
                    qc_map = get_qc_approval_map()
                    shift_op = get_shift_aktif_sekarang()
                    batch_payload = []
                    kolom_unik_set = set()

                    for it_data in in_cart:
                        lot_aktif = str(it_data["in_lot"] or "").strip()
                        part_aktif = str(it_data["pilih_part"]).strip().upper()
                        qc_info_lot = get_status_qc_lot(qc_map, part_aktif, lot_aktif)
                        label_qc_awal = (
                            f"{qc_info_lot['status']} ({qc_info_lot.get('qc_by', '-')})"
                            if qc_info_lot.get("status") in {"APPROVED", "SKIPPED"}
                            else ""
                        )
                        alok_valid = []
                        for x in (it_data.get("alokasi_terpilih") or []):
                            if x["qty_p"] > 0 or x["qty_c"] > 0 or x.get("palet_campur"):
                                x_copy = x.copy()
                                if x_copy.get("palet_campur"):
                                    pc_c = x_copy["palet_campur"].copy()
                                    qc_info_camp = get_status_qc_lot(qc_map, part_aktif, pc_c["lot_number"])
                                    pc_c["approval_qc"] = (
                                        f"{qc_info_camp['status']} ({qc_info_camp.get('qc_by', '-')})"
                                        if qc_info_camp.get("status") in {"APPROVED", "SKIPPED"}
                                        else ""
                                    )
                                    x_copy["palet_campur"] = pc_c
                                alok_valid.append(x_copy)
                                kolom_unik_set.add(x_copy["Kolom"])

                        batch_payload.append(
                            {
                                "alokasi_list": alok_valid,
                                "lot_pilih": lot_aktif,
                                "part_num": part_aktif,
                                "item_name": it_data["item"],
                                "tipe_pecahan": it_data["in_tipe_c"],
                                "catatan": catatan_operator,
                                "sisi_masuk": it_data.get("in_sisi_masuk", default_sisi_masuk),
                                "approval_qc": label_qc_awal,
                                "retur_wip": str(it_data.get("jenis_inbound") or "").upper() == "RETUR_WIP",
                            }
                        )

                    doc_refs_dict = {kol: db.collection(NAMA_DATABASE).document(f"Kolom_{kol}") for kol in sorted(kolom_unik_set)}
                    transaction = db.transaction()

                    sudah_tersimpan = False
                    try:
                        # UNDO transaksi sebelumnya ditutup dulu: bila simpan ini terpotong, tombol UNDO tidak
                        # menunjuk ke transaksi lama.
                        if (st.session_state.get("undo_record") or {}).get("status") == "DONE":
                            tutup_undo_firestore(prefix_app, st.session_state.operator, "CLOSED")
                        log_sejak_undo = datetime.now(timezone.utc).isoformat()
                        baris_log = []
                        blok_tele_items = []
                        ringkasan_undo_items = []

                        for idx_it, it_data in enumerate(in_cart, 1):
                            lot_aktif = str(it_data["in_lot"] or "").strip()
                            part_aktif = str(it_data["pilih_part"]).strip().upper()
                            satuan_c = it_data["in_tipe_c"]
                            sisi_masuk = it_data.get("in_sisi_masuk", default_sisi_masuk)
                            sisi_str = "DEPAN (Push-Back)" if sisi_masuk == "DEPAN" else "BELAKANG (Normal)"
                            alok_valid = [
                                x for x in (it_data.get("alokasi_terpilih") or [])
                                if x["qty_p"] > 0 or x["qty_c"] > 0 or x.get("palet_campur")
                            ]
                            meta_it = _meta_jenis_inbound(it_data.get("jenis_inbound"), jenis_log)
                            jenis_log_item = meta_it["jenis_log"]

                            tot_p_akt = sum(x["qty_p"] for x in alok_valid)
                            tot_c_akt = sum(x["qty_c"] for x in alok_valid)
                            tot_camp_akt = sum(1 for x in alok_valid if x.get("palet_campur"))
                            target_p_awal = int(it_data["in_qty_p"] or 0)
                            target_c_awal = int(it_data["in_qty_c"] or 0)

                            teks_keterangan = f"Op: {st.session_state.operator} (Shift {shift_op}) | Sisi: {sisi_str}"
                            if meta_it["kode"] != "REGULER":
                                teks_keterangan += f" | Jenis: {meta_it['label']}"
                            if tot_p_akt != target_p_awal or tot_c_akt != target_c_awal:
                                teks_keterangan += f" | Rencana:{target_p_awal}P -> Aktual:{tot_p_akt}P"
                            if catatan_operator.strip():
                                teks_keterangan += f" | Catatan: {catatan_operator.strip()}"

                            ringkasan_rak = []
                            info_campur_tele = ""
                            override_tele = ""
                            for al in alok_valid:
                                teks_ket_al = teks_keterangan
                                if al.get("override"):
                                    teks_ket_al += (
                                        f" | ⚠️ OVERRIDE (manual, di luar rekomendasi) | Isi lorong sebelum: {al.get('info_lorong', '-')}"
                                    )
                                    override_tele += (
                                        f"⚠️ <b>OVERRIDE</b> (manual, di luar rekomendasi): Rak {al['Kolom']}-{al['Baris']} "
                                        f"— isi sebelumnya: {escape_html(al.get('info_lorong', '-'))}\n"
                                    )
                                pc_log = al.get("palet_campur")
                                if pc_log:
                                    is_pec_cmp = "pecahan" in clean_str(pc_log.get("keterangan")).lower()
                                    tot_unit_cmp = int(pc_log["qty_lama"]) + int(pc_log["qty_baru"])
                                    ket_log_cmp = (
                                        f"{teks_ket_al} | Campur 2 Lot: "
                                        f"{pc_log['lot_lama']}={pc_log['qty_lama']} + {pc_log['lot_baru']}={pc_log['qty_baru']}"
                                    )
                                    baris_log.append(buat_baris_log(
                                        jenis_log_item,
                                        al["Kolom"],
                                        al["Baris"],
                                        it_data["item"],
                                        part_aktif,
                                        pc_log["lot_number"],
                                        0 if is_pec_cmp else 1,
                                        tot_unit_cmp if is_pec_cmp else 0,
                                        0,
                                        ket_log_cmp,
                                    ))
                                    info_campur_tele = (
                                        f"🔀 <b>Palet Campur:</b> <code>{escape_html(pc_log['lot_number'])}</code> "
                                        f"({pc_log['qty_lama']} + {pc_log['qty_baru']} {satuan_c}) di {al['Kolom']}-{al['Baris']}\n"
                                    )

                                if al["qty_p"] > 0 or al["qty_c"] > 0:
                                    baris_log.append(buat_baris_log(
                                        jenis_log_item,
                                        al["Kolom"],
                                        al["Baris"],
                                        it_data["item"],
                                        part_aktif,
                                        lot_aktif,
                                        al["qty_p"],
                                        al["qty_c"],
                                        0,
                                        teks_ket_al,
                                    ))

                                cmp_str = "1P Campur+" if pc_log else ""
                                p_str = f"+{al['qty_c']}{satuan_c}" if al["qty_c"] > 0 else ""
                                ringkasan_rak.append(f"{al['Kolom']}-{al['Baris']} ({cmp_str}{al['qty_p']}P{p_str})")

                            lokasi_gabungan = ", ".join(ringkasan_rak)
                            pecahan_tele = f", {tot_c_akt} {satuan_c}" if tot_c_akt > 0 else ""
                            camp_tele_qty = f" + {tot_camp_akt} Palet Campur" if tot_camp_akt > 0 else ""
                            prefix_nomor = f"{idx_it}. " if len(in_cart) > 1 else ""
                            baris_jenis_tele = f"🏷️ <b>Jenis:</b> {escape_html(meta_it['label'])}\n" if meta_it["kode"] != "REGULER" else ""

                            blok_tele_items.append(
                                f"📦 <b>{prefix_nomor}Item:</b> {escape_html(it_data['item'])}\n"
                                f"{baris_jenis_tele}"
                                f"🔖 <b>Lot:</b> <code>{escape_html(lot_aktif)}</code>\n"
                                f"{info_campur_tele}"
                                f"{override_tele}"
                                f"📊 <b>Total Aktual:</b> {tot_p_akt} Pallet{pecahan_tele}{camp_tele_qty}\n"
                                f"📍 <b>Penempatan:</b> {escape_html(lokasi_gabungan)} ({sisi_str})"
                            )
                            tag_undo = f" ({meta_it['label']})" if meta_it["kode"] != "REGULER" else ""
                            ringkasan_undo_items.append(
                                f"📦 {it_data['item']}{tag_undo} ({part_aktif}) • Lot {lot_aktif} • "
                                f"{tot_p_akt} Plt{pecahan_tele}{camp_tele_qty} → Rak {lokasi_gabungan} ({sisi_str})"
                            )

                        # Jurnal dulu, lalu stok, lalu log: bila terputus di mana pun, aplikasi bisa memulihkan sendiri
                        st.session_state["_inb_proses"] = True
                        mulai_jurnal_inbound(st.session_state.operator, baris_log, draft_sig_s7)
                        backup_kolom = proses_inbound_batch_transaction(transaction, doc_refs_dict, batch_payload)
                        sudah_tersimpan = True
                        log_ok = tulis_baris_log(baris_log)
                        if log_ok:
                            tutup_jurnal_inbound(st.session_state.operator, draft_app=prefix_app)
                            st.session_state["_inb_proses"] = False
                        lorong_undo_inb = siapkan_undo_lorong(
                            backup_kolom,
                            [(al["Kolom"], al["Baris"]) for b_it in batch_payload for al in b_it["alokasi_list"]],
                        )

                        pesan_tele = (
                            f"📥 <b>{judul_tele}</b>\n"
                            f"━━━━━━━━━━━━━━━━━━\n"
                            + "\n──────────────────\n".join(blok_tele_items)
                            + f"\n━━━━━━━━━━━━━━━━━━\n"
                            f"👤 <b>Operator:</b> {escape_html(st.session_state.operator)} (Shift {shift_op})\n"
                        )
                        if catatan_operator.strip():
                            pesan_tele += f"📝 <b>Catatan:</b> <i>{escape_html(catatan_operator.strip())}</i>\n"
                        kirim_notif_telegram(pesan_tele)

                        hapus_draft_inbound(prefix_app, st.session_state.operator)
                        st.session_state.pop("_last_draft_sig", None)
                        get_all_racking_data.clear()

                        msg_sukses = "MASUK RAK  \n" + "  \n".join(ringkasan_undo_items) + f"  \n👤 {st.session_state.operator}"
                        simpan_undo_firestore(
                            prefix_app, st.session_state.operator, backup_kolom, msg_sukses, mode_label=mode_undo_label,
                            lorong_undo=lorong_undo_inb, log_sejak=log_sejak_undo,
                        )

                        st.toast(ringkasan_undo_items[0] if len(ringkasan_undo_items) == 1 else f"{len(ringkasan_undo_items)} item masuk rak.", icon="✅")
                        keys_clear = [
                            "kategori", "gramasi", "item", "pilih_part", "mode_transaksi", "in_cart",
                            "in_jenis_inbound", "in_palet_campur", "in_lot", "in_qty_p", "in_qty_c", "in_tipe_c",
                            "in_sisi_masuk", "in_rak_skip", "alokasi_terpilih",
                        ] + (list(reset_keys) if reset_keys else [])
                        for k in set(keys_clear):
                            if k in st.session_state:
                                st.session_state[k] = None
                        st.session_state.slide = 1
                        st.rerun()

                    except ValueError as err:
                        _err.catat("wms_core/ui.py · render_alur_inbound_terpadu", err)
                        if sudah_tersimpan:
                            _selesaikan_form_inbound(prefix_app, reset_keys, info=(
                                f"✅ Data SUDAH MASUK RAK, tetapi proses lanjutan gagal ({err}). "
                                "UNDO tidak tersedia untuk transaksi ini. JANGAN input ulang; bila ada yang salah, lapor Admin."
                            ))
                            st.rerun()
                        if type(err) is not ValueError:  # jawaban server rusak/terputus, bukan validasi -> periksa ke rak
                            st.session_state["_inb_proses"] = True
                            st.error("❌ Koneksi terputus saat menyimpan. Tekan tombol di bawah untuk memeriksa.")
                            st.button("🔄 PERIKSA SIMPANAN", type="primary", width="stretch", key=f"btn_periksa_v_{prefix_app}")
                            st.stop()
                        st.session_state["_inb_kunci_simpan"] = None  # gagal -> boleh kirim ulang
                        tutup_jurnal_inbound(st.session_state.operator)
                        st.session_state["_inb_proses"] = False
                        get_all_racking_data.clear()  # isi rak terbaru langsung dipakai saat operator mencoba lagi
                        st.error(f"❌ Belum tersimpan: {err}")
                    except Exception as err:
                        _err.catat("wms_core/ui.py · render_alur_inbound_terpadu", err)
                        if sudah_tersimpan:
                            _selesaikan_form_inbound(prefix_app, reset_keys, info=(
                                f"✅ Data SUDAH MASUK RAK, tetapi proses lanjutan gagal ({err}). "
                                "UNDO tidak tersedia untuk transaksi ini. JANGAN input ulang; bila ada yang salah, lapor Admin."
                            ))
                            st.rerun()
                        # Stok mungkin sudah tersimpan sebagian/seluruhnya (jawaban server terputus) -> diperiksa ke rak lewat jurnal
                        st.session_state["_inb_proses"] = True
                        st.error("❌ Koneksi terputus saat menyimpan. Tekan tombol di bawah untuk memeriksa.")
                        st.caption(f"Detail: {err}")
                        st.button("🔄 PERIKSA SIMPANAN", type="primary", width="stretch", key=f"btn_periksa_{prefix_app}")


def render_alur_pengambilan_terpadu(
    prefix_app, df_master, judul_ambil, label_tombol_eksekusi,
    jenis_log, judul_tele, mode_undo_label, reset_keys
):
    k_pilih = st.session_state.get(reset_keys["kolom"])
    b_pilih = st.session_state.get(reset_keys["baris"])
    lot_pilih = st.session_state.get(reset_keys["lot"])
    init_p = int(st.session_state.get(reset_keys["max_p"]) or 0)
    init_d = int(st.session_state.get(reset_keys["max_d"]) or 0)
    catatan_rak_lama = st.session_state.get(reset_keys["catatan"]) or ""

    part_sesi = _ak.bersihkan_part(st.session_state.get("pilih_part"))
    row_m = df_master[df_master["Part Number"].apply(_ak.bersihkan_part) == part_sesi] if part_sesi else pd.DataFrame()
    if row_m.empty:
        row_m = df_master[df_master["Nama Barang"] == st.session_state.item]
    total_pcs_pallet = int(row_m.iloc[0]["Total_Pcs_Pallet"]) if not row_m.empty and int(row_m.iloc[0]["Total_Pcs_Pallet"]) > 0 else 1
    pcs_per_box = int(row_m.iloc[0]["Pcs_Per_Box"]) if not row_m.empty and int(row_m.iloc[0]["Pcs_Per_Box"]) > 0 else 1
    pcs_per_sac = int(row_m.iloc[0]["Pcs_Per_Sac"]) if not row_m.empty and int(row_m.iloc[0]["Pcs_Per_Sac"]) > 0 else 1

    satuan = get_satuan_kemasan(st.session_state.pilih_part)
    pcs_per_pecahan = pcs_per_sac if satuan == "Sak" else pcs_per_box
    pecahan_per_pallet = max(1, total_pcs_pallet // pcs_per_pecahan) if pcs_per_pecahan > 0 else 1
    total_pcs_init = (init_p * total_pcs_pallet) + (init_d * pcs_per_pecahan)
    komp_campur = parse_tag_campur_2_lot(catatan_rak_lama)

    st.markdown(f"### {judul_ambil}")
    with st.container(border=True):
        st.markdown(format_nama_warna_bold(st.session_state.item))
        render_cocokkan_label_palet(st.session_state.item, st.session_state.pilih_part)
        st.markdown(f"**Lokasi:** Rak {k_pilih}-{b_pilih}  |  **Lot:** `{lot_pilih}`")
        st.info(f"📦 **Stok Tercatat di Rak:** **{init_p} Pallet**, **{init_d} {satuan}** ({total_pcs_init:,} Pcs)")
        if len(komp_campur) >= 2:
            rincian_cmp = " + ".join(f"`{l}` ({q} {satuan})" for l, q in komp_campur)
            st.info(
                f"🔀 **Palet Gabungan 2 Lot:** {rincian_cmp} — "
                f"*Pengambilan sebagian otomatis memotong lot lama (`{komp_campur[0][0]}`) terlebih dahulu.*"
            )
        if has_tag_bayangan(catatan_rak_lama):
            st.warning("👻 **Lorong berstatus Palet Bayangan (Overcapacity):** Tag otomatis dicabut setelah stok keluar diinput.")

    st.markdown("**1. Berapa yang Diambil Forklift?**")
    default_ambil_p = 1 if init_p > 0 else 0
    default_ambil_d = init_d if init_p == 0 else 0

    c_amb1, c_amb2 = st.columns(2)
    with c_amb1:
        ambil_p = st.number_input(
            "Pallet Utuh Diambil", min_value=0, max_value=init_p, step=1,
            value=default_ambil_p, key=f"amb_p_{prefix_app}_{k_pilih}_{b_pilih}_{lot_pilih}",
        )
    with c_amb2:
        max_ambil_d = init_d if init_p == 0 else max(init_d, pecahan_per_pallet - 1)
        ambil_d = st.number_input(
            f"Pecahan Diambil ({satuan})", min_value=0, max_value=max_ambil_d, step=1,
            value=default_ambil_d, key=f"amb_d_{prefix_app}_{k_pilih}_{b_pilih}_{lot_pilih}",
        )

    pcs_diambil_input = (ambil_p * total_pcs_pallet) + (ambil_d * pcs_per_pecahan)
    pcs_sisa_hitung = max(0, total_pcs_init - pcs_diambil_input)
    sisa_p_hitung = pcs_sisa_hitung // total_pcs_pallet if total_pcs_pallet > 0 else max(0, init_p - ambil_p)
    sisa_pcs_rem = pcs_sisa_hitung % total_pcs_pallet if total_pcs_pallet > 0 else 0
    sisa_d_hitung = sisa_pcs_rem // pcs_per_pecahan if pcs_per_pecahan > 0 else max(0, init_d - ambil_d)

    st.markdown(
        f"""
        <div class="cek-fisik-box">
            <div style="font-size: 13px; opacity: 0.85;">👀 <strong>CEK FISIK LORONG RAK {k_pilih}-{b_pilih}:</strong></div>
            <div style="font-size: 20px; font-weight: bold; margin-top: 4px;">
                Sisa di rak harus tinggal: <u>{sisa_p_hitung} Pallet, {sisa_d_hitung} {satuan}</u>
            </div>
            <div style="font-size: 12px; opacity: 0.8; margin-top: 2px;">
                ({pcs_sisa_hitung:,} Pcs) — Pastikan jumlah palet tersisa di lorong sesuai!
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    with st.expander("🛠️ Tidak aktual? Koreksi disini"):
        st.caption("Ubah angka di bawah jika setelah diambil ternyata sisa fisik di lorong tidak sama dengan hitungan di atas:")
        max_sisa_d_kor = max(init_d, pecahan_per_pallet - 1) if pecahan_per_pallet > 1 else max(init_d, 100)
        c_kor1, c_kor2 = st.columns(2)
        with c_kor1:
            sisa_pallet_final = st.number_input(
                "Sisa Pallet Utuh Aktual", min_value=0, max_value=init_p, step=1,
                value=int(sisa_p_hitung), key=f"kor_p_{prefix_app}_{k_pilih}_{b_pilih}_{lot_pilih}_{ambil_p}_{ambil_d}",
            )
        with c_kor2:
            sisa_dus_final = st.number_input(
                f"Sisa Pecahan Aktual ({satuan})", min_value=0, max_value=max_sisa_d_kor, step=1,
                value=int(sisa_d_hitung), key=f"kor_d_{prefix_app}_{k_pilih}_{b_pilih}_{lot_pilih}_{ambil_p}_{ambil_d}",
            )

    total_pcs_final = (sisa_pallet_final * total_pcs_pallet) + (sisa_dus_final * pcs_per_pecahan)
    selisih_pcs_total = total_pcs_init - total_pcs_final
    keluar_pallet_eq = selisih_pcs_total // total_pcs_pallet if total_pcs_pallet > 0 else 0
    sisa_pcs_temp = selisih_pcs_total % total_pcs_pallet if total_pcs_pallet > 0 else selisih_pcs_total
    keluar_dus_eq = sisa_pcs_temp // pcs_per_pecahan if pcs_per_pecahan > 0 else 0

    ada_koreksi_fisik = (sisa_pallet_final != sisa_p_hitung) or (sisa_dus_final != sisa_d_hitung)
    if ada_koreksi_fisik and selisih_pcs_total > 0:
        st.warning(
            f"⚠️ **Koreksi Sisa Aktif:** Tercatat keluar **{selisih_pcs_total:,} Pcs** "
            f"({keluar_pallet_eq} Pallet, {keluar_dus_eq} {satuan}), sisa akhir rak menjadi **{sisa_pallet_final} Pallet, {sisa_dus_final} {satuan}**."
        )
    elif pcs_diambil_input > total_pcs_init:
        st.error("❌ Jumlah diambil melebihi stok yang tersedia di rak!")
    elif selisih_pcs_total <= 0:
        st.warning("⚠️ Masukkan minimal 1 Pallet atau Pecahan yang diambil.")

    catatan_operator = st.text_input("📝 CATATAN (Opsional)", placeholder="Cth: Suplai Mesin 3")
    st.write("")

    if selisih_pcs_total > 0 and pcs_diambil_input <= total_pcs_init:
        if st.button(label_tombol_eksekusi, type="primary", width="stretch"):
            with st.spinner("Menyimpan transaksi ke database..."):
                doc_ref = db.collection(NAMA_DATABASE).document(f"Kolom_{k_pilih}")
                transaction = db.transaction()

                try:
                    log_sejak_undo = datetime.now(timezone.utc).isoformat()
                    data_sebelum_update = proses_pengambilan_stok(
                        transaction,
                        doc_ref,
                        k_pilih,
                        b_pilih,
                        lot_pilih,
                        st.session_state.pilih_part,
                        st.session_state.item,
                        init_p,
                        init_d,
                        sisa_pallet_final,
                        sisa_dus_final,
                        satuan,
                        catatan_rak_lama,
                    )

                    shift_op = get_shift_aktif_sekarang()
                    teks_keterangan = (
                        f"Op: {st.session_state.operator} (Shift {shift_op}) | Ambil: {ambil_p}P {ambil_d}{satuan[0]} | "
                        f"Awal: {init_p}P {init_d}{satuan[0]} -> Sisa: {sisa_pallet_final}P {sisa_dus_final}{satuan[0]}"
                    )
                    if ada_koreksi_fisik:
                        teks_keterangan += f" [Koreksi Fisik dari {sisa_p_hitung}P {sisa_d_hitung}{satuan[0]}]"
                    if catatan_operator.strip():
                        teks_keterangan += f" | Catatan: {catatan_operator.strip()}"
                    if len(komp_campur) >= 2 and pcs_per_pecahan > 0:
                        # Palet campur 2 lot: catat porsi per lot yang diambil (lot lama habis dulu / FIFO)
                        unit_campur = sum(int(q) for _, q in komp_campur)
                        unit_ambil = min(unit_campur, max(0, int(selisih_pcs_total) // int(pcs_per_pecahan)))
                        tag_porsi = format_tag_porsi_lot(hitung_porsi_ambil_campur(catatan_rak_lama, unit_ambil)["ambil"])
                        if tag_porsi:
                            teks_keterangan += f" | {tag_porsi}"

                    catat_log_mutasi(
                        jenis_log,
                        k_pilih,
                        b_pilih,
                        st.session_state.item,
                        st.session_state.pilih_part,
                        lot_pilih,
                        keluar_pallet_eq,
                        keluar_dus_eq,
                        selisih_pcs_total,
                        teks_keterangan,
                    )

                    pesan_tele = (
                        f"📤 <b>{judul_tele}</b>\n"
                        f"━━━━━━━━━━━━━━━━━━\n"
                        f"📦 <b>Item:</b> {escape_html(st.session_state.item)}\n"
                        f"📍 <b>Rak:</b> {k_pilih}-{b_pilih} | <b>Lot:</b> <code>{escape_html(lot_pilih)}</code>\n"
                        f"📊 <b>Keluar:</b> <b>{selisih_pcs_total:,} Pcs</b> ({keluar_pallet_eq} Pallet, {keluar_dus_eq} {satuan})\n"
                        f"📉 <b>Stok Rak:</b> {init_p}P {init_d}{satuan} ➔ <b>{sisa_pallet_final}P {sisa_dus_final}{satuan}</b>\n"
                        f"👤 <b>Operator:</b> {escape_html(st.session_state.operator)} (Shift {shift_op})\n"
                    )
                    if ada_koreksi_fisik:
                        pesan_tele += f"⚠️ <i>Koreksi sisa fisik (hitungan awal: {sisa_p_hitung}P {sisa_d_hitung}{satuan})</i>\n"
                    if catatan_operator.strip():
                        pesan_tele += f"📝 <b>Catatan:</b> <i>{escape_html(catatan_operator.strip())}</i>\n"
                    kirim_notif_telegram(pesan_tele)

                    get_all_racking_data.clear()
                    msg_sukses = (
                        f"📦 {st.session_state.item} ({st.session_state.pilih_part}) • Lot {lot_pilih}  \n"
                        f"📤 Keluar {keluar_pallet_eq} Plt {keluar_dus_eq} {satuan} ({selisih_pcs_total:,} pcs) dari Rak {k_pilih}-{b_pilih}  \n"
                        f"📉 Sisa rak: {sisa_pallet_final} Plt {sisa_dus_final} {satuan} • 👤 {st.session_state.operator}"
                    )
                    simpan_undo_firestore(
                        prefix_app, st.session_state.operator, {k_pilih: data_sebelum_update}, msg_sukses, mode_label=mode_undo_label,
                        lorong_undo=siapkan_undo_lorong({str(k_pilih).upper(): data_sebelum_update}, [(k_pilih, b_pilih)]),
                        log_sejak=log_sejak_undo,
                    )

                    st.toast(msg_sukses, icon="✅")
                    keys_clear = ["kategori", "gramasi", "item", "pilih_part", "mode_transaksi"] + list(reset_keys.values())
                    for k in set(keys_clear):
                        if k in st.session_state:
                            st.session_state[k] = None
                    st.session_state.slide = 1
                    st.rerun()

                except ValueError as err:
                    _err.catat("wms_core/ui.py · render_alur_pengambilan_terpadu", err)
                    st.error(f"❌ Transaksi Dibatalkan: {err}")
                except Exception as err:
                    _err.catat("wms_core/ui.py · render_alur_pengambilan_terpadu", err)
                    st.error(f"❌ Kesalahan Sistem: {err}")


def _load_pil_font(size: int, bold: bool = False):
    from PIL import ImageFont

    kandidat = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "arialbd.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "arial.ttf",
        ]
    )
    for path in kandidat:
        try:
            return ImageFont.truetype(path, size=size)
        except Exception:
            continue
    return ImageFont.load_default()


def _wrap_text_lines(text: str, max_chars: int) -> list:
    words = str(text or "-").split()
    if not words:
        return ["-"]
    lines, curr = [], ""
    for w in words:
        if len(curr) + len(w) + (1 if curr else 0) <= max_chars:
            curr = f"{curr} {w}".strip()
        else:
            if curr:
                lines.append(curr)
            curr = w
    if curr:
        lines.append(curr)
    return lines or ["-"]


def _teks_komposisi_campur(daftar_komposisi: list, satuan: str) -> list:
    """[[(lot, 4), (lot, 6)], ...] -> ['4b+6b', ...]  (b = box/dus, s = sak)."""
    hrf = "s" if str(satuan).strip().lower() == "sak" else "b"
    return ["+".join(f"{int(q)}{hrf}" for _, q in komp) for komp in (daftar_komposisi or []) if komp]


def buat_gambar_summary_inbound(df_rekap: pd.DataFrame, shift_num: str, tanggal_dt, jenis: str = "INBOUND") -> bytes:
    from PIL import Image, ImageDraw

    bulan_id = [
        "", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
        "Juli", "Agustus", "September", "Oktober", "November", "Desember",
    ]
    tgl_label = f"{tanggal_dt.day:02d} {bulan_id[tanggal_dt.month]} {tanggal_dt.year}"
    waktu_cetak = get_waktu_jkt().strftime("%H:%M WIB")

    font_title = _load_pil_font(28, bold=True)
    font_sub = _load_pil_font(17, bold=False)
    font_th = _load_pil_font(17, bold=True)
    font_td = _load_pil_font(17, bold=False)
    font_td_bold = _load_pil_font(17, bold=True)

    margin_x = 30
    col_widths = [50, 125, 400, 165, 195, 125, 185]
    headers = ["No", "Lokasi Rak", "Nama Item", "Part Number", "No. Lot", "Qty Palet", "Qty Sak/Dus"]
    table_w = sum(col_widths)
    img_w = table_w + (margin_x * 2)

    rows_prepared = []
    tot_palet = 0
    tot_dus = 0
    tot_sak = 0

    for idx, r in df_rekap.iterrows():
        pn = str(r.get("Part Number") or "-").strip().upper()
        lot_str = str(r.get("No. Lot") or "-").strip().upper()
        satuan = get_satuan_kemasan(pn)
        qp = int(r.get("Qty Palet") or 0)
        qd = int(r.get("Qty Pecahan") or 0)
        tot_palet += qp
        if satuan == "Sak":
            tot_sak += qd
        else:
            tot_dus += qd

        komp_txt = _teks_komposisi_campur(r.get("Komposisi") if isinstance(r.get("Komposisi"), list) else [], satuan)
        if komp_txt:
            # Palet campur 2 lot: tampilkan isi per lot, mis. 4b+6b (box/dus) atau 2s+14s (sak)
            pec_lines = komp_txt
        else:
            pec_lines = [f"{qd} {satuan}" if qd > 0 else "-"]
        item_lines = _wrap_text_lines(str(r.get("Nama Item") or "-"), max_chars=35)
        lot_lines = _wrap_text_lines(lot_str, max_chars=17)
        max_baris_teks = max(len(item_lines), len(lot_lines), len(pec_lines))
        row_h = max(46, max_baris_teks * 24 + 20)

        rows_prepared.append(
            {
                "no": str(idx + 1),
                "rak": str(r.get("Lokasi Rak") or "-"),
                "item_lines": item_lines,
                "pn": pn,
                "lot_lines": lot_lines,
                "palet": f"{qp} Palet",
                "pecahan_lines": pec_lines,
                "height": row_h,
            }
        )

    header_banner_h = 105
    th_h = 48
    footer_h = 54
    bottom_pad = 28
    body_h = sum(x["height"] for x in rows_prepared) if rows_prepared else 80
    img_h = header_banner_h + th_h + body_h + footer_h + bottom_pad

    img = Image.new("RGB", (img_w, img_h), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)

    is_wip = str(jenis).upper() == "WIP"
    judul_jenis = "Pengambilan WIP" if is_wip else "Hasil Inbound"
    warna_banner = (146, 64, 14) if is_wip else (6, 95, 70)
    warna_th = (217, 119, 6) if is_wip else (16, 185, 129)
    warna_teks_tot = (146, 64, 14) if is_wip else (6, 95, 70)
    warna_bg_tot = (255, 251, 235) if is_wip else (236, 253, 245)

    draw.rectangle([0, 0, img_w, header_banner_h], fill=warna_banner)
    draw.text(
        (margin_x, 20),
        f"{judul_jenis} Shift {shift_num} — Tanggal {tgl_label}",
        fill=(255, 255, 255),
        font=font_title,
    )
    draw.text(
        (margin_x, 62),
        f"RMS HDI MJS  |  Operator Inbound  |  Dicetak: {waktu_cetak}",
        fill=(255, 237, 213) if is_wip else (209, 250, 229),
        font=font_sub,
    )

    y_curr = header_banner_h
    draw.rectangle([margin_x, y_curr, margin_x + table_w, y_curr + th_h], fill=warna_th)
    x_curr = margin_x
    for i, h_txt in enumerate(headers):
        cw = col_widths[i]
        bbox = draw.textbbox((0, 0), h_txt, font=font_th)
        tw = bbox[2] - bbox[0]
        tx = x_curr + 12 if i == 2 else x_curr + (cw - tw) // 2
        draw.text((tx, y_curr + 13), h_txt, fill=(255, 255, 255), font=font_th)
        draw.line([(x_curr, y_curr), (x_curr, y_curr + th_h)], fill=warna_th, width=1)
        x_curr += cw
    draw.line([(margin_x + table_w, y_curr), (margin_x + table_w, y_curr + th_h)], fill=warna_th, width=1)
    y_curr += th_h

    if not rows_prepared:
        draw.rectangle([margin_x, y_curr, margin_x + table_w, y_curr + body_h], fill=(249, 250, 251), outline=(209, 213, 219))
        msg_empty = f"Belum ada transaksi {judul_jenis.replace('Hasil ', '')} tercatat pada Shift {shift_num} tanggal {tgl_label}."
        bbox = draw.textbbox((0, 0), msg_empty, font=font_td)
        tw = bbox[2] - bbox[0]
        draw.text((margin_x + (table_w - tw) // 2, y_curr + 28), msg_empty, fill=(107, 114, 128), font=font_td)
        y_curr += body_h
    else:
        for r_idx, rp in enumerate(rows_prepared):
            rh = rp["height"]
            bg_col = (255, 255, 255) if r_idx % 2 == 0 else (243, 244, 246)
            draw.rectangle([margin_x, y_curr, margin_x + table_w, y_curr + rh], fill=bg_col)

            vals = [rp["no"], rp["rak"], None, rp["pn"], None, rp["palet"], None]
            x_curr = margin_x
            for c_idx, cw in enumerate(col_widths):
                if c_idx == 2:
                    total_text_h = len(rp["item_lines"]) * 24
                    ty = y_curr + max(10, (rh - total_text_h) // 2)
                    for line in rp["item_lines"]:
                        draw.text((x_curr + 12, ty), line, fill=(17, 24, 39), font=font_td)
                        ty += 24
                elif c_idx == 6:
                    total_pec_h = len(rp["pecahan_lines"]) * 24
                    ty = y_curr + max(10, (rh - total_pec_h) // 2)
                    for line in rp["pecahan_lines"]:
                        bbox_p = draw.textbbox((0, 0), line, font=font_td)
                        draw.text((x_curr + (cw - (bbox_p[2] - bbox_p[0])) // 2, ty), line, fill=(17, 24, 39), font=font_td)
                        ty += 24
                elif c_idx == 4:
                    total_lot_h = len(rp["lot_lines"]) * 24
                    ty = y_curr + max(10, (rh - total_lot_h) // 2)
                    for line in rp["lot_lines"]:
                        bbox_l = draw.textbbox((0, 0), line, font=font_td_bold)
                        tw_l = bbox_l[2] - bbox_l[0]
                        draw.text((x_curr + (cw - tw_l) // 2, ty), line, fill=(17, 24, 39), font=font_td_bold)
                        ty += 24
                else:
                    txt_v = vals[c_idx]
                    f_use = font_td_bold if c_idx in (1, 5) else font_td
                    bbox = draw.textbbox((0, 0), txt_v, font=f_use)
                    tw = bbox[2] - bbox[0]
                    tx = x_curr + (cw - tw) // 2
                    ty = y_curr + (rh - 20) // 2
                    draw.text((tx, ty), txt_v, fill=(17, 24, 39), font=f_use)

                draw.line([(x_curr, y_curr), (x_curr, y_curr + rh)], fill=(209, 213, 219), width=1)
                x_curr += cw

            draw.line([(margin_x + table_w, y_curr), (margin_x + table_w, y_curr + rh)], fill=(209, 213, 219), width=1)
            draw.line([(margin_x, y_curr + rh), (margin_x + table_w, y_curr + rh)], fill=(209, 213, 219), width=1)
            y_curr += rh

    draw.rectangle([margin_x, y_curr, margin_x + table_w, y_curr + footer_h], fill=warna_bg_tot, outline=warna_th, width=2)
    w_label_tot = sum(col_widths[:5])
    draw.text((margin_x + 16, y_curr + 16), f"TOTAL {'AMBIL WIP' if is_wip else 'INBOUND'} SHIFT {shift_num}", fill=warna_teks_tot, font=font_th)

    tot_p_str = f"{tot_palet} Palet"
    bbox_p = draw.textbbox((0, 0), tot_p_str, font=font_th)
    x_pal = margin_x + w_label_tot
    draw.text((x_pal + (col_widths[5] - (bbox_p[2] - bbox_p[0])) // 2, y_curr + 16), tot_p_str, fill=warna_teks_tot, font=font_th)

    pec_parts = []
    if tot_dus > 0:
        pec_parts.append(f"{tot_dus} Dus")
    if tot_sak > 0:
        pec_parts.append(f"{tot_sak} Sak")
    tot_pec_str = " + ".join(pec_parts) if pec_parts else "-"
    bbox_d = draw.textbbox((0, 0), tot_pec_str, font=font_th)
    x_pec = x_pal + col_widths[5]
    draw.text((x_pec + (col_widths[6] - (bbox_d[2] - bbox_d[0])) // 2, y_curr + 16), tot_pec_str, fill=warna_teks_tot, font=font_th)

    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_summary_inbound_harian():
    if st.button("🔙 KEMBALI KE MENU UTAMA"):
        st.session_state.mode_transaksi = None
        st.session_state.slide = 1
        st.rerun()

    now_jkt = get_waktu_jkt()
    tgl_operasional_default = (now_jkt.date() - timedelta(days=1)) if now_jkt.hour < 6 else now_jkt.date()
    shift_default = get_shift_aktif_sekarang(now_jkt)

    if "summary_shift_pilih" not in st.session_state or st.session_state.summary_shift_pilih not in ["1", "2", "3"]:
        st.session_state.summary_shift_pilih = shift_default

    st.markdown("### 📊 Summary Hasil Inbound")
    tgl_pilih = st.date_input(
        "📅 Tanggal Operasional:",
        value=tgl_operasional_default,
        format="DD/MM/YYYY",
        key="summary_tgl_pilih",
    )
    st.caption(
        "Berisi input Operator Inbound saja (inbound reguler, retur WIP, OK treatment, bongkaran). "
        "Inbound yang diinput lewat aplikasi admin tidak ditampilkan. Pilih Shift untuk menampilkan & mengunduh gambar tabel:"
    )

    c_s1, c_s2, c_s3 = st.columns(3)
    shift_btns = [
        ("1", "Shift 1\n(06–14)", c_s1),
        ("2", "Shift 2\n(14–22)", c_s2),
        ("3", "Shift 3\n(22–06)", c_s3),
    ]
    for s_kode, s_lbl, col_obj in shift_btns:
        with col_obj:
            is_sel = st.session_state.summary_shift_pilih == s_kode
            if st.button(
                s_lbl,
                key=f"btn_sum_shift_{s_kode}",
                type="primary" if is_sel else "secondary",
                width="stretch",
            ):
                st.session_state.summary_shift_pilih = s_kode
                st.rerun()

    shift_aktif_lihat = st.session_state.summary_shift_pilih
    with st.spinner(f"Memuat data inbound Shift {shift_aktif_lihat}..."):
        df_rekap = get_log_inbound_shift_hari_ini(tgl_pilih, shift_aktif_lihat)
        img_bytes = buat_gambar_summary_inbound(df_rekap, shift_aktif_lihat, tgl_pilih)

    st.write("")
    st.image(img_bytes, width="stretch")

    nama_file_png = f"Hasil_Inbound_Shift_{shift_aktif_lihat}_{tgl_pilih.strftime('%d-%m-%Y')}.png"
    st.download_button(
        label=f"🖼️ UNDUH GAMBAR INBOUND SHIFT {shift_aktif_lihat} (PNG)",
        data=img_bytes,
        file_name=nama_file_png,
        mime="image/png",
        type="primary",
        width="stretch",
    )

    # Pengambilan WIP pada shift yang sama (input operator LTIn / LTIn2)
    st.divider()
    st.markdown(f"#### 🏭 Pengambilan WIP — Shift {shift_aktif_lihat}")
    with st.spinner(f"Memuat data pengambilan WIP Shift {shift_aktif_lihat}..."):
        df_wip = get_log_ambil_wip_shift(tgl_pilih, shift_aktif_lihat)
        img_wip = buat_gambar_summary_inbound(df_wip, shift_aktif_lihat, tgl_pilih, jenis="WIP")
    st.image(img_wip, width="stretch")
    st.download_button(
        label=f"🖼️ UNDUH GAMBAR AMBIL WIP SHIFT {shift_aktif_lihat} (PNG)",
        data=img_wip,
        file_name=f"Ambil_WIP_Shift_{shift_aktif_lihat}_{tgl_pilih.strftime('%d-%m-%Y')}.png",
        mime="image/png",
        width="stretch",
        key="dl_summary_wip",
    )
