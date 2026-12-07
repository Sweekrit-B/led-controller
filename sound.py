"""Turns sound into a color, for lights that follow it: what this computer plays, or what its microphone hears."""
import collections
import colorsys
import threading
import time
import warnings

import numpy as np

RATE = 48000
STEP = 1 / 12  # seconds. The lights cannot take many more colors than this.
BANDS = ((30, 250), (250, 2000), (2000, 12000))  # Hz: bass, mids, treble
SILENCE = 0.00005  # loudness. Silence is exactly 0, and playback at low volume can be around 0.0002.
ROOM_NOISE = 0.008  # the most that is ever taken for a quiet room's own noise in the microphone
# Fading, at smoothness 0, 50 and 100. Settings in between are blended.
# floor: the dimmest the light gets, never fully dark. The strip's library dims low values so much that less than
#        about 0.35 looks nearly off there.
# ease, tint: how far each step goes toward the new brightness and the new color.
# rise, fall: the most the brightness can change in one step. Even at smoothness 0 a flash and back takes most of a
#        second: faster flashing can trigger seizures.
# blend: the share of each cover color's turn that is spent fading into the next.
FADING = {"floor": (0.2, 0.35, 0.55), "ease": (0.7, 0.4, 0.2), "tint": (0.3, 0.15, 0.05),
          "rise": (0.3, 0.16, 0.06), "fall": (0.12, 0.07, 0.03), "blend": (0.2, 0.4, 0.8)}
DRIFT = 0.8  # brightness while the music plays somewhere else
HOLD = 5  # seconds per cover color
STYLES = ("spectrum", "range", "cover")
MAX_DELAY = 5000  # ms. AirPlay to a Sonos takes about 2 s; the lights can wait this long for a speaker.


class Mixer:
    """What is in the sound: how loud it is, and how much of it is bass, mids and treble."""

    def __init__(self, room=False):
        self.noise = ROOM_NOISE if room else None  # a microphone is never exactly silent
        self.loudest = SILENCE
        self.peaks = np.full(3, 1e-9)

    def step(self, samples):
        """samples: frames x channels, from -1 to 1. Returns (loudness, bands) from 0 to 1, or (None, None) for silence."""
        mono = samples.mean(axis=1)
        loudness = float(np.sqrt(np.mean(mono ** 2)))
        if loudness <= SILENCE:
            return None, None
        if self.noise is not None:
            # Follow the quietest recent level down at once and up slowly, but never above ROOM_NOISE.
            self.noise = min(loudness, self.noise * 1.002, ROOM_NOISE)
            if loudness <= self.noise * 1.5:
                return None, None
        spectrum = np.abs(np.fft.rfft(mono * np.hanning(len(mono))))
        frequencies = np.fft.rfftfreq(len(mono), 1 / RATE)
        bands = np.array([np.sqrt(np.sum(spectrum[(frequencies >= low) & (frequencies < high)] ** 2)) for low, high in BANDS])
        # Compare with recent peaks, so the volume setting and the style of music do not matter much.
        self.peaks = np.maximum(bands, self.peaks * 0.99)
        self.loudest = max(loudness, self.loudest * 0.99)
        shares = bands / np.maximum(self.peaks, self.peaks.max() * 0.1)
        # Take out most of what the bands have in common, or every sound looks the same.
        shares = shares - 0.8 * shares.min()
        return (loudness / self.loudest) ** 2, shares / max(shares.max(), 1e-9)


class Delay:
    """Holds what was heard, to show it when a speaker that buffers (AirPlay, a Sonos) plays it."""

    def __init__(self):
        self.heard = collections.deque()  # (time, value), oldest first

    def add(self, at, value):
        self.heard.append((at, value))
        while self.heard and self.heard[0][0] < at - MAX_DELAY / 1000 - 1:
            self.heard.popleft()

    def value(self, now, delay_ms):
        """What was heard delay_ms before now, or (None, None) if nothing was heard then."""
        then = now - delay_ms / 1000
        for at, value in reversed(self.heard):
            if at <= then:
                return value if then - at < 0.5 else (None, None)
        return None, None


def fading(smooth):
    """The values in FADING for a smoothness from 0 to 100."""
    return {name: float(np.interp(smooth, (0, 50, 100), values)) for name, values in FADING.items()}


def wheel(degrees):
    return np.array(colorsys.hsv_to_rgb(degrees / 360 % 1, 1, 1))


class Painter:
    """Chooses the lights' color, one step at a time."""

    def __init__(self):
        self.color = np.array([1.0, 0.2, 0.0])
        self.level = None  # starts at the floor

    def step(self, heard, settings, cover, drifting, seconds):
        """heard: from Mixer.step. cover: colors of the album cover. drifting: music plays where it cannot be heard."""
        loudness, bands = heard
        fade = fading(settings["smooth"])
        floor = fade["floor"]
        if self.level is None:
            self.level = floor
        target = DRIFT if drifting else floor + (1 - floor) * (loudness or 0)
        want = self.color
        style = settings["style"]
        if style == "cover" and cover:
            turn, part = divmod(seconds / HOLD, 1)
            now, after = (np.array(cover[(int(turn) + i) % len(cover)]) / 255 for i in (0, 1))
            want = now + (after - now) * max(0, part - 1 + fade["blend"]) / fade["blend"]  # hold, then blend into the next
        elif style == "range":
            start, width = settings["from"], (settings["to"] - settings["from"]) % 360
            if bands is not None:
                want = wheel(start + width * (bands[1] / 2 + bands[2]) / bands.sum())  # low sounds at the start
            elif drifting:
                want = wheel(start + width * (0.5 - 0.5 * np.cos(seconds / 4)))
        elif bands is not None:
            want = bands  # bass, mids and treble are red, green and blue
        elif drifting:
            want = wheel(seconds * 12)
        blend = self.color + (want - self.color) * fade["tint"]
        self.color = blend / max(blend.max(), 1e-9)  # kept at full strength, so that colors change evenly
        self.level += min(fade["rise"], max(-fade["fall"], (target - self.level) * fade["ease"]))
        return tuple(int(c) for c in np.clip(self.color * self.level * 255, 0, 255).round())


def listen(wanted, microphone, stopping, on_sound, on_error):
    """Run in its own thread. While `wanted` is set, call on_sound for each step of the sound.

    The sound is the computer's output, or the microphone while `microphone` is set. It is analyzed and dropped."""
    while not stopping.is_set():
        if not wanted.wait(0.5):
            continue
        try:
            import soundcard  # here, so that a computer without sound support can still run the rest

            # Only SoundCard's Windows backend has this warning class; asking for it on Linux raised every time.
            if hasattr(soundcard, "SoundcardRuntimeWarning"):
                warnings.filterwarnings("ignore", category=soundcard.SoundcardRuntimeWarning)
            room = microphone.is_set()
            default = soundcard.default_microphone if room else soundcard.default_speaker
            chosen = default()
            # PulseAudio and PipeWire name what a speaker plays "<speaker>.monitor". SoundCard matches only that exact id.
            source = chosen if room else soundcard.get_microphone(chosen.id + ".monitor", include_loopback=True)
            mixer = Mixer(room)
            # Stereo even for the microphone: SoundCard's mono capture returns garbage from PipeWire (a constant near -1.1).
            with source.recorder(samplerate=RATE, channels=2) as recorder:
                # The first frames after opening can be junk near full scale, which would set `loudest` for seconds.
                recorder.record(numframes=RATE // 10)
                check = time.monotonic() + 2
                while wanted.is_set() and not stopping.is_set() and microphone.is_set() == room:
                    on_sound(mixer.step(recorder.record(numframes=int(RATE * STEP))))
                    if time.monotonic() > check:
                        if default().id != chosen.id:
                            break  # headphones were plugged in or out: listen to the new device
                        check = time.monotonic() + 2
        except Exception as error:
            source_name = "the microphone" if microphone.is_set() else "this computer's sound"
            on_error(f"Cannot hear {source_name}: {error}")
            stopping.wait(3)


def start(on_sound, on_error):
    """Returns (wanted, microphone, stop): events to start listening and to use the microphone, and a call to end."""
    wanted, microphone, stopping = threading.Event(), threading.Event(), threading.Event()
    thread = threading.Thread(target=listen, args=(wanted, microphone, stopping, on_sound, on_error), daemon=True)
    thread.start()

    def stop():
        stopping.set()
        thread.join(2)

    return wanted, microphone, stop
