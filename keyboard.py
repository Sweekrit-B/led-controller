"""Lighting of a YUNZII AL71 keyboard through its 2.4G USB dongle.

Protocol: https://github.com/RadianceADM/aula-f87-control/blob/main/docs/PROTOCOL.md
"""
import os
import select
import sys
import threading
import time
from pathlib import Path

DONGLE = (0x3554, 0xFA09)  # USB vendor and product
LINUX_ID = "%08X:%08X" % DONGLE
MISSING = "Plug in the keyboard's USB dongle."
CONTROL = bytes.fromhex("0602ff0902a1018513")  # start of the control interface's report descriptor
CONTROL_USAGE = (0xFF02, 2)  # the same interface, as Windows describes it
SLOTS = bytes.fromhex("ff0000 00ff00 0000ff ffff00 ff00ff 00ffff ffffff")  # factory colors of every effect
RAINBOW = 7  # color slot
SIDE_LIMITS = (10, RAINBOW, 4, 4)  # style 0 is off. The AL71 ignores the color: styles 4 to 10 are steady colors.
EFFECTS = (0, 1, 2, 4, 5, 7, 10, 11, 12, 13)  # 0 is off. 6, 8, 9 and 14 leave the AL71 dark.
lock = threading.Lock()


if sys.platform == "win32":
    import hid  # the hidapi package

    def find():
        """Path of the dongle's control interface. Raises OSError if it cannot be used."""
        for device in hid.enumerate(*DONGLE):
            if (device["usage_page"], device["usage"]) == CONTROL_USAGE:
                return device["path"]
        raise FileNotFoundError(MISSING)

    class Port:
        def __init__(self, path):
            self.device = hid.device()
            self.device.open_path(path)

        def close(self):
            self.device.close()

        def send(self, packet):
            if self.device.write(packet) < 0:  # hidapi returns -1 instead of raising
                raise OSError("Could not write to the keyboard's dongle.")

        def receive(self, seconds):
            """The next packet, or b"" if none arrives in time."""
            # 0 ms would wait forever. Windows can pad packets, so cut them to the protocol's 20 bytes.
            return bytes(self.device.read(64, max(1, int(seconds * 1000))))[:20]
else:
    def find():
        """Path of the dongle's control interface. Raises OSError if it cannot be used."""
        for device in Path("/sys/class/hidraw").iterdir():
            if LINUX_ID in (device / "device/uevent").read_text() and (device / "device/report_descriptor").read_bytes().startswith(CONTROL):
                path = f"/dev/{device.name}"
                if not os.access(path, os.R_OK | os.W_OK):
                    raise PermissionError("Linux is blocking the keyboard. Install the udev rule from README.md.")
                return path
        raise FileNotFoundError(MISSING)

    class Port:
        def __init__(self, path):
            self.file = os.open(path, os.O_RDWR)

        def close(self):
            os.close(self.file)

        def send(self, packet):
            os.write(self.file, packet)

        def receive(self, seconds):
            """The next packet, or b"" if none arrives in time."""
            return os.read(self.file, 64) if select.select([self.file], [], [], seconds)[0] else b""


def frame(command, kind, index=0, data=b"", length=None):
    body = bytes((0x13, command, kind, index, len(data) if length is None else length)) + data.ljust(14, b"\0")
    return body + bytes((sum(body) & 0xFF,))


def frames(command, kind, block):
    return [frame(command, kind, i // 14, block[i:i + 14]) for i in range(0, len(block), 14)]


def valid(config):
    """Writing back damaged settings can stop a keyboard from typing, so check them first."""
    return (len(config) == 128 and config[56:58] == b"\xff\xff" and config[126:] == b"\x5a\xa5"
            and all(config[i] <= 4 and config[i + 1] >> 4 <= 4 and config[i + 1] & 15 <= RAINBOW for i in range(58, 94, 2)))


def change(config, effect, color, brightness, speed, side):
    config = bytearray(config)
    config[9], config[10], config[12] = 0, effect, 1
    config[18:22] = side
    if effect:
        config[56 + 2 * effect] = brightness
        config[57 + 2 * effect] = speed << 4 | (0 if color else RAINBOW)
    return bytes(config)


def palette(color):
    """The color table. It cannot be read back, so every effect gets the same first color."""
    return (bytes(21) + (bytes(color or SLOTS[:3]) + SLOTS[3:]) * 13).ljust(506, b"\0") + b"\x5a\xa5" + bytes(4)


class Dongle(Port):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def wait_for(self, matches, seconds):
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            reply = self.receive(left)
            if reply and matches(reply):
                return reply

    def read(self):
        parts = {}
        for _ in range(3):
            self.send(frame(0x44, 1))
            while len(parts) < 10:
                reply = self.wait_for(lambda r: len(r) == 20 and r[:3] == b"\x13\x44\x0a" and sum(r[:19]) & 0xFF == r[19], 0.6)
                if not reply:
                    break
                parts[reply[3]] = reply[5:5 + reply[4]]
            if len(parts) == 10:
                return b"".join(parts[i] for i in sorted(parts))
        raise TimeoutError("Press any key to wake the keyboard. Your change is waiting.")

    def write(self, config, colors):
        for packet in frames(0x04, 0x0A, config) + frames(0x09, 0x25, colors):
            for _ in range(3):
                self.send(packet)
                if self.wait_for(packet.__eq__, 0.5):
                    break
            else:
                raise TimeoutError("The keyboard stopped answering. Trying again.")
        self.send(frame(0x0A, 1, data=b"\x07", length=4))  # save. The keyboard does not confirm it.
        time.sleep(0.5)


def apply(effect, color, brightness, speed, side):
    """side: style, color slot, brightness and speed of the side lights"""
    with lock, Dongle(find()) as dongle:
        before = dongle.read()
        if not valid(before):
            raise OSError("The keyboard's settings look damaged, so nothing was changed.")
        colors = palette(color)
        dongle.write(change(before, effect, color, brightness, speed, side), colors)
        if not valid(dongle.read()):
            dongle.write(before, colors)
            raise OSError("The keyboard did not store the change. Its previous settings were put back.")
