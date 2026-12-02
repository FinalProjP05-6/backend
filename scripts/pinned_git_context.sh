#!/usr/bin/env bash
# Build a minimal, reproducible git repository holding only the commit that uv.lock pins for a
# private git dependency (document-ai, decision-ai). Release passes it to `docker build` as a named
# build context, and the Dockerfile points uv at it with `url.file:///<name>.insteadOf`.
#
# Why: BuildKit puts the contents of a bind-mounted build context into the cache key of the RUN that
# mounts it. A normal clone changes on every run (.git/index timestamps, FETCH_HEAD, new commits on
# main), so `uv sync` never hit the cache and the whole dependency layer was rebuilt and re-shipped
# every Release (#78). The repository written here depends only on the pinned commit, so the cache
# holds until uv.lock moves the pin.
#
# usage: scripts/pinned_git_context.sh rev <package>                    print the pinned commit
#        scripts/pinned_git_context.sh build <package> <source> <out>   write the bare repo to <out>
#   <package>  uv.lock package name, e.g. skala-document-ai
#   <source>   any local clone that contains the pinned commit (a depth-1 checkout of it is enough)
set -euo pipefail

lock_rev() {
  python3 - "$1" <<'PY'
import sys, tomllib
name = sys.argv[1]
with open("uv.lock", "rb") as f:
    lock = tomllib.load(f)
for pkg in lock.get("package", []):
    git = pkg.get("source", {}).get("git") if pkg.get("name") == name else None
    if git:
        rev = git.rpartition("#")[2]
        if len(rev) == 40:
            print(rev)
            sys.exit(0)
sys.exit(f"uv.lock has no git source with a resolved commit for {name}")
PY
}

cmd=${1:-}
case "$cmd" in
  rev)
    [[ $# -eq 2 ]] || { echo "usage: $0 rev <package>" >&2; exit 2; }
    lock_rev "$2"
    ;;
  build)
    [[ $# -eq 4 ]] || { echo "usage: $0 build <package> <source> <out>" >&2; exit 2; }
    rev=$(lock_rev "$2")
    src=$(cd "$3" && pwd)
    out=$4
    git -C "$src" cat-file -e "${rev}^{commit}" 2>/dev/null \
      || { echo "$src does not contain $2 commit $rev pinned in uv.lock" >&2; exit 1; }

    rm -rf "$out"
    git init -q --bare "$out"
    # Sample hooks, description and info/exclude are not needed to fetch from this repository.
    rm -rf "$out/hooks" "$out/description" "$out/info"
    # Loose objects instead of a received pack: same commit -> same files.
    git -C "$out" -c fetch.unpackLimit=2147483647 \
      fetch -q --no-tags --depth=1 "file://$src" "$rev:refs/heads/pinned"
    git -C "$out" symbolic-ref HEAD refs/heads/pinned
    rm -f "$out/FETCH_HEAD"

    if find "$out/objects/pack" -type f | grep -q .; then
      echo "expected loose objects only in $out/objects/pack" >&2
      exit 1
    fi
    # Printed so two Release logs can be compared: equal fingerprint -> the build cache can hit.
    fingerprint=$(cd "$out" && find . -type f | LC_ALL=C sort | xargs sha256sum | sha256sum | cut -c1-16)
    echo "$2 ${rev:0:7} -> $out (fingerprint $fingerprint)"
    ;;
  *)
    echo "usage: $0 rev <package> | build <package> <source> <out>" >&2
    exit 2
    ;;
esac
