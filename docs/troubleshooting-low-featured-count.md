# Troubleshooting: Missing or Low Featured Count

When an issue publishes with fewer featured items than expected, or when a section has zero featured items, this guide walks you through diagnosis and recovery.

---

## Quick Diagnosis

**When did this start?** Check recent run logs:

```bash
# Last 3 runs
sqlite3 .worktrees/content/editions/agents/state.db \
  "SELECT date, items_featured, items_papers, items_news, items_blogs \
   FROM runs ORDER BY date DESC LIMIT 3;"
```

If featured counts are consistently low (e.g., 5 instead of 12), you have a chronic issue. If it's a one-off spike, check that day's logs.

---

## Stage-by-Stage Diagnosis

### 1. Did fetch complete?

```bash
tail -30 logs/agents/run-$(date +%Y-%m-%d).log | grep "fetch.*DONE:"
```

Look for `DONE: seen=... new=... errors=...`. If `seen=0` (no items fetched at all), one or more sources failed or returned empty.

**Fix:**

```bash
# Check fetch details
tail -50 logs/agents/run-$(date +%Y-%m-%d).log | grep "collector failed"

# Look for errors like:
#   rss/latent_space: collector failed: HTTP 403
#   arxiv/agents: collector failed: ... 429

# If a source failed, check if it's consistently dead
uv run scripts/dead_sources.py

# Retry fetch + re-run downstream
./run.sh --refetch --edition agents
```

### 2. Did prefilter eliminate too many?

```bash
tail -50 logs/agents/run-$(date +%Y-%m-%d).log | grep -E "eligible for prefilter|after recency|after keyword gate|after near-dup"
```

Look for the counts: `loaded N items eligible for prefilter`, `after recency: N`, `after keyword gate: N`, `after near-dup collapse: N`.

If the count drops sharply at the keyword gate, the keyword gate is too tight.

**Check the gate:**

The gate is the `keywords` list in the edition's config, not in the database:

```bash
grep -A 10 "keywords:" editions/agents/edition.yaml
```

**If keywords are too tight:**

1. Add new patterns to `keywords` in `editions/agents/edition.yaml`
2. Run `uv run scripts/check_edition.py agents` to verify the gate doesn't cut too much
3. Commit and push (or re-run with `.env` changes if testing locally)

`keywords` is a list of case-insensitive regexes, and an item passes if any one matches:

```yaml
keywords:
  - '\bagent(s|ic|s'')?\b'
  - '\bsoftware development\b'
```

### 3. Did ranking fail silently?

```bash
tail -100 logs/agents/run-$(date +%Y-%m-%d).log | grep "── rank ──"
```

Look for:
- `papers: ranker returned 45 entries` — normal.
- `papers: content filter blocked a batch of 87; bisecting into 43 + 44` — OK, being recovered.
- `papers: ranker call failed for a batch of 87 items (HTTPError: 503); leaving unscored (appendix fallback) instead of aborting the run` — **problem**: ranker failed after retries.

**If ranker failed:**

Check the detailed log:

```bash
grep -A 5 "ranker call failed" logs/agents/run-$(date +%Y-%m-%d).log
```

The text in parentheses is the reason for the bad reply (truncation, unparseable JSON). A timeout, rate limit or server error is not caught there: it fails the rank stage, and the run log ends with a traceback and `FAILED at stage=rank`.

**Retry:**

```bash
./run.sh --force --edition agents
```

This re-runs from prefilter → rank → write → publish, reusing today's fetched items.

### 4. Did writer fail?

```bash
tail -100 logs/agents/run-$(date +%Y-%m-%d).log | grep "── write ──"
```

If you don't see `── write ── ok`, the stage never completed. Check:

```bash
tail -50 logs/agents/run-$(date +%Y-%m-%d).log | tail -20
```

If the last line is `── rank ── ok` with no `write` line after, the writer never started (it's called after rank). This can happen if:

1. **Rank left nothing to write.** All sections got 0 ranked items. Write then logs `nothing to publish for <date>; skipping`, writes no issue file and exits 0, and publish fails the day with `exit_code = 5` (`EMPTY_ISSUE`). `exit_code = 2` (`MISSING_INPUT`) at publish means something else: featured or appendix rows are waiting but the issue file is missing.
2. **Writer hung or timed out.** Check `ps aux` for any running processes.

**Diagnose:**

```bash
# How many featured items did rank produce?
sqlite3 .worktrees/content/editions/agents/state.db \
  "SELECT COUNT(*) FROM items WHERE status = 'featured';"   # featured rows are those not yet published

# Is there an issue file?
ls -la .worktrees/content/editions/agents/issues/$(date +%Y-%m-%d).md

# Check run_attempts
sqlite3 .worktrees/content/editions/agents/state.db \
  "SELECT outcome, failed_stage FROM run_attempts WHERE date = '$(date +%Y-%m-%d)' ORDER BY attempt DESC LIMIT 1;"
```

**If writer hung:**

```bash
# Kill it
pkill -f "rank.py\|write.py"

# Re-run
./run.sh --force --edition agents
```

### 5. Items are featured but the issue has zero items

This should not happen. If it does:

```bash
# Check what's in the issue file
head -50 .worktrees/content/editions/agents/issues/$(date +%Y-%m-%d).md

# Check if publish succeeded
sqlite3 .worktrees/content/editions/agents/state.db \
  "SELECT items_featured FROM runs WHERE date = '$(date +%Y-%m-%d)';"
```

If `runs` says items_featured > 0 but the file is empty, it's a data loss bug. Create an issue with the output above.

---

## Common Scenarios

### Scenario: Issue publishes with far fewer featured items than usual

**Likely cause:** One or two sections failed silently.

```bash
tail -100 logs/agents/run-$(date +%Y-%m-%d).log | grep -E "papers:|news:|blogs:"
```

Check the counts:
- `papers: ranker returned 0 entries` — papers section got nothing. Check fetch → prefilter.
- `papers: ranker call failed` — ranked failed for papers. Check endpoint status and retry.
- `papers: content filter blocked...` — normal recovery; should not cause zero items unless every subdivision was filtered.

### Scenario: Issue has only papers, zero news/blogs

The gate or sources for news/blogs are not working.

```bash
# Check if any news/blog items fetched
sqlite3 .worktrees/content/editions/agents/state.db \
  "SELECT section, COUNT(*) FROM items WHERE fetched_at >= datetime('now', '-1 day') GROUP BY section;"

# Check prefilter counts per section
tail -50 logs/agents/run-$(date +%Y-%m-%d).log | grep "prefilter:"
```

If news/blogs don't appear in the prefilter output, sources might be returning zero items or they are all gated.

**Check news/blogs sources:**

```bash
uv run scripts/check_edition.py agents 2>&1 | grep -E "rss:|reddit:|html:"
```

If a source shows `0 fetched`, it is dead. Check `uv run scripts/dead_sources.py` and either revive it or remove it from `sources.yaml`.

### Scenario: All sections return items but featured count is 8 (low)

The thresholds might be set too high.

```bash
# Check what scores were assigned
sqlite3 .worktrees/content/editions/agents/state.db \
  "SELECT section, COUNT(*) FROM items WHERE published_date = '$(date +%Y-%m-%d)' GROUP BY section;"

sqlite3 .worktrees/content/editions/agents/state.db \
  "SELECT section, MIN(score), MAX(score) FROM items WHERE published_date = '$(date +%Y-%m-%d)' GROUP BY section;"
```

If many published items scored just below `featured_min`, the threshold may be too high. Read the thresholds:

```bash
grep -A 4 "^sections:" editions/agents/edition.yaml
```

To lower the threshold and see more featured items:

```yaml
sections:
  news: { featured_min: 5, appendix_min: 4, cap: 8 }   # was featured_min 6, cap 6
```

Commit and re-run: `./run.sh --force --edition agents`.

---

## Before Escalating

1. **Confirm the issue is reproducible.** Re-run: `./run.sh --force --edition agents`. Does it happen again?
2. **Check your edition's config.** Review `editions/agents/edition.yaml` (keywords, thresholds).
3. **Check the endpoint.** Is your LLM endpoint slow, rate-limiting, or down? Test with curl or a simple OpenAI call.
4. **Check logs.** `grep " llm: " logs/agents/run-$(date +%F).log` for LLM errors and retries; `logs/agents/ranker-output-<section>.json` / `writer-output.json` hold a reply with the wrong shape.
5. **Check sources.** Are they returning items? Run `uv run scripts/check_edition.py agents`.

If all checks pass but the issue persists, create an issue with:

```bash
# Attach these
sqlite3 .worktrees/content/editions/agents/state.db "SELECT date, items_featured, items_papers, items_news, items_blogs FROM runs ORDER BY date DESC LIMIT 3;"
tail -100 logs/agents/run-$(date +%Y-%m-%d).log
```

---

## Further Reading

- [Debugging and Diagnostics Playbook](debugging-guide.md) — full troubleshooting guide
- [LLM Error Handling Guide](llm-error-handling-guide.md) — ranker/writer failures and retries
- [Edition Tuning Guide](edition-tuning-guide.md) — adjusting keywords, sources, thresholds
- [Ranking Rubric](ranking-rubric.md) — understanding the scoring system
