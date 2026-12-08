#!/usr/bin/env python3
"""
derive_body_types — propose a body type for every camera-body card, from evidence.

Why (2026-12-08): no body type was ever recorded. The "mirrorless" on every body
card came from phantom-ops EBAY_SUBCATEGORY_MAP, which maps eBay's generic
"Digital Cameras" category (31388) to 'mirrorless' because its six seed cameras
happened to be mirrorless. 110 of 118 bodies sit in 31388, DSLRs and compacts
included. Lee ruled the reader-facing vocabulary on 2026-12-08:

    Mirrorless · DSLR · Compact · Film · Medium format

EVIDENCE, strongest first
  1. eBay category 15230 ("Film Cameras") on the spine        -> Film, always
  2. eBay "Type" item specific, from probe_ebay_aspects --dump (catalog aspect
     preferred over the seller-entered item aspect)            -> normalized
  3. The Adorama feed title for the card's GTIN ("... Mirrorless Camera",
     "... DSLR Camera", "... Digital Camera")                   -> cross-check

A row is AUTO when the evidence gives one type and nothing contradicts it.
It is REVIEW when the sources disagree, the eBay value is junk or ambiguous
("SLR" outside the film category, "Interchangeable Lens Camera"), or there is
no evidence at all. Nothing is written to the spine or to any card: this tool
prints the review list and writes the full plan for the apply step.

Usage (on the box as root, after the probe loop has written /tmp/asp-*.json):
  python3 /opt/askmaddi-prod/tools/derive_body_types.py

py3.9-safe, stdlib only.
"""

from __future__ import annotations

import argparse
import collections
import glob
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent

LABELS = ("Mirrorless", "DSLR", "Compact", "Film", "Medium format")
FILM_CATEGORY = "15230"

# eBay "Type" values seen on the 2026-12-08 probe of all 116 linked bodies,
# lowercased. Anything absent here is UNKNOWN and goes to review.
EBAY_TYPE = {
    "mirrorless interchangeable lens": "Mirrorless",
    "mirrorless interchangeable lens camera": "Mirrorless",
    "mirrorless camera": "Mirrorless",
    "mirrorless cameras": "Mirrorless",
    "mirrorless digital camera": "Mirrorless",
    "mirroless": "Mirrorless",
    "digital slr": "DSLR",
    "digital slr dslr camera": "DSLR",
    "dslr": "DSLR",
    "compact": "Compact",
    "point & shoot": "Compact",
    "digital camera": "Compact",
    "bridge": "Compact",
    "compact digital camera": "Compact",
    "camera; compact": "Compact",
    "digital point-and-shoot camera": "Compact",
    "medium format": "Medium format",
}
# Real values that do not settle the type on their own.
EBAY_AMBIGUOUS = {"slr", "interchangeable lens camera"}


def adorama_type(title):
    t = (title or "").lower()
    if "mirrorless" in t:
        return "Mirrorless"
    if re.search(r"\bdslr\b|\bslr\b", t):
        return "DSLR"
    if "medium format" in t:
        return "Medium format"
    if re.search(r"\bdigital camera\b", t):
        return "Compact"
    return None


def ebay_type_value(rec):
    """The probe's Type value: catalog aspect first, then the item aspect."""
    for group in ("catalog_keys", "item_keys"):
        for k in (rec or {}).get(group) or []:
            if str(k.get("key", "")).strip().lower() == "type":
                return str(k.get("value", "")).strip()
    return None


def _canon(g):
    return "".join(ch for ch in str(g or "") if ch.isdigit()).lstrip("0")


def decide(ebay_cat, ebay_value, adorama_title):
    """Return (type or None, status, why)."""
    if str(ebay_cat or "") == FILM_CATEGORY:
        return "Film", "auto", "eBay category 15230 (Film Cameras)"
    ev = (ebay_value or "").strip().lower()
    e = EBAY_TYPE.get(ev)
    a = adorama_type(adorama_title)
    if e and a and e != a:
        return None, "review", f"eBay says {e}, Adorama title says {a}"
    if e:
        return e, "auto", "eBay Type" + (" + Adorama title" if a else "")
    if a and not ev:
        return a, "auto", "Adorama title (no eBay Type)"
    if ev in EBAY_AMBIGUOUS:
        why = f"eBay Type {ebay_value!r} is ambiguous"
        return None, "review", why + (f"; Adorama title says {a}" if a else "")
    if ev:
        why = f"eBay Type {ebay_value!r} is not a camera type"
        return None, "review", why + (f"; Adorama title says {a}" if a else "")
    return None, "review", "no evidence (dead or no eBay listing, not in the Adorama feed)"


def latest_snapshot(feed_dir):
    snaps = sorted(glob.glob(str(Path(feed_dir) / "20*.jsonl")))
    return snaps[-1] if snaps else None


def run(cards_dir, spine_path, dumps_glob, feed_dir, plan_out, out=sys.stdout):
    spine = json.loads(Path(spine_path).read_text(encoding="utf-8")).get("skus", {})
    bodies = {}
    for f in sorted(Path(cards_dir).glob("*.json")):
        c = json.loads(f.read_text(encoding="utf-8"))
        if (c.get("identity") or {}).get("category") == "body":
            bodies[c["card_id"]] = c
    probe = {}
    for f in glob.glob(dumps_glob):
        probe.update(json.loads(Path(f).read_text(encoding="utf-8")))

    want = {}
    for s in bodies:
        g = _canon((spine.get(s) or {}).get("gtin"))
        if g:
            want[g] = s
    titles = {}
    snap = latest_snapshot(feed_dir) if feed_dir else None
    if snap:
        with open(snap, encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                s = want.get(_canon(r.get("gtin")))
                if s and s not in titles:
                    titles[s] = r.get("model")

    rows = []
    for s in sorted(bodies):
        entry = spine.get(s) or {}
        cat = (entry.get("marketplace_categories") or {}).get("ebay_category_id") or ""
        rec = probe.get(s)
        ev = ebay_type_value(rec)
        t, status, why = decide(cat, ev, titles.get(s))
        rows.append({"slug": s, "name": (bodies[s].get("identity") or {}).get("display_name"),
                     "proposed": t, "status": status, "why": why,
                     "ebay_category": cat, "ebay_type": ev,
                     "ebay_probe": (rec or {}).get("verdict") or ("not probed" if rec is None else None),
                     "adorama_title": titles.get(s)})

    auto = [r for r in rows if r["status"] == "auto"]
    review = [r for r in rows if r["status"] == "review"]
    counts = collections.Counter(r["proposed"] for r in auto)
    print(f"bodies {len(rows)} | probe records {len(probe)} | feed snapshot "
          f"{snap or 'none'} ({len(titles)} titles) | AUTO {len(auto)} | REVIEW {len(review)}",
          file=out)
    print("AUTO by type: " + ", ".join(f"{k} {counts[k]}" for k in LABELS if counts[k]), file=out)
    print("\nREVIEW (type each one's answer; blank = leave untyped):", file=out)
    for r in review:
        print(f"  {r['slug']:34} {r['name'] or '':40} | {r['why']}", file=out)
    print("\nAUTO rows (for a glance; full detail in the plan file):", file=out)
    for lab in LABELS:
        names = [r["name"] or r["slug"] for r in auto if r["proposed"] == lab]
        if names:
            print(f"  {lab}: " + ", ".join(names), file=out)
    if plan_out:
        Path(plan_out).write_text(json.dumps({"labels": list(LABELS), "rows": rows},
                                             indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"\nplan -> {plan_out}", file=out)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description="Propose body types from eBay + Adorama evidence.")
    ap.add_argument("--cards-dir", default=str(REPO / "data" / "cards"))
    ap.add_argument("--spine", default=str(REPO / "data" / "skus.json"))
    ap.add_argument("--dumps", default="/tmp/asp-*.json")
    ap.add_argument("--feed-dir", default="/home/phantomops/feed-snapshots/adorama")
    ap.add_argument("--plan-out", default="/tmp/body-types-plan.json")
    a = ap.parse_args(argv)
    run(a.cards_dir, a.spine, a.dumps, a.feed_dir, a.plan_out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
