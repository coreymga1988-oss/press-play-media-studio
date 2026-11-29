from __future__ import annotations

import importlib.util
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'Build-Windows-Icon.py'


def load_builder():
    spec = importlib.util.spec_from_file_location('windows_icon_builder', SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_icon_source_has_multiple_windows_sizes():
    builder = load_builder()
    icons = builder.parse_ico((ROOT / 'assets' / 'logo.ico').read_bytes())
    sizes = {(item['width'] or 256, item['height'] or 256) for item in icons}
    assert {(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)} <= sizes


def test_coff_resource_object_contains_amd64_icon_resources():
    builder = load_builder()
    data = builder.build_resource_object((ROOT / 'assets' / 'logo.ico').read_bytes())
    machine, sections = struct.unpack_from('<HH', data, 0)
    assert machine == builder.COFF_MACHINE_AMD64
    assert sections == 1
    section = struct.unpack_from('<8sIIIIIIHHI', data, 20)
    assert section[0].rstrip(b'\0') == b'.rsrc'
    assert section[7] >= 2  # one data relocation per image plus the grouped icon


def test_runtime_web_payload_has_logo_and_matching_styles():
    for name in ('index.html', 'styles.css', 'logo.png', 'logo.ico'):
        source = ROOT / 'web' / name
        embedded = ROOT / 'launcher' / 'payload' / 'web' / name
        assert source.exists() and embedded.exists()
        assert source.read_bytes() == embedded.read_bytes()
    html = (ROOT / 'web' / 'index.html').read_text(encoding='utf-8')
    css = (ROOT / 'web' / 'styles.css').read_text(encoding='utf-8')
    assert '/static/logo.png' in html
    assert '/static/logo.ico' in html
    assert 'Bebas+Neue' in css and 'DM+Sans' in css and 'Orbitron' in css
    assert '--ppa-glow' in css and '#27df82' in css


def test_windows_build_embeds_icon_in_both_desktop_executables():
    build = (ROOT / 'Build-Windows-EXE.bat').read_text(encoding='utf-8')
    assert 'set \"APP_ICON=%CD%\\assets\\logo.ico\"' in build
    assert 'if not exist \"%APP_ICON%\"' in build
    assert '--icon \"%APP_ICON%\"' in build
    assert 'Build-Windows-Icon.py --ico \"%APP_ICON%\"' in build
    assert 'Build-Windows-Icon.py' in build
    assert 'build -trimpath' in build and '-o ..\\PressPlayAnimeMediaStudio.exe .' in build
    assert (ROOT / 'launcher' / 'go.mod').exists()
