"""Tests for tools/prune_orphan_pages.py (2026-12-08)."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))
import prune_orphan_pages as P  # noqa: E402


def _page(root, rel):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x")


def test_orphans_only_in_surface_families(tmp_path):
    served, fresh = tmp_path / "s", tmp_path / "f"
    for rel in ("aspect/a/x/index.html", "aspect/a/gone/index.html", "cards/old/index.html",
                "index.html", "specs/b/index.html"):
        _page(served, rel)
    for rel in ("aspect/a/x/index.html", "specs/b/index.html"):
        _page(fresh, rel)
    assert [str(r) for r in P.orphans(served, fresh)] == ["aspect/a/gone/index.html"]


def test_remove_drops_empty_dirs_but_keeps_shared_ones(tmp_path):
    served = tmp_path / "s"
    _page(served, "aspect/a/gone/index.html")
    _page(served, "aspect/a/x/index.html")
    P.remove(served, Path("aspect/a/gone/index.html"))
    assert not (served / "aspect/a/gone").exists() and (served / "aspect/a/x/index.html").exists()


def test_refuses_on_a_partial_corpus(tmp_path, monkeypatch, capsys):
    served = tmp_path / "s"
    for i in range(3):
        _page(served, f"cards/c{i}/index.html")
    _page(served, "aspect/c0/x/index.html")

    def fake_build(dest, repo=P.REPO):
        _page(dest, "cards/c0/index.html")          # only 1 of 3 card pages
        return SimpleNamespace(returncode=0, stderr="")
    monkeypatch.setattr(P, "build_fresh", fake_build)
    assert P.main(["--served", str(served), "--apply"]) == 2
    assert (served / "aspect/c0/x/index.html").exists()
    assert "REFUSED" in capsys.readouterr().out
