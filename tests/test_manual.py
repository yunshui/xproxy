"""
Manual integration test — starts mock upstream proxy + mock target server,
then sends requests through xproxy in different modes.

Usage:
    python3 tests/test_manual.py

Or step by step manually (see instructions below).
"""
import http.server
import json
import os
import socket
import sys
import threading
import time
import urllib.request

# Add parent dir so we can import xproxy modules
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from proxy.config import load_config
from proxy.log_util import setup_logging
from proxy.server import ProxyServer


# ── Mock Target HTTP Server ────────────────────────────────────────────

class MockTargetHandler(http.server.BaseHTTPRequestHandler):
    """A simple HTTP server that returns JSON with request details."""

    def do_GET(self):
        self._respond(200)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length > 0 else b""
        self._respond(200, body)

    def do_CONNECT(self):
        self.send_response(200)
        self.end_headers()

    def _respond(self, status, body=b""):
        resp = {
            "method": self.command,
            "path": self.path,
            "headers": dict(self.headers),
            "body": body.decode("utf-8", errors="replace") if body else "",
        }
        payload = json.dumps(resp, indent=2).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        pass  # suppress default logging


def start_mock_target(port=9000):
    server = http.server.HTTPServer(("127.0.0.1", port), MockTargetHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    print(f"  Mock target → http://127.0.0.1:{port}")
    return server


# ── Mock Upstream Proxy ────────────────────────────────────────────────

class MockUpstreamProxy:
    """Minimal forward proxy that handles HTTP and CONNECT.

    HTTP: reads request, re-forwards to target, relays response back.
    CONNECT: creates tunnel to target, then bidirectionally relays.
    """

    def __init__(self, host="127.0.0.1", port=9090):
        self.host = host
        self.port = port
        self.server_sock = None

    def start(self):
        self.server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server_sock.bind((self.host, self.port))
        self.server_sock.listen(10)
        t = threading.Thread(target=self._accept_loop, daemon=True)
        t.start()
        print(f"  Mock upstream proxy → {self.host}:{self.port}")

    def _accept_loop(self):
        while True:
            client, addr = self.server_sock.accept()
            t = threading.Thread(target=self._handle, args=(client,), daemon=True)
            t.start()

    def _handle(self, client_sock):
        try:
            data = client_sock.recv(65536)
            if not data:
                return
            request_line_end = data.find(b"\r\n")
            if request_line_end == -1:
                return
            request_line = data[:request_line_end].decode("utf-8", errors="replace")
            method = request_line.split(" ", 1)[0]

            if method == "CONNECT":
                self._handle_connect(client_sock, data)
            else:
                self._handle_http(client_sock, data)
        except Exception:
            pass
        finally:
            try:
                client_sock.close()
            except Exception:
                pass

    def _handle_http(self, client_sock, data):
        """Parse the absolute URL, connect to target, forward request."""
        request_line_end = data.find(b"\r\n")
        request_line = data[:request_line_end].decode("utf-8", errors="replace")
        parts = request_line.split(" ", 2)
        if len(parts) < 2:
            return
        url = parts[1]
        from urllib.parse import urlparse
        parsed = urlparse(url)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)

        # Rewrite to path-only request
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        parts[1] = path
        new_request_line = " ".join(parts)
        new_data = new_request_line.encode() + data[request_line_end:]

        remote = socket.create_connection((host, port), timeout=10)
        remote.sendall(new_data)
        while True:
            chunk = remote.recv(65536)
            if not chunk:
                break
            client_sock.sendall(chunk)
        remote.close()

    def _handle_connect(self, client_sock, data):
        """CONNECT tunnel."""
        request_line = data.split(b"\r\n")[0].decode()
        parts = request_line.split(" ", 2)
        host_port = parts[1]
        host, port_str = host_port.rsplit(":", 1)
        port = int(port_str) if port_str.isdigit() else 443

        try:
            remote = socket.create_connection((host, port), timeout=10)
            client_sock.send(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            # Bidirectional relay
            stop = threading.Event()
            def relay(src, dst):
                try:
                    while not stop.is_set():
                        d = src.recv(65536)
                        if not d:
                            break
                        dst.sendall(d)
                except Exception:
                    pass
                finally:
                    stop.set()
            t1 = threading.Thread(target=relay, args=(client_sock, remote), daemon=True)
            t2 = threading.Thread(target=relay, args=(remote, client_sock), daemon=True)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
            remote.close()
        except Exception:
            client_sock.send(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")

    def stop(self):
        if self.server_sock:
            self.server_sock.close()


# ── Tests ──────────────────────────────────────────────────────────────

def _make_opener(proxy_port=None):
    """Create urllib opener that routes through xproxy."""
    if proxy_port:
        proxy_handler = urllib.request.ProxyHandler({
            "http": f"http://127.0.0.1:{proxy_port}",
        })
        return urllib.request.build_opener(proxy_handler)
    return urllib.request.build_opener()


def _do_request(opener, url, expect=200):
    try:
        req = urllib.request.Request(url)
        with opener.open(req, timeout=10) as resp:
            body = resp.read().decode()
            status = resp.status
            if status == expect:
                print(f"  ✅ {status}")
            else:
                print(f"  ❌ expected {expect}, got {status}")
            print(f"     body: {body[:200]}")
    except Exception as e:
        print(f"  ❌ {e}")


def test_direct_mode(config, xproxy_port, target_port):
    """Test: xproxy → direct → mock target."""
    reset_config(config)
    config["proxy"] = {}
    opener = _make_opener(xproxy_port)
    url = f"http://127.0.0.1:{target_port}/test-direct"
    print(f"\n  GET {url}")
    _do_request(opener, url, expect=200)


def test_replace_mode(config, xproxy_port, target_port):
    """Test: xproxy → replace → mock target (bypasses upstream).

    Sends a path-only request directly to xproxy (not via ProxyHandler)
    so the replace rule can match.
    """
    reset_config(config)
    config["proxy"] = {}
    config["replaces"] = [
        {
            "match": "/api/",
            "target": {"host": "127.0.0.1", "port": target_port},
        }
    ]
    # Connect directly to xproxy port with path-only request
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(10)
    sock.connect(("127.0.0.1", xproxy_port))
    req = (
        "GET /api/v1/hello HTTP/1.1\r\n"
        "Host: 127.0.0.1\r\n"
        "Connection: close\r\n"
        "\r\n"
    )
    sock.sendall(req.encode())
    resp = b""
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        resp += chunk
    sock.close()

    # Parse response status line
    status_line = resp.split(b"\r\n")[0].decode()
    print(f"\n  GET /api/v1/hello (replace → 127.0.0.1:{target_port}/v1/hello)")
    print(f"  {status_line}")
    if b"200" in resp[:16]:
        print("  ✅ 200")
    else:
        print("  ❌ expected 200")
    body_text = resp.split(b"\r\n\r\n", 1)[-1].decode("utf-8", errors="replace")[:200]
    print(f"     body: {body_text}")


def test_upstream_mode(config, xproxy_port, upstream_port, target_port):
    """Test: xproxy → upstream proxy → mock target."""
    reset_config(config)
    config["proxy"] = {"host": "127.0.0.1", "port": upstream_port}
    config["direct"] = []  # no bypass, everything goes through upstream
    opener = _make_opener(xproxy_port)
    url = f"http://127.0.0.1:{target_port}/test-via-upstream"
    print(f"\n  GET {url}  (via upstream 127.0.0.1:{upstream_port})")
    _do_request(opener, url, expect=200)


def test_direct_bypass(config, xproxy_port, upstream_port, target_port):
    """Test: direct bypass should skip upstream."""
    reset_config(config)
    config["proxy"] = {"host": "127.0.0.1", "port": upstream_port}
    config["direct"] = ["127.0.0.1"]  # bypass upstream for localhost
    opener = _make_opener(xproxy_port)
    url = f"http://127.0.0.1:{target_port}/test-bypass"
    print(f"\n  GET {url}  (direct bypass, should skip upstream)")
    _do_request(opener, url, expect=200)


def reset_config(config):
    config["replaces"] = []
    config["direct"] = ["127.0.0.1", "localhost", "10.0.0.0/8", "172.16.0.0/12",
                        "192.168.0.0/16", "*.local"]
    config["proxy"] = {}


def setup_xproxy(config):
    setup_logging(config.get("logging", {}))
    server = ProxyServer(config)
    t = threading.Thread(target=server.start, daemon=True)
    t.start()
    time.sleep(1)
    return server


if __name__ == "__main__":
    TARGET_PORT = 9000
    UPSTREAM_PORT = 9090
    XPROXY_PORT = 8888

    print("=" * 60)
    print("xproxy Manual Integration Test")
    print("=" * 60)

    # Start mock servers
    print("\n--- Starting mock servers ---")
    target = start_mock_target(TARGET_PORT)
    upstream = MockUpstreamProxy(port=UPSTREAM_PORT)
    upstream.start()

    # Build xproxy config
    config = load_config()
    config["listen"] = {"host": "127.0.0.1", "port": XPROXY_PORT}
    config["proxy"] = {}
    config["logging"] = {
        "app_name": "xproxy-test",
        "level": "INFO",
        "log_dir": "logs",
        "console": False,
    }

    # Start xproxy
    print("\n--- Starting xproxy ---")
    xproxy = setup_xproxy(config)
    print(f"  xproxy → http://127.0.0.1:{XPROXY_PORT}")

    # Run tests
    print("\n--- Test: Direct mode ---")
    test_direct_mode(config, XPROXY_PORT, TARGET_PORT)

    print("\n--- Test: Replace mode ---")
    test_replace_mode(config, XPROXY_PORT, TARGET_PORT)

    print("\n--- Test: Via upstream proxy ---")
    test_upstream_mode(config, XPROXY_PORT, UPSTREAM_PORT, TARGET_PORT)

    print("\n--- Test: Direct bypass ---")
    test_direct_bypass(config, XPROXY_PORT, UPSTREAM_PORT, TARGET_PORT)

    print("\n" + "=" * 60)
    print("All manual tests completed.")
    print("=" * 60)

    # Cleanup (process will exit, daemon threads die)
    target.shutdown()
