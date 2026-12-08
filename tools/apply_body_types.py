#!/usr/bin/env python3
"""
apply_body_types — write the reviewed body type onto the spine and the cards.

Inputs (2026-12-08 run):
  --plan      /tmp/body-types-plan.json   from tools/derive_body_types.py
  --reviewed  tools/body_type_plans/2026-12-08-reviewed.json   (Lee's rulings)

The final type for a body is Lee's ruling when he made one (a null ruling means
"leave untyped"), else the derived type when the plan marked it AUTO. A REVIEW
row with no ruling is left untyped. Rulings WIN: five AUTO rows on 12-08 were
wrong (all from seller-entered eBay aspects) and the rulings correct them.

One write = the same two writes rename_cards makes:
  1. spine  skus_registry.set_override(slug, 'body_type', value). `overrides` is
            the authored card-identity layer, carried across listing rotations
            by _merge_enrichment, so a later rebuild re-reads it.
  2. card   identity.body_type, so the type shows at the next site build
            without waiting for a rebuild. Nothing else in the card moves.

Refuses a value outside the ruled vocabulary. Dry-run by default.

Usage (on the box, as askmaddi, from /opt/askmaddi-prod):
  python3 tools/apply_body_types.py --plan /tmp/body-types-plan.json
  python3 tools/apply_body_types.py --plan /tmp/body-types-plan.json --apply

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
sys.path.insert(0, str(HERE))
import skus_registry  # noqa: E402
import rename_cards as RC  # noqa: E402  (write_card_atomic)

LABELS = ("Mirrorless", "DSLR", "Compact", "Film", "Medium format")
DEFAULT_REVIEWED = HERE / "body_type_plans" / "2026-12-08-reviewed.json"


def final_types(plan_rows, rulings):
    """{slug: (value or None, source)} for every body in the plan."""
    out = {}
    for r in plan_rows:
        s = r["slug"]
        if s in rulings:
            out[s] = (rulings[s], "ruling")
        elif r.get("status") == "auto" and r.get("proposed"):
            out[s] = (r["proposed"], "derived")
        else:
            out[s] = (None, "unreviewed")
    for s, v in rulings.items():
        out.setdefault(s, (v, "ruling"))
    return out


def run(plan_path, reviewed_path, cards_dir, spine_path, apply=False, out=sys.stdout):
    rows = json.loads(Path(plan_path).read_text(encoding="utf-8"))["rows"]
    rulings = json.loads(Path(reviewed_path).read_text(encoding="utf-8"))["rulings"]
    bad = {s: v for s, v in rulings.items() if v is not None and v not in LABELS}
    bad.update({r["slug"]: r["proposed"] for r in rows
                if r.get("proposed") is not None and r["proposed"] not in LABELS})
    if bad:
        print(f"REFUSED: values outside {LABELS}: {bad}", file=out)
        return None
    skus = skus_registry.load_registry(spine_path).get("skus", {})
    counts = {"write": 0, "already": 0, "untyped": 0, "missing": 0, "written": 0}
    by_type = {}
    for slug, (value, source) in sorted(final_types(rows, rulings).items()):
        path = Path(cards_dir) / f"{slug}.json"
        if value is None:
            counts["untyped"] += 1
            print(f"untyped  {slug:36} ({source})", file=out)
            continue
        if slug not in skus or not path.exists():
            counts["missing"] += 1
            print(f"MISSING  {slug:36} no spine entry or card file", file=out)
            continue
        card = json.loads(path.read_text(encoding="utf-8"))
        spine_has = (skus[slug].get("overrides") or {}).get("body_type")
        card_has = (card.get("identity") or {}).get("body_type")
        by_type[value] = by_type.get(value, 0) + 1
        if spine_has == value and card_has == value:
            counts["already"] += 1
            continue
        counts["write"] += 1
        line = f"write    {slug:36} {value:14} ({source})"
        if apply:
            r = skus_registry.set_override(slug, "body_type", value, path=spine_path)
            if r not in ("written", "no-op"):
                line += f"   [spine: {r}; card NOT written]"
            else:
                card.setdefault("identity", {})["body_type"] = value
                RC.write_card_atomic(path, card)
                counts["written"] += 1
                line += "   [written]"
        print(line, file=out)
    mode = "APPLIED" if apply else "DRY RUN (nothing written; add --apply)"
    print(f"\n{mode}: {counts['write']} to write, {counts['already']} already, "
          f"{counts['untyped']} untyped, {counts['missing']} missing, "
          f"{counts['written']} written", file=out)
    print("by type: " + ", ".join(f"{k} {by_type.get(k, 0)}" for k in LABELS), file=out)
    return counts


def main(argv=None):
    ap = argparse.ArgumentParser(description="Apply reviewed body types to spine and cards.")
    ap.add_argument("--plan", required=True)
    ap.add_argument("--reviewed", default=str(DEFAULT_REVIEWED))
    ap.add_argument("--cards-dir", default=str(REPO / "data" / "cards"))
    ap.add_argument("--spine", default=str(REPO / "data" / "skus.json"))
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    c = run(a.plan, a.reviewed, a.cards_dir, a.spine, apply=a.apply)
    return 2 if c is None else (1 if c["missing"] else 0)


if __name__ == "__main__":
    sys.exit(main())
