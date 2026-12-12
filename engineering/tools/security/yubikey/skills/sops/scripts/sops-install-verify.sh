#!/bin/sh
# Download, verify (cosign + sha256 + slsa-verifier), and install a pinned Linux SOPS release.
# Stops at the first failed check before running install. Run in the user's terminal.
# Usage: sops-install-verify.sh VERSION [--arch amd64|arm64] [--destdir DIR] [--no-sudo] [--base-url URL]
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

version=${1-}
[ -n "$version" ] || die "usage: sops-install-verify.sh VERSION [--arch amd64|arm64] [--destdir DIR] [--no-sudo] [--base-url URL]"
shift
case $version in
*[!0-9.]* | .* | *.) die "version must look like 3.13.3 (without leading v): $version" ;;
esac

arch=""
destdir="/usr/local/bin"
use_sudo=1
base_url="https://github.com/getsops/sops/releases/download/v${version}"

while [ $# -gt 0 ]; do
  case $1 in
  --arch)
    arch=${2-}
    shift 2
    ;;
  --destdir)
    destdir=${2-}
    shift 2
    ;;
  --no-sudo)
    use_sudo=0
    shift
    ;;
  --base-url)
    base_url=${2-}
    shift 2
    ;;
  *) die "unknown argument: $1" ;;
  esac
done

if [ -z "$arch" ]; then
  if command -v dpkg >/dev/null 2>&1; then
    arch=$(dpkg --print-architecture)
  else
    case $(uname -m) in
    x86_64) arch=amd64 ;;
    aarch64 | arm64) arch=arm64 ;;
    *) die "unsupported architecture: $(uname -m)" ;;
    esac
  fi
fi
case $arch in amd64 | arm64) ;; *) die "supported architectures are amd64 and arm64, got: $arch" ;; esac

for tool in curl cosign slsa-verifier; do
  command -v "$tool" >/dev/null 2>&1 || die "missing $tool: install it first"
done

work=$(mktemp -d)
chmod 700 "$work"
trap 'rm -rf "$work"' EXIT INT TERM

artifact="sops-v${version}.linux.${arch}"
checksums="sops-v${version}.checksums.txt"
bundle="sops-v${version}.checksums.sigstore.json"
provenance="sops-v${version}.intoto.jsonl"

say "Downloading SOPS v${version} (${arch}) and verification artifacts..."
for f in "$artifact" "$checksums" "$bundle" "$provenance"; do
  curl -fsSL -o "$work/$f" "${base_url}/${f}" || die "download failed: ${base_url}/${f}"
done

say "Verifying cosign signature on checksums (strict workflow identity)..."
cosign verify-blob "$work/$checksums" \
  --bundle "$work/$bundle" \
  --certificate-identity-regexp='^https://github\.com/getsops/sops/\.github/workflows/release\.yml@refs/tags/v' \
  --certificate-oidc-issuer=https://token.actions.githubusercontent.com ||
  die "cosign verification failed; do not install"

say "Verifying sha256 checksum..."
want_sha=$(awk -v f="$artifact" '$2==f || $2=="*"f {print $1; exit}' "$work/$checksums")
[ -n "$want_sha" ] || die "$artifact not found in $checksums"
got_sha=$(sha "$work/$artifact" | cut -d' ' -f1)
[ "$got_sha" = "$want_sha" ] || die "sha256 mismatch: got $got_sha, expected $want_sha"

say "Verifying SLSA provenance..."
slsa-verifier verify-artifact "$work/$artifact" \
  --provenance-path "$work/$provenance" \
  --source-uri github.com/getsops/sops \
  --source-tag "v${version}" ||
  die "SLSA provenance check failed; do not install"

say "All checks passed. Installing to $destdir/sops..."
if [ "$use_sudo" -eq 1 ]; then
  confirm "Run sudo install -m 0755 to $destdir/sops?" || die "stopped"
  sudo install -m 0755 "$work/$artifact" "$destdir/sops"
else
  mkdir -p "$destdir"
  install -m 0755 "$work/$artifact" "$destdir/sops"
fi
say "Installed $destdir/sops (verify with: $destdir/sops --version)"
