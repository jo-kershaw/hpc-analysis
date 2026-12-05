#!/usr/bin/env python3
"""Describe scheduling and workload changes using a private Slurm sacct export.

Uses jobs STARTED within each period to report waits.

Input is the private pipe-delimited export made by collect_slurm_accounting.sh.
Outputs contain aggregate statistics only.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path


def timestamp(value: str | None) -> datetime | None:
    if not value or value.strip() in ("Unknown", "None", "N/A", ""):
        return None
    try:
        result = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    # Slurm_TIME_FORMAT=standard, expected as cluster-local wall-clock time.
    if result.tzinfo is not None:
        raise ValueError("Timestamp contains a timezone: use consistent local sacct timestamps")
    return result


def gpu_count(tres: str | None) -> int:
    counts: dict[str, int] = {}
    for item in (tres or "").split(","):
        key, sep, value = item.partition("=")
        if sep:
            try:
                counts[key] = int(float(value))
            except ValueError:
                continue
    if "gres/gpu" in counts:
        return counts["gres/gpu"]
    return sum(v for k, v in counts.items() if k.startswith("gres/gpu:"))


def percentile(values: list[float], proportion: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = (len(ordered) - 1) * proportion
    lo, hi = math.floor(index), math.ceil(index)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (index - lo)

def rounded(value: float | None, digits: int = 3) -> float | None:
    return round(value, digits) if value is not None else None


def percentage(part: float, whole: float) -> float | None:
    return round(100 * part / whole, 2) if whole else None


def job_type(cpus: int, gpus: int) -> str:
    if gpus:
        return "GPU"
    if cpus <= 8:
        return "CPU 1-8"
    if cpus <= 64:
        return "CPU 9-64"
    return "CPU 65+"


JOB_TYPES = ("CPU 1-8", "CPU 9-64", "CPU 65+", "GPU")


def new_day() -> dict:
    return {
        "submitted": 0,
        "events": [],
        "cpu_hours": 0.0,
        "gpu_hours": 0.0,
    }


def write_table(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def get_waits(events: list[dict], field: str) -> list[float]:
    return [event[field] for event in events if event[field] is not None]


def calculate_waits(events: list[dict], field: str, label: str) -> dict:
    vals = get_waits(events, field)
    return {
        f"Jobs with {label} data": len(vals),
        f"Median {label} (hours)": rounded(percentile(vals, 0.5)),
        f"P90 {label} (hours)": rounded(percentile(vals, 0.9)),
    }

def calculate_phase(cfg: dict, phase: dict, day_data: dict[date, dict]) -> tuple[dict, list[dict]] | None:
    start = date.fromisoformat(phase["start"])
    end = date.fromisoformat(phase["end"])
    selected = [(d, day_data[d]) for d in sorted(day_data) if start <= d < end]
    if not selected:
        return None
    events = [event for _, day in selected for event in day["events"]]
    started = len(events)
    users = Counter(e["user"] for e in events if e["user"])
    identifiable_starts = sum(users.values())
    carried_over = sum(1 for e in events if e["submit"] and e["submit"].date() < start)
    flagged = [e for e in events if e["flag_classified"]]
    backfilled = sum(e["backfill"] for e in events)
    preeligible = get_waits(events, "preeligible_wait")
    hours = 24 * len(selected)

    phase_row = {
        "Phase": phase["name"],
        "Start": start.isoformat(),
        "End (exclusive)": end.isoformat(),
        "Days observed": len(selected),
        "Complete phase": len(selected) == (end - start).days,
        "Jobs started": started,
        "Jobs started per day": rounded(started / len(selected), 1),
        "Unique users starting jobs": len(users),
        "Top 5 users share of starts (%)": percentage(sum(n for _, n in users.most_common(5)), identifiable_starts),
        "Jobs submitted before phase (%)": percentage(carried_over, started),
        "Jobs with pre-eligible wait >= 1h (%)": percentage(sum(w >= 1 for w in preeligible), len(preeligible)),
        **calculate_waits(events, "submit_wait", "submit-to-start"),
        **calculate_waits(events, "eligible_wait", "eligible-to-start"),
        **calculate_waits(events, "preeligible_wait", "submit-to-eligible"),
        "CPU capacity allocated (%)": percentage(sum(v["cpu_hours"] for _, v in selected), cfg["cpu_only_cores"] * hours),
        "GPU capacity allocated (%)": percentage(sum(v["gpu_hours"] for _, v in selected), cfg["gpus"] * hours),
        "Backfill starts (flagged)": backfilled,
        "Backfill share of classified starts (%)": percentage(backfilled, len(flagged)),
    }

    type_rows = []
    for kind in JOB_TYPES:
        subset = [e for e in events if e["type"] == kind]
        type_rows.append({
            "Phase": phase["name"],
            "Job type": kind,
            "Jobs started": len(subset),
            "Share of phase job starts (%)": percentage(len(subset), started),
            **calculate_waits(subset, "submit_wait", "submit-to-start"),
            **calculate_waits(subset, "eligible_wait", "eligible-to-start"),
            **calculate_waits(subset, "preeligible_wait", "submit-to-eligible"),
        })
    return phase_row, type_rows

def make_plots(output: Path, daily: list[dict], type_rows: list[dict], phases: list[dict], system: str) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    dates = [datetime.fromisoformat(r["Date"]) for r in daily]
    events = [(datetime(2026, 12, 1), "Fairshare"), (datetime(2026, 12, 4), "Backfill")]

    def line_plot(filename: str, title: str, ylabel: str, series: list[tuple[str, str, str, str]]) -> None:
        fig, ax = plt.subplots(figsize=(11, 5))
        for name, column, colour, style in series:
            ax.plot(dates, [r[column] for r in daily], label=name, color=colour,
                    linestyle=style, marker="o", markersize=3)
        for when, label in events:
            if dates and dates[0] <= when <= dates[-1]:
                ax.axvline(when, color="#646A70", ls=":", lw=1)
                ax.annotate(label, (when, 1), xycoords=("data", "axes fraction"),
                            xytext=(4, -2), textcoords="offset points", va="top", fontsize=8,
                            color="#4E5963", rotation=90)
        ax.set(title=title, ylabel=ylabel)
        ax.grid(axis="y", alpha=0.25)
        ax.spines[["top", "right"]].set_visible(False)
        ax.legend(frameon=False)
        fig.autofmt_xdate()
        fig.tight_layout()
        fig.savefig(output / filename, dpi=180)
        plt.close(fig)

    line_plot("daily_jobs.png", f"{system}: daily job activity", "Jobs",
              [("Submitted", "Jobs submitted", "#332288", "-"),
               ("Started", "Jobs started", "#117733", "--")])
    line_plot("daily_waits.png", f"{system}: submit-to-start time", "Hours",
              [("Median", "Median submit-to-start (hours)", "#4477AA", "-"),
               ("90th percentile", "P90 submit-to-start (hours)", "#AA6611", "--")])
    line_plot("daily_eligible_waits.png", f"{system}: eligible-to-start time", "Hours",
              [("Median", "Median eligible-to-start (hours)", "#4477AA", "-"),
               ("90th percentile", "P90 eligible-to-start (hours)", "#AA6611", "--")])
    line_plot("daily_capacity.png", f"{system}: allocated capacity", "% of maximum capacity",
              [("CPU-only", "CPU capacity allocated (%)", "#332288", "-"),
               ("GPU", "GPU capacity allocated (%)", "#117733", "--")])
    if not phases:
        return
    labels = [p["Phase"] for p in phases]
    colours = ("#332288", "#117733", "#AA6611", "#4477AA")
    hatch = ("", "//", "..", "xx")
    fig, ax = plt.subplots(figsize=(10, 5))
    offsets = [0.0] * len(labels)
    for kind, color, pattern in zip(JOB_TYPES, colours, hatch):
        values = [next((r["Share of phase job starts (%)"] or 0
                        for r in type_rows if r["Phase"] == phase and r["Job type"] == kind), 0)
                  for phase in labels]
        ax.bar(labels, values, bottom=offsets, label=kind, color=color, hatch=pattern,
               edgecolor="white", linewidth=0.5)
        offsets = [offsets[i] + values[i] for i in range(len(values))]
    ax.set(title=f"{system}: job types among jobs starting in each phase",
           ylabel="Share of started jobs (%)", ylim=(0, 100))
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(loc="upper left", bbox_to_anchor=(1.01, 1), frameon=False)
    fig.tight_layout()
    fig.savefig(output / "phase_job_mix.png", dpi=180)
    plt.close(fig)

def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--through", required=True, help="Last complete calendar date, YYYY-MM-DD")
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if not args.input.is_file():
        p.error(f"Input file does not exist: {args.input}")
    cfg = json.loads(args.config.read_text(encoding="utf-8"))
    first = date.fromisoformat(cfg["analysis_start"])
    last = date.fromisoformat(args.through)
    if last < first:
        p.error("--through is earlier than analysis_start")
    if last >= date.today():
        p.error("--through must be a completed day")
    exclusive_end = last + timedelta(days=1)
    if cfg["cpu_only_cores"] <= 0 or cfg["gpus"] <= 0:
        p.error("Capacity values in configuration must be positive")

    day_data = {}
    d = first
    while d < exclusive_end:
        day_data[d] = new_day()
        d += timedelta(days=1)

    seen: set[str] = set()
    rows_read = 0
    missing_ends = 0
    missing_eligible_starts = 0

    with args.input.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f, delimiter="|")
        required = {"JobID", "User", "Submit", "Eligible", "Start", "End", "State",
                    "AllocCPUS", "AllocTRES", "Flags"}
        if not required.issubset(reader.fieldnames or []):
            p.error(f"Missing columns: {sorted(required - set(reader.fieldnames or []))}")
        for row in reader:
            rows_read += 1
            jobid = row["JobID"]
            if not jobid or "." in jobid or jobid in seen:
                continue
            seen.add(jobid)
            submit = timestamp(row["Submit"])
            eligible = timestamp(row["Eligible"])
            start = timestamp(row["Start"])
            end = timestamp(row["End"])
            try:
                cpus = int(float(row["AllocCPUS"] or 0))
            except ValueError:
                cpus = 0
            gpus = gpu_count(row["AllocTRES"])

            if submit and submit.date() in day_data:
                day_data[submit.date()]["submitted"] += 1
            if start and start.date() in day_data:
                flags = (row["Flags"] or "").lower().replace("_", "")
                submit_wait = ((start - submit).total_seconds() / 3600
                               if submit and start >= submit else None)
                eligible_wait = ((start - eligible).total_seconds() / 3600
                                 if eligible and start >= eligible else None)
                preeligible_wait = ((eligible - submit).total_seconds() / 3600
                                    if submit and eligible and eligible >= submit else None)
                if eligible_wait is None:
                    missing_eligible_starts += 1
                day_data[start.date()]["events"].append({
                    "user": row["User"],
                    "submit": submit,
                    "type": job_type(cpus, gpus),
                    "submit_wait": submit_wait,
                    "eligible_wait": eligible_wait,
                    "preeligible_wait": preeligible_wait,
                    "backfill": "schedbackfill" in flags,
                    "flag_classified": any(s in flags for s in
                                           ("schedmain", "schedsubmit", "schedbackfill")),
                })

            # Split completed allocations at calendar-day boundaries. In-progress
            # jobs with no End cannot be reliably counted by this implementation.
            if not start:
                continue
            if not end:
                missing_ends += 1
                continue
            left = max(start, datetime.combine(first, time.min))
            right = min(end, datetime.combine(exclusive_end, time.min))
            while left < right:
                stop = min(right, datetime.combine(left.date() + timedelta(days=1), time.min))
                hours = (stop - left).total_seconds() / 3600
                if gpus:
                    day_data[left.date()]["gpu_hours"] += gpus * hours
                else:
                    day_data[left.date()]["cpu_hours"] += cpus * hours
                left = stop

    daily = []
    for d, val in day_data.items():
        events = val["events"]
        users = {e["user"] for e in events if e["user"]}
        classified = [e for e in events if e["flag_classified"]]
        daily.append({
            "Date": d.isoformat(),
            "Jobs submitted": val["submitted"],
            "Jobs started": len(events),
            "Unique users starting jobs": len(users),
            "Median submit-to-start (hours)": rounded(percentile(get_waits(events, "submit_wait"), 0.5)),
            "P90 submit-to-start (hours)": rounded(percentile(get_waits(events, "submit_wait"), 0.9)),
            "Median eligible-to-start (hours)": rounded(percentile(get_waits(events, "eligible_wait"), 0.5)),
            "P90 eligible-to-start (hours)": rounded(percentile(get_waits(events, "eligible_wait"), 0.9)),
            "Median submit-to-eligible (hours)": rounded(percentile(get_waits(events, "preeligible_wait"), 0.5)),
            "CPU capacity allocated (%)": percentage(val["cpu_hours"], cfg["cpu_only_cores"] * 24),
            "GPU capacity allocated (%)": percentage(val["gpu_hours"], cfg["gpus"] * 24),
            "Backfill starts (flagged)": sum(e["backfill"] for e in events),
            "Backfill share of classified starts (%)": percentage(sum(e["backfill"] for e in events), len(classified)),
        })

    phases = []
    types = []
    for phase in cfg["phases"]:
        result = calculate_phase(cfg, phase, day_data)
        if result is None:
            continue
        row, type_rows = result
        phases.append(row)
        types.extend(type_rows)

    args.output.mkdir(parents=True, exist_ok=True)
    write_table(args.output / "daily.csv", daily)
    write_table(args.output / "phases.csv", phases)
    write_table(args.output / "waits_by_job_type.csv", types)
    make_plots(args.output, daily, types, phases, cfg.get("system", "HPC"))

    print(f"Processed {rows_read:,} rows ({len(seen):,} jobs)")
    print(f"Jobs with unavailable end times: {missing_ends:,}")
    print(f"Started jobs without usable Eligible timestamps: {missing_eligible_starts:,}")
    print(f"Results saved in {args.output}")
    print("Note: waiting times describe STARTED jobs only; pending jobs are not represented.")
    print("Note: allocation percentages omit jobs without End timestamps.")


if __name__ == "__main__":
    main()