"""Run: .venv/bin/python test_app.py (no lights needed)"""
import asyncio

import app
from daybetter_led_strip.const import Effect


class FakeStrip:
    power = False

    def __init__(self):
        self.sent = []

    async def set_power(self, on):
        self.power = on
        self.sent.append(("power", on))

    async def set_color(self, rgb):
        self.sent.append(("color", rgb))

    async def set_effect(self, effect):
        self.sent.append(("effect", effect))


def sent_after(*commands):
    strip = FakeStrip()
    for command in commands:
        app.queue(*command)
    asyncio.run(app.send_pending(strip, app.pending["strip"]))
    return strip.sent


red = app.parse_command("strip", "color", [255, 0, 0])
strobe = app.parse_command("strip", "effect", "STROBE_RGB")
on, off = app.parse_command("strip", "power", True), app.parse_command("strip", "power", False)

# Disconnecting is only for the Bluetooth lights, with a true or false.
assert app.parse_connection("strip", "connection", False) == ("strip", False)
for bad in [("keyboard", "connection", False), ("strip", "connection", "no"), ("strip", "power", False)]:
    try:
        app.parse_connection(*bad)
    except ValueError:
        pass
    else:
        raise AssertionError(bad)

# The newest look wins, and it turns the strip on first.
assert sent_after(red, strobe) == [("power", True), ("effect", Effect.STROBE_RGB)]
# The last click wins, even when an older command of that kind was still waiting.
assert sent_after(on, red, off)[-1] == ("power", False)

# Commands for the lamp never reach the strip.
assert sent_after(app.parse_command("lamp", "color", [255, 45, 0])) == []
assert app.pending["lamp"] == {"look": ("set_color", (255, 45, 0))}
# Known frames from the protocol notes.
assert app.Lamp.frame(0x00).hex() == "5500ff05a5"
assert app.Lamp.frame(0x03, 255, 140, 40).hex() == "5503ff08ff8c28ea"

# Keyboard: known frames, and settings read from a real one.
keyboard = app.keyboard
assert keyboard.frame(0x44, 1).hex() == "1344010000" + "00" * 14 + "58"
assert keyboard.frame(0x0A, 1, data=b"\x07", length=4).hex() == "130a01000407" + "00" * 13 + "29"
config = bytes.fromhex(
    "0103030100000404070007200100010000000801040400ff0400000000000000"
    "000000000000000000000000000000000000000000000000ffff044704400447"
    "0447040004470234044704470447044704470447044704470447044704470447"
    "0447074707470744074407440744074407440744040404040404040404045aa5")
assert keyboard.valid(config) and not keyboard.valid(config[1:] + b"\0")
sunset = app.parse_command("keyboard", "lighting", {"effect": 7, "color": [255, 45, 0], "brightness": 4, "speed": 3, "side": [3, 0, 2, 4]})[3]
changed = keyboard.change(config, *sunset)
assert keyboard.valid(changed) and {i: b for i, (a, b) in enumerate(zip(config, changed)) if a != b} == {18: 3, 19: 0, 20: 2, 70: 4, 71: 0x30}
colors = keyboard.palette(sunset[1])
assert len(colors) == 512 and colors[147:153].hex() == "ff2d0000ff00" and len(keyboard.frames(9, 0x25, colors)) == 37

lighting = {"effect": 7, "color": None, "brightness": 4, "speed": 3, "side": [8, 1, 4, 4]}
assert app.parse_command("keyboard", "lighting", lighting)
for bad in [("keyboard", "power", True), ("keyboard", "other", lighting), ("keyboard", "lighting", {**lighting, "effect": 6}),
            ("keyboard", "lighting", {**lighting, "speed": 5}), ("keyboard", "lighting", {**lighting, "color": [1, 2]}),
            ("keyboard", "lighting", {**lighting, "side": [11, 1, 4, 4]}), ("keyboard", "lighting", {**lighting, "side": 4}),
            ("strip", "color", [256, 0, 0]), ("strip", "color", 3), ("strip", "brightness", 101), ("strip", "effect", "NOPE"),
            ("strip", "other", 1), ("lamp", "effect", "STROBE_RGB"), ("other", "power", True)]:
    try:
        app.parse_command(*bad)
    except (KeyError, TypeError, ValueError):
        continue
    raise AssertionError(f"accepted {bad}")
print("ok")
