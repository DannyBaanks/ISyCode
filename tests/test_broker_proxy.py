import http.client
import threading

from isycode.broker_proxy import make_server


TOKEN_A = "a" * 43
TOKEN_B = "b" * 43


class _UpstreamResponse:
    status = 200

    def read(self, _limit):
        return b'{"status":"ok"}'

    def getheader(self, _name, default=None):
        return default


class _UpstreamConnection:
    requests = []

    def __init__(self, *_args, **_kwargs):
        pass

    def request(self, method, path, body=None, headers=None):
        self.requests.append((method, path, body, headers))

    def getresponse(self):
        return _UpstreamResponse()

    def close(self):
        pass


def _request(server, method, path, *, token=None, body=None):
    worker = threading.Thread(target=server.handle_request)
    worker.start()
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=2)
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    connection.request(method, path, body=body, headers=headers)
    response = connection.getresponse()
    result = response.status, dict(response.getheaders()), response.read()
    connection.close()
    worker.join(timeout=2)
    return result


def test_proxy_rejects_missing_and_cross_broker_tokens():
    _UpstreamConnection.requests = []
    server = make_server(
        "172.20.0.2", 0, TOKEN_A, connection_factory=_UpstreamConnection)
    try:
        assert _request(server, "POST", "/v1/context", body=b"{}")[0] == 401
        assert _request(
            server, "POST", "/v1/context", token=TOKEN_B, body=b"{}")[0] == 401
        assert _UpstreamConnection.requests == []
    finally:
        server.server_close()


def test_proxy_forwards_authorized_semantic_and_health_requests():
    _UpstreamConnection.requests = []
    server = make_server(
        "172.20.0.2", 0, TOKEN_A, connection_factory=_UpstreamConnection)
    try:
        assert _request(
            server, "POST", "/v1/context", token=TOKEN_A, body=b"{}")[0] == 200
        assert _request(server, "GET", "/health", token=TOKEN_A)[0] == 200
        assert [request[:2] for request in _UpstreamConnection.requests] == [
            ("POST", "/v1/context"), ("GET", "/health")]
        assert all(
            "Authorization" not in (request[3] or {})
            for request in _UpstreamConnection.requests)
    finally:
        server.server_close()
