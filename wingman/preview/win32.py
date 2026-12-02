"""ctypes declaration surface for the preview subsystem.

Imports cleanly on Linux, which is a hard requirement (see evewindows.py:1-14
for the established pattern). That constrains the layout: `ctypes.wintypes`
and Structure definitions are fine off-Windows, but `ctypes.WINFUNCTYPE`,
`ctypes.WinDLL`, and `ctypes.windll` do not exist there. So structs and
constants live at module scope, while the callback type and every library
binding are built lazily inside functions.

EVERY function below gets argtypes and restype. That is not decoration.
Undeclared, ctypes marshals a pointer-sized value as a 32-bit int; the
result is a truncated handle, or an OverflowError raised inside a callback
where sys.unraisablehook swallows it and Windows reads the falsy return as
"stop". Design probing hit this twice -- on DefWindowProcW and again on
SelectObject -- and both times the symptom appeared nowhere near the cause.
"""

import ctypes
from ctypes import wintypes
from functools import lru_cache
from typing import NamedTuple

# --- Window styles ------------------------------------------------------
WS_POPUP = 0x80000000
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_CLIPCHILDREN = 0x02000000
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
WS_THICKFRAME = 0x00040000
WS_TABSTOP = 0x00010000
BS_OWNERDRAW = 0x0000000B
SS_NOPREFIX = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
# The name overlay only. Hit-testing on a layered window with this style
# skips the window entirely -- exactly what a label riding above the
# video wants, so every mouse gesture passes through it to the preview.
WS_EX_TRANSPARENT = 0x00000020

SW_HIDE = 0
# `SW_RESTORE` and this command are the narrow, closed show-state-only
# interactions permitted for a live EVE HWND. The latter prevents a
# nonforeground outgoing minimize from activating the next Z-order window,
# which is what keeps the browser-flash path from stealing focus. It still
# cannot stop a late request from minimizing A after a rapid return when A is
# foreground again. They affect only show state, never a rect or size. Do not
# add geometry or placement APIs here: EVE read one as a resolution change and
# overwrote three characters' settings in the 2026-08-24 destructive incident.
# Keep tests/test_preview_wiring.py::test_the_client_placement_win32_surface_is_not_declared
# guarding that boundary when changing this surface.
SW_SHOWMINNOACTIVE = 7
SW_SHOWNOACTIVATE = 8
SW_RESTORE = 9

HWND_MESSAGE = -3
HWND_TOPMOST = -1

# --- DWM -----------------------------------------------------------------
# DwmGetWindowAttribute(DWMWA_CLOAKED) reports WHY a window is composited
# off. Only the shell variant matters to us: it is how a virtual-desktop
# switch manifests on a window that stays "visible" by every other read
# (#264 -- previews followed the switch because nothing else distinguishes
# them). DWM_CLOAKED_APP is application-managed (UWP suspend) and must not
# read as "on another desktop".
DWMWA_CLOAKED = 14
DWM_CLOAKED_APP = 1
DWM_CLOAKED_SHELL = 2

# --- Messages -----------------------------------------------------------
WM_DESTROY = 0x0002
WM_MOVE = 0x0003
WM_SIZE = 0x0005
WM_GETMINMAXINFO = 0x0024
WM_SETFONT = 0x0030
WM_NCDESTROY = 0x0082
WM_KEYDOWN = 0x0100
WM_COMMAND = 0x0111
WM_DPICHANGED = 0x02E0
DM_GETDEFID = 0x0400
DM_SETDEFID = 0x0401
WM_ERASEBKGND = 0x0014
WM_DRAWITEM = 0x002B
WM_CTLCOLORSTATIC = 0x0138
WM_NCHITTEST = 0x0084
WM_NCLBUTTONDBLCLK = 0x00A3
HTCLIENT = 1
HTCAPTION = 2
ODT_BUTTON = 4
ODS_SELECTED = 0x0001
ODS_DISABLED = 0x0004
ODS_FOCUS = 0x0010
ODS_NOACCEL = 0x0100
ODS_NOFOCUSRECT = 0x0200
DT_CENTER = 0x0001
DT_VCENTER = 0x0004
DT_SINGLELINE = 0x0020
DT_HIDEPREFIX = 0x00100000
DC_BRUSH = 18
TRANSPARENT = 1
CLR_INVALID = 0xFFFFFFFF
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
WM_PAINT = 0x000F
WM_CLOSE = 0x0010
WM_CANCELMODE = 0x001F
WM_CAPTURECHANGED = 0x0215
WM_TIMER = 0x0113
WM_MOUSEMOVE = 0x0200
WM_MOUSEACTIVATE = 0x0021
# WM_MOUSEACTIVATE return: do not activate the clicked window. WS_EX_NOACTIVATE
# alone proved not to be honored for these popup windows in the field -- the
# click still took the foreground for a moment (ring-debug log, #261).
MA_NOACTIVATE = 3
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_HOTKEY = 0x0312
PM_REMOVE = 0x0001
WM_APP = 0x8000

# Host commands, marshalled in from other threads.
WM_APP_SHUTDOWN = WM_APP + 1
WM_APP_REBIND = WM_APP + 2
WM_APP_ALERT = WM_APP + 3
WM_APP_RESTYLE = WM_APP + 4
WM_APP_RESET_LAYOUTS = WM_APP + 5
WM_APP_RESIZE_ONE = WM_APP + 6
WM_APP_RESIZE_ALL = WM_APP + 7
WM_APP_APPLY_LAYOUTS = WM_APP + 8
# The shared roster, handed over by another thread. Carries no payload: a
# snapshot cannot ride in wparam/lparam, so it travels in a field under the
# host's lock and this only says "there is a newer one to read".
WM_APP_ROSTER = WM_APP + 9
# Crop messages carry signals only; Python mailboxes own commands/results.
WM_APP_CROP_COMMAND = WM_APP + 10
WM_APP_CROP_COMPLETE = WM_APP + 11
WM_APP_CROP_STOP_READY = WM_APP + 12
# Independent, coalesced session metadata — never an alert queue entry.
WM_APP_METADATA = WM_APP + 16
WM_APP_PRIMARY_COMPLETE = WM_APP + 17
# Adopt an imported layouts snapshot: the entries travel in the intent's
# Python mailbox, this only carries the re-place wake, same as RESET_LAYOUTS.
WM_APP_RELOAD_LAYOUTS = WM_APP + 18
WM_APP_FAMILIES = WM_APP + 13
# Commands wake the bounded companion mailbox; completion resumes family cleanup
# after the controller's admitted persistence has drained.
WM_APP_COMPANION_COMMAND = WM_APP + 14
WM_APP_COMPANION_COMPLETE = WM_APP + 15

# --- Crop context menu --------------------------------------------------
MF_STRING = 0x0000
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

# --- Layered windows ----------------------------------------------------
ULW_ALPHA = 0x02
LWA_ALPHA = 0x02
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01

# --- DWM thumbnails -----------------------------------------------------
DWM_TNP_RECTDESTINATION = 0x01
DWM_TNP_RECTSOURCE = 0x02
DWM_TNP_OPACITY = 0x04
DWM_TNP_VISIBLE = 0x08
DWM_TNP_SOURCECLIENTAREAONLY = 0x10

# --- WinEvent hooks -----------------------------------------------------
EVENT_SYSTEM_FOREGROUND = 0x0003
WINEVENT_OUTOFCONTEXT = 0x0000

# --- DPI ----------------------------------------------------------------
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
MONITOR_DEFAULTTONEAREST = 2

# --- Virtual desktop metrics -------------------------------------------
# The union of every monitor, in physical pixels. Origin can be NEGATIVE:
# a monitor placed left of or above the primary starts below zero, which
# is why previews are stored in absolute virtual-desktop coordinates
# rather than anything primary-relative.
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

# --- Process access -----------------------------------------------------
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MINMAXINFO(ctypes.Structure):
    _fields_ = [
        ("ptReserved", POINT),
        ("ptMaxSize", POINT),
        ("ptMaxPosition", POINT),
        ("ptMinTrackSize", POINT),
        ("ptMaxTrackSize", POINT),
    ]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class DWM_THUMBNAIL_PROPERTIES(ctypes.Structure):
    _fields_ = [
        ("dwFlags", wintypes.DWORD),
        ("rcDestination", wintypes.RECT),
        ("rcSource", wintypes.RECT),
        ("opacity", ctypes.c_ubyte),
        ("fVisible", wintypes.BOOL),
        ("fSourceClientAreaOnly", wintypes.BOOL),
    ]


RECT = wintypes.RECT


class DRAWITEMSTRUCT(ctypes.Structure):
    _fields_ = [
        ("CtlType", wintypes.UINT),
        ("CtlID", wintypes.UINT),
        ("itemID", wintypes.UINT),
        ("itemAction", wintypes.UINT),
        ("itemState", wintypes.UINT),
        ("hwndItem", wintypes.HWND),
        ("hDC", wintypes.HDC),
        ("rcItem", RECT),
        ("itemData", ctypes.c_size_t),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


# Every ctypes callback object ever handed to Windows, kept alive forever.
# A callback collected while Windows still holds its address takes the
# process down at the next message, and the crash lands nowhere near the
# code that created it -- the reason ui/chrome.py:117-121 does the same.
# Never pruned: an entry costs a pointer, and these live for the process.
_KEEPALIVE = []


@lru_cache(maxsize=1)
def wndproc_type():
    """WINFUNCTYPE does not exist off Windows, so build it on demand."""
    return ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)


@lru_cache(maxsize=1)
def winevent_proc_type():
    return ctypes.WINFUNCTYPE(
        None,
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.HWND,
        wintypes.LONG,
        wintypes.LONG,
        wintypes.DWORD,
        wintypes.DWORD,
    )


@lru_cache(maxsize=1)
def enum_windows_proc_type():
    return ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, LPARAM)


@lru_cache(maxsize=1)
def monitor_enum_proc_type():
    return ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        LPARAM,
    )


class Libs(NamedTuple):
    user32: object
    gdi32: object
    dwmapi: object
    kernel32: object


@lru_cache(maxsize=1)
def bind() -> Libs:
    """Load the libraries and declare every function the subsystem calls.

    Cached: the declarations are global mutations of shared function
    objects, and applying them repeatedly is wasted work at best.
    """
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    # Called for its side effect only: wndproc_type() is @lru_cache'd, so this
    # forces the WNDPROC ctypes function-pointer *type* to be built (and any
    # failure to surface) at bind() time rather than lazily at first window
    # creation. This is the type, not a bound callback instance -- the actual
    # per-window callbacks that must outlive their window are built and kept
    # alive separately, via win32._KEEPALIVE (see host.py and window.py).
    wndproc_type()
    WINEVENTPROC = winevent_proc_type()
    MONITORENUMPROC = monitor_enum_proc_type()
    ENUMWINDOWSPROC = enum_windows_proc_type()
    HDC, HWND, HANDLE = wintypes.HDC, wintypes.HWND, wintypes.HANDLE
    UINT, DWORD, BOOL = wintypes.UINT, wintypes.DWORD, wintypes.BOOL

    d = [
        # --- window lifecycle
        (
            user32,
            "CreateWindowExW",
            HWND,
            [
                DWORD,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                DWORD,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                HWND,
                wintypes.HMENU,
                wintypes.HINSTANCE,
                ctypes.c_void_p,
            ],
        ),
        (user32, "DestroyWindow", BOOL, [HWND]),
        (user32, "RegisterClassW", wintypes.ATOM, [ctypes.c_void_p]),
        (user32, "DefWindowProcW", LRESULT, [HWND, UINT, WPARAM, LPARAM]),
        (user32, "ShowWindow", BOOL, [HWND, ctypes.c_int]),
        (user32, "ShowWindowAsync", BOOL, [HWND, ctypes.c_int]),
        (
            user32,
            "SetWindowPos",
            BOOL,
            [HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, UINT],
        ),
        (user32, "LoadCursorW", HANDLE, [wintypes.HINSTANCE, ctypes.c_wchar_p]),
        (user32, "GetClientRect", BOOL, [HWND, ctypes.POINTER(wintypes.RECT)]),
        (user32, "GetWindowRect", BOOL, [HWND, ctypes.POINTER(RECT)]),
        (user32, "ClientToScreen", BOOL, [HWND, ctypes.POINTER(POINT)]),
        (user32, "ScreenToClient", BOOL, [HWND, ctypes.POINTER(POINT)]),
        (
            user32,
            "FillRect",
            ctypes.c_int,
            [HDC, ctypes.POINTER(RECT), wintypes.HBRUSH],
        ),
        (
            user32,
            "DrawTextW",
            ctypes.c_int,
            [HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(RECT), UINT],
        ),
        (user32, "GetDpiForWindow", UINT, [HWND]),
        (
            user32,
            "AdjustWindowRectExForDpi",
            BOOL,
            [ctypes.POINTER(wintypes.RECT), DWORD, BOOL, DWORD, UINT],
        ),
        (user32, "MonitorFromWindow", wintypes.HMONITOR, [HWND, DWORD]),
        (user32, "EnableWindow", BOOL, [HWND, BOOL]),
        (user32, "SetWindowTextW", BOOL, [HWND, wintypes.LPCWSTR]),
        (user32, "GetSystemMetrics", ctypes.c_int, [ctypes.c_int]),
        # Monitor geometry. GetSystemMetrics(SM_*VIRTUALSCREEN) gives only
        # the bounding rectangle; these two give the actual displays, which
        # is what placement has to be clamped against.
        (
            user32,
            "EnumDisplayMonitors",
            BOOL,
            [HDC, ctypes.POINTER(wintypes.RECT), MONITORENUMPROC, LPARAM],
        ),
        (
            user32,
            "GetMonitorInfoW",
            BOOL,
            [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)],
        ),
        (user32, "InvalidateRect", BOOL, [HWND, ctypes.POINTER(wintypes.RECT), BOOL]),
        # --- layered rendering
        (
            user32,
            "UpdateLayeredWindow",
            BOOL,
            [
                HWND,
                HDC,
                ctypes.POINTER(POINT),
                ctypes.POINTER(SIZE),
                HDC,
                ctypes.POINTER(POINT),
                wintypes.COLORREF,
                ctypes.POINTER(BLENDFUNCTION),
                DWORD,
            ],
        ),
        (
            user32,
            "SetLayeredWindowAttributes",
            BOOL,
            [HWND, wintypes.COLORREF, ctypes.c_ubyte, DWORD],
        ),
        (user32, "GetDC", HDC, [HWND]),
        (user32, "ReleaseDC", ctypes.c_int, [HWND, HDC]),
        # --- native picker dialog navigation. IsDialogMessage consumes the
        # message itself on success; callers must skip Translate/Dispatch.
        (user32, "IsDialogMessageW", BOOL, [HWND, ctypes.POINTER(wintypes.MSG)]),
        # Only our same-thread picker child controls. Do not expose a
        # general synchronous send: client minimize must remain asynchronous.
        (
            user32,
            "SendDlgItemMessageW",
            LRESULT,
            [HWND, ctypes.c_int, UINT, WPARAM, LPARAM],
        ),
        # --- message pump
        (user32, "GetMessageW", ctypes.c_int, [ctypes.c_void_p, HWND, UINT, UINT]),
        (user32, "PeekMessageW", BOOL, [ctypes.c_void_p, HWND, UINT, UINT, UINT]),
        (user32, "TranslateMessage", BOOL, [ctypes.c_void_p]),
        (user32, "DispatchMessageW", LRESULT, [ctypes.c_void_p]),
        (user32, "PostMessageW", BOOL, [HWND, UINT, WPARAM, LPARAM]),
        (user32, "PostQuitMessage", None, [ctypes.c_int]),
        (
            user32,
            "SetTimer",
            ctypes.c_void_p,
            [HWND, ctypes.c_void_p, UINT, ctypes.c_void_p],
        ),
        (user32, "KillTimer", BOOL, [HWND, ctypes.c_void_p]),
        # --- mouse capture
        (user32, "SetCapture", HWND, [HWND]),
        (user32, "GetCapture", HWND, []),
        (user32, "ReleaseCapture", BOOL, []),
        (user32, "GetCursorPos", BOOL, [ctypes.POINTER(POINT)]),
        # --- crop context menu. UINT_PTR must retain pointer width, and
        # TrackPopupMenuEx's BOOL must retain the command ID with RETURNCMD
        # (ctypes.c_bool would collapse every nonzero selection to True).
        (user32, "CreatePopupMenu", wintypes.HMENU, []),
        (user32, "DestroyMenu", BOOL, [wintypes.HMENU]),
        (
            user32,
            "AppendMenuW",
            BOOL,
            [wintypes.HMENU, UINT, ctypes.c_size_t, wintypes.LPCWSTR],
        ),
        (
            user32,
            "TrackPopupMenuEx",
            BOOL,
            [wintypes.HMENU, UINT, ctypes.c_int, ctypes.c_int, HWND, ctypes.c_void_p],
        ),
        # --- focus
        (user32, "SetForegroundWindow", BOOL, [HWND]),
        (user32, "SetFocus", HWND, [HWND]),
        (user32, "GetFocus", HWND, []),
        (user32, "GetForegroundWindow", HWND, []),
        (user32, "AttachThreadInput", BOOL, [DWORD, DWORD, BOOL]),
        (user32, "IsIconic", BOOL, [HWND]),
        (user32, "GetWindowThreadProcessId", DWORD, [HWND, ctypes.POINTER(DWORD)]),
        # --- hook, hotkeys, DPI
        (
            user32,
            "SetWinEventHook",
            HANDLE,
            [UINT, UINT, wintypes.HMODULE, WINEVENTPROC, DWORD, DWORD, UINT],
        ),
        (user32, "UnhookWinEvent", BOOL, [HANDLE]),
        (user32, "RegisterHotKey", BOOL, [HWND, ctypes.c_int, UINT, UINT]),
        (user32, "UnregisterHotKey", BOOL, [HWND, ctypes.c_int]),
        (user32, "SetThreadDpiAwarenessContext", ctypes.c_void_p, [ctypes.c_void_p]),
        # --- GDI. SelectObject and CreateDIBSection return pointer-sized
        # handles; leaving restype at c_int truncates them on 64-bit and the
        # next call raises OverflowError somewhere unrelated.
        (
            gdi32,
            "CreateDIBSection",
            wintypes.HBITMAP,
            [
                HDC,
                ctypes.POINTER(BITMAPINFO),
                UINT,
                ctypes.POINTER(ctypes.c_void_p),
                HANDLE,
                DWORD,
            ],
        ),
        (gdi32, "CreateCompatibleDC", HDC, [HDC]),
        (gdi32, "SelectObject", wintypes.HGDIOBJ, [HDC, wintypes.HGDIOBJ]),
        (gdi32, "DeleteObject", BOOL, [wintypes.HGDIOBJ]),
        (gdi32, "DeleteDC", BOOL, [HDC]),
        (gdi32, "GetStockObject", wintypes.HGDIOBJ, [ctypes.c_int]),
        (gdi32, "SetDCBrushColor", wintypes.COLORREF, [HDC, wintypes.COLORREF]),
        (gdi32, "SetTextColor", wintypes.COLORREF, [HDC, wintypes.COLORREF]),
        (gdi32, "SetBkColor", wintypes.COLORREF, [HDC, wintypes.COLORREF]),
        (gdi32, "SetBkMode", ctypes.c_int, [HDC, ctypes.c_int]),
        (gdi32, "SaveDC", ctypes.c_int, [HDC]),
        (gdi32, "RestoreDC", BOOL, [HDC, ctypes.c_int]),
        (
            gdi32,
            "CreateFontW",
            wintypes.HFONT,
            [ctypes.c_int] * 5 + [DWORD] * 8 + [wintypes.LPCWSTR],
        ),
        # --- DWM
        (
            dwmapi,
            "DwmRegisterThumbnail",
            ctypes.c_long,
            [HWND, HWND, ctypes.POINTER(HANDLE)],
        ),
        (dwmapi, "DwmUnregisterThumbnail", ctypes.c_long, [HANDLE]),
        (
            dwmapi,
            "DwmUpdateThumbnailProperties",
            ctypes.c_long,
            [HANDLE, ctypes.POINTER(DWM_THUMBNAIL_PROPERTIES)],
        ),
        (dwmapi, "DwmIsCompositionEnabled", ctypes.c_long, [ctypes.POINTER(BOOL)]),
        # --- read-only foreign source inspection; never SendMessage/WM_GETTEXT
        (user32, "EnumWindows", BOOL, [ENUMWINDOWSPROC, LPARAM]),
        (user32, "IsWindow", BOOL, [HWND]),
        (user32, "IsWindowVisible", BOOL, [HWND]),
        (user32, "IsHungAppWindow", BOOL, [HWND]),
        (user32, "GetWindowTextW", ctypes.c_int, [HWND, wintypes.LPWSTR, ctypes.c_int]),
        (user32, "GetClassNameW", ctypes.c_int, [HWND, wintypes.LPWSTR, ctypes.c_int]),
        (user32, "GetWindowDisplayAffinity", BOOL, [HWND, ctypes.POINTER(DWORD)]),
        (
            dwmapi,
            "DwmGetWindowAttribute",
            ctypes.c_long,
            [HWND, DWORD, ctypes.c_void_p, DWORD],
        ),
        (kernel32, "OpenProcess", HANDLE, [DWORD, BOOL, DWORD]),
        (
            kernel32,
            "QueryFullProcessImageNameW",
            BOOL,
            [HANDLE, DWORD, wintypes.LPWSTR, ctypes.POINTER(DWORD)],
        ),
        (
            kernel32,
            "GetProcessTimes",
            BOOL,
            [HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4,
        ),
        (kernel32, "CloseHandle", BOOL, [HANDLE]),
        # --- kernel32
        (kernel32, "GetModuleHandleW", wintypes.HMODULE, [wintypes.LPCWSTR]),
        (kernel32, "GetCurrentThreadId", DWORD, []),
        # Read by PreviewHost._foreground_is_ours, which resolves "is the
        # foreground one of our own windows" by process rather than by
        # handle -- the main window does not exist when the host is built.
        (kernel32, "GetCurrentProcessId", DWORD, []),
    ]
    for lib, name, restype, argtypes in d:
        fn = getattr(lib, name)
        fn.restype = restype
        fn.argtypes = argtypes

    # Under Wine/Proton the thumbnail functions are answered by the native
    # X11 helper instead of Wine's stub (winedwm.py); on Windows this
    # returns dwmapi unchanged.
    from . import winedwm

    return Libs(user32, gdi32, winedwm.wrap(dwmapi), kernel32)
