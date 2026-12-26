#!/usr/bin/env bash
# The local gate. Every commit passes it: ruff, mypy, pytest, shellcheck and the leak check.
# Runs every step even after a failure, then exits 1 if any of them failed.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 2
# A git hook passes these on. The tests would then change this repo instead of their own.
while IFS= read -r name; do unset "$name"; done < <(git rev-parse --local-env-vars)

# CI has smaller computers, one for each Python version, and may not know the private words.
read -r -a PYTHONS <<<"${GATE_PYTHONS:-3.10 3.13}"
PARTS=${GATE_PARTS:-6}
SHARD_SPEC=${GATE_SHARD:-1/1}
read -r -a leak_options <<<"${LEAK_OPTIONS:-}"
if [[ ${#PYTHONS[@]} -eq 0 || ! $PARTS =~ ^[1-9][0-9]*$ ]]; then
  echo "gate: GATE_PYTHONS and GATE_PARTS would leave out the tests" >&2
  exit 2
fi
if [[ ! $SHARD_SPEC =~ ^([1-9][0-9]*)/([1-9][0-9]*)$ ]]; then
  echo "gate: GATE_SHARD must be N/M (got '$SHARD_SPEC')" >&2
  exit 2
fi
SHARD=${BASH_REMATCH[1]}
SHARDS=${BASH_REMATCH[2]}
if ((SHARD > SHARDS)); then
  echo "gate: GATE_SHARD ($SHARD_SPEC) cannot exceed total shards" >&2
  exit 2
fi
TOTAL_PARTS=$((PARTS * SHARDS))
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

if ((SHARD == 1)); then
  start "ruff" with_python "${PYTHONS[0]}" ruff check .
fi
for version in "${PYTHONS[@]}"; do
  if ((SHARD == 1)); then
    start "mypy $version" with_python "$version" mypy --python-version "$version" --cache-dir ".mypy_cache/$version" .
  fi
  # Several processes share the tests; striding across shards keeps slow neighbours on separate runners too.
  for ((index = 0; index < PARTS; index++)); do
    part=$((SHARD + index * SHARDS))
    start "pytest $version, part $part of $TOTAL_PARTS" \
      with_python "$version" pytest -q -p no:cacheprovider --part "$part/$TOTAL_PARTS"
  done
done
if ((SHARD == 1)); then
  start "shellcheck" check_shell_scripts
  start "leak check" with_python "${PYTHONS[0]}" python scripts/leak_check.py ${leak_options[@]+"${leak_options[@]}"}
fi
finish

if ((${#failed[@]})); then
  printf '\nGATE: FAIL (%s)\n' "$(IFS=,; echo "${failed[*]}")"
  exit 1
fi
printf '\nGATE: PASS\n'
