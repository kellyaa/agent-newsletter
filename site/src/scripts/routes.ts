// Site URL shapes and the BASE_URL prefix, in one place.
//
// The page files under src/pages/[edition]/ define the routes; every link to
// one of them is built here, so a route or base change is a one-file edit.
// The path builders return site-relative paths (no BASE_URL); withBase()
// prefixes one. tests/test_site_routes_single_source.py keeps other site
// files from spelling a route or reading BASE_URL themselves.
//
// Kept free of Astro imports so it can be unit-tested with plain `node --test`.

/** BASE_URL as configured, "/" when unset: where umbrella pages link home. */
export function siteRoot(base: string | undefined = import.meta.env?.BASE_URL): string {
  return base || "/";
}

/** A site-relative path (leading "/") prefixed with BASE_URL, one slash between. */
export function withBase(path: string, base?: string): string {
  return siteRoot(base).replace(/\/$/, "") + path;
}

/** Site-relative path (no BASE_URL) to something inside an edition. */
export function editionPath(slug: string, rest = ""): string {
  return `/${slug}/${rest}`;
}

/** pages/[edition]/issues/[date].astro */
export function issuePath(slug: string, date: string): string {
  return editionPath(slug, `issues/${date}/`);
}

/** pages/[edition]/tags/[tag].astro, or tags/index.astro without a tag. */
export function tagPath(slug: string, tag?: string): string {
  return editionPath(slug, tag === undefined ? "tags/" : `tags/${tag}/`);
}

/**
 * pages/[edition]/months/[yyyymm].astro. Without a slug (the single-edition
 * site before #291) the path is root-scoped.
 */
export function monthPath(slug: string | undefined, key: string): string {
  const rest = `months/${key}/`;
  return slug ? editionPath(slug, rest) : `/${rest}`;
}

/** pages/[edition]/search.astro */
export function searchPath(slug: string): string {
  return editionPath(slug, "search/");
}

/** pages/[edition]/rss.xml.js */
export function rssPath(slug: string): string {
  return editionPath(slug, "rss.xml");
}
