# xproxy

A lightweight HTTP/HTTPS forward proxy with upstream proxy chaining, direct bypass, and URL path replacement.

## Features

- **Forward proxy** — HTTP and HTTPS (CONNECT) proxying
- **Upstream proxy chaining** — Route through another upstream proxy
- **Direct bypass** — Bypass upstream for specific hosts (CIDR, glob patterns)
- **URL path replacement** — Rewrite request paths and forward directly to target (bypasses upstream)
- **Structured logging** — Logback-style format with hourly file rotation, thread-local context (IP, URL), request lifecycle tags
- **Threading** — Each connection handled in a separate daemon thread

## Quick Start

### Direct mode (no upstream proxy)

Edit `config.yaml`:

```yaml
proxy:
# leave empty for direct connections
```

Then start:

```bash
python3 main.py
```

### With upstream proxy

```yaml
proxy:
  host: 127.0.0.1
  port: 7890
```

### Test

```bash
curl http://127.0.0.1:8888/httpbin.org/get
curl -x http://127.0.0.1:8888 https://api.openai.com/v1/chat/completions
```

## Configuration

Full `config.yaml` example:

```yaml
# Upstream proxy (omit or set null for direct mode)
proxy:
  host: 127.0.0.1
  port: 7890

# Local listen address
listen:
  host: 0.0.0.0
  port: 8888

# Direct bypass — matching hosts skip the upstream proxy
direct:
  - "127.0.0.1"
  - "localhost"
  - "10.0.0.0/8"
  - "172.16.0.0/12"
  - "192.168.0.0/16"
  - "*.local"

# URL path replacement — match path prefix, rewrite and forward directly
replaces:
  - match: /openai/
    target:
      host: api.openai.com
      port: 443
  - match: /deepseek/
    target:
      host: api.deepseek.com
      port: 443

# Structured logging
logging:
  app_name: xproxy
  level: INFO
  log_dir: logs
  console: true
```

### Environment variable overrides

| Variable | Overrides |
|---|---|
| `XPROXY_PROXY_HOST` | `proxy.host` |
| `XPROXY_PROXY_PORT` | `proxy.port` |
| `XPROXY_LISTEN_HOST` | `listen.host` |
| `XPROXY_LISTEN_PORT` | `listen.port` |
| `XPROXY_CONFIG` | Config file path (default `./config.yaml`) |

## How It Works

```
Client ──▶ xproxy (:8888) ──▶ Upstream Proxy ──▶ Target Server
                │                        │
                └── Direct bypass ───────┘  (CIDR/glob match)
                │
                └── Replace rule ──────────▶ Target Server (bypasses upstream)
```

### Request flow

1. Client connects to xproxy
2. Request is parsed (method, URL, headers)
3. If `replaces` rule matches → rewrite path + Host header, forward directly to target
4. If host matches `direct` list → connect directly to target
5. Otherwise → connect through upstream proxy
6. Relay data between client and target
7. Log structured request lifecycle (START → END/TUNNEL/REPLACE_END)

### Replace rules

Replace rules allow URL rewriting. For example:

```
GET http://127.0.0.1:8888/openai/v1/chat/completions
   → match: /openai/ → strip prefix
   → rewrite Host to api.openai.com
   → forward to api.openai.com:443
   → GET /v1/chat/completions
```

Both path-only and absolute URL formats are supported.

## Logging Format

```
%-5level|%d{yyyy-MM-dd HH:mm:ss.SSS}|${appName}|%thread|[%C:%M:%L]|${ip}|${url}| - %msg%n
```

Example:

```
INFO |2026-06-29 18:26:07.656|xproxy|Thread-1|[handler:handle:239]|127.0.0.1|/api/test| - START|GET|/api/test
INFO |2026-06-29 18:26:07.657|xproxy|Thread-1|[handler:handle:244]|127.0.0.1|/api/test| - GET replace /api/ -> target.com:443/test
INFO |2026-06-29 18:39:02.845|xproxy|Thread-1|[handler:_handle_replace:206]|127.0.0.1|/api/test| - REPLACE_END|200|0.123
```

Message tags: `START`, `END|status|elapsed`, `TUNNEL|host:port|established/closed`, `REPLACE_END|status|elapsed`.

## Development

### Install

```bash
pip install -r requirements.txt
```

### Run tests

```bash
python3 -m pytest tests/ -v
```

### Dependencies

- `pyyaml` — YAML config parsing
- `certifi` — CA certificate bundle (recommended for macOS Python.org builds)
