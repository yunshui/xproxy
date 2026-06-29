import os
import yaml

DEFAULT_CONFIG = {
    "proxy": {
        "host": "127.0.0.1",
        "port": 7890,
    },
    "listen": {
        "host": "0.0.0.0",
        "port": 8888,
    },
    "direct": [
        "127.0.0.1",
        "localhost",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "*.local",
    ],
    "replaces": [],
}

CONFIG_PATH = os.environ.get(
    "XPROXY_CONFIG",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.yaml"),
)


def load_config(path=None):
    path = path or CONFIG_PATH
    config = DEFAULT_CONFIG.copy()

    if os.path.exists(path):
        with open(path, "r") as f:
            loaded = yaml.safe_load(f) or {}
        for key in config:
            if key in loaded:
                config[key] = loaded[key]

    # Environment variable overrides
    if "XPROXY_PROXY_HOST" in os.environ:
        config["proxy"]["host"] = os.environ["XPROXY_PROXY_HOST"]
    if "XPROXY_PROXY_PORT" in os.environ:
        config["proxy"]["port"] = int(os.environ["XPROXY_PROXY_PORT"])
    if "XPROXY_LISTEN_HOST" in os.environ:
        config["listen"]["host"] = os.environ["XPROXY_LISTEN_HOST"]
    if "XPROXY_LISTEN_PORT" in os.environ:
        config["listen"]["port"] = int(os.environ["XPROXY_LISTEN_PORT"])

    return config
