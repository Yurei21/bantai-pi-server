import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any

import httpx
from httpx import HTTPStatusError
from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
from aioice import ice
from aiortc import rtcicetransport

from streaming.webrtc import CameraVideoTrack

logger = logging.getLogger("bantai-server")
_relay_only_ice_enabled = False
_dtls_datagram_trace_enabled = False


def summarize_sdp_candidates(sdp: str, limit: int = 32) -> list[dict[str, str]]:
    """Return candidate routing metadata without logging SDP credentials or attributes."""
    candidates = []
    mid = "session"
    for line in sdp.splitlines():
        if line.startswith("a=mid:"):
            mid = line[6:]
        elif line.startswith("a=candidate:"):
            fields = line.split()
            if len(fields) < 8 or fields[6] != "typ":
                continue
            candidates.append({
                "mid": mid,
                "protocol": fields[2].lower(),
                "address": fields[4],
                "port": fields[5],
                "type": fields[7].lower(),
            })
            if len(candidates) >= limit:
                break
    return candidates


def _enable_relay_only_ice() -> None:
    """Force aiortc ICE gathering to use relay candidates only."""
    global _relay_only_ice_enabled
    if _relay_only_ice_enabled:
        return

    original_connection = rtcicetransport.Connection

    def relay_connection(*args, **kwargs):
        kwargs["transport_policy"] = ice.TransportPolicy.RELAY
        return original_connection(*args, **kwargs)

    rtcicetransport.Connection = relay_connection
    _relay_only_ice_enabled = True


def _enable_dtls_datagram_tracing() -> None:
    """Log publisher DTLS datagram direction and size, never packet contents."""
    global _dtls_datagram_trace_enabled
    if _dtls_datagram_trace_enabled:
        return

    from aiortc import rtcdtlstransport

    original_write_ssl = rtcdtlstransport.RTCDtlsTransport._write_ssl
    original_recv_next = rtcdtlstransport.RTCDtlsTransport._recv_next

    async def traced_write_ssl(transport):
        ice_transport = transport.transport
        original_send = ice_transport._send

        async def traced_send(data):
            logger.info(
                "SFU publisher DTLS datagram sent: role=%s state=%s bytes=%d",
                getattr(transport, "_role", None), transport.state, len(data),
            )
            return await original_send(data)

        ice_transport._send = traced_send
        try:
            await original_write_ssl(transport)
        finally:
            ice_transport._send = original_send

    async def traced_recv_next(transport):
        ice_transport = transport.transport
        original_recv = ice_transport._recv

        async def traced_recv():
            data = await original_recv()
            logger.info(
                "SFU publisher DTLS datagram received: role=%s state=%s bytes=%d",
                getattr(transport, "_role", None), transport.state, len(data),
            )
            return data

        ice_transport._recv = traced_recv
        try:
            await original_recv_next(transport)
        finally:
            ice_transport._recv = original_recv

    rtcdtlstransport.RTCDtlsTransport._write_ssl = traced_write_ssl
    rtcdtlstransport.RTCDtlsTransport._recv_next = traced_recv_next
    _dtls_datagram_trace_enabled = True
    logger.warning("SFU publisher DTLS datagram tracing enabled; packet contents are not logged")


if os.getenv("CF_SFU_DTLS_DATAGRAM_TRACE", "0").strip().lower() in {
    "1", "true", "yes", "on"
}:
    _enable_dtls_datagram_tracing()

class CloudflareSFUPublisher:
    """Publish the Pi's shared camera pipelines as named SFU tracks."""

    def __init__(self):
        self.app_id = os.getenv("CF_SFU_APP_ID", "").strip()
        self.app_secret = os.getenv("CF_SFU_APP_SECRET", "").strip()
        self.turn_urls = [url.strip() for url in os.getenv("CF_SFU_TURN_URLS", "").split(",") if url.strip()]
        self.turn_username = os.getenv("CF_SFU_TURN_USERNAME", "").strip()
        self.turn_credential = os.getenv("CF_SFU_TURN_CREDENTIAL", "").strip()
        self.relay_only = os.getenv("CF_SFU_RELAY_ONLY", "0").strip().lower() in {
            "1", "true", "yes", "on"
        }
        self.pc: RTCPeerConnection | None = None
        self.session_id: str | None = None
        self._connection_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._http: httpx.AsyncClient | None = None

    @property
    def configured(self) -> bool:
        return bool(self.app_id and self.app_secret)

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict:
        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=f"https://rtc.live.cloudflare.com/v1/apps/{self.app_id}",
                headers={"Authorization": f"Bearer {self.app_secret}"},
                timeout=30,
            )
        response = await self._http.request(method, path, **kwargs)
        logger.info(
            "Cloudflare SFU API response: time_utc=%s app_id=%s method=%s path=%s status=%d cf_ray=%s",
            datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            self.app_id,
            method,
            path,
            response.status_code,
            response.headers.get("cf-ray", "not-present"),
        )
        response.raise_for_status()
        data = response.json()
        if data.get("errorCode"):
            raise RuntimeError(data.get("errorDescription", data["errorCode"]))
        return data

    async def start(self, camera_manager) -> dict:
        async with self._lock:
            if not self.configured:
                raise RuntimeError("Cloudflare SFU credentials are not configured")
            if self.pc and self.pc.connectionState not in ("failed", "closed"):
                return {"session_id": self.session_id, "tracks": ["cam0", "cam1"]}

            pipelines = camera_manager.get_all_pipelines()
            if not all(name in pipelines for name in ("cam0", "cam1")):
                raise RuntimeError("Both camera pipelines must be running")

            ice_servers = [RTCIceServer(urls=["stun:stun.cloudflare.com:3478"])]
            if self.turn_urls:
                if not self.turn_username or not self.turn_credential:
                    raise RuntimeError("CF_SFU_TURN_USERNAME and CF_SFU_TURN_CREDENTIAL are required when CF_SFU_TURN_URLS is set")
                ice_servers.append(RTCIceServer(
                    urls=self.turn_urls,
                    username=self.turn_username,
                    credential=self.turn_credential,
                ))
                logger.info("SFU publisher configured with TURN relay (%d URL(s))", len(self.turn_urls))
            else:
                if self.relay_only:
                    raise RuntimeError(
                        "CF_SFU_RELAY_ONLY requires CF_SFU_TURN_URLS to be configured"
                    )
                logger.warning("SFU publisher has no TURN server configured; using STUN only")
            if self.relay_only:
                _enable_relay_only_ice()
                logger.warning(
                    "SFU publisher relay-only ICE enabled; direct host and STUN candidates disabled"
                )
            pc = RTCPeerConnection(RTCConfiguration(iceServers=ice_servers))
            self._log_peer_connection(pc, "publisher")
            session_id = None
            logged_dtls_transports = set()
            try:
                tracks = {}
                for camera_name in ("cam0", "cam1"):
                    track = CameraVideoTrack(camera_name, pipelines[camera_name])
                    transceiver = pc.addTransceiver(track, direction="sendonly")
                    tracks[camera_name] = transceiver
                    dtls_transport = transceiver.sender.transport
                    if dtls_transport not in logged_dtls_transports:
                        logged_dtls_transports.add(dtls_transport)
                        self._log_dtls_transport(
                            dtls_transport, "publisher", lambda: session_id
                        )

                offer = await pc.createOffer()
                await pc.setLocalDescription(offer)
                await self._wait_for_ice(pc)

                session = await self._request("POST", "/sessions/new")
                session_id = session["sessionId"]
                published = await self._request(
                    "POST", f"/sessions/{session_id}/tracks/new",
                    json={
                        "sessionDescription": {"type": pc.localDescription.type, "sdp": pc.localDescription.sdp},
                        "tracks": [
                            {"location": "local", "mid": transceiver.mid, "trackName": name}
                            for name, transceiver in tracks.items()
                        ],
                    },
                )
                description = published.get("sessionDescription")
                if not description:
                    raise RuntimeError("Cloudflare SFU response omitted session description")
                results = published.get("tracks", [])
                errors = [item for item in results if item.get("errorCode")]
                if errors:
                    raise RuntimeError("SFU track publish failed: " + "; ".join(item.get("errorDescription", item["errorCode"]) for item in errors))
                logger.info(
                    "Cloudflare SFU publisher track allocation: session=%s results=%s",
                    session_id,
                    results,
                )
                answer_sdp = description.get("sdp", "")
                normalized_sdp = self._normalize_bundled_answer_candidates(answer_sdp)
                if normalized_sdp != answer_sdp:
                    logger.debug("Normalized bundled ICE candidates and DTLS attributes for aiortc")
                self._validate_remote_dtls_fingerprints(normalized_sdp)
                self._log_sdp_setup_roles(
                    "publisher", pc.localDescription.sdp, normalized_sdp
                )
                await pc.setRemoteDescription(RTCSessionDescription(sdp=normalized_sdp, type=description["type"]))
                self.pc = pc
                self.session_id = session_id
                logger.info("SFU publisher negotiation submitted; waiting for ICE connection")
                await self._wait_for_connection(pc, timeout=60)
                if pc.connectionState != "connected":
                    raise RuntimeError(
                        f"SFU publisher failed to connect (ICE={pc.iceConnectionState}, peer={pc.connectionState})"
                    )
                logger.info("SFU publisher connected; tracks ready for subscription")
                self._connection_task = asyncio.create_task(
                    self._monitor_connection(pc, session_id),
                    name=f"sfu-publisher-{session_id[:8]}",
                )
                return {"session_id": session_id, "tracks": list(tracks)}
            except Exception:
                logger.exception("Cloudflare SFU publisher setup failed")
                await pc.close()
                if session_id:
                    try:
                        await self._close_session(session_id)
                    except Exception:
                        logger.warning("Could not clean up failed SFU session %s", session_id)
                raise

    @staticmethod
    def _log_peer_connection(pc: RTCPeerConnection, label: str) -> None:
        @pc.on("icegatheringstatechange")
        async def on_ice_gathering_state_change():
            logger.info("SFU %s ICE gathering state: %s", label, pc.iceGatheringState)

        @pc.on("iceconnectionstatechange")
        async def on_ice_connection_state_change():
            logger.info("SFU %s ICE connection state: %s", label, pc.iceConnectionState)

        @pc.on("connectionstatechange")
        async def on_connection_state_change():
            logger.info("SFU %s peer connection state: %s", label, pc.connectionState)

    @staticmethod
    def _log_dtls_transport(dtls_transport, label: str, get_session_id) -> None:
        def log_state() -> None:
            logger.info(
                "SFU %s DTLS state: %s (session_id=%s)",
                label,
                dtls_transport.state,
                get_session_id() or "pending",
            )

        @dtls_transport.on("statechange")
        def on_dtls_state_change():
            log_state()

        log_state()

    @staticmethod
    def _log_sdp_setup_roles(label: str, local_sdp: str, remote_sdp: str) -> None:
        for side, sdp in (("local", local_sdp), ("remote", remote_sdp)):
            setup_roles = sorted({
                line.partition(":")[2]
                for line in sdp.splitlines()
                if line.startswith("a=setup:")
            })
            logger.info(
                "SFU %s %s SDP DTLS setup role(s): %s",
                label,
                side,
                ",".join(setup_roles) if setup_roles else "not present",
            )

    @staticmethod
    def _normalize_bundled_answer_candidates(sdp_text: str) -> str:
        lines = sdp_text.splitlines()
        session_transport_attributes = []
        for line in lines:
            if line.startswith("m="):
                break
            if line.startswith(("a=fingerprint:", "a=setup:")):
                session_transport_attributes.append(line)
        bundle_mids = set()
        primary_mid = None
        in_session = True
        for line in lines:
            if line.startswith("m="):
                in_session = False
            elif in_session and line.startswith("a=group:BUNDLE "):
                mids = line.split()[1:]
                if mids:
                    primary_mid = mids[0]
                    bundle_mids.update(mids)

        if primary_mid is None or len(bundle_mids) < 2:
            return sdp_text

        sections = []
        section = []
        for line in lines:
            if line.startswith("m="):
                if section:
                    sections.append(section)
                section = [line]
            elif section:
                section.append(line)
        if section:
            sections.append(section)

        primary_candidates = [line for line in sections
                               if any(item == f"a=mid:{primary_mid}" for item in line)]
        if not primary_candidates:
            return sdp_text
        candidates = [line for line in primary_candidates[0]
                      if line.startswith("a=candidate:")]
        transport_attributes = [line for line in primary_candidates[0]
                                if line.startswith(("a=fingerprint:", "a=setup:"))]
        present_attribute_types = {
            line.split(":", 1)[0] for line in transport_attributes
        }
        transport_attributes.extend(
            line for line in session_transport_attributes
            if line.split(":", 1)[0] not in present_attribute_types
        )
        if not candidates:
            return sdp_text
        primary_ufrag = next((line for line in primary_candidates[0]
                              if line.startswith("a=ice-ufrag:")), None)
        primary_pwd = next((line for line in primary_candidates[0]
                            if line.startswith("a=ice-pwd:")), None)

        changed = False
        normalized = []
        for section in sections:
            mid = next((item[6:] for item in section if item.startswith("a=mid:")), None)
            if mid not in bundle_mids:
                normalized.extend(section)
                continue
            section_ufrag = next((line for line in section
                                  if line.startswith("a=ice-ufrag:")), None)
            section_pwd = next((line for line in section
                                if line.startswith("a=ice-pwd:")), None)
            if section_ufrag != primary_ufrag or section_pwd != primary_pwd:
                continue
            existing_candidates = {line for line in section if line.startswith("a=candidate:")}
            existing_transport_attributes = {
                line for line in section
                if line.startswith(("a=fingerprint:", "a=setup:"))
            }
            missing = [line for line in candidates if line not in existing_candidates]
            missing.extend(
                line for line in transport_attributes
                if line not in existing_transport_attributes
            )
            if missing:
                insert_at = next((i for i, line in enumerate(section)
                                  if line == "a=end-of-candidates"), len(section))
                section[insert_at:insert_at] = missing
                changed = True
            if "a=end-of-candidates" in section and "a=end-of-candidates" in primary_candidates[0]:
                section.remove("a=end-of-candidates")
                section.append("a=end-of-candidates")
                changed = True
            normalized.extend(section)
        return "\r\n".join(normalized) + "\r\n" if changed else sdp_text

    @staticmethod
    def _validate_remote_dtls_fingerprints(sdp_text: str) -> None:
        sections = []
        session_lines = []
        current = session_lines
        for line in sdp_text.splitlines():
            if line.startswith("m="):
                current = [line]
                sections.append(current)
            else:
                current.append(line)
        session_fingerprints = [line for line in session_lines
                                if line.startswith("a=fingerprint:")]
        for section in sections:
            mid = next((line[6:] for line in section
                        if line.startswith("a=mid:")), "unknown")
            fingerprints = [line for line in section
                            if line.startswith("a=fingerprint:")]
            if not fingerprints:
                fingerprints = session_fingerprints
            if not fingerprints:
                raise RuntimeError(
                    f"Cloudflare SFU answer is missing DTLS fingerprint for MID {mid}; "
                    "cannot establish WebRTC connection"
                )

    @staticmethod
    async def _wait_for_connection(pc: RTCPeerConnection, timeout: float) -> None:
        if pc.connectionState in ("connected", "failed", "closed"):
            return
        event = asyncio.Event()

        @pc.on("connectionstatechange")
        async def on_connection_state_change():
            if pc.connectionState in ("connected", "failed", "closed"):
                event.set()

        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            logger.error(
                "SFU publisher ICE timed out (ICE=%s, peer=%s)",
                pc.iceConnectionState,
                pc.connectionState,
            )
            raise

    async def _monitor_connection(self, pc: RTCPeerConnection, session_id: str) -> None:
        logger.info("SFU publisher monitoring connection (ICE=%s, peer=%s, DTLS=%s)", pc.iceConnectionState, pc.connectionState, self._dtls_states(pc))
        if pc.connectionState == "connected":
            return
        event = asyncio.Event()

        @pc.on("connectionstatechange")
        async def on_connection_state_change():
            if pc.connectionState in ("connected", "failed", "closed"):
                event.set()

        try:
            await asyncio.wait_for(event.wait(), timeout=60)
        except asyncio.TimeoutError:
            logger.error("SFU publisher connection timed out (ICE=%s, peer=%s)", pc.iceConnectionState, pc.connectionState)
            await self._handle_connection_failure(pc, session_id)
            return
        if pc.connectionState == "connected":
            logger.info("SFU publisher connected")
        else:
            logger.error("SFU publisher connection ended (ICE=%s, peer=%s, DTLS=%s)", pc.iceConnectionState, pc.connectionState, self._dtls_states(pc))
            await self._handle_connection_failure(pc, session_id)

    @staticmethod
    def _dtls_states(pc: RTCPeerConnection) -> list[str]:
        return [
            f"mid={transceiver.mid}:state={transceiver.sender.transport.state}"
            for transceiver in pc.getTransceivers()
            if transceiver.sender.transport is not None
        ]

    async def _handle_connection_failure(self, pc: RTCPeerConnection, session_id: str) -> None:
        async with self._lock:
            if self.pc is not pc:
                return
            self.pc = None
            self.session_id = None
            self._connection_task = None
            await pc.close()
            if self.configured:
                try:
                    await self._close_session(session_id)
                except Exception:
                    logger.warning("Could not clean up failed SFU session %s", session_id, exc_info=True)
    @staticmethod
    async def _wait_for_ice(pc: RTCPeerConnection, timeout: float = 20) -> None:
        if pc.iceGatheringState == "complete":
            return
        event = asyncio.Event()
        @pc.on("icegatheringstatechange")
        async def on_ice_gathering_state_change():
            if pc.iceGatheringState == "complete":
                event.set()
        await asyncio.wait_for(event.wait(), timeout)

    async def _close_session(self, session_id: str) -> None:
        try:
            state = await self._request("GET", f"/sessions/{session_id}")
        except HTTPStatusError as error:
            if error.response.status_code == 410:
                logger.info("Cloudflare SFU session %s has already ended; discarding stale session ID", session_id)
                return
            raise
        track_snapshot = [
            {
                key: track[key]
                for key in ("mid", "trackName", "kind", "status", "packetsReceived", "bytesReceived", "packetsSent", "bytesSent")
                if key in track
            }
            for track in state.get("tracks", [])
        ]
        logger.info("Cloudflare SFU session snapshot before close: session=%s tracks=%s", session_id, track_snapshot)
        mids = [track["mid"] for track in state.get("tracks", []) if track.get("mid") is not None and track.get("status") != "inactive"]
        if mids:
            await self._request(
                "PUT", f"/sessions/{session_id}/tracks/close",
                json={"tracks": [{"mid": mid} for mid in mids], "force": True},
            )

    async def stop(self) -> None:
        async with self._lock:
            pc, session_id = self.pc, self.session_id
            self.pc = None
            self.session_id = None
            connection_task = self._connection_task
            self._connection_task = None
            if connection_task and connection_task is not asyncio.current_task():
                connection_task.cancel()
                await asyncio.gather(connection_task, return_exceptions=True)
            if pc:
                await pc.close()
            if session_id and self.configured:
                try:
                    await self._close_session(session_id)
                except Exception:
                    logger.exception("Failed to close Cloudflare SFU session")
            if self._http:
                await self._http.aclose()
                self._http = None


sfu_publisher = CloudflareSFUPublisher()
