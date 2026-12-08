#!/usr/bin/env python3
"""
reanchor_names — make synthesis sentence 1 name the product the way its title does.

Why (2026-12-08): 42 published cards (41 lenses, 1 drone) opened their summary
with the factory's raw label under a correct title:

    title:      Canon EF 70-200mm f/4L USM
    sentence 1: Synthesized from 4 reviewer sources for Canon 70 200mm f4.

synthesize.py writes sentence 1 from the build label; the reader-facing name is
resolved later by the identity merge. phantom-ops assemble_card now re-anchors
at build time (_reanchor_product_name), so new builds are right. This tool fixes
the cards already published. rename_cards could not: it swaps sentence 1 only
when it names the card's OLD display name, and these name the build label.

One fix = the synthesis sentence + the export re-derived by phantom-ops
card_export (the same two writes rename_cards makes, minus the spine, whose name
is already right). Nothing in `freshness` moves: the analysis is unchanged, only
how the paragraph names the product.

FAIL CLOSED, per card (reported, nothing written) when:
  - card_export does not reproduce the card's CURRENT export exactly;
  - the label survives anywhere in identity/synthesis/export after the edit.

Usage (on the box, as askmaddi, from /opt/askmaddi-prod):
  python3 tools/reanchor_names.py            # dry run
  python3 tools/reanchor_names.py --apply

py3.9-safe, stdlib only.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import rename_cards as RC  # noqa: E402  (load_card_export, _strings, write_card_atomic)

ANCHOR = re.compile(r"^Synthesized from (\d+) reviewer (?:sources?) for (.+?)\.(?=\s|$)")


def plan_card(card, build_export):
    """Return (status, label, new_card). status: ok | clean | refused."""
    ident = card.get("identity") or {}
    name = (ident.get("display_name") or "").strip()
    syn = card.get("synthesis") or {}
    para = syn.get("consensus_paragraph") or ""
    m = ANCHOR.match(para)
    if not (m and name) or m.group(2) == name:
        return "clean", "", None
    label = m.group(2)

    export = card.get("export")
    slug = card.get("card_id")
    if export is not None:
        rebuilt = build_export(card, slug=slug)
        if {k: export.get(k) for k in rebuilt} != rebuilt:
            return "refused", label, None

    out = copy.deepcopy(card)
    n = int(m.group(1))
    out["synthesis"]["consensus_paragraph"] = RC._anchor(n, name) + para[m.end():]
    if export is not None:
        out["export"] = dict(export)
        out["export"].update(build_export(out, slug=slug))
    owned = [out["identity"]["display_name"],
             out["synthesis"]["consensus_paragraph"], out.get("export")]
    if any(label in s.replace(name, "") for s in RC._strings(owned)):
        return "refused", label, None
    return "ok", label, out


def run(cards_dir, agg_dir, apply=False, out=sys.stdout):
    build_export = RC.load_card_export(agg_dir)
    counts = {"ok": 0, "clean": 0, "refused": 0, "written": 0}
    for path in sorted(Path(cards_dir).glob("*.json")):
        card = json.loads(path.read_text(encoding="utf-8"))
        status, label, new_card = plan_card(card, build_export)
        counts[status] += 1
        if status == "clean":
            continue
        name = (card.get("identity") or {}).get("display_name")
        line = f"{status:<8} {card.get('card_id', path.stem):<44} {label!r} -> {name!r}"
        if status == "refused":
            line += "   [export not reproducible or label survives; nothing written]"
        if status == "ok" and apply:
            RC.write_card_atomic(path, new_card)
            counts["written"] += 1
            line += "   [written]"
        print(line, file=out)
    mode = "APPLIED" if apply else "DRY RUN (nothing written; add --apply)"
    print(f"\n{mode}: {counts['ok']} ok, {counts['clean']} already clean, "
          f"{counts['refused']} refused, {counts['written']} written", file=out)
    return counts


def main(argv=None):
    ap = argparse.ArgumentParser(description="Name the product in synthesis sentence 1 by its title.")
    ap.add_argument("--cards-dir", default=str(REPO / "data" / "cards"))
    ap.add_argument("--agg", default=os.environ.get("ASKMADDI_AGG", RC.DEFAULT_AGG),
                    help="phantom-ops aggregator-build dir (for card_export.py)")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    c = run(a.cards_dir, a.agg, apply=a.apply)
    return 1 if c["refused"] else 0


if __name__ == "__main__":
    sys.exit(main())
