# PicoNowPlaying - Pico 2 W + Pimoroni Pico Display Pack 2.0
#
# Shows whatever is playing on the host PC (Win11, YouTube Music in
# Microsoft Edge via the PC bridge) and lets the four display buttons
# control playback:
#   A (GP12) = previous track
#   B (GP13) = play / pause
#   X (GP14) = next track
#   Y (GP15) = cycle backlight dim levels
#
# Transports (both same JSON, serial wins when fresh):
#   * USB serial - PC bridge pushes JSON lines to the Pico COM port
#   * WiFi HTTP  - Pico polls http://PC_HOST:PC_PORT/now every second,
#                  POSTs button commands to /cmd
#
# Requires Pimoroni MicroPython firmware for Pico 2 W
# (pico2_w-*-pimoroni-micropython.uf2) - see README.md.
# Files on the Pico: main.py + config.py

import binascii
import gc
import json
import math
import socket
import sys
import time

from machine import Pin
from picographics import PicoGraphics, DISPLAY_PICO_DISPLAY_2, PEN_RGB332

try:
    from pimoroni import RGBLED
except Exception:  # pragma: no cover - stub fallback for host tests
    RGBLED = None

try:
    import jpegdec
except Exception:  # pragma: no cover - stub fallback for host tests
    jpegdec = None

# ----------------------------------------------------------------------
# Config (config.py next to this file; defaults if missing)
# ----------------------------------------------------------------------
WIFI_SSID = ""
WIFI_PASSWORD = ""
PC_HOST = "192.168.1.50"
PC_PORT = 8765
ROTATE = 0
BRIGHTNESS = 0.9
DISPLAY_PACK = "2.0"      # "2.0" or "2.8" (same 320x240 driver; LED pins differ)
LED_PINS = (6, 7, 8)      # Display Pack 2.0 RGB LED; 2.8 uses (26, 27, 28)
try:
    import config as _cfg
    WIFI_SSID = getattr(_cfg, "WIFI_SSID", WIFI_SSID) or ""
    WIFI_PASSWORD = getattr(_cfg, "WIFI_PASSWORD", WIFI_PASSWORD) or ""
    PC_HOST = getattr(_cfg, "PC_HOST", PC_HOST)
    PC_PORT = int(getattr(_cfg, "PC_PORT", PC_PORT))
    ROTATE = int(getattr(_cfg, "ROTATE", ROTATE))
    BRIGHTNESS = float(getattr(_cfg, "BRIGHTNESS", BRIGHTNESS))
    DISPLAY_PACK = str(getattr(_cfg, "DISPLAY_PACK", DISPLAY_PACK) or DISPLAY_PACK)
    LED_PINS = tuple(getattr(_cfg, "LED_PINS", LED_PINS) or LED_PINS)
    if len(LED_PINS) != 3:
        LED_PINS = (26, 27, 28) if DISPLAY_PACK == "2.8" else (6, 7, 8)
except Exception:
    pass

# ----------------------------------------------------------------------
# Display + LED + buttons (Display Pack 2.0 pinout)
# ----------------------------------------------------------------------
display = PicoGraphics(display=DISPLAY_PICO_DISPLAY_2, pen_type=PEN_RGB332, rotate=ROTATE)
WIDTH, HEIGHT = display.get_bounds()
display.set_backlight(BRIGHTNESS)
display.set_font("bitmap8")

try:
    led = RGBLED(LED_PINS[0], LED_PINS[1], LED_PINS[2]) if RGBLED else None
except Exception:
    led = None


def set_led(r, g, b):
    if led is not None:
        try:
            led.set_rgb(r, g, b)
        except Exception:
            pass


# Buttons are active-low (pressed grounds the pin).
button_a = Pin(12, Pin.IN, Pin.PULL_UP)   # previous
button_b = Pin(13, Pin.IN, Pin.PULL_UP)   # play / pause
button_x = Pin(14, Pin.IN, Pin.PULL_UP)   # next
button_y = Pin(15, Pin.IN, Pin.PULL_UP)   # backlight cycle
BUTTON_PREV = button_a
BUTTON_TOGGLE = button_b
BUTTON_NEXT = button_x
BUTTON_BRIGHT = button_y

BRIGHT_LEVELS = [0.9, 0.5, 0.15]
try:
    _bright_idx = BRIGHT_LEVELS.index(BRIGHTNESS)
except ValueError:
    _bright_idx = 0

# Colours (dark theme, YouTube-Music-ish red accent by default)
BG = display.create_pen(14, 14, 22)
PANEL = display.create_pen(26, 26, 38)
WHITE = display.create_pen(240, 240, 245)
GREY = display.create_pen(160, 160, 175)
DARKGREY = display.create_pen(90, 90, 105)
GREEN = display.create_pen(40, 220, 100)
AMBER = display.create_pen(255, 170, 0)
RED = display.create_pen(255, 45, 45)
YTM_RED = display.create_pen(255, 0, 45)
SHADOW = display.create_pen(0, 0, 0)
TRACK = display.create_pen(86, 86, 98)

# ----------------------------------------------------------------------
# Pure helpers (also exercised by the host-side stub tests)
# ----------------------------------------------------------------------
def _fold_char(c):
    o = ord(c)
    if 32 <= o <= 126:
        return c
    if o in (8216, 8217, 96):
        return "'"
    if o in (8220, 8221):
        return '"'
    if o in (8211, 8212, 8722):
        return "-"
    if o == 8230:
        return "..."
    if o == 160:
        return " "
    if 192 <= o <= 197 or 224 <= o <= 229:
        return "A" if o < 224 else "a"
    if o in (198, 230):
        return "AE" if o == 198 else "ae"
    if o in (199, 231):
        return "C" if o == 199 else "c"
    if 200 <= o <= 203 or 232 <= o <= 235:
        return "E" if o < 224 else "e"
    if 204 <= o <= 207 or 236 <= o <= 239:
        return "I" if o < 224 else "i"
    if o in (209, 241):
        return "N" if o == 209 else "n"
    if 210 <= o <= 214 or 242 <= o <= 246:
        return "O" if o < 224 else "o"
    if o == 216 or o == 248:
        return "O" if o == 216 else "o"
    if 217 <= o <= 220 or 249 <= o <= 252:
        return "U" if o < 224 else "u"
    if o == 222 or o == 254:
        return "TH" if o == 222 else "th"
    if o in (221, 253, 255):
        return "Y" if o == 221 else "y"
    if o == 223:
        return "ss"
    if o in (208, 240):
        return "D" if o == 208 else "d"
    if o == 215 or o == 247:
        return "/"
    return "?"


def sanitize(text):
    if not text:
        return ""
    out = []
    for c in str(text):
        out.append(_fold_char(c))
    return "".join(out).strip()


def fmt_time(seconds):
    seconds = int(max(0, seconds or 0))
    return "%d:%02d" % (seconds // 60, seconds % 60)


def clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def scroll_offset(text_w, max_w, now_ms):
    """Marquee offset: hold, scroll at ~40px/s, hold at end, repeat."""
    span = text_w - max_w
    if span <= 0:
        return 0
    scroll_ms = span * 25
    period = 1500 + scroll_ms + 1500
    t = now_ms % period
    if t < 1500:
        return 0
    if t < 1500 + scroll_ms:
        return (t - 1500) // 25
    return span


# ----------------------------------------------------------------------
# Shared now-playing state
# ----------------------------------------------------------------------
# position is extrapolated locally from position_at_rx using ticks, so
# progress stays smooth between 1s polls. No clock sync with PC needed.
STATE = {
    "title": "", "artist": "", "album": "",
    "playing": False, "status": "idle",
    "position": 0.0, "duration": 0.0,
    "source": "", "accent": None,
    "levels": [0.0] * 16, "level": 0.0, "audio": False,
    "art_id": None, "art_pending": None, "art_jpeg": None, "art_failed": None,
    "position_at_rx": 0.0, "rx_ticks": 0,
}
last_serial_ms = None   # ticks_ms of last serial state, None = never
last_http_ok_ms = None  # ticks_ms of last successful HTTP poll
link_via = ""           # "USB" | "WIFI" | ""
# USB priority: while bridge data arrives over USB serial at least this
# often, WiFi is not polled and button commands go over USB. The bridge
# pushes state every <=2s while connected, so 10s is a generous window;
# WiFi only takes over when USB data stops (e.g. powered off-PC).
SERIAL_FRESH_MS = 10000
screen_dirty = True     # redraw needed even when paused/idle
LEVELS_DISP = [0.0] * 16
LEVELS_PEAK = [0.0] * 16
LEVEL_DISP = [0.0]
_jpeg = None            # lazy jpegdec.JPEG(display)

ART_X, ART_Y, ART_S = 10, 30, 96


def update_state(new):
    global screen_dirty
    if not new or "title" not in new:
        return False
    old_key = (
        STATE["title"], STATE["artist"], STATE["album"],
        STATE["playing"], STATE["status"], STATE["accent"],
    )
    try:
        STATE["title"] = sanitize(new.get("title", ""))
        STATE["artist"] = sanitize(new.get("artist", ""))
        STATE["album"] = sanitize(new.get("album", ""))
        STATE["playing"] = bool(new.get("playing", False))
        STATE["status"] = str(new.get("status", "idle") or "idle")
        STATE["position"] = float(new.get("position", 0) or 0)
        STATE["duration"] = float(new.get("duration", 0) or 0)
    except Exception:
        return False
    STATE["source"] = str(new.get("source", "") or "")
    acc = new.get("accent")
    if acc and len(acc) == 3:
        try:
            STATE["accent"] = (int(acc[0]), int(acc[1]), int(acc[2]))
        except Exception:
            STATE["accent"] = None
    else:
        STATE["accent"] = None
    # Visualiser levels (PC loopback capture; absent = synthetic fallback)
    try:
        lv = new.get("levels") or []
        STATE["levels"] = [
            clamp(float(lv[i]) if i < len(lv) else 0.0, 0.0, 1.0)
            for i in range(16)
        ]
        STATE["level"] = clamp(float(new.get("level", 0) or 0), 0.0, 1.0)
    except Exception:
        STATE["levels"] = [0.0] * 16
        STATE["level"] = 0.0
    STATE["audio"] = bool(new.get("audio", False))
    # Album art: state only carries the id; bytes arrive separately
    # (serial art line, or HTTP GET /art when WiFi-linked).
    new_art = new.get("art_id")
    if new_art:
        if new_art != STATE["art_id"] and new_art != STATE["art_failed"]:
            if STATE.get("art_pending") != new_art:
                STATE["art_pending"] = new_art
                STATE["art_jpeg"] = None  # don't show previous cover
    else:
        STATE["art_pending"] = None
        STATE["art_jpeg"] = None
        STATE["art_id"] = None
    STATE["position_at_rx"] = STATE["position"]
    STATE["rx_ticks"] = time.ticks_ms()
    new_key = (
        STATE["title"], STATE["artist"], STATE["album"],
        STATE["playing"], STATE["status"], STATE["accent"],
    )
    if new_key != old_key or STATE["art_pending"] or STATE["art_jpeg"]:
        screen_dirty = True
    return True


def apply_art(obj):
    """Store JPEG bytes from an art message (serial line or /art reply)."""
    global screen_dirty
    if not obj or not obj.get("art_b64"):
        return False
    try:
        b64 = obj.get("art_b64")
        if isinstance(b64, str):
            b64 = b64.encode()
        data = binascii.a2b_base64(b64)
    except Exception:
        return False
    if not data:
        return False
    STATE["art_id"] = str(obj.get("art_id") or "") or None
    STATE["art_jpeg"] = data
    STATE["art_pending"] = None
    STATE["art_failed"] = None
    screen_dirty = True
    print("art ok", STATE["art_id"], len(data))
    return True


def estimated_position(now_ms):
    if not STATE["playing"] or STATE["duration"] <= 0:
        return STATE["position_at_rx"]
    elapsed = time.ticks_diff(now_ms, STATE["rx_ticks"]) / 1000.0
    return clamp(STATE["position_at_rx"] + elapsed, 0.0, STATE["duration"])


def accent_pen():
    acc = STATE.get("accent")
    if acc:
        # Lift very dark colours so the bar stays visible.
        r, g, b = acc
        if r + g + b < 90:
            r, g, b = r + 40, g + 40, b + 40
        return display.create_pen(
            clamp(r, 0, 255), clamp(g, 0, 255), clamp(b, 0, 255)
        )
    return YTM_RED


def source_label():
    s = (STATE.get("source") or "").lower()
    if "demo" in s:
        return "DEMO"
    if "youtube" in s:
        return "YTM"
    if "edge" in s:
        return "EDGE / YTM"
    if "chrome" in s:
        return "CHROME"
    if "spotify" in s:
        return "SPOTIFY"
    return (STATE.get("source") or "")[:14].upper()


# ----------------------------------------------------------------------
# Drawing
# ----------------------------------------------------------------------
def text_width(text, scale):
    try:
        return display.measure_text(text, scale)
    except Exception:
        return len(text) * 8 * scale


def draw_scrolling(text, x, y, max_w, scale, pen, now_ms):
    display.set_pen(pen)
    display.set_font("bitmap8")
    if not text:
        return
    w = text_width(text, scale)
    if w <= max_w:
        display.text(text, x, y, scale=scale)
        return
    off = scroll_offset(w, max_w, now_ms)
    display.set_clip(x, y, max_w, 8 * scale + 4)
    display.text(text, x - off, y, scale=scale)
    display.remove_clip()


def draw_right(text, y, scale, pen, right_margin=10):
    display.set_pen(pen)
    display.set_font("bitmap8")
    w = text_width(text, scale)
    display.text(text, WIDTH - right_margin - w, y, scale=scale)


def draw_centered(text, cx, y, scale, pen):
    display.set_pen(pen)
    display.set_font("bitmap8")
    w = text_width(text, scale)
    display.text(text, cx - w // 2, y, scale=scale)


def draw_rounded_rect(x, y, w, h, r, pen):
    """Filled rounded rectangle (iOS pill/card primitive)."""
    display.set_pen(pen)
    if r <= 0 or w <= 0 or h <= 0:
        display.rectangle(x, y, w, h)
        return
    r = min(r, w // 2, h // 2)
    if w - 2 * r > 0:
        display.rectangle(x + r, y, w - 2 * r, h)
    if h - 2 * r > 0:
        display.rectangle(x, y + r, w, h - 2 * r)
    for cx, cy in ((x + r, y + r), (x + w - r - 1, y + r),
                   (x + r, y + h - r - 1), (x + w - r - 1, y + h - r - 1)):
        display.circle(cx, cy, r)


def draw_triangle(points, pen):
    display.set_pen(pen)
    try:
        display.polygon(points)
    except Exception:
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        display.rectangle(min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)


def draw_controls(playing):
    """iOS-style transport glyphs (prev / play-pause / next) + button letters."""
    cy = 192
    prev_cx, play_cx, next_cx = WIDTH // 2 - 72, WIDTH // 2 - 8, WIDTH // 2 + 56
    display.set_pen(WHITE)
    # Previous: bar + left triangle
    display.rectangle(prev_cx - 11, cy - 8, 3, 16)
    draw_triangle([(prev_cx + 8, cy - 8), (prev_cx + 8, cy + 8), (prev_cx - 6, cy)], WHITE)
    # Play/Pause (centre glyph shifts left-of-centre group for balance)
    pcx = WIDTH // 2
    if playing:
        display.set_pen(WHITE)
        display.rectangle(pcx - 8, cy - 8, 4, 16)
        display.rectangle(pcx + 4, cy - 8, 4, 16)
    else:
        draw_triangle([(pcx - 6, cy - 8), (pcx - 6, cy + 8), (pcx + 9, cy)], WHITE)
    # Next: right triangle + bar
    draw_triangle([(next_cx - 8, cy - 8), (next_cx - 8, cy + 8), (next_cx + 6, cy)], WHITE)
    display.set_pen(WHITE)
    display.rectangle(next_cx + 8, cy - 8, 3, 16)
    draw_centered("A", prev_cx, cy + 12, 1, DARKGREY)
    draw_centered("B", pcx, cy + 12, 1, DARKGREY)
    draw_centered("X", next_cx, cy + 12, 1, DARKGREY)



def draw_art_box(acc_pen):
    """Album cover (JPEG) if decoded, else note placeholder panel.
    iOS style: soft drop shadow, no border."""
    global _jpeg
    draw_rounded_rect(ART_X + 5, ART_Y + 7, ART_S, ART_S, 10, SHADOW)
    draw_rounded_rect(ART_X, ART_Y, ART_S, ART_S, 10, PANEL)
    drew_art = False
    art_data = STATE.get("art_jpeg")
    if art_data and jpegdec is not None and STATE.get("art_id") != STATE.get("art_failed"):
        try:
            if _jpeg is None:
                _jpeg = jpegdec.JPEG(display)
            _jpeg.open_RAM(art_data)
            _jpeg.decode(ART_X, ART_Y, jpegdec.JPEG_SCALE_FULL)
            drew_art = True
        except Exception:
            STATE["art_failed"] = STATE.get("art_id")
            print("art decode failed, placeholder fallback")
    if not drew_art:
        display.set_pen(acc_pen)
        display.circle(ART_X + 40, ART_Y + 66, 11)
        display.rectangle(ART_X + 49, ART_Y + 24, 4, 42)
        display.rectangle(ART_X + 49, ART_Y + 24, 20, 8)
        display.circle(ART_X + 62, ART_Y + 70, 9)
        display.rectangle(ART_X + 69, ART_Y + 32, 4, 38)


def draw_screen(now_ms):
    title = STATE["title"]
    playing = STATE["playing"]
    status = (STATE["status"] or "idle").lower()
    has_track = bool(title)
    acc = accent_pen()

    # Background: vibrant wash graded from the cover accent colour
    # (iOS/macOS Now Playing style), plain dark when idle.
    if has_track:
        ar, ag, ab = STATE["accent"] or (255, 0, 45)
        for band in range(24):
            t = 0.42 - 0.34 * (band / 23.0)
            pen = display.create_pen(
                int(clamp(12 + (ar - 12) * t, 0, 255)),
                int(clamp(12 + (ag - 12) * t, 0, 255)),
                int(clamp(16 + (ab - 16) * t, 0, 255)),
            )
            display.set_pen(pen)
            display.rectangle(0, band * 10, WIDTH, 10)
    else:
        display.set_pen(BG)
        display.clear()

    # Status pill (top-left, macOS style), source label top-right.
    if playing:
        dot, label = GREEN, "PLAYING"
        set_led(0, 70, 0)
    elif has_track:
        dot, label = AMBER, "PAUSED"
        set_led(70, 45, 0)
    else:
        dot, label = RED, "NOTHING PLAYING"
        set_led(60, 0, 0)
    label_w = text_width(label, 1)
    draw_rounded_rect(10, 8, 28 + label_w, 16, 8, PANEL)
    display.set_pen(dot)
    display.circle(21, 16, 4)
    display.set_pen(WHITE)
    display.set_font("bitmap8")
    display.text(label, 30, 12, scale=1)
    draw_right(source_label(), 12, 1, GREY)

    if not has_track:
        draw_centered("Nothing playing", WIDTH // 2, 64, 2, WHITE)
        draw_centered("Open YouTube Music in Edge", WIDTH // 2, 92, 1, GREY)
        draw_centered("and press play", WIDTH // 2, 106, 1, GREY)
    else:
        # Album cover left; title/artist/album right of it (iOS colours:
        # white title, secondary-grey artist, dim album).
        draw_art_box(acc)
        tx, tw = ART_X + ART_S + 12, WIDTH - (ART_X + ART_S + 22)
        draw_scrolling(title, tx, 36, tw, 2, WHITE, now_ms)
        draw_scrolling(STATE["artist"], tx, 58, tw, 2, GREY, now_ms)
        album = STATE["album"]
        if album and album.lower() != title.lower():
            draw_scrolling(album, tx, 82, tw, 1, DARKGREY, now_ms)

    # iOS scrubber: thin rounded pill, white fill, knob at the head.
    duration = STATE["duration"]
    position = estimated_position(now_ms)
    bar_x, bar_y, bar_w = 12, 146, WIDTH - 24
    draw_rounded_rect(bar_x, bar_y, bar_w, 6, 3, TRACK)
    fill_w = 0
    if duration > 0:
        fill_w = int(bar_w * clamp(position / duration, 0.0, 1.0))
        if fill_w >= 6:
            draw_rounded_rect(bar_x, bar_y, fill_w, 6, 3, WHITE)
        elif fill_w > 0:
            display.set_pen(WHITE)
            display.rectangle(bar_x, bar_y, fill_w, 6)
        display.set_pen(WHITE)
        display.circle(bar_x + clamp(fill_w, 0, bar_w), bar_y + 3, 4)
    display.set_pen(GREY)
    display.set_font("bitmap8")
    display.text(fmt_time(position), bar_x, bar_y + 10, scale=1)
    if duration > 0:
        rem = "-" + fmt_time(duration - position)
        draw_right(rem, bar_y + 10, 1, GREY)

    # iOS transport glyphs with physical button letters beneath.
    if has_track:
        draw_controls(playing)

    # Bottom line: Y (dim) reminder left, link status right.
    display.set_pen(DARKGREY)
    display.set_font("bitmap8")
    display.text("Y dim", 12, 228, scale=1)
    if link_via == "USB":
        link, pen = "USB", GREEN
    elif link_via == "WIFI":
        link, pen = "WIFI", GREEN
    else:
        link, pen = "NO LINK", RED
    draw_right(link, 228, 1, pen)

    display.update()

def draw_boot(lines, pen=WHITE):
    display.set_pen(BG)
    display.clear()
    display.set_pen(RED)
    display.rectangle(0, 0, WIDTH, 6)
    display.set_pen(pen)
    display.set_font("bitmap8")
    y = 30
    for line in lines:
        display.text(sanitize(line), 12, y, scale=2)
        y += 22
    display.update()


# ----------------------------------------------------------------------
# USB serial transport
# ----------------------------------------------------------------------
_poll = None
_serial_reader = None
serial_buf = bytearray()


def serial_init():
    global _poll, _serial_reader
    try:
        import select
        _poll = select.poll()
        _poll.register(sys.stdin, select.POLLIN)
        _serial_reader = getattr(sys.stdin, "buffer", sys.stdin)
        return True
    except Exception:
        _poll = None
        return False


def serial_write_cmd(cmd):
    try:
        print(json.dumps({"cmd": cmd}))
    except Exception:
        pass


def poll_serial():
    """Read available USB-serial bytes (poll before every byte, so we
    never block). Returns True if a fresh state/art line arrived."""
    global serial_buf, last_serial_ms, link_via
    if _poll is None:
        return False
    got = False
    try:
        while _poll.poll(0):
            chunk = _serial_reader.read(1)
            if not chunk:
                break
            if chunk in (b"\n", b"\r"):
                line = bytes(serial_buf).strip()
                serial_buf = bytearray()
                if line:
                    try:
                        text = line.decode("utf-8")
                    except Exception:
                        text = str(line)
                    if text.startswith("{"):
                        try:
                            obj = json.loads(text)
                        except Exception:
                            obj = None
                        if obj and "art_b64" in obj:
                            if apply_art(obj):
                                last_serial_ms = time.ticks_ms()
                                link_via = "USB"
                                got = True
                        elif obj and update_state(obj):
                            last_serial_ms = time.ticks_ms()
                            link_via = "USB"
                            got = True
            else:
                serial_buf.extend(chunk)
                if len(serial_buf) > 70000:  # garbage guard (art lines can be ~35k)
                    serial_buf = bytearray()
    except Exception:
        pass
    return got


# ----------------------------------------------------------------------
# WiFi + HTTP transport (raw sockets, no urequests dependency)
# ----------------------------------------------------------------------
wlan = None


def wifi_connect():
    global wlan
    if not WIFI_SSID:
        return False
    try:
        import network
        wlan = network.WLAN(network.STA_IF)
        wlan.active(True)
        if not wlan.isconnected():
            wlan.connect(WIFI_SSID, WIFI_PASSWORD)
        deadline = time.ticks_add(time.ticks_ms(), 15000)
        while not wlan.isconnected():
            if time.ticks_diff(deadline, time.ticks_ms()) <= 0:
                return False
            set_led(0, 0, 60)
            time.sleep_ms(200)
            set_led(0, 0, 0)
        return True
    except Exception as exc:
        print("wifi error:", exc)
        return False


def wifi_ip():
    try:
        if wlan is not None and wlan.isconnected():
            return wlan.ifconfig()[0]
    except Exception:
        pass
    return ""


def http_request(method, path, body=None, max_len=16384):
    """One HTTP/1.0 request to the PC bridge. Returns dict or None."""
    addr = socket.getaddrinfo(PC_HOST, PC_PORT)[0][-1]
    sock = socket.socket()
    try:
        sock.settimeout(4)
        sock.connect(addr)
        req = "%s %s HTTP/1.0\r\nHost: %s\r\nConnection: close\r\n" % (
            method, path, PC_HOST,
        )
        body_bytes = b""
        if body is not None:
            body_bytes = body.encode("utf-8")
            req += "Content-Type: application/json\r\nContent-Length: %d\r\n" % len(body_bytes)
        req += "\r\n"
        sock.send(req.encode("utf-8") + body_bytes)
        data = b""
        while True:
            chunk = sock.recv(1024)
            if not chunk:
                break
            data += chunk
            if len(data) > max_len:
                break
    finally:
        try:
            sock.close()
        except Exception:
            pass
    split_at = data.find(b"\r\n\r\n")
    if split_at < 0:
        return None
    payload = data[split_at + 4:]
    try:
        text = payload.decode("utf-8")
    except Exception:
        text = str(payload)
    try:
        return json.loads(text)
    except Exception:
        return None


def http_poll():
    global last_http_ok_ms, link_via
    obj = http_request("GET", "/now")
    if obj and update_state(obj):
        last_http_ok_ms = time.ticks_ms()
        link_via = "WIFI"
        return True
    return False


def http_fetch_art():
    """Fetch pending album art (WiFi mode; serial art lines arrive inline)."""
    pending = STATE.get("art_pending")
    if not pending:
        return False
    obj = http_request("GET", "/art", max_len=70000)
    if obj and obj.get("art_id") == pending:
        return apply_art(obj)
    return False


def http_cmd(cmd):
    obj = http_request("POST", "/cmd", json.dumps({"cmd": cmd}))
    if obj:
        update_state(obj)
        return True
    return False


def send_command(cmd):
    """USB-first: serial whenever bridge data is arriving over USB."""
    now = time.ticks_ms()
    serial_fresh = (
        last_serial_ms is not None
        and time.ticks_diff(now, last_serial_ms) < SERIAL_FRESH_MS
    )
    if serial_fresh:
        serial_write_cmd(cmd)
        return True
    if WIFI_SSID and wlan is not None:
        try:
            if wlan.isconnected():
                return http_cmd(cmd)
        except Exception:
            pass
    # Last resort: try serial anyway (bridge may have just started).
    serial_write_cmd(cmd)
    return False


# ----------------------------------------------------------------------
# Buttons (edge-triggered, debounced)
# ----------------------------------------------------------------------
_prev_pressed = {id(button_a): False, id(button_b): False,
                 id(button_x): False, id(button_y): False}
_last_change = {}


def _pressed_edge(btn):
    pressed = btn.value() == 0
    key = id(btn)
    was = _prev_pressed.get(key, False)
    if pressed and not was:
        now = time.ticks_ms()
        last = _last_change.get(key, 0)
        if time.ticks_diff(now, last) > 150:
            _last_change[key] = now
            _prev_pressed[key] = True
            return True
    if not pressed:
        _prev_pressed[key] = False
    return False


def poll_buttons():
    global _bright_idx
    if _pressed_edge(BUTTON_PREV):
        set_led(0, 60, 60)
        send_command("prev")
    if _pressed_edge(BUTTON_TOGGLE):
        set_led(60, 60, 60)
        send_command("toggle")
    if _pressed_edge(BUTTON_NEXT):
        set_led(0, 60, 60)
        send_command("next")
    if _pressed_edge(BUTTON_BRIGHT):
        _bright_idx = (_bright_idx + 1) % len(BRIGHT_LEVELS)
        try:
            display.set_backlight(BRIGHT_LEVELS[_bright_idx])
        except Exception:
            pass


# ----------------------------------------------------------------------
# Main loop
# ----------------------------------------------------------------------
def main():
    global link_via, screen_dirty  # assigned in the loop below; without
    # this the reads above the first assignments are UnboundLocalErrors
    # on device (caught by hardware test 2026-12-16).
    print("PicoNowPlaying: starting (serial+wifi)")
    serial_init()
    serial_write_cmd("hello")  # ask bridge to (re)send state + album art
    set_led(0, 0, 0)

    wifi_ok = False
    if WIFI_SSID:
        draw_boot(["PicoNowPlaying", "WiFi: " + WIFI_SSID, "connecting..."])
        wifi_ok = wifi_connect()
        if wifi_ok:
            draw_boot([
                "PicoNowPlaying",
                "WiFi connected",
                wifi_ip() or PC_HOST,
            ])
            time.sleep_ms(1200)
        else:
            draw_boot(["WiFi failed", "USB serial only"], RED)
            time.sleep_ms(1200)
    else:
        draw_boot(["PicoNowPlaying", "USB serial mode"])
        time.sleep_ms(800)

    next_wifi_retry = time.ticks_add(time.ticks_ms(), 30000)
    boot_ms = time.ticks_ms()
    last_http_ms = 0
    last_draw_ms = 0
    last_art_try_ms = 0

    while True:
        try:
            poll_serial()
            poll_buttons()

            now = time.ticks_ms()

            # Drop stale link labels.
            if link_via == "USB" and (
                last_serial_ms is None
                or time.ticks_diff(now, last_serial_ms) > SERIAL_FRESH_MS
            ):
                link_via = "WIFI" if last_http_ok_ms is not None else ""
            if link_via == "WIFI" and (
                last_http_ok_ms is None
                or time.ticks_diff(now, last_http_ok_ms) > 5000
            ):
                link_via = ""

            # USB priority: WiFi polling only when serial isn't feeding
            # us, and not during the first 3s after boot (gives an
            # already-running USB bridge first chance to claim us).
            serial_fresh = (
                last_serial_ms is not None
                and time.ticks_diff(now, last_serial_ms) < SERIAL_FRESH_MS
            )
            if (
                not serial_fresh
                and time.ticks_diff(now, boot_ms) > 3000
                and WIFI_SSID
                and wlan is not None
                and time.ticks_diff(now, last_http_ms) > 500
            ):
                last_http_ms = now
                try:
                    if wlan.isconnected():
                        http_poll()
                except Exception:
                    pass

            # Album art fetch (WiFi mode only; serial art arrives inline).
            if (
                STATE.get("art_pending")
                and not serial_fresh
                and WIFI_SSID
                and wlan is not None
                and time.ticks_diff(now, last_art_try_ms) > 2000
            ):
                last_art_try_ms = now
                try:
                    if wlan.isconnected():
                        http_fetch_art()
                except Exception:
                    pass

            # Periodic WiFi reconnect attempts (serial mode unaffected).
            if (
                WIFI_SSID
                and wlan is not None
                and time.ticks_diff(now, next_wifi_retry) > 0
            ):
                next_wifi_retry = time.ticks_add(now, 30000)
                try:
                    if not wlan.isconnected():
                        wifi_connect()
                except Exception:
                    pass

            if time.ticks_diff(now, last_draw_ms) > 200:
                last_draw_ms = now
                screen_dirty = False
                draw_screen(now)

            if time.ticks_diff(now, last_http_ms) == 0:
                gc.collect()

            time.sleep_ms(20)
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            print("loop error:", exc)
            gc.collect()
            time.sleep_ms(300)


if __name__ == "__main__":
    main()
