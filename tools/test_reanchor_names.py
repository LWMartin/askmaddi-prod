"""Tests for tools/reanchor_names.py (2026-12-08). Same fake card_export as
test_rename_cards: a temp file loaded by path, as on the box."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from reanchor_names import plan_card, run  # noqa: E402
from test_rename_cards import _export_fn  # noqa: E402

LABEL, NAME = "Canon 70 200mm f4", "Canon EF 70-200mm f/4L USM"


def _card(build, para, name=NAME, slug="canon-70-200mm-f4"):
    card = {"card_id": slug, "identity": {"display_name": name},
            "synthesis": {"consensus_paragraph": para},
            "freshness": {"last_built": "2026-11-22T00:00:00+00:00"},
            "sources": [{"title": f"{LABEL} review"}]}
    card["export"] = build(card, slug=slug)
    return card


def test_swaps_label_for_title_everywhere_it_owns(tmp_path):
    build = _export_fn(tmp_path)
    card = _card(build, f"Synthesized from 4 reviewer sources for {LABEL}. Optics lead.")
    status, label, out = plan_card(card, build)
    assert (status, label) == ("ok", LABEL)
    assert out["synthesis"]["consensus_paragraph"] == \
        f"Synthesized from 4 reviewer sources for {NAME}. Optics lead."
    assert LABEL not in json.dumps(out["export"])
    assert out["freshness"] == card["freshness"]               # clocks untouched
    assert out["sources"] == card["sources"]                   # reviewers' words kept


def test_singular_clean_and_other_shapes_untouched(tmp_path):
    build = _export_fn(tmp_path)
    one = _card(build, f"Synthesized from 1 reviewer source for {LABEL}. X.")
    assert plan_card(one, build)[2]["synthesis"]["consensus_paragraph"].startswith(
        f"Synthesized from 1 reviewer source for {NAME}. ")
    for para in (f"Synthesized from 4 reviewer sources for {NAME}. X.",
                 "Reviewers are most positive about handling (50% positive...).", ""):
        assert plan_card(_card(build, para), build)[0] == "clean"


def test_refuses_when_export_is_not_reproducible(tmp_path):
    build = _export_fn(tmp_path)
    card = _card(build, f"Synthesized from 4 reviewer sources for {LABEL}. X.")
    card["export"]["reddit"] = "hand edited"
    assert plan_card(card, build)[0] == "refused"


def test_run_dry_then_apply_then_idempotent(tmp_path):
    (tmp_path / "agg").mkdir()
    build = _export_fn(tmp_path / "agg")
    cards = tmp_path / "cards"
    cards.mkdir()
    p = cards / "canon-70-200mm-f4.json"
    p.write_text(json.dumps(_card(build, f"Synthesized from 4 reviewer sources for {LABEL}. X."),
                            indent=2, ensure_ascii=False))
    before = p.read_text()
    assert run(cards, tmp_path / "agg", apply=False)["ok"] == 1 and p.read_text() == before
    assert run(cards, tmp_path / "agg", apply=True)["written"] == 1
    assert LABEL not in json.loads(p.read_text())["synthesis"]["consensus_paragraph"]
    assert run(cards, tmp_path / "agg", apply=True)["written"] == 0
