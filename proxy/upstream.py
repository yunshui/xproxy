import socket


def create_connection(host, port, proxy_config=None, timeout=60):
    """Create a TCP connection to the target.

    If proxy_config is provided and has host/port, connects through the upstream proxy.
    Otherwise connects directly to the target.
    """
    if proxy_config and proxy_config.get("host") and proxy_config.get("port"):
        return _connect_to_proxy(proxy_config["host"], proxy_config["port"], host, port, timeout)
    return _connect_direct(host, port, timeout)


def _connect_direct(host, port, timeout):
    sock = socket.create_connection((host, port), timeout=timeout)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return sock


def _connect_to_proxy(proxy_host, proxy_port, target_host, target_port, timeout):
    sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return sock
