#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
OUT="$ROOT/dist/tux-dlm-connector-0.1.12.xpi"
mkdir -p "$ROOT/dist"
cd "$ROOT/extension/firefox"
zip -qr "$OUT" .
printf 'Created %s\n' "$OUT"
