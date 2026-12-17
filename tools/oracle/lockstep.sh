#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && cd .. && pwd)"
usage() {
    cat >&2 <<USAGE
Uso:
  $0 determinism [--frames N] [--pad FILE] [--timeout S] [-- compare-args...]
  $0 ab VAR=VALOR [--frames N] [--pad FILE] [--timeout S] [-- compare-args...]
USAGE
    exit 2
}

mode="${1:-}"; shift || usage
flag=""
if [[ "$mode" == ab ]]; then
    flag="${1:-}"; shift || usage
    [[ "$flag" == *=* ]] || usage
elif [[ "$mode" != determinism ]]; then
    usage
fi

frames=600
pad="$root/.cache/luta-livre/pad.txt"
timeout_s=180
compare_args=()
while (($#)); do
    case "$1" in
        --frames) frames="$2"; shift 2 ;;
        --pad) pad="$2"; shift 2 ;;
        --timeout) timeout_s="$2"; shift 2 ;;
        --) shift; compare_args=("$@"); break ;;
        *) usage ;;
    esac
done

replay=()
if [[ -s "$pad" ]]; then
    replay=(DRA2_PAD_REPLAY="$pad")
else
    echo "lockstep: sem captura de pad em $pad; comparando boot sem input" >&2
fi
watch="$(python3 "$root/tools/oracle/pcsx2_pine.py" --out /dev/null --print-watch)"
out="$root/.cache/lockstep/$mode"
mkdir -p "$out"

run() {
    local trace="$1"; shift
    env "$@" EDO_VERIFY=1 EDO_VERIFY_FRAMES="$frames" EDO_VERIFY_OUT="$trace" EDO_VERIFY_WATCH="$watch" \
        "${replay[@]}" DRA2_PAD_CLOCK=vsync EDO_GS_SYNC=1 \
        timeout "$timeout_s" "$root/tools/run_edo.sh" >"${trace%.jsonl}.log" 2>&1 || true
}

if [[ "$mode" == determinism ]]; then
    run "$out/a.jsonl"
    run "$out/b.jsonl"
else
    run "$out/off.jsonl"
    run "$out/on.jsonl" "$flag"
fi

traces=("$out"/*.jsonl)
exec python3 "$root/tools/oracle/compare_traces.py" "${traces[0]}" "${traces[1]}" --min-frames "$frames" "${compare_args[@]}"
