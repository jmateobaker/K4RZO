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
    "pd120": { w: 640, h: 480 },
    "pd160": { w: 512, h: 384 },
    "pd180": { w: 640, h: 480 },
    "pd240": { w: 640, h: 480 },
    "pd290": { w: 800, h: 616 },
    "wraasesc2120": { w: 320, h: 256 },
    "wraasesc2180": { w: 512, h: 256 }
};

// Use separate tracking for the top and bottom heights
let TOP_BAR = 24;
let BTM_BAR = 24;

let cropper = null;
let locationText = "Location: Unknown";
let overlayImage = null;
let pipX = null, pipY = null, pipWidth = 0, pipHeight = 0;
let isDraggingPiP = false, dragOffsetX = 0, dragOffsetY = 0;

const canvas = document.getElementById('canvas');
const ctx = canvas.getContext('2d');
const cropperImage = document.getElementById('cropperImage');
const transmitBtn = document.getElementById('transmitBtn');
const cancelBtn = document.getElementById('cancelBtn');
const useOverlayCheckbox = document.getElementById('useOverlay');
let statusPollInterval = null;

// --- ANIMATION VARIABLES ---
const offscreenCanvas = document.createElement('canvas');
const offscreenCtx = offscreenCanvas.getContext('2d', { willReadFrequently: true });
const dimCanvas = document.createElement('canvas');
const dimCtx = dimCanvas.getContext('2d', { willReadFrequently: true });
let animProgress = 0, animTargetProgress = 0;
let wipeAnimationId = null;

// --- TAB NAVIGATION LOGIC ---
let audioPollInterval = null; // Track the polling loop
let renderedLineCount = 0;    // Track how many RX scanlines are currently drawn on canvas

document.querySelectorAll('.tab-btn').forEach(button => {
    button.addEventListener('click', () => {
        // Remove active class from all buttons and tab contents
        document.querySelectorAll('.tab-btn').forEach(btn => btn.classList.remove('active'));
        document.querySelectorAll('.tab-content').forEach(tab => tab.classList.remove('active'));
        
        // Add active class to the clicked button and its target tab
        button.classList.add('active');
        const targetTab = button.getAttribute('data-target');
        document.getElementById(targetTab).classList.add('active');

        // --- UPDATED: RX Status & VU Polling ---
        if (targetTab === 'listen-tab') {
            if (audioPollInterval) clearInterval(audioPollInterval);
            
            // Poll at 20fps for a responsive VU meter
            audioPollInterval = setInterval(async () => {
                try {
                    const res = await fetch('/rx_status');
                    const data = await res.json();
                    
                    // Update VU Meter
                    const bar = document.getElementById('rxVuMeter');
                    bar.style.width = data.level + '%';
                    if (data.level > 85) bar.style.background = '#f44336';
                    else if (data.level > 60) bar.style.background = '#ffeb3b';
                    else bar.style.background = '#4caf50';

                    // Update Status Text
                    document.getElementById('rxModeText').innerText = `MODE: ${data.mode.toUpperCase()}`;
                    const statusEl = document.getElementById('rxSyncStatus');
                    statusEl.innerText = data.state;
                    
                    if (data.state === "RECEIVING") statusEl.style.color = "#4caf50";
                    else if (data.state === "SYNCING") statusEl.style.color = "#ffeb3b";
                    else statusEl.style.color = "#f44336";

                    if (data.lines_count > renderedLineCount) {
                        const imgRes = await fetch('/rx_image_data');
                        const imgData = await imgRes.json();
                        
                        if (imgData.lines && imgData.lines.length > 0) {
                            const rxCanvas = document.getElementById('rxCanvas');
                            const width = data.width || imgData.lines[0].length;
                            const height = data.height || 256;

                            // Dynamically resize canvas if mode dimensions changed (e.g. PD 120 or Robot 36)
                            if (rxCanvas.width !== width || rxCanvas.height !== height) {
                                rxCanvas.width = width;
                                rxCanvas.height = height;
                            }

                            const rxCtx = rxCanvas.getContext('2d');
                            const img = rxCtx.createImageData(width, height);
                            
                            for (let y = 0; y < imgData.lines.length && y < height; y++) {
                                for (let x = 0; x < width; x++) {
                                    const pixel = imgData.lines[y][x];
                                    const idx = (y * width + x) * 4;
                                    img.data[idx] = pixel[0];     // Red
                                    img.data[idx+1] = pixel[1];   // Green
                                    img.data[idx+2] = pixel[2];   // Blue
                                    img.data[idx+3] = 255;        // Alpha (Solid)
                                }
                            }
                            rxCtx.putImageData(img, 0, 0);
                            renderedLineCount = imgData.lines.length;
                        }
                    }

                    // Fetch and draw whenever the backend has more lines than the canvas (even if state just flipped to IDLE)
                    if (data.lines_count > renderedLineCount) {
                        const imgRes = await fetch('/rx_image_data');
                        const imgData = await imgRes.json();
                        
                        if (imgData.lines && imgData.lines.length > 0) {
                            const rxCanvas = document.getElementById('rxCanvas');
                            const rxCtx = rxCanvas.getContext('2d');
                            const width = imgData.lines[0].length;
                            const height = rxCanvas.height;
                            const img = rxCtx.createImageData(width, height);
                            
                            for (let y = 0; y < imgData.lines.length; y++) {
                                for (let x = 0; x < width; x++) {
                                    const pixel = imgData.lines[y][x];
                                    const idx = (y * width + x) * 4;
                                    img.data[idx] = pixel[0];     // Red
                                    img.data[idx+1] = pixel[1];   // Green
                                    img.data[idx+2] = pixel[2];   // Blue
                                    img.data[idx+3] = 255;        // Alpha (Solid)
                                }
                            }
                            rxCtx.putImageData(img, 0, 0);
                            renderedLineCount = imgData.lines.length;
                        }
                    }
                } catch (err) {}
            }, 50);
        } else {
            if (audioPollInterval) {
                clearInterval(audioPollInterval);
                audioPollInterval = null;
            }
        }
    });
});

window.addEventListener('DOMContentLoaded', updateSSTVPreview);

document.getElementById('imageUpload').addEventListener('change', (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = (event) => {
        document.getElementById('cropPlaceholder').style.display = "none";
        cropperImage.style.display = "block";
        cropperImage.src = event.target.result;
        if (cropper) cropper.destroy();

        const mode = document.getElementById('sstvMode').value;
        cropper = new Cropper(cropperImage, {
            // --- NEW MATH: Exact pixel ratio, no 4:3 stretching ---
            aspectRatio: SSTV_MODES[mode].w / (SSTV_MODES[mode].h - (TOP_BAR + BTM_BAR)),
            viewMode: 1, 
            background: false, 
            crop: updateSSTVPreview
        });
        transmitBtn.disabled = false;
    }
    reader.readAsDataURL(file);
});

// Unified Event Delegation
document.querySelector('.controls').addEventListener('input', (e) => {
    if (e.target.type === 'file') return;
    
    TOP_BAR = parseInt(document.getElementById('topBarSize')?.value || 24);
    BTM_BAR = parseInt(document.getElementById('bottomBarSize')?.value || 24);

    if ((e.target.id === 'sstvMode' || e.target.id === 'topBarSize' || e.target.id === 'bottomBarSize') && cropper) {
        const mode = document.getElementById('sstvMode').value;
        // --- NEW MATH: Exact pixel ratio, no 4:3 stretching ---
        cropper.setAspectRatio(SSTV_MODES[mode].w / (SSTV_MODES[mode].h - (TOP_BAR + BTM_BAR)));
    }
    
    updateSSTVPreview();
});

function getMaidenhead(lat, lon) {
    lon += 180; lat += 90;
    const upper = "ABCDEFGHIJKLMNOPQR", lower = "abcdefghijklmnopqrstuvwx";
    let grid = upper[Math.floor(lon / 20)] + upper[Math.floor(lat / 10)];
    lon %= 20; lat %= 10;
    grid += Math.floor(lon / 2) + "" + Math.floor(lat / 1);
    lon %= 2; lat %= 1;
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
    ctx.drawImage(offscreenCanvas, 0, 0); // Restore pristine image instantly
}

function wipeAnimation() {
    // Smoothly catch the animation up to the Python backend's progress
    animProgress += (animTargetProgress - animProgress) * 0.1;
    if (animProgress > 1) animProgress = 1;

    const wipeY = canvas.height * animProgress;

    // 1. Draw the full dimmed/desaturated image as the background
    ctx.drawImage(dimCanvas, 0, 0);

    // 2. Slice the bright, full-color image perfectly over the top
    if (wipeY > 0) {
        ctx.drawImage(offscreenCanvas,
            0, 0, canvas.width, wipeY,  // The source slice coordinates
            0, 0, canvas.width, wipeY   // The destination coordinates
        );
    }

    // 3. Draw a glowing green scanline on the leading edge
    ctx.fillStyle = "rgba(0, 255, 100, 0.8)";
    ctx.fillRect(0, wipeY, canvas.width, 2);

    wipeAnimationId = requestAnimationFrame(wipeAnimation);
}

// --- UPDATED HARDWARE GPS LOGIC ---
document.getElementById('getLocationBtn').addEventListener('click', async () => {
    const statusMsg = document.getElementById('locationStatus');
    const btn = document.getElementById('getLocationBtn');
    const originalText = btn.innerText;
    
    statusMsg.innerText = "Querying Ublox GPS...";
    statusMsg.style.color = "orange";
    btn.disabled = true;
    btn.innerText = "Scanning satellites...";

    try {
        const response = await fetch('/gps');
        const data = await response.json();

        if (data.status === "success") {
            // Send the Ublox coordinates into your existing Maidenhead math function
            const fullGrid = getMaidenhead(data.lat, data.lon);
            const fourCharGrid = fullGrid.substring(0, 4);
            
            document.getElementById('gridOverride').value = fourCharGrid;
            statusMsg.innerText = "Hardware GPS Grid locked!";
            statusMsg.style.color = "#4caf50";
            updateSSTVPreview();
        } else {
            statusMsg.innerText = "GPS Error: " + data.message;
            statusMsg.style.color = "red";
        }
    } catch (err) {
        statusMsg.innerText = "Server Error: Could not reach backend.";
        statusMsg.style.color = "red";
    }

    btn.disabled = false;
    btn.innerText = originalText;
});

document.getElementById('fillRigMsgBtn').addEventListener('click', () => {
    document.getElementById('bottomMessage').value = "Yaesu FTX-1 Mobile";
    updateSSTVPreview(); 
});

document.getElementById('pollPowerBtn').addEventListener('click', async () => {
    const btn = document.getElementById('pollPowerBtn');
    const originalText = btn.innerText;
    
    btn.innerText = "Polling...";
    btn.disabled = true;

    try {
        const response = await fetch('/power');
        const data = await response.json();

        if (data.status === "success") {
            document.getElementById('powerLevel').value = `${data.power}`;
            updateSSTVPreview();
        } else {
            alert("Radio Error: " + data.message);
        }
    } catch (err) {
        alert("Server Error: Could not reach the backend to poll power.");
    }

    btn.innerText = originalText;
    btn.disabled = false;
});

useOverlayCheckbox.addEventListener('change', (e) => {
    document.getElementById('overlayControls').style.display = e.target.checked ? "flex" : "none";
    updateSSTVPreview();
});

document.getElementById('overlayUpload').addEventListener('change', (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = (event) => {
        overlayImage = new Image();
        overlayImage.onload = () => { pipX = null; pipY = null; updateSSTVPreview(); }
        overlayImage.src = event.target.result;
    }
    reader.readAsDataURL(file);
});

function getMousePos(cvs, evt) {
    const rect = cvs.getBoundingClientRect();
    return { x: (evt.clientX - rect.left) * (cvs.width / rect.width), y: (evt.clientY - rect.top) * (cvs.height / rect.height) };
}

canvas.addEventListener('mousedown', (e) => {
    if (!useOverlayCheckbox.checked || !overlayImage) return;
    const pos = getMousePos(canvas, e);
    if (pos.x >= pipX && pos.x <= pipX + pipWidth && pos.y >= pipY && pos.y <= pipY + pipHeight) {
        isDraggingPiP = true; dragOffsetX = pos.x - pipX; dragOffsetY = pos.y - pipY;
        canvas.style.cursor = 'grabbing';
    }
});

canvas.addEventListener('mousemove', (e) => {
    if (!useOverlayCheckbox.checked || !overlayImage) return;
    const pos = getMousePos(canvas, e);
    
    if (pos.x >= pipX && pos.x <= pipX + pipWidth && pos.y >= pipY && pos.y <= pipY + pipHeight) {
        if (!isDraggingPiP) canvas.style.cursor = 'grab';
    } else { if (!isDraggingPiP) canvas.style.cursor = 'default'; }

    if (isDraggingPiP) {
        const mode = document.getElementById('sstvMode').value;
        pipX = pos.x - dragOffsetX; pipY = pos.y - dragOffsetY;
        
        if (pipX < 0) pipX = 0;
        if (pipX + pipWidth > SSTV_MODES[mode].w) pipX = SSTV_MODES[mode].w - pipWidth;
        if (pipY < TOP_BAR) pipY = TOP_BAR;
        if (pipY + pipHeight > SSTV_MODES[mode].h - BTM_BAR) pipY = SSTV_MODES[mode].h - BTM_BAR - pipHeight;
        
        updateSSTVPreview();
    }
});

window.addEventListener('mouseup', () => { isDraggingPiP = false; canvas.style.cursor = 'default'; });

function updateSSTVPreview() {
    const mode = document.getElementById('sstvMode').value;
    const targetW = SSTV_MODES[mode].w;
    const targetH = SSTV_MODES[mode].h;
    const innerH = targetH - (TOP_BAR + BTM_BAR);

    canvas.width = targetW; canvas.height = targetH;

    if (cropper) {
        // Force the image to physically stretch to targetW and innerH
        ctx.drawImage(cropper.getCroppedCanvas({ width: targetW, height: innerH }), 0, TOP_BAR, targetW, innerH);
    } else {
        ctx.fillStyle = "#222"; ctx.fillRect(0, TOP_BAR, targetW, innerH);
        ctx.font = "bold 20px Arial"; ctx.fillStyle = "#555";
        ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillText("NO IMAGE LOADED", targetW / 2, targetH / 2);
        ctx.textAlign = "left";
    }

    ctx.fillStyle = "black";
    ctx.fillRect(0, 0, targetW, TOP_BAR);
    ctx.fillRect(0, targetH - BTM_BAR, targetW, BTM_BAR);

    // Format Top Bar Text
    ctx.font = `bold ${Math.floor(TOP_BAR * 0.85)}px Arial`;
    ctx.textBaseline = "middle";

    const theirs = document.getElementById('theirCall')?.value.trim().toUpperCase() || "";
    const mine = document.getElementById('myCall')?.value.trim().toUpperCase() || "";
    const callColor = document.getElementById('callColor')?.value || "#ffffff";
    
    let callText = "";
    if (theirs && mine) {
        callText = `${theirs} de ${mine}`;
    } else if (mine) {
        callText = mine;
    } else if (theirs) {
        callText = theirs;
    }

    if (callText) { 
        ctx.fillStyle = callColor; 
        ctx.fillText(callText, 10, TOP_BAR / 2); 
    }

    const msg = document.getElementById('message')?.value.trim() || "";
    const msgColor = document.getElementById('msgColor')?.value || "#ffff00";
    
    if (msg) { 
        ctx.fillStyle = msgColor; 
        ctx.fillText(msg, targetW - ctx.measureText(msg).width - 10, TOP_BAR / 2); 
    }

    // Format Bottom Bar Text
    ctx.font = `bold ${Math.floor(BTM_BAR * 0.85)}px Arial`;
    
    // --- NEW: Change the baseline from middle to bottom ---
    ctx.textBaseline = "bottom"; 
    
    const btmColor = document.getElementById('btmColor')?.value || "#ffffff";
    ctx.fillStyle = btmColor; 

    const btmMsg = document.getElementById('bottomMessage')?.value.trim() || "";
    const gridVal = document.getElementById('gridOverride')?.value.trim() || "";
    const pwrVal = document.getElementById('powerLevel')?.value.trim() || "";
    
    const bottomParts = [btmMsg, gridVal, pwrVal].filter(Boolean);
    const bottomText = bottomParts.join(" | ");

    if (bottomText) {
        const btmWidth = ctx.measureText(bottomText).width;
        
        // Pin the text precisely to the bottom of the image, minus a tiny 10% margin
        // This physically shoves the text up, eating that dead black space!
        ctx.fillText(bottomText, (targetW - btmWidth) / 2, targetH - (BTM_BAR * 0.1));
    }

    if (useOverlayCheckbox?.checked && overlayImage) {
        const sizeRatio = parseFloat(document.getElementById('pipSize')?.value || 0.30);
        
        pipWidth = targetW * sizeRatio; 
        pipHeight = (overlayImage.height / overlayImage.width) * pipWidth;
        
        if (pipX === null || pipY === null) {
            pipX = targetW - pipWidth - 10; pipY = targetH - BTM_BAR - pipHeight - 25; 
        } else {
            // Keep PiP from getting swallowed if you expand the bars
            if (pipY < TOP_BAR) pipY = TOP_BAR;
            if (pipY + pipHeight > targetH - BTM_BAR) pipY = targetH - BTM_BAR - pipHeight;
        }

        ctx.fillStyle = "white"; ctx.fillRect(pipX - 2, pipY - 2, pipWidth + 4, pipHeight + 4);
        ctx.drawImage(overlayImage, pipX, pipY, pipWidth, pipHeight);

        const rsv = `${document.getElementById('rsvR')?.value || "5"}${document.getElementById('rsvS')?.value || "9"}${document.getElementById('rsvV')?.value || "5"}`;
        const rsvPosition = document.getElementById('rsvPosition')?.value || "below";
        const rsvColor = document.getElementById('rsvColor')?.value || "#ffff00";
        const replyText = `RSV: ${rsv}`;

        let textY = rsvPosition === "above" ? pipY - 12 : pipY + pipHeight + 14;

        ctx.font = `bold 16px Arial`; ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.lineWidth = 4; ctx.strokeStyle = "black";
        
        ctx.strokeText(replyText, pipX + (pipWidth / 2), textY);
        ctx.fillStyle = rsvColor; 
        ctx.fillText(replyText, pipX + (pipWidth / 2), textY);
        
        ctx.textAlign = "left"; 
    }

    if (mode.includes('bw')) {
        // Grab every pixel currently on the canvas
        const imageData = ctx.getImageData(0, 0, targetW, targetH);
        const data = imageData.data;
        
        // Loop through the pixels (which are stored as R, G, B, Alpha)
        for (let i = 0; i < data.length; i += 4) {
            // Calculate the true luminance of the pixel
            const gray = data[i] * 0.2126 + data[i + 1] * 0.7152 + data[i + 2] * 0.0722;
            
            // Set Red, Green, and Blue to the gray value
            data[i] = gray;     
            data[i + 1] = gray; 
            data[i + 2] = gray; 
        }
        
        // Paint the grayscale pixels back onto the canvas
        ctx.putImageData(imageData, 0, 0);
    }
}

function resetTransmitUI(message, color) {
    transmitBtn.disabled = false;
    cancelBtn.disabled = true;
    cancelBtn.style.backgroundColor = "#555";
    document.getElementById('statusMsg').innerText = message || "";
    document.getElementById('statusMsg').style.color = color || "#4caf50";
    if (statusPollInterval) clearInterval(statusPollInterval); 
}

transmitBtn.addEventListener('click', async () => {
    transmitBtn.disabled = true;
    cancelBtn.disabled = false;
    cancelBtn.style.backgroundColor = "#f44336"; 
    
    // Setup the Memory Canvases for the Wipe Animation
    offscreenCanvas.width = canvas.width; offscreenCanvas.height = canvas.height;
    offscreenCtx.drawImage(canvas, 0, 0);
    dimCanvas.width = canvas.width; dimCanvas.height = canvas.height;
    dimCtx.drawImage(canvas, 0, 0);
    
    // Manually desaturate and darken the dimCanvas pixels
    const imgData = dimCtx.getImageData(0, 0, dimCanvas.width, dimCanvas.height);
    const data = imgData.data;
    for (let i = 0; i < data.length; i += 4) {
        const gray = data[i] * 0.2126 + data[i+1] * 0.7152 + data[i+2] * 0.0722;
        data[i] = (data[i] * 0.3) + (gray * 0.2);     // Crush Red
        data[i+1] = (data[i+1] * 0.3) + (gray * 0.2); // Crush Green
        data[i+2] = (data[i+2] * 0.3) + (gray * 0.2); // Crush Blue
    }
    dimCtx.putImageData(imgData, 0, 0);

    document.getElementById('statusMsg').innerText = "Encoding Audio...";
    document.getElementById('statusMsg').style.color = "#4caf50";
    
    const base64Data = canvas.toDataURL('image/png').split(',')[1];
    const theirs = document.getElementById('theirCall').value.trim().toUpperCase();
    const mine = document.getElementById('myCall').value.trim().toUpperCase();
    const cwCallsign = theirs ? `${theirs} DE ${mine}` : mine;

    try {
        const response = await fetch('/transmit', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ 
                image_base64: base64Data, 
                mode: document.getElementById('sstvMode').value,
                callsign: cwCallsign 
            })
        });
        const result = await response.json();
        
        if (result.status === "success") {
            // Poll twice a second to keep the animation incredibly tight
            statusPollInterval = setInterval(async () => {
                try {
                    const statRes = await fetch('/status');
                    const statData = await statRes.json();
                    
                    if (statData.state === "encoding") {
                        document.getElementById('statusMsg').innerText = "Encoding Audio...";
                    } 
                    else if (statData.state === "transmitting") {
                        document.getElementById('statusMsg').innerText = "Broadcasting Image...";
                        animTargetProgress = statData.progress;
                        if (!wipeAnimationId) startWipeAnimation();
                    } 
                    else if (statData.state === "cw") {
                        document.getElementById('statusMsg').innerText = "Transmitting CW ID...";
                        animTargetProgress = 1.0; 
                    } 
                    else if (statData.state === "idle") {
                        animTargetProgress = 1.0; 
                        stopWipeAnimation();
                        resetTransmitUI("Transmission Complete!", "#4caf50");
                        setTimeout(() => document.getElementById('statusMsg').innerText = "", 4000);
                    }
                } catch (err) {}
            }, 500);
        } else { 
            resetTransmitUI("Server Error: " + result.message, "red"); 
        }
    } catch (err) { 
        resetTransmitUI("Error initiating transmission.", "red"); 
    }
});

cancelBtn.addEventListener('click', async () => {
    cancelBtn.disabled = true;
    cancelBtn.style.backgroundColor = "#555";
    document.getElementById('statusMsg').innerText = "Halting Transmission...";
    document.getElementById('statusMsg').style.color = "orange";

    try {
        await fetch('/cancel', { method: 'POST' });
    } catch (err) {
        alert("Could not communicate with the server to cancel!");
        resetTransmitUI("Cancel failed. Check terminal.", "red");
    }
});

// --- ONE-CLICK SEND RX IMAGE TO PIP OVERLAY ---
document.getElementById('useAsPipBtn')?.addEventListener('click', () => {
    if (renderedLineCount === 0) {
        alert("No received image on canvas yet!");
        return;
    }

    const rxCanvas = document.getElementById('rxCanvas');
    const dataUrl = rxCanvas.toDataURL('image/png');

    overlayImage = new Image();
    overlayImage.onload = () => {
        // Reset PiP coordinates so it snaps cleanly to the bottom-right corner
        pipX = null;
        pipY = null;

        // Enable the Reply Overlay checkbox and reveal the RSV controls
        useOverlayCheckbox.checked = true;
        document.getElementById('overlayControls').style.display = "flex";

        // Re-render the Transmitter preview canvas with the new PiP
        updateSSTVPreview();

        // Automatically switch to the Transmitter tab
        document.querySelector('.tab-btn[data-target="transmit-tab"]')?.click();
    };
    overlayImage.src = dataUrl;
});

// --- ONE-CLICK DOWNLOAD RX IMAGE AS PNG ---
document.getElementById('downloadRxBtn')?.addEventListener('click', () => {
    if (renderedLineCount === 0) {
        alert("No received image on canvas yet!");
        return;
    }

    const rxCanvas = document.getElementById('rxCanvas');
    const link = document.createElement('a');
    const modeText = document.getElementById('rxModeText').innerText.replace('MODE: ', '').trim().replace(/\s+/g, '_');
    const timestamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
    
    link.download = `SSTV_RX_${modeText}_${timestamp}.png`;
    link.href = rxCanvas.toDataURL('image/png');
    link.click();
});