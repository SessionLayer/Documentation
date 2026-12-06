#!/usr/bin/env bash
#
# Vendor the SLREC2 test vectors (contracts/recording/vectors/) from
# SessionLayer/Contracts into examples/quickstart/tools/tests/vectors/, pinned by
# contracts.lock (tag and the commit SHA it must resolve to). This is a real clone
# of the pinned tag, not a copy from a sibling checkout, which CI would not have;
# the resolved SHA is checked before anything is copied, so a moved tag cannot
# swap the content.
#
# Usage:
#   scripts/vendor-contracts.sh          # vendor the pinned tag, then commit the result
#   scripts/vendor-contracts.sh --check  # exit non-zero if the vendored files differ
set -euo pipefail
cd "$(dirname "$0")/.."

LOCK="contracts.lock"
DST="examples/quickstart/tools/tests/vectors"
mode="${1:-sync}"

repo=$(sed -n 's/^repo=//p' "$LOCK")
tag=$(sed -n 's/^tag=//p' "$LOCK")
want_sha=$(sed -n 's/^sha=//p' "$LOCK")

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$tag" "https://github.com/${repo}.git" "$tmp/src"
got_sha="$(git -C "$tmp/src" rev-parse HEAD)"
if [ "$got_sha" != "$want_sha" ]; then
  echo "DRIFT: ${repo}@${tag} resolves to ${got_sha}, but ${LOCK} pins ${want_sha}." >&2
  echo "       The tag may have moved. Refusing to vendor without a reviewed ${LOCK} update." >&2
  exit 1
fi
SRC="$tmp/src/contracts/recording/vectors"
if [ ! -f "$SRC/slrec2-vectors.json" ]; then
  echo "DRIFT: ${repo}@${tag} has no contracts/recording/vectors/slrec2-vectors.json" >&2
  exit 1
fi

case "$mode" in
  --check)
    if diff -r "$DST" "$SRC" >/dev/null 2>&1; then
      echo "in sync: $DST/ matches ${repo}@${tag}"
    else
      echo "DRIFT: $DST/ differs from ${repo}@${tag}:contracts/recording/vectors/" >&2
      diff -r "$DST" "$SRC" >&2 || true
      exit 1
    fi
    ;;
  sync)
    rm -rf "$DST"
    cp -R "$SRC" "$DST"
    echo "Vendored $DST/ from ${repo}@${tag} (${got_sha:0:12}); commit it with ${LOCK}."
    ;;
  *)
    echo "usage: $0 [--check]" >&2
    exit 2
    ;;
esac
