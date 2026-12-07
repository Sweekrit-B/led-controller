"""What the user's Spotify account is playing, on any device, and the colors of its cover.

Spotify gives out track details only, never the audio. Sign-in uses PKCE, so there is no client secret:
https://developer.spotify.com/documentation/web-api/tutorials/code-pkce-flow
"""
import base64
import colorsys
import hashlib
import io
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from PIL import Image

AUTHORIZE = "https://accounts.spotify.com/authorize"
TOKEN = "https://accounts.spotify.com/api/token"
PLAYER = "https://api.spotify.com/v1/me/player?additional_types=track,episode"
DEVICES = "https://api.spotify.com/v1/me/player/devices"
TRANSFER = "https://api.spotify.com/v1/me/player"
SWITCH = "user-modify-playback-state"  # needed to move playback to another device
SCOPE = f"user-read-playback-state {SWITCH}"


class Wait(Exception):
    """Spotify asked for fewer requests. args[0] is in seconds."""


class Spotify:
    def __init__(self, path):
        self.path = path  # holds the client ID and the refresh token
        self.lock = threading.Lock()
        self.access, self.expires = None, 0
        self.login = None  # (state, verifier, redirect) while a sign-in is under way
        self.cover = (None, [])  # (url, colors) of the last cover, so each is fetched once
        try:
            self.saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.saved = {}

    @property
    def connected(self):
        return "refresh_token" in self.saved

    @property
    def can_switch(self):
        """Sign-ins from before device switching do not allow it."""
        return SWITCH in self.saved.get("scope", "").split()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # The token gives access to the account's playback, so only its owner may read the file.
        with open(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
            json.dump(self.saved, file)

    def sign_in_url(self, client_id, redirect):
        if not (client_id.isascii() and client_id.isalnum() and len(client_id) == 32):
            raise ValueError("client ID")
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(64)
        self.login = (state, verifier, redirect)
        self.saved = {"client_id": client_id}
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        return AUTHORIZE + "?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": client_id, "redirect_uri": redirect, "scope": SCOPE,
            "state": state, "code_challenge_method": "S256", "code_challenge": challenge})

    def finish_sign_in(self, code, state):
        """Raises unless this answers the sign-in that this app started."""
        if not self.login or not secrets.compare_digest(state.encode(), self.login[0].encode()):
            raise ValueError("state")
        _, verifier, redirect = self.login
        self.login = None  # each sign-in can be used once
        with self.lock:
            self.take_tokens({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect, "code_verifier": verifier})

    def disconnect(self):
        with self.lock:
            self.saved, self.access, self.login = {}, None, None
            self.path.unlink(missing_ok=True)

    def take_tokens(self, form):
        form["client_id"] = self.saved["client_id"]
        with urllib.request.urlopen(TOKEN, urllib.parse.urlencode(form).encode(), timeout=5) as reply:
            tokens = json.load(reply)
        self.access, self.expires = tokens["access_token"], time.monotonic() + tokens["expires_in"] - 60
        before = dict(self.saved)
        if tokens.get("refresh_token"):  # Spotify sometimes replaces it
            self.saved["refresh_token"] = tokens["refresh_token"]
        if tokens.get("scope") is not None:
            self.saved["scope"] = tokens["scope"]
        if self.saved != before:
            self.save()

    def ask(self, url, method="GET", body=None):
        """Spotify's JSON answer to a Web API call, or None for an empty one."""
        with self.lock:
            if not self.connected:
                raise OSError("Spotify is not connected.")
            if not self.access or time.monotonic() > self.expires:
                try:
                    self.take_tokens({"grant_type": "refresh_token", "refresh_token": self.saved["refresh_token"]})
                except urllib.error.HTTPError as error:
                    if error.code != 400:
                        raise
                    del self.saved["refresh_token"]  # sign-ins end after 6 months
                    raise OSError("Spotify signed you out. Connect it again.") from None
            headers = {"Authorization": f"Bearer {self.access}"}
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        request = urllib.request.Request(url, data, headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as reply:
                text = reply.read()
                return json.loads(text) if reply.status == 200 and text else None  # 204: nothing to say
        except urllib.error.HTTPError as error:
            if error.code == 429:
                raise Wait(int(error.headers.get("Retry-After", 30))) from None
            if error.code == 401:
                self.access = None
            if error.code == 403:
                raise OSError("Spotify refused. The developer app's owner needs Premium, and your account must be on its user list.") from None
            if error.code == 404:
                raise OSError("Spotify cannot reach that device now.") from None
            raise

    def playing(self):
        """{"title", "name", "artists", "album", "image", "progress", "duration", "url", "device", "colors"} of what is
        playing now, or None. progress and duration are in ms; image is the cover's address at Spotify (about 300 px)."""
        if not self.connected:
            return None
        state = self.ask(PLAYER)
        if not state or not state.get("is_playing") or not state.get("item"):
            return None
        item = state["item"]
        images = (item.get("album") or item).get("images") or []  # podcasts have no album
        artists = ", ".join(artist["name"] for artist in item.get("artists", []))
        album = item.get("album") or {}
        return {"title": f"{item['name']} by {artists}" if artists else item["name"],
                "name": item["name"], "artists": artists or (item.get("show") or {}).get("name", ""),
                "album": album.get("name", ""),
                "image": next((image["url"] for image in images if (image.get("width") or 0) <= 320), images[0]["url"]) if images else "",
                "progress": state.get("progress_ms") or 0, "duration": item.get("duration_ms") or 0,
                "url": item.get("external_urls", {}).get("spotify", ""),
                "device": (state.get("device") or {}).get("name", ""),
                "colors": self.colors_of(images[-1]["url"]) if images else []}  # the last one is the smallest

    def devices(self):
        """The account's Spotify Connect devices: {"id", "name", "type", "active"}. Speakers that are asleep can be missing."""
        found = (self.ask(DEVICES) or {}).get("devices", [])
        return [{"id": d["id"], "name": d.get("name", ""), "type": d.get("type", ""), "active": bool(d.get("is_active"))}
                for d in found if d.get("id") and not d.get("is_restricted")]

    def transfer(self, device_id):
        """Move playback to a device from devices(). It keeps playing or paused as it was."""
        if not (isinstance(device_id, str) and 0 < len(device_id) <= 128 and device_id.replace("_", "").replace("-", "").isalnum()):
            raise ValueError("device")
        if not self.can_switch:
            raise OSError("Connect Spotify again in LED Controller to allow switching devices.")
        self.ask(TRANSFER, "PUT", {"device_ids": [device_id]})

    def colors_of(self, url):
        if url != self.cover[0]:
            if not url.startswith("https://"):
                return []
            with urllib.request.urlopen(url, timeout=5) as reply:
                self.cover = (url, cover_colors(reply.read(2_000_000)))
        return self.cover[1]


def cover_colors(data, most=5):
    """Up to `most` strong colors of a picture, as (red, green, blue), in hue order, then pure white if white or light
    grey is among them. Black, dark and grey parts are left out, as the lights cannot show them; a cover with nothing
    else, such as an all-black one, gives pure white."""
    picture = Image.open(io.BytesIO(data)).convert("RGB").resize((48, 48))
    bins = [[0, 0, 0] for _ in range(12)]  # per twelfth of the color wheel: weight, hue, saturation
    white = 0.0  # weight of white and light grey
    for count, pixel in picture.getcolors(48 * 48):
        hue, saturation, value = colorsys.rgb_to_hsv(*(c / 255 for c in pixel))
        if saturation > 0.25 and value > 0.2:
            weight = count * saturation * value
            found = bins[int(hue * 12 + 0.5) % 12]
            shifted = hue - 1 if hue > 23 / 24 else hue  # reds sit on both ends of the wheel
            found[0] += weight
            found[1] += shifted * weight
            found[2] += saturation * weight
        elif value >= 0.7:
            white += count * value
    candidates = [(found[0], found) for found in bins] + [(white, None)]  # None stands for white
    strongest = sorted((c for c in candidates if c[0] > 4), key=lambda c: c[0], reverse=True)[:most]
    strongest = [c for c in strongest if c[0] >= strongest[0][0] * 0.08] if strongest else []
    hues = sorted((hue / weight % 1, max(0.75, saturation / weight)) for _, found in strongest if found
                  for weight, hue, saturation in [found])
    colors = [tuple(round(c * 255) for c in colorsys.hsv_to_rgb(hue, saturation, 1)) for hue, saturation in hues]
    if not strongest or any(found is None for _, found in strongest):
        colors.append((255, 255, 255))
    return colors
