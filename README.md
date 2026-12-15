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
- `POST /api/imu/monitor/start` - Start MPU6050 monitoring
- `POST /api/imu/monitor/stop` - Stop MPU6050 monitoring
- `GET /api/imu/monitor/status` - Read monitoring status
- `GET /health` - Health check
- `GET /api/status` - Server status

## MPU6050 crash/slide monitoring
The monitor starts automatically when the Pi server starts. Connect the MPU6050 over I2C and mount it with x forward, y lateral, and z up (or adjust the axis mapping in the service); configure `MPU6050_I2C_BUS`, `MPU6050_I2C_ADDRESS`, and `MPU6050_SAMPLE_RATE_HZ` in `.env`. Set `BANTAI_CRASH_EVENT_URL` to the complete controller endpoint that should receive detected events. The Pi sends a JSON POST containing `event_type` (`possible_crash` or `possible_slide`), timestamp, calculated motion values, and the raw normalized sample. A missing endpoint is logged and events are not forwarded. The IMU monitor control/status endpoints do not use Cloudflare Access; restrict access to this Pi server at the network level.

The detector uses acceleration magnitude `a = sqrt(ax² + ay² + az²)`, roll `atan2(ay, az)`, pitch `atan2(-ax, sqrt(ay² + az²))`, and angular-rate magnitude `sqrt(gx² + gy² + gz²)`. A possible crash requires sustained tilt plus a recent high-g impact or high angular rate; a possible slide requires sustained lateral acceleration plus either very high lateral acceleration or a steep tilt with rapid roll rate. These are conservative prototype heuristics, not a validated safety system: sensor mounting, coordinate orientation, road conditions, and test rides affect results. MPU6050 data alone cannot reliably confirm that a motorcycle is sliding, and thresholds should be calibrated and validated on the actual installation.

This design follows published two-wheeler fall-detection work combining thresholded three-axis acceleration and angular velocity, with a staged decision process ([powered-two-wheeler fall detection study](https://www.sciencedirect.com/science/article/pii/S0967066112002304)). The acceleration-magnitude and post-event stability checks are also consistent with general inertial fall-detection methods ([PIPTO study](https://www.ncbi.nlm.nih.gov/pmc/articles/PMC10534597/)); the latter is not motorcycle-specific. Published thresholds should not be assumed to transfer to this motorcycle/sensor mounting.

## Commands (via WebSocket)
```json
{"command": "start_rolling"}
{"command": "stop_rolling"}
{"command": "start_streaming"}
{"command": "get_status"}
```
