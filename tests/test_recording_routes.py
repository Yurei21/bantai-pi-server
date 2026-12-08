import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException

from api.routes import (
    start_recording,
    stop_recording,
    update_session_location,
    update_session_token,
)


class RecordingRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_starts_cameras_and_records_for_user(self):
        camera_manager = SimpleNamespace(
            running=False,
            start_all=Mock(),
        )
        recorder_manager = SimpleNamespace(
            rolling_active=False,
            active_user_id=None,
            active_device_id=None,
            setup_recorders=Mock(),
            start_rolling_all=Mock(),
        )
        with (
            patch("api.routes.camera_manager", camera_manager),
            patch("api.routes.recorder_manager", recorder_manager),
            patch(
                "api.routes._provisioned_identity",
                return_value={"user_id": "rider-123", "device_id": "pi-123"},
            ),
        ):
            result = await start_recording(
                {
                    "user_id": "rider-123",
                    "access_token": "jwt-token",
                }
            )

        camera_manager.start_all.assert_called_once_with([0, 1])
        recorder_manager.setup_recorders.assert_called_once_with(camera_manager)
        recorder_manager.start_rolling_all.assert_called_once_with(
            user_id="rider-123",
            device_id="pi-123",
            access_token="jwt-token",
        )
        self.assertEqual(
            result,
            {
                "status": "recording",
                "user_id": "rider-123",
                "device_id": "pi-123",
            },
        )

    async def test_start_requires_user_id(self):
        with patch("api.routes.recorder_manager") as recorder_manager:
            with self.assertRaises(HTTPException) as raised:
                await start_recording({})

        self.assertEqual(raised.exception.status_code, 400)
        recorder_manager.start_rolling_all.assert_not_called()

    async def test_start_rejects_mismatched_provisioned_user(self):
        with patch(
            "api.routes._provisioned_identity",
            return_value={"user_id": "rider-456", "device_id": "pi-123"},
        ):
            with self.assertRaises(HTTPException) as raised:
                await start_recording(
                    {
                        "user_id": "rider-123",
                        "device_id": "pi-123",
                        "access_token": "jwt-token",
                    }
                )

        self.assertEqual(raised.exception.status_code, 409)

    async def test_location_update_requires_active_user_session(self):
        recorder_manager = SimpleNamespace(
            update_active_location=Mock(return_value=False),
        )
        with patch("api.routes.recorder_manager", recorder_manager):
            with self.assertRaises(HTTPException) as raised:
                await update_session_location(
                    {
                        "user_id": "rider-123",
                        "access_token": "jwt-token",
                        "latitude": 10.0,
                        "longitude": 20.0,
                    }
                )

        self.assertEqual(raised.exception.status_code, 409)

    async def test_location_update_saves_coordinates_for_active_user(self):
        recorder_manager = SimpleNamespace(
            update_active_location=Mock(return_value=True),
            update_active_access_token=Mock(return_value=True),
        )
        with patch("api.routes.recorder_manager", recorder_manager):
            result = await update_session_location(
                {
                    "user_id": "rider-123",
                    "access_token": "jwt-token",
                    "latitude": 10.5,
                    "longitude": 20.25,
                }
            )

        recorder_manager.update_active_location.assert_called_once_with(
            "rider-123",
            10.5,
            20.25,
        )
        recorder_manager.update_active_access_token.assert_called_once_with(
            "rider-123",
            "jwt-token",
        )
        self.assertEqual(result, {"status": "location_updated"})

    async def test_location_update_rejects_invalid_coordinates(self):
        with self.assertRaises(HTTPException) as raised:
            await update_session_location(
                {
                    "user_id": "rider-123",
                    "access_token": "jwt-token",
                    "latitude": 91,
                    "longitude": 20,
                }
            )

        self.assertEqual(raised.exception.status_code, 400)

    async def test_token_refresh_updates_active_session(self):
        recorder_manager = SimpleNamespace(
            update_active_access_token=Mock(return_value=True),
        )
        with patch("api.routes.recorder_manager", recorder_manager):
            result = await update_session_token(
                {
                    "user_id": "rider-123",
                    "access_token": "new-jwt-token",
                }
            )

        recorder_manager.update_active_access_token.assert_called_once_with(
            "rider-123",
            "new-jwt-token",
        )
        self.assertEqual(result, {"status": "token_updated"})

    async def test_stop_rejects_a_different_active_user(self):
        recorder_manager = SimpleNamespace(
            rolling_active=True,
            active_user_id="rider-123",
            stop_rolling_all=Mock(),
        )
        with patch("api.routes.recorder_manager", recorder_manager):
            with self.assertRaises(HTTPException) as raised:
                await stop_recording({"user_id": "rider-456"})

        self.assertEqual(raised.exception.status_code, 409)
        recorder_manager.stop_rolling_all.assert_not_called()

    async def test_stop_stops_recording_for_active_user(self):
        recorder_manager = SimpleNamespace(
            rolling_active=True,
            active_user_id="rider-123",
            stop_rolling_all=Mock(),
        )
        with patch("api.routes.recorder_manager", recorder_manager):
            result = await stop_recording({"user_id": "rider-123"})

        recorder_manager.stop_rolling_all.assert_called_once_with()
        self.assertEqual(result, {"status": "stopped", "user_id": "rider-123"})


if __name__ == "__main__":
    unittest.main()
