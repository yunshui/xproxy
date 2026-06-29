import logging
import socket
import threading

from .handler import ProxyRequestHandler

logger = logging.getLogger("xproxy")


class ProxyServer:
    def __init__(self, config):
        self.config = config
        self.handler = ProxyRequestHandler(config)

    def start(self):
        listen_cfg = self.config["listen"]
        host = listen_cfg["host"]
        port = listen_cfg["port"]

        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_sock.bind((host, port))
        server_sock.listen(128)

        logger.info("xproxy listening on %s:%d", host, port)

        try:
            while True:
                client_sock, addr = server_sock.accept()
                logger.debug("Connection from %s:%d", *addr)
                t = threading.Thread(
                    target=self.handler.handle,
                    args=(client_sock, addr),
                    daemon=True,
                )
                t.start()
        except KeyboardInterrupt:
            logger.info("Shutting down...")
        finally:
            server_sock.close()
