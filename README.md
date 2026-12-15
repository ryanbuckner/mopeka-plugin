<img src="images/mopeka-plugin.gif" width="50%">

[![License](https://img.shields.io/badge/license-MIT-blue.svg?style=flat)](http://mit-license.org)
[![Platform](https://img.shields.io/badge/Platform-Indigo-blueviolet)](https://www.indigodomo.com/)
[![Language](https://img.shields.io/badge/Language-python%203.13-orange)](https://www.python.org/)
[![Requirements](https://img.shields.io/badge/Requirements-Indigo%20v2026.1%2B-green)](https://www.indigodomo.com/downloads.html)
![Releases](https://img.shields.io/github/release-date/ryanbuckner/mopeka-plugin?color=red&label=latest%20release)


# Mopeka Plugin for Indigo Domotics Home Automation

See how much propane is left in your tank, right in [Indigo](http://www.indigodomo.com). The plugin reads a Mopeka Pro tank sensor over Bluetooth and shows the level as a percent, pounds remaining or depth, along with the sensor's temperature, battery and signal strength.

Everything stays on your home network. The plugin listens to the sensor directly from your Indigo Server, or through an inexpensive ESPHome Bluetooth proxy placed near the tank, with no Mopeka account, Wi-Fi bridge or cloud service needed.

This plugin is not endorsed by or affiliated with Mopeka.
 
---

### What's New in 2026.1.39

- **Plugins → Mopeka → About Mopeka** opens this page. This also lets the plugin be listed in the Indigo Plugin Store.

#### 2026.1.38

- Code cleanup. No changes to how the plugin works.

#### 2026.1.37

- **Tank Temperature** and **Bluetooth Scanner** devices are now listed as future features and are hidden from the New Device dialog. Existing devices of these types keep working.

#### 2026.1.36

- The Model column in Indigo shows *Mopeka Tank Sensor*, *Mopeka Tank Temperature*, *Mopeka Bluetooth Scanner* or *Mopeka Bluetooth Proxy*. The Model menu in the New Device dialog keeps the short names. Existing devices update when the plugin starts.

#### 2026.1.35

- The Model column no longer shows *Analog* in front of Tank Sensor and Bluetooth Proxy, or *Binary* in front of Bluetooth Scanner.

#### 2026.1.34

- The Model menu in Indigo's New Device dialog no longer repeats the plugin name: **Tank Sensor**, **Tank Temperature**, **Bluetooth Scanner** and **Bluetooth Proxy**. The Model column shows the same names.

#### 2026.1.33

- The Model column in Indigo now shows just the device type, for example *Mopeka Tank Sensor*, like other plugins.

#### 2026.1.32

- In the proxy's settings, **Tanks using this proxy** is now a list with one tank per row, so long names and several tanks fit.

#### 2026.1.31

- New tanks listen through the **Indigo Server** by default. Choose a proxy as the Receiver if the tank is out of the Indigo Server's range.
- Deleting a Bluetooth proxy switches the tanks that used it to the Indigo Server, and the event log names each tank that switched.

#### 2026.1.30

- **Choose the receiver yourself.** The *Auto* receiver setting is gone. Each tank listens through the receiver you pick: the Indigo Server or a specific Bluetooth proxy. Tanks that were set to *Auto* switch to the Indigo Server when the plugin starts, with a note in the event log. Open those tanks and choose your proxy if you use one.
- **One proxy, many tanks.** Point as many tanks as you like at the same proxy. Each tank device shows its own signal strength, so you see how well the proxy hears every tank.
- **Simpler proxy device.** The dot shows whether the plugin is connected to the proxy, and the text shows the proxy's Wi-Fi signal. Its settings list the tanks that use it. The placement sensor setting and states were removed: check signal on the tank devices instead.

#### 2026.1.29

- The proxy's settings no longer keep the signal text shown in its dialog after you save.

#### 2026.1.28

- The proxy device now shows its signal as *excellent*, *good*, *fair* or *poor*, and its dot shows whether Indigo can reach the proxy.
- In the tank device settings, **Receiver** now comes before **Sensor**, and the sensor list shows only what the chosen receiver hears.

#### 2026.1.27

- Fixed "UI dynamic list function returned illegal ID string" errors in the proxy and sensor menus.
- The proxy's settings no longer save the signal text shown in the dialog.

#### 2026.1.26

- Clearer wording: the device setting is now **Get readings from**, and the Indigo Server is called *Indigo Server* everywhere.

#### 2026.1.25

- Protection against something nearby sending fake Mopeka broadcasts: the plugin now limits how many unknown sensors it remembers and how often it logs new ones.

#### 2026.1.24

- Stopping or restarting the Indigo Server's scanner and proxies no longer makes Indigo wait, and the plugin shuts down faster.

#### 2026.1.23

- **Bluetooth proxy support.** Tank too far from the Indigo Server? Plug a small ESPHome Bluetooth proxy (such as an M5Stack ATOM Lite) into an outlet near the tank and the plugin listens through it over your network. See *Bluetooth Proxies* below.
- **Receiver setting for each tank.** Pick Indigo Server or a specific proxy.
- **Listen with Indigo Server** can be turned off in the plugin settings if you only use proxies. Mopeka Helper then doesn't run at all.
- **Placement signal on the proxy device**, so you can find the best spot for the proxy.
- **Sensors are now identified by their Device Address** (for example `96:90:50`), the same ID the Mopeka app shows. Existing devices switch over automatically.
- A single bad low reading no longer looks like a refill.

#### 2026.1.22

First release.

- **Native Indigo sensor devices.** Each tank shows up like any other sensor, with its level as the device value.
- **Tank presets.** 20, 30, 40 and 100 lb cylinders, 120 gal vertical, 120 to 1000 gal horizontal, 6, 11 and 14 kg European cylinders, and custom tanks.
- **Your choice of display, per device.** Percent full, pounds remaining, inches, cm or mm, in Fahrenheit or Celsius.
- **Steadier readings.** Optional smoothing evens out the daily swing caused by temperature. A tank swap still shows up right away.
- **Offline detection.** A sensor that stops reporting shows Indigo's red error badge, and you can run a trigger when it goes offline or comes back.
- **Days remaining.** After a few days of readings, the plugin estimates how much propane you use per day and how many days are left. Refills don't erase your usage history, and **Reset Usage History** actions let you start over when you want to.
- **Signal strength** in plain words: Excellent, Good, Fair or Poor.
- **Movement alerts.** Know when the sensor has been knocked or the tank has been moved.
- **SYNC button state.** See when someone presses SYNC on the sensor, handy for telling sensors apart.
- **Optional temperature device** *(future feature)*. Show the sensor's temperature as a standard Indigo temperature sensor.
- **Bluetooth scanner device** *(future feature)*. See at a glance whether the plugin is listening for sensors, and get alerted if it stops.
- If the helper app ever stops, the plugin restarts it automatically.

---

### What You Can Do

- **See your propane level** in the Indigo client and on Control Pages.
- **Get warned before you run out.** Trigger an email or notification when the level drops below a percent or a number of pounds you choose, or when the estimate says you have less than a week left.
- **Keep an eye on the sensor.** Temperature, battery, signal strength, read quality and the time of the last reading are all device states.
- **Track more than one tank.** Each sensor is its own device with its own settings.

#### Supported sensors

The plugin is built and tested with the **Mopeka Pro Check** (M1017). It also recognizes the Pro Check Universal, Pro Plus, Pro-200, Pro Check H2O, Lippert BottleCheck and TD40/TD200, but those haven't been tested yet. Levels are calculated for propane.

The original (non-Pro) Mopeka Check sensors are not supported.

---

### Before You Start

- **Indigo 2026.1 or later.**
- **Something within Bluetooth range of the tank:** either the Indigo Server, or an ESPHome Bluetooth proxy (see *Bluetooth Proxies* below). To check the Indigo Server, open the Mopeka app on your phone next to it and look at its signal indicator.
- **To listen with the Indigo Server:** Bluetooth turned on, and the **Xcode Command Line Tools** installed. The plugin uses them once, the first time it starts. If you don't have them, open Terminal and run `xcode-select --install`.
- **Don't mount the sensor yet.** Its SYNC button faces the tank once it's mounted, so do all the setup steps below with the sensor in your hand, then mount it.
- **The Mopeka Tank Check app is recommended but not required.** The plugin only listens to the sensor's broadcasts, so it doesn't need the app or a phone. The app is still the easiest way to set how often the sensor updates (the plugin can't change sensor settings), check read quality and test the signal at the tank.

---

### Installation

Download `mopeka.indigoPlugin` and double-click it to install.

The first time the plugin starts, it takes about a minute to set itself up. Indigo downloads the ESPHome library the plugin uses for Bluetooth proxies, so the Indigo Server needs an internet connection the first time. If **Listen with Indigo Server** is on (the default), the plugin also builds a small helper app called **Mopeka Helper**, and macOS asks whether Mopeka Helper may use Bluetooth. Click **Allow**.

> **Why a helper app?** macOS won't let Indigo plugins use Bluetooth directly. Mopeka Helper does the listening for the plugin. It starts and stops with the plugin, runs in the background, and has no window or Dock icon.

### Adding a Sensor

Do these steps before you mount the sensor, while you can still reach its SYNC button.

1. Put the battery in the sensor.
2. **If you use the Mopeka app** (recommended), sync the sensor with the app and set its update rate. **Without the app**, just press the green **SYNC** button on the sensor to wake it up.
3. Within range of the Indigo Server or a proxy, choose **Plugins → Mopeka → Log Discovered Sensors**. Your sensor should appear in the event log, for example `Pro Check 96:90:50`. The ID matches the **Device Address** the Mopeka app shows. If it isn't listed, press **SYNC** again, wait a minute and try again.
4. In Indigo, create a new device. Choose **Mopeka** → **Tank Sensor**.
5. Pick your sensor from the **Sensor** list. Sensors are listed by model and ID, strongest signal first, with which receivers hear them. A sensor whose SYNC button was just pressed is marked *SYNC pressed*.
6. Choose your **Region** and **Tank**, and click **Save**.
7. Mount the sensor on the tank as the Mopeka instructions describe.

Until the sensor is mounted it can't measure a level, so the device shows *0%* with the status *Locked to 0% (low quality)*. Temperature, battery and signal still update. Once the sensor is mounted and getting good readings, the level appears. Depending on how often your sensor updates, that can take a few minutes.

#### Device settings

- **Get readings from:** *Bluetooth*. Mopeka Cloud is planned for a future version.
- **Receiver:** where the plugin listens for this sensor.
  - *Indigo Server* (default): the Indigo Server's own Bluetooth.
  - *A proxy by name*: that Bluetooth proxy. Several tanks can use the same proxy. If the proxy is deleted, its tanks switch to the Indigo Server and the event log says so.
  - The **Sensor** list below it shows what the chosen receiver hears, so choose the receiver first.
- **Sensor:** the sensor this device reads. If yours isn't listed, click **Refresh Sensor List**.
- **Region and Tank:** pick your tank size. Choose a custom tank to enter its height (or diameter, for a horizontal tank) and how many pounds of propane it holds when full.
- **Temperature unit:** Fahrenheit or Celsius.
- **Display value:** what Indigo shows as the device's value: percent full, pounds remaining, inches, cm or mm. Every value is always available as a state.
- **Low quality readings:** what to do when the sensor isn't confident in a reading.
  - *Lock to 0%* (default): shows 0% until readings are good again, the same as the Mopeka app.
  - *Hold last good level:* keeps the last good level and still updates everything else.
  - *Ignore the broadcast:* skips that reading entirely.
- **Minimum read quality:** the sensor rates each reading from 0 to 3 stars. Readings below this are treated as low quality. The default is 1 star.
- **Smooth temperature lag:** off by default, so the level matches the Mopeka app. The sensor warms and cools with the air faster than the propane does, so readings can run low on warm afternoons. Turn this on to even that out. A big jump, such as swapping in a full tank, still shows up right away.
- **Smoothing time constant:** how strong the smoothing is, in minutes (default 30).
- **Movement detection:** how much the sensor has to tilt before it counts as moved: *High*, *Normal* (default) or *Low*.
- **Minimum seconds between updates:** limits how often the device updates (default 60). It doesn't change how often the sensor sends readings.
- **Offline after:** how many minutes without a reading before the device shows as offline (default 30).

#### Plugin settings (Plugins → Mopeka → Configure…)

- **Listen with Indigo Server:** on by default. Turn it off if you only use Bluetooth proxies. Mopeka Helper then doesn't run, and macOS never asks for Bluetooth permission. The plugin never changes the Indigo Server's Bluetooth settings either way.
- **Days of usage history to keep:** how long each tank sensor's readings are saved (default 90 days). Enter 0 to keep everything. A full year of history is about 420 KB per tank sensor. **Days remaining** is worked out from all the history you keep, so a longer history gives a steadier estimate that's slower to reflect a change in how you use the grill.
- **Logging:** *Errors* (default) shows problems only. *Critical only* shows just the problems that stop the plugin from working, such as Bluetooth being off or a wrong proxy encryption key. *Debug* shows everything, which helps with troubleshooting.
- **Log every broadcast:** available with *Debug* logging. Writes every reading to the event log. Very busy, so only use it while troubleshooting.

Menu commands always show their results, whatever logging level you choose.

---

### Using the Sensor in Indigo

#### Device states (for triggers and Control Pages)

- **Level (percent):** `0` to `100`
- **Pounds remaining:** for example `14.2`
- **Level (mm), Level (cm), Level (inches):** the propane depth the sensor measured
- **Temperature:** in the unit you chose for the device
- **Battery (percent)** and **Battery voltage**
- **Read quality:** `0` to `3` stars
- **Signal strength:** *Excellent*, *Good*, *Fair* or *Poor*
- **Signal strength (RSSI):** the raw number behind it, for example `-64`. Closer to zero is stronger.
- **Observed broadcast interval:** how many seconds apart the sensor's readings arrive
- **Sensor model:** for example `Pro Check`
- **Received by:** which receiver delivered the last reading, *Indigo Server* or a proxy's name
- **Last broadcast:** the date and time of the last reading
- **Status:** *Waiting for sensor*, *OK*, *Low read quality* or *Locked to 0% (low quality)*
- **Days remaining:** estimated days until empty, or `-1` while there isn't enough data
- **Propane used per day:** in pounds
- **Days remaining status:** whether **Days remaining** has a value yet: *Collecting data*, *No recent use* or *Estimate available*. Check it before using **Days remaining** in a trigger or script
- **Sensor moved or tilted:** true when the sensor's position has changed
- **SYNC button pressed:** true while the SYNC button is held down
- **Tilt X, Tilt Y:** the sensor's raw position readings
- **Temperature (Celsius):** always in Celsius, whatever unit you chose

The battery level also shows in Indigo's battery column, and the device value shows whichever **Display value** you picked.

**Example trigger:** *Device State Changed → Weber Grill Propane Tank Sensor → Level (percent) → becomes less than → 20* → send yourself an email to pick up propane.

#### Days remaining estimate

The plugin saves a reading every 30 minutes, keeping them for as long as you set in the plugin settings (90 days by default), and uses all of those readings to work out how fast the level is dropping. It needs at least 2 days of readings before it shows an estimate.

Refilling or swapping the tank doesn't erase your history. The plugin notices the level jump and keeps measuring how fast the level drops before and after it, so your usage rate carries over and **Days remaining** updates right away for the full tank.

A small top-off (less than 10 points) can't be told apart from normal daily swings, so it makes your usage look a little lower for a while. If you move the sensor to a different tank or want a clean start, use a **Reset Usage History** action (see *Actions* below).

Propane use is uneven. A grill might sit unused all week and then run for a few hours on Saturday, so treat the estimate as a guide. If the level hasn't dropped, **Days remaining status** shows *No recent use* and **Days remaining** stays at `-1`.

#### Movement alerts

The sensor reports its tilt with every reading. If the tilt changes by more than the **Movement detection** setting, **Sensor moved or tilted** turns on and a warning is written to the event log. It turns off again when the sensor goes back to where it was, or after it has sat still in its new position for 10 minutes. Use a *Device State Changed* trigger on it to get an alert.

If you get alerts when nothing has moved, set **Movement detection** to *Low*.

#### Offline sensors

If no reading arrives within the **Offline after** time, the device shows Indigo's red error badge. It clears by itself with the next reading. Common causes are a dead battery, the sensor being out of range, the Indigo Server's Bluetooth being off, or a proxy being unplugged.

#### Triggers

Choose **Mopeka** as the trigger type:

- **Sensor Went Offline:** a sensor stopped reporting for longer than its **Offline after** time. Pick one sensor or *Any Mopeka tank sensor*.
- **Sensor Came Back Online:** a sensor that was offline is reporting again.
- **Tank Refilled or Swapped:** the level jumped up by more than 10 points. Your usage history is kept.
- **Bluetooth Proxy Disconnected:** the plugin lost its connection to a proxy. Pick one proxy or *Any Bluetooth proxy*.
- **Bluetooth Proxy Reconnected:** a proxy that was disconnected is connected again.

**Example:** *Mopeka → Sensor Went Offline → Any Mopeka tank sensor* → send yourself a notification to check the sensor's battery.

#### Actions

Choose **Mopeka** as the action type:

- **Reset Usage History:** clears the readings behind **Days remaining** for one tank sensor and starts collecting again. Use it when you move the sensor to a different tank or want a clean start. Refills don't need it.
- **Reset Usage History for All Sensors:** does the same for every Mopeka tank sensor at once. It's also available as **Plugins → Mopeka → Reset Usage History for All Sensors...**

#### Temperature device (future feature)

This device type is coming in a future version and isn't available in the New Device dialog yet.

If you want the sensor's temperature as its own device, for example to share with HomeKit or Alexa, create a new device and choose **Mopeka** → **Tank Temperature**. Pick the tank sensor it should follow and the unit. It updates whenever the tank sensor does, and shows as offline when the tank sensor is offline.

#### Bluetooth scanner device (future feature)

This device type is coming in a future version and isn't available in the New Device dialog yet.

To keep an eye on the Indigo Server's listening, create a new device and choose **Mopeka** → **Bluetooth Scanner**. You only need one. It's on while the Indigo Server is listening for sensors, and it shows:

- **Scanner status:** *Scanning*, *Starting*, *Building helper*, *Restarting helper*, *Bluetooth not allowed*, *Bluetooth off*, *Helper build failed*, *Error*, *Stopped* or *Off* (when **Listen with Indigo Server** is off)
- **Sensors heard:** how many Mopeka sensors the Indigo Server has heard in the last 10 minutes
- **Last broadcast received:** when any sensor was last heard
- **Helper restarts** and **Last helper restart:** how often the plugin has had to restart Mopeka Helper

**Example trigger:** *Device State Changed → Mopeka Bluetooth Scanner → On/Off State → becomes Off* → send yourself a notification.

#### Plugins menu

- **Log Discovered Sensors:** lists every Mopeka sensor the plugin has heard, with its ID, which receivers hear it and how strongly, level, read quality and how long ago it was heard.
- **Log Bluetooth Status:** shows whether the Indigo Server is listening, the connection status of each proxy, and how many sensors have been heard.
- **Reset Usage History for All Sensors...:** clears the readings behind **Days remaining** for every Mopeka tank sensor. It asks before resetting.
- **Restart Bluetooth Scanner and Proxies:** restarts Mopeka Helper and reconnects every proxy. Use it after allowing Bluetooth in System Settings, or if the scanner status isn't *Scanning*.

---

### Bluetooth Proxies

If the tank is out of the Indigo Server's Bluetooth range, a Bluetooth proxy can listen for it. A proxy is a small ESP32 board running free [ESPHome](https://esphome.io) firmware. It hears Bluetooth near the tank and passes the sensor's broadcasts to the plugin over your network. One proxy can hear any number of Mopeka sensors in its range. The plugin only listens; nothing on the proxy or the sensor is changed.

#### What you need

- An ESP32 board. The **M5Stack ATOM Lite** is small, inexpensive and works well. Boards with Ethernet, such as the Olimex ESP32-POE-ISO, also work.
- A USB-C data cable and a USB power adapter near the tank. An indoor outlet a few feet from the tank is fine.
- Your 2.4 GHz Wi-Fi name and password.
- Google Chrome or Microsoft Edge on a computer, to install the firmware.

#### Set up the proxy

1. Plug the board into your computer with a USB cable that carries data. It won't show up in Finder; that's normal. If nothing works later, try another cable first, and if your cable is USB-C on both ends, try a USB-A to USB-C cable.
2. In Chrome or Edge, go to the [ESPHome Ready-Made Projects](https://esphome.io/projects/) page and choose **Bluetooth Proxy**, then **Generic ESP32** (the ATOM Lite is a plain ESP32).
3. Click **Connect** and choose the board from the list. The ATOM Lite shows up as **M5Stack**. Click **Install** and wait for it to finish.
4. **Unplug the board, plug it back in, and wait about 10 seconds.** Right after installing, the installer often goes back to its menu instead of asking for Wi-Fi, because the board hasn't restarted with the new firmware yet.
5. Click **Connect** again and choose the board. This time it asks to configure Wi-Fi. Pick your 2.4 GHz network and enter the password.
6. When it says the device is connected, click **Skip** (not *Add to Home Assistant*), and note the proxy's name, for example `esp32-bluetooth-proxy-a1b2c3`.
7. Plug the proxy in near the tank. To find its IP address, open Terminal and run `ping -c 1 esp32-bluetooth-proxy-a1b2c3.local` with your proxy's name. Reserve that IP address in your router, or use the `.local` name in Indigo.

The board's LED stays off with this firmware. That's normal: it's still running.

#### Encryption key (optional)

Firmware installed from the ESPHome website has no encryption key, and the plugin works with it as is. To add one, adopt the proxy in **ESPHome Device Builder** (in Home Assistant, or on a Mac with `pip3 install esphome` and `esphome dashboard`): click **Take Control**, then **Install**. The key is under `api:` → `encryption:` → `key:` when you click **Edit**.

If you also use Home Assistant, click **Ignore** when it offers to add the proxy. A proxy sends its Bluetooth broadcasts to one app at a time.

#### Add the proxy in Indigo

1. Create a new device and choose **Mopeka** → **Bluetooth Proxy**.
2. Enter the proxy's IP address or `.local` name. Leave **Port** at 6053.
3. Paste the **Encryption key**, or leave it blank if the proxy doesn't have one.
4. Click **Save**. The plugin connects right away, and the proxy's sensors appear in **Log Discovered Sensors**.

5. Open each tank device that should use the proxy and choose the proxy as its **Receiver**. One proxy can serve several tanks.

#### Finding the best spot

Each tank device shows how well its receiver hears the sensor: **Signal strength** is *Excellent*, *Good*, *Fair* or *Poor*, and it updates with every reading. Move the proxy, wait for a reading or two, and check the tanks that use it. Aim for *Good* or better on all of them.

#### The proxy device

In Indigo's main window, the dot shows whether the plugin is connected to the proxy: green when connected, gray while connecting, red when it can't connect. The text shows the proxy's Wi-Fi signal, such as *Wi-Fi good*. If the proxy's firmware doesn't report Wi-Fi, or the plugin can't connect, the text shows the connection status instead, such as *connected*, *disconnected* or *wrong encryption key*.

The proxy's settings show the connection, the Wi-Fi signal and which tanks use the proxy. Click **Refresh** to update them.

#### Proxy device states

- **Connection status:** *Connected*, *Connected, no broadcasts*, *Connecting*, *Disconnected*, *Wrong encryption key*, *Encryption key needed*, *Proxy has no encryption key*, *Not a Bluetooth proxy*, *Connection refused*, *Stopped* or *Error*
- **Tanks using this proxy:** how many tank devices have this proxy as their Receiver
- **Proxy Wi-Fi RSSI** and **Proxy Wi-Fi signal strength**, when the firmware reports them
- **Mopeka sensors heard**, **Last Mopeka broadcast**, **Proxy name**, **ESPHome version**, **Proxy MAC address**, **Last connected** and **Reconnects**

**Proxy Wi-Fi RSSI** is `-127` when there's no reading.

---

### Scripting

You can read a tank from Indigo Python scripts:

```python
tank = indigo.devices["Weber Grill Propane Tank Sensor"]   # by device name, or
tank = indigo.devices[48877670]                            # by device ID (preferred: still works if the device is renamed)

percent = tank.states["levelPercent"]
pounds  = tank.states["poundsRemaining"]
status  = tank.states["status"]

if tank.errorState == "offline":
    indigo.server.log("The propane sensor is offline")
elif status == "ok" and percent < 20:
    indigo.server.log(f"Propane is low: {percent}% ({pounds} lb)")

# daysRemaining is -1 until an estimate is available
if tank.states["daysRemainingStatus"] == "ok":
    indigo.server.log(f"About {tank.states['daysRemaining']} days of propane left")
```

State names you can use: `levelPercent`, `poundsRemaining`, `levelMm`, `levelCm`, `levelInches`, `daysRemaining`, `daysRemainingStatus`, `usagePerDay`, `temperature`, `temperatureC`, `battery`, `batteryVoltage`, `readQuality`, `signalStrength`, `rssi`, `broadcastInterval`, `moved`, `positionX`, `positionY`, `syncPressed`, `model`, `receivedBy`, `lastSeen` and `status`.

---

### Troubleshooting

**Start with Plugins → Mopeka → Log Bluetooth Status**, then **Log Discovered Sensors**.

#### I clicked Don't Allow when macOS asked about Bluetooth

No problem, you can turn it on afterwards:

1. On the Indigo Server, open **System Settings → Privacy & Security → Bluetooth**.
2. Find **Mopeka Helper** in the list and turn it on.
3. In Indigo, choose **Plugins → Mopeka → Restart Bluetooth Scanner and Proxies**.
4. Choose **Plugins → Mopeka → Log Bluetooth Status**. It should say *scanning*.

If **Mopeka Helper** isn't in the list, or macOS never asked at all, make macOS ask again:

1. Open Terminal and run:
   ```
   tccutil reset BluetoothAlways com.ryanbuckner.indigoplugin.mopeka.helper
   ```
2. In Indigo, choose **Plugins → Mopeka → Restart Bluetooth Scanner and Proxies**.
3. When macOS asks whether Mopeka Helper may use Bluetooth, click **Allow**.

macOS shows the question on the Indigo Server's screen, so someone needs to be logged in there (or connected with Screen Sharing) to answer it.

#### Checking that Mopeka Helper is running

Any of these will tell you:

- **Plugins → Mopeka → Log Bluetooth Status** writes the scanner status to the event log, whatever logging level you use.
- The **Bluetooth Scanner** device *(future feature)* will show this too.
- **Activity Monitor** on the Indigo Server lists **MopekaHelper** while it's running.

Mopeka Helper only runs while the plugin is enabled. It quits by itself when you disable the plugin or quit Indigo.

#### What the scanner status means

- **Scanning:** everything is working.
- **Starting** or **Building helper:** the plugin just started. Building takes about a minute the first time and after some updates.
- **Restarting helper:** Mopeka Helper stopped answering, and the plugin is restarting it. This happens automatically, and each restart is logged as an error. If it fails 3 times in a row, a critical message is logged. Try **Plugins → Mopeka → Restart Bluetooth Scanner and Proxies**, then disable and enable the plugin. If it still fails, set **Logging** to *Debug* and post the event log on the forum.
- **Bluetooth not allowed:** see *I clicked Don't Allow* above.
- **Bluetooth off:** turn Bluetooth on in the Indigo Server's Control Center or System Settings. Scanning starts again by itself.
- **Helper build failed:** install the Xcode Command Line Tools (open Terminal and run `xcode-select --install`), then disable and enable the plugin.
- **Stopped** or **Error:** choose **Plugins → Mopeka → Restart Bluetooth Scanner and Proxies**.
- **Off:** **Listen with Indigo Server** is turned off in the plugin settings.

#### The proxy won't connect

- **Disconnected:** check the address, that the proxy is plugged in, and that it's on your Wi-Fi (it shows in your router's device list). The plugin keeps trying on its own.
- **Wrong encryption key:** copy the key again from ESPHome Device Builder. Keys are case-sensitive and end in `=`.
- **Encryption key needed:** the proxy has a key. Enter it in the proxy device settings.
- **Proxy has no encryption key:** clear the **Encryption key** field.
- **Not a Bluetooth proxy:** the ESPHome device doesn't have Bluetooth proxy turned on, or its firmware is old. Install the Bluetooth Proxy firmware again from the ESPHome website.
- **Connected, no broadcasts:** the plugin is connected, but the proxy isn't sending any Bluetooth broadcasts. A proxy sends them to only one app at a time, so another app, usually Home Assistant, is receiving them. Remove the proxy from Home Assistant (or click **Ignore** when Home Assistant offers to add it), then choose **Plugins → Mopeka → Restart Bluetooth Scanner and Proxies**.
- **Two proxy devices with the same address:** the plugin won't allow it, for the same reason.
- **Connected, but the sensor isn't heard:** the proxy is out of range of the tank. Move it closer and watch the proxy device's signal.

#### Other problems

- **My sensor isn't in the list.** Check that the sensor is set up in the Mopeka app and the Indigo Server or a proxy is in range. Readings can be several minutes apart, so wait a few minutes and run **Log Discovered Sensors** again.
- **Readings arrive less often than the update rate set in the Mopeka app.** The receiver is missing some broadcasts, usually because the sensor is near the edge of Bluetooth range. Check **Signal strength**: *Poor* means the receiver and the tank should be closer together. A Bluetooth proxy near the tank fixes this.
- **The Mopeka app says "Unable to connect".** The plugin only listens and never connects to the sensor, so it doesn't block the app. Try the app again from closer to the tank.
- **The device stays at 0% with status *Locked to 0%*.** The sensor isn't getting a good reading. Check that it's mounted on the tank bottom the way the Mopeka instructions describe. The Mopeka app shows the same read quality.
- **The level is a little different from the Mopeka app.** The plugin calculates the level the same way as the app, but it may not have heard the latest broadcast yet. If **Smooth temperature lag** is on, the plugin also reacts more slowly. Run **Log Discovered Sensors** to see the latest unsmoothed depth.
- **Days remaining seems too high or too low.** **Days remaining** is worked out from all the usage history you keep, so a long history can make the prediction inaccurate when your usage changes, for example at the start or end of grilling season, or after you switch to a different appliance on the same tank. Run **Reset Usage History** for that tank sensor (or **Plugins → Mopeka → Reset Usage History for All Sensors...**) to start fresh from your current usage. A shorter **Days of usage history to keep** in the plugin settings also helps the prediction follow changes sooner.
- **Can I choose which Bluetooth adapter the Indigo Server uses?** No. macOS decides which Bluetooth adapter is used, and apps can't choose a different one. A Bluetooth proxy is the way to add another receiver.

Still stuck? Set **Logging** to *Debug* in the plugin settings, reproduce the problem, and post the event log on the [Indigo forum](https://forums.indigodomo.com/).

---

### Credits

Sensor decoding is based on [mopeka-iot-ble](https://github.com/Bluetooth-Devices/mopeka-iot-ble), and the tank presets are based on [ha-mopeka](https://github.com/phurth/ha-mopeka). Both are MIT licensed. Levels for upright tanks are calculated the same way as the Mopeka Tank Check app.
