"""Spin-off pages carry a Google-only noindex and stay out of the sitemap (2027-01-02)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_site as B  # noqa: E402
import indexnow_ping as I  # noqa: E402

PAGE = "<!DOCTYPE html><html><head><title>t</title></head><body>x</body></html>"
SKIP = ["aspect/a/build", "where-they-split/a", "specs/a", "fit/a", "fit"]
KEEP = ["cards/a", "vs/a-vs-b", "under/cameras-under-500", "brands/sony", "gear-for/travel", "."]


def _site(tmp_path):
    for rel in SKIP + KEEP:
        d = tmp_path / rel
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.html").write_text(PAGE, encoding="utf-8")
    return tmp_path


def test_only_spin_offs_are_tagged_and_twice_is_once(tmp_path):
    out = _site(tmp_path)
    assert B.mark_google_skip(out) == len(SKIP)
    assert B.mark_google_skip(out) == 0
    for rel in SKIP:
        html = (out / rel / "index.html").read_text()
        assert html.split("</head>")[0].count(B.GOOGLE_SKIP_TAG) == 1
        assert 'name="robots"' not in html      # other engines keep the page
    for rel in KEEP:
        assert (out / rel / "index.html").read_text() == PAGE


def test_sitemap_leaves_spin_offs_out(tmp_path):
    base = B.BASE_URL
    urls = [f"{base}/{r}/" for r in ("aspect/a/build", "where-they-split/a", "specs/a",
                                     "fit/a", "under/cameras-under-500")]
    xml = B.write_sitemap(tmp_path, [], surface_urls=urls).read_text()
    assert "/under/cameras-under-500/" in xml
    for fam in B.GOOGLE_SKIP_FAMILIES:
        assert f"/{fam}/" not in xml


def test_a_card_id_cannot_be_mistaken_for_a_family():
    assert not B.is_google_skip_url(f"{B.BASE_URL}/cards/fit/")
    assert B.is_google_skip_url(f"{B.BASE_URL}/fit/x/")


def test_robots_lets_google_read_the_tag():
    robots = (Path(__file__).resolve().parent.parent / "browser" / "robots.txt").read_text()
    assert "Disallow: /" not in robots


def test_bing_still_hears_about_them(tmp_path):
    urls = I.bing_only_urls(_site(tmp_path))
    assert urls == [f"https://{I.HOST}/{f}/a/" for f in ("where-they-split", "specs", "fit")]
