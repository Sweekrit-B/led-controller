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
CALIBRATE_SECONDS = 8  # of clicks
WAKE = 2.0  # seconds for the microphone to wake (about 1.3 s of junk, then a few loud transients) before the clicks
CALIBRATE_TOTAL = WAKE + CALIBRATE_SECONDS + MAX_DELAY / 1000
HOP = 0.01  # seconds. The delay is measured to about this.
SURE = 6  # how far the best match must stand above the others, in standard deviations


def junk(samples):
    """True for what PipeWire sends while a source wakes up (about 1.3 s for this laptop's microphone): a constant
    near 1.15. Real samples stay within -1 to 1."""
    return float(np.abs(samples).max()) > 1.0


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


def onsets(chunks):
    """(time read, samples) chunks of one recording, in order, to (times, onset strength) every HOP: how sharply the
    sound got louder, as a click or a beat does, in its high frequencies (fans and hum stay low).

    Chunks can arrive in batches, so each sample is timed by counting frames from the recording's start, taken from
    the chunk that arrived soonest after its frames: delivery can only be late, never early."""
    hop = int(RATE * HOP)
    counts = np.cumsum([len(samples) for _, samples in chunks])
    start = min(read - count / RATE for (read, _), count in zip(chunks, counts))
    mono = np.concatenate([samples.mean(axis=1) for _, samples in chunks])
    high = np.diff(mono, prepend=mono[:1])
    energy = np.log(np.array([np.mean(high[i:i + hop] ** 2) for i in range(0, len(high) - hop + 1, hop)]) + 1e-10)
    times = start + (np.arange(len(energy)) + 1) * hop / RATE
    return times, np.maximum(np.diff(energy, prepend=energy[:1]), 0)


def measure_delay(sent, heard, since=None):
    """How much later the beats in `heard` (the microphone) come than in `sent` (this computer's output), in seconds,
    and how clearly (standard deviations above the other delays). Both are (times, onsets) from onsets(); sound
    before `since` is left out."""
    first = max(sent[0][0], heard[0][0], since if since is not None else -np.inf)
    grid = np.arange(first, min(sent[0][-1], heard[0][-1]), HOP)
    a, b = (np.interp(grid, times, strength) for times, strength in (sent, heard))
    a, b = ((x - x.mean()) / (x.std() + 1e-12) for x in (a, b))
    lags = range(min(int(MAX_DELAY / 1000 / HOP), len(grid) // 2) + 1)
    scores = np.array([np.mean(a[:len(grid) - lag] * b[lag:]) for lag in lags])
    best = int(scores.argmax())
    return best * HOP, float((scores[best] - scores.mean()) / (scores.std() + 1e-12))


def clicks(seconds=CALIBRATE_SECONDS, seed=7):
    """Calibrate's click track, stereo: short bursts of noise at uneven gaps. A steady beat would match itself at every
    multiple of its period, so the delay could not be told apart; uneven gaps line up at one delay only."""
    rng = np.random.default_rng(seed)
    track = np.zeros(int(RATE * seconds))
    length = int(RATE * 0.03)
    burst = rng.normal(0, 1, length) * np.exp(-np.arange(length) / (length / 3))
    burst *= 0.9 / np.abs(burst).max()
    at = 0.2
    while at < seconds - 0.1:
        track[int(at * RATE):int(at * RATE) + length] += burst
        at += rng.uniform(0.3, 0.8)
    return np.stack([track, track], axis=1)


def calibrate(seconds=CALIBRATE_SECONDS):
    """Play clicks through the speaker, listen to this computer's output and the microphone at once, and return the
    speaker's delay in ms. Takes CALIBRATE_TOTAL seconds.

    Raises OSError with a message for the person when it cannot tell. The sound is analyzed here and dropped."""
    import soundcard

    speaker = soundcard.default_speaker()
    sources = {"sent": soundcard.get_microphone(speaker.id + ".monitor", include_loopback=True),
               "heard": soundcard.default_microphone()}
    chunks, errors, started = {name: [] for name in sources}, [], []
    end = time.monotonic() + WAKE + seconds + MAX_DELAY / 1000  # the last click may reach the room that late

    def record(name):
        try:
            with sources[name].recorder(samplerate=RATE, channels=2) as recorder:
                while time.monotonic() < end:
                    samples = recorder.record(numframes=RATE // 20)
                    # Junk is kept as silence so that counting frames still times the rest (see onsets()).
                    chunks[name].append((time.monotonic(), np.zeros_like(samples) if junk(samples) else samples))
        except Exception as error:
            errors.append(error)

    def play():
        try:
            time.sleep(WAKE)  # the microphone sends junk while it wakes
            started.append(time.monotonic())
            speaker.play(clicks(seconds), samplerate=RATE)
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=record, args=(name,), daemon=True) for name in sources]
    threads.append(threading.Thread(target=play, daemon=True))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0, end - time.monotonic()) + 5)
    if errors or not all(chunks.values()) or not started:
        raise OSError(f"Could not play or listen: {errors[0] if errors else 'no sound arrived'}")
    if max(float(np.sqrt(np.mean(samples ** 2))) for _, samples in chunks["sent"]) < 0.001:
        raise OSError("The clicks did not play. Check that the speaker is this computer's sound output.")
    delay, sure = measure_delay(onsets(chunks["sent"]), onsets(chunks["heard"]), since=started[0] - 0.1)
    if sure < SURE:
        raise OSError("Could not hear the clicks from the speaker. Turn it up, pause the music and try again.")
    return int(round(delay * 100)) * 10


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
                check = time.monotonic() + 2
                while wanted.is_set() and not stopping.is_set() and microphone.is_set() == room:
                    samples = recorder.record(numframes=int(RATE * STEP))
                    if not junk(samples):  # junk would set the loudness reference for seconds
                        on_sound(mixer.step(samples))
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
