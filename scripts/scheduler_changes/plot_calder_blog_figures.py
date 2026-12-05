#!/usr/bin/env python3
"""ARC-branded Calder figures: six phase summaries plus daily submission-date plots.

Reads phase summaries produced by analyse_scheduler_changes.py:
    phases.csv and waits_by_job_type.csv
Optional --jobs adds daily plots from the private sacct PSV extract.

The phases come from calder_december_2026.json. A phase not yet present in
phases.csv is explicitly displayed as 'Awaiting data', never as zero.
Incomplete phases already in phases.csv are marked 'partial'.

Run from the repository root:
    python scripts/scheduler_changes/plot_calder_blog_figures.py \\
        --input ~/hpc-analysis-data/2026/scheduler_changes/results \\
        --output ~/hpc-analysis-data/2026/scheduler_changes/blog_figures

Optional: --jobs PATH --start YYYY-MM-DD --end YYYY-MM-DD
          --through YYYY-MM-DD --wait-basis both|submit|eligible
Date defaults are derived from the configured phases and observed CSV data.
"""
from __future__ import annotations

import argparse
import csv
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator, LogLocator, NullFormatter
import math
import statistics
from collections import defaultdict

# University of Leeds ARC brand palette. Colour is reinforced by labels and hatching.
NAVY = "#0c2d48"
TEAL = "#0d5b57"
RED = "#d62828"
WHITE = "#ffffff"
FAINT = "#d8e1e4"
CPU_TYPES = ("CPU 1-8", "CPU 9-64", "CPU 65+")
COLOURS = {"CPU 1-8": NAVY, "CPU 9-64": TEAL, "CPU 65+": RED}
LABELS = {"CPU 1-8": "1–8 cores", "CPU 9-64": "9–64 cores", "CPU 65+": "65+ cores"}

plt.rcParams.update({
    "figure.facecolor": WHITE, "axes.facecolor": WHITE,
    "savefig.facecolor": WHITE, "text.color": NAVY,
    "axes.labelcolor": NAVY, "axes.titlecolor": NAVY,
    "xtick.color": NAVY, "ytick.color": NAVY,
    "font.size": 10,
})


def read_table(path: Path, required: set[str]) -> list[dict[str, str]]:
    if not path.is_file():
        raise FileNotFoundError(f"Missing {path}")
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Missing columns from {path.name}: {', '.join(sorted(missing))}")
        return list(reader)


def number(value: str | None) -> float | None:
    if value is None or value.strip() == "":
        return None
    return float(value)


def short_date(first: date, last_exclusive: date) -> str:
    end = last_exclusive - timedelta(days=1)
    if first.month == end.month:
        return f"{first.day}–{end.day} {end:%b}"
    return f"{first.day} {first:%b}–{end.day} {end:%b}"


def load_phases(config: Path, data_rows: list[dict[str, str]]) -> list[dict]:
    if not config.is_file():
        raise FileNotFoundError(f"Missing phase configuration {config}")
    cfg = json.loads(config.read_text(encoding="utf-8"))
    available = {r["Phase"]: r for r in data_rows}
    phases = []
    for phase in cfg["phases"]:
        start, end = date.fromisoformat(phase["start"]), date.fromisoformat(phase["end"])
        name = phase["name"]
        row = available.get(name)
        total_days = (end - start).days
        observed = int(row["Days observed"]) if row else 0
        if observed > total_days:
            raise ValueError(f"{name}: {observed} observed days exceed {total_days} days")
        # Display-friendly but stable names; CSV lookups continue to use the exact JSON name.
        if "revised backfill" in name.casefold() or "backfill revision" in name.casefold():
            display = "After backfill\nsettings revision"
        elif "before" in name.casefold():
            display = "Before\nfairshare"
        else:
            display = name.replace(" ", "\n", 1)
        dates = short_date(start, end)
        suffix = f"\n(partial: {observed}/{total_days} days)" if row and observed < total_days else ""
        phases.append({"name": name, "row": row, "label": f"{display}\n{dates}{suffix}",
                       "observed": observed, "total_days": total_days})
    if not phases:
        raise ValueError("No phases defined in JSON configuration")
    return phases


def setup_axes(ax, phases, ylabel: str):
    ax.set_xticks(range(len(phases)), [p["label"] for p in phases])
    ax.set_xlim(-0.55, len(phases) - 0.45)
    ax.set_ylabel(ylabel)
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.spines["bottom"].set_color(NAVY)
    ax.grid(axis="y", alpha=0.15, color=NAVY, linewidth=0.7)
    ax.set_axisbelow(True)
    ax.tick_params(axis="x", length=0, pad=9, labelsize=9)
    ax.tick_params(axis="y", length=0, labelsize=9)


def placeholders(ax, phases):
    """Show unobserved phases explicitly; never insert fake zeros."""
    y0, y1 = ax.get_ylim()
    for i, phase in enumerate(phases):
        if phase["row"] is None:
            ax.axvspan(i - 0.42, i + 0.42, facecolor=FAINT, alpha=0.20,
                       edgecolor=NAVY, hatch="///", linewidth=0, zorder=0)
            ax.text(i, y0 + (y1-y0)*0.53, "Awaiting\ndata", ha="center",
                    va="center", fontsize=11, color=NAVY, weight="semibold")


def footnote(fig, detail: str):
    fig.text(0.06, 0.045,
             f"PROVISIONAL  •  {detail}  •  Dates of scheduler changes excluded from phase summaries",
             fontsize=9, color=NAVY)


def finish(fig, path: Path, bottom: float = .30):
    fig.subplots_adjust(left=.10, right=.96, top=.81, bottom=bottom)
    fig.savefig(path, dpi=180, facecolor=WHITE)
    plt.close(fig)


def by_kind(rows: list[dict[str, str]]) -> dict[tuple[str, str], dict[str, str]]:
    return {(r["Phase"], r["Job type"]): r for r in rows}


def get_kind(lookup, phase, kind):
    if phase["row"] is None:
        return None
    row = lookup.get((phase["name"], kind))
    if row is None:
        raise ValueError(f"Missing {kind} data for observed phase {phase['name']!r}")
    return row


def cpu_starts(phases, lookup, dest):
    """CPU job mix (not diluted by GPU jobs), plus actual CPU starts/day."""
    fig, ax = plt.subplots(figsize=(12.5, 6.5))
    bottom = [0.0] * len(phases)
    for kind in CPU_TYPES:
        parts = []
        for phase in phases:
            row = get_kind(lookup, phase, kind)
            if row is None:
                parts.append(0.0)  # No bar at all for missing phases; hatch overlays below.
                continue
            cpu_total = sum(int(get_kind(lookup, phase, k)["Jobs started"]) for k in CPU_TYPES)
            numerator = int(row["Jobs started"])
            parts.append(100 * numerator / cpu_total if cpu_total else 0.0)
        bars = ax.bar(range(len(phases)), parts, bottom=bottom, width=.63,
                      color=COLOURS[kind], edgecolor=WHITE, linewidth=1.2,
                      label=LABELS[kind])
        for i, (bar, value) in enumerate(zip(bars, parts)):
            if phases[i]["row"] is not None and value >= 7:
                ax.text(i, bottom[i]+value/2, f"{value:.1f}%", ha="center",
                        va="center", fontsize=10, color=WHITE, weight="bold")
        bottom = [a+b for a, b in zip(bottom, parts)]
    setup_axes(ax, phases, "Share of CPU jobs starting in each period (%)")
    ax.set_ylim(0, 107)
    ax.set_yticks([0, 20, 40, 60, 80, 100])
    ax.yaxis.set_major_formatter(lambda v, pos: f"{v:.0f}%")
    for i, phase in enumerate(phases):
        if phase["row"] is not None:
            cpu_total = sum(int(get_kind(lookup, phase, k)["Jobs started"]) for k in CPU_TYPES)
            if phase["observed"]:
                ax.annotate(f"{cpu_total / phase['observed']:,.0f} CPU starts/day",
                            (i, 100), xytext=(0, 9), textcoords="offset points",
                            ha="center", fontsize=9, color=NAVY)
    placeholders(ax, phases)
    fig.suptitle("Calder | CPU jobs starting by core count", x=.06, y=.95,
                 ha="left", weight="bold", fontsize=18)
    fig.legend(handles=[Patch(facecolor=COLOURS[k], label=LABELS[k]) for k in CPU_TYPES],
               loc="upper center", bbox_to_anchor=(.5, .91), ncol=3, frameon=False)
    footnote(fig, "CPU jobs only; shares are within CPU jobs, not all jobs")
    finish(fig, dest, bottom=.32)


def cpu_waits(phases, lookup, dest):
    """Separate small- and large-CPU axes; medians would be illegible together."""
    fig, axes = plt.subplots(1, 2, figsize=(14.2, 6.7))
    ax = axes[0]
    bar_width = .30
    x = list(range(len(phases)))
    small_peak = 0.0
    for shift, kind in ((-bar_width/2, "CPU 1-8"), (bar_width/2, "CPU 9-64")):
        for i, phase in enumerate(phases):
            row = get_kind(lookup, phase, kind)
            if row is None:
                continue
            value = number(row["Median eligible-to-start (hours)"])
            if value is None:
                continue
            minutes = value * 60
            small_peak = max(small_peak, minutes)
            ax.bar(i + shift, minutes, width=bar_width, color=COLOURS[kind],
                   label=LABELS[kind] if i == 0 else None)
            ax.annotate(f"{minutes:.1f}", (i+shift, minutes), xytext=(0, 4),
                        textcoords="offset points", ha="center", fontsize=8, color=NAVY)
    setup_axes(ax, phases, "Median eligible-to-start wait (minutes)")
    ax.set_title("CPU jobs: 1–64 cores", weight="semibold", pad=14)
    ax.set_ylim(0, max(1, small_peak * 1.42))
    ax.legend(handles=[Patch(facecolor=COLOURS[k], label=LABELS[k]) for k in CPU_TYPES[:2]],
              loc="upper left", frameon=False, fontsize=9)
    placeholders(ax, phases)

    ax = axes[1]
    large_peak = 0.0
    for i, phase in enumerate(phases):
        row = get_kind(lookup, phase, "CPU 65+")
        if row is None:
            continue
        value = number(row["Median eligible-to-start (hours)"])
        if value is None:
            continue
        large_peak = max(large_peak, value)
        ax.bar(i, value, width=.6, color=RED)
        label = f"{value * 60:.1f} min" if value < 0.1 else f"{value:.1f} h"
        ax.annotate(label, (i, value), xytext=(0, 5), textcoords="offset points",
                    ha="center", fontsize=9, color=NAVY)
    setup_axes(ax, phases, "Median eligible-to-start wait (hours)")
    ax.set_title("Large CPU jobs: 65+ cores", weight="semibold", pad=14)
    ax.set_ylim(0, max(1, large_peak * 1.38))
    placeholders(ax, phases)
    fig.suptitle("Calder | CPU scheduling waits", x=.06, y=.96,
                 ha="left", weight="bold", fontsize=18)
    footnote(fig, "Medians for started jobs only; jobs still pending are excluded")
    fig.subplots_adjust(left=.075, right=.97, top=.82, bottom=.31, wspace=.24)
    fig.savefig(dest, dpi=180, facecolor=WHITE)
    plt.close(fig)


def gpu_starts(phases, lookup, dest):
    """Normalize by days: periods are unequal lengths."""
    fig, ax = plt.subplots(figsize=(12.5, 6.5))
    peak = 0.0
    for i, phase in enumerate(phases):
        row = get_kind(lookup, phase, "GPU")
        if row is None:
            continue
        value = int(row["Jobs started"]) / phase["observed"] if phase["observed"] else 0
        peak = max(peak, value)
        ax.bar(i, value, width=.62, color=TEAL)
        ax.annotate(f"{value:,.0f}/day", (i, value), xytext=(0, 7),
                    textcoords="offset points", ha="center", fontsize=11,
                    color=NAVY, weight="semibold")
    setup_axes(ax, phases, "GPU jobs starting per day")
    ax.set_ylim(0, max(1, peak * 1.35))
    ax.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=6))
    placeholders(ax, phases)
    fig.suptitle("Calder | GPU job starts", x=.06, y=.95,
                 ha="left", weight="bold", fontsize=18)
    footnote(fig, "Starts per observed day; different period lengths")
    finish(fig, dest, bottom=.30)


def gpu_waits(phases, lookup, dest):
    fig, ax = plt.subplots(figsize=(12.5, 6.5))
    peak = 0.0
    groups = (("Median eligible-to-start (hours)", NAVY, "Median"),
              ("P90 eligible-to-start (hours)", RED, "90th percentile"))
    for i, phase in enumerate(phases):
        row = get_kind(lookup, phase, "GPU")
        if row is None:
            continue
        for offset, (field, colour, title) in zip((-.17, .17), groups):
            value = number(row[field])
            if value is None:
                continue
            peak = max(peak, value)
            ax.bar(i + offset, value, width=.33, color=colour)
            ax.annotate(f"{value:.1f} h", (i+offset, value), xytext=(0, 6),
                        textcoords="offset points", ha="center", fontsize=9, color=NAVY)
    setup_axes(ax, phases, "Eligible-to-start wait for GPU jobs (hours)")
    ax.set_ylim(0, max(1, peak * 1.30))
    placeholders(ax, phases)
    ax.legend(handles=[Patch(facecolor=c, label=label) for _, c, label in groups],
              loc="upper left", frameon=False)
    fig.suptitle("Calder | GPU scheduling waits", x=.06, y=.95,
                 ha="left", weight="bold", fontsize=18)
    footnote(fig, "Only GPU jobs that started; long-pending jobs are excluded")
    finish(fig, dest, bottom=.30)



def capacity_by_phase(phases, field: str, colour: str, resource: str, dest: Path):
    """Phase-level resource allocation, with a third-phase data placeholder.

    The unfilled portion is 100% minus *reported* allocated capacity. It is
    not a measurement of actual hardware idleness or scheduling efficiency.
    """
    fig, ax = plt.subplots(figsize=(12.5, 6.5))
    width = .65
    for i, phase in enumerate(phases):
        row = phase["row"]
        if row is None:
            continue
        allocated = number(row.get(field))
        if allocated is None:
            raise ValueError(f"Missing {field!r} for observed phase {phase['name']!r}")
        if not 0 <= allocated <= 100:
            raise ValueError(f"Out-of-range {field} for {phase['name']}: {allocated}")
        remainder = 100.0 - allocated
        ax.bar(i, allocated, width=width, color=colour, edgecolor=WHITE,
               linewidth=1.2, zorder=2)
        if remainder > 0:
            ax.bar(i, remainder, bottom=allocated, width=width,
                   facecolor=FAINT, edgecolor=NAVY, linewidth=0,
                   hatch="////", zorder=2)
        if allocated >= 16:
            ax.text(i, allocated / 2, f"{allocated:.1f}%\nallocated",
                    ha="center", va="center", color=WHITE, weight="bold",
                    fontsize=12, zorder=3)
        else:
            ax.annotate(f"{allocated:.1f}% allocated", (i, allocated),
                        xytext=(0, -18), textcoords="offset points",
                        ha="center", va="bottom", color=NAVY, fontsize=10)
        if remainder >= 7:
            ax.text(i, allocated + remainder / 2, f"{remainder:.1f}%\nremaining",
                    ha="center", va="center", color=NAVY,
                    fontsize=10, weight="semibold", zorder=4,
                    bbox=dict(facecolor=WHITE, edgecolor="none",
                              boxstyle="round,pad=0.25", alpha=0.97))
        elif remainder > 0:
            ax.annotate(f"{remainder:.1f}% remaining", (i, 100),
                        xytext=(0, 6), textcoords="offset points",
                        ha="center", color=NAVY, fontsize=9)
    setup_axes(ax, phases, "Percentage of theoretical maximum capacity")
    ax.set_ylim(0, 108)
    ax.set_yticks([0, 20, 40, 60, 80, 100])
    ax.yaxis.set_major_formatter(lambda v, _pos: f"{v:.0f}%")
    placeholders(ax, phases)
    fig.suptitle(f"Calder | {resource} capacity allocated", x=.06, y=.95,
                 ha="left", weight="bold", fontsize=18)
    fig.legend(handles=[Patch(facecolor=colour, label="Allocated to jobs"),
                        Patch(facecolor=FAINT, edgecolor=NAVY, linewidth=0,
                              hatch="////", label="Not recorded as allocated")],
               loc="upper center", bbox_to_anchor=(.5, .91), ncol=2,
               frameon=False)
    footnote(fig, "Not hardware utilisation; jobs without recorded End may be undercounted")
    finish(fig, dest, bottom=.30)


# ---- Daily submission-date figures (same data as the phase figures) ----

def parse_time(value: str | None) -> datetime | None:
    if not value or value in ("Unknown", "None", "N/A"):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def has_gpu(tres: str | None) -> bool:
    """Classify by allocated GPUs, not the partition name."""
    for entry in (tres or "").split(","):
        name, sep, count = entry.partition("=")
        if sep and (name == "gres/gpu" or name.startswith("gres/gpu:")):
            try:
                if float(count) > 0:
                    return True
            except ValueError:
                pass
    return False


def day_stats_from_jobs(path: Path, start: date, end: date,
                        through: date, account: str | None) -> dict:
    """Collect started jobs by SUBMISSION day, using starts no later than through."""
    if not path.is_file():
        raise FileNotFoundError(f"Missing Slurm jobs file: {path}")
    buckets = defaultdict(lambda: {"count": 0, "submit": [], "eligible": []})
    seen = set()
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f, delimiter="|")
        required = {"JobID", "Submit", "Eligible", "Start", "AllocTRES"}
        missing = required - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"Missing PSV fields: {', '.join(sorted(missing))}")
        if account is not None and "Account" not in reader.fieldnames:
            raise ValueError(
                "--account needs an Account column in the PSV file. "
                "Re-export sacct with Account in --format, or omit --account."
            )

        for row in reader:
            if account is not None and row["Account"] != account:
                continue
            submitted = parse_time(row["Submit"])
            started = parse_time(row["Start"])
            if submitted is None or started is None:
                continue
            day = submitted.date()
            if not start <= day <= end or started.date() > through or started < submitted:
                continue
            jobid = row["JobID"]
            if not jobid or "." in jobid or jobid in seen:
                continue
            seen.add(jobid)
            kind = "gpu" if has_gpu(row["AllocTRES"]) else "cpu"
            item = buckets[(kind, day)]
            item["count"] += 1
            item["submit"].append((started - submitted).total_seconds() / 60.0)
            eligible = parse_time(row["Eligible"])
            if eligible is not None and started >= eligible:
                item["eligible"].append((started - eligible).total_seconds() / 60.0)
    return buckets


def quantile(values: list[float], fraction: float) -> float:
    s = sorted(values)
    position = (len(s) - 1) * fraction
    low, high = math.floor(position), math.ceil(position)
    return s[low] + (s[high] - s[low]) * (position - low)


def make_daily_plot(buckets: dict, kind: str, basis: str, start: date,
                    end: date, through: date, cutovers: list[date],
                    dest: Path, account: str | None) -> None:
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    dates = [datetime.combine(d, time.min) for d in days]
    means, p90s, counts = [], [], []
    for d in days:
        if d > through:
            means.append(math.nan)
            p90s.append(math.nan)
            counts.append(math.nan)
            continue
        bucket = buckets.get((kind, d))
        values = bucket[basis] if bucket else []
        means.append(statistics.median(values) if values else math.nan)
        p90s.append(quantile(values, .9) if values else math.nan)
        counts.append(bucket["count"] if bucket else 0)

    import matplotlib.dates as mdates
    from matplotlib.lines import Line2D

    fig, (top, bottom) = plt.subplots(
        2, 1, figsize=(12.6, 7.5), sharex=True,
        gridspec_kw={"height_ratios": [1.45, 1]}
    )
    fig.patch.set_facecolor(WHITE)
    top.bar(dates, means, width=.72, color=NAVY, alpha=.83,
            label="Median wait (min)", zorder=2)
    top.plot(dates, p90s, color=RED, linewidth=2.1, marker="o",
             markersize=4.5, label="90th percentile (min)", zorder=3)
    bottom.bar(dates, counts, width=.72, color=TEAL, alpha=.85, zorder=2)
    bottom.set_yscale("log")
    bottom.set_ylabel("Started jobs (log scale)")
    bottom.set_title("Started jobs, grouped by submission date", loc="left",
                     fontsize=11, weight="semibold", pad=10)
    top.set_ylabel("Wait time (minutes)")
    top.set_ylim(bottom=0)
    top.set_title(("Submit-to-start" if basis == "submit" else "Eligible-to-start") +
                  " wait, grouped by submission date", loc="left",
                  fontsize=11, weight="semibold", pad=10)
    top.legend(loc="upper right", frameon=False, fontsize=9)

    for ax in (top, bottom):
        ax.spines[["top", "right", "left"]].set_visible(False)
        ax.spines["bottom"].set_color(FAINT)
        ax.grid(axis="y", alpha=.18, color=NAVY, linewidth=.7)
        ax.set_axisbelow(True)
        ax.tick_params(axis="both", length=0, labelsize=9, pad=7)
        for event in cutovers:
            if start <= event <= end:
                ax.axvline(datetime.combine(event, time.min),
                           color=RED, linestyle="--", linewidth=1.5, alpha=.7, zorder=1)
        if through < end:
            from matplotlib.patches import Rectangle
            right_start = datetime.combine(through + timedelta(days=1), time.min)
            right_end = datetime.combine(end + timedelta(days=1), time.min)
            ax.axvspan(right_start, right_end, facecolor=FAINT, alpha=.20,
                       edgecolor=NAVY, linewidth=0, hatch="///", zorder=0)
    if through < end:
        bottom.text(datetime.combine(through + timedelta(days=1), time.min) +
                    (datetime.combine(end + timedelta(days=1), time.min) -
                     datetime.combine(through + timedelta(days=1), time.min)) / 2,
                    0.53, "Awaiting data", transform=bottom.get_xaxis_transform(),
                    fontsize=10, ha="center", va="center", color=NAVY,
                    weight="semibold",
                    bbox={"facecolor": WHITE, "edgecolor": "none",
                          "boxstyle": "round,pad=0.25", "alpha": .96})

    bottom.xaxis.set_major_locator(mdates.DayLocator(interval=2 if len(days) > 13 else 1))
    bottom.xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))
    bottom.set_xlabel("Job submission date")
    bottom.set_xlim(datetime.combine(start, time.min) - timedelta(days=.7),
                    datetime.combine(end + timedelta(days=1), time.min) - timedelta(days=.3))
    plt.setp(bottom.get_xticklabels(), rotation=35, ha="right")
    scope = f" | Slurm account: {account}" if account else " | All accounts"
    fig.suptitle(f"Calder | {kind.upper()} job waits by submission date",
                 x=.06, y=.965, ha="left", fontsize=18, weight="bold")
    fig.text(.06, .918,
             f"Started by {through:%d %b %Y}{scope}", fontsize=9, color=NAVY)
    fig.text(.06, .025,
             "PROVISIONAL  •  Dashed lines: 1 Dec fairshare; 4 Dec revised backfill"
             if cutovers == [date(2026, 12, 1), date(2026, 12, 4)]
             else "PROVISIONAL  •  Dashed lines mark scheduling changes",
             color=NAVY, fontsize=9)
    fig.subplots_adjust(left=.09, right=.96, bottom=.18, top=.83, hspace=.36)
    fig.savefig(dest, dpi=180, facecolor=WHITE)
    plt.close(fig)


def plot_daily_from_jobs(args, phases, cfg: dict, output: Path):
    first = date.fromisoformat(args.start) if args.start else date.fromisoformat(
        cfg.get("plot_start", min(p["start"] for p in cfg["phases"]))
    )
    last = date.fromisoformat(args.end) if args.end else date.fromisoformat(
        cfg.get("plot_end", max(p["end"] for p in cfg["phases"]))) - (
            timedelta(days=0) if "plot_end" in cfg else timedelta(days=1))
    observed = [
        date.fromisoformat(p["start"]) + timedelta(days=pp["observed"] - 1)
        for p, pp in zip(cfg["phases"], phases) if pp["observed"] > 0
    ]
    through_default = cfg.get("plot_through") or (max(observed).isoformat() if observed
                                                   else None)
    if not (args.through or through_default):
        raise ValueError("Specify --through for the last complete day of source data")
    through = date.fromisoformat(args.through or through_default)
    if not first <= last:
        raise ValueError("--start must be on or before --end")
    cutovers = []
    for phase in cfg["phases"][1:]:
        change_day = date.fromisoformat(phase["start"]) - timedelta(days=1)
        if change_day not in cutovers:
            cutovers.append(change_day)
    buckets = day_stats_from_jobs(args.jobs.expanduser(), first, last, through, args.account)
    for kind in ("cpu", "gpu"):
        for basis in (("submit", "eligible") if args.wait_basis == "both"
                      else (args.wait_basis,)):
            dest = output / f"calder_{kind}_{basis}_wait_by_submission_date.png"
            make_daily_plot(buckets, kind, basis, first, last, through,
                            cutovers, dest, args.account)
            print(f"Saved {dest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True,
                        help="Directory containing phases.csv and waits_by_job_type.csv")
    parser.add_argument("--output", type=Path, required=True, help="PNG destination")
    parser.add_argument("--config", type=Path,
                        default=Path(__file__).with_name("calder_december_2026.json"),
                        help="Phase definitions (defaults to config alongside this script)")
    parser.add_argument("--jobs", type=Path,
                        help="Private sacct PSV file (adds daily submission-date charts)")
    parser.add_argument("--start", help="First submission date plotted, inclusive")
    parser.add_argument("--end", help="Last submission date plotted, inclusive")
    parser.add_argument("--through", help="Last date of observed job starts, inclusive")
    parser.add_argument("--wait-basis", choices=("both", "submit", "eligible"),
                        default="both", help="Daily waits to plot (default: both)")
    parser.add_argument("--account", help="Filter by Slurm Account, if PSV has that column")
    args = parser.parse_args()

    input_dir = args.input.expanduser()
    phases_data = read_table(input_dir / "phases.csv",
                             {"Phase", "Days observed", "Jobs started",
                              "CPU capacity allocated (%)", "GPU capacity allocated (%)"})
    kind_rows = read_table(input_dir / "waits_by_job_type.csv",
                            {"Phase", "Job type", "Jobs started",
                             "Median eligible-to-start (hours)",
                             "P90 eligible-to-start (hours)"})
    config_path = args.config.expanduser()
    phases = load_phases(config_path, phases_data)
    lookup = by_kind(kind_rows)
    output = args.output.expanduser()
    output.mkdir(parents=True, exist_ok=True)

    figures = (
        ("calder_cpu_job_mix_provisional.png", cpu_starts),
        ("calder_cpu_waits_provisional.png", cpu_waits),
        ("calder_gpu_starts_provisional.png", gpu_starts),
        ("calder_gpu_waits_provisional.png", gpu_waits),
    )
    for filename, make in figures:
        path = output / filename
        make(phases, lookup, path)
        print(f"Saved {path}")
    capacity_plots = (
        ("calder_cpu_capacity_provisional.png", "CPU capacity allocated (%)", TEAL, "CPU-only"),
        ("calder_gpu_capacity_provisional.png", "GPU capacity allocated (%)", NAVY, "GPU"),
    )
    for filename, field, colour, label in capacity_plots:
        path = output / filename
        capacity_by_phase(phases, field, colour, label, path)
        print(f"Saved {path}")
    if args.jobs:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        plot_daily_from_jobs(args, phases, cfg, output)
    missing = [p["name"] for p in phases if p["row"] is None]
    if missing:
        print("Awaiting data for: " + ", ".join(missing))



if __name__ == "__main__":
    main()