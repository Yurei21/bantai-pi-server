import unittest
from unittest.mock import AsyncMock, Mock, patch

from services.imu_safety_service import CrashSlideDetector, IMUSafetyService, MPU6050Reader


class CrashSlideDetectorTests(unittest.TestCase):
    def sample(self, ax=0.0, ay=0.0, az=1.0, gx=0.0, gy=0.0, gz=0.0):
        return {
            "ax_g": ax,
            "ay_g": ay,
            "az_g": az,
            "gx_dps": gx,
            "gy_dps": gy,
            "gz_dps": gz,
        }

    def test_confirms_crash_after_impact_and_sustained_tilt(self):
        detector = CrashSlideDetector()

        self.assertIsNone(detector.process_sample(self.sample(az=3.2), timestamp=10.0))
        self.assertIsNone(detector.process_sample(self.sample(ay=0.9, az=0.2), timestamp=10.1))
        event = detector.process_sample(self.sample(ay=0.9, az=0.2), timestamp=11.2)

        self.assertIsNotNone(event)
        self.assertEqual(event["event_type"], "possible_crash")

    def test_suspects_slide_only_after_sustained_lateral_signature(self):
        detector = CrashSlideDetector()

        self.assertIsNone(detector.process_sample(self.sample(ay=0.8, az=0.5, gx=100.0), timestamp=20.0))
        event = detector.process_sample(self.sample(ay=0.8, az=0.5, gx=100.0), timestamp=20.6)

        self.assertIsNotNone(event)
        self.assertEqual(event["event_type"], "possible_slide")

    def test_does_not_flag_steady_cornering_as_slide(self):
        detector = CrashSlideDetector()

        self.assertIsNone(detector.process_sample(self.sample(ay=0.8, az=0.5), timestamp=25.0))
        self.assertIsNone(detector.process_sample(self.sample(ay=0.8, az=0.5), timestamp=25.6))

    def test_does_not_repeat_events_during_cooldown(self):
        detector = CrashSlideDetector()
        tilted_impact = self.sample(ay=0.9, az=0.2)
        detector.process_sample(self.sample(az=3.2), timestamp=30.0)
        detector.process_sample(tilted_impact, timestamp=30.1)
        first_event = detector.process_sample(tilted_impact, timestamp=31.2)

        self.assertIsNotNone(first_event)
        self.assertIsNone(detector.process_sample(tilted_impact, timestamp=32.0))

    def test_reads_acceleration_and_gyro_values_in_physical_units(self):
        reader = MPU6050Reader(1, 0x68)
        reader.bus = Mock()
        reader.bus.read_i2c_block_data.return_value = [
            0x08, 0x00, 0xF8, 0x00, 0x40, 0x00,
            0, 0, 0x00, 0x83, 0xFF, 0x7D, 0, 0,
        ]

        sample = reader.read_sample()

        self.assertEqual(sample["ax_g"], 1.0)
        self.assertEqual(sample["ay_g"], -1.0)
        self.assertEqual(sample["az_g"], 8.0)
        self.assertAlmostEqual(sample["gx_dps"], 1.0)
        self.assertAlmostEqual(sample["gy_dps"], -1.0)


class IMUSafetyServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_stops_monitor_and_closes_reader(self):
        reader = Mock()
        service = IMUSafetyService()

        with patch.dict("os.environ", {
            "MPU6050_I2C_BUS": "1",
            "MPU6050_I2C_ADDRESS": "0x68",
            "MPU6050_SAMPLE_RATE_HZ": "50",
        }):
            with patch("services.imu_safety_service.MPU6050Reader", return_value=reader):
                await service.start()
                status = await service.stop()

        self.assertFalse(status["running"])
        reader.close.assert_called_once_with()

    async def test_posts_detected_event_to_configured_controller_url(self):
        response = Mock()
        client = AsyncMock()
        client.post.return_value = response
        client_context = AsyncMock()
        client_context.__aenter__.return_value = client
        event = {"event_type": "possible_crash"}

        with patch.dict("os.environ", {"BANTAI_CRASH_EVENT_URL": "https://www.bantai.online/api/v1/test"}):
            with patch("services.imu_safety_service.httpx.AsyncClient", return_value=client_context):
                await IMUSafetyService()._send_event(event)

        client.post.assert_awaited_once_with(
            "https://www.bantai.online/api/v1/test",
            json=event,
        )
        response.raise_for_status.assert_called_once_with()

    async def test_records_missing_controller_url_without_sending(self):
        service = IMUSafetyService()

        with patch.dict("os.environ", {}, clear=True):
            await service._send_event({"event_type": "possible_crash"})

        self.assertEqual(service.last_error, "BANTAI_CRASH_EVENT_URL is not configured")


if __name__ == "__main__":
    unittest.main()
