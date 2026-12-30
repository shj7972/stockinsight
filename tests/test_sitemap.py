"""Regression tests for stock-insight.app sitemap.xml generation."""

from __future__ import annotations

import ast
import json
from collections import Counter
from pathlib import Path
import sys
import unittest
import xml.etree.ElementTree as ET

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sitemap_builder import (  # noqa: E402
    BASE_URL,
    DAILY_DATA_PAGES,
    STATIC_PAGES,
    build_sitemap_xml,
)

SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def _load_candidates_from_main() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Parse US_CANDIDATES and KR_CANDIDATES from main.py without importing runtime deps."""
    tree = ast.parse((REPO_ROOT / "main.py").read_text(encoding="utf-8"))
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id in ("US_CANDIDATES", "KR_CANDIDATES"):
                values[target.id] = ast.literal_eval(node.value)
    return values["US_CANDIDATES"], values["KR_CANDIDATES"]


def _load_blog_posts() -> list[dict]:
    with (REPO_ROOT / "static" / "blog_posts.json").open(encoding="utf-8") as f:
        return json.load(f)


def _parse_url_entries(xml_text: str) -> list[tuple[str, str | None]]:
    root = ET.fromstring(xml_text)
    entries: list[tuple[str, str | None]] = []
    for url_el in root.findall("sm:url", SITEMAP_NS):
        loc_el = url_el.find("sm:loc", SITEMAP_NS)
        lastmod_el = url_el.find("sm:lastmod", SITEMAP_NS)
        assert loc_el is not None and loc_el.text
        entries.append((loc_el.text.strip(), lastmod_el.text.strip() if lastmod_el is not None and lastmod_el.text else None))
    return entries


class TestSitemap(unittest.TestCase):
    def setUp(self) -> None:
        self.us_candidates, self.kr_candidates = _load_candidates_from_main()
        self.blog_posts = _load_blog_posts()
        self.synthetic_today = "2099-01-01"
        self.xml_text = build_sitemap_xml(
            us_candidates=self.us_candidates,
            kr_candidates=self.kr_candidates,
            daily_report_dates=["2026-12-30", "2026-12-29"],
            blog_posts=self.blog_posts,
            today=self.synthetic_today,
        )
        self.entries = _parse_url_entries(self.xml_text)
        self.by_loc = dict(self.entries)

    def test_valid_xml_and_zero_duplicate_locs(self) -> None:
        locs = [loc for loc, _ in self.entries]
        counts = Counter(locs)
        duplicates = {loc: cnt for loc, cnt in counts.items() if cnt > 1}
        self.assertEqual(duplicates, {}, f"Duplicate <loc> entries found: {duplicates}")
        self.assertEqual(counts[f"{BASE_URL}/reit-explorer"], 1)

    def test_all_locs_preserve_www_canonical_host(self) -> None:
        for loc, _ in self.entries:
            self.assertTrue(
                loc.startswith(f"{BASE_URL}/"),
                f"Unexpected host in <loc>: {loc}",
            )

    def test_static_pages_do_not_use_today_as_lastmod(self) -> None:
        for path, expected_lastmod, _, _ in STATIC_PAGES:
            loc = f"{BASE_URL}{path}"
            self.assertIn(loc, self.by_loc)
            self.assertEqual(self.by_loc[loc], expected_lastmod)
            self.assertNotEqual(
                self.by_loc[loc],
                self.synthetic_today,
                f"Static page {path} should not stamp today's date as lastmod",
            )

    def test_daily_data_pages_use_today_as_lastmod(self) -> None:
        for path, _, _ in DAILY_DATA_PAGES:
            loc = f"{BASE_URL}{path}"
            self.assertIn(loc, self.by_loc)
            self.assertEqual(self.by_loc[loc], self.synthetic_today)

    def test_blog_listing_and_posts_preserve_real_dates(self) -> None:
        expected_latest = max(
            p.get("date_modified") or p.get("date_published")
            for p in self.blog_posts
            if p.get("date_modified") or p.get("date_published")
        )
        self.assertEqual(self.by_loc[f"{BASE_URL}/blog"], expected_latest)
        self.assertNotEqual(self.by_loc[f"{BASE_URL}/blog"], self.synthetic_today)

        for post in self.blog_posts:
            slug = post["slug"]
            expected = post.get("date_modified") or post.get("date_published")
            self.assertEqual(self.by_loc[f"{BASE_URL}/blog/{slug}"], expected)

    def test_deduplication_guards_against_duplicate_inputs(self) -> None:
        xml_text = build_sitemap_xml(
            us_candidates=[("AAPL", "Apple"), ("AAPL", "Apple Duplicate")],
            kr_candidates=[("005930.KS", "삼성전자"), ("005930.KS", "삼성전자 중복")],
            daily_report_dates=["2026-12-30", "2026-12-30"],
            blog_posts=[
                {"slug": "same-post", "date_modified": "2026-09-03"},
                {"slug": "same-post", "date_modified": "2026-09-03"},
            ],
            today="2026-12-30",
        )
        locs = [loc for loc, _ in _parse_url_entries(xml_text)]
        self.assertEqual(len(locs), len(set(locs)))

    def test_static_and_daily_definitions_do_not_overlap(self) -> None:
        daily_paths = [p for p, _, _ in DAILY_DATA_PAGES]
        static_paths = [p for p, _, _, _ in STATIC_PAGES]
        self.assertEqual(len(daily_paths), len(set(daily_paths)))
        self.assertEqual(len(static_paths), len(set(static_paths)))
        self.assertEqual(set(daily_paths) & set(static_paths), set())

    def test_main_py_sitemap_uses_builder(self) -> None:
        main_src = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("from sitemap_builder import build_sitemap_xml", main_src)
        self.assertNotIn("<loc>{base_url}/reit-explorer</loc>", main_src)


if __name__ == "__main__":
    unittest.main()
