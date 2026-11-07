const SSTV_MODES = {
    "martinm1": { w: 320, h: 256 },
    "martinm2": { w: 320, h: 256 },
    "scotties1": { w: 320, h: 256 },
    "scotties2": { w: 320, h: 256 },
    "scottiedx": { w: 320, h: 256 },
    "robot36": { w: 320, h: 240 },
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
const BAR_HEIGHT = 24;

let cropper = null;
let locationText = "Location: Unknown";
let overlayImage = null;
let pipX = null, pipY = null, pipWidth = 0, pipHeight = 0;
let isDraggingPiP = false, dragOffsetX = 0, dragOffsetY = 0;

const canvas = document.getElementById('canvas');
const ctx = canvas.getContext('2d');
const cropperImage = document.getElementById('cropperImage');
const transmitBtn = document.getElementById('transmitBtn');
const useOverlayCheckbox = document.getElementById('useOverlay');
const cancelBtn = document.getElementById('cancelBtn');

let statusPollInterval = null; // Variable to hold our polling loop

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
            aspectRatio: SSTV_MODES[mode].w / (SSTV_MODES[mode].h - (2 * BAR_HEIGHT)),
            viewMode: 1, background: false, crop: updateSSTVPreview
        });
        transmitBtn.disabled = false;
    }
    reader.readAsDataURL(file);
});

['sstvMode', 'callsign', 'callColor', 'message', 'msgColor', 'rsvR', 'rsvS', 'rsvV', 'rsvPosition', 'bottomMessage', 'gridOverride', 'powerLevel', 'btmColor', 'pipSize', 'rsvColor'].forEach(id => {
    document.getElementById(id)?.addEventListener('input', () => {
        if (id === 'sstvMode' && cropper) {
            const mode = document.getElementById('sstvMode').value;
            cropper.setAspectRatio(SSTV_MODES[mode].w / (SSTV_MODES[mode].h - (2 * BAR_HEIGHT)));
        }
        updateSSTVPreview();
    });
});

function resetTransmitUI(message, color) {
            transmitBtn.disabled = false;
            cancelBtn.disabled = true;
            cancelBtn.style.backgroundColor = "#555";
            document.getElementById('statusMsg').innerText = message || "";
            document.getElementById('statusMsg').style.color = color || "#4caf50";
            if (statusPollInterval) clearInterval(statusPollInterval); // Stop polling
        }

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

document.getElementById('getLocationBtn').addEventListener('click', () => {
    const statusMsg = document.getElementById('locationStatus');
    statusMsg.innerText = "Locating...";
    if (!navigator.geolocation) return statusMsg.innerText = "GPS Not supported by browser.";

    navigator.geolocation.getCurrentPosition((pos) => {
        const lat = pos.coords.latitude, lon = pos.coords.longitude;
        
        // Calculate Maidenhead and slice it to just 4 characters
        const fullGrid = getMaidenhead(lat, lon);
        const fourCharGrid = fullGrid.substring(0, 4);
        
        // Auto-fill the input box so the user can still edit it if needed
        document.getElementById('gridOverride').value = fourCharGrid;
        statusMsg.innerText = "GPS Grid locked!";
        
        updateSSTVPreview();
    }, () => { 
        statusMsg.innerText = "GPS Access denied."; 
    });
});

// --- PRE-RENDERED MESSAGE LOGIC ---
document.getElementById('fillRigMsgBtn').addEventListener('click', () => {
    document.getElementById('bottomMessage').value = "Yaesu FTX-1 Mobile";
    updateSSTVPreview(); // Instantly update the canvas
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

document.getElementById('pollPowerBtn').addEventListener('click', async () => {
    const btn = document.getElementById('pollPowerBtn');
    const originalText = btn.innerText;
    
    // Give visual feedback that it is polling
    btn.innerText = "Polling Radio...";
    btn.disabled = true;

    try {
        // Call the FastAPI backend
        const response = await fetch('/power');
        const data = await response.json();

        if (data.status === "success") {
            // Place the power directly into its dedicated input box
            document.getElementById('powerLevel').value = `${data.power}`;
            updateSSTVPreview();
        } else {
            alert("Radio Error: " + data.message);
        }
    } catch (err) {
        alert("Server Error: Could not reach the backend to poll power.");
    }

    // Restore the button state
    btn.innerText = originalText;
    btn.disabled = false;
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
        if (pipY < BAR_HEIGHT) pipY = BAR_HEIGHT;
        if (pipY + pipHeight > SSTV_MODES[mode].h - BAR_HEIGHT) pipY = SSTV_MODES[mode].h - BAR_HEIGHT - pipHeight;
        
        updateSSTVPreview();
    }
});

window.addEventListener('mouseup', () => { isDraggingPiP = false; canvas.style.cursor = 'default'; });

function updateSSTVPreview() {
    const mode = document.getElementById('sstvMode').value;
    const targetW = SSTV_MODES[mode].w, targetH = SSTV_MODES[mode].h, innerH = targetH - (2 * BAR_HEIGHT);

    canvas.width = targetW; canvas.height = targetH;

    if (cropper) {
        ctx.drawImage(cropper.getCroppedCanvas({ width: targetW, height: innerH }), 0, BAR_HEIGHT);
    } else {
        ctx.fillStyle = "#222"; ctx.fillRect(0, BAR_HEIGHT, targetW, innerH);
        ctx.font = "bold 20px Arial"; ctx.fillStyle = "#555";
        ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillText("NO IMAGE LOADED", targetW / 2, targetH / 2);
        ctx.textAlign = "left";
    }

    ctx.fillStyle = "black";
    ctx.fillRect(0, 0, targetW, BAR_HEIGHT);
    ctx.fillRect(0, targetH - BAR_HEIGHT, targetW, BAR_HEIGHT);

    // Set up font styling for top and bottom bars
    ctx.font = `bold ${Math.floor(BAR_HEIGHT * 0.7)}px Arial`;
    ctx.textBaseline = "middle";

    // --- TOP BAR LOGIC ---
    const call = document.getElementById('callsign')?.value.trim() || "";
    const callColor = document.getElementById('callColor')?.value || "#ffffff";
    
    const msg = document.getElementById('message')?.value.trim() || "";
    const msgColor = document.getElementById('msgColor')?.value || "#ffff00";

    // Draw Callsign
    if (call) {
        ctx.fillStyle = callColor;
        ctx.fillText(call, 10, BAR_HEIGHT / 2);
    }
    
    // Draw Message
    if (msg) {
        ctx.fillStyle = msgColor;
        ctx.fillText(msg, targetW - ctx.measureText(msg).width - 10, BAR_HEIGHT / 2);
    }

    // --- BOTTOM BAR LOGIC ---
    // Set the text color based on the bottom color picker
    const btmColor = document.getElementById('btmColor')?.value || "#ffffff";
    ctx.fillStyle = btmColor; 

    const btmMsg = document.getElementById('bottomMessage')?.value.trim() || "";
    const gridVal = document.getElementById('gridOverride')?.value.trim() || "";
    const pwrVal = document.getElementById('powerLevel')?.value.trim() || "";
    
    const bottomParts = [btmMsg, gridVal, pwrVal].filter(Boolean);
    const bottomText = bottomParts.join(" | ");

    if (bottomText) {
        const btmWidth = ctx.measureText(bottomText).width;
        ctx.fillText(bottomText, (targetW - btmWidth) / 2, targetH - (BAR_HEIGHT / 2));
    }
    // -------------------------

    // Draw PiP Overlay
    if (useOverlayCheckbox?.checked && overlayImage) {
        // 1. Get the dynamic size from the slider (defaults to 0.30 if missing)
        const sizeRatio = parseFloat(document.getElementById('pipSize')?.value || 0.30);
        
        pipWidth = targetW * sizeRatio; 
        pipHeight = (overlayImage.height / overlayImage.width) * pipWidth;
        
        if (pipX === null || pipY === null) {
            pipX = targetW - pipWidth - 10; pipY = targetH - BAR_HEIGHT - pipHeight - 25; 
        }

        ctx.fillStyle = "white"; ctx.fillRect(pipX - 2, pipY - 2, pipWidth + 4, pipHeight + 4);
        ctx.drawImage(overlayImage, pipX, pipY, pipWidth, pipHeight);

        const rsv = `${document.getElementById('rsvR')?.value || "5"}${document.getElementById('rsvS')?.value || "9"}${document.getElementById('rsvV')?.value || "5"}`;
        const rsvPosition = document.getElementById('rsvPosition')?.value || "below";
        
        // 2. Get the dynamic color from the picker (defaults to yellow)
        const rsvColor = document.getElementById('rsvColor')?.value || "#ffff00";
        const replyText = `RSV: ${rsv}`;

        let textY = rsvPosition === "above" ? pipY - 12 : pipY + pipHeight + 14;

        ctx.font = `bold 16px Arial`; ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.lineWidth = 4; ctx.strokeStyle = "black";
        
        // Draw the stroke, then draw the user-selected color on top
        ctx.strokeText(replyText, pipX + (pipWidth / 2), textY);
        ctx.fillStyle = rsvColor; 
        ctx.fillText(replyText, pipX + (pipWidth / 2), textY);
        
        ctx.textAlign = "left"; 
    }
}

transmitBtn.addEventListener('click', async () => {
    transmitBtn.disabled = true;
    cancelBtn.disabled = false;
    cancelBtn.style.backgroundColor = "#f44336"; 
    document.getElementById('statusMsg').innerText = "Encoding and Transmitting...";
    document.getElementById('statusMsg').style.color = "#4caf50";
    
    const base64Data = canvas.toDataURL('image/png').split(',')[1];
    try {
        const response = await fetch('/transmit', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ image_base64: base64Data, mode: document.getElementById('sstvMode').value })
        });
        const result = await response.json();
        
        if (result.status === "success") {
            document.getElementById('statusMsg').innerText = "Broadcasting... (Cancel available)";
            
            // --- NEW POLLING LOGIC ---
            // Ping the server every 2 seconds to see if transmission finished
            statusPollInterval = setInterval(async () => {
                try {
                    const statRes = await fetch('/status');
                    const statData = await statRes.json();
                    
                    // If the server says it's done, reset the UI!
                    if (statData.is_transmitting === false) {
                        resetTransmitUI("Transmission Complete!", "#4caf50");
                        // Clear the success message after 4 seconds
                        setTimeout(() => document.getElementById('statusMsg').innerText = "", 4000);
                    }
                } catch (err) {
                    console.log("Status check failed, continuing...");
                }
            }, 2000);
            // -------------------------

        } else {
            resetTransmitUI("Server Error: " + result.message, "red");
        }
    } catch (err) {
        resetTransmitUI("Error initiating transmission.", "red");
    }
});

cancelBtn.addEventListener('click', async () => {
    // Immediately disable cancel button to prevent spamming
    cancelBtn.disabled = true;
    cancelBtn.style.backgroundColor = "#555";
    document.getElementById('statusMsg').innerText = "Halting Transmission...";
    document.getElementById('statusMsg').style.color = "orange";

    try {
        await fetch('/cancel', { method: 'POST' });
        // We don't need to manually reset the UI here, because the sd.stop() command 
        // in the backend will trigger the finally block, which sets is_transmitting to false.
        // Our polling interval will automatically catch this within 2 seconds and call resetTransmitUI!
    } catch (err) {
        alert("Could not communicate with the server to cancel!");
        resetTransmitUI("Cancel failed. Check terminal.", "red");
    }
});
