# CLAUDE.md

xproxy — HTTP/HTTPS forward proxy with upstream proxy chaining, direct bypass, and URL path replacement.

## Project Structure

```
main.py              — Entry point
config.yaml           — Configuration file
proxy/
  __init__.py
  config.py           — Config loading (YAML + env vars)
  handler.py          — ProxyRequestHandler (HTTP/CONNECT/replace logic)
  log_util.py         — Structured logging (Logback-style format)
  server.py           — TCP server, accept loop, thread per connection
  upstream.py         — Socket connection (direct or via upstream proxy)
tests/
  test_config.py
  test_handler.py
  test_integration.py
  test_upstream.py
```

## Run

```bash
python3 main.py
# listens on 0.0.0.0:8888 by default
```

## Config

- `proxy` — upstream proxy (omit or set null for direct mode)
- `listen` — local bind address/port
- `direct` — bypass upstream for matching hosts (CIDR, glob)
- `replaces` — rewrite paths and forward directly (bypasses upstream)
- `logging` — app_name, level, log_dir, console

## Tests

```bash
python3 -m pytest tests/ -v
```

## Git Workflow

- Default branch: `main`
- Commits only when explicitly requested
- Always create new commits (never amend)
- Prefer staging specific files over `git add -A`
