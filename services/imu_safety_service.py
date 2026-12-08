import asyncio
import logging
import math
import os
import time
from typing import Any

import httpx

logger = logging.getLogger("bantai-server")


class MPU6050Reader:
    ACCEL_SCALE = 2048.0
    GYRO_SCALE = 131.0

    def __init__(self, bus_number: int, address: int):
        self.bus_number = bus_number
        self.address = address
        self.bus = None

    def open(self):
        try:
            from smbus2 import SMBus
        except ImportError as exc:
            raise RuntimeError("smbus2 is required to read the MPU6050") from exc

        self.bus = SMBus(self.bus_number)
        try:
            self.bus.write_byte_data(self.address, 0x6B, 0x00)
            self.bus.write_byte_data(self.address, 0x1C, 0x18)
            self.bus.write_byte_data(self.address, 0x1B, 0x00)
        except Exception:
            self.close()
            raise

    def read_sample(self) -> dict[str, float]:
        if self.bus is None:
            raise RuntimeError("MPU6050 is not initialized")
        raw = self.bus.read_i2c_block_data(self.address, 0x3B, 14)

        def signed_word(high: int, low: int) -> int:
            value = (high << 8) | low
            return value - 65536 if value >= 32768 else value

        return {
            "ax_g": signed_word(raw[0], raw[1]) / self.ACCEL_SCALE,
            "ay_g": signed_word(raw[2], raw[3]) / self.ACCEL_SCALE,
            "az_g": signed_word(raw[4], raw[5]) / self.ACCEL_SCALE,
            "gx_dps": signed_word(raw[8], raw[9]) / self.GYRO_SCALE,
            "gy_dps": signed_word(raw[10], raw[11]) / self.GYRO_SCALE,
            "gz_dps": signed_word(raw[12], raw[13]) / self.GYRO_SCALE,
        }

    def close(self):
        if self.bus is not None:
            self.bus.close()
            self.bus = None


class CrashSlideDetector:
    IMPACT_THRESHOLD_G = 3.0
    TILT_THRESHOLD_DEG = 55.0
    TILT_HOLD_SECONDS = 1.0
    IMPACT_WINDOW_SECONDS = 3.0
    SLIDE_LATERAL_THRESHOLD_G = 0.7
    SLIDE_ROLL_RATE_THRESHOLD_DPS = 90.0
    SLIDE_HOLD_SECONDS = 0.5
    EVENT_COOLDOWN_SECONDS = 30.0

    def __init__(self):
        self.previous_time: float | None = None
        self.previous_acceleration: tuple[float, float, float] | None = None
        self.impact_time: float | None = None
        self.tilt_started: float | None = None
        self.slide_started: float | None = None
        self.cooldown_until = 0.0

    def process_sample(self, sample: dict[str, float], timestamp: float | None = None) -> dict[str, Any] | None:
        timestamp = time.time() if timestamp is None else timestamp
        ax = sample["ax_g"]
        ay = sample["ay_g"]
        az = sample["az_g"]
        gx = sample["gx_dps"]
        gy = sample["gy_dps"]
        gz = sample["gz_dps"]

        acceleration_magnitude = math.sqrt(ax * ax + ay * ay + az * az)
        roll_deg = math.degrees(math.atan2(ay, az))
        pitch_deg = math.degrees(math.atan2(-ax, math.sqrt(ay * ay + az * az)))
        angular_rate_dps = math.sqrt(gx * gx + gy * gy + gz * gz)
        jerk_g_per_second = 0.0
        if self.previous_acceleration is not None and self.previous_time is not None:
            elapsed = timestamp - self.previous_time
            if elapsed > 0:
                jerk_g_per_second = math.sqrt(
                    (ax - self.previous_acceleration[0]) ** 2
                    + (ay - self.previous_acceleration[1]) ** 2
                    + (az - self.previous_acceleration[2]) ** 2
                ) / elapsed
        self.previous_acceleration = (ax, ay, az)
        self.previous_time = timestamp

        if acceleration_magnitude >= self.IMPACT_THRESHOLD_G:
            self.impact_time = timestamp

        tilt_deg = max(abs(roll_deg), abs(pitch_deg))
        if tilt_deg >= self.TILT_THRESHOLD_DEG:
            if self.tilt_started is None:
                self.tilt_started = timestamp
        else:
            self.tilt_started = None

        lateral_acceleration_g = abs(ay)
        slide_signature = lateral_acceleration_g >= self.SLIDE_LATERAL_THRESHOLD_G and (
            lateral_acceleration_g >= 1.3
            or (
                tilt_deg >= 40.0
                and abs(gx) >= self.SLIDE_ROLL_RATE_THRESHOLD_DPS
            )
        )
        if slide_signature:
            if self.slide_started is None:
                self.slide_started = timestamp
        else:
            self.slide_started = None

        if timestamp < self.cooldown_until:
            return None

        crash_confirmed = (
            self.tilt_started is not None
            and timestamp - self.tilt_started >= self.TILT_HOLD_SECONDS
            and (
                angular_rate_dps >= 150.0
                or (
                    self.impact_time is not None
                    and timestamp - self.impact_time <= self.IMPACT_WINDOW_SECONDS
                )
            )
        )
        slide_suspected = (
            self.slide_started is not None
            and timestamp - self.slide_started >= self.SLIDE_HOLD_SECONDS
        )

        if crash_confirmed:
            event_type = "possible_crash"
        elif slide_suspected:
            event_type = "possible_slide"
        else:
            return None

        self.cooldown_until = timestamp + self.EVENT_COOLDOWN_SECONDS
        return {
            "event_type": event_type,
            "timestamp": timestamp,
            "acceleration_magnitude_g": round(acceleration_magnitude, 3),
            "roll_deg": round(roll_deg, 2),
            "pitch_deg": round(pitch_deg, 2),
            "angular_rate_dps": round(angular_rate_dps, 2),
            "jerk_g_per_second": round(jerk_g_per_second, 2),
            "sample": sample,
        }


class IMUSafetyService:
    def __init__(self):
        self.reader: MPU6050Reader | None = None
        self.monitor_task: asyncio.Task | None = None
        self.detector = CrashSlideDetector()
        self.last_event: dict[str, Any] | None = None
        self.last_error: str | None = None
        self._lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return self.monitor_task is not None and not self.monitor_task.done()

    async def start(self) -> dict[str, Any]:
        async with self._lock:
            if self.running:
                return self.status()

            bus_number = int(os.getenv("MPU6050_I2C_BUS", "1"))
            address = int(os.getenv("MPU6050_I2C_ADDRESS", "0x68"), 0)
            sample_rate_hz = float(os.getenv("MPU6050_SAMPLE_RATE_HZ", "50"))
            if not math.isfinite(sample_rate_hz) or sample_rate_hz <= 0:
                raise ValueError("MPU6050_SAMPLE_RATE_HZ must be a finite number greater than zero")

            self.reader = MPU6050Reader(bus_number, address)
            try:
                await asyncio.to_thread(self.reader.open)
            except Exception:
                self.reader = None
                raise

            self.detector = CrashSlideDetector()
            self.last_error = None
            self.monitor_task = asyncio.create_task(
                self._monitor_loop(1.0 / sample_rate_hz),
                name="mpu6050-safety-monitor",
            )
            return self.status()

    async def stop(self) -> dict[str, Any]:
        async with self._lock:
            task = self.monitor_task
            self.monitor_task = None
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            if self.reader is not None:
                await asyncio.to_thread(self.reader.close)
                self.reader = None
            return self.status()

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "last_event": self.last_event,
            "last_error": self.last_error,
            "event_endpoint_configured": bool(os.getenv("BANTAI_CRASH_EVENT_URL", "").strip()),
        }

    async def _monitor_loop(self, interval: float):
        try:
            while True:
                started = time.monotonic()
                if self.reader is None:
                    raise RuntimeError("MPU6050 reader is unavailable")
                sample = await self._read_sample()
                event = self.detector.process_sample(sample)
                if event is not None:
                    self.last_event = event
                    try:
                        await self._send_event(event)
                    except (httpx.HTTPError, ValueError) as exc:
                        self.last_error = str(exc)
                        logger.exception("Could not forward safety event to the configured Bantai API controller")
                await asyncio.sleep(max(0.0, interval - (time.monotonic() - started)))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = str(exc)
            logger.exception("MPU6050 safety monitor stopped after a sensor or processing error")
        finally:
            if self.reader is not None:
                await asyncio.to_thread(self.reader.close)
                self.reader = None
            self.monitor_task = None

    async def _read_sample(self) -> dict[str, float]:
        if self.reader is None:
            raise RuntimeError("MPU6050 reader is unavailable")
        read_task = asyncio.create_task(asyncio.to_thread(self.reader.read_sample))
        try:
            return await asyncio.shield(read_task)
        except asyncio.CancelledError:
            await read_task
            raise

    async def _send_event(self, event: dict[str, Any]):
        endpoint = os.getenv("BANTAI_CRASH_EVENT_URL", "").strip()
        if not endpoint:
            self.last_error = "BANTAI_CRASH_EVENT_URL is not configured"
            logger.error("Safety event detected but BANTAI_CRASH_EVENT_URL is not configured")
            return
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(endpoint, json=event)
            response.raise_for_status()
        self.last_error = None
        logger.info("Forwarded %s event to the configured Bantai API controller", event["event_type"])


imu_safety_service = IMUSafetyService()
