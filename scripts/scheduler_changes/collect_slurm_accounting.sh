
#!/usr/bin/env bash
set -euo pipefail
umask 077

# Usage: ./collect_slurm_accounting.sh START END_EXCLUSIVE OUTPUT
START="${1:?Start date required}"
END="${2:?Exclusive end date required}"
OUTPUT="${3:?Output path required}"

FIELDS="JobID,User,Partition,State,Submit,Eligible,Start,End,AllocCPUS,AllocTRES,Flags"

{
    echo "${FIELDS//,/|}"
    SLURM_TIME_FORMAT=standard sacct \
        -a -X --parsable2 --noheader \
        -S "$START" -E "$END" \
        --format="$FIELDS"
} > "$OUTPUT"

chmod 600 "$OUTPUT"
echo "Saved $(wc -l < "$OUTPUT") lines to $OUTPUT"
