# FlyGD Wingman on Linux

Wingman is a Windows app; on Linux it runs inside EVE Online's own Proton
prefix, next to your EVE clients, with a small native helper drawing the live
previews (Wine has no DWM to do it).

## Requirements

- EVE Online through Steam with Proton (Flatpak or native Steam), started at
  least once so its prefix exists.
- EVE using Wine's X11 driver, which is Proton's default (do not set
  `PROTON_ENABLE_WAYLAND=1`). Wayland desktops are fine through XWayland.
- `libX11`, `libXcomposite`, `libXdamage`, `libXrender` and `libXext`, which
  every X11/XWayland desktop already has.

## Install

Close EVE (Steam must show it as stopped), then:

```bash
tar xzf FlyGD-Wingman-Linux-*.tar.gz
cd FlyGD-Wingman-Linux-*/
./install.sh
```

The installer:

1. copies Wingman into EVE's prefix, where the Windows installer would put it;
2. installs Microsoft's WebView2 runtime into the prefix if it is missing
   (its bootstrapper downloads it; Wingman's window is a WebView2 page);
3. installs `wingman-x11mirror` to `~/.local/bin` and starts it as a systemd
   user service (live previews);
4. installs a launch wrapper and prints the one line to paste into
   **EVE Online > Properties > General > Launch Options**.

With the launch option set, Wingman starts about 10 seconds after EVE's
launcher, inside EVE's own Proton session. That matters: Wingman has to share
EVE's Wine server to see and switch between the clients, and starting it
separately (with protontricks, for example) would give the same prefix two
Wine servers. Steam shows EVE as running until you quit Wingman from its tray
icon.

To update, run a newer package's `install.sh`; your Wingman settings are kept.
Wingman's own in-app updater downloads the Windows installer, so prefer the
Linux package for updates.

## Uninstall

```bash
~/.var/app/com.valvesoftware.Steam/.local/share/flygd-wingman/uninstall.sh   # Flatpak Steam
~/.local/share/flygd-wingman/uninstall.sh                                    # native Steam
```

Add `--purge` to also delete Wingman's settings. Then clear EVE's Launch
Options in Steam. The WebView2 runtime is left in the prefix.

## Troubleshooting

- **Blank previews:** `systemctl --user status wingman-x11mirror`. The helper
  logs each preview with `-v` (edit the service's `ExecStart`).
- **Wingman does not start:** see `wingman.log` beside `uninstall.sh`.
- **Start EVE without Wingman:** put `WINGMAN_DISABLE=1` in front of the
  launch option.
