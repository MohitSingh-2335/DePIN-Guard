"""PyTorch true-bottleneck LSTM Autoencoder and 1-step LSTM Forecaster (offline only).

Kept intentionally compact and readable. Uses strict latent compression (no
encoder-to-decoder sequence bypass) and safe state_dict serialization.
"""

import copy
import os
import random
import time
import tracemalloc
from typing import Dict, List, Optional, Tuple
import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import BatchSampler, DataLoader, RandomSampler, TensorDataset

try:
    import psutil
except ImportError:
    psutil = None


def set_all_seeds(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def get_device(prefer_cuda: bool = True) -> torch.device:
    if prefer_cuda and torch.cuda.is_available():
        return torch.device("cuda")
    return torch.device("cpu")


class BottleneckLSTMAutoencoder(nn.Module):
    """Sequence-to-sequence LSTM Autoencoder with an explicit latent bottleneck.

    Input shape:  (batch, seq_len, input_dim)  -- sensor channels + optional context
    Latent shape: (batch, latent_dim)          -- compressed final encoder summary
    Output shape: (batch, seq_len, output_dim) -- reconstructed sensor channels ONLY
    """

    def __init__(
        self,
        input_dim: int,
        output_dim: Optional[int] = None,
        hidden_dim: int = 32,
        latent_dim: int = 8,
    ):
        super().__init__()
        self.input_dim = int(input_dim)
        self.output_dim = int(output_dim if output_dim is not None else input_dim)
        self.hidden_dim = int(hidden_dim)
        self.latent_dim = int(latent_dim)
        if self.latent_dim >= self.hidden_dim:
            raise ValueError("latent_dim should be smaller than hidden_dim to form a bottleneck")

        self.encoder = nn.LSTM(self.input_dim, self.hidden_dim, batch_first=True)
        self.to_latent = nn.Linear(self.hidden_dim, self.latent_dim)
        self.from_latent = nn.Linear(self.latent_dim, self.hidden_dim)
        self.decoder = nn.LSTM(self.hidden_dim, self.hidden_dim, batch_first=True)
        self.output_proj = nn.Linear(self.hidden_dim, self.output_dim)

    def forward(self, x: torch.Tensor, return_latent: bool = False):
        _, (h_n, _) = self.encoder(x)
        # Compress only the final encoder hidden state into z (no sequence bypass)
        z = torch.tanh(self.to_latent(h_n[-1]))
        h_dec = torch.relu(self.from_latent(z))
        seq_len = x.size(1)
        repeated = h_dec.unsqueeze(1).repeat(1, seq_len, 1)
        dec_out, _ = self.decoder(repeated)
        recon = self.output_proj(dec_out)
        if return_latent:
            return recon, z
        return recon


class OneStepLSTMForecaster(nn.Module):
    """Predicts the next sensor vector x_t strictly from [x_{t-L} .. x_{t-1}].

    Input shape:  (batch, seq_len, input_dim)
    Output shape: (batch, output_dim)
    """

    def __init__(
        self,
        input_dim: int,
        output_dim: Optional[int] = None,
        hidden_dim: int = 32,
    ):
        super().__init__()
        self.input_dim = int(input_dim)
        self.output_dim = int(output_dim if output_dim is not None else input_dim)
        self.hidden_dim = int(hidden_dim)

        self.encoder = nn.LSTM(self.input_dim, self.hidden_dim, batch_first=True)
        self.head = nn.Linear(self.hidden_dim, self.output_dim)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        _, (h_n, _) = self.encoder(x)
        return self.head(h_n[-1])


def _rss_mb() -> Optional[float]:
    if psutil is None:
        return None
    return float(psutil.Process(os.getpid()).memory_info().rss / (1024.0 * 1024.0))


def train_pytorch_model(
    model: nn.Module,
    X_train: np.ndarray,
    y_train: np.ndarray,
    X_es_val: np.ndarray,
    y_es_val: np.ndarray,
    *,
    batch_size: int = 64,
    lr: float = 0.001,
    max_epochs: int = 50,
    patience: int = 7,
    seed: int = 42,
    device: Optional[torch.device] = None,
    checkpoint_path: Optional[str] = None,
) -> dict:
    """Mini-batch Adam training with early stopping and best-checkpoint retention."""
    set_all_seeds(seed)
    dev = device or get_device()
    model = model.to(dev)

    g = torch.Generator()
    g.manual_seed(seed)

    # Keep compact train/val tensors on device and gather whole mini-batches via
    # official Dataset/DataLoader + BatchSampler to avoid per-sample Python overhead.
    X_tr_t = torch.tensor(X_train, dtype=torch.float32, device=dev)
    y_tr_t = torch.tensor(y_train, dtype=torch.float32, device=dev)
    train_ds = TensorDataset(X_tr_t, y_tr_t)
    batch_sampler = BatchSampler(RandomSampler(train_ds, generator=g), batch_size=batch_size, drop_last=False)
    train_loader = DataLoader(train_ds, sampler=batch_sampler, batch_size=None)

    X_val_t = torch.tensor(X_es_val, dtype=torch.float32, device=dev)
    y_val_t = torch.tensor(y_es_val, dtype=torch.float32, device=dev)

    criterion = nn.MSELoss()
    optimizer = torch.optim.Adam(model.parameters(), lr=lr)

    rss_before = _rss_mb()
    tracemalloc.start()
    if dev.type == "cuda":
        torch.cuda.reset_peak_memory_stats(dev)

    t0 = time.perf_counter()
    train_losses: List[float] = []
    val_losses: List[float] = []
    best_val = float("inf")
    best_epoch = 0
    best_state = copy.deepcopy({k: v.detach().cpu() for k, v in model.state_dict().items()})
    epochs_without_improve = 0
    total_updates = 0
    early_stopped = False
    stop_reason = f"reached max_epochs={max_epochs}"

    for epoch in range(1, max_epochs + 1):
        model.train()
        running_loss = 0.0
        n_seen = 0
        for bx, by in train_loader:
            optimizer.zero_grad()
            with torch.enable_grad():
                pred = model(bx)
                loss = criterion(pred, by)
                loss.backward()
            optimizer.step()
            total_updates += 1
            bsz = int(bx.size(0))
            running_loss += float(loss.item()) * bsz
            n_seen += bsz

        tr_loss = running_loss / max(1, n_seen)
        model.eval()
        with torch.inference_mode():
            val_loss_sum = 0.0
            n_val = int(X_val_t.size(0))
            # Batched validation keeps peak GPU memory modest
            for start in range(0, n_val, 512):
                end = min(n_val, start + 512)
                vp = model(X_val_t[start:end])
                vl = criterion(vp, y_val_t[start:end])
                val_loss_sum += float(vl.item()) * (end - start)
            val_loss = val_loss_sum / max(1, n_val)

        train_losses.append(round(tr_loss, 6))
        val_losses.append(round(val_loss, 6))

        if val_loss < best_val - 1e-7:
            best_val = val_loss
            best_epoch = epoch
            best_state = copy.deepcopy({k: v.detach().cpu() for k, v in model.state_dict().items()})
            epochs_without_improve = 0
        else:
            epochs_without_improve += 1
            if epochs_without_improve >= patience:
                early_stopped = True
                stop_reason = f"early_stopping patience={patience} at epoch {epoch} (best_epoch={best_epoch})"
                break

    train_seconds = time.perf_counter() - t0
    _, peak_py = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    rss_after = _rss_mb()
    peak_cuda_mb = (
        float(torch.cuda.max_memory_allocated(dev) / (1024.0 * 1024.0))
        if dev.type == "cuda"
        else None
    )

    model.load_state_dict(best_state)
    model.cpu()
    model.eval()

    ckpt_bytes = None
    if checkpoint_path is not None:
        os.makedirs(os.path.dirname(checkpoint_path), exist_ok=True)
        torch.save(best_state, checkpoint_path)
        ckpt_bytes = int(os.path.getsize(checkpoint_path))

    return {
        "device_used": str(dev),
        "epochs_run": len(train_losses),
        "best_epoch": best_epoch,
        "best_val_loss": round(best_val, 6),
        "total_gradient_updates": total_updates,
        "train_losses": train_losses,
        "val_losses": val_losses,
        "early_stopped": early_stopped,
        "stop_reason": stop_reason,
        "train_seconds": round(train_seconds, 3),
        "checkpoint_path": checkpoint_path,
        "checkpoint_bytes": ckpt_bytes,
        "peak_python_alloc_mb": round(peak_py / (1024.0 * 1024.0), 3),
        "process_rss_mb_before": round(rss_before, 2) if rss_before is not None else None,
        "process_rss_mb_after": round(rss_after, 2) if rss_after is not None else None,
        "peak_cuda_alloc_mb": round(peak_cuda_mb, 3) if peak_cuda_mb is not None else None,
    }


def predict_batched_cpu(model: nn.Module, X: np.ndarray, batch_size: int = 256) -> Tuple[np.ndarray, float]:
    """Run CPU single-threaded inference to mirror free-tier deployment latency."""
    prev_threads = torch.get_num_threads()
    torch.set_num_threads(1)
    model_cpu = model.cpu()
    model_cpu.eval()
    preds = []
    t0 = time.perf_counter()
    with torch.inference_mode():
        for start in range(0, len(X), batch_size):
            bx = torch.tensor(X[start : start + batch_size], dtype=torch.float32)
            preds.append(model_cpu(bx).numpy())
    elapsed = time.perf_counter() - t0
    torch.set_num_threads(prev_threads)
    return np.concatenate(preds, axis=0), elapsed
