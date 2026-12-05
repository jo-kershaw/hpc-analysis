# HPC Analysis

Python and shell scripts for analysing Slurm HPC usage, resource allocation, queueing, system availability, user activity and training.

Developed using the Aire and Calder HPC systems at the University of Leeds.

## Contents

- `scripts/annual_report/` — Annual and monthly HPC usage statistics, resource allocation, capacity analysis and visualisations.
- `scripts/teaching/` — Analysis of HPC and research software training attendance, including course, user type and faculty breakdowns.
- `scripts/scheduler_changes/` — Analysis of changes to Slurm scheduling configuration, including queue waiting times, job throughput, resource allocation and user access. Supports comparisons across configurable time periods.

See the README in each subdirectory for further details.

## Data and privacy

This repository contains analysis code.

Raw Slurm records, user-to-faculty mappings, training attendance records and administrative account exclusion lists are excluded.

Users must supply their own data and configure local paths.

## Reproducibility

The annual reporting scripts were developed using 2026 reporting data from Aire and Calder.

The scheduler analysis scripts support configurable observation periods and scheduling changes, allowing comparisons as additional data become available.

Reporting dates, partitions, hardware assumptions and Slurm configuration should be reviewed before reuse.

## Dependencies

Most Python scripts use the Python standard library. Additional packages include:

- `pandas` and `openpyxl` for training attendance analysis.
- `matplotlib` for visualisations.

Slurm extraction scripts require access to the relevant Slurm commands and accounting database.