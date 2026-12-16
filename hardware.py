import threading
import time

import pynmea2
import serial

from config import GPS_BAUD, GPS_PORT, YAESU_BAUD, YAESU_PORT

# Shared lock serializing all Yaesu CAT port operations (TX PTT & power queries)
cat_lock = threading.Lock()


def poll_tx_power() -> dict:
    """Queries the Yaesu FTX-1 for its current TX power setting via CAT (`PC;`)."""
    print("Polling radio for TX power...")
    if not cat_lock.acquire(blocking=False):
        return {"status": "error", "message": "Radio CAT port is busy (transmission in progress)."}

    try:
        with serial.Serial(YAESU_PORT, YAESU_BAUD, timeout=0.3) as radio_cat:
            radio_cat.reset_input_buffer()
            radio_cat.write(b"PC;")
            radio_cat.flush()

            response_bytes = radio_cat.read_until(b";")
            response_str = response_bytes.decode("ascii", errors="ignore").strip()

            if len(response_str) >= 4 and response_str.startswith("PC") and response_str.endswith(";"):
                body = response_str[3:-1]
                try:
                    if response_str[2] == "1":
                        power_val = float(body)
                    elif response_str[2] == "2":
                        power_val = int(body)
                    else:
                        return {"status": "error", "message": f"Unexpected power range response: {response_str}"}
                except ValueError:
                    return {"status": "error", "message": f"Invalid power value in response: {response_str}"}

                return {"status": "success", "power": f"{power_val}W"}

            return {"status": "error", "message": "Radio did not return a valid power state."}

    except serial.SerialException:
        return {"status": "error", "message": "Could not connect to the radio via Serial."}
    except Exception as e:
        return {"status": "error", "message": str(e)}
    finally:
        cat_lock.release()


def read_hardware_gps(timeout_sec: float = 5.0) -> dict:
    """Reads NMEA sentences from the u-blox USB GPS until a valid satellite fix is found."""
    try:
        with serial.Serial(GPS_PORT, GPS_BAUD, timeout=0.5) as gps:
            deadline = time.monotonic() + timeout_sec
            while time.monotonic() < deadline:
                line = gps.readline().decode("ascii", errors="ignore").strip()
                if not line:
                    continue

                if line.startswith(("$GPGGA", "$GNGGA", "$GPRMC", "$GNRMC")):
                    try:
                        msg = pynmea2.parse(line)
                    except pynmea2.ParseError:
                        continue

                    has_fix = False
                    if msg.sentence_type == "GGA":
                        try:
                            has_fix = int(getattr(msg, "gps_qual", 0) or 0) > 0
                        except ValueError:
                            has_fix = False
                    elif msg.sentence_type == "RMC":
                        has_fix = getattr(msg, "status", "") == "A"

                    if has_fix and msg.lat and msg.lon:
                        return {
                            "status": "success",
                            "lat": msg.latitude,
                            "lon": msg.longitude,
                        }

            return {"status": "error", "message": "No satellite fix yet. Ensure clear view of sky."}

    except serial.SerialException:
        return {"status": "error", "message": "Could not connect to Ublox GPS on USB."}
    except Exception as e:
        return {"status": "error", "message": str(e)}
