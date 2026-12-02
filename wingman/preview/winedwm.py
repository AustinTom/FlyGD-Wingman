"""DWM thumbnails under Wine/Proton, drawn by a native X11 helper.

Wine has no DWM compositor: `DwmRegisterThumbnail` is a stub, so every
preview, crop, companion, picker and stream mirror comes up blank when
Wingman runs inside a Proton prefix. Under Wine, though, every top-level
HWND is backed by an X11 window, and winex11 publishes its id as the
`__wine_x11_whole_window` window property. `linux/x11mirror/` holds a small
native helper that mirrors one X11 window into another with XComposite and
XRender -- the same job DWM does on Windows.

`WineDwm` stands in for the `dwmapi` library object in `win32.bind()`:
the three thumbnail functions are answered here and forwarded to the helper
over a localhost socket, and every other `dwmapi` function falls through to
Wine's real one. The thumbnail call sites therefore keep calling
`libs.dwmapi.Dwm*Thumbnail*` with ctypes `byref` arguments exactly as on
Windows, and nothing above this module knows which backend answered.

Semantics kept from DWM:
- properties absent from `dwFlags` keep their previous values;
- an unknown handle answers E_HANDLE, and unregister is idempotent at the
  caller (thumbnail.py) as before;
- the source window is only ever read; nothing here moves, resizes or
  restacks it (see AGENTS.md -- EVE reads a resize as a resolution change).

The helper may start after Wingman, or restart. Registration therefore
succeeds whenever both windows exist; the state is kept here and replayed
to the helper whenever a connection is (re)established, by a small
reconnect thread that runs only while thumbnails exist and the helper is
unreachable.

Imports cleanly on Linux: nothing Windows-specific is touched until
`wrap()` decides it is running under Wine.
"""

import ctypes
import logging
import os
import socket
import threading
import time
from ctypes import wintypes

logger = logging.getLogger(__name__)

# HRESULTs as the signed c_long values dwmapi returns.
S_OK = 0
E_FAIL = -2147467259  # 0x80004005
E_INVALIDARG = -2147024809  # 0x80070057
E_HANDLE = -2147024890  # 0x80070006

# Mirrors win32.DWM_TNP_*; duplicated so this module stays free of the
# Windows declaration surface and testable with plain structs.
TNP_RECTDESTINATION = 0x01
TNP_RECTSOURCE = 0x02
TNP_OPACITY = 0x04
TNP_VISIBLE = 0x08
TNP_SOURCECLIENTAREAONLY = 0x10

X11_WINDOW_PROP = "__wine_x11_whole_window"
DEFAULT_PORT = 47123
PORT_ENV = "WINGMAN_X11MIRROR_PORT"
# "0" turns the backend off; "1" forces it on even if Wine is not detected.
MODE_ENV = "WINGMAN_X11MIRROR"
PROTOCOL_VERSION = 1
HELLO_REPLY = b"OK wingman-x11mirror "


def running_under_wine(load=None) -> bool:
    """Wine's ntdll exports `wine_get_version`; Windows' never does."""
    try:
        loader = load or ctypes.WinDLL
        ntdll = loader("ntdll")
        getattr(ntdll, "wine_get_version")
    except (AttributeError, OSError):
        return False
    return True


def _value(obj):
    """An int from a HANDLE/HWND argument however ctypes handed it over."""
    obj = getattr(obj, "value", obj)
    return int(obj or 0)


def _deref(arg):
    """The structure behind a `ctypes.byref(...)` or pointer argument."""
    if hasattr(arg, "_obj"):
        return arg._obj
    if hasattr(arg, "contents"):
        return arg.contents
    return arg


class WindowQueries:
    """The read-only Win32 questions the backend asks about a window.

    Binds a private `user32` instance so the shared declarations in
    win32.bind() are not mutated. Every call here only reads.
    """

    def __init__(self):
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        HWND, BOOL = wintypes.HWND, wintypes.BOOL
        RECT_P = ctypes.POINTER(wintypes.RECT)
        POINT_P = ctypes.POINTER(wintypes.POINT)
        decl = [
            ("GetPropW", wintypes.HANDLE, [HWND, wintypes.LPCWSTR]),
            ("IsWindow", BOOL, [HWND]),
            ("GetClientRect", BOOL, [HWND, RECT_P]),
            ("GetWindowRect", BOOL, [HWND, RECT_P]),
            ("ClientToScreen", BOOL, [HWND, POINT_P]),
        ]
        for name, restype, argtypes in decl:
            fn = getattr(user32, name)
            fn.restype = restype
            fn.argtypes = argtypes
        self._u = user32

    def is_window(self, hwnd) -> bool:
        return bool(self._u.IsWindow(hwnd))

    def x11_window(self, hwnd) -> int:
        return _value(self._u.GetPropW(hwnd, X11_WINDOW_PROP))

    def client_geometry(self, hwnd):
        """(offset_x, offset_y, width, height) of the client area inside the
        window rectangle, or None when it cannot be read."""
        client, window, origin = wintypes.RECT(), wintypes.RECT(), wintypes.POINT(0, 0)
        if not (
            self._u.GetClientRect(hwnd, ctypes.byref(client))
            and self._u.GetWindowRect(hwnd, ctypes.byref(window))
            and self._u.ClientToScreen(hwnd, ctypes.byref(origin))
        ):
            return None
        return (
            origin.x - window.left,
            origin.y - window.top,
            client.right - client.left,
            client.bottom - client.top,
        )


class HelperLink:
    """One line-oriented connection to the helper, opened lazily.

    `send` never blocks for long and never raises: a missing helper is
    routine (it may simply not be started yet), so failures are reported
    as False and logged once per outage.
    """

    CONNECT_TIMEOUT_S = 0.5

    def __init__(self, port: int, connect=socket.create_connection):
        self._port = port
        self._connect = connect
        self._sock = None
        self._warned = False
        self.on_connect = None  # called with the lock held, after HELLO

    @property
    def connected(self) -> bool:
        return self._sock is not None

    def _open(self) -> bool:
        try:
            sock = self._connect(("127.0.0.1", self._port), self.CONNECT_TIMEOUT_S)
            sock.settimeout(self.CONNECT_TIMEOUT_S)
            sock.sendall(f"HELLO {PROTOCOL_VERSION}\n".encode())
            reply = sock.recv(64)
            if not reply.startswith(HELLO_REPLY):
                sock.close()
                raise OSError(f"unexpected helper greeting {reply!r}")
        except OSError as exc:
            if not self._warned:
                logger.warning(
                    "wingman-x11mirror unreachable on 127.0.0.1:%d (%s); "
                    "previews stay blank until it is running",
                    self._port,
                    exc,
                )
                self._warned = True
            return False
        self._sock = sock
        if self._warned:
            logger.info("wingman-x11mirror connected on 127.0.0.1:%d", self._port)
        self._warned = False
        if self.on_connect is not None:
            self.on_connect()
        return True

    def ensure(self) -> bool:
        return self._sock is not None or self._open()

    def send(self, line: str) -> bool:
        if not self.ensure():
            return False
        try:
            self._sock.sendall(line.encode() + b"\n")
            return True
        except OSError as exc:
            logger.warning("wingman-x11mirror connection lost: %s", exc)
            self.close()
            return False

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None


class _Thumb:
    __slots__ = (
        "dest_hwnd",
        "src_hwnd",
        "dest_xid",
        "src_xid",
        "visible",
        "opacity",
        "dest",
        "source",
        "client_only",
    )

    def __init__(self, dest_hwnd, src_hwnd):
        self.dest_hwnd = dest_hwnd
        self.src_hwnd = src_hwnd
        self.dest_xid = 0
        self.src_xid = 0
        # DWM's defaults: visible and opaque, whole source, nothing placed.
        self.visible = True
        self.opacity = 255
        self.dest = None  # (x, y, w, h) in the destination window
        self.source = None  # (x, y, w, h) in the source (client) area
        self.client_only = False


class WineDwm:
    """`dwmapi` with the thumbnail API answered by wingman-x11mirror."""

    RECONNECT_S = 5.0
    FIRST_HANDLE = 0x5700

    def __init__(self, real, queries, link, *, start_thread=True):
        self._real = real
        self._q = queries
        self._link = link
        self._link.on_connect = self._replay_locked
        self._lock = threading.RLock()
        self._thumbs = {}
        self._next = self.FIRST_HANDLE
        self._wake = threading.Event()
        self._closed = False
        self._thread = None
        if start_thread:
            self._thread = threading.Thread(
                target=self._reconnect_loop, name="wingman-x11mirror-link", daemon=True
            )
            self._thread.start()

    def __getattr__(self, name):
        # Only reached for names not defined here: DwmGetWindowAttribute,
        # DwmIsCompositionEnabled, ... keep Wine's own answers.
        return getattr(self._real, name)

    # -- dwmapi surface ---------------------------------------------------
    def DwmRegisterThumbnail(self, dest, src, out):
        dest, src = _value(dest), _value(src)
        if not (dest and src and self._q.is_window(dest) and self._q.is_window(src)):
            return E_INVALIDARG
        with self._lock:
            handle = self._next
            self._next += 1
            thumb = _Thumb(dest, src)
            self._thumbs[handle] = thumb
            self._resolve(thumb)
            self._send_reg(handle, thumb)
        _deref(out).value = handle
        self._wake.set()
        return S_OK

    def DwmUpdateThumbnailProperties(self, handle, props):
        handle = _value(handle)
        props = _deref(props)
        with self._lock:
            thumb = self._thumbs.get(handle)
            if thumb is None:
                return E_HANDLE
            flags = int(props.dwFlags)
            if flags & TNP_RECTDESTINATION:
                r = props.rcDestination
                thumb.dest = (r.left, r.top, r.right - r.left, r.bottom - r.top)
            if flags & TNP_RECTSOURCE:
                r = props.rcSource
                thumb.source = (r.left, r.top, r.right - r.left, r.bottom - r.top)
            if flags & TNP_OPACITY:
                thumb.opacity = int(props.opacity)
            if flags & TNP_VISIBLE:
                thumb.visible = bool(props.fVisible)
            if flags & TNP_SOURCECLIENTAREAONLY:
                thumb.client_only = bool(props.fSourceClientAreaOnly)
            if not (thumb.dest_xid and thumb.src_xid):
                # Wine creates the X window when the HWND is first shown;
                # a registration made before that resolves here instead.
                if self._resolve(thumb):
                    self._send_reg(handle, thumb)
            self._send_upd(handle, thumb)
        return S_OK

    def DwmUnregisterThumbnail(self, handle):
        handle = _value(handle)
        with self._lock:
            if self._thumbs.pop(handle, None) is None:
                return E_HANDLE
            if self._link.connected:
                self._link.send(f"DEL {handle}")
        return S_OK

    # -- helper protocol --------------------------------------------------
    def _resolve(self, thumb) -> bool:
        """Fill in missing X11 ids; True if anything changed."""
        changed = False
        if not thumb.dest_xid:
            thumb.dest_xid = self._q.x11_window(thumb.dest_hwnd)
            changed |= bool(thumb.dest_xid)
        if not thumb.src_xid:
            thumb.src_xid = self._q.x11_window(thumb.src_hwnd)
            changed |= bool(thumb.src_xid)
        return changed

    def _send_reg(self, handle, thumb) -> None:
        if thumb.dest_xid and thumb.src_xid:
            self._link.send(f"REG {handle} {thumb.dest_xid} {thumb.src_xid}")

    def _send_upd(self, handle, thumb) -> None:
        if thumb.dest is None or not (thumb.dest_xid and thumb.src_xid):
            return
        dx, dy, dw, dh = thumb.dest
        has_src = thumb.source is not None
        sx, sy, sw, sh = thumb.source if has_src else (0, 0, 0, 0)
        geometry = None
        if thumb.client_only:
            geometry = self._q.client_geometry(thumb.src_hwnd)
        cox, coy, cw, ch = geometry or (0, 0, 0, 0)
        fields = (
            handle,
            int(thumb.visible),
            thumb.opacity,
            dx,
            dy,
            dw,
            dh,
            int(has_src),
            sx,
            sy,
            sw,
            sh,
            int(thumb.client_only),
            cox,
            coy,
            cw,
            ch,
        )
        self._link.send("UPD " + " ".join(str(int(f)) for f in fields))

    def _replay_locked(self) -> None:
        """A fresh helper connection knows nothing: register everything again.

        Runs inside HelperLink._open, which is always reached with
        self._lock held (every send happens under it).
        """
        for handle, thumb in list(self._thumbs.items()):
            self._resolve(thumb)
            self._send_reg(handle, thumb)
            self._send_upd(handle, thumb)

    def _reconnect_loop(self) -> None:
        while not self._closed:
            self._wake.wait(self.RECONNECT_S)
            self._wake.clear()
            if self._closed:
                return
            with self._lock:
                if self._thumbs and not self._link.connected:
                    self._link.ensure()

    def close(self) -> None:
        self._closed = True
        self._wake.set()
        with self._lock:
            self._link.close()


def wrap(real_dwmapi, *, environ=None, detect=running_under_wine):
    """`real_dwmapi`, or a WineDwm standing in for it under Wine.

    Never raises: if the backend cannot be built, Wingman keeps Wine's
    own (blank) thumbnails rather than failing to start previews.
    """
    env = os.environ if environ is None else environ
    mode = env.get(MODE_ENV, "").strip()
    if mode == "0" or (mode != "1" and not detect()):
        return real_dwmapi
    try:
        port = int(env.get(PORT_ENV) or DEFAULT_PORT)
        backend = WineDwm(real_dwmapi, WindowQueries(), HelperLink(port))
    except Exception:
        logger.exception("X11 thumbnail backend unavailable; keeping Wine's dwmapi")
        return real_dwmapi
    logger.info("Running under Wine: thumbnails via wingman-x11mirror on port %d", port)
    return backend
