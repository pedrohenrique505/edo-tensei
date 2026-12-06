#!/usr/bin/env bash
# Aplica os patches de patches/ps2recomp/ no clone external/PS2Recomp.
# Idempotente: pula patches já aplicados. São correções genéricas do runtime/IOP que
# não dá para fazer por game override. São mantidas por nós (não enviamos para o upstream).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
UP="${PS2RECOMP_DIR:-$ROOT/external/PS2Recomp}"
for p in "$ROOT"/patches/ps2recomp/*.patch; do
  [ -e "$p" ] || continue
  # Um patch posterior pode modificar um arquivo criado por um patch anterior:
  # nesse caso nem o reverse -C0 reconhece o conteúdo original inteiro.
  # Commits do nosso branch local mantêm a identidade do format-patch.
  read -r patch_marker patch_commit patch_rest < "$p"
  if [[ "$patch_marker" == From && "$patch_commit" =~ ^[0-9a-f]{40}$ ]] &&
      git -C "$UP" merge-base --is-ancestor "$patch_commit" HEAD 2>/dev/null; then
    echo "já aplicado (commit): $(basename "$p")"
    continue
  fi
  if git -C "$UP" apply --reverse --check "$p" 2>/dev/null; then
    echo "já aplicado: $(basename "$p")"
  elif git -C "$UP" apply --check "$p" 2>/dev/null; then
    git -C "$UP" apply "$p"
    echo "aplicado:    $(basename "$p")"
  elif git -C "$UP" apply --reverse --check -C0 "$p" 2>/dev/null; then
    echo "já aplicado (contexto alterado): $(basename "$p")"
  else
    git -C "$UP" apply --check "$p"
  fi
done
