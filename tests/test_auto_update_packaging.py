from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = (ROOT / "launcher" / "launcher.go").read_text(encoding="utf-8")
HELPER = (ROOT / "scripts" / "Apply-Desktop-Update.ps1").read_text(encoding="utf-8-sig")
WORKFLOW = (ROOT / ".github" / "workflows" / "release-windows.yml").read_text(encoding="utf-8")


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
    assert "io.LimitReader" in LAUNCHER


def test_updater_stages_beside_exe_and_waits_for_parent_to_exit_before_swap():
    assert "os.CreateTemp(exeDir" in LAUNCHER
    assert '"-ParentProcessId"' in LAUNCHER
    assert "while (Get-Process -Id $ParentProcessId" in HELPER
    assert "Move-Item -LiteralPath $target -Destination $backup" in HELPER
    assert "Move-Item -LiteralPath $staged -Destination $target" in HELPER
    assert "Restored the previous executable" in HELPER


def test_pending_update_can_resume_after_shutdown_or_forced_exit():
    assert "pending-update.json" in LAUNCHER
    assert "applyPendingDesktopUpdate(dataDir)" in LAUNCHER
    assert "-RestartAfterUpdate" in LAUNCHER
    assert "RestartAfterUpdate" in HELPER


def test_release_workflow_injects_repository_and_publishes_expected_asset():
    assert 'tags:' in WORKFLOW and '"v*"' in WORKFLOW
    assert "repository = $env:GITHUB_REPOSITORY" in WORKFLOW
    assert "enabled = $true" in WORKFLOW
    assert "PressPlayAnimeMediaStudio.exe" in WORKFLOW
    assert "softprops/action-gh-release@v3" in WORKFLOW
    assert "actions/checkout@v7" in WORKFLOW
    assert "actions/setup-python@v7" in WORKFLOW


def test_build_injects_release_version_and_does_not_pause_in_ci():
    build = (ROOT / "Build-Windows-EXE.bat").read_text(encoding="utf-8")
    assert "-X main.appVersion=%PPA_APP_VERSION%" in build
    assert "if not defined CI pause" in build


def test_requirements_are_refreshed_when_release_changes_python_dependencies():
    assert ".ppa-requirements-sha256" in LAUNCHER
    assert "application's Python dependencies could not be installed" in LAUNCHER
