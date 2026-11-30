import collections
import json
import sys
from pathlib import Path

LINES = Path(sys.argv[1]).read_text().splitlines()

tot = collections.Counter()
hit = collections.Counter()
extra = collections.defaultdict(collections.Counter)
for line in LINES:
    if "M783 " not in line:
        continue
    d = json.loads(line.split("M783 ", 1)[1])
    t = d["tag"]
    tot[t] += 1
    hit[t] += bool(d["hit"])
    if d.get("setupFailed"):
        extra[t]["setupFailed"] += 1
    for k in ("acted", "toast", "picked", "refusalShown", "importToast"):
        if k in d:
            extra[t][k] += bool(d[k])
    if t == "case3" and "putsInWindow" in d:
        extra[t]["coalesced(2 PUTs)"] += d["putsInWindow"] == 2
        if d.get("note"):
            extra[t][d["note"]] += 1
for t in sorted(tot):
    print(t, f"hits {hit[t]}/{tot[t]}", dict(extra[t]))
for line in LINES:
    if line.startswith("WALL_SECONDS") or " passed" in line or " failed" in line:
        print(line.strip())
