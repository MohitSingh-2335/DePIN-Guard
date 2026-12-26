"""Central configuration and schema constants for offline ML experiments."""

import os

EXPERIMENTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.abspath(os.path.join(EXPERIMENTS_DIR, "..", ".."))

# Fixed seeds improve reproducibility within one software/hardware stack,
# though they do not guarantee bit-exact results across every GPU/CPU/library build.
RANDOM_SEED = 42
SPLIT_SEED = 42

SENSOR_CSV_PATH = os.path.join(ROOT_DIR, "data", "sensor_data.csv")
PLC_CSV_PATH = os.path.join(ROOT_DIR, "data", "plc_industrial_control_dataset.csv")
SKAB_DIR = os.path.join(ROOT_DIR, "data_external", "skab_v0.9")
MANIFEST_DIR = os.path.join(EXPERIMENTS_DIR, "manifests")

# Canonical 10-channel schema for data/sensor_data.csv (sorted alphabetically)
SENSOR_FEATURES = (
    "Current_1",
    "Current_2",
    "Current_3",
    "Energy_Consumption",
    "Humidity",
    "Phase_1_Voltage",
    "Phase_2_Voltage",
    "Phase_3_Voltage",
    "Temperature",
    "Vibration",
)

SENSOR_UNITS = {
    "Current_1": "A",
    "Current_2": "A",
    "Current_3": "A",
    "Energy_Consumption": "kWh",
    "Humidity": "%",
    "Phase_1_Voltage": "V",
    "Phase_2_Voltage": "V",
    "Phase_3_Voltage": "V",
    "Temperature": "C",
    "Vibration": "mm/s",
}

SENSOR_CONTEXT_COLS = ("machine_state", "shift")
SENSOR_LABEL_META_COLS = ("is_anomaly", "fault_type", "safe_min", "safe_max")
SENSOR_EXPECTED_INTERVAL_SECONDS = 30.0

# Official SKAB v0.9.0 pinned provenance and schema
SKAB_REPO_URL = "https://github.com/waico/SKAB"
SKAB_TAG = "v0.9.0"
SKAB_COMMIT = "80bac4a00d9cd2a277a6fda8f6a6d5936b892bd2"
SKAB_DOI = "10.34740/KAGGLE/DSV/1693952"

SKAB_FEATURES = (
    "Accelerometer1RMS",
    "Accelerometer2RMS",
    "Current",
    "Pressure",
    "Temperature",
    "Thermocouple",
    "Voltage",
    "Volume Flow RateRMS",
)

SKAB_UNITS = {
    "Accelerometer1RMS": "g",
    "Accelerometer2RMS": "g",
    "Current": "A",
    "Pressure": "bar",
    "Temperature": "C",
    "Thermocouple": "C",
    "Voltage": "V",
    "Volume Flow RateRMS": "L/min",
}

SKAB_LABEL_COLS = ("anomaly", "changepoint")
SKAB_EXPECTED_INTERVAL_SECONDS = 1.0
# SKAB raw CSVs contain ~5-7% observed 2.0s intervals (cause not stated upstream).
# Manifests report BOTH strict 1.0s counts and <=2.0s gap-tolerant counts.
SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS = 2.0

# Candidate causal window lengths and shared warm-up for apples-to-apples scoring
CANDIDATE_WINDOW_LENGTHS = (10, 20, 30, 60)
COMMON_WARMUP = max(CANDIDATE_WINDOW_LENGTHS)

# Chronological 3-way split ratios for sensor_data.csv (final 20% is diagnostic holdout)
SENSOR_SPLIT_RATIOS = (0.60, 0.20, 0.20)
