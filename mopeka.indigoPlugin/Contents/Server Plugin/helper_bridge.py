"""Bridge between the Indigo plugin and the Mopeka Helper app.

macOS kills an Indigo plugin process that touches Bluetooth, because the
permission check uses the responsible app (IndigoServer), which has no
Bluetooth usage description. The helper is a small Swift app with its own
usage description, launched with /usr/bin/open so macOS treats it as its own
app. It sends broadcasts here as JSON over UDP on 127.0.0.1.

The helper is compiled on the Indigo Server from helper/MopekaHelper.swift with the
Xcode Command Line Tools, ad-hoc signed, and kept in the plugin's data folder.
It is rebuilt only when its source changes, so the macOS Bluetooth permission
survives plugin updates that don't touch the helper.
"""

import hashlib
import json
import os
import plistlib
import queue
import secrets
import shutil
import signal
import socket
import subprocess
import threading
import time

HELPER_NAME = "MopekaHelper"
HELPER_BUNDLE_ID = "com.ryanbuckner.indigoplugin.mopeka.helper"
HELPER_USAGE = ("Mopeka Helper reads Mopeka tank sensor broadcasts for the Indigo Mopeka plugin. "
                "It only listens; it never connects to or changes your sensors.")
HEARTBEAT_TIMEOUT = 45.0
FAILURES_BEFORE_CRITICAL = 3
RELAUNCH_BACKOFF = (30, 60, 120, 300)

STATE_MESSAGES = {
    "unauthorized": ("Mopeka Helper is not allowed to use Bluetooth. Turn it on in "
                     "System Settings > Privacy & Security > Bluetooth, then use "
                     "Plugins > Mopeka > Restart Bluetooth Scanner and Proxies"),
    "poweredOff": "Bluetooth is turned off on the Indigo Server",
    "unsupported": "The Indigo Server does not support Bluetooth LE",
}


def _helper_info_plist():
    return {
        "CFBundleIdentifier": HELPER_BUNDLE_ID,
        "CFBundleName": "Mopeka Helper",
        "CFBundleDisplayName": "Mopeka Helper",
        "CFBundleExecutable": HELPER_NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.0",
        "CFBundleVersion": "1",
        "LSMinimumSystemVersion": "11.0",
        "LSBackgroundOnly": True,
        "NSBluetoothAlwaysUsageDescription": HELPER_USAGE,
    }


class HelperBridge:
    def __init__(self, logger, data_dir, source_path, stats=None):
        self.logger = logger
        # Shared with the plugin so the restart count survives a scanner restart
        self.stats = stats if stats is not None else {"restarts": 0, "lastRestart": None}
        self.data_dir = data_dir
        self.source_path = source_path
        self.app_path = os.path.join(data_dir, f"{HELPER_NAME}.app")
        self.exe_path = os.path.join(self.app_path, "Contents", "MacOS", HELPER_NAME)
        self.stamp_path = os.path.join(data_dir, f"{HELPER_NAME}.sha256")
        self.adverts = queue.Queue(maxsize=5000)
        self.status = "starting"
        self.helper_pid = None
        self.token = secrets.token_hex(16)
        self._sock = None
        self._port = None
        self._thread = None
        self._stop_event = threading.Event()
        self._last_message = 0.0
        self._last_launch = 0.0
        self._launch_count = 0
        self._ready = False
        self._logged_state = None
        self._failed_relaunches = 0
        self._critical_logged = False

    # ---------- public, called from the plugin thread ----------

    def start(self):
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="MopekaHelperBridge", daemon=True)
        self._thread.start()

    def is_built(self):
        """True if the helper is built from the current source."""
        try:
            with open(self.stamp_path) as f:
                return f.read().strip() == self._source_hash() and os.path.isfile(self.exe_path)
        except OSError:
            return False

    @property
    def building(self):
        return self.status == "building helper"

    def is_alive(self):
        return self._thread is not None and self._thread.is_alive()

    def stop(self, timeout=5.0):
        """Stop and wait. Prefer request_stop() plus finish() on Indigo's
        threads, so nothing waits on the background thread."""
        self.request_stop()
        if self._thread is not None:
            self._thread.join(timeout)
        self.finish()

    def request_stop(self):
        """Tell the scanner to stop without waiting for its thread."""
        self._stop_event.set()
        self._kill_helper()

    def finish(self):
        """Final cleanup, once the thread has ended (or been given up on)."""
        if self._last_launch > 0:
            # A helper launched in the last moment hasn't reported its process
            # ID yet, so _kill_helper can't reach it
            self._kill_stale_helpers()
        self._close_socket()

    def _close_socket(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def check(self):
        """Relaunch the helper if it has gone quiet. Call about once a second."""
        if not self._ready or self._stop_event.is_set():
            return
        now = time.time()
        if now - self._last_message < HEARTBEAT_TIMEOUT:
            return
        backoff = RELAUNCH_BACKOFF[min(max(self._launch_count - 1, 0), len(RELAUNCH_BACKOFF) - 1)]
        if now - self._last_launch < backoff:
            return
        if self._last_message:
            self.logger.error("Mopeka Helper stopped responding, restarting it")
        else:
            self.logger.error("Mopeka Helper did not start, trying again")
        self.status = "relaunching"
        self.stats["restarts"] = self.stats.get("restarts", 0) + 1
        self.stats["lastRestart"] = now
        self._failed_relaunches += 1
        if self._failed_relaunches >= FAILURES_BEFORE_CRITICAL and not self._critical_logged:
            self._critical_logged = True
            self.logger.critical(
                f"Mopeka Helper has failed {self._failed_relaunches} times in a row; Bluetooth scanning "
                "is not running. See Troubleshooting in the plugin's README")
        self._kill_helper()
        self._launch(relaunch=True)

    # ---------- background thread ----------

    def _run(self):
        try:
            if not self._ensure_built():
                self.status = "helper build failed"
                self.logger.critical("Mopeka Helper could not be built; Bluetooth scanning is not running")
                return
            # The build can take a minute; don't launch if the scanner was
            # stopped meanwhile (for example Listen with Indigo Server turned off)
            if self._stop_event.is_set():
                self.status = "stopped"
                return
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
            self._sock.bind(("127.0.0.1", 0))
            self._sock.settimeout(1.0)
            self._port = self._sock.getsockname()[1]
            self._kill_stale_helpers()
            if self._stop_event.is_set():
                self._close_socket()
                self.status = "stopped"
                return
            self._launch()
            self._ready = True
            self._receive_loop()
            if self._stop_event.is_set():
                # stop() may have run while the helper was starting up
                self._kill_helper()
                self._kill_stale_helpers()
                self._close_socket()
        except Exception:
            self.status = "error"
            self.logger.critical("Mopeka Helper bridge stopped with an error; Bluetooth scanning is not running")
            self.logger.exception("Mopeka Helper bridge error")

    def _receive_loop(self):
        while not self._stop_event.is_set():
            try:
                data, _addr = self._sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                if self._stop_event.is_set():
                    return
                raise
            try:
                msg = json.loads(data.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if msg.get("token") != self.token:
                continue
            self._last_message = time.time()
            if self._failed_relaunches:
                if self._critical_logged:
                    self.logger.critical("Mopeka Helper recovered and Bluetooth scanning is running again")
                self._failed_relaunches = 0
                self._critical_logged = False
            kind = msg.get("type")
            if kind == "adv":
                try:
                    payload = bytes.fromhex(str(msg.get("payload", "")))
                except ValueError:
                    continue
                sensor_id = str(msg.get("id", ""))
                if not sensor_id or len(payload) > 64:
                    continue
                rssi = msg.get("rssi")
                # macOS reports 127 when RSSI is unavailable
                if not isinstance(rssi, int) or isinstance(rssi, bool) or rssi == 127:
                    rssi = None
                try:
                    self.adverts.put_nowait({
                        "id": sensor_id,
                        "name": str(msg.get("name", ""))[:64],
                        "rssi": rssi,
                        "payload": payload,
                        "time": self._last_message,
                    })
                except queue.Full:
                    pass
            elif kind == "status":
                pid = msg.get("pid")
                if isinstance(pid, int) and pid > 1:
                    self.helper_pid = pid
                self._set_state(str(msg.get("state", "unknown")))

    def _set_state(self, state):
        self.status = "scanning" if state == "poweredOn" else state
        if state == self._logged_state:
            return
        self._logged_state = state
        if state == "poweredOn":
            self._launch_count = 0
            self.logger.info("Bluetooth scanning started (Mopeka Helper)")
        elif state in STATE_MESSAGES:
            self.logger.critical(STATE_MESSAGES[state])
        else:
            self.logger.debug(f"Mopeka Helper Bluetooth state: {state}")

    # ---------- build ----------

    def _source_hash(self):
        h = hashlib.sha256()
        with open(self.source_path, "rb") as f:
            h.update(f.read())
        h.update(plistlib.dumps(_helper_info_plist()))
        return h.hexdigest()

    def _ensure_built(self):
        wanted = self._source_hash()
        try:
            with open(self.stamp_path) as f:
                built = f.read().strip()
        except OSError:
            built = ""
        if built == wanted and os.path.isfile(self.exe_path):
            return True

        self.status = "building helper"
        self.logger.info("Building Mopeka Helper (one time, may take a minute)")
        os.makedirs(self.data_dir, exist_ok=True)
        if os.path.exists(self.app_path):
            shutil.rmtree(self.app_path)
        os.makedirs(os.path.dirname(self.exe_path))
        os.makedirs(os.path.join(self.app_path, "Contents", "Resources"))
        with open(os.path.join(self.app_path, "Contents", "Info.plist"), "wb") as f:
            plistlib.dump(_helper_info_plist(), f)

        compile_cmd = ["/usr/bin/xcrun", "swiftc", "-O", "-swift-version", "5",
                       "-o", self.exe_path, self.source_path]
        if not self._run_tool(compile_cmd, "Compiling Mopeka Helper", timeout=600):
            self.logger.error("Install the Xcode Command Line Tools on the Indigo Server "
                              "(xcode-select --install), then reload the plugin")
            return False
        sign_cmd = ["/usr/bin/codesign", "--force", "--sign", "-",
                    "--identifier", HELPER_BUNDLE_ID, self.app_path]
        if not self._run_tool(sign_cmd, "Signing Mopeka Helper", timeout=120):
            return False
        with open(self.stamp_path, "w") as f:
            f.write(wanted)
        self.logger.info("Mopeka Helper built. macOS will ask once whether Mopeka Helper may use Bluetooth")
        return True

    def _run_tool(self, cmd, label, timeout):
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except Exception as exc:
            self.logger.error(f"{label} failed: {exc}")
            return False
        if result.returncode != 0:
            output = (result.stderr or result.stdout or "").strip().splitlines()
            self.logger.error(f"{label} failed (exit {result.returncode})")
            for line in output[:30]:
                self.logger.error(f"  {line}")
            return False
        return True

    # ---------- process control ----------

    def _launch(self, relaunch=False):
        self._last_launch = time.time()
        self._launch_count += 1
        cmd = ["/usr/bin/open", "-g", "-n", self.app_path, "--args",
               "--port", str(self._port), "--parent", str(os.getpid()), "--token", self.token]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                self.logger.critical(f"Could not launch Mopeka Helper: {(result.stderr or '').strip()}")
            else:
                self.status = "relaunching" if relaunch else "waiting for helper"
        except Exception as exc:
            self.logger.critical(f"Could not launch Mopeka Helper: {exc}")

    def _kill_helper(self):
        pid = self.helper_pid
        self.helper_pid = None
        if pid:
            try:
                os.kill(int(pid), signal.SIGTERM)
            except (OSError, ValueError):
                pass

    def _kill_stale_helpers(self):
        # Helpers exit on their own when their parent plugin process dies; this
        # catches any left over from a plugin process that was killed outright.
        try:
            subprocess.run(["/usr/bin/pkill", "-f", self.exe_path], capture_output=True, timeout=10)
        except Exception:
            pass
