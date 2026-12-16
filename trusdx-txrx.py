#!/usr/bin/env python3
# de SQ3SWF 2023

from collections import deque
import threading
import time

import pyaudio
import serial

## change these (if you need to)
audio_tx_rate = 11525
audio_rx_rate = 7820
device_index = 0
serial_port = "/dev/cu.wchusbserial110"
##

buf = deque()    # O(1) FIFO buffer for received audio
urs = [0]        # underrun counter
tx_status = [False]
stop_event = threading.Event()


def receive_serial_audio(serport):
    while not stop_event.is_set():
        d = serport.read(500)
        if d:
            buf.append(d)


def play_receive_audio(pastream):
    while not stop_event.is_set():
        if len(buf) < 2:
            print(f"UNDERRUN #{urs[0]} - refilling")
            urs[0] += 1
            while len(buf) < 10 and not stop_event.is_set():
                time.sleep(0.01)
            if stop_event.is_set():
                break
        pastream.write(buf.popleft())


def transmit_audio_via_serial(pastream, serport):
    while not stop_event.is_set():
        samples = pastream.read(500, exception_on_overflow=False)
        # Unsigned 8-bit silence is all 128; transmit whenever any sample deviates from 128
        if min(samples) != 128 or max(samples) != 128:
            if not tx_status[0]:
                tx_status[0] = True
                print("TX ON")
                serport.write(b"UA1;TX0;")
            serport.write(samples)
            print(len(samples), min(samples), max(samples))
        elif tx_status[0]:
            time.sleep(0.1)
            serport.write(b";RX;;RX;;RX;")
            tx_status[0] = False
            print("TX OFF")


def main():
    pa = pyaudio.PyAudio()
    in_stream = None
    out_stream = None
    ser = None

    try:
        in_stream = pa.open(
            format=pyaudio.paUInt8,
            channels=1,
            rate=audio_tx_rate,
            input_device_index=device_index,
            input=True,
        )
        out_stream = pa.open(
            format=pyaudio.paInt8,
            channels=1,
            rate=audio_rx_rate,
            output_device_index=device_index,
            output=True,
        )
        ser = serial.Serial(serial_port, 115200, timeout=0.5)

        time.sleep(3)  # wait for device to start after opening serial port
        ser.write(b"UA1;")  # enable audio streaming

        threading.Thread(target=receive_serial_audio, args=(ser,), daemon=True).start()
        threading.Thread(target=play_receive_audio, args=(out_stream,), daemon=True).start()
        threading.Thread(target=transmit_audio_via_serial, args=(in_stream, ser), daemon=True).start()

        ts = time.time()
        while True:
            print(f"{int(time.time() - ts)} BUF: {len(buf)}")
            time.sleep(10)
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        stop_event.set()
        if in_stream is not None:
            in_stream.stop_stream()
            in_stream.close()
        if out_stream is not None:
            out_stream.stop_stream()
            out_stream.close()
        if ser is not None and ser.is_open:
            ser.close()
        pa.terminate()


if __name__ == "__main__":
    main()
