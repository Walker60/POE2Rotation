# POE2 Rotation Bot

A small Tkinter tool for defining skill rotations, saving them, and binding each one to
its own global hotkey. When a bound hotkey is pressed, the rotation's key sequence is
sent to whichever window currently has focus (intended to be Path of Exile 2).

## Setup

```
pip install -r requirements.txt
```

`tkinter` ships with the standard python.org Windows installer — verify with
`python -m tkinter` (should open a small test window). It is not a pip package.

The app uses a single dark theme in the style of PoE MultiTool (charcoal
backgrounds with gold accents), plus its own themed replacements for every
confirm/error/input dialog so those match too. The Windows title bar and menu
bar keep the system's colors; that's a Windows limitation, not a bug.

## Running

```
python main.py
```

The `keyboard` library installs a low-level system-wide keyboard hook. This usually
works fine unrelated to admin rights, **except**: Windows blocks a lower-privilege
process from sending input to a higher-privilege (elevated) window (UIPI). If POE2
(or its launcher) runs elevated, this bot must also run elevated — as Administrator —
or its keystrokes will silently not reach the game. If hotkeys or keystrokes don't
seem to work at all, try running from an elevated terminal first to rule this out.

### Controller output

A step can press a button on a virtual Xbox 360 controller instead of a keyboard key
(see "Controller-encoded steps" below). This works via `vgamepad`, which needs the
ViGEmBus driver (a real Windows kernel driver, not just a Python package) installed
and running. Running from source, `pip install -r requirements.txt` installs it
automatically as a side effect — expect one UAC/admin prompt during that install; it's
one-time and unrelated to whether the bot itself needs to run elevated (see the
keyboard-hook note above — that's a separate concern). The driver is properly signed
and works fine with Secure Boot and driver-signature enforcement both enabled — no
settings need to be changed for it. (If you go looking for "ViGEmBus" online, note the
upstream project renamed in 2023; functionally unaffected either way.)

**Using the pre-built .exe instead?** There's no `pip install` step on your machine at
all, so that automatic driver install never happens — the first controller-encoded step
you fire will fail with an error like "vgamepad could not be imported ... Details:
VIGEM_ERROR_BUS_NOT_FOUND" (ViGEmBus's own error code for "the driver isn't installed").
Fix it from inside the app instead: **Settings → Controller → Install ViGEmBus
Driver...** (also a one-time UAC/admin prompt) — it runs the very same installer
`vgamepad` ships with itself, just without needing a separate `pip install` to trigger
it. Safe to click even if you're not sure whether it's already installed.

**Virtual controller created, ViGEmBus running, but PoE2 still doesn't react to a
controller-encoded step?** The most likely cause on desktop Windows (this isn't Steam
Deck-specific) is **Steam Input**: if it's enabled for PoE2 (Steam → Settings →
Controller → General Controller Settings, or PoE2's own Properties → Controller), Steam
intercepts every XInput controller system-wide and only forwards what it detected at
its own startup to the actual game — the same class of problem as the Steam Deck's own
Steam Input section below, just Windows's version of it. Two ways to fix it:

- **Disable Steam Input for PoE2 specifically** (PoE2 → Properties → Controller →
  disable/override Steam Input for this game) so PoE2 reads the virtual controller
  directly — it has native XInput controller support, so this needs nothing else.
- Or make sure the virtual controller already exists *before* PoE2 (and Steam) start:
  poe2bot creates it as soon as the app opens if **Active Device** is already set to
  **Controller** (Settings → Active Device), rather than waiting for a rotation's first
  controller-encoded press — see `poe2bot/controller.py`'s `warm_up()`. Switching *into*
  Controller mode mid-session (Settings, or a rotation's own device toggle) does the
  same thing on the spot, for exactly this "game/Steam Input already running" case.

Either way, first confirm the virtual controller works at the OS level at all —
Control Panel → Devices and Printers → "Set up USB game controllers" (`joy.cpl`) should
show it reacting to a fired button — before assuming it's a PoE2/Steam Input problem
rather than a ViGEmBus one.

#### Playing with a real controller while rotations also fire (passthrough)

A game generally only reads from ONE controller at a time — confirmed on a real Steam
Deck, where PoE2 defaulted to whichever controller existed first (Steam Input's own
synthesized pad for the Deck's built-in controls) and simply never read a second,
separately-created one, correct identity or not (see the Steam Deck section below for
the full story). So if you want to keep actually playing with your real controller —
moving, aiming, everything — while poe2bot's rotations ALSO press buttons for you, you
can't just point the game at poe2bot's virtual pad instead; that gives up manual control
entirely.

**poe2bot handles this automatically once Active Device is set to Controller**: its
virtual pad continuously mirrors your real controller's *entire* state — both sticks,
both triggers, every button — merging in whatever a running rotation additionally wants
pressed (a button/trigger the rotation presses shows as pressed even if you aren't
physically touching it; one you're physically holding stays pressed even after the
rotation lets go of its own press). Point PoE2 at poe2bot's virtual pad (see above) and
it now behaves like your one and only controller: play normally, and rotations fire
right alongside you. Nothing to configure — this is what Active Device: Controller
already means, on both Windows and Linux/Steam Deck; see `poe2bot/controller.py`'s
`set_passthrough_enabled()`.

Two things worth knowing:

- Which physical controller gets mirrored is whatever **Controller index** (Settings →
  Advanced) already points at — the same "which one is your real, physically-held
  controller" setting the hotkey-capture side of the app already uses. On Windows, if
  that XInput slot is empty, the first other connected XInput slot is used instead.
- **Controllers XInput can't see (Windows).** When no Xbox-style (XInput) pad is
  connected, poe2bot falls back to a bundled SDL3 (`poe2bot/vendor/sdl3/`). SDL3 reads
  other pads directly, including the **Steam Controller (2026)** without Steam Input
  emulating an Xbox pad. Its trackpads, grips (L4/L5/R4/R5) and QAM button aren't
  mapped; bind the standard buttons, or map a grip to a key in Steam. The log shows
  `SDL controller connected: …` when it picks one up.
- Analog sticks are pure passthrough (a Step's Key is always a button/trigger name,
  never a stick axis, so there's no rotation input to merge in for them). **Confirmed
  on real Deck hardware**: unlike most generic joysticks, the Deck's own (Steam
  Input-synthesized) pad already reports Y in XInput's up-positive convention directly
  — no sign flip needed, unlike the down-positive convention an earlier version of this
  wrongly assumed applied here too and which showed up as inverted vertical movement.
  Also confirmed: that same pad reports X/Y face buttons swapped relative to the naive
  "NORTH=top=Y, WEST=left=X" assumption — already corrected in
  `poe2bot/controller_input.py`'s `_KEY_CODE_TO_BUTTON`, affecting hotkey capture too,
  not just passthrough.

## Pre-built Windows executable and auto-update

Besides running from source (`python main.py` above), each release ships a
self-contained Windows bundle (a full Python + Tcl/Tk + every dependency, via
PyInstaller — see `packaging/windows.spec`) that needs nothing else installed. Download
[poe2bot-windows-x86_64.zip](https://github.com/Walker60/POE2Rotation/releases/latest/download/poe2bot-windows-x86_64.zip)
from the latest release, extract it anywhere you can write to (not Program Files, since
it replaces itself when it updates), and run the `poe2bot.exe` inside it.

After that, use **File → Check for updates** (or **Settings → Check for Updates**)
inside the app instead of downloading by hand again. It reads the latest release on
GitHub; if that release's version is newer than the running one, it downloads the
bundle, checks its SHA-256 against the release's checksum file, installs it in place,
then offers to restart into it. A running .exe's folder can't be replaced while it
runs, so on Windows "restart now" hands the swap to a short helper script that waits
for the app to close first. The version is shown at the bottom right of the main window.

### Publishing a release

Merging to `main` does not update installed copies. To ship, push a version tag:

```
git tag v1.1.0
git push origin v1.1.0
```

Don't publish from **Draft a new release** on GitHub instead: that release goes live
with no files attached until the builds finish. The **Release**
workflow ([`.github/workflows/release.yml`](.github/workflows/release.yml)) builds the
Windows and Steam Deck bundles, stamps them with the tag's version, and publishes one
release holding both, each with a `.sha256` checksum file, and auto-generated notes.
Installed copies see it the next time they check for updates. Running the workflow by
hand from the Actions tab builds both bundles as downloadable artifacts without
publishing anything, for testing a build.

Copies installed before tagged releases existed read the old rolling
`windows-latest`/`steamdeck-latest` pre-releases. While those exist, the Release
workflow also posts each new build to them, so those copies update themselves once
into a build that reads tagged releases. They can be deleted once no old copies remain.

## Steam Deck / Linux (experimental)

The app also has a Linux backend (window detection via X11/EWMH, real-controller
input via `evdev`) intended for running natively on a Steam Deck in **Desktop
Mode**, alongside Path of Exile 2 running as usual via Proton — the bot itself
does **not** run under Wine/Proton, just as an ordinary Linux process. This is
new and **unverified against real hardware** — treat it as a first draft to
debug on an actual Deck, not a finished, tested feature. If something doesn't
work, check the specific caveats called out in `poe2bot/focus.py` and
`poe2bot/controller_input.py`'s module docstrings first.

### Getting it onto the Deck

**Option A (recommended): the pre-built bundle.** Each release (see
"Publishing a release" above) includes a self-contained folder (a full Python
+ Tcl/Tk + every dependency, via PyInstaller — see `packaging/linux.spec`)
built on a Linux runner. **The very first time**, download
[poe2bot-steamdeck-linux-x86_64.tar.gz](https://github.com/Walker60/POE2Rotation/releases/latest/download/poe2bot-steamdeck-linux-x86_64.tar.gz)
from the latest release, extract it anywhere on the Deck, and run the
`poe2bot` executable inside it directly — no `pip`, `pacman`, or Distrobox
needed just to get Python/the dependencies in place.

**"Permission denied" running `poe2bot` (e.g. via Dolphin's right-click → Run
in Konsole)?** The extracted files lost their executable bit somewhere along
the way — common when a GUI archive tool extracts the archive or when
the destination is an SD card formatted exFAT/FAT32, since neither supports
Unix executable permissions at all — if that's the case, extract onto the
Deck's main storage instead (e.g. `~/Games/poe2bot`), not the SD card. Fix it
with `chmod +x poe2bot poe2bot.sh` from inside the extracted folder, in a
Konsole window. `poe2bot.desktop` (also in the bundle) is a double-clickable
launcher that doesn't need a terminal at all — the very first double-click,
KDE will ask whether to trust/execute it; choosing to do so is safe, it just
runs `poe2bot.sh` right there.

**Permission error accessing `logs` (or `rotations`/`app_state.json`), even
though launching itself no longer prompts for sudo?** `poe2bot` stores those
directly inside its own folder (see `config.py`'s `BASE_DIR`) — if it was ever
launched with `sudo` before (e.g. before setting up
`packaging/setup-steamdeck-permissions.sh` below), whichever of those got
created that way are now root-owned, and a later non-sudo launch can't write
to them. One-time fix: `sudo chown -R "$USER:$USER" .` from inside the
poe2bot folder (or pass that folder's path as an argument to
`setup-steamdeck-permissions.sh`, which does the same thing). Nothing recurs
after this — going forward everything is created as your own user.

**After that**, use **File → Check for updates** inside the app itself
instead of repeating this by hand: it reads the latest release, and if its
version is newer than the running one, downloads the Steam Deck bundle,
verifies its checksum, installs it in place, then offers to restart into it.
This self-update mechanism is not yet confirmed on real Deck hardware — see
the rest of this section for what still has to be true regardless of how you
got the app onto the Deck, and report back what breaks.

**Option B: install everything yourself**, e.g. inside
[Distrobox](https://github.com/89luca89/distrobox) (a container that doesn't
require Developer Mode's permanent read-write unlock, recommended since
SteamOS's own root filesystem is read-only) — install Python 3 + `tk`
inside it, then `pip install -r requirements.txt` (`python-xlib` and
`evdev`, the two Linux-only additions, are pulled in automatically via
environment markers; they're never installed on Windows).

### What has to be true either way

- **An X11 session**, not Wayland: `steamos-session-select plasma-x11-persistent`.
  `keyboard`/`mouse`/`mss` (hotkey capture, input injection, screen/pixel capture)
  have no Wayland support at all, on any platform, so this isn't optional.
  (SteamOS has moved to Wayland-by-default for Desktop Mode; the X11 session is
  still selectable as of this writing, but Valve's long-term direction is Wayland
  — if a future SteamOS update drops the X11 desktop session, this whole approach
  needs revisiting.)
- **Permission to read/write `/dev/uinput` (virtual controller output) and
  `/dev/input/*` (real controller input) without root** — add your user to the
  `input`/`uinput` groups (or an equivalent udev rule); `vgamepad`'s own Linux
  docs describe the exact steps, or just run
  [`packaging/setup-steamdeck-permissions.sh`](packaging/setup-steamdeck-permissions.sh)
  once (`sh setup-steamdeck-permissions.sh`, then log out and back in) to do
  it for you. Skipping this is exactly why launching poe2bot might currently
  need a sudo password every time. If running inside a container (Option B,
  or if you choose to run Option A's bundle inside one too), it also needs
  device passthrough for both of those.

**"You must be root to use this library on linux" even with all of the above
fixed?** `keyboard` and `mouse` (hotkey capture, see the note under "An X11
session" above) both hard-code this exact check in their own Linux
backends — a bare `os.geteuid() != 0`, not an actual attempt to open
`/dev/input/*`, so it fires regardless of whether device permissions would
actually allow it. Since that's genuinely all root was ever needed for here,
and it's already fixed by the udev rule/group membership above,
`poe2bot/hotkeys.py`'s `_patch_linux_input_libs_root_check()` neutralizes
this specific check on Linux at startup rather than actually running as
root — no separate step needed, this applies automatically.

**Still getting a permission error after all of the above?** Rather than
keep chasing individual permission gaps one at a time,
[`packaging/launch-steamdeck-sudo.sh`](packaging/launch-steamdeck-sudo.sh)
(also in the bundle, and what `poe2bot.desktop`'s double-click launcher now
runs) just runs poe2bot under `sudo`, prompting for your password every
launch — a straightforward fallback rather than the passwordless setup
above. Needs a real terminal for the password prompt (Dolphin's right-click
→ Run in Konsole, not a plain double-click of the `.sh` itself). One
consequence: everything poe2bot creates (logs, rotations, `app_state.json`)
becomes root-owned again while using this — see the earlier note on that if
you ever go back to the non-sudo setup afterward.

**Virtual-controller output** (a step that presses a button on the emulated
controller — see "Controller output" above): `vgamepad`, the same library
`poe2bot/controller.py` already uses on Windows, ships its own native Linux
backend built on the kernel's `uinput`/`evdev` subsystem — no ViGEmBus, no Wine
involved. `poe2bot/controller.py`'s `warm_up()` creates the pad right at app
startup (silently, before you ever press anything) instead of waiting for a
rotation's first controller-encoded press, specifically so it already exists
before PoE2 and Steam Input start looking for controllers — both typically
enumerate joysticks once at their own startup and may never notice one that
only appears later as a hot-plug event.

**Confirmed and fixed**: vgamepad's Linux backend creates its uinput device
with no vendor/product/bus-type identity of its own (unlike its Windows
counterpart, a real ViGEmBus-emulated pad with genuine Xbox 360 IDs) — so it's
perfectly visible at the raw evdev/joystick level (`evtest`/`jstest`, or a
physical Deck button, all still work fine) but invisible to SDL2's
gamecontroller layer, which is what most modern games (Proton/Wine builds
included, PoE2 among them) actually use to recognize a device as an
Xbox-360-shaped controller at all — it matches primarily against a known
vendor/product ID database, and a device with no recognized ID in it is
skipped entirely, however button-shaped its raw capabilities are. This is a
documented SDL2 limitation, not Proton- or Steam-Input-specific — trying a
"GE" Proton build (extra controller-support patches, otherwise worth trying
for other Proton-level quirks) does not fix this particular problem.
`_patch_linux_vgamepad_identity()` works around it by presenting the pad with
a real Xbox 360 controller's identity (BUS_USB, VID 0x045E, PID 0x028E,
matching what Linux's own `xpad` driver reports for a genuine one) the moment
it's created — no manual step needed, this applies automatically on Linux.

**Confirmed on real Deck hardware**: with that identity fix in place, the pad
shows up correctly (`cat /proc/bus/input/devices` — look for an "Xbox 360
Controller" entry with `Vendor=045e Product=028e`) and PoE2 genuinely does see
it, but doesn't necessarily *default* to reading from it. Steam Input creates
its own virtual gamepad to represent the Deck's built-in controls (a separate
device, `Vendor=28de Product=11ff`, typically named something like "Microsoft
X-Box 360 pad 0") — since that one exists continuously from Steam's own
startup, well before poe2bot ever creates its own pad, PoE2 generally landed
on IT as "Controller 1", leaving poe2bot's own pad as "Controller 2" (or
later) in PoE2's own controller-selection setting. **Fix**: in PoE2's own
Controls/Input settings, switch the controller PoE2 reads from to the other
detected one (poe2bot's, not Steam's) — a two-second in-game setting change,
not a poe2bot bug or a Proton/SDL issue. If you're not sure which is which,
open PoE2's control-remapping screen (put an action into "press a button to
bind" mode) and fire a controller-encoded step via the step editor's **Test
Run** button (not a physical Deck button) while it's listening — whichever
controller reacts is poe2bot's.

**Confirmed full working sequence on real Deck hardware** — this exact order
matters:

1. Launch PoE2 (through Steam) and log all the way in (character select or
   further) **before** starting poe2bot.
2. Start poe2bot (as a Steam shortcut — see below for why that matters).
3. In PoE2's own Controls/Input settings, switch the active controller to
   poe2bot's pad (see above for how to tell which one is which).

Doing it in this order avoided a further problem entirely: starting poe2bot
(and so creating its virtual pad) *before* PoE2 had fully logged in made PoE2
see two controller-shaped devices already active at that early checkpoint and
drop into local co-op mode — trying to fix that after the fact (e.g.
disabling Steam Input's synthesized device in Wine via
`protontricks <PoE2's App ID> winecfg`'s Controllers tab) turned out to be
unnecessary once poe2bot was simply started *after* login instead. If you
still land in co-op mode following the order above, that Wine-level disable
is the next thing to try, but it wasn't needed on the hardware this was
confirmed against.

If a button still isn't recognized in-game even after confirming you're
reading from the right controller in PoE2's own settings:

- Confirm the pad exists *at all* at the OS level first: `cat
  /proc/bus/input/devices` (look for the "Xbox 360 Controller" entry, now with
  `Vendor=045e Product=028e`) or `evtest`/`jstest` right after launching
  poe2bot. If it's missing here, this is a `/dev/uinput` permissions problem
  (see above), not an SDL/Proton one.
- If it's present at the OS level but PoE2 still doesn't react at all (not
  even in the control-remapping screen's "press a button" listening mode),
  check whether **Steam Input** is the layer swallowing it: Steam Input
  generally only manages devices it saw when Steam itself started, so try
  restarting Steam (or the whole Deck) with poe2bot's virtual pad already
  present, or temporarily disabling Steam Input for PoE2's non-Steam shortcut
  (Properties → Controller) to see if input reaches the game at all with
  Steam Input out of the way entirely.

Recalibrate every rotation's image/pixel conditions fresh on the Deck's own
display — a template captured on a Windows PC's screen won't match the Deck's
rendering, the same as moving between any two different screens today.

**The Deck's own built-in controls (buttons/sticks/trackpads) won't show up
for a physical-press capture (e.g. a rotation's "Bind Hotkey...") out of the
box.** They're normally owned by **Steam Input**, which only creates a
generic virtual gamepad for a game Steam is actively running/targeting — a
plain terminal-launched app in Desktop Mode never gets one, so `evdev`
genuinely has nothing gamepad-like to find (this isn't a bug; if it happens,
poe2bot's log will list every `/dev/input` device it actually saw, none of
them recognized as a gamepad — check `logs/poe2bot.log` for that dump if you
want to confirm this is what's happening on your setup before trying the fix
below). This also means the Deck's own controls can't actually *trigger* a
rotation while playing until one of the two fixes below is in place, even
after a hotkey is bound to one of their buttons. Two ways to make the Deck's
own controls visible as a real evdev gamepad:

- **Add poe2bot as a non-Steam shortcut and launch it through Steam** (Desktop
  Mode → Steam → Games → "Add a Non-Steam Game" → point it at **`poe2bot.sh`**,
  not the bare `poe2bot` executable next to it — Steam's file picker only
  offers a handful of recognized extensions (`.sh`, `.AppImage`,
  `.application`, ...), and the actual PyInstaller-built `poe2bot` binary is a
  plain, extensionless ELF executable, the normal Linux convention, so it
  never shows up there at all. `poe2bot.sh` is a one-line wrapper
  (`packaging/launch-steamdeck.sh`, copied into every build) that just execs
  the real binary from the same folder — nothing else about running it
  changes. Launching it this way, rather than directly from a terminal, is
  what gets Steam Input to engage and expose a virtual Xbox 360 controller
  the same way it does for an actual game; `evdev` should then find it like
  any other gamepad. Unconfirmed against real hardware yet — if Steam Input
  doesn't engage for a plain utility app this way, or the virtual pad it
  creates isn't visible system-wide to a process Steam didn't itself launch,
  this needs another approach.
- **[Handheld Daemon (HHD)](https://github.com/hhd-dev/hhd)**, a community
  project that exposes the Deck's built-in controls as a normal evdev gamepad
  independent of Steam/Steam Input entirely — the more robust option if the
  above doesn't pan out, at the cost of installing another piece of software.

Either way, a real USB/Bluetooth controller plugged into the Deck doesn't
have this problem at all — it shows up as a normal gamepad to `evdev`
regardless of Steam.

Both **choosing which button a step should press** (the step editor's **Map
Controller Button**) and **entering which button should trigger/cancel/
reset/pause a rotation** (each hotkey row's own **Map...**, next to its
"Bind...") work no matter what `evdev` can currently see — click a button's
name from a list instead of physically pressing it. Pick **Settings...
> Controller > Controller type: Steam Deck** first so that list shows
Deck-style labels (View/Menu, L1/R1/L2/R2) instead of Xbox ones (Back/Start,
LB/RB/LT/RT) — purely cosmetic, since every button still presses (or is
compared against) the same spot either way.

For a step's Key field, that's the whole story — nothing else needs to see
the Deck's own controls at all, since it's the bot's own *virtual* controller
being pressed. For a hotkey/cancel/reset/pause bind, Map... only fills in
the field's *value*; the Deck's own buttons still can't *trigger* it while
you're actually playing until `evdev` can see them for real, i.e. until one
of the two fixes above is in place — Map... just means you no longer need a
working physical capture merely to set the binding up ahead of time.

## Configuration

Every setting below can also be viewed and changed from **Settings... > Advanced**
without restarting the bot — the environment variable only supplies the very first
default, before you've ever changed it in Settings. Once you click Save there, the
new value is remembered in `app_state.json` and takes effect immediately.

- `POE2BOT_TARGET_PROCESS` — the game executable name the focus guard checks for
  (default `PathOfExileSteam.exe`). Verify the exact name via Task Manager > Details
  while POE2 is running — it may differ by storefront (Steam/EGS/standalone). Set
  this to `notepad.exe` to test the bot against Notepad instead of the game.
- `POE2BOT_PANIC_KEY` — reserved global hotkey that instantly stops every running
  rotation (default `f12`). Cannot be bound to a rotation.
- `POE2BOT_CONTROLLER_MIN_TAP_MS` — minimum press duration (ms) for a controller-encoded
  step with no Hold configured (default `40`). A virtual controller has no input queue
  the way a keyboard tap does, so an instant press+release risks the game's next input
  poll never seeing it; raise this if a controller step still doesn't reliably register.
- `POE2BOT_CONTROLLER_INDEX` — which XInput slot (0-3) is your real, physically-held
  controller (default `0`). Change this if a real controller plugged in alongside the
  bot's own virtual one ends up enumerated on a different slot.
- `POE2BOT_REQUIRE_GAME_FOCUS` — whether a rotation must wait for the game window to
  have OS focus before it'll fire at all (default `1`/on). Set to `0` to fire
  regardless of what's focused — only for testing against a target that never takes
  OS focus itself, or if the focus check itself is unreliable on your setup; leaving
  this on is what stops a cast from firing into whatever window you're actually
  looking at instead of the game. Unlike the four settings above, this one lives at
  **Settings... > Safety** (a plain checkbox, applied immediately), not **Advanced**.

**Settings... > Windows** also has **Show Hotkey Map...** (a snapshot table of every
rotation's Hotkey/Cancel/Reset/Pause keys across every folder, flagging any key used
more than once anywhere — same-folder sharing is already flagged when you bind a new
hotkey, but this catches a conflict introduced by editing a Folder field, or two
rotations in different folders independently choosing the same key) and **Open Logs
Folder** (the rotating `poe2bot.log`/`poe2bot.log.1`/etc. files, for reviewing a past
session after closing the app).

## Conditions (optional, per step)

Everything that gates whether a step fires, or changes how it fires, is a
**Condition** — a step can have any number of them. Each one is an
image/pixel/timer match plus an **Action** deciding what happens once it
matches:

- **Execute Step** — this step only fires while the condition matches.
  Every "Execute Step" condition on a step must currently match for it to
  fire at all (they're AND'd together).
- **Skip Step** — a veto: while this condition matches, the step is
  skipped this pass, regardless of any "Execute Step" conditions passing.
  Handy for "don't cast this while stunned/silenced" style checks.
- **Override Hold Time** — doesn't affect whether the step fires at all;
  while this condition matches, it overrides the step's Hold and/or Delay
  with its own **Hold override (ms)**/**Delay override (ms)** values instead
  (leaving either blank means that particular value is never overridden). For
  skills whose animation time changes while a buff is up (faster/slower
  attack or cast speed) without needing to touch the step's own normal
  timing. Read once per cast and used for both that cast's hold *and* its
  following delay, so if the underlying match stops holding partway through
  the post-cast delay, that delay still finishes out at the overridden value
  rather than switching mid-wait.

A condition can additionally be **Negate**d, which inverts whichever match it
uses (e.g. a "Fire" condition with Negate fires only while its image/pixel is
*absent*) — this applies uniformly regardless of Action.

Conditions are added from the **Add ▾** menu at the top of the Conditions
section (hover **What are these?** there for a one-line summary of each
kind). Three ways to calibrate what a condition actually matches against:

- **Image Condition...** — the window hides, drag a small rectangle
  tightly around an icon on screen, then confirm the capture. Best when the
  icon's whole appearance (shape, highlight, etc.) changes between its two
  states.
- **Pixel Condition...** — the window hides, click exactly on a single
  pixel that's a distinct, reliable color in one state (e.g. a bright border
  pixel on an icon), then confirm the sampled color. Cheaper than an image
  match and handy when a whole-icon capture isn't needed.
- **Timer Condition...** — no screen capture at all, just a number of
  seconds since this step's own last actual fire. Useful for a plain cooldown
  gate that has no reliable on-screen indicator to check instead.

These **always add a new condition** to the selected step (with
one of its conditions selected, the new one goes on that same step; with a
Condition Group or one of its conditions selected, into that group).
To **change an existing condition**, select it and use the buttons on the
**Match** line of the detail editor below: **Recapture Image...** /
**Recapture Pixel...** (picking the other type converts it), **Edit
Timer...** for a timer condition, and **Set Search Area...** / **Use Exact
Spot** for an image condition. Double-clicking the condition's row recaptures
it too. Name/Action/Negate/Wait/Hold/Delay carry over unchanged, since
recapturing only ever changes *what's being matched*, never what happens when
it matches.

**Condition Group (All / Any)** (also under Add ▾) combines several of a
step's own conditions with one rule — **All** must match, or **Any** one —
and one shared Action/Wait/Hold/Delay; the conditions inside it keep their
own match and Negate, but their own Action is ignored. Select the group and
use Add ▾ to add conditions into it, or drag existing conditions onto its row.

A newly added condition defaults to **Execute Step** with no wait — exactly
an always-instant gate. Select it (it's auto-selected right after adding) to
change its Action, Name, Negate, or the fields below — there's no separate
apply step, every change saves as you make it.

**An "Execute Step" condition can optionally wait instead of failing
instantly.** Set **Wait up to (ms)** above 0 and, if the condition doesn't
match yet, the bot polls it for up to that long (checking a few times a
second) before giving up on this pass and skipping the cast — this is what
used to be a separate "Cooldown Check" concept, now just any Execute Step
condition with a wait configured. Leaving it at 0 (the default) is an
instant, one-shot check with no waiting, suited to things like "is this buff
currently active" rather than "wait for this skill to come off cooldown."
The bot blocks the *entire* rotation for up to the wait time on that one
step, so a large value makes a fast rotation feel like it stalls on
whichever skill is still cooling down — it's not hung, it's waiting out the
timeout before moving on. "Skip Step" and "Override Hold Time" conditions
are always instant, one-shot checks; only "Execute Step" ever waits.

**Image matching defaults to a direct comparison against exactly the
calibrated spot, not a search.** In this default "exact" mode, a check takes a
screenshot of precisely the region you drew during calibration and compares it
directly against the saved template (mean pixel difference, scaled by the
Confidence field — higher Confidence demands a closer match). A pixel-match
check reads the single calibrated pixel and compares its color to the saved
color (Euclidean RGB distance, scaled by the same Confidence field), which is
cheaper still since there's no image to decode or diff. Neither mode searches
elsewhere on screen for the icon by default — this is deliberately cheap: no
sliding-window matching, so check speed doesn't scale with region size, and a
single check can no longer blow past a very low wait timeout on its own. The
trade-off is that both assume the icon/pixel is still exactly where it was
when calibrated — see "Moving a rotation to a different screen" below for what
happens (and what doesn't need recalibrating) when the game window's own size
changes.

**Image matching can optionally search a larger area instead.** After
confirming the tight icon capture, pick "Draw a new search area" and
click-drag a second, larger rectangle — or later, select the condition and
click **Set Search Area...** to draw (or redraw) just the area without
touching the captured icon; **Use Exact Spot** goes back to exact mode. When
you recapture the icon of a condition that already searches an area, the
confirmation offers **Keep the current search area**, so the two can be
updated independently. The check then searches anywhere within that
rectangle for the icon (via OpenCV template matching) rather than comparing
only the one exact spot. Use this for an icon that can visibly shift position
slightly (e.g. a UI panel that reflows when other buffs appear/disappear)
instead of recalibrating every time it moves. This costs more per check than
exact mode, scaling with how large the search area is, so keep it as tight as
you reasonably can — don't reach for it as a default. It's also a different
matching algorithm than exact mode (normalized cross-correlation, not mean
pixel difference), so a Confidence value tuned for exact mode is only a
starting point after switching to area mode; expect to retune it.

**Screenshots go through `mss`, not `pyautogui`/Pillow's `ImageGrab`** — for
both runtime condition checks and the calibration flow itself. Pillow's own
`ImageGrab.grab()` (what `pyautogui.screenshot()` uses underneath) always
captures the *entire* screen internally and crops it down afterward, no
matter how small the requested region is — for a check running many times a
second, that's a real, avoidable cost that scales with your monitor's
resolution; `mss` captures only the requested rectangle directly, so this is
what actually makes repeated checks fast rather than just a smaller region or
a cheaper threshold. It's also the only one of the two that works everywhere
this app runs at all: Pillow's Linux `ImageGrab` backend shells out to an
external `gnome-screenshot` binary, which doesn't exist on KDE Plasma (Steam
Deck Desktop Mode) — `mss` needs nothing beyond the X11 connection it already
requires.

## Moving a rotation to a different screen

A rotation calibrated on one monitor/computer keeps working after moving to a
different one at a different resolution — including a different aspect ratio
(e.g. 16:9 to ultrawide) — with no separate rotation to maintain and no manual
step. Every image/pixel condition quietly records the game window's client
rect (size *and* on-screen position) at the moment it's calibrated; if a later
check finds the game window is a different size, in a different position (e.g.
it's now on a different monitor), or both, it rescales that condition's
calibrated point/region (and the saved template's own size, for an image
condition) from the rect it was calibrated at to the current one before
checking, live, every time. Two conditions calibrated on different screens at
different times each rescale from their own reference rect correctly — this
is per-condition, not a single rotation-wide setting.

The rescale isn't a blind stretch from the top-left corner: each point keeps
its position relative to whichever screen edge (or the center) it was closest
to when calibrated — the same "anchor" model most game HUDs are actually built
on (health orb anchored to the bottom-left, flask bar anchored to bottom-*center*,
minimap to the top-right, and so on), and the same one UI frameworks like
Unity/Unreal use for exactly this "what should a UI element do when its canvas
resizes" problem. A resolution change with the *same* aspect ratio (1080p to
1440p to 4K) reduces to a plain proportional scale under this model, so that
common case works exactly as you'd expect; a resolution change that also
changes the aspect ratio additionally keeps each element anchored to its own
edge/corner rather than stretching it across whatever space the new aspect
ratio added or removed.

This is a best-effort transform, not a guarantee — it depends on the game's
HUD actually being built on that same anchor-per-element assumption, which
holds for the vast majority of ARPG UIs but isn't verified against POE2
specifically inside this tool. If a condition doesn't behave as expected after
moving to a new screen, **Test Match** shows exactly what it's comparing right
now, including a "Rescaled from WxH to WxH" (or, if just the window's position
changed, "Repositioned: game window moved from (...) to (...)") note whenever
a rescale actually applied, so you can tell at a glance whether the transform
or something else (e.g. a UI scale setting that also changed) is the actual
problem — recalibrate that one condition if so, the same as always.

A condition calibrated before this existed (or one only ever edited by hand)
has no recorded reference size, so nothing about it is rescaled — exactly its
pre-existing behavior. Recalibrating it (or double-clicking to redo its match)
records one going forward.

Image-match calibrations are stored as individual PNGs under `templates/`, named
by a random ID rather than the skill name, so rotations stay portable if you
rename or reorder things. Rotation JSON files reference these by filename only —
if you copy a `rotations/*.json` file to another machine or folder, copy its
matching `templates/*.png` file(s) too, or that condition will simply log an
error and read as not-matching (never crash) until recalibrated. Files no
longer referenced by any saved or in-progress rotation are cleaned up
automatically on save, delete, and app startup. Pixel-match and timer
calibrations don't need any of this — their values are just numbers stored
directly in the rotation's JSON, so they're already portable with no matching
file to copy.

While capturing, a **magnifier** follows the cursor, showing the pixels
under it enlarged with the exact pixel outlined, plus its coordinates — and,
while dragging a rectangle, its size. The **arrow keys** move the cursor by
one pixel (**Shift** + arrow: ten), including mid-drag, so edges can land
exactly where you want. **Escape** cancels; on Windows it's kept from
reaching the game while the capture is open, so cancelling doesn't also open
the game's menu.

Calibration spans every connected monitor, not just the primary one -- the
capture overlay covers the full virtual desktop, so an icon on a secondary
display (including one positioned above/left of the primary) can be captured
the same way as one on the primary monitor.

The step list shows conditions as indented rows nested under their step, with
an expand/collapse arrow — a step with any conditions starts expanded so
you'll always see one right after adding it, though a manual collapse doesn't
persist across further edits to the step list.

- **Double-click** an existing condition (or use **Recapture Image/Pixel...**
  under Match) to recalibrate its match (region or pixel, matching whichever
  type it already is) — its Confidence field starts
  pre-filled with its current value, and its Name/Action/Negate/Wait/Hold/
  Delay are all carried over unchanged; recalibrating only ever changes
  *what's being matched*, never what happens when it matches.
- Select a condition and click **Remove Selected** to delete just that
  condition, leaving the step and its other conditions untouched.
- Select a condition and type into the **Name** field to give it a label
  (e.g. "Bleeding") — it's shown in the list instead of the auto-generated
  "Pixel RGB(...)"/"Image WxH" description, purely cosmetic, and survives
  recalibration. **Confidence** (on the Match line) is how close a match
  must be, from 0 to 1; higher is stricter.
- Select a condition and click **Move Up**/**Move Down** (in Skill Steps), or
  just drag it, to reorder it within its own step. Reordering "Execute
  Step"/"Skip Step" conditions is cosmetic only (they're still combined the
  same way regardless of order); with more than one "Override Hold Time"
  condition on the same step, the first one (in list order) that currently
  matches is the one whose override applies.
- Select a condition and click **Test Match** to check, right now, how well
  it matches. It shows the **score** against the Confidence it needs (on the
  same 0–1 scale, with a bar marking the threshold), the saved icon next to
  what's on screen now — or, for a search area, the whole area with the best
  match outlined — and the MATCH/NO MATCH verdict (already reflecting Negate,
  if it's on). **Test Again** re-measures. With the icon showing in the state
  you want to match, **Set Confidence to X** sets Confidence just below the
  measured score, which takes the guesswork out of tuning it, especially
  after switching to a search area. Useful after the game window moves or
  resizes, or the UI scale changes, which is exactly when a match can
  silently start failing. Not meaningful for a Timer condition (there's no
  "since this step's last fire" to measure without a rotation running).

Copying a step (Copy/Paste, or copying a whole rotation) carries its
conditions along with it. Conditions with an image-match template participate
in the same template-file portability/cleanup rules described above.

## Section Gates (optional, rotation-level)

A **Section Gate** is the rotation-level counterpart to a step's own
Conditions above (called a "ConditionGroup" internally, in the code and
saved rotation files; older versions of the app called it a "Rotation
Condition"): instead of gating one step, it gates a whole block of steps nested under it
at once. Handy for a burst combo that should only run in its entirety while
some buff/debuff is up, without adding the same condition to every step in
that combo individually.

A Section Gate holds exactly one condition (an image or pixel match —
never a Timer condition, and never an AND'd list the way a step's Conditions
can be) and an **Action**:

- **Run Section** — every step nested in it only runs while the condition
  matches; while it doesn't, the whole thing is skipped this pass (no fire,
  no delay, for any step nested in it) and the rotation moves on to
  whatever comes after it.
- **Skip Section** — a veto: while the condition matches, the whole thing is
  skipped this pass, regardless of Run Section. Handy for "don't run this
  combo while stunned/silenced."

There's no Override Hold Time option and no Wait-up-to-ms polling at this
level (both stay per-step, on a step's own Conditions) — its condition is
always a single, instant check. A Section Gate can itself hold another
one nested inside it (up to 5 levels deep) — each level's own gate must
pass for anything inside it to run, so one nested inside another
effectively ANDs its own condition with every ancestor's condition above
it, without re-entering the same check on every inner step.

**Add ▾ > Section Gate (Image)...** / **Section Gate (Pixel)...** (in the
**Conditions** section) captures a match exactly like adding a step's own
Image/Pixel Condition and adds a new, empty Section Gate to the end of the
step list. Select it to set its Name/Action/Negate/Confidence in the
section's detail editor, which saves as you type. Adding always adds a new
one; to recapture an existing one's match, select it and use **Recapture
Image/Pixel...** or **Set Search Area...** on the detail editor's Match line
(or double-click its row) — Name/Action/Negate carry over unchanged. **Test
Match** checks a selected Section Gate the same way it does a step's own
condition — see Conditions above.

Steps end up nested under a Section Gate two ways: select it (or one
of its own nested steps/conditions) and click **Add Step**/**Add Sleep**,
which appends into it instead of the top level; or drag an existing step
onto its row to move it in — dragging a nested step onto a plain step's row
instead repositions it as a sibling of that step, wherever it lives, which
is how a nested step gets pulled back out to the top level or into a
different one. A Section Gate itself is nested inside another only by
dragging it onto the *middle* of that other one's own row — there's no "Add
Nested Group" button; Add ▾ > Section Gate always adds a
brand-new one at the top level, exactly as above. Dragging one onto
that same row's top or bottom edge instead repositions it as a plain
sibling of that one, which is how a nested Section Gate gets pulled
back out to a shallower level (including the top level) — handy since
hovering its row otherwise always means nesting into it, even when it's the
only row there is to drop next to. Move Up/Move Down and a plain drag
reorder a nested step within its own Section Gate, or a Rotation
Condition itself among whichever list it currently lives in (the top
level, or another one's own nested entries), the same way Move Up/Move
Down and dragging already work for a plain step. Removing a non-empty one
(Remove Selected) asks for confirmation first, since it deletes everything
nested inside it — steps and any further-nested Section Gates, at
any depth — along with it.

## Repeat and Combine Hold (optional, per step)

A step can fire more than once per pass with **Repeat** — set it above 1 and
the step fires that many times before the rotation moves on. With **Combine
Hold** off (the default), Repeat is just N independent copies of the step
back to back: press/hold/release, then Delay, then press/hold/release again,
and so on, N times. This works for a tap (Hold = 0) too — it just presses the
key N times with Delay between each.

**Combine Hold** changes this for a step that actually has a Hold: instead of
N separate hold+release+Delay cycles, the key is pressed once and held
continuously for Hold × Repeat, then Delay applies exactly once at the end.
For example, a step with a 50ms Delay, a 500ms Hold, and Repeat set to 3 —
with Combine Hold on — holds the key for 1500ms straight, then waits 50ms,
instead of holding-releasing-waiting three separate times. This is for skills
where holding longer does more (a charge-up attack, for instance) rather than
skills that need a fresh, discrete press each time. Combine Hold has no effect
(and isn't needed) on a tap, or when Repeat is 1.

Repeat only fires once through the step's own Conditions — they aren't
re-checked between reps, including any "Override Hold Time" condition,
which is captured once (before the first rep) and used for all of them.

## Multi-select, drag-and-drop, and clipboard

The step list supports multi-select (ctrl/shift-click, same as the rotation
list on the left) and drag-and-drop, on top of the buttons described above:

- **Drag** one or more selected rows to reorder them — drag a step (or
  several multi-selected steps sharing the same current group, or lack of
  one) onto a Section Gate's row to move it into that group, or onto a
  plain step's row to reposition it as a sibling of that step (wherever it
  lives — the top level, or any group); drag a Section Gate (or several
  sharing the same current parent) onto the *middle* of another group's row
  to nest it inside that group instead, or onto that same row's top/bottom
  edge to reposition it as a plain sibling of that group instead — this
  sibling-edge drop is what lets a group (or a step inside one) be dragged
  back out to a shallower level, all the way to the top level if you want,
  even when the only row available to hover is a single group with nothing
  else next to it to drop beside. Dropping a group onto itself or one of
  its own current descendants is refused (it would create a cycle), and
  dropping past 5 levels of nesting is refused too. Drag a condition (or
  several, multi-selected) to reposition it within its own step. A
  highlighted row shows where it'll land as you drag. Dragging a mix of
  groups/steps/conditions together, or conditions from more than one
  step at once, isn't supported — nothing happens rather than doing
  something surprising. Move Up/Move Down still work as a click-based
  alternative, moving a step or a group within whichever list it currently
  lives in, the same way dragging does.
- **Copy** copies every currently-selected step (with its conditions) to an
  in-memory clipboard; **Paste** inserts a copy of the clipboard's contents
  after whichever step/condition is selected (or at the end, if nothing is).
  The clipboard isn't tied to the rotation you copied from — copy some steps,
  switch to a *different* rotation in the left-hand list, and Paste to bring
  them over, conditions included (image-match templates are shared by
  reference, same as everywhere else in this app). Duplicating
  a step within the same rotation is now Copy then Paste rather than one
  click on a single "Copy Selected" button.
- **Copy Conditions** (in the Conditions section) copies only the condition
  rows you've selected (Ctrl/Shift-click to select several; selecting a Skill
  Condition Group's row copies the whole group). With only step rows
  selected, it copies all of those steps' conditions. **Paste Conditions**
  adds a copy of them to every selected step.
- **Remove Selected** deletes every currently-selected step and/or condition
  at once, not just the first one.
- Keyboard shortcuts, active whenever the step list has focus: **Ctrl+C**
  (Copy), **Ctrl+V** (Paste), **Delete** (Remove Selected). These don't
  interfere with normal copy/paste/delete while typing in the Name/Key/etc.
  fields — they only fire while the list itself is focused, not the whole
  window.

## Organizing rotations into folders

The rotation list is a folder tree, not a flat list — set a rotation's **Folder**
field (e.g. `Bosses/HardMode` for nesting) to group it under a collapsible folder
node instead of leaving it at the root. Folders exist purely because rotations
reference them: there's no separate "create an empty folder" step, and a folder
disappears from the tree once nothing is in it anymore (its now-empty directory
is removed automatically). A folder is just where the rotation's JSON file
physically lives on disk — it isn't duplicated inside the file itself, so there's
no way for the two to drift out of sync.

Two dedicated actions for reorganizing without editing rotations one at a time:
- **Right-click a folder → Rename Folder...** renames/moves it, taking every
  rotation inside it (and any nested subfolders) along in one action.
- **Right-click one or more selected rotations → Move to Folder...** moves all
  of them to a destination folder at once. Ctrl/Shift-click to select several
  rotations first.

## Exporting, importing, and recovering rotations

**Export...**/**Import...** (below New/Copy/Delete) share a rotation as a single
`.zip` file, without you having to separately hunt down and copy its matching
image-match template PNGs by hand — Export bundles the rotation's JSON together
with every template it actually references (nothing to do for a rotation with only
pixel/timer conditions, or none at all); Import reads that bundle back, writing each
template under a brand-new filename so it can never collide with (or silently
overwrite) anything already in your `templates/` folder. An imported rotation always
lands ungrouped, with a unique name (`" 2"`, `" 3"`, ... appended if there's already
one with that name) and its Hotkey/Cancel/Reset/Pause keys all cleared — another
person's keybinds mean nothing on your machine, and reusing them by accident risks
silently colliding with one of your own rotations. Bind its keys the same way as any
new rotation once it's imported.

**Right-click anywhere in the rotation list → Restore Last Deleted...** undoes the
most recent **Delete** — there's no Save button anywhere in this app (see below), so
this is the one safety net against a fat-fingered delete. It only remembers a single
step back: deleting a second rotation permanently discards whatever was in that slot
before it, so restore it before you delete anything else if you want it back. The
menu item is disabled whenever there's nothing to restore.

## Usage

1. Click **New**, give the rotation a name and, optionally, a Folder to group it
   under, add steps (optional display name,
   key, delay in ms, optional jitter, optional hold duration, optional hold
   jitter, optional repeat count — see "Repeat and Combine Hold" below), and
   choose **Once** (single pass) or **Loop** (repeats until
   re-triggered or the panic key is pressed) — a Loop rotation logs a "Lap N complete
   (X.Xs)" line to the Activity window at the end of every full pass, so its actual
   cycle time is visible without timing it by hand. Jitter randomizes the delay ± that
   many ms each time; Hold Jitter does the same for how long the key is held
   down — both make timing look less like a perfectly repeating macro. Leave
   either at 0 for exact, fixed timing. The step's Name (e.g. "Fireball") is just
   a label for the steps list — it doesn't affect what gets sent, that's the Key
   field. If you need the same skill more than once in a rotation, select it and
   click **Copy** then **Paste** rather than re-entering it (and recalibrating
   its conditions, if it has any) from scratch — the copy is inserted right
   after the original and can be tweaked independently from there (this also
   works for copying several steps at once, and for pasting into a different
   rotation entirely — see "Multi-select, drag-and-drop, and clipboard" below).
   **Add Sleep** adds a
   step with no key at all — just a deliberate pause (Delay ± Jitter, same fields
   as any other step) with nothing pressed, for spacing out a rotation without
   tying the wait to any particular skill. It shows up in the list as "Sleep"
   unless you give it its own Name. You can also turn any existing step into a
   sleep by clearing its Key field and selecting a different step (or letting
   it autosave, see below) to commit the change, or turn a sleep back into a
   real step by typing a key into it.

   **Disable Step**/**Enable Step** (in Skill Steps, next to Remove Selected)
   toggles whether the currently-selected step ever runs at all — a disabled
   step always shows grayed out in the list and is unconditionally skipped
   when the rotation runs (no fire, no delay, its own Conditions aren't even
   checked), regardless of its Key or anything else about it. Handy for
   temporarily pulling a step out of a rotation without deleting it and
   losing its calibrated conditions. The button is only enabled while
   exactly one step (or one of its conditions) is selected — nothing to
   toggle with a Section Gate's own row selected, or with nothing/several
   things selected.

   The **Enabled** checkbox (next to Mode) is the same idea one level up: unchecking
   it releases this whole rotation's Hotkey/Cancel/Reset/Pause keys (freeing them up
   for another rotation to use) without unbinding them — check it again and they all
   come back exactly as they were, no retyping. Unlike Active Folder scoping, this is
   per-rotation and has nothing to do with which folder is active.

   **Test Run** (top-right of the form) fires this rotation immediately, the same way
   pressing its real trigger hotkey would — including toggling a running Loop
   rotation off again on a second click — without needing to bind a hotkey first, and
   regardless of Active Folder scope or the Enabled checkbox above. It autosaves
   first, so what's on screen right now is exactly what runs; if the form doesn't
   currently save cleanly, the usual inline error explains why instead of firing
   something stale. Opens the Activity overlay automatically so you can watch it go.

   The **Activity** overlay floats, semi-transparent and always on top, over the
   game, so you can watch what each running rotation is doing without
   alt-tabbing. Drag its header to move it, drag the bottom-right corner to resize
   it, and click its ✕ to hide it (**Settings > Show Activity Window** brings it
   back). On Windows, clicking it never takes focus from the game, and it isn't
   listed in Alt-Tab. The game has to run in borderless or windowed mode for any
   overlay to show over it. The overlay hides itself during screen captures.
   It reopens where you last left it (if that's still on a connected monitor).
   **Settings > Windows** also has **Hide**, **Reset Position**, an opacity
   slider, and (Windows only) **Clicks pass through the overlay** — with that
   on, clicks go to the game underneath, so the overlay can't be dragged or
   closed by clicking; use the Settings buttons, or turn it off to move it.

   **Add Step** and **Add Sleep** create the step right away, with default
   values, just after the selected step (or at the end), and select it. The
   **Selected Step** fields below the list always edit whichever step is
   selected, and save as you type; with no step selected they're replaced by a
   prompt. A new step starts with no keybind *assigned yet*, shown as
   "(no key)" in the list (Name defaults to "Skill" so it's easy to find and
   rename). A step with no keybind assigned is skipped entirely when the
   rotation runs — no key pressed, no Delay waited out, straight to the next
   step — rather than pausing like a sleep step does. Type a key into it
   whenever you're ready and it behaves like any other step from then on.
   **Add Sleep** creates a real, deliberate pause (500 ms by default).

   Select **several steps** (Ctrl/Shift-click) to edit them together: the form
   shows the values they share and leaves a field blank where they differ.
   Changing a field (Delay, Jitter, Hold, Hold Jitter, Repeat, Combine Hold)
   sets it on every selected step; fields you don't touch keep each step's own
   value. Name and Key are per-step, so they're disabled while several are
   selected.

   **Undo** (Ctrl+Z, or **Edit > Undo**) and **Redo** (Ctrl+Y or
   Ctrl+Shift+Z) step back and forward through changes to the open rotation's
   step list — adding, removing, moving or editing steps, conditions, groups
   and section gates. A burst of typing in one field undoes as one change.
   History is kept for the rotation that's open and starts fresh when you
   open another one; rotation-level settings (name, folder, mode, hotkeys)
   aren't included.

   There's no Save button anywhere in this app — every edit (a field, adding/
   removing/reordering a step, a condition, a hotkey binding, renaming the
   rotation, all of it) is written to disk the instant you make it. A field
   that doesn't currently parse (e.g. a non-numeric Delay, or a blank one)
   just isn't saved yet — the field gets a red border and the exact problem
   is named right there in the form — and resumes saving normally the moment
   it's valid again; nothing invalid ever reaches disk.
2. Click **Bind Hotkey...** and either press a keyboard key or click a mouse button
   to trigger this rotation — it saves the instant you press/click it. Left/
   middle/right click and the two extra side buttons (mouse 4/5) are all supported.

   **Caution:** binding left or right click makes that button trigger the rotation
   *everywhere*, not just in-game — every left-click in Windows Explorer, every
   right-click context menu, etc. Middle-click or a side button (mouse 4/5) is
   almost always the safer choice unless you're certain you want that trade-off.

   **Unbind** clears this rotation's hotkey and saves immediately — use it when you
   want to move a hotkey to a different rotation: Unbind it here first to free the
   key up, then Bind Hotkey it on the other rotation.
3. **Cancel Key** (optional) immediately stops this rotation if it's currently
   running — bind it the same way as the trigger hotkey, e.g. to your dodge key,
   so rolling away instantly cuts off whatever the rotation was doing instead of
   fighting your input. Unlike the trigger hotkey, a cancel key is never
   exclusive — multiple rotations can share the exact same one (space cancels
   *whichever* of them happens to be running), since it only ever stops, never
   starts or toggles. The one restriction: a rotation's cancel key can't be the
   same as its own trigger hotkey, since that would race a single keypress
   against itself (start and immediately self-cancel).
4. **Reset Key** (optional) restarts this rotation from its first step if it's
   currently running — for when a fight phase changes, you misjudged a cast,
   or anything else where you want to bail back to the top of the sequence
   rather than either letting it continue from the middle or stopping it
   outright. Whatever step it was on, and however far into that step's timing
   it was, is abandoned immediately; if the rotation is in Loop mode it just
   starts the current lap over, and even in Once mode a reset restarts it
   rather than ending it. Same sharing rule as the cancel key (multiple
   rotations can use the same reset key), and the same restriction: it can't
   be the same as this rotation's own trigger hotkey or its own cancel key,
   since either would race a single keypress against itself.

   **Delay (ms)** next to it optionally waits that long *after* a reset before
   actually firing step 1 again (0, the default, restarts instantly, exactly
   as before) — for a brief "recovery" beat (e.g. matching a dodge-roll's
   animation) before the rotation picks back up. The wait is interruptible
   the same way everything else in this app is: Stop ends the rotation
   outright instead of restarting, Pause pauses through it (resuming, once
   unpaused, back at step 1), and pressing Reset again during the delay just
   restarts the countdown rather than stacking up.
5. **Pause Key** (optional) immediately freezes this rotation in place if it's
   currently running, then automatically resumes it — from the *same* step it
   was on (re-attempting that step's ready-check/fire from scratch, not
   skipping ahead or restarting the whole sequence). Choose **For [N] ms** to
   auto-resume after a fixed delay, or **Until pressed again** to stay frozen
   until you press the same key a second time. Same sharing rule as the
   cancel/reset keys, and the same restriction: it can't be the same as this
   rotation's own trigger hotkey, cancel key, or reset key.
6. Selecting a rotation in the list and clicking **Copy** duplicates it (steps,
   mode, and all) as a new rotation named "*name* (copy)", saved to disk
   immediately — the hotkey is left unbound since it can't share the
   original's, the cancel/reset/pause keys (if any) are carried over as-is
   since sharing those is fine, and template-based conditions are carried
   over by reference (no recalibration needed). Rename it and assign a
   hotkey whenever you're ready.
7. Rotations only fire keystrokes while the configured game process has OS focus —
   switching away pauses a running rotation; switching back resumes it automatically.
8. **Stop Bot** stops any running rotation and disables all hotkeys (including the
   panic key and any cancel/reset/pause keys) at once; **Start Bot** re-enables
   them. While stopped, nothing can be triggered until you press Start Bot again.
9. **Start on: Entering a zone** (in the Hotkeys section) replaces the trigger
   hotkey. The rotation starts by itself when you enter a zone and stops only when
   you enter a town or hideout. Moving from one zone to another leaves it running.
   A Loop rotation runs until you reach town. A Once rotation runs one pass each
   time you enter a zone, which suits buffs. Cancel, Reset and Pause keys still
   work: Cancel stops it until the next zone. If you press Start Bot while already
   in a zone, it starts straight away. The rotation still has to be Enabled and in
   the Active Folder.

   Zones are read from the game's log, `<game folder>/logs/Client.txt`. It is found
   beside the running game, or in the default Steam folder. If yours is elsewhere,
   set **Settings > Advanced > Client.txt path**. A town is an area whose id ends
   in `_town`, and a hideout is one whose id contains `hideout`. Every area change
   is written to the bot's log with its id. If a safe area still starts rotations,
   add its id to `SAFE_AREA_IDS` in `poe2bot/zone_watcher.py`.

Rotations are saved as one JSON file per rotation under `rotations/`, in whatever
subfolder structure their Folder field puts them in.
