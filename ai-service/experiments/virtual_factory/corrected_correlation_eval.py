"""Corrected non-graph & matched MLP evaluation on timestamp-specific attribution_v2.

Fixes all audit findings without overwriting historical B3A results:
- Asserts exact `(run_id, timestamp_s)` alignment across evidence and targets.
- Uses `attribution_v2` timestamp-level `y_same`, `y_diff`, and `y_valid` mask
  (excluding ambiguous combined-only / cancelled pairs from both loss and metrics).
- Sets `set_all_seeds(SEED)` BEFORE constructing `MatchedNonGraphMLP`.
- Saves full MLP reproducibility artifacts outside Git under
  `data_external/virtual_factory_v1/models/matched_mlp_v2/`.
- Renames `incorrect_split_rate` -> `missed_association_rate`, adds per-pair and
  per-run false-merge outcomes, separates all-origin vs physical-only origin ranking
  with explicit tie handling, and uses precise glitch intersection terminology.
- Never reads `locked_test` telemetry or labels.
"""

import hashlib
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
from virtual_factory.crossfit_evidence import TRAIN_EVIDENCE_PATH, VAL_EVIDENCE_PATH
from virtual_factory.dataset_builder import DATA_ROOT, MANIFEST_OUT_PATH, load_development_split, verify_manifest_checksums
from virtual_factory.incident_correlation_baselines import (
    COINCIDENCE_WINDOW_S,
    COMP_IDS,
    PAIR_LIST,
    SEED,
    MatchedNonGraphMLP,
    causal_recent_alert_flag,
    pivot_evidence_to_snapshots,
    predict_rule_pairs,
)
from virtual_factory.temporal_attribution import OVERLAY_DIR, OVERLAY_SUMMARY_PATH

MODEL_OUT_DIR = DATA_ROOT / "models" / "matched_mlp_v2"
CORRECTED_RESULTS_PATH = EXPERIMENTS_DIR / "results" / "virtual_factory_corrected_correlation_results.json"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def assert_run_timestamp_alignment(
    ev_df: pd.DataFrame,
    overlay_rids: np.ndarray,
    overlay_ts: np.ndarray,
    label: str,
) -> None:
    """Verify exact `(run_id, timestamp_s)` match across all 6 components and overlay."""
    for cid in COMP_IDS:
        sub = ev_df[ev_df["component_id"] == cid].reset_index(drop=True)
        ev_rids = sub["run_id"].to_numpy(dtype=str)
        ev_ts = sub["timestamp_s"].to_numpy(dtype=np.float64)
        if not np.array_equal(ev_rids, overlay_rids.astype(str)):
            raise ValueError(f"{label} run_id mismatch on component {cid}")
        if not np.array_equal(ev_ts, overlay_ts.astype(np.float64)):
            raise ValueError(f"{label} timestamp_s mismatch on component {cid}")


def train_masked_matched_mlp(
    X_tr: np.ndarray,
    y_comp_tr: np.ndarray,
    y_same_tr: np.ndarray,
    y_valid_tr: np.ndarray,
    fit_mask: np.ndarray,
    es_mask: np.ndarray,
    X_va: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, dict, dict, dict]:
    """Train MatchedNonGraphMLP with validity-masked pair BCE and seed set pre-init."""
    set_all_seeds(SEED)  # Strictly BEFORE model construction
    dev = get_device(prefer_cuda=True)

    mu = np.mean(X_tr[fit_mask], axis=0, keepdims=True)
    sd = np.std(X_tr[fit_mask], axis=0, keepdims=True)
    sd = np.where(sd > 1e-6, sd, 1.0)
    X_fit = ((X_tr[fit_mask] - mu) / sd).astype(np.float32)
    X_es = ((X_tr[es_mask] - mu) / sd).astype(np.float32)
    X_val = ((X_va - mu) / sd).astype(np.float32)

    net = MatchedNonGraphMLP(input_dim=X_tr.shape[1], hidden_dim=64).to(dev)
    opt = torch.optim.Adam(net.parameters(), lr=0.001)
    bce_mean = nn.BCEWithLogitsLoss(reduction="mean")
    bce_none = nn.BCEWithLogitsLoss(reduction="none")

    xf = torch.tensor(X_fit, device=dev)
    ycf = torch.tensor(y_comp_tr[fit_mask], dtype=torch.float32, device=dev)
    ypf = torch.tensor(y_same_tr[fit_mask], dtype=torch.float32, device=dev)
    yvf = torch.tensor(y_valid_tr[fit_mask], dtype=torch.float32, device=dev)

    xe = torch.tensor(X_es, device=dev)
    yce = torch.tensor(y_comp_tr[es_mask], dtype=torch.float32, device=dev)
    ype = torch.tensor(y_same_tr[es_mask], dtype=torch.float32, device=dev)
    yve = torch.tensor(y_valid_tr[es_mask], dtype=torch.float32, device=dev)

    def _masked_loss(lc, lp, yc, yp, yv):
        comp_l = bce_mean(lc, yc)
        pair_el = bce_none(lp, yp) * yv
        pair_l = pair_el.sum() / torch.clamp(yv.sum(), min=1.0)
        return comp_l + pair_l

    best_loss = float("inf")
    best_ep = 0
    best_state = None
    no_imp = 0
    batch_size = 256
    t0 = time.perf_counter()
    n_fit = len(xf)
    g = torch.Generator(device=dev).manual_seed(SEED)
    tr_hist: List[float] = []
    es_hist: List[float] = []

    for ep in range(1, 31):
        net.train()
        perm = torch.randperm(n_fit, generator=g, device=dev)
        ep_loss = 0.0
        for s in range(0, n_fit, batch_size):
            idx = perm[s : s + batch_size]
            opt.zero_grad()
            with torch.enable_grad():
                lc, lp = net(xf[idx])
                loss = _masked_loss(lc, lp, ycf[idx], ypf[idx], yvf[idx])
                loss.backward()
            opt.step()
            ep_loss += float(loss.item()) * len(idx)
        tr_l = ep_loss / n_fit

        net.eval()
        with torch.inference_mode():
            ec, ep_out = net(xe)
            es_l = float(_masked_loss(ec, ep_out, yce, ype, yve).item())
        tr_hist.append(round(tr_l, 6))
        es_hist.append(round(es_l, 6))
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

    scaler_dict = {"mean": mu.squeeze(0).tolist(), "std": sd.squeeze(0).tolist()}
    train_log = {
        "device_used": str(dev),
        "seed": SEED,
        "seed_set_before_model_init": True,
        "params": int(sum(p.numel() for p in net.parameters())),
        "early_stop_partition": "fold_4 (internal development-selection partition with acknowledged indirect dependency through local evidence generation)",
        "epochs_run": len(tr_hist),
        "best_epoch": best_ep,
        "best_es_loss": round(best_loss, 6),
        "train_losses": tr_hist,
        "es_losses": es_hist,
        "train_seconds": train_s,
    }
    return prob_comp, prob_pair, best_state, scaler_dict, train_log


def evaluate_corrected_method(
    name: str,
    pred_comp: np.ndarray,
    pred_pair: np.ndarray,
    y_comp: np.ndarray,
    y_same: np.ndarray,
    y_diff: np.ndarray,
    y_valid: np.ndarray,
    rids: np.ndarray,
    iso_ts: np.ndarray,
    scens: np.ndarray,
) -> dict:
    # A. Component-level affected-state detection
    f1s = [compute_point_metrics(y_comp[:, i], pred_comp[:, i])["f1"] or 0.0 for i in range(len(COMP_IDS))]
    pm_cp = compute_point_metrics(y_comp.ravel(), pred_comp.ravel())

    # B. Validity-masked pairwise association (ambiguous pairs strictly excluded!)
    v_flat = y_valid.ravel() == 1
    ys_v = y_same.ravel()[v_flat]
    yd_v = y_diff.ravel()[v_flat]
    pp_v = pred_pair.ravel()[v_flat]

    pm_pair = compute_point_metrics(ys_v, pp_v)
    n_same = int(np.sum(ys_v == 1))
    n_same_hit = int(np.sum((ys_v == 1) & (pp_v == 1)))
    missed_assoc = (1.0 - (n_same_hit / n_same)) if n_same > 0 else None

    # C. Independent-pair false merges with pair identity and per-run breakdown
    n_diff = int(np.sum(yd_v == 1))
    n_fm = int(np.sum((yd_v == 1) & (pp_v == 1)))
    fm_rate = (n_fm / n_diff) if n_diff > 0 else None

    fm_by_pair = {}
    for pidx, (ca, cb) in enumerate(PAIR_LIST):
        m = (y_valid[:, pidx] == 1) & (y_diff[:, pidx] == 1)
        tot = int(np.sum(m))
        if tot > 0:
            hits = int(np.sum(pred_pair[m, pidx] == 1))
            fm_by_pair[f"{ca}-{cb}"] = {"false_merges": hits, "total_diff_pairs": tot, "rate": round(hits / tot, 5)}

    fm_by_run = {}
    starts = np.r_[0, np.flatnonzero(rids[1:] != rids[:-1]) + 1]
    ends = np.r_[starts[1:], len(rids)]
    for s, e in zip(starts, ends):
        m = (y_valid[s:e] == 1) & (y_diff[s:e] == 1)
        tot = int(np.sum(m))
        if tot > 0:
            hits = int(np.sum(pred_pair[s:e][m] == 1))
            fm_by_run[str(rids[s])] = {"false_merges": hits, "total_diff_pairs": tot, "rate": round(hits / tot, 5)}

    # D. Factory-level false alerts & affected intervals (across runs)
    any_true = (np.max(y_comp, axis=1) > 0).astype(np.int64)
    any_pred = (np.max(pred_comp, axis=1) > 0).astype(np.int64)
    em_fac = compute_event_metrics(any_true, any_pred, step_seconds=1.0, unit_label="hour", run_ids=rids, timestamps=iso_ts)
    affected_runs = int(sum(1 for s, e in zip(starts, ends) if np.any(any_true[s:e] == 1)))

    # E. Per-scenario summary
    by_scen = {}
    for sc in sorted(set(scens.tolist())):
        m = scens == sc
        vm = y_valid[m] == 1
        ysm = y_same[m][vm]
        ydm = y_diff[m][vm]
        ppm = pred_pair[m][vm]
        ns = int(np.sum(ysm == 1))
        nd = int(np.sum(ydm == 1))
        n_neg_c = int(np.sum(y_comp[m] == 0))
        by_scen[sc] = {
            "n_snapshots": int(np.sum(m)),
            "same_pair_total": ns,
            "same_pair_recall": round(float(np.sum((ysm == 1) & (ppm == 1)) / ns), 5) if ns > 0 else None,
            "diff_pair_total": nd,
            "false_merge_rate": round(float(np.sum((ydm == 1) & (ppm == 1)) / nd), 5) if nd > 0 else None,
            "comp_fpr": round(float(np.sum((y_comp[m] == 0) & (pred_comp[m] == 1)) / n_neg_c), 5) if n_neg_c > 0 else None,
        }

    return {
        "method": name,
        "component_macro_f1": round(float(np.mean(f1s)), 5),
        "component_pooled_f1": round(float(pm_cp["f1"] or 0.0), 5),
        "valid_pair_steps_evaluated": int(np.sum(v_flat)),
        "excluded_invalid_pair_steps": int(np.sum(~v_flat)),
        "pair_same_true_count": n_same,
        "pair_same_hit_count": n_same_hit,
        "pair_precision": round(float(pm_pair["precision"]), 5) if pm_pair["precision"] is not None else None,
        "pair_recall": round(float(pm_pair["recall"] or 0.0), 5),
        "pair_f1": round(float(pm_pair["f1"] or 0.0), 5),
        "missed_association_rate": round(float(missed_assoc), 5) if missed_assoc is not None else None,
        "pair_diff_true_count": n_diff,
        "pair_false_merge_count": n_fm,
        "independent_false_merge_rate": round(float(fm_rate), 5) if fm_rate is not None else None,
        "false_merges_by_pair": fm_by_pair,
        "false_merges_by_run": fm_by_run,
        "factory_false_episodes_per_fh": round(float(em_fac["false_alert_episodes_per_unit"]), 3),
        "factory_fp_duration_seconds": round(float(em_fac["fp_duration_seconds"]), 1),
        "factory_fp_normal_time_pct": round(float(em_fac["fp_normal_time_pct"]), 4) if em_fac["fp_normal_time_pct"] is not None else None,
        "factory_affected_intervals": int(em_fac["n_events"]),
        "factory_affected_runs": affected_runs,
        "factory_median_delay_s": em_fac["median_delay_seconds"],
        "by_scenario": by_scen,
    }


def _rank_origins(cal_sc: np.ndarray, mask: np.ndarray, origin_mat: np.ndarray) -> dict:
    """Rank all 6 candidates by cal_score (explicit tie & clipping-ceiling reporting)."""
    idxs = np.flatnonzero(mask)
    top1_strict = top2_any = ties_top = ties_ceil = 0
    for idx in idxs:
        scores = cal_sc[idx]
        true_o = int(np.argmax(origin_mat[idx]))
        mx = float(np.max(scores))
        tied = np.flatnonzero(scores == mx)
        if len(tied) > 1:
            ties_top += 1
            if mx >= 19.999:
                ties_ceil += 1
        # Conservative deterministic tie-break: numpy argsort order (first index wins)
        order = np.argsort(-scores, kind="stable")
        if int(order[0]) == true_o:
            top1_strict += 1
        if true_o in order[:2]:
            top2_any += 1
    n = max(1, len(idxs))
    return {
        "n_snapshots": int(len(idxs)),
        "by_cal_score_top1_stable_tiebreak": round(top1_strict / n, 5),
        "by_cal_score_top2_stable_tiebreak": round(top2_any / n, 5),
        "ties_at_top_count": ties_top,
        "ties_at_clip_ceiling_count": ties_ceil,
        "tie_handling": "np.argsort(-scores, kind='stable') breaks exact ties by component index C0..C5",
    }


def main() -> None:
    t0 = time.perf_counter()
    proc = psutil.Process()
    verify_manifest_checksums(DATA_ROOT, MANIFEST_OUT_PATH, splits=("train", "val", "locked_test"))

    _, _, tr_gt = load_development_split("train")
    _, _, va_gt = load_development_split("val")
    tr_ev = pd.read_csv(TRAIN_EVIDENCE_PATH)
    va_ev = pd.read_csv(VAL_EVIDENCE_PATH)
    ov_tr = np.load(OVERLAY_DIR / "train_attribution_v2.npz", allow_pickle=False)
    ov_va = np.load(OVERLAY_DIR / "val_attribution_v2.npz", allow_pickle=False)
    ov_summary = json.loads(OVERLAY_SUMMARY_PATH.read_text(encoding="utf-8"))

    # Strict exact (run_id, timestamp_s) alignment verification
    assert_run_timestamp_alignment(tr_ev, ov_tr["run_ids"], ov_tr["timestamp_s"], "train")
    assert_run_timestamp_alignment(va_ev, ov_va["run_ids"], ov_va["timestamp_s"], "val")

    X_tr, tr_per, _, tr_cal, _, tr_rids = pivot_evidence_to_snapshots(tr_ev)
    X_va, va_per, _, va_cal, _, va_rids = pivot_evidence_to_snapshots(va_ev)

    yc_tr, ys_tr, yv_tr = ov_tr["y_comp"], ov_tr["y_same"], ov_tr["y_valid"]
    yc_va, ys_va, yd_va, yv_va = ov_va["y_comp"], ov_va["y_same"], ov_va["y_diff"], ov_va["y_valid"]
    y_all_orig_va = ov_va["y_all_origin"]
    y_phys_orig_va = ov_va["y_phys_origin"]
    y_glitch_va = ov_va["y_glitch"]

    va_iso = pd.to_datetime(va_ev[va_ev["component_id"] == "C0"]["iso_timestamp"].reset_index(drop=True), utc=True).to_numpy()
    va_scen_map = {r["run_id"]: r["scenario_id"] for r in va_gt["runs"]}
    va_scens = np.array([va_scen_map[r] for r in va_rids], dtype=object)

    # Fold 4 = internal development-selection partition
    tr_folds = tr_ev[tr_ev["component_id"] == "C0"]["fold_id"].to_numpy()
    es_mask = tr_folds == 4
    fit_mask = ~es_mask

    # Rule-based baselines on corrected targets
    va_recent = causal_recent_alert_flag(va_per, va_rids, window=COINCIDENCE_WINDOW_S)
    pred_pair_none = np.zeros_like(ys_va)
    pred_pair_temp = predict_rule_pairs(va_recent, use_topology=False)
    pred_pair_1hop = predict_rule_pairs(va_recent, use_topology=True)

    # Train matched non-graph MLP once with masked pair BCE & save full artifacts
    prob_c, prob_p, state_dict, scaler_dict, mlp_log = train_masked_matched_mlp(
        X_tr, yc_tr, ys_tr, yv_tr, fit_mask, es_mask, X_va
    )
    pred_c_mlp = (prob_c >= 0.5).astype(np.int64)
    pred_p_mlp = (prob_p >= 0.5).astype(np.int64)

    MODEL_OUT_DIR.mkdir(parents=True, exist_ok=True)
    w_path = MODEL_OUT_DIR / "matched_nongraph_mlp_v2.pt"
    s_path = MODEL_OUT_DIR / "scaler_params.json"
    c_path = MODEL_OUT_DIR / "config.json"
    p_path = MODEL_OUT_DIR / "val_predictions.npz"

    torch.save(state_dict, w_path)
    s_path.write_text(json.dumps(scaler_dict, indent=2), encoding="utf-8")
    c_path.write_text(json.dumps({
        "model": "MatchedNonGraphMLP",
        "input_dim": int(X_tr.shape[1]),
        "hidden_dim": 64,
        "outputs": {"comp_logits": 6, "pair_logits": 15},
        "threshold": 0.5,
        "attribution_version": "2.0.0",
        "training": mlp_log,
    }, indent=2), encoding="utf-8")
    np.savez_compressed(
        p_path,
        run_ids=va_rids.astype(str),
        timestamp_s=ov_va["timestamp_s"],
        prob_comp=prob_c.astype(np.float32),
        prob_pair=prob_p.astype(np.float32),
        pred_comp=pred_c_mlp.astype(np.int8),
        pred_pair=pred_p_mlp.astype(np.int8),
    )
    art_checksums = {
        p.name: {"bytes": int(p.stat().st_size), "sha256": _sha256_file(p)}
        for p in (w_path, s_path, c_path, p_path)
    }
    (MODEL_OUT_DIR / "CHECKSUMS.json").write_text(json.dumps(art_checksums, indent=2), encoding="utf-8")

    methods = [
        evaluate_corrected_method("independent_no_grouping", va_per, pred_pair_none, yc_va, ys_va, yd_va, yv_va, va_rids, va_iso, va_scens),
        evaluate_corrected_method("temporal_coincidence_10s", va_per, pred_pair_temp, yc_va, ys_va, yd_va, yv_va, va_rids, va_iso, va_scens),
        evaluate_corrected_method("one_hop_topology_10s", va_per, pred_pair_1hop, yc_va, ys_va, yd_va, yv_va, va_rids, va_iso, va_scens),
        evaluate_corrected_method("matched_nongraph_mlp_v2", pred_c_mlp, pred_p_mlp, yc_va, ys_va, yd_va, yv_va, va_rids, va_iso, va_scens),
    ]

    # Paired run-level bootstrap on VALID pair targets only
    v_flat = yv_va.ravel() == 1
    prids_v = np.repeat(va_rids, len(PAIR_LIST))[v_flat]
    ys_v = ys_va.ravel()[v_flat]
    bootstrap = {
        "one_hop_vs_temporal_pair_f1": bootstrap_paired_metric_diff_ci(
            ys_v, pred_pair_1hop.ravel()[v_flat], pred_pair_temp.ravel()[v_flat], block_ids=prids_v, metric="f1", n_boot=1000, seed=SEED
        ),
        "mlp_v2_vs_one_hop_pair_f1": bootstrap_paired_metric_diff_ci(
            ys_v, pred_p_mlp.ravel()[v_flat], pred_pair_1hop.ravel()[v_flat], block_ids=prids_v, metric="f1", n_boot=1000, seed=SEED
        ),
        "mlp_v2_vs_temporal_pair_f1": bootstrap_paired_metric_diff_ci(
            ys_v, pred_p_mlp.ravel()[v_flat], pred_pair_temp.ravel()[v_flat], block_ids=prids_v, metric="f1", n_boot=1000, seed=SEED
        ),
    }

    # Separate all-origin (incl. sensor glitches) vs physical-only origin ranking without sensor glitches
    any_glitch_step = np.max(y_glitch_va, axis=1) == 1
    all_single_mask = np.sum(y_all_orig_va, axis=1) == 1
    phys_only_mask = (np.sum(y_phys_orig_va, axis=1) == 1) & (~any_glitch_step)

    origin_ranking = {
        "disclaimer": "Heuristic candidate ranking only (all 6 components remain candidates) — NOT causal root-cause diagnosis.",
        "all_single_active_origins_incl_glitches": _rank_origins(va_cal, all_single_mask, y_all_orig_va),
        "single_physical_origins_excluding_glitches": _rank_origins(va_cal, phys_only_mask, y_phys_orig_va),
    }

    # Exact factory run count check (faulted runs with zero affected intervals)
    any_true_va = np.max(yc_va, axis=1) > 0
    zero_aff_fault_runs = []
    for r in va_gt["runs"]:
        if r["incidents"]:
            rm = va_rids == r["run_id"]
            if not np.any(any_true_va[rm]):
                zero_aff_fault_runs.append({"run_id": r["run_id"], "scenario_id": r["scenario_id"]})

    payload = {
        "schema_version": "2.0",
        "attribution_version": "2.0.0",
        "dataset_version": "virtual_factory_v1",
        "locked_test_touched": False,
        "alignment_verified": True,
        "matched_mlp_training": mlp_log,
        "saved_artifacts_dir": "data_external/virtual_factory_v1/models/matched_mlp_v2",
        "artifact_checksums": art_checksums,
        "factory_event_clarification": {
            "factory_affected_intervals": methods[0]["factory_affected_intervals"],
            "factory_affected_runs": methods[0]["factory_affected_runs"],
            "faulted_runs_with_zero_affected_intervals": zero_aff_fault_runs,
        },
        "glitch_intersection_val": ov_summary["splits"]["val"]["glitch_intersection"],
        "attribution_transitions_val": ov_summary["splits"]["val"]["transitions"],
        "excluded_invalid_coverage_val": ov_summary["splits"]["val"]["excluded_invalid_coverage"],
        "origin_ranking": origin_ranking,
        "methods": methods,
        "paired_run_bootstrap_95ci": bootstrap,
        "resources": {
            "total_runtime_seconds": round(time.perf_counter() - t0, 3),
            "peak_process_rss_mb": round(proc.memory_info().rss / (1024.0 * 1024.0), 2),
        },
    }
    CORRECTED_RESULTS_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print("\n=== CORRECTED INCIDENT-CORRELATION RESULTS (attribution_v2, val) ===")
    for m in methods:
        print(
            f"  {m['method']:25s} | comp_mF1={m['component_macro_f1']:.4f} "
            f"pair_P={m['pair_precision']} pair_R={m['pair_recall']:.4f} pair_F1={m['pair_f1']:.4f} "
            f"miss_assoc={m['missed_association_rate']} fm={m['pair_false_merge_count']}/{m['pair_diff_true_count']} "
            f"fFA/h={m['factory_false_episodes_per_fh']:.2f} dly={m['factory_median_delay_s']}s"
        )
    print("Origin ranking:", origin_ranking["single_physical_origins_excluding_glitches"])
    print(f"Saved: {CORRECTED_RESULTS_PATH} | Artifacts: {MODEL_OUT_DIR}")


if __name__ == "__main__":
    main()
