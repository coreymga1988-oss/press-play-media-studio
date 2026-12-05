from __future__ import annotations

import atexit
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import hashlib
import urllib.request
import urllib.error
import urllib.parse
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

# The private Windows embeddable Python runtime is configured with a
# python313._pth file. That file replaces normal sys.path initialization and
# intentionally ignores PYTHONPATH/current-directory additions. app.py is
# launched by absolute path, so explicitly add its sibling-module directory
# before importing local modules such as windows_picker.py.
def _ensure_app_module_dir_on_path() -> str:
    """Make sibling app modules importable with the isolated embedded runtime."""
    module_dir = str(Path(__file__).resolve().parent)
    if module_dir not in sys.path:
        sys.path.insert(0, module_dir)
    return module_dir


APP_MODULE_DIR = _ensure_app_module_dir_on_path()

from windows_picker import PickerError, select_files, select_path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

APP_NAME = "PressPlayAnime Media Studio"

def _load_app_version() -> str:
    """Use the version injected by the native launcher; fall back to VERSION in source runs."""
    configured = os.environ.get("PPA_APP_VERSION", "").strip()
    if configured and re.fullmatch(r"\d+\.\d+\.\d+", configured):
        return configured
    try:
        source_version = (Path(__file__).resolve().parent / "VERSION").read_text(encoding="utf-8").strip()
        if re.fullmatch(r"\d+\.\d+\.\d+", source_version):
            return source_version
    except OSError:
        pass
    return "0.0.0"

APP_VERSION = _load_app_version()
LAUNCHER_CONTROL_URL = os.environ.get("PPA_LAUNCHER_CONTROL_URL", "").strip().rstrip("/")
LAUNCHER_CONTROL_TOKEN = os.environ.get("PPA_LAUNCHER_CONTROL_TOKEN", "").strip()

if getattr(sys, "frozen", False):
    RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    APP_ROOT = Path(sys.executable).resolve().parent
else:
    APP_ROOT = Path(__file__).resolve().parent
    RESOURCE_ROOT = APP_ROOT

WEB_ROOT = RESOURCE_ROOT / "web"
SCRIPT_ROOT = RESOURCE_ROOT / "scripts"
TOOLS_ROOT = RESOURCE_ROOT / "tools"

if os.environ.get("PPA_APP_DATA_DIR"):
    APP_DATA = Path(os.environ["PPA_APP_DATA_DIR"]).expanduser().resolve()
elif os.name == "nt":
    APP_DATA = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "PressPlayAnimeMediaStudio"
else:
    APP_DATA = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "pressplayanime-media-studio"

CONFIG_FILE = APP_DATA / "settings.json"
CONNECTION_FILE = APP_DATA / "pressplay-connection.json"
PENDING_SUBTITLE_FILE = APP_DATA / "pressplay-pending-subtitle.json"
RUNTIME_ROOT = APP_DATA / "runtime"
APP_DATA.mkdir(parents=True, exist_ok=True)
RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)

# The Windows launcher also has a single-instance mutex. This second,
# backend-specific mutex prevents an orphaned pythonw.exe from being silently
# duplicated when a user starts the EXE again after an abnormal close.
BACKEND_INSTANCE_MUTEX_HANDLE: int | None = None

def _acquire_backend_instance_mutex() -> None:
    global BACKEND_INSTANCE_MUTEX_HANDLE
    if os.name != "nt" or os.environ.get("PPA_ENFORCE_SINGLE_INSTANCE") != "1":
        return
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.CreateMutexW(None, False, "Local\\PressPlayAnimeMediaStudio_Backend")
    if not handle:
        raise RuntimeError(f"Could not create the application instance guard (Windows error {ctypes.get_last_error()}).")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        raise RuntimeError(
            "Another PressPlayAnime Media Studio backend is still running. "
            "Close its existing application window before starting another copy. "
            "No existing Python or browser processes were terminated."
        )
    BACKEND_INSTANCE_MUTEX_HANDLE = int(handle) if isinstance(handle, int) else int(handle.value)


_acquire_backend_instance_mutex()

APP_TOKEN = secrets.token_urlsafe(32)
JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = threading.RLock()
B2_SESSIONS: dict[str, dict[str, Any]] = {}
B2_LOCK = threading.RLock()
PRESSPLAY_LOCK = threading.RLock()
PRESSPLAY_PAIR: dict[str, Any] = {}
# Native Windows pickers are process-global UI. Serialize across every page/tab.
NATIVE_PICKER_LOCK = threading.Lock()
SERVER = None

# Track browser tabs so closing the final app tab also stops the local server.
# A short normal-close grace supports page reloads; a longer heartbeat expiry
# handles browsers that are force-closed without dispatching pagehide.
CLIENT_LOCK = threading.RLock()
CLIENT_HEARTBEATS: dict[str, tuple[float, str]] = {}
CLIENTS_EVER_SEEN = False
CLIENT_EMPTY_SINCE: float | None = None
CLIENT_EMPTY_REASON: str | None = None  # explicit pagehide vs. ambiguous heartbeat expiry
# Browsers can throttle background-tab timers to around one minute. Keep a
# generous lease so a hidden tab is not mistaken for a closed app.
CLIENT_HEARTBEAT_TTL = 150.0
CLIENT_CLOSE_GRACE = 6.0
CLIENT_STARTUP_GRACE = 180.0
APP_STARTED_AT = time.time()
SHUTDOWN_STARTED = False
SHUTDOWN_LOCK = threading.Lock()
SHUTDOWN_STATUS_LOCK = threading.RLock()
SHUTDOWN_STATUS: dict[str, Any] = {
    "phase": "idle",
    "detail": "The application is running.",
    "active_processes": 0,
    "updated_at": time.time(),
}


def _set_shutdown_status(phase: str, detail: str, active_processes: int | None = None) -> None:
    with SHUTDOWN_STATUS_LOCK:
        SHUTDOWN_STATUS["phase"] = phase
        SHUTDOWN_STATUS["detail"] = detail
        if active_processes is not None:
            SHUTDOWN_STATUS["active_processes"] = max(0, int(active_processes))
        SHUTDOWN_STATUS["updated_at"] = time.time()


def _count_active_managed_processes() -> int:
    with PROCESS_TREE_LOCK:
        processes = list(PROCESS_OBJECTS.values())
    active = 0
    for process in processes:
        try:
            if process.poll() is None:
                active += 1
        except Exception:
            active += 1
    return active

# Windows Job Objects own every child process launched for a task. Closing the
# job handle terminates the entire process tree (PowerShell, FFmpeg, Shaka, B2,
# and any grandchildren), even if the original PowerShell parent has exited.
PROCESS_TREE_LOCK = threading.RLock()
PROCESS_TREE_GUARDS: dict[int, int] = {}
PROCESS_OBJECTS: dict[int, subprocess.Popen] = {}

# Keep Windows awake only while a real encode, package, upload, install, or
# managed CLI job is active. The display is deliberately NOT held awake.
POWER_GUARD_STOP = threading.Event()
POWER_GUARD_WAKE = threading.Event()
POWER_GUARD_THREAD: threading.Thread | None = None


def _pid_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (ProcessLookupError, OSError):
        return False


def _cleanup_stale_b2_directories() -> None:
    # A hard power-off can bypass atexit. Remove orphaned session databases on
    # the next launch, but leave a directory owned by another live app process.
    for directory in RUNTIME_ROOT.glob("ppa-b2-*"):
        owner_file = directory / ".owner"
        try:
            pid = int(owner_file.read_text(encoding="ascii").strip()) if owner_file.exists() else -1
        except Exception:
            pid = -1
        if not _pid_is_running(pid):
            shutil.rmtree(directory, ignore_errors=True)


_cleanup_stale_b2_directories()


def _now() -> str:
    return datetime.now().astimezone().strftime("%H:%M:%S")


def _default_folder(name: str) -> str:
    return str(Path.home() / "Videos" / "PressPlayAnime Media Studio" / name)


def _keep_bundled_tool(name: str, subfolder: str) -> str:
    """Copy a bundled convenience binary into persistent per-user storage.

    In a PyInstaller one-file build, RESOURCE_ROOT lives in a temporary folder
    and must never be saved as a long-term executable path.
    """
    source = TOOLS_ROOT / name
    if not source.is_file():
        return ""
    destination = APP_DATA / "tools" / subfolder / name
    if not destination.is_file():
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    return str(destination)


def _default_settings() -> dict[str, str]:
    ffmpeg = shutil.which("ffmpeg") or ""
    ffprobe = shutil.which("ffprobe") or ""
    if os.name == "nt":
        bundled_shaka = _keep_bundled_tool("shaka.exe", "shaka")
        bundled_b2 = _keep_bundled_tool("b2.exe", "b2")
    else:
        bundled_shaka = str(TOOLS_ROOT / "shaka.exe") if (TOOLS_ROOT / "shaka.exe").is_file() else ""
        bundled_b2 = str(TOOLS_ROOT / "b2.exe") if (TOOLS_ROOT / "b2.exe").is_file() else ""
    return {
        "ffmpeg_path": ffmpeg,
        "ffprobe_path": ffprobe,
        "shaka_path": bundled_shaka,
        "b2_path": bundled_b2,
        "work_root": _default_folder("Work"),
        "output_root": _default_folder("Output"),
        "tools_install_root": str(APP_DATA / "tools"),
    }


def load_settings() -> dict[str, str]:
    defaults = _default_settings()
    if not CONFIG_FILE.exists():
        save_settings(defaults)
        return defaults
    try:
        stored = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if not isinstance(stored, dict):
            return defaults
        for key in defaults:
            value = stored.get(key)
            if isinstance(value, str):
                defaults[key] = value
        return defaults
    except Exception:
        return defaults


def save_settings(settings: dict[str, str]) -> None:
    APP_DATA.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_FILE)


def _expand_path(value: str) -> str:
    return os.path.abspath(os.path.expandvars(os.path.expanduser(value.strip().strip('"'))))


def _require_file(path_text: str, label: str) -> str:
    if not path_text or not path_text.strip():
        raise HTTPException(400, f"{label} is not configured. Open Settings and choose its executable.")
    path = _expand_path(path_text)
    if not os.path.isfile(path):
        raise HTTPException(400, f"{label} was not found at: {path}")
    return path


def _local_host(request: Request) -> None:
    host = (request.url.hostname or "").lower()
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise HTTPException(403, "This application only accepts connections from this computer.")
    origin = request.headers.get("origin")
    if origin:
        # Browser-originated requests must come from this exact local origin.
        from urllib.parse import urlparse
        origin_host = (urlparse(origin).hostname or "").lower()
        if origin_host not in {"127.0.0.1", "localhost", "::1"}:
            raise HTTPException(403, "Cross-origin requests are not allowed.")


app = FastAPI(title=APP_NAME, version=APP_VERSION, docs_url=None, redoc_url=None)


APP_INSTANCE_ID = os.environ.get("PPA_INSTANCE_ID", "")


@app.get("/health")
def health_check():
    # The launcher verifies this nonce as well as the version. A stale local
    # service responding on a reused port must never be mistaken for this run.
    return {"ok": True, "version": APP_VERSION, "instance_id": APP_INSTANCE_ID}


@app.middleware("http")
async def local_only_and_token(request: Request, call_next):
    try:
        _local_host(request)
        if request.url.path.startswith("/api/"):
            request_token = request.headers.get("x-local-app-token", "")
            # sendBeacon cannot set custom request headers. Permit its short-
            # lived per-app token in the query string only for the explicit
            # page-disconnect endpoint; every other API still requires header auth.
            if request.url.path == "/api/client/disconnect" and not request_token:
                request_token = request.query_params.get("token", "")
            if request_token != APP_TOKEN:
                return JSONResponse({"detail": "This local application request could not be verified."}, status_code=403)
    except HTTPException as exc:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    return response


if WEB_ROOT.is_dir():
    app.mount("/static", StaticFiles(directory=str(WEB_ROOT)), name="static")


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    page = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
    page = page.replace("__LOCAL_APP_TOKEN__", APP_TOKEN)
    page = page.replace("__APP_VERSION__", APP_VERSION)
    headers = {
        "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'",
        "Cache-Control": "no-store, no-cache, must-revalidate",
        "Pragma": "no-cache",
    }
    return HTMLResponse(page, headers=headers)


class SettingsPayload(BaseModel):
    ffmpeg_path: str = ""
    ffprobe_path: str = ""
    shaka_path: str = ""
    b2_path: str = ""
    work_root: str = ""
    output_root: str = ""
    tools_install_root: str = ""


class ProbePayload(BaseModel):
    input_file: str


class EncodePayload(BaseModel):
    input_file: str
    work_root: str
    output_root: str
    duration_seconds: float = 0.0
    audio_tracks: list[dict[str, Any]] = Field(default_factory=list)
    subtitle_tracks: list[dict[str, Any]] = Field(default_factory=list)
    external_audio_tracks: list[dict[str, Any]] = Field(default_factory=list)
    external_subtitle_tracks: list[dict[str, Any]] = Field(default_factory=list)


class TestPayload(BaseModel):
    dependency: str


class DependencyInstallPayload(BaseModel):
    dependency: str
    install_root: str = ""


class B2AuthorizePayload(BaseModel):
    key_id: str
    application_key: str


class B2PreviewPayload(BaseModel):
    session_id: str
    source_folder: str
    bucket: str
    destination_folder: str


class B2UploadPayload(B2PreviewPayload):
    confirm: bool = False


class PressPlayPairStartPayload(BaseModel):
    api_url: str


class PressPlayPublishPayload(BaseModel):
    episode_id: str
    bucket: str
    destination_folder: str
    source_folder: str


class PressPlayCreateEpisodePayload(BaseModel):
    series_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=180)
    season_number: int = Field(ge=1, le=999)
    episode_number: int = Field(ge=1, le=100000)


class PressPlaySubtitleUploadPayload(BaseModel):
    episode_id: str = Field(min_length=1, max_length=128)
    file_path: str = Field(min_length=1, max_length=32768)
    language: str = Field(default="eng", min_length=3, max_length=3)


class PressPlaySubtitleAttachPayload(BaseModel):
    episode_id: str = Field(default="", max_length=128)


class BrowserClientPayload(BaseModel):
    client_id: str = Field(min_length=12, max_length=128)
    page_id: str = Field(min_length=12, max_length=128)


def _run_native_picker(dialog_call: Callable[[], Any]) -> Any:
    """Serialize native dialogs across tabs and always release the lock."""
    if not NATIVE_PICKER_LOCK.acquire(blocking=False):
        raise HTTPException(409, "A file or folder selection window is already open. Finish or cancel it before opening another.")
    try:
        return dialog_call()
    finally:
        NATIVE_PICKER_LOCK.release()

def _native_dialog(kind: str, initial_path: str | None = None) -> str:
    """Open every single-item Browse action through the shared Explorer dialog."""
    if os.name != "nt":
        raise HTTPException(400, "Native file browsing is supported by the Windows build.")
    try:
        return select_path(kind, initial_path=initial_path)
    except PickerError as exc:
        raise HTTPException(500, f"The Windows Explorer picker failed: {exc}") from exc


def _native_multi_file_dialog(kind: str, initial_path: str | None = None) -> list[str]:
    """Open external audio/subtitle selection through the same Explorer dialog."""
    if os.name != "nt":
        raise HTTPException(400, "Native file browsing is supported by the Windows build.")
    try:
        return select_files(kind, initial_path=initial_path)
    except PickerError as exc:
        raise HTTPException(500, f"The Windows Explorer picker failed: {exc}") from exc


def _log_picker_event(message: str) -> None:
    try:
        with open(APP_DATA / "application-startup.log", "a", encoding="utf-8") as log:
            log.write(f"[{_now()}] {message}\n")
    except Exception:
        pass


@app.get("/api/browse")
def browse(kind: str = "folder", initial_path: str = ""):
    if kind not in {"folder", "video", "executable", "ass-subtitle"}:
        raise HTTPException(400, "Unsupported browse type.")
    if len(initial_path) > 32768 or "\x00" in initial_path:
        raise HTTPException(400, "The starting path is invalid or too long.")
    _log_picker_event(f"Explorer picker requested: {kind}; has_start_path={bool(initial_path.strip())}")
    try:
        path = _run_native_picker(lambda: _native_dialog(kind, initial_path.strip() or None))
        _log_picker_event(f"Explorer picker completed: {kind}; selected={bool(path)}")
        return {"path": path}
    except HTTPException as exc:
        _log_picker_event(f"Explorer picker failed: {kind}; HTTP {exc.status_code}: {exc.detail}")
        raise
    except Exception as exc:
        _log_picker_event(f"Explorer picker crashed: {kind}; {type(exc).__name__}: {exc}")
        raise HTTPException(500, f"The Windows {kind} selection window failed: {exc}") from exc


@app.get("/api/browse/tracks")
def browse_tracks(kind: str = "audio", initial_path: str = ""):
    if kind not in {"audio", "subtitle"}:
        raise HTTPException(400, "Unsupported external track type.")
    if len(initial_path) > 32768 or "\x00" in initial_path:
        raise HTTPException(400, "The starting path is invalid or too long.")
    _log_picker_event(f"Explorer multi-file picker requested: {kind}; has_start_path={bool(initial_path.strip())}")
    try:
        paths = _run_native_picker(lambda: _native_multi_file_dialog(kind, initial_path.strip() or None))
        _log_picker_event(f"Explorer multi-file picker completed: {kind}; selected={len(paths)}")
        return {"paths": paths}
    except HTTPException as exc:
        _log_picker_event(f"Explorer multi-file picker failed: {kind}; HTTP {exc.status_code}: {exc.detail}")
        raise
    except Exception as exc:
        _log_picker_event(f"Explorer multi-file picker crashed: {kind}; {type(exc).__name__}: {exc}")
        raise HTTPException(500, f"The Windows {kind} selection window failed: {exc}") from exc


def _normalize_pressplay_url(value: str) -> str:
    raw = (value or "").strip().rstrip("/")
    try:
        parsed = urllib.parse.urlsplit(raw)
    except Exception:
        raise HTTPException(400, "Enter your PressPlayAnime website address.")
    if parsed.scheme not in {"https", "http"} or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise HTTPException(400, "Enter a valid PressPlayAnime website URL, such as https://pressplayanime.com.")
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and host not in {"localhost", "127.0.0.1", "::1"}:
        raise HTTPException(400, "Use HTTPS for a remote PressPlayAnime server. HTTP is only allowed for localhost development.")
    if parsed.path not in {"", "/"}:
        raise HTTPException(400, "Enter the website origin only, without an extra path.")
    return f"{parsed.scheme}://{parsed.netloc}"


def _pressplay_request(api_url: str, path: str, method: str = "GET", token: str = "", body: dict[str, Any] | None = None, timeout: int = 25) -> dict[str, Any]:
    url = f"{api_url.rstrip('/')}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json", "X-PressPlay-Device": "media-studio"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(2 * 1024 * 1024)
            parsed = json.loads(raw.decode("utf-8")) if raw else {}
            return parsed if isinstance(parsed, dict) else {}
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(64 * 1024).decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw else {}
            detail = ((parsed.get("error") or {}).get("userFacingMessage")
                      or (parsed.get("error") or {}).get("message")
                      or parsed.get("message") or parsed.get("error") or "")
        except Exception:
            detail = ""
        if exc.code in {401, 403}:
            raise HTTPException(exc.code, str(detail or "PressPlayAnime rejected this connection. Check the account permissions and pairing status."))
        raise HTTPException(exc.code if 400 <= exc.code < 500 else 502, str(detail or f"PressPlayAnime returned HTTP {exc.code}."))
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", "network error")
        raise HTTPException(502, f"Could not reach PressPlayAnime: {reason}")
    except (TimeoutError, json.JSONDecodeError) as exc:
        raise HTTPException(504, f"PressPlayAnime did not return a valid response: {exc}")


def _protect_pressplay_token(token: str) -> str:
    raw = token.encode("utf-8")
    if os.name == "nt":
        try:
            import base64
            import ctypes
            from ctypes import wintypes

            class DATA_BLOB(ctypes.Structure):
                _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

            source = ctypes.create_string_buffer(raw)
            in_blob = DATA_BLOB(len(raw), ctypes.cast(source, ctypes.POINTER(ctypes.c_ubyte)))
            out_blob = DATA_BLOB()
            crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            crypt32.CryptProtectData.argtypes = [ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
            crypt32.CryptProtectData.restype = wintypes.BOOL
            kernel32.LocalFree.argtypes = [ctypes.c_void_p]
            kernel32.LocalFree.restype = ctypes.c_void_p
            if crypt32.CryptProtectData(ctypes.byref(in_blob), "PressPlayAnime Media Studio", None, None, None, 0x1, ctypes.byref(out_blob)):
                encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
                kernel32.LocalFree(out_blob.pbData)
                return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
        except Exception:
            pass
    import base64
    return "base64:" + base64.b64encode(raw).decode("ascii")


def _unprotect_pressplay_token(value: str) -> str:
    import base64
    if value.startswith("dpapi:") and os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        encrypted = base64.b64decode(value[6:])
        source = ctypes.create_string_buffer(encrypted)
        in_blob = DATA_BLOB(len(encrypted), ctypes.cast(source, ctypes.POINTER(ctypes.c_ubyte)))
        out_blob = DATA_BLOB()
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
        crypt32.CryptUnprotectData.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0x1, ctypes.byref(out_blob)):
            raise HTTPException(401, "The saved PressPlayAnime connection could not be unlocked on this Windows account. Reconnect it.")
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8")
        finally:
            kernel32.LocalFree(out_blob.pbData)
    if value.startswith("base64:"):
        return base64.b64decode(value[7:]).decode("utf-8")
    return value


def _load_pressplay_connection() -> dict[str, Any] | None:
    if not CONNECTION_FILE.is_file():
        return None
    try:
        saved = json.loads(CONNECTION_FILE.read_text(encoding="utf-8"))
        if not isinstance(saved, dict) or not saved.get("api_url") or not saved.get("token_protected"):
            return None
        saved["token"] = _unprotect_pressplay_token(str(saved.pop("token_protected")))
        return saved
    except HTTPException:
        raise
    except Exception:
        return None


def _save_pressplay_connection(api_url: str, token: str, config: dict[str, Any]) -> dict[str, Any]:
    saved = {
        "api_url": api_url,
        "token_protected": _protect_pressplay_token(token),
        "connected_at": datetime.now(timezone.utc).isoformat(),
        "token_expires_at": str(config.get("tokenExpiresAt") or ""),
        "private_bucket": str(config.get("privateBucket") or ""),
        "storage_ready": bool(config.get("storageReady")),
    }
    CONNECTION_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = CONNECTION_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(saved, indent=2), encoding="utf-8")
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    os.replace(temporary, CONNECTION_FILE)
    try:
        os.chmod(CONNECTION_FILE, 0o600)
    except OSError:
        pass
    return {k: v for k, v in saved.items() if k != "token_protected"}


def _current_pressplay_connection() -> dict[str, Any] | None:
    return _load_pressplay_connection()


def _poll_pressplay_pair(api_url: str, device_code: str, interval: int, verification_url: str, user_code: str) -> None:
    started = time.time()
    result_state: dict[str, Any] = {"status": "pending", "api_url": api_url, "verification_url": verification_url, "user_code": user_code}
    with PRESSPLAY_LOCK:
        PRESSPLAY_PAIR.clear()
        PRESSPLAY_PAIR.update(result_state)
    while time.time() - started < 600:
        try:
            result = _pressplay_request(api_url, "/api/media-studio/pair/poll", "POST", body={"deviceCode": device_code}, timeout=20)
            if result.get("status") == "approved" and isinstance(result.get("token"), str):
                token = result["token"]
                config = _pressplay_request(api_url, "/api/media-studio/config", "GET", token=token)
                saved = _save_pressplay_connection(api_url, token, config)
                with PRESSPLAY_LOCK:
                    PRESSPLAY_PAIR.clear()
                    PRESSPLAY_PAIR.update({"status": "connected", **saved})
                return
            if result.get("status") == "expired":
                with PRESSPLAY_LOCK:
                    PRESSPLAY_PAIR.update({"status": "expired", "message": "The pairing code expired. Start a new connection."})
                return
        except Exception as exc:
            # A temporary connection interruption should not invalidate a valid device code.
            with PRESSPLAY_LOCK:
                PRESSPLAY_PAIR.update({"last_error": str(getattr(exc, "detail", exc))[:300]})
        time.sleep(max(3, min(15, interval)))
    with PRESSPLAY_LOCK:
        PRESSPLAY_PAIR.update({"status": "expired", "message": "The pairing request timed out. Start a new connection."})


def _find_package_manifest(source_folder: str, extension: str) -> str:
    root = Path(_expand_path(source_folder))
    if not root.is_dir():
        raise HTTPException(400, f"Uploaded source folder was not found: {root}")
    candidates = sorted((p for p in root.rglob(f"*{extension}") if p.is_file()), key=lambda p: (len(p.relative_to(root).parts), str(p).lower()))
    if not candidates:
        return ""
    preferred = [p for p in candidates if re.search(r"master|manifest|index|main|playlist", p.name, re.I)]
    chosen = preferred[0] if preferred else candidates[0]
    return chosen.relative_to(root).as_posix()


def _launcher_control_request(path: str, method: str = "GET") -> dict[str, Any]:
    """Proxy update controls to the parent Go launcher over authenticated loopback HTTP."""
    if not LAUNCHER_CONTROL_URL or not LAUNCHER_CONTROL_TOKEN:
        return {
            "status": "unavailable",
            "detail": "Update controls are available in the packaged Windows desktop app.",
            "progress": 0,
            "current_version": APP_VERSION,
            "ready_to_install": False,
        }
    url = f"{LAUNCHER_CONTROL_URL}{path}"
    body = b"{}" if method == "POST" else None
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "X-PPA-Launcher-Token": LAUNCHER_CONTROL_TOKEN,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            payload = json.loads(response.read(128 * 1024).decode("utf-8"))
            return payload if isinstance(payload, dict) else {"status": "failed", "detail": "The launcher returned an invalid update status."}
    except urllib.error.HTTPError as exc:
        try:
            response_data = json.loads(exc.read(16 * 1024).decode("utf-8"))
            message = str(response_data.get("error") or response_data.get("detail") or exc.reason)
        except Exception:
            message = str(exc.reason)
        raise HTTPException(exc.code, f"The desktop updater could not be reached: {message}") from exc
    except (OSError, TimeoutError, ValueError) as exc:
        raise HTTPException(503, f"The desktop updater is not responding: {exc}") from exc


@app.get("/api/desktop-update")
def desktop_update_status():
    return _launcher_control_request("/update/status", "GET")


@app.post("/api/desktop-update/check")
def desktop_update_check():
    return _launcher_control_request("/update/check", "POST")


@app.get("/api/settings")
def get_settings():
    return load_settings()


@app.put("/api/settings")
def put_settings(payload: SettingsPayload):
    values = payload.model_dump()
    for key in ("work_root", "output_root", "tools_install_root"):
        if values[key]:
            values[key] = _expand_path(values[key])
    for key in ("ffmpeg_path", "ffprobe_path", "shaka_path", "b2_path"):
        if values[key]:
            values[key] = _expand_path(values[key])
    save_settings(values)
    return {"saved": True, "settings": values, "location": str(CONFIG_FILE)}


@app.get("/api/pressplay/status")
def pressplay_status():
    connection = _current_pressplay_connection()
    with PRESSPLAY_LOCK:
        pair = dict(PRESSPLAY_PAIR)
    if connection:
        return {
            "connected": True,
            "api_url": connection.get("api_url", ""),
            "connected_at": connection.get("connected_at", ""),
            "token_expires_at": connection.get("token_expires_at", ""),
            "private_bucket": connection.get("private_bucket", ""),
            "storage_ready": bool(connection.get("storage_ready")),
            "pair": pair if pair.get("status") == "pending" else None,
        }
    return {"connected": False, "pair": pair or None}


@app.post("/api/pressplay/pair/start")
def pressplay_pair_start(payload: PressPlayPairStartPayload):
    api_url = _normalize_pressplay_url(payload.api_url)
    with PRESSPLAY_LOCK:
        if PRESSPLAY_PAIR.get("status") == "pending":
            raise HTTPException(409, "A PressPlayAnime pairing request is already active. Approve it or wait for it to expire.")
    result = _pressplay_request(api_url, "/api/media-studio/pair/start", "POST", body={}, timeout=25)
    device_code = str(result.get("deviceCode") or "")
    user_code = str(result.get("userCode") or "")
    verification_url = str(result.get("verificationUrl") or "")
    interval = int(result.get("interval") or 5)
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", device_code) or not re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}", user_code) or not verification_url.startswith(api_url + "/"):
        raise HTTPException(502, "PressPlayAnime returned an invalid pairing response.")
    thread = threading.Thread(target=_poll_pressplay_pair, args=(api_url, device_code, interval, verification_url, user_code), daemon=True, name="PressPlayAnime pairing")
    with PRESSPLAY_LOCK:
        PRESSPLAY_PAIR.clear()
        PRESSPLAY_PAIR.update({"status": "pending", "api_url": api_url, "verification_url": verification_url, "user_code": user_code})
    thread.start()
    return {"status": "pending", "verification_url": verification_url, "user_code": user_code, "expires_in": int(result.get("expiresIn") or 600)}


@app.get("/api/pressplay/pair/status")
def pressplay_pair_status():
    with PRESSPLAY_LOCK:
        pair = dict(PRESSPLAY_PAIR)
    if pair.get("status") == "pending":
        return {k: v for k, v in pair.items() if k not in {"device_code", "token"}}
    connection = _current_pressplay_connection()
    if connection:
        return {"status": "connected", "api_url": connection.get("api_url", ""), "private_bucket": connection.get("private_bucket", ""), "storage_ready": bool(connection.get("storage_ready")), "token_expires_at": connection.get("token_expires_at", "")}
    if not pair:
        return {"status": "idle"}
    return {k: v for k, v in pair.items() if k not in {"device_code", "token"}}


@app.post("/api/pressplay/disconnect")
def pressplay_disconnect():
    connection = _current_pressplay_connection()
    if connection:
        try:
            _pressplay_request(str(connection["api_url"]), "/api/media-studio/session/revoke", "POST", token=str(connection["token"]), body={})
        except Exception:
            pass
    try:
        CONNECTION_FILE.unlink(missing_ok=True)
    except OSError as exc:
        raise HTTPException(500, f"Could not remove the saved connection: {exc}")
    with PRESSPLAY_LOCK:
        PRESSPLAY_PAIR.clear()
    return {"disconnected": True}


@app.get("/api/pressplay/catalog")
def pressplay_catalog():
    connection = _current_pressplay_connection()
    if not connection:
        raise HTTPException(401, "Connect Media Studio to your PressPlayAnime website first.")
    result = _pressplay_request(str(connection["api_url"]), "/api/media-studio/catalog", "GET", token=str(connection["token"]))
    return result


@app.post("/api/pressplay/episodes/create")
def pressplay_create_episode(payload: PressPlayCreateEpisodePayload):
    connection = _current_pressplay_connection()
    if not connection:
        raise HTTPException(401, "Connect Media Studio to your PressPlayAnime website first.")
    title = payload.title.strip()
    if not title:
        raise HTTPException(400, "Enter an episode title.")
    result = _pressplay_request(
        str(connection["api_url"]),
        "/api/media-studio/episodes/create",
        "POST",
        token=str(connection["token"]),
        body={
            "seriesId": payload.series_id.strip(),
            "title": title,
            "seasonNumber": payload.season_number,
            "episodeNumber": payload.episode_number,
        },
        timeout=45,
    )
    episode = result.get("episode") if isinstance(result, dict) else None
    if not isinstance(episode, dict) or not episode.get("id"):
        raise HTTPException(502, "PressPlayAnime created the episode but returned an invalid catalog record. Refresh the catalog before continuing.")
    return {"created": True, "episode": episode}


def _save_pending_pressplay_subtitle(record: dict[str, Any] | None) -> None:
    if record is None:
        PENDING_SUBTITLE_FILE.unlink(missing_ok=True)
        return
    temporary = PENDING_SUBTITLE_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2), encoding="utf-8")
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    os.replace(temporary, PENDING_SUBTITLE_FILE)
    try:
        os.chmod(PENDING_SUBTITLE_FILE, 0o600)
    except OSError:
        pass


def _load_pending_pressplay_subtitle() -> dict[str, Any] | None:
    try:
        value = json.loads(PENDING_SUBTITLE_FILE.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _attach_pending_pressplay_subtitle(connection: dict[str, Any], pending: dict[str, Any]) -> dict[str, Any]:
    result = _pressplay_request(
        str(connection["api_url"]),
        "/api/media-studio/episodes/subtitle/attach",
        "POST",
        token=str(connection["token"]),
        body={
            "episodeId": str(pending["episode_id"]),
            "key": str(pending["key"]),
            # Save the same canonical private B2 HTTPS URL the website's
            # Timed ASS / SSA admin UploadField stores in episodes.subtitleUrl.
            **({"fileUrl": str(pending.get("file_url"))} if pending.get("file_url") else {}),
            "language": str(pending.get("language") or "eng"),
        },
        timeout=45,
    )
    if not result.get("attached"):
        raise HTTPException(502, "The subtitle file uploaded, but PressPlayAnime did not confirm the episode attachment. Retry the attachment.")
    _save_pending_pressplay_subtitle(None)
    return result


@app.post("/api/pressplay/subtitles/upload")
def pressplay_upload_subtitle(payload: PressPlaySubtitleUploadPayload):
    connection = _current_pressplay_connection()
    if not connection:
        raise HTTPException(401, "Connect Media Studio to your PressPlayAnime website first.")
    file_path = Path(_expand_path(payload.file_path)).expanduser()
    if not file_path.is_file():
        raise HTTPException(400, f"The selected subtitle file could not be found: {file_path}")
    extension = file_path.suffix.lower()
    if extension not in {".ass", ".ssa"}:
        raise HTTPException(400, "Select an original .ass or .ssa subtitle file. SRT and WebVTT are not accepted for this episode subtitle attachment.")
    try:
        file_size = file_path.stat().st_size
    except OSError as exc:
        raise HTTPException(400, f"Could not read the selected subtitle file: {exc}") from exc
    if file_size <= 0:
        raise HTTPException(400, "The selected subtitle file is empty.")
    if file_size > 25 * 1024 * 1024:
        raise HTTPException(413, "ASS/SSA subtitle files must be 25 MB or smaller.")
    language = payload.language.strip().lower()
    if not re.fullmatch(r"[a-z]{3}", language):
        raise HTTPException(400, "Choose a supported three-letter subtitle language code, such as eng or jpn.")
    # Match the website's existing UploadField MIME mapping for ASS/SSA.
    # The exact same content type is used when requesting and performing the signed PUT.
    content_type = "text/plain"
    existing_pending = _load_pending_pressplay_subtitle()
    if existing_pending and str(existing_pending.get("episode_id") or "") != payload.episode_id:
        raise HTTPException(
            409,
            "A previous ASS/SSA upload is waiting to be attached to another episode. Select that episode and retry its attachment before uploading a different subtitle.",
        )
    try:
        original_bytes = file_path.read_bytes()
    except OSError as exc:
        raise HTTPException(400, f"Could not read the selected subtitle file: {exc}") from exc
    if len(original_bytes) != file_size:
        raise HTTPException(409, "The subtitle file changed while it was being read. Select it again and retry.")

    signed = _pressplay_request(
        str(connection["api_url"]),
        "/api/media-studio/episodes/subtitle/presign",
        "POST",
        token=str(connection["token"]),
        body={"episodeId": payload.episode_id, "filename": file_path.name, "contentType": content_type, "sizeBytes": len(original_bytes)},
        timeout=30,
    )
    upload_url = str(signed.get("uploadUrl") or "")
    key = str(signed.get("key") or "")
    file_url = str(signed.get("fileUrl") or "").strip()
    parsed_upload = urllib.parse.urlsplit(upload_url)
    parsed_file_url = urllib.parse.urlsplit(file_url)
    if (not key or not upload_url or parsed_upload.scheme != "https"
            or not file_url or parsed_file_url.scheme != "https" or not parsed_file_url.netloc):
        raise HTTPException(502, "PressPlayAnime returned an invalid secure subtitle upload destination or episode field URL.")
    put_request = urllib.request.Request(
        upload_url,
        data=original_bytes,
        headers={"Content-Type": content_type, "Content-Length": str(len(original_bytes))},
        method="PUT",
    )
    try:
        with urllib.request.urlopen(put_request, timeout=90) as response:
            if response.status not in {200, 201, 204}:
                raise HTTPException(502, f"Backblaze returned HTTP {response.status} while uploading the subtitle.")
    except urllib.error.HTTPError as exc:
        detail = exc.read(2048).decode("utf-8", errors="replace")
        raise HTTPException(502, f"Private subtitle upload failed (HTTP {exc.code}). {detail[:400]}") from exc
    except urllib.error.URLError as exc:
        raise HTTPException(502, f"Could not reach the private subtitle upload destination: {getattr(exc, 'reason', exc)}") from exc

    pending = {
        "episode_id": payload.episode_id,
        "key": key,
        "file_url": file_url,
        "language": language,
        "filename": file_path.name,
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_pending_pressplay_subtitle(pending)
    try:
        attached = _attach_pending_pressplay_subtitle(connection, pending)
        return {
            "uploaded": True, "attached": True, "episode_id": payload.episode_id,
            "key": key, "subtitle_url": attached.get("subtitleUrl") or file_url,
            "subtitle_language": attached.get("subtitleLanguage") or language,
            "filename": file_path.name,
        }
    except HTTPException as exc:
        # Do not throw away the completed upload. Keep a retry record so the user
        # can attach it after a brief API/permission/storage verification problem.
        return {
            "uploaded": True, "attached": False, "episode_id": payload.episode_id,
            "key": key, "subtitle_language": language, "filename": file_path.name,
            "message": str(exc.detail),
        }


@app.get("/api/pressplay/subtitles/pending")
def pressplay_pending_subtitle():
    pending = _load_pending_pressplay_subtitle()
    if not pending:
        return {"pending": False}
    return {
        "pending": True,
        "episode_id": str(pending.get("episode_id") or ""),
        "key": str(pending.get("key") or ""),
        "language": str(pending.get("language") or "eng"),
        "filename": str(pending.get("filename") or ""),
    }


@app.post("/api/pressplay/subtitles/attach")
def pressplay_attach_subtitle(payload: PressPlaySubtitleAttachPayload):
    connection = _current_pressplay_connection()
    if not connection:
        raise HTTPException(401, "Connect Media Studio to your PressPlayAnime website first.")
    pending = _load_pending_pressplay_subtitle()
    if not pending:
        raise HTTPException(404, "There is no uploaded ASS/SSA subtitle waiting to be attached. Upload the subtitle first.")
    requested_episode_id = payload.episode_id.strip()
    if requested_episode_id and requested_episode_id != str(pending.get("episode_id") or ""):
        raise HTTPException(409, "The pending subtitle belongs to a different episode. Select that episode or upload the subtitle again.")
    try:
        result = _attach_pending_pressplay_subtitle(connection, pending)
    except HTTPException as exc:
        raise HTTPException(exc.status_code, f"The subtitle is uploaded but not attached yet: {exc.detail}") from exc
    return {
        "attached": True,
        "episode_id": result.get("episodeId") or pending.get("episode_id"),
        "subtitle_url": result.get("subtitleUrl") or pending.get("file_url") or pending.get("key"),
        "subtitle_language": result.get("subtitleLanguage") or pending.get("language") or "eng",
    }


@app.post("/api/pressplay/publish")
def pressplay_publish(payload: PressPlayPublishPayload):
    connection = _current_pressplay_connection()
    if not connection:
        raise HTTPException(401, "Connect Media Studio to your PressPlayAnime website first.")
    destination = payload.destination_folder.replace("\\", "/").strip("/")
    if not destination.startswith("episodes/") or any(part in {"", ".", ".."} for part in destination.split("/")):
        raise HTTPException(400, "The episode destination folder is invalid.")
    expected_bucket = str(connection.get("private_bucket") or "")
    if not expected_bucket or payload.bucket != expected_bucket:
        raise HTTPException(403, f"Select the website's configured private video bucket ({expected_bucket or 'not configured'}).")
    source = _expand_path(payload.source_folder)
    hls_relative = _find_package_manifest(source, ".m3u8")
    dash_relative = _find_package_manifest(source, ".mpd")
    video_relative = ""
    if not hls_relative and not dash_relative:
        root = Path(source)
        videos = sorted((p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in {".mp4", ".m4v", ".webm", ".mov", ".mkv"}), key=lambda p: (len(p.relative_to(root).parts), str(p).lower()))
        video_relative = videos[0].relative_to(root).as_posix() if videos else ""
    if not hls_relative and not dash_relative and not video_relative:
        raise HTTPException(400, "No HLS (.m3u8), DASH (.mpd), or supported fallback video was found in the upload folder.")
    key_for = lambda relative: f"{destination}/{relative}" if relative else ""
    body = {
        "episodeId": payload.episode_id,
        "bucket": payload.bucket,
        "destinationFolder": destination,
        "hlsKey": key_for(hls_relative),
        "dashKey": key_for(dash_relative),
        "videoKey": key_for(video_relative),
    }
    result = _pressplay_request(str(connection["api_url"]), "/api/media-studio/episodes/register", "POST", token=str(connection["token"]), body=body, timeout=60)
    return {"registered": True, "result": result}


def _run_short_command(exe: str, args: list[str], timeout: int = 20) -> tuple[int, str]:
    try:
        completed = _run_managed_command(
            [exe, *args], capture_output=True, text=True, errors="replace", timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        output = (completed.stdout or "") + (completed.stderr or "")
        return completed.returncode, output.strip()
    except subprocess.TimeoutExpired:
        return 124, "The executable did not respond before the test timed out."
    except Exception as exc:
        return 1, str(exc)


@app.post("/api/settings/test")
def test_dependency(payload: TestPayload):
    mapping = {
        "ffmpeg": ("ffmpeg_path", ["-version"]),
        "ffprobe": ("ffprobe_path", ["-version"]),
        "shaka": ("shaka_path", ["--version"]),
        "b2": ("b2_path", ["--version"]),
    }
    if payload.dependency not in mapping:
        raise HTTPException(400, "Unknown dependency.")
    key, args = mapping[payload.dependency]
    settings = load_settings()
    exe = _require_file(settings.get(key, ""), payload.dependency.upper())
    code, output = _run_short_command(exe, args)
    if code != 0 and payload.dependency in {"shaka", "b2"}:
        code, output = _run_short_command(exe, ["--help"])
    ok = code == 0
    return {"ok": ok, "exit_code": code, "output": output[-5000:], "path": exe}



# Dependency packages are downloaded only from their upstream project/release hosts.
# FFmpeg Windows builds are provided by Gyan, which FFmpeg.org lists as a Windows build source.
DEPENDENCY_CATALOG = {
    "ffmpeg": {
        "label": "FFmpeg + FFprobe",
        "kind": "zip",
        "url": "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
        "sha256_url": "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip.sha256",
        "install_folder": "ffmpeg",
        "required_files": ["bin/ffmpeg.exe", "bin/ffprobe.exe"],
    },
    "shaka": {
        "label": "Shaka Packager",
        "kind": "github",
        "repo": "shaka-project/shaka-packager",
        "asset_names": ["packager-win-x64.exe"],
        "install_folder": "shaka",
        "output_name": "shaka.exe",
    },
    "b2": {
        "label": "Backblaze B2 CLI",
        "kind": "github",
        "repo": "Backblaze/B2_Command_Line_Tool",
        "asset_names": ["b2-windows.exe"],
        "install_folder": "b2",
        "output_name": "b2.exe",
    },
}


def _set_job_progress(job_id: str, progress: int, stage: str | None = None) -> None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job:
            job["progress"] = max(0, min(99, int(progress)))
            if stage:
                job["stage"] = stage
            job["updated_at"] = time.time()


def _http_json(url: str) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={
        "User-Agent": "PressPlayAnime-Media-Studio/0.1",
        "Accept": "application/vnd.github+json, application/json",
    })
    with urllib.request.urlopen(req, timeout=45) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError("The release service returned an unexpected response.")
    return data


def _download_to(url: str, destination: Path, job_id: str, stage: str,
                 progress_start: int, progress_end: int, max_bytes: int = 800 * 1024 * 1024) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "PressPlayAnime-Media-Studio/0.1"})
    digest = hashlib.sha256()
    destination.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with urllib.request.urlopen(req, timeout=90) as response, destination.open("wb") as out:
        length_text = response.headers.get("Content-Length")
        expected = int(length_text) if length_text and length_text.isdigit() else 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise RuntimeError(f"Download exceeded the safety limit of {max_bytes // (1024 * 1024)} MB.")
            out.write(chunk)
            digest.update(chunk)
            if expected:
                fraction = min(1.0, total / expected)
                pct = progress_start + int((progress_end - progress_start) * fraction)
                _set_job_progress(job_id, pct, f"{stage}: {total / (1024 * 1024):.1f} / {expected / (1024 * 1024):.1f} MB")
            else:
                _set_job_progress(job_id, progress_start, f"{stage}: {total / (1024 * 1024):.1f} MB downloaded")
    if total == 0:
        raise RuntimeError("The download was empty.")
    return digest.hexdigest()


def _fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "PressPlayAnime-Media-Studio/0.1"})
    with urllib.request.urlopen(req, timeout=45) as response:
        return response.read(128 * 1024).decode("utf-8", errors="replace")


def _sha_from_text(text_value: str, expected_name: str | None = None) -> str | None:
    lines = text_value.splitlines()
    for line in lines:
        match = re.search(r"(?i)\b([a-f0-9]{64})\b", line)
        if not match:
            continue
        if expected_name and expected_name.lower() not in line.lower() and len(lines) > 1:
            continue
        return match.group(1).lower()
    return None


def _github_release_asset(repo: str, names: list[str]) -> tuple[str, str, str | None, dict[str, Any]]:
    release = _http_json(f"https://api.github.com/repos/{repo}/releases/latest")
    assets = release.get("assets") or []
    by_name = {str(a.get("name", "")): a for a in assets if isinstance(a, dict)}
    asset = next((by_name[n] for n in names if n in by_name), None)
    if not asset:
        raise RuntimeError(f"The latest {repo} release does not contain the expected Windows asset ({', '.join(names)}).")
    url = str(asset.get("browser_download_url", ""))
    if not url.startswith("https://github.com/"):
        raise RuntimeError("The release asset did not provide an expected HTTPS GitHub download URL.")
    digest = asset.get("digest")
    expected_sha = None
    if isinstance(digest, str) and digest.lower().startswith("sha256:"):
        expected_sha = digest.split(":", 1)[1].lower()
    # Older releases may not expose GitHub's digest metadata. Check companion
    # hash assets when available; the transport remains HTTPS to github.com.
    if not expected_sha:
        target_name = str(asset.get("name", ""))
        hash_asset = next((a for a in assets if str(a.get("name", "")).lower() in {
            (target_name + ".sha256").lower(), (target_name + "_hashes.txt").lower(),
            (target_name + ".sha256.txt").lower()
        }), None)
        if hash_asset and str(hash_asset.get("browser_download_url", "")).startswith("https://github.com/"):
            try:
                hash_text = _fetch_text(str(hash_asset["browser_download_url"]))
                expected_sha = _sha_from_text(hash_text, target_name)
            except Exception:
                expected_sha = None
    return url, str(asset.get("name", "")), expected_sha, release


def _verify_sha(actual: str, expected: str | None, label: str) -> str:
    if expected:
        if not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
            raise RuntimeError(f"The published SHA-256 for {label} was malformed.")
        if not secrets.compare_digest(actual.lower(), expected.lower()):
            raise RuntimeError(f"SHA-256 verification failed for {label}. The downloaded file was rejected.")
        return f"SHA-256 verified: {actual}"
    return f"Downloaded from the project's official HTTPS release source. No SHA-256 digest was published in the release metadata for this asset. SHA-256: {actual}"


def _install_dependency_worker(job_id: str, dependency: str, install_root: str) -> None:
    definition = DEPENDENCY_CATALOG[dependency]
    root = Path(_expand_path(install_root))
    root.mkdir(parents=True, exist_ok=True)
    final_dir = root / definition["install_folder"]
    stage_dir = root / ("." + definition["install_folder"] + "-stage-" + uuid.uuid4().hex[:8])
    backup_dir = root / ("." + definition["install_folder"] + "-backup-" + uuid.uuid4().hex[:8])
    tmp_dir = Path(tempfile.mkdtemp(prefix="ppa-dep-", dir=str(RUNTIME_ROOT)))
    try:
        stage_dir.mkdir(parents=True, exist_ok=True)
        _set_job_progress(job_id, 2, "Checking the latest official release")
        _log_job(job_id, f"Install destination: {final_dir}")

        if definition["kind"] == "zip":
            archive = tmp_dir / "ffmpeg-release-essentials.zip"
            actual_sha = _download_to(definition["url"], archive, job_id, "Downloading FFmpeg Essentials", 5, 68)
            _set_job_progress(job_id, 70, "Verifying FFmpeg archive")
            expected_sha = None
            try:
                expected_sha = _sha_from_text(_fetch_text(definition["sha256_url"]), archive.name)
            except Exception as exc:
                raise RuntimeError(f"Could not retrieve the FFmpeg publisher's SHA-256 checksum: {exc}")
            if not expected_sha:
                raise RuntimeError("FFmpeg publisher's checksum file did not contain a SHA-256 hash. The archive was not installed.")
            _log_job(job_id, _verify_sha(actual_sha, expected_sha, "FFmpeg archive"))
            _set_job_progress(job_id, 73, "Extracting FFmpeg and FFprobe")
            with zipfile.ZipFile(archive, "r") as zf:
                members = [m for m in zf.infolist() if not m.is_dir()]
                extracted = 0
                for info in members:
                    parts = Path(info.filename.replace("\\", "/")).parts
                    lowered = [x.lower() for x in parts]
                    if "bin" not in lowered:
                        continue
                    idx = lowered.index("bin")
                    rel = parts[idx + 1:]
                    if not rel or any(x in {"..", ""} or ":" in x for x in rel):
                        continue
                    # Copy only the package's bin payload; preserve companion DLLs.
                    target = stage_dir.joinpath("bin", *rel)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                    extracted += 1
                if not (stage_dir / "bin" / "ffmpeg.exe").is_file() or not (stage_dir / "bin" / "ffprobe.exe").is_file():
                    raise RuntimeError("The FFmpeg archive did not contain both ffmpeg.exe and ffprobe.exe in its bin directory.")
                if extracted == 0:
                    raise RuntimeError("No FFmpeg bin files could be extracted from the archive.")
            _set_job_progress(job_id, 85, "Testing FFmpeg and FFprobe")
            for exe_name in ("ffmpeg.exe", "ffprobe.exe"):
                code, output = _run_short_command(str(stage_dir / "bin" / exe_name), ["-version"])
                if code != 0:
                    raise RuntimeError(f"The downloaded {exe_name} failed its version test: {output[-1200:]}")
                _log_job(job_id, output.splitlines()[0] if output else f"{exe_name} verified")
            resulting_paths = {
                "ffmpeg_path": str(final_dir / "bin" / "ffmpeg.exe"),
                "ffprobe_path": str(final_dir / "bin" / "ffprobe.exe"),
            }
        else:
            url, asset_name, expected_sha, release = _github_release_asset(definition["repo"], definition["asset_names"])
            _log_job(job_id, f"Upstream release: {release.get('tag_name', 'latest')}")
            download_path = tmp_dir / asset_name
            actual_sha = _download_to(url, download_path, job_id, f"Downloading {definition['label']}", 8, 72, max_bytes=300 * 1024 * 1024)
            _log_job(job_id, _verify_sha(actual_sha, expected_sha, asset_name))
            output_name = definition["output_name"]
            target = stage_dir / output_name
            shutil.copy2(download_path, target)
            _set_job_progress(job_id, 84, f"Testing {definition['label']}")
            test_args = ["--version"]
            code, output = _run_short_command(str(target), test_args, timeout=45)
            if code != 0:
                code, output = _run_short_command(str(target), ["--help"], timeout=45)
            if code != 0:
                raise RuntimeError(f"The downloaded executable failed its command-line test: {output[-1500:]}")
            if output:
                _log_job(job_id, output.splitlines()[0][:400])
            setting_key = "shaka_path" if dependency == "shaka" else "b2_path"
            resulting_paths = {setting_key: str(final_dir / output_name)}

        # Atomic replacement keeps the previous working tool intact until the
        # new download has passed checksum/executable validation.
        if final_dir.exists():
            os.replace(final_dir, backup_dir)
        try:
            os.replace(stage_dir, final_dir)
        except Exception:
            if backup_dir.exists() and not final_dir.exists():
                os.replace(backup_dir, final_dir)
            raise
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)

        settings = load_settings()
        settings["tools_install_root"] = str(root)
        settings.update(resulting_paths)
        save_settings(settings)
        _set_job_progress(job_id, 98, "Saving dependency paths in Settings")
        for key, value in resulting_paths.items():
            _log_job(job_id, f"Saved {key}: {value}")
        _finish_job(job_id, "succeeded", 0, f"{definition['label']} installed and configured successfully.")
    except Exception as exc:
        _finish_job(job_id, "failed", 1, f"Installation failed: {exc}")
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
        shutil.rmtree(tmp_dir, ignore_errors=True)


@app.get("/api/dependencies")
def get_dependencies():
    settings = load_settings()
    definitions = {
        "ffmpeg": ("FFmpeg", "ffmpeg_path", ["-version"]),
        "ffprobe": ("FFprobe", "ffprobe_path", ["-version"]),
        "shaka": ("Shaka Packager", "shaka_path", ["--version"]),
        "b2": ("Backblaze B2 CLI", "b2_path", ["--version"]),
    }
    result = []
    for key, (label, setting, args) in definitions.items():
        path = settings.get(setting, "")
        exists = bool(path and os.path.isfile(_expand_path(path)))
        version = ""
        test_ok = False
        if exists:
            code, output = _run_short_command(_expand_path(path), args)
            if code != 0 and key in {"shaka", "b2"}:
                code, output = _run_short_command(_expand_path(path), ["--help"])
            test_ok = code == 0
            version = (output.splitlines()[0] if output else "")[:180]
        install_supported = key in DEPENDENCY_CATALOG or key == "ffprobe"
        install_key = "ffmpeg" if key == "ffprobe" else key
        result.append({
            "id": key, "label": label, "path": path, "exists": exists,
            "test_ok": test_ok, "version": version,
            "install_supported": install_supported, "install_id": install_key,
        })
    return {"install_root": settings.get("tools_install_root", str(APP_DATA / "tools")), "dependencies": result}


@app.post("/api/dependencies/install")
def install_dependency(payload: DependencyInstallPayload):
    if os.name != "nt":
        raise HTTPException(400, "Automatic Windows dependency installation is available when this application is running on Windows.")
    dependency = payload.dependency.lower().strip()
    if dependency not in DEPENDENCY_CATALOG:
        raise HTTPException(400, "Unknown or unsupported dependency.")
    settings = load_settings()
    install_root = payload.install_root.strip() or settings.get("tools_install_root", str(APP_DATA / "tools"))
    install_root = _expand_path(install_root)
    Path(install_root).mkdir(parents=True, exist_ok=True)
    settings["tools_install_root"] = install_root
    save_settings(settings)
    job_id = _new_job("dependency", f"Install {DEPENDENCY_CATALOG[dependency]['label']}")
    _start_thread(job_id, lambda: _install_dependency_worker(job_id, dependency, install_root))
    return {"job_id": job_id}

def _normalize_language(value: str | None) -> str:
    raw = (value or "").strip().lower()
    # Shaka Packager's language table rejects the ISO "und" code in its
    # stream descriptor. Keep unknown values empty so the UI can require a
    # real language selection before starting the expensive encode.
    if not raw or raw in {"und", "unknown", "n/a"}:
        return ""
    mapping = {
        "ja": "jpn", "jp": "jpn", "jpn": "jpn",
        "en": "eng", "eng": "eng",
        "es": "spa", "spa": "spa",
        "fr": "fra", "fre": "fra", "fra": "fra",
        "de": "deu", "ger": "deu", "deu": "deu",
        "it": "ita", "ita": "ita", "pt": "por", "por": "por",
        "zh": "zho", "chi": "zho", "zho": "zho",
        "ko": "kor", "kor": "kor", "ru": "rus", "rus": "rus",
    }
    return mapping.get(raw, raw if len(raw) == 3 else "")


def _language_name(code: str) -> str:
    return {
        "jpn": "Japanese", "eng": "English", "spa": "Spanish", "fra": "French",
        "deu": "German", "ita": "Italian", "por": "Portuguese", "zho": "Chinese",
        "kor": "Korean", "rus": "Russian",
    }.get(code, "Audio")


def _duration_text(seconds: Any) -> str:
    try:
        seconds = float(seconds)
        if seconds < 0:
            return "—"
        h, rem = divmod(int(seconds), 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
    except (TypeError, ValueError):
        return "—"


def _stream_title(stream: dict[str, Any]) -> str:
    tags = stream.get("tags") or {}
    return str(tags.get("title") or "").strip()


# Most MP4 text subtitles are stored as timed-text (`mov_text` / `tx3g`).
# FFprobe normally reports these as codec_type=subtitle, but some muxers and
# older media files expose a subtitle text sample entry as a data stream.
# Recognize only well-known subtitle codec names/tags (or an explicit subtitle
# handler name) so unrelated data/timecode streams are not mislabelled.
_TEXT_SUBTITLE_CODECS = {
    # FFprobe names SubRip/SRT streams `subrip`; `srt` is included for
    # compatibility with builds that expose the demuxer name instead.
    "subrip", "srt", "mov_text", "text", "webvtt", "ass", "ssa",
    "ttml", "smpte_tt", "hdmv_text_subtitle", "eia_608", "eia_708",
    "arib_caption", "dvb_teletext",
}
_BITMAP_SUBTITLE_CODECS = {
    "hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub",
}
_SUBTITLE_CODEC_TAGS = {
    "tx3g", "text", "wvtt", "stpp", "sbtl", "c608", "c708",
    "clcp", "mett", "metx", "ttml",
}


def _subtitle_format_name(codec: str, codec_tag: str) -> str:
    """Human-friendly source subtitle family shown in the encoder UI."""
    codec = (codec or "").strip().lower()
    codec_tag = (codec_tag or "").strip().lower()
    if codec in {"subrip", "srt"}:
        return "SRT / SubRip"
    if codec in {"ass", "ssa"}:
        return "ASS / SSA"
    if codec == "mov_text" or codec_tag == "tx3g":
        # MP4 commonly stores imported SRT/ASS captions as MPEG-4 timed text;
        # the original source format is no longer recoverable from this tag.
        return "MP4 Timed Text"
    if codec == "webvtt" or codec_tag == "wvtt":
        return "WebVTT"
    if codec in _BITMAP_SUBTITLE_CODECS:
        return "Bitmap subtitles"
    if codec in _TEXT_SUBTITLE_CODECS or codec_tag in _SUBTITLE_CODEC_TAGS:
        return codec.upper() if codec else f"Timed text ({codec_tag})"
    return codec or "Unknown subtitle format"

def _stream_codec_tag(stream: dict[str, Any]) -> str:
    value = stream.get("codec_tag_string") or ""
    return str(value).strip().lower()


def _subtitle_detection(stream: dict[str, Any]) -> tuple[bool, str]:
    codec_type = str(stream.get("codec_type") or "").strip().lower()
    codec = str(stream.get("codec_name") or "").strip().lower()
    codec_tag = _stream_codec_tag(stream)
    tags = stream.get("tags") or {}
    handler = str(tags.get("handler_name") or stream.get("handler_name") or "").strip().lower()

    if codec_type == "subtitle":
        return True, "FFprobe subtitle stream"
    if codec in _TEXT_SUBTITLE_CODECS or codec in _BITMAP_SUBTITLE_CODECS:
        return True, f"recognized subtitle codec ({codec})"
    if codec_tag in _SUBTITLE_CODEC_TAGS:
        return True, f"recognized timed-text codec tag ({codec_tag})"
    if codec_type in {"data", "unknown", ""} and any(word in handler for word in ("subtitle", "caption", "closed caption")):
        return True, f"subtitle handler ({handler})"
    return False, ""


def _float_or_zero(value: Any) -> float:
    try:
        result = float(value)
        return result if result > 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


@app.post("/api/probe")
def probe_source(payload: ProbePayload):
    source = _expand_path(payload.input_file)
    if not os.path.isfile(source):
        raise HTTPException(400, f"Source video file not found: {source}")
    if "," in source:
        raise HTTPException(400, "The existing Shaka descriptor format cannot accept commas in the source path. Rename the file or folder to remove commas.")
    settings = load_settings()
    ffprobe = _require_file(settings.get("ffprobe_path", ""), "FFprobe")
    code, raw = _run_short_command(ffprobe, [
        "-v", "error", "-show_streams", "-show_format", "-of", "json", source
    ], timeout=90)
    if code != 0:
        raise HTTPException(400, f"FFprobe could not inspect this file.\n{raw[-3000:]}")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(500, "FFprobe returned data that could not be read as JSON.")

    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")), None)
    if not video:
        raise HTTPException(400, "No video stream was found in this source file.")

    audio_streams = [s for s in streams if str(s.get("codec_type") or "").lower() == "audio"]
    subtitle_streams: list[tuple[dict[str, Any], str]] = []
    unclassified_data_streams: list[dict[str, Any]] = []
    for stream in streams:
        detected, method = _subtitle_detection(stream)
        if detected:
            # Do not duplicate a subtitle stream if FFprobe's codec metadata
            # happens to match more than one recognition rule.
            subtitle_streams.append((stream, method))
        elif str(stream.get("codec_type") or "").lower() in {"data", "unknown", ""}:
            tags = stream.get("tags") or {}
            unclassified_data_streams.append({
                "stream_index": stream.get("index"),
                "codec_type": stream.get("codec_type") or "unknown",
                "codec": stream.get("codec_name") or "unknown",
                "codec_tag": _stream_codec_tag(stream),
                "handler": str(tags.get("handler_name") or stream.get("handler_name") or ""),
            })
    english_count = sum(1 for s in audio_streams if _normalize_language((s.get("tags") or {}).get("language")) == "eng")

    audio: list[dict[str, Any]] = []
    for i, stream in enumerate(audio_streams):
        lang = _normalize_language((stream.get("tags") or {}).get("language"))
        title = _stream_title(stream)
        display = title
        if not display or re.match(r"(?i)^(AC-?3|AAC|E-AC-3|DTS|FLAC|Opus).*(\d+\.\d+)?$", display):
            display = _language_name(lang)
            if display == "Audio":
                display = f"Audio Track {i + 1}"
        if re.search(r"(?i)score|instrumental|music only", title):
            display = "Isolated Score"
        elif lang == "eng" and english_count > 1 and i == 2:
            display = "Isolated Score"
        elif lang == "eng" and english_count > 1 and display == "English":
            display = f"English Track {i + 1}"
        audio.append({
            "index": i,
            "stream_index": stream.get("index"),
            "codec": stream.get("codec_name", "unknown"),
            "channels": stream.get("channels"),
            "language": lang,
            "name": display,
            "default": bool((stream.get("disposition") or {}).get("default", 0)),
        })

    subtitles: list[dict[str, Any]] = []
    encoder_subtitle_index = 0
    for i, (stream, detection_method) in enumerate(subtitle_streams):
        codec = str(stream.get("codec_name") or _stream_codec_tag(stream) or "unknown")
        codec_type = str(stream.get("codec_type") or "unknown").lower()
        is_encoder_stream = codec_type == "subtitle"
        encoder_index = encoder_subtitle_index if is_encoder_stream else None
        if is_encoder_stream:
            encoder_subtitle_index += 1
        codec_tag = _stream_codec_tag(stream)
        format_name = _subtitle_format_name(codec, codec_tag)
        bitmap = codec in _BITMAP_SUBTITLE_CODECS
        # These are genuine FFmpeg subtitle streams and can be converted to
        # WebVTT by the encoder. ASS/SSA styling may be simplified during that
        # conversion, but dialogue and text events are retained.
        supported = is_encoder_stream and not bitmap
        default_name = "English Song Lyrics (English Audio)" if i == 0 else (
            "Full English Dialogue Translation (Japanese Audio)" if i == 1 else f"Subtitle Track {i + 1}"
        )
        language = _normalize_language((stream.get("tags") or {}).get("language")) if (stream.get("tags") or {}).get("language") else "eng"
        warning = ""
        if bitmap:
            warning = "Bitmap subtitles require OCR and will be skipped by the existing encoder."
        elif codec in {"ass", "ssa"}:
            warning = "ASS/SSA dialogue will be converted to WebVTT. Advanced styling, positioning, and some karaoke effects may be simplified."
        elif not supported:
            warning = "You can edit this track’s display name and language, but FFprobe exposes it as a data stream rather than a decodable subtitle stream. The encoder cannot convert it to WebVTT yet; remux the source so FFmpeg exposes it as a subtitle stream before encoding."
        subtitles.append({
            "index": i,
            "encoder_index": encoder_index,
            "stream_index": stream.get("index"),
            "codec": codec,
            "codec_type": codec_type,
            "codec_tag": codec_tag,
            "format_name": format_name,
            "detection_method": detection_method,
            "language": language,
            "name": _stream_title(stream) or default_name,
            "supported": supported,
            "warning": warning,
        })

    width = video.get("width") or video.get("coded_width")
    height = video.get("height") or video.get("coded_height")
    try:
        source_height = int(height)
    except (TypeError, ValueError):
        source_height = 0
    rungs = [x for x in (360, 480, 720, 1080) if source_height >= x]
    if not rungs:
        rung_text = "No standard rung: source is below 360 pixels high"
    else:
        rung_text = " + ".join(f"{x}p" for x in rungs)

    return {
        "source": source,
        "file_name": Path(source).name,
        "video": {
            "width": width, "height": height, "codec": video.get("codec_name", "unknown"),
            "fps": video.get("avg_frame_rate") or video.get("r_frame_rate"),
            "duration": _duration_text((data.get("format") or {}).get("duration") or video.get("duration")),
            "duration_seconds": _float_or_zero((data.get("format") or {}).get("duration") or video.get("duration")),
        },
        "audio_tracks": audio,
        "subtitle_tracks": subtitles,
        "rungs": rung_text,
        "audio_count": len(audio),
        "subtitle_count": len(subtitles),
        "unclassified_data_streams": unclassified_data_streams,
        "stream_diagnostics": [
            {
                "stream_index": stream.get("index"),
                "codec_type": stream.get("codec_type") or "unknown",
                "codec": stream.get("codec_name") or "unknown",
                "codec_tag": _stream_codec_tag(stream),
                "handler": str(((stream.get("tags") or {}).get("handler_name")) or stream.get("handler_name") or ""),
            }
            for stream in streams
        ],
    }


def _new_job(kind: str, description: str) -> str:
    job_id = uuid.uuid4().hex[:12]
    with JOBS_LOCK:
        JOBS[job_id] = {
            "id": job_id,
            "kind": kind,
            "description": description,
            "status": "queued",
            "stage": "Queued",
            "progress": 0,
            "logs": [],
            "log_seq": 0,
            "created_at": time.time(),
            "updated_at": time.time(),
            "return_code": None,
            "output_path": "",
            "process": None,
        }
    return job_id


def _parse_media_time(value: str) -> float | None:
    match = re.search(r"(?P<h>\d+):(?P<m>\d{2}):(?P<s>\d{2}(?:\.\d+)?)", value)
    if not match:
        return None
    return int(match.group("h")) * 3600 + int(match.group("m")) * 60 + float(match.group("s"))


def _b2_scaled_bytes_fraction(line: str) -> tuple[float, str] | None:
    # SyncReport formats the live transfer amount as e.g. "12.3 / 40.0 MB".
    match = re.search(r"(?P<done>\d+(?:\.\d+)?)\s*/\s*(?P<total>\d+(?:\.\d+)?)\s*(?P<unit>[kMGT]?B)\b", line)
    if not match:
        return None
    total = float(match.group("total"))
    if total <= 0:
        return None
    done = float(match.group("done"))
    ratio = max(0.0, min(1.0, done / total))
    return ratio, f"{match.group('done')} / {match.group('total')} {match.group('unit')}"


def _update_encode_progress(job: dict[str, Any], line: str) -> bool:
    task = re.match(r"PPA_TASK\|(?P<phase>video|audio|subtitle)\|(?P<index>\d+)\|(?P<total>\d+)", line.strip())
    if task:
        job["encode_progress_task"] = {
            "phase": task.group("phase"), "index": int(task.group("index")),
            "total": max(1, int(task.group("total"))),
        }
        labels = {"video": "Encoding video rendition", "audio": "Encoding audio track", "subtitle": "Converting subtitle track"}
        t = job["encode_progress_task"]
        job["stage_progress"] = f"{labels[t['phase']]} {t['index']} of {t['total']}"
        return True

    task_info = job.get("encode_progress_task")
    if not task_info:
        return False
    media_seconds = _parse_media_time(line) if line.startswith("out_time=") else None
    if line.startswith("out_time_ms=") or line.startswith("out_time_us="):
        # FFmpeg's progress protocol expresses these values in microseconds.
        try:
            media_seconds = max(0.0, float(line.split("=", 1)[1].strip()) / 1_000_000.0)
        except ValueError:
            media_seconds = None
    if line.strip() == "progress=end":
        media_seconds = _float_or_zero(job.get("duration_seconds")) or None
    if media_seconds is None:
        return line.startswith(("frame=", "fps=", "total_size=", "out_time_", "dup_frames=", "drop_frames=", "speed=", "progress="))

    duration = _float_or_zero(job.get("duration_seconds"))
    if duration <= 0:
        job["stage_progress"] = f"Processed {media_seconds:.1f} seconds of media"
        return True
    fraction = max(0.0, min(1.0, media_seconds / duration))
    phase = task_info["phase"]
    ranges = {"video": (12.0, 40.0), "audio": (40.0, 60.0), "subtitle": (60.0, 70.0)}
    low, high = ranges[phase]
    task_fraction = ((task_info["index"] - 1) + fraction) / task_info["total"]
    estimated = int(low + (high - low) * max(0.0, min(1.0, task_fraction)))
    job["progress"] = max(int(job.get("progress", 0)), min(99, estimated))
    job["stage_progress"] = f"Media time {media_seconds:.1f}s / {duration:.1f}s · pass {task_info['index']} of {task_info['total']}"
    job["updated_at"] = time.time()
    return True


def _update_b2_progress(job: dict[str, Any], line: str) -> bool:
    # Backblaze's SyncReport writes carriage-return progress updates with these
    # counters. Popen's universal-newline reader surfaces each update as a line.
    # Check transfer before compare: transfer lines contain both counters.
    transfer = re.search(r"updated:\s*(\d+)\s*/\s*(\d+)\s*files", line, re.IGNORECASE)
    if transfer:
        done, total = int(transfer.group(1)), max(1, int(transfer.group(2)))
        byte_fraction = _b2_scaled_bytes_fraction(line)
        if byte_fraction:
            ratio, byte_label = byte_fraction
            pct = 20 + int(79 * ratio)
            detail = byte_label
        else:
            ratio = done / total
            pct = 20 + int(79 * ratio)
            detail = f"{done:,} of {total:,} files"
        job["stage"] = "Uploading files to Backblaze"
        job["progress"] = max(int(job.get("progress", 0)), min(99, pct))
        job["stage_progress"] = f"{done:,} of {total:,} files · {detail}"
        job["updated_at"] = time.time()
        return True

    compare = re.search(r"compare:\s*(\d+)\s*/\s*(\d+)\s*files", line, re.IGNORECASE)
    if compare:
        done, total = int(compare.group(1)), max(1, int(compare.group(2)))
        job["stage"] = "Comparing local and Backblaze files"
        job["progress"] = max(int(job.get("progress", 0)), min(20, 5 + int(15 * done / total)))
        job["stage_progress"] = f"Compared {done:,} of {total:,} files"
        job["updated_at"] = time.time()
        return True

    # Also recognize the older CLI's simple percent bar if a future B2 build
    # switches from SyncReport's counters to a standard percentage display.
    percent = re.search(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s*%", line)
    if percent:
        pct = float(percent.group(1))
        if 0.0 <= pct <= 100.0:
            whole_pct = int(pct)
            job["stage"] = "Transferring files to Backblaze"
            job["progress"] = max(int(job.get("progress", 0)), min(99, whole_pct))
            job["stage_progress"] = f"B2 transfer reported {pct:g}%"
            job["updated_at"] = time.time()
            return True

    if re.search(r"count:\s*\d+\s+files", line, re.IGNORECASE):
        count = re.search(r"count:\s*(\d+)\s+files", line, re.IGNORECASE)
        compare_count = re.search(r"compare:\s*(\d+)\s+files", line, re.IGNORECASE)
        job["stage"] = "Scanning local files"
        detail = f"Found {int(count.group(1)):,} files" if count else "Scanning files"
        if compare_count:
            detail += f" · compared {int(compare_count.group(1)):,}"
        job["stage_progress"] = detail
        job["progress"] = max(int(job.get("progress", 0)), 3)
        job["updated_at"] = time.time()
        return True
    return False


def _log_job(job_id: str, line: str) -> None:
    line = str(line).rstrip("\r\n")
    if not line:
        return
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        if job.get("kind") == "encode" and _update_encode_progress(job, line):
            return
        if job.get("kind") in {"b2-upload", "b2-preview"} and _update_b2_progress(job, re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line)):
            return

        job["log_seq"] = int(job.get("log_seq", 0)) + 1
        job["logs"].append({"seq": job["log_seq"], "time": _now(), "text": line[:2500]})
        if len(job["logs"]) > 1600:
            job["logs"] = job["logs"][-1600:]
        job["updated_at"] = time.time()

        stage_match = re.search(r"([1-6])/6\s*[-–]\s*(.+)", line)
        if stage_match:
            stage_no = int(stage_match.group(1))
            job["stage"] = stage_match.group(2).strip()
            job["progress"] = max(job.get("progress", 0), {1: 4, 2: 12, 3: 40, 4: 60, 5: 70, 6: 88}.get(stage_no, job["progress"]))
        elif line.startswith(">>> "):
            job["stage"] = line[4:]
        elif "COMPLETE" in line:
            job["stage"] = "Final validation complete"
            job["progress"] = max(job.get("progress", 0), 97)
        elif line.strip().startswith("OUTPUT_FOLDER:"):
            # Machine-readable output marker. Do not parse generic "Output:"
            # log lines: the encoder also prints codec text beginning with it.
            job["output_path"] = line.split(":", 1)[1].strip().strip('"')


def _finish_job(job_id: str, status: str, return_code: int | None, message: str = "") -> None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        job["status"] = status
        job["return_code"] = return_code
        job["updated_at"] = time.time()
        if status == "succeeded":
            job["progress"] = 100
            job["stage"] = "Completed successfully"
        elif status == "cancelled":
            job["stage"] = "Cancelled"
        else:
            job["stage"] = "Failed"
    if message:
        _log_job(job_id, message)


def _spawn_job_process(job_id: str, args: list[str], env: dict[str, str] | None = None,
                       cwd: str | None = None) -> int:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    # Serialize process creation against shutdown so a queued worker cannot
    # start a new child after the final-tab close has begun cleanup.
    with SHUTDOWN_LOCK:
        if SHUTDOWN_STARTED:
            raise RuntimeError("PressPlayAnime Media Studio is closing; no new process can be started.")
        # Check and claim the job while holding the same lock used by cancel_job;
        # a queued worker must not start after the user already cancelled it.
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if job is None or job.get("status") not in {"queued", "running"}:
                raise RuntimeError("This task was cancelled before its process could start.")
            proc = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                bufsize=1,
                cwd=cwd,
                env=env,
                creationflags=creationflags,
            )
            _register_process_tree(proc)
            job["process"] = proc
            job["status"] = "running"
            job["updated_at"] = time.time()
        POWER_GUARD_WAKE.set()
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            _log_job(job_id, line)
        return proc.wait()
    except BaseException:
        _terminate_process_tree(proc)
        raise
    finally:
        # A normally exiting parent can still leave a misbehaving grandchild.
        # Closing a kill-on-close Job Object cleans up any such orphan too.
        _unregister_managed_process(proc)
        with JOBS_LOCK:
            if job_id in JOBS and JOBS[job_id].get("process") is proc:
                JOBS[job_id]["process"] = None
        POWER_GUARD_WAKE.set()


def _safe_job_worker(job_id: str, worker: Callable[[], None]) -> None:
    try:
        worker()
    except Exception as exc:
        _finish_job(job_id, "failed", 1, f"ERROR: {exc}")


def _start_thread(job_id: str, worker: Callable[[], None]) -> None:
    thread = threading.Thread(target=_safe_job_worker, args=(job_id, worker), daemon=True)
    thread.start()


@app.post("/api/encode")
def start_encode(payload: EncodePayload):
    source = _expand_path(payload.input_file)
    if not os.path.isfile(source):
        raise HTTPException(400, f"Input video not found: {source}")
    if "," in source:
        raise HTTPException(400, "The source path contains a comma. Rename the file/folder to remove commas; the existing Shaka stream descriptor uses commas as separators.")
    work_root = _expand_path(payload.work_root) if payload.work_root.strip() else ""
    output_root = _expand_path(payload.output_root) if payload.output_root.strip() else ""
    if not work_root or not output_root:
        raise HTTPException(400, "Choose both a working directory and an output directory.")
    if os.path.normcase(os.path.normpath(work_root)) == os.path.normcase(os.path.normpath(output_root)):
        raise HTTPException(400, "Choose separate work and output folders. Intermediate files and the final HLS/DASH package must be kept apart.")
    if "," in work_root or "," in output_root:
        raise HTTPException(400, "The work or output path contains a comma. The existing Shaka stream descriptor uses commas as separators; choose folders without commas.")

    settings = load_settings()
    ffmpeg = _require_file(settings.get("ffmpeg_path", ""), "FFmpeg")
    ffprobe = _require_file(settings.get("ffprobe_path", ""), "FFprobe")
    shaka = _require_file(settings.get("shaka_path", ""), "Shaka Packager")
    script = SCRIPT_ROOT / "PressPlayAnime-Encoder.ps1"
    if not script.is_file():
        raise HTTPException(500, "The bundled HLS/DASH encoder PowerShell script is missing.")

    # The Shaka Packager build bundled with the app rejects "und". Require a
    # concrete language for every audio/text track before starting an expensive
    # video encode, rather than discovering the invalid tag at packaging time.
    normalized_audio_tracks = []
    for index, track in enumerate(payload.audio_tracks, start=1):
        item = dict(track)
        lang = _normalize_language(str(item.get("language") or ""))
        if not lang:
            raise HTTPException(400, f"Set a valid language code for embedded audio track {index} (for example eng or jpn). The packager cannot use 'und'.")
        item["language"] = lang
        normalized_audio_tracks.append(item)

    normalized_subtitle_tracks = []
    for index, track in enumerate(payload.subtitle_tracks, start=1):
        item = dict(track)
        if item.get("supported") or str(item.get("codec_type") or "").lower() == "subtitle":
            lang = _normalize_language(str(item.get("language") or ""))
            if not lang:
                raise HTTPException(400, f"Set a valid language code for embedded subtitle track {index} (for example eng or jpn).")
            item["language"] = lang
        normalized_subtitle_tracks.append(item)

    def validate_external_tracks(tracks: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
        allowed = {
            "audio": {".m4a", ".aac", ".mp3", ".wav", ".wave", ".flac", ".ogg", ".oga", ".opus", ".mka", ".mp4", ".mkv", ".mov", ".ac3", ".eac3", ".dts", ".aiff", ".aif", ".wma", ".caf", ".amr"},
            "subtitle": {".srt", ".ass", ".ssa", ".vtt"},
        }[kind]
        validated: list[dict[str, Any]] = []
        for index, track in enumerate(tracks, start=1):
            item = dict(track)
            raw_track_path = item.get("path")
            if not isinstance(raw_track_path, str) or not raw_track_path.strip():
                raise HTTPException(400, f"External {kind} track {index} is missing its file path. Remove the track and add the file again.")
            # Normalize quotes/whitespace consistently before the Windows
            # PowerShell encoder sees the JSON metadata. Reject malformed path
            # values here with a client error rather than an opaque .NET error.
            raw_track_path = raw_track_path.strip().strip('"').strip()
            if any(ord(ch) < 32 for ch in raw_track_path):
                raise HTTPException(400, f"External {kind} track {index} path contains an unsupported control character.")
            try:
                track_path = _expand_path(raw_track_path)
                track_exists = os.path.isfile(track_path)
            except (OSError, TypeError, ValueError) as exc:
                raise HTTPException(400, f"External {kind} track {index} has an invalid file path: {exc}") from exc
            if not track_exists:
                raise HTTPException(400, f"External {kind} track {index} was not found: {track_path}")
            if "," in track_path:
                raise HTTPException(400, f"External {kind} track path contains a comma, which Shaka stream descriptors cannot safely parse: {track_path}")
            if Path(track_path).suffix.lower() not in allowed:
                raise HTTPException(400, f"Unsupported external {kind} file type: {Path(track_path).suffix or '(no extension)'}")
            lang = _normalize_language(str(item.get("language") or ""))
            if not lang:
                raise HTTPException(400, f"Set a valid language code for external {kind} track {index} (for example eng or jpn).")
            item["path"] = track_path
            item["language"] = lang
            item["name"] = str(item.get("name") or Path(track_path).stem).strip() or Path(track_path).stem
            validated.append(item)
        return validated

    external_audio_tracks = validate_external_tracks(payload.external_audio_tracks, "audio")
    external_subtitle_tracks = validate_external_tracks(payload.external_subtitle_tracks, "subtitle")

    job_id = _new_job("encode", f"Encode {Path(source).name}")
    with JOBS_LOCK:
        JOBS[job_id]["duration_seconds"] = _float_or_zero(payload.duration_seconds)
    runtime_dir = RUNTIME_ROOT / f"encode-{job_id}"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    audio_meta = runtime_dir / "audio-tracks.json"
    subtitle_meta = runtime_dir / "subtitle-tracks.json"
    external_audio_meta = runtime_dir / "external-audio-tracks.json"
    external_subtitle_meta = runtime_dir / "external-subtitle-tracks.json"
    audio_meta.write_text(json.dumps(normalized_audio_tracks, ensure_ascii=False, indent=2), encoding="utf-8")
    external_audio_meta.write_text(json.dumps(external_audio_tracks, ensure_ascii=False, indent=2), encoding="utf-8")
    external_subtitle_meta.write_text(json.dumps(external_subtitle_tracks, ensure_ascii=False, indent=2), encoding="utf-8")
    # Keep every user-edited subtitle selection in the job record. Only streams
    # FFmpeg exposes as subtitle streams are passed to the encoder, because a
    # diagnostic `data`/wvtt stream is not currently decodable by this FFmpeg path.
    subtitle_selection_meta = runtime_dir / "subtitle-track-selections.json"
    subtitle_selection_meta.write_text(
        json.dumps(normalized_subtitle_tracks, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    encoder_subtitle_metadata = []
    for track in normalized_subtitle_tracks:
        if str(track.get("codec_type") or "subtitle").lower() == "subtitle":
            item = dict(track)
            item["index"] = track.get("encoder_index", track.get("index", 0))
            encoder_subtitle_metadata.append(item)
    subtitle_meta.write_text(json.dumps(encoder_subtitle_metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    for track in normalized_subtitle_tracks:
        if str(track.get("codec_type") or "").lower() != "subtitle":
            _log_job(
                job_id,
                "Subtitle metadata saved for GUI selection "
                f"'{str(track.get('name') or 'Unnamed')}' ({str(track.get('language') or 'und')}), "
                f"source stream {track.get('stream_index')}; skipped because FFmpeg reports "
                "this recognized subtitle-like track as data and cannot decode it for WebVTT conversion. "
                "Remux the source so FFprobe exposes it as a subtitle stream before encoding."
            )

    def worker():
        args = [
            "powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(script),
            "-InputFile", source,
            "-FFmpegPath", ffmpeg,
            "-FFprobePath", ffprobe,
            "-ShakaPath", shaka,
            "-WorkRoot", work_root,
            "-OutputRoot", output_root,
            "-AudioMetadataPath", str(audio_meta),
            "-SubtitleMetadataPath", str(subtitle_meta),
            "-ExternalAudioMetadataPath", str(external_audio_meta),
            "-ExternalSubtitleMetadataPath", str(external_subtitle_meta),
            "-NonInteractive",
        ]
        _log_job(job_id, f"Input: {source}")
        _log_job(
            job_id,
            "Track selection: "
            f"{len(normalized_audio_tracks)} embedded audio, "
            f"{len(external_audio_tracks)} external audio add-ons, "
            f"{sum(1 for t in encoder_subtitle_metadata if t.get('supported') or str(t.get('codec_type') or '').lower() == 'subtitle')} embedded subtitles, "
            f"{len(external_subtitle_tracks)} external subtitle add-ons."
        )
        _log_job(job_id, f"Working folder: {work_root}")
        _log_job(job_id, f"Output folder: {output_root}")
        code = _spawn_job_process(job_id, args, cwd=str(APP_ROOT))
        if code == 0:
            # The package is written directly into the exact output folder selected
            # on the encoder page. That configured folder is authoritative; never
            # use an incidental log string as the Backblaze upload source.
            selected_output = os.path.abspath(os.path.expandvars(os.path.expanduser(output_root)))
            with JOBS_LOCK:
                current = JOBS.get(job_id, {})
                reported_output = current.get("output_path", "")
            output = selected_output if os.path.isdir(selected_output) else reported_output
            if not output or not os.path.isdir(output):
                output = ""
            with JOBS_LOCK:
                if job_id in JOBS:
                    JOBS[job_id]["output_path"] = output
            _finish_job(job_id, "succeeded", code)
            if output:
                _log_job(job_id, f"Completed package: {output}")
        else:
            _finish_job(job_id, "failed", code, f"Encoder stopped with exit code {code}. Review the log; incomplete output should not be published.")
        shutil.rmtree(runtime_dir, ignore_errors=True)

    _start_thread(job_id, worker)
    return {"job_id": job_id}


def _parse_bucket_list(output: str) -> list[dict[str, str]]:
    # Newer B2 CLI versions support --json; this accepts the list shapes used by
    # multiple releases and falls back to the stable text columns below.
    try:
        data = json.loads(output)
        if isinstance(data, dict):
            data = data.get("buckets") or data.get("bucketList") or data.get("items") or []
        if isinstance(data, list):
            result = []
            for item in data:
                if isinstance(item, dict) and item.get("bucketName"):
                    result.append({
                        "name": str(item.get("bucketName")),
                        "type": str(item.get("bucketType", "")),
                        "id": str(item.get("bucketId", "")),
                    })
            if result:
                return result
    except Exception:
        pass

    result = []
    for line in output.splitlines():
        parts = line.strip().split()
        if len(parts) >= 3 and re.fullmatch(r"[A-Fa-f0-9]{12,}", parts[0]):
            result.append({"id": parts[0], "type": parts[1], "name": parts[-1]})
    return result


def _parse_restricted_bucket_name(output: str) -> str | None:
    """Extract the single bucket allowed by a bucket-restricted application key.

    Backblaze intentionally denies bucket enumeration for some restricted keys,
    but its CLI reports the permitted bucket by name. That name is sufficient
    for the scoped key to run previews and sync operations against that bucket.
    """
    match = re.search(
        r"application\s+key\s+is\s+restricted\s+to\s+bucket\s*:\s*['\"]?([a-z0-9][a-z0-9-]{0,48})",
        output or "",
        flags=re.IGNORECASE,
    )
    return match.group(1) if match else None


def _list_b2_buckets(exe: str, env: dict[str, str]) -> tuple[list[dict[str, str]], bool]:
    """Return visible buckets, falling back to a key's sole restricted bucket.

    Structured listing is preferred, followed by the legacy text format. If
    either command reports that the key is restricted to one named bucket, use
    that exact bucket rather than requiring the listBuckets capability.
    """
    command_options = {
        "capture_output": True,
        "text": True,
        "errors": "replace",
        "timeout": 90,
        "env": env,
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
    }
    outputs: list[str] = []

    listing = _run_managed_command([exe, "bucket", "list", "--json"], **command_options)
    structured_text = ((listing.stdout or "") + "\n" + (listing.stderr or "")).strip()
    outputs.append(structured_text)
    buckets = _parse_bucket_list(structured_text) if listing.returncode == 0 else []
    if buckets:
        return buckets, False

    restricted_name = _parse_restricted_bucket_name("\n".join(outputs))
    if restricted_name:
        return [{"name": restricted_name, "type": "", "id": ""}], True

    listing = _run_managed_command([exe, "bucket", "list"], **command_options)
    legacy_text = ((listing.stdout or "") + "\n" + (listing.stderr or "")).strip()
    outputs.append(legacy_text)
    buckets = _parse_bucket_list(legacy_text) if listing.returncode == 0 else []
    if buckets:
        return buckets, False

    # Some CLI versions put the restricted-key explanation on stderr while
    # returning a non-zero status for both structured and legacy listing.
    restricted_name = _parse_restricted_bucket_name("\n".join(outputs))
    if restricted_name:
        return [{"name": restricted_name, "type": "", "id": ""}], True

    detail = legacy_text or structured_text
    if listing.returncode != 0:
        raise HTTPException(
            400,
            "Could not list Backblaze buckets. The key may need the listBuckets capability.\n"
            + detail[-2500:],
        )
    raise HTTPException(
        400,
        "Backblaze authorization succeeded, but no buckets were returned. Check that this key can list buckets.",
    )


def _b2_executable() -> str:
    settings = load_settings()
    return _require_file(settings.get("b2_path", ""), "Backblaze B2 CLI")


def _session_env(session: dict[str, Any]) -> dict[str, str]:
    env = os.environ.copy()
    env["B2_ACCOUNT_INFO"] = str(session["account_info_file"])
    return env


def _cleanup_b2_session(session_id: str) -> None:
    with B2_LOCK:
        session = B2_SESSIONS.pop(session_id, None)
    if session:
        shutil.rmtree(session.get("directory", ""), ignore_errors=True)


def _expire_b2_sessions() -> None:
    now = time.time()
    with B2_LOCK:
        expired = [sid for sid, s in B2_SESSIONS.items() if s.get("active_jobs", 0) == 0 and now - s.get("last_used", now) > 45 * 60]
    for sid in expired:
        _cleanup_b2_session(sid)


@app.post("/api/b2/authorize")
def b2_authorize(payload: B2AuthorizePayload):
    _expire_b2_sessions()
    if not payload.key_id.strip() or not payload.application_key.strip():
        raise HTTPException(400, "Enter both the Backblaze Application Key ID and Application Key.")
    exe = _b2_executable()
    session_id = uuid.uuid4().hex
    session_dir = Path(tempfile.mkdtemp(prefix="ppa-b2-", dir=str(RUNTIME_ROOT)))
    (session_dir / ".owner").write_text(str(os.getpid()), encoding="ascii")
    session = {
        "directory": str(session_dir),
        "account_info_file": str(session_dir / "account_info.sqlite"),
        "buckets": [],
        "created_at": time.time(),
        "last_used": time.time(),
        "active_jobs": 0,
        "previewed": None,
    }
    env = _session_env(session)
    env["B2_APPLICATION_KEY_ID"] = payload.key_id.strip()
    env["B2_APPLICATION_KEY"] = payload.application_key.strip()
    try:
        auth = _run_managed_command(
            [exe, "account", "authorize"], capture_output=True, text=True, errors="replace",
            timeout=90, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        auth_text = ((auth.stdout or "") + (auth.stderr or "")).strip()
        if auth.returncode != 0:
            raise HTTPException(400, f"Backblaze authorization failed (exit {auth.returncode}). Check the key and its permissions.\n{auth_text[-2500:]}")

        # List every bucket when the key has listBuckets capability. For a
        # bucket-restricted key, the CLI's explicit restriction message names
        # the sole permitted bucket; use that one without broadening permissions.
        buckets, restricted_bucket = _list_b2_buckets(exe, _session_env(session))

        session["buckets"] = buckets
        session["restricted_bucket"] = restricted_bucket
        session["last_used"] = time.time()
        with B2_LOCK:
            B2_SESSIONS[session_id] = session
        return {"session_id": session_id, "buckets": buckets, "restricted_bucket": restricted_bucket}
    except HTTPException:
        shutil.rmtree(session_dir, ignore_errors=True)
        raise
    except subprocess.TimeoutExpired:
        shutil.rmtree(session_dir, ignore_errors=True)
        raise HTTPException(504, "Backblaze did not respond before the authorization request timed out.")
    except Exception as exc:
        shutil.rmtree(session_dir, ignore_errors=True)
        raise HTTPException(500, f"Could not start the Backblaze CLI: {exc}")
    finally:
        # Environment variables are scoped to this subprocess environment only.
        env.pop("B2_APPLICATION_KEY_ID", None)
        env.pop("B2_APPLICATION_KEY", None)


def _b2_destination(bucket: str, destination_folder: str) -> str:
    prefix = (destination_folder or "").strip().replace("\\", "/").strip("/")
    if not prefix:
        raise HTTPException(400, "Enter a destination folder name inside the selected bucket.")
    if re.search(r"(^|/)\.{1,2}(/|$)", prefix):
        raise HTTPException(400, "Destination folder cannot contain . or .. path segments.")
    if prefix.startswith("b2://") or "\x00" in prefix:
        raise HTTPException(400, "Enter a folder name or prefix, not a full B2 URL.")
    return f"b2://{bucket}/{prefix}"


def _get_b2_session(session_id: str, bucket: str) -> dict[str, Any]:
    _expire_b2_sessions()
    with B2_LOCK:
        session = B2_SESSIONS.get(session_id)
    if not session:
        raise HTTPException(401, "Your Backblaze authorization session has expired. Authorize again to continue.")
    names = {item["name"] for item in session.get("buckets", [])}
    if bucket not in names:
        raise HTTPException(400, "Choose a bucket returned by the current Backblaze authorization session.")
    session["last_used"] = time.time()
    return session


def _start_b2_job(payload: B2PreviewPayload, dry_run: bool, upload: bool = False) -> str:
    source = _expand_path(payload.source_folder)
    if not os.path.isdir(source):
        raise HTTPException(400, f"Source folder not found: {source}")
    session = _get_b2_session(payload.session_id, payload.bucket)
    destination = _b2_destination(payload.bucket, payload.destination_folder)
    exe = _b2_executable()
    job_id = _new_job("b2-upload" if upload else "b2-preview", "Upload folder to Backblaze" if upload else "Preview Backblaze upload")
    with B2_LOCK:
        session["active_jobs"] = int(session.get("active_jobs", 0)) + 1
        session["last_used"] = time.time()

    def worker():
        args = [exe, "sync", "--threads", "10", "--compare-versions", "modTime"]
        if dry_run:
            args.append("--dry-run")
        args.extend([source, destination])
        _log_job(job_id, f"Local source: {source}")
        _log_job(job_id, f"B2 destination: {destination}")
        _log_job(job_id, "Deletion: disabled; destination-only files will be left untouched.")
        _log_job(job_id, "Comparison: file name and modification time.")
        try:
            code = _spawn_job_process(job_id, args, env=_session_env(session), cwd=str(APP_ROOT))
            if code == 0:
                if dry_run:
                    with B2_LOCK:
                        active_session = B2_SESSIONS.get(payload.session_id)
                        if active_session:
                            active_session["previewed"] = {"source": source, "destination": destination}
                            active_session["last_used"] = time.time()
                _finish_job(job_id, "succeeded", code, "Backblaze dry-run preview completed. No files were uploaded." if dry_run else "Backblaze upload completed successfully.")
            else:
                if dry_run:
                    with B2_LOCK:
                        active_session = B2_SESSIONS.get(payload.session_id)
                        if active_session:
                            active_session["previewed"] = None
                _finish_job(job_id, "failed", code, f"B2 sync stopped with exit code {code}.")
        except Exception as exc:
            _finish_job(job_id, "failed", 1, f"B2 sync could not run: {exc}")
        finally:
            if upload:
                _cleanup_b2_session(payload.session_id)
            else:
                with B2_LOCK:
                    current_session = B2_SESSIONS.get(payload.session_id)
                    if current_session:
                        current_session["active_jobs"] = max(0, int(current_session.get("active_jobs", 1)) - 1)
                        current_session["last_used"] = time.time()

    _start_thread(job_id, worker)
    return job_id


@app.post("/api/b2/preview")
def b2_preview(payload: B2PreviewPayload):
    return {"job_id": _start_b2_job(payload, dry_run=True, upload=False)}


@app.post("/api/b2/upload")
def b2_upload(payload: B2UploadPayload):
    if not payload.confirm:
        raise HTTPException(400, "Explicit upload confirmation is required.")
    session = _get_b2_session(payload.session_id, payload.bucket)
    source = _expand_path(payload.source_folder)
    destination = _b2_destination(payload.bucket, payload.destination_folder)
    with B2_LOCK:
        previewed = session.get("previewed")
        if not previewed or previewed.get("source") != source or previewed.get("destination") != destination:
            raise HTTPException(400, "A successful dry-run preview of this exact source folder and destination is required before upload.")
        # Consume the preview once so the same authorization session cannot
        # start duplicate uploads from repeated requests.
        session["previewed"] = None
    return {"job_id": _start_b2_job(payload, dry_run=False, upload=True)}


@app.delete("/api/b2/session/{session_id}")
def b2_end_session(session_id: str):
    _cleanup_b2_session(session_id)
    return {"ended": True}


def _public_job(job: dict[str, Any], logs_after: int | None = None) -> dict[str, Any]:
    """Return compact job status plus either a small initial log window or a delta.

    Older builds sent up to 800 log lines on every one-second poll. That caused
    the browser to repeatedly download/parse the entire growing encode log and
    made a perfectly healthy local server look like it had timed out. A cursor
    makes each follow-up response proportional to newly written log lines.
    """
    stored_logs = job.get("logs", [])
    current_cursor = int(job.get("log_seq", stored_logs[-1].get("seq", 0) if stored_logs else 0))
    logs_reset = False
    if logs_after is None:
        selected_logs = list(stored_logs[-120:])
    else:
        oldest_seq = int(stored_logs[0].get("seq", 0)) if stored_logs else current_cursor + 1
        if stored_logs and logs_after < oldest_seq - 1:
            # The client was away long enough that its cursor fell behind the
            # bounded in-memory history. Send a fresh compact window.
            selected_logs = list(stored_logs[-120:])
            logs_reset = True
        else:
            selected_logs = [entry for entry in stored_logs if int(entry.get("seq", 0)) > logs_after]
    return {
        "id": job["id"], "kind": job["kind"], "description": job["description"],
        "status": job["status"], "stage": job["stage"], "progress": job["progress"],
        "stage_progress": job.get("stage_progress", ""), "logs": selected_logs,
        "log_cursor": current_cursor, "logs_reset": logs_reset,
        "return_code": job["return_code"], "output_path": job["output_path"],
    }


@app.get("/api/jobs/current")
def get_current_job():
    """Return every active task; otherwise return the most recently updated task."""
    with JOBS_LOCK:
        if not JOBS:
            return {"job": None, "jobs": []}
        active = sorted(
            (j for j in JOBS.values() if j.get("status") in {"queued", "running"}),
            key=lambda item: item.get("created_at", 0),
        )
        if active:
            visible = active[-8:]
        else:
            visible = [max(JOBS.values(), key=lambda item: item.get("updated_at", item.get("created_at", 0)))]
        public = [_public_job(job) for job in visible]
        return {"job": public[-1] if public else None, "jobs": public}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, after: int | None = None):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "Job not found.")
        return _public_job(job, logs_after=max(0, after) if after is not None else None)


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "Job not found.")
        process = job.get("process")
        status = job.get("status")
    if status not in {"queued", "running"}:
        return {"cancelled": False, "status": status}
    if process:
        _terminate_process_tree(process)
    _finish_job(job_id, "cancelled", None, "Cancellation requested. Any partial output should be treated as incomplete.")
    return {"cancelled": True}


@app.post("/api/client/heartbeat")
def browser_client_heartbeat(payload: BrowserClientPayload):
    """Register the latest page instance for a browser tab.

    A refresh reuses client_id but gets a new page_id. That lets the new page
    supersede the old page before a late pagehide/disconnect from the old
    document can accidentally shut down the server underneath the refresh.
    """
    global CLIENTS_EVER_SEEN, CLIENT_EMPTY_SINCE, CLIENT_EMPTY_REASON
    client_id = payload.client_id
    page_id = payload.page_id
    if not re.fullmatch(r"[A-Za-z0-9_-]{12,128}", client_id):
        raise HTTPException(400, "Invalid browser client identifier.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{12,128}", page_id):
        raise HTTPException(400, "Invalid browser page identifier.")
    now = time.time()
    with CLIENT_LOCK:
        CLIENT_HEARTBEATS[client_id] = (now, page_id)
        CLIENTS_EVER_SEEN = True
        CLIENT_EMPTY_SINCE = None
        CLIENT_EMPTY_REASON = None
    return {"ok": True, "remaining_clients": len(CLIENT_HEARTBEATS)}


def _release_browser_client(client_id: str, page_id: str) -> dict[str, Any]:
    global CLIENT_EMPTY_SINCE, CLIENT_EMPTY_REASON
    if not re.fullmatch(r"[A-Za-z0-9_-]{12,128}", client_id):
        raise HTTPException(400, "Invalid browser client identifier.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{12,128}", page_id):
        raise HTTPException(400, "Invalid browser page identifier.")
    now = time.time()
    with CLIENT_LOCK:
        current = CLIENT_HEARTBEATS.get(client_id)
        removed_matching_page = bool(current and current[1] == page_id)
        if removed_matching_page:
            CLIENT_HEARTBEATS.pop(client_id, None)
        if removed_matching_page and CLIENTS_EVER_SEEN and not CLIENT_HEARTBEATS:
            CLIENT_EMPTY_SINCE = now
            CLIENT_EMPTY_REASON = "explicit"
        remaining = len(CLIENT_HEARTBEATS)
    return {"ok": True, "remaining_clients": remaining}


@app.post("/api/client/disconnect")
async def browser_client_disconnect(request: Request):
    """Release only the document instance that sent the disconnect.

    Read the body manually because navigator.sendBeacon commonly sends JSON
    bytes with a text/plain content type. FastAPI's automatic Pydantic body
    parser can reject that request before this handler runs, leaving pythonw
    alive after the browser closes.
    """
    payload: dict[str, Any] = {}
    raw_body = await request.body()
    if raw_body:
        try:
            parsed = json.loads(raw_body.decode("utf-8"))
            if isinstance(parsed, dict):
                payload = parsed
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {}
    client_id = str(payload.get("client_id") or request.query_params.get("client_id", ""))
    page_id = str(payload.get("page_id") or request.query_params.get("page_id", ""))
    return _release_browser_client(client_id, page_id)


def _request_server_shutdown(reason: str, delay: float = 0.0) -> None:
    global SHUTDOWN_STARTED
    with SHUTDOWN_LOCK:
        if SHUTDOWN_STARTED:
            return
        SHUTDOWN_STARTED = True
    _set_shutdown_status("requested", "Shutdown requested. Preparing to stop background work.", _count_active_managed_processes())

    def stop():
        if delay:
            time.sleep(delay)
        try:
            with open(APP_DATA / "application-startup.log", "a", encoding="utf-8") as log:
                log.write(f"[{_now()}] Shutting down local server: {reason}\n")
        except Exception:
            pass

        _set_shutdown_status("stopping_processes", "Stopping encoder, packager, uploader, and other application-managed processes.", _count_active_managed_processes())
        # Stop app-owned process trees before allowing the web server to exit.
        _terminate_all_tracked_processes()
        remaining = _count_active_managed_processes()
        _set_shutdown_status("releasing_resources", "All managed child processes have stopped. Releasing temporary upload credentials and restoring normal power settings.", remaining)
        # Run cleanup before reporting completion; atexit runs it again as a
        # defensive idempotent pass when the interpreter exits.
        _shutdown_cleanup()
        _set_shutdown_status("complete", "All application-managed child processes have stopped and temporary resources have been released.", _count_active_managed_processes())
        if SERVER is not None:
            SERVER.should_exit = True

    threading.Thread(target=stop, daemon=True, name="app-shutdown-request").start()


def _has_active_jobs() -> bool:
    """Return True while queued/running work or an app-owned child process exists."""
    with JOBS_LOCK:
        for job in JOBS.values():
            if job.get("status") in {"queued", "running"}:
                return True
            process = job.get("process")
            if process is not None:
                try:
                    if process.poll() is None:
                        return True
                except Exception:
                    return True
    with PROCESS_TREE_LOCK:
        processes = list(PROCESS_OBJECTS.values())
    for process in processes:
        try:
            if process.poll() is None:
                return True
        except Exception:
            return True
    return False


def _windows_execution_state_flags(keep_awake: bool) -> int:
    """Build the Windows execution-state mask without keeping the display on."""
    es_continuous = 0x80000000
    es_system_required = 0x00000001
    return es_continuous | (es_system_required if keep_awake else 0)


def _set_windows_system_required(keep_awake: bool) -> bool:
    """Prevent automatic system sleep while work is active, but allow display-off.

    ES_SYSTEM_REQUIRED is intentionally used without ES_DISPLAY_REQUIRED, so
    the monitor can turn off according to the user's normal power plan.
    """
    if os.name != "nt":
        return True
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
        kernel32.SetThreadExecutionState.restype = ctypes.c_uint32
        return bool(kernel32.SetThreadExecutionState(_windows_execution_state_flags(keep_awake)))
    except Exception:
        return False


def _power_activity_guard() -> None:
    """Hold an execution request on this long-lived thread during active jobs."""
    requested = False
    while not POWER_GUARD_STOP.is_set():
        active = _has_active_jobs() and not SHUTDOWN_STARTED
        if active != requested:
            ok = _set_windows_system_required(active)
            if os.name == "nt" and not ok:
                try:
                    with open(APP_DATA / "application-startup.log", "a", encoding="utf-8") as log:
                        log.write(f"[{_now()}] WARNING: Windows power request update failed (active={active}).\n")
                except Exception:
                    pass
            elif os.name == "nt":
                try:
                    with open(APP_DATA / "application-startup.log", "a", encoding="utf-8") as log:
                        state = "sleep prevented during active work" if active else "normal sleep policy restored"
                        log.write(f"[{_now()}] Windows power state: {state}; display sleep remains enabled.\n")
                except Exception:
                    pass
            requested = active
        POWER_GUARD_WAKE.wait(2.0)
        POWER_GUARD_WAKE.clear()
    # Clear the execution state from the same thread that created it.
    _set_windows_system_required(False)


def _should_shutdown_after_client_loss(empty_seconds: float, reason: str | None, active_work: bool) -> bool:
    """Only explicit final-tab close may interrupt an active job immediately.

    Heartbeats are generated by browser JavaScript and can be throttled while a
    machine display is off, the tab is backgrounded, or Windows resumes from a
    low-power state. A missed heartbeat is therefore ambiguous, not proof that
    the user closed the app. Keep a live job/server alive until the page
    reconnects or the work finishes. Once work is done, normal expiry cleanup
    can close an orphaned server.
    """
    if empty_seconds < CLIENT_CLOSE_GRACE:
        return False
    if reason == "explicit":
        return True
    return not active_work


def _browser_client_watchdog() -> None:
    global CLIENT_EMPTY_SINCE, CLIENT_EMPTY_REASON
    while True:
        time.sleep(2.0)
        now = time.time()
        should_stop = False
        empty_age: float | None = None
        empty_reason: str | None = None
        with CLIENT_LOCK:
            stale = [
                client_id for client_id, lease in CLIENT_HEARTBEATS.items()
                if now - (lease[0] if isinstance(lease, tuple) else float(lease)) > CLIENT_HEARTBEAT_TTL
            ]
            for client_id in stale:
                CLIENT_HEARTBEATS.pop(client_id, None)
            if CLIENTS_EVER_SEEN and not CLIENT_HEARTBEATS:
                if CLIENT_EMPTY_SINCE is None:
                    # A missing lease may mean force-close, sleep, or browser
                    # timer throttling. Treat it as ambiguous, not explicit.
                    CLIENT_EMPTY_SINCE = now
                    CLIENT_EMPTY_REASON = "heartbeat-expired"
                empty_age = now - float(CLIENT_EMPTY_SINCE or now)
                empty_reason = CLIENT_EMPTY_REASON
            elif not CLIENTS_EVER_SEEN:
                # Do not leave a server forever if the browser could not open.
                should_stop = (now - APP_STARTED_AT) >= CLIENT_STARTUP_GRACE
        if empty_age is not None:
            should_stop = _should_shutdown_after_client_loss(
                empty_age, empty_reason, active_work=_has_active_jobs()
            )
        # Explicit pagehide means the user closed the last app tab, so active
        # work is cancelled and all owned processes are terminated. If only a
        # heartbeat was missed, active work is protected from a false shutdown.
        if should_stop:
            reason = "the final browser tab closed; stopping all application tasks"
            if empty_reason == "heartbeat-expired":
                reason = "the browser disappeared and no background work remains"
            _request_server_shutdown(reason)
            return


def _run_managed_command(args: list[str], *, timeout: float | None = None, **kwargs: Any) -> subprocess.CompletedProcess:
    """Run a short external command while retaining shutdown ownership of it."""
    capture_output = bool(kwargs.pop("capture_output", False))
    if capture_output:
        if kwargs.get("stdout") is not None or kwargs.get("stderr") is not None:
            raise ValueError("stdout and stderr arguments may not be used with capture_output")
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
    with SHUTDOWN_LOCK:
        if SHUTDOWN_STARTED:
            raise RuntimeError("PressPlayAnime Media Studio is closing; no new process can be started.")
        proc = subprocess.Popen(args, **kwargs)
        _register_process_tree(proc)
        POWER_GUARD_WAKE.set()
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)
    except subprocess.TimeoutExpired:
        _terminate_process_tree(proc)
        try:
            proc.communicate(timeout=2)
        except Exception:
            pass
        raise
    except BaseException:
        _terminate_process_tree(proc)
        raise
    finally:
        _unregister_managed_process(proc)
        POWER_GUARD_WAKE.set()


def _unregister_managed_process(proc: subprocess.Popen) -> None:
    _close_process_tree_guard(proc.pid)
    with PROCESS_TREE_LOCK:
        PROCESS_OBJECTS.pop(proc.pid, None)


def _create_kill_on_close_job() -> int | None:
    """Create a Windows Job Object that kills all assigned processes on close.

    Child processes inherit job membership by default. This works for the
    PowerShell -> FFmpeg/Shaka/B2 process trees and avoids relying on taskkill
    discovering descendants while the parent is still alive.
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class BasicLimitInformation(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class ExtendedLimitInformation(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimitInformation),
                ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            return None
        info = ExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            kernel32.CloseHandle(handle)
            return None
        # ctypes may return either an integer or a HANDLE wrapper depending on
        # Python's Windows build; store a plain pointer-sized integer.
        handle_value = handle if isinstance(handle, int) else handle.value
        return int(handle_value) if handle_value else None
    except Exception:
        return None


def _register_process_tree(proc: subprocess.Popen) -> bool:
    """Track a spawned process and attach it to a kill-on-close Windows Job Object."""
    with PROCESS_TREE_LOCK:
        PROCESS_OBJECTS[proc.pid] = proc
    handle = _create_kill_on_close_job()
    if handle is None:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        assigned = kernel32.AssignProcessToJobObject(wintypes.HANDLE(handle), wintypes.HANDLE(int(proc._handle)))
        if not assigned:
            kernel32.CloseHandle(wintypes.HANDLE(handle))
            return False
        with PROCESS_TREE_LOCK:
            PROCESS_TREE_GUARDS[proc.pid] = handle
        return True
    except Exception:
        try:
            import ctypes
            ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(handle)
        except Exception:
            pass
        return False


def _close_process_tree_guard(pid: int) -> bool:
    """Close a job handle, which terminates all its remaining member processes."""
    with PROCESS_TREE_LOCK:
        handle = PROCESS_TREE_GUARDS.pop(pid, None)
    if handle is None:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        return bool(kernel32.CloseHandle(wintypes.HANDLE(handle)))
    except Exception:
        return False


def _terminate_process_tree(proc: subprocess.Popen) -> None:
    # Closing the Job Object is the primary path and works even when the
    # PowerShell parent has already exited but a spawned child remains alive.
    guarded = _close_process_tree_guard(proc.pid)
    with PROCESS_TREE_LOCK:
        PROCESS_OBJECTS.pop(proc.pid, None)
    if not guarded and proc.poll() is None and os.name == "nt":
        taskkill = shutil.which("taskkill") or str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe")
        try:
            subprocess.run([taskkill, "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            pass
    try:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=2)
        except Exception:
            pass


def _terminate_all_tracked_processes() -> None:
    with JOBS_LOCK:
        processes = [job.get("process") for job in JOBS.values() if job.get("process") is not None]
        for job in JOBS.values():
            if job.get("status") in {"queued", "running"}:
                job["status"] = "cancelled"
                job["stage"] = "Application closing — task stopped"
                job["updated_at"] = time.time()
    with PROCESS_TREE_LOCK:
        processes.extend(PROCESS_OBJECTS.values())
    unique_processes = {proc.pid: proc for proc in processes}
    for proc in unique_processes.values():
        try:
            _terminate_process_tree(proc)
        except Exception:
            pass


def _shutdown_cleanup() -> None:
    # Stop power inhibition and restore the user's normal Windows sleep policy.
    POWER_GUARD_STOP.set()
    POWER_GUARD_WAKE.set()
    guard_thread = POWER_GUARD_THREAD
    if guard_thread is not None and guard_thread.is_alive() and guard_thread is not threading.current_thread():
        guard_thread.join(timeout=2.5)
    # Stop all task process trees before cleaning temporary B2 credentials.
    # Include cancelled jobs and jobs whose parent status has already changed:
    # the child process may still be alive and holding files open.
    _terminate_all_tracked_processes()
    # Defensive cleanup for any Job Object whose parent job record was removed.
    with PROCESS_TREE_LOCK:
        remaining_guards = list(PROCESS_TREE_GUARDS.values())
        PROCESS_TREE_GUARDS.clear()
    if remaining_guards:
        try:
            import ctypes
            from ctypes import wintypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            for handle in remaining_guards:
                try:
                    kernel32.CloseHandle(wintypes.HANDLE(handle))
                except Exception:
                    pass
        except Exception:
            pass
    with B2_LOCK:
        sessions = list(B2_SESSIONS.keys())
    for session_id in sessions:
        _cleanup_b2_session(session_id)


@app.get("/api/shutdown/status")
def shutdown_status():
    with SHUTDOWN_STATUS_LOCK:
        snapshot = dict(SHUTDOWN_STATUS)
    snapshot["active_processes"] = _count_active_managed_processes()
    return snapshot


@app.post("/api/exit")
def exit_application():
    _request_server_shutdown("user selected Exit", delay=0.35)
    return {"closing": True, "status_url": "/api/shutdown/status"}


atexit.register(_shutdown_cleanup)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _b2_session_reaper() -> None:
    while True:
        time.sleep(60)
        try:
            _expire_b2_sessions()
        except Exception:
            pass


class _DirectDesktopShutdownBridge:
    """Dispatch shutdown without blocking pywebview's native close callback."""

    def __init__(self) -> None:
        self.window = None
        self.close_allowed = False
        self.close_requested = False
        self.shutdown_ui_started = False
        self.lock = threading.RLock()
        self.watchdog = None

    def _destroy_window(self) -> None:
        try:
            if self.window is not None:
                self.window.destroy()
        except Exception:
            logging.exception("Could not destroy the direct desktop window")

    def _allow_close(self, reason: str) -> None:
        with self.lock:
            if self.close_allowed:
                return
            self.close_allowed = True
        logging.warning("Allowing direct desktop close: %s", reason)
        threading.Thread(target=self._destroy_window, daemon=True, name="direct-desktop-fallback-close").start()

    def _dispatch_shutdown(self) -> None:
        deadline = time.monotonic() + 8.0
        script = """(() => {
            if (typeof window.PPA_BEGIN_SHUTDOWN !== 'function') return false;
            window.PPA_BEGIN_SHUTDOWN('window-close');
            return true;
        })()"""
        while time.monotonic() < deadline:
            with self.lock:
                if self.close_allowed:
                    return
            try:
                if self.window is not None:
                    accepted = self.window.evaluate_js(script)
                    if accepted is True or accepted == "true":
                        with self.lock:
                            self.shutdown_ui_started = True
                        logging.info("Direct desktop shutdown dispatched to WebView UI thread")
                        return
            except Exception:
                logging.exception("Could not dispatch direct desktop shutdown to WebView2")
                break
            time.sleep(0.2)
        self._allow_close("shutdown UI did not become available within 8 seconds")

    def _dispatch_watchdog(self) -> None:
        with self.lock:
            if self.close_allowed or self.shutdown_ui_started:
                return
        self._allow_close("WebView2 did not acknowledge shutdown dispatch within 10 seconds")

    def on_closing(self) -> bool:
        with self.lock:
            if self.close_allowed:
                return True
            if self.close_requested:
                return False
            self.close_requested = True
            if self.window is None:
                self.close_allowed = True
                return True
        # evaluate_js is deliberately not called in the native closing event.
        threading.Thread(target=self._dispatch_shutdown, daemon=True, name="direct-desktop-shutdown-dispatch").start()
        watchdog = threading.Timer(10.0, self._dispatch_watchdog)
        watchdog.daemon = True
        with self.lock:
            self.watchdog = watchdog
            cancel_watchdog = self.shutdown_ui_started or self.close_allowed
        if cancel_watchdog:
            watchdog.cancel()
        else:
            watchdog.start()
        logging.info("Direct desktop close intercepted; shutdown dispatch started asynchronously")
        return False

    def shutdown_complete(self) -> dict[str, bool]:
        with self.lock:
            self.close_allowed = True
            watchdog = self.watchdog
        if watchdog is not None:
            watchdog.cancel()
        threading.Thread(target=self._destroy_window, daemon=True, name="direct-desktop-final-close").start()
        return {"ok": True}


def _run_native_desktop_window(server: Any, url: str) -> None:
    """Run the local API beside a native pywebview window for direct launches.

    The Go Windows launcher opens its own PyInstaller-packaged WebView2 host
    early so users can see setup progress. It sets PPA_SUPPRESS_BROWSER=1 for
    this backend process, preventing a second window from being created.
    Running app.py directly (including Run-PressPlayAnime-Media-Studio.bat)
    opens the same FastAPI UI in a native pywebview window instead of a browser.
    """
    try:
        import webview
    except ImportError as exc:
        raise RuntimeError(
            "The native desktop window requires pywebview. Install the desktop "
            "requirements with: python -m pip install -r requirements-desktop.txt"
        ) from exc

    shutdown_bridge = _DirectDesktopShutdownBridge()
    window = webview.create_window(
        APP_NAME,
        url,
        width=1440,
        height=960,
        min_size=(1080, 720),
        resizable=True,
        frameless=False,
        js_api=shutdown_bridge,
    )
    shutdown_bridge.window = window
    window.events.closing += shutdown_bridge.on_closing

    def serve() -> None:
        try:
            server.run()
        finally:
            # The explicit Exit route and the client-close watchdog both stop
            # Uvicorn. Permit this final programmatic close after cleanup.
            shutdown_bridge.close_allowed = True
            try:
                window.destroy()
            except Exception:
                pass

    server_thread = threading.Thread(target=serve, daemon=True, name="uvicorn-server")
    server_thread.start()

    # Do not show a blank window if Uvicorn failed to bind or initialize.
    startup_deadline = time.monotonic() + 20.0
    while not server.started and server_thread.is_alive() and time.monotonic() < startup_deadline:
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        server_thread.join(timeout=5.0)
        raise RuntimeError("The local PressPlayAnime web server did not become ready. Review application-startup.log.")

    try:
        # Edge WebView2 provides the Chromium engine without browser tabs or an
        # address bar. It requires the Microsoft Edge WebView2 Runtime on Windows.
        webview.start(
            gui="edgechromium" if os.name == "nt" else None,
            debug=False,
            private_mode=True,
            storage_path=str(APP_DATA / "webview2-data"),
        )
    finally:
        _request_server_shutdown("native desktop window closed")
        if server_thread.is_alive():
            server.should_exit = True
        server_thread.join(timeout=15.0)
        if server_thread.is_alive():
            server.force_exit = True
            server_thread.join(timeout=5.0)


def main() -> None:
    global SERVER
    import uvicorn
    global POWER_GUARD_THREAD
    threading.Thread(target=_b2_session_reaper, daemon=True, name="b2-session-reaper").start()
    threading.Thread(target=_browser_client_watchdog, daemon=True, name="browser-client-watchdog").start()
    POWER_GUARD_THREAD = threading.Thread(target=_power_activity_guard, daemon=True, name="windows-power-activity-guard")
    POWER_GUARD_THREAD.start()
    configured_port = os.environ.get("PPA_PORT", "").strip()
    try:
        port = int(configured_port) if configured_port else _free_port()
        if not 1 <= port <= 65535:
            raise ValueError("PPA_PORT is outside the valid TCP port range")
    except ValueError:
        port = _free_port()
    url = f"http://127.0.0.1:{port}/"
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    SERVER = uvicorn.Server(config)
    # The Go bootstrapper provides its own early-starting native window and
    # passes this flag so this backend does not create a second WebView.
    if os.environ.get("PPA_SUPPRESS_BROWSER") == "1":
        SERVER.run()
    else:
        _run_native_desktop_window(SERVER, url)


if __name__ == "__main__":
    main()
