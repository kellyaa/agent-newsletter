# Database Schema and Querying Guide

The pipeline's state is one SQLite file per edition, committed to the `content` branch. This guide explains what the schema contains, how to query it, and how to interpret results for debugging and monitoring. The authoritative definition is `SCHEMA` in `scripts/db.py`.

Run the commands below from the repo root. The database is in the content worktree, at `.worktrees/content/editions/<slug>/state.db`. A path outside the worktree is a different file, and `sqlite3` silently creates an empty one if it does not exist.

## Quick Start: Common Queries

```bash
# See recent run summaries
sqlite3 .worktrees/content/editions/agents/state.db \
  "SELECT date, items_featured, items_papers, items_news, items_blogs,
          tokens_in, tokens_out FROM runs ORDER BY date DESC LIMIT 7;"

# Check whether today's run completed (highest attempt = latest)
sqlite3 .worktrees/content/editions/agents/state.db \
  "SELECT attempt, outcome, failed_stage, exit_code FROM run_attempts
   WHERE date = date('now','localtime') ORDER BY attempt DESC LIMIT 1;"

# Find an item by title (partial match)
sqlite3 .worktrees/content/editions/agents/state.db \
  "SELECT id, title, source, status, score FROM items
   WHERE title LIKE '%llm%agents%' LIMIT 5;"

# See what the last three days' issues published (featured and appendix)
sqlite3 .worktrees/content/editions/agents/state.db \
  "SELECT published_date, section, score, source, title FROM items
   WHERE published_date >= date('now', '-3 days')
   ORDER BY published_date DESC, score DESC;"
```

## Schema Overview

### Main Tables

#### `items`: every fetched item

| Column | Type | Meaning |
|--------|------|---------|
| `id` | TEXT PRIMARY KEY | SHA-256 of the canonical URL (dedup key) |
| `source` | TEXT | `<prefix>:<source id>` (`arxiv:arxiv-agents`, `rss:simonw`, `gh:<owner>/<repo>`) |
| `url` | TEXT | Original URL |
| `canonical_url` | TEXT | Normalized URL (see `scripts/urls.py`) |
| `title` | TEXT | Item title |
| `author` | TEXT | Author, if the source gave one |
| `published_at` | TEXT | When the **source** published the item (ISO 8601). Not the issue date |
| `fetched_at` | TEXT | When the pipeline fetched it |
| `raw_text` | TEXT | Abstract or summary text from the source |
| `score` | INTEGER | Ranker score 0-10 (NULL if unscored) |
| `tags` | TEXT | JSON array of tags |
| `section` | TEXT | `papers`, `news` or `blogs` |
| `section_override` | TEXT | Per-source section override from `sources.yaml` |
| `keyword_gate_bypass` | INTEGER | 1 if the source skips the keyword gate |
| `recency_days_override` | INTEGER | Per-source recency window, if set |
| `why` | TEXT | Ranker's one-sentence justification |
| `status` | TEXT | Lifecycle state (below) |
| `first_seen_date` | TEXT | Run date the item was first fetched |
| `last_seen_date` | TEXT | Run date fetch last saw it |
| `appearances` | INTEGER | Number of run dates fetch has seen it |
| `times_competed` | INTEGER | Papers pool: days the paper competed and stayed in the pool (at most one per run date); ages out at `PAPER_POOL_MAX_COMPETES` |
| `last_competed_date` | TEXT | Run date `times_competed` was last bumped, so a retried day is not counted twice |
| `published_date` | TEXT | Run date of the issue that published it (NULL if unpublished) |

#### Item Lifecycle: `status` Values

- **`new`**: just fetched, not yet processed by prefilter.
- **`candidate`**: passed the prefilter gates and is waiting for a ranking decision. A paper that cleared `featured_min` but lost the section cap also stays here.
- **`featured`**: chosen by rank (score at or above the section's `featured_min`, within its cap), not yet published.
- **`appendix`**: scored at or above `appendix_min` without a featured slot, not yet published.
- **`dropped`**: rejected by prefilter, ranked below `appendix_min`, or aged out of the papers pool after competing.
- **`published`**: was in a published issue, featured or appendix. It never re-ranks unless the day is reset.
- **`expired_unjudged`**: a paper that aged out of the pool before the ranker ever saw it.

Thresholds and caps are in `editions/<slug>/edition.yaml` under `sections:`. After publish, `status` no longer says whether a row was featured or appendix; the issue file does.

#### `runs`: one row per published issue

| Column | Type | Meaning |
|--------|------|---------|
| `date` | TEXT PRIMARY KEY | Issue date (YYYY-MM-DD) |
| `items_fetched` | INTEGER | Items fetch saw on this run date |
| `items_candidate` | INTEGER | Items that made the issue: featured plus appendix |
| `items_featured` | INTEGER | Featured items across all sections |
| `items_papers` | INTEGER | Featured papers |
| `items_news` | INTEGER | Featured news items |
| `items_blogs` | INTEGER | Featured blog items |
| `duration_seconds` | INTEGER | Wall-clock runtime |
| `tokens_in` | INTEGER | LLM input tokens, all of the day's attempts |
| `tokens_out` | INTEGER | LLM output tokens |
| `cost_usd` | REAL | Not populated (NULL); price from tokens downstream |
| `notes` | TEXT | Plain text, not JSON: `appendix=N llm_calls=N models=... tokens_by_model=...` |
| `papers_expired_unjudged` | INTEGER | Papers that aged out before the ranker scored them |
| `papers_prerank_cut` | INTEGER | Papers held back by `PAPER_PRERANK_CAP` |

#### `run_attempts`: one row per run of an edition, failed ones included

The primary key is `(date, attempt)`.

| Column | Type | Meaning |
|--------|------|---------|
| `date` | TEXT | Run date |
| `attempt` | INTEGER | 1 for the day's first run, then 2, 3, ... |
| `started_at` | TEXT | Start time (UTC) |
| `finished_at` | TEXT | End time (NULL while running, or if the run died) |
| `outcome` | TEXT | `started` (running or died), `ok` or `failed` |
| `failed_stage` | TEXT | Stage that failed, NULL otherwise |
| `exit_code` | INTEGER | Exit code recorded for the attempt |
| `code_commit` | TEXT | Git commit of the code that ran |
| `code_dirty` | INTEGER | 1 if tracked files differed from that commit |
| `host` | TEXT | Machine that ran it |
| `llm_calls` | INTEGER | LLM calls recorded for this attempt |
| `tokens_in` / `tokens_out` | INTEGER | This attempt's tokens |
| `models` | TEXT | `<label>:<model>` pairs |
| `tokens_by_model` | TEXT | `<model>:<in>/<out>` pairs |

#### `source_fetch_outcomes`: per-source result of each fetch run
One row per source per fetch run, written by `scripts/fetch.py` (issue #572). A source that returns zero items still gets a row, so a dead feed is distinguishable from a quiet one. Re-running fetch for the same day replaces that day's row. Rows older than 90 days are pruned at the end of each fetch.

| Column | Type | Meaning |
|--------|------|---------|
| `run_date` | TEXT | Run date (`RUN_DATE`) |
| `label` | TEXT | Collector label, `<family>/<source id>` (`gh/<owner>/<repo>` for releases); with `run_date` the primary key |
| `family` | TEXT | `rss`, `arxiv`, `hn`, `reddit`, `html` or `gh` |
| `source_id` | TEXT | The source's `id` in `sources.yaml` |
| `items_seen` | INTEGER | Items the collector returned (0 on error) |
| `items_new` | INTEGER | Items not already in `items` |
| `error` | TEXT | `ExceptionType: message` when the collector raised, else NULL |
| `fetched_at` | TEXT | When the source was fetched |

```bash
# Sources that returned nothing in the latest fetch
sqlite3 .worktrees/content/editions/<slug>/state.db \
  "SELECT label, error FROM source_fetch_outcomes
   WHERE run_date = (SELECT MAX(run_date) FROM source_fetch_outcomes) AND items_seen = 0"
```

#### Other tables

- `run_stage_stats` (`date`, `papers_expired_unjudged`, `papers_prerank_cut`): counters prefilter stages for publish to copy onto `runs`.
- `meta` (`key`, `value`): holds `rubric_hash`, the hash of the rendered rank prompt.

---

## Practical Scenarios

### Scenario 1: "Why didn't this paper rank higher?"

```bash
sqlite3 .worktrees/content/editions/agents/state.db << 'SQL'
SELECT id, title, score, section, status, why FROM items
WHERE title LIKE '%Lato%'  -- partial search
LIMIT 1;
SQL
```

If `score` is NULL, the ranker has not scored it. A `candidate` may have been held back by the pre-rank cap, or its ranker call failed; check `logs/<slug>/run-<date>.log`.

### Scenario 2: "Did this URL appear before?"

There is one row per canonical URL, so look at its dates:

```bash
sqlite3 .worktrees/content/editions/agents/state.db << 'SQL'
SELECT status, appearances, first_seen_date, last_seen_date, published_date FROM items
WHERE canonical_url = 'https://arxiv.org/abs/2403.00100';
SQL
```

Publish seals featured and appendix rows as `published`, so a URL should not reach a second issue.

### Scenario 3: "Prefilter was too tight yesterday"

Gate counts are in the log, not the database:

```bash
grep -E "eligible for prefilter|after recency|after keyword gate|after near-dup" \
  logs/agents/run-$(date +%Y-%m-%d).log
```

If the keyword gate is cutting too much, check the `keywords` list in `editions/agents/edition.yaml`.

### Scenario 4: "Cost is creeping up"

```bash
sqlite3 .worktrees/content/editions/agents/state.db << 'SQL'
SELECT date, items_featured, tokens_in, tokens_out,
       (tokens_in + tokens_out) / items_featured AS tokens_per_featured
FROM runs
WHERE date >= date('now', '-30 days')
ORDER BY date DESC;
SQL
```

Rising tokens-per-featured suggests the ranker is processing more candidates or the writer is more verbose.

---

## Tips for Debugging

1. **Always check `run_attempts` first**: it names the stage that failed.
   ```bash
   sqlite3 .worktrees/content/editions/agents/state.db \
     "SELECT date, attempt, outcome, failed_stage, exit_code FROM run_attempts
      ORDER BY date DESC, attempt DESC LIMIT 5;"
   ```

2. **Read the log for the cause**: the database records the stage and exit code, not the error.

3. **`status = 'candidate'` does not mean "low quality"**: it means no final decision yet.

4. **`runs.tokens_in` / `tokens_out` cover the whole day**: every attempt's ranker and writer calls.

---

## See Also

- [Metrics README](metrics/README.md): public metrics definition
- [Debugging Guide](debugging-guide.md): stage-by-stage troubleshooting
- [SPEC.md § Data Model](../SPEC.md#data-model-sqlite): schema design rationale
- [Multi-Edition Operations](multi-edition-operations.md): querying multiple `state.db` files
