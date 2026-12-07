"""Turns sound into a color, for lights that follow it: what this computer plays, or what its microphone hears."""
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
FLOOR = 0.15  # never fully dark
# Most the brightness can change per step. A full flash takes most of a second, so the lights stay
# well under 3 flashes a second even for fast music: faster flashing can trigger seizures.
RISE, FALL = 0.35, 0.12
DRIFT = 0.8  # brightness while the music plays somewhere else
HOLD = 5  # seconds per cover color
STYLES = ("spectrum", "range", "cover")


class Mixer:
    """What is in the sound: how loud it is, and how much of it is bass, mids and treble."""

    def __init__(self, room=False):
        self.noise = ROOM_NOISE if room else None  # a microphone is never exactly silent
        self.loudest = SILENCE
        self.peaks = np.full(3, 1e-9)

    def step(self, samples):
        """samples: frames x channels, from -1 to 1. Returns (brightness, bands) from 0 to 1, or (None, None) for silence."""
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
        return FLOOR + (1 - FLOOR) * (loudness / self.loudest) ** 2, shares / max(shares.max(), 1e-9)


def wheel(degrees):
    return np.array(colorsys.hsv_to_rgb(degrees / 360 % 1, 1, 1))


class Painter:
    """Chooses the lights' color, one step at a time."""

    def __init__(self):
        self.color = np.array([1.0, 0.2, 0.0])
        self.level = FLOOR

    def step(self, heard, settings, cover, drifting, seconds):
        """heard: from Mixer.step. cover: colors of the album cover. drifting: music plays where it cannot be heard."""
        target, bands = heard
        if drifting:
            target = DRIFT
        elif target is None:
            target = FLOOR
        want = self.color
        style = settings["style"]
        if style == "cover" and cover:
            turn, part = divmod(seconds / HOLD, 1)
            now, after = (np.array(cover[(int(turn) + i) % len(cover)]) / 255 for i in (0, 1))
            want = now + (after - now) * max(0, part - 0.6) / 0.4  # hold, then blend into the next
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
        self.color = self.color + (want - self.color) * 0.35
        self.level += min(RISE, max(-FALL, target - self.level))
        return tuple(int(c) for c in np.clip(self.color / max(self.color.max(), 1e-9) * self.level * 255, 0, 255).round())


def listen(wanted, microphone, stopping, on_sound, on_error):
    """Run in its own thread. While `wanted` is set, call on_sound for each step of the sound.

    The sound is the computer's output, or the microphone while `microphone` is set. It is analyzed and dropped."""
    while not stopping.is_set():
        if not wanted.wait(0.5):
            continue
        try:
            import soundcard  # here, so that a computer without sound support can still run the rest

            warnings.filterwarnings("ignore", category=soundcard.SoundcardRuntimeWarning)
            room = microphone.is_set()
            default = soundcard.default_microphone if room else soundcard.default_speaker
            chosen = default()
            # A "loopback" microphone records what the speaker plays, not the room.
            source = chosen if room else soundcard.get_microphone(chosen.id, include_loopback=True)
            mixer = Mixer(room)
            with source.recorder(samplerate=RATE, channels=1 if room else 2) as recorder:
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
