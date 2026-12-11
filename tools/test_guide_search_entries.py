"""build_site.guide_search_entries — the guides block of cards-manifest.json
that the search box reads (cards.js matchGuides / guideCards)."""
import build_site as B


def _g(gid, name, applies, ranked):
    return {"id": gid, "display_name": name, "applies_to": applies, "ranked": ranked}


def test_entries_carry_kind_title_url_and_rank_order():
    ranked = [{"card_id": "b", "rank": 2, "rankable": True},
              {"card_id": "a", "rank": 1, "rankable": True},
              {"card_id": "x", "rank": 3, "rankable": False},
              {"card_id": "c", "rank": 4, "rankable": True}]
    (e,) = B.guide_search_entries([_g("lenses-for-street", "Street Photography", ["lens"], ranked)])
    assert e == {"id": "lenses-for-street", "name": "Street Photography", "topic": "street",
                 "kind": "lens", "title": "Lenses for Street Photography",
                 "url": "/gear-for/lenses-for-street/", "ranked": ["a", "b", "c"]}


def test_topic_for_an_unprefixed_id_and_cameras_title():
    (e,) = B.guide_search_entries([_g("real-estate-architecture",
                                      "Real Estate & Architecture", ["body"], [])])
    assert e["topic"] == "real estate architecture"
    assert e["title"] == "Cameras for Real Estate & Architecture" and e["ranked"] == []


def test_rank_depth_is_capped_and_bad_guides_skipped():
    ranked = [{"card_id": f"c{i}", "rank": i, "rankable": True} for i in range(60)]
    out = B.guide_search_entries([
        _g("cameras-for-travel", "Travel", ["body"], ranked),
        _g("no-kind", "X", ["support"], []),
        {"display_name": "no id", "applies_to": ["body"]},
    ])
    assert [e["id"] for e in out] == ["cameras-for-travel"]
    assert len(out[0]["ranked"]) == B.GUIDE_SEARCH_TOP
