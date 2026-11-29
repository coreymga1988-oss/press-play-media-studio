"""Native Windows WebView2 host for PressPlayAnime Media Studio.

The Go launcher starts this PyInstaller-packaged process on the setup page.
That page polls the launcher's local status endpoint and navigates this same
window to the FastAPI UI once the backend is ready.
"""
from __future__ import annotations

import logging
import os
import sys
import traceback
from pathlib import Path
from urllib.parse import urlsplit

APP_TITLE = "PressPlayAnime Media Studio"


def validate_local_url(value: str) -> str:
    """Allow only an explicit loopback HTTP URL supplied by our Go launcher."""
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("The desktop host received an invalid local startup URL.") from exc

    if (
        parsed.scheme.lower() != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or port is None
        or not 1 <= port <= 65535
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("The desktop host only accepts a local HTTP URL on the loopback interface.")
    return value


def configure_logging() -> Path:
    data_dir = Path(os.environ.get("PPA_APP_DATA_DIR", Path.cwd())).expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=data_dir / "desktop-host-python.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf-8",
    )
    return data_dir


def main() -> int:
    data_dir = configure_logging()
    if len(sys.argv) != 2:
        raise ValueError("Expected the local PressPlayAnime setup URL from the Windows launcher.")

    start_url = validate_local_url(sys.argv[1])
    # Imported here so URL validation/logging can be unit-tested without the
    # Windows-only GUI dependencies installed on the test machine.
    import webview

    logging.info("Starting pywebview using the Edge WebView2 renderer at %s", start_url)
    webview.create_window(
        APP_TITLE,
        start_url,
        width=1440,
        height=960,
        min_size=(1080, 720),
        resizable=True,
        frameless=False,
    )
    # Deliberately force WebView2: do not silently fall back to legacy MSHTML.
    # WebView2 Evergreen Runtime is a Windows prerequisite for this native UI.
    webview.start(
        gui="edgechromium",
        debug=False,
        private_mode=True,
        storage_path=str(data_dir / "webview2-data"),
    )
    logging.info("Native WebView window closed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        details = traceback.format_exc()
        try:
            configure_logging()
            logging.critical("Desktop host failed:\n%s", details)
        except Exception:
            pass
        raise SystemExit(1)
