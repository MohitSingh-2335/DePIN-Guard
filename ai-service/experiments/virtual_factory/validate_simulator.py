"""Reproducible validation runner and plot generator for the virtual factory simulator.

Runs bounded 600-second scenarios with paired fault-free counterfactual runs
(matching seed, initial regime, and schedule), checks mass balance and physical
bounds, saves a JSON summary under `ai-service/experiments/results/`, and writes
representative PNG plots under `Final_Report/virtual_factory_plots/` (gitignored).
"""

import json
import sys
from pathlib import Path
from typing import Dict, List

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[3]
EXPERIMENTS_DIR = REPO_ROOT / "ai-service" / "experiments"
if str(EXPERIMENTS_DIR) not in sys.path:
    sys.path.insert(0, str(EXPERIMENTS_DIR))

from virtual_factory import (
    COMPONENT_SCHEMA,
    EDGE_LIST,
    FIXED_FUTURE_SPLIT_PROTOCOL,
    FaultSpec,
    OpenFeedCoolingSimulator,
    compute_paired_affected_timeline,
)

SUMMARY_PATH = EXPERIMENTS_DIR / "results" / "virtual_factory_validation_summary.json"
PLOT_DIR = REPO_ROOT / "Final_Report" / "virtual_factory_plots"


def build_scenarios() -> List[dict]:
    """Define representative dev scenarios (none use reserved locked_test seeds 3000-3099)."""
    return [
        {
            "scenario_id": "normal_nominal",
            "description": "Steady nominal operation (no injected fault).",
            "seed": 100,
            "duration_s": 600.0,
            "initial_regime": "nominal",
            "regime_schedule": None,
            "faults": [],
            "split_role": "dev",
        },
        {
            "scenario_id": "regime_shift",
            "description": "Smooth normal transitions: idle -> nominal -> high_load -> nominal.",
            "seed": 101,
            "duration_s": 600.0,
            "initial_regime": "idle",
            "regime_schedule": [(150.0, "nominal"), (320.0, "high_load"), (480.0, "nominal")],
            "faults": [],
            "split_role": "dev",
        },
        {
            "scenario_id": "isolated_bearing_wear",
            "description": "Gradual bearing wear on C2 Feed_Pump (vibration + extra motor current).",
            "seed": 102,
            "duration_s": 600.0,
            "initial_regime": "nominal",
            "regime_schedule": None,
            "faults": [FaultSpec("INC_01", "bearing_wear", "C2", 180.0, 360.0, 0.8, ramp_s=20.0)],
            "split_role": "dev",
        },
        {
            "scenario_id": "shared_power_sag",
            "description": "Shared upstream 18% voltage sag on C0 Power_Bus feeding C2 and C5.",
            "seed": 103,
            "duration_s": 600.0,
            "initial_regime": "nominal",
            "regime_schedule": None,
            "faults": [FaultSpec("INC_02", "power_sag", "C0", 180.0, 360.0, 0.18)],
            "split_role": "dev",
        },
        {
            "scenario_id": "cascade_valve_stuck",
            "description": "Control valve C3 jammed at 25% opening, cascading to C2, C4, and C5.",
            "seed": 104,
            "duration_s": 600.0,
            "initial_regime": "nominal",
            "regime_schedule": None,
            "faults": [FaultSpec("INC_03", "valve_stuck_closed", "C3", 180.0, 360.0, 0.25)],
            "split_role": "dev",
        },
        {
            "scenario_id": "simultaneous_independent",
            "description": "Overlapping independent faults on C2 (bearing_wear) and C5 (hx_fouling).",
            "seed": 105,
            "duration_s": 600.0,
            "initial_regime": "nominal",
            "regime_schedule": None,
            "faults": [
                FaultSpec("INC_04A", "bearing_wear", "C2", 160.0, 340.0, 0.7, ramp_s=15.0),
                FaultSpec("INC_04B", "hx_fouling", "C5", 220.0, 400.0, 0.65, ramp_s=20.0),
            ],
            "split_role": "dev",
        },
        {
            "scenario_id": "sensor_flatline_glitch",
            "description": "Observation-only flatline on C4.temp_c while latent vessel stays normal.",
            "seed": 106,
            "duration_s": 600.0,
            "initial_regime": "nominal",
            "regime_schedule": None,
            "faults": [FaultSpec("INC_05", "sensor_flatline", "C4", 200.0, 300.0, 0.0, target_sensor="temp_c")],
            "split_role": "dev",
        },
        {
            "scenario_id": "sensor_spike_glitch",
            "description": "Observation-only +1.2 bar spike on C2.discharge_bar while latent pump stays normal.",
            "seed": 107,
            "duration_s": 600.0,
            "initial_regime": "nominal",
            "regime_schedule": None,
            "faults": [FaultSpec("INC_06", "sensor_spike", "C2", 220.0, 223.0, 1.2, target_sensor="discharge_bar")],
            "split_role": "dev",
        },
        {
            "scenario_id": "heldout_vessel_leak_check",
            "description": "Mechanical sanity check of held-out vessel_leak on isolated dev seed 999 (outside locked_test 3000-3099).",
            "seed": 999,
            "duration_s": 600.0,
            "initial_regime": "nominal",
            "regime_schedule": None,
            "faults": [FaultSpec("INC_HO", "vessel_leak", "C4", 180.0, 330.0, 2.0, ramp_s=10.0)],
            "split_role": "dev_heldout_check",
        },
    ]


def _bounds_summary(df) -> Dict[str, dict]:
    cols = ["C1.level_m", "C2.flow_lps", "C2.discharge_bar", "C3.valve_pos_pct", "C4.level_m", "C4.temp_c", "C5.outlet_temp_c", "C0.bus_voltage_v", "C0.total_current_a"]
    return {
        c: {"min": round(float(df[c].min()), 4), "max": round(float(df[c].max()), 4), "mean": round(float(df[c].mean()), 4)}
        for c in cols
    }


def plot_topology(out_path: Path) -> None:
    fig, ax = plt.subplots(figsize=(11.5, 5.2))
    ax.set_xlim(0, 12)
    ax.set_ylim(0, 5.6)
    ax.axis("off")

    nodes = {
        "C0": (5.2, 4.1, 2.4, 0.95, "#FFF3CD", "#B78103", "C0: Power_Bus\nbus_voltage_v (V)\ntotal_current_a (A)"),
        "C1": (0.3, 1.85, 1.9, 1.05, "#E8F4FD", "#1B6CA8", "C1: Supply_Tank\nlevel_m (m)\ninflow_lps (L/s)"),
        "C2": (2.65, 1.85, 1.95, 1.15, "#E8F4FD", "#1B6CA8", "C2: Feed_Pump\nflow_lps, discharge_bar\ncurrent_a, vibration_mms"),
        "C3": (5.05, 1.85, 1.95, 1.10, "#E8F4FD", "#1B6CA8", "C3: Control_Valve\nvalve_pos_pct (%)\noutlet_bar, delta_p_bar"),
        "C4": (7.45, 1.85, 1.95, 1.10, "#E8F4FD", "#1B6CA8", "C4: Process_Vessel\nlevel_m (m)\ntemp_c (C), outflow_lps"),
        "C5": (9.85, 1.85, 1.9, 1.10, "#E8F4FD", "#1B6CA8", "C5: Cooling_Unit\noutlet_temp_c (C)\ncoolant_flow_lps, current_a"),
    }

    for _, (x, y, w, h, fc, ec, label) in nodes.items():
        box = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.08,rounding_size=0.12", facecolor=fc, edgecolor=ec, linewidth=1.6)
        ax.add_patch(box)
        ax.text(x + w / 2, y + h / 2, label, ha="center", va="center", fontsize=8.0, color="#1A202C", linespacing=1.35)

    # Fluid edges
    for src, dst in [("C1", "C2"), ("C2", "C3"), ("C3", "C4"), ("C4", "C5")]:
        sx, sy, sw, sh = nodes[src][:4]
        dx, dy, dw, dh = nodes[dst][:4]
        ax.add_patch(FancyArrowPatch((sx + sw + 0.08, sy + sh / 2), (dx - 0.08, dy + dh / 2), arrowstyle="-|>", mutation_scale=14, color="#1B6CA8", linewidth=1.9))

    # Electrical edges
    c0x, c0y, c0w, _ = nodes["C0"][:4]
    c2x, c2y, c2w, c2h = nodes["C2"][:4]
    c5x, c5y, c5w, c5h = nodes["C5"][:4]
    ax.add_patch(FancyArrowPatch((c0x + 0.5, c0y - 0.08), (c2x + c2w / 2, c2y + c2h + 0.08), arrowstyle="-|>", mutation_scale=14, color="#B78103", linewidth=1.8, linestyle="--", connectionstyle="arc3,rad=0.08"))
    ax.add_patch(FancyArrowPatch((c0x + c0w - 0.4, c0y - 0.08), (c5x + c5w / 2, c5y + c5h + 0.08), arrowstyle="-|>", mutation_scale=14, color="#B78103", linewidth=1.8, linestyle="--", connectionstyle="arc3,rad=-0.10"))

    # Control edge C4 -> C3 (underneath)
    c3x, c3y, c3w, _ = nodes["C3"][:4]
    c4x, c4y, c4w, _ = nodes["C4"][:4]
    ax.add_patch(FancyArrowPatch((c4x + c4w / 2, c4y - 0.08), (c3x + c3w / 2, c3y - 0.08), arrowstyle="-|>", mutation_scale=14, color="#2F855A", linewidth=1.8, linestyle=":", connectionstyle="arc3,rad=-0.45"))
    ax.text((c3x + c3w / 2 + c4x + c4w / 2) / 2, 0.92, "PI level feedback (control)", ha="center", va="center", fontsize=8.0, color="#2F855A")

    # External boundary markers (open process — no return loop)
    ax.text(0.15, 2.38, "External\nfeed", ha="right", va="center", fontsize=7.5, color="#4A5568")
    ax.text(11.9, 2.38, "Discharge\n(open)", ha="left", va="center", fontsize=7.5, color="#4A5568")

    # Legend
    legend_handles = [
        plt.Line2D([0], [0], color="#1B6CA8", lw=2.0, label="Fluid dependency (C1->C2->C3->C4->C5)"),
        plt.Line2D([0], [0], color="#B78103", lw=2.0, ls="--", label="Electrical supply (C0->C2, C0->C5)"),
        plt.Line2D([0], [0], color="#2F855A", lw=2.0, ls=":", label="Control feedback (C4->C3 PI loop)"),
    ]
    ax.legend(handles=legend_handles, loc="lower center", ncol=3, frameon=False, fontsize=8.2, bbox_to_anchor=(0.5, 0.01))
    ax.set_title("DePIN-Guard Minimal Virtual Factory: 6-Component Open Feed-and-Cooling Process (17 Sensors, 7 Edges)", fontsize=10.5, fontweight="bold", pad=10)
    fig.tight_layout()
    fig.savefig(out_path, dpi=150)
    plt.close(fig)


def plot_normal_and_regime(runs: Dict[str, dict], out_path: Path) -> None:
    norm = runs["normal_nominal"]["fault"]["telemetry"]
    reg = runs["regime_shift"]["fault"]["telemetry"]
    ts = norm["timestamp_s"].to_numpy()

    fig, axes = plt.subplots(2, 2, figsize=(11, 6.2), sharex=True)
    panels = [
        ("C2.flow_lps", "Pump Flow (L/s)", axes[0, 0]),
        ("C4.level_m", "Process Vessel Level (m)", axes[0, 1]),
        ("C4.temp_c", "Process Vessel Temp (C)", axes[1, 0]),
        ("C5.outlet_temp_c", "Cooler Outlet Temp (C)", axes[1, 1]),
    ]
    for col, ylabel, ax in panels:
        ax.plot(ts, norm[col], label="normal_nominal (seed 100)", color="#2B6CB0", lw=1.2, alpha=0.85)
        ax.plot(ts, reg[col], label="regime_shift (idle->nom->high->nom)", color="#D69E2E", lw=1.2, alpha=0.9)
        for sw in (150, 320, 480):
            ax.axvline(sw, color="#718096", ls=":", lw=0.9)
        ax.set_ylabel(ylabel, fontsize=9)
        ax.grid(alpha=0.25)
    axes[0, 0].legend(fontsize=8, loc="upper left")
    axes[1, 0].set_xlabel("Time (s)")
    axes[1, 1].set_xlabel("Time (s)")
    fig.suptitle("Normal Operation vs Smooth Legitimate Regime Transitions (No Faults Injected)", fontsize=11, fontweight="bold")
    fig.tight_layout()
    fig.savefig(out_path, dpi=150)
    plt.close(fig)


def plot_shared_and_isolated(runs: Dict[str, dict], out_path: Path) -> None:
    sag_f = runs["shared_power_sag"]["fault"]["telemetry"]
    sag_c = runs["shared_power_sag"]["clean"]["telemetry"]
    iso_f = runs["isolated_bearing_wear"]["fault"]["telemetry"]
    iso_c = runs["isolated_bearing_wear"]["clean"]["telemetry"]
    ts = sag_f["timestamp_s"].to_numpy()

    fig, axes = plt.subplots(3, 2, figsize=(11.5, 7.6), sharex=True)
    # Left: shared power sag
    left = [
        ("C0.bus_voltage_v", "C0 Bus Voltage (V)"),
        ("C2.flow_lps", "C2 Pump Flow (L/s)"),
        ("C5.coolant_flow_lps", "C5 Coolant Flow (L/s)"),
    ]
    for r, (col, ylabel) in enumerate(left):
        ax = axes[r, 0]
        ax.axvspan(180, 360, color="#FED7D7", alpha=0.55, label="Injected fault [180, 360)s")
        ax.plot(ts, sag_c[col], color="#4A5568", lw=1.0, ls="--", label="Paired clean")
        ax.plot(ts, sag_f[col], color="#C53030", lw=1.2, label="Faulted")
        ax.set_ylabel(ylabel, fontsize=8.5)
        ax.grid(alpha=0.25)
    axes[0, 0].set_title("Shared Upstream Disturbance: C0 Power Sag (18%)", fontsize=10, fontweight="bold")
    axes[0, 0].legend(fontsize=7.5, loc="lower left")

    # Right: isolated bearing wear
    right = [
        ("C2.vibration_mms", "C2 Vibration (mm/s)"),
        ("C0.total_current_a", "C0 Total Current (A, Kirchhoff sum)"),
        ("C4.temp_c", "C4 Vessel Temp (C, unaffected)"),
    ]
    for r, (col, ylabel) in enumerate(right):
        ax = axes[r, 1]
        ax.axvspan(180, 360, color="#FEEBC8", alpha=0.65, label="Injected fault [180, 360)s")
        ax.plot(ts, iso_c[col], color="#4A5568", lw=1.0, ls="--", label="Paired clean")
        ax.plot(ts, iso_f[col], color="#B7791F", lw=1.2, label="Faulted")
        ax.set_ylabel(ylabel, fontsize=8.5)
        ax.grid(alpha=0.25)
    axes[0, 1].set_title("Isolated Fault: C2 Bearing Wear (20s ramp)", fontsize=10, fontweight="bold")
    axes[0, 1].legend(fontsize=7.5, loc="upper left")

    axes[2, 0].set_xlabel("Time (s)")
    axes[2, 1].set_xlabel("Time (s)")
    fig.tight_layout()
    fig.savefig(out_path, dpi=150)
    plt.close(fig)


def plot_cascade(runs: Dict[str, dict], out_path: Path) -> None:
    entry = runs["cascade_valve_stuck"]
    f_lat = entry["fault"]["ground_truth"]["true_latent_state"]
    c_lat = entry["clean"]["ground_truth"]["true_latent_state"]
    tl = entry["timeline"]["components"]
    ts = f_lat["timestamp_s"].to_numpy()

    fig, axes = plt.subplots(4, 1, figsize=(10.5, 8.2), sharex=True)
    rows = [
        ("C3", "C3.valve_pos_pct", "C3 Valve Pos (%)"),
        ("C2", "C2.discharge_bar", "C2 Disch. Press (bar)"),
        ("C4", "C4.temp_c", "C4 Vessel Temp (C)"),
        ("C5", "C5.outlet_temp_c", "C5 Cooler Out (C)"),
    ]
    for ax, (cid, col, ylabel) in zip(axes, rows):
        ax.axvspan(180, 360, color="#FED7D7", alpha=0.45, label="Valve stuck [180, 360)s")
        ax.plot(ts, c_lat[col], color="#4A5568", lw=1.2, ls="--", label="Paired clean latent")
        ax.plot(ts, f_lat[col], color="#9B2C2C", lw=1.5, label="Faulted latent")
        first_s = tl[cid]["first_affected_s"]
        if first_s is not None:
            delay = tl[cid]["delay_from_injection_s"]
            ax.axvline(first_s, color="#2B6CB0", lw=1.4, ls="-.")
            ax.text(first_s + 4, ax.get_ylim()[0] + 0.80 * (ax.get_ylim()[1] - ax.get_ylim()[0]), f"{cid} onset {first_s:.0f}s (+{delay:.0f}s)", fontsize=8.0, color="#2B6CB0")
        ax.set_ylabel(ylabel, fontsize=9)
        ax.grid(alpha=0.25)
    axes[0].legend(fontsize=8, loc="lower right")
    axes[3].set_xlabel("Time (s)")
    fig.suptitle("Cascading Propagation: C3 Valve Stuck Closed (25%) — Paired Latent Counterfactual", fontsize=11, fontweight="bold")
    fig.tight_layout()
    fig.savefig(out_path, dpi=150)
    plt.close(fig)


def plot_simultaneous_and_glitches(runs: Dict[str, dict], out_path: Path) -> None:
    sim_f = runs["simultaneous_independent"]["fault"]["telemetry"]
    sim_c = runs["simultaneous_independent"]["clean"]["telemetry"]
    fl_f = runs["sensor_flatline_glitch"]["fault"]["telemetry"]
    fl_lat = runs["sensor_flatline_glitch"]["fault"]["ground_truth"]["true_latent_state"]
    sp_f = runs["sensor_spike_glitch"]["fault"]["telemetry"]
    sp_lat = runs["sensor_spike_glitch"]["fault"]["ground_truth"]["true_latent_state"]
    ts = sim_f["timestamp_s"].to_numpy()

    fig, axes = plt.subplots(2, 2, figsize=(11.5, 6.2), sharex=True)
    # Simultaneous C2 + C5
    axes[0, 0].axvspan(160, 340, color="#FEEBC8", alpha=0.6, label="INC_04A C2 [160, 340)s")
    axes[0, 0].plot(ts, sim_c["C2.vibration_mms"], color="#4A5568", ls="--", lw=1.0, label="Clean")
    axes[0, 0].plot(ts, sim_f["C2.vibration_mms"], color="#B7791F", lw=1.2, label="Faulted")
    axes[0, 0].set_ylabel("C2 Vibration (mm/s)")
    axes[0, 0].set_title("Simultaneous Fault A: C2 Bearing Wear (INC_04A)", fontsize=9.5, fontweight="bold")
    axes[0, 0].legend(fontsize=7.5)
    axes[0, 0].grid(alpha=0.25)

    axes[1, 0].axvspan(220, 400, color="#E9D8FD", alpha=0.6, label="INC_04B C5 [220, 400)s")
    axes[1, 0].plot(ts, sim_c["C5.outlet_temp_c"], color="#4A5568", ls="--", lw=1.0, label="Clean")
    axes[1, 0].plot(ts, sim_f["C5.outlet_temp_c"], color="#6B46C1", lw=1.2, label="Faulted")
    axes[1, 0].set_ylabel("C5 Outlet Temp (C)")
    axes[1, 0].set_title("Simultaneous Fault B: C5 HX Fouling (INC_04B)", fontsize=9.5, fontweight="bold")
    axes[1, 0].legend(fontsize=7.5)
    axes[1, 0].set_xlabel("Time (s)")
    axes[1, 0].grid(alpha=0.25)

    # Sensor glitches vs latent state
    axes[0, 1].axvspan(200, 300, color="#C6F6D5", alpha=0.55, label="Flatline [200, 300)s")
    axes[0, 1].plot(ts, fl_f["C4.temp_c"], color="#2F855A", lw=1.2, label="Observed (flatlined)")
    axes[0, 1].plot(ts, fl_lat["C4.temp_c"], color="#1A202C", ls="--", lw=1.2, label="True latent (normal)")
    axes[0, 1].set_ylabel("C4 Temp (C)")
    axes[0, 1].set_title("Sensor Malfunction: C4.temp_c Flatline vs Latent", fontsize=9.5, fontweight="bold")
    axes[0, 1].legend(fontsize=7.5)
    axes[0, 1].grid(alpha=0.25)

    axes[1, 1].axvspan(220, 223, color="#FEB2B2", alpha=0.8, label="Spike [220, 223)s")
    axes[1, 1].plot(ts, sp_f["C2.discharge_bar"], color="#C53030", lw=1.2, label="Observed (+1.2 bar)")
    axes[1, 1].plot(ts, sp_lat["C2.discharge_bar"], color="#1A202C", ls="--", lw=1.2, label="True latent (normal)")
    axes[1, 1].set_ylabel("C2 Disch. Press (bar)")
    axes[1, 1].set_title("Sensor Malfunction: C2.discharge_bar Spike vs Latent", fontsize=9.5, fontweight="bold")
    axes[1, 1].legend(fontsize=7.5)
    axes[1, 1].set_xlabel("Time (s)")
    axes[1, 1].grid(alpha=0.25)

    fig.tight_layout()
    fig.savefig(out_path, dpi=150)
    plt.close(fig)


def main() -> None:
    PLOT_DIR.mkdir(parents=True, exist_ok=True)
    SUMMARY_PATH.parent.mkdir(parents=True, exist_ok=True)

    runs: Dict[str, dict] = {}
    records = []
    for cfg in build_scenarios():
        sim_f = OpenFeedCoolingSimulator(
            seed=cfg["seed"],
            initial_regime=cfg["initial_regime"],
            regime_schedule=cfg["regime_schedule"],
            faults=cfg["faults"],
        )
        sim_c = OpenFeedCoolingSimulator(
            seed=cfg["seed"],
            initial_regime=cfg["initial_regime"],
            regime_schedule=cfg["regime_schedule"],
            faults=[],
        )
        rf = sim_f.simulate_run(cfg["duration_s"], f"run_{cfg['scenario_id']}", cfg["scenario_id"], split_role=cfg["split_role"])
        rc = sim_c.simulate_run(cfg["duration_s"], f"run_{cfg['scenario_id']}_clean", f"{cfg['scenario_id']}_clean", split_role=cfg["split_role"])

        gt = rf["ground_truth"]
        lat_f = gt["true_latent_state"]
        lat_c = rc["ground_truth"]["true_latent_state"]
        max_latent_diff = float(np.max(np.abs(lat_f.drop(columns=["timestamp_s"]).to_numpy() - lat_c.drop(columns=["timestamp_s"]).to_numpy())))

        timeline = compute_paired_affected_timeline(rf, rc) if cfg["faults"] else None
        runs[cfg["scenario_id"]] = {"fault": rf, "clean": rc, "timeline": timeline}

        rec = {
            "scenario_id": cfg["scenario_id"],
            "description": cfg["description"],
            "seed": cfg["seed"],
            "split_role": cfg["split_role"],
            "duration_s": cfg["duration_s"],
            "n_steps": gt["n_steps"],
            "incidents": gt["incidents"],
            "n_fault_steps": int(sum(gt["is_fault_step"])),
            "n_sensor_glitch_steps": len(gt["sensor_glitch_steps"]),
            "mass_balance_max_abs_err_tank1_m3": gt["mass_balance_max_abs_err_tank1_m3"],
            "mass_balance_max_abs_err_tank2_m3": gt["mass_balance_max_abs_err_tank2_m3"],
            "max_latent_diff_vs_clean": round(max_latent_diff, 8),
            "latent_bounds": _bounds_summary(lat_f),
            "affected_timeline": timeline,
        }
        records.append(rec)

        print(
            f"[{cfg['scenario_id']}] m1={gt['mass_balance_max_abs_err_tank1_m3']:.2e} m3 "
            f"m2={gt['mass_balance_max_abs_err_tank2_m3']:.2e} m3 "
            f"h2=[{lat_f['C4.level_m'].min():.3f}, {lat_f['C4.level_m'].max():.3f}]m "
            f"T2=[{lat_f['C4.temp_c'].min():.2f}, {lat_f['C4.temp_c'].max():.2f}]C "
            f"Tout=[{lat_f['C5.outlet_temp_c'].min():.2f}, {lat_f['C5.outlet_temp_c'].max():.2f}]C "
            f"max_lat_diff={max_latent_diff:.2e}"
        )
        if timeline:
            for cid, info in timeline["components"].items():
                if info["affected"] or info["peak_sigma_ratio"] >= 0.5:
                    print(
                        f"   {cid}: affected={info['affected']} first={info['first_affected_s']} "
                        f"delay={info['delay_from_injection_s']} last={info['last_affected_s']} "
                        f"rec={info['recovery_after_end_s']} peak={info['peak_sigma_ratio']}x ({info['peak_sensor']})"
                    )

    # Timestep convergence probe (fixed-step Euler stability across dt in {0.5, 1.0, 2.0}s)
    dt_convergence = []
    for dt_s in (0.5, 1.0, 2.0):
        probe_sim = OpenFeedCoolingSimulator(
            seed=104,
            dt_s=dt_s,
            faults=[FaultSpec("INC_03", "valve_stuck_closed", "C3", 180.0, 360.0, 0.25)],
        )
        pr = probe_sim.simulate_run(600.0, f"dt_probe_{dt_s}", "cascade_valve_stuck", split_role="dev")
        plat = pr["ground_truth"]["true_latent_state"]
        dt_convergence.append({
            "dt_s": dt_s,
            "n_steps": pr["ground_truth"]["n_steps"],
            "h2_end_m": round(float(plat["C4.level_m"].iloc[-1]), 5),
            "t2_peak_c": round(float(plat["C4.temp_c"].max()), 4),
            "t2_end_c": round(float(plat["C4.temp_c"].iloc[-1]), 4),
            "max_mass_err_tank2_m3": pr["ground_truth"]["mass_balance_max_abs_err_tank2_m3"],
        })

    # Post-fault 900s recovery probe (checks damped settling beyond 600s for slow tank/thermal states)
    recovery_probe = []
    for sname, sseed, sfault in [
        ("shared_power_sag", 103, FaultSpec("INC_02", "power_sag", "C0", 180.0, 360.0, 0.18)),
        ("cascade_valve_stuck", 104, FaultSpec("INC_03", "valve_stuck_closed", "C3", 180.0, 360.0, 0.25)),
        ("heldout_vessel_leak_check", 999, FaultSpec("INC_HO", "vessel_leak", "C4", 180.0, 330.0, 2.0, ramp_s=10.0)),
    ]:
        rf9 = OpenFeedCoolingSimulator(seed=sseed, faults=[sfault]).simulate_run(900.0, f"{sname}_900", sname, split_role="dev")
        rc9 = OpenFeedCoolingSimulator(seed=sseed, faults=[]).simulate_run(900.0, f"{sname}_900_c", sname, split_role="dev")
        lf9 = rf9["ground_truth"]["true_latent_state"]
        lc9 = rc9["ground_truth"]["true_latent_state"]
        recovery_probe.append({
            "scenario_id": sname,
            "duration_s": 900.0,
            "peak_abs_dh2_m": round(float((lf9["C4.level_m"] - lc9["C4.level_m"]).abs().max()), 4),
            "end_dh2_m": round(float(lf9["C4.level_m"].iloc[-1] - lc9["C4.level_m"].iloc[-1]), 4),
            "end_dt2_c": round(float(lf9["C4.temp_c"].iloc[-1] - lc9["C4.temp_c"].iloc[-1]), 3),
            "end_dvalve_pct": round(float(lf9["C3.valve_pos_pct"].iloc[-1] - lc9["C3.valve_pos_pct"].iloc[-1]), 2),
        })

    # Save JSON summary (no raw large CSVs committed)
    summary = {
        "schema_version": "1.0",
        "simulator": "OpenFeedCoolingSimulator",
        "components_count": len(COMPONENT_SCHEMA),
        "sensors_count": sum(len(c["sensors"]) for c in COMPONENT_SCHEMA.values()),
        "directed_edges_count": len(EDGE_LIST),
        "future_split_protocol": FIXED_FUTURE_SPLIT_PROTOCOL,
        "locked_test_generated": False,
        "dt_convergence_valve_stuck": dt_convergence,
        "recovery_probe_900s": recovery_probe,
        "scenarios": records,
    }
    SUMMARY_PATH.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    # Generate plots
    plot_topology(PLOT_DIR / "topology_diagram.png")
    plot_normal_and_regime(runs, PLOT_DIR / "normal_and_regime_shift.png")
    plot_shared_and_isolated(runs, PLOT_DIR / "shared_power_sag_and_isolated.png")
    plot_cascade(runs, PLOT_DIR / "cascade_valve_stuck_propagation.png")
    plot_simultaneous_and_glitches(runs, PLOT_DIR / "simultaneous_and_sensor_glitch.png")
    print(f"Saved summary: {SUMMARY_PATH}")
    print(f"Saved plots in: {PLOT_DIR}")


if __name__ == "__main__":
    main()
