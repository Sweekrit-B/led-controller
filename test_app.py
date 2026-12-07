"""Run: .venv/bin/python test_app.py (no lights needed). Windows: .venv\\Scripts\\python test_app.py"""
import asyncio
import sys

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

# Reading settings and writing them back, against a stand-in for the dongle that answers like the real one.
class FakeDongle(keyboard.Dongle):
    def __init__(self):
        self.replies, self.sent = [], []

    def send(self, packet):
        self.sent.append(packet)
        if packet[1] == 0x44:
            for i in range(10):
                part = config[i * 14:i * 14 + 14]
                body = bytes((0x13, 0x44, 0x0A, i, len(part))) + part.ljust(14, b"\0")
                self.replies.append(body + bytes((sum(body) & 0xFF,)))
        else:
            self.replies.append(packet)

    def receive(self, seconds):
        return self.replies.pop(0) if self.replies else b""


dongle = FakeDongle()
assert dongle.read() == config
dongle.write(changed, colors)
assert len(dongle.sent) == 1 + 10 + 37 + 1


async def second_copy_is_refused():
    app.PORT = 0  # any free port
    first = app.Server(("127.0.0.1", app.PORT), app.Handler)
    try:
        app.Server(first.server_address, app.Handler).server_close()
    except OSError:
        return True
    finally:
        first.server_close()


assert asyncio.run(second_copy_is_refused())

# Following sound: only the two lights can, and choosing anything by hand ends it.
import tempfile
from pathlib import Path

import numpy as np
import sound

try:
    app.parse_command("keyboard", "sync", True)
    raise AssertionError("the keyboard saves every write, so it must not follow sound")
except (KeyError, TypeError, ValueError):
    pass
strip_commands = app.pending["strip"]
strip_commands.clear()
app.queue(*app.parse_command("strip", "sync", True))
assert app.synced == {"strip"} and strip_commands == {"power": ("set_power", True)}
app.status["strip"].update(connected=True, power=False)
app.show_sound((1, 2, 3))
assert "look" not in strip_commands  # a light that is off stays off
app.status["strip"]["power"] = True
app.show_sound((1, 2, 3))
assert strip_commands["look"] == ("set_color", (1, 2, 3))
app.queue(*app.parse_command("strip", "brightness", 50))
assert app.synced == {"strip"}  # brightness still works while following
app.queue(*off)
assert not app.synced and "look" not in strip_commands and not app.status["strip"]["sync"]

t = np.arange(int(sound.RATE * sound.STEP)) / sound.RATE
tone = lambda hertz: np.repeat(0.5 * np.sin(2 * np.pi * hertz * t)[:, None], 2, axis=1)
spectrum = {"style": "spectrum", "from": 0, "to": 120, "smooth": 50}


def painted(samples, settings=spectrum, cover=None, drifting=False, seconds=0, steps=20):
    mixer, painter = sound.Mixer(), sound.Painter()
    heard = (None, None, None) if samples is None else [mixer.step(samples) for _ in range(12)][-1]
    return [painter.step(heard, settings, cover, drifting, seconds) for _ in range(steps)][-1]


for hertz, strongest in ((80, 0), (800, 1), (5000, 2)):
    color = painted(tone(hertz))
    assert color.index(max(color)) == strongest and max(color) > 4 * sorted(color)[1], (hertz, color)
# A color range from red to green: low sounds are red, high sounds are green.
ranged = {**spectrum, "style": "range"}
low, high = painted(tone(80), ranged), painted(tone(5000), ranged)
assert low[0] > 6 * low[1] and high[1] > 6 * high[0], (low, high)
covered = painted(tone(80), {**ranged, "style": "cover"}, [(0, 0, 255)])
assert covered[2] > 6 * max(covered[:2]), covered
# Quiet playback still counts: a steady sound is this song's typical level, brighter than silence.
assert max(painted(tone(80) * 0.0006)) > 100
assert max(painted(None)) < 100 and max(painted(None, drifting=True)) > 190
# Loud and silent in turns, as fast as possible, never makes the brightness jump.
mixer, painter = sound.Mixer(), sound.Painter()
levels = [max(painter.step(mixer.step(tone(80) * (i % 2)), spectrum, None, False, 0)) for i in range(40)]
assert all(-0.08 * 255 < b - a < 0.17 * 255 for a, b in zip(levels, levels[1:])) and min(levels) >= 0.34 * 255
# Smoother settings change less per step and stay in a narrower range. Even the sharpest cannot flash quickly.
swings = []
for smooth in (0, 50, 100):
    mixer, painter = sound.Mixer(), sound.Painter()
    levels = [max(painter.step(mixer.step(tone(80) * (i // 12 % 2)), {**spectrum, "smooth": smooth}, None, False, 0)) for i in range(96)]
    swings.append((max(b - a for a, b in zip(levels, levels[1:])), max(levels) - min(levels), min(levels)))
assert swings[0][0] > swings[1][0] > swings[2][0] and swings[0][1] > swings[1][1] > swings[2][1], swings
assert swings[0][0] <= 0.31 * 255 and swings[0][2] >= 0.19 * 255, swings
fade = sound.fading(0)
steps_per_flash = (1 - fade["floor"]) / fade["rise"] + (1 - fade["floor"]) / fade["fall"]
assert steps_per_flash * sound.STEP > 1 / 3  # fewer than 3 flashes a second
# A sudden change of pitch cross-fades from one color to the next.
mixer, painter = sound.Mixer(), sound.Painter()
colors = [painter.step(mixer.step(tone(80 if i < 20 else 5000)), spectrum, None, False, 0) for i in range(45)]
assert max(abs(x - y) for a, b in zip(colors, colors[1:]) for x, y in zip(a, b)) < 0.25 * 255
assert colors[19][0] > 4 * max(colors[19][1:]) and colors[-1][2] > 4 * max(colors[-1][:2]), (colors[19], colors[-1])

# The microphone: a quiet room's noise is silence, and music above it counts, also when it never pauses.
mixer = sound.Mixer(room=True)
assert all(mixer.step(tone(80) * 0.004)[0] is None for _ in range(50))
assert mixer.step(tone(80) * 0.05)[0] is not None
mixer = sound.Mixer(room=True)
assert all(mixer.step(tone(80) * 0.05)[0] is not None for _ in range(2000))

# A song: verse, a build-up (snare roll speeding up, a riser, no bass), a silent beat, a drop, a quiet breakdown, a
# second build-up and a half-time drop (fewer beats than its build-up). A loud master, so loudness alone barely changes.
R, BEAT, noisy = sound.RATE, 60 / 128, np.random.default_rng(3)
pad = lambda seconds, gain: gain * np.sin(2 * np.pi * 220 * np.arange(int(seconds * R)) / R)
kick_t = np.arange(int(0.15 * R)) / R
kick = np.sin(2 * np.pi * (50 + 80 * np.exp(-kick_t * 30)) * kick_t) * np.exp(-kick_t * 20)
snare = noisy.normal(0, 1, int(0.08 * R)) * np.exp(-np.arange(int(0.08 * R)) / 960) * 0.5


def place(track, sample, times, gain=1.0):
    for at in times:
        i = int(at * R)
        track[i:i + len(sample)] += gain * sample[:len(track[i:i + len(sample)])]


def groove(seconds, kick_gain, bass_gain, half=False):
    track, every = pad(seconds, 0.06), BEAT * (2 if half else 1)
    place(track, kick, np.arange(0, seconds, every), kick_gain)
    place(track, snare, np.arange(every, seconds, every * 2), 0.6)
    return track + bass_gain * np.sign(np.sin(2 * np.pi * 55 * np.arange(len(track)) / R))


def build_up(seconds):
    track, at = pad(seconds, 0.07), 0.0
    while at < seconds:
        place(track, snare, [at], 0.25 + 0.6 * at / seconds)
        at += BEAT / 2 ** min(3, int(4 * at / seconds))
    riser = noisy.normal(0, 1, len(track))
    for _ in range(3):
        riser = np.diff(riser, prepend=0)
    return track + (np.arange(len(track)) / len(track)) ** 2 * 0.06 * riser


parts = [groove(16, 0.35, 0.05), build_up(16), np.zeros(int(BEAT * R)), groove(12, 0.8, 0.35), pad(16, 0.1),
         build_up(12), groove(8, 0.8, 0.35, half=True)]
starts = np.cumsum([0] + [len(part) / R for part in parts])
song = np.tanh(np.concatenate(parts) * 1.5) * 0.7
size = int(R * sound.STEP)
mixer, painter = sound.Mixer(), sound.Painter()
heard, shown = [], []
for k in range(len(song) // size):
    heard.append(mixer.step(np.repeat(song[k * size:(k + 1) * size, None], 2, axis=1)))
    shown.append(max(painter.step(heard[-1], {**spectrum, "smooth": 0}, None, False, k * sound.STEP)))
at = lambda seconds: int(seconds / sound.STEP)
drops = [k * sound.STEP for k in range(1, len(heard)) if heard[k][2]["drops"] > heard[k - 1][2]["drops"]]
assert len(drops) == 2 and abs(drops[0] - starts[3]) < 0.2 and abs(drops[1] - starts[6]) < 0.2, (drops, starts)
assert any(moment["gap"] for _, _, moment in heard[at(starts[2]):at(starts[3])])  # the silent beat before the drop
assert max(moment["build"] for _, _, moment in heard[at(starts[2]) - 24:at(starts[2])]) > 0.4
assert max(moment["build"] for _, _, moment in heard[:at(starts[1])]) < 0.3  # a verse is not a build-up
assert np.mean([moment["calm"] for _, _, moment in heard[at(starts[4]) + 24:at(starts[5])]]) > 0.9  # the breakdown
assert heard[at(starts[5]) - 1][2]["sections"] >= 3  # new parts at the build-up, the drop and the breakdown
# The light rises through the build-up, nearly goes dark in the gap, flashes on the drop and dims in the breakdown.
assert np.mean(shown[at(starts[2]) - 24:at(starts[2])]) > np.mean(shown[at(starts[1]):at(starts[1]) + 48]) + 40
assert min(shown[at(starts[2]):at(starts[3]) + 1]) < 0.3 * 255 and max(shown[at(starts[3]):at(starts[3]) + 12]) > 250
assert np.mean(shown[at(starts[4]) + 48:at(starts[5])]) < 0.25 * 255
# A pause starts a new song: its level is not measured against the last one.
mixer.step(np.zeros((size, 2)))
assert all(mixer.step(np.zeros((size, 2)))[0] is None for _ in range(sound.steps(sound.FRESH)))
assert mixer.typical == {} and mixer.drops == 2

# Tempo: found from the beats, and not made up for sound without any.
def tempo_heard(samples):
    mixer, size = sound.Mixer(), int(sound.RATE * sound.STEP)
    for k in range(len(samples) // size):
        mixer.step(np.repeat(samples[k * size:(k + 1) * size, None], 2, axis=1))
    return mixer.tempo


def beat_at(bpm, seconds=14):
    track = pad(seconds, 0.05)
    place(track, kick, np.arange(0, seconds, 60 / bpm), 0.7)
    place(track, snare, np.arange(30 / bpm, seconds, 60 / bpm), 0.15)  # quieter off-beats
    return track


for bpm in (85, 92, 100, 128, 140, 150):
    found = tempo_heard(beat_at(bpm))
    assert found and abs(found - bpm) <= 0.03 * bpm, (bpm, found)
# Very slow and very fast beats can pass for double or half. They are never taken for an unrelated tempo.
for bpm in (65, 75, 160, 170):
    found = tempo_heard(beat_at(bpm))
    assert found and min(abs(found / (bpm * times) - 1) for times in (0.5, 1, 2)) <= 0.03, (bpm, found)
assert tempo_heard(pad(32, 0.2)) is None
assert tempo_heard(np.random.default_rng(5).normal(0, 0.1, sound.RATE * 32)) is None
assert tempo_heard(beat_at(120, 8)) is None  # too soon to tell
assert sound.smoothness_for(60) == 80 and sound.smoothness_for(130) == 45 and sound.smoothness_for(200) == 30
# A pause starts one new song, however long it lasts.
mixer = sound.Mixer()
mixer.step(np.full((4000, 2), 0.1))
before = mixer.song
for _ in range(200):
    mixer.step(np.zeros((4000, 2)))
assert mixer.song == before + 1

assert app.settings["mic"] is False
assert app.parse_settings({"mic": True})["mic"] is True
app.SETTINGS_FILE = Path(tempfile.mkdtemp()) / "sound.json"
app.change_settings(app.parse_settings({"mic": True, "from": 5}))
app.settings.update(mic=False, **{"from": 260})
app.load_settings()
assert app.settings["from"] == 5 and app.settings["mic"] is False  # off again after a restart
assert app.parse_settings({"style": "range", "from": 10})["from"] == 10
assert app.parse_settings({"delay": 2000})["delay"] == 2000
# Each system names what a speaker plays differently.
from types import SimpleNamespace

asked = []
cards = SimpleNamespace(get_microphone=lambda name, include_loopback: asked.append((name, include_loopback)))
for sound.WINDOWS in (True, False):
    sound.output_of(cards, SimpleNamespace(id="speaker"))
assert asked == [("speaker", True), ("speaker.monitor", True)], asked
# Windows has no wake-up junk, so nothing is dropped there.
sound.WINDOWS = True
assert not sound.junk(np.full((400, 2), 1.1496))
sound.WINDOWS = False
# PipeWire's wake-up junk is dropped; loud real sound and silence are not.
assert sound.junk(np.full((400, 2), 1.1496)) and sound.junk(np.full((400, 2), -1.135))
assert not sound.junk(np.zeros((400, 2))) and not sound.junk(np.full((400, 2), 0.99))
sound.WINDOWS = sys.platform == "win32"
# Calibrate: finds how late the microphone hears the beats this computer sends, and refuses noise.
beats = np.random.default_rng(1)
song = beats.normal(0, 0.02, sound.RATE * 13)
for start in np.cumsum(beats.uniform(0.2, 0.6, 60)):
    at = int(start * sound.RATE)
    if at < len(song) - 4800:
        song[at:at + 4800] += beats.normal(0, 0.4, 4800) * np.exp(-np.arange(4800) / 600)


def chunked(signal):
    step = sound.RATE // 20
    return sound.onsets([((k + 1) * step / sound.RATE, np.stack([signal[k * step:(k + 1) * step]] * 2, 1))
                         for k in range(len(signal) // step)])


ten = sound.RATE * 10
late = int(1.93 * sound.RATE)
heard = 0.3 * song[:ten] + beats.normal(0, 0.03, ten)  # the speaker plays older sound, quieter, in a noisy room
found, sure = sound.measure_delay(chunked(song[late:late + ten]), chunked(heard))
assert abs(found - 1.93) < 0.02 and sure > sound.SURE, (found, sure)
assert sound.measure_delay(chunked(song[:ten]), chunked(beats.normal(0, 0.05, ten)))[1] < sound.SURE
# Calibrate's clicks come at uneven gaps, so they line up at the true delay only.
track = sound.clicks()[:, 0]
sent = np.zeros(len(track) + sound.RATE * 3)
sent[:len(track)] = track
room = 0.2 * np.roll(sent, int(2.37 * sound.RATE)) + beats.normal(0, 0.01, len(sent))
found, sure = sound.measure_delay(chunked(sent), chunked(room))
assert abs(found - 2.37) < 0.02 and sure > sound.SURE, (found, sure)
# Chunks that arrive in batches (three at the time of the last) are still timed by their frames.
step = sound.RATE // 20
parts = [room[k * step:(k + 1) * step] for k in range(len(room) // step)]
batched = [(((k // 3) * 3 + 3) * step / sound.RATE, np.stack([part] * 2, 1)) for k, part in enumerate(parts)]
found, sure = sound.measure_delay(chunked(sent), sound.onsets(batched))
assert abs(found - 2.37) < 0.02 and sure > sound.SURE, (found, sure)
# The delay shows what was heard that long ago, and nothing when the gap is too old or not reached yet.
held = sound.Delay()
for i in range(40):  # 12 steps a second for about 3.3 s
    held.add(i / 12, (i, None))
assert held.value(39 / 12, 0) == (39, None)
assert held.value(39 / 12, 2000) == (15, None)  # 2 s earlier: step 15
assert held.value(1.0, 2000) == (None, None, None)  # before anything was heard
held.add(100, (99, None))
assert held.value(100, 2000) == (None, None, None)  # a 2 s old moment fell in a silent gap
for bad in [{"style": "strobe"}, {"from": 360}, {"to": "x"}, {"other": 1}, {"mic": "yes"}, {"smooth": 101}, {"smooth": -1}, {"delay": -1}, {"delay": 5001}]:
    try:
        app.parse_settings(bad)
    except (TypeError, ValueError):
        continue
    raise AssertionError(f"accepted {bad}")

# Spotify: cover colors, and a sign-in that only answers itself. Nothing here reaches Spotify.
import io
import urllib.parse

import spotify
from PIL import Image

picture = Image.new("RGB", (60, 60), (0, 0, 0))
picture.paste((200, 20, 20), (0, 0, 60, 20))
picture.paste((20, 40, 220), (0, 20, 60, 40))
buffer = io.BytesIO()
picture.save(buffer, "PNG")
found = spotify.cover_colors(buffer.getvalue())
assert sorted(c.index(max(c)) for c in found) == [0, 2], found  # one red, one blue, and nothing for the black around them


def colors_of(*fills):
    picture = Image.new("RGB", (60, 60), (0, 0, 0))
    for i, fill in enumerate(fills):
        picture.paste(fill, (0, i * 20, 60, i * 20 + 20))
    data = io.BytesIO()
    picture.save(data, "PNG")
    return spotify.cover_colors(data.getvalue())


assert colors_of() == [(255, 255, 255)]  # all black: pure white
assert colors_of((40, 40, 40), (90, 90, 90)) == [(255, 255, 255)]  # dark greys too
assert colors_of((250, 250, 250), (220, 220, 220)) == [(255, 255, 255)]  # white and light grey: pure white
mixed = colors_of((200, 20, 20), (255, 255, 255))
assert mixed[-1] == (255, 255, 255) and mixed[0].index(max(mixed[0])) == 0, mixed  # colors first, then white
account = spotify.Spotify(Path(tempfile.gettempdir()) / "led-controller-test-unused.json")
url = account.sign_in_url("a" * 32, "http://127.0.0.1:8765/spotify/callback")
assert "code_challenge_method=S256" in url and "client_secret" not in url and not account.connected
for bad in [lambda: account.finish_sign_in("code", "wrong"), lambda: account.sign_in_url("not an ID", "x")]:
    try:
        bad()
    except ValueError:
        continue
    raise AssertionError("accepted a bad sign-in")
# Device switching: asks for the scope, checks the ID, and refuses sign-ins that predate it.
assert "user-modify-playback-state" in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["scope"][0]
account.saved = {"client_id": "a" * 32, "refresh_token": "r", "scope": "user-read-playback-state"}
for device_id, error in [("bad id!", ValueError), ("", ValueError), ("abc123", OSError)]:
    try:
        account.transfer(device_id)
    except error:
        continue
    raise AssertionError(f"switched to {device_id!r}")
account.ask = lambda url, *_: {"devices": [
    {"id": "s1", "name": "Living Room", "type": "Speaker", "is_active": True},
    {"id": "c2", "name": "Laptop", "type": "Computer", "is_active": False},
    {"id": "x3", "name": "Locked", "type": "Speaker", "is_restricted": True},
    {"id": None, "name": "No ID"}]}
assert account.devices() == [{"id": "s1", "name": "Living Room", "type": "Speaker", "active": True},
                             {"id": "c2", "name": "Laptop", "type": "Computer", "active": False}]
# The graph keeps 10 s of sound and gives it as seconds before now.
app.heard_history.clear()
for at in (0.0, 5.0, 12.0, 13.0):
    app.remember(app.heard_history, at, [at])
assert [at for at, _ in app.heard_history] == [5.0, 12.0, 13.0]
# Smooth follows the tempo once per song, and a value chosen by hand stays until the next one.
app.music["track"] = {"title": "one"}
app.follow_tempo({"song": 1, "tempo": None})
assert app.auto["bpm"] is None
app.follow_tempo({"song": 1, "tempo": 70})
assert app.settings["smooth"] == 80
app.change_by_hand(app.parse_settings({"smooth": 10}), {"smooth"})
app.follow_tempo({"song": 1, "tempo": 70})
assert app.settings["smooth"] == 10
app.follow_tempo({"song": 2, "tempo": 70})  # the same title again, after a pause
assert app.settings["smooth"] == 10
app.music["track"] = {"title": "two"}
app.follow_tempo({"song": 3, "tempo": None})
app.change_by_hand(app.parse_settings({"smooth": 20}), {"smooth"})  # chosen before the tempo was known
app.follow_tempo({"song": 3, "tempo": 170})
assert app.settings["smooth"] == 20
app.music["track"] = None  # without Spotify, silence is what separates songs
app.follow_tempo({"song": 4, "tempo": 170})
assert app.settings["smooth"] == 30
app.change_by_hand(app.parse_settings({"style": "range"}), {"style"})  # other changes do not hold Smooth
app.follow_tempo({"song": 5, "tempo": 70})
assert app.settings["smooth"] == 80

# Letting a light go ends its sound sync, and it cannot start again until the light is taken back.
app.queue(*app.parse_command("strip", "sync", True))
app.set_connection("strip", False)
assert not app.synced and app.status["strip"]["released"] and not app.status["strip"]["sync"]
app.queue(*app.parse_command("strip", "sync", True))
assert not app.synced
app.set_connection("strip", True)
app.queue(*app.parse_command("strip", "sync", True))
assert app.synced == {"strip"}


class Light:
    connected, power, closed = True, True, False

    async def disconnect(self):
        self.closed = True


async def let_go():
    """run_light really disconnects a released light and drops what was waiting for it."""
    held = Light()

    class Scanner:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

    async def found(*_):
        return type("Device", (), {"address": "x"})

    async def connect_to(_):
        pass

    held.connect_to = connect_to
    app.BleakScanner, app.find_light = Scanner, found
    app.synced.clear()
    app.pending["strip"].clear()
    task = asyncio.create_task(app.run_light("strip", lambda address: held))
    await asyncio.sleep(0.1)
    assert app.status["strip"]["connected"]
    app.set_connection("strip", False)
    app.queue(*off)
    await asyncio.sleep(0.4)
    assert held.closed and not app.pending["strip"] and not app.status["strip"]["connected"]
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


asyncio.run(let_go())
print("ok")
