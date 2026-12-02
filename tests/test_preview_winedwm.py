"""The Wine thumbnail backend: DWM semantics in, helper protocol out.

Everything Windows-specific is faked: the window queries are a plain
object and the helper is either a recording link or a real localhost
socket speaking the helper's greeting. What matters here is that the
call sites' ctypes arguments are read the way DWM reads them, that
absent flags keep earlier values, and that a helper which appears late
or restarts gets every live thumbnail replayed.
"""

import ctypes
import socket
import threading
from ctypes import wintypes

import pytest

from wingman.preview import thumbnail, win32, winedwm
from wingman.preview.geometry import Rect


class FakeQueries:
    def __init__(self, xids=None, geometry=(0, 0, 800, 600)):
        self.xids = {1: 0x100, 2: 0x200} if xids is None else xids
        self.geometry = geometry

    def is_window(self, hwnd):
        return hwnd in self.xids

    def x11_window(self, hwnd):
        return self.xids.get(hwnd, 0)

    def client_geometry(self, hwnd):
        return self.geometry


class RecordingLink:
    def __init__(self, up=True):
        self.lines = []
        self.up = up
        self.on_connect = None

    @property
    def connected(self):
        return self.up

    def ensure(self):
        return self.up

    def send(self, line):
        if not self.up:
            return False
        self.lines.append(line)
        return True

    def close(self):
        self.up = False


class FakeReal:
    def DwmGetWindowAttribute(self, *args):
        return "real"


class FakeLibs:
    def __init__(self, dwm):
        self.dwmapi = dwm


def make(queries=None, link=None):
    link = link or RecordingLink()
    dwm = winedwm.WineDwm(
        FakeReal(), queries or FakeQueries(), link, start_thread=False
    )
    return dwm, link


def register(dwm, dest=1, src=2):
    handle = wintypes.HANDLE()
    hr = dwm.DwmRegisterThumbnail(dest, src, ctypes.byref(handle))
    return hr, handle


def props(
    flags,
    dest=(0, 0, 0, 0),
    source=(0, 0, 0, 0),
    opacity=255,
    visible=True,
    client=True,
):
    p = win32.DWM_THUMBNAIL_PROPERTIES()
    p.dwFlags = flags
    p.rcDestination = wintypes.RECT(*dest)
    p.rcSource = wintypes.RECT(*source)
    p.opacity = opacity
    p.fVisible = visible
    p.fSourceClientAreaOnly = client
    return p


def upd_fields(line):
    verb, *rest = line.split()
    assert verb == "UPD"
    return [int(x) for x in rest]


# -- detection and wrapping ---------------------------------------------


def test_off_wine_wrap_returns_the_real_library():
    real = object()
    assert winedwm.wrap(real, environ={}, detect=lambda: False) is real


def test_the_mode_switch_disables_the_backend_even_under_wine():
    real = object()
    environ = {"WINGMAN_X11MIRROR": "0"}
    assert winedwm.wrap(real, environ=environ, detect=lambda: True) is real


@pytest.mark.skipif(hasattr(ctypes, "WinDLL"), reason="needs a platform without WinDLL")
def test_a_backend_that_cannot_be_built_keeps_the_real_library():
    # WindowQueries needs ctypes.WinDLL, which Linux lacks: the failure
    # must degrade to Wine's own dwmapi, never stop previews starting.
    real = object()
    assert winedwm.wrap(real, environ={"WINGMAN_X11MIRROR": "1"}) is real


def test_wine_detection_is_false_without_wine_get_version():
    class Ntdll:
        pass

    assert winedwm.running_under_wine(lambda name: Ntdll()) is False

    class WineNtdll:
        wine_get_version = object()

    assert winedwm.running_under_wine(lambda name: WineNtdll()) is True


def test_wine_detection_survives_a_missing_loader():
    def boom(name):
        raise OSError("no ntdll")

    assert winedwm.running_under_wine(boom) is False


# -- the dwmapi surface --------------------------------------------------


def test_other_dwmapi_functions_fall_through_to_wine():
    dwm, _ = make()
    assert dwm.DwmGetWindowAttribute(1, 2, None, 4) == "real"


def test_register_fills_the_out_handle_and_tells_the_helper():
    dwm, link = make()
    hr, handle = register(dwm)
    assert hr == winedwm.S_OK
    assert handle.value
    assert link.lines == [f"REG {handle.value} {0x100} {0x200}"]


def test_register_rejects_a_window_that_does_not_exist():
    dwm, link = make()
    hr, handle = register(dwm, dest=1, src=99)
    assert hr == winedwm.E_INVALIDARG
    assert not handle.value
    assert link.lines == []


def test_update_translates_edges_to_extents():
    dwm, link = make()
    _, handle = register(dwm)
    p = props(
        winedwm.TNP_RECTDESTINATION | winedwm.TNP_VISIBLE | winedwm.TNP_OPACITY,
        dest=(10, 20, 330, 200),
        opacity=200,
    )
    assert dwm.DwmUpdateThumbnailProperties(handle, ctypes.byref(p)) == winedwm.S_OK
    f = upd_fields(link.lines[-1])
    assert f[:7] == [handle.value, 1, 200, 10, 20, 320, 180]
    assert f[7] == 0  # no source rect: the whole source


def test_absent_flags_keep_earlier_values():
    dwm, link = make()
    _, handle = register(dwm)
    dwm.DwmUpdateThumbnailProperties(
        handle,
        ctypes.byref(
            props(
                winedwm.TNP_RECTDESTINATION
                | winedwm.TNP_OPACITY
                | winedwm.TNP_RECTSOURCE,
                dest=(0, 0, 100, 50),
                source=(5, 6, 105, 56),
                opacity=128,
            )
        ),
    )
    # Visibility only: destination, source and opacity must survive.
    dwm.DwmUpdateThumbnailProperties(
        handle, ctypes.byref(props(winedwm.TNP_VISIBLE, visible=False))
    )
    f = upd_fields(link.lines[-1])
    assert f[1:7] == [0, 128, 0, 0, 100, 50]
    assert f[7:12] == [1, 5, 6, 100, 50]


def test_client_area_geometry_is_sent_only_when_asked_for():
    dwm, link = make(FakeQueries(geometry=(8, 31, 1920, 1080)))
    _, handle = register(dwm)
    flags = winedwm.TNP_RECTDESTINATION | winedwm.TNP_SOURCECLIENTAREAONLY
    dwm.DwmUpdateThumbnailProperties(
        handle, ctypes.byref(props(flags, dest=(0, 0, 10, 10), client=True))
    )
    assert upd_fields(link.lines[-1])[12:] == [1, 8, 31, 1920, 1080]
    dwm.DwmUpdateThumbnailProperties(
        handle, ctypes.byref(props(flags, dest=(0, 0, 10, 10), client=False))
    )
    assert upd_fields(link.lines[-1])[12:] == [0, 0, 0, 0, 0]


def test_nothing_is_placed_before_a_destination_rect_exists():
    dwm, link = make()
    _, handle = register(dwm)
    dwm.DwmUpdateThumbnailProperties(handle, ctypes.byref(props(winedwm.TNP_OPACITY)))
    assert not [line for line in link.lines if line.startswith("UPD")]


def test_unknown_handles_answer_e_handle():
    dwm, _ = make()
    p = props(winedwm.TNP_VISIBLE)
    assert dwm.DwmUpdateThumbnailProperties(0x1234, ctypes.byref(p)) == winedwm.E_HANDLE
    assert dwm.DwmUnregisterThumbnail(0x1234) == winedwm.E_HANDLE


def test_unregister_tells_the_helper_once():
    dwm, link = make()
    _, handle = register(dwm)
    assert dwm.DwmUnregisterThumbnail(handle) == winedwm.S_OK
    assert dwm.DwmUnregisterThumbnail(handle) == winedwm.E_HANDLE
    assert link.lines[-1] == f"DEL {handle.value}"
    assert sum(line.startswith("DEL") for line in link.lines) == 1


def test_a_window_without_an_x11_id_yet_registers_on_first_update():
    """Wine creates the X window lazily; DWM would still have accepted the
    registration, and the preview must appear once the window exists."""
    queries = FakeQueries(xids={1: 0, 2: 0x200})
    dwm, link = make(queries)
    hr, handle = register(dwm)
    assert hr == winedwm.S_OK
    assert link.lines == []
    queries.xids[1] = 0x100
    dwm.DwmUpdateThumbnailProperties(
        handle, ctypes.byref(props(winedwm.TNP_RECTDESTINATION, dest=(0, 0, 4, 4)))
    )
    assert link.lines[0] == f"REG {handle.value} {0x100} {0x200}"
    assert link.lines[1].startswith(f"UPD {handle.value} ")


def test_registration_succeeds_while_the_helper_is_down():
    dwm, link = make(link=RecordingLink(up=False))
    hr, handle = register(dwm)
    assert hr == winedwm.S_OK and handle.value


def test_reconnect_replays_every_live_thumbnail():
    link = RecordingLink(up=False)
    dwm, _ = make(link=link)
    _, a = register(dwm)
    _, b = register(dwm)
    dwm.DwmUpdateThumbnailProperties(
        a, ctypes.byref(props(winedwm.TNP_RECTDESTINATION, dest=(0, 0, 40, 30)))
    )
    dwm.DwmUnregisterThumbnail(b)
    link.up = True
    link.on_connect()
    assert link.lines[0] == f"REG {a.value} {0x100} {0x200}"
    assert link.lines[1].startswith(f"UPD {a.value} ")
    assert not any(str(b.value) in line.split()[1] for line in link.lines)


def test_the_existing_thumbnail_class_runs_unchanged_on_the_backend():
    """thumbnail.Thumbnail is what every preview kind uses; it must not
    need to know which backend it is talking to."""
    dwm, link = make()
    t = thumbnail.Thumbnail.register(FakeLibs(dwm), 1, 2)
    assert t is not None
    hr = t.update(Rect(3, 4, 100, 60), opacity=180, source_rect=Rect(0, 0, 50, 30))
    assert hr == 0
    f = upd_fields(link.lines[-1])
    assert f[1:7] == [1, 180, 3, 4, 100, 60]
    assert f[7:12] == [1, 0, 0, 50, 30]
    t.close()
    t.close()
    assert link.lines[-1].startswith("DEL ")


# -- the real socket link ------------------------------------------------


class FakeHelper:
    """A localhost server that greets like wingman-x11mirror and records."""

    def __init__(self, greeting=b"OK wingman-x11mirror 1\n"):
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        self.greeting = greeting
        self.received = b""
        self.done = threading.Event()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        conn, _ = self.server.accept()
        conn.settimeout(2)
        with conn:
            try:
                while True:
                    data = conn.recv(4096)
                    if not data:
                        break
                    if data.startswith(b"HELLO"):
                        conn.sendall(self.greeting)
                    self.received += data
            except OSError:
                pass
        self.done.set()


def test_link_greets_the_helper_and_sends_lines():
    helper = FakeHelper()
    link = winedwm.HelperLink(helper.port)
    assert link.send("DEL 7")
    link.close()
    helper.done.wait(2)
    assert helper.received == b"HELLO 1\nDEL 7\n"


def test_link_refuses_something_that_is_not_the_helper():
    helper = FakeHelper(greeting=b"HTTP/1.1 400 Bad Request\r\n")
    link = winedwm.HelperLink(helper.port)
    assert link.send("DEL 7") is False
    assert not link.connected


def test_link_reports_a_missing_helper_without_raising():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    link = winedwm.HelperLink(port)
    assert link.send("DEL 1") is False
    assert link.send("DEL 1") is False
