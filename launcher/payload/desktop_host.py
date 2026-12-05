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



class ShutdownBridge:
    """Coordinates a visible shutdown sequence before the native window closes."""

    def __init__(self) -> None:
        import threading
        self._lock = threading.RLock()
        self._window = None
        self._close_allowed = False
        self._shutdown_requested = False

    def attach_window(self, window) -> None:
        self._window = window

    def on_closing(self) -> bool:
        """Cancel the first native close request and let the UI shut down cleanly."""
        with self._lock:
            if self._close_allowed:
                return True
            if self._shutdown_requested:
                return False
            self._shutdown_requested = True
            window = self._window

        if window is None:
            return True
        try:
            has_shutdown_handler = window.evaluate_js(
                "typeof window.PPA_BEGIN_SHUTDOWN === 'function'"
            )
            if not has_shutdown_handler:
                logging.info("Native close occurred before the Media Studio UI was ready")
                with self._lock:
                    self._close_allowed = True
                return True
            window.evaluate_js("window.PPA_BEGIN_SHUTDOWN('window-close')")
            logging.info("Native close request intercepted; waiting for managed processes to stop")
            return False
        except Exception:
            logging.exception("Could not start the UI shutdown sequence; allowing native close")
            with self._lock:
                self._close_allowed = True
            return True

    def shutdown_complete(self) -> dict:
        """Called by the UI only after the backend confirms process cleanup."""
        with self._lock:
            self._close_allowed = True
            window = self._window
        logging.info("Backend confirmed shutdown; closing the native desktop window")
        if window is not None:
            import threading
            threading.Thread(target=window.destroy, daemon=True, name="desktop-host-final-close").start()
        return {"ok": True}

def main() -> int:
    data_dir = configure_logging()
    if len(sys.argv) != 2:
        raise ValueError("Expected the local PressPlayAnime setup URL from the Windows launcher.")

    start_url = validate_local_url(sys.argv[1])
    # Imported here so URL validation/logging can be unit-tested without the
    # Windows-only GUI dependencies installed on the test machine.
    import webview

    logging.info("Starting pywebview using the Edge WebView2 renderer at %s", start_url)
    shutdown_bridge = ShutdownBridge()
    window = webview.create_window(
        APP_TITLE,
        start_url,
        width=1440,
        height=960,
        min_size=(1080, 720),
        resizable=True,
        frameless=False,
        js_api=shutdown_bridge,
    )
    shutdown_bridge.attach_window(window)
    window.events.closing += shutdown_bridge.on_closing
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
