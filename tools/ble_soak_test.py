#!/usr/bin/env python3
"""
Soak-test the BLE link to a Silhouette plotter.

The point of this script is to answer one question:

    Does the link drop when the plotter is sitting idle,
    or only when it is actually cutting?

Those have completely different causes. An idle link that drops is a
radio/host problem -- interference, adapter power management, Windows
stack. A link that only drops under motor load is the plotter's own
firmware failing to service BLE while it drives the steppers, which
cannot be fixed from the host at all.

Run it with Inkscape closed and no ble_serial running.

    python ble_soak_test.py           # idle test, 15 minutes
    python ble_soak_test.py 30        # idle test, 30 minutes

Leave it running and do nothing else. Then compare the result to how
long your cut jobs survive.
"""

import asyncio
import os
import sys
import time
from datetime import datetime

from bleak import BleakClient

ADDRESS = os.environ.get("CAMEO_BLE_ADDRESS")
if not ADDRESS:
    sys.exit("Set CAMEO_BLE_ADDRESS to your plotter's Bluetooth address first.")
READ_UUID = "8dcf199a-30e7-4bd4-beb6-beb57dca866c"
WRITE_UUID = "6d92661d-f429-4d67-929b-28e7a9780912"

CMD_ESC = b"\x1b"
CMD_ENQ = b"\x05"

POLL_SECONDS = 1.0

disconnected_at = None
replies = 0


def stamp():
    return datetime.now().strftime("%H:%M:%S")


def on_disconnect(_client):
    global disconnected_at
    disconnected_at = time.monotonic()
    print(f"\n[{stamp()}] *** DISCONNECTED ***")


def on_notify(_sender, data):
    global replies
    replies += 1


async def soak(minutes):
    global replies
    started = time.monotonic()
    deadline = started + minutes * 60

    print(f"[{stamp()}] connecting to {ADDRESS} ...")
    client = BleakClient(ADDRESS, timeout=20.0,
                         disconnected_callback=on_disconnect)
    await client.connect()
    print(f"[{stamp()}] connected. Polling status every {POLL_SECONDS}s "
          f"for {minutes} minutes.")
    print(f"[{stamp()}] Leave the plotter idle. Ctrl-C to stop early.\n")

    await client.start_notify(READ_UUID, on_notify)

    last_report = started
    polls = 0
    misses = 0

    try:
        while time.monotonic() < deadline:
            if disconnected_at is not None:
                elapsed = disconnected_at - started
                print(f"[{stamp()}] link survived {elapsed/60:.1f} minutes "
                      f"({elapsed:.0f}s) while IDLE")
                print(f"[{stamp()}] {polls} polls sent, {replies} replies, "
                      f"{misses} unanswered")
                return elapsed

            before = replies
            try:
                await client.write_gatt_char(WRITE_UUID, CMD_ESC + CMD_ENQ,
                                             response=True)
                polls += 1
            except Exception as e:
                print(f"\n[{stamp()}] write failed: {type(e).__name__}: {e}")
                await asyncio.sleep(0.5)
                continue

            await asyncio.sleep(0.4)
            if replies == before:
                misses += 1

            now = time.monotonic()
            if now - last_report >= 60:
                mins = (now - started) / 60
                print(f"[{stamp()}] {mins:.0f} min: still connected "
                      f"({polls} polls, {replies} replies, {misses} missed)")
                last_report = now

            await asyncio.sleep(POLL_SECONDS)

        elapsed = time.monotonic() - started
        print(f"\n[{stamp()}] SURVIVED the full {minutes} minutes idle.")
        print(f"[{stamp()}] {polls} polls, {replies} replies, {misses} missed")
        return None
    finally:
        try:
            if client.is_connected:
                await client.stop_notify(READ_UUID)
                await client.disconnect()
        except Exception:
            pass


def main():
    minutes = 15
    if len(sys.argv) > 1:
        try:
            minutes = float(sys.argv[1])
        except ValueError:
            print(f"usage: {sys.argv[0]} [minutes]")
            return 1

    try:
        dropped = asyncio.run(soak(minutes))
    except KeyboardInterrupt:
        print("\nstopped by user")
        return 0
    except Exception as e:
        print(f"\nfailed: {type(e).__name__}: {e}")
        return 1

    print("\n" + "=" * 62)
    if dropped is None:
        print("The link is stable when idle.")
        print("If cuts still drop, the plotter's BLE stack is losing")
        print("connection events while the motors run. That is firmware")
        print("behaviour and cannot be fixed from the host -- use USB for")
        print("long jobs.")
    else:
        print("The link dropped while completely idle.")
        print("This is a radio or host problem, not a cutting problem.")
        print("Worth trying, in order:")
        print("  - disable adapter power management in Device Manager")
        print("  - move the BT dongle away from USB3 ports/cables")
        print("  - try a different/external BT adapter")
        print("  - move the plotter closer to the adapter")
    return 0


if __name__ == "__main__":
    sys.exit(main())
