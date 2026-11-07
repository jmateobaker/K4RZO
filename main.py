import os
import numpy as np
import base64
import io
import itertools
import time
import serial
import pynmea2
import sounddevice as sd
import soundfile as sf
import threading
from fastapi import FastAPI, BackgroundTasks
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from PIL import Image
from pysstv.color import *
from pysstv.grayscale import *
from collections import deque
import scipy.io.wavfile as wav
from scipy.signal import hilbert, butter, filtfilt

# ==========================================
# HARDWARE CONFIGURATION
# ==========================================
YAESU_PORT = "/dev/cu.usbserial-01A98BB10"
YAESU_BAUD = 38400                      # Sets baud rate to 38400

# --- LISTENER CONFIG ---
AUDIO_INPUT_INDEX = 0   # Input (Microphone/Capture) - Update if different
SAMPLE_RATE = 48000
BLOCKSIZE = 2048
BUFFER_MINUTES = 3

# Store fixed-size NumPy blocks instead of individual scalar floats to prevent GIL starvation
BLOCKS_PER_SEC = SAMPLE_RATE // BLOCKSIZE
MAX_BLOCKS = BLOCKS_PER_SEC * 60 * BUFFER_MINUTES

GPS_PORT = "/dev/cu.usbmodem101" # Replace with the port you found in Step 2
GPS_BAUD = 9600                  # Ublox devices default to 9600 baud

tx_state = "idle"       # Tracks "idle", "encoding", "transmitting", or "cw"
tx_progress = 0.0       # Tracks 0.0 to 1.0 progress
cancel_flag = False

# --- SSTV MODE DICTIONARY ---
# Maps the decimal value of the 7-bit VIS code to the mode name
VIS_MODES = {
    8: "Robot 36",
    12: "Robot 72",
    24: "Robot 24 BW",
    44: "Martin 1",
    40: "Martin 2",
    60: "Scottie 1",
    56: "Scottie 2",
    95: "PD 120",
    99: "PD 90"
}

sd.default.samplerate = SAMPLE_RATE    # Sets sample rate to 48k
sd.default.device = "USB Audio Device" # Sets default device to FTX-1
sd.default.latency = 'high'
sd.default.blocksize = BLOCKSIZE
sd.default.channels = 1

# Thread-safe rolling buffer of NumPy arrays (chunks)
audio_fifo = deque(maxlen=MAX_BLOCKS)

# --- LISTENER STATE VARIABLES ---
current_audio_level = 0.0
rx_state = "IDLE"          # Will track IDLE, SYNCING, or RECEIVING
rx_detected_mode = "None"  # Will hold "Martin 1", "PD120", etc.
rx_audio_chunks = []       # Holds incoming NumPy audio blocks during image reception
rx_lines = []              # Holds the decoded RGB pixel data

# Track how many times in a row we hear the 1900 Hz tone
leader_tone_count = 0


def get_recent_samples(num_samples: int) -> np.ndarray:
    """Safely extracts the last `num_samples` from the chunked audio_fifo."""
    if not audio_fifo:
        return np.zeros(0, dtype=np.float32)
    
    blocks_needed = (num_samples // BLOCKSIZE) + 2
    snapshot_blocks = list(audio_fifo)[-blocks_needed:]
    if not snapshot_blocks:
        return np.zeros(0, dtype=np.float32)
        
    flat = np.concatenate(snapshot_blocks)
    return flat[-num_samples:] if len(flat) >= num_samples else flat


def get_all_fifo_samples() -> np.ndarray:
    """Safely extracts the entire rolling buffer as a single 1D NumPy array."""
    if not audio_fifo:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(list(audio_fifo))


def audio_callback(indata, frames, time_info, status):
    """Continuously buffers audio in C-level blocks and calculates the live VU level."""
    global current_audio_level
    if status:
        print(f"Audio Stream Status Warning: {status}")
        
    # Copy block once in C-memory instead of boxing 48,000 Python floats/sec
    block = indata[:, 0].copy()
    current_audio_level = float(np.sqrt(np.mean(np.square(block))))
    
    # Pause RX buffering while transmitting to eliminate GIL contention during playback
    if tx_state != "idle":
        return

    audio_fifo.append(block)
    
    if rx_state == "RECEIVING":
        rx_audio_chunks.append(block)


def start_audio_listener():
    """Starts the continuous background audio stream."""
    try:
        stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            blocksize=BLOCKSIZE,
            channels=1,
            device=AUDIO_INPUT_INDEX,
            callback=audio_callback
        )
        stream.start()
        print(f"Listener Active: Buffering {BUFFER_MINUTES} minutes of audio.")
        return stream
    except Exception as e:
        print(f"Audio Input Error: {e}")
        return None


# Start the stream when the server boots
audio_stream = start_audio_listener()

app = FastAPI(title="SSTV Console")

app.mount("/static", StaticFiles(directory="static"), name="static")


class TransmitRequest(BaseModel):
    image_base64: str
    mode: str
    callsign: str = ""


MORSE_DICT = {
    'A': '.-', 'B': '-...', 'C': '-.-.', 'D': '-..', 'E': '.', 'F': '..-.', 
    'G': '--.', 'H': '....', 'I': '..', 'J': '.---', 'K': '-.-', 'L': '.-..', 
    'M': '--', 'N': '-.', 'O': '---', 'P': '.--.', 'Q': '--.-', 'R': '.-.', 
    'S': '...', 'T': '-', 'U': '..-', 'V': '...-', 'W': '.--', 'X': '-..-', 
    'Y': '-.--', 'Z': '--..', '0': '-----', '1': '.----', '2': '..---', 
    '3': '...--', '4': '....-', '5': '.....', '6': '-....', '7': '--...', 
    '8': '---..', '9': '----.', '/': '-..-.', '?': '..--..', '=': '-...-'
}


def generate_cw(text: str, wpm=20, freq=800, fs=SAMPLE_RATE):
    """Generates a clean CW audio array with anti-click envelopes."""
    dot_len = 1.2 / wpm
    t_dot = np.arange(0, dot_len, 1/fs)
    t_dash = np.arange(0, dot_len * 3, 1/fs)
    
    # 5ms Envelope to prevent audio clicks
    ramp_samples = int(0.005 * fs)
    ramp_up = np.linspace(0, 1, ramp_samples)
    ramp_down = np.linspace(1, 0, ramp_samples)
    
    def apply_envelope(tone):
        tone = tone.copy()
        if len(tone) > 2 * ramp_samples:
            tone[:ramp_samples] *= ramp_up
            tone[-ramp_samples:] *= ramp_down
        return tone

    dot_audio = apply_envelope(np.sin(2 * np.pi * freq * t_dot))
    dash_audio = apply_envelope(np.sin(2 * np.pi * freq * t_dash))
    
    silence_dot = np.zeros(len(t_dot))
    silence_letter = np.zeros(int(fs * dot_len * 3))
    silence_word = np.zeros(int(fs * dot_len * 7))
    
    audio = []
    for char in text.upper():
        if char == ' ':
            audio.append(silence_word)
            continue
        if char in MORSE_DICT:
            for symbol in MORSE_DICT[char]:
                if symbol == '.':
                    audio.append(dot_audio)
                elif symbol == '-':
                    audio.append(dash_audio)
                audio.append(silence_dot) 
            audio[-1] = silence_letter 
            
    if not audio:
        return np.zeros(0, dtype=np.float32)
    # Scale to 50% amplitude to prevent radio ALC distortion
    return (np.concatenate(audio) * 0.5).astype(np.float32)


def butter_bandpass(lowcut, highcut, fs, order=5):
    """Generates coefficients for a Butterworth bandpass filter."""
    nyq = 0.5 * fs
    low = lowcut / nyq
    high = highcut / nyq
    b, a = butter(order, [low, high], btype='band')
    return b, a


# Precompute filter coefficients once instead of recalculating every scanline
FILTER_B, FILTER_A = butter_bandpass(1100.0, 2400.0, SAMPLE_RATE, order=6)


def demodulate_fm(audio_array, fs=SAMPLE_RATE):
    """Takes raw FM audio and returns an array of instantaneous frequencies."""
    filtered_audio = filtfilt(FILTER_B, FILTER_A, audio_array)
    analytic_signal = hilbert(filtered_audio)
    instantaneous_phase = np.unwrap(np.angle(analytic_signal))
    instantaneous_frequency = (np.diff(instantaneous_phase) / (2.0 * np.pi)) * fs
    return instantaneous_frequency


def martin1_decoder_loop():
    global rx_state, rx_lines, rx_audio_chunks
    
    print("\n[>>>] Starting Martin 1 Pixel Decoder (Sub-Sample Soft-Sync PLL)...")
    rx_lines = []
    
    PIXELS = 320
    LINES = 256
    
    SYNC_T = 0.004862
    PORCH_T = 0.000572
    COLOR_T = 0.146432
    TOTAL_LINE_T = SYNC_T + (PORCH_T * 4) + (COLOR_T * 3)
    
    samples_per_pixel = (COLOR_T * SAMPLE_RATE) / PIXELS
    samples_per_line = TOTAL_LINE_T * SAMPLE_RATE
    sync_samples = int(SYNC_T * SAMPLE_RATE) # ~233 samples
    
    CHUNK_SAMPLES = int(SAMPLE_RATE * 0.8)
    exact_read_index = 0.0 
    first_sync_found = False
    
    # Local contiguous buffer assembled from rx_audio_chunks
    stream_buf = np.zeros(0, dtype=np.float32)
    
    for line_idx in range(LINES):
        if rx_state != "RECEIVING":
            break
            
        samples_needed = int(exact_read_index) + CHUNK_SAMPLES
        
        while len(stream_buf) < samples_needed:
            if rx_state != "RECEIVING":
                return
            if rx_audio_chunks:
                new_chunks = rx_audio_chunks[:]
                del rx_audio_chunks[:len(new_chunks)]
                stream_buf = np.concatenate([stream_buf, *new_chunks])
            else:
                time.sleep(0.02)
        
        base_idx = int(exact_read_index)
        frac_offset = exact_read_index - base_idx  # Preserve sub-sample precision
        
        chunk = stream_buf[base_idx : base_idx + CHUNK_SAMPLES]
        freqs = demodulate_fm(chunk, SAMPLE_RATE)
        
        if not first_sync_found:
            # 1. Cross-correlate across the chunk to find the true first 1200 Hz sync pulse
            is_sync = (freqs > 1100) & (freqs < 1300)
            sync_energy = np.convolve(is_sync.astype(float), np.ones(sync_samples), mode='valid')
            best_idx = int(np.argmax(sync_energy))
            
            if sync_energy[best_idx] > (sync_samples * 0.6):
                first_sync_found = True
                exact_read_index = float(base_idx + best_idx)
                base_idx = int(exact_read_index)
                frac_offset = 0.0
                
                # Re-slice from the newly anchored first line start
                while len(stream_buf) < base_idx + CHUNK_SAMPLES:
                    if rx_state != "RECEIVING":
                        return
                    if rx_audio_chunks:
                        new_chunks = rx_audio_chunks[:]
                        del rx_audio_chunks[:len(new_chunks)]
                        stream_buf = np.concatenate([stream_buf, *new_chunks])
                    else:
                        time.sleep(0.02)
                        
                chunk = stream_buf[base_idx : base_idx + CHUNK_SAMPLES]
                freqs = demodulate_fm(chunk, SAMPLE_RATE)
                sync_idx = 0.0
            else:
                sync_idx = 0.0
        else:
            # 2. Soft-Sync PLL: Search +/- 30 samples around expected index 50
            search_window = freqs[20 : 80 + sync_samples]
            is_sync = (search_window > 1100) & (search_window < 1300)
            sync_energy = np.convolve(is_sync.astype(float), np.ones(sync_samples), mode='valid')
            detected_offset = int(np.argmax(sync_energy)) + 20
            
            # Apply gentle 20% proportional correction to prevent horizontal jitter
            if sync_energy[detected_offset - 20] > (sync_samples * 0.6):
                error = detected_offset - (50.0 + frac_offset)
                sync_idx = 50.0 + frac_offset + (0.2 * error)
            else:
                sync_idx = 50.0 + frac_offset
        
        # Calculate exact floating-point channel start positions
        g_start = sync_idx + (SYNC_T + PORCH_T) * SAMPLE_RATE
        b_start = g_start + (COLOR_T + PORCH_T) * SAMPLE_RATE
        r_start = b_start + (COLOR_T + PORCH_T) * SAMPLE_RATE
        
        # Sub-sample linear interpolation for each pixel center
        p_offsets = (np.arange(PIXELS) + 0.5) * samples_per_pixel
        x_indices = np.arange(len(freqs))
        
        g_freqs = np.interp(g_start + p_offsets, x_indices, freqs)
        b_freqs = np.interp(b_start + p_offsets, x_indices, freqs)
        r_freqs = np.interp(r_start + p_offsets, x_indices, freqs)
        
        g = np.clip((g_freqs - 1500.0) / 800.0 * 255.0, 0, 255).astype(int)
        b = np.clip((b_freqs - 1500.0) / 800.0 * 255.0, 0, 255).astype(int)
        r = np.clip((r_freqs - 1500.0) / 800.0 * 255.0, 0, 255).astype(int)
        
        rx_lines.append(np.stack([r, g, b], axis=-1).tolist())
        
        if first_sync_found:
            # Advance using base_idx + sync_idx so fractional sub-samples are never truncated
            exact_read_index = base_idx + sync_idx + samples_per_line - 50.0
        else:
            exact_read_index += samples_per_line
        
        if line_idx % 16 == 0:
            print(f"[>>>] Decoded line {line_idx} of {LINES}...")

    print("[>>>] Image Reception Complete!")
    rx_state = "IDLE"
    rx_audio_chunks.clear()


def execute_transmission(base64_data: str, mode: str, callsign: str):
    global tx_state, tx_progress, cancel_flag
    tx_state = "encoding"
    tx_progress = 0.0
    cancel_flag = False

    modes = {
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
        "wraasesc2180": WraaseSC2180
    }
    
    if mode not in modes:
        print(f"Error: Mode '{mode}' unsupported.")
        tx_state = "idle"
        return

    try:
        image_bytes = base64.b64decode(base64_data)
        image_stream = io.BytesIO(image_bytes)
        img = Image.open(image_stream).convert('RGB')

        # Pull exact required dimensions directly from the pysstv class
        sstv_class = modes[mode]
        img = img.resize((sstv_class.WIDTH, sstv_class.HEIGHT), Image.Resampling.LANCZOS)

        print(f"Encoding {mode} ({sstv_class.WIDTH}x{sstv_class.HEIGHT}) audio...")
        sstv = sstv_class(img, SAMPLE_RATE, 16)
        
        # Generate the audio samples and scale to 50% (-6 dB) to prevent ALC distortion
        raw_samples = np.fromiter(sstv.gen_samples(), dtype=np.float32)
        audio_data = (raw_samples / 32768.0) * 0.5

        with serial.Serial(YAESU_PORT, YAESU_BAUD, timeout=0) as radio_cat:
            print("FTX-1 Transmit ON")
            radio_cat.write(b"TX1;")
            radio_cat.flush()
            time.sleep(0.5)
            
            print("Transmission started. Playing audio through radio...")
            sd.play(audio_data, SAMPLE_RATE)
            out_stream = sd.get_stream()

            # --- STREAM-ACCURATE PROGRESS TRACKING LOOP ---
            tx_state = "transmitting"
            duration = len(audio_data) / float(SAMPLE_RATE)
            start_time = time.time()
            
            while out_stream.active:
                tx_progress = min(1.0, (time.time() - start_time) / duration)
                if cancel_flag:
                    sd.stop()
                    print("SSTV Audio halted by user.")
                    break
                time.sleep(0.05)
            # ----------------------------------------------

            if not cancel_flag and callsign.strip():
                print(f"Transmitting CW ID for {callsign}...")
                tx_state = "cw"
                cw_audio = generate_cw(callsign.strip())
                sd.play(cw_audio, SAMPLE_RATE)
                cw_stream = sd.get_stream()
                
                while cw_stream.active:
                    if cancel_flag:
                        sd.stop()
                        print("CW halted by user.")
                        break
                    time.sleep(0.05)
            
        print("Complete.")
        
    except Exception as e:
        print(f"Hardware Error: {e}")

    finally:
        tx_state = "idle"
        tx_progress = 0.0
        try:
            with serial.Serial(YAESU_PORT, YAESU_BAUD, timeout=0) as ser:
                time.sleep(0.5)
                ser.write(b'TX0;')
                ser.flush()
                print("FTX-1 Transmit OFF")
        except Exception as e:
            print(f"Error during cleanup: {e}")


def vis_detector_loop():
    """Continuously monitors for the wake-up tone, then decodes the VIS handshake."""
    global rx_state, rx_detected_mode, leader_tone_count
    
    CHUNK_SIZE = 4096 
    TARGET_HZ = 1900
    freq_resolution = SAMPLE_RATE / CHUNK_SIZE
    target_bin = int(TARGET_HZ / freq_resolution)
    
    print("SSTV VIS Detector Thread Active...")
    
    while True:
        time.sleep(0.1) 
        
        if rx_state != "IDLE" or tx_state != "idle":
            continue
            
        chunk = get_recent_samples(CHUNK_SIZE)
        if len(chunk) < CHUNK_SIZE:
            continue
            
        windowed = chunk * np.hanning(CHUNK_SIZE)
        fft_mag = np.abs(np.fft.rfft(windowed))
        
        signal_power = np.max(fft_mag[target_bin - 3 : target_bin + 3])
        noise_power = np.mean(fft_mag[1:])
        
        if signal_power > (noise_power * 5) and signal_power > 5.0:
            leader_tone_count += 1
            if leader_tone_count >= 3:
                rx_state = "SYNCING"
                print("\n[>>>] 1900 Hz Leader Tone Locked! Decoding VIS...")
                
                # Wait 0.65s (instead of 1.2s) so we don't sleep past the first scanline
                time.sleep(0.65)
                
                snap_len = int(SAMPLE_RATE * 1.2)
                snapshot = get_recent_samples(snap_len)
                
                freqs = demodulate_fm(snapshot, SAMPLE_RATE)
                freqs = np.convolve(freqs, np.ones(50)/50, mode='same')
                
                start_bit_idx = -1
                for i in range(len(freqs) - int(SAMPLE_RATE * 0.1)):
                    if freqs[i] > 1600 and freqs[i+400] < 1400:
                        future_idx = i + 400 + int(SAMPLE_RATE * 0.020)
                        if freqs[future_idx] < 1500:
                            start_bit_idx = i + 400
                            break
                
                if start_bit_idx != -1:
                    print("[>>>] True Start Bit Found. Reading binary...")
                    samples_per_30ms = int(SAMPLE_RATE * 0.030)
                    read_idx = start_bit_idx + int(samples_per_30ms * 1.5)
                    
                    vis_code = 0
                    for bit in range(7):
                        if read_idx >= len(freqs):
                            break
                            
                        bit_freq = freqs[read_idx]
                        if bit_freq < 1200:
                            vis_code |= (1 << bit)
                            print(f"      Bit {bit}: 1 ({int(bit_freq)} Hz)")
                        else:
                            print(f"      Bit {bit}: 0 ({int(bit_freq)} Hz)")
                            
                        read_idx += samples_per_30ms
                    
                    detected = VIS_MODES.get(vis_code, f"Unknown ({vis_code})")
                    print(f"[>>>] VIS Decimal: {vis_code} -> MODE: {detected}")
                    
                    if detected.startswith("Unknown"):
                        print("[>>>] VIS Decode Failed. Returning to IDLE.")
                        rx_state = "IDLE"
                        leader_tone_count = 0
                    elif detected == "Martin 1":
                        rx_detected_mode = detected
                        rx_audio_chunks.clear()
                        
                        # Seed the buffer with the last 0.8s so Line 0's sync pulse is captured
                        seed_audio = get_recent_samples(int(SAMPLE_RATE * 0.8))
                        rx_audio_chunks.append(seed_audio)
                        
                        rx_state = "RECEIVING"
                        leader_tone_count = 0
                        threading.Thread(target=martin1_decoder_loop, daemon=True).start()
                    else:
                        print(f"[>>>] Mode {detected} not yet supported! Returning to IDLE.")
                        rx_state = "IDLE"
                        leader_tone_count = 0
                else:
                    print("[>>>] VIS Start Bit not found. False alarm. Returning to IDLE.")
                    rx_state = "IDLE"
                    leader_tone_count = 0
        else:
            leader_tone_count = 0


@app.get("/")
def root():
    return FileResponse('static/index.html')


@app.post("/transmit")
def start_transmission(req: TransmitRequest, background_tasks: BackgroundTasks):
    try:
        background_tasks.add_task(execute_transmission, req.image_base64, req.mode, req.callsign)
        return {"status": "success", "message": "Transmission queued! Check terminal."}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.post("/cancel")
def cancel_transmission():
    global cancel_flag
    cancel_flag = True
    return {"status": "success", "message": "Abort signal sent to radio thread."}


@app.get("/power")
def get_tx_power():
    print("Polling radio for TX power...")
    try:
        with serial.Serial(YAESU_PORT, YAESU_BAUD, timeout=0) as radio_cat:
            radio_cat.write(b"PC;")
            time.sleep(0.1)
            
            response_bytes = radio_cat.read_all()
            response_str = response_bytes.decode('ascii').strip()
            
            if response_str.startswith("PC") and response_str.endswith(";"):
                if response_str[2] == '1':
                    power_val = float(response_str[3:-1])
                elif response_str[2] == '2':
                    power_val = int(response_str[3:-1])
                else:
                    power_val = "Read error"
                return {"status": "success", "power": f"{power_val}W"}
            else:
                return {"status": "error", "message": "Radio did not return a valid power state."}
                
    except serial.SerialException:
        return {"status": "error", "message": "Could not connect to the radio via Serial."}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.get("/status")
def get_status():
    return {"state": tx_state, "progress": tx_progress}


@app.get("/gps")
def get_hardware_gps():
    try:
        with serial.Serial(GPS_PORT, GPS_BAUD, timeout=1) as gps:
            for _ in range(20):
                line = gps.readline().decode('ascii', errors='ignore').strip()
                
                if line.startswith(('$GPGGA', '$GNGGA', '$GPRMC', '$GNRMC')):
                    try:
                        msg = pynmea2.parse(line)
                        if getattr(msg, 'latitude', 0.0) != 0.0:
                            return {
                                "status": "success", 
                                "lat": msg.latitude, 
                                "lon": msg.longitude
                            }
                    except pynmea2.ParseError:
                        continue
                        
            return {"status": "error", "message": "No satellite fix yet. Ensure clear view of sky."}
            
    except serial.SerialException:
        return {"status": "error", "message": "Could not connect to Ublox GPS on USB."}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.post("/extract_audio")
def extract_buffer_to_wav():
    try:
        current_audio = get_all_fifo_samples()
        if len(current_audio) == 0:
            return {"status": "error", "message": "Buffer is empty."}
            
        temp_rx_path = f"rx_buffer_{int(time.time())}.wav"
        wav.write(temp_rx_path, SAMPLE_RATE, current_audio)
        
        return {"status": "success", "message": f"Extracted {len(current_audio) / SAMPLE_RATE:.1f} seconds of audio."}
        
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.post("/decode_buffer")
def decode_rolling_buffer():
    try:
        current_audio = get_all_fifo_samples()
        if len(current_audio) == 0:
            return {"status": "error", "message": "Audio buffer is empty."}
            
        freq_array = demodulate_fm(current_audio, SAMPLE_RATE)
        avg_freq = float(np.mean(freq_array))
        
        return {
            "status": "success", 
            "message": f"Demodulated {len(freq_array)} samples.",
            "average_hz": round(avg_freq, 1)
        }
        
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.get("/rx_status")
def get_rx_status():
    level_pct = min(100, int(current_audio_level * 300))
    return {
        "level": level_pct,
        "state": rx_state,
        "mode": rx_detected_mode
    }


@app.get("/rx_image_data")
def get_rx_image():
    return {"lines": rx_lines}


# Start the background thread when the server boots
threading.Thread(target=vis_detector_loop, daemon=True).start()


if __name__ == '__main__':
    import uvicorn
    # Set reload=False so file operations or background DSP don't trigger server restarts
    uvicorn.run("main:app", host="0.0.0.0", port=8073, reload=False)