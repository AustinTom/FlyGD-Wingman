"""Check a locally built dist/Wingman the way the CI build action does.

.github/actions/build-installer/action.yml asserts, after PyInstaller, that
every file the frozen app loads by path actually landed -- PyInstaller exits
0 when a datas entry silently fails to collect. Those checks are PowerShell
on a Windows runner; this is the same set for a bundle built under Wine by
linux/scripts/build-windows.sh, run with the Linux checkout's environment:

    uv run --no-sync --group build python linux/scripts/verify_bundle.py DIST

The web-asset and licence-file lists are read from action.yml itself, so
adding a file to CI's check adds it here too.
"""

import re
import sys
from importlib.metadata import distribution
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ACTION = ROOT / ".github" / "actions" / "build-installer" / "action.yml"

failures = []


def check(condition, message):
    if not condition:
        failures.append(message)


def action_list(after: str) -> list[str]:
    """The quoted names in the `@(...)` that follows `after` in action.yml."""
    text = ACTION.read_text(encoding="utf-8")
    start = text.index(after)
    body = text[start : text.index(")) {", start)]
    return re.findall(r'"([^"]+)"', body)


def main(dist: Path) -> int:
    internal = dist / "_internal"
    if not (dist / "Wingman.exe").is_file():
        print(f"FAIL: Wingman.exe missing from {dist}")
        return 1

    bin_dir = internal / "bin"
    for exe in (
        "ffmpeg.exe",
        "ffprobe.exe",
        "wingman-settings-codec.exe",
        "AutoHotkeyU64.exe",
        "wingman-mirror.exe",
    ):
        check((bin_dir / exe).is_file(), f"{exe} missing from {bin_dir}")
    check((bin_dir / "_internal").is_dir(), "wingman-mirror runtime tree missing")

    check(
        (internal / "assets" / "fonts" / "Inter-Regular.ttf").is_file(),
        "preview label font Inter-Regular.ttf missing",
    )
    for asset in action_list("foreach ($asset in @("):
        check((internal / "web" / asset).is_file(), f"web/{asset} missing")
    check(
        (internal / "webview" / "lib" / "WebView2Loader.dll").is_file(),
        "WebView2Loader.dll missing beside the WebView2 assemblies (blank under Wine)",
    )
    check(
        (internal / "engine" / "eve_bookmarks.ahk").is_file(),
        "bookmark engine script missing",
    )
    check((internal / "app.ico").is_file(), "app.ico missing")
    for notice in action_list("foreach ($file in @("):
        check((internal / notice).is_file(), f"licence file {notice} missing")

    check_yaml(dist, internal)
    check_presets(internal)

    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print(f"OK: {dist} passed every bundle check")
    return 0


def check_yaml(dist: Path, internal: Path) -> None:
    import yaml
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(dist / "Wingman.exe"))
    modules = archive.open_embedded_archive("PYZ.pyz").toc
    required = {
        "wingman.evesettings.overview_yaml",
        "yaml",
        "yaml.loader",
        "yaml.events",
        "yaml.constructor",
        "yaml.cyaml",
    }
    missing = required - modules.keys()
    check(not missing, f"setup YAML modules missing from archive: {sorted(missing)}")
    # Windows' extension is a .pyd; the Linux environment running this has
    # a .so, so look for the Windows one by stem rather than by filename.
    check(
        any((internal / "yaml").glob("_yaml*.pyd")),
        "PyYAML C extension missing from the bundle",
    )
    notices = (internal / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
    section = notices.split("## PyYAML\n", 1)[1].split("\n## ", 1)[0]
    check(
        f"Version: {yaml.__version__}" in section,
        "bundled PyYAML notice version differs",
    )
    package = distribution("PyYAML")
    licence = next(f for f in package.files if str(f).endswith("/licenses/LICENSE"))
    text = package.locate_file(licence).read_text(encoding="utf-8").strip()
    check(text in section, "bundled PyYAML licence text is incomplete")


def check_presets(internal: Path) -> None:
    from wingman import paths
    from wingman.evesettings import setup_catalog

    source = paths.setup_presets_dir()
    frozen = internal / "assets" / "setup-presets"
    entries = setup_catalog.list_entries()
    check(bool(entries), "setup preset inventory is empty")
    names = {"catalog.json"}
    for entry in entries:
        setup_catalog.read_entry(entry["id"], entry["revision"], entry["sha256"])
        names.add(f"{entry['id']}-r{entry['revision']}.json")
        names.update(item["license_file"] for item in entry["overview_sources"])
    for directory in (source, frozen):
        if not directory.is_dir():
            check(False, f"missing setup preset inventory: {directory}")
            return
        actual = {p.name for p in directory.iterdir()}
        check(actual == names, f"setup preset inventory differs at {directory}")
    for name in sorted(names):
        same = (source / name).read_bytes() == (frozen / name).read_bytes()
        check(same, f"setup preset bytes differ: {name}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: verify_bundle.py DIST_WINGMAN_DIR", file=sys.stderr)
        sys.exit(2)
    sys.exit(main(Path(sys.argv[1])))
