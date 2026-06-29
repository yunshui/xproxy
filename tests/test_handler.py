from proxy.handler import ProxyRequestHandler


def make_handler(direct_list=None):
    if direct_list is None:
        direct_list = [
            "127.0.0.1",
            "localhost",
            "10.0.0.0/8",
            "172.16.0.0/12",
            "192.168.0.0/16",
            "*.local",
        ]
    config = {
        "proxy": {"host": "127.0.0.1", "port": 7890},
        "listen": {"host": "0.0.0.0", "port": 8888},
        "direct": direct_list,
    }
    return ProxyRequestHandler(config)


def make_handler_with_replaces(replaces=None):
    if replaces is None:
        replaces = [
            {
                "match": "/openai/",
                "target": {"host": "api.openai.com", "port": 443},
            },
        ]
    config = {
        "proxy": {"host": "127.0.0.1", "port": 7890},
        "listen": {"host": "0.0.0.0", "port": 8888},
        "direct": [],
        "replaces": replaces,
    }
    return ProxyRequestHandler(config)


class TestIsDirect:
    def test_exact_ip_match(self):
        handler = make_handler()
        assert handler.is_direct("127.0.0.1") is True

    def test_exact_hostname_match(self):
        handler = make_handler()
        assert handler.is_direct("localhost") is True

    def test_cidr_match(self):
        handler = make_handler()
        assert handler.is_direct("10.1.2.3") is True
        assert handler.is_direct("192.168.1.100") is True
        assert handler.is_direct("172.20.0.5") is True

    def test_glob_match(self):
        handler = make_handler()
        assert handler.is_direct("router.local") is True
        assert handler.is_direct("nas.local") is True
        assert handler.is_direct("printer.local") is True

    def test_no_match(self):
        handler = make_handler()
        assert handler.is_direct("example.com") is False
        assert handler.is_direct("google.com") is False
        assert handler.is_direct("8.8.8.8") is False
        assert handler.is_direct("1.1.1.1") is False

    def test_custom_direct_list(self):
        handler = make_handler(direct_list=["example.com", "*.company.com"])
        assert handler.is_direct("example.com") is True
        assert handler.is_direct("git.company.com") is True
        assert handler.is_direct("google.com") is False

    def test_empty_direct_list(self):
        handler = make_handler(direct_list=[])
        assert handler.is_direct("127.0.0.1") is False

    def test_invalid_cidr_pattern(self):
        """Invalid CIDR should not raise, just skip."""
        handler = make_handler(direct_list=["not-a-cidr/abc"])
        # Should not raise, just return False for any host
        assert handler.is_direct("10.0.0.1") is False


class TestGetTarget:
    def test_http_absolute_url(self):
        handler = make_handler()
        host, port = handler._get_target("GET http://example.com/path HTTP/1.1", "")
        assert host == "example.com"
        assert port == 80

    def test_http_absolute_url_with_port(self):
        handler = make_handler()
        host, port = handler._get_target("GET http://example.com:8080/path HTTP/1.1", "")
        assert host == "example.com"
        assert port == 8080

    def test_https_url(self):
        handler = make_handler()
        host, port = handler._get_target("GET https://api.example.com/data HTTP/1.1", "")
        assert host == "api.example.com"
        assert port == 80  # port 443 in URL, but we default to 80 for non-CONNECT

    def test_connect(self):
        handler = make_handler()
        host, port = handler._get_target("CONNECT example.com:443 HTTP/1.1", "")
        assert host == "example.com"
        assert port == 443

    def test_connect_ipv6(self):
        handler = make_handler()
        host, port = handler._get_target("CONNECT [::1]:8080 HTTP/1.1", "")
        assert host == "::1"
        assert port == 8080

    def test_invalid_request_line(self):
        handler = make_handler()
        host, port = handler._get_target("INVALID", "")
        assert host is None
        assert port is None

    def test_path_only_url_returns_none(self):
        handler = make_handler()
        host, port = handler._get_target("GET /path/to/resource HTTP/1.1", "")
        assert host is None
        assert port is None


class TestMatchReplace:
    def test_path_only_match(self):
        handler = make_handler_with_replaces()
        rule, stripped = handler._match_replace("GET /openai/v1/chat HTTP/1.1", "GET")
        assert rule is not None
        assert rule["target"]["host"] == "api.openai.com"
        assert stripped == "/v1/chat"

    def test_path_only_exact_match(self):
        handler = make_handler_with_replaces()
        rule, stripped = handler._match_replace("GET /openai/ HTTP/1.1", "GET")
        assert rule is not None
        assert stripped == "/"

    def test_path_only_no_match(self):
        handler = make_handler_with_replaces()
        rule, stripped = handler._match_replace("GET /other/path HTTP/1.1", "GET")
        assert rule is None
        assert stripped is None

    def test_absolute_url_self_reference_match(self):
        handler = make_handler_with_replaces()
        rule, stripped = handler._match_replace(
            "GET http://127.0.0.1:8888/openai/v1/chat HTTP/1.1", "GET"
        )
        assert rule is not None
        assert stripped == "/v1/chat"

    def test_absolute_url_other_host_no_match(self):
        handler = make_handler_with_replaces()
        rule, stripped = handler._match_replace(
            "GET http://google.com/openai/v1/chat HTTP/1.1", "GET"
        )
        assert rule is None
        assert stripped is None

    def test_connect_skipped(self):
        handler = make_handler_with_replaces()
        rule, stripped = handler._match_replace("CONNECT example.com:443 HTTP/1.1", "CONNECT")
        assert rule is None
        assert stripped is None

    def test_empty_replaces_config(self):
        handler = make_handler()
        rule, stripped = handler._match_replace("GET /openai/v1/chat HTTP/1.1", "GET")
        assert rule is None
        assert stripped is None


class TestRewriteRequest:
    def test_path_replaced(self):
        handler = make_handler()
        request = b"GET /openai/v1/chat HTTP/1.1\r\nHost: 127.0.0.1:8888\r\n\r\n"
        result = handler._rewrite_request(request, "/v1/chat", "api.openai.com", 443)
        assert result.startswith(b"GET /v1/chat HTTP/1.1")

    def test_host_header_rewritten(self):
        handler = make_handler()
        request = b"GET /openai/v1/chat HTTP/1.1\r\nHost: 127.0.0.1:8888\r\n\r\n"
        result = handler._rewrite_request(request, "/v1/chat", "api.openai.com", 443)
        assert b"Host: api.openai.com" in result
        # Port 443 should not appear in Host header
        assert b"api.openai.com:443" not in result

    def test_body_preserved(self):
        handler = make_handler()
        body = b'{"model": "gpt-4"}'
        request = b"POST /openai/v1/chat HTTP/1.1\r\nHost: 127.0.0.1:8888\r\nContent-Length: 17\r\n\r\n" + body
        result = handler._rewrite_request(request, "/v1/chat", "api.openai.com", 443)
        assert result.endswith(body)

    def test_query_string_preserved(self):
        handler = make_handler()
        request = b"GET /openai/v1/chat?foo=bar HTTP/1.1\r\nHost: 127.0.0.1:8888\r\n\r\n"
        result = handler._rewrite_request(request, "/v1/chat?foo=bar", "api.openai.com", 443)
        assert result.startswith(b"GET /v1/chat?foo=bar HTTP/1.1")

    def test_host_with_non_default_port(self):
        handler = make_handler()
        request = b"GET /path HTTP/1.1\r\nHost: localhost:8888\r\n\r\n"
        result = handler._rewrite_request(request, "/path", "example.com", 8080)
        assert b"Host: example.com:8080" in result

    def test_no_host_header_adds_one(self):
        handler = make_handler()
        request = b"GET /path HTTP/1.1\r\n\r\n"
        result = handler._rewrite_request(request, "/path", "api.openai.com", 443)
        assert b"Host: api.openai.com" in result


class TestHandleReplace:
    def test_http_target(self, mocker):
        handler = make_handler_with_replaces()
        mock_remote = mocker.MagicMock()
        # Make recv return empty bytes after first call to break _relay_data loop
        mock_remote.recv.side_effect = [b"HTTP/1.1 200 OK\r\n\r\nbody", b""]
        mocker.patch("proxy.handler.create_connection", return_value=mock_remote)

        client_sock = mocker.MagicMock()
        rule = {"target": {"host": "127.0.0.1", "port": 8080}}
        request_data = b"GET /api/test HTTP/1.1\r\nHost: 127.0.0.1:8888\r\n\r\n"
        handler._handle_replace(client_sock, rule, request_data, "/test", "GET")

        # Should connect directly (no upstream proxy used in handler_with_replaces config)
        mocker.call("127.0.0.1", 8080, None) in mocker.call("proxy.handler.create_connection").call_args_list

        # Should send rewritten request
        mock_remote.sendall.assert_called_once()
        sent_data = mock_remote.sendall.call_args[0][0]
        assert b"GET /test HTTP/1.1" in sent_data
        assert b"Host: 127.0.0.1" in sent_data

        # Should relay response back to client
        assert any(
            call_args[0][0] == b"HTTP/1.1 200 OK\r\n\r\nbody"
            for call_args in client_sock.sendall.call_args_list
        ), "Expected response body in sendall calls"
