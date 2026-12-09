#!/usr/bin/env bash
# Download and verify the source geodata for the BigGeoData benchmark.
#
# Downloads the Utrecht and Netherlands Shapefile archives, checks their MD5
# against the recorded checksums, and extracts them next to this repository so
# the benchmark's read-only input paths (../utrecht, ../netherlands) resolve.
#
# Usage: scripts/download_data.sh [TARGET_DIR]   (default: repo parent)
set -euo pipefail

BASE_URL="https://data.crib.utwente.nl/bgp"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="${1:-$(dirname "$REPO_DIR")}"

# name  md5 (from results/source_checksums.csv)
declare -A MD5=(
  [utrecht.zip]="28b46399bc51f879f5b4a2d0b64db2e2"
  [netherlands.zip]="a540c4279e811a84fe9e2f0c8cc83cc2"
)

mkdir -p "$TARGET"
cd "$TARGET"

for zip in utrecht.zip netherlands.zip; do
  region="${zip%.zip}"
  if [ -f "$region/$region/point.shp" ]; then
    echo "[skip] $region already extracted at $TARGET/$region"
    continue
  fi
  echo "[download] $BASE_URL/$zip"
  curl -fL --retry 3 -o "$zip" "$BASE_URL/$zip"

  echo "[verify] $zip"
  got="$(md5sum "$zip" | cut -d' ' -f1)"
  want="${MD5[$zip]}"
  if [ "$got" != "$want" ]; then
    echo "ERROR: MD5 mismatch for $zip: got $got, expected $want" >&2
    exit 1
  fi
  echo "    MD5 OK ($got)"

  echo "[extract] $zip -> $TARGET/"
  unzip -o -q "$zip"
  rm -f "$zip"
done

echo "Done. Data under: $TARGET/{utrecht,netherlands}"
