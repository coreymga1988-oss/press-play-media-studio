from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import app
import windows_picker

ROOT = Path(__file__).resolve().parents[1]


def test_private_embedded_python_path_includes_the_extracted_app_directory():
    """The python313._pth runtime path does not include the app directory by default."""
    app_dir = str(Path(app.__file__).resolve().parent)

    # Model the exact restricted path used by the Windows embeddable runtime:
    # its own stdlib ZIP, executable directory, and private site-packages only.
    with patch.object(app.sys, "path", ["python313.zip", ".", "Lib\\site-packages"]):
        assert app._ensure_app_module_dir_on_path() == app_dir
        assert app.sys.path[0] == app_dir


def test_backend_imports_the_real_native_picker_at_startup():
    assert app.PickerError is windows_picker.PickerError
    assert app.select_path is windows_picker.select_path
    assert app.select_files is windows_picker.select_files
    assert Path(app.APP_MODULE_DIR, "windows_picker.py").is_file()


def test_extracted_backend_and_picker_sources_match_the_root_sources():
    assert (ROOT / "app.py").read_bytes() == (ROOT / "launcher" / "payload" / "app.py").read_bytes()
    assert (ROOT / "windows_picker.py").read_bytes() == (ROOT / "launcher" / "payload" / "windows_picker.py").read_bytes()
