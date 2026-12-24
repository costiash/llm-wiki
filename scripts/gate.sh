#!/usr/bin/env bash
# The local gate. Every commit passes it: ruff, mypy, pytest, shellcheck and the leak check.
# Runs every step even after a failure, then exits 1 if any of them failed.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 2
# A git hook passes these on. The tests would then change this repo instead of their own.
while IFS= read -r name; do unset "$name"; done < <(git rev-parse --local-env-vars)

PYTHONS=(3.10 3.13)
failed=()

run() {
  local name=$1
  shift
  printf '\n== %s\n' "$name"
  "$@" || failed+=("$name")
}

# One environment per Python version, so switching between them does not rebuild anything.
with_python() {
  local version=$1
  shift
  UV_PROJECT_ENVIRONMENT=".venv-$version" uv run --locked --python "$version" "$@"
}

check_shell_scripts() {
  local file first scripts=()
  while IFS= read -r -d '' file; do
    [[ -f $file ]] || continue
    first=
    IFS= read -r first <"$file" 2>/dev/null
    if [[ $file == *.sh || $first =~ ^#!.*[/\ ](ba|da)?sh([[:space:]]|$) ]]; then
      scripts+=("$file")
    fi
  done < <(git ls-files -z --cached --others --exclude-standard)
  echo "${#scripts[@]} shell scripts"
  uvx --from shellcheck-py==0.12.0.1 shellcheck "${scripts[@]}"
}

run "ruff" with_python "${PYTHONS[0]}" ruff check .
for version in "${PYTHONS[@]}"; do
  run "mypy $version" with_python "$version" mypy --python-version "$version" .
  run "pytest $version" with_python "$version" pytest -q
done
run "shellcheck" check_shell_scripts
run "leak check" with_python "${PYTHONS[0]}" python scripts/leak_check.py

if ((${#failed[@]})); then
  printf '\nGATE: FAIL (%s)\n' "$(IFS=,; echo "${failed[*]}")"
  exit 1
fi
printf '\nGATE: PASS\n'
