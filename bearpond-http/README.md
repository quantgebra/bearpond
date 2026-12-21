# bearpond-http

The FastAPI HTTP API, Streamable HTTP MCP endpoint (`/mcp`), skill archive endpoints (`/skills/...`), and server-rendered Jinja2 web UI for [bearpond](https://github.com/quantgebra/bearpond), layered cleanly on top of [`bearpond-server`](../bearpond-server) (the pure domain, metadata/object store, and RBAC engine) and [`barnowl-http`](https://github.com/quantgebra/barnowl-py).

Requires Python 3.11+.

```bash
pip install bearpond-http       # installs bearpond-server, bearpond-protocol, FastAPI, Jinja2, and uvicorn
pip install "bearpond-http[postgres]"  # includes PostgreSQL driver support
```

## Running the HTTP server

Create a config directory containing `server.yaml` (see [`bearpond-server`](../bearpond-server)):

```bash
bearpond-http serve --config-dir /path/to/config --host 127.0.0.1 --port 8000
```

Or launch with Uvicorn's factory mode when `BEARPOND_CONFIG_DIR` is set in the environment:

```bash
export BEARPOND_CONFIG_DIR=/path/to/config
uvicorn --factory bearpond.http.cli:create_app_from_env --port 8000
```

For programmatic embedding in Python, pass an explicit `bearpond.server.Server` instance into `bearpond.http.create_app(server)`:

```python
from bearpond.http import create_app
from bearpond.server import Server, config

srv = Server(config.load_server_config(config_dir))
app = create_app(srv)
```

Offline account recovery (`first-administrator`, `create-invite`, `reset-link`) is a subcommand on the same CLI:

```bash
bearpond-http auth --config-dir /path/to/config first-administrator
```

## License

Apache License 2.0.
