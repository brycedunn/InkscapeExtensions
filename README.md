# Inkscape extensions

Extensions for pen plotting and cutting, developed against Inkscape 1.4.x.

| Folder | Contents |
| --- | --- |
| `extensions/` | Crosshatch Fill and Offset Series (Extensions > Generate from Path) |
| `cameo5-alpha/` | Silhouette Cameo 5 Alpha changes to inkscape-silhouette |
| `tools/` | Bluetooth diagnostic scripts |

## Install

Windows (PowerShell):

    powershell -ExecutionPolicy Bypass -File .\install.ps1
    powershell -ExecutionPolicy Bypass -File .\install.ps1 -Silhouette

Linux:

    ./install.sh
    ./install.sh --silhouette

Restart Inkscape afterwards.

If a machine already has these files in Inkscape's system folder
(for example `C:\Program Files\Inkscape\share\inkscape\extensions`),
remove those copies first so there are not two versions.

## Offset Series: copies not showing

With the default "Live path effect" engine, Inkscape 1.2.2 leaves the copies
drawn on top of the original until they change. Press Ctrl+A, then the right
arrow and left arrow keys, and the offsets appear.

## Dependencies

* Crosshatch Fill: none beyond Inkscape.
* Offset Series: the "Flatten now" engine needs pyclipper. On Windows:
  `& "C:\Program Files\Inkscape\bin\python.exe" -m pip install pyclipper`
* Silhouette: see the [upstream instructions](https://github.com/fablabnbg/inkscape-silhouette)
  for USB drivers and Python packages. Bluetooth also needs `ble_serial`.

## Cameo 5 Alpha changes

Based on [fablabnbg/inkscape-silhouette](https://github.com/fablabnbg/inkscape-silhouette),
commit `740fbf528654f1b64852d07e6ac717c0e80383d5` (bt-update_ble download). Four files in `silhouette/` are modified
(2026); `cameo5-alpha.patch` shows every change.

* Adds device definitions for the Cameo 5 Alpha and Alpha Plus
* Bluetooth: retries, logging, larger write size, several crash and hang fixes
* The Alpha definitions use `margin_left_mm: -6.0`, an experimental value for
  cross-cutting. Check alignment on your machine. Alpha Plus is untested.
* Use USB for long cuts. Bluetooth drops while the motors are running.

## Diagnostics

Set `CAMEO_BLE_ADDRESS` to the plotter's address, close Inkscape, then run
`python tools/probe_cameo_ble.py` or `python tools/ble_soak_test.py`. Needs `bleak`.

## License

GPL-2.0-or-later. inkscape-silhouette is the work of its authors; see the upstream project.
