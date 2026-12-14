"""set_card_photo — self-hosted photo onto the spine, from a plan."""
import io
import json

import set_card_photo as S


def _setup(tmp_path, overrides=None, catalog=""):
    tmp_path.mkdir(parents=True, exist_ok=True)
    spine = tmp_path / "skus.json"
    entry = {"identity": {"image_catalog": catalog}}
    if overrides:
        entry["overrides"] = overrides
    spine.write_text(json.dumps({"skus": {"canon-eos-r8-ii": entry}}))
    (tmp_path / "browser" / "images" / "heroes").mkdir(parents=True)
    (tmp_path / "browser" / "images" / "heroes" / "canon-eos-r8-ii.jpg").write_bytes(b"\xff\xd8")
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"photos": [{"slug": "canon-eos-r8-ii",
        "url": "https://askmaddi.com/images/heroes/canon-eos-r8-ii.jpg", "reason": "r"}]}))
    return spine, plan


def _run(plan, spine, tmp_path, apply):
    out = io.StringIO()
    rc = S.run(plan, apply=apply, path=spine, repo=tmp_path, out=out)
    return rc, out.getvalue()


def test_dry_run_then_apply_writes_catalog_with_receipt(tmp_path):
    spine, plan = _setup(tmp_path)
    rc, out = _run(plan, spine, tmp_path, False)
    assert rc == 0 and "would set image_catalog (empty)" in out
    assert json.loads(spine.read_text())["skus"]["canon-eos-r8-ii"]["identity"]["image_catalog"] == ""
    rc, out = _run(plan, spine, tmp_path, True)
    ident = json.loads(spine.read_text())["skus"]["canon-eos-r8-ii"]["identity"]
    assert rc == 0 and ident["image_catalog"].endswith("/images/heroes/canon-eos-r8-ii.jpg")
    assert ident["image_provenance"]["method"] == "supplied-photo"
    rc, out = _run(plan, spine, tmp_path, True)                  # re-run: upgrade-only
    assert rc == 1 and "skipped-has-catalog" in out


def test_refuses_wrong_url_missing_file_and_human_override(tmp_path):
    spine, plan = _setup(tmp_path)
    p = json.loads(plan.read_text())
    p["photos"][0]["url"] = "https://elsewhere.com/x.jpg"
    plan.write_text(json.dumps(p))
    rc, out = _run(plan, spine, tmp_path, True)
    assert rc == 1 and "url must be" in out
    spine, plan = _setup(tmp_path / "b")
    (tmp_path / "b" / "browser" / "images" / "heroes" / "canon-eos-r8-ii.jpg").unlink()
    rc, out = _run(plan, spine, tmp_path / "b", True)
    assert rc == 1 and "not in the repo" in out
    spine, plan = _setup(tmp_path / "c", overrides={"image_thumb": "https://h/x.jpg"})
    rc, out = _run(plan, spine, tmp_path / "c", True)
    assert rc == 1 and "skipped-override" in out
