import base64
import io
import threading
import time

import numpy as np
import serial
import sounddevice as sd
from PIL import Image

from config import (
    AUDIO_OUTPUT_DEVICE,
    SAMPLE_RATE,
    TX_MODE_CLASSES,
    YAESU_BAUD,
    YAESU_PORT,
    resolve_audio_device,
)
from dsp import generate_cw
from hardware import cat_lock


class SSTVTransmitter:
    """Thread-safe SSTV + CW transmitter managing audio playback and Yaesu CAT PTT."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._state = "idle"          # "idle", "encoding", "transmitting", "cw"
        self._progress = 0.0          # 0.0 to 1.0
        self._last_result = "idle"    # "idle", "running", "ok", "cancelled", "error"
        self._last_error = ""

    def is_transmitting(self) -> bool:
        with self._lock:
            return self._state != "idle"

    def get_status(self) -> dict:
        with self._lock:
            return {
                "state": self._state,
                "progress": self._progress,
                "last_result": self._last_result,
                "error": self._last_error,
            }

    def try_begin_transmission(self) -> bool:
        """Atomically claims the transmitter if idle; returns False if already busy."""
        with self._lock:
            if self._state != "idle":
                return False
            self._state = "encoding"
            self._progress = 0.0
            self._last_result = "running"
            self._last_error = ""
            self._cancel_event.clear()
            return True

    def cancel(self) -> None:
        self._cancel_event.set()

    def _set_state(self, state: str, progress: float = None) -> None:
        with self._lock:
            self._state = state
            if progress is not None:
                self._progress = progress

    def _finish(self, result: str, error: str = "") -> None:
        with self._lock:
            self._state = "idle"
            self._progress = 0.0
            self._last_result = result
            self._last_error = error

    def execute_transmission(self, base64_data: str, mode: str, callsign: str) -> None:
        """Encodes the image to SSTV audio, keys PTT via CAT, plays audio + CW ID, and unkeys."""
        if mode not in TX_MODE_CLASSES:
            msg = f"Mode '{mode}' unsupported."
            print(f"Error: {msg}")
            self._finish("error", msg)
            return

        result = "ok"
        error_msg = ""

        try:
            image_bytes = base64.b64decode(base64_data)
            img = Image.open(io.BytesIO(image_bytes)).convert("RGB")

            sstv_class = TX_MODE_CLASSES[mode]
            img = img.resize((sstv_class.WIDTH, sstv_class.HEIGHT), Image.Resampling.LANCZOS)

            print(f"Encoding {mode} ({sstv_class.WIDTH}x{sstv_class.HEIGHT}) audio...")
            sstv = sstv_class(img, SAMPLE_RATE, 16)

            # Scale to 50% (-6 dB) to prevent radio ALC distortion
            raw_samples = np.fromiter(sstv.gen_samples(), dtype=np.float32)
            audio_data = (raw_samples / 32768.0) * 0.5

            if self._cancel_event.is_set():
                print("Transmission cancelled during encoding.")
                self._finish("cancelled")
                return

            output_device = resolve_audio_device(AUDIO_OUTPUT_DEVICE, kind="output")

            with cat_lock:
                with serial.Serial(YAESU_PORT, YAESU_BAUD, timeout=0.3) as radio_cat:
                    tx_keyed = False
                    try:
                        print("FTX-1 Transmit ON")
                        radio_cat.write(b"TX1;")
                        radio_cat.flush()
                        tx_keyed = True
                        time.sleep(0.5)

                        if self._cancel_event.is_set():
                            result = "cancelled"
                        else:
                            print("Transmission started. Playing audio through radio...")
                            sd.play(audio_data, SAMPLE_RATE, device=output_device)
                            out_stream = sd.get_stream()

                            self._set_state("transmitting", 0.0)
                            duration = max(len(audio_data) / float(SAMPLE_RATE), 1e-6)
                            start_time = time.monotonic()

                            while out_stream.active:
                                self._set_state(
                                    "transmitting",
                                    min(1.0, (time.monotonic() - start_time) / duration),
                                )
                                if self._cancel_event.is_set():
                                    sd.stop()
                                    print("SSTV Audio halted by user.")
                                    result = "cancelled"
                                    break
                                time.sleep(0.05)

                            if not self._cancel_event.is_set() and callsign.strip():
                                print(f"Transmitting CW ID for {callsign}...")
                                self._set_state("cw", 1.0)
                                cw_audio = generate_cw(callsign.strip())
                                if len(cw_audio) > 0:
                                    sd.play(cw_audio, SAMPLE_RATE, device=output_device)
                                    cw_stream = sd.get_stream()
                                    while cw_stream.active:
                                        if self._cancel_event.is_set():
                                            sd.stop()
                                            print("CW halted by user.")
                                            result = "cancelled"
                                            break
                                        time.sleep(0.05)
                    finally:
                        if tx_keyed:
                            try:
                                time.sleep(0.5)
                                radio_cat.write(b"TX0;")
                                radio_cat.flush()
                                print("FTX-1 Transmit OFF")
                            except Exception as cleanup_err:
                                print(f"Error during PTT unkey: {cleanup_err}")

            print("Complete." if result == "ok" else "Transmission halted.")

        except Exception as e:
            result = "error"
            error_msg = str(e)
            print(f"Hardware Error: {e}")

        finally:
            self._finish(result, error_msg)
