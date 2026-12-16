const SSTV_MODES = {
    "martinm1": { w: 320, h: 256 },
    "martinm2": { w: 320, h: 256 },
    "scotties1": { w: 320, h: 256 },
    "scotties2": { w: 320, h: 256 },
    "scottiedx": { w: 320, h: 256 },
    "robot36": { w: 320, h: 240 },
    "robot8bw": { w: 160, h: 120 },
    "robot24bw": { w: 320, h: 240 },
    "pasokonp3": { w: 640, h: 496 },
    "pasokonp5": { w: 640, h: 496 },
    "pasokonp7": { w: 640, h: 496 },
    "pd90": { w: 320, h: 256 },
    "pd120": { w: 640, h: 496 },
    "pd160": { w: 512, h: 400 },
    "pd180": { w: 640, h: 496 },
    "pd240": { w: 640, h: 496 },
    "pd290": { w: 800, h: 616 },
    "wraasesc2120": { w: 320, h: 256 },
    "wraasesc2180": { w: 512, h: 256 }
};

// Cached DOM references
const dom = {
    canvas: document.getElementById('canvas'),
    cropperContainer: document.getElementById('cropperContainer'),
    cropperImage: document.getElementById('cropperImage'),
    cropPlaceholder: document.getElementById('cropPlaceholder'),
    imageUpload: document.getElementById('imageUpload'),
    sstvMode: document.getElementById('sstvMode'),
    topBarSize: document.getElementById('topBarSize'),
    bottomBarSize: document.getElementById('bottomBarSize'),
    theirCall: document.getElementById('theirCall'),
    myCall: document.getElementById('myCall'),
    callColor: document.getElementById('callColor'),
    message: document.getElementById('message'),
    msgColor: document.getElementById('msgColor'),
    btmColor: document.getElementById('btmColor'),
    bottomMessage: document.getElementById('bottomMessage'),
    gridOverride: document.getElementById('gridOverride'),
    powerLevel: document.getElementById('powerLevel'),
    locationStatus: document.getElementById('locationStatus'),
    useOverlay: document.getElementById('useOverlay'),
    overlayControls: document.getElementById('overlayControls'),
    overlayUpload: document.getElementById('overlayUpload'),
    pipSize: document.getElementById('pipSize'),
    rsvR: document.getElementById('rsvR'),
    rsvS: document.getElementById('rsvS'),
    rsvV: document.getElementById('rsvV'),
    rsvPosition: document.getElementById('rsvPosition'),
    rsvColor: document.getElementById('rsvColor'),
    transmitBtn: document.getElementById('transmitBtn'),
    cancelBtn: document.getElementById('cancelBtn'),
    statusMsg: document.getElementById('statusMsg'),
    rxVuMeter: document.getElementById('rxVuMeter'),
    rxModeText: document.getElementById('rxModeText'),
    rxSyncStatus: document.getElementById('rxSyncStatus'),
    rxCanvas: document.getElementById('rxCanvas'),
    useAsPipBtn: document.getElementById('useAsPipBtn'),
    downloadRxBtn: document.getElementById('downloadRxBtn'),
    getLocationBtn: document.getElementById('getLocationBtn'),
    fillRigMsgBtn: document.getElementById('fillRigMsgBtn'),
    pollPowerBtn: document.getElementById('pollPowerBtn'),
};

const ctx = dom.canvas.getContext('2d');
const rxCtx = dom.rxCanvas.getContext('2d');

// Separate tracking for top and bottom bar heights
let TOP_BAR = 24;
let BTM_BAR = 24;

let cropper = null;
let cropperCanvasEl = null;
let cropperImageEl = null;
let cropperSelection = null;
let cachedCroppedCanvas = null;
let cropRenderToken = 0;
let pendingCropPromise = null;
let isClampingSelection = false;

let overlayImage = null;
let pipX = null, pipY = null, pipWidth = 0, pipHeight = 0;
let isDraggingPiP = false, dragOffsetX = 0, dragOffsetY = 0;
let statusPollTimeout = null;
let statusMsgClearTimeout = null;

// --- TX WIPE ANIMATION VARIABLES ---
const offscreenCanvas = document.createElement('canvas');
const offscreenCtx = offscreenCanvas.getContext('2d', { willReadFrequently: true });
const dimCanvas = document.createElement('canvas');
const dimCtx = dimCanvas.getContext('2d', { willReadFrequently: true });
let animProgress = 0, animTargetProgress = 0;
let wipeAnimationId = null;

// --- RX WEBSOCKET & CANVAS STATE ---
let rxSocket = null;
let rxReconnectTimeout = null;
let listenTabActive = false;
let currentRxImageId = -1;
let renderedLineCount = 0;
let rxImageData = null;

function ensureRxBuffer(width, height, forceReset = false) {
    if (forceReset || !rxImageData || dom.rxCanvas.width !== width || dom.rxCanvas.height !== height) {
        dom.rxCanvas.width = width;
        dom.rxCanvas.height = height;
        rxImageData = rxCtx.createImageData(width, height);
        rxCtx.clearRect(0, 0, width, height);
        renderedLineCount = 0;
    }
}

function handleRxMessage(data) {
    // Update VU meter
    const level = data.level || 0;
    dom.rxVuMeter.style.width = level + '%';
    if (level > 85) dom.rxVuMeter.style.background = '#f44336';
    else if (level > 60) dom.rxVuMeter.style.background = '#ffeb3b';
    else dom.rxVuMeter.style.background = '#4caf50';

    // Update mode & sync status
    dom.rxModeText.innerText = `MODE: ${(data.mode || '---').toUpperCase()}`;
    dom.rxSyncStatus.innerText = data.state || 'IDLE';
    if (data.state === 'RECEIVING') dom.rxSyncStatus.style.color = '#4caf50';
    else if (data.state === 'SYNCING') dom.rxSyncStatus.style.color = '#ffeb3b';
    else dom.rxSyncStatus.style.color = '#f44336';

    const width = data.width || 320;
    const height = data.height || 256;
    const isNewImage = Boolean(data.reset) || (data.image_id !== undefined && data.image_id !== currentRxImageId);

    if (isNewImage) {
        currentRxImageId = data.image_id;
        ensureRxBuffer(width, height, true);
    }

    if (data.rgb_b64 && data.new_lines_count > 0) {
        ensureRxBuffer(width, height, false);

        const binary = atob(data.rgb_b64);
        const startLine = data.start_line || 0;
        const newLines = data.new_lines_count;
        const dst = rxImageData.data;

        let srcIdx = 0;
        for (let row = 0; row < newLines; row++) {
            const y = startLine + row;
            if (y >= height) break;
            let dstIdx = y * width * 4;
            for (let x = 0; x < width; x++) {
                dst[dstIdx] = binary.charCodeAt(srcIdx++);
                dst[dstIdx + 1] = binary.charCodeAt(srcIdx++);
                dst[dstIdx + 2] = binary.charCodeAt(srcIdx++);
                dst[dstIdx + 3] = 255;
                dstIdx += 4;
            }
        }

        // Paint only the dirty rectangle of newly arrived scanlines
        const rowsToDraw = Math.min(newLines, height - startLine);
        if (rowsToDraw > 0) {
            rxCtx.putImageData(rxImageData, 0, 0, 0, startLine, width, rowsToDraw);
        }
        renderedLineCount = Math.max(renderedLineCount, data.lines_count || (startLine + rowsToDraw));
    }
}

function connectRxWebSocket() {
    if (rxReconnectTimeout) {
        clearTimeout(rxReconnectTimeout);
        rxReconnectTimeout = null;
    }
    if (rxSocket && (rxSocket.readyState === WebSocket.OPEN || rxSocket.readyState === WebSocket.CONNECTING)) {
        return;
    }

    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${proto}//${window.location.host}/ws/rx`);
    rxSocket = ws;

    ws.onmessage = (event) => {
        try {
            handleRxMessage(JSON.parse(event.data));
        } catch (err) {
            console.error('Failed to process RX WebSocket message:', err);
        }
    };

    ws.onclose = () => {
        if (rxSocket === ws) rxSocket = null;
        if (listenTabActive) {
            rxReconnectTimeout = setTimeout(connectRxWebSocket, 1000);
        }
    };

    ws.onerror = () => {
        ws.close();
    };
}

function disconnectRxWebSocket() {
    if (rxReconnectTimeout) {
        clearTimeout(rxReconnectTimeout);
        rxReconnectTimeout = null;
    }
    if (rxSocket) {
        const ws = rxSocket;
        rxSocket = null;
        ws.close();
    }
}

// --- TAB NAVIGATION LOGIC ---
document.querySelectorAll('.tab-btn').forEach(button => {
    button.addEventListener('click', () => {
        document.querySelectorAll('.tab-btn').forEach(btn => btn.classList.remove('active'));
        document.querySelectorAll('.tab-content').forEach(tab => tab.classList.remove('active'));

        button.classList.add('active');
        const targetTab = button.getAttribute('data-target');
        document.getElementById(targetTab).classList.add('active');

        if (targetTab === 'listen-tab') {
            listenTabActive = true;
            connectRxWebSocket();
        } else {
            listenTabActive = false;
            disconnectRxWebSocket();
        }
    });
});

window.addEventListener('DOMContentLoaded', updateSSTVPreview);

function getTargetAspectRatio() {
    const mode = dom.sstvMode.value;
    const innerH = Math.max(1, SSTV_MODES[mode].h - (TOP_BAR + BTM_BAR));
    return SSTV_MODES[mode].w / innerH;
}

function clampSelectionToImage(detail, canvasEl, imageEl, aspectRatio) {
    const canvasRect = canvasEl.getBoundingClientRect();
    const imgRect = imageEl.getBoundingClientRect();
    if (imgRect.width <= 1 || imgRect.height <= 1) return null;

    const minX = Math.ceil(imgRect.left - canvasRect.left);
    const minY = Math.ceil(imgRect.top - canvasRect.top);
    const maxX = Math.floor(imgRect.right - canvasRect.left);
    const maxY = Math.floor(imgRect.bottom - canvasRect.top);
    const maxW = Math.max(1, maxX - minX);
    const maxH = Math.max(1, maxY - minY);

    let { x, y, width, height } = detail;
    if (width <= 0 || height <= 0) return null;

    // Fit within image bounds while preserving SSTV aspect ratio
    if (width > maxW || height > maxH) {
        if (maxW / maxH > aspectRatio) {
            height = maxH;
            width = height * aspectRatio;
        } else {
            width = maxW;
            height = width / aspectRatio;
        }
    }

    if (x < minX) x = minX;
    if (y < minY) y = minY;
    if (x + width > maxX) x = maxX - width;
    if (y + height > maxY) y = maxY - height;

    const eps = 1.0;
    const changed =
        Math.abs(x - detail.x) > eps ||
        Math.abs(y - detail.y) > eps ||
        Math.abs(width - detail.width) > eps ||
        Math.abs(height - detail.height) > eps;

    return changed ? { x, y, width, height } : null;
}

function refreshCroppedCanvas() {
    if (!cropperSelection || cropperSelection.width <= 0 || cropperSelection.height <= 0) {
        return Promise.resolve();
    }

    const mode = dom.sstvMode.value;
    const targetW = SSTV_MODES[mode].w;
    const innerH = Math.max(1, SSTV_MODES[mode].h - (TOP_BAR + BTM_BAR));
    const token = ++cropRenderToken;

    const promise = cropperSelection.$toCanvas({ width: targetW, height: innerH })
        .then((canvasEl) => {
            if (token !== cropRenderToken) return;
            cachedCroppedCanvas = canvasEl;
            updateSSTVPreview();
        })
        .catch((err) => {
            console.error('Failed to render cropped canvas:', err);
        });

    pendingCropPromise = promise;
    return promise;
}

function initCropperV2(imageDataUrl) {
    if (cropper) {
        cropper.destroy();
        cropper = null;
        cropperCanvasEl = null;
        cropperImageEl = null;
        cropperSelection = null;
    }

    cachedCroppedCanvas = null;
    pendingCropPromise = null;
    dom.cropPlaceholder.style.display = 'none';
    dom.cropperContainer.style.display = 'block';
    dom.cropperImage.src = imageDataUrl;

    const aspectRatio = getTargetAspectRatio();
    const CropperClass = window.Cropper.default || window.Cropper.Cropper || window.Cropper;

    // Image is locked in place (no translatable/scalable/rotatable/skewable) and zooming is disabled
    cropper = new CropperClass(dom.cropperImage, {
        container: dom.cropperContainer,
        template: `
            <cropper-canvas background scale-step="0">
                <cropper-image initial-center-size="contain"></cropper-image>
                <cropper-shade hidden></cropper-shade>
                <cropper-handle action="select" plain></cropper-handle>
                <cropper-selection initial-coverage="0.8" aspect-ratio="${aspectRatio}" movable resizable outlined>
                    <cropper-grid role="grid" bordered covered></cropper-grid>
                    <cropper-crosshair centered></cropper-crosshair>
                    <cropper-handle action="move" theme-color="rgba(255, 255, 255, 0.35)"></cropper-handle>
                    <cropper-handle action="n-resize"></cropper-handle>
                    <cropper-handle action="e-resize"></cropper-handle>
                    <cropper-handle action="s-resize"></cropper-handle>
                    <cropper-handle action="w-resize"></cropper-handle>
                    <cropper-handle action="ne-resize"></cropper-handle>
                    <cropper-handle action="nw-resize"></cropper-handle>
                    <cropper-handle action="se-resize"></cropper-handle>
                    <cropper-handle action="sw-resize"></cropper-handle>
                </cropper-selection>
            </cropper-canvas>
        `
    });

    cropperCanvasEl = cropper.getCropperCanvas();
    cropperImageEl = cropper.getCropperImage();
    cropperSelection = cropper.getCropperSelection();

    cropperSelection.addEventListener('change', (event) => {
        if (!cropperCanvasEl || !cropperImageEl) return;

        if (!isClampingSelection) {
            const clamped = clampSelectionToImage(
                event.detail,
                cropperCanvasEl,
                cropperImageEl,
                getTargetAspectRatio()
            );
            if (clamped) {
                event.preventDefault();
                isClampingSelection = true;
                queueMicrotask(() => {
                    try {
                        cropperSelection.$change(clamped.x, clamped.y, clamped.width, clamped.height);
                    } finally {
                        isClampingSelection = false;
                    }
                });
                return;
            }
        }

        // Wait until CropperSelection finishes committing event.detail to its properties
        queueMicrotask(() => refreshCroppedCanvas());
    });

    // Guarantee initial preview renders once image & initial selection are ready
    cropperImageEl.$ready().then(() => {
        queueMicrotask(() => refreshCroppedCanvas());
    });
}

window.addEventListener('resize', () => {
    if (cropperImageEl && cropperSelection) {
        cropperImageEl.$center('contain');
        cropperSelection.$initSelection(true, true);
    }
});

dom.imageUpload.addEventListener('change', (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = (event) => {
        initCropperV2(event.target.result);
        dom.transmitBtn.disabled = false;
    };
    reader.readAsDataURL(file);
});

// Unified Event Delegation for Transmitter controls
document.querySelector('.controls').addEventListener('input', (e) => {
    if (e.target.type === 'file') return;

    TOP_BAR = parseInt(dom.topBarSize?.value || 24, 10);
    BTM_BAR = parseInt(dom.bottomBarSize?.value || 24, 10);

    if (e.target.id === 'sstvMode' || e.target.id === 'topBarSize' || e.target.id === 'bottomBarSize') {
        if (cropperSelection) {
            cropperSelection.aspectRatio = getTargetAspectRatio();
            queueMicrotask(() => refreshCroppedCanvas());
        }
    }

    updateSSTVPreview();
});

function getMaidenhead(lat, lon) {
    lon += 180;
    lat += 90;
    const upper = 'ABCDEFGHIJKLMNOPQR', lower = 'abcdefghijklmnopqrstuvwx';
    let grid = upper[Math.floor(lon / 20)] + upper[Math.floor(lat / 10)];
    lon %= 20;
    lat %= 10;
    grid += Math.floor(lon / 2) + '' + Math.floor(lat / 1);
    lon %= 2;
    lat %= 1;
    grid += lower[Math.floor(lon * 12)] + lower[Math.floor(lat * 24)];
    return grid;
}

function startWipeAnimation() {
    animProgress = 0;
    cancelAnimationFrame(wipeAnimationId);
    wipeAnimation();
}

function stopWipeAnimation() {
    cancelAnimationFrame(wipeAnimationId);
    wipeAnimationId = null;
    ctx.drawImage(offscreenCanvas, 0, 0);
}

function wipeAnimation() {
    animProgress += (animTargetProgress - animProgress) * 0.1;
    if (animProgress > 1) animProgress = 1;

    const wipeY = dom.canvas.height * animProgress;

    ctx.drawImage(dimCanvas, 0, 0);

    if (wipeY > 0) {
        ctx.drawImage(
            offscreenCanvas,
            0, 0, dom.canvas.width, wipeY,
            0, 0, dom.canvas.width, wipeY
        );
    }

    ctx.fillStyle = 'rgba(0, 255, 100, 0.8)';
    ctx.fillRect(0, wipeY, dom.canvas.width, 2);

    wipeAnimationId = requestAnimationFrame(wipeAnimation);
}

// --- HARDWARE GPS LOGIC ---
dom.getLocationBtn.addEventListener('click', async () => {
    const originalText = dom.getLocationBtn.innerText;

    dom.locationStatus.innerText = 'Querying Ublox GPS...';
    dom.locationStatus.style.color = 'orange';
    dom.getLocationBtn.disabled = true;
    dom.getLocationBtn.innerText = 'Scanning satellites...';

    try {
        const response = await fetch('/gps');
        const data = await response.json();

        if (data.status === 'success') {
            const fullGrid = getMaidenhead(data.lat, data.lon);
            dom.gridOverride.value = fullGrid.substring(0, 4);
            dom.locationStatus.innerText = 'Hardware GPS Grid locked!';
            dom.locationStatus.style.color = '#4caf50';
            updateSSTVPreview();
        } else {
            dom.locationStatus.innerText = 'GPS Error: ' + data.message;
            dom.locationStatus.style.color = 'red';
        }
    } catch (err) {
        dom.locationStatus.innerText = 'Server Error: Could not reach backend.';
        dom.locationStatus.style.color = 'red';
    }

    dom.getLocationBtn.disabled = false;
    dom.getLocationBtn.innerText = originalText;
});

dom.fillRigMsgBtn.addEventListener('click', () => {
    dom.bottomMessage.value = 'Yaesu FTX-1 Mobile';
    updateSSTVPreview();
});

dom.pollPowerBtn.addEventListener('click', async () => {
    const originalText = dom.pollPowerBtn.innerText;

    dom.pollPowerBtn.innerText = 'Polling...';
    dom.pollPowerBtn.disabled = true;

    try {
        const response = await fetch('/power');
        const data = await response.json();

        if (data.status === 'success') {
            dom.powerLevel.value = `${data.power}`;
            updateSSTVPreview();
        } else {
            alert('Radio Error: ' + data.message);
        }
    } catch (err) {
        alert('Server Error: Could not reach the backend to poll power.');
    }

    dom.pollPowerBtn.innerText = originalText;
    dom.pollPowerBtn.disabled = false;
});

dom.useOverlay.addEventListener('change', (e) => {
    dom.overlayControls.style.display = e.target.checked ? 'flex' : 'none';
    updateSSTVPreview();
});

dom.overlayUpload.addEventListener('change', (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = (event) => {
        overlayImage = new Image();
        overlayImage.onload = () => {
            pipX = null;
            pipY = null;
            updateSSTVPreview();
        };
        overlayImage.src = event.target.result;
    };
    reader.readAsDataURL(file);
});

function getMousePos(cvs, evt) {
    const rect = cvs.getBoundingClientRect();
    return {
        x: (evt.clientX - rect.left) * (cvs.width / rect.width),
        y: (evt.clientY - rect.top) * (cvs.height / rect.height)
    };
}

dom.canvas.addEventListener('mousedown', (e) => {
    if (!dom.useOverlay.checked || !overlayImage) return;
    const pos = getMousePos(dom.canvas, e);
    if (pos.x >= pipX && pos.x <= pipX + pipWidth && pos.y >= pipY && pos.y <= pipY + pipHeight) {
        isDraggingPiP = true;
        dragOffsetX = pos.x - pipX;
        dragOffsetY = pos.y - pipY;
        dom.canvas.style.cursor = 'grabbing';
    }
});

dom.canvas.addEventListener('mousemove', (e) => {
    if (!dom.useOverlay.checked || !overlayImage) return;
    const pos = getMousePos(dom.canvas, e);

    if (pos.x >= pipX && pos.x <= pipX + pipWidth && pos.y >= pipY && pos.y <= pipY + pipHeight) {
        if (!isDraggingPiP) dom.canvas.style.cursor = 'grab';
    } else if (!isDraggingPiP) {
        dom.canvas.style.cursor = 'default';
    }

    if (isDraggingPiP) {
        const mode = dom.sstvMode.value;
        pipX = pos.x - dragOffsetX;
        pipY = pos.y - dragOffsetY;

        if (pipX < 0) pipX = 0;
        if (pipX + pipWidth > SSTV_MODES[mode].w) pipX = SSTV_MODES[mode].w - pipWidth;
        if (pipY < TOP_BAR) pipY = TOP_BAR;
        if (pipY + pipHeight > SSTV_MODES[mode].h - BTM_BAR) pipY = SSTV_MODES[mode].h - BTM_BAR - pipHeight;

        updateSSTVPreview();
    }
});

window.addEventListener('mouseup', () => {
    isDraggingPiP = false;
    dom.canvas.style.cursor = 'default';
});

function updateSSTVPreview() {
    const mode = dom.sstvMode.value;
    const targetW = SSTV_MODES[mode].w;
    const targetH = SSTV_MODES[mode].h;
    const innerH = targetH - (TOP_BAR + BTM_BAR);

    if (dom.canvas.width !== targetW || dom.canvas.height !== targetH) {
        dom.canvas.width = targetW;
        dom.canvas.height = targetH;
    }

    if (cachedCroppedCanvas) {
        ctx.drawImage(cachedCroppedCanvas, 0, TOP_BAR, targetW, innerH);
    } else if (cropper) {
        ctx.fillStyle = '#222';
        ctx.fillRect(0, TOP_BAR, targetW, innerH);
    } else {
        ctx.fillStyle = '#222';
        ctx.fillRect(0, TOP_BAR, targetW, innerH);
        ctx.font = 'bold 20px Arial';
        ctx.fillStyle = '#555';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText('NO IMAGE LOADED', targetW / 2, targetH / 2);
        ctx.textAlign = 'left';
    }

    ctx.fillStyle = 'black';
    ctx.fillRect(0, 0, targetW, TOP_BAR);
    ctx.fillRect(0, targetH - BTM_BAR, targetW, BTM_BAR);

    // Format Top Bar Text
    ctx.font = `bold ${Math.floor(TOP_BAR * 0.85)}px Arial`;
    ctx.textBaseline = 'middle';

    const theirs = dom.theirCall?.value.trim().toUpperCase() || '';
    const mine = dom.myCall?.value.trim().toUpperCase() || '';
    const callColor = dom.callColor?.value || '#ffffff';

    let callText = '';
    if (theirs && mine) callText = `${theirs} de ${mine}`;
    else if (mine) callText = mine;
    else if (theirs) callText = theirs;

    if (callText) {
        ctx.fillStyle = callColor;
        ctx.fillText(callText, 10, TOP_BAR / 2);
    }

    const msg = dom.message?.value.trim() || '';
    const msgColor = dom.msgColor?.value || '#ffff00';

    if (msg) {
        ctx.fillStyle = msgColor;
        ctx.fillText(msg, targetW - ctx.measureText(msg).width - 10, TOP_BAR / 2);
    }

    // Format Bottom Bar Text
    ctx.font = `bold ${Math.floor(BTM_BAR * 0.85)}px Arial`;
    ctx.textBaseline = 'bottom';
    ctx.fillStyle = dom.btmColor?.value || '#ffffff';

    const btmMsg = dom.bottomMessage?.value.trim() || '';
    const gridVal = dom.gridOverride?.value.trim() || '';
    const pwrVal = dom.powerLevel?.value.trim() || '';
    const bottomText = [btmMsg, gridVal, pwrVal].filter(Boolean).join(' | ');

    if (bottomText) {
        const btmWidth = ctx.measureText(bottomText).width;
        ctx.fillText(bottomText, (targetW - btmWidth) / 2, targetH - (BTM_BAR * 0.1));
    }

    if (dom.useOverlay?.checked && overlayImage) {
        const sizeRatio = parseFloat(dom.pipSize?.value || 0.30);

        pipWidth = targetW * sizeRatio;
        pipHeight = (overlayImage.height / overlayImage.width) * pipWidth;

        if (pipX === null || pipY === null) {
            pipX = targetW - pipWidth - 10;
            pipY = targetH - BTM_BAR - pipHeight - 25;
        } else {
            if (pipX < 0) pipX = 0;
            if (pipX + pipWidth > targetW) pipX = targetW - pipWidth;
            if (pipY < TOP_BAR) pipY = TOP_BAR;
            if (pipY + pipHeight > targetH - BTM_BAR) pipY = targetH - BTM_BAR - pipHeight;
        }

        ctx.fillStyle = 'white';
        ctx.fillRect(pipX - 2, pipY - 2, pipWidth + 4, pipHeight + 4);
        ctx.drawImage(overlayImage, pipX, pipY, pipWidth, pipHeight);

        const rsv = `${dom.rsvR?.value || '5'}${dom.rsvS?.value || '9'}${dom.rsvV?.value || '5'}`;
        const rsvPosition = dom.rsvPosition?.value || 'below';
        const rsvColor = dom.rsvColor?.value || '#ffff00';
        const replyText = `RSV: ${rsv}`;

        const textY = rsvPosition === 'above' ? pipY - 12 : pipY + pipHeight + 14;

        ctx.font = 'bold 16px Arial';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.lineWidth = 4;
        ctx.strokeStyle = 'black';

        ctx.strokeText(replyText, pipX + (pipWidth / 2), textY);
        ctx.fillStyle = rsvColor;
        ctx.fillText(replyText, pipX + (pipWidth / 2), textY);
        ctx.textAlign = 'left';
    }

    if (mode.includes('bw')) {
        const imageData = ctx.getImageData(0, 0, targetW, targetH);
        const data = imageData.data;

        for (let i = 0; i < data.length; i += 4) {
            const gray = data[i] * 0.2126 + data[i + 1] * 0.7152 + data[i + 2] * 0.0722;
            data[i] = gray;
            data[i + 1] = gray;
            data[i + 2] = gray;
        }

        ctx.putImageData(imageData, 0, 0);
    }
}

function resetTransmitUI(message, color, autoClearMs = 0) {
    dom.transmitBtn.disabled = false;
    dom.cancelBtn.disabled = true;
    dom.cancelBtn.style.backgroundColor = '#555';
    dom.statusMsg.innerText = message || '';
    dom.statusMsg.style.color = color || '#4caf50';

    if (statusPollTimeout) {
        clearTimeout(statusPollTimeout);
        statusPollTimeout = null;
    }
    if (statusMsgClearTimeout) {
        clearTimeout(statusMsgClearTimeout);
        statusMsgClearTimeout = null;
    }
    if (autoClearMs > 0) {
        statusMsgClearTimeout = setTimeout(() => {
            dom.statusMsg.innerText = '';
        }, autoClearMs);
    }
}

async function pollTransmitStatus() {
    try {
        const statRes = await fetch('/status');
        const statData = await statRes.json();

        if (statData.state === 'encoding') {
            dom.statusMsg.innerText = 'Encoding Audio...';
        } else if (statData.state === 'transmitting') {
            dom.statusMsg.innerText = 'Broadcasting Image...';
            animTargetProgress = statData.progress;
            if (!wipeAnimationId) startWipeAnimation();
        } else if (statData.state === 'cw') {
            dom.statusMsg.innerText = 'Transmitting CW ID...';
            animTargetProgress = 1.0;
        } else if (statData.state === 'idle') {
            animTargetProgress = 1.0;
            stopWipeAnimation();

            if (statData.last_result === 'error') {
                resetTransmitUI(`TX Error: ${statData.error || 'Unknown hardware error'}`, 'red');
            } else if (statData.last_result === 'cancelled') {
                resetTransmitUI('Transmission Cancelled.', 'orange', 4000);
            } else {
                resetTransmitUI('Transmission Complete!', '#4caf50', 4000);
            }
            return;
        }
    } catch (err) {
        // Retry on transient fetch blip
    }

    statusPollTimeout = setTimeout(pollTransmitStatus, 500);
}

dom.transmitBtn.addEventListener('click', async () => {
    if (pendingCropPromise) {
        await pendingCropPromise;
    }

    dom.transmitBtn.disabled = true;
    dom.cancelBtn.disabled = false;
    dom.cancelBtn.style.backgroundColor = '#f44336';

    if (statusMsgClearTimeout) {
        clearTimeout(statusMsgClearTimeout);
        statusMsgClearTimeout = null;
    }

    // Prepare offscreen canvases for the wipe animation
    offscreenCanvas.width = dom.canvas.width;
    offscreenCanvas.height = dom.canvas.height;
    offscreenCtx.drawImage(dom.canvas, 0, 0);
    dimCanvas.width = dom.canvas.width;
    dimCanvas.height = dom.canvas.height;
    dimCtx.drawImage(dom.canvas, 0, 0);

    const imgData = dimCtx.getImageData(0, 0, dimCanvas.width, dimCanvas.height);
    const data = imgData.data;
    for (let i = 0; i < data.length; i += 4) {
        const gray = data[i] * 0.2126 + data[i + 1] * 0.7152 + data[i + 2] * 0.0722;
        data[i] = (data[i] * 0.3) + (gray * 0.2);
        data[i + 1] = (data[i + 1] * 0.3) + (gray * 0.2);
        data[i + 2] = (data[i + 2] * 0.3) + (gray * 0.2);
    }
    dimCtx.putImageData(imgData, 0, 0);

    dom.statusMsg.innerText = 'Encoding Audio...';
    dom.statusMsg.style.color = '#4caf50';

    const base64Data = dom.canvas.toDataURL('image/png').split(',')[1];
    const theirs = dom.theirCall.value.trim().toUpperCase();
    const mine = dom.myCall.value.trim().toUpperCase();
    const cwCallsign = theirs ? `${theirs} DE ${mine}` : mine;

    try {
        const response = await fetch('/transmit', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                image_base64: base64Data,
                mode: dom.sstvMode.value,
                callsign: cwCallsign
            })
        });
        const result = await response.json();

        if (response.ok && result.status === 'success') {
            statusPollTimeout = setTimeout(pollTransmitStatus, 250);
        } else {
            resetTransmitUI('Server Error: ' + (result.message || response.statusText), 'red');
        }
    } catch (err) {
        resetTransmitUI('Error initiating transmission.', 'red');
    }
});

dom.cancelBtn.addEventListener('click', async () => {
    dom.cancelBtn.disabled = true;
    dom.cancelBtn.style.backgroundColor = '#555';
    dom.statusMsg.innerText = 'Halting Transmission...';
    dom.statusMsg.style.color = 'orange';

    try {
        await fetch('/cancel', { method: 'POST' });
    } catch (err) {
        alert('Could not communicate with the server to cancel!');
        resetTransmitUI('Cancel failed. Check terminal.', 'red');
    }
});

// --- ONE-CLICK SEND RX IMAGE TO PIP OVERLAY ---
dom.useAsPipBtn?.addEventListener('click', () => {
    if (renderedLineCount === 0) {
        alert('No received image on canvas yet!');
        return;
    }

    const dataUrl = dom.rxCanvas.toDataURL('image/png');
    overlayImage = new Image();
    overlayImage.onload = () => {
        pipX = null;
        pipY = null;

        dom.useOverlay.checked = true;
        dom.overlayControls.style.display = 'flex';

        updateSSTVPreview();
        document.querySelector('.tab-btn[data-target="transmit-tab"]')?.click();
    };
    overlayImage.src = dataUrl;
});

// --- ONE-CLICK DOWNLOAD RX IMAGE AS PNG ---
dom.downloadRxBtn?.addEventListener('click', () => {
    if (renderedLineCount === 0) {
        alert('No received image on canvas yet!');
        return;
    }

    const link = document.createElement('a');
    const modeText = dom.rxModeText.innerText.replace('MODE: ', '').trim().replace(/\s+/g, '_');
    const timestamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);

    link.download = `SSTV_RX_${modeText}_${timestamp}.png`;
    link.href = dom.rxCanvas.toDataURL('image/png');
    link.click();
});
