"""Tests for tools/apply_body_types.py (2026-12-08)."""
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from apply_body_types import DEFAULT_REVIEWED, final_types, run  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class _W:
    def __init__(self):
        self.text = []

    def write(self, s):
        self.text.append(s)


def _setup(tmp_path, plan_rows, rulings):
    cards = tmp_path / "cards"
    cards.mkdir()
    skus = {}
    for slug in {r["slug"] for r in plan_rows} | set(rulings):
        (cards / f"{slug}.json").write_text(json.dumps(
            {"card_id": slug, "identity": {"category": "body"}}, indent=2))
        skus[slug] = {"vendor": "X", "model": slug}
    spine = tmp_path / "skus.json"
    spine.write_text(json.dumps({"skus": skus}))
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"rows": plan_rows}))
    rev = tmp_path / "rev.json"
    rev.write_text(json.dumps({"rulings": rulings}))
    return plan, rev, cards, spine


def test_ruling_wins_over_derived_and_null_leaves_untyped():
    rows = [{"slug": "x-t3", "status": "auto", "proposed": "DSLR"},
            {"slug": "a7", "status": "auto", "proposed": "Mirrorless"},
            {"slug": "osmo", "status": "review", "proposed": None},
            {"slug": "dead", "status": "review", "proposed": None}]
    f = final_types(rows, {"x-t3": "Mirrorless", "osmo": None})
    assert f["x-t3"] == ("Mirrorless", "ruling")
    assert f["a7"] == ("Mirrorless", "derived")
    assert f["osmo"] == (None, "ruling")
    assert f["dead"] == (None, "unreviewed")


def test_apply_writes_spine_override_and_card_then_is_idempotent(tmp_path):
    rows = [{"slug": "d780", "status": "auto", "proposed": "DSLR"},
            {"slug": "x-t3", "status": "auto", "proposed": "DSLR"}]
    plan, rev, cards, spine = _setup(tmp_path, rows, {"x-t3": "Mirrorless"})
    before = (cards / "d780.json").read_text()
    run(plan, rev, cards, spine, apply=False, out=_W())
    assert (cards / "d780.json").read_text() == before            # dry run writes nothing
    c = run(plan, rev, cards, spine, apply=True, out=_W())
    assert c["written"] == 2
    sk = json.loads(spine.read_text())["skus"]
    assert sk["x-t3"]["overrides"]["body_type"] == "Mirrorless"
    assert json.loads((cards / "d780.json").read_text())["identity"]["body_type"] == "DSLR"
    assert run(plan, rev, cards, spine, apply=True, out=_W())["written"] == 0


def test_refuses_a_value_outside_the_vocabulary(tmp_path):
    rows = [{"slug": "a", "status": "auto", "proposed": "Rangefinder"}]
    plan, rev, cards, spine = _setup(tmp_path, rows, {})
    w = _W()
    assert run(plan, rev, cards, spine, apply=True, out=w) is None
    assert "REFUSED" in "".join(w.text)
    assert "body_type" not in json.loads((cards / "a.json").read_text())["identity"]


def test_committed_rulings_use_only_the_vocabulary_and_name_live_cards():
    rulings = json.loads(DEFAULT_REVIEWED.read_text())["rulings"]
    assert len(rulings) == 38              # 37 of 2026-12-08 + panasonic-lumix-gh5-ii (12-09)
    assert {v for v in rulings.values() if v} <= {"Mirrorless", "DSLR", "Compact", "Film",
                                                  "Medium format"}
    for slug in rulings:
        assert (ROOT / "data" / "cards" / f"{slug}.json").exists(), slug


def test_repo_corpus_dry_run(tmp_path):
    """Derive (no probe dumps here, so only Film is AUTO) + the committed rulings,
    against copies of the real spine and cards."""
    from derive_body_types import run as derive
    cards = tmp_path / "cards"
    shutil.copytree(ROOT / "data" / "cards", cards)
    spine = tmp_path / "skus.json"
    shutil.copy(ROOT / "data" / "skus.json", spine)
    plan = tmp_path / "plan.json"
    derive(cards, spine, str(tmp_path / "none-*.json"), None, plan, out=_W())
    c = run(plan, DEFAULT_REVIEWED, cards, spine, apply=True, out=_W())
    assert c["missing"] == 0
    # 6 film (d3200 ruled DSLR) + 35 non-null rulings (gh5-ii added 12-09), each either written now
    # or already in place. STATE-AGNOSTIC (2026-12-09): the box's cards carry
    # the applied rulings, and "written == 40" failed the nightly gate the
    # morning after Lee applied them.
    assert c["written"] + c["already"] == 6 + 35
    for slug, want in (("sony-fx2", "Mirrorless"), ("canon-eos-5d", "DSLR"),
                       ("minolta-maxxum-70", "Film")):
        assert json.loads((cards / f"{slug}.json").read_text())["identity"]["body_type"] == want
