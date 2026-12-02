"""Workarounds for Wingman's WebView2 window under Wine/Proton.

Windows never takes this path: `install()` returns at once unless Wine is
detected (preview/winedwm.running_under_wine, the same test the preview
backend uses).

Under Wine, WebView2's GPU process crash-loops (Wine has no DirectComposition
and its D3D11 path is fragile here), and the page stays blank until Chromium
gives up on the GPU and falls back to software -- tens of seconds, observed
under Proton Experimental with WebView2 158. `--disable-gpu` starts it in
software rendering, which the page does not notice.

pywebview 6.2.1 hardcodes AdditionalBrowserArguments
(edgechromium.EdgeChrome.__init__) and gives no hook for it. Verified under
Wine to NOT work: the WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS variable and the
per-app registry policy (both ignored once the options carry arguments), and
appending in `before_show` (the environment is already being created by
then). What does work: EdgeChrome.__init__ builds its options through the
module-level name `CoreWebView2CreationProperties`, so that name is replaced
with a pythonnet subclass whose AdditionalBrowserArguments setter appends
Wine's flags to whatever pywebview assigns, before the browser starts.

Two environment variables serve diagnosis on Linux, and are ignored unless
running under Wine:

- WINGMAN_WEBVIEW2_ARGS: extra Chromium flags, appended as given.
- WINGMAN_UI_TRACE=1: record every pointer, mouse, key and focus event the
  page receives, and write them to Wingman's own log (logger
  `wingman.ui.winecompat`, lines starting WMTRACE). The page buffers them;
  a thread drains the buffer once a second through evaluate_js. WebView2's
  console does not reach chrome_debug.log, so this is the route that works.
  This is how the doubled-click and dead-keyboard reports are investigated.
"""

import json
import logging
import os
import threading

logger = logging.getLogger(__name__)

WINE_BROWSER_ARGS = ("--disable-gpu",)
ARGS_ENV = "WINGMAN_WEBVIEW2_ARGS"
TRACE_ENV = "WINGMAN_UI_TRACE"
TRACE_DRAIN_S = 1.0
TRACE_DRAIN_JS = "window.__wmTraceDrain ? window.__wmTraceDrain() : '[]'"

# Installed with capture listeners so nothing the page does can hide an
# event from it. One buffered line per event; Python drains the buffer.
TRACE_JS = r"""
(function () {
  if (window.__wmTrace) { return; }
  window.__wmTrace = true;
  var buffer = [];
  window.__wmTraceDrain = function () {
    var out = JSON.stringify(buffer);
    buffer = [];
    return out;
  };
  var t0 = performance.now();
  function name(el) {
    if (!el) { return '-'; }
    return (el.id ? '#' + el.id : (el.tagName || '?')).slice(0, 40);
  }
  function line(e) {
    return 'WMTRACE ' + Math.round(performance.now() - t0) + 'ms ' + e.type +
      (e.pointerType ? ' ptr=' + e.pointerType : '') +
      (e.button !== undefined ? ' btn=' + e.button : '') +
      (e.detail ? ' detail=' + e.detail : '') +
      (e.key ? ' key=' + e.key : '') +
      ' trusted=' + e.isTrusted + ' target=' + name(e.target) +
      ' active=' + name(document.activeElement) +
      ' hasFocus=' + document.hasFocus();
  }
  ['pointerdown', 'pointerup', 'mousedown', 'mouseup', 'click', 'dblclick',
   'keydown', 'keyup', 'focusin', 'focusout'].forEach(function (type) {
    document.addEventListener(type, function (e) { buffer.push(line(e)); }, true);
  });
  ['focus', 'blur'].forEach(function (type) {
    window.addEventListener(type, function (e) { buffer.push(line(e)); }, true);
  });
  buffer.push('WMTRACE installed hasFocus=' + document.hasFocus());
}());
"""


def browser_args(environ=None) -> str:
    """The Chromium flags to append under Wine, as one string."""
    env = os.environ if environ is None else environ
    args = list(WINE_BROWSER_ARGS)
    extra = env.get(ARGS_ENV, "").strip()
    if extra:
        args.append(extra)
    return " ".join(args)


def merge_args(value, args: str) -> str:
    """*value* with each flag of *args* appended once.

    pywebview builds the string with `+=`, which reads the property back
    (already carrying our flags) and assigns again, so a plain append would
    repeat them on every step.
    """
    present = (value or "").split()
    missing = [flag for flag in args.split() if flag not in present]
    return " ".join(present + missing)


def patch_creation_properties(args: str) -> bool:
    """Make pywebview's WebView2 options always carry *args* (Windows API only).

    Imports pywebview's WinForms backend exactly as webview.start() would --
    it loads the CLR and the WebView2 assemblies, then imports edgechromium
    -- and swaps edgechromium's CoreWebView2CreationProperties for a
    subclass. False if the backend is not Edge Chromium.
    """
    import clr  # pythonnet; present wherever pywebview's WinForms backend is
    from webview.platforms import edgechromium, winforms

    if not getattr(winforms, "is_chromium", False):
        return False
    base = edgechromium.CoreWebView2CreationProperties
    prop = clr.GetClrType(base).GetProperty("AdditionalBrowserArguments")

    class WineCreationProperties(base):
        __namespace__ = "Wingman.Wine"

        @property
        def AdditionalBrowserArguments(self):
            return prop.GetValue(self, None)

        @AdditionalBrowserArguments.setter
        def AdditionalBrowserArguments(self, value):
            prop.SetValue(self, merge_args(value, args), None)

    edgechromium.CoreWebView2CreationProperties = WineCreationProperties
    return True


def install(window, *, under_wine=None, environ=None, patch=None) -> bool:
    """Hook *window* (a pywebview Window, before start) for Wine. Never raises."""
    env = os.environ if environ is None else environ
    if under_wine is None:
        from wingman.preview import winedwm

        under_wine = winedwm.running_under_wine()
    if not under_wine:
        return False
    args = browser_args(env)
    try:
        if (patch or patch_creation_properties)(args):
            logger.info("Running under Wine: WebView2 arguments += %s", args)
        else:
            logger.warning("Running under Wine: WebView2 is not the Edge backend")
    except Exception:
        logger.exception("Running under Wine: WebView2 arguments not applied")

    if env.get(TRACE_ENV, "").strip() == "1":

        def _trace():
            try:
                window.evaluate_js(TRACE_JS)
            except Exception:
                logger.exception("UI trace not installed")
                return
            logger.info("UI trace installed; events follow as WMTRACE lines")
            threading.Thread(
                target=drain_trace, args=(window,), name="wingman-ui-trace", daemon=True
            ).start()

        window.events.loaded += _trace
    return True


def drain_trace(window, *, once=False, wait=None) -> None:
    """Move the page's buffered trace lines into the log until it closes."""
    stop = wait or threading.Event().wait
    while True:
        try:
            lines = json.loads(window.evaluate_js(TRACE_DRAIN_JS) or "[]")
        except Exception:  # noqa: BLE001 -- any failure means the window is gone; the trace just ends
            return
        for line in lines:
            logger.info("%s", line)
        if once:
            return
        stop(TRACE_DRAIN_S)
