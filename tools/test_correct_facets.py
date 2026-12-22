"""Tests for skus_registry.correct_facet and tools/correct_facets.py (2026-12-08)."""
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "gateway"))
import skus_registry  # noqa: E402
from correct_facets import run  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PLAN = ROOT / "tools" / "rename_plans" / "2026-12-08-facets.json"


class _W:
    def write(self, s):
        pass


def _spine(tmp_path, entries):
    p = tmp_path / "skus.json"
    p.write_text(json.dumps({"skus": entries}))
    return p


def test_compare_and_swap_and_receipt(tmp_path):
    p = _spine(tmp_path, {"osmo": {"facet": "body"}})
    assert skus_registry.correct_facet("osmo", "action_cam", {"reason": "r"}, "lens", path=p) == "stale-expect"
    assert skus_registry.correct_facet("osmo", "action_cam", {"reason": "r"}, "body", path=p) == "corrected"
    e = json.loads(p.read_text())["skus"]["osmo"]
    assert e["facet"] == "action_cam" and e["facet_provenance"]["corrected_from"] == "body"
    assert skus_registry.correct_facet("osmo", "action_cam", {}, "action_cam", path=p) == "no-op"


def test_unknown_facet_is_refused(tmp_path):
    p = _spine(tmp_path, {"x": {"facet": "body"}})
    try:
        skus_registry.correct_facet("x", "camcorder", {}, "body", path=p)
    except ValueError:
        return
    raise AssertionError("unknown facet accepted")


def test_correction_survives_a_listing_rotation():
    existing = {"facet": "lens", "facet_provenance": {"corrected_from": "body"}}
    incoming = {"facet": "body", "identity": {}}           # a fresh machine resolve
    merged = skus_registry._merge_enrichment(existing, incoming)
    assert merged["facet"] == "lens" and merged["facet_provenance"]["corrected_from"] == "body"


def test_committed_plan_against_the_live_spine(tmp_path):
    spine = tmp_path / "skus.json"
    shutil.copy(ROOT / "data" / "skus.json", spine)
    # STATE-AGNOSTIC (2026-12-09): this reads the live spine, which on the box
    # already carries the applied plan. Pinning "ok 4, already 0" failed the
    # nightly gate the morning after Lee applied it — the test broke BECAUSE the
    # plan worked. The invariant is that every row is either still to do or
    # done, never refused, whatever the spine's state.
    c = run(PLAN, spine, apply=False, out=_W())
    assert c["refused"] == 0 and c["written"] == 0
    assert c["ok"] + c["already"] == 4
    todo = c["ok"]
    c = run(PLAN, spine, apply=True, out=_W())
    assert c["written"] == todo
    sk = json.loads(spine.read_text())["skus"]
    assert sk["olympus-17mm-f1-2"]["facet"] == "lens" and sk["sony-fx6"]["facet"] == "body"
    assert run(PLAN, spine, apply=True, out=_W())["already"] == 4


def test_a_facet_that_makes_a_dead_end_is_refused_in_dry_run_and_door(tmp_path, monkeypatch):
    reg_json = tmp_path / "contamination.json"
    reg_json.write_text(json.dumps({"products": {"drone-generic": {}}}))
    monkeypatch.setenv("ASKMADDI_CONTAMINATION_JSON", str(reg_json))
    p = _spine(tmp_path, {"nb-x1": {"facet": "", "vendor": "NoBrand", "contamination_key": "nb-x1"}})
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"corrections": [
        {"slug": "nb-x1", "old": "", "new": "body", "reason": "r"}]}))
    assert run(plan, p, apply=False, out=_W())["refused"] == 1
    before = p.read_text()
    assert skus_registry.correct_facet("nb-x1", "body", {}, "", path=p) == "no-contamination-entry"
    assert p.read_text() == before
    assert skus_registry.correct_facet("nb-x1", "drone", {}, "", path=p) == "corrected"
