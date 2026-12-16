import base64
import os
import threading
import time
from collections import deque
from typing import Callable, Optional, Tuple

import numpy as np
import sounddevice as sd
from PIL import Image

from config import (
    AUDIO_INPUT_DEVICE,
    BLOCKSIZE,
    BUFFER_MINUTES,
    DISABLE_AUDIO_HARDWARE,
    MAX_BLOCKS,
    RECEIVED_IMAGES_DIR,
    RX_MODE_SPECS,
    SAMPLE_RATE,
    resolve_audio_device,
)
from dsp import decode_vis_code, demodulate_fm, find_vis_start_bit, ycrcb_to_rgb

# Symmetric filter padding (~10.7 ms at 48 kHz on each edge) so sosfiltfilt +
# Hilbert edge transients settle well outside the sync pulse and scanline pixels.
SYNC_LEFT_PAD = 512
SYNC_RIGHT_PAD = 512


class SSTVReceiver:
    """Thread-safe continuous SSTV audio listener, VIS detector, and soft-sync PLL decoder."""

    def __init__(
        self,
        is_tx_active: Callable[[], bool] = lambda: False,
        sample_rate: int = SAMPLE_RATE,
        blocksize: int = BLOCKSIZE,
        received_images_dir: str = RECEIVED_IMAGES_DIR,
    ):
        self.sample_rate = sample_rate
        self.blocksize = blocksize
        self.received_images_dir = received_images_dir
        self._is_tx_active = is_tx_active

        self._lock = threading.Lock()
        self._stop_event = threading.Event()

        # Rolling audio FIFO of fixed-size float32 NumPy blocks
        self._audio_fifo: deque[np.ndarray] = deque(maxlen=MAX_BLOCKS)
        # Active capture queue during SYNCING and RECEIVING
        self._rx_audio_chunks: deque[np.ndarray] = deque()
        self._rx_buffered_samples = 0

        self.current_audio_level = 0.0
        self.state = "IDLE"          # IDLE, SYNCING, RECEIVING
        self.detected_mode = "None"
        self.image_id = 0
        self.width = 320
        self.height = 256
        self._frame: Optional[np.ndarray] = None
        self.lines_count = 0

        self._leader_tone_count = 0
        self._audio_stream: Optional[sd.InputStream] = None
        self._vis_thread: Optional[threading.Thread] = None

        # Telemetry for diagnostics/tests
        self.peak_stream_buf_samples = 0

    def start(self) -> None:
        """Starts the PortAudio input stream and background VIS detector thread."""
        self._stop_event.clear()

        if not DISABLE_AUDIO_HARDWARE:
            self._audio_stream = self._start_audio_stream()

        self._vis_thread = threading.Thread(
            target=self.vis_detector_loop,
            name="sstv-vis-detector",
            daemon=True,
        )
        self._vis_thread.start()

    def stop(self) -> None:
        """Stops the background threads and closes the PortAudio stream cleanly."""
        self._stop_event.set()
        with self._lock:
            self.state = "IDLE"

        if self._audio_stream is not None:
            try:
                self._audio_stream.stop()
                self._audio_stream.close()
            except Exception as e:
                print(f"Error closing audio stream: {e}")
            self._audio_stream = None

        if self._vis_thread is not None and self._vis_thread.is_alive():
            self._vis_thread.join(timeout=2.0)

    def _start_audio_stream(self) -> Optional[sd.InputStream]:
        try:
            input_device = resolve_audio_device(AUDIO_INPUT_DEVICE, kind="input")
            stream = sd.InputStream(
                samplerate=self.sample_rate,
                blocksize=self.blocksize,
                channels=1,
                device=input_device,
                callback=self.audio_callback,
            )
            stream.start()
            print(
                f"Listener Active (device={input_device}): "
                f"Buffering {BUFFER_MINUTES} minutes of audio."
            )
            return stream
        except Exception as e:
            print(f"Audio Input Error: {e}")
            return None

    def audio_callback(self, indata, frames, time_info, status) -> None:
        """PortAudio callback: copies block in C-memory and computes RMS VU level."""
        if status:
            print(f"Audio Stream Status Warning: {status}")

        block = indata[:, 0].copy()
        self.feed_audio_block(block)

    def feed_audio_block(self, block: np.ndarray) -> None:
        """Ingests a 1D float32 audio block (used by PortAudio callback and offline tests)."""
        block_f32 = np.asarray(block, dtype=np.float32)
        self.current_audio_level = float(np.sqrt(np.mean(np.square(block_f32)))) if len(block_f32) else 0.0

        # Pause RX buffering while transmitting to eliminate contention during playback
        if self._is_tx_active():
            return

        with self._lock:
            self._audio_fifo.append(block_f32)
            if self.state in ("SYNCING", "RECEIVING"):
                self._rx_audio_chunks.append(block_f32)
                self._rx_buffered_samples += len(block_f32)

    def get_recent_samples(self, num_samples: int) -> np.ndarray:
        """Extracts the last `num_samples` from the rolling FIFO without copying the entire deque."""
        collected = []
        total = 0
        with self._lock:
            for block in reversed(self._audio_fifo):
                collected.append(block)
                total += len(block)
                if total >= num_samples:
                    break

        if not collected:
            return np.zeros(0, dtype=np.float32)

        collected.reverse()
        flat = np.concatenate(collected) if len(collected) > 1 else collected[0]
        return flat[-num_samples:] if len(flat) >= num_samples else flat

    def _drain_rx_chunks(self) -> Optional[np.ndarray]:
        """Atomically pops all currently queued RX audio chunks into one contiguous array."""
        with self._lock:
            if not self._rx_audio_chunks:
                return None
            chunks = list(self._rx_audio_chunks)
            self._rx_audio_chunks.clear()
            self._rx_buffered_samples = 0
        return np.concatenate(chunks) if len(chunks) > 1 else chunks[0]

    def _snapshot_rx_chunks(self) -> np.ndarray:
        """Returns a contiguous copy of currently queued RX chunks without draining them."""
        with self._lock:
            if not self._rx_audio_chunks:
                return np.zeros(0, dtype=np.float32)
            chunks = list(self._rx_audio_chunks)
        return np.concatenate(chunks) if len(chunks) > 1 else chunks[0]

    def _clear_rx_chunks(self) -> None:
        with self._lock:
            self._rx_audio_chunks.clear()
            self._rx_buffered_samples = 0

    def get_status(self) -> dict:
        with self._lock:
            level_pct = min(100, int(self.current_audio_level * 300))
            return {
                "level": level_pct,
                "state": self.state,
                "mode": self.detected_mode,
                "image_id": self.image_id,
                "lines_count": self.lines_count,
                "width": self.width,
                "height": self.height,
            }

    def get_frame_copy(self) -> Optional[np.ndarray]:
        """Returns a copy of the decoded RGB frame slice (lines_count, width, 3) uint8."""
        with self._lock:
            if self._frame is None or self.lines_count == 0:
                return None
            return self._frame[: self.lines_count].copy()

    def get_ws_update(self, client_image_id: int, client_lines: int) -> Tuple[dict, int, int]:
        """Atomically snapshots status + any new RGB scanlines under one lock acquisition."""
        with self._lock:
            level_pct = min(100, int(self.current_audio_level * 300))
            img_id = self.image_id
            total = self.lines_count
            frame = self._frame
            payload = {
                "level": level_pct,
                "state": self.state,
                "mode": self.detected_mode,
                "image_id": img_id,
                "lines_count": total,
                "width": self.width,
                "height": self.height,
            }

            is_new_image = client_image_id != img_id
            start_line = 0 if is_new_image else client_lines
            if is_new_image:
                payload["reset"] = True

            chunk = None
            if frame is not None and total > start_line:
                chunk = np.ascontiguousarray(frame[start_line:total]).tobytes()

        if chunk:
            payload["start_line"] = start_line
            payload["new_lines_count"] = total - start_line
            payload["rgb_b64"] = base64.b64encode(chunk).decode("ascii")
            return payload, img_id, total

        return payload, img_id, (0 if is_new_image else client_lines)

    def _begin_new_frame(self, mode_name: str, line0_slice_start: Optional[int] = None) -> None:
        """Atomically prepares frame storage, optionally trims RX queue at line 0, and enters RECEIVING."""
        spec = RX_MODE_SPECS[mode_name]
        width = spec["width"]
        height = spec["height"]

        with self._lock:
            if line0_slice_start is not None and self._rx_audio_chunks:
                full_buf = np.concatenate(list(self._rx_audio_chunks))
                trimmed = full_buf[max(0, line0_slice_start) :]
                self._rx_audio_chunks.clear()
                if len(trimmed) > 0:
                    self._rx_audio_chunks.append(trimmed)
                self._rx_buffered_samples = len(trimmed)

            self.image_id += 1
            self.detected_mode = mode_name
            self.width = width
            self.height = height
            self._frame = np.zeros((height, width, 3), dtype=np.uint8)
            self.lines_count = 0
            self.state = "RECEIVING"

    def _append_decoded_row(self, rgb_row: np.ndarray) -> int:
        """Stores a decoded (width, 3) uint8 row into the preallocated frame buffer."""
        with self._lock:
            if self._frame is not None and self.lines_count < self.height:
                self._frame[self.lines_count] = rgb_row
                self.lines_count += 1
            return self.lines_count

    def decode_image_loop(
        self,
        mode_name: Optional[str] = None,
        auto_save: bool = True,
        stall_timeout_sec: float = 5.0,
    ) -> Optional[np.ndarray]:
        """Decodes a full SSTV image from `_rx_audio_chunks` using a 2-line comb + soft-sync PLL."""
        if mode_name is None:
            mode_name = self.detected_mode

        spec = RX_MODE_SPECS[mode_name]
        mode_type = spec["type"]
        pixels = spec["width"]
        lines = spec["height"]
        sync_t = spec["sync_t"]
        total_line_t = spec["line_t"]
        fs = self.sample_rate

        # Ensure frame is initialized if invoked directly (e.g., offline tests)
        with self._lock:
            if self.state != "RECEIVING" or self._frame is None or self._frame.shape != (lines, pixels, 3):
                self.image_id += 1
                self.detected_mode = mode_name
                self.width = pixels
                self.height = lines
                self._frame = np.zeros((lines, pixels, 3), dtype=np.uint8)
                self.lines_count = 0
                self.state = "RECEIVING"

        print(f"\n[>>>] Starting {mode_name} Pixel Decoder ({pixels}x{lines}, Sub-Sample Soft-Sync PLL)...")

        samples_per_line = total_line_t * fs
        sync_samples = int(sync_t * fs)
        left_pad = SYNC_LEFT_PAD
        chunk_samples = left_pad + int(np.ceil(samples_per_line)) + SYNC_RIGHT_PAD

        exact_read_index = 0.0
        first_sync_found = False
        stream_buf = np.zeros(0, dtype=np.float32)
        self.peak_stream_buf_samples = 0

        total_cycles = (lines // 2) if mode_type == "pd" else lines
        prev_ry = np.full(pixels, 128.0, dtype=np.float32)
        prev_by = np.full(pixels, 128.0, dtype=np.float32)
        scottie_g = np.zeros(pixels, dtype=np.uint8)
        scottie_b = np.zeros(pixels, dtype=np.uint8)
        sync_kernel = np.ones(sync_samples, dtype=np.float32)

        def wait_for_samples(target_len: int) -> bool:
            nonlocal stream_buf
            last_progress = time.monotonic()
            while len(stream_buf) < target_len:
                if self._stop_event.is_set() or self.state != "RECEIVING":
                    return False
                new_data = self._drain_rx_chunks()
                if new_data is not None and len(new_data) > 0:
                    stream_buf = np.concatenate((stream_buf, new_data)) if len(stream_buf) else new_data
                    if len(stream_buf) > self.peak_stream_buf_samples:
                        self.peak_stream_buf_samples = len(stream_buf)
                    last_progress = time.monotonic()
                else:
                    if time.monotonic() - last_progress > stall_timeout_sec:
                        print(f"[!] Decoder timed out waiting for audio ({mode_name}).")
                        return False
                    time.sleep(0.01)
            return True

        def sample_channel_from(freqs_arr: np.ndarray, start_sample: float, duration_sec: float) -> np.ndarray:
            spp = (duration_sec * fs) / pixels
            offsets = (np.arange(pixels, dtype=np.float64) + 0.5) * spp
            x_idx = np.arange(len(freqs_arr), dtype=np.float64)
            ch_freqs = np.interp(start_sample + offsets, x_idx, freqs_arr)
            return np.clip((ch_freqs - 1500.0) / 800.0 * 255.0, 0.0, 255.0)

        try:
            for cycle_idx in range(total_cycles):
                if self._stop_event.is_set() or self.state != "RECEIVING":
                    break

                if not first_sync_found:
                    two_line_samples = int(samples_per_line * 2.2) + chunk_samples
                    if not wait_for_samples(int(exact_read_index) + two_line_samples):
                        break

                    old_base_idx = int(exact_read_index)
                    init_chunk = stream_buf[old_base_idx : old_base_idx + int(samples_per_line * 2.2)]
                    init_freqs = demodulate_fm(init_chunk, fs)

                    is_sync = (init_freqs > 1100.0) & (init_freqs < 1300.0)
                    sync_energy = np.convolve(is_sync.astype(np.float32), sync_kernel, mode="valid")

                    line_step = int(round(samples_per_line))
                    search_limit = min(int(samples_per_line * 1.05), len(sync_energy) - line_step)
                    if search_limit > 0:
                        comb_energy = (
                            sync_energy[:search_limit]
                            + sync_energy[line_step : line_step + search_limit]
                        )
                        best_idx = int(np.argmax(comb_energy))
                        locked = comb_energy[best_idx] > (sync_samples * 1.0)
                    else:
                        best_idx = 0
                        locked = False

                    if locked:
                        first_sync_found = True
                        abs_sync = old_base_idx + best_idx

                        # For Scottie, Green 0 & Blue 0 precede Sync 0; recover them if present in init_freqs
                        if mode_type == "scottie":
                            porch_t = spec["porch_t"]
                            color_t = spec["chan_t"]
                            b0_start = best_idx - (color_t * fs)
                            g0_start = b0_start - ((color_t + porch_t) * fs)
                            if g0_start >= 100.0:
                                scottie_g = sample_channel_from(init_freqs, g0_start, color_t).astype(np.uint8)
                                scottie_b = sample_channel_from(init_freqs, b0_start, color_t).astype(np.uint8)

                        if abs_sync >= left_pad:
                            exact_read_index = float(abs_sync - left_pad)
                            base_idx = int(exact_read_index)
                            sync_idx = float(left_pad)
                        else:
                            exact_read_index = 0.0
                            base_idx = 0
                            sync_idx = float(abs_sync)
                        frac_offset = 0.0
                        print(f"[>>>] First Sync Locked at sample {best_idx}!")
                    else:
                        base_idx = old_base_idx
                        sync_idx = 0.0
                        frac_offset = 0.0

                    if not wait_for_samples(base_idx + chunk_samples):
                        break
                    chunk = stream_buf[base_idx : base_idx + chunk_samples]
                    freqs = demodulate_fm(chunk, fs)
                else:
                    if not wait_for_samples(int(exact_read_index) + chunk_samples):
                        break

                    base_idx = int(exact_read_index)
                    frac_offset = exact_read_index - base_idx

                    chunk = stream_buf[base_idx : base_idx + chunk_samples]
                    freqs = demodulate_fm(chunk, fs)

                    # Soft-Sync PLL: Search +/- 30 samples around expected left_pad
                    win_start = max(0, left_pad - 30)
                    win_end = min(len(freqs), left_pad + 30 + sync_samples)
                    search_window = freqs[win_start:win_end]
                    is_sync = (search_window > 1100.0) & (search_window < 1300.0)

                    if len(is_sync) >= sync_samples:
                        sync_energy = np.convolve(is_sync.astype(np.float32), sync_kernel, mode="valid")
                        best_rel = int(np.argmax(sync_energy))
                        detected_offset = win_start + best_rel

                        if sync_energy[best_rel] > (sync_samples * 0.6):
                            error = detected_offset - (left_pad + frac_offset)
                            sync_idx = left_pad + frac_offset + (0.2 * error)
                        else:
                            sync_idx = left_pad + frac_offset
                    else:
                        sync_idx = left_pad + frac_offset

                x_indices = np.arange(len(freqs), dtype=np.float64)

                def sample_channel(start_sample: float, duration_sec: float) -> np.ndarray:
                    spp = (duration_sec * fs) / pixels
                    offsets = (np.arange(pixels, dtype=np.float64) + 0.5) * spp
                    ch_freqs = np.interp(start_sample + offsets, x_indices, freqs)
                    return np.clip((ch_freqs - 1500.0) / 800.0 * 255.0, 0.0, 255.0)

                # --- CHANNEL EXTRACTION BY MODE FAMILY ---
                if mode_type == "martin":
                    porch_t = spec["porch_t"]
                    color_t = spec["chan_t"]
                    g_start = sync_idx + (sync_t + porch_t) * fs
                    b_start = g_start + (color_t + porch_t) * fs
                    r_start = b_start + (color_t + porch_t) * fs

                    g = sample_channel(g_start, color_t).astype(np.uint8)
                    b = sample_channel(b_start, color_t).astype(np.uint8)
                    r = sample_channel(r_start, color_t).astype(np.uint8)
                    count = self._append_decoded_row(np.stack([r, g, b], axis=-1))

                elif mode_type == "scottie":
                    porch_t = spec["porch_t"]
                    color_t = spec["chan_t"]
                    r_start = sync_idx + (sync_t + porch_t) * fs
                    g_start = r_start + (color_t + porch_t) * fs
                    b_start = g_start + (color_t + porch_t) * fs

                    r = sample_channel(r_start, color_t).astype(np.uint8)
                    count = self._append_decoded_row(np.stack([r, scottie_g, scottie_b], axis=-1))

                    scottie_g = sample_channel(g_start, color_t).astype(np.uint8)
                    scottie_b = sample_channel(b_start, color_t).astype(np.uint8)

                elif mode_type == "pd":
                    porch_t = spec["porch_t"]
                    chan_t = spec["chan_t"]
                    y0_start = sync_idx + (sync_t + porch_t) * fs
                    ry_start = y0_start + (chan_t * fs)
                    by_start = ry_start + (chan_t * fs)
                    y1_start = by_start + (chan_t * fs)

                    y0 = sample_channel(y0_start, chan_t)
                    ry = sample_channel(ry_start, chan_t)
                    by = sample_channel(by_start, chan_t)
                    y1 = sample_channel(y1_start, chan_t)

                    self._append_decoded_row(ycrcb_to_rgb(y0, ry, by))
                    count = self._append_decoded_row(ycrcb_to_rgb(y1, ry, by))

                elif mode_type == "robot36":
                    porch_t = spec["porch_t"]
                    y_t = spec["y_t"]
                    sep_t = spec["sep_t"]
                    c_porch_t = spec["c_porch_t"]
                    c_t = spec["c_t"]

                    y_start = sync_idx + (sync_t + porch_t) * fs
                    sep_start = y_start + (y_t * fs)
                    c_start = y_start + (y_t + sep_t + c_porch_t) * fs

                    y_val = sample_channel(y_start, y_t)
                    c_val = sample_channel(c_start, c_t)

                    # Measure 4.5 ms separator tone: 1500 Hz = R-Y (Cr), 2300 Hz = B-Y (Cb)
                    sep_len = sep_t * fs
                    sep_i0 = max(0, int(sep_start + 0.2 * sep_len))
                    sep_i1 = min(len(freqs), int(sep_start + 0.8 * sep_len))
                    if sep_i1 > sep_i0:
                        is_ry = float(np.median(freqs[sep_i0:sep_i1])) < 1900.0
                    else:
                        is_ry = (cycle_idx % 2 == 0)

                    if is_ry:
                        prev_ry = c_val
                    else:
                        prev_by = c_val
                    count = self._append_decoded_row(ycrcb_to_rgb(y_val, prev_ry, prev_by))

                elif mode_type == "robot72":
                    porch_t = spec["porch_t"]
                    y_t = spec["y_t"]
                    sep_t = spec["sep_t"]
                    c_porch_t = spec["c_porch_t"]
                    c_t = spec["c_t"]

                    y_start = sync_idx + (sync_t + porch_t) * fs
                    ry_start = y_start + (y_t + sep_t + c_porch_t) * fs
                    by_start = ry_start + (c_t + sep_t + c_porch_t) * fs

                    y_val = sample_channel(y_start, y_t)
                    ry_val = sample_channel(ry_start, c_t)
                    by_val = sample_channel(by_start, c_t)
                    count = self._append_decoded_row(ycrcb_to_rgb(y_val, ry_val, by_val))

                elif mode_type == "bw":
                    porch_t = spec["porch_t"]
                    y_t = spec["y_t"]
                    y_start = sync_idx + (sync_t + porch_t) * fs
                    y_val = sample_channel(y_start, y_t).astype(np.uint8)
                    count = self._append_decoded_row(np.stack([y_val, y_val, y_val], axis=-1))

                else:
                    count = self.lines_count

                if first_sync_found:
                    exact_read_index = base_idx + sync_idx + samples_per_line - left_pad
                else:
                    exact_read_index += samples_per_line

                # Trim already-processed prefix from stream_buf to keep memory O(1)
                drop = max(0, int(exact_read_index) - 16)
                if drop > 0:
                    stream_buf = stream_buf[drop:]
                    exact_read_index -= drop

                if count % 16 == 0:
                    print(f"[>>>] Decoded line {count} of {lines}...")

            print(f"[>>>] {mode_name} Image Reception Complete!")

            decoded = self.get_frame_copy()
            if auto_save and decoded is not None and len(decoded) > 0:
                try:
                    os.makedirs(self.received_images_dir, exist_ok=True)
                    timestamp = time.strftime("%Y%m%d_%H%M%S")
                    safe_mode = mode_name.replace(" ", "_")
                    filename = os.path.join(self.received_images_dir, f"rx_{safe_mode}_{timestamp}.png")
                    Image.fromarray(decoded, mode="RGB").save(filename)
                    print(f"[+] Saved received image to: {filename}")
                except Exception as e:
                    print(f"[!] Failed to auto-save received image: {e}")

            return decoded
        finally:
            with self._lock:
                self.state = "IDLE"
                self._rx_audio_chunks.clear()
                self._rx_buffered_samples = 0

    def vis_detector_loop(self) -> None:
        """Continuously monitors for the 1900 Hz wake-up tone, then decodes the VIS handshake."""
        chunk_size = 4096
        target_hz = 1900
        fs = self.sample_rate
        freq_resolution = fs / chunk_size
        target_bin = int(target_hz / freq_resolution)
        hanning_window = np.hanning(chunk_size).astype(np.float32)
        smooth_kernel = np.ones(50, dtype=np.float32) / 50.0

        samples_per_30ms = int(fs * 0.030)  # 1440 samples at 48 kHz
        print("SSTV VIS Detector Thread Active...")

        while not self._stop_event.is_set():
            time.sleep(0.1)

            if self.state != "IDLE" or self._is_tx_active():
                continue

            chunk = self.get_recent_samples(chunk_size)
            if len(chunk) < chunk_size:
                continue

            windowed = chunk * hanning_window
            fft_mag = np.abs(np.fft.rfft(windowed))

            signal_power = float(np.max(fft_mag[target_bin - 3 : target_bin + 4]))
            noise_power = float(np.mean(fft_mag[1:]))

            if signal_power > (noise_power * 5.0) and signal_power > 5.0:
                self._leader_tone_count += 1
                if self._leader_tone_count >= 3:
                    recent_06s = self.get_recent_samples(int(fs * 0.6))
                    with self._lock:
                        self._rx_audio_chunks.clear()
                        if len(recent_06s) > 0:
                            self._rx_audio_chunks.append(recent_06s)
                        self._rx_buffered_samples = len(recent_06s)
                        self.state = "SYNCING"

                    print("\n[>>>] 1900 Hz Leader Tone Locked! Decoding VIS...")
                    # Wait 0.65s for second leader tone and VIS bits to arrive
                    if self._stop_event.wait(0.65):
                        break

                    if self._is_tx_active():
                        self._reset_to_idle()
                        continue

                    snapshot = self._snapshot_rx_chunks()
                    freqs_raw = demodulate_fm(snapshot, fs)
                    freqs = np.convolve(freqs_raw, smooth_kernel, mode="same")

                    start_bit_idx = find_vis_start_bit(freqs, fs)
                    if start_bit_idx != -1:
                        print(f"[>>>] True Start Bit Found at sample {start_bit_idx}. Reading binary...")
                        needed_samples = start_bit_idx + (samples_per_30ms * 10) + int(fs * 0.05)

                        # Bounded wait checking sample count in O(1) without concatenating
                        deadline = time.monotonic() + 1.5
                        timed_out = False
                        while True:
                            if self._stop_event.is_set() or self._is_tx_active():
                                timed_out = True
                                break
                            with self._lock:
                                buffered = self._rx_buffered_samples
                            if buffered >= needed_samples:
                                break
                            if time.monotonic() > deadline:
                                print("[!] VIS bit buffer wait timed out. Returning to IDLE.")
                                timed_out = True
                                break
                            time.sleep(0.02)

                        if timed_out:
                            self._reset_to_idle()
                            continue

                        snapshot = self._snapshot_rx_chunks()
                        freqs_raw = demodulate_fm(snapshot, fs)
                        freqs = np.convolve(freqs_raw, smooth_kernel, mode="same")

                        vis_code, detected, _ = decode_vis_code(freqs, start_bit_idx, fs)
                        print(f"[>>>] VIS Decimal: {vis_code} -> MODE: {detected}")

                        if detected in RX_MODE_SPECS:
                            line0_search_start = max(0, start_bit_idx + int(samples_per_30ms * 9))
                            self._begin_new_frame(detected, line0_slice_start=line0_search_start)
                            self._leader_tone_count = 0
                            threading.Thread(
                                target=self.decode_image_loop,
                                args=(detected,),
                                name=f"sstv-decode-{detected}",
                                daemon=True,
                            ).start()
                        else:
                            print(f"[>>>] Mode {detected} unsupported or VIS failed! Returning to IDLE.")
                            self._reset_to_idle()
                    else:
                        print("[>>>] VIS Start Bit not found. False alarm. Returning to IDLE.")
                        self._reset_to_idle()
            else:
                self._leader_tone_count = 0

    def _reset_to_idle(self) -> None:
        with self._lock:
            self.state = "IDLE"
            self._rx_audio_chunks.clear()
            self._rx_buffered_samples = 0
            self._leader_tone_count = 0
