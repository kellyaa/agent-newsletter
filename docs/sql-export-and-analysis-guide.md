# SQL Export and Data Analysis Guide

The newsletter's `state.db` SQLite database contains a complete history of items fetched, ranked, and published. This guide covers how to export data for external analysis, build custom reports, and audit the pipeline's decisions.

## Quick Start: Export Patterns

### CSV Export by Date Range

Export published items (featured and appendix) to CSV. `published_date` is the issue date; `published_at` is when the source published the item:

```bash
EDITION=agents
sqlite3 .worktrees/content/editions/agents/state.db << 'SQL' | head -100
.headers on
.mode csv
.output featured_items.csv
SELECT 
  published_date as date,
  source,
  title,
  author,
  score,
  section,
  tags
FROM items
WHERE status = 'published'
  AND published_date >= '2026-10-01'
  AND published_date < '2026-11-01'
ORDER BY published_date DESC, score DESC;
.output stdout
SQL
```

### JSON Export for API Integration

Export run metrics in JSON for dashboards or monitoring systems:

```bash
sqlite3 .worktrees/content/editions/agents/state.db << 'SQL'
SELECT json_object(
  'date', date,
  'featured', items_featured,
  'papers', items_papers,
  'news', items_news,
  'blogs', items_blogs,
  'tokens_in', tokens_in,
  'tokens_out', tokens_out,
  'duration_s', duration_seconds,
  'tokens_per_featured', 
    ROUND(CAST(tokens_in + tokens_out AS REAL) / items_featured, 1)
) as metrics
FROM runs
WHERE date >= date('now', '-30 days')
ORDER BY date DESC;
SQL
```

---

## Common Analysis Scenarios

### Source Performance Analysis

Track which sources consistently produce high-scoring items:

```bash
sqlite3 .worktrees/content/editions/agents/state.db << 'SQL'
SELECT 
  source,
  COUNT(*) as fetched,
  SUM(status IN ('featured', 'appendix', 'published')) as kept,
  ROUND(AVG(score), 1) as avg_score,
  MAX(score) as max_score,
  ROUND(100.0 * SUM(status IN ('featured', 'appendix', 'published')) / COUNT(*), 1) as kept_pct
FROM items
WHERE fetched_at >= date('now', '-60 days')
GROUP BY source
ORDER BY kept DESC
LIMIT 20;
SQL
```

**Interpretation:**
- **`kept`** counts rows that reached an issue (featured or appendix); the issue files say which were featured
- A source with many rows and a very low `kept_pct` may need a narrower query
- A broken source has no new rows at all, so it is missing here: use `uv run scripts/dead_sources.py`

### Item Deduplication Audit

Examine cross-day re-appearances and the dedup mechanism:

```bash
sqlite3 .worktrees/content/editions/agents/state.db << 'SQL'
SELECT title, appearances, first_seen_date, last_seen_date, status, published_date
FROM items
WHERE appearances > 1
ORDER BY appearances DESC
LIMIT 20;
SQL
```

**Key fields:** there is one row per canonical URL.
- **`appearances`** > 1 = fetch saw the item on more than one run date
- **`published_date`** = the one issue that published it, if any

### LLM Cost Tracking

Monitor per-model token usage and identify cost trends:

```bash
sqlite3 .worktrees/content/editions/agents/state.db << 'SQL'
SELECT 
  date,
  notes,
  tokens_in,
  tokens_out,
  tokens_in + tokens_out as total_tokens,
  items_featured,
  ROUND(CAST(tokens_in + tokens_out AS REAL) / items_featured, 0) as tokens_per_item
FROM runs
WHERE date >= date('now', '-90 days')
ORDER BY date DESC;
SQL
```

**Analysis tips:**
- **`tokens_per_item`** trend upward? = ranker processing more candidates (tighten keyword gate or check recency)
- Model changes are visible in `notes` (`models=<label>:<model>,...`; plain text, not JSON)
- Use `tokens_in` + `tokens_out` × your provider's per-token price to calculate actual cost (since `cost_usd` is not yet populated)

### Editorial Impact: Section Balance

Track how featured items are distributed across sections over time:

```bash
sqlite3 .worktrees/content/editions/agents/state.db << 'SQL'
SELECT 
  date,
  items_papers,
  items_news,
  items_blogs,
  items_featured,
  ROUND(100.0 * items_papers / items_featured, 0) as papers_pct,
  ROUND(100.0 * items_news / items_featured, 0) as news_pct,
  ROUND(100.0 * items_blogs / items_featured, 0) as blogs_pct
FROM runs
WHERE date >= date('now', '-60 days')
ORDER BY date DESC;
SQL
```

Check if section balance matches your edition's thresholds (defined in `editions/<slug>/edition.yaml`).

---

## Advanced Exports

### Export for Audit Trail (Compliance)

Create a detailed audit log of all published items with ranker rationale:

```bash
sqlite3 .worktrees/content/editions/agents/state.db << 'SQL'
SELECT 
  published_date as publication_date,
  source,
  title,
  url,
  score,
  section,
  why as ranker_rationale,
  tags as keywords,
  (SELECT started_at FROM run_attempts
   WHERE date = items.published_date
   ORDER BY attempt DESC LIMIT 1) as run_started_at
FROM items
WHERE status = 'published'
  AND published_date >= '2026-01-01'
ORDER BY published_date DESC;
SQL
```

Export to CSV (add `.mode csv` before the SELECT) for archival or regulatory review.

### Batch Export: All Items and Their Scores

Export the complete dataset for offline analysis:

```bash
sqlite3 .worktrees/content/editions/agents/state.db << 'SQL'
.headers on
.mode csv
.output full_export.csv

SELECT * FROM items
WHERE fetched_at >= date('now', '-180 days')
ORDER BY fetched_at DESC;

.output stdout
SQL

# Verify export size
wc -l full_export.csv
```

This is useful for:
- Training custom ranking models
- Analyzing editorial bias
- Computing per-source quality metrics
- Sharing anonymized data with collaborators

### Performance Trending Report

Create a weekly/monthly summary of pipeline performance:

```bash
sqlite3 .worktrees/content/editions/agents/state.db << 'SQL'
SELECT 
  strftime('%Y-W%W', date) as week,
  COUNT(*) as runs,
  ROUND(AVG(items_featured), 1) as avg_featured,
  ROUND(AVG(tokens_in + tokens_out), 0) as avg_tokens,
  ROUND(AVG(duration_seconds), 0) as avg_duration_s,
  ROUND(AVG(CAST(tokens_in + tokens_out AS REAL) / items_featured), 0) as avg_tokens_per_item
FROM runs
WHERE date >= date('now', '-90 days')
GROUP BY week
ORDER BY week DESC;
SQL
```

---

## Piping Data to External Tools

### Export to Pandas (Python)

Read state.db directly into Python for analysis:

```python
import sqlite3
import pandas as pd

conn = sqlite3.connect(".worktrees/content/editions/agents/state.db")

# Read items as DataFrame
items = pd.read_sql_query("""
    SELECT published_date, source, score, section, status
    FROM items
    WHERE status = 'published'
    ORDER BY published_date DESC
""", conn)

# Analyze by section
section_stats = items.groupby('section')['score'].agg(['count', 'mean', 'std'])
print(section_stats)

conn.close()
```

### Real-time Monitoring Script

Watch `run_attempts` table for failures in real-time:

```bash
#!/bin/bash
EDITION=agents
DB=".worktrees/content/editions/$EDITION/state.db"

watch -n 60 "sqlite3 $DB \"SELECT outcome, failed_stage, COUNT(*) AS attempts
  FROM run_attempts WHERE date = date('now','localtime')
  GROUP BY outcome, failed_stage\""
```

---

## Data Privacy & Retention

### What's Stored in state.db

✅ **Safe to share (public data only):**
- Item URLs and titles (from public RSS/arXiv/HN)
- Ranker scores and tags
- Metadata (fetch date, source ID, section)
- Run metrics (tokens, duration, item counts)

❌ **Never share:**
- LLM API keys (stored in `.env`, not in DB)
- Prompt context or rationales (ranker's `why` field may contain sensitive reasoning)
- `run_attempts` table may reveal internal infrastructure details

### Selective Export

Export only safe fields for sharing with analysts:

```bash
sqlite3 .worktrees/content/editions/agents/state.db << 'SQL'
SELECT 
  published_date as date,
  source,
  title,
  url,
  score,
  section,
  tags
FROM items
WHERE status = 'published'
ORDER BY published_date DESC;
SQL
```

Omit `why` (ranker rationale), model info, and timing data if sharing outside your team.

---

## Tips & Troubleshooting

| Issue | Solution |
|-------|----------|
| `database is locked` | Another process is writing to state.db (a run is in progress). Wait for it to finish. |
| `no such table` | Table doesn't exist yet (new editions start with an empty schema). Run a pipeline stage first to initialize it. |
| `query too slow` | Add `WHERE fetched_at >= date(...)` to limit rows. |
| CSV export is huge | Use date filters and status predicates to limit output. Consider exporting to Parquet instead of CSV for large datasets. |
| `NULL` scores on recent items | Items are still in `candidate` status; ranker hasn't scored them yet. Check `status` column. |

---

## See Also

- [Database Schema and Querying Guide](database-schema-guide.md) — table definitions, column meanings, and troubleshooting queries
- [Performance and Cost Guide](performance-and-cost-guide.md) — token usage, cost tracking, optimization strategies
- [metrics.md](metrics.md) — reference for every recorded metric
