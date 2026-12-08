import cv2
import os
import logging
import time
import threading
import re
from datetime import datetime
from pathlib import Path

from config.settings import CLIPS_DIR, RECORDING_FPS, CAMERA_WIDTH, CAMERA_HEIGHT

logger = logging.getLogger("bantai-server")

class RollingRecorder:
    def __init__(self, camera_name: str, pipeline):
        self.camera_name = camera_name
        self.pipeline = pipeline
        self.user_id = None
        self.running = False
        self.recording = False
        self.writer = None
        self.current_filename = None
        self.thread = None
        self.start_time = None
        self.segment_duration = 30  # seconds per clip
        
        # Ensure clips directory exists
        os.makedirs(CLIPS_DIR, exist_ok=True)
    
    def start_rolling(self, user_id=None):
        if self.recording:
            return
        self.user_id = user_id
        self.recording = True
        if not self.running:
            self.running = True
            self.thread = threading.Thread(target=self._record_loop, daemon=True)
            self.thread.start()
        logger.info(f"Started rolling recording for {self.camera_name}")
    
    def stop_rolling(self):
        self.recording = False
        if self.writer:
            self.writer.release()
            self.writer = None
        logger.info(f"Stopped rolling recording for {self.camera_name}")
    
    def stop_all(self):
        self.stop_rolling()
        self.running = False
        if self.thread:
            self.thread.join(timeout=2)
    
    def _create_writer(self):
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        user_prefix = ""
        if self.user_id:
            safe_user_id = re.sub(r"[^A-Za-z0-9_-]", "_", self.user_id)
            user_prefix = f"{safe_user_id}_"
        filename = f"{user_prefix}{self.camera_name}_{timestamp}_h264.mp4"
        filepath = os.path.join(CLIPS_DIR, filename)
        self.current_filename = filepath
        
        # Try to use H.264 codec
        fourcc = cv2.VideoWriter_fourcc(*'avc1')  # H.264
        try:
            self.writer = cv2.VideoWriter(filepath, fourcc, RECORDING_FPS, (CAMERA_WIDTH, CAMERA_HEIGHT))
            if not self.writer.isOpened():
                # Fallback to mp4v if h264 not available
                fourcc = cv2.VideoWriter_fourcc(*'mp4v')
                self.writer = cv2.VideoWriter(filepath.replace('_h264.mp4', '.mp4'), fourcc, RECORDING_FPS, (CAMERA_WIDTH, CAMERA_HEIGHT))
                self.current_filename = filepath.replace('_h264.mp4', '.mp4')
            logger.info(f"Recording {self.camera_name} to {self.current_filename}")
        except Exception as e:
            logger.error(f"Failed to create writer for {self.camera_name}: {e}")
            self.writer = None
    
    def _record_loop(self):
        self.start_time = time.time()
        self._create_writer()
        
        while self.running:
            if not self.recording:
                if self.writer:
                    self.writer.release()
                    self.writer = None
                time.sleep(0.1)
                continue
            
            # Check if need to start new segment
            if self.writer is None or (time.time() - self.start_time) >= self.segment_duration:
                if self.writer:
                    self.writer.release()
                self.start_time = time.time()
                self._create_writer()
            
            frame = self.pipeline.get_frame()
            if frame is not None and self.writer is not None:
                # Ensure frame is correct size
                if frame.shape[1] != CAMERA_WIDTH or frame.shape[0] != CAMERA_HEIGHT:
                    frame = cv2.resize(frame, (CAMERA_WIDTH, CAMERA_HEIGHT))
                self.writer.write(frame)
            else:
                time.sleep(0.01)
            
            time.sleep(1.0 / RECORDING_FPS)

class RollingRecorderManager:
    def __init__(self):
        self.recorders = {}
        self.rolling_active = False
        self.active_user_id = None
        self.active_device_id = None
        self.active_location = None
        self.active_access_token = None
    
    def setup_recorders(self, camera_manager):
        for name, pipeline in camera_manager.get_all_pipelines().items():
            if name not in self.recorders:
                self.recorders[name] = RollingRecorder(name, pipeline)
    
    def start_rolling_all(self, user_id=None, device_id=None, access_token=None):
        if self.rolling_active:
            if user_id is None or (
                user_id == self.active_user_id
                and (device_id is None or device_id == self.active_device_id)
            ):
                return
            raise ValueError("Rolling recording is active for another user")

        for recorder in self.recorders.values():
            recorder.start_rolling(user_id)
        self.active_user_id = user_id
        self.active_device_id = device_id
        self.active_location = None
        self.active_access_token = access_token
        self.rolling_active = True
        logger.info("Started rolling for all cameras")

    def update_active_location(self, user_id, latitude, longitude):
        if not self.rolling_active or user_id != self.active_user_id:
            return False
        self.active_location = {
            "latitude": latitude,
            "longitude": longitude,
        }
        return True

    def update_active_access_token(self, user_id, access_token):
        if not self.rolling_active or user_id != self.active_user_id:
            return False
        self.active_access_token = access_token
        return True
    
    def stop_rolling_all(self):
        for recorder in self.recorders.values():
            recorder.stop_rolling()
        self.rolling_active = False
        self.active_user_id = None
        self.active_device_id = None
        self.active_location = None
        self.active_access_token = None
        logger.info("Stopped rolling for all cameras")
    
    def stop_all(self):
        for recorder in self.recorders.values():
            recorder.stop_all()
        self.recorders.clear()
        self.rolling_active = False
        self.active_user_id = None
        self.active_device_id = None
        self.active_location = None
        self.active_access_token = None

recorder_manager = RollingRecorderManager()
