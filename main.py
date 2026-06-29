from proxy.config import load_config
from proxy.log_util import setup_logging
from proxy.server import ProxyServer


def main():
    config = load_config()
    setup_logging(config.get("logging", {}))
    server = ProxyServer(config)
    server.start()


if __name__ == "__main__":
    main()
