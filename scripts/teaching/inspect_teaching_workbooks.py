#!/usr/bin/env python3
"""Audit local teaching Excel exports before combining/filtering 2026 data.

Reads only *.xlsx workbooks in the private teaching directory, reports aggregate
coverage and potential overlap, and writes an audit CSV beside the source files.
Does NOT export identifiable attendance records or modify source workbooks.
"""

from __future__ import annotations

import csv
import os
from collections import Counter
from pathlib import Path

import pandas as pd

DATA_DIR = Path(os.environ.get(
    "TEACHING_DATA_DIR", str(Path.home() / "hpc-analysis-data/2026/teaching")
)).expanduser()
YEAR_START = pd.Timestamp("2026-01-01")
YEAR_END = pd.Timestamp("2027-01-01")


def find_header_row(preview: pd.DataFrame) -> int | None:
    """Locate a row with the key headings (exports sometimes have title rows)."""
    for i, row in preview.iterrows():
        fields = {str(x).strip().casefold() for x in row if pd.notna(x)}
        if "date of course" in fields and ("person" in fields or "event id" in fields):
            return int(i)
    return None


def normalise_dates(values: pd.Series) -> pd.Series:
    """Parse Excel dates, including serial-date values and formatted text."""
    # Handle actual Excel date cells first; leave invalid values as NaT.
    serial = pd.to_numeric(values, errors="coerce")
    is_serial = serial.notna() & serial.between(20000, 90000)
    converted = pd.to_datetime(values.where(~is_serial), errors="coerce", dayfirst=True)
    if is_serial.any():
        converted.loc[is_serial] = pd.to_datetime(
            serial.loc[is_serial], unit="D", origin="1899-12-30", errors="coerce"
        )
    return converted


def id_text(value: object) -> str:
    if pd.isna(value):
        return ""
    text = str(value).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        return text[:-2]
    return text


def main() -> None:
    if not DATA_DIR.is_dir():
        raise SystemExit(f"Teaching-data folder not found: {DATA_DIR}")
    # This ignores Windows download sidecars such as :Zone.Identifier and :sec.endpointdlp.
    paths = sorted(p for p in DATA_DIR.glob("*.xlsx") if not p.name.startswith("~$"))
    if not paths:
        raise SystemExit(f"No .xlsx workbooks found in {DATA_DIR}")

    records: list[dict] = []
    keys_seen: set[tuple[str, str, str]] = set()
    overlapping_rows = 0
    total_2026 = 0
    print(f"Checking {len(paths)} Excel workbooks in {DATA_DIR}\n")

    for path in paths:
        try:
            book = pd.ExcelFile(path)
        except Exception as exc:
            print(f"WARNING: Cannot open {path.name}: {exc}")
            records.append({"File": path.name, "Sheet": "", "Issue": str(exc)})
            continue

        for sheet_name in book.sheet_names:
            item = {"File": path.name, "Sheet": sheet_name, "Issue": ""}
            try:
                preview = pd.read_excel(book, sheet_name=sheet_name, header=None,
                                        nrows=20, dtype=object)
                header = find_header_row(preview)
                if header is None:
                    item["Issue"] = "No 'Date of Course' header found in first 20 rows"
                    print(f"SKIP {path.name} [{sheet_name}]: {item['Issue']}")
                    records.append(item)
                    continue

                df = pd.read_excel(book, sheet_name=sheet_name, header=header,
                                   dtype=object)
                df.columns = [str(c).strip() for c in df.columns]
                date = normalise_dates(df["Date of Course"])
                in_year = (date >= YEAR_START) & (date < YEAR_END)
                pre_year = (date < YEAR_START)
                post_year = (date >= YEAR_END)
                n2026 = int(in_year.sum())
                total_2026 += n2026

                item.update({
                    "Header row": header + 1,
                    "Rows": len(df),
                    "Before 2026": int(pre_year.sum()),
                    "2026": n2026,
                    "After 2026": int(post_year.sum()),
                    "Invalid/empty date": int(date.isna().sum()),
                    "First 2026 course": date.loc[in_year].min().date().isoformat() if n2026 else "",
                    "Last 2026 course": date.loc[in_year].max().date().isoformat() if n2026 else "",
                    "Person column": "Person" in df.columns,
                    "Event ID column": "Event ID" in df.columns,
                })

                # Check overlap only if keys are available; do not print identities.
                if {"Person", "Event ID"}.issubset(df.columns):
                    for person, event, day in zip(df.loc[in_year, "Person"],
                                                  df.loc[in_year, "Event ID"],
                                                  date.loc[in_year]):
                        person_id, event_id = id_text(person), id_text(event)
                        if not person_id or not event_id:
                            continue
                        key = (person_id, event_id, day.date().isoformat())
                        if key in keys_seen:
                            overlapping_rows += 1
                        keys_seen.add(key)

                print(f"{path.name} [{sheet_name}]: "
                      f"{n2026} in 2026, {int(pre_year.sum())} before, "
                      f"{int(date.isna().sum())} undated")
            except Exception as exc:
                item["Issue"] = f"Unable to read sheet: {exc}"
                print(f"WARNING {path.name} [{sheet_name}]: {exc}")
            records.append(item)

    output = DATA_DIR / "teaching_workbook_audit.csv"
    fields = ["File", "Sheet", "Header row", "Rows", "Before 2026", "2026",
              "After 2026", "Invalid/empty date", "First 2026 course",
              "Last 2026 course", "Person column", "Event ID column", "Issue"]
    with output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(records)

    print(f"\nTotal 2026 rows across sheets (before deduplication): {total_2026:,}")
    print(f"Repeated (Person, Event ID, Date) combinations: {overlapping_rows:,}")
    print(f"Audit saved privately to: {output}")
    print("No original workbooks were changed, and no personal identifiers were printed.")


if __name__ == "__main__":
    main()
