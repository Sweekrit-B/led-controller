# LED Controller

A Linux and Windows desktop app that controls three lights from one window:

| Device | Connection | What you can control |
|---|---|---|
| Daybetter LED strip (`P031_...`) | Bluetooth | Power, color, brightness, 24 built-in effects |
| MeRGBW sunset lamp (`Sunset lights`) | Bluetooth | Power, color, brightness |
| YUNZII AL71 keyboard | 2.4G USB dongle | Power, key color, 9 effects, brightness, speed, side lights |

![The keyboard screen, with a 3D preview of the current effect](docs/keyboard.png)

![The lamp screen, with a glass ball lit from inside](docs/lamp.png)

## Install

You need Python 3.11 or newer, Bluetooth and Google Chrome.

### Linux

The app is developed on Ubuntu with Python 3.14.

```bash
git clone https://github.com/Sweekrit-B/led-controller.git
cd led-controller
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
```

Closing the window quits the app, unless it runs in the background (below).

#### Run in the background

The lights can stay connected without the window, as a systemd user service. Other programs, such as a GNOME Shell
extension, can then use the local server at `127.0.0.1:8765`, and opening the app shows a window of the running
service instead of connecting again. From the `led-controller` folder:

```bash
mkdir -p ~/.config/systemd/user
sed "s|%h/Documents/projects/led-controller|$PWD|g" led-controller.service > ~/.config/systemd/user/led-controller.service
systemctl --user daemon-reload
systemctl --user enable --now led-controller.service
```

Stop it with `systemctl --user disable --now led-controller.service`. Its log is in
`journalctl --user -u led-controller`.

#### Keyboard access

Linux does not let normal users talk to the keyboard's dongle. To allow it, install the udev rule once:

```bash
sudo cp 70-led-controller.rules /etc/udev/rules.d/
sudo udevadm control --reload
sudo udevadm trigger --subsystem-match=hidraw
```

With this rule, any program you run can send commands to the keyboard and may be able to read some key presses.

### Windows

Microsoft Edge works if Chrome is not installed. In PowerShell:

```powershell
git clone https://github.com/Sweekrit-B/led-controller.git
cd led-controller
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python app.py
```

The keyboard needs no extra setup. Its support on Windows has not been tested with a real keyboard yet.

To add "LED Controller" to the Start menu, run this from the `led-controller` folder:

```powershell
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut("$([Environment]::GetFolderPath('Programs'))\LED Controller.lnk")
$shortcut.TargetPath = "$PWD\.venv\Scripts\pythonw.exe"
$shortcut.Arguments = "app.py"
$shortcut.WorkingDirectory = "$PWD"
$shortcut.Save()
```

To keep the lights connected without the window, make the same shortcut with `GetFolderPath('Startup')` in place of
`GetFolderPath('Programs')` and `"app.py --headless"` as its arguments. It starts at your next sign-in. To stop it, delete
that shortcut and run:

```powershell
Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe'" | Where-Object CommandLine -like "*app.py --headless*" |
    ForEach-Object { Stop-Process -Id $_.ProcessId }
```

## Using a light from another app

Each Bluetooth light accepts one connection at a time. Press **Disconnect** under the light's name to let its phone app
or another computer connect, and **Connect** to take it back. Disconnecting also ends sound sync.

## Lights that follow sound

Press **Sound sync** (**Sound** in a narrow window) on the strip or lamp screen. The light then changes with whatever
this computer is playing, such as Spotify, a game or a video. It listens to the default sound output,
not the microphone (unless you turn that on, below), and nothing is recorded. Choosing a color or effect,
using the power switch or pressing **Disconnect** ends it. It is also off again after the app or its service restarts.
The keyboard cannot follow sound: it saves every change to its memory, which would wear it out.

### How the light follows a song

The light follows the shape of the song, not only its loudness:

- **Brightness** compares the sound with the song's typical loud level, which rises within seconds and falls over
  half a minute. Bass and beats count as much as loudness, because loud modern masters barely change in loudness
  from verse to drop. Quiet breakdowns stay dim, and each beat adds a pulse.
- **Build-ups** are found when beats come faster, the sound rises in pitch (risers) and gets stronger over 8 seconds.
  The color then washes toward white.
- **The gap before a drop**, a silent or nearly silent moment after a build-up, nearly darkens the light.
- **The drop** is the bass coming back after a build-up, also in half-time drops with fewer beats. The light
  flashes white and to full brightness.
- **A new part of the song** (a sound unlike the seconds before) moves Album cover on to its next color at once.
- **A new song**, from Spotify or after 3 seconds of silence, is measured against itself, not the last one.

Brightness and color fade in and out instead of jumping, and the light never goes fully dark except in the gap
before a drop. Even a drop's flash rises at a limited rate, because fast flashing can trigger seizures.

### The Sound tab

From top to bottom:

- **Now playing:** the song Spotify is playing, with its cover, artists, album, device and progress. Clicking it
  opens the song in Spotify. It shows while sound sync is on and Spotify is connected (below).
- **Graph:** the last 10 seconds of the song's level (white), the light's brightness (dashed orange), the build-up
  meter (purple), lines at drops and new parts, shading in the gap before a drop, and a strip of the colors sent.
  With a **Delay**, a dotted line marks the moment the light shows now.
- **Colors**, shared by both lights:
  - **Spectrum:** bass is red, mids are green, treble is blue.
  - **Color range:** pick two colors. Low sounds take the first, high sounds the second, going around the color
    wheel from the first to the second.
  - **Album cover:** cycles through the colors of the current song's cover, shown below the buttons. White and
    light grey show as pure white; black and dark grey are left out, and a cover that is all black or grey gives
    pure white. Needs Spotify. Without a song it looks like Spectrum.
- **Use microphone** and **Calibrate delay** (below).
- **Disconnect Spotify**.

The sliders below Brightness set how the light moves:

- **Smooth:** higher values fade more slowly, cross-fade colors for longer and keep the brightness in a narrower
  range. Lower values follow the beat more sharply. It is set for you when a song starts (below).
- **Delay:** holds the colors back, up to 5 seconds, for a speaker that plays late (below).

### Smooth is set from the tempo

About 10 seconds into a song, the app measures its tempo and sets **Smooth** to match: about 80% at 70 beats per
minute or slower, 45% at 130, and 30% at 170 or faster. The tempo shows under the graph. Move the slider whenever you
like; your value stays until the next song. A new song is a new title in Spotify, or sound after 3 seconds of silence.

The tempo comes from the sound itself, so it can be off by half or double. Smooth stays as it was when there is no
clear beat, or when the music plays where this computer cannot hear it.

### A speaker that plays late

Bluetooth and network speakers play a little after this computer sends the sound. Pause the music and press
**Calibrate delay** on the **Sound** tab: it plays clicks through the speaker for about 15 seconds, the microphone
hears when they arrive, and it sets **Delay**. Nothing is recorded or kept. The microphone must be able to hear the
speaker, so this does not work with headphones. You can also move **Delay** by hand until the lights match what you hear.

#### A Sonos or other AirPlay speaker on Linux

Spotify Connect streams to a Sonos directly, so this computer never hears it. To follow the beat, play on this
computer and send its sound to the speaker over AirPlay. PipeWire can do that without root:

```bash
mkdir -p ~/.config/pipewire/pipewire.conf.d
printf 'context.modules = [ { name = libpipewire-module-raop-discover } ]\n' > ~/.config/pipewire/pipewire.conf.d/raop-discover.conf
systemctl --user restart pipewire pipewire-pulse wireplumber
```

Choose the speaker as the output in Settings → Sound, and play Spotify on this computer, not on the speaker. AirPlay
plays about 2 seconds late, so use **Calibrate delay** (above).

Windows cannot send its sound over AirPlay without extra software.

### Microphone

For music from a PS5, TV or speaker, press **Use microphone** on the **Sound** tab. The lights then follow what the
computer's default microphone hears, including voices and other noise. The microphone is open only while a light has
sound sync on. The audio is analyzed on this computer and never saved or sent anywhere. It is off again each time the
app starts.

If the lights barely react, turn the music up, and turn off noise cancelling for the microphone (in Windows or the
computer maker's utility; on Linux, for example EasyEffects): it is designed to remove exactly this kind of sound.

### Spotify

Connect Spotify for cover colors, and for music that plays on another device, such as a PS5. Spotify shares what is
playing but not the sound, so for another device the lights drift through the colors at a steady brightness instead of
following the beat. This happens whenever nothing is heard. To follow the beat, use the microphone (above).

Set it up once:

1. Sign in at [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard) and create an app. Spotify
   requires the app's owner to have Premium.
2. Add `http://127.0.0.1:8765/spotify/callback` as its redirect URI and choose the Web API.
3. If others will use your app, add their accounts to its user list (5 at most).
4. Copy the app's **Client ID** (not the secret) into the **Sound** tab, press **Connect** and agree in the window that
   opens. It does not share your usual browser's sign-ins, so you may need to log in to Spotify there.

The app can read what is playing and move it to another Spotify Connect device, such as a Sonos speaker (other apps,
such as the Isle GNOME extension, do this through `GET /spotify/player` and `POST /spotify` with
`{"action": "device", "id": ...}`). Sign-ins made before device switching need **Connect** again to allow it. The
sign-in is saved in `spotify.json`, in `%LOCALAPPDATA%\led-controller` (Linux: `~/.local/share/led-controller`), and
lasts 6 months. **Disconnect Spotify** deletes it. Spotify is only asked while
sound sync is on.

This is for personal use. Spotify's [developer policy](https://developer.spotify.com/policy) restricts analyzing its
content and synchronizing recordings with visuals. It does not mention lights, but check it before you share or publish
anything built on this.

## Before you use it with a keyboard

The keyboard protocol is unofficial. It was worked out by other people for AULA keyboards and tested here on one AL71.

- **Other keyboards use the same dongle ID** (`3554:fa09`). The app cannot tell them apart, so do not change the keyboard's settings in the app if you own a different model.
- Each change is saved to the keyboard's memory and replaces its color table. Custom colors set with other software are lost.
- The side lights only have 7 fixed colors.

## Troubleshooting

- **A Bluetooth light is not found:** close its phone app. Each light accepts one connection at a time.
- **The keyboard does not react:** press a key to wake it. The change is sent as soon as it answers.
- **The strip still does not work:** quit the app and run `.venv/bin/python test.py` (Windows: `.venv\Scripts\python test.py`), which should turn the strip blue for 3 seconds.

## Development

There is no build step.

| File | What it does |
|---|---|
| `app.py` | Bluetooth connections, the sound sync loop and the local web server |
| `sound.py` | Listening, the song analysis (`Mixer`), the light's color (`Painter`), Delay and Calibrate |
| `spotify.py` | Spotify sign-in, what is playing, cover colors and device switching |
| `keyboard.py` | The keyboard's dongle protocol |
| `index.html` | The whole interface |

[CLAUDE.md](CLAUDE.md) has notes on how each device behaves.

The server listens only on `127.0.0.1:8765` and answers only requests addressed to it there. Other apps, such as the
Isle GNOME extension, use it too:

| Request | What it does |
|---|---|
| `GET /status` | Each light's connection, power, sound sync and messages, and the sound settings and song |
| `POST /command` `{"device", "name", "value"}` | `power`, `brightness`, `color`, `effect` (strip), `sync`, `connection` (strip and lamp), or `lighting` (keyboard) |
| `POST /settings` | Change the sound settings: `style`, `from`, `to`, `smooth`, `delay`, `mic` |
| `GET /sound` | The last 10 seconds of sound sync, for the graph |
| `POST /calibrate` | Start Calibrate delay |
| `GET /spotify/player` | What Spotify plays and its devices |
| `POST /spotify` | `{"action": "connect", "client_id"}`, `{"action": "device", "id"}` or `{"action": "disconnect"}` |

POST requests need `Content-Type: application/json`.

Run the tests, which need no lights:

```bash
.venv/bin/python test_app.py
```

On Windows: `.venv\Scripts\python test_app.py`.

## Credits

- Strip: [daybetter-led-strip](https://github.com/grimsteel/daybetter-led-strip)
- Lamp protocol: [ha-mergbw](https://github.com/davidanthoff/ha-mergbw)
- Keyboard protocol: [aula-f87-control](https://github.com/RadianceADM/aula-f87-control), [aula-f87-rgb](https://github.com/leetrat/aula-f87-rgb) and [f75-linux-manager](https://github.com/harshvats17/f75-linux-manager)

This project is not affiliated with any of the manufacturers.

## License

[GPL-3.0](LICENSE)
