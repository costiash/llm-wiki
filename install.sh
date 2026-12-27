#!/usr/bin/env bash
# Installs llm-wiki for you alone, and sets up a wiki for the project in this folder.
#
#   ~/.local/share/llm-wiki   the tool
#   ~/.local/bin/llm-wiki     a link to its command
#
# It uses no sudo and changes no startup file of your shell. Before it writes in the project, it shows every file and
# asks. A download that is cut off runs nothing.

[ -n "${BASH_VERSION:-}" ] || { echo "install.sh: run it with bash" >&2 && exit 1; }

usage() {
  cat <<'TEXT'
Usage: install.sh [options]      (with curl: ... | bash -s -- [options])
  --dir <name>     the wiki's folder in the project (llm-wiki)
  --yes            write the files without asking; nothing is sent to Claude
  --no-align       do not offer to let Claude propose what the wiki is for
  --vault-only     only the wiki, nothing for the project's sessions
  --dry-run        show what would be written in the project, and write nothing at all
  --from <folder>  take llm-wiki from a clone on this computer instead of the latest release
TEXT
}

die() {
  printf 'install.sh: %s\n' "$1" >&2
  exit 1
}

# at_least 2.29 2.43.0: whether the second version is the first one or newer.
at_least() {
  local IFS=. number=0 wanted found
  # shellcheck disable=SC2206 # split at the dots
  wanted=($1) found=($2)
  while [ "$number" -lt "${#wanted[@]}" ]; do
    [ "${found[number]:-0}" -gt "${wanted[number]}" ] && return 0
    [ "${found[number]:-0}" -lt "${wanted[number]}" ] && return 1
    number=$((number + 1))
  done
  return 0
}

# The first number with dots in what a program says about itself.
version_of() {
  "$@" 2>/dev/null </dev/null | sed -n 's/^[^0-9]*\([0-9][0-9]*\(\.[0-9][0-9]*\)*\).*/\1/p' | sed -n 1p
}

check_programs() {
  local problems='' found python good=''
  found=$(version_of git --version) || true
  at_least 2.29 "${found:-0}" || problems="$problems
  git 2.29 or newer (${found:-there is none})"
  for python in python3 python3.16 python3.15 python3.14 python3.13 python3.12 python3.11 python3.10; do
    if "$python" -I -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then good=yes; fi
  done
  [ -n "$good" ] || problems="$problems
  Python 3.10 or newer, as python3 or python3.x"
  found=$(version_of claude --version) || true
  at_least 2.1.354 "${found:-0}" || problems="$problems
  Claude Code 2.1.354 or newer (${found:-there is none}): https://claude.com/claude-code, or \`claude update\`"
  [ -z "$problems" ] || die "this is missing:$problems"
}

# Put the tool into a new folder. Prints nothing if all goes well.
fetch() {
  local from=$1 repo=$2 target=$3 tag
  # With the line ends of Windows nothing here would start.
  local plain=(--quiet --config core.autocrlf=false --config core.eol=lf)
  if [ -n "$from" ]; then
    git clone "${plain[@]}" --no-hardlinks -- "$from" "$target" || die "cannot clone $from"
  else
    tag=$(git ls-remote --tags --refs --sort=-v:refname -- "$repo" |
      sed -n 's#.*refs/tags/\(v[0-9][0-9.]*\)$#\1#p' | sed -n 1p) || die "cannot reach $repo"
    [ -n "$tag" ] || die "$repo has no release yet"
    git -c advice.detachedHead=false clone "${plain[@]}" --depth 1 --branch "$tag" -- "$repo" "$target" ||
      die "cannot clone $repo"
  fi
  [ -f "$target/src/llm_wiki/__init__.py" ] && [ -d "$target/template/vault" ] ||
    die "${from:-$repo} is not llm-wiki"
  commits_of "$target" >"$target/.git/$CAME_WITH"
}

# Every commit that a name points to in a clone. A commit or a stash of a person changes this.
CAME_WITH=llm-wiki-came-with
commits_of() {
  git -C "$1" rev-parse HEAD && git -C "$1" for-each-ref
}

# Whether a folder is a clone of llm-wiki in which nobody changed anything.
is_untouched() {
  local changes
  [ -d "$1/.git" ] && [ -f "$1/src/llm_wiki/__init__.py" ] || return 1
  # Also what git ignores: it can be a file of a person. Only Python's own cache is not.
  changes=$(git -C "$1" status --porcelain --ignored --untracked-files=all 2>&1) || return 1
  [ -z "$(printf '%s\n' "$changes" | sed '/^!! .*__pycache__\//d')" ] &&
    [ "$(commits_of "$1" 2>&1)" = "$(cat "$1/.git/$CAME_WITH" 2>/dev/null)" ]
}

# Take the folder that the new version is put together in. Only one installation can have it.
take_place() {
  local owner
  if ! mkdir "$new" 2>/dev/null; then
    owner=$(cat "$new/pid" 2>/dev/null) || true
    if [ -z "$owner" ] || ! [[ $owner =~ ^[0-9]+$ ]] || kill -0 "$owner" 2>/dev/null; then
      die "another installation is running. If none is, remove $new and try again"
    fi
    put_back # that one was killed
    mkdir "$new" || die "cannot write in $(dirname -- "$new")"
  fi
  echo $$ >"$new/pid"
}

# Remove that folder. If the old version is in it and nothing took its place, it goes back first.
put_back() {
  if [ ! -L "$new" ] && [ -e "$new/old" ] && [ ! -e "$target" ]; then mv -- "$new/old" "$target"; fi
  rm -rf -- "$new"
}

main() {
  set -euo pipefail
  unset CDPATH GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE
  export GIT_TERMINAL_PROMPT=0
  local repo=${LLM_WIKI_REPO:-https://github.com/costiash/llm-wiki} from='' dry='' yes='' input=/dev/null
  local options=()
  while [ $# -gt 0 ]; do
    case $1 in
      --from | --dir)
        case ${2:-} in '' | -*) die "$1 needs a value" ;; esac
        if [ "$1" = --from ]; then from=$2; else options+=(--dir "$2"); fi
        shift
        ;;
      --yes) yes=yes options+=(--yes) ;;
      --dry-run) dry=yes options+=(--dry-run) ;;
      --no-align | --vault-only) options+=("$1") ;;
      -h | --help) usage && return 0 ;;
      *) usage >&2 && die "there is no option $1" ;;
    esac
    shift
  done
  [ -n "${HOME:-}" ] && [ -d "$HOME" ] || die "HOME is not set to a folder"
  if [ -n "$from" ]; then
    [ -d "$from" ] || die "there is no folder $from"
    from=$(cd -- "$from" && pwd)
  fi
  # With `curl ... | bash` the script itself comes in where a person would type.
  if [ -t 0 ]; then
    input=/dev/stdin
  elif (: </dev/tty) 2>/dev/null; then
    input=/dev/tty
  elif [ -z "$yes$dry" ]; then
    die "there is no terminal to ask on. Look at the plan with --dry-run, then use --yes"
  fi
  check_programs

  local home=${HOME%/}
  local share=$home/.local/share link=$home/.local/bin/llm-wiki version
  # Not local: the trap runs when this function is over.
  target=$share/llm-wiki
  if [ -n "$dry" ]; then
    new=$(mktemp -d "${TMPDIR:-/tmp}/llm-wiki-new.XXXXXX")
    trap 'rm -rf -- "$new"' EXIT
  else
    mkdir -p "$share" "$home/.local/bin"
    new=$target.new
    take_place
    trap put_back EXIT
    if [ -e "$target" ] || [ -L "$target" ]; then
      is_untouched "$target" || die "$target is there already and is no untouched copy of llm-wiki; move it away first"
    fi
    if [ -e "$link" ] || [ -L "$link" ]; then
      [ "$(readlink "$link" || true)" = "$target/bin/llm-wiki" ] ||
        die "$link is there already and is not from llm-wiki; move it away first"
    fi
  fi
  fetch "$from" "$repo" "$new/tool"
  local command=$new/tool/bin/llm-wiki
  version=$("$command" --version) || die "the new version does not start here, so nothing was changed"
  if [ -z "$dry" ]; then
    if [ -e "$target" ]; then
      mv -- "$target" "$new/old"
      # Somebody could have changed something in it while the new one came.
      is_untouched "$new/old" || die "somebody changed $target just now, so it stays as it is"
    fi
    mv -- "$new/tool" "$target" || die "cannot write $target"
    ln -sf -- "$target/bin/llm-wiki" "$link"
    command=$target/bin/llm-wiki
    printf '%s is installed: %s\n' "$version" "$link"
    case ":$PATH:" in
      *":$home/.local/bin:"*) ;;
      *) printf '%s is not in your PATH. Add it there to use the command by its name.\n' "$home/.local/bin" ;;
    esac
  fi
  if [ "$(pwd -P)" = "$(cd -- "$HOME" && pwd -P)" ] || [ "$PWD" = / ]; then
    echo "To set up a wiki, go to the folder of a project and run: llm-wiki init"
    return 0
  fi
  echo
  "$command" init ${options[@]+"${options[@]}"} <"$input"
}

# In braces: bash reads up to the last one before it runs anything.
{ main "$@"; exit; }
