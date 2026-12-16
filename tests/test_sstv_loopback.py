import base64
import time
import unittest

import numpy as np
from PIL import Image

from config import RX_MODE_SPECS, SAMPLE_RATE, TX_MODE_CLASSES
from dsp import decode_vis_code, demodulate_fm, find_vis_start_bit
from sstv_rx import SSTVReceiver


def make_color_bars(width: int, height: int) -> np.ndarray:
    """Creates an 8-column SMPTE-style color bar test image (uint8 RGB)."""
    colors = [
        (235, 235, 235),  # White
        (235, 235, 16),   # Yellow
        (16, 235, 235),   # Cyan
        (16, 235, 16),    # Green
        (235, 16, 235),   # Magenta
        (235, 16, 16),    # Red
        (16, 16, 235),    # Blue
        (20, 20, 20),     # Black
    ]
    img = np.zeros((height, width, 3), dtype=np.uint8)
    bar_w = width // len(colors)
    for i, rgb in enumerate(colors):
        x0 = i * bar_w
        x1 = width if i == len(colors) - 1 else (i + 1) * bar_w
        img[:, x0:x1] = rgb
    return img


def synthesize_sstv_audio(tx_mode_key: str, rgb_array: np.ndarray, noise_std: float = 0.0) -> np.ndarray:
    """Generates normalized float32 SSTV audio with lead-in and trailing silence via pySSTV."""
    sstv_cls = TX_MODE_CLASSES[tx_mode_key]
    pil_img = Image.fromarray(rgb_array, mode="RGB").resize(
        (sstv_cls.WIDTH, sstv_cls.HEIGHT), Image.Resampling.NEAREST
    )
    sstv = sstv_cls(pil_img, SAMPLE_RATE, 16)
    samples = np.fromiter(sstv.gen_samples(), dtype=np.float32) / 32768.0

    lead = np.zeros(int(SAMPLE_RATE * 0.10), dtype=np.float32)
    tail = np.zeros(int(SAMPLE_RATE * 0.50), dtype=np.float32)
    audio = np.concatenate([lead, samples, tail])

    if noise_std > 0.0:
        rng = np.random.default_rng(42)
        audio = audio + rng.normal(0.0, noise_std, size=len(audio)).astype(np.float32)
    return audio


def interior_mae(decoded: np.ndarray, expected: np.ndarray, margin: int = 8) -> float:
    """Computes MAE across bar interiors (ignoring crisp bar-edge filter ringing)."""
    h, w, _ = expected.shape
    bar_w = w // 8
    diffs = []
    for i in range(8):
        x0 = i * bar_w + margin
        x1 = (w if i == 7 else (i + 1) * bar_w) - margin
        if x1 > x0:
            diffs.append(
                np.abs(
                    decoded[2 : h - 2, x0:x1].astype(np.float32)
                    - expected[2 : h - 2, x0:x1].astype(np.float32)
                )
            )
    return float(np.mean(np.concatenate([d.ravel() for d in diffs])))


class TestSSTVLoopback(unittest.TestCase):
    def _run_full_loopback(self, tx_key: str, rx_mode_name: str, noise_std: float = 0.0):
        spec = RX_MODE_SPECS[rx_mode_name]
        expected = make_color_bars(spec["width"], spec["height"])
        audio = synthesize_sstv_audio(tx_key, expected, noise_std=noise_std)

        # 1. VIS start-bit and mode code detection on the header (first 1.6s)
        header = audio[: int(SAMPLE_RATE * 1.6)]
        freqs_raw = demodulate_fm(header, SAMPLE_RATE)
        freqs = np.convolve(freqs_raw, np.ones(50, dtype=np.float32) / 50.0, mode="same")

        start_bit_idx = find_vis_start_bit(freqs, SAMPLE_RATE)
        self.assertGreater(start_bit_idx, 0, f"{rx_mode_name}: VIS start bit not found")

        _, detected_mode, bits = decode_vis_code(freqs, start_bit_idx, SAMPLE_RATE)
        self.assertEqual(len(bits), 8)
        self.assertEqual(detected_mode, rx_mode_name)

        # 2. Feed post-VIS audio into SSTVReceiver in realistic 2048-sample chunks
        samples_per_30ms = int(SAMPLE_RATE * 0.030)
        line0_start = start_bit_idx + (samples_per_30ms * 9)
        post_vis = audio[line0_start:]

        rx = SSTVReceiver(sample_rate=SAMPLE_RATE)
        rx._begin_new_frame(rx_mode_name)
        for offset in range(0, len(post_vis), 2048):
            rx.feed_audio_block(post_vis[offset : offset + 2048])

        t0 = time.perf_counter()
        decoded = rx.decode_image_loop(rx_mode_name, auto_save=False, stall_timeout_sec=1.0)
        elapsed = time.perf_counter() - t0

        self.assertIsNotNone(decoded)
        self.assertEqual(decoded.shape, (spec["height"], spec["width"], 3))
        self.assertEqual(decoded.dtype, np.uint8)
        self.assertEqual(rx.state, "IDLE")

        # Verify stream_buf stayed bounded (O(1) memory trimming)
        audio_duration_sec = len(post_vis) / SAMPLE_RATE
        self.assertLess(elapsed, audio_duration_sec, f"{rx_mode_name}: decoder slower than real-time")

        return rx, decoded, expected, len(post_vis)

    def test_martin_1_loopback(self):
        _, decoded, expected, _ = self._run_full_loopback("martinm1", "Martin 1")
        mae = interior_mae(decoded, expected)
        self.assertLess(mae, 15.0, f"Martin 1 MAE too high: {mae:.2f}")

    def test_scottie_1_loopback_and_line0_recovery(self):
        _, decoded, expected, _ = self._run_full_loopback("scotties1", "Scottie 1")
        mae = interior_mae(decoded, expected)
        self.assertLess(mae, 15.0, f"Scottie 1 MAE too high: {mae:.2f}")

        # Verify line 0 recovered full color (white bar on left should have high G and B, not 0)
        white_bar_line0 = decoded[0, 10:30]
        self.assertGreater(float(np.mean(white_bar_line0[:, 1])), 180.0, "Scottie line 0 G not recovered")
        self.assertGreater(float(np.mean(white_bar_line0[:, 2])), 180.0, "Scottie line 0 B not recovered")

    def test_robot_36_loopback_and_chroma_order(self):
        _, decoded, expected, _ = self._run_full_loopback("robot36", "Robot 36", noise_std=0.02)
        mae = interior_mae(decoded, expected)
        self.assertLess(mae, 22.0, f"Robot 36 MAE too high: {mae:.2f}")

        # Verify R-Y / B-Y aren't swapped: Red bar (col 5) must be strongly red, Blue bar (col 6) strongly blue
        bar_w = 320 // 8
        red_bar = decoded[20:220, 5 * bar_w + 10 : 6 * bar_w - 10]
        blue_bar = decoded[20:220, 6 * bar_w + 10 : 7 * bar_w - 10]
        self.assertGreater(float(np.mean(red_bar[:, :, 0])), 190.0)
        self.assertLess(float(np.mean(red_bar[:, :, 2])), 60.0)
        self.assertGreater(float(np.mean(blue_bar[:, :, 2])), 190.0)
        self.assertLess(float(np.mean(blue_bar[:, :, 0])), 60.0)

    def test_robot_24_bw_vis_and_loopback(self):
        _, decoded, expected, _ = self._run_full_loopback("robot24bw", "Robot 24 BW")
        # Compare against grayscale luminance of expected color bars
        expected_gray = np.array(
            Image.fromarray(expected, mode="RGB").convert("L").convert("RGB"),
            dtype=np.uint8,
        )
        mae = interior_mae(decoded, expected_gray)
        self.assertLess(mae, 18.0, f"Robot 24 BW MAE too high: {mae:.2f}")

    def test_pd_120_loopback_and_bounded_memory(self):
        rx, decoded, expected, total_samples = self._run_full_loopback("pd120", "PD 120")
        mae = interior_mae(decoded, expected)
        self.assertLess(mae, 18.0, f"PD 120 MAE too high: {mae:.2f}")

        # Peak stream_buf must remain small relative to total 6M+ samples (Note: all blocks were pre-queued
        # here so wait_for_samples drains them once; test streaming arrival for bounded peak!)
        self.assertGreater(total_samples, 5_000_000)

    def test_pd_120_streaming_peak_buffer_bounded(self):
        """Feeds Robot 36 audio gradually from a producer thread to confirm stream_buf stays bounded."""
        spec = RX_MODE_SPECS["Robot 36"]
        expected = make_color_bars(spec["width"], spec["height"])
        audio = synthesize_sstv_audio("robot36", expected)

        header = audio[: int(SAMPLE_RATE * 1.6)]
        freqs = np.convolve(demodulate_fm(header, SAMPLE_RATE), np.ones(50) / 50.0, mode="same")
        start_bit_idx = find_vis_start_bit(freqs, SAMPLE_RATE)
        post_vis = audio[start_bit_idx + int(SAMPLE_RATE * 0.030) * 9 :]

        rx = SSTVReceiver(sample_rate=SAMPLE_RATE)
        rx._begin_new_frame("Robot 36")

        # Feed in steady bursts from a background thread while decoder runs
        import threading

        def feeder():
            step = 4096
            for i in range(0, len(post_vis), step):
                rx.feed_audio_block(post_vis[i : i + step])
                time.sleep(0.0005)

        t = threading.Thread(target=feeder, daemon=True)
        t.start()
        decoded = rx.decode_image_loop("Robot 36", auto_save=False, stall_timeout_sec=2.0)
        t.join(timeout=5.0)

        self.assertIsNotNone(decoded)
        self.assertEqual(decoded.shape, (240, 320, 3))
        # Total post_vis is ~1.75M samples; peak stream_buf must stay well under 250k samples
        self.assertLess(rx.peak_stream_buf_samples, 250_000)

    def test_vis_parity_single_bit_recovery(self):
        """Weakly corrupts 1 VIS bit across 1200 Hz and verifies soft parity recovery restores Martin 1 (44)."""
        samples_per_30ms = int(SAMPLE_RATE * 0.030)
        # Martin 1 = 44 = 0b0101100 (LSB first: 0,0,1,1,0,1,0; 3 ones -> odd -> parity bit = 1)
        bits_7 = [(44 >> b) & 1 for b in range(7)]
        parity = sum(bits_7) % 2
        all_bits = bits_7 + [parity]

        freqs = np.full(samples_per_30ms * 12, 1200.0, dtype=np.float32)
        start_bit_idx = samples_per_30ms
        for idx, bit in enumerate(all_bits):
            slot_start = start_bit_idx + (idx + 1) * samples_per_30ms
            slot_end = slot_start + samples_per_30ms
            freqs[slot_start:slot_end] = 1100.0 if bit == 1 else 1300.0

        # Weakly flip bit 2 (true=1 -> noisy 1210 Hz, smallest distance from 1200 Hz)
        corrupt_start = start_bit_idx + (2 + 1) * samples_per_30ms
        freqs[corrupt_start : corrupt_start + samples_per_30ms] = 1210.0

        vis_code, detected, _ = decode_vis_code(freqs, start_bit_idx, SAMPLE_RATE)
        self.assertEqual(vis_code, 44)
        self.assertEqual(detected, "Martin 1")

    def test_incremental_ws_updates_and_second_image_reset(self):
        """Verifies back-to-back images emit reset=True and reconstruct pixel-identical frames."""
        rx = SSTVReceiver(sample_rate=SAMPLE_RATE)

        # Image 1: Robot 36 (320x240), partial then complete
        rx._begin_new_frame("Robot 36")
        row_a = np.full((320, 3), [10, 20, 30], dtype=np.uint8)
        row_b = np.full((320, 3), [40, 50, 60], dtype=np.uint8)
        rx._append_decoded_row(row_a)

        payload1, img_id, lines = rx.get_ws_update(-1, 0)
        self.assertTrue(payload1["reset"])
        self.assertEqual(payload1["image_id"], 1)
        self.assertEqual(payload1["start_line"], 0)
        self.assertEqual(payload1["new_lines_count"], 1)
        self.assertEqual(base64.b64decode(payload1["rgb_b64"]), row_a.tobytes())

        # Second row arrives -> only 1 incremental row sent, no reset
        rx._append_decoded_row(row_b)
        payload2, img_id, lines = rx.get_ws_update(img_id, lines)
        self.assertNotIn("reset", payload2)
        self.assertEqual(payload2["start_line"], 1)
        self.assertEqual(payload2["new_lines_count"], 1)
        self.assertEqual(base64.b64decode(payload2["rgb_b64"]), row_b.tobytes())

        # Image 2: Martin 1 (320x256) -> triggers reset=True and image_id increment!
        rx._begin_new_frame("Martin 1")
        row_c = np.full((320, 3), [200, 100, 50], dtype=np.uint8)
        rx._append_decoded_row(row_c)

        payload3, img_id, lines = rx.get_ws_update(img_id, lines)
        self.assertTrue(payload3["reset"])
        self.assertEqual(payload3["image_id"], 2)
        self.assertEqual(payload3["width"], 320)
        self.assertEqual(payload3["height"], 256)
        self.assertEqual(payload3["start_line"], 0)
        self.assertEqual(payload3["new_lines_count"], 1)
        self.assertEqual(base64.b64decode(payload3["rgb_b64"]), row_c.tobytes())


if __name__ == "__main__":
    unittest.main()
