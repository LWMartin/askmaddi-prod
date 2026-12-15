#!/usr/bin/env python3
"""stamp_ref_polarity.py — backfill each sentiment quote's praise/complaint label
(`polarity`) onto published cards, from the claims corpora the box already keeps.

WHY. The reviewer classifier labels every claim pos / neu / neg, but until
phantom-ops c5e6a9660fc (2026-12-14) the label was dropped when the card's quote
refs were built. So a card knows an axis is 35% negative but not WHICH of its
quotes are the complaints, and the one card-face quote is chosen blind to side.
New builds now carry the field; this fills it in for cards already published.

NO FETCHING. Everything comes from /var/lib/askmaddi-cards/<slug>/
classifier_corpus.json, written by the build that produced the card.

MATCHED BY CONTENT, NOT BY FOLDER NAME. A card does not record its build folder,
names have been renamed, and a folder can hold a newer UNPUBLISHED rebuild
(see the 7/28 "directory mtime is not build time" lesson). So an axis is stamped
only when its quotes RECONSTRUCT from a corpus exactly:
  1. every ref (source_id, quote) on the axis is found among that corpus's
     claims on the same topic, one corpus claim per ref, in order; and
  2. the labels found tally EXACTLY to the counts the card already shows
     (pos / neu / neg).
Any corpus whose source set covers the card is a candidate. If no candidate
reconstructs an axis, or two reconstruct it with different labels, that axis is
left untouched and reported. A partial answer is never written.

TWO STEPS, two users (the corpora belong to phantomops, the cards to askmaddi):

  sudo -u phantomops python3 tools/stamp_ref_polarity.py plan \\
      --corpora /var/lib/askmaddi-cards --cards /opt/askmaddi-prod/data/cards \\
      --out /tmp/ref_polarity_plan.json

  sudo -u askmaddi bash -c 'cd /opt/askmaddi-prod && /usr/bin/python3 \\
      tools/stamp_ref_polarity.py apply --plan /tmp/ref_polarity_plan.json \\
      --cards data/cards --apply'

`apply` without --apply only reports. With it, a card is written only if its
bytes are unchanged since the plan (sha256), only `polarity` keys are added, and
each file keeps its own trailing-newline convention.
"""
import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

POLARITIES = ("pos", "neu", "neg")
CORPUS_NAME = "classifier_corpus.json"
PLAN_VERSION = 1

# Port of phantom-ops aggregator normalize._clamp_quote (QUOTE_EXCERPT_MAX_CHARS
# = 300). The two repos cannot import each other; test_stamp_ref_polarity pins
# the behaviour. A card's quote_excerpt IS this function of the claim's quote.
QUOTE_EXCERPT_MAX_CHARS = 300


def clamp_quote(quote, limit=QUOTE_EXCERPT_MAX_CHARS):
    q = (quote or "").strip()
    if len(q) <= limit:
        return q
    return q[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def card_axes(card):
    return (card.get("lead_axes") or []) + (card.get("detail_axes") or [])


def axis_refs(axis):
    return ((axis.get("sentiment") or {}).get("sources")) or []


def axis_counts(axis):
    s = axis.get("sentiment") or {}
    return {p: int(s.get(p, 0) or 0) for p in POLARITIES}


# ── corpus side ──────────────────────────────────────────────────────────────

class Corpus:
    """One build's claims, indexed (topic, source_id, clamped quote) -> labels
    in corpus order, which is the order aggregate_sentiment built the refs."""

    def __init__(self, name, data):
        self.name = name
        self.index = defaultdict(list)
        self.source_ids = set()
        for src in data.get("sources") or []:
            sid = src.get("source_id") or ""
            self.source_ids.add(sid)
            for c in src.get("claims") or []:
                pol = c.get("polarity")
                if pol not in POLARITIES:
                    continue  # measurement-only claims never became refs
                key = (c.get("topic") or "", sid, clamp_quote(c.get("quote", "")))
                self.index[key].append(pol)

    def reconstruct(self, axis_id, refs, counts):
        """Labels for `refs` in order, or None unless the reconstruction is
        complete AND tallies exactly to `counts`."""
        used = Counter()
        out = []
        for r in refs:
            key = (axis_id, r.get("source_id") or "", r.get("quote_excerpt") or "")
            labels = self.index.get(key) or []
            k = used[key]
            if k >= len(labels):
                return None
            out.append(labels[k])
            used[key] += 1
        tally = Counter(out)
        if any(tally.get(p, 0) != counts[p] for p in POLARITIES):
            return None
        return out


def load_corpora(root):
    corpora, unreadable = [], []
    for f in sorted(Path(root).glob(f"*/{CORPUS_NAME}")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            unreadable.append(f.parent.name)
            continue
        corpora.append(Corpus(f.parent.name, data))
    return corpora, unreadable


# ── plan ─────────────────────────────────────────────────────────────────────

def plan_card(card, corpora):
    """-> (axes: {axis_id: [labels]}, report: {axis_id: reason})."""
    card_id = card.get("card_id") or ""
    sids = {r.get("source_id") or "" for a in card_axes(card) for r in axis_refs(a)}
    # Same-named folder first (the common case), then any covering corpus.
    cands = sorted((c for c in corpora if sids <= c.source_ids),
                   key=lambda c: (c.name != card_id, c.name))
    axes, report = {}, {}
    for axis in card_axes(card):
        aid = axis.get("axis_id") or ""
        refs = axis_refs(axis)
        if not refs:
            continue
        if all(r.get("polarity") in POLARITIES for r in refs):
            report[aid] = "already-stamped"
            continue
        found = {}
        for c in cands:
            labels = c.reconstruct(aid, refs, axis_counts(axis))
            if labels is not None:
                found.setdefault(tuple(labels), []).append(c.name)
        if len(found) == 1:
            axes[aid] = list(next(iter(found)))
        elif not found:
            report[aid] = "no-reconstruction" if cands else "no-covering-corpus"
        else:
            report[aid] = "ambiguous"
    return axes, report


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def build_plan(cards_dir, corpora_dir):
    corpora, unreadable = load_corpora(corpora_dir)
    plan = {"version": PLAN_VERSION, "cards": {}, "unreadable_corpora": unreadable}
    reasons = Counter()
    stats = Counter()
    for f in sorted(Path(cards_dir).glob("*.json")):
        raw = f.read_bytes()
        card = json.loads(raw.decode("utf-8"))
        axes, report = plan_card(card, corpora)
        reasons.update(report.values())
        stats["cards"] += 1
        stats["axes_stampable"] += len(axes)
        if axes:
            stats["cards_with_stamps"] += 1
            plan["cards"][f.name] = {"sha256": sha256_bytes(raw), "axes": axes,
                                     "skipped": report}
        elif report:
            plan["cards"][f.name] = {"sha256": sha256_bytes(raw), "axes": {},
                                     "skipped": report}
    plan["summary"] = {**stats, "corpora": len(corpora),
                       "skipped_by_reason": dict(reasons)}
    return plan


# ── apply ────────────────────────────────────────────────────────────────────

def _strip_polarity(card):
    """The card with every sentiment-ref `polarity` removed. Walks the card on
    its own rather than through card_axes/axis_refs, so the after-check in
    stamp_card shares no code with the stamping it is checking."""
    c = json.loads(json.dumps(card))
    for key in ("lead_axes", "detail_axes"):
        for a in c.get(key) or []:
            for r in ((a.get("sentiment") or {}).get("sources") or []):
                r.pop("polarity", None)
    return c


def stamp_card(raw, entry):
    """-> new bytes, or raises ValueError naming why the card was refused."""
    if sha256_bytes(raw) != entry["sha256"]:
        raise ValueError("card changed since the plan")
    text = raw.decode("utf-8")
    card = json.loads(text)
    by_id = {a.get("axis_id") or "": a for a in card_axes(card)}
    for aid, labels in entry["axes"].items():
        axis = by_id.get(aid)
        if axis is None:
            raise ValueError(f"axis {aid} missing")
        refs = axis_refs(axis)
        if len(refs) != len(labels):
            raise ValueError(f"axis {aid}: ref count differs from plan")
        tally = Counter(labels)
        counts = axis_counts(axis)
        if any(tally.get(p, 0) != counts[p] for p in POLARITIES):
            raise ValueError(f"axis {aid}: labels do not tally to the card counts")
        for r, lab in zip(refs, labels):
            if r.get("polarity") not in (None, "", lab):
                raise ValueError(f"axis {aid}: an existing label disagrees")
            r["polarity"] = lab
    before = json.dumps(_strip_polarity(json.loads(text)), sort_keys=True)
    after = json.dumps(_strip_polarity(card), sort_keys=True)
    if before != after:
        raise ValueError("something other than polarity would change")
    nl = "\n" if text.endswith("\n") else ""
    return (json.dumps(card, indent=2, ensure_ascii=False) + nl).encode("utf-8")


def apply_plan(plan, cards_dir, write):
    if plan.get("version") != PLAN_VERSION:
        raise SystemExit(f"plan version {plan.get('version')} != {PLAN_VERSION}")
    done, refused, axes = 0, [], 0
    for name, entry in sorted(plan["cards"].items()):
        if not entry["axes"]:
            continue
        path = Path(cards_dir) / name
        try:
            new = stamp_card(path.read_bytes(), entry)
        except (OSError, ValueError) as e:
            refused.append((name, str(e)))
            continue
        if write:
            path.write_bytes(new)
        done += 1
        axes += len(entry["axes"])
    return done, axes, refused


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--corpora", required=True)
    p.add_argument("--cards", required=True)
    p.add_argument("--out", required=True)
    a = sub.add_parser("apply")
    a.add_argument("--plan", required=True)
    a.add_argument("--cards", required=True)
    a.add_argument("--apply", action="store_true",
                   help="write the cards (default: report only)")
    args = ap.parse_args(argv)

    if args.cmd == "plan":
        plan = build_plan(args.cards, args.corpora)
        Path(args.out).write_text(json.dumps(plan, indent=1), encoding="utf-8")
        s = plan["summary"]
        print(f"plan: {s.get('cards', 0)} cards, {s['corpora']} corpora, "
              f"{s.get('cards_with_stamps', 0)} cards / "
              f"{s.get('axes_stampable', 0)} axes stampable")
        for reason, n in sorted(s["skipped_by_reason"].items()):
            print(f"  skipped axes, {reason}: {n}")
        if plan["unreadable_corpora"]:
            print(f"  unreadable corpora: {len(plan['unreadable_corpora'])}")
        print(f"wrote {args.out}")
        return 0

    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    done, axes, refused = apply_plan(plan, args.cards, args.apply)
    verb = "stamped" if args.apply else "would stamp"
    print(f"{verb} {done} cards / {axes} axes; refused {len(refused)}")
    for name, why in refused:
        print(f"  refused {name}: {why}")
    if not args.apply:
        print("dry run — nothing written (add --apply)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
