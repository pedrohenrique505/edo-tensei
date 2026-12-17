#!/usr/bin/env bash
# Aplica os patches de patches/ps2recomp/ no clone external/PS2Recomp.
# Idempotente: pula patches já aplicados. São correções genéricas do runtime/IOP que
# não dá para fazer por game override. São mantidas por nós (não enviamos para o upstream).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
UP="${PS2RECOMP_DIR:-$ROOT/external/PS2Recomp}"
patches=("$ROOT"/patches/ps2recomp/*.patch)
receipt="$(git -C "$UP" rev-parse --path-format=absolute --git-path edo-tensei-patches)"
applied="$(git -C "$UP" rev-parse --path-format=absolute --git-path edo-tensei-applied)"
touch "$applied"
applied_line() { printf '%s %s\n' "$(basename "$1")" "$(sha256sum < "$1" | cut -c1-64)"; }
fingerprint() {
  {
    sha256sum "${patches[@]}" | cut -d ' ' -f 1
    git -C "$UP" rev-parse HEAD
    git -C "$UP" diff --no-ext-diff --binary HEAD
    git -C "$UP" ls-files --others --exclude-standard -z |
      while IFS= read -r -d '' path; do
        printf '%s\0' "$path"
        git -C "$UP" hash-object -- "$path"
      done
  } | sha256sum
}

if [[ -f "$receipt" && "$(cat "$receipt")" == "$(fingerprint)" ]]; then
  echo "Série de patches já aplicada."
  exit 0
fi

for p in "${patches[@]}"; do
  [ -e "$p" ] || continue
  if grep -qxF "$(applied_line "$p")" "$applied"; then
    echo "já aplicado (recibo): $(basename "$p")"
    continue
  fi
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
  applied_line "$p" >> "$applied"
done

fingerprint > "$receipt"
