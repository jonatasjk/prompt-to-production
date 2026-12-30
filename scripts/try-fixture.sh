#!/bin/sh
# Run ptp with real agents on a sample project. Nothing leaves this machine.
# Usage: scripts/try-fixture.sh python-api|node-web [work-dir]
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
fixture="$root/fixtures/$1"
work=${2:-$(mktemp -d)}
mkdir -p "$work"
work=$(cd "$work" && pwd)

git init -q --bare -b main "$work/origin.git"
git clone -q "$work/origin.git" "$work/repo" 2>/dev/null
# Copy what Git would track, so local installs aren't included.
(cd "$fixture" && git ls-files -z --cached --others --exclude-standard | xargs -0 tar cf -) |
  tar xf - -C "$work/repo"
rm -r "$work/repo/tickets"
cd "$work/repo"
git add -A
git commit -qm "Start from the $1 sample"
git push -q origin HEAD:main

echo "Repo: $work/repo"
for ticket in "$fixture"/tickets/*.md; do
  uv run --project "$root" ptp run "$ticket" --repo "$work/repo" --no-pr
done
