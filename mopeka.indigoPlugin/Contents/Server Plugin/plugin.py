"""Mopeka Indigo plugin.

Reads Mopeka Pro tank sensors over Bluetooth LE on the Indigo Mac and exposes
each sensor as an Indigo sensor device, with an optional companion temperature
device.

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
from helper_bridge import HelperBridge
from tank_tracking import MovementDetector, UsageTracker

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
OFFLINE_CHECK_SECONDS = 15
MAX_ADVERTS_PER_PASS = 500
SNAP_FRACTION = 0.10  # smoothing snaps when depth jumps more than 10% of tank height

TANK_TYPE = "mopekaTank"
TEMP_TYPE = "mopekaTemperature"
SCANNER_TYPE = "mopekaScanner"
SCANNER_UPDATE_SECONDS = 5
DISCOVERED_TTL = 3600
DEFAULT_HISTORY_DAYS = 90
SCANNER_REFRESH_SECONDS = 60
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


class Plugin(indigo.PluginBase):

    def __init__(self, pluginId, pluginDisplayName, pluginVersion, pluginPrefs, **kwargs):
        super().__init__(pluginId, pluginDisplayName, pluginVersion, pluginPrefs, **kwargs)
        self.log_level = pluginPrefs.get("logLevel", "error")
        self.log_adverts = bool(pluginPrefs.get("logAdvertisements", False))
        self.history_days = max(0, _to_int(pluginPrefs.get("historyDays"), DEFAULT_HISTORY_DAYS))
        self.scanner = None
        self.data_dir = None
        self.discovered = {}   # CoreBluetooth id -> info dict
        self.runtime = {}      # tank device id -> runtime dict
        self.temp_devices = {}  # temperature device id -> {"tank": id, "unit": "F"}
        self.triggers = {}     # trigger id -> trigger
        self.scanner_devices = set()
        self.helper_stats = {"restarts": 0, "lastRestart": None}
        self._last_offline_check = 0.0
        self._last_scanner_check = 0.0
        self._scanner_written = {}  # scanner device id -> (status, time)

    ########################################
    # Plugin lifecycle
    ########################################

    def startup(self):
        self._apply_log_level()
        self.data_dir = os.path.join(indigo.server.getInstallFolderPath(), "Preferences", "Plugins", self.pluginId)
        self.scanner = self._new_scanner()
        self._log_banner()
        self.scanner.start()

    def shutdown(self):
        self._stop_scanner()
        self.logger.info(f"{self.pluginDisplayName} stopped")

    def prepareToSleep(self):
        self._stop_scanner()

    def wakeUp(self):
        self._start_scanner()

    def runConcurrentThread(self):
        try:
            while True:
                try:
                    if self.scanner is not None:
                        self.scanner.check()
                    self._drain_adverts()
                    now = time.time()
                    if now - self._last_offline_check >= OFFLINE_CHECK_SECONDS:
                        self._last_offline_check = now
                        self._check_offline(now)
                    if now - self._last_scanner_check >= SCANNER_UPDATE_SECONDS:
                        self._last_scanner_check = now
                        self._update_scanner_devices(now)
                except Exception:
                    self.logger.exception("Error in Mopeka processing loop")
                self.sleep(1)
        except self.StopThread:
            pass

    ########################################
    # Scanner control
    ########################################

    def _new_scanner(self):
        source = os.path.join(self.pluginFolderPath, "Contents", "Server Plugin", "helper", "MopekaHelper.swift")
        return HelperBridge(logging.getLogger("Plugin.helper"), self.data_dir, source, self.helper_stats)

    def _start_scanner(self):
        if self.scanner is not None and self.scanner.is_alive():
            return
        self.scanner = self._new_scanner()
        self.scanner.start()

    def _log_banner(self):
        def log(message):
            indigo.server.log(message, type=self.pluginDisplayName)

        counts = {TANK_TYPE: 0, TEMP_TYPE: 0, SCANNER_TYPE: 0}
        for dev in indigo.devices.iter("self"):
            if dev.deviceTypeId in counts:
                counts[dev.deviceTypeId] += 1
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
        log("{0:<30} {1}".format("Mopeka Helper Status:", helper))
        # Show the folder from "Indigo <version>/" on, without the common
        # /Library/Application Support/Perceptive Automation/ prefix
        install = indigo.server.getInstallFolderPath()
        helper_folder = os.path.relpath(self.data_dir, os.path.dirname(install.rstrip("/")))
        log("{0:<30} {1}".format("Helper folder:", helper_folder))
        log("{0:<30} {1}".format("Tank sensors:", counts[TANK_TYPE]))
        log("{0:<30} {1}".format("Temperature devices:", counts[TEMP_TYPE]))
        log("{0:<30} {1}".format("Bluetooth scanner devices:", counts[SCANNER_TYPE]))
        log("{0:=^130}".format(""))

    def _stop_scanner(self):
        if self.scanner is not None:
            try:
                self.scanner.stop()
            except Exception:
                self.logger.exception("Error stopping Bluetooth scanner")
            self.scanner = None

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

    def _apply_log_level(self):
        levels = {"critical": logging.CRITICAL, "error": logging.ERROR, "debug": logging.DEBUG}
        self.indigo_log_handler.setLevel(levels.get(self.log_level, logging.ERROR))

    ########################################
    # Device lifecycle
    ########################################

    def deviceStartComm(self, dev):
        dev.stateListOrDisplayStateIdChanged()
        if dev.deviceTypeId == TEMP_TYPE:
            self._start_temperature_device(dev)
            return
        if dev.deviceTypeId == SCANNER_TYPE:
            self.scanner_devices.add(dev.id)
            self._scanner_written.pop(dev.id, None)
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
        self.runtime[dev.id] = {
            "sensorId": props.get("sensorId", ""),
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
        if not self.runtime[dev.id]["sensorId"]:
            self.logger.warning(f'"{dev.name}" has no sensor selected')
        else:
            self.logger.debug(f'Started "{dev.name}" for sensor {self.runtime[dev.id]["sensorId"]}')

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

    def deviceDeleted(self, dev):
        super().deviceDeleted(dev)
        if dev.deviceTypeId == TANK_TYPE:
            UsageTracker(self._usage_path(dev.id)).delete()

    def _usage_path(self, dev_id):
        if not self.data_dir:
            return None
        return os.path.join(self.data_dir, f"usage-{dev_id}.json")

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

    def discoveredSensorList(self, filter="", valuesDict=None, typeId="", targetId=0):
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
        for sid, info in sorted(discovered.items(), key=lambda kv: kv[1].get("rssi") or -999, reverse=True):
            age = int(now - info["time"])
            label = f'{info["model"]} {info["macSuffix"]}  RSSI {info["rssi"]}  seen {age}s ago'
            if sid in in_use:
                label += f'  (used by {in_use[sid]})'
            items.append((sid, label))
        current = (valuesDict or {}).get("sensorId", "")
        if current and current not in discovered:
            items.insert(0, (current, f"Configured sensor {current[:8]} (not heard since plugin start)"))
        if not items:
            items.append(("", "No sensors heard yet"))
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
            items.append(("", "Create a Mopeka Tank Sensor first"))
        return items

    def refreshSensorList(self, valuesDict, typeId="", devId=0):
        return valuesDict

    def validateDeviceConfigUi(self, valuesDict, typeId, devId):
        errors = indigo.Dict()
        if typeId == SCANNER_TYPE:
            valuesDict["SupportsOnState"] = True
            valuesDict["SupportsSensorValue"] = False
            valuesDict["SupportsStatusRequest"] = False
            valuesDict["AllowOnStateChange"] = False
            return True, valuesDict
        if typeId == TEMP_TYPE:
            if not valuesDict.get("tankDevice"):
                errors["tankDevice"] = "Select the Mopeka tank sensor to take the temperature from"
            if len(errors):
                return False, valuesDict, errors
            valuesDict["SupportsSensorValue"] = True
            valuesDict["SupportsOnState"] = False
            valuesDict["SupportsStatusRequest"] = False
            return True, valuesDict

        sid = valuesDict.get("sensorId", "")
        if not sid:
            errors["sensorId"] = "Select a sensor. If it's missing, press SYNC on the sensor (before mounting it) and refresh the list"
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

        info = self.discovered.get(sid)
        if info:
            valuesDict["address"] = info["macSuffix"]
        valuesDict["SupportsSensorValue"] = True
        valuesDict["SupportsOnState"] = False
        valuesDict["SupportsStatusRequest"] = False
        valuesDict["SupportsBatteryLevel"] = True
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
            self._menu_log(
                f'{info["model"]} {info["macSuffix"]}  id {sid}  RSSI {info["rssi"]}  '
                f'level {level} mm  quality {info["quality"]}  seen {int(now - info["time"])}s ago'
            )

    def menuLogBluetoothStatus(self):
        status = self.scanner.status if self.scanner else "not running"
        self._menu_log(f"Bluetooth scanner: {status}, sensors heard: {len(self.discovered)}")

    def menuRestartScanner(self):
        if self.scanner is not None and self.scanner.building:
            self._menu_log("Mopeka Helper is still being built; try again when the build finishes")
            return
        self._menu_log("Restarting Bluetooth scanner")
        self._stop_scanner()
        self._start_scanner()

    ########################################
    # Broadcast processing
    ########################################

    def _drain_adverts(self):
        if self.scanner is None:
            return
        q = self.scanner.adverts
        for _ in range(MAX_ADVERTS_PER_PASS):
            try:
                adv = q.get_nowait()
            except queue.Empty:
                break
            decoded = md.decode(adv["payload"])
            if decoded is None:
                continue
            if self.log_adverts:
                self.logger.debug(f'Broadcast {adv["id"]} RSSI {adv["rssi"]}: {decoded}')
            if adv["id"] not in self.discovered:
                self.logger.info(f'Heard {decoded["modelName"]} {decoded["macSuffix"]} (RSSI {adv["rssi"]})')
            previous = self.discovered.get(adv["id"], {})
            self.discovered[adv["id"]] = {
                "model": decoded["modelName"],
                "macSuffix": decoded["macSuffix"],
                "rssi": adv["rssi"] if adv["rssi"] is not None else previous.get("rssi"),
                "time": adv["time"],
                "levelMm": decoded["levelMm"],
                "quality": decoded["quality"],
            }
            for dev_id, rt in list(self.runtime.items()):
                if rt["sensorId"] == adv["id"]:
                    try:
                        self._process(dev_id, rt, adv, decoded)
                    except Exception:
                        self.logger.exception(f"Error updating device {dev_id}")

    def _process(self, dev_id, rt, adv, decoded):
        now = adv["time"]

        if rt["lastRx"] is not None:
            delta = now - rt["lastRx"]
            if 0 < delta < rt["offlineSeconds"]:
                rt["interval"] = delta if rt["interval"] is None else md.ema(rt["interval"], delta, 1, 10)
        rt["lastRx"] = now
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

        changed = status != rt["lastStatus"] or moved != rt["lastMoved"] or sync != rt["lastSync"]
        due = (now - rt["lastWrite"]) >= rt["writeInterval"]
        if not (due or was_offline or changed):
            return

        dev = indigo.devices[dev_id]
        states = self._build_states(rt, adv, decoded, status, locked, moved, sync)
        dev.updateStatesOnServer(states)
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
            {"key": "lastSeen", "value": datetime.fromtimestamp(adv["time"]).strftime(TIME_FORMAT)},
            {"key": "status", "value": status},
            {"key": "positionX", "value": decoded["accelX"]},
            {"key": "positionY", "value": decoded["accelY"]},
            {"key": "moved", "value": moved},
            {"key": "syncPressed", "value": sync},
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
    # Bluetooth scanner devices
    ########################################

    def _update_scanner_devices(self, now):
        if not self.scanner_devices:
            return
        raw = self.scanner.status if self.scanner else "stopped"
        status = SCANNER_STATUS.get(raw, "error")
        last_rx = max((info["time"] for info in list(self.discovered.values())), default=None)
        for dev_id in list(self.scanner_devices):
            written = self._scanner_written.get(dev_id)
            if written and written[0] == status and now - written[1] < SCANNER_REFRESH_SECONDS:
                continue
            states = [
                {"key": "onOffState", "value": status == "scanning"},
                {"key": "scannerStatus", "value": status},
                {"key": "sensorsHeard", "value": len(self.discovered)},
                {"key": "restarts", "value": self.helper_stats.get("restarts", 0)},
            ]
            if last_rx:
                states.append({"key": "lastBroadcast",
                               "value": datetime.fromtimestamp(last_rx).strftime(TIME_FORMAT)})
            if self.helper_stats.get("lastRestart"):
                states.append({"key": "lastRestart",
                               "value": datetime.fromtimestamp(self.helper_stats["lastRestart"]).strftime(TIME_FORMAT)})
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
        assigned = {rt["sensorId"] for rt in list(self.runtime.values())}
        for sid in [s for s, info in self.discovered.items()
                    if s not in assigned and now - info["time"] > DISCOVERED_TTL]:
            self.discovered.pop(sid, None)

        for dev_id, rt in list(self.runtime.items()):
            if rt["offline"] or not rt["sensorId"]:
                continue
            last = rt["lastRx"]
            if last is None:
                # Not heard since start: give the scanner a full timeout before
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
