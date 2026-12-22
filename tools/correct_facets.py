#!/usr/bin/env python3
"""
correct_facets — apply a reviewed plan of facet corrections to the spine.

The facet decides the build: which extraction vocabulary a card's reviews are
read with and which category it publishes under (2026-12-01 ruling: the spine
facet decides build category). A wrong facet therefore needs two steps:
  1. this tool  — skus_registry.correct_facet (compare-and-swap on `old`, with a
                  facet_provenance receipt carried across listing rotations);
  2. tools/requeue_rebuild.py --slug ... (as phantomops) — re-extract the cached
                  evidence with the right vocabulary (zero fetch), then approve
                  the rebuilt card at /admin/publish.
The live card keeps serving until step 2's rebuild is published.

Usage (on the box, as askmaddi, from /opt/askmaddi-prod):
  python3 tools/correct_facets.py tools/rename_plans/2026-12-08-facets.json
  python3 tools/correct_facets.py tools/rename_plans/2026-12-08-facets.json --apply

py3.9-safe, stdlib only.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "gateway"))
import skus_registry  # noqa: E402


def run(plan_path, spine_path, apply=False, out=sys.stdout):
    rows = json.loads(Path(plan_path).read_text(encoding="utf-8"))["corrections"]
    bad = [r for r in rows if r["new"] not in skus_registry.FACETS]
    if bad:
        print(f"REFUSED: unknown facet(s) {[r['new'] for r in bad]}", file=out)
        return None
    skus = skus_registry.load_registry(spine_path).get("skus", {})
    counts = {"ok": 0, "already": 0, "refused": 0, "written": 0}
    todo = []
    for r in rows:
        e = skus.get(r["slug"])
        cur = skus_registry.get_facet(e) if e else None
        if e is None:
            status, why = "refused", "no spine entry"
        elif cur == r["new"]:
            status, why = "already", ""
        elif cur != r["old"]:
            status, why = "refused", f"facet is {cur!r}, reviewed {r['old']!r}"
        elif skus_registry.contamination_dead_end(
                e.get("contamination_key") or r["slug"], e.get("vendor"), r["new"]):
            status, why = "refused", "no contamination entry for it, its brand or its category"
        else:
            status, why = "ok", ""
        counts[status] += 1
        line = f"{status:<8} {r['slug']:36} {r['old']} -> {r['new']}"
        if why:
            line += f"   [{why}]"
        if status == "ok" and apply:
            res = skus_registry.correct_facet(
                r["slug"], r["new"], {"reason": r["reason"], "plan": Path(plan_path).name},
                expect_facet=r["old"], path=spine_path)
            line += f"   [{res}]"
            if res == "corrected":
                counts["written"] += 1
        if status in ("ok", "already"):
            todo.append(r["slug"])
        print(line, file=out)
    mode = "APPLIED" if apply else "DRY RUN (nothing written; add --apply)"
    print(f"\n{mode}: {counts['ok']} ok, {counts['already']} already, "
          f"{counts['refused']} refused, {counts['written']} written", file=out)
    if todo:
        slugs = " ".join(f"--slug {s}" for s in todo)
        print("next, re-extract with the corrected vocabulary (zero fetch; run as "
              "phantomops, which owns the work queue; dry run first):", file=out)
        print(f"  sudo -u phantomops python3 tools/requeue_rebuild.py {slugs}", file=out)
    return counts


def main(argv=None):
    ap = argparse.ArgumentParser(description="Apply reviewed facet corrections.")
    ap.add_argument("plan")
    ap.add_argument("--spine", default=str(REPO / "data" / "skus.json"))
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    c = run(a.plan, a.spine, apply=a.apply)
    return 2 if c is None else (1 if c["refused"] else 0)


if __name__ == "__main__":
    sys.exit(main())
