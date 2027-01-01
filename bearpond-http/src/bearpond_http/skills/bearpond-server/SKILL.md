---
name: bearpond-server
description: >-
  Configure, run, administer, and connect AI agents to a BearPond server (bearpond-http and bearpond-server).
  Use when writing server.yaml, starting or health-checking bearpond-http serve, configuring
  SQLite or PostgreSQL storage, bootstrapping the first administrator, creating user invites
  or password-reset links via bearpond-http auth, managing roles, OIDC providers, service
  accounts, API keys, and repository grant rules, or connecting an MCP client to /mcp.
---

# BearPond Server Administration & MCP Guide (`bearpond-http` / `bearpond-server`)

`bearpond-http` hosts BearPond's versioned data repositories over HTTP, its server-rendered administration and browsing Web UI, its read-only Streamable HTTP MCP endpoint (`/mcp`), and the `bearpond-http` CLI (`serve`, `auth`) on top of `bearpond-server` (the HTTP-free domain library).

## 1. Configuration (`server.yaml`) & Environment Variables

Place `server.yaml` inside a configuration directory (`--config-dir DIR` or `$BEARPOND_CONFIG_DIR`). Relative paths inside `server.yaml` resolve against that config directory:

```yaml
# Metadata database (defaults to bearpond.sqlite in the config directory)
db_path: bearpond.sqlite

# Content-addressed sha256 object store (defaults to objects/ in the config directory)
object_store_root: objects

# Optional SQLAlchemy URL (overrides db_path; requires `bearpond-server[postgres]` for PostgreSQL)
# Prefer passing credentials via $BEARPOND_DATABASE_URL rather than storing passwords on disk.
# database_url: postgresql+psycopg://user:password@host:5432/bearpond

auth:
  mode: enforced                          # "none" (open local dev) or "enforced" (requires login / API key)
  base_url: https://bearpond.example.com  # Public origin used for invite links and OIDC callbacks
  session_duration_minutes: 480
```

Server environment overrides read by `bearpond-http`:
- `BEARPOND_CONFIG_DIR`: Default configuration folder when `--config-dir` is omitted.
- `BEARPOND_DATABASE_URL`: Overrides `database_url` in `server.yaml` so DB credentials stay out of files.
- `BEARPOND_AUTH_MODE`: Overrides `auth.mode` (`none` or `enforced`).
- `BEARPOND_BASE_URL`: Overrides `auth.base_url` behind an HTTPS reverse proxy.
- `BEARPOND_HOST` / `BEARPOND_PORT`: Default bind host and port for `bearpond-http serve`.

## 2. Running & Health-Checking the Server

```bash
bearpond-http serve --config-dir /path/to/config --host 127.0.0.1 --port 8000
```

- Database migrations (both `bearpond` and `auth` schemas) run automatically on startup.
- Verify readiness with `GET /health` (unauthenticated; returns `{"status": "ok"}` once the server and database respond) and `GET /version`.

## 3. Authentication, Roles & Recovery Commands

When `auth.mode: enforced` is active:
- **First startup:** If no users exist, startup creates a pending local `admin` account in the `administrators` role and logs a one-time `/invite/<token>` URL to stderr.
- **CLI recovery on the server host** (when locked out or bootstrapping without UI access):
  ```bash
  bearpond-http auth --config-dir /path/to/config first-administrator
  bearpond-http auth --config-dir /path/to/config create-invite alice --display-name "Alice"
  bearpond-http auth --config-dir /path/to/config reset-link alice
  ```
- **Permissions & default roles:**
  - `view` (baseline visibility), `read` (global or per-repository), `write` (global or per-repository; commit & revert), `admin` (global across the entire server, or per-repository to rename, delete, and manage role rules on that repository).
  - Default roles: `viewers` (`read` all), `writers` (`read` + `write` all), `administrators` (`admin`).
  - Administrators create repositories at `/repositories/new` (or REST `POST /repos`), rename or delete repositories from `/repositories/<repo_name>/settings` (or REST `PATCH /repos/<repo_name>` and `DELETE /repos/<repo_name>`; existing local clones repoint via `bearpond remote <server>/<new_name>`), configure OIDC providers (`/admin/auth/providers/new`), dry-run OIDC claim inspection, and local login/session settings at `/admin/auth` (`-> /auth/oidc/<provider>/inspect`), manage roles (`/admin/roles/new`, `/admin/roles/<name>/edit`), global or per-repository grant rules (`/admin/roles/rules/new`), and OIDC group mappings (`/admin/roles/mappings/new`) from `/admin/roles`, invite users (`/admin/users/invite`) and edit user roles (`/admin/users/<id>/roles`) from `/admin/users`, view MCP & agent skill installation snippets at `/llm-tools`, and create service accounts (`/account/keys/service-accounts/new`) + `bp_...` API keys (`/account/keys/new`) from `/account/keys`.

## 4. Connecting MCP Clients (`POST /mcp`)

Every `bearpond-http` server exposes a **read-only** MCP Streamable HTTP endpoint at `/mcp` authenticated with `Authorization: Bearer bp_...` (using an API key created at `/account/keys` — prefer a read-only key for MCP agents).

Example `mcp_config.json` (Streamable HTTP):
```json
{
  "mcpServers": {
    "bearpond": {
      "url": "https://bearpond.example.com/mcp",
      "headers": {
        "Authorization": "Bearer bp_..."
      }
    }
  }
}
```

### Read-Only Tools Exposed by `/mcp`
Each tool enforces the API key owner's `read` permissions:
- `list_repositories`: All readable repositories with head `seq`, file count, byte size, and latest commit summary.
- `get_repository_summary`: Current `seq`, file count, byte size, and latest commit summary for one `repo_name`.
- `browse_repository`: S3-style subdirectories and files under `path` (`limit`, `cursor`).
- `list_commits`: Keyset-paginated commit history (`limit`, `before_seq`).
- `get_commit`: Full commit record and changed file lists (`added`, `removed`, `updated`) for a specific `seq`.

**Writes and local file transfers intentionally stay out of `/mcp`.** Instruct data-writing or data-querying agents to use the `bearpond` client CLI (`bearpond clone`, `pull`, `add`, `rm`, `commit`, `revert`, `repo-create`) alongside the client skill (`bearpond skill install`).

## 5. Downloading & Installing This Skill from a Running Server

Users or operators can download this skill directly from any running BearPond server (via browser session or `Authorization: Bearer bp_...`):

```bash
# Download SKILL.md directly into a workspace's .agents/skills folder
mkdir -p .agents/skills/bearpond-server
curl -fsSL -H "Authorization: Bearer $BEARPOND_TOKEN" \
  https://bearpond.example.com/skills/bearpond-server/SKILL.md \
  -o .agents/skills/bearpond-server/SKILL.md

# Or download the zip archive (extracts bearpond-server/SKILL.md)
curl -fsSL -H "Authorization: Bearer $BEARPOND_TOKEN" \
  https://bearpond.example.com/skills/bearpond-server.zip \
  -o bearpond-server-skill.zip
unzip -o bearpond-server-skill.zip -d .agents/skills
```
