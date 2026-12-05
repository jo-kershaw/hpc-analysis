#!/usr/bin/env python3
"""Explore how Slurm scheduler changes affect *users*, not only jobs.

This does NOT modify the existing scheduler analysis or blog plots.
Uses the same private pipe-delimited sacct file and scheduler change JSON.

User cohorts are fixed using pre-change submission history visible in the extract:
  - top N pre-change submitters (by job count)
  - other pre-change submitters
  - no pre-change submissions found in the extract

A 'newly eligible' job became eligible within the phase and started there.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

ARC_RED = "#d62828"
ARC_TEAL = "#0d5b57"
ARC_NAVY = "#0c2d48"
GREY = "#788791"
COHORTS = (
    "Top pre-change submitters",
    "Other pre-change submitters",
    "No pre-change submissions in extract",
)
COHORT_COLOURS = (ARC_RED, ARC_TEAL, ARC_NAVY)
KINDS = ("CPU 1-8", "CPU 9-64", "CPU 65+", "GPU")


@dataclass(frozen=True)
class Event:
    user: str
    phase: int
    day: date
    kind: str
    eligible_wait_h: float | None
    submitted_in_phase: bool
    eligible_in_phase: bool
    eligible_before_phase: bool
    run_h: float | None


def parse_time(value: str | None) -> datetime | None:
    value = (value or "").strip()
    if value in ("", "Unknown", "None", "N/A"):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        raise ValueError("Mixed/offset-aware timestamps: expected cluster-local sacct times")
    return parsed


def parse_gpu(tres: str | None) -> int:
    counts: dict[str, int] = {}
    for part in (tres or "").split(","):
        name, sep, value = part.partition("=")
        if sep:
            try:
                counts[name] = int(float(value))
            except ValueError:
                pass
    if "gres/gpu" in counts:
        return counts["gres/gpu"]
    return sum(v for k, v in counts.items() if k.startswith("gres/gpu:"))


def job_kind(cpus: int, gpus: int) -> str:
    if gpus:
        return "GPU"
    if cpus <= 8:
        return "CPU 1-8"
    if cpus <= 64:
        return "CPU 9-64"
    return "CPU 65+"


def median(values) -> float | None:
    values = sorted(values)
    if not values:
        return None
    n = len(values)
    return (values[n // 2] if n % 2 else (values[n // 2 - 1] + values[n // 2]) / 2)


def nice(value: float | None, places: int = 3) -> float | None:
    return round(value, places) if value is not None else None


def percent(part: int, total: int) -> float | None:
    return round(part * 100 / total, 1) if total else None


def write_csv(path: Path, rows: list[dict], columns: list[str] | None = None) -> None:
    cols = columns or (list(rows[0]) if rows else None)
    if cols is None:
        return
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=cols)
        writer.writeheader()
        writer.writerows(rows)


def wait_values(events: list[Event], *, new_eligible=False, new_submitted=False) -> list[float]:
    return [e.eligible_wait_h for e in events
            if e.eligible_wait_h is not None
            and (not new_eligible or e.eligible_in_phase)
            and (not new_submitted or (e.eligible_in_phase and e.submitted_in_phase))]


def user_weighted_median(events: list[Event], *, new_eligible=False, new_submitted=False,
                         minimum: int = 1) -> tuple[float | None, int]:
    # Each account contributes ONE median, irrespective of its job count.
    by_user: dict[str, list[float]] = defaultdict(list)
    for e in events:
        if e.eligible_wait_h is None:
            continue
        if new_eligible and not e.eligible_in_phase:
            continue
        if new_submitted and not (e.eligible_in_phase and e.submitted_in_phase):
            continue
        by_user[e.user].append(e.eligible_wait_h)
    per_user = [median(v) for v in by_user.values() if len(v) >= minimum]
    return median(per_user), len(per_user)


def create_cohort_rows(events: list[Event], cfg: dict, last: date, cohort_for: dict[str, str]) -> list[dict]:
    grouped: dict[tuple[int, str, str], list[Event]] = defaultdict(list)
    for e in events:
        grouped[(e.phase, e.kind, cohort_for[e.user])].append(e)
    output = []
    for i, phase in enumerate(cfg["phases"]):
        first = date.fromisoformat(phase["start"])
        end = date.fromisoformat(phase["end"])
        days = max(0, (min(end, last + timedelta(days=1)) - first).days)
        for kind in KINDS:
            for cohort in COHORTS:
                subset = grouped[(i, kind, cohort)]
                all_waits = wait_values(subset)
                new_waits = wait_values(subset, new_eligible=True)
                fresh_waits = wait_values(subset, new_submitted=True)
                user_med, user_n = user_weighted_median(subset)
                new_med, new_n = user_weighted_median(subset, new_eligible=True)
                fresh_med, fresh_n = user_weighted_median(subset, new_submitted=True)
                new_user_days = defaultdict(set)
                for e in subset:
                    if e.eligible_in_phase:
                        new_user_days[e.day].add(e.user)
                output.append({
                    "Phase": phase["name"],
                    "Observed days": days,
                    "Phase complete": days == (end - first).days,
                    "Job type": kind,
                    "User cohort": cohort,
                    "Jobs started": len(subset),
                    "Distinct users with starts": len({e.user for e in subset}),
                    "Newly eligible jobs started": len(new_waits),
                    "Newly submitted and eligible jobs started": len(fresh_waits),
                    "Starts eligible before this phase (%)": percent(
                        sum(e.eligible_before_phase for e in subset), len(subset)),
                    "Newly eligible distinct users per day": nice(
                        sum(len(v) for v in new_user_days.values()) / days, 2) if days else None,
                    "Job-weighted median eligible wait, all starts (h)": nice(median(all_waits)),
                    "User-weighted median eligible wait, all starts (h)": nice(user_med),
                    "Users contributing to all-start user median": user_n,
                    "Job-weighted median eligible wait, newly eligible (h)": nice(median(new_waits)),
                    "User-weighted median eligible wait, newly eligible (h)": nice(new_med),
                    "Users contributing to newly eligible user median": new_n,
                    "User-weighted median eligible wait, newly submitted + eligible (h)": nice(fresh_med),
                    "Users contributing to fresh-submission user median": fresh_n,
                })
    return output


def create_paired_rows(events: list[Event], cfg: dict, cohort_for: dict[str, str],
                       minimum: int) -> list[dict]:
    # Paired cohorts use the SAME users with sufficient newly eligible starts in
    # each phase. Missing/zero sample sizes are reported, not silently dropped.
    grouped: dict[tuple[int, str, str], list[float]] = defaultdict(list)
    for e in events:
        if e.eligible_in_phase and e.eligible_wait_h is not None:
            grouped[(e.phase, e.kind, e.user)].append(e.eligible_wait_h)
    output = []
    for comparison in range(1, len(cfg["phases"])):
        for kind in KINDS:
            for cohort in COHORTS:
                users = sorted({u for p, k, u in grouped
                                if k == kind and cohort_for[u] == cohort and p in (0, comparison)})
                paired = [(median(grouped[(0, kind, u)]), median(grouped[(comparison, kind, u)]))
                          for u in users
                          if len(grouped[(0, kind, u)]) >= minimum
                          and len(grouped[(comparison, kind, u)]) >= minimum]
                changes = [after - before for before, after in paired]
                output.append({
                    "Baseline": cfg["phases"][0]["name"],
                    "Comparison": cfg["phases"][comparison]["name"],
                    "Job type": kind,
                    "User cohort": cohort,
                    "Minimum newly eligible starts per user per phase": minimum,
                    "Matched users": len(paired),
                    "Users with lower median wait": sum(c < 0 for c in changes),
                    "Share with lower median wait (%)": percent(sum(c < 0 for c in changes), len(changes)),
                    "Median within-user change in wait (hours)": nice(median(changes)),
                })
    return output


def create_large_short_rows(events: list[Event], cfg: dict, last: date,
                            cohort_for: dict[str, str], limit_hours: float) -> list[dict]:
    """Separately examine large CPU jobs that ended within a short duration.

    Run duration is observed (not requested). Jobs with no End are omitted.
    """
    filtered = [e for e in events if e.kind == "CPU 65+" and e.run_h is not None
                and 0 <= e.run_h <= limit_hours]
    by_phase: dict[tuple[int, str], list[Event]] = defaultdict(list)
    for e in filtered:
        by_phase[(e.phase, cohort_for[e.user])].append(e)
    rows = []
    for i, phase in enumerate(cfg["phases"]):
        start = date.fromisoformat(phase["start"])
        end = date.fromisoformat(phase["end"])
        days = max(0, (min(end, last + timedelta(days=1)) - start).days)
        for cohort in COHORTS:
            subset = by_phase[(i, cohort)]
            wait, users = user_weighted_median(subset, new_eligible=True)
            rows.append({
                "Phase": phase["name"],
                "Days observed": days,
                "User cohort": cohort,
                "Max observed run duration (hours)": limit_hours,
                "Large, short CPU jobs started and ended": len(subset),
                "Newly eligible large, short jobs": sum(e.eligible_in_phase for e in subset),
                "Distinct users with large, short starts": len({e.user for e in subset}),
                "Newly eligible user-weighted median wait (hours)": nice(wait),
                "Users contributing to median": users,
            })
    return rows


def create_private_profiles(events: list[Event], history: Counter, cohort_for: dict[str, str],
                            cfg: dict) -> list[dict]:
    by_user_phase: dict[tuple[str, int], list[Event]] = defaultdict(list)
    for e in events:
        by_user_phase[(e.user, e.phase)].append(e)
    users = sorted(set(history) | {e.user for e in events},
                   key=lambda u: (-history[u], u))
    output = []
    for user in users:
        row = {"User (private)": user,
               "Pre-change submitted jobs in extract": history[user],
               "Cohort": cohort_for[user]}
        for i, phase in enumerate(cfg["phases"]):
            es = by_user_phase[(user, i)]
            short = f"Phase {i + 1}"
            row[f"{short} ({phase['name']}) starts"] = len(es)
            row[f"{short} CPU 1-8 starts"] = sum(e.kind == "CPU 1-8" for e in es)
            row[f"{short} CPU 9-64 starts"] = sum(e.kind == "CPU 9-64" for e in es)
            row[f"{short} CPU 65+ starts"] = sum(e.kind == "CPU 65+" for e in es)
            row[f"{short} GPU starts"] = sum(e.kind == "GPU" for e in es)
            row[f"{short} newly eligible starts"] = sum(e.eligible_in_phase for e in es)
            row[f"{short} median eligible wait (h)"] = nice(median(wait_values(es)))
            row[f"{short} newly eligible median wait (h)"] = nice(median(wait_values(es, new_eligible=True)))
            large = [e.run_h for e in es if e.kind == "CPU 65+" and e.run_h is not None]
            row[f"{short} CPU 65+ median runtime (h)"] = nice(median(large))
            row[f"{short} CPU 65+ jobs ended in <=1h"] = sum(
                e.kind == "CPU 65+" and e.run_h is not None and 0 <= e.run_h <= 1
                for e in es)
        output.append(row)
    return output


def create_selected_rows(events: list[Event], cfg: dict, chosen: list[tuple[str, str]]) -> list[dict]:
    selected = {user for user, _ in chosen}
    by_key: dict[tuple[str, int, str], list[Event]] = defaultdict(list)
    for e in events:
        if e.user in selected:
            by_key[(e.user, e.phase, e.kind)].append(e)
    output = []
    for user, label in chosen:
        for i, phase in enumerate(cfg["phases"]):
            for kind in KINDS:
                es = by_key[(user, i, kind)]
                output.append({
                    "Case": label,
                    "Phase": phase["name"],
                    "Job type": kind,
                    "Jobs started": len(es),
                    "Newly eligible starts": sum(e.eligible_in_phase for e in es),
                    "Submitted and eligible in phase": sum(
                        e.submitted_in_phase and e.eligible_in_phase for e in es),
                    "Median eligible wait all starts (hours)": nice(median(wait_values(es))),
                    "Median eligible wait newly eligible (hours)": nice(
                        median(wait_values(es, new_eligible=True))),
                    "Median eligible wait new submission (hours)": nice(
                        median(wait_values(es, new_submitted=True))),
                })
    return output


def plot_cohort_waits(output: Path, rows: list[dict], cfg: dict, *, gpu: bool) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.patches as patches

    kinds = ["GPU"] if gpu else ["CPU 1-8", "CPU 9-64", "CPU 65+"]
    fig, axes = plt.subplots(1, len(kinds), figsize=(11.2 if gpu else 15.4, 5.5), squeeze=False)
    axes = axes[0]
    labels = [phase["name"].replace("Fairshare + ", "Fairshare +\n") for phase in cfg["phases"]]
    for ax, kind in zip(axes, kinds):
        values = [r for r in rows if r["Job type"] == kind]
        observed = {r["Phase"] for r in values if r["Observed days"]}
        minute_units = kind in ("CPU 1-8", "CPU 9-64")
        factor = 60 if minute_units else 1
        has_values = False
        for colour, cohort, linestyle, marker in zip(COHORT_COLOURS, COHORTS, ("-", "--", "-."), ("o", "s", "^")):
            series = []
            for p in cfg["phases"]:
                v = next((r["User-weighted median eligible wait, newly eligible (h)"]
                          for r in values if r["Phase"] == p["name"] and r["User cohort"] == cohort), None)
                series.append(v * factor if v is not None else math.nan)
            has_values = has_values or any(not math.isnan(v) for v in series)
            ax.plot(range(len(labels)), series, color=colour, linestyle=linestyle,
                    marker=marker, markersize=6, linewidth=2.0, label=cohort)
        for i, phase in enumerate(cfg["phases"]):
            if phase["name"] not in observed:
                ax.axvspan(i - .40, i + .40, facecolor="#EDF1F3", hatch="///",
                           edgecolor="#B8C3C8", linewidth=0, zorder=-1)
                ax.text(i, .83, "Awaiting data", ha="center", va="center",
                        transform=ax.get_xaxis_transform(), fontsize=9, color=ARC_NAVY,
                        bbox={"facecolor": "white", "edgecolor": "none", "alpha": .96, "pad": 3})
        ax.set_xticks(range(len(labels)), labels, fontsize=8.5)
        ax.set_xlim(-.45, len(labels) - .55)
        ax.set_title(kind, fontsize=12, fontweight="bold", color=ARC_NAVY)
        ax.set_ylabel("Minutes" if minute_units else "Hours")
        ax.grid(axis="y", color="#D9E0E3", linewidth=.8)
        ax.spines[["top", "right"]].set_visible(False)
        ax.set_ylim(bottom=0)
        if not has_values:
            ax.set_yticks([])
            ax.text(.36, .43, "No newly eligible starts\nwith a recorded wait", ha="center",
                    va="center", transform=ax.transAxes, color="#53626B", fontsize=9)
    fig.suptitle(("GPU" if gpu else "CPU") + ": user-weighted scheduling waits", fontsize=16,
                 color=ARC_NAVY, fontweight="bold", y=.99)
    handles, legend_labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, legend_labels, loc="lower center", bbox_to_anchor=(.5, .06),
               frameon=False, ncol=3, fontsize=9)
    fig.text(.5, .01, "Median across users' median eligible-to-start waits; only jobs first eligible within each phase.",
             ha="center", fontsize=8.8, color="#53626B")
    fig.subplots_adjust(left=.07 if gpu else .06, right=.98, top=.84, bottom=.26, wspace=.30)
    fig.savefig(output / ("gpu_user_access.png" if gpu else "cpu_user_access.png"), dpi=180, facecolor="white")
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Private sacct PSV export")
    parser.add_argument("--config", type=Path, required=True, help="Existing scheduler changes JSON")
    parser.add_argument("--through", required=True, help="Last fully observed date (YYYY-MM-DD)")
    parser.add_argument("--output", type=Path, required=True, help="PRIVATE directory for all output")
    parser.add_argument("--history-start", default="2026-10-12", help="Start of baseline history for defining heavy submitters")
    parser.add_argument("--top-n", type=int, default=5, help="Pre-change heavy submitters by submission count")
    parser.add_argument("--min-paired-jobs", type=int, default=2, help="Minimum newly eligible starts per user in each comparison period")
    parser.add_argument("--short-runtime-hours", type=float, default=1.0,
                        help="Observed runtime threshold for the large-short CPU check (default: 1h)")
    parser.add_argument("--users-file", type=Path, default=None, help="One username[,case_label] per line")
    args = parser.parse_args()
    if not args.input.is_file():
        parser.error(f"Missing input: {args.input}")
    if args.top_n < 1 or args.min_paired_jobs < 1 or args.short_runtime_hours <= 0:
        parser.error("--top-n, --min-paired-jobs and --short-runtime-hours must be positive")
    import os
    os.umask(0o077)
    script = Path(__file__).resolve()
    # Guard against accidental GitHub upload when installed in the expected
    # scripts/scheduler_changes/ location.
    repo = (script.parent.parent.parent if script.parent.name == "scheduler_changes"
            and script.parent.parent.name == "scripts" else None)
    if repo is not None and args.output.resolve().is_relative_to(repo):
        parser.error("Output contains private user data. Choose a folder OUTSIDE the GitHub repository.")
    if repo is not None and args.users_file and args.users_file.resolve().is_relative_to(repo):
        parser.error("The private --users-file must be outside the GitHub repository.")
    cfg = json.loads(args.config.read_text(encoding="utf-8"))
    phases = cfg["phases"]
    first_change = date.fromisoformat(phases[0]["end"])
    history_start = date.fromisoformat(args.history_start)
    last = date.fromisoformat(args.through)
    if history_start >= first_change:
        parser.error("--history-start must precede the first change")
    if last >= date.today():
        parser.error("--through must be earlier than today")

    windows = [(datetime.fromisoformat(p["start"]), datetime.fromisoformat(p["end"])) for p in phases]
    seen: set[str] = set()
    history: Counter = Counter()
    events: list[Event] = []
    rows_read = 0
    eligible_missing = 0
    with args.input.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file, delimiter="|")
        needed = {"JobID", "User", "Submit", "Eligible", "Start", "End", "AllocCPUS", "AllocTRES"}
        missing = needed - set(reader.fieldnames or [])
        if missing:
            parser.error(f"Missing sacct columns: {sorted(missing)}")
        for row in reader:
            rows_read += 1
            jobid = (row["JobID"] or "").strip()
            if not jobid or "." in jobid or jobid in seen:
                continue
            seen.add(jobid)
            user = (row["User"] or "").strip()
            if not user:
                continue
            submitted = parse_time(row["Submit"])
            eligible = parse_time(row["Eligible"])
            started = parse_time(row["Start"])
            ended = parse_time(row["End"])
            if submitted and history_start <= submitted.date() < first_change:
                history[user] += 1
            if not started or started.date() > last:
                continue
            phase_index = next((i for i, (begin, end) in enumerate(windows)
                                if begin <= started < end), None)
            if phase_index is None:
                continue
            begin, end = windows[phase_index]
            if not eligible or eligible > started:
                eligible_missing += 1
                wait = None
            else:
                wait = (started - eligible).total_seconds() / 3600
            if ended and ended >= started and ended.date() <= last:
                run_h = (ended - started).total_seconds() / 3600
            else:
                run_h = None
            try:
                cpus = int(float(row["AllocCPUS"] or 0))
            except ValueError:
                cpus = 0
            events.append(Event(
                user=user,
                phase=phase_index,
                day=started.date(),
                kind=job_kind(cpus, parse_gpu(row["AllocTRES"])),
                eligible_wait_h=wait,
                eligible_in_phase=wait is not None and eligible is not None and begin <= eligible < end,
                submitted_in_phase=submitted is not None and begin <= submitted < end,
                eligible_before_phase=wait is not None and eligible is not None and eligible < begin,
                run_h=run_h,
            ))

    top_users = {u for u, _ in history.most_common(args.top_n)}
    def cohort(user: str) -> str:
        if user in top_users:
            return COHORTS[0]
        if history[user]:
            return COHORTS[1]
        return COHORTS[2]
    cohort_for = {u: cohort(u) for u in set(history) | {e.user for e in events}}

    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(args.output, 0o700)
    cohort_rows = create_cohort_rows(events, cfg, last, cohort_for)
    paired_rows = create_paired_rows(events, cfg, cohort_for, args.min_paired_jobs)
    private_profiles = create_private_profiles(events, history, cohort_for, cfg)
    write_csv(args.output / "access_by_cohort_and_type.csv", cohort_rows)
    write_csv(args.output / "paired_user_access.csv", paired_rows)
    write_csv(args.output / "large_short_cpu_access.csv",
              create_large_short_rows(events, cfg, last, cohort_for, args.short_runtime_hours))
    write_csv(args.output / "private_user_profiles.csv", private_profiles)

    if args.users_file:
        if not args.users_file.is_file():
            parser.error(f"Missing --users-file: {args.users_file}")
        chosen = []
        seen_users = set()
        seen_labels = set()
        for line in args.users_file.read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            user, _, label = line.strip().partition(",")
            user, label = user.strip(), label.strip()
            if not user:
                parser.error("Empty username in --users-file")
            if user in seen_users:
                continue
            if not label:
                label = f"User {len(chosen) + 1}"
            if label in seen_labels:
                parser.error(f"Duplicate case label: {label}")
            seen_users.add(user)
            seen_labels.add(label)
            chosen.append((user, label))
        write_csv(args.output / "selected_users_anonymised.csv",
                  create_selected_rows(events, cfg, chosen))
        write_csv(args.output / "selected_users_key_PRIVATE.csv",
                  [{"Anonymous case": label, "User (private)": user}
                   for user, label in chosen],
                  columns=["Anonymous case", "User (private)"])
        unknown = {user for user, _ in chosen} - set(cohort_for)
        if unknown:
            print(f"Warning: {len(unknown)} selected names have no matching records")

    plot_cohort_waits(args.output, cohort_rows, cfg, gpu=False)
    plot_cohort_waits(args.output, cohort_rows, cfg, gpu=True)
    print(f"Processed {rows_read:,} rows; {len(events):,} starts in analysed phases; {len(cohort_for):,} users observed")
    print(f"Started jobs with unavailable eligible time: {eligible_missing:,}")
    print(f"Top-{args.top_n} users selected by PRE-CHANGE submissions, from {history_start} through {first_change - timedelta(days=1)}")
    print(f"Private results in {args.output}")


if __name__ == "__main__":
    main()
