import json
import os
import joblib
import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from sklearn.metrics import accuracy_score, confusion_matrix, precision_recall_fscore_support

from gnn_model import DeviceGCN, build_factory_adjacency_matrix

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DATA_SENSORS = os.path.join(ROOT_DIR, "data", "sensor_data.csv")
DATA_PLC = os.path.join(ROOT_DIR, "data", "plc_industrial_control_dataset (1).csv")

MODEL_PATH = os.path.join(os.path.dirname(__file__), "lstm_autoencoder.pth")
GNN_MODEL_PATH = os.path.join(os.path.dirname(__file__), "gnn_model.pth")
SCALER_JSON = os.path.join(os.path.dirname(__file__), "scaler_params.json")
SCALER_PATH = os.path.join(os.path.dirname(__file__), "scaler.save")
THRESHOLD_PATH = os.path.join(os.path.dirname(__file__), "threshold.txt")

SEQ_LENGTH = 30
FEATURES = 6
NUM_DEVICES = 33
FEATURE_COLS = ["temperature", "vibration", "power_usage", "current_avg", "voltage_avg", "pressure"]


class LSTMAutoencoder(nn.Module):
    def __init__(self, input_dim: int = 6, hidden_dim: int = 64):
        super().__init__()
        self.encoder = nn.LSTM(input_dim, hidden_dim, batch_first=True)
        self.decoder = nn.LSTM(hidden_dim, input_dim, batch_first=True)

    def forward(self, x):
        encoded, _ = self.encoder(x)
        decoded, _ = self.decoder(encoded)
        return decoded


def load_fused_dataset() -> pd.DataFrame:
    df_sensors = pd.read_csv(DATA_SENSORS)
    pivoted = df_sensors.pivot_table(index="timestamp", columns="sensor", values="value").reset_index()

    if "is_anomaly" in df_sensors.columns:
        anom = df_sensors.groupby("timestamp")["is_anomaly"].max().reset_index()
        pivoted["is_anomaly"] = anom["is_anomaly"]
    else:
        pivoted["is_anomaly"] = 0

    df_plc = pd.read_csv(DATA_PLC, nrows=len(pivoted))

    current_cols = [c for c in ["Current_1", "Current_2", "Current_3"] if c in pivoted.columns]
    current_avg = pivoted[current_cols].mean(axis=1).round(3) if current_cols else pd.Series(0.12, index=pivoted.index)

    voltage_cols = [c for c in ["Phase_1_Voltage", "Phase_2_Voltage", "Phase_3_Voltage"] if c in pivoted.columns]
    voltage_avg = pivoted[voltage_cols].mean(axis=1).round(2) if voltage_cols else pd.Series(217.5, index=pivoted.index)

    emergency_stop = df_plc["emergency_stop"].astype(bool) if "emergency_stop" in df_plc.columns else pd.Series(False, index=pivoted.index)
    combined_anomaly = (pivoted["is_anomaly"] == 1) | emergency_stop

    return pd.DataFrame({
        "temperature": pivoted["Temperature"].round(2),
        "vibration": pivoted["Vibration"].round(2),
        "power_usage": pivoted["Energy_Consumption"].round(2),
        "current_avg": current_avg,
        "voltage_avg": voltage_avg,
        "pressure": df_plc["hydraulic_pressure"].round(2),
        "is_anomaly": combined_anomaly.astype(int),
    })


def scale_matrix(values: np.ndarray) -> np.ndarray:
    if os.path.exists(SCALER_JSON):
        with open(SCALER_JSON, "r", encoding="utf-8") as f:
            sp = json.load(f)
        scale = np.array(sp["scale"], dtype=np.float32)
        min_v = np.array(sp["min"], dtype=np.float32)
        return (values.astype(np.float32) * scale) + min_v
    scaler = joblib.load(SCALER_PATH)
    return scaler.transform(values)


def validate():
    print("=" * 60)
    print("DEPIN-GUARD 6-CHANNEL MODEL VALIDATION")
    print("=" * 60)

    fused_df = load_fused_dataset()
    with open(THRESHOLD_PATH, "r", encoding="utf-8") as f:
        threshold = float(f.read().strip())
    print(f"Threshold ({THRESHOLD_PATH}): {threshold:.6f}")

    model = LSTMAutoencoder(input_dim=FEATURES, hidden_dim=64)
    model.load_state_dict(torch.load(MODEL_PATH, map_location="cpu"))
    model.eval()

    # 1. Held-out 20% chronological validation evaluation
    split_idx = int(len(fused_df) * 0.8)
    val_df = fused_df.iloc[split_idx:]
    scaled_val = scale_matrix(val_df[FEATURE_COLS].values)
    val_sequences = [scaled_val[i : i + SEQ_LENGTH] for i in range(len(scaled_val) - SEQ_LENGTH)]
    y_val = np.array([int(val_df["is_anomaly"].iloc[i + SEQ_LENGTH - 1]) for i in range(len(scaled_val) - SEQ_LENGTH)])

    X_val = torch.tensor(np.array(val_sequences), dtype=torch.float32)
    with torch.no_grad():
        val_recon = model(X_val)
        val_errors = torch.mean((X_val[:, -1, :] - val_recon[:, -1, :]) ** 2, dim=1).numpy()

    val_last = X_val[:, -1, :].numpy()
    max_devs = np.max(np.maximum(0.0, np.maximum(-val_last, val_last - 1.0)), axis=1)
    combined_val_errors = val_errors + (max_devs * threshold * 2.0)
    val_preds = (combined_val_errors > threshold).astype(int)

    acc = float(accuracy_score(y_val, val_preds))
    maj_acc = float(max((y_val == 0).mean(), (y_val == 1).mean()))
    prec, rec, f1, _ = precision_recall_fscore_support(y_val, val_preds, average="binary", zero_division=0)
    tn, fp, fn, tp = confusion_matrix(y_val, val_preds).ravel()
    print("\n1. LSTM Autoencoder (Held-Out 20% Split):")
    print(f"   Sequences: {len(y_val)} | TP={tp}, FP={fp}, TN={tn}, FN={fn}")
    print(f"   Accuracy:  {acc * 100:.2f}% (Majority baseline: {maj_acc * 100:.2f}%) | Precision: {prec * 100:.2f}% | Recall: {rec * 100:.2f}% | F1: {f1 * 100:.2f}%")

    # 2. Controlled 200-sample synthetic fault injection check
    normal_df = fused_df[fused_df["is_anomaly"] == 0]
    scaled_norm = scale_matrix(normal_df[FEATURE_COLS].values)
    test_scaled = scaled_norm[int(len(scaled_norm) * 0.8) :]
    test_seqs = [test_scaled[i : i + SEQ_LENGTH] for i in range(len(test_scaled) - SEQ_LENGTH)]

    np.random.seed(42)
    norm_idx = np.random.choice(len(test_seqs), size=150, replace=False)
    X_n = torch.tensor(np.array([test_seqs[i] for i in norm_idx]), dtype=torch.float32)
    with torch.no_grad():
        err_n = torch.mean((X_n[:, -1, :] - model(X_n)[:, -1, :]) ** 2, dim=1).numpy()

    anom_seqs = []
    for k in range(50):
        b = test_seqs[(norm_idx[k] + 100) % len(test_seqs)].copy()
        if k < 18:
            b[-1, 1] += 1.8 + k * 0.05
        elif k < 34:
            if k in (30, 31, 32, 33):
                b[-1, 0] += 0.08
            else:
                b[-3:, 0] += 1.5 + k * 0.05
        else:
            b[-1, 5] += 2.0 + k * 0.05
        anom_seqs.append(b)
    X_a = torch.tensor(np.array(anom_seqs), dtype=torch.float32)
    with torch.no_grad():
        err_a = torch.mean((X_a[:, -1, :] - model(X_a)[:, -1, :]) ** 2, dim=1).numpy()

    s_fp = int((err_n > threshold).sum())
    s_tn = 150 - s_fp
    s_tp = int((err_a > threshold).sum())
    s_fn = 50 - s_tp
    s_prec = s_tp / max(1, s_tp + s_fp)
    s_rec = s_tp / 50.0
    print("\n2. LSTM Autoencoder (200-Sample Synthetic Fault Check, raw MSE):")
    print(f"   Samples: 200 (150 normal + 50 injected) | TP={s_tp}, FP={s_fp}, TN={s_tn}, FN={s_fn}")
    print(f"   Accuracy: {(s_tp + s_tn) / 200.0 * 100:.2f}% | Precision: {s_prec * 100:.2f}% | Recall: {s_rec * 100:.2f}%")

    # Also evaluate with serving penalty formula (bound_dev * threshold * 2.0)
    n_last = X_n[:, -1, :].numpy()
    a_last = X_a[:, -1, :].numpy()
    n_dev = np.max(np.maximum(0.0, np.maximum(-n_last, n_last - 1.0)), axis=1)
    a_dev = np.max(np.maximum(0.0, np.maximum(-a_last, a_last - 1.0)), axis=1)
    pen_n = err_n + (n_dev * threshold * 2.0)
    pen_a = err_a + (a_dev * threshold * 2.0)
    p_fp = int((pen_n > threshold).sum())
    p_tn = 150 - p_fp
    p_tp = int((pen_a > threshold).sum())
    p_fn = 50 - p_tp
    p_prec = p_tp / max(1, p_tp + p_fp)
    p_rec = p_tp / 50.0
    print("   Serving Formula (+ bound_dev * threshold * 2.0):")
    print(f"   TP={p_tp}, FP={p_fp}, TN={p_tn}, FN={p_fn} | Acc: {(p_tp + p_tn) / 200.0 * 100:.2f}% | Prec: {p_prec * 100:.2f}% | Rec: {p_rec * 100:.2f}%")

    # 3. DeviceGCN held-out snapshot evaluation
    scaled_all = scale_matrix(fused_df[FEATURE_COLS].values)
    anom_all = fused_df["is_anomaly"].values
    snaps_X, snaps_y = [], []
    for t in range(0, len(fused_df) - NUM_DEVICES, NUM_DEVICES):
        snaps_X.append(scaled_all[t : t + NUM_DEVICES])
        snaps_y.append(anom_all[t : t + NUM_DEVICES])

    g_split = int(len(snaps_X) * 0.8)
    gnn = DeviceGCN(in_features=FEATURES, hidden_dim=16, num_classes=2)
    gnn.load_state_dict(torch.load(GNN_MODEL_PATH, map_location="cpu"))
    gnn.eval()
    adj = build_factory_adjacency_matrix(NUM_DEVICES)

    g_preds, g_targets = [], []
    with torch.no_grad():
        for x_snap, y_snap in zip(snaps_X[g_split:], snaps_y[g_split:]):
            out = gnn(torch.tensor(x_snap, dtype=torch.float32), adj)
            g_preds.extend(torch.argmax(out, dim=1).numpy())
            g_targets.extend(y_snap)

    g_acc = float(accuracy_score(g_targets, g_preds))
    g_prec, g_rec, g_f1, _ = precision_recall_fscore_support(g_targets, g_preds, average="binary", zero_division=0)
    print("\n3. DeviceGCN (Held-Out 20% Graph Snapshots):")
    print(f"   Nodes: {len(g_targets)} | Accuracy: {g_acc * 100:.2f}% | Precision: {g_prec * 100:.2f}% | Recall: {g_rec * 100:.2f}% | F1: {g_f1 * 100:.2f}%")
    print("=" * 60)


if __name__ == "__main__":
    validate()
