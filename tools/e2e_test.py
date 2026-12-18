r"""End-to-end test: real bridge subprocesses (demo + live SMTC +
serial loopback) plus the simulated Pico firmware talking raw HTTP
the way the real Pico code does. Run:  python tools\e2e_test.py"""
import importlib.util
import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRIDGE = os.path.join(ROOT, "pc", "now_playing_bridge.py")
PY = sys.executable


def check(name, cond):
    print(("PASS" if cond else "FAIL"), name, flush=True)
    if not cond:
        raise AssertionError(name)


def http(method, port, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def wait_http(port, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            return http("GET", port, "/ping")
        except Exception:
            time.sleep(0.4)
    raise AssertionError(f"bridge on {port} never came up")


def start_bridge(args, log_name):
    log_path = os.path.join(ROOT, "tools", log_name)
    logf = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [PY, "-u", BRIDGE] + args, stdout=logf, stderr=subprocess.STDOUT,
        cwd=os.path.join(ROOT, "pc"),
    )
    return proc, logf, log_path


def stop(proc, logf):
    proc.terminate()
    try:
        proc.wait(timeout=8)
    except Exception:
        proc.kill()
        proc.wait(timeout=8)
    logf.close()


def main():
    # ---- demo bridge over HTTP --------------------------------------
    proc, logf, log_path = start_bridge(
        ["--demo", "--no-serial", "--host", "127.0.0.1", "--http-port", "18765"],
        "e2e_demo.log")
    try:
        code, ping = wait_http(18765)
        check("demo /ping", code == 200 and ping["ok"] and ping["demo"])
        code, st = http("GET", 18765, "/now")
        check("demo /now playing", code == 200 and st["playing"] and st["title"])
        first_title = st["title"]
        code, st2 = http("POST", 18765, "/cmd", {"cmd": "next"})
        check("demo next changes track", code == 200 and st2["title"] != first_title)
        code, st3 = http("POST", 18765, "/cmd", {"cmd": "toggle"})
        check("demo toggle pauses", code == 200 and st3["playing"] is False)

        # ---- simulated Pico raw-HTTP against the demo bridge --------
        spec = importlib.util.spec_from_file_location(
            "picosim", os.path.join(ROOT, "tools", "test_pico_sim.py"))
        sim = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sim)
        pico = sim.pico
        pico.PC_HOST = "127.0.0.1"
        pico.PC_PORT = 18765
        check("pico raw http poll", pico.http_poll() is True)
        check("pico got demo title", pico.STATE["title"] == st3["title"])
        check("pico raw http cmd", pico.http_cmd("toggle") is True)
        check("pico toggle applied", pico.STATE["playing"] is True)
        pico.draw_screen(sim.time.ticks_ms())
        check("pico drew demo state", ("update",) in pico.display.calls)
    finally:
        stop(proc, logf)
    print("     demo log:", log_path)

    # ---- serial loopback transport ----------------------------------
    proc, logf, log_path = start_bridge(
        ["--demo", "--serial", "loop://", "--host", "127.0.0.1", "--http-port", "18767"],
        "e2e_serial.log")
    try:
        code, ping = wait_http(18767)
        time.sleep(3.0)  # let the serial thread write several state lines
        check("serial-loop bridge alive", proc.poll() is None and code == 200)
    finally:
        stop(proc, logf)
    with open(log_path, encoding="utf-8") as f:
        text = f.read()
    check("serial thread opened loop port", "serial: opening loop://" in text)
    print("     serial log:", log_path)

    # ---- live SMTC bridge (read-only, never sends media commands) ---
    proc, logf, log_path = start_bridge(
        ["--no-serial", "--host", "127.0.0.1", "--http-port", "18766"],
        "e2e_live.log")
    try:
        code, ping = wait_http(18766)
        code, st = http("GET", 18766, "/now")
        for k in ("title", "artist", "playing", "status", "position", "duration", "source",
                  "levels", "level", "audio", "art_id"):
            check(f"live /now has {k}", k in st)
        check("live levels shape", len(st["levels"]) == 16 and all(0.0 <= v <= 1.0 for v in st["levels"]))
        print("     live audio:", st["audio"], "level:", round(st["level"], 3),
              "art_id:", st["art_id"], "maxband:", round(max(st["levels"]), 3))
        print("     live now-playing:", {k: st[k] for k in ("title", "artist", "status", "source")})
        check("live bridge reachable", code == 200 and ping["ok"])
    finally:
        stop(proc, logf)
    print("     live log:", log_path)

    print("\nALL E2E TESTS PASSED")


if __name__ == "__main__":
    main()
