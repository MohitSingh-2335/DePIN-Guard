"""Timestamp-specific 4-way counterfactual incident-attribution overlay (train & val only).

Corrects the high-severity audit finding where static run-level incident memberships
were applied to every timestamp of a run (e.g., `va_005` timestamps 316-332 s).
Preserves the frozen `virtual_factory_v1` dataset untouched and writes a separately
versioned overlay under `data_external/virtual_factory_v1/attribution_v2/`.

Does NOT generate `locked_test` attribution. The frozen algorithm here is ready to
run once during separately authorized final evaluation.
"""

import hashlib
import json
from pathlib import Path
import sys
from typing import Dict, List, Sequence, Tuple

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[3]
EXPERIMENTS_DIR = REPO_ROOT / "ai-service" / "experiments"
if str(EXPERIMENTS_DIR) not in sys.path:
    sys.path.insert(0, str(EXPERIMENTS_DIR))

from virtual_factory.dataset_builder import (
    COMMON_WARMUP_STEPS,
    DATA_ROOT,
    MANIFEST_OUT_PATH,
    PRIMARY_LABEL_RULE,
    build_split_plan,
    compute_component_step_labels,
    load_development_split,
    verify_manifest_checksums,
)
from virtual_factory.incident_correlation_baselines import (
    COMP_IDS,
    COMP_IDX,
    PAIR_LIST,
    build_pairwise_incident_targets,
)
from virtual_factory.process_simulator import OpenFeedCoolingSimulator

OVERLAY_DIR = DATA_ROOT / "attribution_v2"
OVERLAY_SUMMARY_PATH = EXPERIMENTS_DIR / "results" / "virtual_factory_attribution_v2_summary.json"
ATTRIBUTION_VERSION = "2.0.0"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_timestamp_pair_targets(
    aff_ab: np.ndarray,
    aff_by_incident: Dict[str, np.ndarray],
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Compute timestamp-level `(y_same, y_diff, y_valid, reason_code)` from per-incident masks.

    Parameters
    ----------
    aff_ab:
        `(T, 6)` binary affected mask from the combined run (includes genuine recovery
        and observed sensor-glitch deviations under the frozen affected-label rule).
    aff_by_incident:
        Mapping `incident_id -> (T, 6)` binary affected mask from each single-incident
        counterfactual (`[inc]` vs `[]`).

    Reason codes per `(t, pair)`:
      0 = valid normal/single-component step (`y_same=0, y_diff=0, y_valid=1`)
      1 = valid same-incident pair (`y_same=1, y_diff=0, y_valid=1`)
      2 = valid independent pair (`y_same=0, y_diff=1, y_valid=1`)
      3 = ambiguous combined-only pair (`y_valid=0`, excluded from loss & metrics)
      4 = cancelled-in-combined pair (`y_valid=0`, excluded from loss & metrics)
    """
    t_len, n_comp = aff_ab.shape
    assert n_comp == len(COMP_IDS)
    n_pairs = len(PAIR_LIST)

    y_same = np.zeros((t_len, n_pairs), dtype=np.int64)
    y_diff = np.zeros((t_len, n_pairs), dtype=np.int64)
    y_valid = np.ones((t_len, n_pairs), dtype=np.int64)
    reason = np.zeros((t_len, n_pairs), dtype=np.int64)

    inc_ids = list(aff_by_incident.keys())
    if not inc_ids:
        return y_same, y_diff, y_valid, reason

    # Stack (n_inc, T, 6) so membership checks are exact per timestamp
    inc_stack = np.stack([aff_by_incident[k].astype(bool) for k in inc_ids], axis=0)
    indiv_any = np.any(inc_stack, axis=0)  # (T, 6)

    for pidx, (ca, cb) in enumerate(PAIR_LIST):
        ia, ib = COMP_IDX[ca], COMP_IDX[cb]
        both_ab = (aff_ab[:, ia] == 1) & (aff_ab[:, ib] == 1)
        mem_a = inc_stack[:, :, ia]  # (n_inc, T)
        mem_b = inc_stack[:, :, ib]  # (n_inc, T)
        shared = np.any(mem_a & mem_b, axis=0)  # (T,)
        both_have_indiv = indiv_any[:, ia] & indiv_any[:, ib]

        # Case 1: Both affected in combined run
        valid_both = both_ab & both_have_indiv
        same_mask = valid_both & shared
        diff_mask = valid_both & (~shared)
        ambig_mask = both_ab & (~both_have_indiv)

        y_same[same_mask, pidx] = 1
        reason[same_mask, pidx] = 1
        y_diff[diff_mask, pidx] = 1
        reason[diff_mask, pidx] = 2
        y_valid[ambig_mask, pidx] = 0
        reason[ambig_mask, pidx] = 3

        # Case 2: Both affected individually at t, yet at least one cancelled in combined
        cancel_mask = (~both_ab) & both_have_indiv
        y_valid[cancel_mask, pidx] = 0
        reason[cancel_mask, pidx] = 4

    return y_same, y_diff, y_valid, reason


def _sim_run(spec: dict, faults: list, tag: str) -> dict:
    return OpenFeedCoolingSimulator(
        seed=spec["seed"],
        dt_s=spec["dt_s"],
        initial_regime=spec["initial_regime"],
        regime_schedule=spec["regime_schedule"],
        faults=faults,
        base_ambient_c=spec["base_ambient_c"],
    ).simulate_run(spec["duration_s"], f"{spec['run_id']}_{tag}", spec["scenario_id"], split_role=spec["split_role"])


def build_split_overlay(split_name: str) -> Tuple[dict, dict]:
    """Generate timestamp-specific attribution overlay for `train` or `val` ONLY."""
    if split_name not in ("train", "val"):
        raise PermissionError(f"Refusing to build attribution overlay for non-dev split: {split_name!r}")

    verify_manifest_checksums(DATA_ROOT, MANIFEST_OUT_PATH, splits=("train", "val", "locked_test"))
    _, lab_df, gt = load_development_split(split_name)
    plan_by_id = {sp["run_id"]: sp for sp in build_split_plan(split_name)}

    # Historical static run-level targets for exact before-vs-after reporting
    old_yc, old_ys, old_yd, _, old_rids = build_pairwise_incident_targets(lab_df, gt, min_ts=float(COMMON_WARMUP_STEPS))
    lab_w = lab_df[lab_df["timestamp_s"] >= float(COMMON_WARMUP_STEPS)].reset_index(drop=True)
    n_rows = len(lab_w)

    new_ys = np.zeros((n_rows, len(PAIR_LIST)), dtype=np.int64)
    new_yd = np.zeros((n_rows, len(PAIR_LIST)), dtype=np.int64)
    new_yv = np.ones((n_rows, len(PAIR_LIST)), dtype=np.int64)
    new_rsn = np.zeros((n_rows, len(PAIR_LIST)), dtype=np.int64)
    y_phys_origin = np.zeros((n_rows, len(COMP_IDS)), dtype=np.int64)
    y_all_origin = np.column_stack([lab_w[f"{c}_origin"].to_numpy(dtype=np.int64) for c in COMP_IDS])
    y_glitch = np.column_stack([lab_w[f"{c}_glitch"].to_numpy(dtype=np.int64) for c in COMP_IDS])
    y_phys_resp = np.column_stack([lab_w[f"{c}_physical_response"].to_numpy(dtype=np.int64) for c in COMP_IDS])
    rids = lab_w["run_id"].to_numpy()
    ts_all = lab_w["timestamp_s"].to_numpy(dtype=np.float64)

    va_005_trace = None
    changed_examples: List[dict] = []

    starts = np.r_[0, np.flatnonzero(rids[1:] != rids[:-1]) + 1]
    ends = np.r_[starts[1:], n_rows]
    for s, e in zip(starts, ends):
        rid = str(rids[s])
        spec = plan_by_id[rid]
        ts_seg = ts_all[s:e]
        aff_ab = old_yc[s:e]

        # Build physical-only active origin mask (excludes sensor_flatline / sensor_spike)
        for f in spec["faults"]:
            if f.fault_type not in ("sensor_flatline", "sensor_spike"):
                ci = COMP_IDX[f.origin_component]
                win = (ts_seg >= float(f.start_s)) & (ts_seg < float(f.end_s))
                y_phys_origin[s:e, ci] |= win.astype(np.int64)

        if not spec["faults"]:
            continue

        clean = _sim_run(spec, [], "clean")
        aff_by_inc: Dict[str, np.ndarray] = {}
        if len(spec["faults"]) == 1:
            f0 = spec["faults"][0]
            # Verify against frozen v1 affected mask
            r0 = _sim_run(spec, [f0], "single")
            _, masks0 = compute_component_step_labels(r0, clean, rule=PRIMARY_LABEL_RULE)
            arr0 = np.column_stack([masks0[f"{c}_affected"][60:] for c in COMP_IDS])
            assert np.array_equal(arr0, aff_ab), f"Frozen mask mismatch on single-fault {rid}"
            aff_by_inc[f0.incident_id] = arr0
        else:
            run_ab = _sim_run(spec, spec["faults"], "combined")
            _, masks_ab = compute_component_step_labels(run_ab, clean, rule=PRIMARY_LABEL_RULE)
            arr_ab = np.column_stack([masks_ab[f"{c}_affected"][60:] for c in COMP_IDS])
            assert np.array_equal(arr_ab, aff_ab), f"Frozen mask mismatch on simultaneous {rid}"
            for f in spec["faults"]:
                rf = _sim_run(spec, [f], f.incident_id)
                _, mf = compute_component_step_labels(rf, clean, rule=PRIMARY_LABEL_RULE)
                aff_by_inc[f.incident_id] = np.column_stack([mf[f"{c}_affected"][60:] for c in COMP_IDS])

        ys, yd, yv, rsn = compute_timestamp_pair_targets(aff_ab, aff_by_inc)
        new_ys[s:e] = ys
        new_yd[s:e] = yd
        new_yv[s:e] = yv
        new_rsn[s:e] = rsn

        # Record exact va_005 counterexample trace for audit verification
        if split_name == "val" and rid == "va_005":
            idx_02 = PAIR_LIST.index(("C0", "C2"))
            idx_05 = PAIR_LIST.index(("C0", "C5"))
            idx_25 = PAIR_LIST.index(("C2", "C5"))
            inc_a, inc_b = spec["faults"][0], spec["faults"][1]
            rows_315_335 = []
            for local_i, t_val in enumerate(ts_seg):
                if 314.0 <= t_val <= 335.0:
                    rows_315_335.append({
                        "t": float(t_val),
                        "old_c0_c2_same": int(old_ys[s + local_i, idx_02]),
                        "new_c0_c2_same": int(ys[local_i, idx_02]),
                        "new_c0_c2_diff": int(yd[local_i, idx_02]),
                        "new_c0_c5_same": int(ys[local_i, idx_05]),
                        "new_c2_c5_diff": int(yd[local_i, idx_25]),
                        "a_aff_c0": int(aff_by_inc[inc_a.incident_id][local_i, 0]),
                        "a_aff_c2": int(aff_by_inc[inc_a.incident_id][local_i, 2]),
                        "b_aff_c0": int(aff_by_inc[inc_b.incident_id][local_i, 0]),
                        "b_aff_c5": int(aff_by_inc[inc_b.incident_id][local_i, 5]),
                    })
            va_005_trace = {
                "incident_a": {"id": inc_a.incident_id, "type": inc_a.fault_type, "origin": inc_a.origin_component, "end_s": inc_a.end_s},
                "incident_b": {"id": inc_b.incident_id, "type": inc_b.fault_type, "origin": inc_b.origin_component, "end_s": inc_b.end_s},
                "window_314_335": rows_315_335,
            }

        # Track runs where any pair label changed
        n_chg = int(np.sum((old_ys[s:e] != ys) | (old_yd[s:e] != yd)))
        if n_chg > 0:
            changed_examples.append({"run_id": rid, "scenario_id": spec["scenario_id"], "changed_pair_steps": n_chg})

    same_to_diff = int(np.sum((old_ys == 1) & (new_yd == 1)))
    same_to_zero = int(np.sum((old_ys == 1) & (new_ys == 0) & (new_yd == 0) & (new_yv == 1)))
    same_to_ambig = int(np.sum((old_ys == 1) & (new_yv == 0)))
    diff_to_same = int(np.sum((old_yd == 1) & (new_ys == 1)))
    diff_to_ambig = int(np.sum((old_yd == 1) & (new_yv == 0)))
    total_ambig = int(np.sum(new_rsn == 3))
    total_cancel = int(np.sum(new_rsn == 4))

    # Count affected-and-glitch steps that also contain physical response
    aff_and_glitch = int(np.sum((old_yc == 1) & (y_glitch == 1)))
    aff_glitch_with_phys = int(np.sum((old_yc == 1) & (y_glitch == 1) & (y_phys_resp == 1)))

    # Per-pair independent-pair counts
    diff_by_pair = {f"{a}-{b}": int(np.sum(new_yd[:, i] == 1)) for i, (a, b) in enumerate(PAIR_LIST) if np.any(new_yd[:, i] == 1)}
    diff_by_run = {}
    for s, e in zip(starts, ends):
        c_d = int(np.sum(new_yd[s:e] == 1))
        if c_d > 0:
            diff_by_run[str(rids[s])] = c_d

    summary = {
        "split_name": split_name,
        "n_snapshots": n_rows,
        "n_pair_steps_total": int(n_rows * len(PAIR_LIST)),
        "old_same_pair_count": int(np.sum(old_ys == 1)),
        "new_same_pair_count": int(np.sum((new_ys == 1) & (new_yv == 1))),
        "old_diff_pair_count": int(np.sum(old_yd == 1)),
        "new_diff_pair_count": int(np.sum((new_yd == 1) & (new_yv == 1))),
        "changed_total_pair_steps": int(np.sum((old_ys != new_ys) | (old_yd != new_yd))),
        "transitions": {
            "old_same_to_new_diff": same_to_diff,
            "old_same_to_new_neither_valid": same_to_zero,
            "old_same_to_ambiguous_invalid": same_to_ambig,
            "old_diff_to_new_same": diff_to_same,
            "old_diff_to_ambiguous_invalid": diff_to_ambig,
        },
        "excluded_invalid_coverage": {
            "combined_only_ambiguous_pairs": total_ambig,
            "cancelled_in_combined_pairs": total_cancel,
            "total_invalid_pairs": int(np.sum(new_yv == 0)),
            "invalid_fraction": round(float(np.mean(new_yv == 0)), 6),
        },
        "diff_pair_by_component_pair": diff_by_pair,
        "diff_pair_by_run": diff_by_run,
        "changed_runs": changed_examples,
        "glitch_intersection": {
            "all_glitch_steps": int(np.sum(y_glitch == 1)),
            "affected_and_glitch_steps": aff_and_glitch,
            "affected_glitch_with_physical_response": aff_glitch_with_phys,
        },
    }
    if va_005_trace is not None:
        summary["va_005_trace"] = va_005_trace

    arrays = {
        "run_ids": rids.astype(str),
        "timestamp_s": ts_all,
        "y_comp": old_yc,
        "y_same": new_ys,
        "y_diff": new_yd,
        "y_valid": new_yv,
        "reason": new_rsn,
        "old_y_same": old_ys,
        "old_y_diff": old_yd,
        "y_all_origin": y_all_origin,
        "y_phys_origin": y_phys_origin,
        "y_glitch": y_glitch,
    }
    return arrays, summary


def main() -> None:
    OVERLAY_DIR.mkdir(parents=True, exist_ok=True)
    parent_manifest = json.loads(MANIFEST_OUT_PATH.read_text(encoding="utf-8"))

    checksums = {}
    split_summaries = {}
    for sn in ("train", "val"):
        print(f"Building timestamp-specific attribution_v2 overlay for {sn}...")
        arrs, summ = build_split_overlay(sn)
        out_path = OVERLAY_DIR / f"{sn}_attribution_v2.npz"
        np.savez_compressed(out_path, **arrs)
        checksums[out_path.name] = {
            "bytes": int(out_path.stat().st_size),
            "sha256": _sha256_file(out_path),
            "parent_dataset_hashes": {
                k: v["sha256"] for k, v in parent_manifest["splits"][sn]["files"].items()
            },
        }
        split_summaries[sn] = summ
        print(
            f"  [{sn}] old_same={summ['old_same_pair_count']} -> new_same={summ['new_same_pair_count']} | "
            f"old_diff={summ['old_diff_pair_count']} -> new_diff={summ['new_diff_pair_count']} | "
            f"changed={summ['changed_total_pair_steps']} | invalid={summ['excluded_invalid_coverage']['total_invalid_pairs']}"
        )

    (OVERLAY_DIR / "CHECKSUMS.json").write_text(json.dumps(checksums, indent=2), encoding="utf-8")
    payload = {
        "schema_version": "1.0",
        "attribution_version": ATTRIBUTION_VERSION,
        "parent_dataset_version": "virtual_factory_v1",
        "locked_test_overlay_generated": False,
        "locked_test_note": (
            "Frozen algorithm ready for single final-evaluation generation once authorized. "
            "No locked_test telemetry or labels were read here."
        ),
        "primary_label_rule": PRIMARY_LABEL_RULE,
        "files": checksums,
        "splits": split_summaries,
    }
    OVERLAY_SUMMARY_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Saved overlay summary: {OVERLAY_SUMMARY_PATH}")


if __name__ == "__main__":
    main()
