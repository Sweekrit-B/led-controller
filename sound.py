"""Turns sound into a color, for lights that follow it: what this computer plays, or what its microphone hears."""
import collections
import colorsys
import itertools
import sys
import threading
import time
import warnings

import numpy as np

WINDOWS = sys.platform == "win32"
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


def output_of(soundcard, speaker):
    """The source that records what `speaker` plays, not the room."""
    # Windows records the speaker's own id in loopback. PulseAudio and PipeWire name it "<speaker>.monitor", and
    # SoundCard matches only that exact id.
    return soundcard.get_microphone(speaker.id if WINDOWS else speaker.id + ".monitor", include_loopback=True)


def junk(samples):
    """True for what PipeWire sends while a source wakes up (about 1.3 s for this laptop's microphone): a constant
    near 1.15. Real samples stay within -1 to 1.

    Never on Windows, which has no such junk, and where loud sound can go slightly past 1 and must be kept."""
    return not WINDOWS and float(np.abs(samples).max()) > 1.0


def ease(old, new, seconds):
    """One step of a moving average that follows `new` over about `seconds`."""
    return new if old is None else old + (new - old) * min(1.0, STEP / seconds)


def steps(seconds):
    return int(round(seconds / STEP))


# Log-spaced bands for spectral flux, the build-up meter and section changes: closer to how pitch is heard than FFT bins.
EDGES = np.geomspace(30, 12000, 17)
TYPICAL = (8, 30)  # seconds for the song's typical loud level to rise to a louder part, and to fall in a quiet one
FRESH = 3  # seconds of silence after which the next sound counts as a new song
COOLDOWN = 8  # seconds between drops, and between section changes


# Tempo, for the Smooth that a song starts with. It is timed more finely than STEP, which is too coarse for it.
SLICES = 4  # per step
TEMPOS = (60, 180)  # beats per minute that are looked for
TEMPO_AFTER, TEMPO_GIVE_UP = 10, 30  # seconds into a song: the first look, and the last
SMOOTH_FOR_TEMPO = ((70, 100, 130, 170), (80, 65, 45, 30))  # beats per minute, and Smooth: slow songs fade more
SONGS = itertools.count()  # so that every song heard gets its own number
# Onsets are compared in bands, as single frequencies flicker all the time. As FFT bins of the window, up to 12 kHz.
# The window is twice a slice, so that a hit between two slices is not lost.
WINDOW = 2 * int(RATE * STEP) // SLICES
ONSET_BANDS = np.unique(np.round(np.geomspace(2, 500, 25)).astype(int))


def smoothness_for(bpm):
    return int(round(float(np.interp(bpm, *SMOOTH_FOR_TEMPO))))


def tempo_of(onsets):
    """Beats per minute in onset strengths (SLICES per STEP), or None without a clear beat."""
    rate = SLICES / STEP
    onsets = np.asarray(onsets)
    if onsets.std() < 0.2:  # next to nothing starts, as in a held note
        return None
    # Keep what stands out from the second around it.
    strength = np.maximum(onsets - np.convolve(onsets, np.ones(int(rate)) / int(rate), mode="same"), 0)
    strength -= strength.mean()
    # A beat rarely falls exactly on a slice, so spread each onset over its neighbors.
    strength = np.convolve(strength, (0.25, 0.5, 0.25), mode="same")
    power = float(strength @ strength) / len(strength)
    first, last = int(rate * 60 / TEMPOS[1]), int(np.ceil(rate * 60 / TEMPOS[0]))
    alike = np.array([float(strength[lag:] @ strength[:len(strength) - lag]) / (len(strength) - lag) / power
                      for lag in range(4 * last + 2)])  # how much the sound repeats after each lag
    lags = np.arange(first, last + 1)
    repeats = np.maximum(alike, 0)

    def around(times):  # the best repeat near that many beats
        return np.maximum.reduce([repeats[times * lags - 1], repeats[times * lags], repeats[times * lags + 1]])

    # A beat also repeats after 2 and 4 beats, and often has something halfway. Between a tempo and its double or
    # half, lean toward 120.
    score = (repeats[lags] + 0.5 * around(2) + 0.5 * around(4) + 0.3 * repeats[np.round(lags / 2).astype(int)])         * np.exp(-0.5 * (np.log2(60 * rate / lags / 120) / 0.9) ** 2)
    lag = int(lags[score.argmax()])
    if alike[lag] < 0.25:  # noise repeats less than this
        return None
    before, here, after = alike[lag - 1:lag + 2]
    bend = before - 2 * here + after
    shift = float(np.clip(0.5 * (before - after) / bend, -0.5, 0.5)) if bend < 0 else 0.0
    return round(float(60 * rate / (lag + shift)))


class Mixer:
    """What is in the sound: how intense it is for this song, how much of it is bass, mids and treble, and where the
    song is (beats, build-ups, the gap before a drop, the drop, quiet breakdowns and new sections)."""

    def __init__(self, room=False):
        self.noise = ROOM_NOISE if room else None  # a microphone is never exactly silent
        self.peaks = np.full(3, 1e-9)
        self.drops = self.sections = 0  # counts, so that a step that is skipped or shown twice still shows each once
        self.restart()

    def restart(self):
        """Forget the song: its typical level and where it is. Called when the track changes or after a pause."""
        self.fast, self.typical = {}, {}
        self.history = collections.deque(maxlen=steps(8))  # (beats in the last 2 s, centroid, drive, bass, build)
        self.fluxes = collections.deque(maxlen=steps(1))
        self.colors = collections.deque(maxlen=steps(6))  # log band energies, for section changes
        self.novelty = collections.deque(maxlen=steps(30))
        self.beats = collections.deque()  # step numbers of recent beats
        self.count = self.quiet = self.heard = 0  # steps, quiet steps in a row, and steps with sound
        self.last_beat = self.last_drop = self.last_section = -10 ** 6
        self.previous = None
        self.pulse = self.build = 0.0
        self.calm = 0
        self.song = next(SONGS)
        self.tempo, self.age = None, 0  # beats per minute once known, and steps since the song began
        self.onsets = collections.deque(maxlen=steps(TEMPO_AFTER) * SLICES)
        self.slice = None  # the band levels of the last window
        self.tail = np.zeros(WINDOW // 2)  # the end of the last step

    def follow_tempo(self, mono, silent):
        """Look for the song's tempo until it is found once."""
        self.age += 1
        joined = np.concatenate([self.tail, mono])
        self.tail = mono[-WINDOW // 2:]
        if self.tempo is not None or self.age > steps(TEMPO_GIVE_UP):
            return
        for k in range(SLICES):
            part = joined[k * len(mono) // SLICES:][:WINDOW]
            power = np.abs(np.fft.rfft(part * np.hanning(len(part)), WINDOW)) ** 2
            bands = np.add.reduceat(power[:ONSET_BANDS[-1]], ONSET_BANDS[:-1])
            levels = np.log10(bands + power.sum() * 1e-3 + 1e-9)  # bands 30 dB down are noise
            rise = 0.0 if silent or self.slice is None else float(np.maximum(levels - self.slice, 0).sum())
            self.onsets.append(rise)
            self.slice = levels
        if len(self.onsets) == self.onsets.maxlen and self.age % steps(1) == 0:
            self.tempo = tempo_of(self.onsets)

    def moment(self, gap=False):
        return {"pulse": round(self.pulse, 3), "build": round(self.build, 3), "gap": gap,
                "calm": self.calm >= steps(2), "drops": self.drops, "sections": self.sections,
                "song": self.song, "tempo": self.tempo}

    def step(self, samples):
        """samples: frames x channels, from -1 to 1. Returns (intensity, bands, moment): intensity and bands from 0
        to 1, or None for silence, and moment from moment()."""
        self.count += 1
        mono = samples.mean(axis=1)
        loudness = float(np.sqrt(np.mean(mono ** 2)))
        silent = loudness <= SILENCE
        if self.noise is not None and not silent:
            # Follow the quietest recent level down at once and up slowly, but never above ROOM_NOISE.
            self.noise = min(loudness, self.noise * 1.002, ROOM_NOISE)
            silent = loudness <= self.noise * 1.5
        self.follow_tempo(mono, silent)
        recent_build = max((row[4] for row in list(self.history)[-steps(3):]), default=0)
        if silent:
            self.quiet += 1
            if self.quiet == steps(FRESH):
                self.restart()
                self.quiet = steps(FRESH)
            # Silence in a build-up is the gap before the drop: keep the build-up, and dim.
            return None, None, self.moment(gap=recent_build > 0.4 and self.quiet < steps(2))
        self.quiet = 0
        self.heard += 1

        spectrum = np.abs(np.fft.rfft(mono * np.hanning(len(mono))))
        frequencies = np.fft.rfftfreq(len(mono), 1 / RATE)
        bands = np.array([np.sqrt(np.sum(spectrum[(frequencies >= low) & (frequencies < high)] ** 2)) for low, high in BANDS])
        power = spectrum ** 2
        logs = np.log10(np.array([power[(frequencies >= low) & (frequencies < high)].sum()
                                  for low, high in zip(EDGES, EDGES[1:])]) + power.sum() * 1e-4 + 1e-20)  # bands 40 dB down are noise
        centroid = float(np.log2(np.sum(frequencies * power) / max(power.sum(), 1e-20) + 1))
        # Spectral flux: how much the spectrum got louder since the last step, band by band. Beats are its peaks.
        flux = 0.0 if self.previous is None else float(np.maximum(logs - self.previous, 0).sum())
        self.previous = logs

        # Each measure against this song's typical loud level, which rises within seconds and falls over a minute:
        # a build-up then rises toward the drop, and a long quiet breakdown stays dim.
        ratios = {}
        for name, value in (("loudness", loudness), ("bass", float(bands[0])), ("flux", flux)):
            self.fast[name] = ease(self.fast.get(name), value, 0.5)
            old = self.typical.get(name, 0.0)
            if self.heard < steps(3):
                # Start from the loudest of the first seconds, not from one moment that may be quiet. A song usually
                # starts quieter than its loud parts.
                self.typical[name] = max(old, self.fast[name] * 1.2)
            else:
                self.typical[name] = ease(old, self.fast[name], TYPICAL[0] if self.fast[name] > old else TYPICAL[1])
            # Capped, as a nearly steady sound (a pad) has almost no flux to compare with.
            ratios[name] = min(2.0, self.fast[name] / max(self.typical[name], 1e-12))
        # Loud modern masters barely change in loudness from verse to drop; their bass and beats do.
        drive = 0.4 * ratios["loudness"] + 0.4 * ratios["bass"] + 0.2 * ratios["flux"]
        intensity = float(np.clip((drive - 0.3) / 0.9, 0, 1) ** 1.5)  # the typical level is 0.7: louder parts stand out

        # Beats: flux well above the last second's median.
        typical_flux = self.typical["flux"]
        if (len(self.fluxes) >= 4 and flux > max(0.5, 1.5 * np.median(self.fluxes) + 0.3 * typical_flux)
                and self.count - self.last_beat >= 3):
            self.last_beat = self.count
            self.beats.append(self.count)
            self.pulse = 1.0
        else:
            self.pulse *= 0.6
        self.fluxes.append(flux)
        while self.beats and self.beats[0] < self.count - steps(2):
            self.beats.popleft()

        # The build-up meter: beats coming faster (snare rolls), brightness rising (risers), more energy, less bass.
        score = 0.0
        if len(self.history) == self.history.maxlen:
            # Rising in both halves of the last 8 s: a build-up grows steadily, a new part only steps up once.
            then, middle = self.history[0], self.history[len(self.history) // 2]
            now = (len(self.beats), centroid, drive)

            def rise(k, scale, relative):
                halves = [(b[k] / max(a[k], 1e-9) - 1 if relative else b[k] - a[k]) for a, b in ((then, middle), (middle, now))]
                return float(np.clip(min(halves) / scale, 0, 1))

            faster = rise(0, 0.25, True) if then[0] >= 2 else 0.0
            brighter = rise(1, 0.25, False)
            stronger = rise(2, 0.2, True)
            thinner = np.clip((0.7 - ratios["bass"]) / 0.5, 0, 1)
            # A build-up rises in pitch as it gets busier or stronger. A part that only starts louder (a verse) or
            # only loses bass (a breakdown) is not one.
            score = min(1.0, max(faster, stronger) * (0.3 + 0.7 * brighter) * (1 + 0.5 * thinner))
        # Quick to rise and slow to fall: the end of a snare roll is too fast to count as more beats, yet still builds.
        self.build = ease(self.build, score, 1.5 if score > self.build else 6)

        # The drop: after a build-up, the bass comes back. This keys on bass, not beats, because a half-time drop
        # has fewer beats than its build-up.
        bass_then = min((row[3] for row in list(self.history)[-steps(1):]), default=None)
        if (recent_build > 0.4 and bass_then is not None and bands[0] > 0.8 * self.typical["bass"] and bands[0] > 2.5 * bass_then
                and self.count - self.last_drop >= steps(COOLDOWN)):
            self.drops += 1
            self.sections += 1
            self.last_drop = self.last_section = self.count
            self.build = 0.0
            self.history.clear()
        else:
            self.history.append((len(self.beats), centroid, drive, float(bands[0]), self.build))

        # Section changes: the last 2 s sound unlike the 4 s before, by much more than usual for this song.
        self.colors.append(logs)
        if len(self.colors) == self.colors.maxlen:
            recent, before = (np.mean(list(self.colors)[i], axis=0) for i in (slice(-steps(2), None), slice(None, -steps(2))))
            recent, before = (x - x.mean() for x in (recent, before))
            change = 1 - float(recent @ before / max(np.linalg.norm(recent) * np.linalg.norm(before), 1e-12))
            # Median and spread of the usual change, which earlier section changes do not inflate as a standard deviation would.
            usual = np.median(self.novelty) if self.novelty else 0.0
            spread = np.median(np.abs(np.array(self.novelty) - usual)) if self.novelty else 0.0
            if (len(self.novelty) >= steps(10) and change > max(0.2, usual + 8 * spread) and self.count - self.last_section >= steps(COOLDOWN)):
                self.sections += 1
                self.last_section = self.count
            self.novelty.append(change)

        # A breakdown: quiet for this song, and not building.
        self.calm = self.calm + 1 if intensity < 0.3 and self.build < 0.3 else 0

        # Compare with recent peaks, so the volume setting and the style of music do not matter much.
        self.peaks = np.maximum(bands, self.peaks * 0.99)
        shares = bands / np.maximum(self.peaks, self.peaks.max() * 0.1)
        # Take out most of what the bands have in common, or every sound looks the same.
        shares = shares - 0.8 * shares.min()
        # The gap before a drop is often a quiet echo, not silence.
        gap = recent_build > 0.4 and loudness < 0.25 * self.typical["loudness"]
        return intensity, shares / max(shares.max(), 1e-9), self.moment(gap)


class Delay:
    """Holds what was heard, to show it when a speaker that buffers (AirPlay, a Sonos) plays it."""

    def __init__(self):
        self.heard = collections.deque()  # (time, value), oldest first

    def add(self, at, value):
        self.heard.append((at, value))
        while self.heard and self.heard[0][0] < at - MAX_DELAY / 1000 - 1:
            self.heard.popleft()

    def value(self, now, delay_ms):
        """What was heard delay_ms before now, or (None, None, None) if nothing was heard then."""
        then = now - delay_ms / 1000
        for at, value in reversed(self.heard):
            if at <= then:
                return value if then - at < 0.5 else (None, None, None)
        return None, None, None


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
        self.seen = None  # the Mixer's (drops, sections) counts last shown
        self.flash = 0  # steps left of a drop's flash
        self.turn, self.since = 0, None  # the cover color shown, and since when

    def step(self, heard, settings, cover, drifting, seconds):
        """heard: from Mixer.step. cover: colors of the album cover. drifting: music plays where it cannot be heard."""
        intensity, bands, moment = heard
        moment = moment or {}
        fade = fading(settings["smooth"])
        floor = fade["floor"]
        if self.level is None:
            self.level = floor
        counts = (moment.get("drops", 0), moment.get("sections", 0))
        dropped = self.seen is not None and counts[0] > self.seen[0]
        new_section = self.seen is not None and counts[1] != self.seen[1]
        if moment:
            self.seen = counts
        if dropped:
            self.flash = steps(1)
        if self.since is None:
            self.since = seconds
        if new_section:  # a new part of the song gets the next cover color at once
            self.turn, self.since = self.turn + 1, seconds
        if drifting:
            target = DRIFT
        elif self.flash:
            target = 1.0
        elif moment.get("gap"):
            target = 0.05  # nearly dark in the gap before a drop, so the drop stands out
        else:
            # Beats add on top of the song's intensity.
            target = floor + (1 - floor) * min(1.0, (intensity or 0) * (0.65 + 0.35 * moment.get("pulse", 0)))
        want = self.color
        style = settings["style"]
        if style == "cover" and cover:
            turn, part = divmod((seconds - self.since) / HOLD, 1)
            turn += self.turn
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
        # A build-up washes the color toward white, and the drop starts white.
        whiten = 1.0 if self.flash == steps(1) else 0.6 * moment.get("build", 0)
        want = want + (1 - want) * whiten
        tint = 1.0 if self.flash == steps(1) else fade["tint"] * (0.3 if moment.get("calm") else 1)  # breakdowns drift slowly
        blend = self.color + (want - self.color) * tint
        self.color = blend / max(blend.max(), 1e-9)  # kept at full strength, so that colors change evenly
        self.flash = max(0, self.flash - 1)
        # Even a drop's flash is limited by rise: fast flashing can trigger seizures.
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
    sources = {"sent": output_of(soundcard, speaker),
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


def listen(wanted, microphone, fresh, stopping, on_sound, on_error):
    """Run in its own thread. While `wanted` is set, call on_sound for each step of the sound. Setting `fresh` starts a
    new song: the next track should not be measured against the last one.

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
            source = chosen if room else output_of(soundcard, chosen)
            mixer = Mixer(room)
            # Stereo even for the microphone: SoundCard's mono capture returns garbage from PipeWire (a constant near -1.1).
            with source.recorder(samplerate=RATE, channels=2) as recorder:
                check = time.monotonic() + 2
                while wanted.is_set() and not stopping.is_set() and microphone.is_set() == room:
                    samples = recorder.record(numframes=int(RATE * STEP))
                    if fresh.is_set():
                        fresh.clear()
                        mixer.restart()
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
    """Returns (wanted, microphone, fresh, stop): events to start listening, to use the microphone and to start a new
    song, and a call to end."""
    wanted, microphone, fresh, stopping = threading.Event(), threading.Event(), threading.Event(), threading.Event()
    thread = threading.Thread(target=listen, args=(wanted, microphone, fresh, stopping, on_sound, on_error), daemon=True)
    thread.start()

    def stop():
        stopping.set()
        thread.join(2)

    return wanted, microphone, fresh, stop
