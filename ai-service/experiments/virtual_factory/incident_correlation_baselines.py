"""Incident-correlation task targets & bounded non-graph baselines (Milestone B3A).

Uses strictly out-of-fit `evidence_train_oof.csv.gz` for fitting/early-stopping
(fold 4 held out for early stopping) and evaluates on `evidence_val.csv.gz`.
Never touches `locked_test` and never implements or trains a GNN.

Four non-graph baselines compared:
  1. independent_no_grouping  (predicts zero same-incident pairs)
  2. temporal_coincidence     (alerts overlapping in trailing 10s window; no topology)
  3. one_hop_topology_rule    (trailing 10s coincidence AND 1-hop undirected edge)
  4. matched_nongraph_mlp     (compact 2-layer PyTorch MLP on synchronized 6-node evidence)
"""

import json
from pathlib import Path
import sys
import time
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd
import psutil
import torch
import torch.nn as nn

REPO_ROOT = Path(__file__).resolve().parents[3]
EXPERIMENTS_DIR = REPO_ROOT / "ai-service" / "experiments"
if str(EXPERIMENTS_DIR) not in sys.path:
    sys.path.insert(0, str(EXPERIMENTS_DIR))

from lstm_models import get_device, set_all_seeds
from metrics import bootstrap_paired_metric_diff_ci, compute_event_metrics, compute_point_metrics
from virtual_factory.crossfit_evidence import (
    SUMMARY_PATH as CROSSFIT_SUMMARY_PATH,
    TRAIN_EVIDENCE_PATH,
    VAL_EVIDENCE_PATH,
)
from virtual_factory.dataset_builder import COMMON_WARMUP_STEPS, DATA_ROOT, REGIME_CATEGORIES, load_development_split
from virtual_factory.local_lstm_eval import verify_frozen_dataset_checksums
from virtual_factory.process_simulator import COMPONENT_SCHEMA, EDGE_LIST, FORBIDDEN_METADATA_FIELDS

CORR_RESULTS_PATH = EXPERIMENTS_DIR / "results" / "virtual_factory_incident_correlation_baselines.json"
COMP_IDS = tuple(COMPONENT_SCHEMA.keys())  # ("C0","C1","C2","C3","C4","C5")
COMP_IDX = {c: i for i, c in enumerate(COMP_IDS)}
PAIR_LIST: List[Tuple[str, str]] = [
    (COMP_IDS[i], COMP_IDS[j]) for i in range(len(COMP_IDS)) for j in range(i + 1, len(COMP_IDS))
]  # 15 unordered pairs
COINCIDENCE_WINDOW_S = 10
SEED = 42

# Undirected 1-hop adjacency derived strictly from EDGE_LIST (zero invented edges)
ONE_HOP_PAIRS = {
    tuple(sorted((u, v))) for u, v, _ in EDGE_LIST
}
ONE_HOP_PAIR_MASK = np.array([1 if tuple(sorted(p)) in ONE_HOP_PAIRS else 0 for p in PAIR_LIST], dtype=np.int64)


def build_pairwise_incident_targets(
    lab_df: pd.DataFrame,
    gt: dict,
    min_ts: float = float(COMMON_WARMUP_STEPS),
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Construct ground-truth component & pairwise same-incident association targets.

    Returns aligned arrays over `N` synchronized snapshots (`t >= min_ts`):
      - `y_comp`      (N, 6): binary affected state per component
      - `y_same_pair` (N, 15): 1 iff both components affected AND share >=1 incident_id
      - `y_diff_pair` (N, 15): 1 iff both components affected AND share ZERO incident_ids
      - `y_origin`    (N, 6): binary active physical fault origin (for heuristic ranking)
      - `run_ids`     (N,): run grouping keys
    Uses 4-way counterfactual `simultaneous_attribution` for overlapping pairs so
    shared affected nodes (e.g., C0 bus) can legitimately belong to both incidents.
    """
    sub = lab_df[lab_df["timestamp_s"] >= min_ts].reset_index(drop=True)
    n = len(sub)
    rids = sub["run_id"].to_numpy()

    y_comp = np.column_stack([sub[f"{c}_affected"].to_numpy(dtype=np.int64) for c in COMP_IDS])
    y_origin = np.column_stack([sub[f"{c}_origin"].to_numpy(dtype=np.int64) for c in COMP_IDS])
    y_same = np.zeros((n, len(PAIR_LIST)), dtype=np.int64)
    y_diff = np.zeros((n, len(PAIR_LIST)), dtype=np.int64)

    # Precompute static component -> set(incident_id) per run from ground truth
    inc_sets_by_run: Dict[str, Dict[str, set]] = {}
    for r in gt["runs"]:
        rid = r["run_id"]
        c_inc: Dict[str, set] = {c: set() for c in COMP_IDS}
        sa = r.get("simultaneous_attribution")
        if sa is not None:
            for c, info in sa["components"].items():
                c_inc[c] = set(info["incident_ids"])
        elif len(r["incidents"]) == 1:
            inc_id = r["incidents"][0]["incident_id"]
            for c in COMP_IDS:
                if r["component_summaries"][c]["affected"]:
                    c_inc[c].add(inc_id)
        inc_sets_by_run[rid] = c_inc

    # Fill pairwise targets strictly where both components are affected at snapshot t
    starts = np.r_[0, np.flatnonzero(rids[1:] != rids[:-1]) + 1]
    ends = np.r_[starts[1:], n]
    for s, e in zip(starts, ends):
        c_inc = inc_sets_by_run[str(rids[s])]
        comp_slice = y_comp[s:e]
        for pidx, (ca, cb) in enumerate(PAIR_LIST):
            sa_set = c_inc[ca]
            sb_set = c_inc[cb]
            both_aff = (comp_slice[:, COMP_IDX[ca]] == 1) & (comp_slice[:, COMP_IDX[cb]] == 1)
            if not np.any(both_aff):
                continue
            if sa_set and sb_set:
                if sa_set & sb_set:
                    y_same[s:e, pidx] = both_aff.astype(np.int64)
                else:
                    y_diff[s:e, pidx] = both_aff.astype(np.int64)
    return y_comp, y_same, y_diff, y_origin, rids


def pivot_evidence_to_snapshots(ev_df: pd.DataFrame) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Pivot long synchronized component evidence (`6*N` rows) into `(N, ...)` arrays.

    Zero forbidden metadata columns enter `X_snap`.
    Returns `(X_snap, persist_alerts, raw_alerts, cal_scores, stag_alerts, run_ids)`.
    Per-component vector (14 dims):
      `[cal_score, cal_score_roll_mean_10, cal_score_roll_std_10, cal_score_slope_10,
        persist_alert, stag_alert, res_0..3, sensor_mask_0..3]`
    Plus observable context (`5` dims): `[regime_is_idle/nom/high, demand_scaled, ambient_scaled]`.
    Total `X_snap` width: `6 * 14 + 5 = 89` dims.
    """
    node_cols = [
        "cal_score", "cal_score_roll_mean_10", "cal_score_roll_std_10", "cal_score_slope_10",
        "persist_alert", "stag_alert",
        "res_0", "res_1", "res_2", "res_3",
        "sensor_mask_0", "sensor_mask_1", "sensor_mask_2", "sensor_mask_3",
    ]
    assert set(node_cols).isdisjoint(set(FORBIDDEN_METADATA_FIELDS))

    per_c = {}
    for cid in COMP_IDS:
        sub = ev_df[ev_df["component_id"] == cid].reset_index(drop=True)
        per_c[cid] = sub

    # Verify exact snapshot synchronization across all 6 components
    base = per_c["C0"]
    n = len(base)
    rids = base["run_id"].to_numpy()
    ts = base["timestamp_s"].to_numpy(dtype=np.float64)
    for cid in COMP_IDS[1:]:
        assert len(per_c[cid]) == n
        assert np.array_equal(per_c[cid]["run_id"].to_numpy(), rids)
        assert np.array_equal(per_c[cid]["timestamp_s"].to_numpy(dtype=np.float64), ts)

    node_feats = np.concatenate([per_c[c][node_cols].to_numpy(dtype=np.float32) for c in COMP_IDS], axis=1)
    # Observable context (fixed rough physical scaling for MLP conditioning; fitted later on train!)
    reg_oh = np.column_stack([(base["regime_command"].astype(str) == r).to_numpy(dtype=np.float32) for r in REGIME_CATEGORIES])
    dem = base["demand_setpoint_lps"].to_numpy(dtype=np.float32)[:, None]
    amb = base["ambient_temp_c"].to_numpy(dtype=np.float32)[:, None]
    X_snap = np.concatenate([node_feats, reg_oh, dem, amb], axis=1)

    persist_al = np.column_stack([per_c[c]["persist_alert"].to_numpy(dtype=np.int64) for c in COMP_IDS])
    raw_al = np.column_stack([per_c[c]["raw_alert"].to_numpy(dtype=np.int64) for c in COMP_IDS])
    cal_sc = np.column_stack([per_c[c]["cal_score"].to_numpy(dtype=np.float64) for c in COMP_IDS])
    stag_al = np.column_stack([per_c[c]["stag_alert"].to_numpy(dtype=np.int64) for c in COMP_IDS])
    return X_snap, persist_al, raw_al, cal_sc, stag_al, rids


def causal_recent_alert_flag(alerts: np.ndarray, run_ids: np.ndarray, window: int = COINCIDENCE_WINDOW_S) -> np.ndarray:
    """Return `(N, 6)` binary flag: 1 iff component alerted at least once in trailing `window` steps."""
    n, k = alerts.shape
    out = np.zeros_like(alerts)
    starts = np.r_[0, np.flatnonzero(run_ids[1:] != run_ids[:-1]) + 1]
    ends = np.r_[starts[1:], n]
    for s, e in zip(starts, ends):
        cs = np.vstack([np.zeros((1, k), dtype=np.int64), np.cumsum(alerts[s:e], axis=0)])
        for i in range(e - s):
            lo = max(0, i - window + 1)
            out[s + i] = ((cs[i + 1] - cs[lo]) > 0).astype(np.int64)
    return out


def predict_rule_pairs(recent_alerts: np.ndarray, use_topology: bool) -> np.ndarray:
    """Predict `(N, 15)` same-incident pair flags from recent alerts (and optional 1-hop mask)."""
    n = len(recent_alerts)
    out = np.zeros((n, len(PAIR_LIST)), dtype=np.int64)
    for pidx, (ca, cb) in enumerate(PAIR_LIST):
        if use_topology and ONE_HOP_PAIR_MASK[pidx] == 0:
            continue
        out[:, pidx] = ((recent_alerts[:, COMP_IDX[ca]] == 1) & (recent_alerts[:, COMP_IDX[cb]] == 1)).astype(np.int64)
    return out


class MatchedNonGraphMLP(nn.Module):
    """Compact non-graph multi-head MLP over synchronized 6-node causal evidence."""

    def __init__(self, input_dim: int = 89, hidden_dim: int = 64):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(input_dim, hidden_dim),
            nn.ReLU(),
            nn.Linear(hidden_dim, hidden_dim),
            nn.ReLU(),
        )
        self.comp_head = nn.Linear(hidden_dim, len(COMP_IDS))
        self.pair_head = nn.Linear(hidden_dim, len(PAIR_LIST))

    def forward(self, x: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
        h = self.net(x)
        return self.comp_head(h), self.pair_head(h)


def train_matched_mlp(
    X_tr: np.ndarray,
    y_comp_tr: np.ndarray,
    y_same_tr: np.ndarray,
    es_mask: np.ndarray,
    fit_mask: np.ndarray,
    X_va: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, dict]:
    """Train matched non-graph MLP strictly on train (folds 0..3 fit, fold 4 ES)."""
    set_all_seeds(SEED)
    dev = get_device(prefer_cuda=True)

    # Standardize continuous demand/ambient cols strictly on fit_mask (cols 87, 88)
    mu = np.mean(X_tr[fit_mask], axis=0, keepdims=True)
    sd = np.std(X_tr[fit_mask], axis=0, keepdims=True)
    sd = np.where(sd > 1e-6, sd, 1.0)
    X_fit = ((X_tr[fit_mask] - mu) / sd).astype(np.float32)
    X_es = ((X_tr[es_mask] - mu) / sd).astype(np.float32)
    X_val = ((X_va - mu) / sd).astype(np.float32)

    net = MatchedNonGraphMLP(input_dim=X_tr.shape[1], hidden_dim=64).to(dev)
    opt = torch.optim.Adam(net.parameters(), lr=0.001)
    bce = nn.BCEWithLogitsLoss()

    xf = torch.tensor(X_fit, device=dev)
    ycf = torch.tensor(y_comp_tr[fit_mask], dtype=torch.float32, device=dev)
    ypf = torch.tensor(y_same_tr[fit_mask], dtype=torch.float32, device=dev)
    xe = torch.tensor(X_es, device=dev)
    yce = torch.tensor(y_comp_tr[es_mask], dtype=torch.float32, device=dev)
    ype = torch.tensor(y_same_tr[es_mask], dtype=torch.float32, device=dev)

    best_loss = float("inf")
    best_ep = 0
    best_state = None
    no_imp = 0
    batch_size = 256
    t0 = time.perf_counter()
    n_fit = len(xf)
    g = torch.Generator(device=dev).manual_seed(SEED)
    tr_hist, es_hist = [], []

    for ep in range(1, 31):
        net.train()
        perm = torch.randperm(n_fit, generator=g, device=dev)
        ep_loss = 0.0
        for s in range(0, n_fit, batch_size):
            idx = perm[s : s + batch_size]
            opt.zero_grad()
            with torch.enable_grad():
                lc, lp = net(xf[idx])
                loss = bce(lc, ycf[idx]) + bce(lp, ypf[idx])
                loss.backward()
            opt.step()
            ep_loss += float(loss.item()) * len(idx)
        tr_l = ep_loss / n_fit

        net.eval()
        with torch.inference_mode():
            ec, ep_out = net(xe)
            es_l = float((bce(ec, yce) + bce(ep_out, ype)).item())
        tr_hist.append(round(tr_l, 5))
        es_hist.append(round(es_l, 5))
        if es_l < best_loss - 1e-6:
            best_loss = es_l
            best_ep = ep
            best_state = {k: v.detach().cpu().clone() for k, v in net.state_dict().items()}
            no_imp = 0
        else:
            no_imp += 1
            if no_imp >= 6:
                break

    train_s = round(time.perf_counter() - t0, 3)
    net.load_state_dict(best_state)
    net.cpu().eval()
    with torch.inference_mode():
        vc, vp = net(torch.tensor(X_val, dtype=torch.float32))
        prob_comp = torch.sigmoid(vc).numpy()
        prob_pair = torch.sigmoid(vp).numpy()
    params = int(sum(p.numel() for p in net.parameters()))
    return prob_comp, prob_pair, {
        "device_used": str(dev),
        "params": params,
        "epochs_run": len(tr_hist),
        "best_epoch": best_ep,
        "best_es_loss": round(best_loss, 5),
        "train_loss_start_end": [tr_hist[0], tr_hist[-1]],
        "es_loss_start_end": [es_hist[0], es_hist[-1]],
        "train_seconds": train_s,
    }


def evaluate_incident_method(
    name: str,
    pred_comp: np.ndarray,
    pred_pair: np.ndarray,
    y_comp: np.ndarray,
    y_same: np.ndarray,
    y_diff: np.ndarray,
    rids: np.ndarray,
    iso_ts: np.ndarray,
    scens: np.ndarray,
    n_factory_hours: float,
) -> dict:
    # A. Component-level affected detection
    f1s = []
    for i in range(len(COMP_IDS)):
        pm = compute_point_metrics(y_comp[:, i], pred_comp[:, i])
        f1s.append(pm["f1"] or 0.0)
    pm_comp_pool = compute_point_metrics(y_comp.ravel(), pred_comp.ravel())

    # B. Pairwise same-incident association (denominators explicit!)
    y_same_flat = y_same.ravel()
    pred_pair_flat = pred_pair.ravel()
    pm_pair = compute_point_metrics(y_same_flat, pred_pair_flat)
    n_same_true = int(np.sum(y_same_flat == 1))
    n_same_hit = int(np.sum((y_same_flat == 1) & (pred_pair_flat == 1)))
    inc_split_rate = (1.0 - (n_same_hit / n_same_true)) if n_same_true > 0 else None

    # C. Independent-incident false-merge rate
    y_diff_flat = y_diff.ravel()
    n_diff_true = int(np.sum(y_diff_flat == 1))
    n_false_merge = int(np.sum((y_diff_flat == 1) & (pred_pair_flat == 1)))
    false_merge_rate = (n_false_merge / n_diff_true) if n_diff_true > 0 else None

    # D. Factory-level false alerts & delay
    any_true = (np.max(y_comp, axis=1) > 0).astype(np.int64)
    any_pred = (np.max(pred_comp, axis=1) > 0).astype(np.int64)
    em_fac = compute_event_metrics(any_true, any_pred, step_seconds=1.0, unit_label="hour", run_ids=rids, timestamps=iso_ts)

    # E. Per-scenario pairwise association recall / false-merge / regime FPR
    by_scen = {}
    for sc in sorted(set(scens.tolist())):
        m = scens == sc
        ys_m = y_same[m]
        yd_m = y_diff[m]
        pp_m = pred_pair[m]
        ns = int(np.sum(ys_m == 1))
        nd = int(np.sum(yd_m == 1))
        comp_fpr_n = int(np.sum(y_comp[m] == 0))
        by_scen[sc] = {
            "n_snapshots": int(np.sum(m)),
            "same_pair_total": ns,
            "same_pair_recall": round(float(np.sum((ys_m == 1) & (pp_m == 1)) / ns), 5) if ns > 0 else None,
            "diff_pair_total": nd,
            "false_merge_rate": round(float(np.sum((yd_m == 1) & (pp_m == 1)) / nd), 5) if nd > 0 else None,
            "pair_fp_rate_when_no_same": round(float(np.mean(pp_m[ys_m == 0] == 1)), 5) if int(np.sum(ys_m == 0)) > 0 else None,
            "comp_fpr": round(float(np.sum((y_comp[m] == 0) & (pred_comp[m] == 1)) / comp_fpr_n), 5) if comp_fpr_n > 0 else None,
        }

    return {
        "method": name,
        "component_macro_f1": round(float(np.mean(f1s)), 5),
        "component_pooled_precision": round(float(pm_comp_pool["precision"]), 5) if pm_comp_pool["precision"] is not None else None,
        "component_pooled_recall": round(float(pm_comp_pool["recall"] or 0.0), 5),
        "component_pooled_f1": round(float(pm_comp_pool["f1"] or 0.0), 5),
        "pair_same_true_count": n_same_true,
        "pair_same_hit_count": n_same_hit,
        "pair_precision": round(float(pm_pair["precision"]), 5) if pm_pair["precision"] is not None else None,
        "pair_recall": round(float(pm_pair["recall"] or 0.0), 5),
        "pair_f1": round(float(pm_pair["f1"] or 0.0), 5),
        "incorrect_split_rate": round(float(inc_split_rate), 5) if inc_split_rate is not None else None,
        "pair_diff_true_count": n_diff_true,
        "pair_false_merge_count": n_false_merge,
        "independent_false_merge_rate": round(float(false_merge_rate), 5) if false_merge_rate is not None else None,
        "factory_false_episodes_per_fh": round(float(em_fac["false_alert_episodes_per_unit"]), 3),
        "factory_fp_normal_time_pct": round(float(em_fac["fp_normal_time_pct"]), 4) if em_fac["fp_normal_time_pct"] is not None else None,
        "factory_median_delay_s": em_fac["median_delay_seconds"],
        "by_scenario": by_scen,
    }


def evaluate_heuristic_origin_ranking(
    cal_sc: np.ndarray,
    persist_al: np.ndarray,
    y_origin: np.ndarray,
    rids: np.ndarray,
) -> dict:
    """Simple heuristic source ranking (NOT causal diagnosis) on active physical-origin steps."""
    # Only evaluate where exactly 1 physical origin is active (unambiguous single-origin steps)
    active_single = np.sum(y_origin, axis=1) == 1
    top1_score = top2_score = top1_onset = 0
    total = int(np.sum(active_single))

    # Track earliest persistent alert timestamp within each run
    first_alert_step = np.full((len(rids), len(COMP_IDS)), 1e9, dtype=np.float64)
    starts = np.r_[0, np.flatnonzero(rids[1:] != rids[:-1]) + 1]
    ends = np.r_[starts[1:], len(rids)]
    for s, e in zip(starts, ends):
        seen = np.full(len(COMP_IDS), 1e9, dtype=np.float64)
        for i in range(s, e):
            for j in range(len(COMP_IDS)):
                if persist_al[i, j] == 1 and seen[j] == 1e9:
                    seen[j] = float(i - s)
            first_alert_step[i] = seen

    for idx in np.flatnonzero(active_single):
        true_orig = int(np.argmax(y_origin[idx]))
        order_sc = np.argsort(-cal_sc[idx])
        if order_sc[0] == true_orig:
            top1_score += 1
        if true_orig in order_sc[:2]:
            top2_score += 1
        if np.min(first_alert_step[idx]) < 1e9 and int(np.argmin(first_alert_step[idx])) == true_orig:
            top1_onset += 1

    return {
        "note": "Heuristic ranking only — NOT causal root-cause diagnosis. Evaluated on unambiguous single-origin active snapshots.",
        "n_snapshots": total,
        "by_cal_score_top1": round(top1_score / max(1, total), 5),
        "by_cal_score_top2": round(top2_score / max(1, total), 5),
        "by_earliest_alert_top1": round(top1_onset / max(1, total), 5),
    }


def main() -> None:
    t0 = time.perf_counter()
    proc = psutil.Process()
    checksum_status = verify_frozen_dataset_checksums()

    _, tr_lab, tr_gt = load_development_split("train")
    _, va_lab, va_gt = load_development_split("val")
    tr_ev = pd.read_csv(TRAIN_EVIDENCE_PATH)
    va_ev = pd.read_csv(VAL_EVIDENCE_PATH)

    # Strict snapshot extraction & target construction
    X_tr, tr_per, tr_raw, tr_cal, tr_stag, tr_rids = pivot_evidence_to_snapshots(tr_ev)
    X_va, va_per, va_raw, va_cal, va_stag, va_rids = pivot_evidence_to_snapshots(va_ev)
    yc_tr, ys_tr, yd_tr, yo_tr, tr_lrids = build_pairwise_incident_targets(tr_lab, tr_gt)
    yc_va, ys_va, yd_va, yo_va, va_lrids = build_pairwise_incident_targets(va_lab, va_gt)
    assert np.array_equal(tr_rids, tr_lrids) and np.array_equal(va_rids, va_lrids)

    va_iso = pd.to_datetime(va_ev[va_ev["component_id"] == "C0"]["iso_timestamp"].reset_index(drop=True), utc=True).to_numpy()
    va_scen_map = {r["run_id"]: r["scenario_id"] for r in va_gt["runs"]}
    va_scens = np.array([va_scen_map[r] for r in va_rids], dtype=object)
    n_factory_hours = float(len(va_rids)) / 3600.0

    # Internal ES split for matched MLP: strictly fold 4 (never outer val!)
    tr_folds = tr_ev[tr_ev["component_id"] == "C0"]["fold_id"].to_numpy()
    mlp_es_mask = tr_folds == 4
    mlp_fit_mask = ~mlp_es_mask

    # Rule-based baselines on val (causal trailing 10s coincidence window)
    va_recent_per = causal_recent_alert_flag(va_per, va_rids, window=COINCIDENCE_WINDOW_S)
    pred_pair_none = np.zeros_like(ys_va)
    pred_pair_temp = predict_rule_pairs(va_recent_per, use_topology=False)
    pred_pair_1hop = predict_rule_pairs(va_recent_per, use_topology=True)

    # Matched non-graph PyTorch MLP trained strictly on train OOF evidence
    prob_c_mlp, prob_p_mlp, mlp_log = train_matched_mlp(X_tr, yc_tr, ys_tr, mlp_es_mask, mlp_fit_mask, X_va)
    pred_c_mlp = (prob_c_mlp >= 0.5).astype(np.int64)
    pred_p_mlp = (prob_p_mlp >= 0.5).astype(np.int64)

    methods = [
        evaluate_incident_method("independent_no_grouping", va_per, pred_pair_none, yc_va, ys_va, yd_va, va_rids, va_iso, va_scens, n_factory_hours),
        evaluate_incident_method("temporal_coincidence_10s", va_per, pred_pair_temp, yc_va, ys_va, yd_va, va_rids, va_iso, va_scens, n_factory_hours),
        evaluate_incident_method("one_hop_topology_10s", va_per, pred_pair_1hop, yc_va, ys_va, yd_va, va_rids, va_iso, va_scens, n_factory_hours),
        evaluate_incident_method("matched_nongraph_mlp", pred_c_mlp, pred_p_mlp, yc_va, ys_va, yd_va, va_rids, va_iso, va_scens, n_factory_hours),
    ]

    # Paired run-level bootstrap 95% CIs on pairwise same-incident F1 across 100 val runs
    p_rids_flat = np.repeat(va_rids, len(PAIR_LIST))
    bootstrap = {
        "one_hop_vs_temporal_pair_f1": bootstrap_paired_metric_diff_ci(
            ys_va.ravel(), pred_pair_1hop.ravel(), pred_pair_temp.ravel(),
            block_ids=p_rids_flat, metric="f1", n_boot=1000, seed=SEED,
        ),
        "mlp_vs_one_hop_pair_f1": bootstrap_paired_metric_diff_ci(
            ys_va.ravel(), pred_p_mlp.ravel(), pred_pair_1hop.ravel(),
            block_ids=p_rids_flat, metric="f1", n_boot=1000, seed=SEED,
        ),
        "mlp_vs_temporal_pair_f1": bootstrap_paired_metric_diff_ci(
            ys_va.ravel(), pred_p_mlp.ravel(), pred_pair_temp.ravel(),
            block_ids=p_rids_flat, metric="f1", n_boot=1000, seed=SEED,
        ),
    }

    origin_rank = evaluate_heuristic_origin_ranking(va_cal, va_per, yo_va, va_rids)

    payload = {
        "schema_version": "1.0",
        "dataset_version": "virtual_factory_v1",
        "frozen_checksums_verified": checksum_status,
        "split_evaluated": "val",
        "locked_test_touched": False,
        "feature_width": int(X_tr.shape[1]),
        "n_train_snapshots": int(len(X_tr)),
        "n_val_snapshots": int(len(X_va)),
        "n_pairs": len(PAIR_LIST),
        "pair_list": [list(p) for p in PAIR_LIST],
        "one_hop_pair_mask": ONE_HOP_PAIR_MASK.tolist(),
        "coincidence_window_s": COINCIDENCE_WINDOW_S,
        "matched_mlp_training": mlp_log,
        "methods": methods,
        "paired_run_bootstrap_95ci": bootstrap,
        "heuristic_origin_ranking_val": origin_rank,
        "future_no_edge_gnn_ablation_note": (
            "In Milestone B3B, evaluate one compact GNN against matched_nongraph_mlp AND "
            "a no-edge GNN ablation (same node encoder/heads with zero message passing) "
            "to isolate whether graph edges genuinely add value."
        ),
        "resources": {
            "total_runtime_seconds": round(time.perf_counter() - t0, 3),
            "peak_process_rss_mb": round(proc.memory_info().rss / (1024.0 * 1024.0), 2),
        },
    }
    CORR_RESULTS_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print("\n=== INCIDENT-CORRELATION BASELINES (val, 54,000 snapshots x 15 pairs = 810,000) ===")
    for m in methods:
        print(
            f"  {m['method']:26s} | comp_mF1={m['component_macro_f1']:.4f} "
            f"pair_P={m['pair_precision']} pair_R={m['pair_recall']:.4f} pair_F1={m['pair_f1']:.4f} "
            f"split={m['incorrect_split_rate']} false_merge={m['independent_false_merge_rate']} "
            f"fFA/h={m['factory_false_episodes_per_fh']:.2f} dly={m['factory_median_delay_s']}s"
        )
    print(f"\nOrigin heuristic ranking: {origin_rank}")
    print(f"Saved: {CORR_RESULTS_PATH} | Runtime={payload['resources']['total_runtime_seconds']}s")


if __name__ == "__main__":
    main()
