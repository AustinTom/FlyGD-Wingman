# AGENTS.md

Guidance for any coding agent (and any human) working in this repository. It
is tool-neutral: `CLAUDE.md` imports it rather than repeating it, and other
agent front-ends read it directly. Keep it as the single copy; a second copy
drifts, and the last one did — the architecture section still said the
bridge was "~2.6k lines" when it was 6.8k, and five subpackages had been
added without a mention.

## What this is

FlyGD Wingman: a Windows-only, tray-resident desktop app for EVE Online
multiboxing (bookmark keybinds, live client previews, settings profiles, skill
plans, fittings, gamelog alerts, fleet telemetry) that also uploads OBS
recordings to YouTube. Python backend + a frameless WebView2 window
(pywebview) whose UI is plain HTML/CSS/ES5 — no framework, no build step, no
bundler.

`PRODUCT.md` decides *what belongs in the product*; `DESIGN.md` decides *how a
screen is built*. Read both before adding or reshaping a screen — they are
short, and most non-obvious rules in the UI live there rather than in comments.

The package, executable, install directory and state directory are all
named `wingman` / `FlyGD Wingman` as of 4.0.0. Installs from 3.x are
handled explicitly rather than by keeping the old names: the installer
uninstalls the predecessor by its old `AppId`, and `paths.migrate_state_dir()`
renames `%LOCALAPPDATA%\OBSYouTubeUploader` on first launch. Several
references to the old identity are load-bearing and must not be tidied
away: `LEGACY_MUTEX_NAME` in `wingman/__main__.py` (stops 3.x and 4.0
running at once), `LEGACY_APP_NAME` in `wingman/paths.py` (the migration
source directory), the legacy `AppId` uninstall key in
`packaging/installer.iss` (`RemovePredecessor()`), the legacy `.lnk` name in
`installer.iss`'s `[InstallDelete]` and in `autostart.py`'s
`_LEGACY_SHORTCUT_NAMES`, and the legacy name in `installer.iss`'s
`installer.iss`'s `[Code]` mutex wait (`WaitForWingmanToClose()`, which
replaced the `AppMutex` directive in #259 so the wizard waits out the
updater's shutdown instead of popping a dialog).

## Commands

Full-suite prerequisites include **Node on PATH and the built release settings
codec installed in this checkout's `packaging/bin`**. Follow the
[local prerequisite commands](docs/overview-layout-sharing-verification.md#local-verification-prerequisites)
before pytest. Native setup integration deliberately fails if the codec is absent;
Node/native skips are not acceptable full-suite coverage. CI checks Node and
builds/installs the codec before pytest, plus runs the independent Cargo regression.

```bash
uv sync --locked --extra dev              # what CI installs
uv run --no-sync python -m pytest tests/ -rs  # full suite; inspect skips
uv run --extra dev ruff check .
uv run --extra dev ruff format --check .  # CI gates on this; run it locally
python -m wingman            # run the app (Windows only)
```

Single test / single file:

```bash
uv run python -m pytest tests/test_api_upload.py -v
uv run python -m pytest tests/test_api_upload.py::test_name -v
```

CI (`.github/workflows/ci.yml`) has two jobs. `checks` (ubuntu) asserts the
WebView2 detection predicate agrees between `packaging/installer.iss` and
`ui/preflight.py`, and runs `ruff check`, `ruff format --check` and the executable
JS smoke gate. `test` runs pytest on **both** ubuntu-latest and windows-latest,
and `cargo test` for the settings-codec sidecar in `packaging/settings-codec/`.
The old grep that compared three hand-typed version literals is gone on purpose:
the version is
derived from `wingman/__init__.py` and `tests/test_packaging_version.py`
asserts the derivation chain instead. Do not reinstate the grep.

After cloning, once: `git config blame.ignoreRevsFile .git-blame-ignore-revs`.

## Architecture

**Process shape** (`__main__.py:main`): DPI awareness → single-instance
mutexes (new and legacy) → `paths.migrate_state_dir()` → logging → settings
→ `preflight.require_webview2()` (before *anything* imports pywebview; exits
`EXIT_NO_WEBVIEW2=2`) → `AppState`, `HotkeyEngine`, preview host, alert
policy, telemetry coordinator, fleet-sharing worker, `Api` → pystray tray
icon on its own thread → the window, whose `run()` blocks the main thread.
`Api` owns the sharing subscription and one startup pending-command probe,
including with sharing Off or telemetry unavailable. A failed telemetry build
can be retried lazily; the Preview discovery callback is bound before host start.
The existing `ui/fleetpresentation.py` worker owns local Fleet and Preview page
presentation. Api starts this one owner before Preview, independently of Fleet
mode, telemetry and recording setup; Fleet subscription is a separate step.
Native Preview callbacks admit immediate seen names and bounded dirty/crop/capture
notifications, never page I/O. Capture carries a page-lifetime session through
arm/disarm and native delivery. The telemetry dispatcher only hands off state.
Shutdown closes runtime admission and detaches both subscribers **before**
native window destruction or coordinator stop. Joins run outside their state
locks; timed-out owners remain tracked, never replaced by a second owner.

`webview.start()` carries no event loop of its own, and that fact shapes two
modules: `ui/scheduler.py` (self-rescheduling timer loop replacing the old
`root.after` — watcher poll, deferred refresh, probe drain; its `finally`
always re-arms), and `preview/host.py` (its own thread with a real
`GetMessage` pump, required by `RegisterHotKey` and `SetWinEventHook`).

**The bridge** (`ui/api.py`, ~5.2k lines — the hub, and still the largest
file after the Profiles and Uploader extractions):
- Page → Python: `WM.send()` → `pywebview.api.<method>`. pywebview 6.2.1
  runs each call on its own thread, so a slow bridge method delays only its
  own promise, not the page.
- Python → page: `self._push("handlerName", payload)`, which renders as
  `window.<handler> && window.<handler>(...)` — a missing handler is a **silent
  no-op**, never an error. Every push is mirrored into the floating sig bar
  window when it exists.
- **Every non-method attribute on `Api` must be underscore-prefixed.** pywebview
  walks public attributes to build its JS proxy; a public attribute holding a
  `webview.Window` or `pystray.Icon` recurses into WinForms natives until
  `RecursionError` kills the process ~8s after launch. `test_api.py` asserts it.
- Workers never touch the page directly; they go through `_push`.
- Python pushes *semantic events*, never widget calls. Sort order and row
  focus are client state and never cross the bridge, and neither does
  selection that changes only what the page draws. Selection that changes
  what **Python computes** does cross, because the computation is here —
  today that means `skills_select_plan`, `skills_select_group`, and
  `eve_settings_select` (which persists a setting *and* rescopes the
  profile tree the next `eve_settings_state` call returns), but the list is
  whatever currently does this, not a closed set.
- **Controllers, not more bridge.** Domain orchestration that needs
  status/progress/confirm/push lives in a controller behind a small ports
  object, and `Api` keeps one-line facades: `evesettings/controller.py`
  (`ProfilesPorts`, PR #175) is the template, `upload/controller.py`
  (`UploaderPorts`) follows it exactly, and `eveskills/controller.py` and
  `evefittings/controller.py` follow the same shape with a `_push_cb`. A
  controller imports nothing from `ui` and never holds the window.
  `test_bridge_contract.py` pins the facades lexically; keep every
  `_push("literal")` visible to that guard when you move code.

**Subsystems** (each importable and unit-tested on Linux; Windows APIs are
reached through injected seams or lazy `windll` binding):
- `bookmarks.py` — pure keybind notation/validation/INI generation. The engine
  that consumes it (`hotkeys.py`, supervising the bundled AutoHotkey script in
  `engine/`, with AHK named nowhere in its public interface) cannot be tested,
  so coverage lives in the pure module.
- `preview/` — always-on-top mirrors of running EVE clients: discovery, layered
  windows, gestures, cycle keybinds, per-character geometry store, and the
  cropped-preview family (`crops.py` pure geometry, `cropstore.py` committed
  authority, `cropcontroller.py`/`cropwindow.py`/`croppicker.py` pump-owned
  natives). `savedlayouts.py` defines immutable explicit primary snapshots
  (geometry and Preview choices only); `layoutcontroller.py` owns named operations
  and exclusion receipts on borrowed bridge-call threads. `layoutadmission.py`
  supplies one completion-bound shared/exclusive gate to the controller and host:
  Save/Update/Apply reserve exclusive admission, ordinary geometry/visibility work
  retains shared leases until completion. The existing `LayoutStore.transact`
  orders acknowledged settings commits behind debounce writes, restoring drained
  deltas on failure with newer pending edits winning. Primary Reset uses the
  existing CropStore command worker, not a second writer or executor. Named
  snapshots never autosave; `preview.layouts` remains the working arrangement.
  Explicit exclusions are lossless configuration; recent `seen` stays capped.
  The pump captures actual owned rectangles and applies committed member batches
  fenced by full source sessions; absent members stay unchanged, and null
  rectangles preserve geometry while their recorded visibility still applies.
  Size defaults and retained Copy geometry have separate authorities, projected
  through one ordered `onPreviewGeometry` observation stream (not queue ACKs).
  `runtime.py` is the sole production start/stop owner, merging
  independent family demands and one temporary selection lease through one
  retained executor. `host.py` owns every HWND on one shared pump;
  `runtime_enabled` authorizes EVE delivery, while `is_running` means only pump
  liveness. EVE-off fences its epoch immediately and drains admitted storage
  and retained picker/font cleanup before reactivation, without destroying a
  pump another family/lease needs. Final admission/publication closes before
  WebView destruction; joins never hold runtime locks. Companion previews use
  the same runtime: `companions.py` owns immutable definitions/validation,
  `companioncontroller.py` serializes transactions and debounced geometry,
  `sources.py` verifies foreign source identity, and `companionfamily.py` owns
  live/candidate/picker resources on the pump. `regionpicker.py` contains the
  generic picker with `croppicker.py` as its character adapter. Persisted
  `companion_previews` defaults off; eight definitions may be enabled. No native
  identity is persisted. Source windows are read-only except explicit activation.
  Wanderer metadata uses this same EVE epoch and is fenced/drained on EVE-off;
  readiness callbacks carry that epoch back through generation admission. It
  consumes neither companion demand nor alert capacity.
  **Wingman must never move or resize a real EVE client window** — EVE reads a
  resize as a resolution change and rewrites its own config.
  Under Wine/Proton, `win32.bind()` swaps `dwmapi` for `winedwm.WineDwm`,
  which answers the three thumbnail calls through the native X11 helper in
  `linux/x11mirror/` (XComposite + XRender; see its README) and forwards every
  other `dwmapi` call to Wine. Call sites are unchanged; on Windows `wrap()`
  returns the real library. Linux users install through `linux/installer/`
  (app folder into EVE's prefix, WebView2, the helper, and a Steam
  launch-option wrapper so Wingman shares EVE's wineserver);
  `linux/scripts/build-windows.sh` builds `dist/Wingman` under Proton with
  no Windows machine, and `package-linux.sh` makes the Linux tarball.
- `telemetry/` — the one serialized coordinator (`coordinator.py`) over a
  source-aware gamelog stream (`gamelogs.py`, polling, not FS events) and
  shared client discovery (`clients.py`); `parsing.py` and `metrics.py` are
  pure. Everything downstream (alerts, previews, fleet bar, sharing) is a
  subscriber of this one dispatcher thread, so nothing slow may run on it.
- `alerts/` — gamelog alert policy: `patterns.py` (line in, event out),
  `state.py` (what an alert does over time), `service.py` (focus gating and
  sound dispatch), `sound.py`. The focus gate fails closed: EVE broadcasts
  warp lines fleet-wide, so an alert with no proven owner must not fire.
  `streamcoupling.py` is the combat trigger (#320): every dispatched
  `combat` or `warp_scramble` alert rides the `AlertPolicy.handle` funnel
  (the dispatcher never waits), and its own worker thread decides — every gated
  combat alert refreshes its character's episode latch, the chord fires
  only when NO latch is active AND no episode is open (quiet period, read
  live, 60–900 default 300) and the mirror is actually running. The chord
  is a toggle, so the presses alternate: with an episode open the worker
  idles on a timed wake and presses the same chord once more when every
  latch has expired (field finding 2026-10-06 — without the stop, the
  stream runs forever and the NEXT fight's start press toggles it off
  mid-fight); a chord cleared or a mirror death mid-episode closes the
  episode without pressing. No foreground gate (decided
  2026-10-06): the chord is the user's own Discord bind, so it fires
  wherever focus is — its original Discord-foreground check never
  worked (wrong DLL plus the unpinned-HWND truncation) and was removed
  rather than repaired. The send is an injected seam spelling the stored
  chord through `spell_chord` (produced characters resolve through
  `keylayout.char_vk`, position tokens through `preview.gestures.vk_for`
  — one VK table, not two). It imports nothing from `ui`; push literals
  live in `ui/api.py`.
- `streaming/` — the combat Go Live mirror (#312): `mirror.py` is the
  streamable window Discord pins — one borderless `WS_POPUP` window created
  at `HWND_BOTTOM`, never activated (`MA_NOACTIVATE`), never minimized
  (`WS_MINIMIZEBOX` stripped, `SC_MINIMIZE` swallowed — a minimized mirror
  stops compositing and the stream pauses), parked cloak-primary
  (`DWMWA_CLOAK`; `park_mode` stays honest, covered on-desktop is the
  fallback — never off-desktop, that freezes the composed surface), showing
  one DWM thumbnail of the focused admitted EVE client (the house title
  rule, not a substring). Sticky last client on non-EVE focus; source death
  releases routinely and stays sticky; rebind is unregister + re-register
  (DWM has no retarget). `Mirror.handle_message` is the wndproc as a plain
  method — every branch unit-tests on Linux with fake libs
  (`tests/test_streaming_mirror.py`); `main()` owns only window + pump +
  hook, and the supervisor (#317) owns process lifetime. The mirror never
  sends input to EVE and never touches a client's position, size or
  z-order. Packaged as its own frozen build (`packaging/mirror.spec`,
  windowed — the registered process must hold exactly one top-level
  window), collected into `dist/Wingman/_internal/bin` by the shared
  build action strictly after the app build — the path
  `paths.mirror_exe()` resolves (#318).
- `eveauth/` — shared EVE SSO: identities, grants, PKCE, JWT validation, the
  loopback listener, DPAPI wrapping. Capability-agnostic; Skills and
  Fittings both authenticate here and neither imports the other. The
  per-character gate serialises token refresh against re-consent.
  `eveesi.py` is the one ESI transport (path hardening, bounded retries,
  ETags, error-limit headers); the `eveskills/esi.py`, `sso.py`, `jwt.py`,
  `dpapi.py`, `loopback.py`, `tokens.py`, `application.py` modules are
  compatibility re-exports and new code imports `eveauth`/`eveesi` directly.
- `eveskills/` — skill-plan evaluation over ESI reads. `controller.py` is the
  **only writer** of the skills state document; every read-modify-write happens
  under its lock with the save in the same critical section. `evaluator.py`,
  `plans.py`, `training.py` are pure.
- `evefittings/` — personal fittings library and cross-character copy.
  `controller.py` is the single writer of the consolidated library
  (`store.py`); `model.py` is pure. Every ESI write records an on-disk
  intent first so a crash mid-copy cannot duplicate a fitting.
- `evesettings/` — copy one character's/account's EVE settings onto others,
  backup first. Copy loops never abort on first failure; they report per target.
  `codec.py` is the only module that knows a `.dat` has structure; it drives a
  bundled sidecar (`packaging/settings-codec/`, our own crate) that is a pure
  stdin/stdout filter and never opens a file. `formations.py` and
  `formation_sharing.py` are pure and speak meters.
- `wanderer/` — default-off. Two pipelines, deliberately separated: (1) the
  original read-only map names for current primary preview sessions (2) the
  one deliberate write pipeline, pre-jump prime staging (#281, ADR 0001 in
  `docs/adr/`): `staging.py` POSTs a bounded prime record (J-code, finisher
  flags, event id) with a **prime token** — a second DPAPI-protected
  credential, stored and enabled independently of the preview token; the
  empty field is the feature's off switch. Only a single-selected-bookmark
  Set Root primes, and the clipboard flow is byte-identical with the feature
  on or off (pinned by `tests/test_engine_invariants.py`). The Wanderer
  server consumes the prime at most once, inside the tracked movement flow
  (upstream guarzo/wanderer#163); a 200 means staged, never consumed. The
  one passive readback is `controller.prime_lifecycle()` (#353): the newest
  prime's word (`staging`/`staged`/`consumed`/`failed`) for the status
  strip's dot. Consumed is client-side inference — the worker's fresh
  identity join answering the origin character out of the origin system is
  the same condition the server consumes on — and the Api relays it as
  `prime_state` on the existing `onEveStatus` push. Grey is "no word": a
  stage older than the 15-minute consume window answers None (green would
  be a lie), while `failed` persists until the next Set Root. The Api also
  synthesizes `staging` while a #349 parked retry is alive — the controller
  was never handed that prime — bounded by the same window on the capture's
  own `captured` clock.
  `model.py` pins the deployed v1 snapshot contract; `credentials.py`
  DPAPI-protects the entire URL/map/token binding separately from settings
  (the prime token has its own document). `client.py` makes one bounded HTTPS
  attempt; `worker.py` retains one HTTP lane
  (Test included) and an independent monotonic expiry owner. A 304 never renews
  location deadlines; 401/403 headers clear cached names before body reads finish.
  `controller.py` persists before reconfiguration and fences the host generation
  before worker admission. Host callbacks only cache detached revision/session
  snapshots; separate controller handoff/health owners do the work. No network,
  disk, DPAPI or page work belongs on discovery, telemetry, expiry or the native
  pump. PreviewHost's coalescing metadata mailbox is keyed by full ClientSessionId,
  bounded by its current admitted roster (not recent-name CAP64); only its pump
  touches the existing two-line label. Final shutdown detaches/closes metadata
  admission before native destruction and retains timed-out owners. No location
  history, ESI/OAuth, fleet-sharing publication or companion dependency; the
  prime pipeline above is the single, narrow exception to no-map-writes
  (ADR 0001).
- `fleetsharing/` — default-off publisher of projected fleet telemetry to an
  external relay: `projection.py`, `crypto.py`, `model.py`, `state.py` are pure
  or local-persistence seams; `client.py` is the signed transport; `worker.py`
  is the coalescing publisher. Gated by `settings.validated_fleet_sharing`.
- `watcher.py` — polls the recording folder (not FS events); a file is announced
  only after its size holds steady across consecutive polls **and** a
  share-mode-0 open proves no one still holds it. The second condition is not
  redundant: OBS's muxer flushes in bursts (measured 17-20s apart on a quiet
  scene, against a 9s settle), so a steady size alone re-announced the same
  in-progress recording once per flush for the length of the recording.
- `upload/` — the Uploader runtime. `controller.py` owns the rows, the
  durations/link stores, the probe drain, the upload worker, Retry, Cancel
  and the combat-log post; `ui/api.py` keeps one-line facades and one literal
  `_push` adapter per `publish_*` port. `gate.py` is the work gate that
  upload, the app updater and Quit all claim against — **one** instance,
  built in `Api.__init__` and injected into the controller, because the
  updater and `_claim_quit` still live on the bridge and a gate they cannot
  see would let an installer launch over a running upload.
- `uploader.py`, `stitch.py` (bundled FFmpeg), `combatlog.py` + `discord.py`,
  `library.py`, `durations.py`, `links.py`, `settings.py`, `paths.py`,
  `atomicio.py`, `updates.py` (release discovery with strict validation),
  `fightrecorder.py` (the OBS plugin), `obsconfig.py`, `evewindows.py`,
  `autostart.py`, `procid.py`. `durations.py` and `links.py` are the same
  `(size, mtime)` key for two different reasons — a stale duration is
  cosmetic, a stale link opens the wrong video — which is why only the first
  one prunes.

**UI layer** (`wingman/ui/`): `preflight.py`, `window.py` (construction,
lifecycle, `MIN_WIDTH`/`MIN_HEIGHT`), `chrome.py` (the resize border a
frameless window does not get), `copy.py` (every user-visible string the UI
decides, as pure functions), `rows.py` (the recording row model as the page
sees it), `scheduler.py`, and two auxiliary always-on-top windows,
`sigbar.py` and `fleetbar.py`, each with its own page.

**Web layer** (`wingman/web/`): `app.js` is the shell and bridge client with a
strict `WM.HANDLERS` allowlist; one route/screen per JS file, loaded by
`index.html` in this order: `characters`, `bookmarks`, `fleet`, `previews`, `wanderer`, `companions`, `fleetsharing`, `alerts`,
`evesettings` (the Profiles route), `formations`, `uisetup`, `list`, `panel` (upload
panel, status strip, dialog layer), `settings`, `skills`, `fittings`,
`firstrun`, `streaming`, `dev`. `fleet.js` owns Fleet telemetry's local display settings and
its global status-strip toggle; its boot hydration is independent of section
visibility. Section re-entry retries only failed initial hydration, never adds
reads after success. `fleetsharing.js` owns the shared setup view, not worker lifetime.
`wanderer.js` owns the Wanderer API section's Map connection card (its own
Settings section since #301, no tabs); health pushes
never overwrite field drafts. The form takes a full map URL and token; Python
extracts the server address/map identifier, preserving the saved binding format.
Test saves the submitted connection; blank tokens reuse only the current normalized
binding, and Remove clears the server address, map identifier and token
while retaining the independent enable preference. Both credentials (preview token and prime token) have their own write lane:
Enter in the field, or the Test connection click, which carries a pasted
Bookmark API token draft after the connection write settles. The prime token
is optional; while blank, Set Root primes nothing and staging stays idle.
`WM.route` switches destinations, `WM.section` switches
Settings groups; both have enter/leave contracts.
`streaming.js` owns the Discord streaming card: the mirror row is
tick-rendered while visible, but the consent chord row renders only on
entry and its own commits — a poll tick must never fight an armed
capture. Chord capture is page-level (the Bookmarks pattern) through the
one ADR 0002 seam; if a real Discord swallows or double-fires the
keydown, the fallback is the previews' native-armed capture path.
The armed row (#320) is status, not a draft: tick-pushed while visible
(the worker's transitions plus the re-arm the clock flips), saying
armed/held/standby and who fired — never live. The quiet field is the
scoped exception to tick-rendering: a held draft is never overwritten
by a push, and it commits on Enter only, clamped value echoed back.
Uploading and Previews also have
static task subpages: `WM.settingsTab(section, tab)` dispatches `wm:settings-tab`
without section re-entry or reads; `WM.openSettingsSection(section, tab)` supports
explicit subpage links. Hidden panels retain drafts and scroll, but tab changes
cancel Preview capture/pending focus and mask a revealed webhook. Leaving is load-bearing
(keybind capture listeners must disarm). `dev.js` renders the page with fake
data in a plain browser via `?dev=1` — the only file that fabricates data,
inert in the app. `fleetbar.html`/`sigbar.html` are separate documents that
do **not** load `app.js`: their handlers are bare `window.onX` globals and
their bridge calls go through a local `send()`, so the allowlist and its
tests do not see them.

## Working on the UI

**Nothing in the pytest suite renders the page.** Most web guards are lexical;
the Node smoke gate executes top-level page scripts, and focused Node harnesses
execute production modules against DOM/bridge doubles (including setup's real
route/owner wiring), not CSS or WebView2. Handlers register at the top of each
module's IIFE, so one bad name throws mid-module and every registration below it
silently never runs — the screen loads as an inert, empty copy of itself with no
error anywhere. Assume a new screen is broken until opened by hand, and treat
`docs/smoke-checklist.md` as part of the change.

The lexical guards cover conventions beyond the focused runtime harnesses;
keep them and the executable smoke gate green and extend them with new conventions:
- `test_bridge_contract.py` — every `_push("name")` in `ui/api.py` exists in
  `WM.HANDLERS`, every `WM.send('name')` exists on `Api`, every handler has
  exactly one owner, and facades delegate to their controller.
- `scripts/js_smoke.js` (run by CI's `checks` job and by `test_js_smoke.py`
  where node is on PATH) — the **executable top-level** gate: loads `app.js` and
  every `<script src>` of all three pages under node with a DOM stub and
  fails on anything an IIFE throws at top level (unknown handler names,
  misspelled identifiers, missing `WM.*` members, wrong script order). It
  cannot catch a handler body failing on a real payload, a missing element
  id, or CSS; only synchronous top level runs, never timers or listeners.
- `test_page_conventions.py` — the mechanical half of `DESIGN.md`.
- `test_engine_invariants.py`, `test_no_tk.py` (Tk is gone and must stay gone),
  `test_packaging_completeness.py`, `test_packaging_version.py`.

Hard rules from `DESIGN.md` worth knowing before you touch a screen:
- Checkboxes/radios must use the `.check`/`.radio` wrappers; a bare input is a
  white Win32 widget on a dark card.
- Never `window.confirm/prompt/alert` — use `WM.confirm` / `WM.prompt`. A
  page-initiated dialog is owned by the page; Python's `_confirm` exists for
  workers that must park until the user answers, and it is never called from
  a bridge method.
- `hidden` needs an explicit `[hidden]` override on any selector that sets a
  display.
- Colours are decided only by `:root` tokens. 4.5:1 text contrast, 3:1 focus.
- Settings has no Save button: every field commits through a per-field endpoint
  returning `{applied, persisted, error}`. Discrete controls commit on change;
  free text commits on Enter or an explicit button, never on blur. Wanderer's
  bound map URL/token fields are the scoped grouped exception: Test saves the connection,
  while each field still owns its drafts. Nothing commits before the first payload
  renders.
- Title-bar space is the scarce resource; `MIN_WIDTH`/`MIN_HEIGHT` in
  `ui/window.py` are **logical** pixels, measured not derived, so the CSS
  viewport floor is 840x625 at every scaling — not 840/scale. Do the
  arithmetic before adding a destination.

## Conventions

- Comments here carry the *why*, often naming the incident that caused the rule.
  Match that: explain the tradeoff, not the code. Do not delete a comment because
  its rule looks arbitrary. Em dashes are house style.
- Ruff lint selects `BLE` (blind except) among others; every new `# noqa: BLE001`
  must state why the exception is swallowed. `E501` is off — the formatter owns
  line length (88).
- `packaging/` and `*.md` are excluded from ruff (`force-exclude = true`); the
  design/plan `.md` files under `docs/history/` are historical records of
  completed work and are not reformatted or corrected after the fact — code
  and tests cite them by path and line. Finished design/plan docs under
  `docs/` move there; `docs/reference/` holds shipped reference material.
  The repo root keeps only `README.md`, `AGENTS.md`, `CLAUDE.md`,
  `PRODUCT.md`, `DESIGN.md` and `THIRD-PARTY-NOTICES.md` (the last is
  shipped by the installer).
- `[tool.setuptools] packages` is an explicit list — a new subpackage must be
  added by hand or it installs cleanly and fails at import in the frozen build.
- Anything derived (counts, key lists) must be derived or asserted in a test, not
  retyped; hand-kept copies have drifted into user-visible text before.
- `tests/conftest.py` redirects `LOCALAPPDATA` per test (autouse), so all state
  paths land in `tmp_path`. Don't stub `paths.settings_file()` instead.
- `pywebview==6.2.1` is pinned exactly; treat an upgrade as a change needing a
  full manual smoke pass.
- `credentials.py` holds placeholders in the source tree; real OAuth client
  config is injected from secrets by `release.yml`. Never commit real values.
- Pull requests target `elboaf/FlyGD-Wingman` `main` from a branch pushed to
  the `fork` remote; pass `-R` to `gh` explicitly, it guesses wrong.
