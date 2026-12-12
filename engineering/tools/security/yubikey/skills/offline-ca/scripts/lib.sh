#!/bin/sh
# Shared helpers for the offline-ca skill. POSIX sh. Source this file; do not run it.

CA_MIN_FW=5.7.4
export CA_MIN_FW

say() { printf '%s\n' "$*"; }
die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

yk() { (
  unset PYTHONPATH PYTHONHOME
  ykman "$@"
); }

sha() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$@"
  else
    shasum -a 256 "$@"
  fi
}

ver_ge() { [ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | head -n1)" = "$2" ]; }

require_offline() {
  if command -v ip >/dev/null 2>&1 && [ -n "$(ip -4 route show default 2>/dev/null)" ]; then
    die "default network route is present. Boot Tails in Offline Mode (Disable all networking) first."
  fi
  if command -v ip >/dev/null 2>&1 && [ -n "$(ip -6 route show default 2>/dev/null)" ]; then
    die "IPv6 default network route is present. Boot Tails in Offline Mode (Disable all networking) first."
  fi
}
