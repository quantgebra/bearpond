---
name: bearpond
description: >-
  Work with BearPond data repositories and local workspaces using the bearpond CLI.
  Use when listing or browsing remote BearPond repositories, checking repository size
  and commit history, cloning or pulling full or filtered (--query / --seq) mirrors,
  staging and committing data files, reverting a repository to an earlier manifest
  version, or querying a pulled BearPond mirror locally with DuckDB, Polars, or pandas.
---

# BearPond Client Workflow (`bearpond`)

BearPond is a transactional, content-addressed file ledger ("pull-then-query locally"). Writers publish atomic multi-file commits; readers maintain sha256-verified local mirrors and query them directly with DuckDB, Polars, pandas, or any local tool.

## Core Guardrails

1. **Inspect before pulling.** Data repositories can be tens or hundreds of gigabytes. Always run `bearpond repo-info` and `bearpond ls` (or `bearpond pull --dry-run`) to check file counts, byte size, and partition directories before cloning or pulling a full mirror.
2. **Prefer filtered views (`--query`) for large lakes.** Use Hive-style path segments (`--query year=2026 month=12`) so the workspace only downloads the partitions needed for the task.
3. **Handles both coarse and small-file trees.** BearPond automatically batches and packs small files (`< 1 MiB`) into compressed commit packfiles while streaming large files (`>= 1 MiB`) directly, and caches `(mtime_ns, size)` locally in `.bearpond/workspace.sqlite`. Prefer coarse columnar files (`date=2026-12-15/equities.parquet`) for analytical tables when you control the schema, while multi-thousand-file JSON/CSV trees work out of the box.
4. **Never touch `.bearpond/` directly.** Workspace state (`.bearpond/workspace.sqlite`) is managed exclusively by `bearpond` commands and stores only current workspace state (never history). Exclude `.bearpond` if scanning all files in a workspace directory.
5. **No-op commits are rejected.** BearPond rejects empty transactions and identical-content updates; check `bearpond status` before running `bearpond commit`.

## Authentication

Every command that talks to a server resolves credentials in this order:
1. `--token bp_...` flag
2. `$BEARPOND_TOKEN` environment variable (standard for CI and agent environments)
3. Saved per-server key in `~/.config/bearpond/credentials` from `bearpond login <server-url>`

To save an API key (created on the server's `/account/keys` page) without echoing it:
```bash
bearpond login https://bearpond.example.com --token "$MY_KEY"
# or pipe via stdin:
printf '%s\n' "$MY_KEY" | bearpond login https://bearpond.example.com
```

## 1. Remote Discovery & Inspection (No Clone Required)

Inspect what is on a server before creating a local workspace:

```bash
# List all repositories the current key may read
bearpond repo-list https://bearpond.example.com

# Show current seq (manifest-00000042), file count, total size, and latest commit
bearpond repo-info https://bearpond.example.com/equities

# Browse top-level directories and files, then drill into partitions
bearpond ls https://bearpond.example.com/equities
bearpond ls https://bearpond.example.com/equities year=2026/month=12

# Read recent commit history without cloning
bearpond log https://bearpond.example.com/equities --limit 10
```

Inside an existing cloned workspace, omit the URL (`bearpond repo-info`, `bearpond ls [path]`, `bearpond log`).

## 2. Cloning & Pulling Data

`bearpond clone` is the only way a local workspace is created; afterward the workspace remembers its remote in `.bearpond/workspace.sqlite`.

```bash
# Clone only specific partitions (AND within one --query, OR across repeated --query flags)
bearpond clone https://bearpond.example.com/equities ./equities --query year=2026 month=12

# Clone an entire repository (only after verifying size with repo-info)
bearpond clone https://bearpond.example.com/reference ./reference
```

Inside a cloned workspace:

```bash
# Preview what a pull would download or prune without modifying disk
bearpond pull --dry-run

# Update the workspace's current view (full mirror or saved --query) to the latest seq
bearpond pull

# Pin a specific historical version for reproducible analysis
bearpond pull --seq 42

# Change the tracked subset (requires no staged changes; prunes files outside the new query)
bearpond pull --query year=2026 month=11 --query year=2026 month=12

# Expand a filtered workspace back to a full mirror
bearpond pull --query

# Show the workspace's configured remote (<server>/<repo>), or repoint after a server repository rename
bearpond remote
bearpond remote https://bearpond.example.com/renamed-equities
# (or pass just the new repo name to keep the workspace's current server URL: `bearpond remote renamed-equities`)
```

## 3. Querying a Pulled Mirror Locally

BearPond stores verified files in their natural directory layout on local disk, ready for in-process analytical engines:

```python
import duckdb

# DuckDB reads Hive-partitioned Parquet directly from the workspace
df = duckdb.sql(
    "SELECT * FROM read_parquet('equities/year=*/month=*/*.parquet', hive_partitioning=true) "
    "WHERE symbol = 'AAPL'"
).pl()
```

## 4. Publishing Changes (`add`, `rm`, `status`, `commit`, `revert`)

Staging is offline and local; `commit` performs `begin` -> streaming upload -> atomic `commit` in one transaction (and aborts automatically on error).

```bash
# Create or rename a repository on the server (requires admin permission)
bearpond repo-create https://bearpond.example.com/new-dataset
bearpond repo-rename https://bearpond.example.com/new-dataset renamed-dataset

# Inside a cloned workspace: stage new/modified files or directories, and stage removals
bearpond add ./year=2026/month=12/bars.parquet
bearpond rm ./year=2026/month=11/obsolete.parquet

# Or reconcile all additions, updates, and deletions across the workspace (or under given paths) at once
bearpond add -A

# Verify staged additions/updates/removals and check for drift
bearpond status

# Upload all staged files and atomically advance the repository seq (--if-staged exits 0 when nothing is staged)
bearpond commit -m "ingest 2026-12 daily bars"
bearpond commit --if-staged -m "nightly sync"
```

If `commit` fails with `409 Conflict`, another writer modified one of the same paths since your workspace's base `seq`. Run `bearpond pull` (after setting aside local edits if needed), re-apply your changes, and commit again.

To roll a repository back to an earlier version (records a new forward commit restoring `--seq`'s manifest without transferring file bytes):
```bash
bearpond revert --seq 41 -m "roll back bad 2026-12 ingest"
bearpond pull
```
