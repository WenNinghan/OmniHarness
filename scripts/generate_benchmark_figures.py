"""Render print-native editorial benchmark figures (600 DPI, 194 mm) for OmniHarness.

Produces two publication-grade figures verified by the 5 hard pixel-level QA gates:
1. docs/assets/omniharness_ablation_benchmark.{png,svg}
   4-panel live paired ablation (Tier 2 9 multi-file repos + Research Split A/B).
2. docs/assets/omniharness_eval_overview.{png,svg}
   2-panel Tier 1 frozen 20-task benchmark progression (G4/G6) & G5 same-budget efficiency.

Run with any Python environment providing matplotlib and numpy (e.g., Anaconda/uv).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

for _env_key in ("TEMP", "TMP", "MPLCONFIGDIR"):
    _val = os.environ.get(_env_key)
    if _val:
        Path(_val).mkdir(parents=True, exist_ok=True)

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import editorial_style as es  # noqa: E402
import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.colors import ListedColormap  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402

ROOT = SCRIPT_DIR.parent
OUT_DIR = ROOT / "docs" / "assets"


def build_ablation_figure() -> None:
    """4-panel WRM editorial figure summarizing the 2026-12-08 live paired ablation."""
    es.apply_editorial_rc()
    fig = plt.figure(figsize=(194.0 * es.MM, 152.0 * es.MM))

    ax_a = fig.add_axes([0.078, 0.565, 0.375, 0.305])
    ax_b = fig.add_axes([0.640, 0.545, 0.335, 0.325])
    ax_c = fig.add_axes([0.078, 0.095, 0.375, 0.315])
    ax_d = fig.add_axes([0.640, 0.095, 0.335, 0.315])

    legend_handles = [
        Patch(facecolor=es.C_SLATE, edgecolor="none", label="GLM-5.3-Flash (Single)"),
        Patch(facecolor=es.C_TEAL, edgecolor="none", label="GLM-5.4 (Single)"),
        Patch(facecolor=es.C_BURGUNDY, edgecolor="none", label="OmniHarness (Flash -> Pro)"),
    ]
    fig.legend(
        handles=legend_handles,
        loc="upper center",
        bbox_to_anchor=(0.51, 0.992),
        ncol=3,
        frameon=False,
        fontsize=9.2,
        columnspacing=1.5,
        handlelength=1.4,
    )

    # ------------------------------------------------------------------
    # (a) Overall pass rates across Tier 2 Repos, Hidden Groups & Research
    # ------------------------------------------------------------------
    es.style_panel_tinted(ax_a, grid_axis="y")
    es.add_panel_header(ax_a, "a", "Paired ablation pass rates", x_title=0.11, y=1.04)

    x_a = np.arange(3)
    w_a = 0.25
    flash_a = [44.4, 44.4, 57.1]
    pro_a = [66.7, 93.3, 71.4]
    harness_a = [66.7, 91.1, 71.4]

    for idx, (vals, col) in enumerate(
        zip([flash_a, pro_a, harness_a], [es.C_SLATE, es.C_TEAL, es.C_BURGUNDY], strict=True)
    ):
        offset = (idx - 1) * w_a
        ax_a.bar(x_a + offset, vals, width=w_a, color=col, edgecolor="white", linewidth=0.5, zorder=3)
        for gx, v in zip(x_a, vals, strict=True):
            ax_a.text(
                gx + offset,
                v + 2.6,
                f"{v:.0f}",
                ha="center",
                va="bottom",
                fontsize=9.0,
                color=col,
            )

    ax_a.text(
        0.98,
        0.96,
        "0 Split-C contact",
        transform=ax_a.transAxes,
        ha="right",
        va="top",
        fontsize=9.0,
        color=es.REF_LINE,
    )
    ax_a.set_xticks(x_a)
    ax_a.set_xticklabels(["Tier 2\nRepos (9)", "Hidden\nGroups (45)", "Research\nA/B (7)"], fontsize=9.0)
    ax_a.set_ylim(0, 126)
    ax_a.set_yticks([0, 25, 50, 75, 100])
    ax_a.set_ylabel("Pass rate (%)", fontsize=10.0)

    # ------------------------------------------------------------------
    # (b) Per-Repo Hidden Acceptance Matrix (9 repos x 3 arms, /5 groups)
    # ------------------------------------------------------------------
    es.style_panel_clean_heatmap(ax_b)
    es.add_panel_header(ax_b, "b", "Per-repo hidden groups (/5)", x_title=0.125, y=1.04)

    repo_rows = [
        ("Low Intervals (Py)", 5, 5, 3),
        ("Low Duration (Py)", 5, 5, 5),
        ("Low Money (TS)", 5, 5, 5),
        ("Med Config (Py)", 0, 5, 5),
        ("Med Orders (Py)", 0, 5, 5),
        ("Med Cache (TS)", 0, 4, 5),
        ("High Import (Py)", 0, 5, 5),
        ("High Migr. (Py)", 0, 4, 4),
        ("High Report (TS)", 5, 4, 4),
    ]
    mat = np.array([[r[1], r[2], r[3]] for r in repo_rows], dtype=int)
    wine_6 = ListedColormap(["#FBF9FA", "#F5EAEE", "#E6CCD5", "#CE99AB", "#A65A76", "#69253F"])
    ax_b.imshow(mat, cmap=wine_6, aspect="auto", vmin=0, vmax=5)

    for r_idx in range(len(repo_rows)):
        for c_idx in range(3):
            val = int(mat[r_idx, c_idx])
            txt_col = "white" if val >= 4 else es.INK
            cell_txt = f"{val}/5"
            if r_idx == 5 and c_idx == 2:
                cell_txt = "5/5*"
            ax_b.text(c_idx, r_idx, cell_txt, ha="center", va="center", fontsize=9.0, color=txt_col)

    ax_b.set_xticks([0, 1, 2])
    ax_b.set_xticklabels(["Flash", "Pro", "Harness"], fontsize=9.2)
    ax_b.set_yticks(range(len(repo_rows)))
    ax_b.set_yticklabels([r[0] for r in repo_rows], fontsize=9.0)
    ax_b.set_xticks(np.arange(-0.5, 3, 1), minor=True)
    ax_b.set_yticks(np.arange(-0.5, len(repo_rows), 1), minor=True)
    ax_b.grid(which="minor", color="white", linestyle="-", linewidth=1.4)
    ax_b.tick_params(which="minor", bottom=False, left=False)

    # ------------------------------------------------------------------
    # (c) Tier 2 Accuracy vs. Wall-Clock Latency (Honest Bottleneck View)
    # ------------------------------------------------------------------
    es.style_panel_tinted(ax_c, grid_axis="both")
    es.add_panel_header(ax_c, "c", "Tier 2 accuracy vs. latency", x_title=0.11, y=1.04)

    pts = [
        ("Pro Single\n(93.3%, 129 s)", 128.6, 93.3, es.C_TEAL, "D", (420.0, 96.0), "left"),
        ("Flash Single\n(44.4%, 5 timeouts)", 745.4, 44.4, es.C_SLATE, "o", (880.0, 25.0), "left"),
        ("Harness Flash->Pro\n(91.1%, 6x timeout drag)", 1681.4, 91.1, es.C_BURGUNDY, "s", (1850.0, 48.0), "right"),
    ]
    ax_c.plot([745.4, 1681.4], [44.4, 91.1], color=es.STEM_ROSE, ls="--", lw=1.25, zorder=2)
    ax_c.text(1140.0, 74.5, "+46.7 pp", fontsize=9.0, color=es.C_BURGUNDY, ha="right", va="bottom")

    for lbl, px, py, col, mk, (tx, ty), ha_mode in pts:
        ax_c.scatter([px], [py], s=58, color=col, marker=mk, edgecolors="white", linewidths=0.8, zorder=5)
        ax_c.annotate(
            lbl,
            xy=(px, py),
            xytext=(tx, ty),
            fontsize=9.0,
            color=col,
            ha=ha_mode,
            va="center",
            arrowprops={"arrowstyle": "-", "color": col, "lw": 0.8, "shrinkA": 2, "shrinkB": 4},
        )

    ax_c.set_xlim(0, 1900)
    ax_c.set_ylim(10, 112)
    ax_c.set_xticks([0, 500, 1000, 1500])
    ax_c.set_yticks([25, 50, 75, 100])
    ax_c.set_xlabel("Total wall-clock time (s, 9 repos)", fontsize=9.6)
    ax_c.set_ylabel("Hidden groups passed (%)", fontsize=9.8)

    # ------------------------------------------------------------------
    # (d) Tier 2 Hidden-Group Accuracy by Difficulty Tier
    # ------------------------------------------------------------------
    es.style_panel_horizontal(ax_d)
    es.add_panel_header(ax_d, "d", "Tier 2 groups by difficulty", x_title=0.125, y=1.04)

    tiers = ["High (15)", "Medium (15)", "Low (15)"]
    # Values ordered bottom->top: High, Medium, Low
    t_flash = [33.3, 0.0, 100.0]
    t_pro = [86.7, 93.3, 100.0]
    t_harness = [86.7, 100.0, 86.7]

    y_d = np.arange(len(tiers))
    ax_d.axhspan(0 - 0.42, 0 + 0.42, color=es.ROW_STRIPE, lw=0, zorder=0)
    ax_d.axhspan(1 - 0.42, 1 + 0.42, color=es.HERO_WASH, lw=0, zorder=0)

    h_d = 0.24
    ax_d.barh(y_d + h_d, t_flash, height=h_d, color=es.C_SLATE, edgecolor="none", zorder=3)
    ax_d.barh(y_d, t_pro, height=h_d, color=es.C_TEAL, edgecolor="none", zorder=3)
    ax_d.barh(y_d - h_d, t_harness, height=h_d, color=es.C_BURGUNDY, edgecolor="none", zorder=3)

    for i in range(len(tiers)):
        for v, dy, col in [
            (t_flash[i], h_d, es.C_SLATE),
            (t_pro[i], 0.0, es.C_TEAL),
            (t_harness[i], -h_d, es.C_BURGUNDY),
        ]:
            ax_d.text(
                v + 2.5,
                y_d[i] + dy,
                f"{v:.0f}%",
                va="center",
                ha="left",
                fontsize=9.0,
                color=col if v > 0 else es.INK,
            )

    ax_d.set_yticks(y_d)
    ax_d.set_yticklabels(tiers, fontsize=9.2)
    ax_d.set_ylim(-0.55, 2.55)
    ax_d.set_xlim(0, 126)
    ax_d.set_xticks([0, 25, 50, 75, 100])
    ax_d.set_xlabel("Hidden group accuracy (%)", fontsize=9.8)

    es.save_editorial_figure(
        fig,
        OUT_DIR / "omniharness_ablation_benchmark.png",
        formats=("png", "svg"),
        min_pt=9.0,
        dpi=600,
        width_range_mm=(180.0, 200.5),
    )


def build_tier1_and_g5_figure() -> None:
    """2-panel WRM editorial figure for Tier 1 20-task RC1/G6 & G5 same-budget efficiency."""
    es.apply_editorial_rc()
    fig = plt.figure(figsize=(194.0 * es.MM, 90.0 * es.MM))

    ax_a = fig.add_axes([0.075, 0.165, 0.395, 0.665])
    ax_b = fig.add_axes([0.655, 0.165, 0.320, 0.665])

    # ------------------------------------------------------------------
    # (a) Tier 1 Frozen 20-Task Benchmark (Split A / B / Holdout C)
    # ------------------------------------------------------------------
    es.style_panel_tinted(ax_a, grid_axis="y")
    es.add_panel_header(ax_a, "a", "Tier 1 frozen 20-task benchmark", x_title=0.105, y=1.045)

    cats = ["Split A\n(8)", "Split B\n(12)", "Holdout C\n(12)", "All 20\nTasks"]
    x_a = np.arange(len(cats))
    w_a = 0.25

    base_vals = [50.0, 66.7, np.nan, np.nan]
    ds_rc1 = [75.0, 66.7, np.nan, np.nan]
    glm_rc1 = [100.0, 66.7, 66.7, 80.0]

    series = [
        ("GLM-5.3 Baseline", base_vals, es.C_SLATE, -w_a),
        ("DS-V4.1 RC1", ds_rc1, es.C_BLUE, 0.0),
        ("GLM-5.3 RC1 (Frozen)", glm_rc1, es.C_TEAL, w_a),
    ]
    for label, vals, col, dx in series:
        xs = [xi + dx for xi, v in zip(x_a, vals, strict=True) if not np.isnan(v)]
        ys = [v for v in vals if not np.isnan(v)]
        # Center single bars on Holdout C & All 20
        if label == "GLM-5.3 RC1 (Frozen)":
            xs = [0.0 + w_a, 1.0 + w_a, 2.0, 3.0]
        ax_a.bar(xs, ys, width=w_a, color=col, edgecolor="white", linewidth=0.5, label=label, zorder=3)
        for bx, by in zip(xs, ys, strict=True):
            ax_a.text(bx, by + 2.8, f"{by:.0f}", ha="center", va="bottom", fontsize=9.0, color=col)

    ax_a.text(
        0.98,
        0.96,
        "Py 100% | TS 100% | Var = 0",
        transform=ax_a.transAxes,
        ha="right",
        va="top",
        fontsize=9.0,
        color=es.REF_LINE,
    )
    ax_a.set_xticks(x_a)
    ax_a.set_xticklabels(cats, fontsize=9.0)
    ax_a.set_ylim(0, 128)
    ax_a.set_yticks([0, 25, 50, 75, 100])
    ax_a.set_ylabel("Pass rate (%)", fontsize=10.0)
    ax_a.legend(
        loc="upper center",
        bbox_to_anchor=(0.62, 1.24),
        ncol=3,
        frameon=False,
        fontsize=9.0,
        columnspacing=1.0,
        handlelength=1.2,
    )

    # ------------------------------------------------------------------
    # (b) G5 Same-Budget Strategy Comparison (Split B, 12 calls, 0 C-set)
    # ------------------------------------------------------------------
    es.style_panel_horizontal(ax_b)
    es.add_panel_header(ax_b, "b", "G5 same-budget tokens (Split B)", x_title=0.135, y=1.045)

    policies = [
        ("Baseline (DS-V4.1)", 2962, "0.0%", es.C_SLATE, False),
        ("UCB1 (c = 0.5)", 2631, "-11.2%", es.C_BLUE, False),
        ("Fixed Rule", 2466, "-16.7%", es.C_BRONZE, False),
        ("History Memory", 1070, "-63.9%", es.C_TEAL, False),
        ("Policy Memory", 1070, "-63.9%", es.C_BURGUNDY, True),
    ]
    n_p = len(policies)
    for idx, (_plbl, toks, delta, col, is_hero) in enumerate(policies):
        yp = n_p - 1 - idx
        if is_hero:
            ax_b.axhspan(yp - 0.42, yp + 0.42, color=es.HERO_WASH, lw=0, zorder=0)
        elif idx % 2 == 1:
            ax_b.axhspan(yp - 0.42, yp + 0.42, color=es.ROW_STRIPE, lw=0, zorder=0)
        ax_b.barh([yp], [toks], height=0.52, color=col, edgecolor="none", zorder=3)
        ax_b.text(
            toks + 95,
            yp,
            f"{toks:,} ({delta})",
            va="center",
            ha="left",
            fontsize=9.0,
            color=col if is_hero else es.INK,
        )

    ax_b.set_yticks(range(n_p))
    ax_b.set_yticklabels([p[0] for p in reversed(policies)], fontsize=9.0)
    ax_b.set_ylim(-0.55, n_p - 0.45)
    ax_b.set_xlim(0, 4450)
    ax_b.set_xticks([0, 1000, 2000, 3000])
    ax_b.set_xlabel("Effective tokens / success (lower is better)", fontsize=9.4)

    es.save_editorial_figure(
        fig,
        OUT_DIR / "omniharness_eval_overview.png",
        formats=("png", "svg"),
        min_pt=9.0,
        dpi=600,
        width_range_mm=(180.0, 200.5),
    )


def main() -> int:
    build_ablation_figure()
    build_tier1_and_g5_figure()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
