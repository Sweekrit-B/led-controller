"""Controller for a Daybetter LED strip, a MeRGBW sunset lamp and a YUNZII AL71 keyboard. Run: .venv/bin/python app.py

With --headless it keeps the connections and the local server without a window, for led-controller.service.
"""
import asyncio
import json
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bleak import BleakClient, BleakScanner
from daybetter_led_strip import DaybetterLedStrip
from daybetter_led_strip.const import SERVICE_DISCOVERY, Effect

import keyboard

PORT = 8765
COMMAND_STATUS = 0x10  # in the library's protocol notes, but it has no method for it
PAGE = Path(__file__).with_name("index.html")
CHROME_PROFILE = Path.home() / ".local/share/led-controller"

# Only the newest value per kind is kept, so dragging never builds a backlog of slow BLE writes.
pending = {"strip": {}, "lamp": {}, "keyboard": {}}
status = {name: {"connected": False, "power": None, "message": "Starting"} for name in pending}
# Whether each Bluetooth light should be held. Disconnecting one lets its phone app or another computer connect.
wanted = {"strip": True, "lamp": True}
for name in wanted:
    status[name]["released"] = False
scan_lock = asyncio.Lock()  # Bluetooth allows one scan at a time per app


def parse_command(device, name, value):
    """Turn a command from the page into arguments for queue(). Raises on bad input."""
    commands = pending[device]
    if device == "keyboard":
        # The keyboard stores all its lighting in one write, so the page sends everything together.
        effect, brightness, speed = bytes([value["effect"], value["brightness"], value["speed"]])
        color = value["color"] and tuple(bytes(list(value["color"])))  # None is rainbow
        side = bytes(list(value["side"]))
        if len(side) != 4 or any(n > limit for n, limit in zip(side, keyboard.SIDE_LIMITS)):
            raise ValueError("side")
        if name != "lighting" or effect not in keyboard.EFFECTS or max(brightness, speed) > 4 or color and len(color) != 3:
            raise ValueError(name)
        return commands, "lighting", "apply", (effect, color, brightness, speed, side)
    if name == "power":
        return commands, "power", "set_power", bool(value)
    if name == "brightness" and 0 <= value <= 100:
        return commands, "brightness", "set_brightness", int(value)
    # Colors and effects replace each other, so they share the "look" slot.
    if name == "color":
        red, green, blue = bytes(list(value))
        return commands, "look", "set_color", (red, green, blue)
    if name == "effect" and device == "strip":
        return commands, "look", "set_effect", Effect[value]
    raise ValueError(name)


def parse_connection(device, name, value):
    """Turn a disconnect or connect request into (light, keep it connected). Raises on bad input."""
    if name != "connection" or device not in wanted or not isinstance(value, bool):
        raise ValueError(name)
    return device, value


def set_connection(light, keep):
    """Ask run_light to release or take back a light; the status says so at once, as the change takes seconds."""
    wanted[light] = keep
    status[light].update(released=not keep, message=f"{'Connecting to' if keep else 'Disconnecting'} the {light}")


def queue(commands, kind, method, value):
    commands.pop(kind, None)  # re-insert at the end so commands go out in click order
    commands[kind] = (method, value)


async def send_pending(light, commands):
    while commands:
        kind = next(iter(commands))
        method, value = commands.pop(kind)
        if kind == "look" and not light.power:
            await light.set_power(True)  # both lights ignore colors while off
        await getattr(light, method)(value)


class Strip(DaybetterLedStrip):
    @staticmethod
    def matches(data):
        return SERVICE_DISCOVERY in data.service_uuids

    async def connect_to(self, device):
        await self.update_device(device, None)
        # Ask for the current state, so the power switch starts out right.
        await self._write_led_control(COMMAND_STATUS, b"\x00")


class Lamp:
    """MeRGBW sunset lamp. Protocol: https://github.com/davidanthoff/ha-mergbw#protocol"""
    WRITE = "0000fff3-0000-1000-8000-00805f9b34fb"
    NOTIFY = "0000fff4-0000-1000-8000-00805f9b34fb"

    def __init__(self, address):
        self.client = BleakClient(address)
        self.power = None
        self.brightness = None

    @staticmethod
    def matches(data):
        return data.local_name == "Sunset lights"

    @staticmethod
    def frame(command, *payload):
        body = bytes((0x55, command, 0xFF, len(payload) + 5, *payload))
        total = sum(body)
        while total > 0xFF:
            total = (total >> 8) + (total & 0xFF)
        return body + bytes((~total & 0xFF,))

    @property
    def connected(self):
        return self.client.is_connected

    async def connect_to(self, device):
        self.client = BleakClient(device, timeout=25)
        await self.client.connect()
        await self.client.start_notify(self.NOTIFY, self.on_reply)

    async def disconnect(self):
        await self.client.disconnect()

    def on_reply(self, _, reply):
        if reply[:2] == b"\x56\x00" and len(reply) > 4:
            self.power = reply[4] != 0

    async def send(self, command, *payload):
        await self.client.write_gatt_char(self.WRITE, self.frame(command, *payload), response=True)

    async def request_status(self):
        await self.send(0x00)

    async def set_power(self, on):
        await self.send(0x01, int(on))
        self.power = on
        if on and self.brightness is not None:
            await self.send(0x05, self.brightness)  # it ignores brightness changes while off

    async def set_color(self, rgb):
        await self.send(0x03, *rgb)

    async def set_brightness(self, percent):
        self.brightness = percent
        await self.send(0x05, percent)


async def find_light(scanner, light_type):
    async for device, data in scanner.advertisement_data():
        if light_type.matches(data):
            return device


async def run_light(name, light_type):
    """Keep one light connected and send it whatever the page queues."""
    light = None
    next_check = 0
    try:
        while True:
            try:
                if not wanted[name]:
                    if light:
                        await light.disconnect()
                        light = None
                    pending[name].clear()  # changes made while released would replay on reconnecting
                    status[name].update(connected=False, power=None, released=True,
                                        message=f"Disconnected. Other apps can connect to the {name} now.")
                    await asyncio.sleep(0.2)
                    continue
                status[name]["released"] = False
                if light and light.connected:
                    status[name].update(connected=True, power=light.power, message="Connected")
                    await send_pending(light, pending[name])
                    # The lamp reports its power only when asked. The strip reports it by itself.
                    if name == "lamp" and time.monotonic() > next_check:
                        await light.request_status()
                        next_check = time.monotonic() + 2
                    await asyncio.sleep(0.03)
                    continue
                status[name].update(connected=False, message=f"Looking for the {name}. Close its phone app if it is open.")
                # Keep scanning while connecting: the connection times out otherwise.
                async with scan_lock, BleakScanner() as scanner:
                    device = await asyncio.wait_for(find_light(scanner, light_type), 10)
                    status[name]["message"] = f"Found the {name}, connecting"
                    light = light_type(device.address)
                    await light.connect_to(device)
            except TimeoutError:
                continue  # not in range yet: let the other light search, then try again
            except Exception as error:
                status[name].update(connected=False, message=f"Bluetooth error, trying again: {error}")
                await asyncio.sleep(3)
    finally:
        if light:
            await light.disconnect()


async def run_keyboard():
    """Send the keyboard whatever the page queues."""
    commands = pending["keyboard"]
    try:
        while True:
            newest = commands.get("lighting")
            await asyncio.sleep(0.4)
            try:
                keyboard.find()
                # Wait for a drag to end: every write is saved, which wears the keyboard's memory.
                if newest and commands.get("lighting") is newest:
                    del commands["lighting"]
                    try:
                        await asyncio.to_thread(keyboard.apply, *newest[1])
                    except OSError:
                        commands.setdefault("lighting", newest)  # try again, unless there is a newer one
                        raise
                status["keyboard"].update(connected=True, message="Dongle connected")
            except OSError as error:
                status["keyboard"].update(connected=False, message=str(error))
    finally:
        if commands:
            await asyncio.to_thread(keyboard.apply, *commands["lighting"][1])


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body=b"", content_type="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            self.reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/status":
            self.reply(200, json.dumps(status).encode())
        else:
            self.reply(404)

    def do_POST(self):
        # Both checks stop other websites in the browser from controlling the lights.
        local = self.headers["Host"] in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")
        if not local or self.headers["Content-Type"] != "application/json":
            return self.reply(403)
        try:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if body.get("name") == "connection":
                light, keep = parse_connection(**body)
                self.server.loop.call_soon_threadsafe(set_connection, light, keep)
                return self.reply(204)
            command = parse_command(**body)
        except (AttributeError, KeyError, TypeError, ValueError):
            return self.reply(400)
        self.server.loop.call_soon_threadsafe(queue, *command)
        self.reply(204)

    def log_message(self, *args):
        pass


def start_server():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.loop = asyncio.get_running_loop()
    threading.Thread(target=server.serve_forever, daemon=True).start()


async def open_window():
    """Show the page in its own window and wait until it is closed."""
    # Without a separate profile, Chrome hands over to a running browser and exits at once.
    window = await asyncio.create_subprocess_exec(
        "google-chrome", f"--app=http://127.0.0.1:{PORT}", f"--user-data-dir={CHROME_PROFILE}",
        "--window-size=1180,780", "--no-first-run", "--no-default-browser-check",
    )
    await window.wait()


async def until_stopped():
    """Wait for SIGTERM (systemctl stop) or Ctrl+C, so the lights disconnect cleanly."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()


async def main(headless=False):
    try:
        start_server()
    except OSError:  # already running, perhaps as the service: show another window of it
        return None if headless else await open_window()
    lights = [asyncio.create_task(run_light("strip", Strip)), asyncio.create_task(run_light("lamp", Lamp)),
              asyncio.create_task(run_keyboard())]
    try:
        await (until_stopped() if headless else open_window())
    finally:
        for light in lights:
            light.cancel()
        await asyncio.gather(*lights, return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(main(headless="--headless" in sys.argv[1:]))
    except KeyboardInterrupt:
        pass
