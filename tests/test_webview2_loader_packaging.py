"""The WebView2 loader must ship beside the WebView2 assemblies.

Under Wine/Proton, Wine's .NET (Mono) does not probe pywebview's
runtimes\\win-x64\\native folder, so without a second copy of
WebView2Loader.dll next to Microsoft.Web.WebView2.Core.dll pywebview logs
a DllNotFoundException and Wingman opens a blank window. Windows never
shows the problem, so nothing but a test reading the packaging catches a
removal. Asserted on source because the frozen build only runs in CI.
"""

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_the_spec_collects_the_loader_beside_the_webview2_assemblies():
    spec = (ROOT / "packaging" / "uploader.spec").read_text(encoding="utf-8")
    assert '"runtimes" / "win-x64" / "native" / "WebView2Loader.dll"' in spec
    entry = spec.split('"WebView2Loader.dll"', 1)[1]
    assert entry.lstrip(" \n),").startswith('"webview/lib"')


def test_the_build_asserts_the_loader_landed():
    path = ROOT / ".github" / "actions" / "build-installer" / "action.yml"
    action = path.read_text(encoding="utf-8")
    assert r"dist\Wingman\_internal\webview\lib\WebView2Loader.dll" in action
