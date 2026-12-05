# LED Controller

A Linux desktop app that controls three lights from one window:

| Device | Connection | What you can control |
|---|---|---|
| Daybetter LED strip (`P031_...`) | Bluetooth | Power, color, brightness, 24 built-in effects |
| MeRGBW sunset lamp (`Sunset lights`) | Bluetooth | Power, color, brightness |
| YUNZII AL71 keyboard | 2.4G USB dongle | Power, key color, 9 effects, brightness, speed, side lights |

![The keyboard screen, with a 3D preview of the current effect](docs/keyboard.png)

![The lamp screen, with a glass ball lit from inside](docs/lamp.png)

## Install

You need Linux, Python 3, Bluetooth and Google Chrome. The app is developed on Ubuntu with Python 3.14.

```bash
git clone https://github.com/Sweekrit-B/led-controller.git
cd led-controller
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
```

Closing the window quits the app, unless it runs in the background (below).

### Run in the background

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

### Keyboard access

Linux does not let normal users talk to the keyboard's dongle. To allow it, install the udev rule once:

```bash
sudo cp 70-led-controller.rules /etc/udev/rules.d/
sudo udevadm control --reload
sudo udevadm trigger --subsystem-match=hidraw
```

With this rule, any program you run can send commands to the keyboard and may be able to read some key presses.

## Before you use it with a keyboard

The keyboard protocol is unofficial. It was worked out by other people for AULA keyboards and tested here on one AL71.

- **Other keyboards use the same dongle ID** (`3554:fa09`). The app cannot tell them apart, so do not change the keyboard's settings in the app if you own a different model.
- Each change is saved to the keyboard's memory and replaces its color table. Custom colors set with other software are lost.
- The side lights only have 7 fixed colors.

## Troubleshooting

- **A Bluetooth light is not found:** close its phone app. Each light accepts one connection at a time.
- **The keyboard does not react:** press a key to wake it. The change is sent as soon as it answers.
- **The strip still does not work:** quit the app and run `.venv/bin/python test.py`, which should turn the strip blue for 3 seconds.

## Development

`app.py` runs the Bluetooth connections and a local web server, `keyboard.py` talks to the keyboard, and `index.html` is the whole interface. There is no build step. [CLAUDE.md](CLAUDE.md) has notes on how each device behaves.

Run the tests, which need no lights:

```bash
.venv/bin/python test_app.py
```

## Credits

- Strip: [daybetter-led-strip](https://github.com/grimsteel/daybetter-led-strip)
- Lamp protocol: [ha-mergbw](https://github.com/davidanthoff/ha-mergbw)
- Keyboard protocol: [aula-f87-control](https://github.com/RadianceADM/aula-f87-control), [aula-f87-rgb](https://github.com/leetrat/aula-f87-rgb) and [f75-linux-manager](https://github.com/harshvats17/f75-linux-manager)

This project is not affiliated with any of the manufacturers.

## License

[GPL-3.0](LICENSE)
