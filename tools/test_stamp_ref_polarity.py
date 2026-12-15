"""Tests for stamp_ref_polarity.py — backfill of quote praise/complaint labels."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stamp_ref_polarity as S  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


def _ref(sid, q):
    return {"source_id": sid, "source_type": "youtube", "url": "", "weight": 0.8,
            "quote_excerpt": S.clamp_quote(q), "witness": ""}


def _card(card_id, axes):
    """axes: {axis_id: [(sid, quote, polarity), ...]} -> card with counts."""
    out = []
    for aid, rows in axes.items():
        cnt = {p: sum(1 for r in rows if r[2] == p) for p in S.POLARITIES}
        out.append({"axis_id": aid, "sentiment": {
            **cnt, "total": len(rows),
            "sources": [_ref(s, q) for s, q, _ in rows]}})
    return {"card_id": card_id, "lead_axes": out[:1], "detail_axes": out[1:],
            "identity": {"x": 1}}


def _corpus(axes, extra_claims=()):
    by_sid = {}
    for aid, rows in axes.items():
        for sid, q, p in rows:
            by_sid.setdefault(sid, []).append({"topic": aid, "polarity": p, "quote": q})
    for sid, topic, q, p in extra_claims:
        by_sid.setdefault(sid, []).append({"topic": topic, "polarity": p, "quote": q})
    return {"sources": [{"source_id": s, "claims": c} for s, c in by_sid.items()]}


AXES = {
    "build": [("a", "Solid metal.", "pos"), ("b", "Creaks a bit.", "neg"),
              ("a", "Weather sealed.", "neu"), ("b", "Loose ring.", "neg")],
    "handling": [("a", "Nice grip.", "pos"), ("b", "Too small.", "neg"),
                 ("b", "Too small.", "pos")],  # same quote, two labels, in order
}


def _setup(tmp_path, cards, corpora, newline=False, enriched=None):
    """corpora -> classifier_corpus.json per folder; enriched -> enriched.json."""
    cd, kd = tmp_path / "cards", tmp_path / "corpora"
    cd.mkdir()
    kd.mkdir()
    for cid, card in cards.items():
        txt = json.dumps(card, indent=2, ensure_ascii=False) + ("\n" if newline else "")
        (cd / f"{cid}.json").write_text(txt, encoding="utf-8")
    for name, corp in corpora.items():
        (kd / name).mkdir()
        (kd / name / S.CORPUS_NAME).write_text(json.dumps(corp), encoding="utf-8")
    for name, corp in (enriched or {}).items():
        (kd / name).mkdir(exist_ok=True)
        (kd / name / S.ENRICHED_NAME).write_text(json.dumps(corp), encoding="utf-8")
    return cd, kd


def _labels(card, aid):
    for a in S.card_axes(card):
        if a["axis_id"] == aid:
            return [r.get("polarity") for r in S.axis_refs(a)]


def _plan_and_apply(tmp_path, cards, corpora, newline=False):
    cd, kd = _setup(tmp_path, cards, corpora, newline)
    plan = S.build_plan(cd, kd)
    done, axes, refused = S.apply_plan(plan, cd, write=True)
    return cd, plan, done, axes, refused


# ── reconstruction ───────────────────────────────────────────────────────────

def test_exact_reconstruction_stamps_every_ref_in_order(tmp_path):
    cd, plan, done, axes, refused = _plan_and_apply(
        tmp_path, {"cam": _card("cam", AXES)}, {"cam": _corpus(AXES)})
    assert (done, axes, refused) == (1, 2, [])
    card = json.loads((cd / "cam.json").read_text())
    assert _labels(card, "build") == ["pos", "neg", "neu", "neg"]
    assert _labels(card, "handling") == ["pos", "neg", "pos"]


def test_renamed_folder_is_found_by_content(tmp_path):
    _, plan, done, _, _ = _plan_and_apply(
        tmp_path, {"cam": _card("cam", AXES)}, {"old-slug": _corpus(AXES)})
    assert done == 1


def test_tally_mismatch_leaves_axis_untouched(tmp_path):
    corp = _corpus({**AXES, "build": [(s, q, "pos") for s, q, _ in AXES["build"]]})
    cd, plan, done, axes, _ = _plan_and_apply(
        tmp_path, {"cam": _card("cam", AXES)}, {"cam": corp})
    assert axes == 1  # handling only
    assert plan["cards"]["cam.json"]["skipped"]["build"] == "no-reconstruction"
    card = json.loads((cd / "cam.json").read_text())
    assert _labels(card, "build") == [None] * 4


def test_newer_unpublished_rebuild_does_not_reconstruct(tmp_path):
    rebuilt = {**AXES, "build": AXES["build"][:3] + [("b", "A new remark.", "neg")]}
    _, plan, done, _, _ = _plan_and_apply(
        tmp_path, {"cam": _card("cam", AXES)}, {"cam": _corpus(rebuilt)})
    assert plan["cards"]["cam.json"]["skipped"]["build"] == "no-reconstruction"


def test_two_corpora_disagreeing_is_ambiguous_and_skipped(tmp_path):
    flipped = {**AXES, "build": [("a", "Solid metal.", "pos"), ("b", "Creaks a bit.", "neg"),
                                 ("a", "Weather sealed.", "neu"), ("b", "Loose ring.", "neg")]}
    # Same counts, labels swapped between two refs -> still tallies; must be refused.
    flipped["build"] = [("a", "Solid metal.", "neu"), ("b", "Creaks a bit.", "neg"),
                        ("a", "Weather sealed.", "pos"), ("b", "Loose ring.", "neg")]
    _, plan, _, axes, _ = _plan_and_apply(
        tmp_path, {"cam": _card("cam", AXES)},
        {"cam": _corpus(AXES), "cam-b": _corpus(flipped)})
    assert plan["cards"]["cam.json"]["skipped"]["build"] == "ambiguous"
    assert "build" not in plan["cards"]["cam.json"]["axes"]


def test_two_corpora_agreeing_is_fine(tmp_path):
    _, _, done, axes, _ = _plan_and_apply(
        tmp_path, {"cam": _card("cam", AXES)},
        {"cam": _corpus(AXES), "cam-copy": _corpus(AXES)})
    assert (done, axes) == (1, 2)


def test_claim_on_another_topic_does_not_match(tmp_path):
    only_other = _corpus({"handling": AXES["handling"]},
                         extra_claims=[(s, "optics", q, p) for s, q, p in AXES["build"]])
    _, plan, _, axes, _ = _plan_and_apply(
        tmp_path, {"cam": _card("cam", AXES)}, {"cam": only_other})
    assert plan["cards"]["cam.json"]["skipped"]["build"] == "no-reconstruction"


def test_no_covering_corpus(tmp_path):
    _, plan, done, _, _ = _plan_and_apply(
        tmp_path, {"cam": _card("cam", AXES)},
        {"other": _corpus({"build": [("zz", "x", "pos")]})})
    assert done == 0
    assert set(plan["cards"]["cam.json"]["skipped"].values()) == {"no-covering-corpus"}


def test_long_quote_matches_through_the_clamp(tmp_path):
    long_q = "word " * 120
    axes = {"build": [("a", long_q, "neg"), ("a", "Fine.", "pos")]}
    _, _, done, _, _ = _plan_and_apply(
        tmp_path, {"cam": _card("cam", axes)}, {"cam": _corpus(axes)})
    assert done == 1


def test_measurement_claims_without_polarity_are_ignored(tmp_path):
    corp = _corpus(AXES)
    corp["sources"][0]["claims"].append({"topic": "build", "polarity": None,
                                         "quote": "Solid metal."})
    _, _, done, axes, _ = _plan_and_apply(
        tmp_path, {"cam": _card("cam", AXES)}, {"cam": corp})
    assert (done, axes) == (1, 2)


def test_unreadable_corpus_is_reported_not_fatal(tmp_path):
    cd, kd = _setup(tmp_path, {"cam": _card("cam", AXES)}, {"cam": _corpus(AXES)})
    (kd / "broken").mkdir()
    (kd / "broken" / S.CORPUS_NAME).write_text("not json")
    plan = S.build_plan(cd, kd)
    assert plan["unreadable_corpora"] == ["broken/classifier_corpus.json"]
    assert plan["summary"]["axes_stampable"] == 2


# ── apply safety ─────────────────────────────────────────────────────────────

def test_only_polarity_changes_and_format_is_kept(tmp_path):
    for newline in (False, True):
        sub = tmp_path / str(newline)
        sub.mkdir()
        card = _card("cam", AXES)
        cd, *_ = _plan_and_apply(sub, {"cam": card}, {"cam": _corpus(AXES)}, newline)
        txt = (cd / "cam.json").read_text()
        assert txt.endswith("\n") == newline
        new = json.loads(txt)
        assert S._strip_polarity(new) == S._strip_polarity(card)
        assert json.dumps(new, indent=2, ensure_ascii=False) + ("\n" if newline else "") == txt


def test_card_changed_since_plan_is_refused(tmp_path):
    cd, kd = _setup(tmp_path, {"cam": _card("cam", AXES)}, {"cam": _corpus(AXES)})
    plan = S.build_plan(cd, kd)
    p = cd / "cam.json"
    p.write_text(p.read_text() + " ")
    before = p.read_bytes()
    done, _, refused = S.apply_plan(plan, cd, write=True)
    assert done == 0 and refused[0][1] == "card changed since the plan"
    assert p.read_bytes() == before


def test_dry_run_writes_nothing(tmp_path):
    cd, kd = _setup(tmp_path, {"cam": _card("cam", AXES)}, {"cam": _corpus(AXES)})
    plan = S.build_plan(cd, kd)
    before = (cd / "cam.json").read_bytes()
    done, axes, _ = S.apply_plan(plan, cd, write=False)
    assert (done, axes) == (1, 2)
    assert (cd / "cam.json").read_bytes() == before


def test_tampered_plan_that_does_not_tally_is_refused(tmp_path):
    cd, kd = _setup(tmp_path, {"cam": _card("cam", AXES)}, {"cam": _corpus(AXES)})
    plan = S.build_plan(cd, kd)
    plan["cards"]["cam.json"]["axes"]["build"] = ["pos"] * 4
    done, _, refused = S.apply_plan(plan, cd, write=True)
    assert done == 0 and "tally" in refused[0][1]


def test_rerun_is_idempotent(tmp_path):
    cd, kd = _setup(tmp_path, {"cam": _card("cam", AXES)}, {"cam": _corpus(AXES)})
    S.apply_plan(S.build_plan(cd, kd), cd, write=True)
    once = (cd / "cam.json").read_bytes()
    plan2 = S.build_plan(cd, kd)
    assert plan2["summary"]["axes_stampable"] == 0
    assert set(plan2["cards"]["cam.json"]["skipped"].values()) == {"already-stamped"}
    S.apply_plan(plan2, cd, write=True)
    assert (cd / "cam.json").read_bytes() == once


def test_cli_plan_then_apply(tmp_path, capsys):
    cd, kd = _setup(tmp_path, {"cam": _card("cam", AXES)}, {"cam": _corpus(AXES)})
    out = tmp_path / "plan.json"
    S.main(["plan", "--corpora", str(kd), "--cards", str(cd), "--out", str(out)])
    S.main(["apply", "--plan", str(out), "--cards", str(cd)])
    assert "dry run" in capsys.readouterr().out
    S.main(["apply", "--plan", str(out), "--cards", str(cd), "--apply"])
    assert _labels(json.loads((cd / "cam.json").read_text()), "build")[1] == "neg"


# ── the clamp port ───────────────────────────────────────────────────────────

def test_clamp_matches_the_aggregator_when_present():
    agg = REPO.parent / "phantom-ops" / "claude" / "workspace" / "aggregator-build"
    if not (agg / "normalize.py").exists():
        pytest.skip("phantom-ops checkout not beside askmaddi-prod")
    sys.path.insert(0, str(agg))
    try:
        from normalize import _clamp_quote
    finally:
        sys.path.remove(str(agg))
    samples = ["", "  short  ", "a" * 300, "a" * 301, ("word " * 70),
               ("x" * 299 + " yy"), ("one, two; three: " * 30), ("é " * 200)]
    for q in samples:
        assert S.clamp_quote(q) == _clamp_quote(q)


# ── real cards ───────────────────────────────────────────────────────────────

def test_every_live_card_reconstructs_from_a_corpus_shaped_like_its_refs(tmp_path):
    """Shape check over the real 298: give each card a corpus built from its
    own refs with labels apportioned to its counts; every axis must stamp and
    nothing but polarity may change.

    Starts from each card with its labels REMOVED. This runs in the
    machine-commit gate against whatever data/cards holds at that moment, so it
    must not assume the backfill has not happened: on 2026-12-14 it did, the
    apply made every axis "already-stamped", and the gate refused every bot
    commit until this was changed."""
    cards_dir = REPO / "data" / "cards"
    files = sorted(cards_dir.glob("*.json"))
    if not files:
        pytest.skip("no cards")
    cd, kd = tmp_path / "cards", tmp_path / "corpora"
    cd.mkdir()
    kd.mkdir()
    expect = 0
    for f in files:
        card = S._strip_polarity(json.loads(f.read_text(encoding="utf-8")))
        (cd / f.name).write_text(json.dumps(card, indent=2, ensure_ascii=False),
                                 encoding="utf-8")
        by_sid = {}
        for a in S.card_axes(card):
            refs = S.axis_refs(a)
            if not refs:
                continue
            c = S.axis_counts(a)
            labels = ["pos"] * c["pos"] + ["neu"] * c["neu"] + ["neg"] * c["neg"]
            if len(labels) != len(refs):
                continue  # counts and refs disagree on the card itself
            expect += 1
            for r, lab in zip(refs, labels):
                by_sid.setdefault(r["source_id"], []).append(
                    {"topic": a["axis_id"], "polarity": lab,
                     "quote": r["quote_excerpt"]})
        (kd / card["card_id"]).mkdir(exist_ok=True)
        (kd / card["card_id"] / S.CORPUS_NAME).write_text(json.dumps(
            {"sources": [{"source_id": s, "claims": c} for s, c in by_sid.items()]}))
    plan = S.build_plan(cd, kd)
    assert plan["summary"]["axes_stampable"] == expect
    done, axes, refused = S.apply_plan(plan, cd, write=True)
    assert refused == [] and axes == expect
    for f in files:
        assert S._strip_polarity(json.loads((cd / f.name).read_text())) == \
            S._strip_polarity(json.loads(f.read_text()))


def test_any_change_beyond_polarity_is_refused(tmp_path, monkeypatch):
    """Backstop against a future bug: if stamping ever disturbs another field,
    the card is refused, not written. Simulated by a ref accessor that also
    alters a weight while handing the refs over for labelling."""
    cd, kd = _setup(tmp_path, {"cam": _card("cam", AXES)}, {"cam": _corpus(AXES)})
    plan = S.build_plan(cd, kd)
    real = S.axis_refs

    def leaky(axis):
        refs = real(axis)
        for r in refs:
            r["weight"] = 0.0
        return refs

    monkeypatch.setattr(S, "axis_refs", leaky)
    before = (cd / "cam.json").read_bytes()
    done, _, refused = S.apply_plan(plan, cd, write=True)
    assert done == 0 and "other than polarity" in refused[0][1]
    assert (cd / "cam.json").read_bytes() == before



# ── which file: the assemble input, enriched.json ────────────────────────────

# The trap the first box plan exposed: the pre-enrichment (SST2) labels tally to
# the card's counts on this axis, but two quotes are swapped relative to the
# enriched labels the card was actually built from.
SST2 = {**AXES, "build": [("a", "Solid metal.", "neu"), ("b", "Creaks a bit.", "neg"),
                          ("a", "Weather sealed.", "pos"), ("b", "Loose ring.", "neg")]}


def test_enriched_labels_win_over_earlier_labels_that_also_tally(tmp_path):
    cd, kd = _setup(tmp_path, {"cam": _card("cam", AXES)},
                    {"cam": _corpus(SST2)}, enriched={"cam": _corpus(AXES)})
    plan = S.build_plan(cd, kd)
    assert plan["cards"]["cam.json"]["axes"]["build"] == ["pos", "neg", "neu", "neg"]
    assert plan["cards"]["cam.json"]["from"] == ["cam/enriched.json"]


def test_earlier_file_is_never_read_when_enriched_exists(tmp_path):
    # enriched does not reconstruct; the tallying SST2 file must NOT be used.
    stale = {**AXES, "build": [(s, q, "pos") for s, q, _ in AXES["build"]]}
    cd, kd = _setup(tmp_path, {"cam": _card("cam", AXES)},
                    {"cam": _corpus(SST2)}, enriched={"cam": _corpus(stale)})
    plan = S.build_plan(cd, kd)
    assert "build" not in plan["cards"]["cam.json"]["axes"]
    assert plan["cards"]["cam.json"]["skipped"]["build"] == "no-reconstruction"


def test_pre_enrichment_build_falls_back_to_classifier_corpus(tmp_path):
    cd, kd = _setup(tmp_path, {"cam": _card("cam", AXES)}, {"cam": _corpus(AXES)})
    plan = S.build_plan(cd, kd)
    assert plan["cards"]["cam.json"]["from"] == ["cam/classifier_corpus.json"]


def test_a_plan_from_the_old_version_is_refused(tmp_path):
    cd, kd = _setup(tmp_path, {"cam": _card("cam", AXES)}, {"cam": _corpus(AXES)})
    plan = S.build_plan(cd, kd)
    plan["version"] = 1
    with pytest.raises(SystemExit):
        S.apply_plan(plan, cd, write=True)


def test_plan_output_names_the_file_kind(tmp_path, capsys):
    cd, kd = _setup(tmp_path, {"cam": _card("cam", AXES)},
                    {"cam": _corpus(SST2)}, enriched={"cam": _corpus(AXES)})
    S.main(["plan", "--corpora", str(kd), "--cards", str(cd),
            "--out", str(tmp_path / "p.json")])
    out = capsys.readouterr().out
    assert "labels taken from enriched.json: 1 cards" in out
    assert "classifier_corpus.json" not in out
