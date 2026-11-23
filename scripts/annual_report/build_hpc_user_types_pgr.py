#!/usr/bin/env python3
"""Build a private HPC user-type lookup from existing ServiceNow metadata.

Inputs (optional environment variables):
    HPC_FACULTY_CSV: source metadata (u_ad_sam_account, u_status, title)
    HPC_USER_TYPES_CSV: private output filename, used by build_hpc_monthly_report.py

The ServiceNow `P/G` status has been confirmed locally to mean PGR.
Only aggregate counts are printed; usernames stay in the local CSV.
"""

import csv
import os
from collections import Counter
from pathlib import Path

source = Path(os.environ.get(
    "HPC_FACULTY_CSV",
    "~/code/hpc-analysis-notebook/data/users_dep_fac_2026.csv",
)).expanduser()
output = Path(os.environ.get(
    "HPC_USER_TYPES_CSV",
    "~/hpc-meeting-nov2026/user_types.csv",
)).expanduser()


def classify(status, title):
    status = status.strip().casefold()
    title = title.strip().casefold()

    if status.startswith("u/g"):
        return "UG"
    if status == "masters student":
        return "PGT"
    if status == "p/g":
        return "PGR"
    if status == "staff":
        if "professor" in title:
            return "Professor / Associate Professor"
        if "research software engineer" in title or "software development scientist" in title:
            return "Research software / technical staff"
        if any(s in title for s in ("research fellow", "research assistant", "researcher", "research data scientist")):
            return "Research staff"
        if "lecturer" in title or "teaching fellow" in title:
            return "Teaching / academic staff"
        return "Other staff"
    if status == "it vendor":
        return "External / vendor"
    return "Unclassified"

if not source.is_file():
    raise SystemExit(f"Metadata file not found: {source}")

mapping = {}
conflicted = set()
rows_read = 0
with source.open(newline="", encoding="utf-8-sig") as handle:
    reader = csv.DictReader(handle)
    mandatory = {"u_ad_sam_account", "u_status", "title"}
    if not mandatory <= set(reader.fieldnames or []):
        raise SystemExit(f"Missing expected columns: {sorted(mandatory - set(reader.fieldnames or []))}")
    for row in reader:
        username = (row.get("u_ad_sam_account") or "").strip().lower()
        if not username:
            continue
        rows_read += 1
        category = classify(row.get("u_status") or "", row.get("title") or "")
        if username in mapping and mapping[username] != category:
            conflicted.add(username)
        else:
            mapping[username] = category

for username in conflicted:
    mapping[username] = "Unclassified (conflicting metadata)"

output.parent.mkdir(parents=True, exist_ok=True)
# Private file containing usernames: create with owner-only permissions.
fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w", newline="", encoding="utf-8") as handle:
    writer = csv.writer(handle)
    writer.writerow(["username", "user_type"])
    writer.writerows(sorted(mapping.items()))
os.chmod(output, 0o600)

print(f"Metadata rows: {rows_read:,}")
print(f"Distinct accounts classified: {len(mapping):,}")
print(f"Accounts with conflicting metadata: {len(conflicted):,}")
print(f"Private lookup written to: {output}")
print("\nPreliminary classifications (metadata accounts, not necessarily active HPC users):")
for category, count in Counter(mapping.values()).most_common():
    print(f"  {category:<40} {count:>5,}")
print("\nServiceNow 'P/G' is classified as PGR")
