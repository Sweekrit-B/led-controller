# LED Controller

Desktop app for two Bluetooth lights and a keyboard: a Daybetter LED strip (advertises as `P031_...`), a MeRGBW sunset lamp (advertises as `Sunset lights`) and a YUNZII AL71 keyboard (through its 2.4G USB dongle, `3554:fa09`).

## Commands

- Run: `.venv/bin/python app.py`, or "LED Controller" in the app menu. Closing the window quits the app.
- Test: `.venv/bin/python test_app.py`. It needs no lights.

## Files

- `app.py`: Bluetooth connection, local web server on port 8765, and the Chrome app window.
- `keyboard.py`: the keyboard's lighting protocol.
- `70-led-controller.rules`: udev rule that lets the app use the dongle. README.md has the install command.
- `keyboard-backup.txt`: the keyboard's original settings, as 10 raw reply packets. It does not include the color table. Not in git.
- `index.html`: the whole interface. Plain HTML, CSS and JavaScript with no build step.
- `test.py`: the owner's minimal script for checking the strip. If it fails too, the problem is not in the app.
- `~/.local/share/applications/led-controller.desktop`: the menu entry, not in git. It contains absolute paths, so update it if the folder moves.

## Bluetooth

- Keep the scanner running while connecting. Connections time out otherwise.
- The strip accepts one connection at a time. Quit the app and the phone app before running `test.py`.
- Only one scan can run at a time, so the two lights take turns through `scan_lock`.
- The lamp also accepts one connection at a time. Its protocol is in the `Lamp` class. The app does not use its built-in scenes.
- Both lights ignore colors while off, so `send_pending` turns them on first.
- The whole strip shows one color at a time. The protocol has no effect speed and no control of single LEDs.
- `daybetter_led_strip` logs Bluetooth write errors instead of raising them. Its `power`, `color`, `brightness` and `effect` attributes change only after the strip confirms a command.

## Keyboard

- The protocol was worked out for AULA keyboards that use the same dongle. It is not official, and nobody has documented it for the AL71.
- Every write is saved to the keyboard's memory. `run_keyboard` waits for clicks and drags to stop first. Keep that delay.
- Damaged settings can stop a keyboard from typing. Keep the `valid` checks around every write.
- The color table cannot be read back, so each write replaces it and all effects share one color.
- The side lights have 7 fixed colors. They ignored the color byte, the color table and live color commands (`0x88`, positions 0 to 255).
- The dongle's control interface can also carry key presses. Never log what it sends.

## Interface

- Style: black background, translucent rounded panels, Inter. The light's own color, `--light`, supplies the glow.
- It must fit the 1180x780 window without scrolling, and also a narrow 430x880 one.
- The keyboard preview is drawn on a canvas. `GLOW` in `index.html` has one animation per effect.
- Never flash the on-screen preview quickly, not even for strobe. It can trigger seizures.
- The server rejects requests from other websites. Keep the `Host` and `Content-Type` checks in `do_POST`.
- `app.py --headless` runs the connections and server without a window (`led-controller.service`). A second launch finds the port taken and only opens a window, so the service and the app never both connect.
