from functools import lru_cache
from typing import List, Tuple

import numpy as np
from scipy.fft import next_fast_len
from scipy.signal import butter, hilbert, sosfiltfilt

from config import MORSE_DICT, SAMPLE_RATE, VIS_MODES


@lru_cache(maxsize=8)
def get_bandpass_sos(lowcut: float = 1100.0, highcut: float = 2400.0, fs: int = SAMPLE_RATE, order: int = 6):
    """Generates and caches numerically stable SOS coefficients for a Butterworth bandpass filter."""
    return butter(order, [lowcut, highcut], btype="band", fs=fs, output="sos")


def demodulate_fm(audio_array: np.ndarray, fs: int = SAMPLE_RATE) -> np.ndarray:
    """Takes raw FM audio and returns instantaneous frequencies (Hz) via SOS bandpass + fast Hilbert."""
    n = len(audio_array)
    if n < 32:
        return np.zeros(0, dtype=np.float32)

    sos = get_bandpass_sos(1100.0, 2400.0, fs, order=6)
    filtered_audio = sosfiltfilt(sos, audio_array)

    # Pad FFT length to next_fast_len to avoid slow prime-factor FFTs
    n_fft = next_fast_len(n)
    analytic_signal = hilbert(filtered_audio, N=n_fft)[:n]

    instantaneous_phase = np.unwrap(np.angle(analytic_signal))
    instantaneous_frequency = (np.diff(instantaneous_phase) / (2.0 * np.pi)) * fs
    return instantaneous_frequency


def ycrcb_to_rgb(y_val: np.ndarray, ry_val: np.ndarray, by_val: np.ndarray) -> np.ndarray:
    """Converts SSTV Y, R-Y (Cr), and B-Y (Cb) arrays (0-255) to a (width, 3) uint8 RGB array."""
    y = y_val.astype(np.float32)
    cr = ry_val.astype(np.float32) - 128.0
    cb = by_val.astype(np.float32) - 128.0

    r = np.clip(y + 1.402 * cr, 0, 255).astype(np.uint8)
    g = np.clip(y - 0.344136 * cb - 0.714136 * cr, 0, 255).astype(np.uint8)
    b = np.clip(y + 1.772 * cb, 0, 255).astype(np.uint8)
    return np.stack([r, g, b], axis=-1)


def find_vis_start_bit(freqs: np.ndarray, fs: int = SAMPLE_RATE) -> int:
    """Vectorized search for the 1900 Hz leader -> 1200 Hz 30 ms VIS start bit.

    Verifies both a sustained 1900 Hz leader immediately preceding the drop and a
    sustained 1200 Hz pulse (~22+ ms) after the drop so silence, static, and the
    10 ms leader break are reliably rejected.
    """
    leader_len = int(fs * 0.045)   # 45 ms of 1900 Hz leader before drop
    trans_margin = int(fs * 0.004) # 4 ms transition margin around the edge
    start_len = int(fs * 0.022)    # 22 ms of 1200 Hz start bit (rejects 10 ms break)
    margin_end = int(fs * 0.10)

    n = len(freqs)
    min_k = leader_len + trans_margin
    max_k = n - max(margin_end, start_len + trans_margin + 1)
    if max_k <= min_k:
        return -1

    is_leader = ((freqs > 1750.0) & (freqs < 2050.0)).astype(np.int32)
    is_sync = ((freqs > 1050.0) & (freqs < 1350.0)).astype(np.int32)

    cs_leader = np.concatenate(([0], np.cumsum(is_leader)))
    cs_sync = np.concatenate(([0], np.cumsum(is_sync)))

    ks = np.arange(min_k, max_k)
    leader_hits = cs_leader[ks - trans_margin] - cs_leader[ks - trans_margin - leader_len]
    sync_hits = cs_sync[ks + trans_margin + start_len] - cs_sync[ks + trans_margin]

    valid = (leader_hits >= int(leader_len * 0.75)) & (sync_hits >= int(start_len * 0.75))
    matches = np.flatnonzero(valid)
    if len(matches) == 0:
        return -1

    # Pick the highest-scoring edge point within the first contiguous valid cluster
    cluster_end = 0
    while cluster_end + 1 < len(matches) and matches[cluster_end + 1] - matches[cluster_end] <= int(fs * 0.01):
        cluster_end += 1

    cluster = matches[: cluster_end + 1]
    scores = (leader_hits[cluster] / float(leader_len)) + (sync_hits[cluster] / float(start_len))
    best_rel = int(cluster[int(np.argmax(scores))])
    return int(ks[best_rel])


def decode_vis_code(freqs: np.ndarray, start_bit_idx: int, fs: int = SAMPLE_RATE) -> Tuple[int, str, List[int]]:
    """Decodes the 7-bit VIS code + even parity bit with soft single-bit recovery."""
    samples_per_30ms = int(fs * 0.030)
    half_win = int(samples_per_30ms * 0.25)

    bits: List[int] = []
    bit_confidences: List[float] = []
    read_idx = start_bit_idx + int(samples_per_30ms * 1.5)

    for bit in range(8):
        if read_idx >= len(freqs):
            break

        win_start = max(0, read_idx - half_win)
        win_end = min(len(freqs), read_idx + half_win)
        bit_freq = float(np.median(freqs[win_start:win_end]))

        bit_val = 1 if bit_freq < 1200.0 else 0
        confidence = abs(bit_freq - 1200.0)
        bits.append(bit_val)
        bit_confidences.append(confidence)

        label = "Parity" if bit == 7 else f"Bit {bit}"
        print(f"      {label}: {bit_val} ({int(bit_freq)} Hz)")
        read_idx += samples_per_30ms

    vis_code = sum((bits[b] << b) for b in range(min(7, len(bits))))
    if len(bits) == 8 and (sum(bits) % 2 != 0):
        weakest_bit = int(np.argmin(bit_confidences[:7]))
        candidate = vis_code ^ (1 << weakest_bit)
        if candidate in VIS_MODES:
            print(f"[+] Parity recovered bit {weakest_bit}: {vis_code} -> {candidate}")
            vis_code = candidate

    detected = VIS_MODES.get(vis_code, f"Unknown ({vis_code})")
    return vis_code, detected, bits


def generate_cw(text: str, wpm: int = 20, freq: float = 800.0, fs: int = SAMPLE_RATE) -> np.ndarray:
    """Generates a clean CW audio array with 5 ms anti-click envelopes."""
    dot_len = 1.2 / wpm
    t_dot = np.arange(0, dot_len, 1.0 / fs)
    t_dash = np.arange(0, dot_len * 3, 1.0 / fs)

    ramp_samples = int(0.005 * fs)
    ramp_up = np.linspace(0.0, 1.0, ramp_samples)
    ramp_down = np.linspace(1.0, 0.0, ramp_samples)

    def apply_envelope(tone: np.ndarray) -> np.ndarray:
        out = tone.copy()
        if len(out) > 2 * ramp_samples:
            out[:ramp_samples] *= ramp_up
            out[-ramp_samples:] *= ramp_down
        return out

    dot_audio = apply_envelope(np.sin(2.0 * np.pi * freq * t_dot))
    dash_audio = apply_envelope(np.sin(2.0 * np.pi * freq * t_dash))

    silence_dot = np.zeros(len(t_dot))
    silence_letter = np.zeros(int(fs * dot_len * 3))
    silence_word = np.zeros(int(fs * dot_len * 7))

    audio = []
    for char in text.upper():
        if char == " ":
            audio.append(silence_word)
            continue
        if char in MORSE_DICT:
            for symbol in MORSE_DICT[char]:
                if symbol == ".":
                    audio.append(dot_audio)
                elif symbol == "-":
                    audio.append(dash_audio)
                audio.append(silence_dot)
            audio[-1] = silence_letter

    if not audio:
        return np.zeros(0, dtype=np.float32)

    # Scale to 50% amplitude to prevent radio ALC distortion
    return (np.concatenate(audio) * 0.5).astype(np.float32)
