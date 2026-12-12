#!/bin/sh
# Read-only validator for .sops.yaml: checks placeholders, HTTPS for OpenBao, and post-quantum HNDL policy.
# Rejects unguarded classical PGP or classical age (age1... / age1yubikey1...) in default OR mode unless
# paired via key_groups + shamir_threshold >= 2 with a pure PQ-safe group (gcp_kms, hc_vault, age1pq1..., age1tagpq1...).
# Usage: sops-validate-config.sh [--allow-classical] [FILE]   (default: .sops.yaml)
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

allow_classical=0
file=".sops.yaml"

while [ $# -gt 0 ]; do
  case $1 in
  --allow-classical)
    allow_classical=1
    shift
    ;;
  -*) die "unknown option: $1" ;;
  *)
    file=$1
    shift
    ;;
  esac
done

[ -s "$file" ] || die "SOPS config missing or empty: $file"

awk -v allow_classical="$allow_classical" -v allow_http="${SOPS_ALLOW_INSECURE_HTTP:-0}" '
function trim(s) {
  sub(/^[[:space:]]+/, "", s)
  sub(/[[:space:]]+$/, "", s)
  gsub(/^["\x27]|["\x27]$/, "", s)
  return s
}
function fail(msg) {
  print "FAIL " msg
  errors++
}
function warn(msg) {
  print "WARN " msg
}
function check_placeholder(val, ctx) {
  if (val ~ /(PROJECT_ID|OPENBAO_HOST|REPLACE_WITH|replace-with|your-domain)/) {
    fail("placeholder value in " ctx ": " val)
  }
}
function record_item(type, val,   n, arr, i, item) {
  n = split(val, arr, ",")
  for (i = 1; i <= n; i++) {
    item = trim(arr[i])
    if (item == "") continue
    check_placeholder(item, type)
    if (in_groups) {
      g_total[g_idx]++
    } else {
      r_flat_total++
    }
    if (type == "hc_vault" || type == "hc_vault_transit_uri") {
      if (item ~ /^http:\/\// && allow_http != "1") {
        fail("plain http:// OpenBao URI forbidden (use https://): " item)
      } else if (item !~ /^https?:\/\//) {
        fail("invalid OpenBao URI: " item)
      }
      if (in_groups) g_pq[g_idx]++; else r_flat_pq++
    } else if (type == "gcp_kms") {
      if (item !~ /^projects\/[^\/]+\/locations\/[^\/]+\/keyRings\/[^\/]+\/cryptoKeys\/[^\/]+$/) {
        fail("invalid GCP KMS resource ID: " item)
      }
      if (in_groups) g_pq[g_idx]++; else r_flat_pq++
    } else if (type == "age") {
      if (item ~ /^age1(tag)?pq1[a-z0-9]+$/) {
        if (in_groups) g_pq[g_idx]++; else r_flat_pq++
        if (in_groups) g_age_pq[g_idx]++; else r_flat_age_pq++
      } else if (item ~ /^age1[a-z0-9]+$/) {
        if (in_groups) g_cls[g_idx]++; else r_flat_cls++
        if (in_groups) g_age_cls[g_idx]++; else r_flat_age_cls++
      } else {
        fail("invalid age recipient: " item)
      }
    } else if (type == "pgp") {
      if (item !~ /^[0-9A-Fa-f]{40}$/) {
        fail("OpenPGP fingerprint must be 40 hex chars: " item)
      }
      if (in_groups) g_cls[g_idx]++; else r_flat_cls++
    }
  }
}
function finish_rule(   i, pq_groups, cls_groups, total_keys) {
  if (rule_idx == 0) return
  if (in_groups) {
    pq_groups = 0
    cls_groups = 0
    total_keys = 0
    for (i = 1; i <= g_idx; i++) {
      total_keys += g_total[i]
      if (g_age_pq[i] > 0 && g_age_cls[i] > 0) {
        fail("rule " rule_idx " group " i " mixes post-quantum and classical age recipients in one group")
      }
      if (g_pq[i] > 0 && g_cls[i] == 0) pq_groups++
      if (g_cls[i] > 0) cls_groups++
      if (g_total[i] == 1) {
        warn("rule " rule_idx " group " i " has only 1 key (single point of loss; add a backup key)")
      }
    }
    if (total_keys == 0) fail("rule " rule_idx " has key_groups with no keys")
    if (cls_groups > 0) {
      # For HNDL safety, threshold must strictly exceed the number of groups containing any classical key,
      # so an attacker who breaks every classical key still cannot meet shamir_threshold without breaking a pure PQ group.
      if (r_threshold < (cls_groups + 1) || pq_groups < 1) {
        if (allow_classical == "1") {
          warn("rule " rule_idx " allows classical-only decryption (HNDL vulnerable; --allow-classical set)")
        } else {
          fail("rule " rule_idx " classical key group(s) (" cls_groups ") can meet shamir_threshold (" r_threshold ") without a pure PQ group (need shamir_threshold >= " (cls_groups + 1) " and >= 1 pure PQ group)")
        }
      }
    }
  } else {
    if (r_flat_total == 0) fail("rule " rule_idx " has no configured keys")
    if (r_flat_age_pq > 0 && r_flat_age_cls > 0) {
      fail("rule " rule_idx " mixes post-quantum and classical age recipients")
    }
    if (r_flat_cls > 0) {
      if (allow_classical == "1") {
        warn("rule " rule_idx " uses unguarded classical recipient(s) in OR mode (HNDL vulnerable; --allow-classical set)")
      } else {
        fail("rule " rule_idx " uses unguarded classical PGP/age recipient(s) in OR mode (HNDL downgrade); wrap in key_groups with shamir_threshold >= 2 alongside a PQ-safe group")
      }
    }
    if (r_flat_total == 1) {
      warn("rule " rule_idx " has only 1 key (single point of loss; add a second region/key)")
    }
  }
}
BEGIN {
  has_rules = 0
  rule_idx = 0
  errors = 0
}
{
  line = $0
  # Strip comments (keeping :// intact)
  sub(/[[:space:]]+#.*$/, "", line)
  sub(/^#.*$/, "", line)
  if (line ~ /^[[:space:]]*$/) next

  if (line ~ /^creation_rules:[[:space:]]*$/) {
    has_rules = 1
    next
  }
  if (!has_rules) next

  # New creation rule (2-space indent "- ")
  if (line ~ /^  -[[:space:]]+/) {
    finish_rule()
    rule_idx++
    in_groups = 0
    g_idx = 0
    r_threshold = 0
    r_flat_total = 0; r_flat_pq = 0; r_flat_cls = 0; r_flat_age_pq = 0; r_flat_age_cls = 0
    cur_key = ""
    delete g_total; delete g_pq; delete g_cls; delete g_age_pq; delete g_age_cls
    rest = line
    sub(/^  -[[:space:]]+/, "", rest)
    line = "    " rest
  }

  if (rule_idx == 0) next

  if (line ~ /^    shamir_threshold:[[:space:]]*/) {
    v = line; sub(/^    shamir_threshold:[[:space:]]*/, "", v)
    r_threshold = trim(v) + 0
    next
  }
  if (line ~ /^    key_groups:[[:space:]]*$/) {
    in_groups = 1
    cur_key = ""
    next
  }
  if (in_groups && line ~ /^      -[[:space:]]+/) {
    g_idx++
    g_total[g_idx] = 0; g_pq[g_idx] = 0; g_cls[g_idx] = 0; g_age_pq[g_idx] = 0; g_age_cls[g_idx] = 0
    rest = line; sub(/^      -[[:space:]]+/, "", rest)
    if (rest ~ /^(hc_vault|gcp_kms|age|pgp):/) {
      k = rest; sub(/:.*/, "", k)
      v = rest; sub(/^[^:]+:[[:space:]]*/, "", v)
      cur_key = k
      if (v != "") record_item(cur_key, v)
    }
    next
  }
  if (in_groups && line ~ /^        (hc_vault|gcp_kms|age|pgp):/) {
    k = line; sub(/^[[:space:]]+/, "", k); sub(/:.*/, "", k)
    v = line; sub(/^[^:]+:[[:space:]]*/, "", v)
    cur_key = k
    if (v != "") record_item(cur_key, v)
    next
  }
  if (in_groups && cur_key != "" && line ~ /^          -[[:space:]]+/) {
    v = line; sub(/^          -[[:space:]]+/, "", v)
    record_item(cur_key, v)
    next
  }
  if (!in_groups && line ~ /^    (hc_vault_transit_uri|gcp_kms|age|pgp):/) {
    k = line; sub(/^[[:space:]]+/, "", k); sub(/:.*/, "", k)
    v = line; sub(/^[^:]+:[[:space:]]*/, "", v)
    cur_key = k
    if (v != "") record_item(cur_key, v)
    next
  }
  if (!in_groups && cur_key != "" && line ~ /^      -[[:space:]]+/) {
    v = line; sub(/^      -[[:space:]]+/, "", v)
    record_item(cur_key, v)
    next
  }
}
END {
  finish_rule()
  if (!has_rules || rule_idx == 0) fail("no creation_rules found in config")
  if (errors > 0) {
    print "FAIL " errors " error(s) in SOPS config"
    exit 1
  }
  print "PASS SOPS config valid (" rule_idx " creation rule(s), post-quantum HNDL check passed)"
}
' "$file"
