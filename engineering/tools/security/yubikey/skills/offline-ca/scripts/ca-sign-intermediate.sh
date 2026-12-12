#!/bin/sh
# Sign an intermediate CA CSR with critical CA:TRUE, pathlen:0, and DNS nameConstraints (excluding all IPs).
# Detects P-384 vs pure ML-DSA root automatically (omits -sha384 for ML-DSA). Writes int.crt, chain.pem, SHA256SUMS.
# Usage: ca-sign-intermediate.sh --root-dir DIR --csr CSR --dns ZONE [--dns ZONE2 ...] [--days 730] [--outdir DIR]
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

root_dir=""
csr=""
outdir=""
days=730
dns_list=""

while [ $# -gt 0 ]; do
  case $1 in
  --root-dir)
    root_dir=${2-}
    shift 2
    ;;
  --csr)
    csr=${2-}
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
  --dns)
    z=${2-}
    [ -n "$z" ] || die "--dns requires a domain name"
    case $z in *[!a-zA-Z0-9.-]*) die "invalid DNS zone: $z" ;; esac
    if [ -z "$dns_list" ]; then dns_list="permitted;DNS:${z}"; else dns_list="${dns_list},permitted;DNS:${z}"; fi
    shift 2
    ;;
  *) die "unknown argument: $1" ;;
  esac
done

[ -n "$root_dir" ] && [ -n "$csr" ] && [ -n "$dns_list" ] ||
  die "usage: ca-sign-intermediate.sh --root-dir DIR --csr CSR --dns ZONE [--dns ZONE2 ...] [--days 730] [--outdir DIR]"

outdir=${outdir:-$root_dir}
mkdir -p "$outdir"
[ -s "$root_dir/root.key" ] && [ -s "$root_dir/root.crt" ] || die "root.key or root.crt missing in $root_dir"
[ -s "$csr" ] || die "CSR missing: $csr"

openssl req -in "$csr" -noout -verify >/dev/null 2>&1 || die "CSR signature verification failed: $csr"

extfile=$(mktemp)
trap 'rm -f "$extfile"' EXIT INT TERM
cat >"$extfile" <<EOF
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign,cRLSign
nameConstraints=critical,${dns_list},excluded;IP:0.0.0.0/0.0.0.0,excluded;IP:0:0:0:0:0:0:0:0/0:0:0:0:0:0:0:0
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
EOF

root_algo=$(openssl x509 -in "$root_dir/root.crt" -noout -text 2>/dev/null | awk -F': *' '/Public Key Algorithm:/ {print $2; exit}')
case $root_algo in
*ML-DSA* | *ml-dsa* | *mldsa*)
  openssl x509 -req -in "$csr" -CA "$root_dir/root.crt" -CAkey "$root_dir/root.key" \
    -CAcreateserial -days "$days" -extfile "$extfile" -out "$outdir/int.crt" || die "ML-DSA signing failed"
  ;;
*)
  openssl x509 -req -in "$csr" -CA "$root_dir/root.crt" -CAkey "$root_dir/root.key" \
    -CAcreateserial -days "$days" -sha384 -extfile "$extfile" -out "$outdir/int.crt" || die "signing failed"
  ;;
esac

openssl verify -CAfile "$root_dir/root.crt" "$outdir/int.crt" >/dev/null || die "signed intermediate failed verification"
cat "$outdir/int.crt" "$root_dir/root.crt" >"$outdir/chain.pem"
if [ "$outdir" != "$root_dir" ]; then
  cp "$root_dir/root.crt" "$outdir/root.crt"
fi
(cd "$outdir" && sha root.crt int.crt chain.pem >SHA256SUMS)
say "PASS signed intermediate ($outdir/int.crt, chain.pem, SHA256SUMS)"
openssl x509 -in "$outdir/int.crt" -noout -subject -dates -ext basicConstraints,nameConstraints
