"""One consistent modern Windows Explorer-style picker for files and folders.

All modes use the Windows Common Item Dialog (IFileOpenDialog). Folder mode
sets FOS_PICKFOLDERS; track modes set FOS_ALLOWMULTISELECT. The dialog itself,
its navigation UI, and its shell integration remain the same across Browse
buttons.

This module intentionally has no third-party dependencies and can be embedded
beside app.py by the existing Go payload extraction step.
"""
from __future__ import annotations

import ctypes
import os
import threading
import uuid
from dataclasses import dataclass
from typing import Sequence


# IFileOpenDialog CLSID / IID.
_CLSID_FILE_OPEN_DIALOG = "DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7"
_IID_FILE_OPEN_DIALOG = "D57C7288-D4AD-4768-BE02-9D969532D960"
_IID_SHELL_ITEM = "43826D1E-E718-42EE-BC55-A1E261C37BFE"

# FILEOPENDIALOGOPTIONS (shobjidl_core.h).
_FOS_NOCHANGEDIR = 0x00000008
_FOS_PICKFOLDERS = 0x00000020
_FOS_FORCEFILESYSTEM = 0x00000040
_FOS_ALLOWMULTISELECT = 0x00000200
_FOS_PATHMUSTEXIST = 0x00000800
_FOS_FILEMUSTEXIST = 0x00001000

# SIGDN_FILESYSPATH.
_SIGDN_FILESYSPATH = 0x80058000

# HRESULT_FROM_WIN32(ERROR_CANCELLED).
_HRESULT_CANCELLED = 0x800704C7
_CLSCTX_INPROC_SERVER = 0x00000001
_COINIT_APARTMENTTHREADED = 0x00000002


class PickerError(RuntimeError):
    """A native Windows picker failed to open or return a filesystem path."""


@dataclass(frozen=True)
class PickerSettings:
    title: str
    filters: tuple[tuple[str, str], ...]
    options: int


_VIDEO_FILTERS = (
    ("Video files", "*.mkv;*.mp4;*.mov;*.m4v;*.avi;*.ts;*.webm;*.wmv;*.mpg;*.mpeg"),
    ("All files", "*.*"),
)
_EXECUTABLE_FILTERS = (
    ("Windows executables and scripts", "*.exe;*.cmd;*.bat"),
    ("All files", "*.*"),
)
_AUDIO_FILTERS = (
    ("Audio files", "*.m4a;*.aac;*.mp3;*.wav;*.flac;*.ogg;*.opus;*.mka;*.mp4;*.mkv;*.mov;*.ac3;*.eac3;*.dts;*.aiff;*.aif;*.wma;*.caf;*.amr"),
    ("All files", "*.*"),
)
_SUBTITLE_FILTERS = (
    ("Text subtitle files", "*.srt;*.ass;*.ssa;*.vtt"),
    ("All files", "*.*"),
)
_ASS_SUBTITLE_FILTERS = (
    ("Advanced SubStation Alpha subtitles", "*.ass;*.ssa"),
    ("All files", "*.*"),
)


def picker_settings(kind: str, *, multi_select: bool = False) -> PickerSettings:
    """Return the title, filters, and flags for a Browse operation.

    This pure helper is also used by cross-platform tests to verify that every
    Browse route maps onto the same IFileOpenDialog with only mode flags changed.
    """
    if kind == "folder":
        if multi_select:
            raise ValueError("Folder multi-selection is not supported.")
        return PickerSettings(
            title="Choose a folder",
            filters=(),
            options=(
                _FOS_PICKFOLDERS
                | _FOS_FORCEFILESYSTEM
                | _FOS_PATHMUSTEXIST
                | _FOS_NOCHANGEDIR
            ),
        )

    if kind == "video":
        if multi_select:
            raise ValueError("Video selection is single-file only.")
        title, filters = "Choose a source video", _VIDEO_FILTERS
    elif kind == "executable":
        if multi_select:
            raise ValueError("Executable selection is single-file only.")
        title, filters = "Choose an executable", _EXECUTABLE_FILTERS
    elif kind == "audio":
        if not multi_select:
            raise ValueError("External audio selection must use multi-select mode.")
        title, filters = "Choose external audio track(s)", _AUDIO_FILTERS
    elif kind == "subtitle":
        if not multi_select:
            raise ValueError("External subtitle selection must use multi-select mode.")
        title, filters = "Choose external subtitle file(s)", _SUBTITLE_FILTERS
    elif kind == "ass-subtitle":
        if multi_select:
            raise ValueError("Episode ASS/SSA subtitle selection is single-file only.")
        title, filters = "Choose an episode ASS/SSA subtitle", _ASS_SUBTITLE_FILTERS
    else:
        raise ValueError("Unknown Windows picker type.")

    options = _FOS_FORCEFILESYSTEM | _FOS_PATHMUSTEXIST | _FOS_FILEMUSTEXIST | _FOS_NOCHANGEDIR
    if multi_select:
        options |= _FOS_ALLOWMULTISELECT
    return PickerSettings(title=title, filters=filters, options=options)


def resolve_initial_location(
    kind: str, initial_path: str | None, *, multi_select: bool = False
) -> tuple[str | None, str | None]:
    """Return an existing folder and optional filename for the native dialog.

    Existing folder values open directly in that folder. Existing file values
    open in the file's parent folder and prefill the filename for single-file
    modes. A not-yet-created path walks upward to the nearest existing folder,
    which makes it possible to browse from a typed future output directory.
    """
    if kind not in {"folder", "video", "executable", "audio", "subtitle", "ass-subtitle"}:
        raise ValueError("Unknown Windows picker type.")
    if initial_path is None:
        return None, None
    raw = str(initial_path).strip()
    if not raw:
        return None, None
    if len(raw) > 32768 or "\x00" in raw:
        raise PickerError("The starting path is invalid or too long.")

    expanded = os.path.expandvars(os.path.expanduser(raw))
    candidate = os.path.normpath(os.path.abspath(expanded))
    file_mode = kind in {"video", "executable", "audio", "subtitle", "ass-subtitle"}
    filename: str | None = None

    if os.path.isdir(candidate):
        folder = candidate
    elif os.path.isfile(candidate):
        folder = os.path.dirname(candidate)
        if file_mode and not multi_select:
            filename = os.path.basename(candidate)
    else:
        # If this is a file-mode entry, retain its leaf name while starting in
        # the nearest existing parent. Folder-mode entries start at the parent
        # of the not-yet-created folder rather than opening an invalid location.
        if file_mode:
            filename = os.path.basename(candidate) if not multi_select else None
            folder = os.path.dirname(candidate)
        else:
            folder = candidate
        while folder and not os.path.isdir(folder):
            parent = os.path.dirname(folder)
            if parent == folder:
                folder = ""
                break
            folder = parent

    if not folder or not os.path.isdir(folder):
        return None, None
    if multi_select:
        filename = None
    return os.path.normpath(folder), filename


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_string(cls, value: str) -> "_GUID":
        item = uuid.UUID(value)
        return cls(
            item.time_low,
            item.time_mid,
            item.time_hi_version,
            (ctypes.c_ubyte * 8).from_buffer_copy(item.bytes[8:]),
        )


class _COMDLG_FILTERSPEC(ctypes.Structure):
    _fields_ = [("pszName", ctypes.c_wchar_p), ("pszSpec", ctypes.c_wchar_p)]


def _hresult_value(value: int) -> int:
    return ctypes.c_uint32(value).value


def _check_hresult(value: int, operation: str) -> None:
    if value < 0:
        raise PickerError(f"{operation} failed (HRESULT 0x{_hresult_value(value):08X}).")


def _com_method(interface: ctypes.c_void_p, index: int, restype, *argtypes):
    """Resolve a COM vtable entry using the Windows stdcall ABI."""
    vtable = ctypes.cast(
        interface, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
    ).contents
    address = vtable[index]
    prototype = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return prototype(address)


def _release(interface: ctypes.c_void_p | None) -> None:
    if interface:
        try:
            _com_method(interface, 2, ctypes.c_ulong)(interface)
        except Exception:
            pass


def _shell_item_path(item: ctypes.c_void_p, ole32) -> str:
    path_pointer = ctypes.c_void_p()
    get_display_name = _com_method(
        item,
        5,  # IShellItem::GetDisplayName
        ctypes.c_long,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
    )
    result = get_display_name(item, _SIGDN_FILESYSPATH, ctypes.byref(path_pointer))
    _check_hresult(result, "Reading the selected Windows path")
    if not path_pointer.value:
        raise PickerError("Windows returned an empty path for the selected item.")
    try:
        path = ctypes.wstring_at(path_pointer.value)
    finally:
        ole32.CoTaskMemFree(path_pointer)
    if not path:
        raise PickerError("Windows returned an empty path for the selected item.")
    # SIGDN_FILESYSPATH is documented as a filesystem path. Enforce that
    # contract before returning values to the web UI or encoder.
    path = os.path.normpath(path)
    if not os.path.isabs(path):
        raise PickerError("Windows returned a non-absolute path for the selected item.")
    return path


def _create_shell_item_for_path(path: str, ole32, shell32) -> ctypes.c_void_p:
    """Create an IShellItem for an existing filesystem directory."""
    shell_item = ctypes.c_void_p()
    shell32.SHCreateItemFromParsingName.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    shell32.SHCreateItemFromParsingName.restype = ctypes.c_long
    shell_item_iid = _GUID.from_string(_IID_SHELL_ITEM)
    result = shell32.SHCreateItemFromParsingName(
        path, None, ctypes.byref(shell_item_iid), ctypes.byref(shell_item)
    )
    _check_hresult(result, f"Preparing the starting folder {path}")
    if not shell_item.value:
        raise PickerError(f"Windows could not open the starting folder: {path}")
    return shell_item


def _show_file_open_dialog(
    kind: str, *, multi_select: bool, initial_path: str | None = None
) -> list[str]:
    if os.name != "nt":
        raise PickerError("Native Windows file browsing is available only in the Windows build.")

    settings = picker_settings(kind, multi_select=multi_select)
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = ctypes.c_void_p

    initialized = False
    dialog = ctypes.c_void_p()
    shell_item = ctypes.c_void_p()
    start_folder_item = ctypes.c_void_p()
    shell_array = ctypes.c_void_p()
    item_pointers: list[ctypes.c_void_p] = []
    try:
        init_result = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
        _check_hresult(init_result, "Initializing the Windows picker COM apartment")
        initialized = True

        class_id = _GUID.from_string(_CLSID_FILE_OPEN_DIALOG)
        interface_id = _GUID.from_string(_IID_FILE_OPEN_DIALOG)
        result = ole32.CoCreateInstance(
            ctypes.byref(class_id),
            None,
            _CLSCTX_INPROC_SERVER,
            ctypes.byref(interface_id),
            ctypes.byref(dialog),
        )
        _check_hresult(result, "Creating the Windows Explorer picker")
        if not dialog.value:
            raise PickerError("Windows did not create the file picker window.")

        get_options = _com_method(
            dialog, 10, ctypes.c_long, ctypes.POINTER(ctypes.c_uint32)
        )  # IFileDialog::GetOptions
        current_options = ctypes.c_uint32()
        _check_hresult(
            get_options(dialog, ctypes.byref(current_options)),
            "Reading the Windows picker's default options",
        )
        set_options = _com_method(
            dialog, 9, ctypes.c_long, ctypes.c_uint32
        )  # IFileDialog::SetOptions
        _check_hresult(
            set_options(dialog, current_options.value | settings.options),
            "Configuring the Windows picker",
        )

        set_title = _com_method(
            dialog, 17, ctypes.c_long, ctypes.c_wchar_p
        )  # IFileDialog::SetTitle
        _check_hresult(set_title(dialog, settings.title), "Setting the Windows picker title")

        filter_array = None
        if settings.filters:
            filter_array = (_COMDLG_FILTERSPEC * len(settings.filters))(
                *(_COMDLG_FILTERSPEC(name, pattern) for name, pattern in settings.filters)
            )
            set_file_types = _com_method(
                dialog,
                4,
                ctypes.c_long,
                ctypes.c_uint,
                ctypes.POINTER(_COMDLG_FILTERSPEC),
            )  # IFileDialog::SetFileTypes
            _check_hresult(
                set_file_types(dialog, len(settings.filters), filter_array),
                "Setting the Windows picker file filters",
            )
            set_type_index = _com_method(
                dialog, 5, ctypes.c_long, ctypes.c_uint
            )  # IFileDialog::SetFileTypeIndex
            _check_hresult(set_type_index(dialog, 1), "Selecting the default file filter")

        start_folder, start_filename = resolve_initial_location(
            kind, initial_path, multi_select=multi_select
        )
        if start_folder:
            try:
                start_folder_item = _create_shell_item_for_path(start_folder, ole32, shell32)
                # IFileDialog::SetFolder is intentionally used when the field
                # supplies a real starting location. If it disappears or
                # becomes unavailable between path resolution and Show(),
                # fall back to the dialog's normal Windows location so Browse
                # still opens rather than failing altogether.
                set_folder = _com_method(
                    dialog, 12, ctypes.c_long, ctypes.c_void_p
                )  # IFileDialog::SetFolder
                _check_hresult(
                    set_folder(dialog, start_folder_item),
                    f"Opening the starting folder {start_folder}",
                )
                if start_filename and not multi_select:
                    set_file_name = _com_method(
                        dialog, 15, ctypes.c_long, ctypes.c_wchar_p
                    )  # IFileDialog::SetFileName
                    _check_hresult(
                        set_file_name(dialog, start_filename),
                        "Prefilling the current filename",
                    )
            except PickerError:
                _release(start_folder_item)
                start_folder_item = None
                # A stale/unavailable initial directory must not prevent the
                # native picker window from opening.

        show = _com_method(dialog, 3, ctypes.c_long, ctypes.c_void_p)  # IModalWindow::Show
        owner = user32.GetForegroundWindow()
        show_result = show(dialog, owner)
        if _hresult_value(show_result) == _HRESULT_CANCELLED:
            return []
        _check_hresult(show_result, "Opening the Windows Explorer picker")

        if multi_select:
            get_results = _com_method(
                dialog, 27, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p)
            )  # IFileOpenDialog::GetResults
            _check_hresult(
                get_results(dialog, ctypes.byref(shell_array)),
                "Reading the selected files",
            )
            get_count = _com_method(
                shell_array, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_uint)
            )  # IShellItemArray::GetCount
            count = ctypes.c_uint()
            _check_hresult(get_count(shell_array, ctypes.byref(count)), "Counting selected files")
            get_item_at = _com_method(
                shell_array, 8, ctypes.c_long, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)
            )  # IShellItemArray::GetItemAt
            paths: list[str] = []
            for index in range(count.value):
                item = ctypes.c_void_p()
                _check_hresult(
                    get_item_at(shell_array, index, ctypes.byref(item)),
                    "Reading a selected file",
                )
                item_pointers.append(item)
                paths.append(_shell_item_path(item, ole32))
            return paths

        get_result = _com_method(
            dialog, 20, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p)
        )  # IFileDialog::GetResult
        _check_hresult(get_result(dialog, ctypes.byref(shell_item)), "Reading the selected item")
        return [_shell_item_path(shell_item, ole32)]
    finally:
        for item in item_pointers:
            _release(item)
        _release(shell_item)
        _release(start_folder_item)
        _release(shell_array)
        _release(dialog)
        if initialized:
            ole32.CoUninitialize()


def _run_in_sta(
    kind: str, *, multi_select: bool, initial_path: str | None = None
) -> list[str]:
    """Run COM on a dedicated STA thread, independent of FastAPI worker state."""
    result: list[list[str]] = []
    failure: list[BaseException] = []

    def worker() -> None:
        try:
            result.append(
                _show_file_open_dialog(
                    kind, multi_select=multi_select, initial_path=initial_path
                )
            )
        except BaseException as exc:  # propagate the original COM failure to the API handler
            failure.append(exc)

    thread = threading.Thread(target=worker, name="pressplay-windows-file-picker", daemon=False)
    thread.start()
    thread.join()
    if failure:
        exc = failure[0]
        if isinstance(exc, PickerError):
            raise exc
        raise PickerError(f"The Windows Explorer picker failed: {type(exc).__name__}: {exc}") from exc
    return result[0] if result else []


def select_path(kind: str, initial_path: str | None = None) -> str:
    """Return one absolute selected path, or an empty string on cancel."""
    paths = _run_in_sta(kind, multi_select=False, initial_path=initial_path)
    if not paths:
        return ""
    selected = paths[0]
    if kind == "folder" and not os.path.isdir(selected):
        raise PickerError("The selected folder no longer exists or is not accessible.")
    if kind != "folder" and not os.path.isfile(selected):
        raise PickerError("The selected file no longer exists or is not accessible.")
    return os.path.normpath(os.path.abspath(selected))


def select_files(kind: str, initial_path: str | None = None) -> list[str]:
    """Return absolute external audio/subtitle paths, or an empty list on cancel."""
    paths = _run_in_sta(kind, multi_select=True, initial_path=initial_path)
    normalized: list[str] = []
    seen: set[str] = set()
    for path in paths:
        absolute = os.path.normpath(os.path.abspath(path))
        if not os.path.isfile(absolute):
            raise PickerError(f"A selected file no longer exists or is not accessible: {absolute}")
        key = os.path.normcase(absolute)
        if key not in seen:
            seen.add(key)
            normalized.append(absolute)
    return normalized
