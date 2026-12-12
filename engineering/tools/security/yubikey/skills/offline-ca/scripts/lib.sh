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
  if command -v ip >/dev/null 2>&1; then
    if [ -n "$(ip -4 route show default 2>/dev/null)" ]; then
      die "default network route is present. Boot Tails in Offline Mode (Disable all networking) or disconnect first."
    fi
    if [ -n "$(ip -6 route show default 2>/dev/null)" ]; then
      die "IPv6 default network route is present. Boot Tails in Offline Mode (Disable all networking) or disconnect first."
    fi
  elif command -v route >/dev/null 2>&1; then
    if route -n get default 2>/dev/null | grep -Eq 'gateway:|interface:'; then
      die "default network route is present. Boot Tails in Offline Mode or disconnect first."
    fi
    if route -n get -inet6 default 2>/dev/null | grep -Eq 'gateway:|interface:'; then
      die "IPv6 default network route is present. Boot Tails in Offline Mode or disconnect first."
    fi
  elif command -v netstat >/dev/null 2>&1; then
    if netstat -rn 2>/dev/null | awk '$1 == "default" || $1 == "0.0.0.0" {found=1} END {exit !found}'; then
      die "default network route is present. Boot Tails in Offline Mode or disconnect first."
    fi
  else
    die "cannot verify offline state: none of ip, route, or netstat found"
  fi
}
