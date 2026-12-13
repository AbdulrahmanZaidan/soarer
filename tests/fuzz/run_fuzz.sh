#!/bin/sh
# Runs every fuzzer. Default: a quick pass (about a minute). `--long` runs much more.
#   tests/fuzz/run_fuzz.sh [--long] [--seed N]
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
SCALE=1
SEED=1
while [ $# -gt 0 ]; do
  case "$1" in
    --long) SCALE=10 ;;
    --seed) SEED="$2"; shift ;;
  esac
  shift
done
status=0
python3 "$HERE/fuzz_frontend.py" --cases $((1500 * SCALE)) --seed "$SEED" --ir 4 || status=1
python3 "$HERE/fuzz_arith.py" --programs $((8 * SCALE)) --exprs 50 --seed "$SEED" || status=1
python3 "$HERE/fuzz_strings.py" --programs $((4 * SCALE)) --ops 100 --seed "$SEED" || status=1
python3 "$HERE/fuzz_json.py" --docs $((300 * SCALE)) --seed "$SEED" || status=1
python3 "$HERE/fuzz_selfhost_lexer.py" $((300 * SCALE)) "$SEED" || status=1
python3 "$HERE/fuzz_selfhost_parser.py" $((300 * SCALE)) "$SEED" || status=1
python3 "$HERE/fuzz_selfhost_checker.py" $((300 * SCALE)) "$SEED" || status=1
python3 "$HERE/fuzz_selfhost_codegen.py" $((150 * SCALE)) "$SEED" || status=1
python3 "$HERE/fuzz_native_driver.py" $((150 * SCALE)) "$SEED" || status=1
python3 "$HERE/stress.py" --scale "$SCALE" || status=1
exit $status
