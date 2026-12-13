import assert from "node:assert/strict";
import test from "node:test";
import {
  editionPath,
  issuePath,
  monthPath,
  rssPath,
  searchPath,
  siteRoot,
  tagPath,
  withBase,
} from "../src/scripts/routes.ts";
import { editionPath as editionsEditionPath } from "../src/scripts/editions.ts";

test("siteRoot keeps BASE_URL as configured and falls back to /", () => {
  assert.equal(siteRoot("/newsletter/"), "/newsletter/");
  assert.equal(siteRoot("/newsletter"), "/newsletter");
  assert.equal(siteRoot(""), "/");
  // Plain node has no import.meta.env: the default is the site root.
  assert.equal(siteRoot(), "/");
});

test("withBase joins BASE_URL and a site-relative path with one slash", () => {
  for (const base of ["/newsletter/", "/newsletter"]) {
    assert.equal(withBase("/agents/", base), "/newsletter/agents/");
  }
  assert.equal(withBase("/agents/", "/"), "/agents/");
  assert.equal(withBase("/"), "/");
});

test("edition routes match the page files under src/pages/[edition]/", () => {
  assert.equal(editionPath("agents"), "/agents/");
  assert.equal(issuePath("agents", "2026-06-01"), "/agents/issues/2026-06-01/");
  assert.equal(tagPath("agents"), "/agents/tags/");
  assert.equal(tagPath("agents", "evals"), "/agents/tags/evals/");
  assert.equal(monthPath("agents", "2026-05"), "/agents/months/2026-05/");
  assert.equal(monthPath(undefined, "2026-05"), "/months/2026-05/");
  assert.equal(searchPath("agents"), "/agents/search/");
  assert.equal(rssPath("agents"), "/agents/rss.xml");
});

test("editions.ts still exports editionPath, the same function", () => {
  assert.equal(editionsEditionPath, editionPath);
});
