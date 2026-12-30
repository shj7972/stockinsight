"""Pure-stdlib sitemap.xml builder for stock-insight.app.

Keeps daily live-data pages on the current date, static tools/calculators/policy
pages on their real last-modified dates, and blog posts on their own dates,
while guaranteeing unique <loc> entries across the entire sitemap.
"""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Mapping, Sequence
from xml.sax.saxutils import escape

BASE_URL = "https://www.stock-insight.app"

# Pages whose content genuinely refreshes every day via live APIs or daily GHA snapshots.
DAILY_DATA_PAGES: tuple[tuple[str, str, str], ...] = (
    ("/", "daily", "1.0"),
    ("/stock-discovery", "daily", "0.9"),
    ("/daily-report", "daily", "0.9"),
    ("/reit-explorer", "weekly", "0.8"),
    ("/fear-greed-index", "daily", "0.8"),
    ("/exchange-rate", "daily", "0.8"),
    ("/sector-analysis", "daily", "0.8"),
    ("/sentiment-analysis", "daily", "0.8"),
    ("/economic-indicators", "monthly", "0.8"),
    ("/reality-gap", "daily", "0.9"),
)

# Static calculators, directory hubs, curated explorers, and legal/policy pages.
# Tuple format: (path, lastmod YYYY-MM-DD, changefreq, priority)
STATIC_PAGES: tuple[tuple[str, str, str, str], ...] = (
    ("/tools", "2026-04-04", "weekly", "0.8"),
    ("/yield-calculator", "2026-04-02", "weekly", "0.8"),
    ("/per-calculator", "2026-03-31", "weekly", "0.8"),
    ("/target-price-calculator", "2026-03-31", "weekly", "0.8"),
    ("/compound-calculator", "2026-03-31", "weekly", "0.8"),
    ("/dividend-calculator", "2026-03-31", "weekly", "0.8"),
    ("/bep-calculator", "2026-03-31", "weekly", "0.8"),
    ("/etf-explorer", "2026-03-11", "weekly", "0.8"),
    ("/privacy-policy", "2026-02-08", "monthly", "0.5"),
    ("/terms-of-service", "2026-02-08", "monthly", "0.5"),
    ("/compare", "2026-04-04", "weekly", "0.8"),
    ("/portfolio-simulator", "2026-04-04", "weekly", "0.8"),
    ("/market-analysis", "2026-10-07", "weekly", "0.8"),
    ("/portfolio", "2026-04-04", "weekly", "0.8"),
    ("/rental-yield-calculator", "2026-04-04", "monthly", "0.8"),
    ("/jeonse-calculator", "2026-04-04", "monthly", "0.8"),
    ("/mortgage-calculator", "2026-04-04", "monthly", "0.8"),
    ("/realestate-vs-stock", "2026-04-04", "monthly", "0.9"),
)

# Extended high-search-volume stock URLs (not in main candidates list)
SITEMAP_EXTRA_US: tuple[str, ...] = (
    "SOFI", "RIVN", "LCID", "NIO", "BABA", "PDD", "SNOW", "RBLX",
    "HOOD", "AFRM", "UPST", "SMCI", "ARM", "AVGO", "TSM",
)

SITEMAP_EXTRA_KR: tuple[str, ...] = (
    "003550.KS",  # LG
    "096770.KS",  # SK이노베이션
    "017670.KS",  # SK텔레콤
    "066570.KS",  # LG전자
    "030200.KS",  # KT
    "316140.KS",  # 우리금융지주
    "323410.KS",  # 카카오뱅크
    "034730.KS",  # SK
    "011170.KS",  # 롯데케미칼
    "000810.KS",  # 삼성화재
    "086520.KQ",  # 에코프로
    "196170.KQ",  # 알테오젠
    "028300.KQ",  # HLB
    "035900.KQ",  # JYP Ent.
    "352820.KQ",  # 하이브
)


def _format_url_entry(
    loc: str,
    changefreq: str,
    priority: str,
    lastmod: str | None = None,
) -> str:
    lines = [
        "    <url>",
        f"        <loc>{escape(loc)}</loc>",
    ]
    if lastmod:
        lines.append(f"        <lastmod>{escape(lastmod)}</lastmod>")
    lines.extend([
        f"        <changefreq>{escape(changefreq)}</changefreq>",
        f"        <priority>{escape(priority)}</priority>",
        "    </url>",
    ])
    return "\n".join(lines) + "\n"


def build_sitemap_xml(
    us_candidates: Sequence[tuple[str, str]],
    kr_candidates: Sequence[tuple[str, str]],
    daily_report_dates: Iterable[str],
    blog_posts: Sequence[Mapping[str, object]],
    *,
    today: str | None = None,
    base_url: str = BASE_URL,
) -> str:
    """Build sitemap.xml with deduplicated <loc> entries and honest <lastmod> values."""
    today_str = today or datetime.now().strftime("%Y-%m-%d")
    seen_locs: set[str] = set()
    entries: list[str] = []

    def add_url(
        path: str,
        changefreq: str,
        priority: str,
        lastmod: str | None = None,
    ) -> None:
        loc = f"{base_url}{path}"
        if loc in seen_locs:
            return
        seen_locs.add(loc)
        entries.append(_format_url_entry(loc, changefreq, priority, lastmod=lastmod))

    # 1. Daily live-data pages
    for path, changefreq, priority in DAILY_DATA_PAGES:
        add_url(path, changefreq, priority, lastmod=today_str)

    # 2. Static calculators, hubs, explorers, and policy pages
    for path, lastmod, changefreq, priority in STATIC_PAGES:
        add_url(path, changefreq, priority, lastmod=lastmod)

    # 3. Tracked US & Korean stocks (live market data)
    for tick, _ in us_candidates:
        add_url(f"/stock/{tick}", "daily", "0.9", lastmod=today_str)

    for tick, _ in kr_candidates:
        add_url(f"/stock/{tick}", "daily", "0.9", lastmod=today_str)

    for tick in (*SITEMAP_EXTRA_US, *SITEMAP_EXTRA_KR):
        add_url(f"/stock/{tick}", "daily", "0.85", lastmod=today_str)

    # 4. Dated daily report permalinks
    for dr_date in daily_report_dates:
        if dr_date:
            add_url(f"/daily-report/{dr_date}", "never", "0.85", lastmod=dr_date)

    # 5. Blog listing page — use the most recent post date instead of today
    blog_dates = [
        str(p.get("date_modified") or p.get("date_published") or "").strip()
        for p in blog_posts
    ]
    latest_blog_date = max((d for d in blog_dates if d), default=None)
    add_url("/blog", "weekly", "0.8", lastmod=latest_blog_date)

    # 6. Individual blog posts — preserve each post's actual date
    for post in blog_posts:
        slug = str(post.get("slug") or "").strip()
        if not slug:
            continue
        post_date = str(
            post.get("date_modified") or post.get("date_published") or ""
        ).strip() or None
        add_url(f"/blog/{slug}", "monthly", "0.7", lastmod=post_date)

    header = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"\n'
        '        xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"\n'
        '        xsi:schemaLocation="http://www.sitemaps.org/schemas/sitemap/0.9\n'
        '        http://www.sitemaps.org/schemas/sitemap/0.9/sitemap.xsd">\n'
    )
    return header + "".join(entries) + "</urlset>\n"
