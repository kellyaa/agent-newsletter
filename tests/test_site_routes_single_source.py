"""The site builds its links in one place: site/src/scripts/routes.ts.

Before this, the issue link ``/<slug>/issues/<date>/`` was spelled in five
files and the BASE_URL prefix was trimmed in nine, with three different
idioms, while ``editions.editionPath`` (the helper meant for it) had no caller
outside its test. Renaming a route, or changing how the base is joined, meant
finding every copy; a missed one built fine and shipped a 404 link.
These tests pin:

* no site source file other than ``routes.ts`` reads ``import.meta.env.BASE_URL``;
* no site source file other than ``routes.ts`` builds an edition route
  (``issues/``, ``tags/``, ``months/``, ``search/``, ``rss.xml``) in an
  interpolated template literal;
* every page file under ``src/pages/[edition]/`` has its builder in ``routes.ts``.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SITE_SRC = REPO / "site" / "src"
ROUTES_TS = SITE_SRC / "scripts" / "routes.ts"
EDITION_PAGES = SITE_SRC / "pages" / "[edition]"

# A template literal that interpolates something and contains a route segment.
_ROUTE_LITERAL = re.compile(
    r"`[^`\n]*\$\{[^`\n]*/(?:issues|tags|months|search)/[^`\n]*`"
    r"|`[^`\n]*\$\{[^`\n]*/rss\.xml`"
)


def _site_sources() -> list[Path]:
    return sorted(
        p for p in SITE_SRC.rglob("*")
        if p.suffix in {".ts", ".js", ".mjs", ".astro"} and p != ROUTES_TS
    )


def test_only_routes_ts_reads_base_url():
    offenders = [
        str(p.relative_to(REPO)) for p in _site_sources()
        if "import.meta.env.BASE_URL" in p.read_text()
    ]
    assert offenders == [], f"prefix links with routes.withBase(): {offenders}"


def test_no_site_file_spells_an_edition_route():
    offenders = [
        f"{p.relative_to(REPO)}: {m.group(0)}"
        for p in _site_sources()
        for m in _ROUTE_LITERAL.finditer(p.read_text())
    ]
    assert offenders == [], f"build route paths with scripts/routes.ts: {offenders}"


def test_route_pattern_catches_the_inline_spellings_it_replaced():
    for literal in (
        "`${base}/${edition.slug}/issues/${issue.data.date}/`",
        "`${trimmedBase}/${edition}/tags/${label}/`",
        "`${prefix}/months/${b.key}/`",
        "`${trimmedBase}/${edition.slug}/search/`",
        "`${base}/${edition.slug}/rss.xml`",
    ):
        assert _ROUTE_LITERAL.search(literal), literal
    # Doc comments name the shapes with placeholders, not interpolation.
    assert not _ROUTE_LITERAL.search("Hrefs are `/<slug>/issues/<date>/` (no BASE_URL)")


# The builder in routes.ts for each page file under src/pages/[edition]/.
ROUTE_PAGES = {
    "index.astro": "editionPath",
    "issues/[date].astro": "issuePath",
    "months/[yyyymm].astro": "monthPath",
    "rss.xml.js": "rssPath",
    "search.astro": "searchPath",
    "tags/[tag].astro": "tagPath",
    "tags/index.astro": "tagPath",
}


def test_every_edition_page_has_a_builder():
    pages = sorted(
        str(p.relative_to(EDITION_PAGES)) for p in EDITION_PAGES.rglob("*") if p.is_file()
    )
    assert pages == sorted(ROUTE_PAGES), "a page was added or moved: update routes.ts and ROUTE_PAGES"
    text = ROUTES_TS.read_text()
    missing = [b for b in set(ROUTE_PAGES.values()) if f"export function {b}(" not in text]
    assert missing == [], f"routes.ts has no builder: {missing}"
