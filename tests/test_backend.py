import asyncio
import base64
import io
import os
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
import serial
from PIL import Image

os.environ["K4RZO_DISABLE_AUDIO"] = "1"

import hardware as hardware
import main as app_main
from dsp import generate_cw
from sstv_rx import SSTVReceiver
from sstv_tx import SSTVTransmitter


def _make_png_b64() -> str:
    img = Image.new("RGB", (64, 48), color=(120, 180, 240))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class TestDSPAndFIFO(unittest.TestCase):
    def test_generate_cw_envelope_and_level(self):
        cw = generate_cw("K4RZO", wpm=20, freq=800, fs=48000)
        self.assertEqual(cw.dtype, np.float32)
        self.assertGreater(len(cw), 48000)
        self.assertLessEqual(float(np.max(np.abs(cw))), 0.501)
        self.assertAlmostEqual(float(cw[0]), 0.0, places=5)

    def test_generate_cw_empty(self):
        self.assertEqual(len(generate_cw("")), 0)

    def test_fast_fifo_tail_extraction(self):
        rx = SSTVReceiver()
        for i in range(500):
            rx.feed_audio_block(np.full(2048, float(i), dtype=np.float32))
        tail = rx.get_recent_samples(3000)
        self.assertEqual(len(tail), 3000)
        # Last 2048 samples are all 499.0, preceding 952 samples are 498.0
        self.assertTrue(np.all(tail[-2048:] == 499.0))
        self.assertTrue(np.all(tail[:952] == 498.0))


class TestTransmitter(unittest.TestCase):
    def test_concurrent_transmit_rejected(self):
        tx = SSTVTransmitter()
        self.assertTrue(tx.try_begin_transmission())
        self.assertFalse(tx.try_begin_transmission())
        self.assertTrue(tx.is_transmitting())

    @patch("sstv_tx.time.sleep", return_value=None)
    @patch("sstv_tx.sd")
    @patch("sstv_tx.serial.Serial")
    def test_single_serial_open_and_clean_ptt(self, mock_serial_cls, mock_sd, _mock_sleep):
        fake_ser = MagicMock()
        mock_serial_cls.return_value.__enter__.return_value = fake_ser
        mock_stream = MagicMock()
        mock_stream.active = False
        mock_sd.get_stream.return_value = mock_stream

        tx = SSTVTransmitter()
        self.assertTrue(tx.try_begin_transmission())
        tx.execute_transmission(_make_png_b64(), "robot8bw", "K4RZO")

        # Serial port opened exactly ONCE (no close-then-reopen for TX0;)
        self.assertEqual(mock_serial_cls.call_count, 1)
        written = [call.args[0] for call in fake_ser.write.call_args_list]
        self.assertEqual(written, [b"TX1;", b"TX0;"])

        status = tx.get_status()
        self.assertEqual(status["state"], "idle")
        self.assertEqual(status["last_result"], "ok")
        self.assertEqual(status["error"], "")

    @patch("sstv_tx.serial.Serial", side_effect=serial.SerialException("Port missing"))
    def test_error_reported_in_status(self, _mock_serial_cls):
        tx = SSTVTransmitter()
        tx.try_begin_transmission()
        tx.execute_transmission(_make_png_b64(), "robot8bw", "")

        status = tx.get_status()
        self.assertEqual(status["state"], "idle")
        self.assertEqual(status["last_result"], "error")
        self.assertIn("Port missing", status["error"])

    @patch("sstv_tx.time.sleep", return_value=None)
    @patch("sstv_tx.sd")
    @patch("sstv_tx.serial.Serial")
    def test_cancel_reported_and_unkeys_radio(self, mock_serial_cls, mock_sd, _mock_sleep):
        fake_ser = MagicMock()
        mock_serial_cls.return_value.__enter__.return_value = fake_ser

        tx = SSTVTransmitter()
        mock_stream = MagicMock()
        mock_stream.active = True

        def cancel_on_play(*_args, **_kwargs):
            tx.cancel()

        mock_sd.play.side_effect = cancel_on_play
        mock_sd.get_stream.return_value = mock_stream

        tx.try_begin_transmission()
        tx.execute_transmission(_make_png_b64(), "robot8bw", "K4RZO")

        status = tx.get_status()
        self.assertEqual(status["last_result"], "cancelled")
        written = [call.args[0] for call in fake_ser.write.call_args_list]
        self.assertEqual(written, [b"TX1;", b"TX0;"])
        mock_sd.stop.assert_called_once()


class TestHardware(unittest.TestCase):
    @patch("hardware.serial.Serial")
    def test_poll_tx_power_ranges(self, mock_serial_cls):
        fake_ser = MagicMock()
        mock_serial_cls.return_value.__enter__.return_value = fake_ser

        fake_ser.read_until.return_value = b"PC105.5;"
        res1 = hardware.poll_tx_power()
        self.assertEqual(res1, {"status": "success", "power": "5.5W"})

        fake_ser.read_until.return_value = b"PC2050;"
        res2 = hardware.poll_tx_power()
        self.assertEqual(res2, {"status": "success", "power": "50W"})

        fake_ser.read_until.return_value = b"PC1BAD;"
        res3 = hardware.poll_tx_power()
        self.assertEqual(res3["status"], "error")

    def test_poll_tx_power_when_cat_busy(self):
        with hardware.cat_lock:
            res = hardware.poll_tx_power()
        self.assertEqual(res["status"], "error")
        self.assertIn("busy", res["message"].lower())

    @patch("hardware.serial.Serial")
    def test_gps_ignores_invalid_fix_and_accepts_valid_gga(self, mock_serial_cls):
        fake_ser = MagicMock()
        mock_serial_cls.return_value.__enter__.return_value = fake_ser

        # First sentence has gps_qual=0 (no fix), second has gps_qual=1 (valid fix)
        fake_ser.readline.side_effect = [
            b"$GPGGA,123519,4807.038,N,01131.000,E,0,00,0.9,545.4,M,46.9,M,,*4E\r\n",
            b"$GPGGA,123520,3546.800,N,07838.400,W,1,08,0.9,100.0,M,0.0,M,,*6B\r\n",
        ]
        res = hardware.read_hardware_gps(timeout_sec=2.0)
        self.assertEqual(res["status"], "success")
        self.assertAlmostEqual(res["lat"], 35.78, places=2)
        self.assertAlmostEqual(res["lon"], -78.64, places=2)


class TestFastAPIRoutesAndWebSocket(unittest.TestCase):
    def test_transmit_endpoint_returns_409_when_busy(self):
        bg = MagicMock()
        req = app_main.TransmitRequest(image_base64=_make_png_b64(), mode="robot8bw", callsign="K4RZO")

        # Claim transmitter directly to simulate active TX
        self.assertTrue(app_main.transmitter.try_begin_transmission())
        try:
            resp = app_main.start_transmission(req, bg)
            self.assertEqual(resp.status_code, 409)
            bg.add_task.assert_not_called()
        finally:
            app_main.transmitter._finish("idle")

    def test_rx_websocket_sends_initial_and_incremental_frames(self):
        sent = []

        class FakeWebSocket:
            async def accept(self):
                pass

            async def send_json(self, data):
                sent.append(data)
                if len(sent) >= 2:
                    raise app_main.WebSocketDisconnect()

        app_main.receiver._begin_new_frame("Robot 36")
        row0 = np.full((320, 3), [11, 22, 33], dtype=np.uint8)
        app_main.receiver._append_decoded_row(row0)

        async def run_ws():
            await app_main.rx_websocket(FakeWebSocket())

        asyncio.run(run_ws())
        self.assertEqual(len(sent), 2)
        self.assertTrue(sent[0]["reset"])
        self.assertEqual(sent[0]["new_lines_count"], 1)
        self.assertEqual(base64.b64decode(sent[0]["rgb_b64"]), row0.tobytes())
        # Second tick has no new rows -> no rgb_b64 re-sent
        self.assertNotIn("rgb_b64", sent[1])


if __name__ == "__main__":
    unittest.main()
