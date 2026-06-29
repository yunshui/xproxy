import json
import socket
import threading
import time
from http.server import HTTPServer, BaseHTTPRequestHandler

import pytest

from proxy.server import ProxyServer


class EchoHandler(BaseHTTPRequestHandler):
    """A test HTTP server that echoes request info."""

    def do_GET(self):
        body = json.dumps({
            "method": "GET",
            "path": self.path,
            "host": self.headers.get("Host", ""),
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_CONNECT(self):
        body = b"connected"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass  # suppress log output during tests


class UpstreamProxyHandler(BaseHTTPRequestHandler):
    """A minimal upstream proxy for testing."""

    def do_GET(self):
        parsed_path = self.path
        body = json.dumps({
            "via": "upstream",
            "path": parsed_path,
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_CONNECT(self):
        # Parse target from CONNECT path: "host:port"
        target = self.path
        target_host, target_port = target.rsplit(":", 1)
        target_port = int(target_port)
        self.send_response(200)
        self.end_headers()
        # Relay raw data
        sock = self.connection
        upstream_sock = socket.create_connection((target_host, target_port))
        try:
            threads = []
            for src, dst in [(sock, upstream_sock), (upstream_sock, sock)]:
                t = threading.Thread(target=_relay, args=(src, dst), daemon=True)
                t.start()
                threads.append(t)
            for t in threads:
                t.join()
        finally:
            upstream_sock.close()

    def log_message(self, format, *args):
        pass


def _relay(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except Exception:
        pass


class UpstreamProxyServer:
    """A test upstream proxy that forwards CONNECT tunnels."""

    def __init__(self, host, port):
        self.host = host
        self.port = port
        self.server = HTTPServer((host, port), UpstreamProxyHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.server.shutdown()


@pytest.fixture
def target_server():
    """Start a local HTTP server as the target."""
    server = HTTPServer(("127.0.0.1", 0), EchoHandler)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield ("127.0.0.1", port)
    server.shutdown()


@pytest.fixture
def upstream_proxy():
    """Start a local upstream proxy for testing."""
    server = HTTPServer(("127.0.0.1", 0), UpstreamProxyHandler)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield port
    server.shutdown()


def send_http_request(proxy_host, proxy_port, target_host, target_port, path="/"):
    """Send an HTTP GET request through the proxy and return the response body."""
    sock = socket.create_connection((proxy_host, proxy_port), timeout=5)
    try:
        request = f"GET http://{target_host}:{target_port}{path} HTTP/1.1\r\nHost: {target_host}:{target_port}\r\nConnection: close\r\n\r\n"
        sock.sendall(request.encode())

        response = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            response += chunk
    finally:
        sock.close()

    # Split headers and body
    parts = response.split(b"\r\n\r\n", 1)
    if len(parts) < 2:
        return None
    return parts[1]


def send_connect_request(proxy_host, proxy_port, target_host, target_port, test_data=b"hello"):
    """Send a CONNECT request through the proxy and send test data through the tunnel."""
    sock = socket.create_connection((proxy_host, proxy_port), timeout=5)
    try:
        request = f"CONNECT {target_host}:{target_port} HTTP/1.1\r\nHost: {target_host}:{target_port}\r\n\r\n"
        sock.sendall(request.encode())

        response = sock.recv(4096)
        if b"200" not in response:
            return None, response

        # Send test data through the tunnel
        sock.sendall(test_data + b"\r\n")

        # Try to read response
        data = sock.recv(4096)
        return data, response
    finally:
        sock.close()


@pytest.fixture
def xproxy(target_server):
    """Start xproxy with a target server accessible directly (whitelisted)."""
    target_host, target_port = target_server
    config = {
        "proxy": {},  # no upstream proxy
        "listen": {"host": "127.0.0.1", "port": 0},
        "direct": ["127.0.0.1", "localhost"],
    }

    server = ProxyServer(config)

    # Start server on a random port
    listen_cfg = config["listen"]
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((listen_cfg["host"], listen_cfg["port"]))
    sock.listen(128)

    port = sock.getsockname()[1]

    thread = threading.Thread(target=_run_server, args=(server, sock), daemon=True)
    thread.start()
    time.sleep(0.1)

    yield port

    sock.close()


def _run_server(server, sock):
    try:
        while True:
            client_sock, addr = sock.accept()
            t = threading.Thread(
                target=server.handler.handle,
                args=(client_sock,),
                daemon=True,
            )
            t.start()
    except Exception:
        pass


class TestHttpProxyDirect:

    def test_http_get_direct(self, target_server):
        """HTTP GET through xproxy without upstream proxy."""
        target_host, target_port = target_server

        config = {
            "proxy": {},
            "listen": {"host": "127.0.0.1", "port": 0},
            "direct": ["127.0.0.1", "localhost"],
        }

        server = ProxyServer(config)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        proxy_port = sock.getsockname()[1]

        thread = threading.Thread(target=_run_server, args=(server, sock), daemon=True)
        thread.start()
        time.sleep(0.1)

        try:
            body = send_http_request("127.0.0.1", proxy_port, target_host, target_port)
            assert body is not None
            data = json.loads(body.decode())
            assert data["method"] == "GET"
        finally:
            sock.close()

    def test_http_get_through_upstream(self, upstream_proxy, target_server):
        """HTTP GET through xproxy with upstream proxy."""
        target_host, target_port = target_server

        config = {
            "proxy": {"host": "127.0.0.1", "port": upstream_proxy},
            "listen": {"host": "127.0.0.1", "port": 0},
            "direct": [],  # nothing is direct, everything goes through upstream
        }

        server = ProxyServer(config)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        proxy_port = sock.getsockname()[1]

        thread = threading.Thread(target=_run_server, args=(server, sock), daemon=True)
        thread.start()
        time.sleep(0.1)

        try:
            body = send_http_request("127.0.0.1", proxy_port, target_host, target_port)
            assert body is not None
            data = json.loads(body.decode())
            assert data["via"] == "upstream"
            assert str(target_port) in data["path"]
        finally:
            sock.close()

    def test_direct_bypasses_upstream(self, upstream_proxy, target_server):
        """Direct host should bypass upstream proxy."""
        target_host, target_port = target_server

        config = {
            "proxy": {"host": "127.0.0.1", "port": upstream_proxy},
            "listen": {"host": "127.0.0.1", "port": 0},
            "direct": [target_host],  # target is direct
        }

        server = ProxyServer(config)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        proxy_port = sock.getsockname()[1]

        thread = threading.Thread(target=_run_server, args=(server, sock), daemon=True)
        thread.start()
        time.sleep(0.1)

        try:
            body = send_http_request("127.0.0.1", proxy_port, target_host, target_port)
            assert body is not None
            data = json.loads(body.decode())
            # Direct connection, so should reach the target server directly
            assert data["method"] == "GET"
            # Should NOT have "via": "upstream"
            assert "via" not in data
        finally:
            sock.close()


class TestReplace:
    """Integration tests for the URL path replace feature."""

    def send_path_only_request(self, proxy_host, proxy_port, path="/"):
        """Send a path-only HTTP GET request through xproxy (no absolute URL)."""
        sock = socket.create_connection((proxy_host, proxy_port), timeout=5)
        try:
            request = f"GET {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
            sock.sendall(request.encode())

            response = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                response += chunk
        finally:
            sock.close()

        parts = response.split(b"\r\n\r\n", 1)
        if len(parts) < 2:
            return None
        return parts[1]

    def test_http_replace_direct(self, target_server):
        """Path-only request with replace rule reaches the target server."""
        target_host, target_port = target_server

        config = {
            "proxy": {},
            "listen": {"host": "127.0.0.1", "port": 0},
            "direct": ["127.0.0.1", "localhost"],
            "replaces": [
                {
                    "match": "/openai/",
                    "target": {"host": target_host, "port": target_port},
                },
            ],
        }

        server = ProxyServer(config)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        proxy_port = sock.getsockname()[1]

        thread = threading.Thread(
            target=_run_server, args=(server, sock), daemon=True
        )
        thread.start()
        time.sleep(0.1)

        try:
            body = self.send_path_only_request("127.0.0.1", proxy_port, "/openai/v1/chat")
            assert body is not None
            data = json.loads(body.decode())
            # The target server receives the stripped path
            assert data["path"] == "/v1/chat"
            # Host header should be rewritten to target host
            assert target_host in data["host"]
        finally:
            sock.close()
