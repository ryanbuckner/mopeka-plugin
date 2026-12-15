"""Mopeka Pro advertisement decoder and tank math.

Pure Python, no Indigo or Bluetooth imports, so it can be unit tested anywhere.

Decoding follows Bluetooth-Devices/mopeka-iot-ble (MIT License), the decoder
used by Home Assistant core. Tank presets and the horizontal tank formula
follow phurth/ha-mopeka (MIT License). Vertical tanks use depth / height with
no bottom dead zone, which matches the Mopeka Tank Check app (checked against
the app on a 20 lb tank: 208 mm reads 82% in both).
"""

import math

# Length of the manufacturer data that follows Mopeka's company ID (0x0059).
# The helper app filters on that company ID and service UUID FEE5.
ADV_LENGTH = 10

# Propane level coefficients. The raw reading is multiplied by
# c0 + c1 * tempRaw + c2 * tempRaw^2, where tempRaw is the temperature byte
# (degrees C + 40). This is applied once, by everyone (HA core, ESPHome, phurth).
PROPANE_COEFFICIENTS = (0.573045, -0.002822, -0.00000535)

# Model byte -> (model number, display name). Matches mopeka-iot-ble and ESPHome.
DEVICE_TYPES = {
    0x03: ("M1017", "Pro Check"),
    0x04: ("Pro-200", "Pro-200"),
    0x05: ("Pro H2O", "Pro Check H2O"),
    0x06: ("M1017", "Lippert BottleCheck"),
    0x08: ("M1015", "Pro Plus"),
    0x09: ("M1015", "Pro Plus with Cellular"),
    0x0A: ("TD40/TD200", "TD40/TD200"),
    0x0B: ("TD40/TD200", "TD40/TD200 with Cellular"),
    0x0C: ("M1017", "Pro Check Universal"),
    0x12: ("Pro-200", "Pro-200B"),
}

LB_PER_KG = 2.20462
# Propane weight per US gallon (liquid, about 60 F)
LB_PER_GALLON = 4.24

VERTICAL = "vertical"
HORIZONTAL = "horizontal"
RECTANGULAR = "rectangular"

# id: (name, region, shape, height_mm, capacity_lb)
# Vertical heights are Mopeka's calibrated usable ranges, so 100% means a full
# (80% fill) bottle and capacity is the rated propane weight.
# Horizontal heights are interior diameter, so percent is of total volume and
# capacity is the water capacity in gallons converted to pounds of propane.
TANK_PRESETS = {
    "20lb_v": ("20 lb vertical", "na", VERTICAL, 254.0, 20.0),
    "30lb_v": ("30 lb vertical", "na", VERTICAL, 381.0, 30.0),
    "40lb_v": ("40 lb vertical", "na", VERTICAL, 508.0, 40.0),
    "100lb_v": ("100 lb vertical", "na", VERTICAL, 812.8, 100.0),
    "120gal_v": ("120 gal vertical", "na", VERTICAL, 974.0, 120 * LB_PER_GALLON),
    "120gal_h": ("120 gal horizontal", "na", HORIZONTAL, 609.6, 120 * LB_PER_GALLON),
    "150gal_h": ("150 gal horizontal", "na", HORIZONTAL, 609.6, 150 * LB_PER_GALLON),
    "250gal_h": ("250 gal horizontal", "na", HORIZONTAL, 762.0, 250 * LB_PER_GALLON),
    "500gal_h": ("500 gal horizontal", "na", HORIZONTAL, 939.8, 500 * LB_PER_GALLON),
    "1000gal_h": ("1000 gal horizontal", "na", HORIZONTAL, 1041.4, 1000 * LB_PER_GALLON),
    "eu_6kg": ("6 kg vertical (EU)", "eu", VERTICAL, 340.0, 6 * LB_PER_KG),
    "eu_11kg": ("11 kg vertical (EU)", "eu", VERTICAL, 390.0, 11 * LB_PER_KG),
    "eu_14kg": ("14 kg vertical (EU)", "eu", VERTICAL, 430.0, 14 * LB_PER_KG),
    "custom_v": ("Custom vertical", "custom", VERTICAL, 0.0, 0.0),
    "custom_h": ("Custom horizontal", "custom", HORIZONTAL, 0.0, 0.0),
    "custom_r": ("Custom rectangular", "custom", RECTANGULAR, 0.0, 0.0),
}

CUSTOM_PRESETS = ("custom_v", "custom_h", "custom_r")


def decode(manufacturer_data):
    """Decode the manufacturer data (company 0x0059) of a Mopeka Pro broadcast.

    Returns a dict, or None if the payload is not a supported Mopeka Pro packet.
    levelMm is the propane-calibrated depth and is None when quality is 0.
    """
    if manufacturer_data is None or len(manufacturer_data) != ADV_LENGTH:
        return None
    data = bytes(manufacturer_data)
    model = DEVICE_TYPES.get(data[0])
    if model is None:
        return None

    battery_raw = data[1]
    battery_voltage = battery_raw / 32.0
    battery_percent = int(round(max(0.0, min(100.0, (battery_voltage - 2.2) / 0.65 * 100.0))))

    temp_raw = data[2] & 0x7F
    button_pressed = bool(data[2] & 0x80)

    raw_level = ((data[4] << 8) | data[3]) & 0x3FFF
    quality = data[4] >> 6

    c0, c1, c2 = PROPANE_COEFFICIENTS
    level_mm = int(raw_level * (c0 + c1 * temp_raw + c2 * temp_raw * temp_raw))

    return {
        "modelByte": data[0],
        "modelNumber": model[0],
        "modelName": model[1],
        "batteryVoltage": round(battery_voltage, 2),
        "batteryPercent": battery_percent,
        "temperatureC": temp_raw - 40,
        "buttonPressed": button_pressed,
        "rawLevel": raw_level,
        "levelMm": level_mm if quality >= 1 else None,
        "quality": quality,
        "macSuffix": ":".join(f"{b:02X}" for b in data[5:8]),
        "accelX": data[8],
        "accelY": data[9],
    }


MOPEKA_COMPANY_ID = 0x0059
_SUFFIX_CHARS = set("0123456789ABCDEF")


def manufacturer_data_from_ad(ad, company_id=MOPEKA_COMPANY_ID):
    """Return the manufacturer data for company_id from raw advertising data.

    ad is the raw advertisement payload (a sequence of length, type, data
    structures), as an ESPHome Bluetooth proxy sends it. The returned bytes
    follow the 2-byte company ID, like the Mac helper sends. None if absent.
    """
    if not ad:
        return None
    data = bytes(ad)
    i = 0
    while i < len(data):
        length = data[i]
        if length == 0:
            break
        end = i + 1 + length
        if end > len(data):
            break
        if data[i + 1] == 0xFF and length >= 3:
            cid = data[i + 2] | (data[i + 3] << 8)
            if cid == company_id:
                return data[i + 4:end]
        i = end
    return None


def is_sensor_id(value):
    """True for a broadcast ID like 96:90:50 (the last 3 bytes of the sensor MAC)."""
    if not isinstance(value, str) or len(value) != 8:
        return False
    parts = value.split(":")
    return len(parts) == 3 and all(len(p) == 2 and set(p.upper()) <= _SUFFIX_CHARS for p in parts)


def mac_suffix(address):
    """Broadcast ID (last 3 bytes, like 96:90:50) from a 48-bit MAC address int."""
    return ":".join(f"{(int(address) >> shift) & 0xFF:02X}" for shift in (16, 8, 0))


def tank_geometry(preset_id, custom_height_mm=0.0, custom_capacity_lb=0.0):
    """Return (shape, height_mm, capacity_lb) for a preset."""
    name, region, shape, height, capacity = TANK_PRESETS.get(preset_id, TANK_PRESETS["20lb_v"])
    if preset_id in CUSTOM_PRESETS:
        height = float(custom_height_mm or 0.0)
        capacity = float(custom_capacity_lb or 0.0)
    return shape, height, capacity


def percent_full(depth_mm, shape, height_mm):
    """Fill percentage (0 to 100, float) for a depth in mm.

    Vertical and rectangular tanks are linear in depth. Horizontal tanks use
    a cubic approximation of a circular cross-section.
    """
    if depth_mm is None or height_mm <= 0:
        return 0.0
    if shape == HORIZONTAL:
        if depth_mm <= 0:
            return 0.0
        if depth_mm >= height_mm:
            return 100.0
        t = depth_mm / height_mm
        pct = 100.0 * (-1.16533 * t ** 3 + 1.7615 * t ** 2 + 0.40923 * t)
    else:
        pct = 100.0 * depth_mm / height_mm
    return max(0.0, min(100.0, pct))


def ema(previous, sample, dt_seconds, tau_seconds):
    """Time-aware exponential moving average."""
    if previous is None or tau_seconds <= 0:
        return float(sample)
    alpha = 1.0 - math.exp(-max(dt_seconds, 0.0) / tau_seconds)
    return previous + alpha * (sample - previous)
