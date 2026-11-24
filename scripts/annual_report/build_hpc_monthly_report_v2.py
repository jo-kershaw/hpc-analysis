#!/usr/bin/env python3
"""Aire/Calder monthly HPC reporting from existing 2026 exports.

CPU-only core-hours exclude CPU allocations made to GPU jobs/partitions.

Faculty/user-type tables include both allocated hours and percentage of
theoretical operational system capacity; Calder percentages exclude prelaunch.

HPC_DATA_DIR: folder containing *_jobs.txt, *_cpu_hours.txt, *_gpu_hours.txt.
HPC_AIRE_HISTORICAL: historical compressed Aire accounting CSV.
HPC_FACULTY_CSV: user metadata CSV with u_ad_sam_account and u_faculty.
HPC_USER_TYPES_CSV: optional private username/user_type mapping (not inferred).
HPC_EXCLUSIONS_FILE: optional private list of service-account usernames.
"""
from __future__ import annotations

import csv
import gzip
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

DATA = Path(os.environ.get('HPC_DATA_DIR', '~/hpc-meeting-nov2026')).expanduser()
HIST = Path(os.environ.get('HPC_AIRE_HISTORICAL', str(DATA / 'df_all_2025_2026.csv.gz'))).expanduser()
META = Path(os.environ.get('HPC_FACULTY_CSV', str(DATA / 'users_dep_fac_2026.csv'))).expanduser()
TYPES = Path(os.environ.get('HPC_USER_TYPES_CSV', str(DATA / 'user_types.csv'))).expanduser()
EXCLUSIONS = Path(os.environ.get('HPC_EXCLUSIONS_FILE', str(DATA / 'provisional_exclusions.txt'))).expanduser()
OUT = DATA / 'annual_breakdown'
START = datetime(2026, 1, 1)
YEAR_END = datetime(2027, 1, 1)
# Input-file coverage: 2026-11-04 means data only through 3 November.
# For the full 2026 calendar year, refresh all extracts and set 2027-01-01.
END = datetime.fromisoformat(os.environ.get('HPC_DATA_END_EXCLUSIVE', '2026-11-04'))
if not START < END <= YEAR_END:
    raise SystemExit('HPC_DATA_END_EXCLUSIVE must be after 2026-01-01 and no later than 2027-01-01')
AIRE_NEW = datetime(2026, 10, 1)
# Data-source boundary for resource hours only. Submissions are deduplicated across sources.
CALDER_LAUNCH = datetime(2026, 10, 12)
# CPU-only partition cores (confirmed in the earlier capacity analysis).
CORES = {'Aire': 9072, 'Calder': 12544}
GPUS = {'Aire': 84, 'Calder': 56}

OLD_FACULTIES = [
    'Engineering and Physical Sciences', 'Environment', 'Medicine and Health',
    'Biological Sciences', 'Arts, Humanities and Cultures', 'Business',
    'Social Sciences'
]

def norm(value):
    return re.sub(r'[^a-z0-9]', '', str(value or '').casefold())

FACULTY_MAP = {
    'facultyengineeringphysicalsciences': 'Engineering and Physical Sciences',
    'engineeringandphysicalsciences': 'Engineering and Physical Sciences',
    'facultyofenvironment': 'Environment', 'environment': 'Environment',
    'facultyofmedicinehealth': 'Medicine and Health',
    'medicineandhealth': 'Medicine and Health',
    'facultyofbiologicalsciences': 'Biological Sciences',
    'biologicalsciences': 'Biological Sciences',
    'facultyofartshumanitiesandcultures': 'Arts, Humanities and Cultures',
    'artshumanitiesandcultures': 'Arts, Humanities and Cultures',
    'facultyofbusiness': 'Business', 'business': 'Business',
    'leedsuniversitybusinessschool': 'Business',
    'facultyofeducationsocsciandlaw': 'Social Sciences',
    'facultyofeducationsocscienceslaw': 'Social Sciences',
    'facultyofeducationsocialscienceslaw': 'Social Sciences',
    'facultyofsocialsciences': 'Social Sciences',
    'socialsciences': 'Social Sciences',
    # Preserve merged faculties instead of inventing predecessor assignments.
    'environmentandsocialsciences': 'Environment and Social Sciences (merged)',
    'facultyofenvironmentandsocialsciences': 'Environment and Social Sciences (merged)',
    'healthandlifesciences': 'Health and Life Sciences (merged)',
    'facultyofhealthandlifesciences': 'Health and Life Sciences (merged)',
}

def faculty(value):
    return FACULTY_MAP.get(norm(value), 'Unclassified / other')

def date(value):
    try:
        return datetime.fromisoformat(str(value).strip())
    except (ValueError, TypeError):
        return None

def make_reader(path):
    opener = gzip.open if path.suffix == '.gz' else open
    delimiter = ',' if path.suffix == '.gz' else '|'
    with opener(path, 'rt', encoding='utf-8-sig', newline='') as handle:
        yield from csv.DictReader(handle, delimiter=delimiter)

def valid_job(row):
    jobid = str(row.get('JobID') or '').strip()
    return bool(jobid and '.' not in jobid and str(row.get('IsStep') or '').strip().lower() not in ('1', 'true'))

def gpu_count(tres):
    found = {}
    for part in str(tres or '').split(','):
        key, eq, val = part.partition('=')
        if eq:
            try:
                found[key.strip()] = int(float(val))
            except ValueError:
                pass
    if 'gres/gpu' in found:
        return found['gres/gpu']
    return sum(v for k, v in found.items() if k.startswith('gres/gpu:'))

def load_metadata():
    if not META.exists():
        raise SystemExit(f'Missing faculty metadata: {META}')
    result = {}
    titles = Counter()
    with META.open(encoding='utf-8-sig', newline='') as handle:
        reader = csv.DictReader(handle)
        if not {'u_ad_sam_account', 'u_faculty'} <= set(reader.fieldnames or []):
            raise SystemExit(f'Expected columns u_ad_sam_account and u_faculty in {META}')
        for row in reader:
            user = (row.get('u_ad_sam_account') or '').strip().lower()
            if not user:
                continue
            rawtitle = (row.get('title') or '').strip()
            result[user] = (faculty(row.get('u_faculty')), rawtitle)
            titles[rawtitle or '(blank)'] += 1
    return result, titles

def load_types():
    if not TYPES.exists():
        print('User type lookup absent. User types will be Unclassified.', file=sys.stderr)
        return {}
    result = {}
    with TYPES.open(encoding='utf-8-sig', newline='') as handle:
        reader = csv.DictReader(handle)
        names = set(reader.fieldnames or [])
        username_col = next((c for c in ['username', 'User', 'u_ad_sam_account'] if c in names), None)
        type_col = next((c for c in ['user_type', 'UserType', 'User Type'] if c in names), None)
        if not username_col or not type_col:
            raise SystemExit(f'{TYPES} must contain username and user_type columns')
        for row in reader:
            user = str(row.get(username_col) or '').strip().lower()
            usertype = str(row.get(type_col) or '').strip()
            if user and usertype:
                result[user] = usertype
    return result

class Totals:
    __slots__ = ('jobs','cpu','gpu','cpu_only_op','gpu_op','users_raw','users_adj')
    def __init__(self):
        self.jobs = 0
        self.cpu = 0.0
        self.gpu = 0.0
        self.cpu_only_op = 0.0
        self.gpu_op = 0.0
        self.users_raw = set()
        self.users_adj = set()

# Keyed by period ('month'/'year'), system, month/year, faculty, type.
rows = defaultdict(Totals)
metadata, title_counts = load_metadata()
types = load_types()
excluded = set()
if EXCLUSIONS.exists():
    excluded = {line.strip().lower() for line in EXCLUSIONS.read_text().splitlines() if line.strip() and not line.lstrip().startswith('#')}
else:
    print('Exclusion list absent: user totals will be raw counts.', file=sys.stderr)

missing_resource_lookup = Counter()

def categories(user):
    fac, _ = metadata.get(user, ('Unclassified / other', ''))
    return fac, types.get(user, 'Unclassified')

def rollup(system, moment, user, metric, value, operational_value=0.0):
    if not START <= moment < END:
        return
    fac, typ = categories(user)
    for period, label in [('month', moment.strftime('%Y-%m')), ('year', moment.strftime('%Y'))]:
        t = rows[(period, system, label, fac, typ)]
        if metric == 'jobs':
            t.jobs += 1
            if user and user != 'unknown':
                t.users_raw.add(user)
                if user not in excluded:
                    t.users_adj.add(user)
        elif metric == 'cpu':
            t.cpu += value
            t.cpu_only_op += operational_value
        elif metric == 'gpu':
            t.gpu += value
            t.gpu_op += operational_value

def overlap_months(start, finish):
    cursor = max(start, START)
    finish = min(finish, END)
    while cursor < finish:
        boundary = (cursor.replace(day=1, hour=0, minute=0, second=0, microsecond=0) + timedelta(days=32)).replace(day=1)
        next_cursor = min(boundary, finish)
        yield cursor, next_cursor, (next_cursor - cursor).total_seconds() / 3600
        cursor = next_cursor

def resource(system, row, user, metric, window_start, window_end):
    if not valid_job(row):
        return
    start = date(row.get('Start'))
    finish = date(row.get('End'))
    if start is None:
        return
    if finish is None:
        try:
            finish = start + timedelta(seconds=float(row.get('ElapsedRaw') or 0))
        except ValueError:
            return
    start, finish = max(start, window_start), min(finish, window_end)
    if finish <= start:
        return
    if metric == 'cpu':
        try:
            allocated = float(row.get('AllocCPUS') or 0)
        except ValueError:
            return
    else:
        allocated = gpu_count(row.get('AllocTRES'))
    if allocated <= 0:
        return
    # Report CPU core-hours only from CPU-only partitions.
    is_gpu_job = ('gpu' in str(row.get('Partition') or '').lower()
                  or gpu_count(row.get('AllocTRES')) > 0)
    if metric == 'cpu' and is_gpu_job:
        return
    operational_start = START if system == 'Aire' else CALDER_LAUNCH
    for month_start, month_end, duration in overlap_months(start, finish):
        op_hours = max(0, (month_end - max(month_start, operational_start)).total_seconds() / 3600)
        operational = allocated * op_hours
        rollup(system, month_start, user, metric, allocated * duration, operational)

def submissions(system, filename, lookup=None, start_at=START, seen=None):
    path = DATA / filename
    if not path.exists():
        raise SystemExit(f'Missing submissions file: {path}')
    num = 0
    for row in make_reader(path):
        if not valid_job(row):
            continue
        jobid = row['JobID'].strip()
        submitted = date(row.get('Submit'))
        user = str(row.get('User') or '').strip().lower()
        # A job can have been submitted before the resource-extract boundary
        # and still consume CPU/GPU hours after it. Keep its username for
        # resource attribution even if this submission is skipped as a duplicate
        # or its Submit timestamp falls outside the reporting window.
        if lookup is not None and user:
            lookup[jobid] = user
        if submitted is None or not start_at <= submitted < END:
            continue
        if seen is not None:
            if jobid in seen:
                continue
            seen.add(jobid)
        rollup(system, submitted, user, 'jobs', 1)
        num += 1
    print(f'{system} submissions {filename}: {num:,}', flush=True)

def recent_resource(system, filename, metric, lookup):
    path = DATA / filename
    if not path.exists():
        raise SystemExit(f'Missing resource file: {path}')
    total = 0
    missing = 0
    seen_ids = set()  # A job may appear in multiple extraction chunks.
    for row in make_reader(path):
        if not valid_job(row):
            continue
        jobid = row['JobID'].strip()
        if jobid in seen_ids:
            continue
        seen_ids.add(jobid)
        if jobid not in lookup:
            missing += 1
        user = lookup.get(jobid, '')
        resource(system, row, user, metric, AIRE_NEW if system == 'Aire' else START, END)
        total += 1
    missing_resource_lookup[(system, metric)] = missing
    print(f'{system} resource {filename}: {total:,} records; {missing:,} job IDs with no submitter lookup', flush=True)

if not HIST.exists():
    raise SystemExit(f'Historical Aire CSV not found: {HIST}')

# The recent Aire export contains some pre-October submissions. They must
# remain available for job counts and as username lookups, but an ID that is
# already represented in the historical CSV must not be counted twice.
print('Identifying recent Aire submissions before October...', flush=True)
recent_pre_oct_ids = set()
for row in make_reader(DATA / 'aire_jobs.txt'):
    if not valid_job(row):
        continue
    submitted = date(row.get('Submit'))
    if submitted is not None and START <= submitted < AIRE_NEW:
        recent_pre_oct_ids.add(row['JobID'].strip())

print('Reading historical Aire submissions and CPU/GPU allocations...', flush=True)
count = 0
historic_jobs = 0
historic_recent_overlap = set()
for row in make_reader(HIST):
    if not valid_job(row):
        continue
    user = str(row.get('User') or '').strip().lower()
    submitted = date(row.get('Submit'))
    if submitted is not None and START <= submitted < AIRE_NEW:
        rollup('Aire', submitted, user, 'jobs', 1)
        historic_jobs += 1
        if row['JobID'].strip() in recent_pre_oct_ids:
            historic_recent_overlap.add(row['JobID'].strip())
    resource('Aire', row, user, 'cpu', START, AIRE_NEW)
    resource('Aire', row, user, 'gpu', START, AIRE_NEW)
    count += 1
print(f'Historical Aire records read: {count:,}; submissions: {historic_jobs:,}', flush=True)
print(f'Aire recent pre-October IDs: {len(recent_pre_oct_ids):,}; '
      f'already in historical data: {len(historic_recent_overlap):,}; '
      f'additional: {len(recent_pre_oct_ids - historic_recent_overlap):,}', flush=True)
del recent_pre_oct_ids

print('Reading jobs and constructing recent job/username lookups...', flush=True)
aire_lookup = {}
calder_lookup = {}
aire_seen = set(historic_recent_overlap)
submissions('Aire', 'aire_jobs.txt', aire_lookup, START, aire_seen)
del aire_seen, historic_recent_overlap
calder_seen = set()
submissions('Calder', 'calder_pre_oct.txt', calder_lookup, START, calder_seen)
submissions('Calder', 'calder_jobs.txt', calder_lookup, START, calder_seen)
del calder_seen

print('Reading recent resource extracts...', flush=True)
recent_resource('Aire', 'aire_cpu_hours.txt', 'cpu', aire_lookup)
recent_resource('Aire', 'aire_gpu_hours.txt', 'gpu', aire_lookup)
del aire_lookup
recent_resource('Calder', 'calder_cpu_hours.txt', 'cpu', calder_lookup)
recent_resource('Calder', 'calder_gpu_hours.txt', 'gpu', calder_lookup)
del calder_lookup

OUT.mkdir(parents=True, exist_ok=True)

def joined_totals(group):
    out = Totals()
    for value in group:
        out.jobs += value.jobs
        out.cpu += value.cpu
        out.gpu += value.gpu
        out.cpu_only_op += value.cpu_only_op
        out.gpu_op += value.gpu_op
        out.users_raw.update(value.users_raw)
        out.users_adj.update(value.users_adj)
    return out

def write_csv(filename, records):
    path = OUT / filename
    with path.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.writer(handle)
        writer.writerows(records)
    print(f'Saved {path}', flush=True)

common_head = ['System', 'Period', 'Jobs submitted', 'CPU-only core-hours', 'GPU device-hours', 'Unique active users (raw)', 'Unique active users (adjusted)']

def fields(system, label, v):
    return [system, label, v.jobs, round(v.cpu, 1), round(v.gpu, 1), len(v.users_raw), len(v.users_adj)]

def capacity_window_hours(system, level, label):
    """Hours in the defined operational reporting window for this system."""
    if level == 'month':
        period_start = datetime.strptime(label + '-01', '%Y-%m-%d')
        period_end = (period_start + timedelta(days=32)).replace(day=1)
    else:
        period_start = datetime(int(label), 1, 1)
        period_end = datetime(int(label) + 1, 1, 1)
    operational_start = START if system == 'Aire' else CALDER_LAUNCH
    return max(0.0, (min(END, period_end) - max(operational_start, period_start)).total_seconds() / 3600)


def capacity_percent(operational_hours, system, hours, devices):
    """Fraction of the system's maximum possible allocation (not actual usage share)."""
    return round(100 * operational_hours / (devices[system] * hours), 2) if hours else ''


def generate_grouped(level, columns, grouping, include_capacity=False):
    groups = defaultdict(list)
    for (period, system, label, fac, typ), v in rows.items():
        if period != level:
            continue
        groups[(system, label, *grouping(fac, typ))].append(v)
    capacity_columns = (['CPU-only core-hours (operational)',
                         'GPU device-hours (operational)',
                         'CPU-only capacity share (%)',
                         'GPU capacity share (%)'] if include_capacity else [])
    records = [common_head[:2] + columns + common_head[2:] + capacity_columns]
    for key, values in sorted(groups.items()):
        s, label, *group_cols = key
        v = joined_totals(values)
        record = [s, label] + group_cols + fields(s, label, v)[2:]
        if include_capacity:
            # Total allocated hours include pre-launch Calder activity, but
            # capacity percentages have a matching operational numerator AND denominator.
            hours = capacity_window_hours(s, level, label)
            record += [round(v.cpu_only_op, 1), round(v.gpu_op, 1),
                       capacity_percent(v.cpu_only_op, s, hours, CORES),
                       capacity_percent(v.gpu_op, s, hours, GPUS)]
        records.append(record)
    return records

for level in ['month', 'year']:
    system_data = generate_grouped(level, [], lambda fac, typ: ())
    faculty_data = generate_grouped(level, ['Faculty'], lambda fac, typ: (fac,), include_capacity=True)
    type_data = generate_grouped(level, ['User type'], lambda fac, typ: (typ,), include_capacity=True)
    both_data = generate_grouped(level, ['Faculty', 'User type'], lambda fac, typ: (fac, typ), include_capacity=True)
    write_csv(f'hpc_{level}ly_system.csv', system_data)
    write_csv(f'hpc_{level}ly_faculty.csv', faculty_data)
    write_csv(f'hpc_{level}ly_user_type.csv', type_data)
    write_csv(f'hpc_{level}ly_faculty_user_type.csv', both_data)

    # Combined totals are safe for counts and resource-hours. people using
    # both systems count once.
    def combined_output(extra_columns, classify):
        groups = defaultdict(list)
        for (p, _s, label, fac, typ), value in rows.items():
            if p == level:
                groups[(label, *classify(fac, typ))].append(value)
        out = [common_head[:2] + extra_columns + common_head[2:]]
        for key, values in sorted(groups.items()):
            label, *categories = key
            v = joined_totals(values)
            out.append(['Combined', label] + categories +
                       [v.jobs, round(v.cpu, 1), round(v.gpu, 1),
                        len(v.users_raw), len(v.users_adj)])
        return out

    write_csv(f'hpc_{level}ly_combined_system.csv',
              combined_output([], lambda fac, typ: ()))
    write_csv(f'hpc_{level}ly_combined_faculty.csv',
              combined_output(['Faculty'], lambda fac, typ: (fac,)))
    write_csv(f'hpc_{level}ly_combined_user_type.csv',
              combined_output(['User type'], lambda fac, typ: (typ,)))
    write_csv(f'hpc_{level}ly_combined_faculty_user_type.csv',
              combined_output(['Faculty', 'User type'], lambda fac, typ: (fac, typ)))

    # Capacity allocation is system-wide, with a denominator
    # matched to each month's operational window. Annual rates are weighted
    # by capacity-hours.
    cap_rows = [['System','Period','CPU-only mean allocated (%)', 'GPU mean allocated (%)',
                 'CPU-only allocated core-hours (operational)',
                 'GPU allocated device-hours (operational)', 'Capacity-window hours']]
    for r in system_data[1:]:
        system, label = r[:2]
        values = [v for (p, s, l, _f, _t), v in rows.items() if p == level and s == system and l == label]
        v = joined_totals(values)
        hours = capacity_window_hours(system, level, label)
        cpu_pct = capacity_percent(v.cpu_only_op, system, hours, CORES)
        gpu_pct = capacity_percent(v.gpu_op, system, hours, GPUS)
        cap_rows.append([system, label, cpu_pct, gpu_pct, round(v.cpu_only_op, 1), round(v.gpu_op, 1), hours])
    write_csv(f'hpc_{level}ly_capacity_allocated.csv', cap_rows)

write_csv('metadata_title_diagnostic.csv',
          [['Metadata title (not necessarily user type)', 'Number of metadata rows']]
          + [[name, n] for name, n in title_counts.most_common()])

# Make missing or incomplete months explicit (never equate missing with zero use).
coverage = [['Month', 'Data status', 'Through (exclusive)']]
for month in range(1, 13):
    first = datetime(2026, month, 1)
    after = datetime(2027, 1, 1) if month == 12 else datetime(2026, month + 1, 1)
    status = 'complete' if END >= after else ('partial' if END > first else 'not yet covered')
    coverage.append([first.strftime('%Y-%m'), status, END.strftime('%Y-%m-%d')])
write_csv('hpc_2026_month_coverage.csv', coverage)
print(f'\nRECONCILIATION: 2026-01-01 to {END.date()} (exclusive)')
for r in generate_grouped('year', [], lambda fac, typ: ())[1:]:
    print(f'{r[0]:<7} jobs={r[2]:>10,}  CPU-only-h={r[3]:>14,.1f}  '
          f'GPU-h={r[4]:>11,.1f}  users raw={r[5]:>5,} adjusted={r[6]:>5,}')
print('\nReview differences from prior figures, and inspect metadata_title_diagnostic.csv.')
print(f'User-type lookup: {len(types):,} metadata accounts loaded; others Unclassified.')
print('Calendar year 2026. Check hpc_2026_month_coverage.csv for partial/uncovered months.')
print('Calder prelaunch jobs contribute to job/resource totals; capacity uses post-launch only.')