from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = (ROOT / "launcher" / "launcher.go").read_text(encoding="utf-8")
HELPER = (ROOT / "scripts" / "Apply-Desktop-Update.ps1").read_text(encoding="utf-8-sig")
WORKFLOW = (ROOT / ".github" / "workflows" / "release-windows.yml").read_text(encoding="utf-8")
APP = (ROOT / "app.py").read_text(encoding="utf-8")
JS = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")


def test_auto_update_defaults_off_until_github_release_workflow_configures_repo():
    config = json.loads((ROOT / "launcher" / "update-config.json").read_text(encoding="utf-8"))
    assert config["enabled"] is False
    assert config["repository"] == ""
    assert config["asset_name"] == "PressPlayAnimeMediaStudio.exe"
    assert config["check_interval_hours"] >= 1


def test_launcher_checks_latest_stable_release_and_compares_semantic_versions():
    assert '"/releases/latest"' in LAUNCHER
    assert "isNewerSemanticVersion(release.TagName, appVersion)" in LAUNCHER
    assert 'json:"prerelease"' in LAUNCHER
    assert 'json:"draft"' in LAUNCHER


def test_launcher_requires_github_sha256_digest_and_verifies_download():
    assert 'json:"digest"' in LAUNCHER
    assert '"sha256:"' in LAUNCHER
    assert "SHA-256 verification" in LAUNCHER
    assert "selected.Size" in LAUNCHER
    assert "limitedBody := io.LimitReader(resp.Body, selected.Size)" in LAUNCHER
    assert "limitedBody.Read(buf)" in LAUNCHER
    assert "waiting for a final HTTP EOF" in LAUNCHER
    assert "Checking the saved executable on disk" in LAUNCHER
    assert "stagedPath := tempPath" in LAUNCHER
    assert "os.Rename(tempPath, stagedPath)" not in LAUNCHER


def test_every_startup_checks_before_starting_the_fastapi_main_app():
    setup = LAUNCHER.split("func setupAndLaunch", 1)[1].split("func main", 1)[0]
    assert "checkAndStageDesktopUpdate(dataDir, true)" in setup
    assert setup.index("checkAndStageDesktopUpdate(dataDir, true)") < setup.index("startMediaStudio(dataDir, pythonDir, statusURL)")
    assert "return true, nil" in setup
    assert "The currently installed app will open normally" in setup


def test_startup_and_manual_update_status_include_live_download_progress():
    assert '"/update/status"' in LAUNCHER
    assert '"/update/check"' in LAUNCHER
    assert "onProgress func(downloaded, total int64)" in LAUNCHER
    assert "setDesktopUpdateState(\"downloading\"" in LAUNCHER
    assert "formatBytes(downloaded)" in LAUNCHER
    assert '@app.get("/api/desktop-update")' in APP
    assert '@app.post("/api/desktop-update/check")' in APP
    assert "refreshDesktopUpdateStatus(true)" in JS
    assert 'id="desktopUpdateProgressTrack"' in HTML
    assert 'id="checkDesktopUpdates"' in HTML


def test_verified_update_is_staged_next_to_exe_then_installer_replaces_and_relaunches():
    assert "os.CreateTemp(exeDir" in LAUNCHER
    assert '"-ParentProcessId"' in LAUNCHER
    assert "pending-update.json" in LAUNCHER
    assert "Get-Process -Id $ParentProcessId -ErrorAction SilentlyContinue" in HELPER
    assert "Get-FileHash -LiteralPath $staged -Algorithm SHA256" in HELPER
    assert "Move-FileWithRetry -Source $target -Destination $backup" in HELPER
    assert "Move-FileWithRetry -Source $staged -Destination $target" in HELPER
    assert "Start-Process -FilePath $target -WorkingDirectory $targetDirectory" in HELPER
    assert "Restored the previous executable" in HELPER


def test_installer_has_visible_native_progress_window_for_swap_and_relaunch():
    assert "System.Windows.Forms.Form" in HELPER
    assert "System.Windows.Forms.ProgressBar" in HELPER
    assert "Application]::Run($form)" in HELPER
    for step in ("Waiting for PressPlayAnime to close", "Verifying the downloaded application", "Backing up the current version", "Installing the new version", "Update installed — restarting"):
        assert step in HELPER


def test_installer_releases_and_disposes_update_mutex_before_relaunch():
    # The new launcher checks OpenMutex at startup. Leaving the handle open
    # during Start-Process makes the replacement launcher think installation
    # is still active and exit immediately.
    assert "function Close-UpdateMutex" in HELPER
    assert "$script:updateMutex.Dispose()" in HELPER
    launches = re.findall(
        r"Close-UpdateMutex\s*;?\s*Start-Process -FilePath \$target",
        HELPER,
    )
    assert len(launches) == 3
    assert "Local\\PressPlayAnimeMediaStudio_Update" in LAUNCHER


def test_manual_updates_do_not_replace_the_running_executable():
    manual = LAUNCHER.split("func startManualDesktopUpdateCheck", 1)[1].split("func startPendingDesktopUpdateAfterShutdown", 1)[0]
    shutdown = LAUNCHER.split("func startPendingDesktopUpdateAfterShutdown", 1)[1].split("func setupAndLaunch", 1)[0]
    assert "checkAndStageDesktopUpdate(dataDir, false)" in manual
    assert "startDesktopUpdateHelper" not in manual
    assert "startDesktopUpdateHelper(dataDir, pending.StagedPath" in shutdown
    assert "startPendingDesktopUpdateAfterShutdown(dataDir)" in LAUNCHER
    assert "installed after the shutdown screen confirms" in HTML


def test_picker_is_embedded_and_checked_before_backend_startup():
    assert "//go:embed all:payload" in LAUNCHER
    assert "windows_picker.py" in LAUNCHER
    assert (ROOT / "launcher" / "payload" / "windows_picker.py").is_file()
    assert (ROOT / "windows_picker.py").read_bytes() == (ROOT / "launcher" / "payload" / "windows_picker.py").read_bytes()
    assert "from windows_picker import PickerError, select_files, select_path" in APP


def test_release_workflow_injects_repository_and_publishes_expected_asset():
    assert 'tags:' in WORKFLOW and '"v*"' in WORKFLOW
    assert "repository = $env:GITHUB_REPOSITORY" in WORKFLOW
    assert "enabled = $true" in WORKFLOW
    assert "PressPlayAnimeMediaStudio.exe" in WORKFLOW
    assert "softprops/action-gh-release@v3" in WORKFLOW
    assert "actions/checkout@v7" in WORKFLOW
    assert "actions/setup-python@v7" in WORKFLOW


def test_build_injects_release_version_and_checks_picker_payload():
    build = (ROOT / "Build-Windows-EXE.bat").read_text(encoding="utf-8")
    assert "-X main.appVersion=%PPA_APP_VERSION%" in build
    assert 'copy /y VERSION "launcher\\payload\\VERSION"' in build
    assert 'launcher\\payload\\windows_picker.py' in build
    assert "if not defined CI pause" in build


def test_requirements_are_refreshed_when_release_changes_python_dependencies():
    assert ".ppa-requirements-sha256" in LAUNCHER
    assert "application's Python dependencies could not be installed" in LAUNCHER


def test_update_helper_verifies_parent_executable_and_retries_transient_file_locks():
    assert "function Move-FileWithRetry" in HELPER
    assert "[System.IO.File]::Move($Source, $Destination)" in HELPER
    assert "$parent.Path" in HELPER
    assert "[System.StringComparison]::OrdinalIgnoreCase" in HELPER
    assert "taskkill.exe" in LAUNCHER


def test_release_version_is_aligned_across_launcher_and_source_payload():
    assert (ROOT / "VERSION").read_text(encoding="utf-8").strip() == "0.7.12"
    assert (ROOT / "launcher" / "payload" / "VERSION").read_text(encoding="utf-8").strip() == "0.7.12"
    assert 'var appVersion = "0.7.12"' in LAUNCHER
