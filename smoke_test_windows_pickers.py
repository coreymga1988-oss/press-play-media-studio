from __future__ import annotations

import os
import sys
from pathlib import Path

from windows_picker import PickerError, select_files, select_path


def main() -> int:
    if os.name != "nt":
        print("Run this smoke test on Windows; the native Windows Explorer dialog is not available on this OS.")
        return 2

    checks = [
        ("folder", lambda: select_path("folder")),
        ("video file", lambda: select_path("video")),
        ("executable file", lambda: select_path("executable")),
        ("multiple audio files (Esc/Cancel is allowed)", lambda: select_files("audio")),
        ("multiple subtitle files (Esc/Cancel is allowed)", lambda: select_files("subtitle")),
    ]
    print("This test opens the same Windows Explorer-style dialog in each mode.")
    print("Choose an item or press Cancel to continue to the next mode.\n")
    try:
        for label, open_dialog in checks:
            print(f"Opening {label} picker...")
            result = open_dialog()
            if isinstance(result, list):
                for item in result:
                    if not Path(item).is_absolute() or not Path(item).is_file():
                        raise PickerError(f"Returned audio/subtitle path is not an absolute existing file: {item!r}")
                print(f"  OK: {len(result)} absolute file path(s) returned")
            elif result:
                path = Path(result)
                valid = path.is_dir() if label == "folder" else path.is_file()
                if not path.is_absolute() or not valid:
                    raise PickerError(f"Returned {label} path is not absolute or does not exist: {result!r}")
                print(f"  OK: {path}")
            else:
                print("  Cancelled (normal)")
        print("\nAll picker modes opened and returned valid filesystem paths.")
        return 0
    except Exception as exc:
        print(f"\nPICKER SMOKE TEST FAILED: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
