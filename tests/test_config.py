import os
import tempfile
import yaml

from proxy.config import load_config, DEFAULT_CONFIG


def test_default_config():
    """Test that loading a non-existent path returns defaults."""
    config = load_config(path="/tmp/nonexistent_config_xproxy.yaml")
    assert config["proxy"] == DEFAULT_CONFIG["proxy"]
    assert config["listen"] == DEFAULT_CONFIG["listen"]
    assert config["direct"] == DEFAULT_CONFIG["direct"]


def test_load_from_file():
    """Test loading config from a YAML file."""
    data = {
        "proxy": {"host": "10.0.0.1", "port": 8080},
        "listen": {"host": "127.0.0.1", "port": 9999},
        "direct": ["example.com"],
    }
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        yaml.dump(data, f)
        path = f.name

    try:
        config = load_config(path=path)
        assert config["proxy"] == {"host": "10.0.0.1", "port": 8080}
        assert config["listen"] == {"host": "127.0.0.1", "port": 9999}
        assert config["direct"] == ["example.com"]
    finally:
        os.unlink(path)


def test_partial_config_merge():
    """Test that partial config merges with defaults."""
    data = {
        "proxy": {"host": "10.0.0.1", "port": 8080},
    }
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        yaml.dump(data, f)
        path = f.name

    try:
        config = load_config(path=path)
        # proxy should be overridden
        assert config["proxy"] == {"host": "10.0.0.1", "port": 8080}
        # listen and direct should stay as defaults
        assert config["listen"] == DEFAULT_CONFIG["listen"]
        assert config["direct"] == DEFAULT_CONFIG["direct"]
    finally:
        os.unlink(path)


def test_env_override_proxy_host(monkeypatch):
    """Test that XPROXY_PROXY_HOST overrides config."""
    monkeypatch.setenv("XPROXY_PROXY_HOST", "proxy.example.com")
    monkeypatch.setenv("XPROXY_PROXY_PORT", "3128")
    config = load_config(path="/tmp/nonexistent_config_xproxy.yaml")
    assert config["proxy"]["host"] == "proxy.example.com"
    assert config["proxy"]["port"] == 3128


def test_env_override_listen(monkeypatch):
    """Test that XPROXY_LISTEN_* overrides config."""
    monkeypatch.setenv("XPROXY_LISTEN_HOST", "192.168.1.1")
    monkeypatch.setenv("XPROXY_LISTEN_PORT", "8000")
    config = load_config(path="/tmp/nonexistent_config_xproxy.yaml")
    assert config["listen"]["host"] == "192.168.1.1"
    assert config["listen"]["port"] == 8000
