import asyncio
from contextlib import asynccontextmanager

import sounddevice as sd
from fastapi import BackgroundTasks, FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import AUDIO_OUTPUT_DEVICE, BLOCKSIZE, SAMPLE_RATE, resolve_audio_device
from hardware import poll_tx_power, read_hardware_gps
from sstv_rx import SSTVReceiver
from sstv_tx import SSTVTransmitter


def _configure_audio_defaults() -> None:
    """Applies safe default sounddevice settings without crashing if hardware is absent."""
    try:
        sd.default.samplerate = SAMPLE_RATE
        sd.default.latency = "high"
        sd.default.blocksize = BLOCKSIZE
        sd.default.channels = 1
        out_dev = resolve_audio_device(AUDIO_OUTPUT_DEVICE, kind="output")
        if out_dev is not None:
            sd.default.device = out_dev
    except Exception as e:
        print(f"Audio defaults configuration warning: {e}")


transmitter = SSTVTransmitter()
receiver = SSTVReceiver(is_tx_active=transmitter.is_transmitting)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _configure_audio_defaults()
    receiver.start()
    try:
        yield
    finally:
        receiver.stop()


app = FastAPI(title="SSTV Console", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")


class TransmitRequest(BaseModel):
    image_base64: str
    mode: str
    callsign: str = ""


@app.get("/")
def root():
    return FileResponse("static/index.html")


@app.post("/transmit")
def start_transmission(req: TransmitRequest, background_tasks: BackgroundTasks):
    if not transmitter.try_begin_transmission():
        return JSONResponse(
            status_code=409,
            content={"status": "error", "message": "A transmission is already in progress."},
        )

    background_tasks.add_task(
        transmitter.execute_transmission,
        req.image_base64,
        req.mode,
        req.callsign,
    )
    return {"status": "success", "message": "Transmission queued! Check terminal."}


@app.post("/cancel")
def cancel_transmission():
    transmitter.cancel()
    return {"status": "success", "message": "Abort signal sent to radio thread."}


@app.get("/status")
def get_status():
    return transmitter.get_status()


@app.get("/power")
def get_tx_power():
    return poll_tx_power()


@app.get("/gps")
def get_hardware_gps():
    return read_hardware_gps()


@app.get("/rx_status")
def get_rx_status():
    return receiver.get_status()


@app.websocket("/ws/rx")
async def rx_websocket(websocket: WebSocket):
    """Streams live VU level, RX state, and incremental base64 RGB scanlines at ~20 Hz."""
    await websocket.accept()
    client_image_id = -1
    client_lines = 0

    try:
        while True:
            payload, client_image_id, client_lines = receiver.get_ws_update(
                client_image_id, client_lines
            )
            await websocket.send_json(payload)
            await asyncio.sleep(0.05)
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    except Exception as e:
        print(f"RX WebSocket closed with error: {e}")


if __name__ == "__main__":
    import uvicorn

    # Set reload=False so file operations or background DSP don't trigger server restarts
    uvicorn.run("main:app", host="0.0.0.0", port=8073, reload=False)
