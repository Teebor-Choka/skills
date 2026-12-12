#!/bin/sh
# Generate an offline Root CA key and self-signed certificate (basicConstraints=critical,CA:TRUE,pathlen:1).
# Supports --algo p384 (for YubiKey 5 PIV, default 1825 days) or --algo mldsa87 (FIPS 204 post-quantum, default 3650 days).
# Usage: ca-init-root.sh --algo p384|mldsa87 --cn "Common Name" --outdir DIR [--days DAYS] [--require-offline]
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

algo=""
cn=""
outdir=""
days=""
req_offline=0

while [ $# -gt 0 ]; do
  case $1 in
  --algo)
    algo=${2-}
    shift 2
    ;;
  --cn)
    cn=${2-}
    shift 2
    ;;
  --outdir)
    outdir=${2-}
    shift 2
    ;;
  --days)
    days=${2-}
    shift 2
    ;;
  --require-offline)
    req_offline=1
    shift
    ;;
  *) die "unknown argument: $1" ;;
  esac
done

[ -n "$algo" ] && [ -n "$cn" ] && [ -n "$outdir" ] ||
  die "usage: ca-init-root.sh --algo p384|mldsa87 --cn \"Common Name\" --outdir DIR [--days DAYS] [--require-offline]"

if [ "$req_offline" -eq 1 ]; then require_offline; fi

umask 077
mkdir -p "$outdir"
chmod 700 "$outdir"
[ ! -e "$outdir/root.key" ] && [ ! -e "$outdir/root.crt" ] || die "root.key or root.crt already exists in $outdir"

case $algo in
p384)
  days=${days:-1825}
  if [ "$days" -gt 1825 ]; then
    say "WARN: P-384 lifetime of $days days may extend past NIST IR 8547 ECC deprecation (2030) / disallowance (2035)."
  fi
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-384 -out "$outdir/root.key" 2>/dev/null || die "P-384 keygen failed"
  openssl req -x509 -new -key "$outdir/root.key" -sha384 -days "$days" \
    -subj "/CN=${cn}" -out "$outdir/root.crt" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:1" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" || die "root cert generation failed"
  ;;
mldsa87)
  days=${days:-3650}
  openssl genpkey -algorithm ML-DSA-87 -out "$outdir/root.key" 2>/dev/null || die "ML-DSA-87 keygen failed (needs OpenSSL 3.5+)"
  # Pure ML-DSA computes its own digest internally; do not pass -sha384.
  openssl req -x509 -new -key "$outdir/root.key" -days "$days" \
    -subj "/CN=${cn}" -out "$outdir/root.crt" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:1" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" || die "ML-DSA-87 root cert generation failed"
  ;;
*) die "unsupported --algo: $algo (use p384 or mldsa87)" ;;
esac

chmod 600 "$outdir/root.key"
say "PASS generated $algo root CA in $outdir (validity: ${days}d)"
openssl x509 -in "$outdir/root.crt" -noout -subject -dates -ext basicConstraints,keyUsage
