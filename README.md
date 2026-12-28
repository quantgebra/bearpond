<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./docs/images/bearpond-wordmark-dark.svg">
    <img src="./docs/images/bearpond-wordmark-light.svg" alt="BearPond" width="360">
  </picture>
</p>

<h3 align="center">Self-hosted transactional data lake and sync client — where bears (Pandas and Polars) come to play</h3>

<p align="center">
  Atomic Multi-File Commits · Content-Addressed Storage · Verified Local Mirrors · OIDC &amp; RBAC · Streamable HTTP MCP
</p>

<p align="center">
  <a href="https://github.com/quantgebra/bearpond/releases">
    <img src="https://img.shields.io/github/v/release/quantgebra/bearpond?include_prereleases&amp;label=release&amp;logo=github&amp;logoColor=white" alt="GitHub Release">
  </a>
  <a href="https://github.com/quantgebra/bearpond/actions/workflows/ci.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/quantgebra/bearpond/ci.yml?branch=main&amp;label=CI&amp;logo=githubactions&amp;logoColor=white" alt="CI Status">
  </a>
  <a href="./LICENSE">
    <img src="https://img.shields.io/badge/license-Apache--2.0-blue?logo=apache&amp;logoColor=white" alt="Apache-2.0 License">
  </a>
  <img src="https://img.shields.io/badge/python-3.11%2B%20%7C%203.13-3776AB?logo=python&amp;logoColor=white" alt="Python 3.11+ / 3.13">
  <img src="https://img.shields.io/badge/HTTP-FastAPI-009688?logo=fastapi&amp;logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/metadata-SQLite%20%7C%20PostgreSQL-4169E1?logo=postgresql&amp;logoColor=white" alt="SQLite and PostgreSQL">
  <img src="https://img.shields.io/badge/AI-MCP%20%2B%20Skills-7C3AED" alt="MCP and Agent Skills">
  <img src="https://img.shields.io/badge/self--hosted-Docker-2496ED?logo=docker&amp;logoColor=white" alt="Docker self-hosted">
</p>

<p align="center">
  <a href="#about-bearpond"><strong>About BearPond</strong></a>
  ·
  <a href="#who-bearpond-is-for"><strong>Who BearPond is for</strong></a>
  ·
  <a href="#why-bearpond"><strong>Why BearPond</strong></a>
  ·
  <a href="#concepts"><strong>Concepts</strong></a>
  ·
  <a href="#features"><strong>Features</strong></a>
  ·
  <a href="#view-more-screenshots"><strong>View more screenshots</strong></a>
  ·
  <a href="#ai-and-mcp-integration"><strong>AI and MCP integration</strong></a>
  ·
  <a href="#quick-start"><strong>Quick Start</strong></a>
  ·
  <a href="#configuration"><strong>Configuration</strong></a>
  ·
  <a href="#repository-structure"><strong>Repository Structure</strong></a>
  ·
  <a href="#technology-stack"><strong>Technology Stack</strong></a>
  ·
  <a href="#local-development"><strong>Local Development</strong></a>
  ·
  <a href="#building-docker-images"><strong>Building Docker Images</strong></a>
  ·
  <a href="#versioning"><strong>Versioning</strong></a>
  ·
  <a href="#project-status"><strong>Project Status</strong></a>
  ·
  <a href="#roadmap"><strong>Roadmap</strong></a>
  ·
  <a href="#contributing"><strong>Contributing</strong></a>
  ·
  <a href="#licensing"><strong>Licensing</strong></a>
  ·
  <a href="#security"><strong>Security</strong></a>
  ·
  <a href="#links"><strong>Links</strong></a>
</p>

<p align="center">
  <img src="./docs/images/repository-browser.png" alt="BearPond — Repository browser and commit history" width="1440" style="max-width: 100%;">
</p>

<p align="center">
  BearPond gives research and engineering teams lakehouse semantics — atomic multi-file commits,
  content-addressed storage, tamper-evident commit chains, verified local mirrors, OIDC/RBAC access control,
  and AI-ready MCP inspection — from a single Python server process, with no Spark, JVM metastore, or S3 gateway.
</p>

---

## About BearPond

BearPond is a central data server and local workspace sync client for versioned collections of files. It is built for teams that want transactional guarantees over Parquet, CSV, and JSON datasets without standing up and operating a multi-service lakehouse stack — an S3 or MinIO object-store cluster, a table-format catalog or metastore (Iceberg REST, Hive Metastore, Glue, Nessie, or Unity Catalog), external commit-coordination and locking services, an S3 versioning gateway, and JVM query engines such as Spark or Trino.

* **On the BearPond server (`bearpond-http`):** A single server process owns the system of record — a metadata database (SQLite by default, or PostgreSQL via one setting) storing every repository's file mappings, hash-chained commit history, in-flight transactions, and OIDC/RBAC access rules; a content-addressed SHA-256 object store on disk (loose blobs for large files and compressed packfiles for small files); the FastAPI HTTP API and read-only Streamable HTTP `/mcp` endpoint; and a zero-build server-rendered Web UI.
* **On BearPond clients (`bearpond`):** Each client workspace is an ordinary local directory of data files plus `.bearpond/workspace.sqlite`, which tracks only the workspace's current state (remote repository, optional subset query, `(mtime_ns, size)` stat cache, and offline staging index — never full historical copies). Clients stage and commit changes atomically to the server, or pull SHA-256-verified full or subset mirrors onto local NVMe disk so applications and notebooks can read the files directly at local speed with DuckDB, Polars, pandas, PyArrow, or R.

Your datasets. Your infrastructure. Local query speed.

## Who BearPond is for

BearPond is a strong fit for:

* **Quantitative research & trading teams** that have outgrown ad-hoc S3 buckets, rsync scripts, or shared network folders held together by naming conventions;
* **Batch ETL pipelines** making atomic daily or intraday commits across tens or thousands of files (daily bars across 10,000+ equities, futures contract histories, point-in-time macro releases, reference tables);
* **Analysts and researchers** running `bearpond pull` (or subset pulls like `exchange=NYSE` and `year=2026`) to maintain a verified local mirror ready for DuckDB and Polars;
* **Self-hosted engineering organizations** that require OIDC SSO (Authentik, Keycloak, Auth0, Okta), per-repository role permissions, and scoped `bp_...` service API keys;
* **Developers using AI coding and research agents** that inspect repository state, directory layouts, and commit lineage safely over read-only MCP.

**Designed for coarse Parquet partitions — and engineered to scale across 100k+ small files.** Columnar analytics shine with coarse partitions (e.g., `date=2026-12-24/equities.parquet` containing all symbols for a date rather than one tiny file per symbol per day). When datasets *do* contain hundreds of thousands of small CSV, JSON, or per-contract files, BearPond automatically coalesces files `< 1 MiB` into compressed commit-scoped packfiles, transfers them in multiplexed `BPB1` streams, serves incremental `/manifest-diff` updates, and tracks workspace state in a local `.bearpond/workspace.sqlite` stat cache.

## Why BearPond

* **Atomic multi-file commits** — clients never observe a half-written batch, and no-op commits are rejected.
* **Loud conflicts instead of silent corruption** — concurrent writers touching the same path fail cleanly with `409 Conflict`.
* **End-to-end SHA-256 integrity** — content-addressed server storage paired with hash verification on every client download.
* **Zero query-engine lock-in** — pull verified files onto local SSD and query with DuckDB, Polars, pandas, or any tool.
* **Operational simplicity** — one Python server process with SQLite or PostgreSQL, built-in Web UI, OIDC/RBAC, and MCP.

The honest comparison against common alternatives:

| Approach | Correctness &amp; operational gaps | Performance vs. BearPond |
|---|---|---|
| **S3 / NAS + `rsync` / `s3 sync` / Dropbox** | Clients can observe a half-written batch; concurrent writers interleave silently; no atomic multi-file snapshot, no end-to-end SHA-256 verification, and no commit history. | **Slow incremental pulls on large trees:** `rsync` and `s3 sync` crawl and `stat` / `LIST` every file in the tree (`O(N)`) on every run just to find a handful of new files, then pay per-file round-trips. BearPond resolves diffs via an indexed SQL `seq` query (`O(Δ)`) and streams small files in multiplexed batches. |
| **S3 + DuckDB / Polars queried in place** | No atomic multi-file commits or point-in-time versions; safe concurrent writers require external locking you build and operate yourself. | **Network latency on every query:** every analytical scan pays S3 `LIST`/`GET` time-to-first-byte (tens of ms per object) and network bandwidth. BearPond pulls verified changes once so repeated DuckDB/Polars queries run at multi-GB/s local NVMe speed. |
| **Git + Git LFS** | Built for line-diffed source code, not multi-gigabyte binary lakes or filtered partition mirrors (`exchange=NYSE`) without carrying repository history. | **Clone bloat &amp; LFS round-trip bottleneck:** full clones copy historical `.git/objects` packs onto every machine, `git status`/`log` walk large tree graphs, and Git LFS fetches binary pointers via separate HTTP transfers. BearPond clients store zero history and batch up to 2,000 small files per HTTP stream. |
| **Delta Lake (`delta-rs`)** | Scoped to individual tables rather than arbitrary multi-table file collections; safe multi-writer commits on plain storage still require external coordination. | **Log replay on metadata/history reads:** inspecting versions or resolving snapshots replays `_delta_log` JSON commits and Parquet checkpoints over storage. BearPond answers `log`, `ls`, and manifest diffs directly from indexed SQLite/PostgreSQL rows in milliseconds. |
| **LakeFS** | Similar git-for-data model, but adds significant operational weight — its own database, S3 gateway, and object-store cluster aimed at cloud scale. | **Gateway &amp; object-store hop on every file read:** reads route through an S3-compatible proxy over object storage rather than streaming straight from disk or indexed packfile byte slices into a local NVMe mirror. |
| **Apache Iceberg / DuckLake** | Table-oriented catalogs requiring engine and catalog support across every tool that reads your data; heavier than a versioned file collection needs. | **Multi-hop metadata indirection:** resolving files or history traverses catalog &rarr; metadata JSON &rarr; manifest list &rarr; Avro manifest files before reading data, versus BearPond's single indexed SQL lookup and local filesystem reads. |

### Why BearPond is fast

* **Incremental `pull` in `O(Δ)`, not `O(N)`:** `bearpond pull` asks `/manifest-diff?from_seq=N`, which runs an indexed SQL range scan (`added_seq > N`, `removed_seq > N`) on the server. Discovering one day's delta takes milliseconds whether the repository tracks 100 files or 500,000 files — no full-tree directory walk or S3 `ListObjectsV2` pagination.
* **Multiplexed batch downloads &amp; zero-copy large-file streaming:** Files `< 1 MiB` live at indexed `(offset, stored_size)` byte slices inside server `BPP1` packfiles and stream to clients in multiplexed `BPB1` batches (up to 2,000 files or 32 MiB per HTTP request), eliminating per-file HTTP/TLS latency. Files `>= 1 MiB` stream directly from the filesystem with zero-copy HTTP serving.
* **Millisecond `log`, `ls`, and local `status`:** Commit summaries store precomputed `+added -removed ~updated` counts indexed by `(repo, seq DESC)`, so `bearpond log` and Web UI history pages render in single-digit milliseconds without loading multi-megabyte file lists. Offline `bearpond status` checks `(mtime_ns, size)` in `.bearpond/workspace.sqlite` first and only hashes files that actually changed on disk.
* **Local NVMe reads with zero historical baggage on clients:** A client workspace holds only the current live files (or a `--query` partition subset), never historical versions — keeping disk usage minimal and giving DuckDB, Polars, and pandas direct local SSD throughput.

**BearPond's side of the trade:** atomic all-or-nothing commits across arbitrary file trees, loud `409 Conflict` detection instead of silent data corruption, fast incremental pulls and batch transfers, built-in RBAC/OIDC, and a tamper-evident hash-chained commit log — in a codebase small enough to read end to end.

### What BearPond is not

* **Not a query engine.** The read model is *pull-then-query-locally*; there is no server-side SQL. Local DuckDB or Polars over an NVMe mirror is faster and simpler than any network query layer.
* **Not a table format.** BearPond versions *files*, not table schemas. There is no server-enforced column schema evolution — you store Parquet, Arrow, CSV, JSON, or model artifacts directly as files.

## Concepts

| Concept | What it is |
|---|---|
| **object** | Distinct file content addressed by its `sha256`. Files `>= 1 MiB` live as loose blobs (`objects/ab/abcdef…`); files `< 1 MiB` coalesce into immutable `BPP1` packfiles (`objects/packs/pack-<id>.pack`). |
| **path** | A file's logical location in a repository, e.g. `exchange=NYSE/year=2026/daily_bars.parquet`. Hive `key=value` directories are recommended for subset pulls, though any clean relative path is valid. |
| **transaction** | An in-flight write unit (`begin` → `upload` → `commit` or `abort`), identified by `txn_uuid`. Aborts drop transaction metadata cleanly without touching committed state. |
| **commit** | The permanent, hash-chained record of a committed transaction: `seq`, `commit_hash`, `parent_commit_hash`, timestamp, author, reason, and exact `added` / `removed` / `updated` file lists. |
| **seq** | The repository's monotonically increasing version number (`0` when empty; `1, 2, …`, formatted as `manifest-00000001`). Every commit advances `seq` by 1; no-op commits are rejected. |
| **manifest** | The complete point-in-time file mapping of a repository at any `seq`, reconstructed on demand from the metadata database or streamed incrementally via `/manifest-diff`. |
| **workspace** | A local clone owning `.bearpond/workspace.sqlite` (remote URL, subset query, `(mtime_ns, size)` stat cache, and offline staging index). |

Three rules keep concurrent writers honest:
1. A path can only be **added** if it is not currently live in the repository.
2. A path can only be **removed** against the exact `sha256` the client observed.
3. A path can only be **updated** against the exact `old_sha256` the client observed, flipping atomically to `new_sha256`.

## Features

### Transactional data versioning & hybrid storage

* Explicit `begin` → `upload` → `commit` / `abort` transaction lifecycle
* Content-before-pointers crash safety: data streams to content-addressed storage before a single SQL transaction flips live pointers
* Dual storage path: zero-copy loose blobs for large Parquet files (`>= 1 MiB`) and `zlib`-compressed `BPP1` packfiles + `BPB1` batch streaming for small files (`< 1 MiB`)
* Tamper-evident `commit_hash` chain across parent hash, `seq`, timestamp, author, reason, and sorted file changes
* Non-destructive `bearpond revert --seq <seq>` that records a new forward commit restoring an earlier snapshot
* SQLite out of the box or PostgreSQL (`bearpond` + `auth` schemas) with automatic Alembic migrations on startup

### Verified local workspaces & subset mirrors

* Git-like offline staging (`bearpond add`, `bearpond rm`, `bearpond status`) and remote repointing (`bearpond remote`) backed by `.bearpond/workspace.sqlite`
* Fast drift detection via `(mtime_ns, size)` stat caching before SHA-256 re-hashing
* Incremental pulls via `/manifest-diff` that transfer only net changed bytes since the workspace's current `seq`
* Subset clones and filtered mirrors (`--query exchange=NYSE year=2026 --query exchange=NASDAQ year=2026`, evaluated as an OR of AND-groups)
* Atomic temp-file-plus-rename writes with every downloaded file verified against its manifest `sha256`

### Server-rendered Web UI

* Built into the same FastAPI process with dark and light themes, `Data` / `Integrate` / `Admin` sidebar navigation, dedicated inventory-to-create/edit workflows, and zero JavaScript build step
* Administrator repository creation (`/repositories/new`) and repository settings with in-place repository renaming and modal confirmation-guarded deletion (`/repositories/<name>/settings`)
* Dedicated `LLM tools` page (`/llm-tools`) with copyable MCP client configurations and agent skill installation commands
* S3-style prefix/directory browsing, file sizes, SHA-256 digests, and direct file downloads
* Paginated commit history and per-commit change inspection (`+added -removed ~updated`)

### Identity, access & API keys

* Powered by `barnowl-py` (`barnowl-auth`, `barnowl-rbac`, `barnowl-http`)
* Local accounts provisioned via one-time invitation (`/admin/users/invite`) and password-reset links (Argon2id password hashing; SHA-256 hashed bearer tokens)
* OpenID Connect (OIDC) SSO (`/admin/auth` and `/admin/auth/providers/new`) with PKCE, `RS256` / `ES256` / `EdDSA` / `HS256` ID-token verification, and dry-run login & claim inspector
* Role-based access rules (`view`, `read`, `write`, `admin`) and OIDC group → BearPond role mappings (`/admin/roles`, `/admin/roles/new`, `/admin/roles/rules/new`, `/admin/roles/mappings/new`) scoped globally or to individual repositories
* Personal and non-interactive service-account `bp_...` API keys (`/account/keys`, `/account/keys/new`, `/account/keys/service-accounts/new`) with optional expiration and read-only enforcement

## View more screenshots

See the [full Web UI screenshot gallery](docs/screenshots.md) for additional views:

* [Repository browser and commit history](docs/screenshots.md#repository-browser) — Hive partition navigation, file SHA-256 digests, downloads, and recent commits
* [Repositories dashboard](docs/screenshots.md#repositories-dashboard) — repository totals, live search, and new-repository navigation
* [Repository settings and danger zone](docs/screenshots.md#repository-settings) — repository renaming, CLI clone command, role access summary, and modal confirmation-guarded repository deletion
* [LLM tools and MCP integration](docs/screenshots.md#llm-tools) — downloadable agent skills, ready-to-copy MCP configuration snippets, and read-only tool catalog
* [Roles, permission rules, and OIDC group mappings](docs/screenshots.md#access-control) — global and per-repository role permissions and OIDC group-to-role mappings

## AI and MCP integration

Every BearPond HTTP server hosts a **read-only** [Model Context Protocol](https://modelcontextprotocol.io) (MCP) Streamable HTTP endpoint at `POST /mcp`, plus downloadable agent skills for both data workspaces and server administration.

With a `bp_...` API key (ideally created with the **read-only** cap at `/account/keys/new`), an AI assistant can:

* `list_repositories` — discover readable repositories, current `seq`, file counts, byte totals, and latest commits;
* `get_repository_summary` — inspect a single repository's head version and storage summary;
* `browse_repository` — navigate Hive partition directories and files (`path`, `limit`, `cursor`);
* `list_commits` — page backward through commit history (`limit`, `before_seq`);
* `get_commit` — inspect who committed a specific `seq`, why, and which files were added, removed, or updated.

Writes and bulk file transfers intentionally stay out of `/mcp` so agents perform local workspace mutations deterministically through the `bearpond` CLI.

### Connecting an MCP client

Generate an API key at `https://bearpond.example.com/account/keys/new` and add BearPond to your MCP client configuration (Claude Code, Cursor, Antigravity, Claude Desktop, Windsurf, etc.):

```json
{
  "mcpServers": {
    "bearpond": {
      "url": "https://bearpond.example.com/mcp",
      "headers": {
        "Authorization": "Bearer bp_your_api_key_here"
      }
    }
  }
}
```

### Installing bundled agent skills

```bash
# Install the workspace client skill into .agents/skills/bearpond/SKILL.md
bearpond skill install

# Download the server administration & MCP skill from a running BearPond server (using a bp_... API key)
curl -fsSL -H "Authorization: Bearer bp_your_api_key_here" \
  https://bearpond.example.com/skills/bearpond-server.zip \
  -o bearpond-server-skill.zip
unzip -o bearpond-server-skill.zip -d .agents/skills
```

## Quick Start

### 1. Start a BearPond server

With Python:

```bash
pip install bearpond-http bearpond

mkdir -p ./pond-data
BEARPOND_CONFIG_DIR=./pond-data bearpond-http serve --host 127.0.0.1 --port 8000
```

Or with Docker:

```bash
mkdir -p ./pond-data
docker run -d \
  --name bearpond \
  --user "$(id -u):$(id -g)" \
  -p 8000:8000 \
  -v "$(pwd)/pond-data:/data" \
  bearpond:local
```

> **First account in enforced mode.** When `auth.mode: enforced` is configured in `/data/server.yaml` and no users exist yet, BearPond logs a one-time `/invite/<token>` link on startup for the initial `admin` account. Open that link in your browser to choose a password, create repositories in the Web UI (`/repositories/new`), and mint a `bp_...` API key under **API keys** (`/account/keys/new`).

### 2. Create a repository, commit files, and pull

```bash
# Authenticate the CLI against an enforced server (saved in ~/.config/bearpond/credentials, mode 0600)
bearpond login http://127.0.0.1:8000

# Create a repository (or create one from the Web UI at /repositories/new)
bearpond repo-create http://127.0.0.1:8000/daily-equities-data

# Clone into a local workspace, stage Parquet partitions, and commit atomically
bearpond clone http://127.0.0.1:8000/daily-equities-data ./daily-equities-data
cd ./daily-equities-data

mkdir -p exchange=NYSE/year=2026
cp /path/to/bars.parquet exchange=NYSE/year=2026/bars.parquet

bearpond add exchange=NYSE
bearpond status
bearpond commit -m "publish 2026 NYSE daily bars"
```

### 3. Mirror a subset and query locally with DuckDB or Polars

```bash
# Clone only NYSE 2026 partitions onto an analyst workstation
bearpond clone http://127.0.0.1:8000/daily-equities-data ./nyse-2026 \
  --query exchange=NYSE year=2026

# Later, incrementally sync new commits
cd ./nyse-2026 && bearpond pull
```

Query the verified local files directly — zero server overhead:

```python
import duckdb

rel = duckdb.sql("""
    SELECT symbol, trade_date, close, volume
    FROM read_parquet('nyse-2026/**/*.parquet', hive_partitioning = true)
    WHERE exchange = 'NYSE' AND year = 2026
    ORDER BY trade_date DESC
    LIMIT 10
""")
rel.show()
```

## Configuration

### Server configuration (`bearpond-http`)

The server reads `server.yaml` from `--config-dir DIR` (or `$BEARPOND_CONFIG_DIR`). Relative paths inside `server.yaml` resolve against that directory:

```yaml
# SQLite path when database_url / $BEARPOND_DATABASE_URL is unset
db_path: bearpond.sqlite

# Content-addressed loose objects and packfiles
object_store_root: objects

# Optional PostgreSQL SQLAlchemy URL (prefer passing via $BEARPOND_DATABASE_URL)
# database_url: postgresql+psycopg://bearpond:secret@postgres:5432/bearpond

auth:
  mode: enforced                           # "none" (local single-user dev) or "enforced"
  base_url: https://bearpond.example.com   # Public origin for invite links, CSRF origin checks & OIDC callbacks
  session_duration_minutes: 480
```

Server environment variables:

| Variable | Required | Description |
|---|---|---|
| `BEARPOND_CONFIG_DIR` | no | Configuration directory holding `server.yaml` (defaults to `/data` in Docker) |
| `BEARPOND_DATABASE_URL` | no | Overrides `database_url` in `server.yaml` so database credentials stay out of files |
| `BEARPOND_AUTH_MODE` | no | Overrides `auth.mode` (`none` or `enforced`) |
| `BEARPOND_BASE_URL` | no | Overrides `auth.base_url` (e.g. `https://bearpond.example.com` behind an HTTPS reverse proxy) |
| `BEARPOND_HOST` | no | Default bind host for `bearpond-http serve` (`127.0.0.1` locally, `0.0.0.0` in Docker) |
| `BEARPOND_PORT` | no | Default bind port for `bearpond-http serve` (`8000`) |

When `auth.mode` is `enforced` and no users exist yet, BarnOwl creates the initial `admin` account on startup and logs a one-time `/invite/<token>` link (or run `bearpond-http auth --config-dir DIR first-administrator` on the host).

### Client configuration (`bearpond`)

The `bearpond` CLI stores per-server `bp_...` API keys saved by `bearpond login <server_url>` in `~/.config/bearpond/credentials` (`0600` permissions inside a `0700` directory) and keeps per-workspace state in `.bearpond/workspace.sqlite`.

When talking to an `enforced` server, the client resolves its bearer credential in this order:
1. `--token <bp_...>` CLI flag
2. `BEARPOND_TOKEN` environment variable (for CI jobs, containers, and non-interactive scripts)
3. The `bp_...` API key saved for that server URL by `bearpond login`

Client environment variables:

| Variable | Required | Description |
|---|---|---|
| `BEARPOND_TOKEN` | no | `bp_...` API key sent by the `bearpond` client when `--token` is omitted (takes precedence over `~/.config/bearpond/credentials`) |

## Repository Structure

BearPond is maintained as a four-package Python monorepo with strict dependency boundaries — client and server never import from each other and share only `bearpond-protocol`:

```text
bearpond/
├── bearpond-protocol/
│   └── Wire-protocol models, batch/pack binary framing (BPP1 / BPB1), and NewTypes
├── bearpond-server/
│   └── HTTP-free domain engine: repositories, transactions, pack/loose object store, Alembic migrations, RBAC
├── bearpond-http/
│   └── FastAPI REST API, Streamable HTTP /mcp server, bundled skills, Jinja2 Web UI, and bearpond-http CLI
├── bearpond-client/
│   └── Local SQLite-backed workspace client, subset queries, batch uploader/downloader, and bearpond CLI
├── docker/
│   └── Multi-stage Python 3.13 container image with rootless arbitrary UID:GID support (tini + libnss_wrapper)
├── scripts/
│   └── Release stamping and transactional PyPI publishing utilities
└── tests/
    └── End-to-end pytest suite over real SQLite, PostgreSQL (Testcontainers), and live Uvicorn HTTP servers
```

### Main packages

| Directory | Distribution | CLI | Description |
|---|---|---|---|
| [`bearpond-client`](bearpond-client) | `bearpond` | `bearpond` | Workspace sync client (`login`, `logout`, `repo-create`, `repo-rename`, `repo-list`, `repo-info`, `ls`, `clone`, `remote`, `add`, `rm`, `status`, `commit`, `pull`, `log`, `revert`, `skill`) |
| [`bearpond-http`](bearpond-http) | `bearpond-http` | `bearpond-http` | FastAPI HTTP server (`serve`), recovery/admin auth CLI (`auth`), `/mcp`, `/skills`, and server-rendered Web UI |
| [`bearpond-server`](bearpond-server) | `bearpond-server` | — | Core transactional lake engine, SQLAlchemy/Alembic metadata store (`sqlite` & `postgres`), and `ObjectStore` |
| [`bearpond-protocol`](bearpond-protocol) | `bearpond-protocol` | — | Pydantic wire types, `PROTOCOL_VERSION` handshake, and streaming batch/packfile codecs |

## Technology Stack

BearPond is built with:

* **Python 3.11+ (3.13 in CI & Docker)**
* **FastAPI & Uvicorn** — HTTP API, streaming transfers, Web UI, and Streamable HTTP MCP (`/mcp`)
* **SQLAlchemy 2 & Alembic** — Metadata persistence across SQLite (WAL) and PostgreSQL
* **Pydantic v2** — Strict wire-protocol models and server-rendered UI view models
* **Jinja2 & Vanilla CSS/JS** — Server-rendered dark/light Web UI with no bundler or SPA runtime
* **barnowl-py** — Argon2id local auth, OIDC + PKCE (`joserfc`), RBAC roles/grants, and `bp_...` API keys
* **httpx** — Streaming HTTP client with SHA-256 verification
* **Docker (`tini` + `libnss_wrapper`)** — Rootless container execution under any host `UID:GID`

## Local Development

Install the workspace packages in editable mode alongside `barnowl-py`:

```bash
pip install \
  -e ../barnowl-py/barnowl-auth \
  -e ../barnowl-py/barnowl-rbac \
  -e ../barnowl-py/barnowl-http \
  -e bearpond-protocol \
  -e "bearpond-server[postgres,dev]" \
  -e "bearpond-http[dev]" \
  -e "bearpond-client[dev]"
```

Run static type checks and the test suite:

```bash
# Type-check all four distributions
pyright bearpond-protocol/src bearpond-server/src bearpond-http/src bearpond-client/src

# Fast SQLite + live-HTTP + client + Web UI + MCP tests
pytest -m "not postgres"

# Full suite including PostgreSQL (requires Docker for Testcontainers)
pytest
```

The Web UI lives in `bearpond-http/src/bearpond_http/ui/`. Each group of pages is a `PageResource` subclass that passes a display-ready Pydantic model to a Jinja2 template in `ui/templates/` with `ui/static/style.css`, `theme.js`, and `live.js` — no frontend build step is required.

## Building Docker Images

`docker/Dockerfile` builds a slim Python 3.13 runtime image containing `bearpond-protocol`, `bearpond-server[postgres]`, and `bearpond-http`. It does not hardcode a numeric `UID:GID`; `tini` and `libnss_wrapper` allow running the container as any unprivileged host `UID:GID` at deployment time.

### Build the image

From the repository root (supplying a BuildKit secret for the private PyPI index hosting `barnowl-*`):

```bash
DOCKER_BUILDKIT=1 docker build -f docker/Dockerfile \
  --build-arg PACKRAT_URL="https://artifacts.example.com" \
  --secret id=packrat_api_key,src="$HOME/.config/packrat/credentials.env" \
  -t bearpond:local .
```

### Verify the image

```bash
docker images bearpond:local
```

### Test the image locally

```bash
mkdir -p ./pond-data
docker run -d \
  --name bearpond \
  --user "$(id -u):$(id -g)" \
  -p 8000:8000 \
  -e BEARPOND_BASE_URL="http://127.0.0.1:8000" \
  -v "$(pwd)/pond-data:/data" \
  bearpond:local

curl -fsSL http://127.0.0.1:8000/health
```

## Versioning

BearPond follows [Semantic Versioning](https://semver.org/) across the monorepo:

* All four distributions (`bearpond-protocol`, `bearpond-server`, `bearpond-http`, and `bearpond`) share a single version stamped at build time.
* Wire compatibility between `bearpond` clients and `bearpond-http` servers is guarded by `PROTOCOL_VERSION` (currently `2`), verified automatically against `GET /version` when a client connects. Additive optional wire fields do not bump `PROTOCOL_VERSION`; breaking wire changes do.

## Project Status

BearPond is under active development and deployed in production workflows.

Database schema migrations for both the `bearpond` and `auth` schemas run automatically through Alembic when `bearpond-http serve` starts. Review release notes and back up your PostgreSQL database (or `bearpond.sqlite`) and `objects/` volume before upgrading a self-hosted deployment.

## Roadmap

* [x] PostgreSQL metadata backend alongside SQLite (`bearpond` + `auth` schemas)
* [x] Commit-scoped `BPP1` packfiles, `BPB1` batch streaming, `/manifest-diff`, and `.bearpond/workspace.sqlite` stat cache
* [x] OIDC SSO, group-to-role mapping, repository-scoped RBAC, and `bp_...` API keys
* [x] Web UI and CLI repository creation, renaming, and deletion
* [x] Streamable HTTP read-only `/mcp` endpoint and bundled agent skills
* [ ] Garbage collection to reclaim unreferenced orphan and historical objects
* [ ] Configurable version retention policies per repository
* [ ] S3-compatible object store backend for stateless horizontal server deployments

## Contributing

BearPond is **open-source, not open-contribution** — the source code is freely available under the Apache License 2.0, while code changes are authored in-house to keep the architecture, wire-protocol boundaries, and codebase conventions cohesive without external PR or CLA overhead.

Community contributions in the form of **bug reports, reproducible edge cases, operational feedback, and feature requests** are very welcome:

1. Check existing [GitHub Issues](https://github.com/quantgebra/bearpond/issues) to see whether the bug or idea is already tracked.
2. For bug reports, include the BearPond version, server metadata backend (SQLite or PostgreSQL), OS, and minimal steps or CLI commands to reproduce.
3. For feature requests, open an issue describing your dataset shape, team workflow, and the problem you are trying to solve.

External pull requests are not accepted at this time; opening a clear issue is the fastest way to get a fix or improvement into BearPond.

## Licensing

BearPond is open-source software distributed under the **Apache License 2.0**.

See [`LICENSE`](./LICENSE) and [`NOTICE`](./NOTICE) for the complete license terms and attribution notices.

## Security

Do not publish security vulnerabilities in public GitHub issues — report security issues privately to the maintainers.

When running BearPond in production:

* Set `auth.mode: enforced` in `server.yaml` and terminate TLS (HTTPS) at your reverse proxy with `BEARPOND_BASE_URL=https://...`;
* Pass `BEARPOND_DATABASE_URL` via environment variables or secret mounts rather than plain files on disk;
* Run the container as a dedicated unprivileged `UID:GID` owning `/data` (`0750`);
* Issue dedicated service-account `bp_...` API keys per pipeline and enable the **read-only** cap on keys used by readers and MCP assistants;
* Back up your PostgreSQL database (or `bearpond.sqlite`) and `objects/` volume regularly.

## Links

* [GitHub repository](https://github.com/quantgebra/bearpond)
* [`bearpond` client package](./bearpond-client)
* [`bearpond-http` server & Web UI package](./bearpond-http)
* [`bearpond-server` domain engine package](./bearpond-server)
* [`bearpond-protocol` wire protocol package](./bearpond-protocol)

---

Copyright © 2026 Quantelligence Inc.
