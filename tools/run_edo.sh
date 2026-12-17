#!/usr/bin/env bash
# Executa o build nativo de Naruto Shippuden: Ultimate Ninja 5 (SLES_556.05).
# Por padrão ativa o backend Vulkan paraLLEl-GS (gpu-present) e usa game/disc.iso quando disponível.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEFAULT_ISO="$HOME/Downloads/Naruto Shippuden - Ultimate Ninja 5 (Europe) (En,Fr,De,Es,It)/Naruto Shippuden - Ultimate Ninja 5 (Europe) (En,Fr,De,Es,It).iso"

if [[ -f "$ROOT/game/disc.iso" ]]; then
    DEFAULT_ISO="$ROOT/game/disc.iso"
fi

export EDO_ISO="${EDO_ISO:-$DEFAULT_ISO}"
export EDO_GS_BACKEND="${EDO_GS_BACKEND:-gpu-present}"
export PS2X_VU1_FAST="${PS2X_VU1_FAST:-1}"

cd "$ROOT/game"
exec "$ROOT/build/edo-tensei" "$ROOT/game/SLES_556.05" "$@"
