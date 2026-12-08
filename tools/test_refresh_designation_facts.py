"""Tests for tools/refresh_designation_facts.py (2026-12-08) and the spec-label
unit-suffix rule. The designation reader is a fake package written to a temp
dir and loaded by path, as on the box, so no test needs a phantom-ops checkout."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import build_site as B  # noqa: E402
from refresh_designation_facts import load_designation, plan_card, run  # noqa: E402

STRUCTURED = '''
class ProductFacts:
    def __init__(self, source="", url="", fetched_at=""):
        self.source, self.specs = source, {}
'''
DESIGNATION = '''
from .structured_data import ProductFacts
TABLE = {"Canon EF 70-200mm f/4L USM": ("70-200", "f/4"),
         "Canon EF-S 18-200mm f/3.5-5.6 IS": ("18-200", "f/3.5-5.6"),
         "70 200mm f4": ("70-200", "f/4"), "Blank": (None, None)}
def facts_from_designation(model, category, fetched_at="", key="model"):
    pf = ProductFacts("designation")
    f, a = TABLE.get(model, (None, None))
    if f: pf.specs["focal_length_mm"] = {"value": f, "extraction": {"key": key}}
    if a: pf.specs["max_aperture"] = {"value": a, "extraction": {"key": key}}
    return pf
'''


def _reader(tmp_path):
    fp = tmp_path / "agg" / "fact_pipeline"
    fp.mkdir(parents=True)
    (fp / "structured_data.py").write_text(STRUCTURED)
    (fp / "designation.py").write_text(DESIGNATION)
    return tmp_path / "agg", load_designation(tmp_path / "agg")


def _card(focal="200", aperture="f/3.5", focal_src="designation", ap_src="designation"):
    def prov(src):
        return {"source": src, "extraction": {"key": "model", "via": src}}
    return {"card_id": "c", "identity": {"category": "lens"},
            "freshness": {"last_built": "2026-11-22"},
            "facts": {"specs": {"focal_length_mm": {"value": focal, "unit": "mm"},
                                "max_aperture": {"value": aperture, "unit": ""}},
                      "provenance": {"specs.focal_length_mm": prov(focal_src),
                                     "specs.max_aperture": prov(ap_src)}}}


def test_curated_name_reread_fixes_zoom_and_aperture(tmp_path):
    _, read = _reader(tmp_path)
    entry = {"model": "18 200mm f3.5",
             "overrides": {"display_name": "Canon EF-S 18-200mm f/3.5-5.6 IS"}}
    status, changes, out = plan_card(_card(), entry, read)
    assert status == "ok"
    assert out["facts"]["specs"]["focal_length_mm"]["value"] == "18-200"
    assert out["facts"]["specs"]["max_aperture"]["value"] == "f/3.5-5.6"
    assert out["facts"]["provenance"]["specs.focal_length_mm"]["extraction"]["key"] == "display_name"
    assert out["freshness"] == _card()["freshness"]


def test_never_touches_a_slot_from_another_source(tmp_path):
    _, read = _reader(tmp_path)
    entry = {"overrides": {"display_name": "Canon EF 70-200mm f/4L USM"}}
    status, changes, out = plan_card(_card(ap_src="manufacturer"), entry, read)
    assert [c[0] for c in changes] == ["focal_length_mm"]
    assert out["facts"]["specs"]["max_aperture"]["value"] == "f/3.5"   # manufacturer kept


def test_falls_back_to_model_and_refuses_to_lose_a_value(tmp_path):
    _, read = _reader(tmp_path)
    assert plan_card(_card(), {"model": "70 200mm f4"}, read)[0] == "ok"
    assert plan_card(_card(), {"model": "Blank"}, read)[0] == "refused"
    assert plan_card(_card(focal_src="wikidata", ap_src="wikidata"), {}, read)[0] == "clean"


def test_run_dry_apply_idempotent(tmp_path):
    agg, _ = _reader(tmp_path)
    cards = tmp_path / "cards"
    cards.mkdir()
    (cards / "c.json").write_text(json.dumps(_card(), indent=2, ensure_ascii=False))
    spine = tmp_path / "skus.json"
    spine.write_text(json.dumps({"skus": {"c": {"overrides": {
        "display_name": "Canon EF-S 18-200mm f/3.5-5.6 IS"}}}}))
    before = (cards / "c.json").read_text()
    assert run(cards, spine, agg)["ok"] == 1 and (cards / "c.json").read_text() == before
    assert run(cards, spine, agg, apply=True)["written"] == 1
    assert run(cards, spine, agg, apply=True)["written"] == 0


def test_spec_label_drops_a_trailing_unit_word_only():
    assert B._spec_label("focal_length_mm") == "Focal Length"
    assert B._spec_label("lcd_resolution_dots") == "LCD Resolution"
    assert B._spec_label("max_frame_rate_4k") == "Max Frame Rate 4K"
    assert B._spec_label("cipa_rating") == "CIPA Rating"
    assert B._spec_label("fps_electronic") == "FPS Electronic"   # unit word not trailing
    assert B._spec_label("mm") == "Mm"                           # a lone word is kept
