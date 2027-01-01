"""Static security policy for the IDE release workflow."""
from pathlib import Path


WORKFLOW = Path(__file__).parents[1] / ".github/workflows/ide-release.yml"
APPIMAGETOOL_SHA256 = "ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"


def _workflow_source() -> str:
    return WORKFLOW.read_text()


def test_appimagetool_is_pinned_and_verified_before_execution():
    source = _workflow_source()
    strict_shell = "set -euo pipefail"
    pinned_download = (
        "https://github.com/AppImage/appimagetool/releases/download/1.9.1/"
        "appimagetool-x86_64.AppImage"
    )
    downloaded_tool = '--output "$RUNNER_TEMP/appimagetool-x86_64.AppImage"'
    checksum = (
        f'echo "{APPIMAGETOOL_SHA256}  $RUNNER_TEMP/appimagetool-x86_64.AppImage" '
        "| sha256sum --check --status"
    )
    make_executable = 'chmod 0755 "$RUNNER_TEMP/appimagetool-x86_64.AppImage"'
    execution = '--appimagetool "$RUNNER_TEMP/appimagetool-x86_64.AppImage"'

    assert "releases/download/continuous/appimagetool-x86_64.AppImage" not in source
    boundaries = (
        strict_shell,
        pinned_download,
        downloaded_tool,
        checksum,
        make_executable,
        execution,
    )
    assert [source.index(boundary) for boundary in boundaries] == sorted(
        source.index(boundary) for boundary in boundaries
    )


def test_only_publish_job_has_release_write_permission():
    source = _workflow_source()
    packages = WORKFLOW.with_name("packages.yml").read_text()
    build_jobs, publish_job = packages.split("  publish-release:\n", maxsplit=1)
    build_jobs += source
    assert "workflow_call:" in source
    assert "github.event_name == 'push' && github.ref_type == 'tag'" in publish_job
    assert "needs: [bundle, checks, ide-tests]" in publish_job
    assert "flags=(--prerelease --latest=false)" in publish_job
    assert "flags=(--draft)" in publish_job
    assert "--clobber" not in publish_job
    assert "--require-approved" in build_jobs
    assert "pull_request:\n  push:" in packages
    linux_job = build_jobs.split("  build-linux:\n", maxsplit=1)[1].split(
        "\n  build-windows:", maxsplit=1
    )[0]

    assert "permissions:\n  contents: read" in build_jobs
    assert "contents: write" not in build_jobs
    assert "persist-credentials: false" in linux_job
    assert "permissions:\n      contents: write" in publish_job
    assert "GH_REPO: ${{ github.repository }}" in publish_job


def test_native_packages_start_qt_before_upload():
    # --help succeeds even when Qt cannot load the bundled libglib.
    source = _workflow_source()
    assert "runs-on: ubuntu-22.04" in source
    for platform in ("linux", "windows", "macos"):
        job = source.split(f"  build-{platform}:\n")[1].split("uses: actions/upload-artifact")[0]
        assert "--ui-check" in job


def test_browser_is_installed_in_ci_and_all_desktop_builds():
    ci = WORKFLOW.with_name("ide-ci.yml").read_text()
    assert ".[dev,ui,browser]" in ci
    assert "from PySide6.QtWebEngineWidgets import QWebEngineView" in ci
    for platform in ("linux", "windows", "macos"):
        job = _workflow_source().split(f"  build-{platform}:\n")[1].split("uses: actions/upload-artifact")[0]
        assert ".[ui,browser]" in job
