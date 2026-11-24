#!/usr/bin/env python3
"""Plot monthly Aire/Calder HPC usage by faculty and by user type.

Reads aggregate reports created by build_hpc_monthly_report_v2.py.
Real Slurm extracts and identifiable metadata are not needed.

Creates, for each system and grouping:
  - CPU-only and GPU allocated-hour line plots as shares of allocated hours
  - Capacity-share plots: group hours / maximum possible system hours
  - The same CPU/GPU plots in absolute allocated hours
  - Submitted jobs and adjusted unique submitters, as absolute counts

Examples (run inside the HPC Python virtual environment):
    python scripts/annual_report/plot_hpc_monthly_breakdowns.py
    python scripts/annual_report/plot_hpc_monthly_breakdowns.py --input ~/hpc-analysis-data/2026/annual_breakdown
    python scripts/annual_report/plot_hpc_monthly_breakdowns.py --resources-only
    python scripts/annual_report/plot_hpc_monthly_breakdowns.py --mode capacity
"""
from __future__ import annotations

import argparse
import csv
import math
import os
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import matplotlib
matplotlib.use("Agg")  # Works in WSL/remote terminals without a display.
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import FuncFormatter, MaxNLocator

# Each tuple contains (exact CSV column, readable plot title).
METRICS = {
    "cpu": ("CPU-only core-hours", "CPU allocated hours"),
    "gpu": ("GPU device-hours", "Allocated GPU hours"),
    "jobs": ("Jobs submitted", "Submitted jobs"),
    "users": ("Unique active users (adjusted)", "Unique submitters (excl. UOL)"),
}
MONTH_LABELS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
# Darker, restrained colours selected from / adapted from Paul Tol's
# colour-vision-friendly muted palettes. Do not rely on colour alone:
# each category also gets its own combination of marker and line style.
# Avoid pale cyan, pale yellow and grey in the categorical sequence.
PALETTE = [
    "#332288",  # deep indigo
    "#117733",  # forest green
    "#AA6611",  # burnt amber
    "#4477AA",  # steel blue
    "#882255",  # wine
    "#44AA99",  # teal
    "#AA4499",  # plum
    "#999933",  # muted olive
    "#CC6677",  # dusty rose
    "#586477",  # slate
    "#98583B",  # rust
    "#35706A",  # deep blue-green
]
LINE_STYLES = ["-", "--", "-.", ":"]
MARKERS = ["o", "s", "^", "D", "v", "P", "X", "<", ">", "h", "p", "*"]
UNKNOWN_COLOUR = "#646A70"
STUDENTS_COLOUR = "#252B32"
UNKNOWN_STYLE = {"color": UNKNOWN_COLOUR, "linestyle": "--", "marker": "x"}
STUDENTS_STYLE = {"color": STUDENTS_COLOUR, "linestyle": "-", "marker": "D"}
# Confirmed CPU-only cores and GPU devices, matching the capacity report.
CAPACITY_COUNTS = {"Aire": {"cpu": 9072, "gpu": 84},
                   "Calder": {"cpu": 12544, "gpu": 56}}
OP_FIELDS = {"cpu": "CPU-only core-hours (operational)",
             "gpu": "GPU device-hours (operational)"}


def category_styles(group_names: set[str]) -> dict[str, dict[str, str]]:
    """Fixed mapping across Aire and Calder for the same plot dimension."""
    names = sorted(group_names, key=category_sort)
    styles = {}
    i = 0
    for name in names:
        if is_unknown(name):
            styles[name] = UNKNOWN_STYLE
            continue
        styles[name] = {
            "color": PALETTE[i % len(PALETTE)],
            "linestyle": LINE_STYLES[(i // len(PALETTE) + i % 3) % len(LINE_STYLES)],
            "marker": MARKERS[i % len(MARKERS)],
        }
        i += 1
    return styles

def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        raise SystemExit(f"Missing input: {path}\nRun build_hpc_monthly_report_v2.py first.")
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def numeric(row: dict[str, str], name: str) -> float:
    if name not in row:
        raise KeyError(f"Missing CSV column {name!r}; available columns: {list(row)}")
    value = row[name]
    try:
        return float(value) if value not in ("", None) else 0.0
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid value for {name}: {value!r}") from exc


def month_num(label: str) -> int:
    # The reporting scripts use YYYY-MM, e.g. 2026-03.
    try:
        year, month = (int(v) for v in label.split("-"))
    except ValueError as exc:
        raise SystemExit(f"Invalid period {label!r}; expected YYYY-MM") from exc
    if year != 2026 or not 1 <= month <= 12:
        raise SystemExit(f"Unexpected period {label!r}; expected a month in 2026")
    return month


def is_unknown(name: str) -> bool:
    return "unclassified" in name.casefold() or "unresolved" in name.casefold()


def category_sort(name: str):
    return (is_unknown(name), name.casefold())


def coverage_note(coverage: list[dict[str, str]]) -> str:
    for r in coverage:
        if r.get("Data status") == "partial":
            try:
                last = date.fromisoformat(r["Through (exclusive)"]) - timedelta(days=1)
                return f"Data through {last:%d %b %Y} (partial final month)"
            except (KeyError, ValueError):
                return "Partial final month"
    return "Calendar year 2026"

def make_chart(
    system: str,
    dimension: str,
    rows: list[dict[str, str]],
    system_rows: list[dict[str, str]],
    metric_keys: tuple[str, str],
    mode: str,
    output: Path,
    coverage: list[dict[str, str]],
    styles: dict[str, dict[str, str]],
    capacity_rows: dict[tuple[str, int], dict[str, str]],
) -> None:
    group_col = "Faculty" if dimension == "faculty" else "User type"
    if not rows or not system_rows:
        return
    capacity = {k: numeric(row, "Capacity-window hours")
                for k, row in capacity_rows.items()}

    # A system-month existing in the system totals defines known activity.
    # Months absent from that table remain NaN. In particular, do NOT draw a
    # March-to-May line across a missing April on pre-launch Calder.
    totals: dict[int, dict[str, float]] = {}
    for r in system_rows:
        m = month_num(r["Period"])
        totals[m] = {key: numeric(r, METRICS[key][0]) for key in METRICS}
    existing_months = sorted(totals)
    last_month = max(existing_months)
    month_ticks = list(range(1, last_month + 1))

    names = sorted({r[group_col] for r in rows}, key=category_sort)
    points: dict[tuple[str, int], dict[str, float]] = defaultdict(dict)
    for r in rows:
        m = month_num(r["Period"])
        name = r[group_col]
        if m in totals:
            points[(name, m)] = {key: numeric(r, METRICS[key][0]) for key in METRICS}
            if mode == "capacity":
                # Crucial for Calder's October launch: use ONLY post-launch
                # allocated hours, not the full month's resource totals.
                for key, column in OP_FIELDS.items():
                    points[(name, m)][key] = numeric(r, column)

    fig, axes = plt.subplots(1, 2, figsize=(14.5, 6.7),
                             sharey=(mode in ("share", "capacity")))
    student_names = [c for c in ("UG", "PGT", "PGR") if c in names]
    for a, key in zip(axes, metric_keys):
        field, human_label = METRICS[key]
        for name in names:
            xs, ys = [], []
            for m in month_ticks:
                xs.append(m)
                if m not in totals:
                    ys.append(math.nan)
                    continue
                val = points.get((name, m), {}).get(key, 0.0)
                if mode == "capacity":
                    hours = capacity.get((system, m), 0.0)
                    denominator = CAPACITY_COUNTS[system][key] * hours
                    ys.append(100.0 * val / denominator if denominator > 0 else math.nan)
                elif mode == "share":
                    denominator = totals[m][key]
                    ys.append(100.0 * val / denominator if denominator > 0 else math.nan)
                else:
                    ys.append(val)
            a.plot(
                xs, ys,
                **styles[name],
                linewidth=2.05 if not is_unknown(name) else 1.8,
                markersize=4.7, markeredgewidth=0.8,
                label=name, zorder=2,
            )

        # Extra line from the student-impact visualisation. It is a subtotal,
        # NOT an additional mutually exclusive category.
        if dimension == "user_type" and student_names:
            ys = []
            for m in month_ticks:
                if m not in totals:
                    ys.append(math.nan)
                    continue
                val = sum(points.get((name, m), {}).get(key, 0.0) for name in student_names)
                if mode == "capacity":
                    hours = capacity.get((system, m), 0.0)
                    denominator = CAPACITY_COUNTS[system][key] * hours
                    ys.append(100.0 * val / denominator if denominator > 0 else math.nan)
                elif mode == "share":
                    denominator = totals[m][key]
                    ys.append(100.0 * val / denominator if denominator > 0 else math.nan)
                else:
                    ys.append(val)
            a.plot(
                month_ticks, ys, **STUDENTS_STYLE, linewidth=3.1,
                markersize=5.3, label="All students (UG + PGT + PGR)", zorder=4,
            )

        if mode == "capacity":
            a.set_facecolor("#F5F8FA")
            # System-wide mean allocated capacity for comparison (not an
            # additional faculty / user type). Use the same denominator.
            op_column = ("CPU-only allocated core-hours (operational)" if key == "cpu"
                         else "GPU allocated device-hours (operational)")
            system_line = []
            for m in month_ticks:
                hours = capacity.get((system, m), 0.0)
                denominator = CAPACITY_COUNTS[system][key] * hours
                r = capacity_rows.get((system, m))
                system_line.append(100.0 * numeric(r, op_column) / denominator
                                   if denominator > 0 and r else math.nan)
            a.plot(month_ticks, system_line, color="#333940", linestyle=":",
                   linewidth=2.2, label="System allocated (total)", zorder=3)
        a.set_title(human_label, fontsize=11, weight="semibold", pad=13)
        a.set_xlim(0.65, last_month + 0.35)
        a.set_xticks(month_ticks)
        a.set_xticklabels([MONTH_LABELS[m - 1] for m in month_ticks], rotation=45, ha="right")
        a.grid(axis="y", color="#D9DEE1", linewidth=0.7, alpha=0.8)
        a.spines["top"].set_visible(False)
        a.spines["right"].set_visible(False)
        a.spines["left"].set_color("#C5CCD1")
        a.spines["bottom"].set_color("#C5CCD1")
        a.tick_params(colors="#42535C", labelsize=9)

        if system == "Calder":
            # Prelaunch through Sep 2026; October had a partial operational period.
            a.axvspan(0.5, 9.5, color="#F0F2F3", alpha=0.55, zorder=0)
            a.axvline(9.86, color="#7D858B", linewidth=1.0, linestyle=":", zorder=1)

        if mode in ("share", "capacity"):
            a.set_ylim(0, 101)
            a.set_yticks([0, 20, 40, 60, 80, 100])
            a.yaxis.set_major_formatter(FuncFormatter(lambda v, _pos: f"{v:.0f}%"))
        else:
            a.yaxis.set_major_locator(MaxNLocator(nbins=6))
            a.yaxis.set_major_formatter(FuncFormatter(lambda v, _pos: f"{v:,.0f}"))
            a.set_ylim(bottom=0)
            a.set_ylabel("", fontsize=10)

    if mode == "share":
        axes[0].set_ylabel("Share of system's monthly allocation", fontsize=10)
        axes[1].set_ylabel("")
    elif mode == "capacity":
        axes[0].set_ylabel("% of maximum possible capacity", fontsize=10)
        axes[1].set_ylabel("")
    else:
        axes[0].set_ylabel("Monthly amount", fontsize=10)
        axes[1].set_ylabel("")

    legend_handles = [
        Line2D([0], [0], **styles[n], lw=2.1, markersize=5, label=n)
        for n in names
    ]
    if dimension == "user_type" and student_names:
        legend_handles.insert(0, Line2D([0], [0], **STUDENTS_STYLE, lw=3.1,
                    markersize=5.3, label="All students (UG + PGT + PGR)"))
    if mode == "capacity":
        legend_handles.insert(0, Line2D([0], [0], color="#333940", ls=":", lw=2.2,
                    label="System allocated (total)"))

    label = "faculty" if dimension == "faculty" else "user type"
    kind = ("share of allocated hours" if mode == "share"
            else "PERCENT OF MAXIMUM POSSIBLE CAPACITY" if mode == "capacity"
            else "monthly allocated resources")
    if metric_keys == ("jobs", "users"):
        kind = "monthly jobs and unique submitters"
    heading = ("capacity allocation" if mode == "capacity" else "usage")
    fig.suptitle(f"{system} • 2026 {heading} by {label}", x=0.058, y=0.990,
                 ha="left", fontsize=17, weight="bold", color="#26323A")
    fig.text(0.058, 0.922, f"{kind.capitalize()}  |  {coverage_note(coverage)}", fontsize=9.7, color="#687781")
    if mode == "capacity":
        bottom_note = ("100% = every CPU-only core or GPU available "
                       )
    else:
        bottom_note = "CPU-only hours exclude CPUs supporting GPU jobs."
        if mode == "share":
            bottom_note += " Shares are fractions of allocated hours."
    if system == "Calder":
        bottom_note += " Operational from 12 Oct."
    if dimension == "user_type" and student_names:
        bottom_note += ""
    fig.text(0.058, 0.035, bottom_note, fontsize=8.0, color="#657078")
    fig.legend(handles=legend_handles, loc="center left", bbox_to_anchor=(0.793, 0.52),
               frameon=False, fontsize=8.8, labelspacing=0.78, handlelength=2.5)
    fig.subplots_adjust(left=0.065, right=0.77, top=0.80, bottom=0.16, wspace=0.16)
    fig.savefig(output, dpi=180, facecolor="white")
    plt.close(fig)

def main() -> None:
    base = Path(os.environ.get("HPC_DATA_DIR", str(Path.home() / "hpc-analysis-data/2026"))).expanduser()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=base / "annual_breakdown",
                        help="Directory containing hpc_monthly_*.csv files")
    parser.add_argument("--output", type=Path, default=None,
                        help="PNG destination (default: <input>/plots)")
    parser.add_argument("--resources-only", action="store_true",
                        help="Only make CPU/GPU plots; skip jobs/submitters")
    parser.add_argument("--mode", choices=["all", "both", "share", "absolute", "capacity"],
                        default="all",
                        help="Resource plots: all (default), both original modes, or one mode")
    args = parser.parse_args()
    root = args.input.expanduser()
    output = args.output.expanduser() if args.output else root / "plots"

    faculty_rows = read_csv(root / "hpc_monthly_faculty.csv")
    user_type_rows = read_csv(root / "hpc_monthly_user_type.csv")
    system_rows = read_csv(root / "hpc_monthly_system.csv")
    coverage_rows = read_csv(root / "hpc_2026_month_coverage.csv")
    # Only needed for the new % of maximum possible capacity plots.
    modes = (("share", "absolute", "capacity") if args.mode == "all"
             else ("share", "absolute") if args.mode == "both" else (args.mode,))
    capacity_rows = {}
    if "capacity" in modes:
        for r in read_csv(root / "hpc_monthly_capacity_allocated.csv"):
            capacity_rows[(r["System"], month_num(r["Period"]))] = r
    output.mkdir(parents=True, exist_ok=True)

    style_maps = {
        "faculty": category_styles({r["Faculty"] for r in faculty_rows}),
        "user_type": category_styles({r["User type"] for r in user_type_rows}),
    }

    count = 0
    for system in ("Aire", "Calder"):
        sysrows = [r for r in system_rows if r["System"] == system]
        if not sysrows:
            continue
        for dimension, group in (("faculty", faculty_rows), ("user_type", user_type_rows)):
            subrows = [r for r in group if r["System"] == system]
            for mode in modes:
                file_suffix = "capacity_share" if mode == "capacity" else mode
                path = output / f"{system.lower()}_monthly_{dimension}_cpu_gpu_{file_suffix}.png"
                make_chart(system, dimension, subrows, sysrows,
                           ("cpu", "gpu"), mode, path, coverage_rows,
                           style_maps[dimension], capacity_rows)
                print(f"Saved {path}")
                count += 1
            # --mode capacity generates only the four new capacity plots;
            # the original jobs/users plots remain unchanged on disk.
            if not args.resources_only and args.mode != "capacity":
                path = output / f"{system.lower()}_monthly_{dimension}_jobs_users.png"
                make_chart(system, dimension, subrows, sysrows,
                           ("jobs", "users"), "absolute", path, coverage_rows,
                           style_maps[dimension], capacity_rows)
                print(f"Saved {path}")
                count += 1
    print(f"Prepared {count} figures in {output}")


if __name__ == "__main__":
    main()