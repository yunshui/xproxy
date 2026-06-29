import fnmatch
import ipaddress
import logging
import socket
import ssl
import threading
import time
from urllib.parse import urlparse

from .log_util import clear_log_context, set_log_context
from .upstream import create_connection

try:
    import certifi
    _CA_BUNDLE = certifi.where()
except ImportError:
    _CA_BUNDLE = None

logger = logging.getLogger("xproxy")


class ProxyRequestHandler:
    def __init__(self, config):
        self.config = config

    def is_direct(self, host):
        """Check if the given host should bypass the upstream proxy."""
        patterns = self.config.get("direct", [])
        for pattern in patterns:
            # CIDR notation
            if "/" in pattern:
                try:
                    network = ipaddress.ip_network(pattern, strict=False)
                    try:
                        addr = ipaddress.ip_address(host)
                        if addr in network:
                            return True
                    except ValueError:
                        pass
                except ValueError:
                    pass
            # Glob-style domain matching
            elif fnmatch.fnmatch(host, pattern):
                return True
        return False

    def _get_proxy_config(self):
        return self.config.get("proxy")

    def _get_target(self, request_line, headers):
        """Extract target host and port from the request."""
        parts = request_line.split()
        if len(parts) < 2:
            return None, None
        method = parts[0]
        url = parts[1]

        if method == "CONNECT":
            # CONNECT host:port HTTP/1.1
            host_port = url
        else:
            parsed = urlparse(url)
            # Path-only URL (no scheme, no netloc) — can't determine target
            if not parsed.netloc:
                return None, None
            host_port = parsed.netloc

        if ":" in host_port:
            host, port_str = host_port.rsplit(":", 1)
            try:
                port = int(port_str)
            except ValueError:
                port = 80
        else:
            host = host_port
            port = 80

        # Remove brackets from IPv6 addresses
        host = host.strip("[]")
        return host, port

    def _match_replace(self, request_line, method):
        """Check if the request matches a replace rule.

        Returns (rule, stripped_path) on match, or (None, None) on no match.
        Skips CONNECT requests.
        """
        if method == "CONNECT":
            return None, None

        replaces = self.config.get("replaces", [])
        if not replaces:
            return None, None

        parts = request_line.split()
        if len(parts) < 2:
            return None, None
        url = parts[1]

        parsed = urlparse(url)

        # Path-only request like "GET /openai/xxx"
        if not parsed.netloc:
            path = url
        else:
            # Absolute URL — only match if pointing to this proxy
            listen_host = self.config.get("listen", {}).get("host", "0.0.0.0")
            listen_port = self.config.get("listen", {}).get("port", 8888)
            host = parsed.hostname
            port = parsed.port or (443 if parsed.scheme == "https" else 80)

            if host not in ("127.0.0.1", "localhost"):
                return None, None
            if port != listen_port:
                return None, None
            path = parsed.path

        for rule in replaces:
            match_prefix = rule.get("match", "")
            if path.startswith(match_prefix):
                stripped = path[len(match_prefix):]
                if not stripped.startswith("/"):
                    stripped = "/" + stripped
                return rule, stripped

        return None, None

    def _rewrite_request(self, request_data, stripped_path, target_host, target_port):
        """Rewrite the HTTP request: replace path and Host header."""
        request_line_end = request_data.find(b"\r\n")
        if request_line_end == -1:
            return request_data

        request_line = request_data[:request_line_end].decode("utf-8", errors="replace")
        parts = request_line.split(" ", 2)
        if len(parts) < 2:
            return request_data

        # Replace path in request line
        parts[1] = stripped_path
        new_request_line = " ".join(parts)

        header_end = request_data.find(b"\r\n\r\n")
        if header_end == -1:
            return new_request_line.encode() + request_data[request_line_end:]

        # Rewrite Host header
        headers_raw = request_data[request_line_end + 2:header_end]
        headers_str = headers_raw.decode("utf-8", errors="replace")
        new_headers = []
        host_replaced = False
        for line in headers_str.split("\r\n"):
            if line.lower().startswith("host:"):
                new_host = target_host
                if target_port not in (80, 443):
                    new_host += f":{target_port}"
                new_headers.append(f"Host: {new_host}")
                host_replaced = True
            else:
                new_headers.append(line)

        if not host_replaced:
            new_host = target_host
            if target_port not in (80, 443):
                new_host += f":{target_port}"
            new_headers.append(f"Host: {new_host}")

        body = request_data[header_end + 4:]
        return (new_request_line.encode() + b"\r\n"
                + "\r\n".join(new_headers).encode() + b"\r\n\r\n"
                + body)

    def _handle_replace(self, client_sock, replace_config, request_data, stripped_path, method):
        """Forward a rewritten request to the replace target.

        For HTTPS (port 443): creates a CONNECT tunnel (through upstream proxy if configured),
        wraps with TLS, then sends the rewritten HTTP request.
        For HTTP: connects directly and sends the rewritten request.
        """
        target_host = replace_config["target"]["host"]
        target_port = int(replace_config["target"]["port"])

        rewritten = self._rewrite_request(request_data, stripped_path, target_host, target_port)

        try:
            if target_port == 443:
                # HTTPS target — create tunnel, TLS wrap, then send HTTP
                proxy_config = self._get_proxy_config()
                if proxy_config and proxy_config.get("host"):
                    remote = create_connection(target_host, target_port, proxy_config)
                    connect_req = f"CONNECT {target_host}:{target_port} HTTP/1.1\r\n\r\n".encode()
                    remote.sendall(connect_req)
                    resp = remote.recv(4096)
                    if b"200" not in resp[:16]:
                        logger.warning("Upstream proxy rejected CONNECT to %s:%d", target_host, target_port)
                        client_sock.send(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                        remote.close()
                        return
                else:
                    remote = create_connection(target_host, target_port, None)

                context = ssl.create_default_context(cafile=_CA_BUNDLE)
                remote_ssl = context.wrap_socket(remote, server_hostname=target_host)
                remote_ssl.sendall(rewritten)
                status_code, elapsed = self._relay_data(client_sock, remote_ssl)
                logger.info("REPLACE_END|%d|%.3f", status_code, elapsed)
            else:
                # HTTP target — connect directly and send
                remote = create_connection(target_host, target_port, None)
                remote.sendall(rewritten)
                status_code, elapsed = self._relay_data(client_sock, remote)
                logger.info("REPLACE_END|%d|%.3f", status_code, elapsed)
        except Exception as e:
            logger.warning("Replace failed for %s:%d: %s", target_host, target_port, e)
            try:
                client_sock.send(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            except Exception:
                pass
            try:
                remote.close()
            except Exception:
                pass

    def handle(self, client_sock, addr=None):
        """Handle a client connection."""
        client_ip = addr[0] if addr else "-"
        try:
            data = client_sock.recv(65536)
            if not data:
                return

            request = data
            request_line_end = data.find(b"\r\n")
            if request_line_end == -1:
                return

            request_line = data[:request_line_end].decode("utf-8", errors="replace")
            method = request_line.split(" ", 1)[0]

            # Extract URL for log context
            parts = request_line.split()
            url = parts[1] if len(parts) >= 2 else "-"
            set_log_context(ip=client_ip, url=url)

            logger.info("START|%s|%s", method, url)

            # Check replace rules before normal target resolution
            replace_rule, stripped_path = self._match_replace(request_line, method)
            if replace_rule:
                logger.info("%s replace %s -> %s:%d%s",
                            method, replace_rule.get("match"),
                            replace_rule["target"]["host"], replace_rule["target"]["port"],
                            stripped_path)
                self._handle_replace(client_sock, replace_rule, data, stripped_path, method)
                return

            # Parse headers to find host and other info
            header_end = data.find(b"\r\n\r\n")
            headers_raw = data[len(request_line) + 2:header_end] if header_end != -1 else b""

            host, port = self._get_target(request_line, headers_raw.decode("utf-8", errors="replace"))
            if not host:
                logger.warning("Could not parse target from request: %s", request_line)
                client_sock.send(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                return

            logger.info("%s %s:%d (direct=%s)", method, host, port, self.is_direct(host))

            if method == "CONNECT":
                self._handle_connect(client_sock, host, port, request)
            else:
                self._handle_http(client_sock, host, port, request, method)

        except Exception as e:
            logger.error("Error handling request: %s", e, exc_info=True)
            try:
                client_sock.send(b"HTTP/1.1 500 Internal Server Error\r\n\r\n")
            except Exception:
                pass
        finally:
            try:
                client_sock.close()
            except Exception:
                pass
            clear_log_context()

    def _handle_http(self, client_sock, host, port, request_data, method):
        """Handle an HTTP (non-CONNECT) request."""
        direct = self.is_direct(host)
        proxy_config = None if direct else self._get_proxy_config()

        try:
            remote = create_connection(host, port, proxy_config)
        except Exception as e:
            logger.warning("Failed to connect to %s:%d: %s", host, port, e)
            client_sock.send(f"HTTP/1.1 502 Bad Gateway\r\n\r\n".encode())
            return

        try:
            # When going direct to origin, rewrite absolute URL to path-only
            if direct:
                request_line_end = request_data.find(b"\r\n")
                request_line = request_data[:request_line_end].decode("utf-8", errors="replace")
                parts = request_line.split(" ", 2)
                if len(parts) == 3:
                    parsed = urlparse(parts[1])
                    path = parsed.path or "/"
                    if parsed.query:
                        path += "?" + parsed.query
                    parts[1] = path
                    new_request_line = " ".join(parts)
                    request_data = new_request_line.encode() + request_data[request_line_end:]

            remote.sendall(request_data)
            status_code, elapsed = self._relay_data(client_sock, remote)
            logger.info("END|%d|%.3f", status_code, elapsed)
        except Exception as e:
            logger.error("Error during HTTP relay: %s", e)
        finally:
            try:
                remote.close()
            except Exception:
                pass

    def _handle_connect(self, client_sock, host, port, request_data):
        """Handle a CONNECT request (HTTPS tunnel)."""
        direct = self.is_direct(host)
        proxy_config = None if direct else self._get_proxy_config()

        try:
            remote = create_connection(host, port, proxy_config)

            # If going through upstream proxy, send CONNECT to upstream
            if not direct:
                connect_req = f"CONNECT {host}:{port} HTTP/1.1\r\n\r\n".encode()
                remote.sendall(connect_req)

                # Read upstream proxy response
                response = remote.recv(4096)
                if b"200" not in response[:16]:
                    logger.warning("Upstream proxy rejected CONNECT to %s:%d", host, port)
                    client_sock.send(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                    remote.close()
                    return

            # Respond to client with 200
            client_sock.send(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            logger.info("TUNNEL|%s:%d|established", host, port)

            # Start bidirectional relay
            self._relay_bidirectional(client_sock, remote)

            logger.info("TUNNEL|%s:%d|closed", host, port)

        except Exception as e:
            logger.warning("CONNECT failed to %s:%d: %s", host, port, e)
            try:
                client_sock.send(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            except Exception:
                pass

    def _relay_data(self, client_sock, remote_sock, idle_timeout=5):
        """Relay data from remote to client after sending the request.

        Returns (status_code, elapsed_seconds) by parsing the first
        chunk for an HTTP status line. Uses idle_timeout to detect
        response completion on keep-alive connections.
        """
        start = time.time()
        status_code = 0
        first = True
        original_timeout = remote_sock.gettimeout()
        try:
            while True:
                data = remote_sock.recv(65536)
                if not data:
                    break
                if first:
                    # Parse status line from first chunk
                    line_end = data.find(b"\r\n")
                    if line_end != -1:
                        status_line = data[:line_end].decode("utf-8", errors="replace")
                        parts = status_line.split(" ", 2)
                        if len(parts) >= 2 and parts[0].startswith("HTTP/"):
                            try:
                                status_code = int(parts[1])
                            except ValueError:
                                pass
                    first = False
                    # After headers received, set idle timeout for keep-alive
                    remote_sock.settimeout(idle_timeout)
                client_sock.sendall(data)
        except socket.timeout:
            # Idle timeout reached — response is complete on keep-alive
            pass
        finally:
            # Restore original timeout if caller reuses the socket
            try:
                remote_sock.settimeout(original_timeout)
            except Exception:
                pass
        elapsed = time.time() - start
        return status_code, elapsed
        elapsed = time.time() - start
        return status_code, elapsed

    def _relay_bidirectional(self, sock1, sock2):
        """Bidirectional relay between two sockets using two threads."""
        stop_event = threading.Event()

        def relay(src, dst, stop):
            try:
                while not stop.is_set():
                    data = src.recv(65536)
                    if not data:
                        break
                    dst.sendall(data)
            except Exception:
                pass
            finally:
                stop.set()

        t1 = threading.Thread(target=relay, args=(sock1, sock2, stop_event), daemon=True)
        t2 = threading.Thread(target=relay, args=(sock2, sock1, stop_event), daemon=True)

        t1.start()
        t2.start()

        t1.join()
        t2.join()
