import os
import json
import gc
import math
from collections import defaultdict, deque
import numpy as np
import torch
import torch.nn as nn

# Limit PyTorch CPU threads to minimize RAM and CPU spikes on free-tier containers
torch.set_num_threads(1)
try:
    torch.set_num_interop_threads(1)
except Exception:
    pass
torch.set_grad_enabled(False)


def resolve_ai_service_dir() -> str:
    candidates = [
        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ai-service")),
        os.path.abspath(os.path.join(os.path.dirname(__file__), "ai-service")),
        "/app/ai-service",
        "ai-service",
    ]
    for p in candidates:
        if os.path.isdir(p):
            return p
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ai-service"))


class LSTMAutoencoder(nn.Module):
    def __init__(self, input_dim: int = 6, hidden_dim: int = 64):
        super().__init__()
        self.encoder = nn.LSTM(input_dim, hidden_dim, batch_first=True)
        self.decoder = nn.LSTM(hidden_dim, input_dim, batch_first=True)

    def forward(self, x):
        encoded, _ = self.encoder(x)
        decoded, _ = self.decoder(encoded)
        return decoded


DEFAULT_ANOMALY_THRESHOLD = 0.163046

NORMAL_STATUS_TEXT = "Observed readings are within the configured anomaly threshold."
NORMAL_RECOMMENDATION_TEXT = "No anomaly was detected by the current model. Review the recorded measurements as needed."
ANOMALY_STATUS_TEXT = "Anomaly score exceeds the configured threshold."
ANOMALY_RECOMMENDATION_TEXT = "Review the recorded measurements with authorized personnel; the model does not determine physical root cause."


def normalize_advisory_fields(
    is_anomaly: bool,
    loss: float = None,
    threshold: float = None,
) -> tuple[str, str, str]:
    """Return allowlisted neutral status, description, and recommendation from model outcome."""
    if not is_anomaly:
        return (NORMAL_STATUS_TEXT, NORMAL_STATUS_TEXT, NORMAL_RECOMMENDATION_TEXT)
    if loss is not None and threshold is not None:
        try:
            loss_f = float(loss)
            thresh_f = float(threshold)
        except (TypeError, ValueError):
            return ("Flagged anomaly record (score unavailable).", "Flagged anomaly record (score unavailable).", ANOMALY_RECOMMENDATION_TEXT)
        if not math.isfinite(loss_f):
            return ("Flagged anomaly record (score unavailable).", "Flagged anomaly record (score unavailable).", ANOMALY_RECOMMENDATION_TEXT)
        if math.isfinite(thresh_f) and thresh_f > 0 and loss_f > thresh_f:
            desc = f"{ANOMALY_STATUS_TEXT} (score {loss_f:.4f} > threshold {thresh_f:.4f})"
            return (ANOMALY_STATUS_TEXT, desc, ANOMALY_RECOMMENDATION_TEXT)
        return ("Flagged anomaly record.", "Flagged anomaly record.", ANOMALY_RECOMMENDATION_TEXT)
    return ("Flagged anomaly record (score unavailable).", "Flagged anomaly record (score unavailable).", ANOMALY_RECOMMENDATION_TEXT)


def sanitize_advisory_text(text: str, is_anomaly: bool = None) -> str:
    """Fallback neutralizer using allowlisted model phrasing without altering stored records."""
    if is_anomaly is not None:
        return ANOMALY_RECOMMENDATION_TEXT if is_anomaly else NORMAL_STATUS_TEXT
    return NORMAL_STATUS_TEXT if not text else ANOMALY_RECOMMENDATION_TEXT


class AnomalyDetector:
    def __init__(
        self,
        model_path: str = None,
        scaler_path: str = None,
        threshold_path: str = None,
        scaler_params_path: str = None,
    ):
        base_dir = resolve_ai_service_dir()
        self.model_path = model_path or os.path.join(base_dir, "lstm_autoencoder.pth")
        self.scaler_params_path = scaler_params_path or (
            scaler_path
            if scaler_path and str(scaler_path).endswith(".json")
            else os.path.join(base_dir, "scaler_params.json")
        )
        self.scaler_path = scaler_path or os.path.join(base_dir, "scaler.save")
        self.threshold_path = threshold_path or os.path.join(base_dir, "threshold.txt")
        self.channel_names = ["temperature", "vibration", "power_usage", "current_avg", "voltage_avg", "pressure"]

        if not os.path.exists(self.model_path):
            raise FileNotFoundError(f"LSTM model weights not found: {self.model_path}")
        if not os.path.exists(self.scaler_params_path):
            raise FileNotFoundError(f"Scaler parameters not found: {self.scaler_params_path}")
        if not os.path.exists(self.threshold_path):
            raise FileNotFoundError(f"Anomaly threshold file not found: {self.threshold_path}")

        self.model = LSTMAutoencoder(input_dim=6, hidden_dim=64)
        self.model.load_state_dict(torch.load(self.model_path, map_location=torch.device("cpu"), weights_only=True))
        self.model.eval()

        with open(self.scaler_params_path, "r", encoding="utf-8") as f:
            params = json.load(f)
        if not isinstance(params, dict) or "scale" not in params or "min" not in params:
            raise ValueError(f"Invalid scaler schema in {self.scaler_params_path}")
        if "channels" in params and params["channels"] != self.channel_names:
            raise ValueError(f"Scaler channel order mismatch in {self.scaler_params_path}: {params['channels']}")
        self.scale = np.array(params["scale"], dtype=np.float32)
        self.min_val = np.array(params["min"], dtype=np.float32)
        if self.scale.shape != (6,) or self.min_val.shape != (6,):
            raise ValueError(f"Scaler parameters must have length 6 in {self.scaler_params_path}")
        if not (np.all(np.isfinite(self.scale)) and np.all(np.isfinite(self.min_val))):
            raise ValueError(f"Scaler parameters contain non-finite values in {self.scaler_params_path}")

        with open(self.threshold_path, "r", encoding="utf-8") as f:
            raw_threshold = f.read().strip()
        threshold = float(raw_threshold)
        if not math.isfinite(threshold) or threshold <= 0.0:
            raise ValueError(f"Invalid anomaly threshold in {self.threshold_path}: {raw_threshold!r}")
        self.threshold = threshold

        self.buffers = defaultdict(lambda: deque(maxlen=30))
        gc.collect()

    def predict(
        self,
        device_id: str,
        temperature: float,
        vibration: float,
        power_usage: float,
        pressure: float = 0.0,
        current_avg: float = 0.12,
        voltage_avg: float = 217.5
    ) -> dict:
        raw_values = [
            float(temperature),
            float(vibration),
            float(power_usage),
            float(current_avg),
            float(voltage_avg),
            float(pressure),
        ]
        if not all(math.isfinite(v) for v in raw_values):
            raise ValueError("All 6 telemetry channel values must be finite numbers")
        raw_reading = np.array(raw_values, dtype=np.float32)

        scaled_reading = raw_reading * self.scale + self.min_val

        device_buf = self.buffers[device_id]
        device_buf.append(scaled_reading)

        seq = list(device_buf)
        while len(seq) < 30:
            seq.insert(0, seq[0])

        tensor_seq = torch.tensor(np.array(seq), dtype=torch.float32).unsqueeze(0)

        with torch.inference_mode():
            reconstruction = self.model(tensor_seq)
            # Evaluate reconstruction loss specifically on the latest incoming reading
            step_loss = torch.mean((tensor_seq[:, -1, :] - reconstruction[:, -1, :]) ** 2).item()

        # Check deviations outside nominal training bounds [0.0, 1.0]
        over_max = np.maximum(0.0, scaled_reading - 1.0)
        under_min = np.maximum(0.0, 0.0 - scaled_reading)
        bound_dev = float(np.max(np.maximum(over_max, under_min)))
        # Match train_lstm.py and evaluate_models.py out-of-bounds penalty formula
        loss = round(step_loss + (bound_dev * self.threshold * 2.0), 6)
        is_anomaly = bool(loss > self.threshold)

        ratio = loss / max(self.threshold, 1e-6)
        if is_anomaly:
            raw_conf = 54.0 + 45.4 * (1.0 - float(np.exp(-0.75 * max(0.05, ratio - 1.0))))
            confidence = round(min(99.4, max(55.0, raw_conf)), 1)
            severity = "critical" if ratio >= 2.0 else ("high" if ratio >= 1.35 else "medium")

            # Advisory text reports observed channel deviations without claiming physical root cause
            if pressure < 30.0 and pressure > 0.0:
                description = f"Observed low pressure ({pressure:.1f} bar) | Score: {loss:.4f} > {self.threshold:.4f}"
                recommendation = "Have authorized personnel review pressure readings and sensor calibration; physical root cause is not determined automatically."
            elif vibration > 3.08:
                description = f"Observed vibration deviation ({vibration:.2f} mm/s > 3.08 mm/s ref) | Score: {loss:.4f} > {self.threshold:.4f}"
                recommendation = "Have authorized personnel review vibration readings and sensor calibration; physical root cause is not determined automatically."
            elif temperature < 20.9 or temperature > 24.9:
                description = f"Observed temperature deviation ({temperature:.1f} °C outside 20.9-24.9 °C ref) | Score: {loss:.4f} > {self.threshold:.4f}"
                recommendation = "Have authorized personnel review temperature readings and sensor calibration; physical root cause is not determined automatically."
            elif power_usage > 4.85:
                description = f"Observed energy reading deviation ({power_usage:.2f} kWh > 4.85 kWh ref) | Score: {loss:.4f} > {self.threshold:.4f}"
                recommendation = "Have authorized personnel review energy readings and sensor calibration; physical root cause is not determined automatically."
            else:
                deviating = []
                for idx, d_val in enumerate(np.maximum(over_max, under_min)):
                    if d_val > 0.0:
                        deviating.append(self.channel_names[idx])
                ch_str = ", ".join(deviating) if deviating else "temporal sequence"
                description = f"Reconstruction score above threshold on {device_id} ({ch_str}) | Score: {loss:.4f} > {self.threshold:.4f}"
                recommendation = f"Have authorized personnel review readings for {ch_str}; physical root cause is not determined automatically."
        else:
            raw_conf = 99.0 - 35.0 * min(1.0, ratio)
            confidence = round(min(99.2, max(62.0, raw_conf)), 1)
            severity = "low"
            description = NORMAL_STATUS_TEXT
            recommendation = NORMAL_RECOMMENDATION_TEXT

        return {
            "device_id": device_id,
            "is_anomaly": is_anomaly,
            "loss": loss,
            "threshold": round(self.threshold, 6),
            "severity": severity,
            "confidence": confidence,
            "description": description,
            "recommendation": recommendation,
            "channels": {
                "temperature": float(temperature),
                "vibration": float(vibration),
                "power_usage": float(power_usage),
                "current_avg": float(current_avg),
                "voltage_avg": float(voltage_avg),
                "pressure": float(pressure),
            }
        }

    def get_node_features(self, device_ids: list) -> np.ndarray:
        features = []
        for dev in device_ids:
            buf = self.buffers.get(dev)
            if buf and len(buf) > 0:
                features.append(buf[-1])
            else:
                features.append(np.array([0.5, 0.5, 0.5, 0.5, 0.5, 0.5]))
        return np.array(features, dtype=np.float32)
