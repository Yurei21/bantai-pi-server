import json
import logging
import math
import time
import os
from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
import cv2

from core.manager import manager
from cameras.pipeline import camera_manager
from recording.recorder import recorder_manager
from streaming.webrtc import webrtc_manager
from streaming.cloudflare_sfu import sfu_publisher, summarize_sdp_candidates
from api.auth import require_cloudflare_access
from config.settings import (
    CAMERA_DEVICES,
    CLIPS_DIR,
    PROVISIONING_CREDENTIALS_FILE,
)
from config.settings import CAMERA_DEVICES, CLIPS_DIR
from services.imu_safety_service import imu_safety_service

logger = logging.getLogger("bantai-server")
router = APIRouter()

@router.get("/")
async def root():
    html_content = """
    <!DOCTYPE html>
    <html>
    <head>
        <title>Bantai Pi Server - Dual Camera</title>
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <style>
            body { font-family: Arial, sans-serif; margin: 20px; background: #1e1e1e; color: #fff; }
            .container { max-width: 1400px; margin: 0 auto; }
            .controls { margin: 20px 0; display: flex; flex-wrap: wrap; gap: 10px; }
            button { padding: 10px 20px; font-size: 16px; cursor: pointer; background: #007acc; color: white; border: none; border-radius: 5px; }
            button:hover { background: #005a9e; }
            .status { padding: 10px; background: #333; border-radius: 5px; margin: 10px 0; }
            .video-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
            video { width: 100%; background: #000; border-radius: 5px; }
            .clips { margin-top: 20px; background: #333; padding: 15px; border-radius: 5px; }
            @media (max-width: 768px) {
                .video-grid { grid-template-columns: 1fr; }
            }
        </style>
    </head>
    <body>
        <div class="container">
            <h1>🚀 Bantai Pi Server - Dual CSI Cameras</h1>
            <div class="status" id="status">Status: Disconnected</div>
            <div class="controls">
                <button onclick="startCameras()">📹 Start Cameras</button>
                <button onclick="startRolling()">🎯 Start Rolling (Record)</button>
                <button onclick="stopRolling()">⏹️ Stop Rolling</button>
                <button onclick="startStreaming()">📡 Start WebRTC Streaming</button>
                <button onclick="getStatus()">📊 Get Status</button>
                <button onclick="listClips()">📁 List Clips</button>
            </div>
            <div class="video-grid">
                <div>
                    <h3>Camera 0 (cam0)</h3>
                    <img id="img0" src="" style="width:100%; background:#000;" alt="Camera 0">
                </div>
                <div>
                    <h3>Camera 1 (cam1)</h3>
                    <img id="img1" src="" style="width:100%; background:#000;" alt="Camera 1">
                </div>
            </div>
            <div class="clips" id="clips">Clips will appear here...</div>
        </div>
        <script>
            let ws = null;
            const statusDiv = document.getElementById('status');
            const clipsDiv = document.getElementById('clips');
            
            function connect() {
                ws = new WebSocket(`ws://${location.host}/ws/control`);
                ws.onopen = () => {
                    statusDiv.textContent = 'Status: Connected';
                };
                ws.onmessage = (event) => {
                    const data = JSON.parse(event.data);
                    console.log('Message:', data);
                    statusDiv.textContent = `Status: ${data.type}`;
                };
                ws.onclose = () => {
                    setTimeout(connect, 2000);
                };
            }
            
            function startCameras() { if (ws) ws.send(JSON.stringify({command: 'start_cameras'})); }
            function startRolling() { if (ws) ws.send(JSON.stringify({command: 'start_rolling'})); }
            function stopRolling() { if (ws) ws.send(JSON.stringify({command: 'stop_rolling'})); }
            function startStreaming() { if (ws) ws.send(JSON.stringify({command: 'start_streaming'})); }
            function getStatus() { if (ws) ws.send(JSON.stringify({command: 'get_status'})); }
            function listClips() { 
                fetch('/api/clips').then(r=>r.json()).then(d=>{
                    clipsDiv.innerHTML = '<h3>Recorded Clips</h3>' + 
                        d.clips.map(c=>'<div>📄 '+c+'</div>').join('');
                });
            }
            
            // Start MJPEG streams
            setTimeout(()=>{
                document.getElementById('img0').src = '/stream/mjpeg/0?' + Date.now();
                document.getElementById('img1').src = '/stream/mjpeg/1?' + Date.now();
            }, 1000);
            
            connect();
        </script>
    </body>
    </html>
    """
    return HTMLResponse(content=html_content)

@router.websocket("/ws/control")
async def websocket_control(websocket: WebSocket):
    await manager.connect(websocket)
    manager.control_clients.append(websocket)
    try:
        await websocket.send_json({
            "type": "connected",
            "message": "Connected to Bantai Pi Server (Dual Camera)",
            "cameras": [0, 1]
        })
        while True:
            data = await websocket.receive_text()
            try:
                message = json.loads(data)
                command = message.get("command")
                logger.info(f"Received command: {command}")
                
                if command == "start_cameras":
                    camera_manager.start_all([0, 1])
                    recorder_manager.setup_recorders(camera_manager)
                    await websocket.send_json({
                        "type": "cameras_started",
                        "message": "Both CSI cameras started",
                        "cameras": list(camera_manager.get_all_pipelines().keys()),
                        "timestamp": time.time()
                    })
                    await manager.broadcast_to_controls({"type": "event", "event": "cameras_started"})
                
                elif command == "start_rolling":
                    if not camera_manager.running:
                        camera_manager.start_all([0, 1])
                        recorder_manager.setup_recorders(camera_manager)
                    recorder_manager.start_rolling_all()
                    await websocket.send_json({
                        "type": "rolling_started",
                        "message": "Rolling recording started for both cameras (separate H.264 clips)",
                        "cameras": list(recorder_manager.recorders.keys()),
                        "timestamp": time.time()
                    })
                    await manager.broadcast_to_controls({"type": "event", "event": "rolling_started"})
                
                elif command == "stop_rolling":
                    recorder_manager.stop_rolling_all()
                    await websocket.send_json({
                        "type": "rolling_stopped",
                        "message": "Rolling recording stopped for both cameras",
                        "timestamp": time.time()
                    })
                    await manager.broadcast_to_controls({"type": "event", "event": "rolling_stopped"})
                
                elif command == "start_streaming":
                    if not camera_manager.running:
                        camera_manager.start_all([0, 1])
                    await websocket.send_json({
                        "type": "streaming_ready",
                        "message": "WebRTC streaming ready - use /offer endpoint with both camera tracks",
                        "turn_server": "cloudflare",
                        "cameras": list(camera_manager.get_all_pipelines().keys()),
                        "tracks": "H.264 encoded from both pipelines",
                        "timestamp": time.time()
                    })
                    await manager.broadcast_to_controls({"type": "event", "event": "streaming_ready"})
                
                elif command == "get_status":
                    await websocket.send_json({
                        "type": "status",
                        "cameras_running": camera_manager.running,
                        "rolling_active": recorder_manager.rolling_active,
                        "camera_count": len(camera_manager.get_all_pipelines()),
                        "recorders": list(recorder_manager.recorders.keys()),
                        "clips_dir": CLIPS_DIR,
                        "timestamp": time.time()
                    })
                else:
                    await websocket.send_json({
                        "type": "error",
                        "message": f"Unknown command: {command}"
                    })
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "message": "Invalid JSON"})
            except Exception as e:
                logger.error(f"Error processing command: {e}")
                await websocket.send_json({"type": "error", "message": str(e)})
    except WebSocketDisconnect:
        await manager.disconnect(websocket)

@router.post("/offer", dependencies=[Depends(require_cloudflare_access)])
async def offer(request: Request):
    body = await request.json()
    offer_sdp = body.get("sdp")
    offer_type = body.get("type")
    
    if not offer_sdp or not offer_type:
        raise HTTPException(status_code=400, detail="Missing sdp or type")
    
    if not camera_manager.running:
        camera_manager.start_all([0, 1])
    if not camera_manager.get_all_pipelines():
        raise HTTPException(status_code=503, detail="No camera pipelines are available")
    
    try:
        return await webrtc_manager.create_peer_connection(offer_sdp, offer_type, camera_manager)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e

@router.post("/api/sfu/publish", dependencies=[Depends(require_cloudflare_access)])
async def start_sfu_publish():
    if not sfu_publisher.configured:
        raise HTTPException(status_code=503, detail="Cloudflare SFU credentials are not configured")
    if not camera_manager.running:
        camera_manager.start_all([0, 1])
    try:
        return await sfu_publisher.start(camera_manager)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except Exception as e:
        logger.exception("Failed to publish camera tracks to Cloudflare SFU")
        raise HTTPException(status_code=502, detail="Cloudflare SFU publication failed") from e


@router.delete("/api/sfu/publish", dependencies=[Depends(require_cloudflare_access)])
async def stop_sfu_publish():
    await sfu_publisher.stop()
    return {"status": "stopped"}


@router.post("/api/sfu/subscribe", dependencies=[Depends(require_cloudflare_access)])
async def create_sfu_subscription(request: Request):
    body = await request.json()
    publisher_session_id = body.get("publisher_session_id")
    if not publisher_session_id:
        raise HTTPException(status_code=400, detail="Missing publisher_session_id")
    track_names = body.get("tracks", ["cam0", "cam1"])
    if (
        not isinstance(track_names, list)
        or not track_names
        or any(name not in {"cam0", "cam1"} for name in track_names)
        or len(set(track_names)) != len(track_names)
    ):
        raise HTTPException(status_code=400, detail="tracks must be a non-empty unique list containing cam0 and/or cam1")
    if not sfu_publisher.configured:
        raise HTTPException(status_code=503, detail="Cloudflare SFU credentials are not configured")
    subscriber_id = None
    try:
        logger.info("Creating Cloudflare SFU subscription from publisher session %s", publisher_session_id)
        session = await sfu_publisher._request("POST", "/sessions/new")
        subscriber_id = session["sessionId"]
        result = await sfu_publisher._request(
            "POST", f"/sessions/{subscriber_id}/tracks/new",
            json={"tracks": [
                {"location": "remote", "sessionId": publisher_session_id, "trackName": name}
                for name in track_names
            ]},
        )
        track_results = result.get("tracks", [])
        logger.info("Cloudflare SFU subscriber session %s track allocation: %s", subscriber_id, track_results)
        errors = [
            {key: track.get(key) for key in ("mid", "trackName", "errorCode", "errorDescription") if track.get(key) is not None}
            for track in track_results if track.get("errorCode")
        ]
        if errors:
            logger.error("Cloudflare SFU rejected subscription tracks: %s", errors)
        if not result.get("sessionDescription"):
            logger.error("Cloudflare SFU subscription response omitted session description; track results: %s", track_results)
        if errors or not result.get("sessionDescription"):
            raise RuntimeError("SFU subscription request failed")
        description = result["sessionDescription"]
        sdp = description.get("sdp", "")
        mids = [line[6:] for line in sdp.splitlines() if line.startswith("a=mid:")]
        logger.info(
            "Cloudflare SFU subscriber offer ready: session=%s type=%s mids=%s sdp_bytes=%d",
            subscriber_id, description.get("type"), mids, len(sdp.encode("utf-8")),
        )
        logger.info(
            "Cloudflare SFU subscriber offer ICE candidates: publisher_session=%s subscriber_session=%s candidates=%s",
            publisher_session_id,
            subscriber_id,
            summarize_sdp_candidates(sdp),
        )
        return {"subscriber_session_id": subscriber_id, **result}
    except Exception as e:
        if subscriber_id:
            try:
                await sfu_publisher._close_session(subscriber_id)
            except Exception:
                logger.warning("Could not clean up failed SFU subscriber session %s", subscriber_id)
        logger.exception("Failed to create Cloudflare SFU subscription")
        raise HTTPException(status_code=502, detail="Cloudflare SFU subscription failed") from e


@router.put(
    "/api/sfu/subscribe/{subscriber_session_id}/answer",
    dependencies=[Depends(require_cloudflare_access)],
)
async def answer_sfu_subscription(subscriber_session_id: str, request: Request):
    body = await request.json()
    description = body.get("sessionDescription")
    if not description or description.get("type") != "answer" or not description.get("sdp"):
        raise HTTPException(status_code=400, detail="Missing answer sessionDescription")
    sdp = description["sdp"]
    mids = [line[6:] for line in sdp.splitlines() if line.startswith("a=mid:")]
    logger.info(
        "Submitting SFU subscriber answer: session=%s type=%s mids=%s sdp_bytes=%d",
        subscriber_session_id, description.get("type"), mids, len(sdp.encode("utf-8")),
    )
    logger.info(
        "Submitting SFU subscriber answer ICE candidates: subscriber_session=%s candidates=%s",
        subscriber_session_id,
        summarize_sdp_candidates(sdp),
    )
    try:
        result = await sfu_publisher._request(
            "PUT", f"/sessions/{subscriber_session_id}/renegotiate",
            json={"sessionDescription": description},
        )
        logger.info("Cloudflare accepted SFU subscriber answer: session=%s response_keys=%s", subscriber_session_id, sorted(result.keys()))
        return result
    except Exception as e:
        logger.exception("Failed to complete Cloudflare SFU subscription")
        raise HTTPException(status_code=502, detail="Cloudflare SFU renegotiation failed") from e


@router.delete(
    "/api/sfu/subscribe/{subscriber_session_id}",
    dependencies=[Depends(require_cloudflare_access)],
)
async def close_sfu_subscription(subscriber_session_id: str):
    try:
        logger.info("Closing Cloudflare SFU subscriber session %s", subscriber_session_id)
        await sfu_publisher._close_session(subscriber_session_id)
        return {"status": "closed"}
    except Exception as e:
        logger.exception("Failed to close Cloudflare SFU subscription")
        raise HTTPException(status_code=502, detail="Cloudflare SFU subscription cleanup failed") from e


def _recording_user_id(payload: dict) -> str:
    user_id = payload.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        raise HTTPException(status_code=400, detail="Missing user_id")
    return user_id.strip()


def _provisioned_identity() -> dict:
    try:
        identity = json.loads(PROVISIONING_CREDENTIALS_FILE.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as error:
        logger.error("Could not read provisioned Pi identity: %s", error)
        raise HTTPException(
            status_code=503,
            detail="Provisioned Pi identity is unavailable",
        ) from error

    if not isinstance(identity, dict):
        raise HTTPException(
            status_code=503,
            detail="Provisioned Pi identity is invalid",
        )
    return identity


@router.post("/api/recording/start")
async def start_recording(payload: dict):
    user_id = _recording_user_id(payload)
    identity = _provisioned_identity()
    provisioned_user_id = identity.get("user_id")
    if provisioned_user_id and provisioned_user_id != user_id:
        raise HTTPException(
            status_code=409,
            detail="user_id does not match the provisioned rider",
        )
    device_id = payload.get("device_id") or identity.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        raise HTTPException(
            status_code=400,
            detail="Missing provisioned Pi device identifier",
        )
    device_id = device_id.strip()
    provisioned_device_id = identity.get("device_id")
    if provisioned_device_id and provisioned_device_id != device_id:
        raise HTTPException(
            status_code=409,
            detail="device_id does not match the provisioned Pi",
        )
    if (
        recorder_manager.rolling_active
        and (
            recorder_manager.active_user_id != user_id
            or recorder_manager.active_device_id != device_id
        )
    ):
        raise HTTPException(
            status_code=409,
            detail="Rolling recording is active for another rider or device",
        )

    if not camera_manager.running:
        camera_manager.start_all([0, 1])
    recorder_manager.setup_recorders(camera_manager)
    try:
        recorder_manager.start_rolling_all(
            user_id=user_id,
            device_id=device_id,
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return {
        "status": "recording",
        "user_id": user_id,
        "device_id": device_id,
    }


@router.post("/api/session/location")
async def update_session_location(payload: dict):
    user_id = _recording_user_id(payload)
    latitude = payload.get("latitude")
    longitude = payload.get("longitude")
    if (
        isinstance(latitude, bool)
        or not isinstance(latitude, (int, float))
        or not math.isfinite(latitude)
        or not -90 <= latitude <= 90
        or isinstance(longitude, bool)
        or not isinstance(longitude, (int, float))
        or not math.isfinite(longitude)
        or not -180 <= longitude <= 180
    ):
        raise HTTPException(
            status_code=400,
            detail="Invalid latitude or longitude",
        )
    if not recorder_manager.update_active_location(
        user_id,
        float(latitude),
        float(longitude),
    ):
        raise HTTPException(
            status_code=409,
            detail="No active session belongs to this user",
        )
    return {"status": "location_updated"}


@router.post("/api/recording/stop")
async def stop_recording(payload: dict):
    user_id = _recording_user_id(payload)
    if (
        recorder_manager.rolling_active
        and recorder_manager.active_user_id != user_id
    ):
        raise HTTPException(
            status_code=409,
            detail="Rolling recording is active for another user",
        )

    recorder_manager.stop_rolling_all()
    return {"status": "stopped", "user_id": user_id}


@router.get(
    "/api/session/context",
    dependencies=[Depends(require_cloudflare_access)],
)
async def get_session_context():
    return {
        "active": recorder_manager.rolling_active,
        "user_id": recorder_manager.active_user_id,
        "device_id": recorder_manager.active_device_id,
        "location": recorder_manager.active_location,
    }


@router.get("/stream/mjpeg/{camera_id}")
async def mjpeg_stream(camera_id: int):
    if camera_id not in (0, 1):
        raise HTTPException(status_code=404, detail="Camera not found")

    if not camera_manager.running:
        camera_manager.start_all([0, 1])
    pipeline = camera_manager.get_pipeline(f"cam{camera_id}")
    if pipeline is None:
        raise HTTPException(status_code=503, detail="Camera pipeline is unavailable")

    def generate():
        while True:
            frame = pipeline.get_frame()
            if frame is not None:
                _, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
                yield (b'--frame\r\n'
                       b'Content-Type: image/jpeg\r\n\r\n' + buffer.tobytes() + b'\r\n')
            import time
            time.sleep(0.066)
    
    return StreamingResponse(
        generate(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store"},
    )

@router.get("/api/status")
async def api_status():
    return {
        "server": "running",
        "cameras_running": camera_manager.running,
        "rolling_active": recorder_manager.rolling_active,
        "pipelines": list(camera_manager.get_all_pipelines().keys()),
        "recorders": list(recorder_manager.recorders.keys()),
        "clips_dir": CLIPS_DIR,
        "timestamp": time.time()
    }

@router.get("/api/clips")
async def list_clips():
    try:
        clips = []
        if os.path.exists(CLIPS_DIR):
            for f in sorted(os.listdir(CLIPS_DIR), reverse=True):
                if f.endswith(('.mp4', '.avi', '.h264')):
                    filepath = os.path.join(CLIPS_DIR, f)
                    stat = os.stat(filepath)
                    clips.append({
                        "filename": f,
                        "size": stat.st_size,
                        "created_at": stat.st_ctime,
                        "modified_at": stat.st_mtime,
                    })
        return {"clips": clips, "count": len(clips)}
    except Exception as e:
        return {"clips": [], "error": str(e)}


@router.get("/api/clips/{filename}")
async def get_clip_info(filename: str):
    if not filename.endswith(('.mp4', '.avi', '.h264')):
        raise HTTPException(status_code=400, detail="Invalid clip format")
    
    filepath = os.path.join(CLIPS_DIR, filename)
    if not os.path.exists(filepath):
        raise HTTPException(status_code=404, detail="Clip not found")
    
    stat = os.stat(filepath)
    return {
        "filename": filename,
        "size": stat.st_size,
        "created_at": stat.st_ctime,
        "modified_at": stat.st_mtime,
        "path": filepath,
    }


@router.get("/api/clips/{filename}/download")
async def download_clip(filename: str):
    if not filename.endswith(('.mp4', '.avi', '.h264')):
        raise HTTPException(status_code=400, detail="Invalid clip format")
    
    filepath = os.path.join(CLIPS_DIR, filename)
    if not os.path.exists(filepath):
        raise HTTPException(status_code=404, detail="Clip not found")
    
    from fastapi.responses import FileResponse
    return FileResponse(
        filepath,
        media_type="video/mp4",
        filename=filename,
    )


@router.get("/api/clips/{filename}/stream")
async def stream_clip(filename: str, request: Request):
    if not filename.endswith(('.mp4', '.avi', '.h264')):
        raise HTTPException(status_code=400, detail="Invalid clip format")
    
    filepath = os.path.join(CLIPS_DIR, filename)
    if not os.path.exists(filepath):
        raise HTTPException(status_code=404, detail="Clip not found")
    
    from fastapi.responses import FileResponse
    file_size = os.path.getsize(filepath)
    
    range_header = request.headers.get("range")
    if range_header:
        start, end = 0, file_size - 1
        if range_header.startswith("bytes="):
            range_value = range_header[6:]
            if "-" in range_value:
                start_str, end_str = range_value.split("-", 1)
                if start_str:
                    start = int(start_str)
                if end_str:
                    end = int(end_str)
        
        length = end - start + 1
        with open(filepath, "rb") as f:
            f.seek(start)
            data = f.read(length)
        
        from fastapi.responses import Response
        return Response(
            content=data,
            status_code=206,
            headers={
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(length),
                "Content-Type": "video/mp4",
            },
        )
    
    return FileResponse(
        filepath,
        media_type="video/mp4",
    )


@router.delete("/api/clips/{filename}")
async def delete_clip(filename: str):
    if not filename.endswith(('.mp4', '.avi', '.h264')):
        raise HTTPException(status_code=400, detail="Invalid clip format")
    
    filepath = os.path.join(CLIPS_DIR, filename)
    if not os.path.exists(filepath):
        raise HTTPException(status_code=404, detail="Clip not found")
    
    os.remove(filepath)
    return {"status": "deleted", "filename": filename}

@router.get("/health")
async def health():
    return {
        "status": "healthy",
        "dual_cameras": True,
        "cameras_running": camera_manager.running,
        "pipelines": len(camera_manager.get_all_pipelines()),
        "recorders": len(recorder_manager.recorders),
        "rolling": recorder_manager.rolling_active
    }


@router.post("/api/imu/monitor/start", dependencies=[Depends(require_cloudflare_access)])
async def start_imu_monitor():
    try:
        return await imu_safety_service.start()
    except (ImportError, OSError, RuntimeError, ValueError) as e:
        logger.error("Could not start MPU6050 safety monitoring: %s", e)
        raise HTTPException(status_code=503, detail=str(e)) from e


@router.post("/api/imu/monitor/stop", dependencies=[Depends(require_cloudflare_access)])
async def stop_imu_monitor():
    return await imu_safety_service.stop()


@router.get("/api/imu/monitor/status", dependencies=[Depends(require_cloudflare_access)])
async def imu_monitor_status():
    return imu_safety_service.status()
