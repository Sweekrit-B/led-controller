"""Controller for a Daybetter LED strip, a MeRGBW sunset lamp and a YUNZII AL71 keyboard. Run: .venv/bin/python app.py (Windows: .venv\\Scripts\\python app.py)

With --headless it keeps the connections and the local server without a window, to run in the background.
"""
import asyncio
import collections
import json
import os
import signal
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bleak import BleakClient, BleakScanner
from daybetter_led_strip import DaybetterLedStrip
from daybetter_led_strip.const import SERVICE_DISCOVERY, Effect

import keyboard
import sound
import spotify

PORT = 8765
COMMAND_STATUS = 0x10  # in the library's protocol notes, but it has no method for it
PAGE = Path(__file__).with_name("index.html")
WINDOWS = sys.platform == "win32"
CHROME_PROFILE = (Path(os.environ["LOCALAPPDATA"]) if WINDOWS else Path.home() / ".local/share") / "led-controller"

# Only the newest value per kind is kept, so dragging never builds a backlog of slow BLE writes.
pending = {"strip": {}, "lamp": {}, "keyboard": {}}
status = {name: {"connected": False, "power": None, "message": "Starting", "sync": False, "sound": ""} for name in pending}
synced = set()  # lights that follow sound
# How they follow it. from and to are hues; delay (ms) holds the colors back for a speaker that buffers, such as AirPlay.
settings = {"style": "spectrum", "from": 260, "to": 340, "mic": False, "smooth": 50, "delay": 0}
SETTINGS_FILE = CHROME_PROFILE / "sound.json"
account = spotify.Spotify(CHROME_PROFILE / "spotify.json")
music = {"track": None, "message": ""}  # what Spotify is playing
# Smooth is set once per song, from its tempo. heard: the song being heard. done: the last one that has its Smooth,
# and its title in Spotify.
auto = {"bpm": None, "heard": None, "done": None, "title": None}
# The last HISTORY seconds of sound sync, for the page's graph: what was heard (loudness, bass, mids, treble) and
# the color sent to the lights, each with its time.monotonic(). Kept in memory only.
HISTORY = 10
heard_history, shown_history = collections.deque(), collections.deque()
calibration = {"state": "idle", "message": "", "until": 0}  # Calibrate measuring the speaker's delay; until: shown till then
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
    if name == "sync" and device in ("strip", "lamp"):
        return commands, "sync", None, bool(value)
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


def parse_settings(new):
    """The sound settings with the page's changes. Raises on bad input."""
    merged = {**settings, **new}
    if set(merged) != set(settings) or merged["style"] not in sound.STYLES or type(merged["mic"]) is not bool or not all(0 <= int(merged[k]) < 360 for k in ("from", "to")) or not 0 <= int(merged["smooth"]) <= 100 or not 0 <= int(merged["delay"]) <= sound.MAX_DELAY:
        raise ValueError("settings")
    return {"style": merged["style"], "from": int(merged["from"]), "to": int(merged["to"]), "mic": merged["mic"], "smooth": int(merged["smooth"]), "delay": int(merged["delay"])}


def start_calibration():
    """Measure the speaker's delay with clicks and the microphone, in the background, and set Delay to it."""
    if calibration["state"] == "listening":
        return

    async def measure():
        try:
            delay = await asyncio.to_thread(sound.calibrate)
            change_settings({"delay": delay})
            calibration.update(state="done", message=f"Delay set to {delay / 1000:.2f} s.")
        except Exception as error:  # OSError carries a message for the person; anything else is unexpected
            calibration.update(state="failed", message=str(error) if isinstance(error, OSError) else "Calibrate failed.")
        calibration["until"] = time.monotonic() + 20

    calibration.update(state="listening", until=float("inf"),
                       message=f"Playing clicks through the speaker for about {round(sound.CALIBRATE_TOTAL)} s.")
    asyncio.get_running_loop().create_task(measure())


def change_settings(new):
    settings.update(new)
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps({**settings, "mic": False}), encoding="utf-8")  # the microphone starts off


def follow_tempo(moment):
    """Set Smooth when a song's tempo is first known. The slider stays free to change it."""
    auto.update(heard=moment.get("song"), bpm=moment.get("tempo"))
    if auto["bpm"] is None or auto["heard"] == auto["done"]:
        return
    title = music["track"] and music["track"]["title"]
    same = title is not None and title == auto["title"]  # a song resumed after a pause keeps its Smooth
    auto.update(done=auto["heard"], title=title)
    if not same:
        change_settings({"smooth": sound.smoothness_for(auto["bpm"])})


def keep_smoothness():
    """Smooth was chosen by hand, so leave it alone for the rest of this song."""
    auto.update(done=auto["heard"], title=music["track"] and music["track"]["title"])


def change_by_hand(new, names):
    """A change from the page. names: the settings that it asked for."""
    if "smooth" in names:
        keep_smoothness()
    change_settings(new)


def load_settings():
    try:
        settings.update(parse_settings({**json.loads(SETTINGS_FILE.read_text(encoding="utf-8")), "mic": False}))
    except (OSError, TypeError, ValueError):
        pass  # none saved yet, or unreadable: keep the defaults


def parse_connection(device, name, value):
    """Turn a disconnect or connect request into (light, keep it connected). Raises on bad input."""
    if name != "connection" or device not in wanted or not isinstance(value, bool):
        raise ValueError(name)
    return device, value


def set_connection(light, keep):
    """Ask run_light to release or take back a light; the status says so at once, as the change takes seconds."""
    wanted[light] = keep
    if not keep:
        set_sync(light, False)
    status[light].update(released=not keep, message=f"{'Connecting to' if keep else 'Disconnecting'} the {light}")


def queue(commands, kind, method, value):
    device = next(name for name in pending if pending[name] is commands)
    if kind == "sync":
        if value and not wanted[device]:
            return
        commands.pop("look", None)
        set_sync(device, value)
        if not value:
            return
        kind, method = "power", "set_power"  # turn it on once. Colors from sound never do.
    elif kind in ("power", "look") and device in synced:
        set_sync(device, False)  # choosing something by hand ends following the sound
        commands.pop("look", None)
    commands.pop(kind, None)  # re-insert at the end so commands go out in click order
    commands[kind] = (method, value)


def set_sync(device, on):
    (synced.add if on else synced.discard)(device)
    status[device].update(sync=on, sound="")


def show_sound(rgb):
    """Queue a color from the sound for the lights that follow it."""
    for name in synced:
        # A light that was switched off, for example with its remote, stays off.
        if status[name]["connected"] and status[name]["power"] is not False:
            pending[name]["look"] = ("set_color", rgb)  # only the newest waits, so slow lights skip steps


def sound_failed(message):
    for name in synced:
        status[name]["sound"] = message


def remember(history, now, values):
    history.append((now, values))
    while history and history[0][0] < now - HISTORY:
        history.popleft()


def recent_sound():
    """The graph's data: entries as [seconds before now, values...], oldest first."""
    now = time.monotonic()
    ago = lambda history: [[round(at - now, 3), *values] for at, values in history if at >= now - HISTORY]
    return {"delay": settings["delay"], "heard": ago(heard_history), "shown": ago(shown_history)}


async def run_sound():
    """While any light follows sound, listen and color the lights."""
    loop = asyncio.get_running_loop()
    heard = {"loud": 0}
    delay = sound.Delay()

    def hear(value):
        now = time.monotonic()
        for name in synced:  # sound arrives, so any earlier "Cannot hear" no longer applies
            status[name]["sound"] = ""
        delay.add(now, value)
        bands = value[1] if value[1] is not None else (0, 0, 0)
        moment = value[2] or {}
        if synced:
            follow_tempo(moment)
        remember(heard_history, now, [round(value[0] or 0, 3), *(round(float(band), 3) for band in bands),
                                      moment.get("build", 0), moment.get("drops", 0), moment.get("sections", 0),
                                      int(bool(moment.get("gap")))])
        if value[0] is not None:
            heard["loud"] = now

    wanted, microphone, fresh, stop = sound.start(lambda value: loop.call_soon_threadsafe(hear, value),
                               lambda message: loop.call_soon_threadsafe(sound_failed, message))
    painter = sound.Painter()
    title = None
    try:
        while True:
            (microphone.set if settings["mic"] else microphone.clear)()
            (wanted.set if synced else wanted.clear)()
            if synced:
                now = time.monotonic()
                track = music["track"]
                if track and track["title"] != title:
                    if title is not None:
                        fresh.set()  # a new song is measured against itself, not the last one
                    title = track["title"]
                # Spotify says music is playing, but nothing is heard: it plays elsewhere, such as on a PS5.
                drifting = bool(track) and now - heard["loud"] > 2
                value = delay.value(now, settings["delay"])
                color = painter.step(value, settings, track and track["colors"], drifting, now)
                remember(shown_history, now, list(color))
                show_sound(color)
            else:
                painter = sound.Painter()  # so that the next time fades in from dim
                auto["bpm"] = None
            await asyncio.sleep(sound.STEP)
    finally:
        await asyncio.to_thread(stop)


def player():
    """What Spotify plays and the devices it can play on, for other apps such as Isle. Asks Spotify each time."""
    answer = {"connected": account.connected, "can_switch": account.can_switch, "playing": None, "devices": [],
              "message": ""}
    if account.connected:
        try:
            answer.update(playing=account.playing(), devices=account.devices())
        except spotify.Wait:
            answer["message"] = "Spotify asked for fewer requests. Trying again soon."
        except Exception as error:  # no internet, or a reply that is not as expected
            answer["message"] = str(error) or "Spotify did not answer."
    return answer


async def run_spotify():
    """Ask Spotify what is playing while any light follows sound."""
    while True:
        seconds = 1
        if synced and account.connected:
            seconds = 3
            try:
                music.update(track=await asyncio.to_thread(account.playing), message="")
            except spotify.Wait as wait:
                seconds = wait.args[0]
            except Exception as error:  # no internet, or a reply that is not as expected
                music.update(track=None, message=str(error))
                seconds = 10
        else:
            music.update(track=None)
        await asyncio.sleep(seconds)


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
                                        message=f"Disconnected. Other apps can use the {name}.")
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
                await asyncio.to_thread(keyboard.find)  # slow enough on Windows to stall the lights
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

    def local(self):
        return self.headers["Host"] in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if not self.local():  # another website's address pointed here must not read what is playing
            self.reply(403)
        elif url.path == "/":
            self.reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/status":
            shown = calibration if time.monotonic() < calibration["until"] else {"state": "idle", "message": ""}
            sounds = {**settings, **music, "connected": account.connected, "bpm": auto["bpm"],
                      "calibration": {"state": shown["state"], "message": shown["message"]}}
            self.reply(200, json.dumps({**status, "music": sounds}).encode())
        elif url.path == "/sound":
            self.reply(200, json.dumps(recent_sound()).encode())
        elif url.path == "/spotify/player":
            self.reply(200, json.dumps(player()).encode())
        elif url.path == "/spotify/callback":
            self.finish_sign_in(dict(urllib.parse.parse_qsl(url.query)))
        else:
            self.reply(404)

    def finish_sign_in(self, query):
        """Spotify sends the browser here after the user agrees. Nothing from the address is shown on the page."""
        try:
            account.finish_sign_in(query["code"], query["state"])
            code, text = 200, "Spotify is connected. You can close this tab."
        except Exception:
            code, text = 400, "Spotify was not connected. Press Connect in LED Controller and try again."
        self.reply(code, text.encode(), "text/plain; charset=utf-8")

    def do_POST(self):
        # Both checks stop other websites in the browser from controlling the lights.
        if not self.local() or self.headers["Content-Type"] != "application/json":
            return self.reply(403)
        try:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            data = json.loads(body)
            if self.path == "/calibrate":
                action = (start_calibration,)
            elif self.path == "/settings":
                action = change_by_hand, parse_settings(data), set(data)
            elif self.path == "/spotify":
                if data["action"] == "connect":
                    redirect = f"http://127.0.0.1:{PORT}/spotify/callback"
                    # The page opens it: the background service has no display to open a browser on.
                    url = account.sign_in_url(data["client_id"].strip(), redirect)
                    return self.reply(200, json.dumps({"url": url}).encode())
                elif data["action"] == "device":
                    try:
                        account.transfer(data["id"])
                    except (OSError, spotify.Wait) as error:
                        return self.reply(502, str(error).encode(), "text/plain; charset=utf-8")
                elif data["action"] == "disconnect":
                    account.disconnect()
                    music.update(track=None, message="")
                else:
                    raise ValueError("action")
                return self.reply(204)
            elif data.get("name") == "connection":
                action = set_connection, *parse_connection(**data)
            else:
                action = queue, *parse_command(**data)
        except (AttributeError, KeyError, TypeError, ValueError):
            return self.reply(400)
        self.server.loop.call_soon_threadsafe(*action)
        self.reply(204)

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    # On Windows, address reuse would let a second copy of the app share the port instead of being refused.
    allow_reuse_address = not WINDOWS


def start_server():
    server = Server(("127.0.0.1", PORT), Handler)
    server.loop = asyncio.get_running_loop()
    threading.Thread(target=server.serve_forever, daemon=True).start()


def find_browser():
    if not WINDOWS:
        return "google-chrome"
    # Windows does not put browsers on PATH. Edge takes the same options and comes with Windows.
    for program in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
        for folder in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            path = Path(os.environ.get(folder, ""), program)
            if path.is_file():
                return str(path)
    raise FileNotFoundError("Install Google Chrome or Microsoft Edge.")


async def open_window():
    """Show the page in its own window and wait until it is closed."""
    # Without a separate profile, Chrome hands over to a running browser and exits at once.
    window = await asyncio.create_subprocess_exec(
        find_browser(), f"--app=http://127.0.0.1:{PORT}", f"--user-data-dir={CHROME_PROFILE}",
        "--window-size=1180,780", "--no-first-run", "--no-default-browser-check",
    )
    await window.wait()


async def until_stopped():
    """Wait for SIGTERM (systemctl stop) or Ctrl+C, so the lights disconnect cleanly."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        # Not loop.add_signal_handler: Windows does not have it.
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    await stop.wait()


async def main(headless=False):
    try:
        start_server()
    except OSError:  # already running, perhaps as the service: show another window of it
        return None if headless else await open_window()
    load_settings()
    lights = [asyncio.create_task(run_light("strip", Strip)), asyncio.create_task(run_light("lamp", Lamp)),
              asyncio.create_task(run_keyboard()), asyncio.create_task(run_sound()),
              asyncio.create_task(run_spotify())]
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
