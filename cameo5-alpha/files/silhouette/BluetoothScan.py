import asyncio
import concurrent.futures
import os
from pathlib import Path

from ble_serial.scan import main as scanner
import wx

adapter = "hci0"
scan_duration = 2.0

app = wx.App(0)


def config_path():
    # The extensions folder lives under Program Files and is not writable
    # without admin rights, so keep the cache in the user's profile.
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CONFIG_HOME")
    if base:
        d = Path(base)/"inkscape-silhouette"
    else:
        d = Path.home()/".inkscape-silhouette"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return d/"last_plotter_used.cfg"


async def scan_devices():
    devices = await scanner.scan(adapter, scan_duration, None)
    return {
        dev.address: f"{dev.name} \t (rssi={adv.rssi})"
        for (dev, adv) in devices.values()
    }


def run_scan():
    # wx.App puts the main thread into a single-threaded apartment (STA),
    # which stops bleak's WinRT callbacks from ever completing. A fresh
    # worker thread has no apartment yet, so bleak initializes it as MTA.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(scan_devices())).result()


def load_last_used_id():
    f = config_path()
    if f is None or not f.exists():
        return None
    try:
        return f.read_text().strip() or None
    except OSError:
        return None


def save_last_used_id(device_id):
    f = config_path()
    if f is None:
        return None
    try:
        return f.write_text(device_id)
    except OSError:
        # Not being able to remember the choice is not fatal; the user
        # will just be asked to pick the plotter again next time.
        return None


def ask_for_scan(reason: str):
    dlg = wx.MessageDialog(
        None,
        reason+" Do you want to scan for a Bluetooth plotter now? It will take up to 2 seconds.",
        "Silhouette Bluetooth connection",
        wx.YES_NO | wx.ICON_QUESTION,
    )
    result = dlg.ShowModal() == wx.ID_YES
    dlg.Destroy()
    return result


def select_device(devices: dict):
    choices = list(devices.values())
    dialog = wx.SingleChoiceDialog(
        parent=None,
        message="Select your plotter",
        caption="Silhouette Bluetooth connection",
        choices=choices,
    )
    result = dialog.ShowModal()
    if result == wx.ID_CANCEL:
        dialog.Destroy()
        return None
    selected = dialog.GetStringSelection()
    dialog.Destroy()
    for dev_id, str_value in devices.items():
        if str_value == selected:
            return dev_id
    return None


def interactive_scan():
    device_id = load_last_used_id()
    reason = None
    if device_id:
        devices = run_scan()
        if device_id not in devices:
            reason = "Last used device was not found."
            device_id = None
        else:
            return device_id
    else:
        reason = "There is no saved plotter."
    if not device_id and ask_for_scan(reason):
        devices = run_scan()
        selected = select_device(devices)
        if selected:
            save_last_used_id(selected)
        return selected
