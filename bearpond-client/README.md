# bearpond

The client and command-line tool for [bearpond](https://github.com/quantgebra/bearpond), a small transactional data lake: versioned collections of files with atomic commits, content-addressed storage, and verified local mirrors.

`bearpond` talks to a bearpond server over HTTP. It is an independent package that shares only the wire-format types in `bearpond-protocol`; installing it never pulls in any server code. To run a server, install [`bearpond-server`](https://github.com/quantgebra/bearpond/tree/main/bearpond-server).

Requires Python 3.11+.

```bash
pip install bearpond
```

## Usage

**Inspect and clone a repository.** Before cloning, you can list repositories, inspect a repository's version and total size, or browse its directories without creating a local workspace. Workspaces are always bound to a remote repo — `clone` is the only way one comes into being, and afterwards no command needs a `--server` flag (the binding and current workspace state live in `.bearpond/workspace.sqlite`):

```bash
bearpond repo-create http://localhost:8000/trades
bearpond repo-list http://localhost:8000
bearpond repo-info http://localhost:8000/trades
bearpond ls http://localhost:8000/trades
bearpond clone http://localhost:8000/trades ./trades
cd trades

# clone straight into a filtered view instead of cloning full and then pulling with a query —
# clone accepts the same --query syntax as pull (see "Pull a subset (a filtered view)" below)
bearpond clone http://localhost:8000/trades ./trades-2024-01 --query month=01
```

**Commit files.** Like git, staging is local and the server interaction is one short, atomic action — `add` records file metadata in the local SQLite staging index (`.bearpond/workspace.sqlite`), and `commit` begins a transaction, uploads everything staged (batching small files into compressed pack streams and streaming large files directly), and commits in one go. All run from inside the cloned workspace:

```bash
bearpond add ./out/year=2024            # a directory expands to the files beneath it
bearpond add ./out/year=2024/month=01/part.parquet  # re-adding a tracked file stages an update
bearpond add ./out/year=2024/month=01/data.csv      # CSV, JSON, ORC, raw text, etc. are all valid
bearpond add -A                         # stage additions, updates, and deletions across the workspace
bearpond add -A ./out/year=2024         # reconcile additions, updates, and deletions under a directory
bearpond rm ./out/year=2024/month=01/part.parquet   # stage a removal (offline, like add)
bearpond status                         # staged add/remove/update / untracked / modified / missing / pending
bearpond commit -m "january trades"     # begin + upload + commit as one short transaction
bearpond commit --if-staged -m "daily sync"  # exit 0 without server contact when nothing is staged
bearpond log --limit 10                 # commit history: hash, seq, author, message
```

**Revert to a prior version.** `revert` records a brand-new commit whose content matches an earlier manifest version — like `git revert`, not `git reset`: every commit in between stays in the history untouched, nothing is rewritten or deleted. No file bytes move over the wire — content is content-addressed, so the server already has everything it needs:

```bash
bearpond revert --seq 42 -m "rolling back a bad ingest"
# creates a new commit that restores the lake to how it looked at manifest-00000042;
# run `bearpond pull` afterward to update your local workspace to the new commit
```

**Pull the latest:**

```bash
bearpond pull
# the workspace now holds a verified local mirror, with .bearpond/workspace.sqlite
# recording the current server manifest snapshot it represents (without keeping historical blobs)
```

**Pull a specific version:**

```bash
bearpond pull --seq 42
# mirror the lake as of manifest seq 42 instead of the latest
```

**Pull a subset (a filtered view):**

```bash
bearpond pull --query month=01
# workspace now tracks only paths whose logical path contains month=01
# files that no longer match are pruned; the saved query is recorded in .bearpond/workspace.sqlite

bearpond pull --query month=01 day=15
# multiple terms are ANDed: the path must contain every segment

bearpond pull --query month=01 --query month=02
# repeat --query to OR whole groups: paths matching month=01 OR month=02

bearpond pull --query trades 2024-08-22
# arbitrary paths work too; each term must appear as a /-separated segment

bearpond pull --query
# switch back to a full mirror (no filter)

bearpond pull
# re-sync the current saved view (full mirror or filtered view)
```

Switching queries or `--seq` requires a clean workspace — no in-progress pull and no staged changes. The workspace records its current manifest snapshot, active query, pulled-file ownership, and `(mtime_ns, size)` stat cache in `.bearpond/workspace.sqlite` (holding strictly current workspace state, never historical versions).

Hive-style `key=value` directories are the most useful convention for subset pulls, but they are not required.

**Logging in.** On a server that makes people log in, make an API key on its **API keys** page (`/account/keys`; it starts with `bp_` and may do what you may), then save it for that server:

```bash
bearpond login http://localhost:8000      # asks for the key without showing it; or --token bp_…, or pipe it in
bearpond logout http://localhost:8000     # forgets the saved key (revoke it on the server to stop it working)
```

`login` checks the key against the server before saving it, in `~/.config/bearpond/credentials`: a JSON file with one key per server address, readable only by you (mode 600, in a folder of mode 700). Every command that talks to a server sends, in this order: `--token`, then `$BEARPOND_TOKEN`, then the key saved for the workspace's server. CI usually sets `BEARPOND_TOKEN` to a service account's key. A server can also be run with one shared token, in `BEARPOND_TOKEN` on both sides, whose holder is an administrator.

**Agent skill.** The client ships with a bundled `SKILL.md` teaching coding agents how to discover, pull, query, stage, and commit datasets safely:

```bash
bearpond skill install                        # writes .agents/skills/bearpond/SKILL.md
bearpond skill install --dir ~/.claude/skills # install to a custom skills directory
bearpond skill show                           # print SKILL.md to stdout
```


## More

See the [project README](https://github.com/quantgebra/bearpond#readme) for what bearpond is, the concepts behind it, and the alternatives it is compared against.

## License

Apache License 2.0.
