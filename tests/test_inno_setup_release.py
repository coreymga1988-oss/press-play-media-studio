from __future__ import annotations

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github" / "workflows" / "release-windows.yml").read_text(encoding="utf-8")
ISS_PATH = ROOT / "installer" / "PressPlayAnimeMediaStudio.iss"
ISS = ISS_PATH.read_text(encoding="utf-8")


def test_inno_setup_installer_is_user_scoped_and_keeps_app_data():
    assert "AppId={{7D08E647-8C2A-4BE6-A21C-C7CCBBF9D7A1}" in ISS
    assert "DefaultDirName={localappdata}\\Programs\\PressPlayAnime Media Studio" in ISS
    assert "PrivilegesRequired=lowest" in ISS
    assert 'Name: "{app}\\PressPlayAnimeMediaStudio_Data"; Flags: uninsneveruninstall' in ISS
    assert 'Source: "..\\PressPlayAnimeMediaStudio.exe"; DestDir: "{app}"; Flags: ignoreversion' in ISS


def test_inno_setup_installer_uses_tagged_version_icon_and_user_shortcuts():
    assert "AppVersion={#AppVersion}" in ISS
    assert "OutputBaseFilename=PressPlayAnimeMediaStudio-Setup-v{#AppVersion}" in ISS
    assert "SetupIconFile=..\\assets\\logo.ico" in ISS
    assert 'Name: "{autoprograms}\\{#MyAppName}"' in ISS
    assert 'Tasks: desktopicon' in ISS
    assert "CloseApplications=yes" in ISS


def test_inno_setup_installs_webview2_only_when_missing():
    assert "F3017226-FE2A-4295-8BDF-00C3A9A7E4C5" in ISS
    assert "IsWebView2RuntimeInstalled" in ISS
    assert "ExtractTemporaryFile('{#WebView2BootstrapperName}')" in ISS
    assert "'/silent /install'" in ISS
    assert "Flags: dontcopy noencryption" in ISS
    # Solid compression is enabled, so the temporary bootstrapper is first
    # in [Files] to avoid unpacking the much larger app payload before it.
    files_section = ISS.split("[Files]", 1)[1].split("[Icons]", 1)[0]
    assert files_section.index("resources\\{#WebView2BootstrapperName}") < files_section.index("PressPlayAnimeMediaStudio.exe")


def test_release_workflow_builds_and_publishes_installer_without_changing_updater_asset():
    assert 'choco install innosetup --version=6.7.1 --yes --no-progress' in WORKFLOW
    assert "INNO_SETUP_COMPILER" in WORKFLOW
    assert "installer\\resources\\MicrosoftEdgeWebview2Setup.exe" in WORKFLOW
    assert "Get-AuthenticodeSignature" in WORKFLOW
    assert '"/DAppVersion=$env:PPA_APP_VERSION"' in WORKFLOW
    assert "dist/installer/PressPlayAnimeMediaStudio-Setup-v${{ env.PPA_APP_VERSION }}.exe" in WORKFLOW
    assert "dist/installer/PressPlayAnimeMediaStudio-Setup-v${{ env.PPA_APP_VERSION }}.exe.sha256" in WORKFLOW
    # Keep the raw EXE name that the app's built-in updater already downloads.
    release_files = WORKFLOW.split("files: |", 1)[1]
    assert "PressPlayAnimeMediaStudio.exe" in release_files
    assert "PressPlayAnimeMediaStudio.exe.sha256" in release_files


def test_release_workflow_remains_tag_triggered_only():
    trigger = WORKFLOW.split("jobs:", 1)[0]
    assert re.search(r"push:\s*\n\s+tags:\s*\n\s+-\s+\"v\*\"", trigger)
    assert "branches:" not in trigger
    assert "workflow_dispatch:" not in trigger
