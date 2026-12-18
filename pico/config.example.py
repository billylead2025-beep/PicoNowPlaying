# PicoNowPlaying - Pico-side config TEMPLATE.
# Copy this file to config.py next to main.py (on the PC and on the Pico)
# and fill in your values. pico/config.py is git-ignored on purpose:
# it contains your WiFi password - never commit it.

# --- WiFi (leave SSID empty for USB-serial-only mode) -----------------
WIFI_SSID = ""
WIFI_PASSWORD = ""

# --- PC bridge ---------------------------------------------------------
# LAN IP of the PC running the bridge (printed in the bridge log at
# startup, e.g. "Pico should use PC_HOST=192.168.1.50"). For a stable
# address, give the PC a static IP (tools/set_static_ip.ps1) or a DHCP
# reservation on your router.
PC_HOST = "192.168.1.50"
PC_PORT = 8765

# --- Display -----------------------------------------------------------
ROTATE = 0          # 0 = landscape 320x240 (buttons labelled a b x y)
BRIGHTNESS = 0.9    # backlight 0.0-1.0, Y button cycles dim levels
