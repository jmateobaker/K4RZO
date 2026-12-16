import os
from typing import Union

import sounddevice as sd
from pysstv.color import (
    MartinM1,
    MartinM2,
    PD90,
    PD120,
    PD160,
    PD180,
    PD240,
    PD290,
    PasokonP3,
    PasokonP5,
    PasokonP7,
    Robot36,
    ScottieDX,
    ScottieS1,
    ScottieS2,
    WraaseSC2120,
    WraaseSC2180,
)
from pysstv.grayscale import Robot8BW, Robot24BW

# ==========================================
# HARDWARE & AUDIO CONFIGURATION
# ==========================================
YAESU_PORT = os.getenv("K4RZO_YAESU_PORT", "/dev/cu.usbserial-01A98BB10")
YAESU_BAUD = int(os.getenv("K4RZO_YAESU_BAUD", "38400"))

GPS_PORT = os.getenv("K4RZO_GPS_PORT", "/dev/cu.usbmodem101")
GPS_BAUD = int(os.getenv("K4RZO_GPS_BAUD", "9600"))

AUDIO_INPUT_DEVICE = os.getenv("K4RZO_AUDIO_INPUT", "USB Audio Device")
AUDIO_OUTPUT_DEVICE = os.getenv("K4RZO_AUDIO_OUTPUT", "USB Audio Device")

SAMPLE_RATE = 48000
BLOCKSIZE = 2048
BUFFER_MINUTES = 3

# Store fixed-size NumPy blocks instead of scalar floats to prevent GIL starvation
BLOCKS_PER_SEC = SAMPLE_RATE // BLOCKSIZE
MAX_BLOCKS = BLOCKS_PER_SEC * 60 * BUFFER_MINUTES

RECEIVED_IMAGES_DIR = os.getenv("K4RZO_RECEIVED_DIR", "received_images")
DISABLE_AUDIO_HARDWARE = os.getenv("K4RZO_DISABLE_AUDIO", "").lower() in ("1", "true", "yes")


def resolve_audio_device(spec: Union[str, int, None], kind: str = "input") -> Union[int, str, None]:
    """Resolves a configured device name or numeric index to an available sounddevice ID."""
    if spec is None or spec == "":
        return None

    if isinstance(spec, int):
        return spec

    if isinstance(spec, str) and spec.isdigit():
        return int(spec)

    channel_key = "max_input_channels" if kind == "input" else "max_output_channels"
    try:
        devices = sd.query_devices()
        # Exact match first, then substring match with required channel direction
        for idx, dev in enumerate(devices):
            if dev.get("name") == spec and dev.get(channel_key, 0) > 0:
                return idx
        spec_lower = spec.lower()
        for idx, dev in enumerate(devices):
            if spec_lower in dev.get("name", "").lower() and dev.get(channel_key, 0) > 0:
                return idx
    except Exception:
        pass

    # Fall back to system default device if the named USB interface isn't plugged in
    return None


# ==========================================
# SSTV MODE DEFINITIONS
# ==========================================
# Maps the decimal value of the 7-bit VIS code to the RX mode name
VIS_MODES = {
    8: "Robot 36",
    10: "Robot 24 BW",
    12: "Robot 72",
    40: "Martin 2",
    44: "Martin 1",
    56: "Scottie 2",
    60: "Scottie 1",
    95: "PD 120",
    99: "PD 90",
}

TX_MODE_CLASSES = {
    "martinm1": MartinM1,
    "martinm2": MartinM2,
    "scotties1": ScottieS1,
    "scotties2": ScottieS2,
    "scottiedx": ScottieDX,
    "robot36": Robot36,
    "robot8bw": Robot8BW,
    "robot24bw": Robot24BW,
    "pasokonp3": PasokonP3,
    "pasokonp5": PasokonP5,
    "pasokonp7": PasokonP7,
    "pd90": PD90,
    "pd120": PD120,
    "pd160": PD160,
    "pd180": PD180,
    "pd240": PD240,
    "pd290": PD290,
    "wraasesc2120": WraaseSC2120,
    "wraasesc2180": WraaseSC2180,
}

RX_MODE_SPECS = {
    "Martin 1": {
        "type": "martin",
        "width": 320,
        "height": 256,
        "sync_t": 0.004862,
        "porch_t": 0.000572,
        "chan_t": 0.146432,
        "line_t": 0.004862 + (0.000572 * 4) + (0.146432 * 3),
    },
    "Martin 2": {
        "type": "martin",
        "width": 320,
        "height": 256,
        "sync_t": 0.004862,
        "porch_t": 0.000572,
        "chan_t": 0.073216,
        "line_t": 0.004862 + (0.000572 * 4) + (0.073216 * 3),
    },
    "Scottie 1": {
        "type": "scottie",
        "width": 320,
        "height": 256,
        "sync_t": 0.009000,
        "porch_t": 0.001500,
        "chan_t": 0.138240,
        "line_t": 0.009000 + (0.001500 * 3) + (0.138240 * 3),
    },
    "Scottie 2": {
        "type": "scottie",
        "width": 320,
        "height": 256,
        "sync_t": 0.009000,
        "porch_t": 0.001500,
        "chan_t": 0.088064,
        "line_t": 0.009000 + (0.001500 * 3) + (0.088064 * 3),
    },
    "PD 90": {
        "type": "pd",
        "width": 320,
        "height": 256,
        "sync_t": 0.020000,
        "porch_t": 0.002080,
        "chan_t": 0.170240,
        "line_t": 0.020000 + 0.002080 + (0.170240 * 4),
    },
    "PD 120": {
        "type": "pd",
        "width": 640,
        "height": 496,
        "sync_t": 0.020000,
        "porch_t": 0.002080,
        "chan_t": 0.121600,
        "line_t": 0.020000 + 0.002080 + (0.121600 * 4),
    },
    "Robot 36": {
        "type": "robot36",
        "width": 320,
        "height": 240,
        "sync_t": 0.009000,
        "porch_t": 0.003000,
        "y_t": 0.088000,
        "sep_t": 0.004500,
        "c_porch_t": 0.001500,
        "c_t": 0.044000,
        "line_t": 0.150000,
    },
    "Robot 72": {
        "type": "robot72",
        "width": 320,
        "height": 240,
        "sync_t": 0.009000,
        "porch_t": 0.003000,
        "y_t": 0.138000,
        "sep_t": 0.004500,
        "c_porch_t": 0.001500,
        "c_t": 0.069000,
        "line_t": 0.300000,
    },
    "Robot 24 BW": {
        "type": "bw",
        "width": 320,
        "height": 240,
        "sync_t": 0.009000,
        "porch_t": 0.003000,
        "y_t": 0.088000,
        "line_t": 0.100000,
    },
}

MORSE_DICT = {
    "A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.",
    "G": "--.", "H": "....", "I": "..", "J": ".---", "K": "-.-", "L": ".-..",
    "M": "--", "N": "-.", "O": "---", "P": ".--.", "Q": "--.-", "R": ".-.",
    "S": "...", "T": "-", "U": "..-", "V": "...-", "W": ".--", "X": "-..-",
    "Y": "-.--", "Z": "--..", "0": "-----", "1": ".----", "2": "..---",
    "3": "...--", "4": "....-", "5": ".....", "6": "-....", "7": "--...",
    "8": "---..", "9": "----.", "/": "-..-.", "?": "..--..", "=": "-...-",
}
