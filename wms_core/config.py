# wms_core/config.py
from datetime import timedelta, timezone
import streamlit as st

# ==========================================================
# 1. ZONA WAKTU & MASTER DATA
# ==========================================================
TZ_WIB = timezone(timedelta(hours=7))
MASTER_PRODUK_CSV = "Master_Produk.csv"

# ==========================================================
# 2. KONSTANTA DATABASE (BACKWARD COMPATIBLE)
# ==========================================================
# Konstanta legacy (untuk modul yang masih merujuk NAMA_DATABASE)
NAMA_DATABASE = "uji_coba_rak"

# Konstanta tabel Supabase
TBL_STOK_RAK = "uji_coba_rak"
TBL_LOG_MUTASI = "log_mutasi_rak"

# ==========================================================
# 3. KONFIGURASI GEOMETRI & KAPASITAS RACKING (A - G & S)
# ==========================================================
KOLOM_RACKING_AG = ["A", "B", "C", "D", "E", "F", "G"]
KOLOM_ALL = ["A", "B", "C", "D", "E", "F", "G", "S"]
BARIS_MIN = 1
BARIS_MAX = 28
BATAS_AREA_1 = 16  # Baris 1-16 (Area 1), Baris 17-28 (Area 2)

KAPASITAS_IDEAL_TOTAL = 6548

# Kapasitas maksimal slot per lorong
KAPASITAS_BOX_AREA_1 = 32      # Suffix D / G, Baris 1-16
KAPASITAS_BOX_AREA_2 = 46      # Suffix D / G, Baris 17-28
KAPASITAS_NON_BOX_AREA_1 = 31  # Suffix C / lainnya, Baris 1-16
KAPASITAS_NON_BOX_AREA_2 = 44  # Suffix C / lainnya, Baris 17-28
KAPASITAS_STAGING = 999        # Kolom S

# ==========================================================
# 4. DAFTAR OPERATOR DEFAULT
# ==========================================================
OPERATOR_OUTBOUND_DEFAULT = ["Maheswara", "Amir", "Bakir", "Danny", "Joko", "Abdul"]
OPERATOR_QC_DEFAULT = ["Admin QC"]

# ==========================================================
# 5. HELPER CREDENTIALS / SECRETS
# ==========================================================
def get_qc_password(default: str = "rqc2026") -> str:
    try:
        if "qc" in st.secrets and "password" in st.secrets["qc"]:
            return str(st.secrets["qc"]["password"]).strip()
    except Exception:
        pass
    return default


def get_plot_password(default: str = "Admin123") -> str:
    try:
        if "plotting" in st.secrets and "password" in st.secrets["plotting"]:
            return str(st.secrets["plotting"]["password"]).strip()
    except Exception:
        pass
    return default
