"""Wine-only WebView2 workarounds: flags reach the options, Windows untouched.

The pythonnet subclass itself (patch_creation_properties) only runs on a
Windows/Wine Python with the CLR; it was verified under Proton. Here the
patch is injected, and the pure merge it relies on is tested directly.
"""

from wingman.ui import winecompat


class Event:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def fire(self):
        for handler in self.handlers:
            handler()


class Window:
    def __init__(self):
        self.events = type("Events", (), {})()
        self.events.loaded = Event()
        self.evaluated = []

    def evaluate_js(self, script):
        self.evaluated.append(script)


def test_windows_is_untouched():
    calls = []
    window = Window()
    installed = winecompat.install(
        window, under_wine=False, environ={}, patch=calls.append
    )
    assert installed is False
    assert calls == []
    assert window.events.loaded.handlers == []


def test_under_wine_the_gpu_flag_is_patched_in():
    calls = []
    assert winecompat.install(Window(), under_wine=True, environ={}, patch=calls.append)
    assert calls == ["--disable-gpu"]


def test_a_failing_patch_never_stops_the_window():
    def boom(args):
        raise RuntimeError("no CLR")

    assert winecompat.install(Window(), under_wine=True, environ={}, patch=boom)


def test_pywebviews_plus_equals_does_not_repeat_the_flags():
    # pywebview: ABA = "--disable-features=..."; ABA += " --allow-file-..."
    first = winecompat.merge_args(
        "--disable-features=ElasticOverscroll", "--disable-gpu"
    )
    second = winecompat.merge_args(
        first + " --allow-file-access-from-files", "--disable-gpu"
    )
    assert second == (
        "--disable-features=ElasticOverscroll --disable-gpu "
        "--allow-file-access-from-files"
    )
    assert winecompat.merge_args(None, "--disable-gpu") == "--disable-gpu"


def test_extra_args_come_from_the_environment():
    env = {"WINGMAN_UI_TRACE": "1", "WINGMAN_WEBVIEW2_ARGS": "--in-process-gpu"}
    assert winecompat.browser_args(env) == "--disable-gpu --in-process-gpu"


class ClosingWindow(Window):
    """Accepts the trace script, then behaves like a window that closed."""

    def evaluate_js(self, script):
        if self.evaluated:
            raise RuntimeError("window destroyed")
        self.evaluated.append(script)


def test_trace_script_is_injected_only_when_asked():
    window = Window()
    winecompat.install(window, under_wine=True, environ={}, patch=lambda a: True)
    assert window.events.loaded.handlers == []

    traced = ClosingWindow()
    winecompat.install(
        traced, under_wine=True, environ={"WINGMAN_UI_TRACE": "1"}, patch=lambda a: True
    )
    traced.events.loaded.fire()
    assert traced.evaluated == [winecompat.TRACE_JS]


def test_drained_trace_lines_land_in_the_log(caplog):
    class Page:
        def evaluate_js(self, script):
            assert script == winecompat.TRACE_DRAIN_JS
            return '["WMTRACE 5ms click btn=0", "WMTRACE 6ms click btn=0"]'

    with caplog.at_level("INFO", logger="wingman.ui.winecompat"):
        winecompat.drain_trace(Page(), once=True)
    assert [r.getMessage() for r in caplog.records] == [
        "WMTRACE 5ms click btn=0",
        "WMTRACE 6ms click btn=0",
    ]


def test_draining_stops_when_the_window_is_gone():
    class Gone:
        def evaluate_js(self, script):
            raise RuntimeError("window destroyed")

    winecompat.drain_trace(Gone(), wait=lambda s: None)  # returns, no loop
