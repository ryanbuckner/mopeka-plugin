"""Mopeka Indigo plugin.

Reads Mopeka Pro tank sensors over Bluetooth LE and exposes each sensor as an
Indigo sensor device, with an optional companion temperature device.

Broadcasts reach the plugin through receivers: the Indigo Server (via the Mopeka
Helper app) and any ESPHome Bluetooth proxies. Sensors are identified by their
broadcast ID (the last 3 bytes of the sensor's address, like 96:90:50), which
every receiver sees. Each tank uses one receiver at a time, chosen by its
Receiver setting.

State writes happen only when a real broadcast arrives. The offline check runs
on a timer and only sets or clears the device error state, so
lastSuccessfulComm keeps reflecting real sensor contact.
"""

import logging
import os
import platform
import queue
import sys
import time
from datetime import datetime

import indigo  # noqa: F401  (provided by Indigo)

import mopeka_decoder as md
import proxy_bridge as pb
from helper_bridge import HelperBridge
from tank_tracking import MovementDetector, UsageTracker

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
OFFLINE_CHECK_SECONDS = 15
MAX_ADVERTS_PER_PASS = 500
SNAP_FRACTION = 0.10  # smoothing snaps when depth jumps more than 10% of tank height

TANK_TYPE = "mopekaTank"
TEMP_TYPE = "mopekaTemperature"
SCANNER_TYPE = "mopekaScanner"
PROXY_TYPE = "mopekaProxy"
MAC_RECEIVER = "mac"
# The Model column in Indigo. The New Device menu uses the shorter names in Devices.xml
DEVICE_MODELS = {
    TANK_TYPE: "Mopeka Tank Sensor",
    TEMP_TYPE: "Mopeka Tank Temperature",
    SCANNER_TYPE: "Mopeka Bluetooth Scanner",
    PROXY_TYPE: "Mopeka Bluetooth Proxy",
}
OLD_AUTO_RECEIVER = "auto"       # removed in 2026.1.30; such devices switch to the Indigo Server
SCANNER_UPDATE_SECONDS = 5
SCANNER_REFRESH_SECONDS = 60
PROXY_UPDATE_SECONDS = 2
PROXY_REFRESH_SECONDS = 60
DISCOVERED_TTL = 3600
# Limits, so a device broadcasting fake Mopeka packets with ever-new IDs can't
# grow memory or flood the log without bound
MAX_UNASSIGNED_SENSORS = 100     # sensors kept that no device uses; oldest dropped first
MAX_LEGACY_IDS = 100             # old Mac IDs remembered for migrating devices
NEW_SENSOR_LOG_LIMIT = 20        # "Heard ..." lines per hour
RECEIVER_FRESH_SECONDS = 600     # a receiver counts as hearing a sensor for this long
SYNC_FLAG_SECONDS = 600          # sensor list marks a sensor this long after SYNC was pressed
NO_SIGNAL = -127
# Indigo rejects blank IDs in dynamic lists, so placeholder items use these
NONE_ID = "none"                 # "nothing to choose yet" items
# Read-only fields in the proxy's settings dialog: shown, never saved
PROXY_DIALOG_FIELDS = ("statusText", "wifiText", "tanksList")
# Props saved by earlier versions: the dialog's read-only text and the placement sensor,
# removed in 2026.1.30 when sensor signal moved to the tank devices
PROXY_OLD_PROPS = PROXY_DIALOG_FIELDS + ("tanksText", "signalText", "recentText", "placementSensor")
DEFAULT_HISTORY_DAYS = 90
SHUTDOWN_WAIT_SECONDS = 5        # total wait for all receivers when the plugin stops
LOG_LEVEL_NAMES = {"critical": "Critical only", "error": "Errors", "debug": "Debug"}

# Helper bridge status -> scanner device status state
SCANNER_STATUS = {
    "starting": "starting",
    "building helper": "building",
    "waiting for helper": "starting",
    "scanning": "scanning",
    "relaunching": "restarting",
    "unauthorized": "notAllowed",
    "poweredOff": "bluetoothOff",
    "unsupported": "unsupported",
    "resetting": "restarting",
    "helper build failed": "buildFailed",
    "error": "error",
    "stopped": "stopped",
}
PROXY_STATUS_TEXT = {
    pb.CONNECTING: "connecting",
    pb.CONNECTED: "connected",
    pb.NO_ADVERTS: "connected, no broadcasts",
    pb.DISCONNECTED: "disconnected",
    pb.BAD_KEY: "wrong encryption key",
    pb.KEY_REQUIRED: "encryption key needed",
    pb.NO_ENCRYPTION: "proxy has no encryption key",
    pb.NOT_PROXY: "not a Bluetooth proxy",
    pb.AUTH_FAILED: "connection refused",
    pb.STOPPED: "stopped",
    pb.ERROR: "error",
}
MOVEMENT_THRESHOLDS = {"high": 5, "normal": 10, "low": 20}


def _to_float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value, default):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _signal_strength(rssi):
    """Plain-language signal strength from RSSI (dBm)."""
    if rssi is None:
        return None
    if rssi >= -60:
        return "excellent"
    if rssi >= -70:
        return "good"
    if rssi >= -80:
        return "fair"
    return "poor"


def _format_temperature(temp_c, unit):
    if unit == "C":
        return float(temp_c), f"{temp_c:.0f} °C"
    temp_f = round(temp_c * 9.0 / 5.0 + 32.0, 1)
    return temp_f, f"{temp_f:.0f} °F"


def _timestamp(epoch):
    return datetime.fromtimestamp(epoch).strftime(TIME_FORMAT) if epoch else ""


def _valid_key(key):
    """ESPHome encryption keys are 32 bytes, base64 encoded."""
    import base64
    import binascii
    try:
        return len(base64.b64decode(key, validate=True)) == 32
    except (binascii.Error, ValueError):
        return False


class Plugin(indigo.PluginBase):

    def __init__(self, pluginId, pluginDisplayName, pluginVersion, pluginPrefs, **kwargs):
        super().__init__(pluginId, pluginDisplayName, pluginVersion, pluginPrefs, **kwargs)
        self.log_level = pluginPrefs.get("logLevel", "error")
        self.log_adverts = bool(pluginPrefs.get("logAdvertisements", False))
        self.history_days = max(0, _to_int(pluginPrefs.get("historyDays"), DEFAULT_HISTORY_DAYS))
        self.listen_mac = bool(pluginPrefs.get("listenWithMac", True))
        self.scanner = None
        self.data_dir = None
        # broadcast ID -> {"model", "macSuffix", "levelMm", "quality", "time", "receivers"}
        # receivers: receiver id -> {"rssi", "time"}. Entries are replaced, never
        # changed in place, so config UI threads can read a snapshot safely.
        self.discovered = {}
        self.legacy_ids = {}   # CoreBluetooth id (old sensorId) -> broadcast ID
        self.runtime = {}      # tank device id -> runtime dict
        self.temp_devices = {}  # temperature device id -> {"tank": id, "unit": "F"}
        self.triggers = {}     # trigger id -> trigger
        self.scanner_devices = set()
        self.proxies = {}      # proxy device id -> ProxyBridge
        self.proxy_runtime = {}  # proxy device id -> runtime dict
        self.helper_stats = {"restarts": 0, "lastRestart": None}
        self._pending_migrations = {}  # tank device id -> broadcast ID
        self._pending_receiver_fixes = {}  # tank device id -> (old receiver, why), switched to the Indigo Server
        self._pending_models = set()          # device ids whose Model text needs setting
        self._pending_prop_cleanups = set()  # proxy device ids with saved dialog text to remove
        self._new_sensor_logs = []     # times of recent "Heard ..." log lines
        self._new_sensor_log_muted = False
        self._last_offline_check = 0.0
        self._last_scanner_check = 0.0
        self._last_proxy_check = 0.0
        self._scanner_written = {}  # scanner device id -> (status, time)
        # Receivers that were asked to stop but whose threads may still be
        # running. Indigo's callback threads never wait on them; the processing
        # loop reaps them, and shutdown() waits for all of them together.
        self._stopping = []          # [{"obj", "kind": "scanner"|"proxy", "devId"}]
        self._pending_proxy_starts = set()  # proxy device ids waiting for their old connection to close
        self._sleeping = False

    ########################################
    # Plugin lifecycle
    ########################################

    def startup(self):
        self._apply_log_level()
        self.data_dir = os.path.join(indigo.server.getInstallFolderPath(), "Preferences", "Plugins", self.pluginId)
        if self.listen_mac:
            self.scanner = self._new_scanner()
        self._log_banner()
        if self.scanner is not None:
            self.scanner.start()

    def shutdown(self):
        # Ask everything to stop at once, then wait on one shared deadline
        self._stop_scanner()
        for dev_id in list(self.proxies):
            self._stop_proxy(dev_id)
        deadline = time.time() + SHUTDOWN_WAIT_SECONDS
        while time.time() < deadline and any(e["obj"].is_alive() for e in list(self._stopping)):
            time.sleep(0.05)
        for entry in list(self._stopping):
            self._finish(entry)
        self._stopping.clear()
        self.logger.info(f"{self.pluginDisplayName} stopped")

    def prepareToSleep(self):
        self._sleeping = True
        self._stop_scanner()

    def wakeUp(self):
        # The processing loop starts the scanner again
        self._sleeping = False

    def runConcurrentThread(self):
        try:
            while True:
                try:
                    self._manage_receivers()
                    scanner = self.scanner   # may be set to None by a settings or menu thread
                    if scanner is not None:
                        scanner.check()
                    self._drain_adverts()
                    self._apply_migrations()
                    self._apply_receiver_fixes()
                    self._clean_proxy_props()
                    self._apply_models()
                    now = time.time()
                    if now - self._last_offline_check >= OFFLINE_CHECK_SECONDS:
                        self._last_offline_check = now
                        self._check_offline(now)
                    if now - self._last_scanner_check >= SCANNER_UPDATE_SECONDS:
                        self._last_scanner_check = now
                        self._update_scanner_devices(now)
                    if now - self._last_proxy_check >= PROXY_UPDATE_SECONDS:
                        self._last_proxy_check = now
                        self._update_proxy_devices(now)
                except Exception:
                    self.logger.exception("Error in Mopeka processing loop")
                self.sleep(1)
        except self.StopThread:
            pass

    ########################################
    # Mac scanner (Mopeka Helper) control
    ########################################

    def _new_scanner(self):
        source = os.path.join(self.pluginFolderPath, "Contents", "Server Plugin", "helper", "MopekaHelper.swift")
        return HelperBridge(logging.getLogger("Plugin.helper"), self.data_dir, source, self.helper_stats)

    def _start_scanner(self):
        """Start the Mac scanner. Only the processing loop and startup call
        this; everything else just stops it and lets the loop decide."""
        if not self.listen_mac or self._sleeping or self.scanner is not None:
            return
        if self._still_stopping("scanner"):
            return   # the old helper bridge must end first: two would build into the same folder
        scanner = self._new_scanner()
        self.scanner = scanner
        scanner.start()

    def _stop_scanner(self):
        """Ask the Mac scanner to stop without waiting for it."""
        scanner = self.scanner
        self.scanner = None
        if scanner is not None:
            self._retire(scanner, "scanner")

    def _retire(self, obj, kind, dev_id=None):
        try:
            obj.request_stop()
        except Exception:
            self.logger.exception(f"Error stopping {kind}")
        self._stopping.append({"obj": obj, "kind": kind, "devId": dev_id})

    def _still_stopping(self, kind, dev_id=None):
        return any(e["kind"] == kind and e["devId"] == dev_id and e["obj"].is_alive()
                   for e in list(self._stopping))

    def _finish(self, entry):
        try:
            entry["obj"].finish()
        except Exception:
            self.logger.exception(f'Error cleaning up {entry["kind"]}')

    def _manage_receivers(self):
        """Runs in the processing loop: clean up receivers that have finished
        stopping, then start whatever should be running."""
        for entry in list(self._stopping):
            if not entry["obj"].is_alive():
                self._finish(entry)
                try:
                    self._stopping.remove(entry)
                except ValueError:
                    pass
        if self.listen_mac and not self._sleeping and self.scanner is None:
            self._start_scanner()
        for dev_id in list(self._pending_proxy_starts):
            if self._still_stopping("proxy", dev_id):
                continue
            self._pending_proxy_starts.discard(dev_id)
            try:
                dev = indigo.devices[dev_id]
            except KeyError:
                continue
            if dev_id in self.proxy_runtime and dev_id not in self.proxies:
                self._connect_proxy(dev)

    def _log_banner(self):
        def log(message):
            indigo.server.log(message, type=self.pluginDisplayName)

        counts = {TANK_TYPE: 0, TEMP_TYPE: 0, SCANNER_TYPE: 0, PROXY_TYPE: 0}
        for dev in indigo.devices.iter("self"):
            if dev.deviceTypeId in counts:
                counts[dev.deviceTypeId] += 1
        if not self.listen_mac:
            helper = "not used (Listen with Indigo Server is off)"
        else:
            try:
                helper = "ready" if self.scanner.is_built() else "will be built now (about a minute)"
            except Exception:
                helper = "unknown"

        log("")
        log("{0:=^130}".format(" Starting Mopeka Plugin "))
        log("{0:<30} {1}".format("Plugin name:", self.pluginDisplayName))
        log("{0:<30} {1}".format("Plugin version:", self.pluginVersion))
        log("{0:<30} {1}".format("Plugin ID:", self.pluginId))
        log("{0:<30} {1}".format("Indigo version:", indigo.server.version))
        log("{0:<30} {1}".format("macOS version:", platform.mac_ver()[0] or "unknown"))
        log("{0:<30} {1}".format("Python version:", sys.version.replace("\n", "")))
        log("{0:<30} {1}".format("Python directory:", sys.prefix.replace("\n", "")))
        log("{0:<30} {1}".format("Logging level:", LOG_LEVEL_NAMES.get(self.log_level, self.log_level)))
        log("{0:<30} {1}".format("Usage history kept:", f"{self.history_days} days" if self.history_days else "all"))
        log("{0:<30} {1}".format("Listen with Indigo Server:", "on" if self.listen_mac else "off"))
        log("{0:<30} {1}".format("Mopeka Helper Status:", helper))
        # Show the folder from "Indigo <version>/" on, without the common
        # /Library/Application Support/Perceptive Automation/ prefix
        install = indigo.server.getInstallFolderPath()
        helper_folder = os.path.relpath(self.data_dir, os.path.dirname(install.rstrip("/")))
        log("{0:<30} {1}".format("Helper folder:", helper_folder))
        log("{0:<30} {1}".format("Tank sensors:", counts[TANK_TYPE]))
        log("{0:<30} {1}".format("Temperature devices:", counts[TEMP_TYPE]))
        log("{0:<30} {1}".format("Bluetooth proxies:", counts[PROXY_TYPE]))
        log("{0:<30} {1}".format("Bluetooth scanner devices:", counts[SCANNER_TYPE]))
        log("{0:=^130}".format(""))

    ########################################
    # Preferences
    ########################################

    def validatePrefsConfigUi(self, valuesDict):
        errors = indigo.Dict()
        text = str(valuesDict.get("historyDays", DEFAULT_HISTORY_DAYS)).strip() or "0"
        try:
            days = int(text)
            if days < 0:
                raise ValueError
            valuesDict["historyDays"] = str(days)
        except ValueError:
            errors["historyDays"] = "Enter a whole number of days, or 0 to keep all history"
        if not valuesDict.get("listenWithMac", True):
            fixed = [d.name for d in indigo.devices.iter("self")
                     if d.deviceTypeId == TANK_TYPE and d.pluginProps.get("receiver") == MAC_RECEIVER]
            if fixed:
                errors["listenWithMac"] = ("These tank sensors are set to receive through the Indigo Server: "
                                           + ", ".join(fixed) + ". Change their Receiver first")
        if len(errors):
            return False, valuesDict, errors
        return True, valuesDict

    def closedPrefsConfigUi(self, valuesDict, userCancelled):
        if userCancelled:
            return
        self.log_level = valuesDict.get("logLevel", "error")
        self.log_adverts = bool(valuesDict.get("logAdvertisements", False))
        self.history_days = max(0, _to_int(valuesDict.get("historyDays"), DEFAULT_HISTORY_DAYS))
        for rt in list(self.runtime.values()):
            rt["usage"].keep_days = self.history_days
        self._apply_log_level()

        listen = bool(valuesDict.get("listenWithMac", True))
        if listen != self.listen_mac:
            self.listen_mac = listen
            if listen:
                # The processing loop starts it
                self._menu_log("Listen with Indigo Server turned on: starting Mopeka Helper")
            else:
                self._menu_log("Listen with Indigo Server turned off: stopping Mopeka Helper")
                self._stop_scanner()
            self._scanner_written.clear()

    def _apply_log_level(self):
        levels = {"critical": logging.CRITICAL, "error": logging.ERROR, "debug": logging.DEBUG}
        self.indigo_log_handler.setLevel(levels.get(self.log_level, logging.ERROR))
        # The ESPHome library logs every failed connection attempt; the plugin
        # reports connection problems itself, so show the library's messages
        # only when debugging
        logging.getLogger("aioesphomeapi").setLevel(
            logging.WARNING if self.log_level == "debug" else logging.CRITICAL)

    ########################################
    # Device lifecycle
    ########################################

    def deviceStartComm(self, dev):
        dev.stateListOrDisplayStateIdChanged()
        model = DEVICE_MODELS.get(dev.deviceTypeId)
        if model and (dev.model != model or dev.subType):
            self._pending_models.add(dev.id)
        if dev.deviceTypeId == TEMP_TYPE:
            self._start_temperature_device(dev)
            return
        if dev.deviceTypeId == SCANNER_TYPE:
            self.scanner_devices.add(dev.id)
            self._scanner_written.pop(dev.id, None)
            return
        if dev.deviceTypeId == PROXY_TYPE:
            self._start_proxy(dev)
            return

        props = dev.pluginProps
        shape, height, capacity = md.tank_geometry(
            props.get("tankPreset", "20lb_v"),
            _to_float(props.get("customHeightMm"), 0.0),
            _to_float(props.get("customCapacityLb"), 0.0),
        )
        last_seen = None
        seen_text = dev.states.get("lastSeen", "")
        if seen_text:
            try:
                last_seen = datetime.strptime(seen_text, TIME_FORMAT).timestamp()
            except ValueError:
                last_seen = None

        # Sensors used to be identified by the Indigo Server's CoreBluetooth ID. Switch
        # to the broadcast ID, which proxies see too. The address property
        # already holds it for devices set up while the sensor was heard.
        sensor_id = props.get("sensorId", "")
        legacy_id = None
        if sensor_id and not md.is_sensor_id(sensor_id):
            if md.is_sensor_id(dev.address):
                self._pending_migrations[dev.id] = dev.address.upper()
                sensor_id = dev.address.upper()
            elif sensor_id in self.legacy_ids:
                self._pending_migrations[dev.id] = self.legacy_ids[sensor_id]
                sensor_id = self.legacy_ids[sensor_id]
            else:
                legacy_id = sensor_id   # migrated when the Indigo Server hears it

        # Each tank listens through the one receiver chosen for it, and the
        # Indigo Server is the default. Tanks set to Auto (removed), with no
        # receiver, or set to a proxy that was deleted move to the Indigo Server.
        old = props.get("receiver") or ""
        receiver = old
        if old in ("", NONE_ID, OLD_AUTO_RECEIVER):
            receiver = MAC_RECEIVER
            # From before receivers existed (blank): already on the Indigo Server, saved quietly
            self._pending_receiver_fixes[dev.id] = (old, "auto" if old == OLD_AUTO_RECEIVER else
                                                    "none" if old else "silent")
        elif old != MAC_RECEIVER and not self._proxy_exists(old):
            receiver = MAC_RECEIVER
            self._pending_receiver_fixes[dev.id] = (old, "missing")
        self.runtime[dev.id] = {
            "sensorId": sensor_id,
            "legacyId": legacy_id,
            "receiverMode": receiver,
            "receiver": None,
            "shape": shape,
            "height": height,
            "capacity": capacity,
            "displayUnit": props.get("displayUnit", "percent"),
            "temperatureUnit": props.get("temperatureUnit", "F"),
            "qualityMode": props.get("qualityMode", "lock"),
            "threshold": _to_int(props.get("qualityThreshold"), 1),
            "smoothing": bool(props.get("smoothing", False)),
            "tau": max(0.0, _to_float(props.get("smoothingMinutes"), 30.0)) * 60.0,
            "writeInterval": max(0.0, _to_float(props.get("writeInterval"), 60.0)),
            "offlineSeconds": max(1.0, _to_float(props.get("offlineMinutes"), 30.0)) * 60.0,
            "started": time.time(),
            "lastRx": None,
            "lastSeenState": last_seen,
            "interval": None,
            "lastWrite": 0.0,
            "lastStatus": dev.states.get("status", ""),
            "lastMoved": bool(dev.states.get("moved", False)),
            "lastSync": bool(dev.states.get("syncPressed", False)),
            "lastReceiver": None,
            "emaMm": None,
            "emaTime": None,
            "lastGoodMm": None,
            "locked": False,
            "offline": False,
            "usage": UsageTracker(self._usage_path(dev.id), self.history_days),
            "movement": MovementDetector(MOVEMENT_THRESHOLDS.get(props.get("movementSensitivity", "normal"), 10)),
        }
        if not dev.states.get("status"):
            dev.updateStateOnServer("status", "waiting")
        if not sensor_id:
            self.logger.warning(f'"{dev.name}" has no sensor selected')
            return
        if receiver == MAC_RECEIVER and not self.listen_mac:
            self.logger.error(f'"{dev.name}" is set to receive through the Indigo Server, but Listen with Indigo Server '
                              "is off in the plugin settings")
        self.logger.debug(f'Started "{dev.name}" for sensor {sensor_id}, receiver {self._receiver_name(receiver)}')

    def _start_temperature_device(self, dev):
        tank_id = _to_int(dev.pluginProps.get("tankDevice"), 0)
        self.temp_devices[dev.id] = {"tank": tank_id, "unit": dev.pluginProps.get("temperatureUnit", "F")}
        if not tank_id:
            self.logger.warning(f'"{dev.name}" has no tank sensor selected')
            return
        # Show the tank's last temperature right away
        try:
            tank = indigo.devices[tank_id]
        except KeyError:
            self.logger.warning(f'"{dev.name}": its tank sensor no longer exists')
            return
        if tank.states.get("lastSeen") and "temperatureC" in tank.states:
            self._update_temperature_device(dev.id, tank.states["temperatureC"])

    def deviceStopComm(self, dev):
        self.runtime.pop(dev.id, None)
        self.temp_devices.pop(dev.id, None)
        self.scanner_devices.discard(dev.id)
        self._scanner_written.pop(dev.id, None)
        if dev.id in self.proxies:
            self._stop_proxy(dev.id)

    def didDeviceCommPropertyChange(self, origDev, newDev):
        if newDev.deviceTypeId == PROXY_TYPE:
            # Only connection settings need a reconnect
            keys = ("host", "port", "encryptionKey")
            return any(origDev.pluginProps.get(k) != newDev.pluginProps.get(k) for k in keys)
        return super().didDeviceCommPropertyChange(origDev, newDev)

    def deviceUpdated(self, origDev, newDev):
        super().deviceUpdated(origDev, newDev)
        if newDev.deviceTypeId != PROXY_TYPE or newDev.pluginId != self.pluginId:
            return
        bridge = self.proxies.get(newDev.id)
        if bridge is not None:
            bridge.name = newDev.name

    def deviceDeleted(self, dev):
        super().deviceDeleted(dev)
        if dev.deviceTypeId == TANK_TYPE:
            UsageTracker(self._usage_path(dev.id)).delete()
        elif dev.deviceTypeId == PROXY_TYPE:
            # Tanks that listened through this proxy switch to the Indigo Server
            receiver = str(dev.id)
            for tank in indigo.devices.iter("self"):
                if tank.deviceTypeId == TANK_TYPE and tank.pluginProps.get("receiver") == receiver:
                    self._pending_receiver_fixes[tank.id] = (receiver, f"deleted:{dev.name}")
                    rt = self.runtime.get(tank.id)
                    if rt is not None:
                        rt["receiverMode"] = MAC_RECEIVER   # take readings right away
            if not any(why.startswith("deleted:") and old == receiver
                       for old, why in self._pending_receiver_fixes.values()):
                indigo.server.log(f'Bluetooth proxy "{dev.name}" was deleted. No tanks were using it',
                                  type=self.pluginDisplayName)

    def _usage_path(self, dev_id):
        if not self.data_dir:
            return None
        return os.path.join(self.data_dir, f"usage-{dev_id}.json")

    def _clean_proxy_props(self):
        """Remove read-only dialog text and old placement settings from proxy settings."""
        while self._pending_prop_cleanups:
            dev_id = self._pending_prop_cleanups.pop()
            try:
                dev = indigo.devices[dev_id]
                props = dev.pluginProps
                found = [field for field in PROXY_OLD_PROPS if field in props]
                if not found:
                    continue
                for field in found:
                    del props[field]
                dev.replacePluginPropsOnServer(props)   # doesn't reconnect: only host, port and key do
            except Exception:
                self.logger.exception(f"Error cleaning up settings for proxy device {dev_id}")

    def _apply_models(self):
        """Show "Mopeka Tank Sensor" and so on in Indigo's Model column, with no
        subtype in front of it (UI only; it doesn't change how the device works)."""
        while self._pending_models:
            dev_id = self._pending_models.pop()
            try:
                dev = indigo.devices[dev_id]
                model = DEVICE_MODELS.get(dev.deviceTypeId)
                if not model or (dev.model == model and not dev.subType):
                    continue
                dev.model = model
                dev.subType = ""
                dev.replaceOnServer()
            except Exception:
                self.logger.exception(f"Error setting the model name for device {dev_id}")

    def _apply_receiver_fixes(self):
        """Save Indigo Server as the receiver for tanks that lost theirs, and log why."""
        while self._pending_receiver_fixes:
            dev_id, (old, why) = self._pending_receiver_fixes.popitem()
            try:
                dev = indigo.devices[dev_id]
                props = dev.pluginProps
                if (props.get("receiver") or "") != old:
                    continue   # changed by the user in the meantime
                props["receiver"] = MAC_RECEIVER
                dev.replacePluginPropsOnServer(props)
                if why == "silent":
                    continue
                if why == "auto":
                    reason = "the Auto receiver setting was removed"
                elif why.startswith("deleted:"):
                    reason = f'Bluetooth proxy "{why[8:]}" was deleted'
                elif why == "missing":
                    reason = "the Bluetooth proxy it used no longer exists"
                else:
                    reason = "it had no receiver chosen"
                indigo.server.log(f'"{dev.name}": {reason}, so this tank now listens through the Indigo Server. '
                                  "To use a Bluetooth proxy, choose it as the Receiver in the device settings",
                                  type=self.pluginDisplayName)
                if not self.listen_mac:
                    self.logger.error(f'"{dev.name}" won\'t get readings until Listen with Indigo Server is turned '
                                      "on in the plugin settings, or a Bluetooth proxy is chosen as its Receiver")
            except Exception:
                self.logger.exception(f"Error updating the receiver for device {dev_id}")

    def _apply_migrations(self):
        """Save broadcast IDs for tank devices that still use an old Mac sensor ID."""
        while self._pending_migrations:
            dev_id, sensor_id = self._pending_migrations.popitem()
            try:
                dev = indigo.devices[dev_id]
                props = dev.pluginProps
                if props.get("sensorId") == sensor_id:
                    continue
                props["sensorId"] = sensor_id
                props["address"] = sensor_id
                dev.replacePluginPropsOnServer(props)
                self.logger.info(f'"{dev.name}" now identifies its sensor by broadcast ID {sensor_id}')
            except Exception:
                self.logger.exception(f"Error updating the sensor ID for device {dev_id}")

    ########################################
    # Bluetooth proxies
    ########################################

    def _start_proxy(self, dev):
        props = dev.pluginProps
        if any(field in props for field in PROXY_OLD_PROPS):
            self._pending_prop_cleanups.add(dev.id)   # saved by earlier versions
        self.proxy_runtime[dev.id] = {
            "written": None,
            "writeTime": 0.0,
            "wasConnected": False,
        }
        if not (props.get("host") or "").strip():
            self.logger.error(f'"{dev.name}" has no address. Enter the proxy\'s IP address or .local name')
            return
        if self._still_stopping("proxy", dev.id):
            # The previous connection must close first: a proxy sends its
            # broadcasts to only one connection at a time
            self._pending_proxy_starts.add(dev.id)
            return
        self._connect_proxy(dev)

    def _connect_proxy(self, dev):
        props = dev.pluginProps
        bridge = pb.ProxyBridge(logging.getLogger("Plugin.proxy"), dev.id, dev.name, (props.get("host") or "").strip(),
                                _to_int(props.get("port"), pb.DEFAULT_PORT), props.get("encryptionKey", ""))
        self.proxies[dev.id] = bridge
        bridge.start()

    def _stop_proxy(self, dev_id):
        """Ask a proxy connection to close without waiting for it."""
        bridge = self.proxies.pop(dev_id, None)
        self.proxy_runtime.pop(dev_id, None)
        self._pending_proxy_starts.discard(dev_id)
        if bridge is not None:
            self._retire(bridge, "proxy", dev_id)


    def _proxy_exists(self, receiver):
        try:
            return indigo.devices[int(receiver)].deviceTypeId == PROXY_TYPE
        except (KeyError, ValueError, TypeError):
            return False

    def _receiver_name(self, receiver):
        if receiver in (None, ""):
            return ""
        if receiver == MAC_RECEIVER:
            return "Indigo Server"
        try:
            bridge = self.proxies.get(int(receiver))
            if bridge is not None:
                return bridge.name
            return indigo.devices[int(receiver)].name
        except (KeyError, ValueError, TypeError):
            return f"Proxy {receiver}"

    def _proxy_tanks(self, dev_id):
        """[(tank device name, broadcast ID)] for the tanks whose Receiver is this proxy."""
        receiver = str(dev_id)
        tanks = []
        for tank_id, rt in list(self.runtime.items()):
            if rt["receiverMode"] == receiver and md.is_sensor_id(rt["sensorId"]):
                try:
                    name = indigo.devices[tank_id].name
                except KeyError:
                    continue
                tanks.append((name, rt["sensorId"]))
        return sorted(tanks)

    def _update_proxy_devices(self, now):
        for dev_id, prt in list(self.proxy_runtime.items()):
            bridge = self.proxies.get(dev_id)
            status = bridge.status if bridge is not None else pb.STOPPED
            linked = status in (pb.CONNECTED, pb.NO_ADVERTS)
            tank_count = len(self._proxy_tanks(dev_id))
            heard_count = sum(
                1 for info in list(self.discovered.values())
                if (rec := info["receivers"].get(str(dev_id))) and now - rec["time"] < RECEIVER_FRESH_SECONDS)
            wifi = bridge.wifi_rssi if bridge is not None and linked else None

            # The dot shows whether the plugin (on the Indigo Server) has a live
            # connection to the proxy. The text shows the proxy's Wi-Fi signal.
            # How well each sensor is heard is shown on that sensor's tank device.
            if linked:
                icon = indigo.kStateImageSel.SensorOn         # green: connected
            elif status == pb.CONNECTING:
                icon = indigo.kStateImageSel.SensorOff        # gray: connecting
            else:
                icon = indigo.kStateImageSel.SensorTripped    # red: can't reach it
            if status == pb.CONNECTED and wifi is not None:
                ui = f"Wi-Fi {_signal_strength(wifi)}"
            else:
                ui = PROXY_STATUS_TEXT.get(status, status)

            info = bridge.info if bridge is not None else {}
            key = (status, heard_count, tank_count, wifi, info.get("esphomeVersion"),
                   bridge.reconnects if bridge else 0)
            if key == prt["written"] and now - prt["writeTime"] < PROXY_REFRESH_SECONDS:
                continue
            states = [
                {"key": "connectionStatus", "value": status},
                {"key": "tanksUsingProxy", "value": tank_count},
                {"key": "sensorValue", "value": wifi if wifi is not None else NO_SIGNAL, "uiValue": ui},
                {"key": "proxyName", "value": info.get("name", "") or ""},
                {"key": "esphomeVersion", "value": info.get("esphomeVersion", "") or ""},
                {"key": "proxyMac", "value": info.get("mac", "") or ""},
                {"key": "sensorsHeard", "value": heard_count},
                {"key": "reconnects", "value": bridge.reconnects if bridge else 0},
                {"key": "wifiRssi", "value": wifi if wifi is not None else NO_SIGNAL},
                {"key": "wifiSignal", "value": _signal_strength(wifi) or "none"},
            ]
            if bridge is not None and bridge.last_advert:
                states.append({"key": "lastBroadcast", "value": _timestamp(bridge.last_advert)})
            if bridge is not None and bridge.last_connected:
                states.append({"key": "lastConnected", "value": _timestamp(bridge.last_connected)})
            try:
                dev = indigo.devices[dev_id]
                dev.updateStatesOnServer(states)
                dev.updateStateImageOnServer(icon)
                prt["written"] = key
                prt["writeTime"] = now
            except Exception:
                self.logger.exception(f"Error updating Bluetooth proxy device {dev_id}")
                continue

            if linked and not prt["wasConnected"]:
                if prt.get("everConnected"):
                    self._fire_event("proxyConnected", dev_id)
                prt["everConnected"] = True
            elif not linked and prt["wasConnected"]:
                self._fire_event("proxyDisconnected", dev_id)
            prt["wasConnected"] = linked

    ########################################
    # Triggers (plugin events)
    ########################################

    def triggerStartProcessing(self, trigger):
        self.triggers[trigger.id] = trigger

    def triggerStopProcessing(self, trigger):
        self.triggers.pop(trigger.id, None)

    def _fire_event(self, event_id, dev_id):
        for trigger in list(self.triggers.values()):
            if trigger.pluginTypeId != event_id:
                continue
            target = trigger.pluginProps.get("deviceId", "any")
            if target in ("any", str(dev_id)):
                try:
                    indigo.trigger.execute(trigger)
                except Exception:
                    self.logger.exception(f"Error running trigger {trigger.name}")

    ########################################
    # Config UI lists and callbacks
    ########################################

    def _receivers_text(self, info, now, only=None):
        parts = []
        for receiver, rec in sorted(info["receivers"].items(),
                                    key=lambda kv: kv[1]["rssi"] if kv[1]["rssi"] is not None else -999,
                                    reverse=True):
            if now - rec["time"] > RECEIVER_FRESH_SECONDS or (only is not None and receiver != only):
                continue
            rssi = f'{rec["rssi"]} dBm' if rec["rssi"] is not None else "no RSSI"
            parts.append(f"{self._receiver_name(receiver)} {rssi}")
        return ", ".join(parts)

    @staticmethod
    def _best_rssi(info, now):
        values = [rec["rssi"] for rec in info["receivers"].values()
                  if rec["rssi"] is not None and now - rec["time"] < RECEIVER_FRESH_SECONDS]
        return max(values) if values else -999

    def discoveredSensorList(self, filter="", valuesDict=None, typeId="", targetId=0):
        """Sensors for the tank device's Sensor menu. With Auto, every sensor any
        receiver hears; with a specific receiver, only what that receiver hears."""
        values = valuesDict or {}
        receiver = values.get("receiver") or MAC_RECEIVER
        if receiver in (NONE_ID, OLD_AUTO_RECEIVER):
            receiver = MAC_RECEIVER
        only = receiver
        current = values.get("sensorId", "")
        in_use = {}
        for dev in indigo.devices.iter("self"):
            sid = dev.pluginProps.get("sensorId", "")
            if dev.deviceTypeId == TANK_TYPE and sid and dev.id != targetId:
                in_use[sid] = dev.name
        items = []
        now = time.time()
        # Config UI callbacks run on a different thread than broadcast processing,
        # so work on a snapshot
        discovered = dict(self.discovered)

        def strength(info):
            rec = info["receivers"].get(only)
            return rec["rssi"] if rec and rec["rssi"] is not None else -999

        def heard_by_choice(info):
            rec = info["receivers"].get(only)
            return rec is not None and now - rec["time"] < RECEIVER_FRESH_SECONDS

        listed = set()
        for sid, info in sorted(discovered.items(), key=lambda kv: strength(kv[1]), reverse=True):
            if not heard_by_choice(info):
                continue
            age = int(now - info["time"])
            heard = self._receivers_text(info, now, only=only) or "not heard recently"
            label = f'{info["model"]} {sid}  {heard}  seen {age}s ago'
            if info.get("syncTime") and now - info["syncTime"] < SYNC_FLAG_SECONDS:
                label += f'  (SYNC pressed {int(now - info["syncTime"])}s ago)'
            if sid in in_use:
                label += f'  (used by {in_use[sid]})'
            items.append((sid, label))
            listed.add(sid)
        # Keep the device's current sensor in the list, so saving never clears it
        if current and current != NONE_ID and current not in listed:
            items.insert(0, (current, f"Configured sensor {current} (not heard by {self._receiver_name(only)} yet)"))
        if not items:
            items.append((NONE_ID, f"No sensors heard by {self._receiver_name(only)} yet"))
        return items

    def receiverList(self, filter="", valuesDict=None, typeId="", targetId=0):
        items = [(MAC_RECEIVER, "Indigo Server" if self.listen_mac else "Indigo Server (Listen with Indigo Server is off)")]
        for dev in indigo.devices.iter("self"):
            if dev.deviceTypeId == PROXY_TYPE:
                items.append((str(dev.id), dev.name))
        return items

    def tankPresetList(self, filter="", valuesDict=None, typeId="", targetId=0):
        region = (valuesDict or {}).get("region", "na")
        items = []
        for pid, (name, preset_region, _shape, _h, _c) in md.TANK_PRESETS.items():
            if preset_region == "custom" or region == "all" or preset_region == region:
                items.append((pid, name))
        return items

    def tankDeviceList(self, filter="", valuesDict=None, typeId="", targetId=0):
        items = [(str(dev.id), dev.name) for dev in indigo.devices.iter("self") if dev.deviceTypeId == TANK_TYPE]
        if filter == "withAny":
            items.insert(0, ("any", "Any Mopeka tank sensor"))
        if not items:
            items.append((NONE_ID, "Create a Mopeka Tank Sensor first"))
        return items

    def proxyDeviceList(self, filter="", valuesDict=None, typeId="", targetId=0):
        items = [(str(dev.id), dev.name) for dev in indigo.devices.iter("self") if dev.deviceTypeId == PROXY_TYPE]
        if filter == "withAny":
            items.insert(0, ("any", "Any Bluetooth proxy"))
        if not items:
            items.append((NONE_ID, "Create a Mopeka Bluetooth Proxy first"))
        return items

    def refreshSensorList(self, valuesDict, typeId="", devId=0):
        return valuesDict

    def checkSignal(self, valuesDict, typeId="", devId=0):
        """Fill the read-only status fields in the proxy's config dialog."""
        bridge = self.proxies.get(devId)
        if not devId or devId not in self.proxy_runtime:
            valuesDict["statusText"] = "Save the proxy first, then open its settings again"
            valuesDict["wifiText"] = ""
            return valuesDict
        status = bridge.status if bridge is not None else pb.STOPPED
        text = PROXY_STATUS_TEXT.get(status, status)
        if bridge is not None and bridge.info.get("esphomeVersion"):
            text += f' (ESPHome {bridge.info["esphomeVersion"]})'
        valuesDict["statusText"] = text
        wifi = bridge.wifi_rssi if bridge is not None and status in (pb.CONNECTED, pb.NO_ADVERTS) else None
        valuesDict["wifiText"] = (f"{wifi} dBm ({_signal_strength(wifi)})" if wifi is not None
                                  else "not reported by this proxy's firmware")
        return valuesDict

    def proxyTankList(self, filter="", valuesDict=None, typeId="", targetId=0):
        """The tanks whose Receiver is this proxy, one per row (display only)."""
        if not targetId:
            return [(NONE_ID, "Save the proxy first")]
        receiver = str(targetId)
        items = [(str(tank_id), indigo.devices[tank_id].name)
                 for tank_id, rt in list(self.runtime.items())
                 if rt["receiverMode"] == receiver and tank_id in indigo.devices]
        items.sort(key=lambda item: item[1].lower())
        return items or [(NONE_ID, "None yet. Set a tank's Receiver to this proxy")]

    def closedDeviceConfigUi(self, valuesDict, userCancelled, typeId, devId):
        # Indigo saves every text field in the dialog, even ones removed during
        # validation, so the read-only signal text is removed after the save
        if typeId == PROXY_TYPE and not userCancelled and devId:
            self._pending_prop_cleanups.add(devId)

    def getDeviceConfigUiValues(self, pluginProps, typeId, devId):
        values, errors = super().getDeviceConfigUiValues(pluginProps, typeId, devId)
        if typeId == PROXY_TYPE:
            values = self.checkSignal(values, typeId, devId)
        return values, errors

    def validateDeviceConfigUi(self, valuesDict, typeId, devId):
        errors = indigo.Dict()
        if typeId == SCANNER_TYPE:
            valuesDict["SupportsOnState"] = True
            valuesDict["SupportsSensorValue"] = False
            valuesDict["SupportsStatusRequest"] = False
            valuesDict["AllowOnStateChange"] = False
            return True, valuesDict
        if typeId == TEMP_TYPE:
            if valuesDict.get("tankDevice", "") in ("", NONE_ID):
                errors["tankDevice"] = "Select the Mopeka tank sensor to take the temperature from"
            if len(errors):
                return False, valuesDict, errors
            valuesDict["SupportsSensorValue"] = True
            valuesDict["SupportsOnState"] = False
            valuesDict["SupportsStatusRequest"] = False
            return True, valuesDict
        if typeId == PROXY_TYPE:
            return self._validate_proxy(valuesDict, devId)

        sid = valuesDict.get("sensorId", "")
        if sid == NONE_ID:
            sid = ""
        if sid and not md.is_sensor_id(sid):
            # An old Mac sensor ID: use the broadcast ID if it's known
            address = valuesDict.get("address", "")
            mapped = self.legacy_ids.get(sid) or (address.upper() if md.is_sensor_id(address) else "")
            if mapped:
                sid = mapped
                valuesDict["sensorId"] = sid
        if not sid:
            errors["sensorId"] = "Select a sensor. If it's missing, press SYNC on the sensor (before mounting it) and refresh the list"
        receiver = valuesDict.get("receiver") or MAC_RECEIVER
        if receiver in (NONE_ID, OLD_AUTO_RECEIVER):
            receiver = MAC_RECEIVER
        valuesDict["receiver"] = receiver
        if receiver == MAC_RECEIVER and not self.listen_mac:
            errors["receiver"] = "Listen with Indigo Server is off in the plugin settings. Choose a Bluetooth proxy"
        elif receiver != MAC_RECEIVER and not self._proxy_exists(receiver):
            errors["receiver"] = "That Bluetooth proxy no longer exists"
        if valuesDict.get("tankPreset") in md.CUSTOM_PRESETS:
            if _to_float(valuesDict.get("customHeightMm"), 0.0) <= 0:
                errors["customHeightMm"] = "Enter a height or diameter greater than 0"
            if _to_float(valuesDict.get("customCapacityLb"), -1.0) < 0:
                errors["customCapacityLb"] = "Enter a capacity of 0 or more"
        if _to_float(valuesDict.get("smoothingMinutes"), -1.0) < 0:
            errors["smoothingMinutes"] = "Enter 0 or more minutes"
        if _to_float(valuesDict.get("writeInterval"), -1.0) < 0:
            errors["writeInterval"] = "Enter 0 or more seconds"
        if _to_float(valuesDict.get("offlineMinutes"), 0.0) < 1:
            errors["offlineMinutes"] = "Enter at least 1 minute"
        if len(errors):
            return False, valuesDict, errors

        if md.is_sensor_id(sid):
            valuesDict["address"] = sid
        valuesDict["receiver"] = receiver
        valuesDict["SupportsSensorValue"] = True
        valuesDict["SupportsOnState"] = False
        valuesDict["SupportsStatusRequest"] = False
        valuesDict["SupportsBatteryLevel"] = True
        return True, valuesDict

    def _validate_proxy(self, valuesDict, devId=0):
        errors = indigo.Dict()
        host = (valuesDict.get("host") or "").strip()
        if not host or " " in host:
            errors["host"] = "Enter the proxy's IP address or .local name"
        else:
            # A proxy sends its Bluetooth broadcasts to one connection at a time,
            # so two devices for the same proxy would fight over it
            for dev in indigo.devices.iter("self"):
                if (dev.deviceTypeId == PROXY_TYPE and dev.id != devId
                        and (dev.pluginProps.get("host") or "").strip().lower().rstrip(".") == host.lower().rstrip(".")):
                    errors["host"] = f'"{dev.name}" already uses this proxy'
                    break
        port = str(valuesDict.get("port", pb.DEFAULT_PORT)).strip() or str(pb.DEFAULT_PORT)
        if not port.isdigit() or not 0 < int(port) < 65536:
            errors["port"] = "Enter a port number (normally 6053)"
        key = (valuesDict.get("encryptionKey") or "").strip()
        if key and not _valid_key(key):
            errors["encryptionKey"] = ("That isn't an ESPHome encryption key. Copy the key from the api: section "
                                       "in ESPHome Device Builder, or leave it blank if the proxy has none")
        if len(errors):
            return False, valuesDict, errors
        for field in PROXY_OLD_PROPS:
            if field in valuesDict:
                del valuesDict[field]
        valuesDict["host"] = host
        valuesDict["port"] = port
        valuesDict["encryptionKey"] = key
        valuesDict["address"] = host
        valuesDict["SupportsSensorValue"] = True
        valuesDict["SupportsOnState"] = False
        valuesDict["SupportsStatusRequest"] = False
        return True, valuesDict

    ########################################
    # Actions
    ########################################

    def resetUsageHistory(self, action, dev=None, callerWaitingForResult=None):
        self._reset_usage(dev.id if dev is not None else action.deviceId)

    def resetAllUsageHistory(self, action=None, dev=None, callerWaitingForResult=None):
        self._reset_all_usage()

    def menuResetUsageHistory(self, valuesDict=None, typeId=""):
        self._reset_all_usage()
        return True

    def _reset_all_usage(self):
        tank_ids = [d.id for d in indigo.devices.iter("self") if d.deviceTypeId == TANK_TYPE]
        if not tank_ids:
            self._menu_log("No Mopeka tank sensors to reset")
            return
        for dev_id in tank_ids:
            try:
                self._reset_usage(dev_id)
            except Exception:
                self.logger.exception(f"Error resetting usage history for device {dev_id}")
        self._menu_log(f"Usage history reset for {len(tank_ids)} Mopeka tank sensor(s)")

    def _reset_usage(self, dev_id):
        """Clear one tank's usage history. Shared by the action and the menu item."""
        try:
            dev = indigo.devices[dev_id]
        except KeyError:
            self.logger.error(f"Reset Usage History: device {dev_id} not found")
            return
        if dev.deviceTypeId != TANK_TYPE:
            self.logger.error(f'Reset Usage History only works on Mopeka Tank Sensor devices, not "{dev.name}"')
            return
        rt = self.runtime.get(dev_id)
        if rt is not None:
            rt["usage"].delete()
        else:
            UsageTracker(self._usage_path(dev_id)).delete()
        # Show the reset right away without clearing an offline error
        dev.updateStateOnServer("daysRemainingStatus", "collecting", clearErrorState=False)
        dev.updateStateOnServer("daysRemaining", -1, uiValue="n/a", clearErrorState=False)
        dev.updateStateOnServer("usagePerDay", 0.0, uiValue="n/a", clearErrorState=False)
        self._menu_log(f'Usage history reset for "{dev.name}"')

    ########################################
    # Menu items
    ########################################

    def _menu_log(self, message):
        # Menu output was asked for, so it bypasses the logging level filter
        indigo.server.log(message, type=self.pluginDisplayName)

    def menuLogDiscovered(self):
        discovered = dict(self.discovered)
        if not discovered:
            self._menu_log("No Mopeka sensors heard since the plugin started")
            return
        now = time.time()
        for sid, info in discovered.items():
            level = info["levelMm"] if info["levelMm"] is not None else "n/a"
            heard = self._receivers_text(info, now) or "not heard recently"
            self._menu_log(
                f'{info["model"]} {sid}  heard by {heard}  level {level} mm  '
                f'quality {info["quality"]}  seen {int(now - info["time"])}s ago'
            )

    def menuLogBluetoothStatus(self):
        scanner = self.scanner
        if self.listen_mac:
            status = scanner.status if scanner else "not running"
        else:
            status = "off (Listen with Indigo Server is off)"
        self._menu_log(f"Indigo Server: {status}")
        for dev_id, bridge in list(self.proxies.items()):
            text = PROXY_STATUS_TEXT.get(bridge.status, bridge.status)
            version = bridge.info.get("esphomeVersion")
            self._menu_log(f'Proxy "{bridge.name}" ({bridge.host}): {text}'
                           + (f", ESPHome {version}" if version else ""))
        self._menu_log(f"Sensors heard: {len(self.discovered)}")

    def menuRestartScanner(self):
        if self.listen_mac:
            scanner = self.scanner
            if scanner is not None and scanner.building:
                self._menu_log("Mopeka Helper is still being built; try again when the build finishes")
            else:
                # The processing loop starts it again once the old one has stopped
                self._menu_log("Restarting Bluetooth scanner on the Indigo Server")
                self._stop_scanner()
        for dev_id in list(self.proxies):
            try:
                dev = indigo.devices[dev_id]
            except KeyError:
                continue
            self._menu_log(f'Reconnecting Bluetooth proxy "{dev.name}"')
            self._stop_proxy(dev_id)
            self._start_proxy(dev)

    ########################################
    # Broadcast processing
    ########################################

    def _drain_adverts(self):
        sources = []
        scanner = self.scanner
        if scanner is not None:
            sources.append((MAC_RECEIVER, scanner.adverts))
        for dev_id, bridge in list(self.proxies.items()):
            sources.append((str(dev_id), bridge.adverts))
        for receiver, q in sources:
            for _ in range(MAX_ADVERTS_PER_PASS):
                try:
                    adv = q.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._handle_advert(receiver, adv)
                except Exception:
                    self.logger.exception("Error handling a Mopeka broadcast")

    def _handle_advert(self, receiver, adv):
        decoded = md.decode(adv["payload"])
        if decoded is None:
            return
        sid = decoded["macSuffix"]
        now = adv["time"]
        rssi = adv["rssi"]
        mac_id = adv.get("id") if receiver == MAC_RECEIVER else None
        if mac_id and (mac_id in self.legacy_ids or len(self.legacy_ids) < MAX_LEGACY_IDS):
            self.legacy_ids[mac_id] = sid
        if self.log_adverts:
            self.logger.debug(f"Broadcast {sid} via {self._receiver_name(receiver)} RSSI {rssi}: {decoded}")

        previous = self.discovered.get(sid)
        if previous is None:
            self._make_room_for_sensor(now)
            self._log_new_sensor(now, f'Heard {decoded["modelName"]} {sid} via '
                                      f'{self._receiver_name(receiver)} (RSSI {rssi})')
        receivers = dict(previous["receivers"]) if previous else {}
        old = receivers.get(receiver)
        receivers[receiver] = {"rssi": rssi if rssi is not None else (old["rssi"] if old else None), "time": now}
        self.discovered[sid] = {
            "model": decoded["modelName"],
            "macSuffix": sid,
            "time": now,
            "levelMm": decoded["levelMm"],
            "quality": decoded["quality"],
            # The SYNC bit is only set while the button is pressed, so remember
            # when it was last seen
            "syncTime": now if decoded["buttonPressed"] else (previous or {}).get("syncTime"),
            "receivers": receivers,
        }

        for dev_id, rt in list(self.runtime.items()):
            if rt["sensorId"] != sid:
                if not (mac_id and rt["legacyId"] == mac_id):
                    continue
                rt["sensorId"] = sid
                rt["legacyId"] = None
                self._pending_migrations[dev_id] = sid
            if receiver != rt["receiverMode"]:
                continue   # heard by a receiver this tank isn't set to use
            try:
                self._process(dev_id, rt, receiver, adv, decoded)
            except Exception:
                self.logger.exception(f"Error updating device {dev_id}")

    def _assigned_sensors(self):
        return {rt["sensorId"] for rt in list(self.runtime.values())}

    def _make_room_for_sensor(self, now):
        """Drop the longest-unheard sensor no device uses once the limit is reached."""
        assigned = self._assigned_sensors()
        unassigned = [(info["time"], s) for s, info in list(self.discovered.items()) if s not in assigned]
        if len(unassigned) < MAX_UNASSIGNED_SENSORS:
            return
        _t, oldest = min(unassigned)
        self.discovered.pop(oldest, None)

    def _log_new_sensor(self, now, message):
        self._new_sensor_logs = [t for t in self._new_sensor_logs if now - t < 3600]
        if len(self._new_sensor_logs) < NEW_SENSOR_LOG_LIMIT:
            self._new_sensor_logs.append(now)
            self._new_sensor_log_muted = False
            self.logger.info(message)
        elif not self._new_sensor_log_muted:
            self._new_sensor_log_muted = True
            self.logger.warning(f"Heard more than {NEW_SENSOR_LOG_LIMIT} new Mopeka sensors in the last hour; "
                                "not logging more for now. Something nearby may be sending fake Mopeka broadcasts")

    def _process(self, dev_id, rt, receiver, adv, decoded):
        now = adv["time"]

        if rt["lastRx"] is not None:
            delta = now - rt["lastRx"]
            if 0 < delta < rt["offlineSeconds"]:
                rt["interval"] = delta if rt["interval"] is None else md.ema(rt["interval"], delta, 1, 10)
        rt["lastRx"] = now
        rt["receiver"] = receiver
        was_offline = rt["offline"]

        quality = decoded["quality"]
        threshold = rt["threshold"]
        mode = rt["qualityMode"]
        depth = decoded["levelMm"]
        good = depth is not None and quality >= threshold

        if mode == "lock":
            if not good:
                rt["locked"] = True
            elif rt["locked"] and quality >= min(threshold + 1, 3):
                rt["locked"] = False

        locked = mode == "lock" and rt["locked"]

        if good and not locked:
            if rt["smoothing"] and rt["tau"] > 0 and rt["emaMm"] is not None:
                snap = rt["height"] > 0 and abs(depth - rt["emaMm"]) > SNAP_FRACTION * rt["height"]
                if snap:
                    rt["emaMm"] = float(depth)
                else:
                    rt["emaMm"] = md.ema(rt["emaMm"], depth, now - rt["emaTime"], rt["tau"])
            else:
                rt["emaMm"] = float(depth)
            rt["emaTime"] = now
            rt["lastGoodMm"] = rt["emaMm"] if rt["smoothing"] else float(depth)

        moved = rt["movement"].update(now, decoded["accelX"], decoded["accelY"])
        sync = decoded["buttonPressed"]

        if mode == "drop" and not good:
            if was_offline:
                self._set_online(dev_id, rt)
            return

        if locked:
            status = "locked"
        elif good:
            status = "ok"
        else:
            status = "lowQuality"

        switched = receiver != rt["lastReceiver"]
        changed = (status != rt["lastStatus"] or moved != rt["lastMoved"] or sync != rt["lastSync"]
                   or switched)
        due = (now - rt["lastWrite"]) >= rt["writeInterval"]
        if not (due or was_offline or changed):
            return

        dev = indigo.devices[dev_id]
        states = self._build_states(rt, adv, decoded, status, locked, moved, sync)
        dev.updateStatesOnServer(states)
        if switched and rt["lastReceiver"] is not None:
            self.logger.info(f'"{dev.name}" now receiving through {self._receiver_name(receiver)}'
                             + (f' (RSSI {adv["rssi"]})' if adv["rssi"] is not None else ""))
        if moved and not rt["lastMoved"]:
            self.logger.warning(f'"{dev.name}" sensor moved or tilted')
        if rt.pop("refilled", False):
            pct_now = next((st["value"] for st in states if st["key"] == "levelPercent"), None)
            self.logger.info(f'"{dev.name}" refilled or swapped: now {pct_now}%')
            self._fire_event("tankRefilled", dev_id)
        rt["lastWrite"] = now
        rt["lastStatus"] = status
        rt["lastMoved"] = moved
        rt["lastSync"] = sync
        rt["lastReceiver"] = receiver
        self._update_linked_temperature(dev_id, decoded["temperatureC"])
        if was_offline:
            self._set_online(dev_id, rt, dev)

    def _build_states(self, rt, adv, decoded, status, locked, moved, sync):
        temp, temp_ui = _format_temperature(decoded["temperatureC"], rt["temperatureUnit"])

        states = [
            {"key": "temperature", "value": temp, "uiValue": temp_ui},
            {"key": "temperatureC", "value": decoded["temperatureC"]},
            {"key": "battery", "value": decoded["batteryPercent"], "uiValue": f'{decoded["batteryPercent"]}%'},
            {"key": "batteryLevel", "value": decoded["batteryPercent"]},
            {"key": "batteryVoltage", "value": decoded["batteryVoltage"], "uiValue": f'{decoded["batteryVoltage"]:.2f} V'},
            {"key": "readQuality", "value": decoded["quality"]},
            {"key": "model", "value": decoded["modelName"]},
            {"key": "lastSeen", "value": _timestamp(adv["time"])},
            {"key": "status", "value": status},
            {"key": "positionX", "value": decoded["accelX"]},
            {"key": "positionY", "value": decoded["accelY"]},
            {"key": "moved", "value": moved},
            {"key": "syncPressed", "value": sync},
            {"key": "receivedBy", "value": self._receiver_name(rt["receiver"])},
        ]
        # No RSSI for this broadcast: leave the previous rssi and signalStrength
        if adv["rssi"] is not None:
            states.append({"key": "rssi", "value": int(adv["rssi"])})
            states.append({"key": "signalStrength", "value": _signal_strength(adv["rssi"])})
        if rt["interval"] is not None:
            states.append({"key": "broadcastInterval", "value": round(rt["interval"], 1),
                           "uiValue": f'{rt["interval"]:.1f} s'})

        values = None
        if locked:
            values = {"percent": 0, "pounds": 0.0}
            states.append({"key": "levelPercent", "value": 0, "uiValue": "0%"})
            states.append({"key": "poundsRemaining", "value": 0.0, "uiValue": "0.0 lb"})
        elif status == "ok" and rt["lastGoodMm"] is not None:
            mm = rt["lastGoodMm"]
            pct = md.percent_full(mm, rt["shape"], rt["height"])
            pct_int = int(round(pct))
            pounds = round(pct / 100.0 * rt["capacity"], 1)
            values = {"percent": pct_int, "pounds": pounds, "mm": int(round(mm)),
                      "cm": round(mm / 10.0, 1), "inches": round(mm / 25.4, 2)}
            states.extend([
                {"key": "levelPercent", "value": pct_int, "uiValue": f"{pct_int}%"},
                {"key": "poundsRemaining", "value": pounds, "uiValue": f"{pounds:.1f} lb"},
                {"key": "levelMm", "value": values["mm"], "uiValue": f'{values["mm"]} mm'},
                {"key": "levelCm", "value": values["cm"], "uiValue": f'{values["cm"]:.1f} cm'},
                {"key": "levelInches", "value": values["inches"], "uiValue": f'{values["inches"]:.2f} in'},
            ])
            states.extend(self._usage_states(rt, adv["time"], pct))

        if values is not None:
            unit = rt["displayUnit"]
            fmt = {
                "percent": lambda v: f"{v}%",
                "pounds": lambda v: f"{v:.1f} lb",
                "inches": lambda v: f"{v:.2f} in",
                "cm": lambda v: f"{v:.1f} cm",
                "mm": lambda v: f"{v} mm",
            }
            if unit in values:
                states.append({"key": "sensorValue", "value": values[unit], "uiValue": fmt[unit](values[unit])})
        return states

    def _usage_states(self, rt, when, pct):
        tracker = rt["usage"]
        tracker.add(when, pct)
        if tracker.refilled:
            rt["refilled"] = True
        status, pct_per_day, days = tracker.estimate(pct)
        states = [{"key": "daysRemainingStatus", "value": status}]
        if pct_per_day is None:
            states.append({"key": "usagePerDay", "value": 0.0, "uiValue": "n/a"})
        else:
            lb_per_day = round(pct_per_day / 100.0 * rt["capacity"], 2)
            states.append({"key": "usagePerDay", "value": lb_per_day, "uiValue": f"{lb_per_day:.2f} lb/day"})
        if days is None:
            states.append({"key": "daysRemaining", "value": -1, "uiValue": "n/a"})
        else:
            days_int = int(days)
            states.append({"key": "daysRemaining", "value": days_int, "uiValue": f"{days_int} days"})
        return states

    ########################################
    # Temperature devices
    ########################################

    def _update_linked_temperature(self, tank_id, temp_c):
        for temp_id, info in list(self.temp_devices.items()):
            if info["tank"] == tank_id:
                self._update_temperature_device(temp_id, temp_c)

    def _update_temperature_device(self, temp_id, temp_c):
        info = self.temp_devices.get(temp_id)
        if info is None:
            return
        try:
            dev = indigo.devices[temp_id]
            value, ui = _format_temperature(temp_c, info["unit"])
            dev.updateStateOnServer("sensorValue", value, uiValue=ui, decimalPlaces=1)
            dev.updateStateImageOnServer(indigo.kStateImageSel.TemperatureSensor)
        except Exception:
            self.logger.exception(f"Error updating temperature device {temp_id}")

    def _set_linked_error(self, tank_id, error):
        for temp_id, info in list(self.temp_devices.items()):
            if info["tank"] == tank_id:
                try:
                    indigo.devices[temp_id].setErrorStateOnServer(error)
                except Exception:
                    pass

    ########################################
    # Bluetooth scanner devices (Indigo Server)
    ########################################

    def _update_scanner_devices(self, now):
        if not self.scanner_devices:
            return
        if not self.listen_mac:
            status = "disabled"
        else:
            scanner = self.scanner
            raw = scanner.status if scanner else "stopped"
            status = SCANNER_STATUS.get(raw, "error")
        mac_times = [info["receivers"][MAC_RECEIVER]["time"] for info in list(self.discovered.values())
                     if MAC_RECEIVER in info["receivers"]]
        last_rx = max(mac_times, default=None)
        heard = sum(1 for t in mac_times if now - t < RECEIVER_FRESH_SECONDS)
        for dev_id in list(self.scanner_devices):
            written = self._scanner_written.get(dev_id)
            if written and written[0] == status and now - written[1] < SCANNER_REFRESH_SECONDS:
                continue
            states = [
                {"key": "onOffState", "value": status == "scanning"},
                {"key": "scannerStatus", "value": status},
                {"key": "sensorsHeard", "value": heard},
                {"key": "restarts", "value": self.helper_stats.get("restarts", 0)},
            ]
            if last_rx:
                states.append({"key": "lastBroadcast", "value": _timestamp(last_rx)})
            if self.helper_stats.get("lastRestart"):
                states.append({"key": "lastRestart", "value": _timestamp(self.helper_stats["lastRestart"])})
            try:
                dev = indigo.devices[dev_id]
                dev.updateStatesOnServer(states)
                self._scanner_written[dev_id] = (status, now)
            except Exception:
                self.logger.exception(f"Error updating scanner device {dev_id}")

    ########################################
    # Offline handling
    ########################################

    def _set_online(self, dev_id, rt, dev=None):
        rt["offline"] = False
        try:
            if dev is None:
                dev = indigo.devices[dev_id]
                dev.setErrorStateOnServer(None)
            self._set_linked_error(dev_id, None)
            self.logger.info(f'"{dev.name}" is back online')
        except Exception:
            self.logger.exception(f"Error marking device {dev_id} online")
        self._fire_event("sensorOnline", dev_id)

    def _check_offline(self, now):
        # Forget sensors that aren't assigned to a device and haven't been heard
        # for an hour, so a neighbor's sensor doesn't linger in the lists
        assigned = self._assigned_sensors()
        for sid in [s for s, info in list(self.discovered.items())
                    if s not in assigned and now - info["time"] > DISCOVERED_TTL]:
            self.discovered.pop(sid, None)

        for dev_id, rt in list(self.runtime.items()):
            if rt["offline"] or not (rt["sensorId"] or rt["legacyId"]):
                continue
            last = rt["lastRx"]
            if last is None:
                # Not heard since start: give the receivers a full timeout before
                # flagging, counted from the later of device start and last broadcast
                last = max(rt["started"], rt["lastSeenState"] or 0.0)
            if now - last > rt["offlineSeconds"]:
                rt["offline"] = True
                try:
                    dev = indigo.devices[dev_id]
                    dev.setErrorStateOnServer("offline")
                    self._set_linked_error(dev_id, "offline")
                    self.logger.warning(
                        f'"{dev.name}" offline: no broadcast for {int((now - last) / 60)} minutes')
                except Exception:
                    self.logger.exception(f"Error marking device {dev_id} offline")
                self._fire_event("sensorOffline", dev_id)
