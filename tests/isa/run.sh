#!/usr/bin/env bash
set -euo pipefail

cases=2000
seed=1
encodings_per_op=24
ops=""
keep_going=""
noncanonical=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --cases) cases="$2"; shift 2 ;;
        --seed) seed="$2"; shift 2 ;;
        --encodings-per-op) encodings_per_op="$2"; shift 2 ;;
        --ops) ops="$2"; shift 2 ;;
        --allow-noncanonical-words) noncanonical="--allow-noncanonical-words"; shift ;;
        --keep-going) keep_going="--keep-going"; shift ;;
        *) echo "uso: tests/isa/run.sh [--cases N] [--seed S] [--encodings-per-op E] [--ops ADDU,SLL,...] [--keep-going] [--allow-noncanonical-words]" >&2; exit 2 ;;
    esac
done

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
isa_dir="$repo_root/tests/isa"
build_dir="$repo_root/build/isa-fuzz"
run_dir="$build_dir/run"
venv_dir="$repo_root/.cache/isa-venv"
runtime_include="$repo_root/external/PS2Recomp/ps2xRuntime/include"

if [[ ! -x "$venv_dir/bin/python" ]]; then
    python3 -m venv "$venv_dir"
fi
if ! "$venv_dir/bin/python" -c "import unicorn" 2>/dev/null; then
    "$venv_dir/bin/python" -m pip install --quiet unicorn
fi
python="$venv_dir/bin/python"

cmake -S "$isa_dir" -B "$build_dir" -DCMAKE_BUILD_TYPE=Release >/dev/null
cmake --build "$build_dir" --target isa_codegen -j"${EDO_JOBS:-2}" >/dev/null

mkdir -p "$run_dir"
"$python" "$isa_dir/isa_fuzz.py" generate --dir "$run_dir" --cases "$cases" --seed "$seed" \
    --encodings-per-op "$encodings_per_op" --ops "$ops" $noncanonical
"$build_dir/isa_codegen" "$run_dir/encodings.txt" "$run_dir/encodings.inc"

g++ -std=c++20 -march=x86-64-v3 -O2 -fno-strict-aliasing -ffp-contract=off \
    -I"$run_dir" -I"$runtime_include" -I"$runtime_include/../src/lib" -I"$runtime_include/../../ps2xIOP/include" \
    "$isa_dir/harness.cpp" -o "$run_dir/harness"

"$run_dir/harness" "$run_dir/cases.txt" "$run_dir/result.txt"
"$python" "$isa_dir/isa_fuzz.py" verify --dir "$run_dir" $keep_going

mmi_dir="$build_dir/mmi-hw"
mkdir -p "$mmi_dir"
"$python" "$isa_dir/mmi_hw.py" generate --dir "$mmi_dir"
"$build_dir/isa_codegen" "$mmi_dir/encodings.txt" "$mmi_dir/encodings.inc"
g++ -std=c++20 -march=x86-64-v3 -O2 -fno-strict-aliasing -ffp-contract=off \
    -I"$mmi_dir" -I"$runtime_include" -I"$runtime_include/../src/lib" -I"$runtime_include/../../ps2xIOP/include" \
    "$isa_dir/mmi_hw_harness.cpp" -o "$mmi_dir/harness"
"$mmi_dir/harness" "$mmi_dir/cases.txt" "$mmi_dir/result.txt"
"$python" "$isa_dir/mmi_hw.py" verify --dir "$mmi_dir"
