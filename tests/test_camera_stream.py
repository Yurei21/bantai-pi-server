import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException

from api.routes import health, mjpeg_stream


class PiHealthRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_returns_live_camera_and_recording_state(self):
        camera_manager = SimpleNamespace(
            running=True,
            get_all_pipelines=Mock(return_value={"cam0": object(), "cam1": object()}),
        )
        recorder_manager = SimpleNamespace(
            recorders={"cam0": object()},
            rolling_active=True,
        )

        with patch("api.routes.camera_manager", camera_manager):
            with patch("api.routes.recorder_manager", recorder_manager):
                payload = await health()

        self.assertEqual(
            payload,
            {
                "status": "healthy",
                "dual_cameras": True,
                "cameras_running": True,
                "pipelines": 2,
                "recorders": 1,
                "rolling": True,
            },
        )


class MjpegCameraStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_unknown_camera_id(self):
        with patch("api.routes.camera_manager") as camera_manager:
            with self.assertRaises(HTTPException) as raised:
                await mjpeg_stream(2)

        self.assertEqual(raised.exception.status_code, 404)
        camera_manager.start_all.assert_not_called()

    async def test_reports_unavailable_camera_pipeline(self):
        camera_manager = SimpleNamespace(
            running=True,
            get_pipeline=Mock(return_value=None),
        )
        with patch("api.routes.camera_manager", camera_manager):
            with self.assertRaises(HTTPException) as raised:
                await mjpeg_stream(0)

        self.assertEqual(raised.exception.status_code, 503)

    async def test_starts_cameras_and_returns_uncached_mjpeg_response(self):
        pipeline = object()
        camera_manager = SimpleNamespace(
            running=False,
            start_all=Mock(),
            get_pipeline=Mock(return_value=pipeline),
        )
        with patch("api.routes.camera_manager", camera_manager):
            response = await mjpeg_stream(1)

        camera_manager.start_all.assert_called_once_with([0, 1])
        camera_manager.get_pipeline.assert_called_once_with("cam1")
        self.assertTrue(
            response.headers["content-type"].startswith("multipart/x-mixed-replace")
        )
        self.assertEqual(response.headers["cache-control"], "no-store")


if __name__ == "__main__":
    unittest.main()
