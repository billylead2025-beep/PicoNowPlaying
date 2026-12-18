"""Simulate the Pico firmware off-hardware.

Stubs machine / picographics / pimoroni and the MicroPython time.ticks_*
API, imports pico/main.py, then drives update_state / draw_screen /
buttons / serial / HTTP paths. Catches the errors that would otherwise
only show up on the real board (bad draw calls, bad JSON, marquee math).
Run:  python tools\test_pico_sim.py
"""
import io
import json
import os
import sys
import time
import types
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pico"))

# --- MicroPython time API on CPython time -------------------------------
if not hasattr(time, "ticks_ms"):
    time.ticks_ms = lambda: int(time.time() * 1000) & 0x3FFFFFFF
    time.ticks_diff = lambda a, b: a - b
    time.ticks_add = lambda t, d: t + d
    time.sleep_ms = lambda ms: time.sleep(ms / 1000.0)


def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        raise AssertionError(name)


# --- Hardware stubs ------------------------------------------------------
class PinStub:
    IN, OUT, PULL_UP, PULL_DOWN = 0, 1, 2, 3

    def __init__(self, pin, mode=None, pull=None):
        self.pin = pin
        self.v = 1  # active-low buttons idle high

    def value(self, v=None):
        if v is None:
            return self.v
        self.v = v


class PicoGraphicsStub:
    def __init__(self, display=None, pen_type=None, rotate=0):
        self.rotate = rotate
        self.calls = []
        self.backlight = None
        self.pen = None
        self.font = None
        self.clip = None

    def get_bounds(self):
        return (240, 320) if self.rotate in (90, 270) else (320, 240)

    def set_backlight(self, v):
        self.backlight = v

    def set_font(self, f):
        self.font = f

    def create_pen(self, r, g, b):
        return (r, g, b)

    def set_pen(self, p):
        self.pen = p

    def clear(self):
        self.calls.append(("clear",))

    def rectangle(self, *a):
        self.calls.append(("rect",) + a)

    def circle(self, *a):
        self.calls.append(("circle",) + a)

    def pixel(self, *a):
        self.calls.append(("pixel",) + a)

    def polygon(self, points):
        self.calls.append(("polygon", tuple(points)))

    def text(self, text, x, y, scale=1, **kw):
        self.calls.append(("text", text, x, y, scale))

    def measure_text(self, text, scale=1, spacing=1, fixed_width=False):
        return int(len(str(text)) * 8 * scale)

    def set_clip(self, *a):
        self.clip = a

    def remove_clip(self):
        self.clip = None

    def update(self):
        self.calls.append(("update",))


class RGBLEDStub:
    def __init__(self, r, g, b):
        self.pins = (r, g, b)
        self.rgb = None

    def set_rgb(self, r, g, b):
        self.rgb = (r, g, b)


machine_mod = types.ModuleType("machine")
machine_mod.Pin = PinStub
sys.modules["machine"] = machine_mod

pico_mod = types.ModuleType("picographics")
pico_mod.PicoGraphics = PicoGraphicsStub
pico_mod.DISPLAY_PICO_DISPLAY_2 = "DISPLAY_PICO_DISPLAY_2"
pico_mod.PEN_RGB332 = "PEN_RGB332"
sys.modules["picographics"] = pico_mod

pimoroni_mod = types.ModuleType("pimoroni")
pimoroni_mod.RGBLED = RGBLEDStub
sys.modules["pimoroni"] = pimoroni_mod


class JPEGStub:
    instances = []

    def __init__(self, display):
        self.display = display
        self.data = None
        self.decoded = []
        JPEGStub.instances.append(self)

    def open_RAM(self, data):
        self.data = data

    def get_width(self):
        return 96

    def get_height(self):
        return 96

    def decode(self, x, y, scale=0, dither=False):
        self.decoded.append((x, y, scale))
        self.display.calls.append(("jpegdecode", len(self.data or b""), x, y))


jpegdec_mod = types.ModuleType("jpegdec")
jpegdec_mod.JPEG = JPEGStub
jpegdec_mod.JPEG_SCALE_FULL = 0
jpegdec_mod.JPEG_SCALE_HALF = 1
sys.modules["jpegdec"] = jpegdec_mod

# config.py in pico/ would set a fake PC host - that's fine for HTTP stub test
# (http_request is monkeypatched below). Import the firmware module.
import main as pico  # noqa: E402


def sample_state(**over):
    s = {
        "title": "Blinding Lights", "artist": "The Weeknd",
        "album": "After Hours", "playing": True, "status": "playing",
        "position": 60.0, "duration": 202.0, "source": "MSEdge",
        "accent": [255, 64, 64],
        "levels": [0.1 * i for i in range(16)], "level": 0.6, "audio": True,
        "art_id": None,
    }
    s.update(over)
    return s


def main_test():
    check("bounds landscape", pico.WIDTH == 320 and pico.HEIGHT == 240)
    check("sanitize ascii", pico.sanitize("Hello") == "Hello")
    check("sanitize accents", pico.sanitize("Beyonc\u00e9") == "Beyonce")
    check("sanitize smart quotes", pico.sanitize("\u201cHi\u201d") == '"Hi"')
    check("fmt_time", pico.fmt_time(0) == "0:00" and pico.fmt_time(95) == "1:35" and pico.fmt_time(3600) == "60:00")
    check("scroll fits -> 0", pico.scroll_offset(50, 100, 123456) == 0)
    check("scroll holds start", pico.scroll_offset(300, 100, 0) == 0)
    check("scroll mid", pico.scroll_offset(300, 100, 1500 + 100 * 25) == 100)
    check("scroll holds end", pico.scroll_offset(300, 100, 1500 + 200 * 25 + 500) == 200)

    check("update_state ok", pico.update_state(sample_state()) is True)
    check("state title", pico.STATE["title"] == "Blinding Lights")
    check("source label edge", pico.source_label() == "EDGE / YTM")
    pico.update_state(sample_state(source="music.youtube.com-5929F88E_vezhnr0wkvrcy!App"))
    check("source label YTM PWA", pico.source_label() == "YTM")
    pico.update_state(sample_state())
    now = time.ticks_ms()
    pos = pico.estimated_position(now)
    check("position estimate sane", 59.0 <= pos <= 202.0)
    pico.draw_screen(now)
    check("draw playing records update", ("update",) in pico.display.calls)
    check("led green-ish paused? playing set non-off", pico.led.rgb is not None)

    # Paused + long title marquee.
    pico.update_state(sample_state(
        title="A Very Long Song Title That Keeps Scrolling Across The Tiny Pico Screen Forever",
        artist="An Artist With A Fairly Long Name Indeed", playing=False, status="paused",
        position=12.0, accent=None))
    pico.display.calls.clear()
    pico.draw_screen(time.ticks_ms() + 4000)
    check("draw paused long title", ("update",) in pico.display.calls)
    check("paused led amber-ish", pico.led.rgb == (70, 45, 0))

    # Idle.
    pico.update_state(sample_state(title="", artist="", album="", playing=False,
                                   status="idle", position=0.0, duration=0.0, accent=None))
    pico.display.calls.clear()
    pico.draw_screen(time.ticks_ms())
    check("draw idle", ("update",) in pico.display.calls)
    check("idle led red-ish", pico.led.rgb == (60, 0, 0))

    # Bad states don't crash / don't clobber.
    check("update None rejected", pico.update_state(None) is False)
    check("update junk rejected", pico.update_state({"nope": 1}) is False)
    check("update bad types rejected", pico.update_state({"title": "x"}) is True)  # missing fields default

    # Serial command capture (print goes to USB serial on device).
    pico.update_state(sample_state())
    pico.last_serial_ms = time.ticks_ms()
    buf = io.StringIO()
    with redirect_stdout(buf):
        ok = pico.send_command("next")
    check("serial cmd sent", ok and json.loads(buf.getvalue().strip()) == {"cmd": "next"})

    # HTTP command path (monkeypatched transport).
    pico.last_serial_ms = None
    seen = {}

    def fake_http(method, path, body=None):
        seen["method"], seen["path"], seen["body"] = method, path, body
        return sample_state(title="Via HTTP", position=5.0)
    pico.http_request = fake_http
    check("http cmd ok", pico.http_cmd("toggle") is True)
    check("http cmd path/body", seen["path"] == "/cmd" and json.loads(seen["body"]) == {"cmd": "toggle"})
    check("http state applied", pico.STATE["title"] == "Via HTTP")
    check("http poll ok", pico.http_poll() is True and seen["method"] == "GET")

    # Buttons: edge-trigger only (hold = one command), Y cycles backlight.
    sends = []
    pico.send_command = lambda c: sends.append(c) or True
    for btn, expect in ((pico.BUTTON_PREV, "prev"), (pico.BUTTON_TOGGLE, "toggle"), (pico.BUTTON_NEXT, "next")):
        btn.v = 1
        pico._prev_pressed[id(btn)] = False
        pico.poll_buttons()
        btn.v = 0
        pico.poll_buttons()
        pico.poll_buttons()  # held: no repeat
        check(f"button {expect} edge", sends[-1] == expect and sends.count(expect) == 1)
        btn.v = 1
        pico.poll_buttons()
    before = pico.display.backlight
    pico.BUTTON_BRIGHT.v = 0
    pico._prev_pressed[id(pico.BUTTON_BRIGHT)] = False
    pico.poll_buttons()
    check("button Y changes backlight", pico.display.backlight != before)
    pico.BUTTON_BRIGHT.v = 1
    pico.poll_buttons()

    # Serial RX line parsing via poll_serial with a fake stdin/poll.
    class FakeReader:
        def __init__(self, data):
            self.data = bytearray(data)
        def read(self, n=1):
            out = bytes(self.data[:n])
            del self.data[:n]
            return out

    class FakePoll:
        def __init__(self, reader):
            self.reader = reader
        def poll(self, timeout=0):
            return [(None, 1)] if self.reader.data else []

    line = (json.dumps(sample_state(title="Serial Track")) + "\n").encode()
    reader = FakeReader(line)
    pico._serial_reader = reader
    pico._poll = FakePoll(reader)
    check("serial rx parses line", pico.poll_serial() is True and pico.STATE["title"] == "Serial Track")
    check("serial rx sets USB link", pico.link_via == "USB")

    # --- spectrum visualiser removed, album cover kept ---
    pico.update_state(sample_state(levels=[1.0] * 16, level=1.0, audio=True, art_id="abc123"))
    check("art pending from state", pico.STATE["art_pending"] == "abc123")
    import base64 as _b64
    jpg = b"\xff\xd8\xff\xe0fake-jpeg-bytes"
    check("apply_art ok", pico.apply_art(
        {"art_id": "abc123", "art_b64": _b64.b64encode(jpg).decode()}) is True)
    pico.display.calls.clear()
    pico.draw_screen(time.ticks_ms())
    check("old layout + cover decodes jpeg",
          ("update",) in pico.display.calls and any(c[0] == "jpegdecode" for c in pico.display.calls))
    check("ios transport glyphs drawn (polygon)", any(c[0] == "polygon" for c in pico.display.calls))
    check("old led playing green", pico.led.rgb == (0, 70, 0))
    check("no spectrum visualiser helpers",
          not hasattr(pico, "draw_visualizer") and not hasattr(pico, "led_color"))
    check("usb priority window is 10s", pico.SERIAL_FRESH_MS == 10000)
    check("led pins default to Display Pack 2.0", pico.LED_PINS == (6, 7, 8))
    check("led object created from LED_PINS", pico.led is not None and pico.led.pins == pico.LED_PINS)
    pico.update_state(sample_state(art_id=None))
    pico.display.calls.clear()
    pico.draw_screen(time.ticks_ms())
    check("no-art track draws placeholder, no jpeg",
          not any(c[0] == "jpegdecode" for c in pico.display.calls))

    # Regression test: run main() itself (the hardware bug was a
    # missing `global link_via` in main(), invisible to function-level
    # tests). Drive it with a fake sleep that raises KeyboardInterrupt
    # after some iterations, like the real Ctrl-C path.
    orig_sleep_ms = time.sleep_ms
    counter = {"n": 0}

    def raising_sleep(ms):
        counter["n"] += 1
        if counter["n"] > 40:
            raise KeyboardInterrupt
        orig_sleep_ms(1)

    pico.WIFI_SSID = ""  # serial-only config in sim (config.py default)
    time.sleep_ms = raising_sleep
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            pico.main()
        check("main loop raised KI", False)
    except KeyboardInterrupt:
        check("main loop runs iterations without UnboundLocal", counter["n"] > 40)
    finally:
        time.sleep_ms = orig_sleep_ms
    check("main loop printed no 'loop error'", "loop error" not in buf.getvalue())

    print("\nALL PICO SIM TESTS PASSED")


if __name__ == "__main__":
    main_test()
