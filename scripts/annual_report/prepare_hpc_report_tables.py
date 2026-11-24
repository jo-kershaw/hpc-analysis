#!/usr/bin/env python3
"""Package existing Aire/Calder 2026 CSV results into HPC reporting tables.

Run AFTER build_hpc_monthly_report_v2.py on Aire. Uses only the Python
standard library. Does not read or export usernames/job IDs. Rerun after the
underlying accounting extracts and monthly report have been refreshed.

Usage:
    python3 prepare_hpc_report_tables.py
    python3 prepare_hpc_report_tables.py --input /path/to/annual_breakdown

Output defaults to <input>/report_tables/.
"""
from __future__ import annotations

import argparse
import csv
import shutil
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

INPUT_FILES = {
    "annual_faculty.csv": "hpc_yearly_faculty.csv",
    "annual_user_type.csv": "hpc_yearly_user_type.csv",
    "annual_faculty_user_type.csv": "hpc_yearly_faculty_user_type.csv",
    "monthly_faculty.csv": "hpc_monthly_faculty.csv",
    "monthly_user_type.csv": "hpc_monthly_user_type.csv",
    "monthly_faculty_user_type.csv": "hpc_monthly_faculty_user_type.csv",
    "month_coverage.csv": "hpc_2026_month_coverage.csv",
}

METRIC_COLUMNS = [
    "Jobs submitted", "CPU-only core-hours", "GPU device-hours",
    "Unique active users (raw)", "Unique active users (adjusted)",
]
CAPACITY_COLUMNS = [
    "CPU-only mean allocated (%)", "GPU mean allocated (%)",
]
OUTPUT_COLUMNS = ["System", "Period", "Data coverage"] + METRIC_COLUMNS + CAPACITY_COLUMNS


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        raise SystemExit(f"Missing input file: {path}\nRun build_hpc_monthly_report_v2.py first.")
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def write_csv(path: Path, rows: list[dict[str, str]], columns: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def merge_system_rows(
    usage: list[dict[str, str]],
    capacity: list[dict[str, str]],
    coverage: dict[str, str],
    annual: bool,
) -> list[dict[str, str]]:
    capacities = {(r["System"], r["Period"]): r for r in capacity}
    result = []
    for row in sorted(usage, key=lambda r: (r["Period"], r["System"])):
        key = (row["System"], row["Period"])
        cap = capacities.get(key, {})
        status = "year to date" if annual and coverage.get("2026-12") != "complete" else "complete"
        if not annual:
            status = coverage.get(row["Period"], "not specified")
        output = {"System": row["System"], "Period": row["Period"], "Data coverage": status}
        for field in METRIC_COLUMNS + CAPACITY_COLUMNS:
            output[field] = row.get(field, cap.get(field, ""))
        result.append(output)
    return result

def fmt(value: str, decimal_places: int | None = None, suffix: str = "") -> str:
    if value is None or str(value).strip() == "":
        return "—"
    try:
        number = float(value)
    except (ValueError, TypeError):
        return str(value)
    if decimal_places is None:
        return f"{number:,.0f}{suffix}"
    return f"{number:,.{decimal_places}f}{suffix}"


def markdown_table(columns: list[str], values: list[list[str]]) -> str:
    def safe(value: str) -> str:
        return str(value).replace("|", "\\|").replace("\n", " ")
    lines = ["| " + " | ".join(map(safe, columns)) + " |",
             "|" + "|".join(["---"] * len(columns)) + "|"]
    for items in values:
        lines.append("| " + " | ".join(map(safe, items)) + " |")
    return "\n".join(lines)


def format_system(r: dict[str, str]) -> list[str]:
    return [
        r["Period"], r["System"], r["Data coverage"],
        fmt(r.get("Jobs submitted")),
        fmt(r.get("CPU-only core-hours"), 0),
        fmt(r.get("GPU device-hours"), 0),
        fmt(r.get("Unique active users (adjusted)")),
        fmt(r.get("CPU-only mean allocated (%)"), 2, "%"),
        fmt(r.get("GPU mean allocated (%)"), 2, "%"),
    ]


def format_group(r: dict[str, str], group: str) -> list[str]:
    return [
        r["System"], r[group],
        fmt(r.get("Jobs submitted")),
        fmt(r.get("CPU-only core-hours"), 0),
        fmt(r.get("CPU-only capacity share (%)"), 2, "%"),
        fmt(r.get("GPU device-hours"), 0),
        fmt(r.get("GPU capacity share (%)"), 2, "%"),
        fmt(r.get("Unique active users (adjusted)")),
    ]


def last_covered_day(coverage_rows: list[dict[str, str]]) -> str:
    candidates = []
    for row in coverage_rows:
        if row.get("Data status") in ("partial", "complete"):
            try:
                candidates.append(date.fromisoformat(row["Through (exclusive)"]))
            except (ValueError, TypeError, KeyError):
                pass
    if not candidates:
        return "not specified"
    return str(max(candidates) - timedelta(days=1))

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path.home() / "hpc-meeting-nov2026" / "annual_breakdown")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    source = args.input.expanduser()
    target = (args.output.expanduser() if args.output else source / "report_tables")
    monthly = read_csv(source / "hpc_monthly_system.csv")
    annual = read_csv(source / "hpc_yearly_system.csv")
    monthly_capacity = read_csv(source / "hpc_monthly_capacity_allocated.csv")
    annual_capacity = read_csv(source / "hpc_yearly_capacity_allocated.csv")
    coverage_rows = read_csv(source / "hpc_2026_month_coverage.csv")
    coverage = {r["Month"]: r["Data status"] for r in coverage_rows}
    if any(r.get("Period", "")[:4] != "2026" for r in monthly + annual):
        raise SystemExit("Found non-2026 reporting periods. Check the source files.")
    for input_name in INPUT_FILES.values():
        if not (source / input_name).is_file():
            raise SystemExit(f"Missing input file: {source / input_name}")
    required_capacity_fields = {
        "CPU-only core-hours (operational)", "GPU device-hours (operational)",
        "CPU-only capacity share (%)", "GPU capacity share (%)",
    }
    for level in ("monthly", "yearly"):
        for dimension in ("faculty", "user_type", "faculty_user_type"):
            path = source / f"hpc_{level}_{dimension}.csv"
            with path.open(newline="", encoding="utf-8-sig") as handle:
                fieldnames = set(csv.DictReader(handle).fieldnames or [])
            if not required_capacity_fields <= fieldnames:
                raise SystemExit(
                    f"Missing capacity columns in {path.name}. "
                    "Rerun the updated build_hpc_monthly_report_v2.py first."
                )
    target.mkdir(parents=True, exist_ok=True)

    monthly_system = merge_system_rows(monthly, monthly_capacity, coverage, annual=False)
    annual_system = merge_system_rows(annual, annual_capacity, coverage, annual=True)
    write_csv(target / "monthly_system.csv", monthly_system, OUTPUT_COLUMNS)
    write_csv(target / "annual_system.csv", annual_system, OUTPUT_COLUMNS)
    for out_name, input_name in INPUT_FILES.items():
        shutil.copyfile(source / input_name, target / out_name)

    annual_faculty = read_csv(source / "hpc_yearly_faculty.csv")
    annual_types = read_csv(source / "hpc_yearly_user_type.csv")
    upto = last_covered_day(coverage_rows)
    start = "2026-01-01"
    lines = [
        "# HPC annual reporting — calendar year 2026",
        "",
        f"**Provisional reporting period:** {start} to {upto} inclusive.",
        "The report is intended to be regenerated when extracts through 31 December 2026 are available.",
        "",
        "## System totals (year to date)",
        "",
        markdown_table(
            ["Period", "System", "Coverage", "Jobs", "CPU-only core-h", "GPU device-h", "Unique submitters", "CPU-only allocation", "GPU allocation"],
            [format_system(r) for r in annual_system],
        ),
        "",
        "## Monthly system totals",
        "",
        markdown_table(
            ["Month", "System", "Coverage", "Jobs", "CPU-only core-h", "GPU device-h", "Unique submitters", "CPU-only allocation", "GPU allocation"],
            [format_system(r) for r in monthly_system],
        ),
        "",
        "**Data coverage by month**",
        "",
        markdown_table(
            ["Month", "Status"],
            [[r["Month"], r["Data status"]] for r in coverage_rows],
        ),
        "",
        "## Annual faculty breakdown",
        "",
        "Capacity percentages use maximum available operational capacity. Calder's "
        "allocated-hour totals include pre-launch activity; its capacity percentages "
        "use allocations from 12 October onwards.",
        "",
        markdown_table(
            ["System", "Faculty", "Jobs", "CPU-only core-h", "CPU capacity", "GPU device-h", "GPU capacity", "Unique submitters"],
            [format_group(r, "Faculty") for r in sorted(annual_faculty, key=lambda r: (r["System"], r["Faculty"]))],
        ),
        "",
        "## Annual user-type breakdown",
        "",
        markdown_table(
            ["System", "User type", "Jobs", "CPU-only core-h", "CPU capacity", "GPU device-h", "GPU capacity", "Unique submitters"],
            [format_group(r, "User type") for r in sorted(annual_types, key=lambda r: (r["System"], r["User type"]))],
        ),
        "",
        "## Detailed tables",
        "",
        "The accompanying CSVs include monthly and annual breakdowns with allocated hours and capacity percentages by faculty, user type, "
        "and faculty × user type, separately for Aire and Calder. These are suitable "
        "for filtering/pivoting in Excel.",
        "",
        "",
    ]
    (target / "hpc_summary.md").write_text("\n".join(lines), encoding="utf-8")

    print(f"Prepared HPC reporting tables: {target}")
    print(f"Reporting through: {upto}")
    for name in ("hpc_summary.md", "annual_system.csv", "monthly_system.csv", *INPUT_FILES.keys()):
        print(f"  {name}")


if __name__ == "__main__":
    main()