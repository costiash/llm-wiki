#!/usr/bin/env bash
# The local gate. Every commit passes it: ruff, mypy, pytest, shellcheck and the leak check.
# Runs every step even after a failure, then exits 1 if any of them failed.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 2
# A git hook passes these on. The tests would then change this repo instead of their own.
while IFS= read -r name; do unset "$name"; done < <(git rev-parse --local-env-vars)

PYTHONS=(3.10 3.13)
failed=()
names=()
pids=()
logs=$(mktemp -d) || exit 2
trap 'rm -rf "$logs"' EXIT

# Steps run side by side, each into its own log.
start() {
  names+=("$1")
  shift
  "$@" >"$logs/${#pids[@]}" 2>&1 &
  pids+=("$!")
}

# Wait for the started steps and show them one after the other.
finish() {
  local number
  for number in "${!pids[@]}"; do
    wait "${pids[$number]}" || failed+=("${names[$number]}")
    printf '\n== %s\n' "${names[$number]}"
    cat "$logs/$number"
  done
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

# Make the environments first, so the steps below do not all do it at once.
for version in "${PYTHONS[@]}"; do
  with_python "$version" python --version || exit 1
done

start "ruff" with_python "${PYTHONS[0]}" ruff check .
for version in "${PYTHONS[@]}"; do
  start "mypy $version" with_python "$version" mypy --python-version "$version" --cache-dir ".mypy_cache/$version" .
  # The crash tests take the longest, so they get a process of their own.
  start "pytest $version, crash tests" with_python "$version" pytest -q -p no:cacheprovider tests/test_crash.py
  start "pytest $version, the rest" with_python "$version" pytest -q -p no:cacheprovider --ignore=tests/test_crash.py
done
start "shellcheck" check_shell_scripts
start "leak check" with_python "${PYTHONS[0]}" python scripts/leak_check.py
finish

if ((${#failed[@]})); then
  printf '\nGATE: FAIL (%s)\n' "$(IFS=,; echo "${failed[*]}")"
  exit 1
fi
printf '\nGATE: PASS\n'
