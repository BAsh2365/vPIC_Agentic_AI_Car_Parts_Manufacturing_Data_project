#!/bin/sh
# Stop at the first error, so a failed step never leaves a half-built Dive that looks finished.
set -e
# Each Dive must be one file: imports + its own rules + the shared code.
cd "$(dirname "$0")" || exit 1
cat src/head.tsx src/finance.tsx src/kit.tsx src/quality.tsx > finance_quality/index.tsx
cat src/head.tsx src/vpic.tsx src/kit.tsx src/quality.tsx > vpic_quality/index.tsx
cat src/head.tsx src/silver.tsx src/kit.tsx > silver_quality/index.tsx
gold_sql=$(node src/gold_sql.mjs)   # runs first: if it fails, the old Dive stays
{ cat src/head.tsx src/gold.tsx; printf '%s\n\n' "$gold_sql"; cat src/kit.tsx; } > gold_layer/index.tsx
