# wingman-x11mirror

Live previews for Wingman when it runs under Wine/Proton on Linux.

Wine has no DWM compositor, so `DwmRegisterThumbnail` is a stub and every
Wingman preview (primary previews, crops, companions, the region picker and
the stream mirror) is blank. This helper does DWM's job on the X11 side.
`wingman/preview/winedwm.py` detects Wine and sends thumbnail requests here
instead of to Wine's `dwmapi`. Nothing changes on Windows.

## How it works

- Under Wine every top-level window is an X11 window, and winex11 records its
  id in the `__wine_x11_whole_window` window property. Wingman reads that
  property for the EVE client and for its own preview window.
- The helper redirects the EVE window (XComposite), names its pixmap, and
  scales it, or a crop of it, into a child window inside Wingman's preview
  window (XRender). It redraws when the EVE window reports damage (XDamage).
- The child window has an empty input shape, so clicks, drags and the wheel
  reach Wingman's own preview window unchanged.
- The helper never moves, resizes, restacks or sends input to an EVE window.

It needs EVE to run through Wine's X11 driver, which is Proton's default (no
`PROTON_ENABLE_WAYLAND=1`). On a Wayland desktop that means XWayland, which is
fine.

## Install

Build dependencies (Debian/Ubuntu names): `libx11-dev libxcomposite-dev
libxdamage-dev libxrender-dev libxext-dev`.

```bash
make
make install
systemctl --user daemon-reload
systemctl --user enable --now wingman-x11mirror.service
```

`make install` puts the binary in `~/.local/bin` and the unit in
`~/.config/systemd/user`. To run it by hand instead: `./wingman-x11mirror -v`
(`-v` logs every registration; `-p PORT` changes the port).

## Running Wingman next to EVE

Wingman has to run in **EVE's own Proton session**: the same prefix (Steam
app 8500), the same Proton, and the same Wine server. Otherwise it cannot see
the EVE windows, and switching and previews do nothing. A separately started
Proton or protontricks run is a different Wine server on the same prefix,
which is also how prefixes get corrupted. The Linux installer
(`linux/installer/`) handles this with a Steam launch-option wrapper that
starts Wingman inside EVE's session; see its README.

Wingman's installer installs the WebView2 runtime itself (Microsoft's
bootstrapper downloads it), and that works under Proton. Builds from this
branch also ship a copy of `WebView2Loader.dll` beside the WebView2
assemblies: Wine's .NET (Mono) does not look in `runtimes\win-x64\native`,
and without that copy the window stays blank. On older installs, copy
`_internal\webview\lib\runtimes\win-x64\native\WebView2Loader.dll` into
`_internal\webview\lib\` by hand. Under Wine the interface can take around
20 seconds to appear on first launch.

Wingman connects to the helper on `127.0.0.1:47123`. The Steam Flatpak shares
the host network, so a helper running on the host is reachable. The helper
can start before or after Wingman: thumbnails registered while it was away are
sent again when it connects.

## Settings

| Variable | Meaning |
|---|---|
| `WINGMAN_X11MIRROR=0` | Turn the backend off (use Wine's own `dwmapi`). |
| `WINGMAN_X11MIRROR=1` | Force it on even if Wine is not detected. |
| `WINGMAN_X11MIRROR_PORT` | Port, for Wingman and the helper alike (default 47123). |

Set the variables in the environment Wingman starts with (for example
prefixed to the `protontricks-launch` command).

## Known limits

- Redirecting an EVE window adds one GPU copy per frame inside XWayland.
  DWM does the same on Windows; it is cheap, but not free.
- A minimized client keeps its last frame, as with DWM.
- `fSourceClientAreaOnly` assumes the X11 window either is the client area
  (the usual case: the window manager draws the frame outside it) or contains
  it at the offset Win32 reports.
