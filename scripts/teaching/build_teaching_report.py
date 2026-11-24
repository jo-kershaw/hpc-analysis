#!/usr/bin/env python3
"""Build private, aggregate 2026 teaching statistics from Excel exports.

Read the FIRST worksheet of each .xlsx workbook (the course attendance sheet).
Other worksheets such as Header and RawData duplicate the same records.
Retain the raw categories and create additional standardised faculty/user-type tables.

Requirements: pandas, openpyxl.
Environment: TEACHING_DATA_DIR (default ~/hpc-analysis-data/2026/teaching)
Optional:    TEACHING_REPORT_YEAR (default 2026)
"""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd

DATA_DIR = Path(os.environ.get("TEACHING_DATA_DIR", str(
    Path.home() / "hpc-analysis-data/2026/teaching"
))).expanduser()
YEAR = int(os.environ.get("TEACHING_REPORT_YEAR", "2026"))
START = pd.Timestamp(year=YEAR, month=1, day=1)
END = pd.Timestamp(year=YEAR + 1, month=1, day=1)
OUT = DATA_DIR / "report_tables"
REQUIRED = {"Date of Course", "Person", "Event ID"}


def find_header_row(preview: pd.DataFrame) -> int | None:
    for i, row in preview.iterrows():
        fields = {str(x).strip().casefold() for x in row if pd.notna(x)}
        if {"date of course", "person", "event id"} <= fields:
            return int(i)
    return None


def parse_dates(values: pd.Series) -> pd.Series:
    numbers = pd.to_numeric(values, errors="coerce")
    excel_serials = numbers.notna() & numbers.between(20000, 90000)
    dates = pd.to_datetime(values.where(~excel_serials), errors="coerce", dayfirst=True)
    if excel_serials.any():
        dates.loc[excel_serials] = pd.to_datetime(
            numbers.loc[excel_serials], unit="D", origin="1899-12-30", errors="coerce"
        )
    return dates


def id_text(value: object) -> str:
    if pd.isna(value):
        return ""
    result = str(value).strip()
    return result[:-2] if result.endswith(".0") and result[:-2].isdigit() else result


def field_text(value: object) -> str:
    if pd.isna(value):
        return ""
    return str(value).strip()


def course_from_filename(name: str) -> str:
    return name.split("_", 1)[0].strip()


def delivery_from_filename(name: str) -> str:
    lower = name.casefold()
    is_online = "online" in lower
    is_in_person = "inperson" in lower or "in-person" in lower
    if is_online and is_in_person:
        return "Mixed / check export"
    if is_online:
        return "Online"
    if is_in_person:
        return "In person"
    return "Unspecified"


def attendee_category(row: pd.Series) -> str:
    """Retain the export's own type wording; don't guess what TE/DE mean."""
    student = field_text(row.get("Student Class"))
    subgroup = field_text(row.get("Employee Subgroup"))
    group = field_text(row.get("Employee Group"))
    if student:
        return f"Student Class: {student}"
    if subgroup:
        return f"Employee Subgroup: {subgroup}"
    if group:
        return f"Employee Group: {group}"
    return "Unclassified"


# Faculty names are harmonised to the seven legacy reporting faculties.
# Central services remain separate. Original faculty values are retained.
FACULTY_NAMES = {
    "Faculty Engineering & Physical Sciences": "Engineering and Physical Sciences",
    "Faculty of Arts, Humanities and Cultures": "Arts, Humanities and Cultures",
    "Faculty of Biological Sci": "Biological Sciences",
    "Faculty of Biological Sciences": "Biological Sciences",
    "Faculty of Business": "Business",
    "Faculty of Education Soc Sciences & Law": "Social Sciences",
    "Faculty of Environment": "Environment",
    "Faculty of Medicine & Health": "Medicine and Health",
    "Corporate Services": "Corporate Services",
}

# Student Class RP and TP denote research and taught postgraduates.
EMPLOYEE_TYPES = {
    "AR (Res)": "Research staff",
    "AR Admin": "Professional / administrative staff",
    "Academic": "Academic staff (unspecified)",
    "Anc (stand & linked)": "Other staff",
    "Clerical": "Professional / administrative staff",
    "Teaching Only": "Teaching staff",
    "Technical": "Technical staff",
    "Visit & hon (unpaid)": "Visiting / honorary",
}
STUDENT_TYPES = {"RP": "PGR", "TP": "PGT", "UG": "UG"}


def standard_faculty(value: object) -> str:
    original = field_text(value) or "Unclassified"
    return FACULTY_NAMES.get(original, original)


def report_user_type(row: pd.Series) -> str:
    cls = field_text(row.get("Student Class"))
    subgroup = field_text(row.get("Employee Subgroup"))
    group = field_text(row.get("Employee Group"))
    if cls:
        return STUDENT_TYPES.get(cls, f"Student (unmapped: {cls})")
    if subgroup:
        return EMPLOYEE_TYPES.get(subgroup, f"Staff (unmapped: {subgroup})")
    if group:
        return f"Other (source: {group})"
    return "Unclassified"


def statistics(df: pd.DataFrame) -> pd.Series:
    return pd.Series({
        "Attendance records": len(df),
        "Unique attendees": df["Person"].nunique(),
        "Unique Event IDs": df["Event ID"].nunique(),
        "Unique event/date combinations": df[["Event ID", "Course date"]].drop_duplicates().shape[0],
    })


def grouped(df: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    if not columns:
        return statistics(df).to_frame().T
    pieces = []
    for labels, part in df.groupby(columns, dropna=False, sort=True):
        labels = labels if isinstance(labels, tuple) else (labels,)
        pieces.append({**dict(zip(columns, labels)), **statistics(part).to_dict()})
    return pd.DataFrame(pieces, columns=columns + list(statistics(df).index))


def save(df: pd.DataFrame, filename: str) -> None:
    path = OUT / filename
    df.to_csv(path, index=False)
    print(f"  {filename} ({len(df):,} rows)")

def main() -> None:
    paths = sorted(p for p in DATA_DIR.glob("*.xlsx") if not p.name.startswith("~$"))
    if not paths:
        raise SystemExit(f"No .xlsx workbooks in {DATA_DIR}")
    OUT.mkdir(parents=True, exist_ok=True)
    os.chmod(OUT, 0o700)

    frames: list[pd.DataFrame] = []
    audit: list[dict] = []
    print(f"Reading first attendance sheet in {len(paths)} workbooks (year {YEAR})")

    for path in paths:
        entry = {"File": path.name, "Sheet": "", "2026 records": 0,
                 "Earlier records": 0, "Later records": 0, "Undated": 0, "Issue": ""}
        try:
            with pd.ExcelFile(path) as book:
                sheet = book.sheet_names[0]
                entry["Sheet"] = sheet
                preview = pd.read_excel(book, sheet_name=sheet, header=None,
                                        nrows=20, dtype=object)
                header = find_header_row(preview)
                if header is None:
                    raise ValueError("Required header not found in first 20 rows")
                df = pd.read_excel(book, sheet_name=sheet, header=header, dtype=object)
            df.columns = [str(c).strip() for c in df.columns]
            if not REQUIRED.issubset(df.columns):
                raise ValueError("Missing required columns: " + ", ".join(sorted(REQUIRED - set(df.columns))))

            dates = parse_dates(df["Date of Course"])
            in_year = (dates >= START) & (dates < END)
            entry["2026 records"] = int(in_year.sum())
            entry["Earlier records"] = int((dates < START).sum())
            entry["Later records"] = int((dates >= END).sum())
            entry["Undated"] = int(dates.isna().sum())
            df = df.loc[in_year].copy()
            if not df.empty:
                df["Course date"] = dates.loc[in_year].dt.date.astype(str).values
                df["Person"] = df["Person"].map(id_text)
                df["Event ID"] = df["Event ID"].map(id_text)
                missing = (df["Person"] == "") | (df["Event ID"] == "")
                if missing.any():
                    entry["Issue"] = f"{int(missing.sum())} records missing Person/Event ID"
                    df = df.loc[~missing].copy()
                if not df.empty:
                    df["Course"] = course_from_filename(path.name)
                    df["Delivery"] = delivery_from_filename(path.name)
                    df["Source file"] = path.name
                    df["Month"] = df["Course date"].str[:7]
                    df["Faculty"] = df.get(
                        "Faculty Org Unit", pd.Series("", index=df.index)
                    ).map(field_text).replace("", "Unclassified")
                    df["Attendee category (source)"] = df.apply(attendee_category, axis=1)
                    df["Faculty (standardised)"] = df["Faculty"].map(standard_faculty)
                    df["User type"] = df.apply(report_user_type, axis=1)
                    for col in ("Student Class", "Employee Group", "Employee Subgroup"):
                        if col not in df.columns:
                            df[col] = ""
                        df[col] = df[col].map(field_text).replace("", "(blank)")
                    frames.append(df)
        except Exception as exc:
            entry["Issue"] = str(exc)
        audit.append(entry)
        print(f"  {path.name}: {entry['2026 records']} in {YEAR}" +
              (f" [CHECK: {entry['Issue']}]" if entry["Issue"] else ""))

    if not frames:
        save(pd.DataFrame(audit), "source_coverage.csv")
        raise SystemExit(f"No valid attendance rows for {YEAR}")

    all_rows = pd.concat(frames, ignore_index=True, sort=False)
    key = ["Person", "Event ID", "Course date"]
    duplicates = int(all_rows.duplicated(key).sum())
    # Duplicate copies (e.g. overlapping Excel exports) are counted once.
    clean = all_rows.drop_duplicates(key, keep="first").copy()

    # Broad teaching subject areas
    def course_type(code):
        code = str(code).strip().upper()

        if code == "SWD1B":
            return "R"
        if code.startswith("SWD"):
            return "Software development"
        if code in ("HPC0", "HPC1"):
            return "HPC"
        return "Other / review"


    course_types = [
        "HPC",
        "R",
        "Software development",
        "Other / review",
    ]

    clean["Course type"] = clean["Course"].map(course_type)

    def course_type_table(category, metric):
        if metric == "Unique attendees":
            counts = clean.groupby(
                [category, "Course type"]
            )["Person"].nunique()
            row_totals = clean.groupby(category)["Person"].nunique()
            column_totals = clean.groupby("Course type")["Person"].nunique()
            grand_total = clean["Person"].nunique()
        else:
            counts = clean.groupby([category, "Course type"]).size()
            row_totals = clean.groupby(category).size()
            column_totals = clean.groupby("Course type").size()
            grand_total = len(clean)

        table = counts.unstack(fill_value=0)
        table = table.reindex(columns=course_types, fill_value=0)
        table["All courses"] = row_totals
        table.loc["TOTAL"] = [
            int(column_totals.get(c, 0)) for c in course_types
        ] + [int(grand_total)]

        table.index.name = (
            "Faculty" if category == "Faculty (standardised)"
            else "User type"
        )
        return table.reset_index()

    for category, prefix in (
        ("Faculty (standardised)", "faculty"),
        ("User type", "user_type"),
    ):
        for metric, suffix in (
            ("Unique attendees", "unique_attendees"),
            ("Attendance records", "attendance_records"),
        ):
            save(
                course_type_table(category, metric),
                f"{prefix}_by_course_type_{suffix}.csv"
            )

    save(grouped(clean, ["Course type"]), "annual_by_course_type.csv")
    save(
        grouped(clean, ["Month", "Course type"]),
        "monthly_by_course_type.csv"
    )

    save(pd.DataFrame(audit), "source_coverage.csv")
    save(grouped(clean, [] ).assign(Year=YEAR)[
        ["Year", "Attendance records", "Unique attendees", "Unique Event IDs", "Unique event/date combinations"]
    ], "annual_totals.csv")
    save(grouped(clean, ["Month"]), "monthly_totals.csv")
    save(grouped(clean, ["Course", "Delivery"]), "annual_by_course_delivery.csv")
    save(grouped(clean, ["Month", "Course", "Delivery"]), "monthly_by_course_delivery.csv")
    save(grouped(clean, ["Faculty"]), "annual_by_faculty.csv")
    save(grouped(clean, ["Month", "Faculty"]), "monthly_by_faculty.csv")
    save(grouped(clean, ["Attendee category (source)"]), "annual_by_attendee_category.csv")
    save(grouped(clean, ["Month", "Attendee category (source)"]), "monthly_by_attendee_category.csv")
    save(grouped(clean, ["Month", "Faculty", "Attendee category (source)"]),
         "monthly_by_faculty_category.csv")
    save(grouped(clean, ["Employee Group", "Employee Subgroup", "Student Class"]),
         "source_type_values.csv")
    # Additional reporting tables use the standardised categories, but retain
    # the original source-labelled tables above for traceability.
    for group_cols, output_file in (
        (["Faculty (standardised)"], "annual_by_faculty_standardised.csv"),
        (["Month", "Faculty (standardised)"], "monthly_by_faculty_standardised.csv"),
        (["User type"], "annual_by_user_type.csv"),
        (["Month", "User type"], "monthly_by_user_type.csv"),
        (["Faculty (standardised)", "User type"], "annual_by_faculty_user_type.csv"),
        (["Month", "Faculty (standardised)", "User type"], "monthly_by_faculty_user_type.csv"),
    ):
        table = grouped(clean, group_cols).rename(columns={"Faculty (standardised)": "Faculty"})
        save(table, output_file)

    print("\nRECONCILIATION")
    print(f"  2026 rows from primary sheets: {len(all_rows):,}")
    print(f"  Cross-file / within-sheet duplicate attendance keys: {duplicates:,}")
    print(f"  Unique attendance records: {len(clean):,}")
    print(f"  Unique attendees: {clean['Person'].nunique():,}")
    print(f"  Unique event IDs: {clean['Event ID'].nunique():,}")
    print(f"  First / last course date: {clean['Course date'].min()} / {clean['Course date'].max()}")
    print(f"  Output: {OUT}")
    print("Student classes RP/TP mapped to PGR/PGT; other classifications retained or grouped explicitly.")
    unmapped = clean.loc[clean["User type"].str.contains("unmapped", case=False, na=False), "User type"].value_counts()
    if not unmapped.empty:
        print("  CHECK these unmapped types (records):")
        for label, count in unmapped.items():
            print(f"    {label}: {count:,}")
    print("  Standardised student and faculty counts are recalculated from attendee-level rows.")
    print("No individual names or identifiers are written to the aggregate reports.")


if __name__ == "__main__":
    main()