#!/usr/bin/env python3
"""
prune_orphan_pages — remove served surface pages the current corpus no longer builds.

Why (2026-12-08): build_site writes surface pages (/aspect/<card>/<axis>/,
/where-they-split/<card>/, /specs/<card>/, /fit/<card>/, ...) but never deletes
one. When a rebuild drops an axis below the evidence gate, or a card's specs
stop mapping, its old page keeps being served with the old numbers, which no
longer match the card it links to. 274 such pages were live on 2026-12-08
(271 aspect pages), none in the sitemap and none with the retailer strip.

Method: build the whole corpus into a temp dir exactly as the publish runner
does (--cards-dir data/cards --guides-dir data/guides --manifest --sitemap),
then list every <family>/**/index.html under browser/ that the fresh build did
not write. Only the derived surface families are eligible; /cards/, the
homepage and hand-written pages are never touched. A page is removed with its
directory when that directory holds nothing else.

Refuses to prune (exit 2) when the fresh build fails or writes fewer card pages
than browser/cards/ holds: a partial corpus would read every real page as an
orphan.

Usage (from the repo root; on the box as askmaddi from /opt/askmaddi-prod):
  python3 tools/prune_orphan_pages.py            # dry run: list
  python3 tools/prune_orphan_pages.py --apply    # remove

py3.9-safe, stdlib only.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
FAMILIES = ("aspect", "where-they-split", "specs", "fit", "under", "vs", "brands", "gear-for")


def orphans(served: Path, fresh: Path):
    out = []
    for fam in FAMILIES:
        for page in sorted((served / fam).rglob("index.html")) if (served / fam).exists() else []:
            rel = page.relative_to(served)
            if not (fresh / rel).exists():
                out.append(rel)
    return out


def build_fresh(dest: Path, repo: Path = REPO):
    cmd = [sys.executable, str(repo / "tools" / "build_site.py"),
           "--cards-dir", str(repo / "data" / "cards"), "--output-dir", str(dest),
           "--guides-dir", str(repo / "data" / "guides"), "--manifest", "--sitemap"]
    return subprocess.run(cmd, capture_output=True, text=True)


def remove(served: Path, rel: Path):
    page = served / rel
    page.unlink()
    d = page.parent
    while d != served and d.exists() and not any(d.iterdir()):
        d.rmdir()
        d = d.parent


def main(argv=None):
    ap = argparse.ArgumentParser(description="Remove surface pages the corpus no longer builds.")
    ap.add_argument("--served", default=str(REPO / "browser"))
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    served = Path(a.served)
    with tempfile.TemporaryDirectory() as td:
        fresh = Path(td)
        r = build_fresh(fresh)
        if r.returncode != 0:
            print("REFUSED: fresh build failed\n" + r.stderr[-2000:])
            return 2
        n_fresh = len(list((fresh / "cards").glob("*/index.html")))
        n_served = len(list((served / "cards").glob("*/index.html")))
        if n_fresh < n_served:
            print(f"REFUSED: fresh build wrote {n_fresh} card pages, browser/ holds "
                  f"{n_served}; a partial corpus would read real pages as orphans")
            return 2
        found = orphans(served, fresh)
    by_fam = {}
    for rel in found:
        by_fam[rel.parts[0]] = by_fam.get(rel.parts[0], 0) + 1
        print(("removed  " if a.apply else "orphan   ") + str(rel))
        if a.apply:
            remove(served, rel)
    mode = "APPLIED" if a.apply else "DRY RUN (nothing removed; add --apply)"
    print(f"\n{mode}: {len(found)} orphan page(s) {by_fam}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
