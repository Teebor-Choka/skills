#!/bin/sh
# Shared helpers for the sops skill. POSIX sh. Source this file; do not run it.
# State dir holds only cached Nix binary paths (no secrets).

SOPS_SKILL_STATE=${SOPS_SKILL_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/yubikey-sops}
SOPS_TTY=${SOPS_TTY:-/dev/tty}
export SOPS_SKILL_STATE
mkdir -p "$SOPS_SKILL_STATE"
chmod 700 "$SOPS_SKILL_STATE" 2>/dev/null || true

say() { printf '%s\n' "$*"; }
die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

_tty() {
  [ -n "${_SOPS_TTY_OPEN-}" ] || {
    (exec 3<"$SOPS_TTY") 2>/dev/null || die "no terminal for prompts. Run this in your own terminal window, not through the agent."
    exec 3<"$SOPS_TTY"
    _SOPS_TTY_OPEN=1
  }
}

confirm() {
  _tty
  printf '%s [y/N] ' "$1"
  IFS= read -r ans <&3 || die "no input"
  case $ans in y | Y | yes | YES) return 0 ;; *) return 1 ;; esac
}

nix_bin() {
  cache="$SOPS_SKILL_STATE/nixbin.$1"
  p=$(cat "$cache" 2>/dev/null || true)
  case $p in
  /nix/store/*/bin/"$1")
    [ -x "$p" ] && {
      printf '%s\n' "$p"
      return 0
    }
    ;;
  esac
  for p in $(nix --extra-experimental-features 'nix-command flakes' build --no-link --print-out-paths "nixpkgs#$2"); do
    case $p in /nix/store/*) ;; *) continue ;; esac
    if [ -x "$p/bin/$1" ]; then
      printf '%s\n' "$p/bin/$1" | tee "$cache"
      return 0
    fi
  done
  return 1
}

run_tool() {
  cmd=$1
  pkg=$2
  shift 2
  if command -v "$cmd" >/dev/null 2>&1; then
    "$cmd" "$@"
  elif command -v nix >/dev/null 2>&1; then
    bin=$(nix_bin "$cmd" "$pkg") || die "could not resolve $pkg with nix"
    "$bin" "$@"
  else
    die "$cmd not found and nix is not available"
  fi
}

sops_bin() { run_tool sops sops "$@"; }
age_bin() { run_tool age age "$@"; }
age_keygen_bin() { run_tool age-keygen age "$@"; }
age_yk_bin() { run_tool age-plugin-yubikey age-plugin-yubikey "$@"; }
bao_bin() { run_tool bao openbao "$@"; }
gcloud_bin() { run_tool gcloud google-cloud-sdk "$@"; }
jq_bin() { run_tool jq jq "$@"; }
yk_bin() { (
  unset PYTHONPATH PYTHONHOME
  run_tool ykman yubikey-manager "$@"
); }

sha() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$@"
  else
    shasum -a 256 "$@"
  fi
}

ver_ge() { [ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | head -n1)" = "$2" ]; }
