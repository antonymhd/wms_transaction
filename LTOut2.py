import catatan_error as _err
import time
# LTOut2.py
import copy
import json
import re
from datetime import datetime, timedelta, timezone
import pandas as pd
import streamlit as st
import aturan_kemasan as _ak
import aturan_ambil as _ambil
import plot_jadwal as _plot
import hold_lot as _hold
from supabase import Client, create_client
import wms_core as core
from wms_core.db_store import (
    _sync_lorong_to_supabase, ambil_isi_lorong, hapus_draft_inbound, muat_draft_inbound, sidik_lorong,
    siapkan_undo_lorong, tulis_baris_log,
)
from wms_core.ui import render_alur_inbound_terpadu, render_pemilihan_produk

st.set_page_config(
    page_title="Outbound",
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
TBL_STOK_RAK = "uji_coba_rak"
TBL_JADWAL_PENGIRIMAN = "jadwal_pengiriman"
TBL_LOG_MUTASI = "log_mutasi_rak"
KOLOM_RACKING_AG = ["A", "B", "C", "D", "E", "F", "G"]

df_master = core.load_master_data()

DEFAULT_STATE = {
    'slide': 0,
    'mode_transaksi': "OUTBOUND_PLOT",
    'operator': None,
    'undo_record': None,
    'ltout2_undo_payload': None,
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
        st.session_state[k] = copy.deepcopy(v)

RESET_KEYS_ALL = [
    'out_jadwal_pilih',
    'out_customer_pilih',
    'out_last_summary',
    'ltout2_undo_payload',
    'outbound_draft',
    '_last_out_draft_sig',
    '_auto_alloc_sig_map',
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


@st.cache_resource
def init_supabase_ltout2() -> Client:
    if "supabase" in st.secrets:
        url = st.secrets["supabase"]["url"]
        key = st.secrets["supabase"]["key"]
    elif "connections" in st.secrets and "supabase" in st.secrets["connections"]:
        url = st.secrets["connections"]["supabase"]["SUPABASE_URL"]
        key = st.secrets["connections"]["supabase"]["SUPABASE_KEY"]
    else:
        url = st.secrets["SUPABASE_URL"]
        key = st.secrets["SUPABASE_KEY"]
    return create_client(str(url).strip().rstrip("/"), str(key).strip())


supabase = init_supabase_ltout2()


def pindah_slide(tujuan):
    st.session_state.slide = tujuan


def safe_float(val, default=0.0) -> float:
    if val is None or isinstance(val, bool):
        return float(default)
    num = pd.to_numeric(val, errors="coerce")
    return float(default) if pd.isna(num) else float(num)


def safe_int(val, default=0) -> int:
    return int(round(safe_float(val, float(default))))


def parse_json_list(val) -> list:
    """Membaca kolom jsonb atau text JSON menjadi list Python secara aman."""
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return []
    if isinstance(val, list):
        return copy.deepcopy(val)
    if isinstance(val, dict):
        return [copy.deepcopy(val)]
    s = core.clean_str(val)
    if not s:
        return []
    try:
        parsed = json.loads(s)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict):
            return [parsed]
    except Exception:
        pass
    return []


def parse_tag_campur_2_lot(catatan_str: str) -> list:
    """Mengekstrak komposisi [(lot_lama, qty_lama), (lot_baru, qty_baru)] dari tag `[CAMPUR 2 LOT: ...]`."""
    s = core.clean_str(catatan_str)
    if not s:
        return []
    # Format standar: [CAMPUR 2 LOT: A=x + B=y]; format lama hasil inbound: [CAMPUR 2 LOT: A=x | B=y]
    m = re.search(r'\[CAMPUR\s*2\s*LOT\s*:\s*([^\]]+)\]', s, flags=re.IGNORECASE)
    if not m:
        return []
    hasil = []
    for seg in re.split(r'\s*[|+]\s*', m.group(1)):
        if "=" in seg:
            lot_part, qty_part = seg.rsplit("=", 1)
            lot_c = core.clean_str(lot_part)
            if lot_c:
                hasil.append((lot_c, safe_int(qty_part, 0)))
    return hasil


def strip_tag_campur_2_lot(catatan_str: str) -> str:
    """Menghapus tag `[CAMPUR 2 LOT: ...]` dari teks catatan rak."""
    s = core.clean_str(catatan_str)
    if not s:
        return ""
    cleaned = re.sub(r'\[CAMPUR 2 LOT:[^\]]+\]', '', s, flags=re.IGNORECASE)
    return re.sub(r'\s*\|\s*\|\s*', ' | ', cleaned).strip(" |").strip()


def extract_oke_sortir_entries(catatan_str: str) -> list:
    """
    Mem-parsing tag `[OKE SORTIR: X dus/sak | Lot: Y]` yang disisipkan oleh RQC
    dari kolom `catatan` tabel `jadwal_pengiriman`.
    """
    s = core.clean_str(catatan_str)
    if not s:
        return []
    raw_tags = re.findall(r'\[OKE SORTIR:[^\]]+\]', s, flags=re.IGNORECASE)
    entries = []
    for tag in raw_tags:
        m_detail = _plot.baca_tag_luar_rak(tag)
        if m_detail:
            e_t = m_detail[0]
            label_clean = (
                (f"{e_t['qty']} {e_t['satuan'].title()}" if not _plot.is_skip_luar(e_t) else "🚫 SKIP QC")
                + (f" @{e_t['area']}" if e_t["area"] else "")
                + (f" (Lot: {e_t['lot']})" if e_t["lot"] != "-" else "")
            )
            entries.append({
                "raw": tag,
                "qty": e_t["qty"],
                "satuan": e_t["satuan"],
                "lot": e_t["lot"],
                "area": e_t["area"],
                "qc": e_t["qc"],
                "label": label_clean,
            })
        else:
            clean_inner = tag.strip("[]")
            entries.append({
                "raw": tag,
                "qty": 0,
                "satuan": "dus",
                "lot": "-",
                "label": clean_inner,
            })
    return entries


def kumpulkan_oke_sortir_customer(df_jadwal_sub: pd.DataFrame) -> list:
    """
    Mengumpulkan seluruh item Luar Rak (tag `[OKE SORTIR: ...]` dari PPIC/rx_2d) milik satu customer
    pada jadwal kirim tertentu. Setiap item diberi `Ref` unik (Jadwal ID + urutan tag) agar
    pencatatan KELUAR-nya tidak dobel saat customer dimuat lebih dari 1 truk.
    """
    if df_jadwal_sub is None or df_jadwal_sub.empty or "Catatan" not in df_jadwal_sub.columns:
        return []
    hasil = []
    for _, jr in df_jadwal_sub.iterrows():
        entries = extract_oke_sortir_entries(jr.get("Catatan", ""))
        if not entries:
            continue
        pn = core.clean_str(jr.get("Part Number")).upper()
        nm = core.clean_str(jr.get("Nama Produk")) or pn
        j_id = jr.get("id")
        for idx_t, ent in enumerate(entries, start=1):
            hasil.append({
                "Part Number": pn,
                "Nama Produk": nm,
                "Qty": ent["qty"],
                "Satuan": ent["satuan"],
                "Lot Number": ent["lot"],
                "Label": ent["label"],
                "Mode": _plot.baca_mode(jr.get("Catatan", "")),
                "Area": ent.get("area", ""),
                "QC": ent.get("qc", ""),
                "Raw": ent["raw"],
                "Jadwal ID": j_id,
                "Ref": f"REF:J{j_id}-T{idx_t}" if j_id is not None else "",
            })
    return hasil


JENIS_LOG_LUAR_RAK = "OUTBOUND PENGIRIMAN (LUAR RAK)"


def tampilkan_catatan_qc(df_jadwal: pd.DataFrame, jk: str, cust: str):
    """Instruksi muat dari QC untuk customer ini (dibaca sebelum memuat)."""
    if df_jadwal is None or df_jadwal.empty or "Catatan" not in df_jadwal.columns:
        return
    sub = df_jadwal[(df_jadwal["Jadwal Kirim"] == jk) & (df_jadwal["Target Penerima"] == cust)
                    & (~df_jadwal["Status"].astype(str).str.upper().isin(["CANCELLED", "BATAL"]))]
    baris = [(core.clean_str(r["Nama Produk"]), _plot.baca_catatan_qc(r["Catatan"])) for _, r in sub.iterrows()]
    baris = [b for b in baris if b[1]]
    if baris:
        st.warning("📝 **Catatan QC**\n\n" + "\n".join(f"- {nm}: **{isi}**" for nm, isi in baris))


def simpan_verifikasi_qc_lisan(items: list, nama_qc: str, operator_name: str) -> int:
    """
    QC sudah memeriksa barang luar rak tetapi belum menekan Approve di aplikasi QC: operator mencatat nama QC-nya.
    Tag di jadwal menjadi approved sesuai jumlah jadwal dengan keterangan "lisan". Return jumlah barang yang tersimpan.
    """
    nama = re.sub(r"[\[\]|()]", " ", core.clean_str(nama_qc)).strip()
    stempel = f"{nama} {datetime.now(ZONA_WIB).strftime('%d/%m %H:%M')} - lisan, dicatat {core.clean_str(operator_name)}"
    n = 0
    for it in items:
        res = (supabase.table(TBL_JADWAL_PENGIRIMAN).select("id,catatan,qty_pallet,qty_pecahan,status")
               .eq("id", it["Jadwal ID"]).execute())
        row = (res.data or [{}])[0]
        cat = core.clean_str(row.get("catatan"))
        if it["Raw"] not in cat:
            continue  # QC baru saja memutuskan sendiri di aplikasinya: keputusan QC yang berlaku
        tag = _plot.baca_tag_luar_rak(it["Raw"])[0]
        cat_baru = cat.replace(
            it["Raw"], _plot.buat_tag_luar_rak(tag["qty"], tag["satuan"], tag["lot"], tag["area"], stempel), 1)
        payload = {"catatan": cat_baru, "updated_at": datetime.now(timezone.utc).isoformat()}
        tanpa_rak = not (safe_int(row.get("qty_pallet"), 0) or safe_int(row.get("qty_pecahan"), 0))
        if (tanpa_rak and core.clean_str(row.get("status")).upper() not in ("COMPLETED", "CANCELLED", "BATAL")
                and all(t["qc"] for t in _plot.baca_tag_luar_rak(cat_baru))):
            payload["status"] = "QC_APPROVED"
        supabase.table(TBL_JADWAL_PENGIRIMAN).update(payload).eq("id", it["Jadwal ID"]).execute()
        n += 1
    return n
POLA_LOT_BAKU = re.compile(r'^[1-6][A-D][1-3]\d{6}$')


@st.cache_data(ttl=120, show_spinner=False)
def lot_riwayat_hold_item(part_number: str) -> list:
    """Lot item ini yang pernah keluar ke HOLD QC (60 hari) -> pilihan cepat lot barang Oke Sortir."""
    pn = core.clean_str(part_number).upper()
    if not pn:
        return []
    try:
        batas = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        res = (
            supabase.table(TBL_LOG_MUTASI).select("lot_number")
            .eq("part_number", pn).ilike("jenis_transaksi", "%HOLD QC%").eq("arus", "KELUAR")
            .gte("waktu_transaksi", batas).order("waktu_transaksi", desc=True).limit(50).execute()
        )
    except Exception:
        return []
    hasil = []
    for r in (res.data or []):
        for l_p in core.clean_str(r.get("lot_number")).split("+"):
            l_p = re.sub(r"\s+", "", l_p).upper()
            if l_p and l_p != "-" and l_p not in hasil:
                hasil.append(l_p)
    return hasil


def cek_ref_luar_rak_tercatat(refs: list) -> set:
    """Mengembalikan kumpulan `Ref` luar rak yang sudah pernah dicatat KELUAR (dan belum di-undo)."""
    refs_valid = [r for r in refs if r]
    if not refs_valid:
        return set()
    sudah = set()
    try:
        res = (
            supabase.table(TBL_LOG_MUTASI)
            .select("detail_sistem")
            .eq("jenis_transaksi", JENIS_LOG_LUAR_RAK)
            .like("detail_sistem", "%REF:J%")
            .order("id", desc=True)
            .limit(2000)
            .execute()
        )
        for r in (res.data or []):
            det = core.clean_str(r.get("detail_sistem"))
            for ref in refs_valid:
                if f"{ref} " in f"{det} ":
                    sudah.add(ref)
    except Exception:
        pass
    return sudah


# ==========================================================
# SISIPAN HASIL PRODUKSI BARU (BARANG FRESH, BELUM MASUK RAK)
# ==========================================================
# Barang fresh dari produksi yang langsung dimuat untuk menutup kekurangan jadwal.
# Dicatat KELUAR (sumber: Produksi Langsung) + baris di tabel `wms_sisipan_produksi` berstatus
# MENUNGGU_QC. QC meng-approve SUSULAN di RQC; COA lot tsb terkunci sampai di-approve.
TBL_SISIPAN_PRODUKSI = "wms_sisipan_produksi"
JENIS_LOG_PRODUKSI = "OUTBOUND PENGIRIMAN (PRODUKSI LANGSUNG)"
ZONA_WIB = timezone(timedelta(hours=7))


def rakit_lot_produksi(mesin: str, grup: str, shift: str, tgl_prod) -> str:
    """Format lot baku: Mesin(1-6) + Grup(A-D) + Shift(1-3) + DDMMYY. Contoh: 1A1201221."""
    return f"{mesin}{grup}{shift}{tgl_prod.strftime('%d%m%y')}"


def catat_sisipan_produksi(entries: list, jk_aktif: str, cust_aktif: str, operator_name: str) -> tuple:
    """
    entries: [{Part Number, Nama Produk, Kategori, Lot Number, Turun_P, Turun_D, Satuan, Total_Pcs}]
    Return: (log_ids, sisipan_ids). Error tabel belum dibuat -> RuntimeError dengan petunjuk.
    """
    log_ids, sisipan_ids = [], []
    for ent in entries:
        row_ins = {
            "jadwal_kirim": core.clean_str(jk_aktif),
            "target_penerima": core.clean_str(cust_aktif),
            "kategori": core.clean_str(ent.get("Kategori")),
            "part_number": core.clean_str(ent.get("Part Number")).upper(),
            "nama_produk": core.clean_str(ent.get("Nama Produk")),
            "lot_number": core.clean_str(ent.get("Lot Number")),
            "qty_pallet": safe_int(ent.get("Turun_P"), 0),
            "qty_pecahan": safe_int(ent.get("Turun_D"), 0),
            "satuan": core.clean_str(ent.get("Satuan")),
            "total_pcs": safe_int(ent.get("Total_Pcs"), 0),
            "operator": core.clean_str(operator_name),
            "status": "MENUNGGU_QC",
        }
        try:
            res_s = supabase.table(TBL_SISIPAN_PRODUKSI).insert(row_ins).execute()
        except Exception as e_tbl:
            raise RuntimeError(
                f"Tabel `{TBL_SISIPAN_PRODUKSI}` belum siap di Supabase (jalankan setup_sisipan_produksi.sql). Detail: {e_tbl}"
            )
        s_id = (res_s.data or [{}])[0].get("id")
        sisipan_ids.append(s_id)

        sat_k = (core.clean_str(ent.get("Satuan")) or "dus")[0].upper()
        log_id = catat_log_outbound_supabase(
            arus="KELUAR",
            jenis=JENIS_LOG_PRODUKSI,
            kolom="PRODUKSI",
            baris=0,
            produk=ent.get("Nama Produk", ""),
            part_num=ent.get("Part Number", ""),
            no_lot=ent.get("Lot Number", "-"),
            pallet_utuh=safe_int(ent.get("Turun_P"), 0),
            pecahan=safe_int(ent.get("Turun_D"), 0),
            total_pcs=safe_int(ent.get("Total_Pcs"), 0),
            tujuan_kategori=f"OUTBOUND: {cust_aktif}",
            detail_sistem=f"Jadwal {jk_aktif} | Produksi Langsung | [SISIPAN PRODUKSI: S{s_id}] | Menunggu QC",
            operator_name=operator_name,
            keterangan=(
                f"Customer: {cust_aktif} ({jk_aktif}) | Op: {operator_name} | "
                f"Sisipan Hasil Produksi Baru: {safe_int(ent.get('Turun_P'), 0)}P "
                f"{safe_int(ent.get('Turun_D'), 0)}{sat_k} (Lot {ent.get('Lot Number', '-')}) — approval QC menyusul"
            ),
        )
        if log_id is not None:
            log_ids.append(log_id)
            if s_id is not None:
                try:
                    supabase.table(TBL_SISIPAN_PRODUKSI).update({"log_id": log_id}).eq("id", s_id).execute()
                except Exception:
                    pass
    return log_ids, sisipan_ids


def batalkan_sisipan_produksi(sisipan_ids: list):
    """Saat UNDO: sisipan produksi ditandai DIBATALKAN (tidak lagi muncul di antrean approval QC)."""
    ids = [i for i in (sisipan_ids or []) if i is not None]
    if not ids:
        return
    supabase.table(TBL_SISIPAN_PRODUKSI).update({
        "status": "DIBATALKAN",
        "catatan": "Dibatalkan lewat UNDO LTOut2",
    }).in_("id", ids).execute()


# ==========================================================
# RESERVASI OTOMATIS PALET SAAT PICKING LIST DIBUKA (2 FORKLIFT)
# ==========================================================
# Saat forklift membuka picking list customer, palet yang dipilih/direkomendasikan untuknya
# dicatat sementara. Forklift lain (customer lain) melihat stok tsb sebagai "dipesan" dan
# diarahkan ke palet FIFO berikutnya. Dilepas saat KONFIRMASI, saat kembali ke pilih customer,
# atau otomatis kedaluwarsa (BATAS_JAM_RESERVASI).
TBL_RESERVASI_OUTBOUND = "wms_reservasi_outbound"
BATAS_JAM_RESERVASI = 3
SEGARKAN_RESERVASI_MENIT = 15


def muat_reservasi_lain(jk_aktif: str, cust_aktif: str) -> dict:
    """{uid 'Lokasi_PN_Lot': {'units', 'info'}} milik customer LAIN yang masih aktif. Tabel belum ada -> {}."""
    hasil = {}
    try:
        now_iso = datetime.now(timezone.utc).isoformat()
        res = (
            supabase.table(TBL_RESERVASI_OUTBOUND)
            .select("*")
            .gt("expires_at", now_iso)
            .limit(2000)
            .execute()
        )
    except Exception:
        return hasil
    for r in (res.data or []):
        if (core.clean_str(r.get("jadwal_kirim")) == core.clean_str(jk_aktif)
                and core.clean_str(r.get("target_penerima")) == core.clean_str(cust_aktif)):
            continue
        uid = f"{core.clean_str(r.get('lokasi'))}_{core.clean_str(r.get('part_number')).upper()}_{core.clean_str(r.get('lot_number'))}"
        ent = hasil.setdefault(uid, {"units": 0, "info": []})
        ent["units"] += safe_int(r.get("qty_unit"), 0)
        info_r = f"{core.clean_str(r.get('operator'))} ({core.clean_str(r.get('target_penerima'))})"
        if info_r not in ent["info"]:
            ent["info"].append(info_r)
    return hasil


def terapkan_reservasi_ke_stok(df_app: pd.DataFrame, reservasi_lain: dict) -> pd.DataFrame:
    """Mengurangi stok tersedia per lokasi-lot sebesar palet yang sedang dipesan forklift lain."""
    if df_app is None or df_app.empty or not reservasi_lain:
        return df_app
    df_res = df_app.copy()
    df_res["Dipesan_Lain"] = ""
    drop_idx = []
    for idx_r, r in df_res.iterrows():
        uid = f"{r['Lokasi']}_{r['Part Number']}_{r['Lot Number']}"
        resv = reservasi_lain.get(uid)
        if not resv:
            continue
        u_per_p, _, _ = get_konversi_palet_item(r["Part Number"], r.get("Nama Produk", ""))
        if u_per_p > 0:
            tot_u = (int(r["Pallet"]) * u_per_p) + int(r["Dus"])
            sisa_u = max(0, tot_u - int(resv["units"]))
            sisa_p, sisa_d = units_to_pd(sisa_u, u_per_p)
        else:
            sisa_p, sisa_d = max(0, int(r["Pallet"]) - int(resv["units"])), int(r["Dus"])
        if sisa_p <= 0 and sisa_d <= 0:
            drop_idx.append(idx_r)
            continue
        df_res.at[idx_r, "Pallet"] = sisa_p
        df_res.at[idx_r, "Dus"] = sisa_d
        df_res.at[idx_r, "Dipesan_Lain"] = ", ".join(resv["info"])
    return df_res.drop(index=drop_idx)


def simpan_reservasi_picking(jk_aktif: str, cust_aktif: str, operator_name: str, daftar_ambil: list):
    """Mengganti reservasi milik (jadwal, customer) ini dengan pilihan picking terbaru. Gagal -> diam."""
    try:
        supabase.table(TBL_RESERVASI_OUTBOUND).delete().eq(
            "jadwal_kirim", core.clean_str(jk_aktif)
        ).eq("target_penerima", core.clean_str(cust_aktif)).execute()
        exp_iso = (datetime.now(timezone.utc) + timedelta(hours=BATAS_JAM_RESERVASI)).isoformat()
        rows = []
        for it in daftar_ambil:
            u_per_p, _, _ = get_konversi_palet_item(it["Part Number"], it.get("Nama Produk", ""))
            units = (safe_int(it.get("Turun_P"), 0) * u_per_p) + safe_int(it.get("Turun_D"), 0) if u_per_p > 0 else safe_int(it.get("Turun_P"), 0)
            if units <= 0:
                continue
            rows.append({
                "jadwal_kirim": core.clean_str(jk_aktif),
                "target_penerima": core.clean_str(cust_aktif),
                "operator": core.clean_str(operator_name),
                "lokasi": core.clean_str(it.get("Lokasi")),
                "part_number": core.clean_str(it.get("Part Number")).upper(),
                "lot_number": core.clean_str(it.get("Lot Number")),
                "qty_unit": int(units),
                "expires_at": exp_iso,
            })
        if rows:
            supabase.table(TBL_RESERVASI_OUTBOUND).insert(rows).execute()
    except Exception:
        pass


def lepas_reservasi_picking(jk_aktif: str, cust_aktif: str):
    try:
        supabase.table(TBL_RESERVASI_OUTBOUND).delete().eq(
            "jadwal_kirim", core.clean_str(jk_aktif)
        ).eq("target_penerima", core.clean_str(cust_aktif)).execute()
    except Exception:
        pass
    st.session_state.get("_resv_sig_map", {}).pop(f"{jk_aktif}||{cust_aktif}", None)


def susun_pesan_muat(judul: str, cust: str, jk: str, baris_item: list, operator: str, tambahan: list = None, maks: int = 8) -> str:
    """Pesan notifikasi transaksi yang lengkap (markdown, baris dipisah '  \\n'): judul, customer, item per baris, operator."""
    baris = [f"{judul} • 🏢 {cust} • 📅 Jadwal {jk}"]
    baris += [f"• {b}" for b in baris_item[:maks]]
    if len(baris_item) > maks:
        baris.append(f"• … dan {len(baris_item) - maks} baris lainnya")
    baris += list(tambahan or [])
    baris.append(f"👤 {operator}")
    return "  \n".join(baris)


def batalkan_log_transaksi(log_ids: list):
    """
    Saat UNDO: log KELUAR/MASUK milik transaksi yang dibatalkan diubah menjadi arus KOREKSI
    dengan penanda `[DIBATALKAN UNDO]`, sehingga tidak lagi terbaca sebagai pengiriman di
    laporan_pengiriman (COA) dan tidak bisa di-reversal ulang di rx_2d. Jejak audit tetap tersimpan.
    """
    ids = [i for i in (log_ids or []) if i is not None]
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        res = supabase.table(TBL_LOG_MUTASI).select("id,jenis_transaksi").in_("id", chunk).execute()
        for r in (res.data or []):
            jenis_lama = core.clean_str(r.get("jenis_transaksi"))
            if "DIBATALKAN UNDO" in jenis_lama.upper():
                continue
            supabase.table(TBL_LOG_MUTASI).update({
                "arus": "KOREKSI",
                "jenis_transaksi": f"{jenis_lama} [DIBATALKAN UNDO]",
            }).eq("id", r["id"]).execute()


def get_konversi_palet_item(part_num: str, item_name: str = "") -> tuple:
    """
    Membaca struktur Master_Produk.csv:
    - Isi 1 Pallet (pcs) -> total pcs dalam 1 palet (misal 38.400 pcs)
    - Box / Pallet atau Sac / Pallet -> isi pcs dalam 1 dus/sak (misal 3.840 pcs)
    Mengembalikan (unit_per_palet, isi_pal_pcs, pcs_per_unit).
    """
    pn_c = core.clean_str(part_num).upper()
    nm_c = core.clean_str(item_name)
    if df_master.empty:
        return 0, 0, 0

    sub = df_master[df_master['Part Number'].astype(str).str.strip().str.upper() == pn_c]
    if sub.empty and nm_c:
        sub = df_master[df_master['Nama Barang'].astype(str).str.strip() == nm_c]
    if sub.empty:
        return 0, 0, 0

    r = sub.iloc[0]
    isi_pal_pcs = safe_int(r.get('Isi 1 Pallet (pcs)', r.get('Total_Pcs_Pallet', 0)), 0)
    satuan = core.get_satuan_kemasan(pn_c).lower()

    if satuan == "sak":
        pcs_cols = ['Sac / Pallet', 'Sac/Pallet', 'Sak / Pallet', 'Pcs_Per_Sac', 'Sac_Per_Pallet']
    else:
        pcs_cols = ['Box / Pallet', 'Box/Pallet', 'Dus / Pallet', 'Pcs_Per_Box', 'Box_Per_Pallet']

    pcs_pec = 0
    for c_p in pcs_cols:
        if c_p in r.index:
            v_p = safe_int(r.get(c_p), 0)
            if v_p > 0:
                pcs_pec = v_p
                break

    if pcs_pec <= 0:
        for c_alt in ['Box / Pallet', 'Sac / Pallet', 'Pcs_Per_Box', 'Pcs_Per_Sac']:
            if c_alt in r.index:
                v_alt = safe_int(r.get(c_alt), 0)
                if v_alt > 0:
                    pcs_pec = v_alt
                    break

    unit_per_palet = 0
    if isi_pal_pcs > 0 and pcs_pec > 0 and isi_pal_pcs >= pcs_pec:
        unit_per_palet = int(round(isi_pal_pcs / pcs_pec))

    return unit_per_palet, isi_pal_pcs, pcs_pec


def get_konversi_pcs_item(part_num, item_name):
    _, isi_pal, pcs_pec = get_konversi_palet_item(part_num, item_name)
    return isi_pal, pcs_pec


def _parse_single_lot_date_fifo(single_lot: str) -> datetime:
    cleaned = core.clean_str(single_lot)
    if len(cleaned) >= 6:
        date_str = cleaned[-6:]
        shift_char = cleaned[-7] if len(cleaned) >= 7 and cleaned[-7].isdigit() else "9"
        shift_num = int(shift_char)
        try:
            day = int(date_str[0:2])
            month = int(date_str[2:4])
            year = int("20" + date_str[4:6])
            return datetime(year, month, day, hour=shift_num)
        except Exception:
            return datetime(2099, 12, 31, hour=23)
    return datetime(2099, 12, 31, hour=23)


def parse_lot_date_fifo(lot_str: str) -> datetime:
    """Mengurai tanggal & shift lot; untuk palet gabungan 2 lot (`A + B`), mengambil tanggal lot tertua."""
    cleaned = core.clean_str(lot_str)
    if not cleaned:
        return datetime(2099, 12, 31, hour=23)
    parts = [p.strip() for p in cleaned.split("+") if p.strip()]
    if len(parts) > 1:
        return min(_parse_single_lot_date_fifo(p) for p in parts)
    return _parse_single_lot_date_fifo(cleaned)


def parse_keterangan_stok(row_ket):
    ket_str = core.clean_str(row_ket).lower()
    if not ket_str or ket_str in ["nan", "none", "-", "utuh", "full"]:
        return 1, 0, 0
    if not any(k in ket_str for k in ["pecahan", "eceran", "dus", "sak", "impra", "pcs"]):
        return 1, 0, 0

    val_pecahan = 0
    val_eceran = 0

    mp = re.search(r"pecahan\s*:?\s*(\d+)", ket_str)
    if mp:
        val_pecahan += int(mp.group(1))
    else:
        mp_unit = re.search(r"(\d+)\s*(?:dus|box|sak|sac|impraboard|impra)", ket_str)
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


def format_keterangan(pecahan: int, eceran: int) -> str:
    parts = []
    if safe_int(pecahan) > 0:
        parts.append(f"Pecahan: {safe_int(pecahan)} qty")
    if safe_int(eceran) > 0:
        parts.append(f"Eceran: {safe_int(eceran)} pcs")
    return " | ".join(parts)


def parse_approval_qc_meta(app_qc_str: str) -> tuple:
    raw = core.clean_str(app_qc_str)
    upper_raw = raw.upper()
    if upper_raw.startswith("RELEASED QC"):
        parts = [p.strip() for p in raw.split("|")]
        detail_tag = " | ".join(parts[1:]) if len(parts) >= 2 else ""
        pic_matches = re.findall(r"\[([^\]]+)\]", detail_tag)
        pic_info = ", ".join(dict.fromkeys(pic_matches)) if pic_matches else "PIC RQC"
        return True, pic_info, detail_tag
    if upper_raw.startswith("APPROVED"):
        parts = [p.strip() for p in raw.split("|")]
        pic_info = parts[1] if len(parts) >= 2 else ""
        syarat_info = " | ".join(parts[2:]) if len(parts) >= 3 else ""
        return True, pic_info, syarat_info
    return False, "", ""


ALASAN_HOLD_QC = ["Jatuh / peyok", "Kotor", "Kemasan / label rusak", "Lainnya"]


def kunci_hold(jk: str, cust: str, row_uid: str, idx_row) -> dict:
    """Nama isian Hold QC per kartu lot (dibaca juga sebelum alokasi agar pengambilan otomatis menyesuaikan)."""
    dasar = f"{jk}_{cust}_{row_uid}_{idx_row}"
    return {"on": f"hold_on_{dasar}", "p": f"hold_p_{dasar}", "d": f"hold_d_{dasar}",
            "alasan": f"hold_alasan_{dasar}", "ket": f"hold_ket_{dasar}", "qc": f"hold_qc_{dasar}"}


def unit_hold_dari_state(keys: dict, unit_per_palet: int) -> int:
    if not st.session_state.get(keys["on"], False):
        return 0
    p_h = safe_int(st.session_state.get(keys["p"], 0), 0)
    d_h = safe_int(st.session_state.get(keys["d"], 0), 0)
    return (p_h * unit_per_palet) + d_h if unit_per_palet > 0 else p_h


def lokasi_lapangan(lokasi) -> str:
    """'D-18' (format database: Kolom-Baris) -> '18D' (cara tulis di lapangan: baris lalu kolom)."""
    s_lok = core.clean_str(lokasi).upper()
    m_lok = re.match(r'^([A-Z]+)\s*-\s*(\d+)$', s_lok)
    return f"{int(m_lok.group(2))}{m_lok.group(1)}" if m_lok else s_lok


def instruksi_bongkar_lorong(rows_lorong: list) -> dict:
    """
    Instruksi ambil 1 lorong untuk operator: sisi ambil + palet penghalang yang perlu diturunkan dulu.
    rows_lorong: baris scan (dict) lot-lot yang diambil di lorong ini, urut kunjungan.
    Penghalang = palet di sisi ambil sebelum palet pertama yang diambil, bukan milik lot yang diambil.
    """
    if not rows_lorong:
        return {"sisi": "DEPAN", "n": 0, "rincian": "", "teks": ""}
    sisi = core.clean_str(rows_lorong[0].get("Sisi_Ambil")) or "DEPAN"
    isi = rows_lorong[0].get("Isi_Lorong") or []
    diambil = set()
    for r_l in rows_lorong:
        diambil |= {safe_int(x, 0) for x in (r_l.get("Pallets_List") or [])}
    if not diambil or not isi:
        n_blk, rincian = safe_int(rows_lorong[0].get("Terhalang"), 0), ""
    else:
        if sisi == "BELAKANG":
            batas = max(diambil)
            blk = [x for x in isi if safe_int(x[0], 0) > batas and safe_int(x[0], 0) not in diambil]
        else:
            batas = min(diambil)
            blk = [x for x in isi if safe_int(x[0], 0) < batas and safe_int(x[0], 0) not in diambil]
        n_blk = len(blk)
        hit = {}
        for x in blk:
            nm_x = core.clean_str(x[2]) or core.clean_str(x[1])
            hit[nm_x] = hit.get(nm_x, 0) + 1
        rincian = ", ".join(f"{nm} ({q})" if len(hit) > 1 else nm for nm, q in hit.items())
    if n_blk <= 0:
        teks = f"Ambil dari {sisi} · tanpa bongkar"
    else:
        teks = (f"Bongkar {n_blk} palet dari {sisi}" + (f" ({rincian})" if rincian else "")
                + f", ambil, lalu kembalikan {n_blk} palet ke lorong yang sama")
    return {"sisi": sisi, "n": n_blk, "rincian": rincian, "teks": teks}


def susun_laporan_wa(ringkasan: dict) -> str:
    """
    Teks laporan muat untuk grup WA (pengganti caption foto List Stok).
    Istilah lapangan: habis / sisa / tidak aktual; lokasi ditulis 18D; total selalu ditambah.
    """
    jk_w = core.clean_str(ringkasan.get("jadwal_kirim")) or "-"
    cust_w = core.clean_str(ringkasan.get("target_penerima")) or "-"
    lorong_w = ringkasan.get("lorong") or []
    luar_w = ringkasan.get("oke_sortir_items") or []
    ec_w = ringkasan.get("ec_items") or []
    baris = [f"LAPORAN MUAT · {core.clean_str(ringkasan.get('waktu')) or jk_w}", f"Jadwal {jk_w} · {cust_w}"]

    hold_lines = []
    per_item = {}
    for lr in lorong_w:
        per_item.setdefault((lr.get("pn"), lr.get("nama"), lr.get("satuan")), []).append(lr)
    for x in luar_w:
        key_l = next((k for k in per_item if k[0] == x.get("Part Number")), None)
        if key_l is None:
            per_item.setdefault((x.get("Part Number"), x.get("Nama Produk"), x.get("Satuan")), [])

    for (pn_w, nm_w, sat_w), lrs in per_item.items():
        baris.append("")
        baris.append(f"{core.clean_str(nm_w) or pn_w}")
        upp_w, _, _ = get_konversi_palet_item(pn_w, nm_w)
        tot_p, tot_d = 0, 0
        for x in luar_w:
            if x.get("Part Number") == pn_w:
                q_x, p_x = safe_int(x.get("Qty"), 0), safe_int(x.get("P"), 0)
                lot_x = core.clean_str(x.get("Lot Number"))
                baris.append(f"{core.clean_str(x.get('Area')) or 'Luar rak'} : {format_qty_label(p_x, q_x, sat_w)}"
                             + (f" (lot {lot_x})" if lot_x not in ("", "-") else ""))
                tot_p += p_x
                tot_d += q_x
        for lr in lrs:
            ambil_w = format_qty_label(lr.get("ambil_p", 0), lr.get("ambil_d", 0), sat_w) or "0"
            if lr.get("sisa_teks"):
                sisa_w = lr["sisa_teks"]
            elif lr.get("habis"):
                sisa_w = "habis"
            else:
                sisa_w = "sisa " + (format_qty_label(lr.get("sisa_p", 0), lr.get("sisa_d", 0), sat_w) or "0")
                if safe_int(lr.get("lot_lain_p"), 0) > 0 and not (safe_int(lr.get("sisa_p"), 0) or safe_int(lr.get("sisa_d"), 0)):
                    sisa_w = f"sisa {safe_int(lr.get('lot_lain_p'), 0)} Palet lot lain"
            bongkar_w = f", bongkar {lr['bongkar']}P dikembalikan" if safe_int(lr.get("bongkar"), 0) > 0 else ""
            lok_lw = lr.get('lokasi_lapangan') or lokasi_lapangan(lr.get('lokasi'))
            if safe_int(lr.get("ambil_p"), 0) or safe_int(lr.get("ambil_d"), 0):
                baris.append(f"{lok_lw} : {ambil_w} ({sisa_w}{bongkar_w})")
            for h in lr.get("hold") or []:
                hold_lines.append(
                    f"Hold : {lok_lw} lot {core.clean_str(h.get('lot'))} {format_qty_label(h.get('p', 0), h.get('d', 0), sat_w)}"
                    f" ({core.clean_str(h.get('alasan')).lower()})"
                )
            tot_p += safe_int(lr.get("ambil_p"), 0)
            tot_d += safe_int(lr.get("ambil_d"), 0)
        if upp_w > 0:
            tot_p, tot_d = units_to_pd(tot_p * upp_w + tot_d, upp_w)
        baris.append(f"Total : {format_qty_label(tot_p, tot_d, sat_w) or '0'}")

    if hold_lines or ec_w:
        baris.append("")
    baris.extend(hold_lines)
    if ec_w:
        for x in ec_w:
            jenis_w = "kurang" if core.clean_str(x.get("EC_Jenis")).upper() == "KEKURANGAN" else "lebih"
            lok_w = lokasi_lapangan(f"{core.clean_str(x.get('Kolom'))}-{safe_int(x.get('Baris'), 0)}")
            qty_w = format_qty_label(x.get("EC_P", 0), x.get("EC_D", 0), x.get("Satuan", ""))
            baris.append(f"Tidak aktual : {lok_w} lot {core.clean_str(x.get('Lot Number'))} {jenis_w} {qty_w}")
    for nm_b, qty_b in ringkasan.get("belum") or []:
        baris.append(f"Belum dimuat : {nm_b} {qty_b}")
    baris.append("")
    baris.append(f"Operator : {core.clean_str(ringkasan.get('operator')) or '-'}")
    return "\n".join(baris)


def format_qty_label(palet: int, pecahan: int, satuan: str) -> str:
    parts = []
    if palet > 0 or pecahan == 0:
        parts.append(f"{palet} Palet")
    if pecahan > 0:
        parts.append(f"{pecahan} {satuan.title()}")
    return " + ".join(parts)


def _ke_unit(palet: int, pecahan: int, unit_per_palet: int) -> int:
    """Palet + pecahan -> total unit (dus/sak). Tanpa konversi palet: hitung palet saja."""
    return (int(palet) * unit_per_palet) + int(pecahan) if unit_per_palet > 0 else int(palet)


def _cb_sisa_aktual(key_fisik_u, key_chk_take, key_tp, key_td, key_sisa_p, key_sisa_d, unit_per_palet):
    """
    Operator mengisi SISA AKTUAL lot di rak setelah mengambil.
    Fisik lot sebelum diambil = jumlah yang diambil + sisa aktual -> disimpan sebagai acuan selisih.
    """
    ss = st.session_state
    ambil_on = bool(ss.get(key_chk_take, False))
    tp = int(ss.get(key_tp, 0) or 0) if ambil_on else 0
    td = int(ss.get(key_td, 0) or 0) if ambil_on else 0
    sp = int(ss.get(key_sisa_p, 0) or 0)
    sd = int(ss.get(key_sisa_d, 0) or 0)
    ss[key_fisik_u] = _ke_unit(tp, td, unit_per_palet) + _ke_unit(sp, sd, unit_per_palet)


def _cb_reset_fisik(key_fisik_u):
    st.session_state.pop(key_fisik_u, None)


def _fisik_awal_dari_draft(prev_fisik: dict, sys_total_u: int, unit_per_palet: int) -> int:
    """Fisik lot (unit) dari draft lama yang menyimpan selisih Kekurangan/Kelebihan."""
    if not prev_fisik or bool(prev_fisik.get("is_aktual", True)):
        return sys_total_u
    du = _ke_unit(safe_int(prev_fisik.get("selisih_p", 0), 0), safe_int(prev_fisik.get("selisih_d", 0), 0), unit_per_palet)
    return max(0, sys_total_u - du) if prev_fisik.get("selisih_tipe") == "Kekurangan" else sys_total_u + du


def units_to_pd(total_units: int, unit_per_palet: int) -> tuple:
    if total_units <= 0:
        return 0, 0
    if unit_per_palet > 0:
        return total_units // unit_per_palet, total_units % unit_per_palet
    return total_units, 0


# ==========================================================
# ADAPTER SUPABASE: JADWAL PENGIRIMAN, STOK RAK & LOG KELUAR / EC
# ==========================================================
def baris_log_outbound(
    arus: str,
    jenis: str,
    kolom: str,
    baris: int,
    produk: str,
    part_num: str,
    no_lot: str,
    pallet_utuh: int,
    pecahan: int,
    total_pcs: int,
    tujuan_kategori: str,
    detail_sistem: str,
    operator_name: str,
    keterangan: str
):
    """Menyusun 1 baris log_mutasi_rak (belum ditulis ke database)."""
    bar_int = safe_int(baris, 0)
    kol_clean = core.clean_str(kolom).upper()
    lok_str = f"{kol_clean}-{bar_int}" if bar_int > 0 else kol_clean
    return {
        "waktu_transaksi": datetime.now(timezone.utc).isoformat(),
        "arus": core.clean_str(arus).upper(),
        "jenis_transaksi": core.clean_str(jenis),
        "lokasi_rak": lok_str,
        "kolom": kol_clean,
        "baris": bar_int,
        "part_number": core.clean_str(part_num).upper(),
        "nama_produk": core.clean_str(produk),
        "lot_number": core.clean_str(no_lot) or "-",
        "mutasi_pallet": safe_int(pallet_utuh, 0),
        "mutasi_pecahan": safe_int(pecahan, 0),
        "mutasi_eceran": 0,
        "total_pcs": safe_int(total_pcs, 0),
        "tujuan_kategori": core.clean_str(tujuan_kategori),
        "detail_sistem": core.clean_str(detail_sistem),
        "operator": core.clean_str(operator_name) or "Operator Outbound",
        "keterangan": core.clean_str(keterangan),
    }


def catat_log_outbound_supabase(**isi):
    """Mencatat 1 transaksi ke log_mutasi_rak. Return id log (None bila gagal terbaca)."""
    row_insert = baris_log_outbound(**isi)
    try:
        res_ins = supabase.table(TBL_LOG_MUTASI).insert(row_insert).execute()
        if res_ins.data and isinstance(res_ins.data, list) and "id" in res_ins.data[0]:
            return res_ins.data[0]["id"]
        return None
    except Exception:
        core.catat_log_mutasi(
            isi["jenis"], row_insert["kolom"], row_insert["baris"], isi["produk"], isi["part_num"], isi["no_lot"],
            isi["pallet_utuh"], isi["pecahan"], isi["total_pcs"], isi["keterangan"],
        )
        return None


def muat_df_jadwal_pengiriman() -> pd.DataFrame:
    try:
        # 1000 baris TERBARU (bukan tertua), lalu diurutkan kembali naik per id
        res = (
            supabase.table(TBL_JADWAL_PENGIRIMAN)
            .select("*")
            .order("id", desc=True)
            .limit(1000)
            .execute()
        )
        rows = list(reversed(res.data or []))
        if not rows:
            return pd.DataFrame()
        df_j = pd.DataFrame(rows)

        if "jadwal_kirim" not in df_j.columns:
            df_j["jadwal_kirim"] = ""
        if "tanggal_kirim" in df_j.columns:
            mask_jk_empty = df_j["jadwal_kirim"].apply(core.clean_str) == ""
            if mask_jk_empty.any():
                tgl_fb = (
                    pd.to_datetime(df_j.loc[mask_jk_empty, "tanggal_kirim"], errors="coerce")
                    .dt.strftime("%d-%m-%Y")
                    .fillna("")
                )
                df_j.loc[mask_jk_empty, "jadwal_kirim"] = tgl_fb

        if "target_penerima" not in df_j.columns:
            df_j["target_penerima"] = ""
        if "tujuan_kirim" in df_j.columns:
            mask_tp_empty = df_j["target_penerima"].apply(core.clean_str) == ""
            if mask_tp_empty.any():
                df_j.loc[mask_tp_empty, "target_penerima"] = df_j.loc[mask_tp_empty, "tujuan_kirim"].apply(core.clean_str)

        rename_map = {
            "jadwal_kirim": "Jadwal Kirim",
            "target_penerima": "Target Penerima",
            "part_number": "Part Number",
            "nama_produk": "Nama Produk",
            "qty_pallet": "Qty_Pallet",
            "qty_pecahan": "Qty_Pecahan",
            "qty_pcs": "Qty_Pcs",
            "realisasi_pallet": "Realisasi_Pallet",
            "realisasi_pecahan": "Realisasi_Pecahan",
            "realisasi_pcs": "Realisasi_Pcs",
            "status": "Status",
            "catatan": "Catatan",
        }
        df_j.rename(columns={c: rename_map[c] for c in df_j.columns if c in rename_map}, inplace=True)
        for col_s in ["Jadwal Kirim", "Target Penerima", "Part Number", "Nama Produk", "Status", "Catatan"]:
            if col_s in df_j.columns:
                df_j[col_s] = df_j[col_s].apply(core.clean_str)
        if "Part Number" in df_j.columns:
            df_j["Part Number"] = df_j["Part Number"].str.upper()
        for col_n in ["Qty_Pallet", "Qty_Pecahan", "Qty_Pcs", "Realisasi_Pallet", "Realisasi_Pecahan", "Realisasi_Pcs"]:
            if col_n in df_j.columns:
                df_j[col_n] = pd.to_numeric(df_j[col_n], errors="coerce").fillna(0).astype(int)

        if "approved_lots" not in df_j.columns:
            df_j["approved_lots"] = [[] for _ in range(len(df_j))]
        else:
            df_j["approved_lots"] = df_j["approved_lots"].apply(parse_json_list)

        if "skipped_lots" not in df_j.columns:
            df_j["skipped_lots"] = [[] for _ in range(len(df_j))]
        else:
            df_j["skipped_lots"] = df_j["skipped_lots"].apply(parse_json_list)

        return df_j
    except Exception:
        return pd.DataFrame()


def db_row_to_app_dict(row: dict) -> dict:
    return {
        "Kolom": core.clean_str(row.get("kolom")).upper(),
        "Baris": safe_float(row.get("baris"), 0.0),
        "Pallet Ke": safe_float(row.get("pallet_ke"), 0.0),
        "Part Number": core.clean_str(row.get("part_number")).upper(),
        "Lot Number": core.clean_str(row.get("lot_number")),
        "Nama Produk": core.clean_str(row.get("nama_produk")),
        "Keterangan": core.clean_str(row.get("keterangan")),
        "Catatan": core.clean_str(row.get("catatan")),
        "Approval QC": core.clean_str(row.get("approval_qc")),
        "Jadwal Kirim": core.clean_str(row.get("jadwal_kirim")),
        "Target Penerima": core.clean_str(row.get("target_penerima")),
        "Status": core.clean_str(row.get("status")) or "Terisi",
        "Updated At": core.clean_str(row.get("updated_at")),
    }


def app_dict_to_db_row(item: dict, kolom_fallback: str = "") -> dict:
    kol = core.clean_str(item.get("Kolom") or kolom_fallback).upper()
    bar = safe_int(item.get("Baris"), 0)
    plt_ke = safe_int(item.get("Pallet Ke"), 0)
    return {
        "kolom": kol,
        "baris": bar,
        "pallet_ke": plt_ke,
        "part_number": core.clean_str(item.get("Part Number")).upper(),
        "nama_produk": core.clean_str(item.get("Nama Produk")),
        "lot_number": core.clean_str(item.get("Lot Number")),
        "keterangan": core.clean_str(item.get("Keterangan")),
        "catatan": core.clean_str(item.get("Catatan")),
        "approval_qc": core.clean_str(item.get("Approval QC")),
        "jadwal_kirim": core.clean_str(item.get("Jadwal Kirim")),
        "target_penerima": core.clean_str(item.get("Target Penerima")),
        "status": core.clean_str(item.get("Status")) or "Terisi",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _extract_max_updated_at(records: list) -> str:
    stamps = [
        core.clean_str(r.get("Updated At") or r.get("updated_at"))
        for r in records
        if core.clean_str(r.get("Updated At") or r.get("updated_at"))
    ]
    return max(stamps) if stamps else ""


def get_kolom_db_version(kolom_id: str) -> str:
    kol = core.clean_str(kolom_id).upper()
    res = (
        supabase.table(TBL_STOK_RAK)
        .select("updated_at")
        .eq("kolom", kol)
        .order("updated_at", desc=True)
        .limit(1)
        .execute()
    )
    rows = res.data or []
    return core.clean_str(rows[0].get("updated_at")) if rows else ""


def load_kolom_supabase(kolom_id: str) -> tuple:
    kol = core.clean_str(kolom_id).upper()
    semua = []
    step = 1000
    start = 0
    while True:
        res = (
            supabase.table(TBL_STOK_RAK)
            .select("*")
            .eq("kolom", kol)
            .order("baris", desc=False)
            .order("pallet_ke", desc=False)
            .range(start, start + step - 1)
            .execute()
        )
        batch = res.data or []
        semua.extend(db_row_to_app_dict(r) for r in batch)
        if len(batch) < step:
            break
        start += step
    return semua, _extract_max_updated_at(semua)


def get_max_slot_rak(kolom_id: str, baris_num: int, records_baris: list) -> int:
    if kolom_id == "S":
        return 999
    valid_parts = [
        core.clean_str(d.get("Part Number")).upper()
        for d in records_baris
        if core.clean_str(d.get("Part Number")) != ""
    ]
    is_all_box = bool(valid_parts) and all(_ak.is_kapasitas_dus(pn) for pn in valid_parts)
    if is_all_box:
        return 32 if baris_num <= 16 else 46
    return 31 if baris_num <= 16 else 44


def reindex_dan_update_bayangan(records_baris: list, kolom_id: str, baris_num: int) -> list:
    max_slot = get_max_slot_rak(kolom_id, baris_num, records_baris)
    sorted_rec = sorted(records_baris, key=lambda x: safe_float(x.get("Pallet Ke"), 0.0))
    result = []
    for idx, orig in enumerate(sorted_rec, start=1):
        item = copy.deepcopy(orig)
        item["Pallet Ke"] = float(idx)
        cat_lama = core.clean_str(item.get("Catatan"))
        if kolom_id != "S" and idx > max_slot and "BAYANGAN" not in cat_lama.upper():
            item["Catatan"] = f"[BAYANGAN - OVERCAPACITY] {cat_lama}".strip()
        elif (kolom_id == "S" or idx <= max_slot) and "BAYANGAN" in cat_lama.upper():
            item["Catatan"] = cat_lama.replace("[BAYANGAN - OVERCAPACITY]", "").strip()
        else:
            item["Catatan"] = cat_lama
        result.append(item)
    return result


def save_kolom_supabase(kolom_id: str, records_list: list, expected_version: str = None):
    kol = core.clean_str(kolom_id).upper()
    if expected_version is not None:
        current_ver = get_kolom_db_version(kol)
        if current_ver and expected_version and current_ver != expected_version:
            raise RuntimeError(
                f"Konflik konkuren pada Kolom {kol}: data rak baru saja diubah oleh user lain. "
                f"Muat ulang halaman sebelum menyimpan."
            )

    rows_map = {}
    for item in records_list:
        if core.clean_str(item.get("Part Number")) == "":
            continue
        db_row = app_dict_to_db_row(item, kol)
        if db_row["baris"] > 0 and db_row["pallet_ke"] > 0:
            rows_map[(db_row["baris"], db_row["pallet_ke"])] = db_row

    payload = list(rows_map.values())
    if not payload:
        supabase.table(TBL_STOK_RAK).delete().eq("kolom", kol).execute()
        return

    BATCH_SIZE = 500
    for i in range(0, len(payload), BATCH_SIZE):
        supabase.table(TBL_STOK_RAK).upsert(
            payload[i : i + BATCH_SIZE],
            on_conflict="kolom,baris,pallet_ke"
        ).execute()

    existing_res = (
        supabase.table(TBL_STOK_RAK)
        .select("id,baris,pallet_ke")
        .eq("kolom", kol)
        .execute()
    )
    ids_to_delete = [
        r["id"] for r in (existing_res.data or [])
        if (safe_int(r["baris"]), safe_int(r["pallet_ke"])) not in rows_map
    ]
    if ids_to_delete:
        for i in range(0, len(ids_to_delete), 200):
            supabase.table(TBL_STOK_RAK).delete().in_("id", ids_to_delete[i : i + 200]).execute()


def bangunkan_peta_whitelist_rqc(df_jadwal: pd.DataFrame, jk_target: str, cust_target: str) -> dict:
    whitelist_map = {}
    if df_jadwal.empty:
        return whitelist_map

    jk_c = core.clean_str(jk_target)
    cust_c = core.clean_str(cust_target)
    sub_j = df_jadwal[
        (df_jadwal["Jadwal Kirim"] == jk_c) &
        (df_jadwal["Target Penerima"] == cust_c) &
        (~df_jadwal.get("Status", pd.Series("", index=df_jadwal.index)).str.upper().isin(["CANCELLED", "BATAL"]))
    ]
    if sub_j.empty:
        return whitelist_map

    for _, jr in sub_j.iterrows():
        pn = core.clean_str(jr.get("Part Number")).upper()
        if not pn:
            continue
        nm_prod = core.clean_str(jr.get("Nama Produk")) or pn
        if pn not in whitelist_map:
            u_per_p, _, _ = get_konversi_palet_item(pn, nm_prod)
            whitelist_map[pn] = {
                "nama_produk": nm_prod,
                "unit_per_palet": u_per_p,
                "approved_lots": set(),
                "lot_pic_map": {},
                "tgt_p": 0,
                "tgt_d": 0,
                "real_p": 0,
                "real_d": 0,
                "tgt_total_u": 0,
                "real_total_u": 0,
                "rem_total_u": 0,
                "rem_p": 0,
                "rem_d": 0,
                "status": core.clean_str(jr.get("Status")),
                "oke_sortir": [],
                "mode": "",
                "maks_u": 0,
            }

        tgt_p = safe_int(jr.get("Qty_Pallet"), 0)
        tgt_d = safe_int(jr.get("Qty_Pecahan"), 0)
        real_p = safe_int(jr.get("Realisasi_Pallet"), 0)
        real_d = safe_int(jr.get("Realisasi_Pecahan"), 0)

        whitelist_map[pn]["tgt_p"] += tgt_p
        whitelist_map[pn]["tgt_d"] += tgt_d
        whitelist_map[pn]["real_p"] += real_p
        whitelist_map[pn]["real_d"] += real_d
        whitelist_map[pn]["oke_sortir"].extend(extract_oke_sortir_entries(jr.get("Catatan", "")))

        u_per_p = whitelist_map[pn]["unit_per_palet"]
        if u_per_p > 0:
            tgt_u = (whitelist_map[pn]["tgt_p"] * u_per_p) + whitelist_map[pn]["tgt_d"]
            real_u = (whitelist_map[pn]["real_p"] * u_per_p) + whitelist_map[pn]["real_d"]
            rem_u = max(0, tgt_u - real_u)
            whitelist_map[pn]["tgt_total_u"] = tgt_u
            whitelist_map[pn]["real_total_u"] = real_u
            whitelist_map[pn]["rem_total_u"] = rem_u
            whitelist_map[pn]["rem_p"] = rem_u // u_per_p
            whitelist_map[pn]["rem_d"] = rem_u % u_per_p
        else:
            whitelist_map[pn]["rem_p"] = max(0, whitelist_map[pn]["tgt_p"] - whitelist_map[pn]["real_p"])
            whitelist_map[pn]["rem_d"] = max(0, whitelist_map[pn]["tgt_d"] - whitelist_map[pn]["real_d"])

        # Sisa space / all stok: target = perkiraan; boleh dimuat sampai maks_u selama belum ditutup ("truk penuh")
        mode_r = _plot.baca_mode(jr.get("Catatan", ""))
        if mode_r and u_per_p > 0:
            w_m = whitelist_map[pn]
            w_m["mode"] = mode_r
            if core.clean_str(jr.get("Status")).upper() == "COMPLETED":
                w_m["maks_u"] = w_m["rem_total_u"] = w_m["rem_p"] = w_m["rem_d"] = 0
            elif w_m["tgt_total_u"] > 0:
                w_m["maks_u"] = max(0, _plot.batas_unit(mode_r, w_m["tgt_total_u"]) - w_m["real_total_u"])

        for ent in parse_json_list(jr.get("approved_lots")):
            lt = core.clean_str(ent.get("lot_number"))
            if lt:
                whitelist_map[pn]["approved_lots"].add(lt)
                whitelist_map[pn]["lot_pic_map"][lt] = core.clean_str(ent.get("pic")) or "PIC RQC"

    return whitelist_map


def scan_stok_approved_untuk_outbound(
    semua_data: list,
    jk_target: str,
    cust_target: str,
    df_jadwal: pd.DataFrame = None
) -> pd.DataFrame:
    if not semua_data:
        return pd.DataFrame()

    df_raw = pd.DataFrame(semua_data)
    for c in ["Kolom", "Part Number", "Nama Produk", "Lot Number", "Keterangan", "Catatan", "Approval QC", "Jadwal Kirim", "Target Penerima"]:
        df_raw[c] = df_raw[c].apply(core.clean_str) if c in df_raw.columns else ""
    df_raw["Kolom"] = df_raw["Kolom"].str.upper()
    df_raw["Part Number"] = df_raw["Part Number"].str.upper()
    df_raw["Baris"] = pd.to_numeric(df_raw["Baris"], errors="coerce").fillna(0).astype(int)
    df_raw["Pallet Ke"] = pd.to_numeric(df_raw["Pallet Ke"], errors="coerce").fillna(0).astype(int)

    df_ag = df_raw[(df_raw["Kolom"].isin(KOLOM_RACKING_AG)) & (df_raw["Part Number"] != "")].copy()
    if df_ag.empty:
        return pd.DataFrame()

    # Peta isi tiap lorong (Kolom-Baris): dipakai untuk aturan sisi ambil (lorong 1 item = DEPAN/FIFO)
    lorong_map = {
        key: list(zip(g_l["Pallet Ke"].tolist(), g_l["Part Number"].tolist()))
        for key, g_l in df_ag.groupby(["Kolom", "Baris"])
    }
    # Isi lorong lengkap (palet ke, part number, nama, lot) -> nama barang penghalang untuk instruksi bongkar
    isi_lorong_map = {
        key: sorted(zip(g_l["Pallet Ke"].tolist(), g_l["Part Number"].tolist(),
                        g_l["Nama Produk"].tolist(), g_l["Lot Number"].tolist()))
        for key, g_l in df_ag.groupby(["Kolom", "Baris"])
    }

    jk_c = core.clean_str(jk_target)
    cust_c = core.clean_str(cust_target)
    wl_map = bangunkan_peta_whitelist_rqc(df_jadwal if df_jadwal is not None else pd.DataFrame(), jk_c, cust_c)

    # Lot yang di-HOLD (komplain / instruksi QC) tidak boleh diambil ke customer
    kunci_hold_aktif = _hold.kunci_hold(_hold.muat_hold_aktif(supabase))

    def is_slot_eligible(row) -> bool:
        pn = row["Part Number"]
        lot = row["Lot Number"] or "-"
        if _hold.lot_dihold(pn, lot, kunci_hold_aktif):
            return False
        jk_s = row["Jadwal Kirim"]
        tp_s = row["Target Penerima"]
        app_qc_s = row["Approval QC"]

        if jk_s == "" and tp_s == "":
            info_pn = wl_map.get(pn)
            if not info_pn:
                return False
            has_rem = (info_pn["rem_total_u"] > 0) if info_pn["unit_per_palet"] > 0 else (info_pn["rem_p"] > 0 or info_pn["rem_d"] > 0)
            if not has_rem and info_pn["maks_u"] <= 0:
                return False
            return lot in info_pn["approved_lots"]

        if jk_s == jk_c and tp_s == cust_c:
            is_app, _, _ = parse_approval_qc_meta(app_qc_s)
            return is_app

        return False

    mask_elig = df_ag.apply(is_slot_eligible, axis=1)
    df_match = df_ag[mask_elig].copy()
    if df_match.empty:
        return pd.DataFrame()

    rows_out = []
    for (kol, bar, pn, lot, app_qc, jk_slot, tp_slot), grp in df_match.groupby(
        ["Kolom", "Baris", "Part Number", "Lot Number", "Approval QC", "Jadwal Kirim", "Target Penerima"],
        dropna=False
    ):
        u, p_val, e_val = 0, 0, 0
        cat_set = set()
        campur_totals = {}
        sat_lbl = core.get_satuan_kemasan(pn)

        for _, r in grp.iterrows():
            du, dp, de = parse_keterangan_stok(r.get("Keterangan", ""))
            u += du
            p_val += dp
            e_val += de
            c_txt = core.clean_str(r.get("Catatan"))
            for l_part, q_part in parse_tag_campur_2_lot(c_txt):
                campur_totals[l_part] = campur_totals.get(l_part, 0) + q_part
            c_clean_no_campur = strip_tag_campur_2_lot(c_txt)
            if c_clean_no_campur:
                cat_set.add(c_clean_no_campur)

        if u == 0 and p_val == 0 and e_val == 0:
            continue

        lot_clean = core.clean_str(lot) or "-"
        lot_parts = [p.strip() for p in lot_clean.split("+") if p.strip()]
        is_campur = bool(campur_totals) or (len(lot_parts) > 1)
        campur_detail = (
            " + ".join(f"{l_k} ({q_v} {sat_lbl})" for l_k, q_v in campur_totals.items())
            if campur_totals
            else ""
        )

        _, pic_qc, syarat_qc = parse_approval_qc_meta(app_qc)
        if pn in wl_map and lot_clean in wl_map[pn]["lot_pic_map"]:
            pic_qc = wl_map[pn]["lot_pic_map"][lot_clean]

        pallets = sorted(grp["Pallet Ke"].tolist())
        info_sisi = core.tentukan_sisi_ambil(
            lorong_map.get((kol, bar), []), pallets,
            terbalik=_ambil.lorong_terbalik([(x[0], x[3]) for x in isi_lorong_map.get((kol, bar), [])]))
        terhalang = int(info_sisi["terhalang"])
        akses_str = info_sisi["label"]

        nama_prod = core.clean_str(grp["Nama Produk"].iloc[0]) or pn
        tgl_sort = parse_lot_date_fifo(lot_clean)
        source_mode = "FREE_WHITELIST" if (jk_slot == "" and tp_slot == "") else "LOCKED_LEGACY"

        rows_out.append({
            "Kolom": kol,
            "Baris": int(bar),
            "Lokasi": f"{kol}-{int(bar)}",
            "Part Number": pn,
            "Nama Produk": nama_prod,
            "Lot Number": lot_clean,
            "Is_Campur": is_campur,
            "Campur_Detail": campur_detail,
            "Satuan": sat_lbl,
            "Pallet": int(u),
            "Dus": int(p_val),
            "Eceran": int(e_val),
            "Terhalang": int(terhalang),
            "AksesPintu": akses_str,
            "Sisi_Ambil": info_sisi["sisi"],
            "Lorong_Campur": bool(info_sisi["lorong_campur"]),
            "Approval_QC_Raw": app_qc or f"RELEASED QC ({pic_qc})",
            "QC_PIC": pic_qc,
            "QC_Catatan": syarat_qc,
            "Catatan": ", ".join(sorted(cat_set)),
            "Tgl_Sort": tgl_sort,
            "Source_Mode": source_mode,
            # Posisi di lorong dari sisi ambil (kecil = lebih dekat) -> dasar blok produksi bersambung
            "Posisi_Ambil": (pallets[0] if info_sisi["sisi"] == "DEPAN" else -pallets[-1]),
            "Pallets_List": pallets,
            "Isi_Lorong": isi_lorong_map.get((kol, bar), []),
        })

    if not rows_out:
        return pd.DataFrame()

    df_res = pd.DataFrame(rows_out)
    df_res = df_res.sort_values(
        by=["Terhalang", "Tgl_Sort", "Kolom", "Baris"],
        ascending=[True, True, True, True]
    ).reset_index(drop=True)
    return df_res


def alokasi_prioritas_pecahan_item(
    df_pn_rows: pd.DataFrame,
    sisa_target_p: int,
    sisa_target_d: int,
    unit_per_palet: int,
    delta_units_map: dict = None
) -> list:
    delta_units_map = delta_units_map or {}
    entries = []
    for idx_r, r_lot in df_pn_rows.iterrows():
        row_uid = f"{r_lot['Lokasi']}_{r_lot['Part Number']}_{r_lot['Lot Number']}"
        max_p = int(r_lot["Pallet"])
        max_d = int(r_lot["Dus"])
        delta_u = safe_int(delta_units_map.get(row_uid, 0), 0)

        if unit_per_palet > 0:
            sys_u = (max_p * unit_per_palet) + max_d
            eff_u = max(0, sys_u + delta_u)
            eff_p = eff_u // unit_per_palet
            eff_d = eff_u % unit_per_palet
        else:
            eff_p = max(0, max_p + delta_u)
            eff_d = max_d

        entries.append({
            "idx": idx_r,
            "row": r_lot,
            "row_uid": row_uid,
            "max_p": max_p,
            "max_d": max_d,
            "eff_p": eff_p,
            "eff_d": eff_d,
            "delta_u": delta_u,
            "auto_p": 0,
            "auto_d": 0,
            "auto_chk": False,
        })

    if unit_per_palet > 0:
        # ==========================================================
        # HABISKAN PER BLOK PRODUKSI BERSAMBUNG (aturan_ambil.py, sama dengan rekomendasi RQC)
        # Blok = lot berurutan shift 1-2-3 (boleh lintas hari) dalam 1 lorong. Bila urutan lot melompat,
        # itu mass production berikutnya: jangan digali dulu, pindah ke lorong yang lot-nya tertua.
        # ==========================================================
        rem_units = max(0, (sisa_target_p * unit_per_palet) + sisa_target_d)
        baris_ambil = [{
            "uid": f'{e["row_uid"]}#{e["idx"]}',
            "lokasi": core.clean_str(e["row"].get("Lokasi")),
            "posisi": safe_int(e["row"].get("Posisi_Ambil"), 0),
            "terhalang": safe_int(e["row"].get("Terhalang"), 0),
            "lot": core.clean_str(e["row"].get("Lot Number")),
            "tgl_sort": e["row"].get("Tgl_Sort"),
            "palet": e["eff_p"],
            "pecahan": e["eff_d"],
        } for e in entries]
        hasil_ambil = _ambil.alokasi_blok_produksi(baris_ambil, rem_units, unit_per_palet)
        posisi_uid = {b_a["uid"]: b_a["posisi"] for b_a in baris_ambil}
        for ent in entries:
            uid_a = f'{ent["row_uid"]}#{ent["idx"]}'
            h_a = hasil_ambil.get(uid_a)
            if h_a:
                ent["auto_p"] = h_a["ambil_p"]
                ent["auto_d"] = h_a["ambil_d"]
                ent["urutan"] = (h_a["urutan_blok"], posisi_uid.get(uid_a, 0), ent["idx"])
    else:
        rem_p = max(0, sisa_target_p)
        rem_d = max(0, sisa_target_d)
        for ent in entries:
            take_d = min(ent["eff_d"], rem_d)
            take_p = min(ent["eff_p"], rem_p)
            ent["auto_d"] = take_d
            ent["auto_p"] = take_p
            rem_d -= take_d
            rem_p -= take_p

    # Tampilkan kartu sesuai urutan kunjungan lorong (lorong 1 habis dulu, lalu lorong 2, ...)
    entries.sort(key=lambda e: e.get("urutan", (9999, e["row"].get("Tgl_Sort"), e["idx"])))

    for ent in entries:
        # Beberapa palet pecahan (mis. 15 + 8 sak) bukan palet utuh: kelebihannya diambil sebagai pecahan
        if unit_per_palet > 0 and ent["delta_u"] == 0 and ent["auto_p"] > ent["max_p"]:
            ent["auto_d"] += (ent["auto_p"] - ent["max_p"]) * unit_per_palet
            ent["auto_p"] = ent["max_p"]
        ent["auto_chk"] = (ent["auto_p"] > 0 or ent["auto_d"] > 0)

    return entries


def _sesuaikan_sisa_slot_campur_2_lot(slot: dict, qty_diambil: int, sisa_slot_d: int):
    """Memperbarui Lot Number & tag `[CAMPUR 2 LOT: ...]` jika palet campur pecahan hanya diambil sebagian."""
    cat_lama = core.clean_str(slot.get("Catatan"))
    pairs = parse_tag_campur_2_lot(cat_lama)
    if len(pairs) != 2:
        return

    (lot_1, qty_1), (lot_2, qty_2) = pairs
    if qty_diambil >= qty_1:
        # Lot terlama habis; sisa pecahan sepenuhnya berasal dari lot kedua
        slot["Lot Number"] = lot_2
        slot["Catatan"] = strip_tag_campur_2_lot(cat_lama)
    else:
        sisa_1 = max(0, qty_1 - qty_diambil)
        sisa_2 = max(0, sisa_slot_d - sisa_1)
        tag_baru = f"[CAMPUR 2 LOT: {lot_1}={sisa_1} + {lot_2}={sisa_2}]"
        slot["Catatan"] = re.sub(
            r'\[CAMPUR 2 LOT:[^\]]+\]',
            tag_baru,
            cat_lama,
            flags=re.IGNORECASE,
        )


def keluarkan_stok_dari_baris(
    baris_records: list,
    kol: str,
    bar: int,
    pn: str,
    lot: str,
    src_mode: str,
    jk_c: str,
    cust_c: str,
    drop_p: int,
    drop_d: int,
    unit_per_palet: int,
    label_konteks: str = "Outbound",
    porsi_out: dict = None,
    sisi_ambil: str = "DEPAN"
) -> list:
    """
    Mengeluarkan stok dari 1 baris rak. Jika `porsi_out` (dict) diberikan, porsi per lot yang
    benar-benar keluar dicatat ke dalamnya: {"lot": {LOT: qty_unit}, "campur": bool}.
    Palet campur 2 lot: porsi LOT LAMA dikeluarkan lebih dulu (FIFO).
    """
    if drop_p <= 0 and drop_d <= 0:
        return baris_records

    def _catat_porsi(slot_ref: dict, qty_unit: int, qty_unit_slot: int):
        if porsi_out is None or qty_unit <= 0:
            return
        peta = porsi_out.setdefault("lot", {})
        cat_ref = slot_ref.get("Catatan", "")
        if parse_tag_campur_2_lot(cat_ref):
            porsi_out["campur"] = True
            if qty_unit >= qty_unit_slot:
                pasangan = parse_tag_campur_2_lot(cat_ref)
            else:
                pasangan = core.hitung_porsi_ambil_campur(cat_ref, qty_unit)["ambil"]
            for l_p, q_p in pasangan:
                peta[l_p] = peta.get(l_p, 0) + int(q_p)
        else:
            lot_ref = core.clean_str(slot_ref.get("Lot Number")) or "-"
            peta[lot_ref] = peta.get(lot_ref, 0) + int(qty_unit)

    def _unit_slot_utuh(slot_ref: dict) -> int:
        pasangan = parse_tag_campur_2_lot(slot_ref.get("Catatan", ""))
        if pasangan:
            return sum(q for _, q in pasangan)
        return max(1, int(unit_per_palet or 1))

    utuh_candidates = []
    pecahan_candidates = []
    for idx_r, slot in enumerate(baris_records):
        if core.clean_str(slot.get("Part Number")).upper() != pn:
            continue
        if (core.clean_str(slot.get("Lot Number")) or "-") != lot:
            continue

        jk_s = core.clean_str(slot.get("Jadwal Kirim"))
        tp_s = core.clean_str(slot.get("Target Penerima"))
        app_s = core.clean_str(slot.get("Approval QC")).upper()

        if src_mode == "LOCKED_LEGACY":
            if not (jk_s == jk_c and tp_s == cust_c and app_s.startswith("APPROVED")):
                continue
        else:
            if not (jk_s == "" and tp_s == ""):
                continue

        u, p_val, _ = parse_keterangan_stok(slot.get("Keterangan", ""))
        if u > 0:
            utuh_candidates.append((safe_float(slot.get("Pallet Ke"), 0.0), idx_r))
        elif p_val > 0:
            pecahan_candidates.append((safe_float(slot.get("Pallet Ke"), 0.0), idx_r, p_val))

    # DEPAN = Pallet Ke terkecil dulu (FIFO); BELAKANG = Pallet Ke terbesar dulu (lorong campur, transisi)
    dari_belakang = core.clean_str(sisi_ambil).upper() == "BELAKANG"
    utuh_candidates.sort(key=lambda x: x[0], reverse=dari_belakang)
    pecahan_candidates.sort(key=lambda x: x[0], reverse=dari_belakang)

    if len(utuh_candidates) < drop_p:
        raise ValueError(
            f"[{label_konteks}] Stok palet utuh di Rak {lokasi_lapangan(f'{kol}-{bar}')} (Lot {lot}) tersisa {len(utuh_candidates)} Plt, "
            f"kurang dari {drop_p} Plt."
        )

    indices_to_remove = set()
    for i_u in range(drop_p):
        idx_u = utuh_candidates[i_u][1]
        indices_to_remove.add(idx_u)
        unit_u = _unit_slot_utuh(baris_records[idx_u])
        _catat_porsi(baris_records[idx_u], unit_u, unit_u)
    remaining_utuh = utuh_candidates[drop_p:]

    sisa_need_d = drop_d
    for _, idx_p, avail_d in pecahan_candidates:
        if sisa_need_d <= 0:
            break
        if avail_d <= sisa_need_d:
            indices_to_remove.add(idx_p)
            _catat_porsi(baris_records[idx_p], avail_d, avail_d)
            sisa_need_d -= avail_d
        else:
            sisa_slot_d = avail_d - sisa_need_d
            _catat_porsi(baris_records[idx_p], sisa_need_d, avail_d)
            _, ec_orig = parse_keterangan_stok(baris_records[idx_p].get("Keterangan", ""))[1:]
            baris_records[idx_p]["Keterangan"] = format_keterangan(sisa_slot_d, ec_orig)
            _sesuaikan_sisa_slot_campur_2_lot(baris_records[idx_p], sisa_need_d, sisa_slot_d)
            sisa_need_d = 0

    while sisa_need_d > 0 and unit_per_palet > 1 and remaining_utuh:
        _, idx_u_break = remaining_utuh.pop(0)
        unit_break = _unit_slot_utuh(baris_records[idx_u_break])
        if sisa_need_d >= unit_break:
            indices_to_remove.add(idx_u_break)
            _catat_porsi(baris_records[idx_u_break], unit_break, unit_break)
            sisa_need_d -= unit_break
        else:
            sisa_dus_di_palet = unit_break - sisa_need_d
            _catat_porsi(baris_records[idx_u_break], sisa_need_d, unit_break)
            baris_records[idx_u_break]["Keterangan"] = format_keterangan(sisa_dus_di_palet, 0)
            # Palet campur utuh yang dibongkar: lot lama habis lebih dulu, tag/lot sisa diperbarui
            _sesuaikan_sisa_slot_campur_2_lot(baris_records[idx_u_break], sisa_need_d, sisa_dus_di_palet)
            sisa_need_d = 0

    if sisa_need_d > 0:
        raise ValueError(
            f"[{label_konteks}] Stok pecahan di Rak {lokasi_lapangan(f'{kol}-{bar}')} (Lot {lot}) tidak mencukupi (kurang {sisa_need_d})."
        )

    return [s for idx_s, s in enumerate(baris_records) if idx_s not in indices_to_remove]


def tambahkan_stok_ke_baris(
    baris_records: list,
    kol: str,
    bar: int,
    pn: str,
    nama_prod: str,
    lot: str,
    app_raw: str,
    src_mode: str,
    jk_c: str,
    cust_c: str,
    add_p: int,
    add_d: int,
    unit_per_palet: int
) -> list:
    if add_p <= 0 and add_d <= 0:
        return baris_records

    rem_d = add_d
    extra_full_from_d = 0
    if rem_d > 0:
        for slot in baris_records:
            if core.clean_str(slot.get("Part Number")).upper() != pn:
                continue
            if (core.clean_str(slot.get("Lot Number")) or "-") != lot:
                continue
            u_s, p_s, ec_s = parse_keterangan_stok(slot.get("Keterangan", ""))
            if u_s == 0 and p_s > 0:
                tot_d_slot = p_s + rem_d
                if unit_per_palet > 1 and tot_d_slot >= unit_per_palet:
                    extra_full_from_d += tot_d_slot // unit_per_palet
                    sisa_d_slot = tot_d_slot % unit_per_palet
                    if sisa_d_slot > 0 or ec_s > 0:
                        slot["Keterangan"] = format_keterangan(sisa_d_slot, ec_s)
                    else:
                        slot["Keterangan"] = ""
                else:
                    slot["Keterangan"] = format_keterangan(tot_d_slot, ec_s)
                rem_d = 0
                break

    tot_new_p = add_p + extra_full_from_d
    if unit_per_palet > 1 and rem_d >= unit_per_palet:
        tot_new_p += rem_d // unit_per_palet
        rem_d = rem_d % unit_per_palet

    if tot_new_p <= 0 and rem_d <= 0:
        return baris_records

    max_plt = max([safe_float(s.get("Pallet Ke"), 0.0) for s in baris_records] + [0.0])
    jk_val = jk_c if src_mode == "LOCKED_LEGACY" else ""
    tp_val = cust_c if src_mode == "LOCKED_LEGACY" else ""

    for _ in range(tot_new_p):
        max_plt += 1.0
        baris_records.append({
            "Kolom": kol,
            "Baris": float(bar),
            "Pallet Ke": max_plt,
            "Part Number": pn,
            "Lot Number": lot,
            "Nama Produk": nama_prod,
            "Keterangan": "",
            "Catatan": "",
            "Approval QC": app_raw,
            "Jadwal Kirim": jk_val,
            "Target Penerima": tp_val,
            "Status": "Terisi",
        })

    if rem_d > 0:
        max_plt += 1.0
        baris_records.append({
            "Kolom": kol,
            "Baris": float(bar),
            "Pallet Ke": max_plt,
            "Part Number": pn,
            "Lot Number": lot,
            "Nama Produk": nama_prod,
            "Keterangan": format_keterangan(rem_d, 0),
            "Catatan": "",
            "Approval QC": app_raw,
            "Jadwal Kirim": jk_val,
            "Target Penerima": tp_val,
            "Status": "Terisi",
        })

    return baris_records


def simpan_satu_lorong(kol: str, bar: int, isi_baru: list, sidik_awal: list):
    """
    Menulis 1 lorong saja: lorong lain di kolom yang sama (mis. sedang diisi Inbound) tidak tersentuh.
    Ditolak bila isi lorong berubah sejak dibaca. Koneksi putus -> diulang (isi yang sama, jadi aman).
    """
    if sidik_lorong(ambil_isi_lorong(kol, bar)) != sidik_awal:
        raise RuntimeError(f"isi Rak {lokasi_lapangan(f'{kol}-{bar}')} baru saja berubah oleh transaksi lain")
    for ke in range(4):
        try:
            _sync_lorong_to_supabase(kol, bar, isi_baru)
            return
        except Exception as e:
            gagal = e
            time.sleep(0.6 * (ke + 1))
    raise RuntimeError(f"koneksi ke database terputus ({gagal})")


def eksekusi_outbound_keluar_supabase(
    daftar_eksekusi: list,
    daftar_ec_adjust: list,
    jk_aktif: str,
    cust_aktif: str
) -> tuple:
    kolom_asal_unik = sorted({
        core.clean_str(x["Kolom"]).upper()
        for x in (daftar_eksekusi + daftar_ec_adjust)
    })

    backup_kolom = {}
    working_kolom = {}

    for kol in kolom_asal_unik:
        recs, _ = load_kolom_supabase(kol)
        backup_kolom[kol] = copy.deepcopy(recs)
        working_kolom[kol] = copy.deepcopy(recs)

    ringkasan_eks = []
    ringkasan_ec = []
    baris_terdampak_per_kolom = {k: set() for k in kolom_asal_unik}
    jk_c = core.clean_str(jk_aktif)
    cust_c = core.clean_str(cust_aktif)

    for ec in daftar_ec_adjust:
        kol = core.clean_str(ec["Kolom"]).upper()
        bar = safe_int(ec["Baris"], 0)
        pn = core.clean_str(ec["Part Number"]).upper()
        nama_prod = core.clean_str(ec["Nama Produk"]) or pn
        lot = core.clean_str(ec["Lot Number"]) or "-"
        ec_jenis = core.clean_str(ec["EC_Jenis"]).upper()
        ec_p = safe_int(ec.get("EC_P"), 0)
        ec_d = safe_int(ec.get("EC_D"), 0)
        src_mode = core.clean_str(ec.get("Source_Mode")) or "FREE_WHITELIST"
        app_raw = core.clean_str(ec.get("Approval_QC_Raw")) or "RELEASED QC"
        unit_per_palet, _, _ = get_konversi_palet_item(pn, nama_prod)

        if ec_p <= 0 and ec_d <= 0:
            continue

        baris_records = [d for d in working_kolom[kol] if safe_int(d.get("Baris")) == bar]
        lain_records = [d for d in working_kolom[kol] if safe_int(d.get("Baris")) != bar]

        if ec_jenis == "KELEBIHAN":
            baris_records = tambahkan_stok_ke_baris(
                baris_records=baris_records,
                kol=kol,
                bar=bar,
                pn=pn,
                nama_prod=nama_prod,
                lot=lot,
                app_raw=app_raw,
                src_mode=src_mode,
                jk_c=jk_c,
                cust_c=cust_c,
                add_p=ec_p,
                add_d=ec_d,
                unit_per_palet=unit_per_palet
            )
        elif ec_jenis == "KEKURANGAN":
            baris_records = keluarkan_stok_dari_baris(
                baris_records=baris_records,
                kol=kol,
                bar=bar,
                pn=pn,
                lot=lot,
                src_mode=src_mode,
                jk_c=jk_c,
                cust_c=cust_c,
                drop_p=ec_p,
                drop_d=ec_d,
                unit_per_palet=unit_per_palet,
                label_konteks="EC Kekurangan Fisik"
            )

        working_kolom[kol] = lain_records + baris_records
        baris_terdampak_per_kolom[kol].add(bar)
        ringkasan_ec.append(copy.deepcopy(ec))

    for item in daftar_eksekusi:
        kol = core.clean_str(item["Kolom"]).upper()
        bar = safe_int(item["Baris"], 0)
        pn = core.clean_str(item["Part Number"]).upper()
        lot = core.clean_str(item["Lot Number"]) or "-"
        turun_p = safe_int(item.get("Turun_P"), 0)
        turun_d = safe_int(item.get("Turun_D"), 0)
        src_mode = core.clean_str(item.get("Source_Mode")) or "FREE_WHITELIST"
        unit_per_palet, _, _ = get_konversi_palet_item(pn, item.get("Nama Produk", ""))

        if turun_p <= 0 and turun_d <= 0:
            continue

        baris_records = [d for d in working_kolom[kol] if safe_int(d.get("Baris")) == bar]
        lain_records = [d for d in working_kolom[kol] if safe_int(d.get("Baris")) != bar]

        porsi_item = {}
        baris_records = keluarkan_stok_dari_baris(
            baris_records=baris_records,
            kol=kol,
            bar=bar,
            pn=pn,
            lot=lot,
            src_mode=src_mode,
            jk_c=jk_c,
            cust_c=cust_c,
            drop_p=turun_p,
            drop_d=turun_d,
            unit_per_palet=unit_per_palet,
            label_konteks="Outbound Pengiriman",
            porsi_out=porsi_item,
            sisi_ambil=core.sisi_dari_akses(item.get("AksesPintu", ""))
        )

        working_kolom[kol] = lain_records + baris_records
        baris_terdampak_per_kolom[kol].add(bar)
        item_rk = copy.deepcopy(item)
        item_rk["Sisi_Ambil"] = core.sisi_dari_akses(item.get("AksesPintu", ""))
        # Porsi per lot yang benar-benar dimuat (hanya bila menyentuh palet campur) -> dasar COA
        item_rk["Porsi_Lot"] = (
            sorted(porsi_item.get("lot", {}).items(), key=lambda kv: parse_lot_date_fifo(kv[0]))
            if porsi_item.get("campur") else []
        )
        ringkasan_eks.append(item_rk)

    for kol in kolom_asal_unik:
        for b_num in sorted(baris_terdampak_per_kolom[kol]):
            b_recs = [d for d in working_kolom[kol] if safe_int(d.get("Baris")) == b_num]
            simpan_satu_lorong(kol, b_num, reindex_dan_update_bayangan(b_recs, kol, b_num),
                               sidik_lorong([d for d in backup_kolom[kol] if safe_int(d.get("Baris")) == b_num]))

    return backup_kolom, ringkasan_eks, ringkasan_ec


def bersihkan_label_qc_sisa_lot_tidak_terpakai(affected_pns: set, backup_kolom_acc: dict):
    if not affected_pns:
        return
    try:
        df_j_now = muat_df_jadwal_pengiriman()
        active_lot_tags = {}
        if not df_j_now.empty:
            df_j_open = df_j_now[
                ~df_j_now.get("Status", pd.Series("", index=df_j_now.index)).str.upper().isin(
                    ["CANCELLED", "BATAL", "COMPLETED", "IN_STAGING"]
                )
            ]
            for _, jr in df_j_open.iterrows():
                pn_r = core.clean_str(jr.get("Part Number")).upper()
                if pn_r not in affected_pns:
                    continue
                jk_r = core.clean_str(jr.get("Jadwal Kirim"))
                tp_r = core.clean_str(jr.get("Target Penerima"))
                for ent in parse_json_list(jr.get("approved_lots")):
                    lt_r = core.clean_str(ent.get("lot_number"))
                    pic_r = core.clean_str(ent.get("pic")) or "PIC QC"
                    if lt_r:
                        active_lot_tags.setdefault((pn_r, lt_r), []).append(f"{jk_r}:{tp_r} [{pic_r}]")

        # Hanya baris palet yang berlabel RELEASED QC untuk part terdampak yang dibaca & diubah
        # (sebelumnya: membaca 7 kolom rak penuh & menulis ulang kolom yang berubah -> lambat & memicu
        # "data diperbarui operator lain"). updated_at tidak diubah karena ini hanya label informasi.
        res_lbl = (
            supabase.table(TBL_STOK_RAK)
            .select("id,part_number,lot_number,approval_qc,jadwal_kirim,target_penerima")
            .in_("part_number", sorted(affected_pns))
            .in_("kolom", KOLOM_RACKING_AG)
            .ilike("approval_qc", "RELEASED QC%")
            .limit(5000)
            .execute()
        )
        per_label = {}
        for r in (res_lbl.data or []):
            if core.clean_str(r.get("jadwal_kirim")) or core.clean_str(r.get("target_penerima")):
                continue
            pn_s = core.clean_str(r.get("part_number")).upper()
            lt_s = core.clean_str(r.get("lot_number")) or "-"
            tags = list(dict.fromkeys(active_lot_tags.get((pn_s, lt_s), [])))
            new_lbl = ("RELEASED QC | " + ", ".join(tags)) if tags else ""
            if core.clean_str(r.get("approval_qc")) != new_lbl:
                per_label.setdefault(new_lbl, []).append(r["id"])
        for lbl, ids in per_label.items():
            for i in range(0, len(ids), 200):
                supabase.table(TBL_STOK_RAK).update({"approval_qc": lbl}).in_("id", ids[i:i + 200]).execute()
    except Exception:
        pass


def kebutuhan_pasti_customer_lain(df_jadwal: pd.DataFrame, jk: str, cust: str, pn: str, upp: int) -> int:
    """Sisa kebutuhan (dus/sak) jadwal PASTI customer lain untuk item & tanggal yang sama; tidak dihabiskan sisa space / all stok."""
    if df_jadwal is None or df_jadwal.empty or upp <= 0:
        return 0
    sub = df_jadwal[(df_jadwal["Jadwal Kirim"] == jk) & (df_jadwal["Target Penerima"] != cust)
                    & (df_jadwal["Part Number"].astype(str).str.upper() == pn)
                    & (~df_jadwal["Status"].str.upper().isin(["COMPLETED", "CANCELLED", "BATAL"]))]
    tot = 0
    for _, r in sub.iterrows():
        if _plot.baca_mode(r.get("Catatan", "")):
            continue
        tot += max(0, (safe_int(r.get("Qty_Pallet"), 0) - safe_int(r.get("Realisasi_Pallet"), 0)) * upp
                   + safe_int(r.get("Qty_Pecahan"), 0) - safe_int(r.get("Realisasi_Pecahan"), 0))
    return tot


# ==========================================================
# MUAT TAMBAHAN: order CSD yang belum ada di jadwal (mis. malam hari, Admin sudah pulang)
# ==========================================================
SUMBER_TAMBAHAN = "Sumber: Muat Tambahan"
STATUS_TUTUP = ("COMPLETED", "CANCELLED", "BATAL", "IN_STAGING", "SELESAI")


def _jam_tag() -> str:
    return datetime.now(ZONA_WIB).strftime("%d/%m %H:%M")


def tanda_tambahan(df_j: pd.DataFrame, jk: str, cust: str) -> str:
    """Label kecil di kartu customer bila jadwalnya order tambahan."""
    if df_j is None or df_j.empty or "Catatan" not in df_j.columns:
        return ""
    sub = df_j[(df_j["Jadwal Kirim"] == jk) & (df_j["Target Penerima"] == cust) & (~df_j["Status"].str.upper().isin(["CANCELLED", "BATAL"]))]
    if not any(_plot.baca_tambahan(c) for c in sub["Catatan"]):
        return ""
    return " <span style='background:#7C3AED;color:#fff;padding:2px 7px;border-radius:6px;font-size:11px;'>TAMBAHAN</span>"


def _jadwal_ringkas(df_j: pd.DataFrame) -> list:
    hasil = []
    for _, r in (df_j.iterrows() if df_j is not None and not df_j.empty else []):
        tgl = pd.to_datetime(r.get("Jadwal Kirim"), format="%d-%m-%Y", errors="coerce")
        hasil.append({"id": r.get("id"), "pn": r.get("Part Number"), "cust": r.get("Target Penerima"), "tgl": tgl.date() if pd.notna(tgl) else None,
                      "status": r.get("Status"), "qty_p": safe_int(r.get("Qty_Pallet"), 0), "qty_d": safe_int(r.get("Qty_Pecahan"), 0),
                      "real_p": safe_int(r.get("Realisasi_Pallet"), 0), "real_d": safe_int(r.get("Realisasi_Pecahan"), 0),
                      "approved": [core.clean_str(x.get("lot_number")) for x in parse_json_list(r.get("approved_lots"))]})
    return hasil


def _saran_tambahan(rj, df_j: pd.DataFrame, data_rak: list, hold_rows: list, lewati=()) -> tuple:
    """(saran, unit per palet, satuan) untuk 1 baris jadwal tambahan."""
    pn = core.clean_str(rj.get("Part Number")).upper()
    upp, _, _ = get_konversi_palet_item(pn, core.clean_str(rj.get("Nama Produk")))
    kunci = _hold.kunci_hold(hold_rows)
    boleh = lambda r: (not core.clean_str(r.get("Jadwal Kirim")) and not core.clean_str(r.get("Target Penerima"))
                       and not _hold.lot_dihold(pn, core.clean_str(r.get("Lot Number")) or "-", kunci))
    butuh = safe_int(rj.get("Qty_Pallet"), 0) * max(upp, 1) + safe_int(rj.get("Qty_Pecahan"), 0)
    kemarin = datetime.now(ZONA_WIB).date() - timedelta(days=1)
    return (_plot.saran_rak(data_rak, pn, upp, butuh, _jadwal_ringkas(df_j), kecuali={rj.get("id")}, sejak=kemarin, boleh=boleh, lewati_lot=lewati),
            upp, core.get_satuan_kemasan(pn))


def simpan_muat_tambahan(cust: str, csd: str, items: list, operator: str) -> int:
    """
    items: [{pn, nama, p, d, ball, sisa}] -> baris jadwal hari ini, status menunggu QC.
    Item yang sudah ada di muatan yang sama ditambahkan jumlahnya (lot yang sudah di-approve QC tetap berlaku).
    """
    kini = datetime.now(ZONA_WIB)
    jk, iso = kini.strftime("%d-%m-%Y"), datetime.now(timezone.utc).isoformat()
    tag = _plot.buat_tag_tambahan(csd, f"Op {operator}", _jam_tag())
    lama = (supabase.table(TBL_JADWAL_PENGIRIMAN).select("*").eq("jadwal_kirim", jk).eq("target_penerima", cust).execute().data or [])
    lama = {core.clean_str(r.get("part_number")).upper(): r for r in lama if core.clean_str(r.get("status")).upper() not in ("CANCELLED", "BATAL")}
    baru, ubah = [], []
    for it in items:
        isi_p, pcs_d = get_konversi_pcs_item(it["pn"], it["nama"])
        pcs = it["p"] * isi_p + it["d"] * pcs_d
        jml = f"{it['ball']}ball" if it["ball"] else f"{it['p']}P" + (f"+{it['d']}{core.get_satuan_kemasan(it['pn']).lower()}" if it["d"] else "")
        ekor = ((" | " + _plot.buat_tag_mode(_plot.MODE_SISA)) if it["sisa"] else "") + (
            " | Area Botol | " + _plot.buat_tag_luar_rak(it["ball"], "ball", "-", "Area Botol") if it["ball"] else "")
        r = lama.get(it["pn"])
        if r:
            sudah = safe_int(r.get("realisasi_pallet"), 0) or safe_int(r.get("realisasi_pecahan"), 0)
            ubah.append((r["id"], {
                "qty_pallet": safe_int(r.get("qty_pallet"), 0) + it["p"], "qty_pecahan": safe_int(r.get("qty_pecahan"), 0) + it["d"],
                "qty_pcs": safe_int(r.get("qty_pcs"), 0) + pcs, "status": "PARTIAL_OUTBOUND" if sudah else "PLOTTED",
                "catatan": f"{core.clean_str(r.get('catatan'))} | Tambah: {jml} | {tag}{ekor}", "updated_at": iso}))
        else:
            baru.append({
                "jadwal_kirim": jk, "tanggal_kirim": kini.date().isoformat(), "target_penerima": cust, "tujuan_kirim": cust,
                "part_number": it["pn"], "nama_produk": it["nama"], "qty_pallet": it["p"], "qty_pecahan": it["d"], "qty_pcs": pcs,
                "realisasi_pallet": 0, "realisasi_pecahan": 0, "realisasi_pcs": 0, "approved_lots": [], "skipped_lots": [], "status": "PLOTTED",
                "catatan": f"Order: {jml} | {SUMBER_TAMBAHAN} | {tag}{ekor}", "created_by": operator, "updated_at": iso})
    if baru:
        supabase.table(TBL_JADWAL_PENGIRIMAN).insert(baru).execute()
    for j_id, isi in ubah:
        supabase.table(TBL_JADWAL_PENGIRIMAN).update(isi).eq("id", j_id).execute()
    daftar = "; ".join(f"{it['nama']} {it['ball']} ball" if it["ball"] else f"{it['nama']} {format_qty_label(it['p'], it['d'], core.get_satuan_kemasan(it['pn']))}"
                       + (" (sisa space)" if it["sisa"] else "") for it in items)
    catat_log_outbound_supabase(
        arus="KOREKSI", jenis="JADWAL TAMBAHAN", kolom="JADWAL", baris=0, produk="Muat tambahan", part_num="-", no_lot="-", pallet_utuh=0, pecahan=0,
        total_pcs=0, tujuan_kategori=f"JADWAL: {cust} ({jk})", detail_sistem=daftar, operator_name=operator, keterangan=f"CSD: {csd} | {daftar}")
    _segarkan_data_rak()
    core.kirim_notif_telegram(
        f"🆕 <b>MUAT TAMBAHAN, MENUNGGU QC</b>\n🏢 {core.escape_html(cust)} ({jk})\n"
        + "\n".join(f"• {core.escape_html(x)}" for x in daftar.split("; "))
        + f"\n🗣️ CSD: {core.escape_html(csd)} • 👤 {core.escape_html(operator)}")
    return len(baru) + len(ubah)


def render_form_muat_tambahan(df_j: pd.DataFrame, data_rak: list):
    if st.button("🔙 KEMBALI", key="btn_tb_batal"):
        for k in ("_tb_buka", "_tb_item"):
            st.session_state.pop(k, None)
        st.rerun()
    st.markdown("### ➕ Muat Tambahan")
    st.caption("Untuk order CSD yang belum ada di jadwal hari ini. QC tetap memeriksa sebelum barang dimuat.")
    jk = datetime.now(ZONA_WIB).strftime("%d-%m-%Y")
    dasar = lambda n: re.sub(r"\s+\d{1,2}$", "", core.clean_str(n))
    semua_cust = sorted({dasar(c) for c in (df_j["Target Penerima"] if not df_j.empty else []) if core.clean_str(c)})
    lain = "✏️ Customer lain, ketik namanya"
    pil = st.selectbox("Customer", [None] + semua_cust + [lain], format_func=lambda x: x or "Pilih customer", key="tb_cust")
    cust = core.clean_str(st.text_input("Nama customer", key="tb_cust_baru")) if pil == lain else (pil or "")
    csd = core.clean_str(st.text_input("Nama CSD yang memberi order", key="tb_csd"))
    if cust and not df_j.empty:
        hari_ini = df_j[(df_j["Jadwal Kirim"] == jk) & (~df_j["Status"].str.upper().isin(["CANCELLED", "BATAL"]))]
        sama = [n for n in dict.fromkeys(hari_ini["Target Penerima"]) if dasar(n).upper() == dasar(cust).upper()]
        if sama:
            buka = [n for n in sama if not hari_ini[hari_ini["Target Penerima"] == n]["Status"].str.upper().isin(STATUS_TUTUP).all()]
            truk_baru = _plot.nama_truk_berikutnya(cust, sama)
            cust = st.radio(f"{dasar(cust)} sudah ada di jadwal hari ini", [truk_baru] + buka, key=f"tb_truk_{dasar(cust)}",
                            format_func=lambda n: f"Truk baru: {n}" if n == truk_baru else f"Satu truk dengan {n}")

    items = st.session_state.setdefault("_tb_item", [])
    ke = st.session_state.setdefault("_tb_ke", 0)
    with st.container(border=True):
        stok = {}
        for d in data_rak:
            pn_d = core.clean_str(d.get("Part Number")).upper()
            if pn_d and core.clean_str(d.get("Kolom")).upper() in KOLOM_RACKING_AG:
                stok.setdefault(pn_d, [core.clean_str(d.get("Nama Produk")), 0])[1] += 1
        nama = {pn: n for pn, (n, _) in stok.items()}
        if not df_master.empty and "Part Number" in df_master.columns:
            for pn_m, nm_m in zip(df_master["Part Number"], df_master["Nama Barang"]):
                if core.clean_str(pn_m):
                    nama.setdefault(core.clean_str(pn_m).upper(), core.clean_str(nm_m))
        opsi = sorted(nama, key=lambda p: (0 if p in stok or _ak.is_luar_rak(p) else 1, nama[p]))
        pn = st.selectbox("Barang", [None] + opsi, key=f"tb_pn_{ke}", format_func=lambda p: "Pilih atau ketik nama barang" if not p else (
            f"{nama[p]} · {p}" + (f" · {stok[p][1]} palet di rak" if p in stok else (" · luar rak" if _ak.is_luar_rak(p) else " · tidak ada di rak"))))
        if pn:
            sat = core.get_satuan_kemasan(pn)
            luar = _ak.is_luar_rak(pn)
            p = d = ball = 0
            if luar:
                ball = int(st.number_input("Jumlah (ball)", min_value=0, step=1, key=f"tb_ball_{ke}"))
            else:
                upp, _, _ = get_konversi_palet_item(pn, nama[pn])
                c1, c2 = st.columns(2)
                p = int(c1.number_input("Palet utuh", min_value=0, step=1, key=f"tb_p_{ke}"))
                d = int(c2.number_input(f"Pecahan ({sat})", min_value=0, max_value=max(upp - 1, 0) if upp > 0 else None, step=1, key=f"tb_d_{ke}"))
            sisa = st.checkbox("Sisa space (muatan boleh kurang atau lebih)", key=f"tb_sisa_{ke}")
            if st.button("➕ TAMBAHKAN BARANG", width="stretch", disabled=not (p or d or ball), key=f"tb_add_{ke}"):
                items[:] = [x for x in items if x["pn"] != pn] + [{"pn": pn, "nama": nama[pn], "p": p, "d": d, "ball": ball, "sisa": sisa}]
                st.session_state["_tb_ke"] = ke + 1
                st.rerun()
    for i, it in enumerate(list(items)):
        c1, c2 = st.columns([5, 1])
        c1.markdown(f"**{it['nama']}** · " + (f"{it['ball']} ball" if it["ball"] else format_qty_label(it["p"], it["d"], core.get_satuan_kemasan(it["pn"])))
                    + (" · sisa space" if it["sisa"] else ""))
        if c2.button("✖", key=f"tb_hapus_{ke}_{i}"):
            items.pop(i)
            st.rerun()
    kurang = [t for t, ok in (("customer", cust), ("nama CSD", len(csd) >= 3), ("barang", items)) if not ok]
    if kurang:
        st.caption("Belum diisi: " + ", ".join(kurang) + ".")
    if st.button("💾 SIMPAN DAN MINTA QC", type="primary", width="stretch", disabled=bool(kurang), key="btn_tb_simpan"):
        kirim, op = list(items), st.session_state.operator
        st.session_state["_tb_item"] = []          # tekan dua kali tidak menyimpan dua kali
        try:
            simpan_muat_tambahan(cust, csd, kirim, op)
        except Exception as e:
            _err.catat("LTOut2.py · render_form_muat_tambahan", e)
            st.session_state["_tb_item"] = kirim
            st.error(f"❌ Belum tersimpan: {e}. Silakan ulangi.")
            return
        for k in ("_tb_buka", "_tb_item"):
            st.session_state.pop(k, None)
        st.session_state.out_jadwal_pilih, st.session_state.out_customer_pilih = jk, cust
        st.session_state.pop("_auto_alloc_sig_map", None)
        st.toast("Tersimpan, QC sudah diberi tahu.", icon="✅")
        pindah_slide(2)
        st.rerun()


def simpan_lisan_rak(rj, saran: dict, qc: str, operator: str) -> bool:
    """QC memeriksa langsung di rak: lot yang disarankan di-approve atas namanya, COA terkunci sampai disahkan di aplikasi QC."""
    row = (supabase.table(TBL_JADWAL_PENGIRIMAN).select("*").eq("id", rj["id"]).execute().data or [{}])[0]
    if parse_json_list(row.get("approved_lots")) or core.clean_str(row.get("status")).upper() in STATUS_TUTUP:
        return False        # QC sudah memutuskan sendiri di aplikasinya
    qc = re.sub(r"[\[\]|()]", " ", qc).strip()
    waktu = datetime.now(ZONA_WIB).strftime("%Y-%m-%d %H:%M:%S")
    lots = [{"lot_number": lot, "lokasi": " • ".join(b["lokasi"] for b in saran["baris"] if b["lot"] == lot), "stok_palet": 0, "stok_pecahan": 0,
             "total_pcs": 0, "pic": f"{qc}, lisan, dicatat {operator}", "waktu": waktu, "cadangan": False} for lot in saran["lots"]]
    supabase.table(TBL_JADWAL_PENGIRIMAN).update({
        "approved_lots": lots, "status": "QC_PARTIAL" if saran["kurang"] > 0 else "QC_APPROVED",
        "catatan": f"{core.clean_str(row.get('catatan'))} | {_plot.buat_tag_lisan(qc, operator, _jam_tag())}",
        "updated_at": datetime.now(timezone.utc).isoformat()}).eq("id", rj["id"]).execute()
    catat_log_outbound_supabase(
        arus="KOREKSI", jenis="APPROVAL QC (LISAN)", kolom="RQC", baris=0, produk=core.clean_str(rj.get("Nama Produk")),
        part_num=core.clean_str(rj.get("Part Number")), no_lot=f"{len(lots)} lot", pallet_utuh=0, pecahan=0, total_pcs=0,
        tujuan_kategori=f"APPROVE QC: {core.clean_str(rj.get('Target Penerima'))}", detail_sistem=", ".join(saran["lots"]), operator_name=operator,
        keterangan=f"QC {qc} memeriksa langsung, dicatat {operator}. Belum disahkan di aplikasi QC.")
    return True


def render_tunggu_qc_tambahan(df_detail: pd.DataFrame, df_j: pd.DataFrame, data_rak: list, hold_rows: list, jk: str, cust: str):
    """Order tambahan yang belum di-approve: rak yang disarankan + catatan QC yang memeriksa langsung."""
    if df_detail.empty:
        return
    tb = [r for _, r in df_detail.iterrows() if _plot.baca_tambahan(r.get("Catatan")) and r["Status"].upper() not in STATUS_TUTUP]
    if not tb:
        return
    info = _plot.baca_tambahan(tb[-1]["Catatan"])
    st.caption(f"🆕 Order tambahan dari CSD {info['csd'] or '-'} · {info['oleh']} · {info['waktu']}")
    tunggu = [r for r in tb if not parse_json_list(r.get("approved_lots")) and (safe_int(r["Qty_Pallet"], 0) or safe_int(r["Qty_Pecahan"], 0))]
    if tunggu:
        with st.container(border=True):
            st.markdown("**📍 Rak yang disarankan**")
            st.caption("Tunjukkan ke QC. Jangan diturunkan sebelum QC setuju.")
            tawar = {r["id"]: _saran_tambahan(r, df_j, data_rak, hold_rows) for r in tunggu}
            semua_lot = list(dict.fromkeys(lot for s, _, _ in tawar.values() for lot in s["lots"]))
            tolak = st.multiselect("Lot yang tidak lolos QC", semua_lot, key=f"tb_tolak_{jk}_{cust}", placeholder="Kosongkan bila semua lolos") if semua_lot else []
            if tolak:
                tawar = {r["id"]: _saran_tambahan(r, df_j, data_rak, hold_rows, tolak) for r in tunggu}
            for r in tunggu:
                s, upp, sat = tawar[r["id"]]
                teks = [f"**{r['Nama Produk']}**"]
                for i, b in enumerate(s["baris"], 1):
                    teks.append(f"{i}. **{lokasi_lapangan(b['lokasi'])}** · {format_qty_label(*units_to_pd(b['unit'], upp), sat) if upp > 0 else b['unit']}"
                                f" · lot `{b['lot']}` · ambil dari {b['sisi']}"
                                + (f" · ⚠️ juga disiapkan untuk {', '.join(b['dipakai_juga'])}" if b["dipakai_juga"] else ""))
                st.markdown("  \n".join(teks))
                if s["kurang"] > 0:
                    st.warning(f"Stok rak kurang {format_qty_label(*units_to_pd(s['kurang'], upp), sat) if upp > 0 else s['kurang']}. Kekurangannya diambil dari produksi.")
            if any(s["lots"] for s, _, _ in tawar.values()):
                st.divider()
                st.markdown("**QC sudah memeriksa langsung?**")
                qc = core.clean_str(st.text_input("Nama QC", key="tb_lisan_nama"))
                yakin = st.checkbox("QC setuju lot di atas dimuat", key="tb_lisan_cek")
                if st.button("SIMPAN PERSETUJUAN QC", width="stretch", disabled=not (yakin and len(qc) >= 3), key="btn_tb_lisan"):
                    op, n = st.session_state.operator, 0
                    for r in tunggu:
                        if tawar[r["id"]][0]["lots"]:
                            n += bool(simpan_lisan_rak(r, tawar[r["id"]][0], qc, op))
                    _segarkan_data_rak()
                    if n:
                        core.kirim_notif_telegram(
                            f"⚠️ <b>QC MEMERIKSA LANGSUNG</b>\n🏢 {core.escape_html(cust)} ({core.escape_html(jk)})\n"
                            f"👤 QC: {core.escape_html(qc)} • dicatat {core.escape_html(op)}\nMohon disahkan di aplikasi QC. COA terkunci sampai disahkan.")
                    for k in ("tb_lisan_nama", "tb_lisan_cek"):
                        st.session_state.pop(k, None)
                    st.toast("Persetujuan QC tersimpan." if n else "QC baru saja memutuskan di aplikasinya.", icon="✅")
                    st.rerun()
    bisa_batal = [r for r in tb if SUMBER_TAMBAHAN in r["Catatan"] and not safe_int(r["Realisasi_Pallet"], 0) and not safe_int(r["Realisasi_Pecahan"], 0)]
    if bisa_batal and not log_muat_customer(jk, cust):
        with st.expander("Salah input? Batalkan tambahan ini"):
            for r in bisa_batal:
                if st.button(f"BATALKAN {r['Nama Produk']}", width="stretch", key=f"btn_tb_batalkan_{r['id']}"):
                    op = st.session_state.operator
                    supabase.table(TBL_JADWAL_PENGIRIMAN).update({"status": "CANCELLED", "updated_at": datetime.now(timezone.utc).isoformat()}).eq("id", r["id"]).execute()
                    catat_log_outbound_supabase(
                        arus="KOREKSI", jenis="BATAL JADWAL TAMBAHAN", kolom="JADWAL", baris=0, produk=r["Nama Produk"], part_num=r["Part Number"], no_lot="-",
                        pallet_utuh=0, pecahan=0, total_pcs=0, tujuan_kategori=f"JADWAL: {cust} ({jk})", detail_sistem="Dibatalkan sebelum dimuat",
                        operator_name=op, keterangan=f"Dibatalkan {op}")
                    _segarkan_data_rak()
                    core.kirim_notif_telegram(f"❌ <b>MUAT TAMBAHAN DIBATALKAN</b>\n🏢 {core.escape_html(cust)} ({core.escape_html(jk)})\n• {core.escape_html(r['Nama Produk'])}\n👤 {core.escape_html(op)}")
                    if len(df_detail) == 1:
                        pindah_slide(1)
                    st.rerun()


def render_tanda_rak_terisi():
    """Barang bongkaran sudah naik rak, tetapi part number-nya belum terdaftar: raknya ditandai supaya Inbound tidak diarahkan ke sana."""
    tanda = core.lorong_ditandai()
    with st.expander("📌 Tandai rak terisi, belum diinput" + (f" ({len(tanda)})" if tanda else ""), expanded=False):
        for loc, x in tanda.items():
            c1, c2 = st.columns([4, 1])
            c1.markdown(f"**{x['baris']}{x['kolom']}** · {x['barang']} · ±{x['palet']} palet · {x['operator']}")
            if c2.button("Lepas", key=f"lepas_tanda_{loc}", width="stretch"):
                core.lepas_tanda_rak(x["kolom"], x["baris"], st.session_state.operator)
                st.rerun()
        st.caption("Dipakai bila barang bongkaran sudah naik rak tetapi tidak ada di daftar barang. Foto labelnya, lalu kirim ke administrator RMS.")
        ke = st.session_state.setdefault("_tr_ke", 0)
        c1, c2 = st.columns(2)
        bar = c1.selectbox("Baris", list(range(1, 29)), key=f"tr_bar_{ke}")
        kol = c2.selectbox("Level", core.get_kolom_valid_baris(int(bar)), key=f"tr_kol_{ke}_{bar}")
        barang = core.clean_str(st.text_input("Nama barang / part number di label", key=f"tr_barang_{ke}"))
        c3, c4 = st.columns(2)
        palet = int(c3.number_input("Jumlah palet", min_value=0, max_value=46, step=1, key=f"tr_palet_{ke}"))
        tgl = c4.date_input("Tanggal datang", value=datetime.now(ZONA_WIB).date(), format="DD/MM/YYYY", key=f"tr_tgl_{ke}")
        sisi = st.radio("Masuk dari", ["DEPAN", "BELAKANG"], horizontal=True, key=f"tr_sisi_{ke}")
        if st.button(f"📌 TANDAI RAK {bar}{kol}", width="stretch", disabled=not (barang and palet), key=f"btn_tr_{ke}"):
            op = st.session_state.operator
            st.session_state["_tr_ke"] = ke + 1
            try:
                core.tandai_rak_terisi(kol, int(bar), barang, palet, sisi, tgl.strftime("%d/%m/%Y"), op)
            except Exception as e:
                _err.catat("LTOut2.py · render_tanda_rak_terisi", e)
                st.session_state["_tr_ke"] = ke
                st.error(f"❌ Belum tersimpan: {e}")
                return
            core.kirim_notif_telegram(f"📌 <b>RAK TERISI, BELUM DIINPUT</b>\nRak <b>{bar}{kol}</b> • ±{palet} palet • masuk dari {sisi}\n"
                                      f"{core.escape_html(barang)} • datang {tgl.strftime('%d/%m/%Y')}\n👤 {core.escape_html(op)}")
            st.toast(f"Rak {bar}{kol} ditandai.", icon="📌")
            st.rerun()


def lot_jadwal_lain(df_app: pd.DataFrame, df_detail: pd.DataFrame, df_j: pd.DataFrame, data_rak: list, hold_rows: list) -> dict:
    """
    Order tambahan tidak mengambil lot yang sudah disiapkan QC untuk jadwal lain, selama lot lain yang di-approve cukup.
    Return format yang sama dengan `muat_reservasi_lain`: {'Lokasi_PN_Lot': {'units', 'info'}} = bagian yang ditahan.
    """
    tahan = {}
    if df_app.empty or df_detail.empty:
        return tahan
    kemarin = datetime.now(ZONA_WIB).date() - timedelta(days=1)
    for _, r in df_detail.iterrows():
        pn = core.clean_str(r.get("Part Number")).upper()
        if not _plot.baca_tambahan(r.get("Catatan")) or core.clean_str(r.get("Status")).upper() in STATUS_TUTUP:
            continue
        idx = df_app.index[df_app["Part Number"] == pn]
        upp, _, _ = get_konversi_palet_item(pn, core.clean_str(r.get("Nama Produk")))
        if not len(idx) or upp <= 0:
            continue
        stok_lot = {}
        for i in idx:
            lot = df_app.at[i, "Lot Number"]
            stok_lot[lot] = stok_lot.get(lot, 0) + int(df_app.at[i, "Pallet"]) * upp + int(df_app.at[i, "Dus"])
        jadwal = _jadwal_ringkas(df_j)
        dipesan, milik = _plot.lot_dipesan_lain(jadwal, pn, upp, stok_lot, kecuali={r.get("id")}, sejak=kemarin)
        if not dipesan:
            continue
        tgt = safe_int(r["Qty_Pallet"], 0) * upp + safe_int(r["Qty_Pecahan"], 0)
        butuh = _plot.batas_unit(_plot.baca_mode(r.get("Catatan")), tgt) - safe_int(r["Realisasi_Pallet"], 0) * upp - safe_int(r["Realisasi_Pecahan"], 0)
        kunci = _hold.kunci_hold(hold_rows)
        boleh = lambda x, p=pn, lots=set(stok_lot): (core.clean_str(x.get("Lot Number")) or "-") in lots and not _hold.lot_dihold(
            p, core.clean_str(x.get("Lot Number")) or "-", kunci) and not core.clean_str(x.get("Jadwal Kirim"))
        saran = _plot.saran_rak(data_rak, pn, upp, max(butuh, 0), jadwal, kecuali={r.get("id")}, sejak=kemarin, boleh=boleh)
        jatah = {}
        for b in saran["baris"]:
            jatah[(b["lokasi"], b["lot"])] = jatah.get((b["lokasi"], b["lot"]), 0) + b["unit"]
        for i in idx:
            punya = int(df_app.at[i, "Pallet"]) * upp + int(df_app.at[i, "Dus"])
            boleh_u = min(punya, jatah.get((df_app.at[i, "Lokasi"], df_app.at[i, "Lot Number"]), 0))
            jatah[(df_app.at[i, "Lokasi"], df_app.at[i, "Lot Number"])] = jatah.get((df_app.at[i, "Lokasi"], df_app.at[i, "Lot Number"]), 0) - boleh_u
            if boleh_u < punya:
                lot = df_app.at[i, "Lot Number"]
                tahan[f"{df_app.at[i, 'Lokasi']}_{pn}_{lot}"] = {"units": punya - boleh_u, "info": milik.get(lot) or ["cadangan"]}
    return tahan




def jadwal_fleksibel_terbuka(jk_aktif: str, cust_aktif: str) -> list:
    """Baris sisa space / all stok customer ini yang belum ditutup."""
    res_j = (supabase.table(TBL_JADWAL_PENGIRIMAN).select("*")
             .eq("jadwal_kirim", core.clean_str(jk_aktif))
             .eq("target_penerima", core.clean_str(cust_aktif)).execute())
    return [r for r in (res_j.data or [])
            if _plot.baca_mode(r.get("catatan"))
            and core.clean_str(r.get("status")).upper() not in ("CANCELLED", "BATAL", "COMPLETED")]


def tutup_jadwal_fleksibel(jk_aktif: str, cust_aktif: str, operator_name: str):
    """
    Truk penuh: tutup semua baris sisa space / all stok customer ini dengan qty yang benar-benar termuat.
    UNDO tetap tersedia (digabung dengan transaksi muat terakhir customer yang sama).
    """
    rows = jadwal_fleksibel_terbuka(jk_aktif, cust_aktif)
    if not rows:
        return
    for rj in rows:
        supabase.table(TBL_JADWAL_PENGIRIMAN).update({
            "status": "COMPLETED", "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", rj["id"]).execute()
    log_muat_customer.clear()
    pay = st.session_state.get("ltout2_undo_payload")
    kunci = (core.clean_str(jk_aktif), core.clean_str(cust_aktif))
    if pay and tuple(pay.get("kunci_jadwal") or ()) == kunci:
        ada = {r.get("id") for r in pay.get("backup_jadwal") or []}
        pay["backup_jadwal"] = list(pay.get("backup_jadwal") or []) + [r for r in rows if r.get("id") not in ada]
        pay["msg"] = str(pay.get("msg", "")) + "  \n🚚 Truk penuh, jadwal ditutup"
    else:
        pay = {"msg": f"🚚 Truk penuh: jadwal {cust_aktif} ({jk_aktif}) ditutup oleh {operator_name}",
               "backup_kolom": {}, "backup_jadwal": rows, "log_ids": []}
    pay["kunci_jadwal"] = kunci
    st.session_state.ltout2_undo_payload = pay


# ==========================================================
# KONFIRMASI BERTAHAP (PER RAK / PER BARANG LUAR RAK)
# ==========================================================
# Setiap rak dikonfirmasi begitu barangnya turun: stok langsung berkurang, sehingga lorong yang kosong bisa
# langsung dipakai Inbound. Muatan ditutup dengan "Selesai muat" (1 laporan untuk grup).
#
# Fungsi `proses_*` di bawah SENGAJA tidak memanggil st.* sama sekali. Streamlit menghentikan skrip di panggilan
# st.* berikutnya bila operator menekan tombol lain / koneksi putus; tanpa st.* di tengah, urutan
# stok -> log -> jadwal selalu selesai utuh. Hasilnya dititipkan ke dict `tampung` dan ditampilkan pada run berikutnya.
JENIS_LOG_RAK = "OUTBOUND PENGIRIMAN"
JENIS_LOG_SELESAI = "SELESAI MUAT"
TANDA_BERTAHAP = "Per Rak"
MAKS_UNDO = 10


def ringkas_lorong(slot_dicts: list) -> list:
    """Isi fisik 1 lorong (urutan palet, item, lot, isi) tanpa label QC -> mendeteksi perubahan sejak layar dibuka."""
    return sorted(
        (safe_int(d.get("Pallet Ke"), 0), core.clean_str(d.get("Part Number")).upper(), core.clean_str(d.get("Lot Number")),
         (core.clean_str(d.get("Keterangan")) or "Utuh").upper())
        for d in slot_dicts or [] if core.clean_str(d.get("Part Number"))
    )


def isi_lorong_dari(data: list, kolom: str, baris: int) -> list:
    return [d for d in data or [] if core.clean_str(d.get("Kolom")).upper() == kolom and safe_int(d.get("Baris"), 0) == baris]


def _luar_rak_belum_tercatat(rj: dict) -> bool:
    """True bila jadwal ini masih punya barang luar rak yang belum dimuat (yang di-skip QC tidak ditunggu)."""
    tags = _plot.baca_tag_luar_rak(rj.get("catatan", ""))
    refs = {f"REF:J{rj['id']}-T{i}" for i, t in enumerate(tags, start=1) if not _plot.is_skip_luar(t)}
    return bool(refs) and not refs <= cek_ref_luar_rak_tercatat(sorted(refs))


def _ubah_realisasi_baris(j_id, delta_u: int, delta_p: int, delta_d: int, delta_pcs: int, u_per_p: int):
    """
    Tambah / kurangi realisasi 1 baris jadwal. Penulisan hanya berhasil bila angkanya belum diubah forklift lain
    sejak dibaca; bila sudah, dibaca ulang lalu dicoba lagi (2 forklift boleh memuat customer yang sama).
    Return baris jadwal SEBELUM diubah.
    """
    for ke in range(6):
        res = supabase.table(TBL_JADWAL_PENGIRIMAN).select("*").eq("id", j_id).execute()
        if not res.data:
            return None
        rj = res.data[0]
        lama_p, lama_d = safe_int(rj.get("realisasi_pallet"), 0), safe_int(rj.get("realisasi_pecahan"), 0)
        tgt_p, tgt_d = safe_int(rj.get("qty_pallet"), 0), safe_int(rj.get("qty_pecahan"), 0)
        baru_pcs = max(0, safe_int(rj.get("realisasi_pcs"), 0) + delta_pcs)
        if u_per_p > 0:
            baru_u = max(0, lama_p * u_per_p + lama_d + delta_u)
            baru_p, baru_d = divmod(baru_u, u_per_p)
            tgt_u = tgt_p * u_per_p + tgt_d
            penuh, kosong = tgt_u > 0 and baru_u >= tgt_u, baru_u == 0
        else:
            baru_p, baru_d = max(0, lama_p + delta_p), max(0, lama_d + delta_d)
            penuh = (tgt_p > 0 or tgt_d > 0) and baru_p >= tgt_p and baru_d >= tgt_d
            kosong = baru_p == 0 and baru_d == 0
        # Sisa space / all stok ditutup lewat "Selesai muat"; barang luar rak yang belum dimuat tetap ditunggu
        if penuh and (_plot.baca_mode(rj.get("catatan")) or _luar_rak_belum_tercatat(rj)):
            penuh = False
        status = "COMPLETED" if penuh else ("QC_APPROVED" if kosong and baru_pcs == 0 else "PARTIAL_OUTBOUND")
        q = supabase.table(TBL_JADWAL_PENGIRIMAN).update({
            "realisasi_pallet": int(baru_p), "realisasi_pecahan": int(baru_d), "realisasi_pcs": int(baru_pcs),
            "status": status, "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", j_id)
        for kol_r in ("realisasi_pallet", "realisasi_pecahan"):
            q = q.is_(kol_r, "null") if rj.get(kol_r) is None else q.eq(kol_r, rj.get(kol_r))
        if q.execute().data:
            return copy.deepcopy(rj)
        time.sleep(0.2 * (ke + 1))
    raise RuntimeError("Progres jadwal sedang diubah forklift lain.")


def sinkronkan_realisasi_ke_jadwal_db(jk_aktif: str, cust_aktif: str, ringkasan_eks: list, backup_kolom_acc: dict = None) -> list:
    """
    Realisasi jadwal customer ditambah (atau dikurangi, bila Turun_P / Turun_D negatif) sebesar muatan ini.
    Return snapshot baris jadwal sebelum diubah (untuk UNDO).
    """
    agg = {}
    for item in ringkasan_eks or []:
        pn = core.clean_str(item.get("Part Number")).upper()
        if not pn:
            continue
        u_per_p, _, _ = get_konversi_palet_item(pn, item.get("Nama Produk", ""))
        isi_pal, pcs_pec = get_konversi_pcs_item(pn, item.get("Nama Produk", ""))
        tp, td = safe_int(item.get("Turun_P"), 0), safe_int(item.get("Turun_D"), 0)
        a = agg.setdefault(pn, {"p": 0, "d": 0, "u": 0, "pcs": 0, "upp": u_per_p, "pcs_u": pcs_pec})
        a["p"] += tp
        a["d"] += td
        a["u"] += tp * u_per_p + td
        a["pcs"] += tp * isi_pal + td * pcs_pec
    if not agg:
        return []

    res_j = (
        supabase.table(TBL_JADWAL_PENGIRIMAN).select("*")
        .eq("jadwal_kirim", core.clean_str(jk_aktif)).eq("target_penerima", core.clean_str(cust_aktif)).execute()
    )
    rows_j = sorted((r for r in (res_j.data or []) if core.clean_str(r.get("status")).upper() not in ("CANCELLED", "BATAL")),
                    key=lambda r: safe_int(r.get("id"), 0))
    snapshot = []
    for pn, a in agg.items():
        rows_pn = [r for r in rows_j if core.clean_str(r.get("part_number")).upper() == pn]
        if not rows_pn:
            continue
        # Biasanya 1 baris jadwal per item. Bila lebih, dibagi berurutan: baris pertama dipenuhi dulu.
        sisa_u = a["u"]
        for i_r, rj in enumerate(rows_pn if sisa_u >= 0 else rows_pn[::-1]):
            terakhir = i_r == len(rows_pn) - 1
            if len(rows_pn) == 1 or a["upp"] <= 0:
                bagian = sisa_u
            else:
                tgt_u = safe_int(rj.get("qty_pallet"), 0) * a["upp"] + safe_int(rj.get("qty_pecahan"), 0)
                real_u = safe_int(rj.get("realisasi_pallet"), 0) * a["upp"] + safe_int(rj.get("realisasi_pecahan"), 0)
                bagian = sisa_u if terakhir else (min(sisa_u, max(0, tgt_u - real_u)) if sisa_u >= 0 else max(sisa_u, -real_u))
            if bagian == 0 and a["upp"] > 0:
                continue
            pcs_b = a["pcs"] if bagian == a["u"] else bagian * a["pcs_u"]
            snap = _ubah_realisasi_baris(rj["id"], bagian, a["p"], a["d"], pcs_b, a["upp"])
            if snap:
                snapshot.append(snap)
            sisa_u -= bagian
            if sisa_u == 0 or a["upp"] <= 0:
                break
    if backup_kolom_acc is not None:
        bersihkan_label_qc_sisa_lot_tidak_terpakai(set(agg), backup_kolom_acc)
    return snapshot


def tutup_jadwal_bila_lengkap(jk_aktif: str, cust_aktif: str) -> list:
    """Baris jadwal yang tarikan raknya terpenuhi dan semua luar raknya sudah tercatat (atau di-skip QC) -> COMPLETED."""
    snap = []
    res_j = (supabase.table(TBL_JADWAL_PENGIRIMAN).select("*")
             .eq("jadwal_kirim", core.clean_str(jk_aktif)).eq("target_penerima", core.clean_str(cust_aktif)).execute())
    for rj in (res_j.data or []):
        if core.clean_str(rj.get("status")).upper() in ("CANCELLED", "BATAL", "COMPLETED"):
            continue
        upp, _, _ = get_konversi_palet_item(core.clean_str(rj.get("part_number")).upper(), rj.get("nama_produk", ""))
        tgt = safe_int(rj.get("qty_pallet"), 0) * max(upp, 1) + safe_int(rj.get("qty_pecahan"), 0)
        real = safe_int(rj.get("realisasi_pallet"), 0) * max(upp, 1) + safe_int(rj.get("realisasi_pecahan"), 0)
        if tgt > 0 and (real < tgt or _plot.baca_mode(rj.get("catatan", ""))):
            continue
        if tgt <= 0 and not _plot.baca_tag_luar_rak(rj.get("catatan", "")):
            continue
        if _luar_rak_belum_tercatat(rj):
            continue
        snap.append(copy.deepcopy(rj))
        supabase.table(TBL_JADWAL_PENGIRIMAN).update({
            "status": "COMPLETED", "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", rj["id"]).execute()
    return snap


def susun_log_muat(ringkasan_eks: list, ringkasan_ec: list, jk_aktif: str, cust_aktif: str, operator: str,
                   info_lorong: dict) -> list:
    """Baris log 1 rak yang dikonfirmasi: barang keluar ke customer, HOLD QC, dan selisih fisik (EC)."""
    rows = []
    info_l = f" | {TANDA_BERTAHAP} | Sisa lorong: {info_lorong.get('sisa', '-')}"
    if safe_int(info_lorong.get("bongkar"), 0) > 0:
        info_l += f" | Bongkar: {safe_int(info_lorong.get('bongkar'), 0)}P"
    for it in ringkasan_eks:
        isi_pal, pcs_pec = get_konversi_pcs_item(it["Part Number"], it["Nama Produk"])
        tot_pcs = it["Turun_P"] * isi_pal + it["Turun_D"] * pcs_pec
        pec_s = f" + {it['Turun_D']} {it['Satuan']}" if it["Turun_D"] > 0 else ""
        aktual = bool(it.get("Stok_Aktual", True))
        cat_akt, campur = core.clean_str(it.get("Catatan_Aktual")), core.clean_str(it.get("Campur_Detail"))
        qc_pic, qc_syarat = core.clean_str(it.get("QC_PIC")), core.clean_str(it.get("QC_Syarat"))
        porsi = core.format_tag_porsi_lot(it.get("Porsi_Lot") or [])
        sisi = it.get("Sisi_Ambil") or core.sisi_dari_akses(it.get("AksesPintu", ""))
        if it.get("Hold"):
            ket = (f"HOLD QC: {it.get('Hold_Alasan', '')}" + (f" ({it.get('Hold_Ket')})" if it.get("Hold_Ket") else "")
                   + f" | Diserahkan ke QC: {it.get('Hold_QC', '')} | Temuan saat muat {cust_aktif} ({jk_aktif})"
                   + f" | Op: {operator} | Keluar: {it['Turun_P']}P{pec_s}" + (f" | Per Lot: {porsi}" if porsi else ""))
            det = f"HOLD QC | Jadwal {jk_aktif} ({cust_aktif}) | Sisi Ambil: {sisi} | {TANDA_BERTAHAP}"
        else:
            ket = (f"Customer: {cust_aktif} ({jk_aktif}) | Op: {operator} | Keluar: {it['Turun_P']}P{pec_s} | "
                   f"Stok Fisik: {'AKTUAL' if aktual else 'TIDAK AKTUAL'}"
                   + (f" | Komposisi Rak: {campur}" if campur else "") + (f" | Dimuat per Lot: {porsi}" if porsi else "")
                   + (f" | RQC: {qc_pic}" if qc_pic else "") + (f" | Syarat QC: {qc_syarat}" if qc_syarat else "")
                   + (f" ({cat_akt})" if cat_akt else ""))
            det = (f"Jadwal {jk_aktif} | Fisik: {'AKTUAL' if aktual else 'TIDAK AKTUAL'} | Sisi Ambil: {sisi}"
                   + (" (Lorong Campur)" if sisi == "BELAKANG" else "")
                   + (" | Pakai Lot Cadangan QC" if it.get("Lot_Cadangan") else "") + (f" | {porsi}" if porsi else "") + info_l)
        rows.append(baris_log_outbound(
            arus="KELUAR", jenis="HOLD QC (TEMUAN MUAT)" if it.get("Hold") else JENIS_LOG_RAK,
            kolom=it["Kolom"], baris=it["Baris"], produk=it["Nama Produk"], part_num=it["Part Number"], no_lot=it["Lot Number"],
            pallet_utuh=it["Turun_P"], pecahan=it["Turun_D"], total_pcs=tot_pcs,
            tujuan_kategori=f"HOLD QC: {cust_aktif}" if it.get("Hold") else f"OUTBOUND: {cust_aktif}",
            detail_sistem=det, operator_name=operator, keterangan=ket,
        ))
    for ec in ringkasan_ec:
        isi_pal, pcs_pec = get_konversi_pcs_item(ec["Part Number"], ec["Nama Produk"])
        kurang = ec["EC_Jenis"] == "KEKURANGAN"
        rows.append(baris_log_outbound(
            arus="KELUAR" if kurang else "MASUK",
            jenis="EC (Error Correction)" if kurang else "EC (Error Correction - Surplus)",
            kolom=ec["Kolom"], baris=ec["Baris"], produk=ec["Nama Produk"], part_num=ec["Part Number"], no_lot=ec["Lot Number"],
            pallet_utuh=ec["EC_P"], pecahan=ec["EC_D"], total_pcs=ec["EC_P"] * isi_pal + ec["EC_D"] * pcs_pec,
            tujuan_kategori="EC (Error Correction)",
            detail_sistem=f"EC {ec['EC_Jenis']} | Jadwal {jk_aktif} ({cust_aktif}) | {TANDA_BERTAHAP}", operator_name=operator,
            keterangan=(f"Status: EC (Error Correction - {ec['EC_Jenis']}) | Temuan saat muat {cust_aktif} ({jk_aktif}) | Op: {operator} | "
                        f"Qty EC: {ec['EC_P']}P" + (f" + {ec['EC_D']} {ec['Satuan']}" if ec["EC_D"] > 0 else "")
                        + (f" | Catatan: {core.clean_str(ec.get('Catatan_EC'))}" if core.clean_str(ec.get("Catatan_EC")) else "")),
        ))
    return rows


def tulis_log_muat(rows: list) -> list:
    """Semua baris log ditulis sekaligus (dicoba ulang tanpa dobel). Return id log. Gagal -> RuntimeError."""
    dasar = datetime.now(timezone.utc)
    for i, r in enumerate(rows):
        r["waktu_transaksi"] = (dasar + timedelta(milliseconds=i)).isoformat()   # unik per baris
    if not tulis_baris_log(rows):
        raise RuntimeError("riwayat transaksi gagal ditulis")
    try:
        res = (supabase.table(TBL_LOG_MUTASI).select("id").eq("operator", rows[0]["operator"])
               .in_("waktu_transaksi", [r["waktu_transaksi"] for r in rows]).execute())
        return [r["id"] for r in (res.data or [])]
    except Exception:
        return []


def _segarkan_data_rak():
    if hasattr(core.get_all_racking_data, "clear"):
        core.get_all_racking_data.clear()
    log_muat_customer.clear()
    muatan_belum_ditutup.clear()


def proses_konfirmasi_rak(tampung: dict, daftar_eks: list, daftar_ec: list, jk: str, cust: str, operator: str,
                          lokasi: str, isi_tampil: list, info_lorong: dict):
    """1 rak dikonfirmasi turun: stok -> log -> realisasi jadwal. Tanpa st.* (lihat catatan di atas)."""
    kol, bar = lokasi.split("-")[0].upper(), safe_int(lokasi.split("-")[1], 0)
    lok_l = lokasi_lapangan(lokasi)
    try:
        if ringkas_lorong(ambil_isi_lorong(kol, bar)) != ringkas_lorong(isi_tampil):
            raise RuntimeError(f"isi Rak {lok_l} baru saja berubah oleh transaksi lain. Layar sudah diperbarui, cek lagi lalu konfirmasi")
        backup, eks, ec = eksekusi_outbound_keluar_supabase(daftar_eks, daftar_ec, jk, cust)
        undo_lorong = siapkan_undo_lorong(backup, [(kol, bar)])
        try:
            log_ids = tulis_log_muat(susun_log_muat(eks, ec, jk, cust, operator, info_lorong))
        except Exception as e_log:
            core.jalankan_undo_lorong(undo_lorong)       # tanpa riwayat = tidak jadi: stok dikembalikan
            raise RuntimeError(f"{e_log}. Stok dikembalikan, silakan ulangi")
        _segarkan_data_rak()
        muat = [x for x in eks if not x.get("Hold")]
        snap, peringatan = [], ""
        try:
            snap = sinkronkan_realisasi_ke_jadwal_db(jk, cust, muat, backup)
        except Exception as e_j:
            peringatan = f"Stok dan riwayat Rak {lok_l} sudah tersimpan, tetapi progres jadwal belum terbarui ({e_j}). Lapor administrator RMS."
        qty_txt = " + ".join(
            f"{format_qty_label(x['Turun_P'], x['Turun_D'], x['Satuan'])} lot {x['Lot Number']}" for x in muat) or "tidak ada yang dimuat"
        tampung.update({
            "toast": f"Rak {lok_l}: {info_lorong.get('sisa', 'tersimpan')}", "peringatan": peringatan,
            "uid": [f"{x['Lokasi']}_{x['Part Number']}_{x['Lot Number']}" for x in daftar_eks + daftar_ec],
            "undo": {
                "msg": f"Rak {lok_l} • {qty_txt} • 🏢 {cust}", "lorong_undo": undo_lorong, "log_ids": log_ids,
                "backup_jadwal": snap, "kunci_jadwal": (core.clean_str(jk), core.clean_str(cust)),
                "balik": [{"Part Number": x["Part Number"], "Nama Produk": x["Nama Produk"],
                           "Turun_P": -x["Turun_P"], "Turun_D": -x["Turun_D"]} for x in muat],
            },
        })
        hold = [x for x in eks if x.get("Hold")]
        if hold:   # QC perlu tahu saat itu juga, tidak menunggu laporan akhir
            core.kirim_notif_telegram(
                f"🛑 <b>HOLD QC SAAT MUAT</b>\n🏢 {core.escape_html(cust)} ({core.escape_html(jk)})\n" + "\n".join(
                    f"• Rak <b>{lok_l}</b> | {core.escape_html(x['Nama Produk'])} lot <code>{core.escape_html(x['Lot Number'])}</code>: "
                    f"<b>{format_qty_label(x['Turun_P'], x['Turun_D'], x['Satuan'])}</b> — {core.escape_html(x.get('Hold_Alasan', ''))}"
                    f" → QC {core.escape_html(x.get('Hold_QC', ''))}" for x in hold)
                + f"\n👤 {core.escape_html(operator)}")
    except Exception as e:
        _err.catat("LTOut2.py · proses_konfirmasi_rak", e)
        _segarkan_data_rak()
        tampung["error"] = f"Rak {lok_l} belum tersimpan: {e}."


def _sesuaikan_rencana_luar(it: dict, q_akt: int) -> dict:
    """Luar rak kurang dari rencana: jumlah di jadwal menjadi aktual, kekurangannya menambah target rak."""
    kurang = safe_int(it["Qty"], 0) - q_akt
    upp, _, _ = get_konversi_palet_item(it["Part Number"], it["Nama Produk"])
    _, pcs_u = get_konversi_pcs_item(it["Part Number"], it["Nama Produk"])
    tag = _plot.baca_tag_luar_rak(it["Raw"])[0]
    raw_baru = _plot.buat_tag_luar_rak(q_akt, tag["satuan"], tag["lot"], tag["area"], f"{tag['qc']} - muat {q_akt} dari {tag['qty']}")
    for ke in range(4):
        rj = supabase.table(TBL_JADWAL_PENGIRIMAN).select("*").eq("id", it["Jadwal ID"]).execute().data[0]
        cat = rj.get("catatan") or ""
        if it["Raw"] not in cat:
            raise RuntimeError("catatan jadwal baru saja diubah QC")
        tgt = safe_int(rj.get("qty_pallet"), 0) * upp + safe_int(rj.get("qty_pecahan"), 0)
        bar_p, bar_d = divmod(tgt + kurang, upp)
        payload = {"catatan": cat.replace(it["Raw"], raw_baru, 1), "qty_pallet": bar_p, "qty_pecahan": bar_d,
                   "qty_pcs": safe_int(rj.get("qty_pcs"), 0) + kurang * pcs_u, "updated_at": datetime.now(timezone.utc).isoformat()}
        if core.clean_str(rj.get("status")).upper() in ("QC_APPROVED", "COMPLETED"):
            payload["status"] = "PARTIAL_OUTBOUND"
        if supabase.table(TBL_JADWAL_PENGIRIMAN).update(payload).eq("id", rj["id"]).eq("catatan", cat).execute().data:
            return {"id": rj["id"], "status_lama": rj.get("status"), "raw_lama": it["Raw"], "raw_baru": raw_baru, "kurang": kurang, "upp": upp, "pcs": kurang * pcs_u}
        time.sleep(0.2 * (ke + 1))
    raise RuntimeError("jadwal sedang diubah pengguna lain")


def _balikkan_rencana_luar(ub: dict):
    rj = supabase.table(TBL_JADWAL_PENGIRIMAN).select("*").eq("id", ub["id"]).execute().data[0]
    tgt = max(0, safe_int(rj.get("qty_pallet"), 0) * ub["upp"] + safe_int(rj.get("qty_pecahan"), 0) - ub["kurang"])
    bar_p, bar_d = divmod(tgt, ub["upp"])
    supabase.table(TBL_JADWAL_PENGIRIMAN).update({
        "catatan": (rj.get("catatan") or "").replace(ub["raw_baru"], ub["raw_lama"], 1), "qty_pallet": bar_p, "qty_pecahan": bar_d,
        "qty_pcs": max(0, safe_int(rj.get("qty_pcs"), 0) - ub["pcs"]), "updated_at": datetime.now(timezone.utc).isoformat(),
        **({"status": ub["status_lama"]} if not (safe_int(rj.get("realisasi_pallet"), 0) or safe_int(rj.get("realisasi_pecahan"), 0)) else {}),
    }).eq("id", ub["id"]).execute()


def proses_konfirmasi_luar(tampung: dict, it: dict, q_akt: int, jk: str, cust: str, operator: str):
    """1 barang luar rak dikonfirmasi naik truk dengan jumlah aktual. Lot dilengkapi QC saat membuat COA."""
    sat, rencana = core.clean_str(it.get("Satuan")) or "dus", safe_int(it["Qty"], 0)
    try:
        if it.get("Ref") in cek_ref_luar_rak_tercatat([it.get("Ref", "")]):
            raise RuntimeError("sudah dikonfirmasi sebelumnya. Layar sudah diperbarui")
        rj = (supabase.table(TBL_JADWAL_PENGIRIMAN).select("catatan,status").eq("id", it["Jadwal ID"]).execute().data or [{}])[0]
        if it["Raw"] not in (rj.get("catatan") or ""):
            raise RuntimeError("keputusan QC baru saja berubah. Layar sudah diperbarui, cek lagi")
        _, pcs_u = get_konversi_pcs_item(it["Part Number"], it["Nama Produk"])
        lot = re.sub(r"\s+", "", core.clean_str(it.get("Lot Number"))).upper() or "-"
        area = core.clean_str(it.get("Area"))
        log_ids = tulis_log_muat([baris_log_outbound(
            arus="KELUAR", jenis=JENIS_LOG_LUAR_RAK, kolom="LUAR-RAK", baris=0, produk=it["Nama Produk"], part_num=it["Part Number"],
            no_lot=lot, pallet_utuh=0, pecahan=q_akt, total_pcs=q_akt * max(pcs_u, 0), tujuan_kategori=f"OUTBOUND: {cust}",
            detail_sistem=f"Jadwal {jk} | Luar Rak (Treatment/Sortir) | {TANDA_BERTAHAP} | Area: {area or '-'} | {it.get('Ref', '')}",
            operator_name=operator,
            keterangan=(f"Customer: {cust} ({jk}) | Op: {operator} | Keluar Luar Rak: {q_akt} {sat} (Lot {lot})"
                        + (f" | Rencana {rencana} {sat}" if q_akt != rencana else "")),
        )])
        ubah, peringatan = None, ""
        if q_akt < rencana and not it.get("Mode") and not _ak.is_luar_rak(it["Part Number"]):
            try:
                ubah = _sesuaikan_rencana_luar(it, q_akt)
            except Exception as e_r:
                peringatan = f"Luar rak tersimpan {q_akt} {sat}, tetapi kekurangannya belum ditambahkan ke target rak ({e_r}). Lapor Admin Warehouse."
        snap = []
        try:
            snap = tutup_jadwal_bila_lengkap(jk, cust)
        except Exception:
            pass
        _segarkan_data_rak()
        tampung.update({
            "toast": f"Luar rak {q_akt} {sat} dimuat" + (f", kurang {rencana - q_akt} {sat} ditambahkan ke rak" if ubah else ""),
            "peringatan": peringatan, "uid": [],
            "undo": {"msg": f"Luar rak {area or ''} • {q_akt} {sat} {it['Nama Produk']} • 🏢 {cust}", "lorong_undo": {}, "log_ids": log_ids,
                     "backup_jadwal": snap, "kunci_jadwal": (core.clean_str(jk), core.clean_str(cust)), "balik": [], "luar": ubah},
        })
    except Exception as e:
        _err.catat("LTOut2.py · proses_konfirmasi_luar", e)
        _segarkan_data_rak()
        tampung["error"] = f"Luar rak {it['Nama Produk']} belum tersimpan: {e}."


def proses_undo(tampung: dict, pay: dict, operator: str):
    """Membatalkan 1 konfirmasi terakhir. Realisasi dikurangi sebesar muatan itu saja, muatan forklift lain tidak ikut hilang."""
    try:
        lorong = pay.get("lorong_undo") or {}
        ok, berubah = core.jalankan_undo_lorong(lorong) if lorong else (True, [])
        if not ok:
            raise RuntimeError(
                f"Rak {', '.join(lokasi_lapangan(x) for x in berubah)} sudah dipakai transaksi lain sejak dikonfirmasi. Stok tidak diubah. "
                "Bila barang tidak jadi dimuat, pakai Batal Muat")
        batalkan_log_transaksi(pay.get("log_ids") or [])
        batalkan_sisipan_produksi(pay.get("sisipan_ids") or [])
        if pay.get("luar"):
            _balikkan_rencana_luar(pay["luar"])
        jk, cust = pay.get("kunci_jadwal") or ("", "")
        if pay.get("balik") and jk:
            sinkronkan_realisasi_ke_jadwal_db(jk, cust, pay["balik"], None)
        for lama in pay.get("backup_jadwal") or []:
            kini = (supabase.table(TBL_JADWAL_PENGIRIMAN).select("*").eq("id", lama.get("id")).execute().data or [None])[0]
            if not kini:
                continue
            sama = all(safe_int(kini.get(k), 0) == safe_int(lama.get(k), 0) for k in ("realisasi_pallet", "realisasi_pecahan"))
            if sama and kini.get("status") != lama.get("status"):
                supabase.table(TBL_JADWAL_PENGIRIMAN).update({
                    "status": lama.get("status"), "updated_at": datetime.now(timezone.utc).isoformat()}).eq("id", lama["id"]).execute()
        teks = str(pay.get("msg", "")).replace("  \n", " | ")
        catat_log_outbound_supabase(
            arus="KOREKSI", jenis="UNDO OUTBOUND KELUAR", kolom=",".join(sorted(lorong)) if lorong else "OUTBOUND", baris=0,
            produk="Pembatalan Outbound Keluar", part_num="-", no_lot="-", pallet_utuh=0, pecahan=0, total_pcs=0,
            tujuan_kategori="UNDO OUTBOUND", detail_sistem=teks, operator_name=operator, keterangan=f"Undo oleh {operator}: {teks}")
        _segarkan_data_rak()
        tampung.update({"toast": "Konfirmasi terakhir dibatalkan", "undo_selesai": True,
                        "uid": [u for u in (pay.get("uid") or [])]})
    except Exception as e:
        _err.catat("LTOut2.py · proses_undo", e)
        _segarkan_data_rak()
        tampung["error"] = f"UNDO tidak dijalankan: {e}."


def tambah_undo(pay: dict):
    """Payload UNDO terbaru di atas tumpukan; konfirmasi sebelumnya masih bisa dibatalkan berurutan."""
    lama = st.session_state.get("ltout2_undo_payload")
    tumpuk = list(st.session_state.get("_undo_tumpuk") or [])
    if lama and tuple(lama.get("kunci_jadwal") or ()) == tuple(pay.get("kunci_jadwal") or ("",)):
        tumpuk.append(lama)
    else:
        tumpuk = []
    st.session_state["_undo_tumpuk"] = tumpuk[-MAKS_UNDO:]
    st.session_state.ltout2_undo_payload = pay


def olah_hasil_konfirmasi():
    """Menampilkan hasil `proses_*` dari run sebelumnya dan merapikan isian rak yang sudah selesai."""
    hasil = st.session_state.pop("_hasil_konfir", None)
    if not hasil:
        return
    if hasil.get("error"):
        st.error(f"❌ {hasil['error']}")
        return
    if hasil.get("undo"):
        tambah_undo({**hasil["undo"], "uid": hasil.get("uid") or []})
    if hasil.get("undo_selesai"):
        tumpuk = list(st.session_state.get("_undo_tumpuk") or [])
        st.session_state.ltout2_undo_payload = tumpuk.pop() if tumpuk else None
        st.session_state["_undo_tumpuk"] = tumpuk
    for uid in hasil.get("uid") or []:
        for k_w in [k for k in st.session_state if isinstance(k, str) and f"_{uid}_" in k]:
            st.session_state.pop(k_w, None)
        for k_s in [k for k in (st.session_state.get("_auto_alloc_sig_map") or {}) if f"_{uid}_" in k]:
            st.session_state["_auto_alloc_sig_map"].pop(k_s, None)
        draft = st.session_state.get("outbound_draft") or {}
        for bag in ("items_state", "lot_actual_state"):
            (draft.get(bag) or {}).pop(uid, None)
    if hasil.get("peringatan"):
        st.warning(f"⚠️ {hasil['peringatan']}")
    if hasil.get("toast"):
        st.toast(hasil["toast"], icon="⏪" if hasil.get("undo_selesai") else "✅")


# ---------- Rekap muatan (dibaca dari riwayat, jadi tetap ada walau login terputus / operator berganti) ----------
@st.cache_data(ttl=20, show_spinner=False)
def log_muat_customer(jk: str, cust: str) -> list:
    batas = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
    res = (supabase.table(TBL_LOG_MUTASI).select("*").gte("waktu_transaksi", batas)
           .ilike("detail_sistem", f"%Jadwal {jk}%").order("waktu_transaksi", desc=False).limit(3000).execute())
    tujuan_ok = {f"{p}: {cust}" for p in ("OUTBOUND", "HOLD QC", "BATAL MUAT", JENIS_LOG_SELESAI)}
    hasil = []
    for r in res.data or []:
        jenis = core.clean_str(r.get("jenis_transaksi")).upper()
        if "DIBATALKAN UNDO" in jenis or "DIREVERSAL" in jenis:
            continue
        if core.clean_str(r.get("tujuan_kategori")) in tujuan_ok or (
                jenis.startswith("EC") and f"Jadwal {jk} ({cust})" in core.clean_str(r.get("detail_sistem"))):
            hasil.append(r)
    return hasil


@st.cache_data(ttl=20, show_spinner=False)
def muatan_belum_ditutup() -> list:
    """[(jadwal, customer, jam konfirmasi terakhir, operator)] yang sudah dimuat tetapi belum ditekan Selesai muat."""
    batas = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    try:
        res = (supabase.table(TBL_LOG_MUTASI).select("jenis_transaksi,arus,tujuan_kategori,detail_sistem,waktu_transaksi,operator")
               .gte("waktu_transaksi", batas).ilike("detail_sistem", f"%{TANDA_BERTAHAP}%")
               .order("waktu_transaksi", desc=False).limit(3000).execute())
    except Exception:
        return []
    buka = {}
    for r in res.data or []:
        jenis, tujuan = core.clean_str(r.get("jenis_transaksi")).upper(), core.clean_str(r.get("tujuan_kategori"))
        m = re.search(r"Jadwal\s+([^|(]+?)\s*(?:\||\(|$)", core.clean_str(r.get("detail_sistem")))
        if not m or ":" not in tujuan:
            continue
        kunci = (m.group(1).strip(), tujuan.split(":", 1)[1].strip())
        if jenis == JENIS_LOG_SELESAI:
            buka.pop(kunci, None)
        elif core.clean_str(r.get("arus")).upper() == "KELUAR" and tujuan.upper().startswith("OUTBOUND:"):
            waktu = pd.to_datetime(r.get("waktu_transaksi"), utc=True, errors="coerce")
            buka[kunci] = (waktu.tz_convert(ZONA_WIB).strftime("%d-%m %H:%M") if pd.notna(waktu) else "-", core.clean_str(r.get("operator")))
    return [(jk, cust, w, op) for (jk, cust), (w, op) in buka.items()]


def susun_rekap(rows: list, jk: str, cust: str) -> dict:
    """Rekap 1 truk = semua konfirmasi setelah 'Selesai muat' terakhir. Bila tidak ada, seluruh riwayat jadwal ini."""
    i_selesai = max((i for i, r in enumerate(rows) if core.clean_str(r.get("jenis_transaksi")).upper() == JENIS_LOG_SELESAI), default=-1)
    terbuka = [r for r in rows[i_selesai + 1:] if core.clean_str(r.get("tujuan_kategori")).upper().startswith("OUTBOUND:")]
    pakai = rows[i_selesai + 1:] if terbuka else rows
    lorong, luar, ec, items, kembali = [], [], [], [], []
    for i_r, r in enumerate(pakai):
        jenis, det = core.clean_str(r.get("jenis_transaksi")).upper(), core.clean_str(r.get("detail_sistem"))
        pn, nm = core.clean_str(r.get("part_number")).upper(), core.clean_str(r.get("nama_produk"))
        p, d, lot = safe_int(r.get("mutasi_pallet"), 0), safe_int(r.get("mutasi_pecahan"), 0), core.clean_str(r.get("lot_number")) or "-"
        sat = core.get_satuan_kemasan(pn)
        kol, bar = core.clean_str(r.get("kolom")).upper(), safe_int(r.get("baris"), 0)
        waktu = pd.to_datetime(r.get("waktu_transaksi"), utc=True, errors="coerce")
        jam = waktu.tz_convert(ZONA_WIB).strftime("%H:%M") if pd.notna(waktu) else ""
        if jenis == JENIS_LOG_SELESAI:
            continue
        if jenis.startswith("EC"):
            ec.append({"Kolom": kol, "Baris": bar, "Lot Number": lot, "Nama Produk": nm, "Satuan": sat, "EC_P": p, "EC_D": d,
                       "EC_Jenis": "KEKURANGAN" if core.clean_str(r.get("arus")).upper() == "KELUAR" else "KELEBIHAN"})
        elif jenis.startswith("BATAL MUAT"):
            kembali.append({"kol": kol, "bar": bar, "pn": pn, "lot": lot, "p": p, "d": d, "sat": sat, "jam": jam, "i": i_r})
        elif jenis.startswith(JENIS_LOG_LUAR_RAK):
            m_a = re.search(r"Area:\s*([^|]+)", det)
            luar.append({"Part Number": pn, "Nama Produk": nm, "Qty": d, "Satuan": sat, "Lot Number": lot, "jam": jam,
                         "Area": (m_a.group(1).strip() if m_a else "").strip("- ") or "Luar rak"})
        elif jenis.startswith(JENIS_LOG_PRODUKSI):
            luar.append({"Part Number": pn, "Nama Produk": nm, "Qty": d, "P": p, "Satuan": sat, "Lot Number": lot, "jam": jam,
                         "Area": "Produksi langsung"})
        else:
            hold = jenis.startswith("HOLD")
            m_s, m_b = re.search(r"Sisa lorong:\s*([^|]+)", det), re.search(r"Bongkar:\s*(\d+)P", det)
            m_si, m_q = re.search(r"Sisi Ambil:\s*(DEPAN|BELAKANG)", det), re.search(r"RQC:\s*([^|]+)", core.clean_str(r.get("keterangan")))
            m_h = re.search(r"HOLD QC:\s*([^|]+?)\s*\|\s*Diserahkan ke QC:\s*([^|]*)", core.clean_str(r.get("keterangan")))
            it = {"Kolom": kol, "Baris": bar, "Part Number": pn, "Nama Produk": nm, "Lot Number": lot, "Satuan": sat, "Turun_P": p, "Turun_D": d,
                  "Sisi_Ambil": m_si.group(1) if m_si else "DEPAN", "Hold": hold, "Porsi_Lot": "[PORSI LOT:" in det or "+" in lot, "jam": jam,
                  "Approval_QC_Raw": f"RELEASED QC | {jk}:{cust} [{m_q.group(1).strip() if m_q else 'PIC QC'}]"}
            items.append(it)
            lr = next((x for x in lorong if (x["kol"], x["bar"], x["pn"]) == (kol, bar, pn)), None)
            if lr is None:
                lr = {"kol": kol, "bar": bar, "pn": pn, "nama": nm, "satuan": sat, "lokasi": f"{kol}-{bar}", "ambil_p": 0, "ambil_d": 0,
                      "lot": [], "hold": [], "bongkar": 0, "sisa_teks": "", "jam": jam}
                lorong.append(lr)
            if hold:
                lr["hold"].append({"lot": lot, "p": p, "d": d, "alasan": m_h.group(1) if m_h else ""})
            else:
                lr["ambil_p"] += p
                lr["ambil_d"] += d
                lr["lot"].append(lot)
            if m_s:
                lr["sisa_teks"] = m_s.group(1).strip()
            lr["bongkar"] += int(m_b.group(1)) if m_b and not hold and len(lr["lot"]) == 1 else 0
            lr["jam"], lr["i"] = jam, i_r
    # Batal muat mengurangi baris rak asalnya
    for b in kembali:
        upp, _, _ = get_konversi_palet_item(b["pn"], "")
        sisa = b["p"] * max(upp, 1) + b["d"]
        for it in reversed([x for x in items if not x["Hold"] and (x["Kolom"], x["Baris"], x["Part Number"], x["Lot Number"])
                            == (b["kol"], b["bar"], b["pn"], b["lot"])]):
            punya = it["Turun_P"] * max(upp, 1) + it["Turun_D"]
            ambil = min(sisa, punya)
            it["Turun_P"], it["Turun_D"] = divmod(punya - ambil, max(upp, 1)) if upp > 0 else (punya - ambil, 0)
            sisa -= ambil
        lr = next((x for x in lorong if (x["kol"], x["bar"], x["pn"]) == (b["kol"], b["bar"], b["pn"])), None)
        if lr:
            punya = lr["ambil_p"] * max(upp, 1) + lr["ambil_d"] - (b["p"] * max(upp, 1) + b["d"])
            lr["ambil_p"], lr["ambil_d"] = divmod(max(0, punya), max(upp, 1)) if upp > 0 else (max(0, punya), 0)
            if b["i"] > lr["i"]:
                lr["sisa_teks"] = f"{format_qty_label(b['p'], b['d'], b['sat'])} dikembalikan"
    return {"jadwal_kirim": jk, "target_penerima": cust, "lorong": lorong, "oke_sortir_items": luar, "ec_items": ec,
            "items": [x for x in items if x["Turun_P"] or x["Turun_D"]], "kembali": kembali, "terbuka": bool(terbuka)}


def sisa_jadwal_customer(df_j: pd.DataFrame, ref_sudah: set) -> list:
    """[(nama produk, teks sisa)] yang belum dimuat: tarikan rak + luar rak yang tidak di-skip QC."""
    hasil = []
    if df_j is None or df_j.empty:
        return hasil
    for _, r in df_j.iterrows():
        if core.clean_str(r.get("Status")).upper() == "COMPLETED" or _plot.baca_mode(r.get("Catatan", "")):
            continue
        pn, nm = core.clean_str(r.get("Part Number")).upper(), core.clean_str(r.get("Nama Produk"))
        upp, _, _ = get_konversi_palet_item(pn, nm)
        sat, bag = core.get_satuan_kemasan(pn), []
        sisa = max(0, (safe_int(r.get("Qty_Pallet"), 0) - safe_int(r.get("Realisasi_Pallet"), 0)) * max(upp, 1)
                   + safe_int(r.get("Qty_Pecahan"), 0) - safe_int(r.get("Realisasi_Pecahan"), 0))
        if sisa > 0:
            bag.append(format_qty_label(*(units_to_pd(sisa, upp) if upp > 0 else (sisa, 0)), sat) + " dari rak")
        luar = sum(t["qty"] for i, t in enumerate(_plot.baca_tag_luar_rak(r.get("Catatan", "")), start=1)
                   if not _plot.is_skip_luar(t) and f"REF:J{r.get('id')}-T{i}" not in ref_sudah)
        if luar > 0:
            bag.append(f"{luar} {sat} luar rak")
        if bag:
            hasil.append((nm, " + ".join(bag)))
    return hasil


def render_undo():
    pay = st.session_state.get("ltout2_undo_payload")
    if not pay:
        return
    with st.container(border=True):
        st.success(f"✅ **Terakhir:** {pay.get('msg', '')}")
        cu1, cu2 = st.columns([1.4, 1])
        with cu1:
            if st.button("🔙 UNDO", width="stretch", key="btn_undo_ltout2_supa"):
                tampung, op_u = st.session_state.setdefault("_hasil_konfir", {}), st.session_state.operator
                with st.spinner("Mengembalikan..."):
                    proses_undo(tampung, pay, op_u)
                st.rerun()
        with cu2:
            if st.button("Tutup", width="stretch", key="btn_close_undo_ltout2"):
                st.session_state.ltout2_undo_payload = None
                st.session_state["_undo_tumpuk"] = []
                st.rerun()


def render_tabel_rekap(rekap: dict):
    """Per produk: luar rak, tiap rak (jumlah + keadaan lorong), lalu total."""
    per_pn = {}
    for x in rekap["oke_sortir_items"]:
        per_pn.setdefault(x["Part Number"], {"nama": x["Nama Produk"], "sat": x["Satuan"], "brs": [], "u": 0})
    for x in rekap["lorong"]:
        per_pn.setdefault(x["pn"], {"nama": x["nama"], "sat": x["satuan"], "brs": [], "u": 0})
    for pn, g in per_pn.items():
        upp, _, _ = get_konversi_palet_item(pn, g["nama"])
        fmt = lambda u: (format_qty_label(*(units_to_pd(u, upp) if upp > 0 else (0, u)), g["sat"]) or "0")
        for x in rekap["oke_sortir_items"]:
            if x["Part Number"] == pn:
                u = safe_int(x.get("P"), 0) * max(upp, 1) + x["Qty"]
                g["brs"].append((x["Area"], fmt(u) if x.get("P") else f"{x['Qty']} {g['sat']}", "", x["jam"]))
                g["u"] += u
        for x in rekap["lorong"]:
            if x["pn"] != pn:
                continue
            u = x["ambil_p"] * max(upp, 1) + x["ambil_d"]
            g["u"] += u
            ket = {"kosong": "🟢 kosong, bisa inbound", "habis": "habis"}.get(x["sisa_teks"], x["sisa_teks"])
            if x["hold"]:
                ket += " · 🛑 hold " + ", ".join(format_qty_label(h["p"], h["d"], g["sat"]) for h in x["hold"])
            g["brs"].append((f"Rak {lokasi_lapangan(x['lokasi'])}", fmt(u), ket, x["jam"]))
        st.markdown(
            f"<div style='font-weight:bold;font-size:14px;margin-top:4px;'>{core.escape_html(g['nama'])}</div>"
            "<table style='width:100%;font-size:14px;border-collapse:collapse;'>" + "".join(
                "<tr style='border-bottom:1px solid rgba(128,128,128,.25);'>"
                f"<td style='padding:5px 4px;font-weight:600;'>{core.escape_html(a)}</td><td style='padding:5px 4px;'>{core.escape_html(b)}</td>"
                f"<td style='padding:5px 4px;font-size:12px;'>{core.escape_html(c)}</td><td style='padding:5px 4px;font-size:12px;opacity:.7;text-align:right;'>{d}</td></tr>"
                for a, b, c, d in g["brs"])
            + f"<tr><td style='padding:5px 4px;font-weight:bold;'>Total</td><td colspan='3' style='padding:5px 4px;font-weight:bold;'>{core.escape_html(fmt(g['u']))}</td></tr></table>",
            unsafe_allow_html=True)
    for x in rekap["ec_items"]:
        st.caption(f"⚖️ Tidak aktual: Rak {lokasi_lapangan(x['Kolom'] + '-' + str(x['Baris']))} lot {x['Lot Number']} "
                   f"{'kurang' if x['EC_Jenis'] == 'KEKURANGAN' else 'lebih'} {format_qty_label(x['EC_P'], x['EC_D'], x['Satuan'])}")


def proses_batal_muat(tampung: dict, it: dict, p_add: int, d_add: int, alasan: str, jk: str, cust: str, operator: str):
    """Barang yang sudah dikonfirmasi tetapi tidak jadi naik truk dicatat masuk kembali ke rak asalnya."""
    kol, bar = core.clean_str(it["Kolom"]).upper(), safe_int(it["Baris"], 0)
    lok_l, sisi = lokasi_lapangan(f"{kol}-{bar}"), core.clean_str(it.get("Sisi_Ambil")) or "DEPAN"
    try:
        recs, _ = load_kolom_supabase(kol)
        backup = {kol: copy.deepcopy(recs)}
        isi = sorted([d for d in recs if safe_int(d.get("Baris")) == bar and core.clean_str(d.get("Part Number"))],
                     key=lambda d: safe_float(d.get("Pallet Ke"), 0.0))
        slot_baru = [{"Keterangan": ""} for _ in range(p_add)] + ([{"Keterangan": format_keterangan(d_add, 0)}] if d_add > 0 else [])
        maks = get_max_slot_rak(kol, bar, isi)
        if maks and len(isi) + len(slot_baru) > maks:
            raise RuntimeError(f"Rak {lok_l} sudah terisi {len(isi)} dari {maks} palet, tidak muat lagi. Taruh di rak lain dan lapor Admin Warehouse")
        for sl in slot_baru:
            sl.update({"Kolom": kol, "Baris": float(bar), "Pallet Ke": 0.0, "Part Number": core.clean_str(it["Part Number"]).upper(),
                       "Lot Number": core.clean_str(it["Lot Number"]), "Nama Produk": core.clean_str(it["Nama Produk"]), "Catatan": "",
                       "Approval QC": core.clean_str(it.get("Approval_QC_Raw")), "Jadwal Kirim": "", "Target Penerima": "", "Status": "Terisi"})
        gabung = (slot_baru + isi) if sisi == "DEPAN" else (isi + slot_baru)
        simpan_satu_lorong(kol, bar, reindex_dan_update_bayangan(gabung, kol, bar), sidik_lorong(isi))
        undo_l = siapkan_undo_lorong(backup, [(kol, bar)])
        isi_pal, pcs_pec = get_konversi_pcs_item(it["Part Number"], it.get("Nama Produk", ""))
        try:
            log_ids = tulis_log_muat([baris_log_outbound(
                arus="MASUK", jenis="BATAL MUAT (KEMBALI KE RAK)", kolom=kol, baris=bar, produk=it.get("Nama Produk", ""),
                part_num=it["Part Number"], no_lot=it["Lot Number"], pallet_utuh=p_add, pecahan=d_add,
                total_pcs=p_add * isi_pal + d_add * pcs_pec, tujuan_kategori=f"BATAL MUAT: {cust}",
                detail_sistem=f"Jadwal {jk} | Batal Muat | Sisi: {sisi}", operator_name=operator,
                keterangan=f"Batal muat untuk {cust} ({jk}): {alasan}")])
        except Exception as e_log:
            core.jalankan_undo_lorong(undo_l)
            raise RuntimeError(f"{e_log}. Stok dikembalikan seperti semula, silakan ulangi")
        _segarkan_data_rak()
        balik = [{"Part Number": it["Part Number"], "Nama Produk": it.get("Nama Produk", ""), "Turun_P": p_add, "Turun_D": d_add}]
        snap = sinkronkan_realisasi_ke_jadwal_db(jk, cust, [{**balik[0], "Turun_P": -p_add, "Turun_D": -d_add}], None)
        qty = format_qty_label(p_add, d_add, it["Satuan"])
        tampung.update({"toast": f"{qty} kembali ke Rak {lok_l}", "uid": [], "undo": {
            "msg": f"Batal muat {qty} {it['Nama Produk']} kembali ke Rak {lok_l}", "lorong_undo": undo_l, "log_ids": log_ids,
            "backup_jadwal": snap, "kunci_jadwal": (core.clean_str(jk), core.clean_str(cust)), "balik": balik}})
        core.kirim_notif_telegram(
            f"↩️ <b>BATAL MUAT — KEMBALI KE RAK</b>\n🏢 {core.escape_html(cust)} ({core.escape_html(jk)})\n"
            f"📦 {core.escape_html(it['Nama Produk'])} lot <code>{core.escape_html(it['Lot Number'])}</code>: <b>{qty}</b> ke Rak {lok_l} ({sisi})\n"
            f"📝 <i>{core.escape_html(alasan)}</i>\n👤 {core.escape_html(operator)}")
    except Exception as e:
        _err.catat("LTOut2.py · proses_batal_muat", e)
        _segarkan_data_rak()
        tampung["error"] = f"Batal muat belum tersimpan: {e}."


def render_batal_muat(rekap: dict):
    jk, cust = rekap["jadwal_kirim"], rekap["target_penerima"]
    with st.expander("↩️ Tidak jadi dimuat? Kembalikan ke rak", expanded=False):
        st.caption("Untuk barang yang sudah dikonfirmasi tetapi tidak jadi naik truk. Jadwal, laporan, dan COA ikut terkoreksi.")
        items = [x for x in rekap["items"] if not x.get("Porsi_Lot") and not x.get("Hold")]
        if any(x.get("Porsi_Lot") for x in rekap["items"]):
            st.caption("Palet campur 2 lot dikembalikan lewat UNDO atau Admin Warehouse.")
        if not items:
            st.info("Belum ada barang rak yang bisa dikembalikan.")
            return
        opsi = [f"Rak {lokasi_lapangan(x['Kolom'] + '-' + str(x['Baris']))} · {x['Lot Number']} · "
                f"{format_qty_label(x['Turun_P'], x['Turun_D'], x['Satuan'])} · {x['Nama Produk']}" for x in items]
        ke = st.session_state.setdefault("_batal_ke", 0)     # kunci baru tiap selesai -> isian kembali kosong
        pilih_b = st.selectbox("Barang", opsi, key=f"batal_pilih_{ke}")
        it = items[opsi.index(pilih_b) if pilih_b in opsi else 0]
        upp, _, _ = get_konversi_palet_item(it["Part Number"], it.get("Nama Produk", ""))
        maks_u = it["Turun_P"] * max(upp, 1) + it["Turun_D"]
        c1, c2 = st.columns(2)
        with c1:
            bt_p = st.number_input("Palet utuh kembali", min_value=0, max_value=max(it["Turun_P"], 0), value=0, step=1, key=f"batal_p_{ke}")
        with c2:
            bt_d = st.number_input(f"Pecahan kembali ({it['Satuan']})", min_value=0, max_value=max(upp - 1, it["Turun_D"], 0), value=0, step=1, key=f"batal_d_{ke}")
        ket = st.text_input("Alasan (wajib)", placeholder="Cth: truk penuh / customer menolak 1 palet", key=f"batal_ket_{ke}").strip()
        u = int(bt_p) * max(upp, 1) + int(bt_d)
        if u > maks_u:
            st.error("Jumlah kembali melebihi yang diambil dari rak ini.")
        if st.button("↩️ CATAT KEMBALI KE RAK", width="stretch", disabled=not (0 < u <= maks_u and ket), key="btn_batal_muat"):
            p_add, d_add = units_to_pd(u, upp) if upp > 0 else (int(bt_p), 0)
            tampung, op_b = st.session_state.setdefault("_hasil_konfir", {}), st.session_state.operator
            st.session_state["_batal_ke"] = ke + 1
            with st.spinner("Mengembalikan ke rak..."):
                proses_batal_muat(tampung, it, int(p_add), int(d_add), ket, jk, cust, op_b)
            st.rerun()


def proses_selesai_muat(tampung: dict, rekap: dict, sisa: list, operator: str):
    jk, cust = rekap["jadwal_kirim"], rekap["target_penerima"]
    try:
        ringkasan = {**rekap, "operator": operator, "waktu": datetime.now(ZONA_WIB).strftime("%d-%m-%Y %H:%M"), "belum": sisa}
        teks = susun_laporan_wa(ringkasan)
        tulis_log_muat([baris_log_outbound(
            arus="KOREKSI", jenis=JENIS_LOG_SELESAI, kolom="OUTBOUND", baris=0, produk="Muatan ditutup", part_num="-", no_lot="-",
            pallet_utuh=0, pecahan=0, total_pcs=0, tujuan_kategori=f"{JENIS_LOG_SELESAI}: {cust}",
            detail_sistem=f"Jadwal {jk} | {TANDA_BERTAHAP}", operator_name=operator,
            keterangan=f"Muat {cust} ({jk}) ditutup oleh {operator}" + (f" | Belum dimuat: {'; '.join(f'{a} {b}' for a, b in sisa)}" if sisa else ""))])
        _segarkan_data_rak()
        tampung["ringkasan"] = ringkasan
        core.kirim_notif_telegram(f"🚚 <b>SELESAI MUAT</b>\n<pre>{core.escape_html(teks)}</pre>")
    except Exception as e:
        _err.catat("LTOut2.py · proses_selesai_muat", e)
        tampung["error"] = f"Muatan belum ditutup: {e}. Silakan ulangi."


# ==========================================================
# SLIDE 0: LOGIN OPERATOR BERTUGAS (USERNAME + PIN/PASSWORD)
# ==========================================================
if st.session_state.slide == 0:
    core.render_login_operator(
        app_title="RMS HDI MJS · Outbound Pengiriman & QC",
        subtitle="Pengeluaran Barang Approved QC (Tercatat KELUAR)",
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
    else "  |  <span style='color:#F59E0B;font-weight:bold;'>🚚 OUTBOUND KELUAR</span>"
)

core.render_header_dan_undo(
    app_title="RMS HDI MJS · Outbound Pengiriman & QC",
    accent_color="#F59E0B",
    prefix_app=PREFIX_APP,
    mode_badge=badge_aktif,
    reset_keys=RESET_KEYS_ALL
)
core.render_progress_bar(
    st.session_state.slide,
    "BONGKARAN" if is_bongkaran_mode else "OUTBOUND_PLOT"
)

olah_hasil_konfirmasi()
if st.session_state.slide != 2:      # di picking list, tombol UNDO ada di bagian rekap
    render_undo()

# ==========================================================
# AUTO-RELOAD & BANNER PEMULIHAN DRAFT (OUTBOUND & BONGKARAN)
# ==========================================================
if st.session_state.slide == 1 and st.session_state.get("operator"):
    if not st.session_state.get("outbound_draft"):
        core.muat_draft_outbound(PREFIX_APP, st.session_state.operator)
    if not st.session_state.get("inbound_draft"):
        muat_draft_inbound(PREFIX_APP, st.session_state.operator)

muatan_buka = muatan_belum_ditutup() if st.session_state.slide == 1 else []
for i_mb, (jk_mb, cust_mb, jam_mb, op_mb) in enumerate(muatan_buka):
    with st.container(border=True):
        st.warning(f"🚚 **Muatan {cust_mb} belum ditutup**  \nJadwal {jk_mb} · terakhir {jam_mb} oleh {op_mb}")
        if st.button("▶️ LANJUTKAN / SELESAI MUAT", width="stretch", key=f"btn_buka_muatan_{i_mb}"):
            st.session_state.out_jadwal_pilih, st.session_state.out_customer_pilih = jk_mb, cust_mb
            st.session_state.pop("_auto_alloc_sig_map", None)
            _segarkan_data_rak()
            pindah_slide(2)
            st.rerun()

draft_out = st.session_state.get("outbound_draft")
if (draft_out and st.session_state.slide == 1
        and (draft_out.get("jadwal_kirim"), draft_out.get("target_penerima")) not in {(m[0], m[1]) for m in muatan_buka}):
    with st.container(border=True):
        st.info(
            f"💾 **Ditemukan Draft Pengeluaran Barang Tertunda** *(disimpan {draft_out.get('saved_at', '-')[-8:]} WIB)*:\n\n"
            f"📅 Jadwal: **{draft_out.get('jadwal_kirim', '-')}** | 🏢 Customer: **{draft_out.get('target_penerima', '-')}**"
        )
        c_dr1, c_dr2 = st.columns(2)
        with c_dr1:
            if st.button("▶️ LANJUTKAN DRAFT", type="primary", width="stretch", key="btn_resume_out_draft"):
                st.session_state.out_jadwal_pilih = draft_out.get('jadwal_kirim')
                st.session_state.out_customer_pilih = draft_out.get('target_penerima')
                st.session_state.pop("_last_out_draft_sig", None)
                st.session_state.pop("_auto_alloc_sig_map", None)
                pindah_slide(2)
                st.rerun()
        with c_dr2:
            if st.button("🗑️ Hapus Draft", width="stretch", key="btn_del_out_draft"):
                core.hapus_draft_outbound(PREFIX_APP, st.session_state.operator)
                st.session_state.outbound_draft = None
                st.session_state.pop("_last_out_draft_sig", None)
                st.session_state.pop("_auto_alloc_sig_map", None)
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
            if st.button("▶️ LANJUTKAN BONGKARAN", type="primary", width="stretch", key="btn_resume_bongkaran_ltout2"):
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
            if st.button("🗑️ Hapus", width="stretch", key="btn_del_draft_bongkaran_ltout2"):
                hapus_draft_inbound(PREFIX_APP, st.session_state.operator)
                st.session_state.inbound_draft = None
                st.rerun()

# Muat data rak & jadwal pengiriman PPIC
semua_data = core.get_all_racking_data() or []
df_jadwal_ppic = muat_df_jadwal_pengiriman()

df_all = pd.DataFrame(semua_data) if semua_data else pd.DataFrame()
if not df_all.empty:
    for col_opt in ['Jadwal Kirim', 'Target Penerima', 'Approval QC', 'Keterangan', 'Catatan']:
        df_all[col_opt] = df_all[col_opt].apply(core.clean_str) if col_opt in df_all.columns else ""
    df_all['Kolom_Clean'] = df_all['Kolom'].apply(core.clean_str).str.upper()
    df_locked_rak = df_all[
        (df_all['Kolom_Clean'].isin(KOLOM_RACKING_AG)) &
        (df_all['Jadwal Kirim'] != "") &
        (df_all['Target Penerima'] != "") &
        (df_all['Approval QC'].str.upper().str.startswith("APPROVED"))
    ].copy()
else:
    df_locked_rak = pd.DataFrame()

# ==========================================================
# SLIDE 1: TOMBOL BONGKARAN + PILIH JADWAL KIRIM & CUSTOMER
# ==========================================================
if st.session_state.slide == 1:
    if st.button("📥 INBOUND BONGKARAN (PLANT LAIN)", width="stretch", key="btn_start_bongkaran_ltout2"):
        st.session_state.mode_transaksi = "BONGKARAN"
        st.session_state.in_jenis_inbound = "BONGKARAN"
        st.session_state.in_cart = []
        st.session_state.in_sisi_masuk = "DEPAN"    # bongkaran di lapangan masuk dari depan
        for k_rst in [
            "kategori", "gramasi", "item", "pilih_part",
            "in_lot", "in_qty_p", "in_qty_c", "in_tipe_c",
            "in_rak_skip", "alokasi_terpilih",
        ]:
            st.session_state[k_rst] = None
        pindah_slide(2)
        st.rerun()

    render_tanda_rak_terisi()
    st.divider()
    if st.session_state.get("_tb_buka"):
        render_form_muat_tambahan(df_jadwal_ppic, semua_data)
        st.stop()
    st.markdown("### 📅 1. Pilih Jadwal Kirim & Customer")
    if st.button("➕ MUAT TAMBAHAN (belum ada di jadwal)", width="stretch", key="btn_tb_buka"):
        st.session_state["_tb_buka"] = True
        st.rerun()

    jadwal_set = set()
    if not df_locked_rak.empty:
        jadwal_set.update(df_locked_rak['Jadwal Kirim'].unique().tolist())
    if not df_jadwal_ppic.empty and "Jadwal Kirim" in df_jadwal_ppic.columns:
        df_j_aktif = df_jadwal_ppic[
            ~df_jadwal_ppic.get("Status", pd.Series("", index=df_jadwal_ppic.index)).str.upper().isin(
                ["CANCELLED", "BATAL", "SELESAI", "COMPLETED", "IN_STAGING"]
            )
        ]
        jadwal_set.update([j for j in df_j_aktif["Jadwal Kirim"].unique().tolist() if j])

    if not jadwal_set:
        st.info("📭 Saat ini belum ada jadwal pengiriman aktif dari PPIC / QC.")
    else:
        daftar_jadwal = sorted(list(jadwal_set), key=core.parse_tgl_kirim_sort)

        idx_def = 0
        if st.session_state.out_jadwal_pilih in daftar_jadwal:
            idx_def = daftar_jadwal.index(st.session_state.out_jadwal_pilih)
        elif not df_jadwal_ppic.empty and "Jadwal Kirim" in df_jadwal_ppic.columns:
            for i_jk, jk_cand in enumerate(daftar_jadwal):
                sub_cand = df_jadwal_ppic[
                    (df_jadwal_ppic["Jadwal Kirim"] == jk_cand) &
                    (~df_jadwal_ppic.get("Status", pd.Series("", index=df_jadwal_ppic.index)).str.upper().isin(
                        ["CANCELLED", "BATAL", "SELESAI", "COMPLETED", "IN_STAGING"]
                    ))
                ]
                if not sub_cand.empty:
                    rem_p_cand = (sub_cand["Qty_Pallet"] - sub_cand.get("Realisasi_Pallet", 0)).clip(lower=0).sum()
                    rem_d_cand = (sub_cand["Qty_Pecahan"] - sub_cand.get("Realisasi_Pecahan", 0)).clip(lower=0).sum()
                    has_sortir_cand = sub_cand.get("Catatan", pd.Series("", index=sub_cand.index)).apply(
                        lambda c: bool(extract_oke_sortir_entries(c))
                    ).any()
                    if rem_p_cand > 0 or rem_d_cand > 0 or has_sortir_cand:
                        idx_def = i_jk
                        break

        pilih_jadwal = st.selectbox("📆 Tanggal Jadwal Kirim:", options=daftar_jadwal, index=idx_def)

        df_by_jk = df_locked_rak[df_locked_rak['Jadwal Kirim'] == pilih_jadwal].copy() if not df_locked_rak.empty else pd.DataFrame()
        df_j_by_jk = (
            df_jadwal_ppic[
                (df_jadwal_ppic['Jadwal Kirim'] == pilih_jadwal) &
                (~df_jadwal_ppic.get("Status", pd.Series("", index=df_jadwal_ppic.index)).str.upper().isin(["CANCELLED", "BATAL"]))
            ].copy()
            if (not df_jadwal_ppic.empty and "Jadwal Kirim" in df_jadwal_ppic.columns)
            else pd.DataFrame()
        )

        cust_set = set()
        if not df_by_jk.empty:
            cust_set.update(df_by_jk['Target Penerima'].unique().tolist())
        if not df_j_by_jk.empty and "Target Penerima" in df_j_by_jk.columns:
            cust_set.update([c for c in df_j_by_jk['Target Penerima'].unique().tolist() if c])

        daftar_cust = sorted(list(cust_set))
        ref_dimuat = cek_ref_luar_rak_tercatat(
            [x["Ref"] for x in kumpulkan_oke_sortir_customer(df_j_by_jk)]) if not df_j_by_jk.empty else set()
        active_customers = []
        completed_customers = []

        for idx_c, cust_name in enumerate(daftar_cust):
            df_app_c = scan_stok_approved_untuk_outbound(semua_data, pilih_jadwal, cust_name, df_jadwal_ppic)
            wl_cust_c = bangunkan_peta_whitelist_rqc(df_jadwal_ppic, pilih_jadwal, cust_name)

            tot_app_p, tot_app_d = 0, 0
            if not df_app_c.empty:
                for pn_g, grp_pn in df_app_c.groupby("Part Number"):
                    raw_p = int(grp_pn["Pallet"].sum())
                    raw_d = int(grp_pn["Dus"].sum())
                    if pn_g in wl_cust_c:
                        u_p_g = wl_cust_c[pn_g]["unit_per_palet"]
                        if u_p_g > 0:
                            avail_u_g = min((raw_p * u_p_g) + raw_d, wl_cust_c[pn_g]["rem_total_u"])
                            tot_app_p += avail_u_g // u_p_g
                            tot_app_d += avail_u_g % u_p_g
                        else:
                            tot_app_p += min(raw_p, wl_cust_c[pn_g]["rem_p"])
                            tot_app_d += min(raw_d, wl_cust_c[pn_g]["rem_d"])
                    else:
                        tot_app_p += raw_p
                        tot_app_d += raw_d

            tgt_p_sum, tgt_d_sum = 0, 0
            real_p_sum, real_d_sum = 0, 0
            sisa_muat_p, sisa_muat_d = tot_app_p, tot_app_d
            jml_item_belum_qc = 0
            oke_sortir_list_c, luar_menunggu_c = [], []
            all_rows_completed_c = False

            if not df_j_by_jk.empty and "Target Penerima" in df_j_by_jk.columns:
                sub_jc = df_j_by_jk[df_j_by_jk["Target Penerima"] == cust_name]
                if not sub_jc.empty:
                    tgt_p_sum = int(sub_jc["Qty_Pallet"].sum())
                    tgt_d_sum = int(sub_jc["Qty_Pecahan"].sum())
                    real_p_sum = int(sub_jc.get("Realisasi_Pallet", pd.Series(0, index=sub_jc.index)).sum())
                    real_d_sum = int(sub_jc.get("Realisasi_Pecahan", pd.Series(0, index=sub_jc.index)).sum())
                    sisa_muat_p = sum(v["rem_p"] for v in wl_cust_c.values())
                    sisa_muat_d = sum(v["rem_d"] for v in wl_cust_c.values())
                    jml_item_belum_qc = int(
                        (~sub_jc["Status"].str.upper().isin(["QC_APPROVED", "IN_STAGING", "COMPLETED"])).sum()
                    )
                    # Sudah dimuat sebagian: bukan "tunggu QC" selama lot approved masih menutup sisanya
                    for _, r_pt in sub_jc[sub_jc["Status"].str.upper() == "PARTIAL_OUTBOUND"].iterrows():
                        w_pt = wl_cust_c.get(r_pt["Part Number"]) or {}
                        g_pt = df_app_c[df_app_c["Part Number"] == r_pt["Part Number"]] if not df_app_c.empty else df_app_c
                        siap_pt = (int(g_pt["Pallet"].sum()) * max(w_pt.get("unit_per_palet", 0), 1) + int(g_pt["Dus"].sum())) if not g_pt.empty else 0
                        if not _plot.baca_mode(r_pt["Catatan"]) and siap_pt >= w_pt.get("rem_total_u", 0):
                            jml_item_belum_qc -= 1
                    # Barang luar rak yang belum dimuat (yang di-skip QC tidak ditunggu)
                    oke_sortir_list_c = [x for x in kumpulkan_oke_sortir_customer(sub_jc) if x["Ref"] not in ref_dimuat]
                    luar_menunggu_c = [x for x in oke_sortir_list_c if not (core.clean_str(x["QC"]) and safe_int(x["Qty"], 0) <= 0)]
                    all_rows_completed_c = bool(
                        sub_jc["Status"].str.upper().isin(["COMPLETED", "IN_STAGING"]).all()
                    )

            siap_keluar_ada = (tot_app_p > 0 or tot_app_d > 0)
            has_oke_sortir_c = len(oke_sortir_list_c) > 0
            flex_c = pd.DataFrame()
            if not df_j_by_jk.empty and "Catatan" in df_j_by_jk.columns:
                sub_f = df_j_by_jk[df_j_by_jk["Target Penerima"] == cust_name]
                flex_c = sub_f[
                    sub_f["Catatan"].apply(lambda x: bool(_plot.baca_mode(x)))
                    & ~sub_f["Status"].str.upper().isin(["COMPLETED", "CANCELLED", "BATAL", "IN_STAGING"])
                ]
                jml_item_belum_qc -= int((flex_c["Status"].str.upper() == "PARTIAL_OUTBOUND").sum())
            only_oke_sortir_ready = (
                has_oke_sortir_c
                and (sisa_muat_p == 0 and sisa_muat_d == 0)
                and not siap_keluar_ada
                and jml_item_belum_qc == 0
                and not all_rows_completed_c
            )

            is_completed = all_rows_completed_c or (
                (tgt_p_sum > 0 or tgt_d_sum > 0)
                and (sisa_muat_p == 0 and sisa_muat_d == 0)
                and not siap_keluar_ada
                and flex_c.empty
                and not luar_menunggu_c
            )

            cust_info = {
                "flex": ", ".join(sorted({_plot.LABEL_MODE[_plot.baca_mode(x)] for x in flex_c["Catatan"]})) if not flex_c.empty else "",
                "idx_c": idx_c,
                "cust_name": cust_name,
                "df_app_c": df_app_c,
                "tot_app_p": tot_app_p,
                "tot_app_d": tot_app_d,
                "tgt_p_sum": tgt_p_sum,
                "tgt_d_sum": tgt_d_sum,
                "real_p_sum": real_p_sum,
                "real_d_sum": real_d_sum,
                "sisa_muat_p": sisa_muat_p,
                "sisa_muat_d": sisa_muat_d,
                "jml_item_belum_qc": jml_item_belum_qc,
                "siap_keluar_ada": siap_keluar_ada,
                "oke_sortir_list": oke_sortir_list_c,
                "only_oke_sortir_ready": only_oke_sortir_ready,
            }
            if is_completed:
                completed_customers.append(cust_info)
            else:
                active_customers.append(cust_info)

        def render_kartu_customer_s1(c_inf: dict, completed_mode: bool = False):
            cust_name = c_inf["cust_name"]
            idx_c = c_inf["idx_c"]
            tot_app_p = c_inf["tot_app_p"]
            tot_app_d = c_inf["tot_app_d"]
            real_p_sum = c_inf["real_p_sum"]
            real_d_sum = c_inf["real_d_sum"]
            sisa_muat_p = c_inf["sisa_muat_p"]
            sisa_muat_d = c_inf["sisa_muat_d"]
            jml_item_belum_qc = c_inf["jml_item_belum_qc"]
            siap_keluar_ada = c_inf["siap_keluar_ada"]
            oke_sortir_list = c_inf.get("oke_sortir_list") or []
            only_oke_sortir_ready = bool(c_inf.get("only_oke_sortir_ready", False))
            jml_lokasi = len(c_inf["df_app_c"])

            with st.container(border=True):
                if completed_mode:
                    badge_html = "<span style='background:#0284C7;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>🏁 SELESAI MUAT</span>"
                elif only_oke_sortir_ready:
                    badge_html = "<span style='background:#0284C7;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>📦 SIAP MUAT (LUAR RAK)</span>"
                elif siap_keluar_ada and jml_item_belum_qc == 0:
                    badge_html = "<span style='background:#10B981;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>✅ SIAP MUAT (QC LENGKAP)</span>"
                elif siap_keluar_ada and jml_item_belum_qc > 0:
                    badge_html = f"<span style='background:#F59E0B;color:black;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>⚠️ SIAP SEBAGIAN ({jml_item_belum_qc} Item Tunggu QC)</span>"
                else:
                    badge_html = "<span style='background:#DC2626;color:white;padding:3px 8px;border-radius:6px;font-size:12px;font-weight:bold;'>🔒 MENUNGGU APPROVAL QC</span>"

                st.markdown(
                    f"<div style='display:flex;justify-content:space-between;align-items:center;'>"
                    f"<span style='font-size:17px;font-weight:bold;'>🏢 {core.escape_html(cust_name)}{tanda_tambahan(df_jadwal_ppic, pilih_jadwal, cust_name)}</span>"
                    f"{badge_html}</div>",
                    unsafe_allow_html=True
                )

                if completed_mode:
                    pec_r = f" + {real_d_sum} Pecahan" if real_d_sum > 0 else ""
                    st.caption(f"🏁 Total Terkirim dari Rak: **{real_p_sum} Palet{pec_r}**")
                else:
                    pec_sisa = f" + {sisa_muat_d} Pecahan" if sisa_muat_d > 0 else ""
                    pec_app = f" + {tot_app_d} Pecahan" if tot_app_d > 0 else ""
                    terkirim_txt = (
                        f"  |  🏁 Terkirim: **{real_p_sum}P" + (f"+{real_d_sum}" if real_d_sum > 0 else "") + "**"
                        if (real_p_sum > 0 or real_d_sum > 0)
                        else ""
                    )
                    st.caption(
                        f"📦 Sisa Tarikan Rak: **{sisa_muat_p} Palet{pec_sisa}**  |  "
                        f"✅ Siap Diambil (Rak): **{tot_app_p} Palet{pec_app}** ({jml_lokasi} Lokasi)"
                        f"{terkirim_txt}"
                    )

                if not completed_mode:
                    tampilkan_catatan_qc(df_jadwal_ppic, pilih_jadwal, cust_name)

                if c_inf.get("flex") and not completed_mode:
                    st.caption(f"🚚 **{c_inf['flex']}** — qty perkiraan, ditutup saat **SELESAI MUAT**.")

                if oke_sortir_list:
                    sortir_summary = ", ".join(
                        f"{x['Nama Produk']} ({x['Label']})" for x in oke_sortir_list
                    )
                    st.markdown(
                        f"<div style='background:rgba(2,132,199,0.12);border-left:4px solid #0284C7;"
                        f"padding:6px 10px;border-radius:6px;font-size:13px;margin:4px 0 8px 0;'>"
                        f"📦 <b>Barang Luar Rak:</b> {core.escape_html(sortir_summary)}"
                        f"</div>",
                        unsafe_allow_html=True,
                    )

                is_actionable = (siap_keluar_ada or only_oke_sortir_ready) and not completed_mode
                btn_lbl = (
                    "📋 LIHAT RIWAYAT MUAT"
                    if completed_mode
                    else (
                        "📦 DETAIL MUAT LUAR RAK ➔"
                        if only_oke_sortir_ready
                        else ("🚚 MULAI AMBIL BARANG ➔" if siap_keluar_ada else "🔍 CEK STATUS QC")
                    )
                )
                if st.button(
                    btn_lbl,
                    type="primary" if is_actionable else "secondary",
                    width="stretch",
                    key=f"btn_cust_outb_{idx_c}"
                ):
                    st.session_state.out_jadwal_pilih = pilih_jadwal
                    st.session_state.out_customer_pilih = cust_name
                    st.session_state.pop("_auto_alloc_sig_map", None)
                    # Picking list selalu dari data rak TERBARU (bukan salinan cache s.d. 5 menit)
                    if hasattr(core.get_all_racking_data, "clear"):
                        core.get_all_racking_data.clear()
                    pindah_slide(2)
                    st.rerun()

        if active_customers:
            st.markdown(f"**Antrian Muat Tanggal `{pilih_jadwal}` ({len(active_customers)} Customer):**")
            for c_inf in active_customers:
                render_kartu_customer_s1(c_inf, completed_mode=False)
        else:
            st.success(f"🎉 Seluruh pengiriman tanggal `{pilih_jadwal}` sudah selesai dimuat!")

        if completed_customers:
            st.write("")
            with st.expander(f"🏁 Sudah Selesai Muat ({len(completed_customers)} Customer)", expanded=False):
                for c_inf in completed_customers:
                    render_kartu_customer_s1(c_inf, completed_mode=True)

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
            default_sisi_masuk="DEPAN",
            jenis_log="INBOUND BONGKARAN (Remote)",
            judul_tele="RMS · INBOUND BONGKARAN",
            mode_undo_label="INBOUND BONGKARAN",
            reset_keys=RESET_KEYS_ALL,
            max_items=2,
        )

# ==========================================================
# SLIDE 2: PICKING LIST PER ITEM + EC OTOMATIS & BARANG LUAR RAK
# ==========================================================
elif st.session_state.slide == 2:
    jk_aktif = st.session_state.out_jadwal_pilih
    cust_aktif = st.session_state.out_customer_pilih

    if st.button("🔙 GANTI CUSTOMER / JADWAL"):
        lepas_reservasi_picking(jk_aktif, cust_aktif)
        pindah_slide(1)
        st.rerun()

    st.markdown("### 🚚 2. Picking List Pengeluaran Barang")
    st.info(f"📅 **Jadwal Kirim:** `{jk_aktif}`  \n🏢 **Customer:** **{cust_aktif}**")
    tampilkan_catatan_qc(df_jadwal_ppic, jk_aktif, cust_aktif)
    hold_aktif_rows = _hold.muat_hold_aktif(supabase)

    wl_aktif = bangunkan_peta_whitelist_rqc(df_jadwal_ppic, jk_aktif, cust_aktif)
    df_approved = scan_stok_approved_untuk_outbound(semua_data, jk_aktif, cust_aktif, df_jadwal_ppic)
    # Palet yang sedang dipesan forklift lain (customer lain) tidak ditawarkan lagi -> FIFO lanjut ke palet berikutnya
    reservasi_lain = muat_reservasi_lain(jk_aktif, cust_aktif)
    if not df_jadwal_ppic.empty and "Jadwal Kirim" in df_jadwal_ppic.columns:
        tahan_lain = lot_jadwal_lain(
            df_approved, df_jadwal_ppic[(df_jadwal_ppic["Jadwal Kirim"] == jk_aktif) & (df_jadwal_ppic["Target Penerima"] == cust_aktif)],
            df_jadwal_ppic, semua_data, hold_aktif_rows)
        for uid_t, t_l in tahan_lain.items():
            if t_l["units"] > (reservasi_lain.get(uid_t) or {}).get("units", 0):
                reservasi_lain[uid_t] = t_l
    df_approved = terapkan_reservasi_ke_stok(df_approved, reservasi_lain)
    if reservasi_lain and not df_approved.empty and "Dipesan_Lain" in df_approved.columns:
        dipesan_rows = df_approved[df_approved["Dipesan_Lain"] != ""]
        if not dipesan_rows.empty:
            st.caption(
                "🔒 Sebagian palet di rak ini disiapkan untuk customer lain dan tidak dihitung: "
                + "; ".join(f"{lokasi_lapangan(r['Lokasi'])} (Lot {r['Lot Number']}) untuk {r['Dipesan_Lain']}" for _, r in dipesan_rows.iterrows())
            )

    # Ringkasan Target Jadwal & Item yang Masih Menunggu QC
    df_j_detail = pd.DataFrame()
    if not df_jadwal_ppic.empty and "Jadwal Kirim" in df_jadwal_ppic.columns and "Target Penerima" in df_jadwal_ppic.columns:
        df_j_detail = df_jadwal_ppic[
            (df_jadwal_ppic["Jadwal Kirim"] == jk_aktif) &
            (df_jadwal_ppic["Target Penerima"] == cust_aktif) &
            (~df_jadwal_ppic.get("Status", pd.Series("", index=df_jadwal_ppic.index)).str.upper().isin(["CANCELLED", "BATAL"]))
        ].copy()

    oke_sortir_customer = kumpulkan_oke_sortir_customer(df_j_detail)

    pn_jadwal_ini = set(df_j_detail["Part Number"].astype(str).str.upper()) if not df_j_detail.empty else set()
    hold_item_ini = [h for h in hold_aktif_rows if core.clean_str(h.get("part_number")).upper() in pn_jadwal_ini]
    if hold_item_ini:
        st.error(
            "🛑 **Lot berikut sedang HOLD — jangan dimuat ke customer:** "
            + "; ".join(f"`{core.clean_str(h.get('lot_number'))}` ({core.clean_str(h.get('alasan'))})" for h in hold_item_ini)
        )

    # Banner barang Luar Rak (treatment / sortir) yang disisipkan PPIC di jadwal
    ref_luar_sudah = cek_ref_luar_rak_tercatat([x.get("Ref", "") for x in oke_sortir_customer]) if oke_sortir_customer else set()
    luar_tunggu_qc = []     # luar rak yang belum di-approve QC: tidak ikut dimuat / dicatat
    if oke_sortir_customer:
        with st.container(border=True):
            st.markdown(
                "<div style='font-size:16px;font-weight:bold;color:#0284C7;margin-bottom:4px;'>"
                "① MUAT DARI LUAR RAK (AREA OKE SORTIR / AREA BOTOL)"
                "</div>",
                unsafe_allow_html=True,
            )
            st.caption("Isi jumlah yang benar-benar naik truk. Lot dilengkapi QC saat membuat COA.")
            kunci_hold_luar = _hold.kunci_hold(hold_aktif_rows)
            for i_os, os_it in enumerate(oke_sortir_customer):
                sudah_os = os_it.get("Ref") in ref_luar_sudah
                tunggu_qc_os = not sudah_os and not core.clean_str(os_it.get("QC"))
                hold_os = not sudah_os and _hold.lot_dihold(os_it["Part Number"], os_it.get("Lot Number", ""), kunci_hold_luar)
                status_os = (
                    "✅ sudah tercatat dimuat" if sudah_os
                    else "🛑 lot HOLD — jangan dimuat" if hold_os
                    else ("⏳ tunggu verifikasi QC — jangan dimuat dulu" if tunggu_qc_os else "✔ approved QC, belum dimuat")
                )
                # Konversi palet (1 palet = N dus/sak) agar operator cukup mengisi Palet + Dus/Sak per lot
                upp_os = 0 if _ak.is_luar_rak(os_it["Part Number"]) else get_konversi_palet_item(
                    os_it["Part Number"], os_it.get("Nama Produk", ""))[0]
                sat_os = core.clean_str(os_it["Satuan"]).lower()

                def _fmt_pd_os(q_unit: int) -> str:
                    if upp_os <= 0:
                        return f"{q_unit} {sat_os}"
                    p_q, d_q = divmod(int(q_unit), upp_os)
                    return (f"{p_q}P" if p_q else "") + (" + " if p_q and d_q else "") + (f"{d_q} {sat_os}" if d_q or not p_q else "")

                if not tunggu_qc_os and safe_int(os_it.get("Qty"), 0) <= 0:
                    st.markdown(f"- 🚫 **{os_it['Nama Produk']}** (`{os_it['Part Number']}`)"
                                + (f" — 📍 {os_it['Area']}" if core.clean_str(os_it.get("Area")) else "")
                                + ": **SKIP QC, jangan dimuat**")
                    continue
                st.markdown(
                    f"- **{os_it['Nama Produk']}** (`{os_it['Part Number']}`): "
                    f"**{os_it['Qty']} {os_it['Satuan'].title()}**"
                    + (f" (= {_fmt_pd_os(safe_int(os_it.get('Qty'), 0))})" if upp_os > 0 else "")
                    + (f" — 📍 **{os_it['Area']}**" if core.clean_str(os_it.get("Area")) else "")
                    + f" — *{status_os}*"
                )
                if tunggu_qc_os or hold_os:
                    luar_tunggu_qc.append(dict(os_it, Hold=hold_os))
                    continue
                if sudah_os:
                    continue
                q_os = safe_int(os_it.get("Qty"), 0)
                kunci_os = os_it.get("Ref") or str(i_os)
                q_akt = int(st.number_input(
                    f"Aktual naik truk ({sat_os})", min_value=1, max_value=q_os, value=q_os, step=1,
                    key=f"luar_aktual_{kunci_os}_{q_os}",
                ))
                if q_akt < q_os and not os_it.get("Mode"):
                    st.caption(
                        f"Kurang {q_os - q_akt} {sat_os}: tercatat sesuai aktual." if _ak.is_luar_rak(os_it["Part Number"])
                        else f"Kurang {q_os - q_akt} {sat_os}: otomatis ditambahkan ke pengambilan rak."
                    )
                if st.button("✅ KONFIR", type="primary", width="stretch", key=f"btn_konfir_luar_{kunci_os}_{q_os}"):
                    tampung, op_k = st.session_state.setdefault("_hasil_konfir", {}), st.session_state.operator
                    with st.spinner("Menyimpan..."):
                        proses_konfirmasi_luar(tampung, os_it, q_akt, jk_aktif, cust_aktif, op_k)
                    st.rerun()

            # Sampel mengikuti keputusan lotnya & lot HOLD tidak bisa dilewati lewat verifikasi lisan
            bisa_lisan = [x for x in luar_tunggu_qc if not x["Hold"] and not _plot.is_tag_sampel({"area": x.get("Area")})]
            if bisa_lisan:
                st.markdown("**QC sudah periksa barangnya, tapi belum approve di aplikasi?**")
                nama_qc_lisan = st.text_input("Nama QC yang memeriksa", key="verif_qc_nama")
                cek_qc_lisan = st.checkbox("Sudah diverifikasi QC", key="verif_qc_cek")
                if st.button("SIMPAN VERIFIKASI", width="stretch", key="btn_verif_qc"):
                    if not cek_qc_lisan or len(core.clean_str(nama_qc_lisan)) < 3:
                        st.error("Isi nama QC dan centang **Sudah diverifikasi QC** dulu.")
                    else:
                        n_v = simpan_verifikasi_qc_lisan(bisa_lisan, nama_qc_lisan, st.session_state.operator)
                        if n_v:
                            core.kirim_notif_telegram(
                                "⚠️ <b>RMS · VERIFIKASI QC LISAN</b>\n"
                                f"🏢 {core.escape_html(cust_aktif)} ({core.escape_html(jk_aktif)})\n"
                                f"👤 QC: {core.escape_html(core.clean_str(nama_qc_lisan))} • dicatat operator "
                                f"{core.escape_html(st.session_state.operator)}\n"
                                + "\n".join(f"• {core.escape_html(x['Nama Produk'])}: {core.escape_html(x['Label'])}" for x in bisa_lisan)
                            )
                        for k_v in ("verif_qc_nama", "verif_qc_cek"):
                            st.session_state.pop(k_v, None)
                        st.toast("Verifikasi QC disimpan." if n_v else "QC baru saja memutuskan di aplikasinya.", icon="✅")
                        st.rerun()

    render_tunggu_qc_tambahan(df_j_detail, df_jadwal_ppic, semua_data, hold_aktif_rows, jk_aktif, cust_aktif)

    kurang_produksi_list = []
    # Item yang masih punya palet di Rak A-G (apa pun status QC-nya) -> kekurangan = tunggu QC; selain itu stok rak habis
    pn_ada_di_rak = {
        core.clean_str(d.get("Part Number")).upper()
        for d in semua_data
        if core.clean_str(d.get("Kolom")).upper() in KOLOM_RACKING_AG and core.clean_str(d.get("Part Number"))
    }
    semua_jadwal_selesai = (
        not df_j_detail.empty
        and df_j_detail.get("Status", pd.Series("", index=df_j_detail.index)).astype(str).str.upper()
        .isin(["COMPLETED", "SELESAI"]).all()
    )
    if not df_j_detail.empty:
        belum_qc_list = []
        stok_habis_list = []
        with st.expander("📋 Rincian Target Jadwal & Status QC", expanded=(df_approved.empty and not oke_sortir_customer)):
            for _, rjd in df_j_detail.iterrows():
                nm_j = core.clean_str(rjd.get("Nama Produk", "-"))
                pn_j = core.clean_str(rjd.get("Part Number", "-")).upper()
                sat_j = core.get_satuan_kemasan(pn_j)
                u_per_p_j, _, _ = get_konversi_palet_item(pn_j, nm_j)
                qp_j = safe_int(rjd.get("Qty_Pallet"), 0)
                qd_j = safe_int(rjd.get("Qty_Pecahan"), 0)
                rp_j = safe_int(rjd.get("Realisasi_Pallet"), 0)
                rd_j = safe_int(rjd.get("Realisasi_Pecahan"), 0)
                st_j = core.clean_str(rjd.get("Status", "PLOTTED"))
                sortir_row_entries = extract_oke_sortir_entries(rjd.get("Catatan", ""))

                app_sub = df_approved[df_approved["Part Number"] == pn_j] if not df_approved.empty else pd.DataFrame()
                ap_pool = int(app_sub["Pallet"].sum()) if not app_sub.empty else 0
                ad_pool = int(app_sub["Dus"].sum()) if not app_sub.empty else 0

                if u_per_p_j > 0:
                    rem_u_j = max(0, ((qp_j * u_per_p_j) + qd_j) - ((rp_j * u_per_p_j) + rd_j))
                    avail_u_j = min((ap_pool * u_per_p_j) + ad_pool, rem_u_j)
                    ap_cap = avail_u_j // u_per_p_j
                    ad_cap = avail_u_j % u_per_p_j
                    is_qc_short = avail_u_j < rem_u_j
                    mode_j = _plot.baca_mode(rjd.get("Catatan", ""))
                    if mode_j and (st_j.upper() == "COMPLETED" or mode_j == _plot.MODE_ALL and avail_u_j > 0
                                   or safe_int((wl_aktif.get(pn_j) or {}).get("real_total_u"), 0) > 0):
                        is_qc_short, rem_u_j = False, avail_u_j
                else:
                    ap_cap = min(ap_pool, max(0, qp_j - rp_j))
                    ad_cap = min(ad_pool, max(0, qd_j - rd_j))
                    is_qc_short = ((rp_j + ap_cap) < qp_j or (rd_j + ad_cap) < qd_j)

                pec_t = f"+{qd_j}{sat_j}" if qd_j > 0 else ""
                pec_a = f"+{ad_cap}{sat_j}" if ad_cap > 0 else ""
                pec_r = f"+{rd_j}{sat_j}" if rd_j > 0 else ""
                konv_txt = f" *(1 Plt = {u_per_p_j} {sat_j.title()})*" if u_per_p_j > 0 else ""
                sortir_note_md = (
                    f" | 📦 Luar Rak: **{', '.join(x['label'] for x in sortir_row_entries)}**"
                    if sortir_row_entries
                    else ""
                )

                st.markdown(
                    f"- **{nm_j}** (`{pn_j}`){konv_txt}: Sisa Target Rak **{qp_j}P{pec_t}** | "
                    f"Siap Diambil (Rak): **{ap_cap}P{pec_a}** | "
                    f"Sudah Keluar: **{rp_j}P{pec_r}**{sortir_note_md} — Status: `{st_j}`"
                )
                if is_qc_short:
                    if pn_j in pn_ada_di_rak:
                        belum_qc_list.append(f"{nm_j} (`{pn_j}`) — Status `{st_j}`")
                    else:
                        stok_habis_list.append(f"{nm_j} (`{pn_j}`)")
                    if u_per_p_j > 0 and (rem_u_j - avail_u_j) > 0:
                        kurang_produksi_list.append({
                            "pn": pn_j,
                            "nm": nm_j,
                            "sat": sat_j,
                            "u_per_p": u_per_p_j,
                            "kurang_u": int(rem_u_j - avail_u_j),
                            "kategori": core.clean_str(rjd.get("kategori", rjd.get("Kategori", ""))),
                        })

        if belum_qc_list:
            st.warning(
                "⏳ **Item berikut belum penuh di-Approve oleh QC (tunggu rilis QC sebelum dikeluarkan):**\n\n"
                + "\n".join(f"- {b_it}" for b_it in belum_qc_list)
            )
        if stok_habis_list:
            st.warning(
                "📭 **Stok rak item berikut sudah habis.** Tutup kekurangannya dari produksi fresh (③ di bawah):\n\n"
                + "\n".join(f"- {b_it}" for b_it in stok_habis_list)
            )

    # Langkah 5: dipanggil SETELAH semua kartu lorong (stok rak kurang -> ambil dari produksi fresh)
    def render_sisipan_produksi():
        # ----------------------------------------------------------
        # 🏭 SISIPKAN HASIL PRODUKSI BARU (menutup kekurangan stok approved)
        # ----------------------------------------------------------
        if kurang_produksi_list:
            with st.container(border=True):
                st.markdown(
                    f"<div style='font-size:16px;font-weight:bold;'>③ Stok rak kurang? Ambil dari produksi fresh 🏭</div>",
                    unsafe_allow_html=True,
                )
                for k_info in kurang_produksi_list:
                    kp_i, kd_i = units_to_pd(k_info["kurang_u"], k_info["u_per_p"])
                    st.markdown(
                        f"<div style='background:rgba(220,38,38,0.10);border-left:4px solid #DC2626;padding:5px 9px;"
                        f"border-radius:6px;font-size:14px;margin:2px 0 6px 0;'>Kekurangan <b>{core.escape_html(cust_aktif)}</b> · "
                        f"{core.escape_html(k_info['nm'])}: <b>{core.escape_html(format_qty_label(kp_i, kd_i, k_info['sat']))}</b></div>",
                        unsafe_allow_html=True,
                    )
                pakai_sisipan = st.checkbox(
                    "Ambil dari produksi fresh (koordinasi dengan QC), isi lot & jumlahnya",
                    value=False,
                    key=f"chk_sisip_prod_{jk_aktif}_{cust_aktif}",
                )
                st.caption(
                    "Untuk menutup kekurangan dengan hasil produksi yang langsung dimuat. "
                    "Tercatat **⏳ Menunggu QC** — QC meng-approve menyusul di RQC, dan COA lot ini terkunci sampai di-approve."
                )
                if pakai_sisipan:
                    tgl_hari_ini = datetime.now(ZONA_WIB).date()
                    entri_sisipan = []
                    err_sisipan = []
                    for k_it in kurang_produksi_list:
                        pn_k, nm_k, sat_k, upp_k, kurang_u_k = (
                            k_it["pn"], k_it["nm"], k_it["sat"], k_it["u_per_p"], k_it["kurang_u"]
                        )
                        kurang_p_k, kurang_d_k = units_to_pd(kurang_u_k, upp_k)
                        st.markdown(
                            f"**{nm_k}** (`{pn_k}`) — kekurangan **{format_qty_label(kurang_p_k, kurang_d_k, sat_k)}** "
                            f"*(1 Plt = {upp_k} {sat_k.title()})*"
                        )
                        jml_lot_k = st.number_input(
                            "Jumlah Lot hasil produksi",
                            min_value=1, max_value=3, value=1, step=1,
                            key=f"sp_nlot_{jk_aktif}_{cust_aktif}_{pn_k}",
                        )
                        tot_u_k = 0
                        for i_l in range(int(jml_lot_k)):
                            kp = f"sp_{jk_aktif}_{cust_aktif}_{pn_k}_{i_l}"
                            st.markdown(f"<div style='font-size:13px;font-weight:bold;margin-top:6px;'>Lot #{i_l + 1}</div>", unsafe_allow_html=True)
                            mesin_l = st.radio("Mesin", ["1", "2", "3", "4", "5", "6"], horizontal=True, key=f"{kp}_m")
                            grup_l = st.radio("Grup", ["A", "B", "C", "D"], horizontal=True, key=f"{kp}_g")
                            shift_l = st.radio("Shift", ["1", "2", "3"], horizontal=True, key=f"{kp}_s")
                            tgl_l = st.date_input(
                                "Tanggal Produksi", value=tgl_hari_ini, max_value=tgl_hari_ini,
                                format="DD/MM/YYYY", key=f"{kp}_t",
                            )
                            lot_l = rakit_lot_produksi(mesin_l, grup_l, shift_l, tgl_l)
                            st.caption(f"🏷️ Lot: **`{lot_l}`** — Mesin {mesin_l} • Grup {grup_l} • Shift {shift_l} • Produksi {tgl_l.strftime('%d-%m-%Y')}")
                            if (tgl_hari_ini - tgl_l).days > 1:
                                st.warning(
                                    f"⚠️ Tanggal produksi {tgl_l.strftime('%d-%m-%Y')} lebih lama dari kemarin. "
                                    "Barang lama seharusnya sudah tercatat di rak — pastikan ini memang hasil produksi baru."
                                )
                            c_sp1, c_sp2 = st.columns(2)
                            with c_sp1:
                                qp_l = st.number_input(
                                    "Palet Utuh", min_value=0, max_value=max(kurang_p_k, 0) + 1,
                                    value=kurang_p_k if i_l == 0 else 0, step=1, key=f"{kp}_p",
                                )
                            with c_sp2:
                                qd_l = st.number_input(
                                    f"Pecahan ({sat_k.title()})", min_value=0, max_value=max(upp_k - 1, 0),
                                    value=kurang_d_k if i_l == 0 else 0, step=1, key=f"{kp}_d",
                                )
                            u_l = (int(qp_l) * upp_k) + int(qd_l)
                            tot_u_k += u_l
                            if u_l > 0:
                                isi_pal_l, pcs_pec_l = get_konversi_pcs_item(pn_k, nm_k)
                                entri_sisipan.append({
                                    "Part Number": pn_k,
                                    "Nama Produk": nm_k,
                                    "Kategori": k_it.get("kategori", ""),
                                    "Lot Number": lot_l,
                                    "Turun_P": int(qp_l),
                                    "Turun_D": int(qd_l),
                                    "Satuan": sat_k,
                                    "Total_Pcs": (int(qp_l) * isi_pal_l) + (int(qd_l) * pcs_pec_l),
                                })
                        if tot_u_k > kurang_u_k:
                            p_x, d_x = units_to_pd(tot_u_k, upp_k)
                            err_sisipan.append(
                                f"{nm_k}: sisipan {format_qty_label(p_x, d_x, sat_k)} melebihi kekurangan "
                                f"{format_qty_label(kurang_p_k, kurang_d_k, sat_k)}."
                            )
                        lot_list_k = [e["Lot Number"] for e in entri_sisipan if e["Part Number"] == pn_k]
                        if len(lot_list_k) != len(set(lot_list_k)):
                            err_sisipan.append(f"{nm_k}: ada Lot yang sama diinput lebih dari sekali.")
                        st.divider()

                    for e_msg in err_sisipan:
                        st.error(f"❌ {e_msg}")
                    if not entri_sisipan:
                        st.info("Isi Qty palet/pecahan minimal pada 1 lot.")

                    if st.button(
                        "✅ CATAT SISIPAN PRODUKSI DIMUAT",
                        type="primary",
                        width="stretch",
                        disabled=bool(err_sisipan) or not entri_sisipan,
                        key=f"btn_sisip_prod_{jk_aktif}_{cust_aktif}",
                    ):
                        with st.spinner("Mencatat sisipan hasil produksi..."):
                            try:
                                log_ids_sp, sisipan_ids_sp = catat_sisipan_produksi(
                                    entri_sisipan, jk_aktif, cust_aktif, st.session_state.operator
                                )
                                try:
                                    bak_jdw_sp = sinkronkan_realisasi_ke_jadwal_db(jk_aktif, cust_aktif, entri_sisipan, None)
                                except Exception:
                                    batalkan_log_transaksi(log_ids_sp)
                                    batalkan_sisipan_produksi(sisipan_ids_sp)
                                    raise
                                baris_tele_sp = [
                                    f"• {core.escape_html(e['Nama Produk'])}: <b>{e['Turun_P']}P {e['Turun_D']} {core.escape_html(e['Satuan'])}</b> "
                                    f"(Lot <code>{core.escape_html(e['Lot Number'])}</code>)"
                                    for e in entri_sisipan
                                ]
                                core.kirim_notif_telegram(
                                    f"🏭 <b>SISIPAN HASIL PRODUKSI BARU — MENUNGGU QC</b>\n"
                                    f"━━━━━━━━━━━━━━━━━━\n"
                                    f"📅 <b>Jadwal Kirim:</b> {core.escape_html(jk_aktif)}\n"
                                    f"🏢 <b>Customer:</b> {core.escape_html(cust_aktif)}\n"
                                    f"👤 <b>Operator:</b> {core.escape_html(st.session_state.operator)}\n"
                                    + "\n".join(baris_tele_sp)
                                    + "\n⏳ <i>Mohon QC approve susulan di RQC sebelum cetak COA.</i>"
                                )
                                msg_sp = susun_pesan_muat(
                                    "🏭 Sisipan Hasil Produksi (⏳ menunggu QC)", cust_aktif, jk_aktif,
                                    [f"{e['Nama Produk']} ({e['Part Number']}) • Lot {e['Lot Number']} • "
                                     f"{format_qty_label(e['Turun_P'], e['Turun_D'], e['Satuan'])} ({e['Total_Pcs']:,} pcs)" for e in entri_sisipan],
                                    st.session_state.operator,
                                )
                                tambah_undo({
                                    "msg": msg_sp,
                                    "kunci_jadwal": (core.clean_str(jk_aktif), core.clean_str(cust_aktif)),
                                    "balik": [{**e, "Turun_P": -e["Turun_P"], "Turun_D": -e["Turun_D"]} for e in entri_sisipan],
                                    "backup_jadwal": bak_jdw_sp,
                                    "log_ids": log_ids_sp,
                                    "sisipan_ids": sisipan_ids_sp,
                                })
                                log_muat_customer.clear()
                                if hasattr(muat_df_jadwal_pengiriman, "clear"):
                                    muat_df_jadwal_pengiriman.clear()
                                st.toast(f"Sisipan produksi {cust_aktif} dicatat, menunggu approval QC.", icon="🏭")
                                st.rerun()
                            except Exception as e_sp:
                                _err.catat("LTOut2.py · render_sisipan_produksi", e_sp)
                                st.error(f"❌ Gagal mencatat sisipan produksi: {e_sp}")

    rekap_kini = susun_rekap(log_muat_customer(jk_aktif, cust_aktif), jk_aktif, cust_aktif)
    if df_approved.empty and semua_jadwal_selesai and rekap_kini["terbuka"]:
        st.success("✅ Semua barang sudah dimuat. Tekan **SELESAI MUAT** di bawah.")
    elif df_approved.empty and semua_jadwal_selesai:
        st.success(f"✅ Semua jadwal **{cust_aktif}** ({jk_aktif}) sudah terpenuhi. Tidak ada lagi yang perlu diambil.")
        if st.button("🏠 KEMBALI KE DAFTAR JADWAL PENGIRIMAN", type="primary", width="stretch",
                     key="btn_kembali_jadwal_selesai"):
            lepas_reservasi_picking(jk_aktif, cust_aktif)
            pindah_slide(1)
            st.rerun()
    elif df_approved.empty:
        render_sisipan_produksi()
        if oke_sortir_customer:
            # Semua barang luar rak di-skip QC: tidak ada yang dimuat, operator cukup menutup jadwal
            if not luar_tunggu_qc and not ref_luar_sudah and all(
                core.clean_str(x.get("QC")) and safe_int(x.get("Qty"), 0) <= 0 for x in oke_sortir_customer
            ):
                st.warning("🚫 Semua barang di-skip QC. Tidak ada yang dimuat untuk customer ini.")
                if st.button("🏁 TUTUP JADWAL INI", type="primary", width="stretch", key="btn_complete_100_sortir"):
                    snap_skip = tutup_jadwal_bila_lengkap(jk_aktif, cust_aktif)
                    tambah_undo({"msg": f"🚫 Jadwal {cust_aktif} ({jk_aktif}) ditutup: semua di-skip QC", "backup_jadwal": snap_skip,
                                 "kunci_jadwal": (core.clean_str(jk_aktif), core.clean_str(cust_aktif))})
                    st.toast(f"Jadwal {cust_aktif} ditutup, tidak ada barang dimuat.", icon="✅")
                    pindah_slide(1)
                    st.rerun()
            elif luar_tunggu_qc:
                st.warning("⏳ Barang luar rak belum di-approve QC. Tunggu approval QC sebelum dimuat.")
        elif kurang_produksi_list:
            pass  # stok rak habis / belum di-approve: keterangan sudah tampil di atas, kekurangan lewat ③
        elif rekap_kini["terbuka"]:
            st.success("✅ Tidak ada lagi yang perlu diambil dari rak. Cek rekap, lalu tekan **SELESAI MUAT**.")
        else:
            st.error("🚫 Belum ada palet berstatus **APPROVED QC** yang siap dikeluarkan untuk customer ini.")
    else:
        st.markdown("#### ② Ambil dari Rak")
        st.caption("Tekan **KONFIR** setelah barangnya benar-benar turun. Urutan rak boleh dipilih, nomornya hanya saran.")

        saved_items_map = {}
        saved_lot_actual_map = {}
        if (draft_out
                and draft_out.get("jadwal_kirim") == jk_aktif
                and draft_out.get("target_penerima") == cust_aktif
                and draft_out.get("conv_schema") == "v4_ec_auto_both"):
            saved_items_map = draft_out.get("items_state", {})
            saved_lot_actual_map = draft_out.get("lot_actual_state", {})

        if "_auto_alloc_sig_map" not in st.session_state or not isinstance(st.session_state["_auto_alloc_sig_map"], dict):
            st.session_state["_auto_alloc_sig_map"] = {}

        pn_order = []
        if not df_j_detail.empty:
            for pn_seq in df_j_detail["Part Number"].tolist():
                if pn_seq in df_approved["Part Number"].values and pn_seq not in pn_order:
                    pn_order.append(pn_seq)
        for pn_seq in df_approved["Part Number"].tolist():
            if pn_seq not in pn_order:
                pn_order.append(pn_seq)

        # Sisa space / all stok dimuat paling akhir
        pn_order.sort(key=lambda x: bool((wl_aktif.get(x) or {}).get("mode")))

        daftar_eksekusi = []
        daftar_ec_adjust = []
        draft_items_to_save = {}
        lot_actual_state_to_save = {}
        over_cap_errors = []

        info_kartu = {}  # hasil per kartu lot (ambil, sisa, aktual) -> dipakai status per lorong

        def tombol_konfir_rak(lokasi: str, pn: str, eks: list, ec: list, salah: list, info: dict, tahan: bool = False):
            """Tombol 1 rak. Kunci tombol memuat jumlahnya: bila rencana berubah saat ditekan, tekanan itu tidak berlaku."""
            for e_msg in salah:
                st.error(e_msg)
            if not eks and not ec:
                return
            sidik = "_".join(f"{x['Lot Number']}:{x['Turun_P']}:{x['Turun_D']}:{int(bool(x.get('Hold')))}" for x in eks)
            sidik += "".join(f"_EC{x['Lot Number']}:{x['EC_Jenis'][:4]}:{x['EC_P']}:{x['EC_D']}" for x in ec)
            lbl = f"✅ KONFIR RAK {lokasi_lapangan(lokasi)}" + (", SUDAH KOSONG" if info["sisa"] == "kosong" else "")
            if st.button(lbl, type="primary", width="stretch", disabled=bool(salah) or tahan,
                         key=f"btn_konfir_rak_{lokasi}_{pn}_{sidik}"):
                kol_k, bar_k = lokasi.split("-")[0].upper(), safe_int(lokasi.split("-")[1], 0)
                tampung, op_k = st.session_state.setdefault("_hasil_konfir", {}), st.session_state.operator
                with st.spinner(f"Menyimpan Rak {lokasi_lapangan(lokasi)}..."):
                    proses_konfirmasi_rak(tampung, eks, ec, jk_aktif, cust_aktif, op_k, lokasi,
                                          isi_lorong_dari(semua_data, kol_k, bar_k), info)
                st.rerun()

        def render_lot_pick_card(lot_item: dict, unit_per_palet: int, is_backup_lot: bool = False, ringkas: bool = False):
            idx_row = lot_item["idx"]
            r = lot_item["row"]
            loc_str = r['Lokasi']
            pn_now = r['Part Number']
            nama_now = r['Nama Produk']
            lot_now = r['Lot Number']
            is_campur_now = bool(r.get('Is_Campur', False))
            campur_detail_now = core.clean_str(r.get('Campur_Detail', ''))
            satuan = r['Satuan']
            sat_title = satuan.title()
            max_p = int(r['Pallet'])
            max_d = int(r['Dus'])
            akses_str = r['AksesPintu']
            qc_pic = core.clean_str(r.get('QC_PIC', ''))
            qc_syarat = core.clean_str(r.get('QC_Catatan', ''))
            app_raw = core.clean_str(r.get('Approval_QC_Raw', 'APPROVED'))
            src_mode = core.clean_str(r.get('Source_Mode', 'FREE_WHITELIST'))
            row_uid = f"{loc_str}_{pn_now}_{lot_now}"
            l_key_legacy = f"{pn_now}_{lot_now}"

            auto_p = lot_item["auto_p"]
            auto_d = lot_item["auto_d"]
            auto_chk = bool(lot_item["auto_chk"])

            prev_fisik = saved_lot_actual_map.get(row_uid) or saved_lot_actual_map.get(l_key_legacy) or {}
            def_fisik_ok = bool(prev_fisik.get("is_aktual", True))
            def_selisih_tipe = prev_fisik.get("selisih_tipe") if prev_fisik.get("selisih_tipe") in ["Kekurangan", "Kelebihan"] else "Kekurangan"
            def_selisih_p = safe_int(prev_fisik.get("selisih_p", 0), 0)
            def_selisih_d = safe_int(prev_fisik.get("selisih_d", 0), 0)
            def_fisik_note = core.clean_str(prev_fisik.get("catatan", ""))

            key_chk_take = f"chk_take_{jk_aktif}_{cust_aktif}_{row_uid}_{idx_row}"
            key_tp = f"tp_{jk_aktif}_{cust_aktif}_{row_uid}_{idx_row}"
            key_td = f"td_{jk_aktif}_{cust_aktif}_{row_uid}_{idx_row}"
            key_chk_fisik = f"chk_fisik_{jk_aktif}_{cust_aktif}_{row_uid}_{idx_row}"
            key_fisik_u = f"fisik_u_{jk_aktif}_{cust_aktif}_{row_uid}_{idx_row}"
            key_sisa_p = f"sisa_p_{jk_aktif}_{cust_aktif}_{row_uid}_{idx_row}"
            key_sisa_d = f"sisa_d_{jk_aktif}_{cust_aktif}_{row_uid}_{idx_row}"

            cur_fisik_ok = st.session_state.get(key_chk_fisik, def_fisik_ok)

            sys_total_u = _ke_unit(max_p, max_d, unit_per_palet)
            if key_fisik_u not in st.session_state:
                st.session_state[key_fisik_u] = _fisik_awal_dari_draft(prev_fisik, sys_total_u, unit_per_palet)
            if not cur_fisik_ok:
                eff_total_u = max(0, int(st.session_state[key_fisik_u]))
                eff_max_p, eff_max_d = units_to_pd(eff_total_u, unit_per_palet)
            else:
                eff_total_u = sys_total_u
                eff_max_p, eff_max_d = max_p, max_d
            # Hold QC dari lot ini mengurangi jumlah yang bisa dimuat ke customer
            keys_hold = kunci_hold(jk_aktif, cust_aktif, row_uid, idx_row)
            hold_u_pre = unit_hold_dari_state(keys_hold, unit_per_palet)
            if hold_u_pre > 0:
                eff_max_p, eff_max_d = units_to_pd(max(0, eff_total_u - hold_u_pre), unit_per_palet)

            max_td_allowed = (
                min(max(0, eff_total_u - hold_u_pre), eff_max_d + unit_per_palet)
                if (unit_per_palet > 1 and eff_max_p > 0)
                else eff_max_d
            )

            new_auto_sig = (auto_chk, auto_p, auto_d, eff_max_p, max_td_allowed)
            sig_store_key = f"{jk_aktif}_{cust_aktif}_{row_uid}_{idx_row}"
            prev_sig_recorded = st.session_state["_auto_alloc_sig_map"].get(sig_store_key)

            prev_st = saved_items_map.get(row_uid)
            if prev_sig_recorded is None:
                if prev_st is not None and prev_st.get("auto_sig") == (auto_p, auto_d):
                    def_chk = bool(prev_st.get("checked", auto_chk))
                    def_tp = min(eff_max_p, int(prev_st.get("turun_p", auto_p))) if def_chk else 0
                    def_td = min(max_td_allowed, int(prev_st.get("turun_d", auto_d))) if def_chk else 0
                else:
                    def_chk = auto_chk
                    def_tp = min(eff_max_p, auto_p) if def_chk else 0
                    def_td = min(max_td_allowed, auto_d) if def_chk else 0
                st.session_state["_auto_alloc_sig_map"][sig_store_key] = new_auto_sig
            elif prev_sig_recorded != new_auto_sig:
                def_chk = auto_chk
                def_tp = min(eff_max_p, auto_p) if def_chk else 0
                def_td = min(max_td_allowed, auto_d) if def_chk else 0
                st.session_state[key_chk_take] = def_chk
                st.session_state[key_tp] = def_tp
                st.session_state[key_td] = def_td
                st.session_state["_auto_alloc_sig_map"][sig_store_key] = new_auto_sig
            else:
                def_chk = bool(st.session_state.get(key_chk_take, auto_chk))
                def_tp = min(eff_max_p, safe_int(st.session_state.get(key_tp, auto_p), 0)) if def_chk else 0
                def_td = min(max_td_allowed, safe_int(st.session_state.get(key_td, auto_d), 0)) if def_chk else 0
                if key_tp in st.session_state and st.session_state[key_tp] != def_tp:
                    st.session_state[key_tp] = def_tp
                if key_td in st.session_state and st.session_state[key_td] != def_td:
                    st.session_state[key_td] = def_td

            with st.container(border=True):
                c_top1, c_top2 = st.columns([3.2, 1.3])
                with c_top1:
                    if "Siap Ambil" in akses_str:
                        akses_badge = "<span style='color:#10B981;font-weight:bold;'>🟢 AMBIL DARI DEPAN</span>"
                    elif akses_str.startswith("BELAKANG") and "Terhalang" not in akses_str:
                        akses_badge = (
                            "<span style='color:#7C3AED;font-weight:bold;'>🟣 AMBIL DARI BELAKANG</span>"
                            " <span style='font-size:11px;opacity:0.8;'>(lorong campur — toleransi transisi)</span>"
                        )
                    else:
                        akses_badge = f"<span style='color:#F59E0B;font-weight:bold;'>🟡 {core.escape_html(akses_str)}</span>"
                    pec_prio_tag = (
                        " <span style='background:#0284C7;color:white;padding:2px 6px;border-radius:4px;font-size:11px;'>PRIORITAS PECAHAN</span>"
                        if (max_d > 0 and not is_backup_lot)
                        else ""
                    )
                    campur_tag = (
                        " <span style='background:#2563EB;color:white;padding:2px 6px;border-radius:4px;font-size:11px;'>🔀 PALET CAMPUR</span>"
                        if is_campur_now
                        else ""
                    )
                    backup_tag = (
                        " <span style='background:#334155;color:#E2E8F0;padding:2px 6px;border-radius:4px;font-size:11px;'>CADANGAN</span>"
                        if is_backup_lot
                        else ""
                    )
                    if ringkas:
                        # Di dalam kartu lorong: lokasi & sisi ambil sudah tertulis di judul lorong
                        st.markdown(
                            f"<div style='font-size:15px;font-weight:bold;'>"
                            f"🏷️ <code>{core.escape_html(lot_now)}</code>{pec_prio_tag}{campur_tag}{backup_tag}</div>",
                            unsafe_allow_html=True
                        )
                    else:
                        st.markdown(
                            f"<div style='font-size:17px;font-weight:bold;'>"
                            f"📍 RAK {core.escape_html(lokasi_lapangan(loc_str))}  |  🏷️ <code>{core.escape_html(lot_now)}</code>"
                            f"{pec_prio_tag}{campur_tag}{backup_tag}</div>",
                            unsafe_allow_html=True
                        )
                    stok_rak_txt = format_qty_label(max_p, max_d, satuan)
                    qc_txt = f"  |  🛡️ QC: <b>{core.escape_html(qc_pic)}</b>" if qc_pic else ""
                    st.markdown(
                        f"<span style='font-size:13px;'>{'' if ringkas else akses_badge + '  |  '}Stok Sistem: <b>{stok_rak_txt}</b>{qc_txt}</span>",
                        unsafe_allow_html=True
                    )
                    st.markdown(
                        core.badge_hari_produksi_html(lot_now, lot_item.get("warna_tgl")),
                        unsafe_allow_html=True
                    )
                with c_top2:
                    ikut_turun = st.checkbox(
                        "✅ Ambil",
                        value=def_chk,
                        key=key_chk_take
                    )

                if campur_detail_now:
                    st.caption(f"🔀 Komposisi Palet Campur: **{campur_detail_now}**")
                if qc_syarat:
                    st.caption(f"📋 Info QC: {qc_syarat}")
                if r.get('Catatan'):
                    st.caption(f"🔖 Catatan Rak: {r['Catatan']}")

                c_q1, c_q2, c_q3 = st.columns([1.3, 1.3, 1.2])
                with c_q1:
                    val_tp = st.number_input(
                        "Palet Utuh",
                        min_value=0,
                        max_value=eff_max_p,
                        value=def_tp if (ikut_turun and eff_max_p > 0) else 0,
                        step=1,
                        disabled=not ikut_turun or eff_max_p == 0,
                        key=key_tp
                    )
                with c_q2:
                    val_td = st.number_input(
                        f"Pecahan ({sat_title})",
                        min_value=0,
                        max_value=max_td_allowed,
                        value=def_td if (ikut_turun and max_td_allowed > 0) else 0,
                        step=1,
                        disabled=not ikut_turun or max_td_allowed == 0,
                        key=key_td
                    )
                with c_q3:
                    st.write("")
                    is_fisik_sesuai = st.checkbox(
                        "Sesuai sistem",
                        help="Lepas centang bila jumlah fisik lot ini tidak sama dengan sistem (tidak aktual).",
                        value=def_fisik_ok,
                        key=key_chk_fisik,
                        on_change=_cb_reset_fisik,
                        args=(key_fisik_u,),
                    )

                ambil_u_now = _ke_unit(val_tp, val_td, unit_per_palet) if ikut_turun else 0

                # ---- HOLD QC (barang ditahan QC saat muat: keluar dari rak, tidak ikut terkirim) ----
                ada_hold = st.checkbox("🛑 Hold QC dari lot ini", key=keys_hold["on"],
                                       help="Barang diserahkan ke QC (jatuh, peyok, kotor...). Tercatat keluar dengan tujuan HOLD QC.")
                hold_p = hold_d = 0
                hold_alasan = hold_ket = hold_qc = ""
                if ada_hold:
                    c_h1, c_h2 = st.columns(2)
                    with c_h1:
                        hold_p = st.number_input("Hold: palet utuh", min_value=0, max_value=max(int(eff_total_u // unit_per_palet) if unit_per_palet > 0 else eff_max_p, 0),
                                                 step=1, key=keys_hold["p"])
                    with c_h2:
                        hold_d = st.number_input(f"Hold: pecahan ({sat_title})", min_value=0,
                                                 max_value=max(unit_per_palet - 1, 0) if unit_per_palet > 1 else 999,
                                                 step=1, key=keys_hold["d"])
                    c_h3, c_h4 = st.columns(2)
                    with c_h3:
                        hold_alasan = st.selectbox("Alasan hold", ALASAN_HOLD_QC, key=keys_hold["alasan"])
                    with c_h4:
                        hold_qc = st.text_input("Diserahkan ke QC (nama)", key=keys_hold["qc"]).strip()
                    hold_ket = st.text_input("Keterangan hold (opsional)", key=keys_hold["ket"],
                                             placeholder="mis. 1 palet jatuh dari forklift").strip()
                    st.caption("Formulir kertas **Bukti Penyerahan Barang** tetap diisi. Kekurangan untuk customer dialihkan ke lot/lorong berikutnya.")
                    hold_u_now = _ke_unit(int(hold_p), int(hold_d), unit_per_palet)
                    if hold_u_now <= 0:
                        over_cap_errors.append(f"Rak **{lokasi_lapangan(loc_str)}** (Lot `{lot_now}`): isi jumlah yang di-hold, atau lepas centang Hold QC.")
                    if not hold_qc:
                        over_cap_errors.append(f"Rak **{lokasi_lapangan(loc_str)}** (Lot `{lot_now}`): isi nama QC penerima barang hold.")
                    if hold_alasan == "Lainnya" and not hold_ket:
                        over_cap_errors.append(f"Rak **{lokasi_lapangan(loc_str)}** (Lot `{lot_now}`): alasan hold \"Lainnya\" — isi keterangannya.")
                    if ambil_u_now + hold_u_now > eff_total_u:
                        over_cap_errors.append(
                            f"Rak **{lokasi_lapangan(loc_str)}** (Lot `{lot_now}`): ambil + hold melebihi stok lot "
                            f"({format_qty_label(*units_to_pd(eff_total_u, unit_per_palet), satuan)})."
                        )
                hold_u_now = _ke_unit(int(hold_p), int(hold_d), unit_per_palet) if ada_hold else 0

                harus_p, harus_d = units_to_pd(max(0, eff_total_u - ambil_u_now - hold_u_now), unit_per_palet)
                harus_txt = format_qty_label(harus_p, harus_d, satuan) or "0 (habis)"
                if ringkas:
                    st.caption(f"Sisa lot ini seharusnya: **{harus_txt}**")
                else:
                    st.markdown(
                        f"<div style='background:rgba(16,185,129,0.10);border-left:4px solid #10B981;padding:5px 9px;"
                        f"border-radius:6px;font-size:14px;margin:2px 0 6px 0;'>👀 Sisa Lot <code>{core.escape_html(lot_now)}</code> "
                        f"di Rak {core.escape_html(lokasi_lapangan(loc_str))} harus tinggal: <b>{harus_txt}</b> "
                        f"<span style='font-size:12px;opacity:0.8;'>— cek fisik lorong; jika beda, lepas centang Sesuai sistem (tidak aktual)</span></div>",
                        unsafe_allow_html=True
                    )

                if ikut_turun and unit_per_palet > 1:
                    tot_ambil_u = (int(val_tp) * unit_per_palet) + int(val_td)
                    if tot_ambil_u > eff_total_u:
                        over_cap_errors.append(
                            f"Rak **{loc_str}** (Lot `{lot_now}`): pengambilan **{val_tp} Palet + {val_td} {sat_title}** "
                            f"(= {tot_ambil_u} {sat_title}) melebihi stok fisik tersedia **{format_qty_label(eff_max_p, eff_max_d, satuan)}** "
                            f"(= {eff_total_u} {sat_title})."
                        )

                selisih_tipe = "Kekurangan"
                sel_p_val = 0
                sel_d_val = 0
                cat_selisih = ""

                if not is_fisik_sesuai:
                    st.markdown("---")
                    st.markdown(f"**⚖️ Tidak aktual — sisa AKTUAL Lot `{lot_now}` di Rak {lokasi_lapangan(loc_str)}** (setelah palet diambil):")
                    # Sisa yang ditampilkan = fisik lot - yang diambil (ikut berubah bila jumlah ambil diubah)
                    fisik_u_now = max(0, int(st.session_state.get(key_fisik_u, sys_total_u)))
                    sisa_p_tamp, sisa_d_tamp = units_to_pd(max(0, fisik_u_now - ambil_u_now), unit_per_palet)
                    max_sisa_d = (unit_per_palet - 1) if unit_per_palet > 1 else 999
                    sisa_d_tamp = min(sisa_d_tamp, max_sisa_d)
                    if st.session_state.get(key_sisa_p) != sisa_p_tamp:
                        st.session_state[key_sisa_p] = sisa_p_tamp
                    if st.session_state.get(key_sisa_d) != sisa_d_tamp:
                        st.session_state[key_sisa_d] = sisa_d_tamp
                    args_cb = (key_fisik_u, key_chk_take, key_tp, key_td, key_sisa_p, key_sisa_d, unit_per_palet)

                    c_ec1, c_ec2 = st.columns(2)
                    with c_ec1:
                        st.number_input(
                            "Sisa Palet Utuh Aktual", min_value=0, max_value=999, step=1,
                            key=key_sisa_p, on_change=_cb_sisa_aktual, args=args_cb,
                        )
                    with c_ec2:
                        st.number_input(
                            f"Sisa Pecahan Aktual ({sat_title})", min_value=0, max_value=max_sisa_d, step=1,
                            key=key_sisa_d, on_change=_cb_sisa_aktual, args=args_cb,
                        )

                    # Selisih dihitung OTOMATIS: fisik (ambil + sisa aktual) dibanding stok sistem
                    delta_fisik_u = fisik_u_now - sys_total_u
                    selisih_tipe = "Kekurangan" if delta_fisik_u < 0 else "Kelebihan"
                    sel_p_val, sel_d_val = units_to_pd(abs(delta_fisik_u), unit_per_palet)
                    fisik_p_txt = format_qty_label(*units_to_pd(fisik_u_now, unit_per_palet), satuan) or "0"
                    st.caption(
                        f"Fisik lot sebelum diambil = diambil + sisa aktual = **{fisik_p_txt}** "
                        f"(sistem: {stok_rak_txt})."
                    )

                    cat_selisih = st.text_input(
                        "📝 Keterangan Selisih Fisik (Opsional):",
                        value=def_fisik_note,
                        placeholder="Cth: Hitungan fisik di lorong selisih / kemasan rusak",
                        key=f"note_fisik_{jk_aktif}_{cust_aktif}_{row_uid}_{idx_row}"
                    )

                    if sel_p_val == 0 and sel_d_val == 0:
                        over_cap_errors.append(
                            f"Rak **{lokasi_lapangan(loc_str)}** (Lot `{lot_now}`): **Sesuai sistem** dilepas tetapi sisa aktual sama dengan sistem. "
                            f"Ubah **Sisa Aktual** sesuai fisik, atau centang lagi **Sesuai sistem**."
                        )
                    elif selisih_tipe == "Kekurangan":
                        short_check_u = (sel_p_val * unit_per_palet) + sel_d_val if unit_per_palet > 0 else sel_p_val
                        if short_check_u > sys_total_u:
                            over_cap_errors.append(
                                f"Rak **{loc_str}** (Lot `{lot_now}`): jumlah **Kekurangan** ({format_qty_label(sel_p_val, sel_d_val, satuan)}) "
                                f"melebihi stok sistem di rak (**{stok_rak_txt}**)."
                            )
                        else:
                            st.warning(
                                f"📉 **Tidak aktual — kurang {format_qty_label(sel_p_val, sel_d_val, satuan)}**: "
                                f"Pengambilan rak ini otomatis berkurang & dialihkan menambah pengambilan di rak berikutnya. "
                                f"Sisa selisih dikeluarkan dengan status **EC (Error Correction)**."
                            )
                    else:
                        st.info(
                            f"📈 **Tidak aktual — lebih {format_qty_label(sel_p_val, sel_d_val, satuan)}**: "
                            f"Stok fisik rak ini bertambah (**{format_qty_label(eff_max_p, eff_max_d, satuan)}**, status **EC - Surplus**) "
                            f"dan pengambilan di rak berikutnya otomatis berkurang sejumlah surplusnya."
                        )

                    if sel_p_val > 0 or sel_d_val > 0:
                        daftar_ec_adjust.append({
                            'Kolom': r['Kolom'],
                            'Baris': int(r['Baris']),
                            'Lokasi': loc_str,
                            'Part Number': pn_now,
                            'Nama Produk': nama_now,
                            'Lot Number': lot_now,
                            'Satuan': satuan,
                            'Approval_QC_Raw': app_raw,
                            'QC_PIC': qc_pic,
                            'Source_Mode': src_mode,
                            'EC_Jenis': selisih_tipe.upper(),
                            'EC_P': int(sel_p_val),
                            'EC_D': int(sel_d_val),
                            'Catatan_EC': cat_selisih.strip()
                        })

                draft_items_to_save[row_uid] = {
                    "checked": bool(ikut_turun),
                    "turun_p": int(val_tp),
                    "turun_d": int(val_td),
                    "auto_sig": (auto_p, auto_d),
                }
                lot_actual_state_to_save[row_uid] = {
                    "is_aktual": bool(is_fisik_sesuai),
                    "selisih_tipe": selisih_tipe,
                    "selisih_p": int(sel_p_val),
                    "selisih_d": int(sel_d_val),
                    "catatan": cat_selisih.strip()
                }

                if ada_hold and hold_u_now > 0:
                    daftar_eksekusi.append({
                        'Kolom': r['Kolom'],
                        'Baris': int(r['Baris']),
                        'Lokasi': loc_str,
                        'Part Number': pn_now,
                        'Nama Produk': nama_now,
                        'Lot Number': lot_now,
                        'Campur_Detail': campur_detail_now,
                        'Satuan': satuan,
                        'AksesPintu': akses_str,
                        'Approval_QC_Raw': app_raw,
                        'QC_PIC': qc_pic,
                        'QC_Syarat': qc_syarat,
                        'Source_Mode': src_mode,
                        'Plot_P': 0,
                        'Plot_D': 0,
                        'Turun_P': int(hold_p),
                        'Turun_D': int(hold_d),
                        'Stok_Aktual': bool(is_fisik_sesuai),
                        'Catatan_Aktual': "",
                        'Lot_Cadangan': bool(is_backup_lot),
                        'Hold': True,
                        'Hold_Alasan': hold_alasan,
                        'Hold_Ket': hold_ket,
                        'Hold_QC': hold_qc,
                    })

                info_kartu[f"{row_uid}#{idx_row}"] = {
                    "hold_u": int(hold_u_now),
                    "hold_p": int(hold_p) if ada_hold else 0,
                    "hold_d": int(hold_d) if ada_hold else 0,
                    "hold_alasan": hold_alasan,
                    "lot": lot_now,
                    "ambil_u": int(ambil_u_now),
                    "sisa_u": int(max(0, eff_total_u - ambil_u_now - hold_u_now)),
                    "fisik_ok": bool(is_fisik_sesuai),
                    "sys_u": int(sys_total_u),
                    "fisik_u": int(eff_total_u),
                    "satuan": satuan,
                }

                if ikut_turun and (val_tp > 0 or val_td > 0):
                    ec_note_str = (
                        f"EC {selisih_tipe}: {format_qty_label(sel_p_val, sel_d_val, satuan)}"
                        + (f" ({cat_selisih.strip()})" if cat_selisih.strip() else "")
                        if (not is_fisik_sesuai and (sel_p_val > 0 or sel_d_val > 0))
                        else ""
                    )
                    daftar_eksekusi.append({
                        'Kolom': r['Kolom'],
                        'Baris': int(r['Baris']),
                        'Lokasi': loc_str,
                        'Part Number': pn_now,
                        'Nama Produk': nama_now,
                        'Lot Number': lot_now,
                        'Campur_Detail': campur_detail_now,
                        'Satuan': satuan,
                        'AksesPintu': akses_str,
                        'Approval_QC_Raw': app_raw,
                        'QC_PIC': qc_pic,
                        'QC_Syarat': qc_syarat,
                        'Source_Mode': src_mode,
                        'Plot_P': auto_p,
                        'Plot_D': auto_d,
                        'Turun_P': int(val_tp),
                        'Turun_D': int(val_td),
                        'Stok_Aktual': bool(is_fisik_sesuai),
                        'Catatan_Aktual': ec_note_str,
                        'Lot_Cadangan': bool(is_backup_lot),
                    })
                    return int(val_tp), int(val_td)
                return 0, 0

        # Render 1 Kartu Besar per Item (Produk)
        for item_idx, pn_now in enumerate(pn_order, start=1):
            df_pn_rows = df_approved[df_approved["Part Number"] == pn_now]
            if df_pn_rows.empty:
                continue

            nama_item_hdr = core.clean_str(df_pn_rows["Nama Produk"].iloc[0]) or pn_now
            satuan_item = core.clean_str(df_pn_rows["Satuan"].iloc[0]) or "dus"
            unit_per_palet, isi_pal_pcs, pcs_per_unit = get_konversi_palet_item(pn_now, nama_item_hdr)

            cap_info = wl_aktif.get(pn_now)
            item_oke_sortir = [x for x in (cap_info.get("oke_sortir", []) if cap_info else []) if not _plot.is_skip_luar(x)]
            if cap_info:
                sisa_target_p = cap_info["rem_p"]
                sisa_target_d = cap_info["rem_d"]
                target_total_u = cap_info["rem_total_u"] if unit_per_palet > 0 else 0
                if cap_info["mode"] and unit_per_palet > 0:
                    # Jadwal pasti customer lain didahulukan: saran ambil hanya dari stok yang tersisa
                    pool_u = int(df_pn_rows["Pallet"].sum()) * unit_per_palet + int(df_pn_rows["Dus"].sum())
                    pasti_lain_u = kebutuhan_pasti_customer_lain(df_jadwal_ppic, jk_aktif, cust_aktif, pn_now, unit_per_palet)
                    bebas_u = max(0, pool_u - pasti_lain_u)
                    target_total_u = bebas_u if cap_info["mode"] == _plot.MODE_ALL else min(target_total_u, bebas_u)
                    sisa_target_p, sisa_target_d = units_to_pd(target_total_u, unit_per_palet)
            else:
                sisa_target_p = int(df_pn_rows["Pallet"].sum())
                sisa_target_d = int(df_pn_rows["Dus"].sum())
                target_total_u = (sisa_target_p * unit_per_palet) + sisa_target_d if unit_per_palet > 0 else 0

            mode_item = (cap_info or {}).get("mode", "")
            batas_u_item = max(target_total_u, cap_info["maks_u"]) if mode_item else target_total_u

            delta_units_map = {}
            for idx_scan, r_scan in df_pn_rows.iterrows():
                uid_scan = f"{r_scan['Lokasi']}_{pn_now}_{r_scan['Lot Number']}"
                prev_f_scan = saved_lot_actual_map.get(uid_scan) or {}
                k_f_ok = f"chk_fisik_{jk_aktif}_{cust_aktif}_{uid_scan}_{idx_scan}"
                k_f_fu = f"fisik_u_{jk_aktif}_{cust_aktif}_{uid_scan}_{idx_scan}"

                is_ok_sc = st.session_state.get(k_f_ok, bool(prev_f_scan.get("is_aktual", True)))
                delta_sc = 0
                if not is_ok_sc:
                    sys_u_sc = _ke_unit(safe_int(r_scan["Pallet"], 0), safe_int(r_scan["Dus"], 0), unit_per_palet)
                    fu_sc = st.session_state.get(k_f_fu)
                    if fu_sc is None:
                        fu_sc = _fisik_awal_dari_draft(prev_f_scan, sys_u_sc, unit_per_palet)
                    delta_sc += int(fu_sc) - sys_u_sc
                # Barang yang di-hold QC dari lot ini tidak ikut terkirim -> kekurangannya dialihkan ke lot/lorong berikutnya
                delta_sc -= unit_hold_dari_state(kunci_hold(jk_aktif, cust_aktif, uid_scan, idx_scan), unit_per_palet)
                if delta_sc:
                    delta_units_map[uid_scan] = delta_sc

            baseline_entries = alokasi_prioritas_pecahan_item(
                df_pn_rows=df_pn_rows,
                sisa_target_p=sisa_target_p,
                sisa_target_d=sisa_target_d,
                unit_per_palet=unit_per_palet,
                delta_units_map={}
            )
            baseline_primary_uids = {e["row_uid"] for e in baseline_entries if e["auto_chk"]}

            allocated_entries = alokasi_prioritas_pecahan_item(
                df_pn_rows=df_pn_rows,
                sisa_target_p=sisa_target_p,
                sisa_target_d=sisa_target_d,
                unit_per_palet=unit_per_palet,
                delta_units_map=delta_units_map
            )

            primary_lots = []
            backup_lots = []
            for lot_entry in allocated_entries:
                row_uid_r = lot_entry["row_uid"]
                prev_st_r = saved_items_map.get(row_uid_r)
                k_chk_r = f"chk_take_{jk_aktif}_{cust_aktif}_{row_uid_r}_{lot_entry['idx']}"
                k_fis_r = f"chk_fisik_{jk_aktif}_{cust_aktif}_{row_uid_r}_{lot_entry['idx']}"
                is_fis_r_ok = st.session_state.get(
                    k_fis_r,
                    bool((saved_lot_actual_map.get(row_uid_r) or {}).get("is_aktual", True))
                )
                show_in_primary = (
                    lot_entry["auto_chk"]
                    or (row_uid_r in baseline_primary_uids)
                    or bool(st.session_state.get(k_chk_r, False))
                    or bool(prev_st_r and prev_st_r.get("checked"))
                    or (not is_fis_r_ok)
                )
                if show_in_primary:
                    primary_lots.append(lot_entry)
                else:
                    backup_lots.append(lot_entry)

            with st.container(border=True):
                header_placeholder = st.empty()
                if mode_item and pasti_lain_u > 0:
                    st.caption("Disisakan " + format_qty_label(*units_to_pd(pasti_lain_u, unit_per_palet), satuan_item)
                               + " untuk jadwal pasti customer lain.")

                if item_oke_sortir:
                    sortir_item_lbl = ", ".join(x["label"] for x in item_oke_sortir)
                    st.markdown(
                        f"<div style='background:rgba(2,132,199,0.12);border-left:4px solid #0284C7;"
                        f"padding:5px 9px;border-radius:6px;font-size:13px;margin-bottom:6px;'>"
                        f"📦 <b>Tambahan dari Luar Rak:</b> {core.escape_html(sortir_item_lbl)} "
                        f"<i>(Target tarikan rak di bawah sudah dikurangi jumlah ini)</i>"
                        f"</div>",
                        unsafe_allow_html=True,
                    )

                tot_sel_p_item = 0
                tot_sel_d_item = 0

                # Hari produksi: warna per tanggal (tertua = warna pertama) + ringkasan jumlah rak per tanggal
                peta_warna_tgl = core.peta_warna_hari_produksi(df_pn_rows["Lot Number"].tolist())
                for l_x in primary_lots + backup_lots:
                    l_x["warna_tgl"] = peta_warna_tgl.get(core.info_hari_produksi(l_x["row"]["Lot Number"])["tanggal"])
                hitung_tgl = {}
                for l_x in primary_lots:
                    tg = core.info_hari_produksi(l_x["row"]["Lot Number"])["tanggal"]
                    hitung_tgl[tg] = hitung_tgl.get(tg, 0) + 1
                if hitung_tgl:
                    chip_tgl = []
                    for tg in sorted([t for t in hitung_tgl if t]) + ([None] if None in hitung_tgl else []):
                        w_tg = peta_warna_tgl.get(tg, "#64748B")
                        nm_tg = f"{tg.day} {core.utils._BULAN_ID[tg.month - 1]} {tg.year}" if tg else "Tanggal tidak terbaca"
                        chip_tgl.append(
                            f"<span style='background:{w_tg};color:white;padding:2px 8px;border-radius:10px;font-size:12px;'>"
                            f"📅 {nm_tg} ({hitung_tgl[tg]} rak)</span>"
                        )
                    st.markdown(
                        f"<div style='font-size:13px;margin-bottom:6px;'>Hari produksi yang dimuat "
                        f"(<b>{len(hitung_tgl)}</b> tanggal = perkiraan jumlah COA): {' '.join(chip_tgl)}</div>",
                        unsafe_allow_html=True,
                    )

                # ---- 1 kartu = 1 lorong (urut kunjungan forklift), lot-lot di lorong itu jadi baris di dalamnya ----
                lorong_urut = []
                for l_prim in primary_lots:
                    loc_lp = l_prim["row"]["Lokasi"]
                    if not lorong_urut or lorong_urut[-1][0] != loc_lp:
                        ada_lr = [x for x in lorong_urut if x[0] == loc_lp]
                        if ada_lr:
                            ada_lr[0][1].append(l_prim)
                            continue
                        lorong_urut.append((loc_lp, [l_prim]))
                    else:
                        lorong_urut[-1][1].append(l_prim)

                for no_lr, (loc_lr, lots_lr) in enumerate(lorong_urut, start=1):
                    with st.container(border=True):
                        hdr_lr = st.empty()
                        ins_lr = st.empty()
                        n_eks, n_ec, n_err, belum_hitung = len(daftar_eksekusi), len(daftar_ec_adjust), len(over_cap_errors), False
                        ambil_p_lr, ambil_d_lr = 0, 0
                        for l_prim in lots_lr:
                            sp, sd = render_lot_pick_card(l_prim, unit_per_palet=unit_per_palet, is_backup_lot=False, ringkas=True)
                            tot_sel_p_item += sp
                            tot_sel_d_item += sd
                            ambil_p_lr += sp
                            ambil_d_lr += sd

                        info_lr = [info_kartu.get(f'{x["row_uid"]}#{x["idx"]}') or {} for x in lots_lr]
                        ambil_u_lr = sum(safe_int(x.get("ambil_u"), 0) for x in info_lr)
                        sisa_u_lr = sum(safe_int(x.get("sisa_u"), 0) for x in info_lr)
                        tidak_aktual_lr = any(not x.get("fisik_ok", True) for x in info_lr)
                        hold_lr = [
                            {"lot": x.get("lot"), "p": safe_int(x.get("hold_p"), 0), "d": safe_int(x.get("hold_d"), 0),
                             "alasan": x.get("hold_alasan", "")}
                            for x in info_lr if safe_int(x.get("hold_u"), 0) > 0
                        ]
                        sisa_p_lr, sisa_d_lr = units_to_pd(sisa_u_lr, unit_per_palet) if unit_per_palet > 0 else (sisa_u_lr, 0)
                        sisa_txt_lr = format_qty_label(sisa_p_lr, sisa_d_lr, satuan_item) or "0"
                        ambil_txt_lr = format_qty_label(ambil_p_lr, ambil_d_lr, satuan_item) or "0"
                        lok_lap = lokasi_lapangan(loc_lr)
                        rows_ambil_lr = [x["row"] for x, inf in zip(lots_lr, info_lr) if safe_int(inf.get("ambil_u"), 0) > 0] \
                            or [x["row"] for x in lots_lr]
                        ins_b = instruksi_bongkar_lorong(rows_ambil_lr)

                        # Palet produk yang sama di lorong ini tetapi bukan lot yang ditampilkan (belum approve / dipesan lain)
                        palet_tampil_lr = set()
                        for _, r_pt in df_pn_rows[df_pn_rows["Lokasi"] == loc_lr].iterrows():
                            palet_tampil_lr |= {safe_int(x, 0) for x in (r_pt.get("Pallets_List") or [])}
                        isi_lr_all = lots_lr[0]["row"].get("Isi_Lorong") or []
                        lain_lr = sum(
                            1 for x in isi_lr_all
                            if core.clean_str(x[1]).upper() == pn_now and safe_int(x[0], 0) not in palet_tampil_lr
                        )

                        hold_u_lr = sum(safe_int(x.get("hold_u"), 0) for x in info_lr)
                        sisa_log = "tidak diambil"
                        if ambil_u_lr <= 0:
                            status_lr, warna_lr = "tidak diambil", "#64748B"
                        elif sisa_u_lr <= 0 and lain_lr > 0:
                            status_lr, warna_lr = f"sisa {lain_lr} palet lot lain", "#F59E0B"
                            sisa_log = status_lr
                            st.caption(
                                f"✅ Lot yang diambil habis. Di {lok_lap} masih ada **{lain_lr} palet** produk ini dari lot lain "
                                "(belum approve QC / dipesan forklift lain) — jangan ikut dimuat."
                            )
                        elif sisa_u_lr <= 0:
                            status_lr, warna_lr = "habis", "#10B981"
                            # Kosong = semua palet di lorong ini terambil -> langsung ditawarkan ke Inbound
                            uid_lr = {(core.clean_str(x["row"]["Part Number"]).upper(), x["row"]["Lot Number"]) for x in lots_lr}
                            barang_lain = any((core.clean_str(x[1]).upper(), core.clean_str(x[3]) or "-") not in uid_lr for x in isi_lr_all) \
                                or any(core.clean_str(x["row"].get("Dipesan_Lain")) for x in lots_lr)
                            sisa_log = "habis" if barang_lain else "kosong"
                            milik_lr = sorted({core.clean_str(x["row"].get("Dipesan_Lain")) for x in lots_lr} - {""})
                            if milik_lr:
                                status_lr, warna_lr = f"sisa untuk {', '.join(milik_lr)}", "#F59E0B"
                                sisa_log = "sisa untuk customer lain"
                                st.caption(f"⚠️ Di {lok_lap} masih ada barang untuk **{', '.join(milik_lr)}**, jangan ikut dimuat.")
                            else: st.caption(
                                f"Pastikan lorong {lok_lap} benar-benar kosong: setelah konfirmasi bisa diisi Inbound." if sisa_log == "kosong"
                                else f"Lorong {lok_lap} habis untuk produk ini, barang lain masih ada."
                            )
                        else:
                            status_lr, warna_lr = f"sisa {sisa_txt_lr}", "#F59E0B"
                            sisa_log = status_lr
                            if tidak_aktual_lr:
                                st.caption(f"⚖️ Sisa {lok_lap} memakai hitungan aktual operator: **{sisa_txt_lr}**.")
                            else:
                                k_konf = f"konf_sisa_{jk_aktif}_{cust_aktif}_{pn_now}_{loc_lr}_{sisa_u_lr}"
                                ok_sisa = st.checkbox(
                                    f"Sisa di {lok_lap} sudah dihitung: {sisa_txt_lr} — sesuai",
                                    value=False, key=k_konf,
                                    help="Wajib untuk lorong yang diambil sebagian. Bila hitungan beda, "
                                         "lepas centang Sesuai sistem pada lot terkait lalu isi sisa aktual.",
                                )
                                belum_hitung = not ok_sisa

                        hdr_lr.markdown(
                            f"<div style='display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;'>"
                            f"<span style='font-size:18px;font-weight:bold;'>{no_lr} · Rak {core.escape_html(lok_lap)}</span>"
                            f"<span style='background:{warna_lr};color:white;padding:2px 9px;border-radius:10px;font-size:12px;font-weight:bold;'>"
                            f"ambil {core.escape_html(ambil_txt_lr)} · {core.escape_html(status_lr)}</span></div>",
                            unsafe_allow_html=True,
                        )
                        warna_ins = "#B45309" if ins_b["n"] > 0 else "#047857"
                        ins_lr.markdown(
                            f"<div style='font-size:14px;color:{warna_ins};font-weight:600;margin:2px 0 4px 0;'>"
                            f"{'⚠️ ' if ins_b['n'] > 0 else ''}{core.escape_html(ins_b['teks'])}</div>",
                            unsafe_allow_html=True,
                        )
                        salah_lr = over_cap_errors[n_err:]
                        if cap_info and unit_per_palet > 0 and ambil_u_lr > batas_u_item:
                            salah_lr.append(f"Melebihi sisa permintaan customer ({format_qty_label(*units_to_pd(batas_u_item, unit_per_palet), satuan_item) or '0'}).")
                        if ambil_u_lr <= 0 and hold_u_lr > 0:
                            sisa_log = f"sisa {sisa_txt_lr}"
                        tombol_konfir_rak(loc_lr, pn_now, daftar_eksekusi[n_eks:], daftar_ec_adjust[n_ec:], salah_lr,
                                          {"sisa": sisa_log, "bongkar": int(ins_b["n"])}, tahan=belum_hitung)

                if backup_lots:
                    bak_sum_p = sum(int(x["row"]["Pallet"]) for x in backup_lots)
                    bak_sum_d = sum(int(x["row"]["Dus"]) for x in backup_lots)
                    bak_qty_txt = format_qty_label(bak_sum_p, bak_sum_d, satuan_item)
                    with st.expander(
                        f"🚚 Truk masih longgar? Tambah dari lot berikutnya ({bak_qty_txt})" if mode_item
                        else f"🔄 Pakai Lot Cadangan QC (+{len(backup_lots)} Lot Backup: {bak_qty_txt})",
                        expanded=False
                    ):
                        st.caption("Ambil berurutan dari atas." if mode_item else
                                   "Gunakan lot cadangan ini hanya jika lot utama di atas mengalami selisih fisik atau terhalang.")
                        for l_bak in backup_lots:
                            n_eks, n_ec, n_err = len(daftar_eksekusi), len(daftar_ec_adjust), len(over_cap_errors)
                            sp_b, sd_b = render_lot_pick_card(l_bak, unit_per_palet=unit_per_palet, is_backup_lot=True)
                            tot_sel_p_item += sp_b
                            tot_sel_d_item += sd_b
                            inf_b = info_kartu.get(f'{l_bak["row_uid"]}#{l_bak["idx"]}') or {}
                            sisa_ub = safe_int(inf_b.get("sisa_u"), 0)
                            salah_b = over_cap_errors[n_err:]
                            if cap_info and unit_per_palet > 0 and safe_int(inf_b.get("ambil_u"), 0) > batas_u_item:
                                salah_b.append(f"Melebihi sisa permintaan customer ({format_qty_label(*units_to_pd(batas_u_item, unit_per_palet), satuan_item) or '0'}).")
                            isi_b = l_bak["row"].get("Isi_Lorong") or []
                            sendiri = all((core.clean_str(x[1]).upper(), core.clean_str(x[3]) or "-")
                                          == (pn_now, l_bak["row"]["Lot Number"]) for x in isi_b) and not core.clean_str(l_bak["row"].get("Dipesan_Lain"))
                            tombol_konfir_rak(
                                l_bak["row"]["Lokasi"], pn_now, daftar_eksekusi[n_eks:], daftar_ec_adjust[n_ec:], salah_b,
                                {"sisa": ("kosong" if sendiri else "habis") if sisa_ub <= 0 else
                                 f"sisa {format_qty_label(*(units_to_pd(sisa_ub, unit_per_palet) if unit_per_palet > 0 else (sisa_ub, 0)), satuan_item)}",
                                 "bongkar": 0})

                target_lbl = format_qty_label(sisa_target_p, sisa_target_d, satuan_item)
                sel_lbl = format_qty_label(tot_sel_p_item, tot_sel_d_item, satuan_item)
                sat_title = satuan_item.title()

                if unit_per_palet > 0:
                    sel_total_u = (tot_sel_p_item * unit_per_palet) + tot_sel_d_item
                    konv_badge_txt = (
                        f"  |  Master: <b>1 Palet = {unit_per_palet} {sat_title}</b> "
                        f"({isi_pal_pcs:,}/{pcs_per_unit:,} pcs)"
                    )
                    target_sub_txt = f"Sisa Target Tarik Rak: <b>{target_lbl}</b> (= {target_total_u:,} {sat_title}){konv_badge_txt}"

                    if mode_item:
                        maks_teks = ("semua lot approved" if batas_u_item >= _plot.TANPA_BATAS // 2
                                     else format_qty_label(*units_to_pd(batas_u_item, unit_per_palet), satuan_item))
                        target_sub_txt = (f"🚚 <b>{_plot.LABEL_MODE[mode_item]}</b> · perkiraan ± <b>{target_lbl}</b> · "
                                          f"maksimal <b>{maks_teks}</b>{konv_badge_txt}")
                        lewat = sel_total_u > batas_u_item
                        prog_bg, prog_fg = ("#DC2626" if lewat else "#0284C7"), "white"
                        prog_txt = sel_lbl + (" (MELEBIHI BATAS!)" if lewat else "")
                    elif sel_total_u > target_total_u:
                        prog_bg = "#DC2626"
                        prog_fg = "white"
                        prog_txt = f"{sel_lbl} ({sel_total_u:,}/{target_total_u:,} {sat_title} — MELEBIHI TARGET!)"
                    elif sel_total_u == target_total_u and target_total_u > 0:
                        prog_bg = "#10B981"
                        prog_fg = "white"
                        prog_txt = f"{sel_lbl} ({sel_total_u:,}/{target_total_u:,} {sat_title} — PAS ✅)"
                    else:
                        prog_bg = "#F59E0B"
                        prog_fg = "black"
                        prog_txt = f"{sel_lbl} ({sel_total_u:,}/{target_total_u:,} {sat_title} — KURANG)"

                    if mode_item and sel_total_u > batas_u_item:
                        over_cap_errors.append(
                            f"**{nama_item_hdr}** (`{pn_now}`): dipilih **{sel_lbl}**, batas sisa space **{maks_teks}** (2x jadwal)."
                        )
                    elif cap_info and not mode_item and sel_total_u > target_total_u:
                        over_cap_errors.append(
                            f"**{nama_item_hdr}** (`{pn_now}`): dipilih **{sel_lbl}** (= **{sel_total_u:,} {sat_title}**), "
                            f"melebihi sisa target customer **{target_lbl}** (= **{target_total_u:,} {sat_title}**, 1 Palet = {unit_per_palet} {sat_title})."
                        )
                else:
                    target_sub_txt = f"Sisa Target Tarik Rak: <b>{target_lbl}</b>"
                    if tot_sel_p_item > sisa_target_p or tot_sel_d_item > sisa_target_d:
                        prog_bg = "#DC2626"
                        prog_fg = "white"
                        prog_txt = f"{sel_lbl} (MELEBIHI TARGET!)"
                    elif tot_sel_p_item == sisa_target_p and tot_sel_d_item == sisa_target_d and (sisa_target_p > 0 or sisa_target_d > 0):
                        prog_bg = "#10B981"
                        prog_fg = "white"
                        prog_txt = f"{sel_lbl} (PAS ✅)"
                    else:
                        prog_bg = "#F59E0B"
                        prog_fg = "black"
                        prog_txt = f"{sel_lbl} (KURANG)"

                    if cap_info and (tot_sel_p_item > sisa_target_p or tot_sel_d_item > sisa_target_d):
                        over_cap_errors.append(
                            f"**{nama_item_hdr}** (`{pn_now}`): dipilih **{sel_lbl}**, "
                            f"maksimal sisa permintaan customer **{target_lbl}**."
                        )

                header_placeholder.markdown(
                    f"<div style='display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:6px;'>"
                    f"<div><span style='font-size:18px;font-weight:bold;'>📦 {item_idx}. {core.escape_html(nama_item_hdr)}</span> "
                    f"<code>{core.escape_html(pn_now)}</code><br>"
                    f"<span style='font-size:13px;opacity:0.88;'>{target_sub_txt}</span></div>"
                    f"<span style='background:{prog_bg};color:{prog_fg};padding:4px 10px;border-radius:6px;font-size:13px;font-weight:bold;'>"
                    f"{prog_txt}</span>"
                    f"</div>",
                    unsafe_allow_html=True
                )

        # Langkah 5: kekurangan stok rak -> ambil dari produksi fresh
        render_sisipan_produksi()

        # Simpan draft otomatis
        draft_sig = f"v4_ec_auto_both|{jk_aktif}|{cust_aktif}|{draft_items_to_save}|{lot_actual_state_to_save}"
        if st.session_state.get("_last_out_draft_sig") != draft_sig:
            core.simpan_draft_outbound(PREFIX_APP, st.session_state.operator, {
                "conv_schema": "v4_ec_auto_both",
                "jadwal_kirim": jk_aktif,
                "target_penerima": cust_aktif,
                "items_state": draft_items_to_save,
                "lot_actual_state": lot_actual_state_to_save
            })
            st.session_state["_last_out_draft_sig"] = draft_sig

        # Simpan reservasi pilihan picking saat ini (hanya bila berubah / perlu diperpanjang)
        sig_resv = tuple(sorted(
            (x["Lokasi"], x["Part Number"], x["Lot Number"], int(x["Turun_P"]), int(x["Turun_D"]))
            for x in daftar_eksekusi
        ))
        key_resv = f"{jk_aktif}||{cust_aktif}"
        resv_map = st.session_state.setdefault("_resv_sig_map", {})
        prev_resv = resv_map.get(key_resv)
        now_ts = datetime.now(timezone.utc).timestamp()
        if (not prev_resv or prev_resv[0] != sig_resv
                or (now_ts - prev_resv[1]) > SEGARKAN_RESERVASI_MENIT * 60):
            simpan_reservasi_picking(jk_aktif, cust_aktif, st.session_state.operator, daftar_eksekusi)
            resv_map[key_resv] = (sig_resv, now_ts)

    # ---- Rekap & penutupan muatan (selalu tampil selama ada yang sudah dikonfirmasi) ----
    ada_muatan = bool(rekap_kini["lorong"] or rekap_kini["oke_sortir_items"])
    if ada_muatan or st.session_state.get("ltout2_undo_payload"):
        st.markdown("#### 📋 Rekap pengambilan untuk customer" if rekap_kini["terbuka"] or not ada_muatan else "#### 📋 Riwayat muat")
        render_undo()
    if ada_muatan:
        with st.container(border=True):
            render_tabel_rekap(rekap_kini)
        render_batal_muat(rekap_kini)
    if rekap_kini["terbuka"]:
        sisa_kini = sisa_jadwal_customer(df_j_detail, cek_ref_luar_rak_tercatat([x["Ref"] for x in oke_sortir_customer]))
        flex_kini = [core.clean_str(r_f.get("Nama Produk")) for _, r_f in df_j_detail.iterrows()
                     if _plot.baca_mode(r_f.get("Catatan", "")) and core.clean_str(r_f.get("Status")).upper() != "COMPLETED"]
        if sisa_kini:
            st.warning("Belum dimuat: " + "; ".join(f"**{a}** {b}" for a, b in sisa_kini) + ". Jadwal tetap terbuka.")
        # Sisa space / all stok yang belum dimuat sama sekali: diingatkan dulu, supaya tidak tertutup karena lupa
        pn_termuat = {core.clean_str(x.get("Part Number")).upper() for x in rekap_kini["items"] + rekap_kini["oke_sortir_items"]
                      if not x.get("Hold")}
        flex_nol = [core.clean_str(r_f.get("Nama Produk")) for _, r_f in df_j_detail.iterrows()
                    if core.clean_str(r_f.get("Nama Produk")) in flex_kini and core.clean_str(r_f.get("Part Number")).upper() not in pn_termuat]
        flex_kini = [x for x in flex_kini if x not in flex_nol]
        if flex_nol:
            st.warning("Belum dimuat sama sekali (sisa space / all stok): **" + ", ".join(flex_nol)
                       + "**. Bila truk masih muat, konfirmasi dulu raknya. Selesai Muat akan menutupnya tanpa muatan.")
        if flex_kini:
            st.caption("🚚 Sisa space / all stok ditutup sesuai muatan: " + ", ".join(flex_kini))
        if st.button("🏁 SELESAI MUAT", type="secondary" if sisa_kini or flex_nol else "primary", width="stretch", key="btn_selesai_muat"):
            tampung, op_s = {}, st.session_state.operator
            with st.spinner("Menutup muatan..."):
                proses_selesai_muat(tampung, rekap_kini, sisa_kini, op_s)
            if tampung.get("error"):
                st.error(f"❌ {tampung['error']}")
            else:
                tutup_jadwal_fleksibel(jk_aktif, cust_aktif, op_s)
                tutup_jadwal_bila_lengkap(jk_aktif, cust_aktif)
                lepas_reservasi_picking(jk_aktif, cust_aktif)
                core.hapus_draft_outbound(PREFIX_APP, op_s)
                st.session_state.out_last_summary = tampung["ringkasan"]
                st.session_state.ltout2_undo_payload = None
                st.session_state["_undo_tumpuk"] = []
                pindah_slide(3)
                st.rerun()

# ==========================================================
# SLIDE 3: SELESAI & LAPOR SISA BUFFER / BATAL MUAT
# ==========================================================
elif st.session_state.slide == 3:
    last_sum = st.session_state.get("out_last_summary") or {}
    st.success(f"✅ **Muatan {last_sum.get('target_penerima', '-')} ditutup.** Laporan sudah dikirim ke Telegram.")
    if last_sum:
        with st.container(border=True):
            st.markdown("**📋 Laporan untuk grup WA** — salin, tempel di grup, sertakan foto List Stok.")
            st.code(susun_laporan_wa(last_sum), language=None)
        if last_sum.get("belum"):
            st.warning("Jadwal tetap terbuka untuk sisa: " + "; ".join(f"**{a}** {b}" for a, b in last_sum["belum"]))
    if st.button("🏠 KEMBALI KE DAFTAR JADWAL PENGIRIMAN", width="stretch", type="primary"):
        st.session_state.out_last_summary = None
        pindah_slide(1)
        st.rerun()
