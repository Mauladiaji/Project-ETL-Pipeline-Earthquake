import pytest
import requests

from src.bmkg_pipeline import extract


class FakeResponse:
    def __init__(self, status=200, body=None, bad_json=False):
        self.status_code, self.body, self.bad_json = status, body, bad_json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)

    def json(self):
        if self.bad_json:
            raise requests.JSONDecodeError("not json", "", 0)
        return self.body


@pytest.fixture
def server(monkeypatch):
    """Replace the network: give a list of responses/exceptions, get the calls and waits back."""
    calls, waits = [], []

    def setup(*outcomes):
        queue = list(outcomes)

        def fake_get(url, timeout):
            calls.append(url)
            outcome = queue.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        monkeypatch.setattr(extract.requests, "get", fake_get)
        monkeypatch.setattr(extract.time, "sleep", waits.append)
        return calls, waits

    return setup


def test_url_is_built_without_double_slash():
    assert extract.build_feed_url("autogempa", "https://x/TEWS/") == "https://x/TEWS/autogempa.json"


def test_unknown_feed_is_rejected_before_any_request(server):
    calls, _ = server()
    with pytest.raises(ValueError):
        extract.fetch_feed("unknown", "https://x")
    assert calls == []


def test_success_needs_one_request(server):
    calls, waits = server(FakeResponse(body={"ok": 1}))
    assert extract.fetch_feed("autogempa", "https://x") == {"ok": 1}
    assert (len(calls), waits) == (1, [])


def test_client_error_is_not_retried(server):
    calls, waits = server(FakeResponse(status=404))
    with pytest.raises(extract.ExtractError):
        extract.fetch_feed("autogempa", "https://x")
    assert (len(calls), waits) == (1, [])


def test_server_error_is_retried_with_backoff_then_gives_up(server):
    calls, waits = server(*[FakeResponse(status=503)] * 3)
    with pytest.raises(extract.ExtractError):
        extract.fetch_feed("autogempa", "https://x")
    assert (len(calls), waits) == (3, [1, 2])


@pytest.mark.parametrize("failure", [requests.Timeout(), requests.ConnectionError(), FakeResponse(bad_json=True)])
def test_transient_failure_then_success(server, failure):
    calls, _ = server(failure, FakeResponse(body={"ok": 1}))
    assert extract.fetch_feed("autogempa", "https://x") == {"ok": 1}
    assert len(calls) == 2
