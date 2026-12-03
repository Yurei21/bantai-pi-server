 # Bantai Pi Server

Local server for Raspberry Pi to connect with Flutter app via hotspot. Supports:
- WebSocket control for commands (start rolling, stop rolling)
- WebRTC streaming of two CSI/camera feeds to Cloudflare TURN server
- Live camera view through web interface
- REST API for status

## Quick Start
```bash
./start_server.sh
```

Copy `.env.example` to `.env` on the Pi and configure the Cloudflare SFU credentials and trusted Access service-token credentials. The `/offer` and `/api/sfu/*` routes validate the service-token headers; configure the same token only in trusted server-side clients. Never commit or share `.env`.

Server runs on `http://0.0.0.0:8000`

## Endpoints
- `GET /` - Web interface
- `WS /ws/control` - Control WebSocket for commands
- `WS /ws/camera/{id}` - MJPEG stream per camera
- `POST /offer` - WebRTC offer/answer for P2P streaming (Cloudflare Access service token required)
- `/api/sfu/*` - Cloudflare SFU publish/subscribe (Cloudflare Access service token required)
- `GET /health` - Health check
- `GET /api/status` - Server status

## Commands (via WebSocket)
```json
{"command": "start_rolling"}
{"command": "stop_rolling"}
{"command": "start_streaming"}
{"command": "get_status"}
```
