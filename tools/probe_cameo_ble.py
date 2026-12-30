#!/usr/bin/env python3
"""
Identify which GATT characteristic a Silhouette plotter sends its replies on.

Run with Inkscape closed and no ble_serial running -- the plotter accepts
only one BLE connection at a time.

    python probe_cameo_ble.py

It subscribes to every indicate/notify-capable characteristic in the
Silhouette service, then sends two queries the plotter must answer:

    ESC ENQ  -> status      (expect b'0\\x03' ready / b'1\\x03' moving
                             / b'2\\x03' unloaded)
    FG ETX   -> firmware version string

Whichever characteristic prints an inbound line is the one that belongs in
SILHOUETTE_BLE_UART_READ_UUID in DeviceConstants.py.
"""

import asyncio
import os
import sys

from bleak import BleakClient

ADDRESS = os.environ.get("CAMEO_BLE_ADDRESS")
if not ADDRESS:
    sys.exit("Set CAMEO_BLE_ADDRESS to your plotter's Bluetooth address first.")

SERVICE = "e2088282-4fde-42f9-bb22-6ec3c7ed8f91"

# Both indicate-capable characteristics in the Silhouette service. The
# extension currently only listens to the second one.
READ_CANDIDATES = [
    "61490654-b5b4-458c-a867-9e15bc1471e0",
    "8dcf199a-30e7-4bd4-beb6-beb57dca866c",
]

WRITE_UUID = "6d92661d-f429-4d67-929b-28e7a9780912"

CMD_ESC = b"\x1b"
CMD_ENQ = b"\x05"
CMD_ETX = b"\x03"

received = {}


def make_handler(uuid):
    def handler(_sender, data):
        received.setdefault(uuid, []).append(bytes(data))
        print(f"  <-- {uuid[:8]}  {bytes(data)!r}")
    return handler


async def main():
    print(f"connecting to {ADDRESS} ...")
    async with BleakClient(ADDRESS, timeout=20.0) as client:
        print("connected\n")

        subscribed = []
        for uuid in READ_CANDIDATES:
            try:
                await client.start_notify(uuid, make_handler(uuid))
                subscribed.append(uuid)
                print(f"subscribed to {uuid}")
            except Exception as e:
                print(f"could NOT subscribe to {uuid}: {e}")

        if not subscribed:
            print("\nNo subscribable characteristic. Nothing further to test.")
            return

        for label, payload in (
            ("status (ESC ENQ)", CMD_ESC + CMD_ENQ),
            ("firmware version (FG)", b"FG" + CMD_ETX),
        ):
            print(f"\nsending {label}: {payload!r}")
            await client.write_gatt_char(WRITE_UUID, payload, response=True)
            # Indications can take a moment while the plotter is idle-polling.
            await asyncio.sleep(5.0)

        for uuid in subscribed:
            try:
                await client.stop_notify(uuid)
            except Exception:
                pass

    print("\n" + "=" * 60)
    if received:
        for uuid, packets in received.items():
            print(f"REPLIES ON {uuid}")
            for p in packets:
                print(f"    {p!r}")
        print("\nUse that UUID as SILHOUETTE_BLE_UART_READ_UUID.")
    else:
        print("No replies on any characteristic.")
        print("The write may be going to the wrong characteristic, or the")
        print("plotter needs an init command (ESC EOT) before it will talk.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as e:
        print(f"\nfailed: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(1)
