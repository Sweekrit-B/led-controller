import asyncio
from bleak import BleakScanner
from daybetter_led_strip import DaybetterLedStrip
from daybetter_led_strip.const import SERVICE_DISCOVERY

async def find_strip(scanner):
    async for device, adv in scanner.advertisement_data():
        if SERVICE_DISCOVERY in adv.service_uuids:
            return device

async def main():
    # Keep scanning while connecting: the connection times out otherwise.
    async with BleakScanner() as scanner:
        try:
            device = await asyncio.wait_for(find_strip(scanner), 30)
        except TimeoutError:
            return print("No strip found")
        strip = DaybetterLedStrip(device.address)
        try:
            await strip.update_device(device, None)
            if not strip.connected:
                return print("Found the strip but could not connect")
            await strip.set_power(True)
            await strip.set_color((0, 0, 255))
            await asyncio.sleep(3)
        finally:
            await strip.disconnect()

asyncio.run(main())
