#!/usr/bin/env python3
"""
refresh_designation_facts — re-read name-sourced lens specs on published cards.

Why (2026-12-08): every published zoom (52 cards) showed its focal length as
the long end only ("200 mm" on the Canon EF 70-200mm f/4L USM), and 10 showed
half of a variable aperture ("f/3.5" for f/3.5-5.6). The designation source
read the factory's slug-shaped spine `model` ("70 200mm f4"), which drops the
zoom dash and the aperture range. phantom-ops fact_pipeline now reads the
curated name (overrides.display_name, Lee-reviewed) and understands the slug
form, so new builds are right. This tool re-reads the cards already published.

Scope is deliberately narrow: ONLY slots whose provenance source is
`designation` are touched. A value from a manufacturer page, Wikidata or the
curated tier is never overwritten by a reading of a name. The reader is the
phantom-ops designation module itself, loaded by file path (same pattern as
rename_cards' card_export), so this cannot drift from the pipeline. Nothing in
`freshness` moves; facts carry their own provenance.

A slot is refused (reported, nothing written for the card) when the new
reading is EMPTY where a value existed: losing a spec is not a correction.

Usage (on the box, as askmaddi, from /opt/askmaddi-prod):
  python3 tools/refresh_designation_facts.py            # dry run
  python3 tools/refresh_designation_facts.py --apply

py3.9-safe, stdlib only.
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import sys
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import rename_cards as RC  # noqa: E402  (DEFAULT_AGG, write_card_atomic)

SLOTS = ("focal_length_mm", "max_aperture")


def load_designation(agg_dir):
    """facts_from_designation from phantom-ops, by file path. designation.py
    imports `.structured_data`, so a throwaway package carries both."""
    pkg_dir = Path(agg_dir) / "fact_pipeline"
    pkg = types.ModuleType("_maddi_fp")
    pkg.__path__ = [str(pkg_dir)]
    sys.modules["_maddi_fp"] = pkg
    for name in ("structured_data", "designation"):
        spec = importlib.util.spec_from_file_location(
            f"_maddi_fp.{name}", str(pkg_dir / f"{name}.py"))
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load {name} from {pkg_dir}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[f"_maddi_fp.{name}"] = mod
        spec.loader.exec_module(mod)
    return sys.modules["_maddi_fp.designation"].facts_from_designation


def plan_card(card, spine_entry, read):
    """Return (status, changes, new_card). status: ok | clean | refused."""
    facts = card.get("facts") or {}
    specs, prov = facts.get("specs") or {}, facts.get("provenance") or {}
    owned = [s for s in SLOTS if (prov.get(f"specs.{s}") or {}).get("source") == "designation"]
    if not owned:
        return "clean", [], None
    entry = spine_entry or {}
    curated = (entry.get("overrides") or {}).get("display_name")
    key, text = ("display_name", curated) if curated else ("model", entry.get("model"))
    cat = (card.get("identity") or {}).get("category") or entry.get("category")
    fresh = read(text, cat, key=key).specs
    out, changes = copy.deepcopy(card), []
    for s in owned:
        old = (specs.get(s) or {}).get("value")
        new = (fresh.get(s) or {}).get("value")
        if new is None:
            return "refused", [(s, old, None)], None
        if new != old:
            out["facts"]["specs"][s]["value"] = new
            out["facts"]["provenance"][f"specs.{s}"].setdefault("extraction", {})["key"] = key
            changes.append((s, old, new))
    return ("ok" if changes else "clean"), changes, (out if changes else None)


def run(cards_dir, spine_path, agg_dir, apply=False, out=sys.stdout):
    read = load_designation(agg_dir)
    skus = json.loads(Path(spine_path).read_text(encoding="utf-8")).get("skus", {})
    counts = {"ok": 0, "clean": 0, "refused": 0, "written": 0}
    for path in sorted(Path(cards_dir).glob("*.json")):
        card = json.loads(path.read_text(encoding="utf-8"))
        cid = card.get("card_id", path.stem)
        status, changes, new_card = plan_card(card, skus.get(cid), read)
        counts[status] += 1
        if status == "clean":
            continue
        desc = "; ".join(f"{s} {o!r} -> {n!r}" for s, o, n in changes)
        line = f"{status:<8} {cid:<40} {desc}"
        if status == "refused":
            line += "   [new reading empty; nothing written]"
        if status == "ok" and apply:
            RC.write_card_atomic(path, new_card)
            counts["written"] += 1
            line += "   [written]"
        print(line, file=out)
    mode = "APPLIED" if apply else "DRY RUN (nothing written; add --apply)"
    print(f"\n{mode}: {counts['ok']} ok, {counts['clean']} unchanged, "
          f"{counts['refused']} refused, {counts['written']} written", file=out)
    return counts


def main(argv=None):
    ap = argparse.ArgumentParser(description="Re-read name-sourced lens specs on published cards.")
    ap.add_argument("--cards-dir", default=str(REPO / "data" / "cards"))
    ap.add_argument("--spine", default=str(REPO / "data" / "skus.json"))
    ap.add_argument("--agg", default=os.environ.get("ASKMADDI_AGG", RC.DEFAULT_AGG),
                    help="phantom-ops aggregator-build dir (for fact_pipeline/designation.py)")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    c = run(a.cards_dir, a.spine, a.agg, apply=a.apply)
    return 1 if c["refused"] else 0


if __name__ == "__main__":
    sys.exit(main())
