# RQC.py
import importlib
import inspect
import io
import re
import pandas as pd
import streamlit as st
import wms_core as core

importlib.reload(core)

st.set_page_config(
    page_title="Release & Approval QC - Rack Navigator",
    layout="centered",
    initial_sidebar_state="collapsed"
)
core.inject_custom_css(
    accent_color="#2563EB",
    accent_border="#1D4ED8",
    accent_bg_rgba="rgba(37, 99, 235, 0.12)"
)

OPERATOR_QC = ["Admin QC"]


def get_password_qc():
    try:
        if "qc" in st.secrets and "password" in st.secrets["qc"]:
            return str(st.secrets["qc"]["password"]).strip()
    except Exception:
        pass
    return "rqc2026"


def get_waktu_jkt_str():
    return core.get_waktu_jkt().strftime("%d-%m-%Y %H:%M WIB")


def format_peruntukan_pool(selected_list: list, all_pool_list: list) -> str:
    if not all_pool_list or not selected_list:
        return ""
    if len(selected_list) == len(all_pool_list):
        return f"Semua Pool ({', '.join(all_pool_list)})"
    return f"Khusus {', '.join(selected_list)}"


def parse_default_selected_pool(peruntukan_saved: str, all_pool_list: list) -> list:
    if not all_pool_list:
        return []
    p_clean = core.clean_str(peruntukan_saved)
    if not p_clean or p_clean.lower().startswith("semua"):
        return list(all_pool_list)
    matched = [p for p in all_pool_list if p.lower() in p_clean.lower()]
    return matched if matched else list(all_pool_list)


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


def sinkronkan_status_qc_ke_jadwal_db(jk_aktif: str, cust_aktif: str, part_number: str, status_qc_baru: str, catatan_qc: str = ""):
    """Memperbarui status QC pada baris jadwal_pengiriman agar dashboard PPIC ter-update."""
    fn_stat = getattr(core, "update_status_jadwal_pengiriman", None)
    if not callable(fn_stat):
        return
    try:
        df_j = muat_df_jadwal_pengiriman()
        if df_j.empty or "Jadwal Kirim" not in df_j.columns or "Target Penerima" not in df_j.columns:
            return

        mask = (
            (df_j["Jadwal Kirim"] == core.clean_str(jk_aktif)) &
            (df_j["Target Penerima"] == core.clean_str(cust_aktif))
        )
        if part_number and "Part Number" in df_j.columns:
            mask = mask & (df_j["Part Number"] == core.clean_str(part_number).upper())

        sub_j = df_j[mask]
        if sub_j.empty:
            return

        sig = inspect.signature(fn_stat)
        params = sig.parameters
        for _, rj in sub_j.iterrows():
            j_id = rj.get("id") or rj.get("ID") or rj.get("jadwal_id")
            if j_id is None:
                continue
            if "catatan" in params:
                fn_stat(j_id, status_qc_baru, catatan=catatan_qc)
            elif "keterangan" in params:
                fn_stat(j_id, status_qc_baru, keterangan=catatan_qc)
            else:
                fn_stat(j_id, status_qc_baru)

        if hasattr(core.get_jadwal_pengiriman, "clear"):
            core.get_jadwal_pengiriman.clear()
    except Exception:
        pass


# ==========================================================
# INISIALISASI SESSION STATE
# ==========================================================
DEFAULT_STATE = {
    "slide": 0,
    "mode_transaksi": "QC",
    "operator": None,
    "qc_jadwal_pilih": None,
    "qc_customer_pilih": None,
    "qc_cache_data": None,
}
for k, v in DEFAULT_STATE.items():
    if k not in st.session_state:
        st.session_state[k] = v


def reset_qc_cache():
    st.session_state.qc_cache_data = None
    core.get_all_racking_data.clear()
    core.get_qc_approval_map.clear()
    if hasattr(core, "get_jadwal_pengiriman") and hasattr(core.get_jadwal_pengiriman, "clear"):
        core.get_jadwal_pengiriman.clear()


# ==========================================================
# SLIDE 0: LOGIN PETUGAS QC & PASSWORD
# ==========================================================
if st.session_state.slide == 0:
    st.markdown("""
        <div class="db-info-box" style="text-align: center;">
            <div style="font-size: 18px; font-weight: bold; color: #2563EB;">
                🔬 Release & Approval QC - Rack Navigator
            </div>
            <div style="font-size: 13px; opacity: 0.8; margin-top: 4px;">
                Otorisasi Kelayakan Outbound Berdasarkan Plotting PPIC
            </div>
        </div>
    """, unsafe_allow_html=True)

    with st.container(border=True):
        pilihan_user = st.selectbox(
            "👤 Pilih User QC:",
            options=OPERATOR_QC + ["Input Nama Petugas Lain..."]
        )
        if pilihan_user == "Input Nama Petugas Lain...":
            nama_qc = st.text_input("Nama Petugas QC:", placeholder="Cth: Budi (QC)").strip().title()
        else:
            nama_qc = pilihan_user

        pwd_input = st.text_input("🔑 Password QC:", type="password", placeholder="Masukkan password QC...")
        st.write("")
        if st.button("🔓 MASUK PORTAL QC", type="primary", use_container_width=True):
            if not nama_qc:
                st.error("⚠️ Nama petugas QC wajib diisi.")
            elif pwd_input.strip() != get_password_qc():
                st.error("❌ Password QC salah!")
            else:
                st.session_state.operator = nama_qc
                st.session_state.mode_transaksi = "QC"
                reset_qc_cache()
                st.session_state.slide = 1
                st.rerun()
    st.stop()

# ==========================================================
# HEADER STATUS PORTAL QC
# ==========================================================
st.session_state.mode_transaksi = "QC"
with st.container(border=True):
    h_c1, h_c2 = st.columns([3, 1])
    with h_c1:
        st.markdown(
            f"**🔬 Release & Approval QC**  |  "
            f"Petugas: <span style='color:#2563EB;font-weight:bold;'>{core.escape_html(st.session_state.operator or '')}</span>",
            unsafe_allow_html=True
        )
    with h_c2:
        if st.button("🚪 Logout", use_container_width=True, key="btn_logout_qc"):
            for k, v in DEFAULT_STATE.items():
                st.session_state[k] = v
            st.rerun()

if st.session_state.qc_cache_data is None:
    with st.spinner("🔍 Memuat jadwal plotting outbound dari database..."):
        st.session_state.qc_cache_data = core.get_all_racking_data() or []

semua_data = st.session_state.qc_cache_data
df_jadwal_ppic = muat_df_jadwal_pengiriman()
df_all = pd.DataFrame(semua_data) if semua_data else pd.DataFrame()

if not df_all.empty:
    for col_opt in ["Jadwal Kirim", "Target Penerima", "Approval QC", "Keterangan", "Catatan"]:
        df_all[col_opt] = df_all[col_opt].apply(core.clean_str) if col_opt in df_all.columns else ""
    df_all["Kolom_Clean"] = df_all["Kolom"].apply(core.clean_str).str.upper() if "Kolom" in df_all.columns else ""
    df_all["Baris_Int"] = pd.to_numeric(df_all["Baris"], errors="coerce").fillna(0).astype(int) if "Baris" in df_all.columns else 0
    df_plotted = df_all[
        (df_all["Kolom_Clean"] != "S") &
        (df_all["Jadwal Kirim"] != "") &
        (df_all["Target Penerima"] != "")
    ].copy()
else:
    df_plotted = pd.DataFrame()

# ==========================================================
# SLIDE 1: PILIH JADWAL KIRIM & TARGET PENERIMA (CUSTOMER / POOL)
# ==========================================================
if st.session_state.slide == 1:
    c_top1, c_top2 = st.columns([2.5, 1])
    with c_top1:
        st.markdown("### 📅 1. Pilih Jadwal Kirim & Customer")
    with c_top2:
        if st.button("🔄 Refresh Data", use_container_width=True):
            reset_qc_cache()
            st.rerun()

    if df_plotted.empty:
        st.info("📭 Saat ini belum ada jadwal plotting outbound dari PPIC yang menunggu pemeriksaan QC.")
    else:
        daftar_jadwal = sorted(
            df_plotted["Jadwal Kirim"].unique().tolist(),
            key=core.parse_tgl_kirim_sort
        )

        idx_default_jk = 0
        if st.session_state.qc_jadwal_pilih in daftar_jadwal:
            idx_default_jk = daftar_jadwal.index(st.session_state.qc_jadwal_pilih)

        pilih_jadwal = st.selectbox(
            "📆 Tanggal Jadwal Kirim:",
            options=daftar_jadwal,
            index=idx_default_jk
        )

        df_by_jadwal = df_plotted[df_plotted["Jadwal Kirim"] == pilih_jadwal].copy()
        df_j_by_jk = (
            df_jadwal_ppic[df_jadwal_ppic["Jadwal Kirim"] == pilih_jadwal].copy()
            if (not df_jadwal_ppic.empty and "Jadwal Kirim" in df_jadwal_ppic.columns)
            else pd.DataFrame()
        )

        cust_cards = []
        for cust_name, grp_c in df_by_jadwal.groupby("Target Penerima"):
            tot_slot = len(grp_c)
            app_cnt = int(grp_c["Approval QC"].str.upper().str.startswith("APPROVED").sum())
            skip_cnt = int(grp_c["Approval QC"].str.upper().str.startswith("SKIPPED").sum())
            pend_cnt = max(0, tot_slot - app_cnt - skip_cnt)
            jml_item = grp_c["Part Number"].nunique() if "Part Number" in grp_c.columns else grp_c["Nama Produk"].nunique()
            jml_lot = grp_c["Lot Number"].nunique() if "Lot Number" in grp_c.columns else 0

            target_ppic_info = ""
            if not df_j_by_jk.empty and "Target Penerima" in df_j_by_jk.columns:
                sub_jc = df_j_by_jk[df_j_by_jk["Target Penerima"] == cust_name]
                if not sub_jc.empty:
                    tgt_p = int(pd.to_numeric(sub_jc.get("Qty_Pallet", sub_jc.get("qty_pallet", 0)), errors="coerce").fillna(0).sum())
                    tgt_d = int(pd.to_numeric(sub_jc.get("Qty_Pecahan", sub_jc.get("qty_pecahan", 0)), errors="coerce").fillna(0).sum())
                    pec_t = f" + {tgt_d} Pecahan" if tgt_d > 0 else ""
                    target_ppic_info = f"🎯 Target PPIC: **{tgt_p} Palet{pec_t}**  |  "

            cust_cards.append({
                "Customer": cust_name,
                "Item": jml_item,
                "Lot": jml_lot,
                "Total_Slot": tot_slot,
                "Approved": app_cnt,
                "Skipped": skip_cnt,
                "Pending": pend_cnt,
                "Target_PPIC_Info": target_ppic_info,
            })

        st.markdown(f"**Daftar Pengiriman Tanggal `{pilih_jadwal}` ({len(cust_cards)} Customer / Pool):**")

        for idx_c, cc in enumerate(cust_cards):
            with st.container(border=True):
                if cc["Pending"] == 0 and cc["Skipped"] == 0:
                    st_badge = "<span style='background:#10B981;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>✅ SIAP KIRIM (ALL APPROVED)</span>"
                elif cc["Skipped"] > 0:
                    st_badge = f"<span style='background:#D97706;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>⏭️ ADA SKIP ({cc['Skipped']} Slot)</span>"
                else:
                    st_badge = f"<span style='background:#F59E0B;color:black;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>⏳ MENUNGGU QC ({cc['Pending']} Slot)</span>"

                st.markdown(
                    f"<div style='display:flex;justify-content:space-between;align-items:center;'>"
                    f"<span style='font-size:17px;font-weight:bold;'>🏢 {core.escape_html(cc['Customer'])}</span>"
                    f"{st_badge}</div>",
                    unsafe_allow_html=True
                )
                st.caption(
                    f"{cc['Target_PPIC_Info']}"
                    f"📦 **{cc['Item']} Jenis Item** ({cc['Lot']} Lot)  |  "
                    f"Total Plot: **{cc['Total_Slot']} Palet/Slot** "
                    f"(✅ {cc['Approved']} Approved • ⏳ {cc['Pending']} Pending • ⏭️ {cc['Skipped']} Skipped)"
                )
                if st.button("🔬 Periksa & Approve QC ➔", type="primary", use_container_width=True, key=f"btn_pilih_cust_{idx_c}"):
                    st.session_state.qc_jadwal_pilih = pilih_jadwal
                    st.session_state.qc_customer_pilih = cc["Customer"]
                    st.session_state.slide = 2
                    st.rerun()

# ==========================================================
# SLIDE 2: APPROVAL QC PER LOT UNTUK CUSTOMER / POOL TERPILIH
# ==========================================================
elif st.session_state.slide == 2:
    jk_aktif = st.session_state.qc_jadwal_pilih
    cust_aktif = st.session_state.qc_customer_pilih
    pool_recipients = core.parse_pool_recipients(cust_aktif)
    is_pool_mode = len(pool_recipients) >= 2

    c_nav1, c_nav2 = st.columns([1.2, 1])
    with c_nav1:
        if st.button("🔙 GANTI CUSTOMER / JADWAL", use_container_width=True):
            st.session_state.slide = 1
            st.rerun()
    with c_nav2:
        if st.button("🔄 Refresh Status", use_container_width=True):
            reset_qc_cache()
            st.rerun()

    st.markdown("### 🔬 Verifikasi & Release QC")
    st.info(f"📅 **Jadwal Kirim:** `{jk_aktif}`  \n🏢 **Target Penerima:** **{cust_aktif}**")

    if is_pool_mode:
        st.caption(
            f"🔀 **Mode Pengiriman Pool ({len(pool_recipients)} Penerima):** `{', '.join(pool_recipients)}`. "
            "Tentukan peruntukan penerima & syarat khusus release (jika ada) pada setiap lot sebelum Approve."
        )

    df_target = df_plotted[
        (df_plotted["Jadwal Kirim"] == jk_aktif) &
        (df_plotted["Target Penerima"] == cust_aktif)
    ].copy() if not df_plotted.empty else pd.DataFrame()

    if df_target.empty:
        st.warning("⚠️ Data plotting untuk jadwal ini sudah tidak ditemukan (kemungkinan sudah diturunkan ke Staging atau dibatalkan PPIC).")
    else:
        daftar_grup = []
        for (pn_v, nama_v, lot_v), grp in df_target.groupby(["Part Number", "Nama Produk", "Lot Number"]):
            pn_str = core.clean_str(pn_v).upper()
            nama_str = core.clean_str(nama_v)
            lot_str = core.clean_str(lot_v)

            is_pec_mask = grp["Keterangan"].str.contains("Pecahan|Eceran", case=False, na=False)
            jml_p = int((~is_pec_mask).sum())
            jml_d = sum(core.parse_keterangan(k)[0] for k in grp.loc[is_pec_mask, "Keterangan"])

            lokasi_list = sorted(set(f"{r['Kolom_Clean']}-{int(r['Baris_Int'])}" for _, r in grp.iterrows()))
            raw_qc_vals = [q for q in grp["Approval QC"].unique() if q]
            raw_qc_str = raw_qc_vals[0] if raw_qc_vals else ""

            parsed_qc = core.parse_qc_detail_label(raw_qc_str)

            daftar_grup.append({
                "Part Number": pn_str,
                "Nama Produk": nama_str,
                "Lot Number": lot_str,
                "FIFO_Key": core.parse_fifo_key(lot_str),
                "Pallet": jml_p,
                "Pecahan": jml_d,
                "Satuan": core.get_satuan_kemasan(pn_str),
                "Lokasi": ", ".join(lokasi_list),
                "Status_QC": parsed_qc["status"],
                "Peruntukan_QC": parsed_qc["peruntukan"],
                "Raw_QC": raw_qc_str,
                "Catatan_QC": parsed_qc["catatan"]
            })

        df_grup_qc = pd.DataFrame(daftar_grup).sort_values(
            by=["FIFO_Key", "Part Number", "Lot Number"],
            ascending=[True, True, True]
        ).reset_index(drop=True)

        # --- TOMBOL APPROVE MASSAL 1 KLIK (UNTUK LOT YANG MASIH PENDING) ---
        df_pending_only = df_grup_qc[df_grup_qc["Status_QC"] == "PENDING"]
        if not df_pending_only.empty:
            with st.container(border=True):
                st.markdown(f"⚡ **Approval Cepat ({len(df_pending_only)} Lot Menunggu QC)**")

                peruntukan_massal_str = ""
                sel_pool_massal = list(pool_recipients)
                if is_pool_mode:
                    sel_pool_massal = st.multiselect(
                        "🎯 Peruntukan Penerima (Massal):",
                        options=pool_recipients,
                        default=pool_recipients,
                        key="pool_massal_sel"
                    )
                    peruntukan_massal_str = format_peruntukan_pool(sel_pool_massal, pool_recipients)

                cat_massal = st.text_input(
                    "📋 Syarat Khusus / Catatan Release Massal (Opsional):",
                    placeholder="Cth: CoA & Dimensi OK untuk semua penerima / Wajib pisah palet atas",
                    key="cat_qc_massal"
                )
                if st.button(f"✅ APPROVE SEMUA LOT PENDING ({len(df_pending_only)} LOT)", type="primary", use_container_width=True):
                    if is_pool_mode and not sel_pool_massal:
                        st.error("⚠️ Pilih minimal 1 penerima pool untuk Approval Massal!")
                    else:
                        with st.spinner("Menyimpan Approval QC untuk seluruh lot pending..."):
                            ringkas_tele = []
                            pn_approved_set = set()
                            for _, rp in df_pending_only.iterrows():
                                core.update_qc_slot_terplot(
                                    jk_aktif, cust_aktif,
                                    rp["Part Number"], rp["Lot Number"],
                                    "APPROVED", st.session_state.operator,
                                    catatan_qc=cat_massal,
                                    peruntukan_qc=peruntukan_massal_str
                                )
                                pn_approved_set.add(rp["Part Number"])
                                pec_t = f" + {rp['Pecahan']} {rp['Satuan']}" if rp["Pecahan"] > 0 else ""
                                ket_lg = f"Customer: {cust_aktif} ({jk_aktif}) | QC: {st.session_state.operator} | Rak: {rp['Lokasi']}"
                                if peruntukan_massal_str:
                                    ket_lg += f" | Untuk: {peruntukan_massal_str}"
                                if cat_massal.strip():
                                    ket_lg += f" | Syarat/Catatan: {cat_massal.strip()}"
                                core.catat_log_mutasi(
                                    "APPROVAL QC (APPROVED)", rp["Lokasi"], "LOT",
                                    rp["Nama Produk"], rp["Part Number"], rp["Lot Number"],
                                    rp["Pallet"], rp["Pecahan"], 0, ket_lg
                                )
                                tag_u_tele = f" [{core.escape_html(peruntukan_massal_str)}]" if peruntukan_massal_str else ""
                                ringkas_tele.append(
                                    f"• <code>{core.escape_html(rp['Lot Number'])}</code> — {core.escape_html(rp['Nama Produk'])} "
                                    f"({rp['Pallet']}P{pec_t} | Rak {core.escape_html(rp['Lokasi'])}){tag_u_tele}"
                                )

                            for pn_ap in pn_approved_set:
                                sinkronkan_status_qc_ke_jadwal_db(
                                    jk_aktif, cust_aktif, pn_ap, "QC_APPROVED", cat_massal.strip()
                                )

                            pesan_tele = (
                                f"✅ <b>BULK APPROVAL QC (RELEASE) - RACK NAVIGATOR</b>\n"
                                f"━━━━━━━━━━━━━━━━━━\n"
                                f"📅 <b>Jadwal Kirim:</b> {core.escape_html(jk_aktif)}\n"
                                f"🏢 <b>Customer:</b> {core.escape_html(cust_aktif)}\n"
                                f"🔬 <b>Petugas QC:</b> {core.escape_html(st.session_state.operator)}\n"
                                f"🟢 <b>Status:</b> <b>APPROVED ({len(df_pending_only)} LOT SIAP TURUN)</b>\n"
                            )
                            if peruntukan_massal_str:
                                pesan_tele += f"🎯 <b>Peruntukan:</b> <b>{core.escape_html(peruntukan_massal_str)}</b>\n"
                            pesan_tele += "📋 <b>Rincian:</b>\n" + "\n".join(ringkas_tele) + "\n"
                            if cat_massal.strip():
                                pesan_tele += f"📝 <b>Syarat Khusus QC:</b> <i>{core.escape_html(cat_massal.strip())}</i>\n"
                            core.kirim_notif_telegram(pesan_tele)

                            reset_qc_cache()
                            st.toast(f"Semua {len(df_pending_only)} Lot APPROVED untuk {cust_aktif}!", icon="✅")
                            st.rerun()

        st.divider()
        st.markdown("**Daftar Lot Ter-plot (Urutan Strict FIFO):**")

        for idx, r in df_grup_qc.iterrows():
            pn_now = r["Part Number"]
            nama_now = r["Nama Produk"]
            lot_now = r["Lot Number"]
            st_qc = r["Status_QC"]
            pec_txt = f" + {r['Pecahan']} {r['Satuan']}" if r["Pecahan"] > 0 else ""

            with st.container(border=True):
                if st_qc == "APPROVED":
                    badge_html = "<span style='background:#10B981;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>✅ APPROVED QC</span>"
                elif st_qc == "SKIPPED":
                    badge_html = "<span style='background:#D97706;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>⏭️ SKIPPED QC</span>"
                else:
                    badge_html = "<span style='background:#F59E0B;color:black;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>⏳ MENUNGGU QC</span>"

                st.markdown(
                    f"<div style='display:flex;justify-content:space-between;align-items:center;'>"
                    f"<span style='font-size:18px;font-weight:bold;'>#{idx+1}  🏷️ Lot: <code>{lot_now}</code></span>"
                    f"{badge_html}</div>",
                    unsafe_allow_html=True
                )
                st.markdown(f"📦 **{core.format_nama_warna_bold(nama_now)}** (`{pn_now}`)", unsafe_allow_html=True)
                st.markdown(f"📊 **Qty Plot:** {r['Pallet']} Palet{pec_txt}  |  📍 **Lokasi Rak:** `{r['Lokasi']}`")

                if r["Peruntukan_QC"]:
                    st.markdown(f"🎯 **Peruntukan Terpilih:** `{r['Peruntukan_QC']}`")
                if r["Catatan_QC"]:
                    lbl_cat = "Syarat Khusus Release" if st_qc == "APPROVED" else "Catatan / Alasan QC"
                    st.markdown(f"📋 **{lbl_cat}:** *{r['Catatan_QC']}*")
                if r["Raw_QC"]:
                    st.caption(f"Log Status: {r['Raw_QC']}")

                # Pilihan Penerima jika Mode Pool (misal TRMS A / TRMS B / Semua)
                peruntukan_lot_str = ""
                sel_pool_lot = list(pool_recipients)
                if is_pool_mode:
                    def_sel_pool = parse_default_selected_pool(r["Peruntukan_QC"], pool_recipients)
                    sel_pool_lot = st.multiselect(
                        "🎯 Peruntukan Penerima Lot Ini (Boleh 1 tujuan atau semua):",
                        options=pool_recipients,
                        default=def_sel_pool,
                        key=f"pool_sel_{jk_aktif}_{cust_aktif}_{pn_now}_{lot_now}_{idx}"
                    )
                    peruntukan_lot_str = format_peruntukan_pool(sel_pool_lot, pool_recipients)

                wajib_syarat_approve = st.checkbox(
                    "⚠️ Lot ini memiliki syarat khusus saat muat/kirim (Wajib isi keterangan di bawah)",
                    value=bool(st_qc == "APPROVED" and r["Catatan_QC"]),
                    key=f"chk_syarat_{jk_aktif}_{cust_aktif}_{pn_now}_{lot_now}_{idx}"
                )

                cat_input = st.text_input(
                    "📋 Syarat Khusus Release (jika Approve) / Alasan Wajib (jika SKIP):",
                    value=r["Catatan_QC"],
                    placeholder="Cth Approve: Pisahkan palet atas / Wajib CoA | Wajib diisi jika SKIP",
                    key=f"note_qc_{jk_aktif}_{cust_aktif}_{pn_now}_{lot_now}_{idx}"
                )

                c_b1, c_b2, c_b3 = st.columns([1.6, 1.4, 1.1])
                with c_b1:
                    if st.button("✅ APPROVE", type="primary", use_container_width=True, key=f"app_btn_{pn_now}_{lot_now}_{idx}"):
                        cat_clean_app = cat_input.strip()
                        if is_pool_mode and not sel_pool_lot:
                            st.error("⚠️ Pilih minimal 1 penerima pool untuk lot ini sebelum Approve!")
                        elif wajib_syarat_approve and not cat_clean_app:
                            st.error("⚠️ Anda mencentang 'Syarat khusus', silakan isi keterangannya terlebih dahulu!")
                        else:
                            with st.spinner("Menyimpan approval QC..."):
                                core.update_qc_slot_terplot(
                                    jk_aktif, cust_aktif, pn_now, lot_now,
                                    "APPROVED", st.session_state.operator,
                                    catatan_qc=cat_clean_app,
                                    peruntukan_qc=peruntukan_lot_str
                                )
                                sinkronkan_status_qc_ke_jadwal_db(
                                    jk_aktif, cust_aktif, pn_now, "QC_APPROVED", cat_clean_app
                                )
                                ket_log = f"Customer: {cust_aktif} ({jk_aktif}) | QC: {st.session_state.operator} | Rak: {r['Lokasi']}"
                                if peruntukan_lot_str:
                                    ket_log += f" | Untuk: {peruntukan_lot_str}"
                                if cat_clean_app:
                                    ket_log += f" | Syarat/Catatan: {cat_clean_app}"
                                core.catat_log_mutasi(
                                    "APPROVAL QC (APPROVED)", r["Lokasi"], "LOT",
                                    nama_now, pn_now, lot_now, r["Pallet"], r["Pecahan"], 0, ket_log
                                )
                                pesan_tele = (
                                    f"✅ <b>APPROVAL QC (RELEASE) - RACK NAVIGATOR</b>\n"
                                    f"━━━━━━━━━━━━━━━━━━\n"
                                    f"📅 <b>Jadwal Kirim:</b> {core.escape_html(jk_aktif)}\n"
                                    f"🏢 <b>Customer:</b> {core.escape_html(cust_aktif)}\n"
                                    f"📦 <b>Item:</b> {core.escape_html(nama_now)}\n"
                                    f"🏷️ <b>Lot:</b> <code>{core.escape_html(lot_now)}</code>\n"
                                    f"📊 <b>Qty Plot:</b> {r['Pallet']} Palet{pec_txt} (Rak: {core.escape_html(r['Lokasi'])})\n"
                                    f"🟢 <b>Status:</b> <b>APPROVED (BOLEH OUTBOUND)</b>\n"
                                )
                                if peruntukan_lot_str:
                                    pesan_tele += f"🎯 <b>Peruntukan:</b> <b>{core.escape_html(peruntukan_lot_str)}</b>\n"
                                pesan_tele += f"🔬 <b>Petugas QC:</b> {core.escape_html(st.session_state.operator)}\n"
                                if cat_clean_app:
                                    pesan_tele += f"📝 <b>Syarat Khusus QC:</b> <i>{core.escape_html(cat_clean_app)}</i>\n"
                                core.kirim_notif_telegram(pesan_tele)

                                reset_qc_cache()
                                st.toast(f"Lot {lot_now} APPROVED!", icon="✅")
                                st.rerun()

                with c_b2:
                    if st.button("⏭️ SKIP", use_container_width=True, key=f"skip_btn_{pn_now}_{lot_now}_{idx}"):
                        alasan_skip_clean = cat_input.strip()
                        if not alasan_skip_clean:
                            st.error("⚠️ Alasan SKIP wajib diisi oleh QC sebelum melewati lot ini!")
                        else:
                            with st.spinner("Menyimpan status SKIP & mengalihkan plot ke FIFO berikutnya..."):
                                core.update_qc_slot_terplot(
                                    jk_aktif, cust_aktif, pn_now, lot_now,
                                    "SKIPPED", st.session_state.operator,
                                    catatan_qc=alasan_skip_clean,
                                    peruntukan_qc=""
                                )
                                sub_res = core.auto_substitusi_fifo_skip(
                                    jk_aktif, cust_aktif, pn_now, lot_now, alasan_skip=alasan_skip_clean
                                )

                                status_jadwal_skip = (
                                    "QC_SHORTAGE"
                                    if (sub_res["kurang_utuh"] > 0 or sub_res["kurang_pecahan"] > 0)
                                    else "QC_SUBSTITUTED"
                                )
                                sinkronkan_status_qc_ke_jadwal_db(
                                    jk_aktif, cust_aktif, pn_now, status_jadwal_skip, alasan_skip_clean
                                )

                                ket_log = (
                                    f"Customer: {cust_aktif} ({jk_aktif}) | QC: {st.session_state.operator} | "
                                    f"Rak: {r['Lokasi']} | Alasan Skip: {alasan_skip_clean}"
                                )
                                core.catat_log_mutasi(
                                    "APPROVAL QC (SKIPPED)", r["Lokasi"], "LOT",
                                    nama_now, pn_now, lot_now, r["Pallet"], r["Pecahan"], 0, ket_log
                                )

                                ganti_lines_tele = []
                                for pg in sub_res["pengganti_list"]:
                                    pec_pg = f" + {pg['Dus']} {pg['Satuan']}" if pg["Dus"] > 0 else ""
                                    core.catat_log_mutasi(
                                        "AUTO-SUBSTITUSI FIFO (SKIP QC)", pg["Lokasi"], "LOT",
                                        nama_now, pn_now, pg["Lot Number"], pg["Pallet"], pg["Dus"], 0,
                                        f"Ganti Lot SKIP {lot_now} ({alasan_skip_clean}) -> {pg['Lot Number']} ({cust_aktif} | {jk_aktif})"
                                    )
                                    ganti_lines_tele.append(
                                        f"• Rak <b>{core.escape_html(pg['Lokasi'])}</b> | "
                                        f"Lot <code>{core.escape_html(pg['Lot Number'])}</code>: "
                                        f"<b>{pg['Pallet']}P{pec_pg}</b> ({pg['QC_Status']})"
                                    )

                                pesan_tele = (
                                    f"⏭️ <b>SKIP QC & AUTO-SUBSTITUSI FIFO - RACK NAVIGATOR</b>\n"
                                    f"━━━━━━━━━━━━━━━━━━\n"
                                    f"📅 <b>Jadwal Kirim:</b> {core.escape_html(jk_aktif)}\n"
                                    f"🏢 <b>Customer:</b> {core.escape_html(cust_aktif)}\n"
                                    f"📦 <b>Item:</b> {core.escape_html(nama_now)}\n"
                                    f"🏷️ <b>Lot Di-Skip:</b> <code>{core.escape_html(lot_now)}</code> "
                                    f"({r['Pallet']} Palet{pec_txt} | Rak: {core.escape_html(r['Lokasi'])})\n"
                                    f"🔬 <b>Petugas QC:</b> {core.escape_html(st.session_state.operator)}\n"
                                    f"📝 <b>Alasan Skip QC:</b> <i>{core.escape_html(alasan_skip_clean)}</i>\n"
                                )
                                if ganti_lines_tele:
                                    pesan_tele += (
                                        f"🔄 <b>Pengganti Otomatis (Strict FIFO):</b>\n"
                                        + "\n".join(ganti_lines_tele) + "\n"
                                    )
                                if sub_res["kurang_utuh"] > 0 or sub_res["kurang_pecahan"] > 0:
                                    pesan_tele += (
                                        f"⚠️ <b>Kekurangan Stok Bebas:</b> {sub_res['kurang_utuh']} Palet"
                                        + (f" + {sub_res['kurang_pecahan']} {r['Satuan']}" if sub_res["kurang_pecahan"] > 0 else "")
                                        + "\n"
                                    )
                                core.kirim_notif_telegram(pesan_tele)

                                reset_qc_cache()
                                if ganti_lines_tele:
                                    st.toast(
                                        f"Lot {lot_now} di-SKIP & otomatis diganti {len(ganti_lines_tele)} lot FIFO!",
                                        icon="🔄"
                                    )
                                else:
                                    st.toast(f"Lot {lot_now} di-SKIP (tidak ada stok bebas pengganti).", icon="⏭️")
                                st.rerun()

                with c_b3:
                    if st_qc != "PENDING":
                        if st.button("🔄 Reset", use_container_width=True, key=f"rst_btn_{pn_now}_{lot_now}_{idx}"):
                            core.update_qc_slot_terplot(
                                jk_aktif, cust_aktif, pn_now, lot_now,
                                "PENDING", st.session_state.operator, "", ""
                            )
                            sinkronkan_status_qc_ke_jadwal_db(
                                jk_aktif, cust_aktif, pn_now, "PLOTTED", ""
                            )
                            reset_qc_cache()
                            st.toast(f"Status QC Lot {lot_now} direset.", icon="🔄")
                            st.rerun()

        # --- TABEL REKAP RESMI QC (SIAP SCREENSHOT & UNDUH CSV) ---
        st.divider()
        st.subheader("📋 Rekap Status Release QC (Siap Screenshot / Arsip)")
        st.caption(f"Jadwal Kirim: **{jk_aktif}** | Customer: **{cust_aktif}** | Dicetak: {get_waktu_jkt_str()}")

        df_rekap_view = df_grup_qc[[
            "Lokasi", "Part Number", "Nama Produk", "Lot Number", "Pallet", "Pecahan",
            "Status_QC", "Peruntukan_QC", "Catatan_QC"
        ]].rename(columns={
            "Pallet": "Palet Utuh",
            "Pecahan": "Pecahan (Dus/Sak)",
            "Status_QC": "Status QC",
            "Peruntukan_QC": "Peruntukan Penerima",
            "Catatan_QC": "Syarat Khusus / Alasan QC"
        })
        st.dataframe(df_rekap_view, hide_index=True, use_container_width=True)

        csv_buf = io.StringIO()
        df_rekap_view.to_csv(csv_buf, index=False, sep=";")
        st.download_button(
            label="⬇️ Unduh Laporan Release QC (CSV)",
            data=csv_buf.getvalue(),
            file_name=f"Release_QC_{jk_aktif.replace('-', '')}_{re.sub(r'[^A-Za-z0-9]+', '_', cust_aktif)}.csv",
            mime="text/csv",
            use_container_width=True
        )
