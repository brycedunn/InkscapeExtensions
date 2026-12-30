import os
import random
import subprocess
import sys
import time
import socket
from pathlib import Path

from silhouette import BluetoothScan
from silhouette.DeviceConstants import *
from silhouette.connection import SilhouetteCameoConnection


def _log_dir():
    """Writable directory for ble_serial diagnostics.

    Mirrors BluetoothScan.config_path(): the extensions folder lives under
    Program Files and is not writable without admin rights.
    """
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CONFIG_HOME")
    d = Path(base) / "inkscape-silhouette" if base else Path.home() / ".inkscape-silhouette"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return d

MAX_RETRY_LIMIT = 5

PORT_RANGE = range(2000, 20000)

# ble_serial defaults to 20-byte GATT writes. Combined with
# --write-with-response (which the Silhouette requires, because its write
# characteristic exposes 'write' rather than 'write-without-response'), a
# 1024-byte command chunk becomes ~52 sequential acknowledged round trips,
# i.e. 5-20 seconds on Windows. Any status query issued afterwards queues
# behind all of it and times out. A larger chunk size cuts that to a
# handful of writes. Step down to 185 or 100 if the negotiated ATT MTU
# cannot carry 244 and writes start failing.
BLE_MTU = "244"

# BLE connect/discover timeout in seconds, passed to ble_serial's -t.
# Upstream default is 5.0; 1.0 is too tight to reliably discover the
# plotter before connecting.
BLE_CONNECT_TIMEOUT = "5"

# Every response the plotter sends is terminated with ETX (0x03).
CMD_ETX = b"\x03"

# ble_serial needs a moment to scan, connect and open its TCP server.
BLE_SERIAL_STARTUP_TIMEOUT = 20.0
BLE_SERIAL_CONNECT_POLL = 0.25

# A single BLE notification can stall for a few hundred ms while the
# plotter is busy stepping motors. Rather than aborting the whole job on
# one late packet, extend the wait this many times before giving up.
READ_RETRIES = 3


class SilhouetteBleSerialConnection(SilhouetteCameoConnection):
    """
    Bluetooth Low Energy connection to Silhouette plotter.

    This is implemented using ble_serial running in a subprocess
    and communicating over TCP socket.

    you can obtain your device_id with `ble_serial.scan`:

    ```
    % python3 -m ble_serial.scan
    Started general BLE scan

    60A75E00-0000-0000-0000-123123123123 (rssi=-21): (some device)
    60A75E00-0000-0000-0000-999999999999 (rssi=-37): (some device)
    E476683A-AAAA-BBBB-CCCC-B9F2F60994C5 (rssi=-53): CAMEO 4-7351B    <--- a Cameo 4 plotter
    AAAAAAAA-AAAA-0000-0000-999999999999 (rssi=-92): (neighbors' washing machine)
    ...

    Finished general BLE scan
    ```

    Depending on the OS, you will see an UUID (macOS) or a MAC address for the device ID.

    """

    def __init__(
        self, device_id=None, force_hardware=None, progress_cb=None, log=sys.stderr
    ):
        self.log = log
        self.sock = None
        self.port = None
        self.ble_serial_proc = None
        self.ble_data_log = None
        self.ble_console_log = None
        self._console_file = None
        self.device_id = device_id
        self._attempt_connect(device_id)
        # TODO autodetect based on GATT attributes
        self.hardware = force_hardware
        self.progress_cb = progress_cb

    # ------------------------------------------------------------------
    # connection management
    # ------------------------------------------------------------------

    def _attempt_connect(self, device_id, max_retries=3):
        """Run ble_serial on a random TCP port and connect"""
        if not device_id:
            device_id = BluetoothScan.interactive_scan()
        if not device_id:
            raise IndexError("No device was selected")
        self.device_id = device_id

        last_error = None
        for attempt in range(1, max_retries + 1):
            port = random.choice(PORT_RANGE)
            ble_serial_args = [
                sys.executable,
                "-m",
                "ble_serial",
                # "-s",
                # SILHOUETTE_BLE_UART_SERVICE_UUID,
                "-r",
                SILHOUETTE_BLE_UART_READ_UUID,
                "-w",
                SILHOUETTE_BLE_UART_WRITE_UUID,
                "--expose-tcp-port",
                str(port),
                # Required: the Silhouette write characteristic advertises
                # 'write', not 'write-without-response'. Dropping this flag
                # makes ble_serial search for the wrong property and abort
                # with "No characteristic with ['write-without-response']".
                "--write-with-response",
                "-m",
                BLE_MTU,
                "-d",
                device_id,
                "-t",
                BLE_CONNECT_TIMEOUT,
            ]

            # ble_serial's own diagnostics are the only record of *why* the
            # BLE link went away. Without capturing them, a mid-plot
            # disconnect surfaces only as WinError 10054 on our end.
            logdir = _log_dir()
            if logdir:
                self.ble_data_log = logdir / "ble_data.log"
                self.ble_console_log = logdir / "ble_console.log"
                ble_serial_args += ["-v", "-l", str(self.ble_data_log)]
                console = open(self.ble_console_log, "w", buffering=1)
            else:
                self.ble_data_log = None
                self.ble_console_log = None
                console = None

            print(
                f"opening ble_serial (attempt {attempt}/{max_retries}): "
                f"{ble_serial_args}",
                file=self.log,
                flush=True,
            )
            if self.ble_console_log:
                print(f"ble_serial console log: {self.ble_console_log}",
                      file=self.log, flush=True)

            self._console_file = console
            self.ble_serial_proc = subprocess.Popen(
                ble_serial_args,
                stdout=console if console else subprocess.DEVNULL,
                stderr=subprocess.STDOUT if console else subprocess.DEVNULL,
            )

            # Poll for the TCP server instead of sleeping a fixed 6 seconds.
            # A slow BLE connect used to look like a hard failure; a fast one
            # used to cost 6 wasted seconds.
            deadline = time.monotonic() + BLE_SERIAL_STARTUP_TIMEOUT
            connected = False
            while time.monotonic() < deadline:
                if self.ble_serial_proc.poll() is not None:
                    last_error = Exception(
                        f"ble_serial exited with code "
                        f"{self.ble_serial_proc.returncode} before accepting "
                        f"a connection on port {port}"
                    )
                    break
                try:
                    sock = socket.socket()
                    sock.settimeout(10.0)
                    sock.connect(("localhost", port))
                except OSError as e:
                    last_error = e
                    try:
                        sock.close()
                    except OSError:
                        pass
                    time.sleep(BLE_SERIAL_CONNECT_POLL)
                    continue

                # Loopback TCP + Nagle + delayed ACK adds tens of ms to every
                # 2-byte ENQ/status round trip, which matters a lot when
                # wait_for_ready() polls at 20 Hz. Turn Nagle off.
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass

                self.sock = sock
                self.port = port
                connected = True
                print(
                    f"connected to ble_serial TCP server on port {port}",
                    file=self.log,
                    flush=True,
                )
                break

            if connected:
                return

            self._kill_proc()

        raise Exception(
            f"Failed to connect with ble_serial after {max_retries} attempts"
        ) from last_error

    def _kill_proc(self):
        if self.ble_serial_proc is None:
            return
        try:
            self.ble_serial_proc.terminate()
            try:
                self.ble_serial_proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.ble_serial_proc.kill()
                self.ble_serial_proc.wait(timeout=3)
        except OSError:
            pass
        finally:
            self.ble_serial_proc = None

    def _proc_alive(self):
        return (
            self.ble_serial_proc is not None
            and self.ble_serial_proc.poll() is None
        )

    def _link_diagnosis(self):
        """Explain, as far as we can tell, why the link went away.

        A socket error on our end is a symptom; the cause is in
        ble_serial's console output. Surface it in the exception rather
        than making the user go hunting for a log file.
        """
        parts = []
        if self.ble_serial_proc is None:
            parts.append("ble_serial was not running")
        else:
            rc = self.ble_serial_proc.poll()
            if rc is None:
                parts.append(
                    "ble_serial is still running, so the TCP server closed "
                    "the connection without exiting"
                )
            else:
                parts.append(f"ble_serial exited with code {rc}")

        # Flush our handle so the tail below sees everything written.
        try:
            if getattr(self, "_console_file", None):
                self._console_file.flush()
        except (OSError, ValueError):
            pass

        log = getattr(self, "ble_console_log", None)
        if log:
            try:
                lines = [
                    ln.rstrip()
                    for ln in log.read_text(errors="replace").splitlines()
                    if ln.strip()
                ]
                interesting = [
                    ln for ln in lines
                    if any(k in ln for k in
                           ("ERROR", "WARNING", "disconnect", "Disconnect",
                            "Traceback", "Exception", "Shutdown"))
                ]
                tail = (interesting or lines)[-6:]
                if tail:
                    parts.append("ble_serial said:\n    " + "\n    ".join(tail))
                parts.append(f"(full log: {log})")
            except OSError:
                pass
        return "; ".join(parts)

    def _reconnect(self):
        """Tear down a dead ble_serial helper and start a fresh one.

        Only safe to call when the link is already gone. The plotter's
        command parser state is not recoverable across a BLE disconnect, so
        this rescues a failed *connection*, not a partially sent plot.
        """
        print("ble_serial link lost, reconnecting", file=self.log, flush=True)
        try:
            if self.sock:
                self.sock.close()
        except OSError:
            pass
        self.sock = None
        self._kill_proc()
        self._attempt_connect(self.device_id)

    def close(self):
        try:
            if self.sock:
                self.sock.close()
                self.sock = None
        finally:
            self._kill_proc()
            f = getattr(self, "_console_file", None)
            if f:
                try:
                    f.close()
                except (OSError, ValueError):
                    pass
                self._console_file = None

    # ------------------------------------------------------------------
    # I/O
    # ------------------------------------------------------------------

    def _recv_once(self, size, timeout_s):
        self.sock.settimeout(max(timeout_s, 0.001))
        return self.sock.recv(size)

    def read(self, size=64, timeout=5000, retries=READ_RETRIES, until_etx=True):
        """Read a response from the plotter.

        `timeout` is in ms and is the budget for a *single* recv attempt;
        a late (as opposed to lost) response gets up to `retries` further
        attempts before we give up. With `until_etx`, short reads are
        accumulated until the 0x03 terminator arrives, so a response split
        across two BLE notifications is not mistaken for a malformed one.
        """
        if not self.sock:
            raise ConnectionError("Not connected to ble_serial server")

        per_attempt = timeout / 1000.0
        deadline = time.monotonic() + per_attempt * (retries + 1)
        buf = b""
        attempt = 0

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                chunk = self._recv_once(
                    max(size - len(buf), 1), min(per_attempt, remaining)
                )
            except socket.timeout:
                # Not the same class as TimeoutError before Python 3.10.
                if not self._proc_alive():
                    raise ConnectionError(
                        "ble_serial helper process died while waiting for a "
                        "response from the plotter"
                    )
                attempt += 1
                if attempt > retries:
                    break
                print(
                    f"read timed out after {per_attempt:.1f}s, "
                    f"retry {attempt}/{retries}",
                    file=self.log,
                    flush=True,
                )
                continue
            except OSError as e:
                raise ConnectionError(
                    f"ble_serial socket error while reading: {e}. "
                    f"{self._link_diagnosis()}"
                ) from e

            if chunk == b"":
                # Orderly close from ble_serial: the BLE link is gone.
                raise ConnectionError(
                    "ble_serial closed the connection (BLE link dropped)"
                )

            buf += chunk
            attempt = 0
            if not until_etx or CMD_ETX in buf or len(buf) >= size:
                return buf

        if buf:
            # Partial response: hand it back rather than losing it. The
            # caller's own framing check will complain if it matters.
            return buf
        raise TimeoutError(
            f"no response from plotter after {retries + 1} attempts "
            f"of {per_attempt:.1f}s"
        )

    def write(self, data, is_query=False, timeout=10000):
        if isinstance(data, str):
            data = data.encode("utf-8")
        if not self.sock:
            raise ConnectionError("Not connected to ble_serial server")
        if not self._proc_alive():
            raise ConnectionError("ble_serial helper process is not running")

        # Poll the inbound buffer for stray diagnostics. This one must not
        # retry or wait for ETX -- finding nothing is the normal case.
        try:
            resp = self.read(timeout=10, retries=0, until_etx=False)
            if resp:
                print(
                    "response before write('%s'): '%s'" % (data, resp),
                    file=self.log,
                    flush=True,
                )
        except TimeoutError:
            pass

        self.sock.settimeout(timeout / 1000.0)
        sent_total = 0
        chunk_size = 4096
        retries = 0
        last_exc = None
        while sent_total < len(data):
            if retries > MAX_RETRY_LIMIT:
                e = Exception(f"Write failed after {MAX_RETRY_LIMIT} retries")
                if last_exc:
                    raise e from last_exc
                raise e
            try:
                chunk = data[sent_total : sent_total + chunk_size]
                sent = self.sock.send(chunk)
                sent_total += sent
                if self.progress_cb:
                    self.progress_cb(sent_total, len(data), "")
            except socket.timeout as e:
                if not self._proc_alive():
                    raise ConnectionError(
                        "ble_serial helper process died mid-write"
                    ) from e
                print(
                    "socket write timed out, waiting 1 sec and retrying",
                    file=self.log,
                    flush=True,
                )
                time.sleep(1)
                retries += 1
                last_exc = e
                continue
            except OSError as e:
                raise ConnectionError(
                    f"ble_serial socket error during write: {e}. "
                    f"{self._link_diagnosis()}"
                ) from e

            if sent == 0:
                time.sleep(1)
                retries += 1
                last_exc = None
            else:
                retries = 0
                last_exc = None
