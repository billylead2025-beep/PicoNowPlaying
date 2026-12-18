# PicoNowPlaying

Shows whatever is playing on a Windows 11 PC — YouTube Music in Microsoft
Edge — on a **Raspberry Pi Pico 2 W + Pimoroni Pico Display Pack 2.0**
(320×240), and uses the display's buttons to control playback.

```
Edge (YTM) ──► Windows SMTC ──► PC bridge ──┬─ USB serial (JSON lines) ──► Pico
                                            └─ WiFi HTTP  GET /now      ──► Pico
                          Pico buttons ──────┬─ serial {"cmd": ...} ────► bridge ──► SMTC play/pause/next/prev
                                             └─ HTTP POST /cmd ──────────► bridge ──┘
```

* **PC side** (`pc\`): Python bridge. Reads the Windows System Media
  Transport Controls sessions (the same source as the taskbar media
  widget) with the `winsdk` package, prefers the Edge / YouTube Music
  session, and serves state over USB serial and HTTP (port 8765).
* **Pico side** (`pico\`): MicroPython for Pimoroni's Pico Graphics.
  **USB takes priority:** while bridge data is arriving over the USB
  serial link, WiFi is not polled and button commands go over USB;
  WiFi (polling twice a second) only takes over when USB data stops —
  e.g. the board is powered from a plain USB supply/charger off-PC.
  Progress is interpolated locally so the bar moves smoothly between polls.

The bridge was verified end-to-end against a live
Edge/YTM session (`music.youtube.com-…!App`): title, artist, play state,
position/duration and album-art accent colour all flow through, and the
Pico firmware was exercised in a hardware-stub simulator (drawing,
buttons, serial + raw-HTTP paths). See *Tests* below. The one step that
needs your hands is flashing the board (Step 1) — it needs the BOOTSEL
button (or run setup with `-Flash`, which reboots it into BOOTSEL over USB).

## Quick setup (one command)

From a fresh clone on Windows:

```powershell
powershell -File .\setup.ps1 -SSID "YourWiFi" -Password "..." -Flash
```

That single script: installs Python deps into `pc\.venv`, creates the
**single `.env` secrets file** (WiFi creds, PC IP, display pack —
git-ignored, the only file holding your password), generates
`pico\config.py` from it, installs the plug-and-play logon task,
optionally flashes the board (`-Flash`), uploads the Pico program, and
runs the host tests. Omit `-SSID/-Password` to be prompted (blank SSID =
USB-serial-only); omit `-Flash` if the board already runs Pimoroni
MicroPython. Manual steps below do the same things one by one.

## Support matrix

| Area | Supported |
|---|---|
| OS | Windows 11 and Windows 10 (x64 recommended; ARM64 is best-effort — `winsdk` wheels may be unavailable and setup will warn) |
| Python | 3.10–3.13 (setup prefers 3.12 and can install it via winget) |
| Boards | **Pico 2 W** (default), Pico W (`-Board picow`), Pico 2 (USB only, no WiFi radio) |
| Displays | Display Pack **2.0** (default) and **2.8** (`DISPLAY_PACK=2.8` in `.env` — same layout/driver, different LED pins) |
| Media sources | Any Windows SMTC session: Edge (+ YouTube Music PWA), Chrome, Spotify, VLC, Media Player… (`"prefer"` in `pc\config.json` chooses Edge-first or any) |
| Transports | USB serial (auto-detect any COM port, hot-plug) with priority; WiFi HTTP on the LAN as fallback |
| Shell | Windows PowerShell 5.1+ |

---

## Step 1 — Flash Pimoroni MicroPython on the Pico 2 W

The Display Pack 2.0 needs Pimoroni's MicroPython build (it contains the
`picographics` driver). A Pico currently running a C/C++ SDK app (USB
PID `0009`) will *not* work — the bridge log will say serial writes time
out; that's the tell.

1. Go to <https://github.com/pimoroni/pimoroni-pico/releases> and download
   the **`pico2_w-…-pimoroni-micropython.uf2`** asset (Pico 2 W, not Pico W).
2. Unplug the Pico. Hold **BOOTSEL**, plug USB back in, release BOOTSEL.
   A drive called `RP2350` appears.
3. Copy the `.uf2` onto that drive. The Pico reboots into MicroPython.

(`setup.ps1 -Flash` automates all of this — including rebooting a
running board into BOOTSEL over USB via picotool when its firmware
supports the reset interface, which most Pico SDK apps do.)

## Step 2 — Copy the Pico program across

Two files must end up on the Pico: `main.py` and `config.py`.

**Easiest — Thonny:** open Thonny, select the Pico interpreter
(MicroPython · Raspberry Pi Pico), open `pico\main.py` and `pico\config.py`
in this folder, and use *File → Save as → Raspberry Pi Pico* for each
(same filenames). Then stop/close Thonny (it holds the serial port).

**Or — command line** (needs `pip install mpremote`):

```powershell
cd PicoNowPlaying\pico        # your clone of this repo
powershell -File .\upload.ps1
```

## Step 3 — PC setup (once per PC)

```powershell
cd PicoNowPlaying\pc          # your clone of this repo
powershell -File .\setup.ps1     # finds/installs Python 3.12, creates .venv, installs winsdk/pyserial/Pillow (+ soundcard/numpy)
```

**Plug-and-play (recommended):**

```powershell
cd PicoNowPlaying
powershell -File .\tools\autostart.ps1 -Install
```

This registers a hidden scheduled task (**PicoNowPlaying Bridge**) that
starts the bridge at logon. From then on there is nothing to run by hand:
plug the Pico into any USB socket (or just leave it on USB power) and the
bridge finds it automatically — including after unplug/replug, which may
change its COM number. The bridge logs to `pc\bridge.log`. Stop/start it
manually with `Stop-ScheduledTask` / `Start-ScheduledTask -TaskName
"PicoNowPlaying Bridge"`; remove it with `autostart.ps1 -Uninstall`.

Manual start also works any time: `run_bridge.bat` (or
`.venv\Scripts\python.exe now_playing_bridge.py`). On first HTTP run
Windows Firewall may ask — allow it (the Pico reaches the bridge over
WiFi; USB serial works regardless). The bridge prints your PC's LAN IP,
e.g. `Pico should use PC_HOST=192.168.x.x`.

> WiFi only: `--no-serial`. Serial only: `--no-http`. Demo tracks for
> Pico bring-up (no music needed): `--demo`. Options also live in
> `pc\config.json`.

## Step 4 — Configure the Pico (single `.env` secrets file)

All secrets/settings live in **one file**: repo-root `.env`
(git-ignored). First time: `copy .env.example .env`, fill in your
2.4 GHz SSID/password and this PC's LAN IP, then generate the board's
config from it (setup.ps1 and `pico\upload.ps1` both do this for you):

```powershell
powershell -File .\tools\generate_pico_config.ps1   # .env -> pico\config.py
```

Copy the generated `config.py` to the Pico again (Step 2) and reset it.
Never commit `.env` or the generated `config.py` — both are git-ignored.
If your PC's IP changes later (DHCP), update `PC_HOST` — or give the PC a
static IP (`tools\set_static_ip.ps1`, freezes its current address as
manual) / DHCP reservation. USB serial mode needs no config at all.

## Using it

Play something in YouTube Music in Edge. The display shows:

The screen uses an Apple Music / macOS Now Playing theme: a vibrant
wash background graded from the cover's dominant colour, artwork with a
soft shadow, and iOS-style transport glyphs.

* status pill (dot + `PLAYING` / `PAUSED` / `NOTHING PLAYING`), source at right (`YTM`, `EDGE / YTM`, …)
* album cover (96×96 JPEG from the SMTC thumbnail, soft shadow), or a
  music-note placeholder panel when a track has no cover
* title (white) and artist (grey) right of the cover — long text
  scrolls — album (dim) under it
* iOS scrubber: thin pill progress bar with knob, elapsed / remaining times
* transport glyphs (prev / play-pause / next) with the physical button
  letters **A** / **B** / **X** beneath them; `Y` dims the backlight
* link status bottom-right: `USB`, `WIFI`, or a red `NO LINK`
* RGB LED: green = playing, amber = paused, red = nothing/no link

Buttons (labels `a b x y` on the board):

| Button | Pin | Action |
|---|---|---|
| A | GP12 | Previous track |
| B | GP13 | Play / pause |
| X | GP14 | Next track |
| Y | GP15 | Cycle backlight (bright → dim → dimmer) |

## Troubleshooting

| Symptom | Fix |
|---|---|
| Blank screen after uploading | Wrong firmware — you need the **Pimoroni pico2_w** UF2 (Step 1), not Raspberry Pi's stock MicroPython. |
| Bridge logs `SerialTimeoutException … never completes USB writes` | The board isn't running MicroPython yet (e.g. a Pico SDK C app). Do Step 1. WiFi mode still works meanwhile. |
| Display shows `NO LINK - start bridge on PC` | Bridge isn't running, PC IP in `config.py` is wrong/stale, or Windows Firewall blocked port 8765 (allow `python.exe`). Test from the PC browser: `http://127.0.0.1:8765/now`. |
| `NOTHING PLAYING` but music is on | Press play in Edge/YTM; some sessions only appear once playback starts. The bridge prefers the Edge/YTM session over e.g. Spotify (set `"prefer": "any"` in `pc\config.json` to change). |
| Works on USB, not on WiFi | Check SSID/password in `config.py`; Pico 2 W needs a 2.4 GHz network. The boot screen shows connection status. |
| Serial port busy / bridge: no Pico found | Close Thonny (it holds the COM port), replug the Pico, or pass `--serial COMx` explicitly. (With the logon task installed the bridge otherwise waits and connects automatically whenever the Pico appears on USB.) |
| Bridge not running after logon | Check the task exists and is Running: `Get-ScheduledTask "PicoNowPlaying Bridge"`; diagnostics are in `pc\bridge.log`. Reinstall with `tools\autostart.ps1 -Install`. |
| Accents show as `?` | Rare glyphs are folded to ASCII on the PC; a few exotic characters become `?` on the Pico's bitmap font. |

## Tests

All run with the venv python; they cover the PC bridge, the Pico
firmware (hardware-stub simulator) and true end-to-end behaviour
(real bridge subprocesses + the simulated Pico over raw HTTP):

```powershell
cd PicoNowPlaying            # your clone of this repo
pc\.venv\Scripts\python.exe pc\test_bridge.py
pc\.venv\Scripts\python.exe tools\test_pico_sim.py
pc\.venv\Scripts\python.exe tools\e2e_test.py
```

## Files

```
PicoNowPlaying\
├─ README.md                  this file
├─ setup.ps1                  ONE-COMMAND SETUP (deps + .env + config + task + flash + tests)
├─ .env.example               secrets template -> .env (the single, git-ignored secrets file)
├─ pc\
│  ├─ now_playing_bridge.py   SMTC → serial + HTTP bridge
│  ├─ config.json             bridge defaults (port/prefer/serial)
│  ├─ requirements.txt        winsdk, pyserial, Pillow (+ optional soundcard/numpy)
│  ├─ setup.ps1 / run_bridge.bat
│  └─ test_bridge.py
├─ pico\
│  ├─ main.py                 firmware for Display Pack 2.0/2.8 (copy to Pico)
│  └─ upload.ps1              regenerates config.py from .env, then uploads via mpremote
└─ tools\
   ├─ generate_pico_config.ps1  .env -> pico\config.py generator
   ├─ test_pico_sim.py        off-hardware Pico firmware tests
   ├─ e2e_test.py             bridge + simulated-Pico end-to-end tests
   ├─ render_preview.py       renders Pico screen previews to PNG
   ├─ set_static_ip.ps1       freeze this PC's current IP as a static (manual) address
   └─ autostart.ps1           plug-and-play logon task installer (scheduled task)
```

Protocol: one JSON object on both transports with keys `title`,
`artist`, `album`, `playing`, `status`, `position`, `duration`,
`source`, `can_prev`/`can_next`/`can_toggle`, and `accent`
(position/duration in seconds; `accent` is `[r,g,b]` or `null`).
HTTP: `GET /now`, `GET /ping`, `POST /cmd {"cmd":"toggle|next|prev"}`,
`GET /` is a tiny browser status page. Serial: state lines PC→Pico,
`{"cmd": …}` lines Pico→PC.
