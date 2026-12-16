# SDL3 (vendored)

`SDL3.dll` is the unmodified Windows x64 runtime from the official SDL release,
used by `poe2bot/sdl_gamepad.py` to read controllers XInput can't see (notably
the Steam Controller (2026), which needs SDL 3.4.10 or later).

- Version: 3.4.22
- Source: https://github.com/libsdl-org/SDL/releases/download/release-3.4.22/SDL3-3.4.22-win32-x64.zip
- Upstream commit: 4efb4a0d95e8187a77f2574d197e6843e483c5bf
- SHA-256 (SDL3.dll): 6cffcf8abea2d0368ac7685e1e9bdf02a4f8d02bc33f623801f5898de70c9aa1
- License: zlib (see LICENSE.txt)

To update, replace `SDL3.dll` and `LICENSE.txt` from a newer `SDL3-*-win32-x64.zip`
and update this file.
