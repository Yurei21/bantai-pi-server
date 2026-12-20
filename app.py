#!/usr/bin/env python3
import logging
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

load_dotenv()

from api.routes import router
from config.settings import HOST, PORT, ALLOWED_ORIGINS

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("bantai-server")

app = FastAPI(
    title="Bantai Pi Server",
    description="Dual CSI Camera Server with WebRTC Streaming and Rolling Recording",
    version="2.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)

@app.on_event("startup")
async def startup_event():
    logger.info("Bantai Pi Server starting up...")
    logger.info("Dual CSI camera pipelines ready")
    from services.imu_safety_service import imu_safety_service

    try:
        status = await imu_safety_service.start()
        logger.info("MPU6050 safety monitor startup status: %s", status)
    except (ImportError, OSError, RuntimeError, ValueError):
        logger.exception("Could not start MPU6050 safety monitoring")

@app.on_event("shutdown")
async def shutdown_event():
    logger.info("Shutting down Bantai Pi Server...")
    from cameras.pipeline import camera_manager
    from recording.recorder import recorder_manager
    from streaming.webrtc import webrtc_manager
    recorder_manager.stop_all()
    camera_manager.stop_all()
    await webrtc_manager.close_all()
    from streaming.cloudflare_sfu import sfu_publisher
    await sfu_publisher.stop()
    from services.imu_safety_service import imu_safety_service
    await imu_safety_service.stop()

if __name__ == "__main__":
    logger.info(f"Starting server on {HOST}:{PORT}")
    uvicorn.run(
        "app:app",
        host=HOST,
        port=PORT,
        log_level="info",
        reload=False,
        timeout_keep_alive=30,
        timeout_graceful_shutdown=10,
    )
