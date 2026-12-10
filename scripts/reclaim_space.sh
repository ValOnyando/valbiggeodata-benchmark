#!/usr/bin/env bash
# WSL-side space reclamation for the BigGeoData benchmark.
#
# Deletes only regenerable junk (DuckDB spill + op outputs), then TRIMs the
# filesystem so a Windows-side vhdx compact can actually return the freed blocks
# to C:. Safe to run any time NO benchmark is running.
#
# After this, run the Windows-side script (scripts/reclaim_space_windows.ps1)
# from an *admin PowerShell* to compact the vhdx and reclaim C:.
#
# Usage: scripts/reclaim_space.sh [--geobench] [--logs]
#   --geobench  also delete results/geobench/*.json (raw per-run provenance; large)
#   --logs      also delete logs/*.log
set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

DEL_GEOBENCH=0; DEL_LOGS=0
for a in "$@"; do
  case "$a" in
    --geobench) DEL_GEOBENCH=1 ;;
    --logs) DEL_LOGS=1 ;;
    *) echo "unknown arg: $a"; exit 2 ;;
  esac
done

echo "=== disk before ==="
df -h / | awk 'NR==1||NR==2'
df -h /mnt/c 2>/dev/null | awk 'NR==2{print "C: free "$4" / "$2}'

# refuse to run if a benchmark is live (would delete its working spill)
if tmux ls 2>/dev/null | grep -qE 'nlduck|expb|nlconv|nlreads'; then
  echo "A benchmark tmux session is running - stop it first. Aborting."; exit 1
fi

echo "--- removing DuckDB spill + regenerable op outputs ---"
rm -rf outputs/duckdb_tmp outputs/exp_b 2>/dev/null || true

if [ "$DEL_GEOBENCH" = 1 ]; then
  echo "--- removing raw GeoBench per-run JSON (results/geobench) ---"
  find results/geobench -type f -name '*.json' -delete 2>/dev/null || true
fi
if [ "$DEL_LOGS" = 1 ]; then
  echo "--- removing logs ---"
  rm -f logs/*.log 2>/dev/null || true
fi

# TRIM: mark freed blocks so the vhdx can be shrunk by the Windows compact.
echo "--- fstrim (needs sudo; marks freed blocks) ---"
if sudo -n true 2>/dev/null; then
  sudo fstrim -v /
else
  sudo fstrim -v / || echo "  (fstrim needs sudo password or is unsupported - skipped)"
fi

echo "=== disk after (WSL internal) ==="
df -h / | awk 'NR==2{print "/ used "$3" free "$4}'
echo
echo "NEXT: run scripts/reclaim_space_windows.ps1 in an ADMIN PowerShell to"
echo "compact the vhdx and return the freed space to C:."
