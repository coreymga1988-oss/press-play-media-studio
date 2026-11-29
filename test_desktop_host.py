from __future__ import annotations

import pytest

from desktop_host import validate_local_url


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:49152/",
        "http://localhost:49152/",
        "http://[::1]:49152/status",
    ],
)
def test_validate_local_url_accepts_loopback_http(url: str) -> None:
    assert validate_local_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:49152/",
        "http://example.com:49152/",
        "http://127.0.0.1/",
        "http://127.0.0.1:70000/",
        "http://user:pass@127.0.0.1:49152/",
        "file:///C:/Windows/win.ini",
    ],
)
def test_validate_local_url_rejects_non_loopback_or_invalid_urls(url: str) -> None:
    with pytest.raises(ValueError):
        validate_local_url(url)


def test_validate_local_url_rejects_malformed_port() -> None:
    with pytest.raises(ValueError):
        validate_local_url("http://127.0.0.1:not-a-port/")
