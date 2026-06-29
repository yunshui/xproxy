from unittest.mock import patch

from proxy.upstream import create_connection


@patch("proxy.upstream._connect_direct")
def test_create_connection_no_proxy(mock_direct):
    """Without proxy config, should connect directly."""
    mock_direct.return_value = "direct_sock"
    result = create_connection("example.com", 80, proxy_config=None)
    mock_direct.assert_called_once_with("example.com", 80, 60)
    assert result == "direct_sock"


@patch("proxy.upstream._connect_direct")
def test_create_connection_direct_empty_proxy_config(mock_direct):
    """With empty proxy config, should connect directly."""
    mock_direct.return_value = "direct_sock"
    result = create_connection("example.com", 80, proxy_config={})
    mock_direct.assert_called_once_with("example.com", 80, 60)
    assert result == "direct_sock"


@patch("proxy.upstream._connect_to_proxy")
def test_create_connection_via_proxy(mock_proxy):
    """With proxy config, should connect via proxy."""
    mock_proxy.return_value = "proxy_sock"
    proxy_config = {"host": "127.0.0.1", "port": 7890}
    result = create_connection("example.com", 80, proxy_config=proxy_config)
    mock_proxy.assert_called_once_with("127.0.0.1", 7890, "example.com", 80, 60)
    assert result == "proxy_sock"
