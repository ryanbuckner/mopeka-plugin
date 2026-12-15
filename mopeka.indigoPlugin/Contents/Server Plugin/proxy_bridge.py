"""Connection to an ESPHome Bluetooth proxy.

The plugin connects to the proxy over the ESPHome native API (port 6053 by
default) and asks it to stream the raw Bluetooth broadcasts it hears. Only
Mopeka broadcasts are kept; they go into a queue that the plugin drains, in
the same form the Mac helper produces. Nothing on the proxy is changed.

Each proxy runs its own thread with its own asyncio loop, and reconnects
with backoff when the connection drops.
"""

import asyncio
import queue
import threading
import time

import mopeka_decoder as md

try:
    from aioesphomeapi import APIClient, BluetoothProxyFeature
    from aioesphomeapi.core import (
        EncryptionPlaintextAPIError,
        InvalidAuthAPIError,
        InvalidEncryptionKeyAPIError,
        RequiresEncryptionAPIError,
    )
    IMPORT_ERROR = None
except Exception as exc:  # the package didn't install
    APIClient = None
    IMPORT_ERROR = exc

DEFAULT_PORT = 6053
CONNECT_TIMEOUT = 30.0
RECONNECT_BACKOFF = (5, 10, 30, 60, 120)
SETUP_PROBLEM_RETRY = 300     # wrong key or not a proxy: retry slowly
SILENT_SECONDS = 120          # connected with no Bluetooth broadcasts at all for this long
MOPEKA_MARKER = b"\xff\x59\x00"  # manufacturer data type + company ID, little-endian

# Status values (match the connectionStatus state in Devices.xml)
CONNECTING = "connecting"
CONNECTED = "connected"
NO_ADVERTS = "noAdverts"      # connected, but the proxy isn't sending any broadcasts
DISCONNECTED = "disconnected"
BAD_KEY = "badKey"
KEY_REQUIRED = "keyRequired"
NO_ENCRYPTION = "noEncryption"
NOT_PROXY = "notProxy"
AUTH_FAILED = "authFailed"
STOPPED = "stopped"
ERROR = "error"

STATUS_MESSAGES = {
    BAD_KEY: "the encryption key is wrong. Copy it again from ESPHome Device Builder",
    KEY_REQUIRED: "the proxy needs an encryption key. Enter it in the proxy device settings",
    NO_ENCRYPTION: "the proxy has no encryption key set up. Clear the key in the proxy device settings",
    NOT_PROXY: "this ESPHome device isn't set up as a Bluetooth proxy, or its firmware is too old",
    NO_ADVERTS: ("connected, but the proxy isn't sending any Bluetooth broadcasts. A proxy sends them to "
                 "one app at a time, so another app (such as Home Assistant) is probably receiving them"),
    AUTH_FAILED: "the proxy rejected the connection (it may need a password, which isn't supported)",
}


class ProxyBridge:
    def __init__(self, logger, dev_id, name, host, port=DEFAULT_PORT, key=""):
        self.logger = logger
        self.dev_id = dev_id
        self.name = name
        self.host = host.strip()
        self.port = int(port) if port else DEFAULT_PORT
        self.key = (key or "").strip()
        self.adverts = queue.Queue(maxsize=5000)
        self.status = STOPPED
        self.info = {}              # name, mac, esphomeVersion, model
        self.reconnects = 0
        self.last_connected = None
        self.last_advert = None     # last Mopeka broadcast
        self._last_any_advert = None  # last broadcast of any kind
        self.wifi_rssi = None
        self._loop = None
        self._thread = None
        self._stop = threading.Event()
        self._task = None
        self._logged_status = None
        self._ever_connected = False

    # ---------- public, called from the plugin thread ----------

    def start(self):
        if APIClient is None:
            self.status = ERROR
            self.logger.critical(
                f'"{self.name}": the ESPHome library (aioesphomeapi) isn\'t installed, so Bluetooth '
                f"proxies can't be used: {IMPORT_ERROR}")
            return
        self._stop.clear()
        self.status = CONNECTING
        self._thread = threading.Thread(target=self._run, name=f"MopekaProxy-{self.dev_id}", daemon=True)
        self._thread.start()

    def stop(self, timeout=5.0):
        """Stop and wait. Prefer request_stop() plus finish() on Indigo's
        threads, so nothing waits on the background thread."""
        self.request_stop()
        if self._thread is not None:
            self._thread.join(timeout)
        self.finish()

    def request_stop(self):
        """Tell the connection to close without waiting for its thread."""
        self._stop.set()
        loop, task = self._loop, self._task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass  # loop already closed
        self.status = STOPPED

    def finish(self):
        """Final cleanup, once the thread has ended (or been given up on)."""
        self.status = STOPPED

    def is_alive(self):
        return self._thread is not None and self._thread.is_alive()

    # ---------- background thread ----------

    def _run(self):
        loop = asyncio.new_event_loop()
        self._loop = loop
        try:
            asyncio.set_event_loop(loop)
            self._task = loop.create_task(self._main())
            loop.run_until_complete(self._task)
        except asyncio.CancelledError:
            pass
        except Exception:
            self.status = ERROR
            self.logger.exception(f'"{self.name}": proxy connection stopped with an error')
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()
            self._loop = None

    async def _main(self):
        failures = 0
        while not self._stop.is_set():
            wait = await self._session()
            if self._stop.is_set():
                break
            if wait is None:
                failures += 1
                wait = RECONNECT_BACKOFF[min(failures - 1, len(RECONNECT_BACKOFF) - 1)]
            else:
                failures = 0
            await self._sleep(wait)

    async def _sleep(self, seconds):
        end = time.time() + seconds
        while not self._stop.is_set() and time.time() < end:
            await asyncio.sleep(min(1.0, end - time.time()))

    async def _session(self):
        """Connect, stream until disconnected. Returns seconds to wait before
        retrying, or None to use the normal backoff."""
        self._set_status(CONNECTING)
        disconnected = asyncio.Event()

        async def on_stop(expected_disconnect):
            disconnected.set()

        client = APIClient(self.host, self.port, "", noise_psk=self.key or None,
                           client_info="Indigo Mopeka plugin")
        try:
            await asyncio.wait_for(client.connect(on_stop=on_stop, login=True), CONNECT_TIMEOUT)
            info = await client.device_info()
            self.info = {
                "name": info.friendly_name or info.name,
                "mac": info.mac_address,
                "esphomeVersion": info.esphome_version,
                "model": info.model,
            }
            flags = info.bluetooth_proxy_feature_flags_compat(client.api_version)
            if not flags & BluetoothProxyFeature.RAW_ADVERTISEMENTS:
                self._set_status(NOT_PROXY)
                return SETUP_PROBLEM_RETRY
            await self._subscribe_wifi_signal(client)
            client.subscribe_bluetooth_le_raw_advertisements(self._on_adverts)
            self.last_connected = time.time()
            self._last_any_advert = None
            self._ever_connected = True
            self._set_status(CONNECTED)
            while not self._stop.is_set() and not disconnected.is_set():
                try:
                    await asyncio.wait_for(disconnected.wait(), 1.0)
                except asyncio.TimeoutError:
                    pass
                # A proxy indoors hears phones, TVs and the like constantly. If
                # nothing at all arrives, another app holds its Bluetooth stream
                quiet_since = self._last_any_advert or self.last_connected
                if time.time() - quiet_since > SILENT_SECONDS:
                    if self.status == CONNECTED:
                        self._set_status(NO_ADVERTS)
                elif self.status == NO_ADVERTS:
                    self._set_status(CONNECTED)
            if self._stop.is_set():
                return 0
            self.reconnects += 1
            self._set_status(DISCONNECTED)
            return RECONNECT_BACKOFF[0]
        except InvalidEncryptionKeyAPIError:
            self._set_status(BAD_KEY)
            return SETUP_PROBLEM_RETRY
        except RequiresEncryptionAPIError:
            self._set_status(KEY_REQUIRED)
            return SETUP_PROBLEM_RETRY
        except EncryptionPlaintextAPIError:
            self._set_status(NO_ENCRYPTION)
            return SETUP_PROBLEM_RETRY
        except InvalidAuthAPIError:
            self._set_status(AUTH_FAILED)
            return SETUP_PROBLEM_RETRY
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            detail = str(exc) or type(exc).__name__
            # "Error connecting to [AddrInfo(...)]: [Errno 61] ..." -> "[Errno 61] ..."
            if "]: " in detail:
                detail = detail.rsplit("]: ", 1)[1]
            self._set_status(DISCONNECTED, detail=detail[:200])
            return None
        finally:
            self.wifi_rssi = None
            try:
                await client.disconnect(force=True)
            except Exception:
                pass

    async def _subscribe_wifi_signal(self, client):
        """Follow the proxy's Wi-Fi signal sensor, if its firmware has one."""
        self.wifi_rssi = None
        try:
            entities, _services = await client.list_entities_services()
        except Exception:
            return
        keys = set()
        for ent in entities:
            device_class = getattr(ent, "device_class", "") or ""
            unit = getattr(ent, "unit_of_measurement", "") or ""
            ident = ((getattr(ent, "object_id", "") or "") + " " + (getattr(ent, "name", "") or "")).lower()
            if device_class == "signal_strength" and unit == "dBm" and ("wifi" in ident or "wi-fi" in ident):
                keys.add(ent.key)
        if not keys:
            return

        def on_state(state):
            if getattr(state, "key", None) in keys and not getattr(state, "missing_state", False):
                try:
                    self.wifi_rssi = int(round(float(state.state)))
                except (TypeError, ValueError):
                    pass

        client.subscribe_states(on_state)

    def _on_adverts(self, response):
        now = time.time()
        if response.advertisements:
            self._last_any_advert = now
        for adv in response.advertisements:
            data = adv.data
            if MOPEKA_MARKER not in data:
                continue
            payload = md.manufacturer_data_from_ad(data)
            if payload is None or len(payload) != md.ADV_LENGTH:
                continue
            rssi = adv.rssi if adv.rssi and -127 < adv.rssi < 20 else None
            self.last_advert = now
            try:
                self.adverts.put_nowait({
                    "receiver": str(self.dev_id),
                    "address": md.mac_suffix(adv.address),
                    "rssi": rssi,
                    "payload": bytes(payload),
                    "time": now,
                })
            except queue.Full:
                pass

    def _set_status(self, status, detail=""):
        self.status = status
        # Connecting is transient: logging it would repeat the failure message
        # on every retry
        if status == CONNECTING or status == self._logged_status:
            return
        previous = self._logged_status
        self._logged_status = status
        if status == CONNECTED:
            if previous == NO_ADVERTS:
                self.logger.error(f'"{self.name}" is receiving Bluetooth broadcasts again')
                return
            version = self.info.get("esphomeVersion", "")
            self.logger.info(f'"{self.name}" connected to {self.host} (ESPHome {version})')
        elif status == NO_ADVERTS:
            self.logger.error(f'"{self.name}": {STATUS_MESSAGES[NO_ADVERTS]}')
        elif status == DISCONNECTED:
            if previous == CONNECTED:
                self.logger.error(f'"{self.name}" lost its connection to {self.host}; reconnecting')
            elif not self._ever_connected:
                self.logger.error(f'"{self.name}" can\'t connect to {self.host}:{self.port}'
                                  + (f" ({detail})" if detail else "") + "; will keep trying")
        elif status in STATUS_MESSAGES:
            self.logger.critical(f'"{self.name}": {STATUS_MESSAGES[status]}')
        else:
            self.logger.debug(f'"{self.name}" status: {status}')
