# Shell Architecture Guide

## Overview

The agent-newsletter pipeline is orchestrated through a layer of **shell scripts** that coordinate Python stages, manage execution locks, handle logging, and control the content branch. This guide explains the shell architecture, the **contracts** that define how shell libraries work, and patterns for understanding and extending orchestration logic.

## Why Shell?

The pipeline's heart is Python (fetch, prefilter, rank, write, publish), but orchestration is pure shell for these reasons:

1. **Scheduler compatibility** — launchd (macOS) and cron (Linux) invoke shell scripts directly
2. **Git operations** — committing and pushing content-branch updates is easiest in shell
3. **Process management** — running multiple editions in parallel, taking locks, and tracking PIDs
4. **Environment flexibility** — loading `.env` files and selecting Python interpreters before Python starts

The scripts are bash and need **Bash 4.2 or newer** (associative arrays, `declare -g`) and `flock`. Stock macOS ships Bash 3.2 and no `flock`, so install both there.

---

## The Contract Pattern

Shell libraries in this project follow a **single-source contract** pattern: each library's functionality lives in exactly one file (enforced by `tests/test_*_single_source.py`). This pattern ensures:

- **No hidden dependencies** — sourcing a library has predictable behavior
- **Testability** — tests verify that the contract is not split across files
- **Discoverability** — developers know where to find orchestration logic

Each library declares its contract in a header comment, which specifies:
- **Purpose** — what problem it solves
- **Functions** — public API (what other scripts call)
- **Inputs/Outputs** — environment variables read, shell variables/arrays set
- **Failure modes** — what happens when things go wrong

---

## The Six Shell Contracts

### 1. runlog.sh — Run Logging and Notifications

**Purpose:** Provides unified run-log formatting, status markers, and alert notifications.

**Used by:** `run.sh`, `scripts/run_edition.sh`, `scripts/watchdog.sh`, `watchdog.sh`

**Functions:**
- `ts` — print an ISO timestamp
- `log <message>` — print `<ts> [run] <message>` to stdout (`run.sh` and `run_edition.sh` `tee` stdout into the log files)
- `notify <title> <body>` — send a notification (macOS `osascript`, Linux `notify-send`, or webhook POST)

**Environment variables (read):**
- `WATCHDOG_WEBHOOK_URL` (optional) — POST every alert here (e.g., ntfy topic URL)

**Run-log paths (built by `runlog_path` / `runlog_summary_path`):**
- `logs/<slug>/run-YYYY-MM-DD.log` — full log for one edition's run
- `logs/run-YYYY-MM-DD.log` — orchestrator summary (one line per edition)

**Standard markers:**
- `── <stage> ── start` — stage starting
- `── <stage> ── ok` — stage completed successfully
- `[run] DONE` — run completed (at end of edition log)
- `[run] FAILED at stage=<name> rc=<n>` — run failed at a stage

**Example:**
```bash
source scripts/runlog.sh
log "fetch: fetching $(date) items..."
# ... do work ...
notify "Pipeline failed" "rank.py exited 1 on edition=$EDITION"
```

---

### 2. pyrunner.sh — Python Interpreter Selection

**Purpose:** Selects which Python interpreter to use, with fallback chain for robustness.

**Used by:** `run.sh`, `scripts/watchdog.sh`

**Functions:**
- `pyrunner_select <repo-root> <mode>` — set `PY_RUN` (array) and `PY_RUN_SOURCE` (why it was chosen)

**Modes:**
- `run` — production use (in `run.sh`): tries `NEWSLETTER_PYTHON`, then `uv run python` (with 45-second timeout), then `.venv/bin/python`, then fails
- `check` — hourly watchdog (in `scripts/watchdog.sh`): tries `NEWSLETTER_PYTHON`, then `.venv/bin/python`, then `python3` (no uv timeout to prevent watchdog stalling)

**Environment variables (read):**
- `NEWSLETTER_PYTHON` (optional) — override the selection (e.g., `"/usr/bin/python3"` or `"uv run python"`)

**Shell variables (set):**
- `PY_RUN` (array) — command to run Python (e.g., `("uv" "run" "python")` or `("/home/user/.venv/bin/python")`)
- `PY_RUN_SOURCE` (string) — why it was chosen and where it came from

**Failure modes:**
- Returns 0 on success
- Returns 1 if no usable Python is found (`run` mode only; `check` mode always falls back to `python3`)
- Returns 2 if the mode is unknown

**Why the timeout?** On pod infrastructure, `uv` is a lazy installer that can hang if it cannot reach GitHub (see header comments in `scripts/pyrunner.sh`). The 45-second timeout prevents `run.sh` stalling when `uv` is broken.

**Example:**
```bash
source scripts/pyrunner.sh
if ! pyrunner_select "$(pwd)" run; then
  echo "ERROR: no python interpreter available" >&2
  exit 1
fi
"${PY_RUN[@]}" scripts/fetch.py || exit 1
```

---

### 3. envfiles.sh — Environment Configuration

**Purpose:** Loads environment variables from `.env` files in a standard order.

**Used by:** `run.sh`, `scripts/watchdog.sh`, `watchdog.sh`

**Functions:**
- `envfiles_load <repo-root>` — source `~/.config/agent-newsletter/env` (if it exists), then `.env` (in the repo), with latter overriding former

**Environment variables (read):**
- `HOME` — used to find `~/.config/agent-newsletter/env`

**Variables set by `.env` / `~/.config/agent-newsletter/env`:**
- `LLM_BASE_URL`, `LLM_API_KEY` — LLM endpoint credentials
- `RANKER_MODEL`, `WRITER_MODEL` — model IDs
- `STALE_HOURS` (optional) — watchdog threshold (default 36)
- `WATCHDOG_WEBHOOK_URL` (optional) — webhook URL for alerts
- `NEWSLETTER_PYTHON` (optional) — override Python interpreter selection
- `BUDGET_USD` (optional, unused yet) — cost cap

**Pattern:** Uses `set -a; . ~/.config/…; . .env; set +a` to source files with all variables exported automatically (later files override earlier ones).

**Example:**
```bash
source scripts/envfiles.sh
envfiles_load "$(pwd)"
echo "LLM_BASE_URL=$LLM_BASE_URL"  # now set
```

---

### 4. runlock.sh — Single-Run Lock

**Purpose:** Ensures only one `run.sh` instance runs at a time, preventing concurrent runs that would corrupt `state.db`.

**Used by:** `run.sh`, `scripts/watchdog.sh`

**Functions:**
- `runlock_run_path <repo-root>` / `runlock_self_path <repo-root>` — print the two lock file paths
- `runlock_available` — 0 if `flock` is on `PATH`
- `runlock_acquire <fd> <file>` — open `<file>` on a one-digit descriptor and take the lock **without waiting**; it is held until the shell exits
- `runlock_held <file>` — probe whether another process holds the lock, without keeping it

**Lock files (gitignored):**
- `.watchdog.lock` — held by `run.sh` for the duration of a full run (all editions)
- `.watchdog-self.lock` — held by `scripts/watchdog.sh` (the self-heal watchdog) while it re-runs editions

**Return codes:**

| Code | `runlock_acquire` | `runlock_held` |
|------|-------------------|----------------|
| 0 | lock acquired | another process holds it |
| 1 | another process holds it | free |
| 2 | `flock` not installed | `flock` not installed |
| 64 | bad descriptor argument | n/a |

Callers must treat 2 as a failure, never as "lock held": `run.sh` alerts and exits 1, and `scripts/watchdog.sh` prints `STATUS: FAILED <date> no-flock`. On macOS, `flock` has to be installed separately (for example with Homebrew).

**Example:**
```bash
source scripts/runlock.sh
rc=0
runlock_acquire 9 "$(runlock_run_path "$(pwd)")" || rc=$?
if [ "$rc" -ne 0 ]; then
  echo "cannot take the run lock (rc=$rc)" >&2
  exit 1
fi
# ... do work under lock ...
# the lock is released when the shell exits
```

---

### 5. contentbranch.sh — Content Branch Contract

**Purpose:** Defines where the `content` branch (which holds `state.db` and issue files) is checked out and how its run commits are named. It runs no git commands itself.

**Used by:** `run.sh`, `scripts/run_edition.sh`, `scripts/watchdog.sh`, `watchdog.sh`

**Functions:**
- `content_worktree_path <repo-root>` — print `<repo-root>/.worktrees/content`
- `content_run_subject <slug> <date>` — print `newsletter(<slug>): <date> daily run`
- `content_failed_subject <slug> <date> <attempt> <stage>` — print `newsletter(<slug>): <date> attempt <n> failed at <stage>`

**Regex patterns (defined in the file):**
- `CONTENT_DAILY_RUN_RE` — matches successful daily-run subjects only; `watchdog.sh` uses it to measure staleness, so failed attempts do not reset the clock

**Who does the git work:** `run.sh` creates the worktree on first run and pulls it; `scripts/run_edition.sh` commits and pushes `editions/<slug>/` after each edition. Do not commit to `content` by hand (see [AGENTS.md](../AGENTS.md)).

**Example (read-only):**
```bash
source scripts/contentbranch.sh
git -C "$(content_worktree_path "$(pwd)")" log -1 -E --grep="$CONTENT_DAILY_RUN_RE"
```

---

### 6. editionlist.sh — Edition Query Contract

**Purpose:** Provides a stable interface to query edition status (live, draft, paused, invalid).

**Used by:** `run.sh`, `scripts/watchdog.sh`

**Functions:**
- `editionlist_load <python command...>` — run `<python...> scripts/edition.py list` from the repo root and parse the output; returns the command's non-zero status on failure
- `editionlist_is_paused <status>` — 0 if a daily run skips an edition with this status
- `editionlist_is_invalid <status>` — 0 if the status means the edition's config does not load

**Shell variables set (by `editionlist_load`):**
- `EDITION_SLUGS` (array) — edition slugs in run order
- `EDITION_STATUS_OF` (associative array, slug to status) — `live`, `draft`, `paused` or `invalid`

**Python interface:** `scripts/edition.py list` prints one `slug<TAB>status<TAB>name` line per edition. The shell contract keeps the slug and status; it discards the name.

**Example:**
```bash
source scripts/editionlist.sh
editionlist_load uv run python || exit 1
for slug in "${EDITION_SLUGS[@]}"; do
  editionlist_is_paused "${EDITION_STATUS_OF[$slug]}" && continue
  echo "$slug: ${EDITION_STATUS_OF[$slug]}"
done
```

---

## Orchestration Flow

The pipeline orchestration follows this hierarchy:

```
launchd / cron
    │
    └─ ./run.sh (main orchestrator)
         │ sources: runlog.sh, contentbranch.sh, envfiles.sh, runlock.sh, pyrunner.sh, editionlist.sh
         │
         └─ (for each edition) → ./scripts/run_edition.sh
                                     │ sources: runlog.sh, contentbranch.sh
                                     │
                                     ├─ scripts/fetch.py
                                     ├─ scripts/prefilter.py
                                     ├─ scripts/rank.py
                                     ├─ scripts/write.py
                                     ├─ scripts/publish.py
                                     └─ git commit and push editions/<slug>/ on content

watchdog.sh (hourly, monitors staleness)
    │ sources: envfiles.sh, runlog.sh, contentbranch.sh
    │
    └─ is the newest `newsletter(<slug>): <date> daily run` commit on `content`
       (any edition) older than STALE_HOURS? If so, notify

scripts/watchdog.sh (self-heal)
    │ sources: runlog.sh, runlock.sh, contentbranch.sh, envfiles.sh, pyrunner.sh, editionlist.sh
    │
    ├─ check whether each draft/live edition's log for today has the DONE marker
    ├─ for those without it: run.sh --edition <slug> ... (unless a run is in flight)
    └─ report STATUS: ALREADY_RAN, IN_PROGRESS, HEALED or FAILED
```

**Key points:**
1. `run.sh` acquires `.watchdog.lock` for the entire run (prevents concurrent runs)
2. Editions run sequentially, in the order given by each edition's `order` field
3. Each edition runs in its own child process under `run.sh`, so failures don't block others
4. `run.sh` picks the interpreter with `pyrunner.sh` and exports it as `NEWSLETTER_PYTHON`, which `run_edition.sh` uses for every stage
5. Logging goes to `logs/<slug>/run-<date>.log` with standard markers
6. `run_edition.sh` pushes `content` after each edition, so one edition's issue goes live without waiting for the others

---

## Test Enforcement

Each shell contract has a corresponding test that enforces its single-source constraint:

| Library | Test | Other shell scripts must not |
|---------|------|------------------------------|
| `runlog.sh` | `tests/test_run_log_single_source.py` | spell the log path or markers, or define `ts`, `log` or `notify` |
| `pyrunner.sh` | `tests/test_python_runner_single_source.py` | spell the venv path or probe `uv` |
| `envfiles.sh` | `tests/test_env_files_single_source.py` | spell the env file paths |
| `runlock.sh` | `tests/test_run_lock_single_source.py` | call `flock` or spell the lock paths |
| `contentbranch.sh` | `tests/test_content_branch_single_source.py` | spell the worktree path, run-commit subjects or regex |
| `editionlist.sh` | `tests/test_edition_list_single_source.py` | run `edition.py list` or compare statuses to `paused` / `invalid` |

These tests prevent accidental code duplication or "function creep" into multiple files.

---

## Patterns for Working with the Orchestration Layer

### Reading the Shell Scripts

1. **Start with `run.sh`** — it's the entry point and reads like orchestration pseudocode
2. **Follow sourced files in order** — each library solves one problem
3. **Check the test file** — `tests/test_*_single_source.py` shows what functions are public

### Adding a New Orchestration Concept

If you need to add a new shell library (e.g., a "configuration validation" contract):

1. **Create `scripts/your_contract.sh`** with clear header documentation
2. **Add a test** `tests/test_your_contract_single_source.py` to enforce single-source
3. **Source it in `run.sh`** where it's used
4. **Document it here** in this guide

### Debugging Orchestration

When `run.sh` fails or behaves unexpectedly:

1. **Check the log file** — `logs/run-$(date +%Y-%m-%d).log` shows orchestrator summary
2. **Check the edition log** — `logs/<slug>/run-$(date +%Y-%m-%d).log` shows full output with markers
3. **Check the lock** — the lock file stays on disk after a run, so its presence means nothing. `flock -n .watchdog.lock true` fails only while a run holds it
4. **Trace a function** — source the library manually and call its functions in bash to debug
5. **Check environment** — `envfiles_load` issues often stem from unset `.env` variables

Example debug session:
```bash
cd /path/to/agent-newsletter
source scripts/envfiles.sh
envfiles_load .
echo "LLM_BASE_URL=$LLM_BASE_URL"
source scripts/pyrunner.sh
pyrunner_select . run && echo "PY_RUN=${PY_RUN[*]}"
```

### Modifying run.sh

`run.sh` is the orchestrator. Before modifying it:

1. **Understand the flags** — `--edition`, `--force`, `--refetch`, `--failed`
2. **Preserve idempotency** — if `run.sh` is killed and restarted, it should resume gracefully
3. **Preserve the lock** — releases only when `run.sh` exits (do not manually release it)
4. **Test the flow** — manually run `./run.sh --edition agents` and verify logs

---

## Related Documentation

- [CONTRIBUTING.md](../CONTRIBUTING.md) — PR workflow, branch model
- [operations-runbook.md](operations-runbook.md) — common operational tasks
- [run-strategies-and-recovery.md](run-strategies-and-recovery.md) — when to use `--force`, `--refetch`, `--failed`
- [ai-ops-runbook.md](ai-ops-runbook.md) — incident response and monitoring

---

*For the full implementation details, read the source files:*
- `run.sh`
- `scripts/run_edition.sh`
- `scripts/*.sh` (each library)
- `tests/test_*_single_source.py` (test enforcement)
