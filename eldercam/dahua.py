"""Authenticated local controls for Dahua Hero cameras over their NetSDK port."""
from __future__ import annotations

import asyncio
import logging
import math
import threading
from concurrent.futures import TimeoutError
from dataclasses import asdict

log = logging.getLogger("eldercam.dahua")

MOVE_SECONDS = 0.8
NATIVE_PORT = 37777
VIDEO_SIZES = {"720p": (1280, 720, "720P"), "1080p": (1920, 1080, "1080P"),
               "3K": (2880, 1620, "5M")}


def is_dahua_hero(cam: dict) -> bool:
    return cam.get("model", "").upper().startswith(("DH-H", "IPC-H"))


class DahuaPtz:
    """Provide the movement interface used by the dashboard and auto-follow."""

    def __init__(self, cam: dict):
        from open_dahua import DahuaH5AClient

        self._client = DahuaH5AClient(cam["host"], cam["username"], cam["password"],
                                      port=NATIVE_PORT, rtsp_port=int(cam["rtsp_port"]), timeout=4)
        self._model = cam["model"]
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name="dahua-control", daemon=True)
        self._thread.start()
        self._lock = asyncio.Lock()
        self._direction = None
        self._deadline = None
        self._closed = False
        self.presets: list[dict] = []

    def _run(self) -> None:
        self._loop.run_forever()
        self._loop.close()

    def _wait(self, call, *args, **kwargs):
        if self._closed:
            raise RuntimeError("Camera control session has closed.")

        async def invoke():
            async with self._lock:
                if not self._client.protocol.connected:
                    await self._client.connect()
                return await call(*args, **kwargs)

        task = asyncio.run_coroutine_threadsafe(invoke(), self._loop)
        try:
            return task.result(timeout=13)
        except TimeoutError as exc:
            task.cancel()
            raise RuntimeError("Dahua camera control timed out.") from exc

    def connect(self) -> dict:
        self._wait(self._client.ptz_status)
        try:
            self.refresh_presets()
        except Exception as exc:
            log.info("Dahua presets unavailable: %s", exc)
        return {"ptz": True, "model": self._model, "transport": "Dahua local control"}

    async def _stop_motor(self) -> None:
        if self._direction is not None:
            await self._client.ptz_stop(self._direction)
            self._direction = None

    async def _stop_on_deadline(self) -> None:
        await asyncio.sleep(MOVE_SECONDS)
        async with self._lock:
            try:
                await self._stop_motor()
            except Exception as exc:
                log.warning("Dahua timed stop failed: %s", exc)

    async def _move(self, direction: str, horizontal: int, vertical: int) -> None:
        if self._deadline:
            self._deadline.cancel()
            self._deadline = None
        if self._direction and self._direction != direction:
            await self._stop_motor()
        self._direction = direction
        # Arm the stop before sending Start. A lost reply can still mean the motor started.
        self._deadline = asyncio.create_task(self._stop_on_deadline())
        if not await self._client.ptz_start(direction, arg1=horizontal, arg2=vertical):
            raise RuntimeError("Camera did not accept the move command.")

    def move(self, pan: float, tilt: float, zoom: float = 0.0) -> None:
        if not all(math.isfinite(value) for value in (pan, tilt, zoom)):
            raise ValueError("Invalid movement speed.")
        if not (pan or tilt or zoom):
            return self.stop()
        horizontal = max(1, min(8, round(8 * abs(pan)))) if pan else 0
        vertical = max(1, min(8, round(8 * abs(tilt)))) if tilt else 0
        direction = ("Right" if pan > 0 else "Left" if pan < 0 else "") + ("Up" if tilt > 0 else "Down" if tilt < 0 else "")
        if not direction:
            direction, horizontal, vertical = ("ZoomTele" if zoom > 0 else "ZoomWide"), 3, 3
        elif not horizontal or not vertical:
            horizontal = vertical = horizontal or vertical
        self._wait(self._move, direction, horizontal, vertical)

    def stop(self) -> None:
        self._wait(self._stop_motor)

    def refresh_presets(self) -> list[dict]:
        self.presets = [{"token": str(item.index), "name": item.name or f"Preset {item.index}"}
                        for item in self._wait(self._client.ptz_get_presets)]
        return self.presets

    def goto_preset(self, token: str) -> None:
        if not self._wait(self._client.ptz_goto_preset, int(token)):
            raise RuntimeError("Camera did not move to the preset.")

    def set_preset(self, name: str) -> None:
        used = {int(p["token"]) for p in self.refresh_presets()}
        slot = next((index for index in range(1, 26) if index not in used), None)
        if slot is None or not self._wait(self._client.ptz_set_preset, slot, name):
            raise RuntimeError("Camera could not save another preset.")
        self.refresh_presets()

    def home(self) -> None:
        preset = next((item for item in self.refresh_presets() if item["name"].casefold() == "home"), None)
        if not preset:
            raise RuntimeError('Save a camera position named "Home" first.')
        self.goto_preset(preset["token"])

    def position(self) -> dict:
        return asdict(self._wait(self._client.ptz_status))

    async def _device_options(self) -> dict:
        camera = self._client
        result = {"position": asdict(await camera.ptz_status())}
        readers = {
            "privacy_shutter": camera.get_privacy_mode,
            "motion_detection": camera.get_motion_detection,
            "night_vision": camera.get_night_vision,
            "orientation": camera.get_image_orientation,
            "mic_volume": camera.get_mic_volume,
            "speaker_volume": camera.get_speaker_volume,
            "audio_denoise": camera.get_audio_denoise,
            "stream_audio": camera.get_stream_audio,
            "sound_detection": camera.get_audio_detection,
            "camera_detection": camera.get_smart_motion_config,
            "siren": camera.get_siren_status,
            "storage": camera.get_storage_info,
        }
        for name, read in readers.items():
            try:
                result[name] = await read()
            except Exception as exc:
                log.debug("Dahua option %s unavailable: %s", name, exc)
        try:
            main = (await camera.get_config("Encode"))[0]["MainFormat"][0]["Video"]
            result["encoder"] = {key: main[key] for key in ("Width", "Height", "FPS")}
            result["frame_rate"] = main["FPS"]
        except Exception as exc:
            log.debug("Dahua encoder information unavailable: %s", exc)
        if "night_vision" in result:
            modes = {"BlackWhite": "night", "Color": "day"}
            result["night_vision"] = modes.get(result["night_vision"]["day_night_mode"], "auto")
        if "orientation" in result:
            orientation = result.pop("orientation")
            result.update(mirror=orientation["mirror"], flip=orientation["flip"])
        if "sound_detection" in result:
            result["sound_detection"] = bool(result["sound_detection"].get("Enable"))
        if "camera_detection" in result:
            config = result.pop("camera_detection")
            objects = config.get("ObjectTypes") or {}
            result.update(human_detection=bool(config.get("Enable") and objects.get("Human")),
                          pet_detection=bool(config.get("Enable") and objects.get("Animal")))
            if "SmartTrack" in config:
                result["camera_tracking"] = bool(config["SmartTrack"])
        if "storage" in result:
            storage = result["storage"]
            result["storage"] = {"present": storage.present, "state": storage.state,
                                 "used_percent": round(storage.used_percent, 1)}
        if "siren" in result:
            result["siren"] = bool(result["siren"].get("siren_active"))
        return result

    def device_options(self) -> dict:
        return self._wait(self._device_options)

    async def _light_state(self) -> bool | None:
        response = await self._client.rpc("CoaxialControlIO.getStatus", {"channel": 0})
        value = ((response.get("params") or {}).get("status") or {}).get("WhiteLight")
        state = str(value).lower()
        return {"on": True, "off": False}.get(state)

    def light_state(self) -> bool | None:
        return self._wait(self._light_state)

    async def _set_light(self, enabled: bool) -> bool:
        if await self._light_state() is None:
            raise ValueError("The camera does not report a controllable white light.")
        await self._client.rpc("CoaxialControlIO.control", {
            "channel": 0,
            "info": [{"Type": "WhiteLight", "IO": "On" if enabled else "Off", "TriggerMode": "Manual"}],
        }, raise_on_error=True)
        for _ in range(3):
            if await self._light_state() is enabled:
                return enabled
            await asyncio.sleep(0.2)
        raise RuntimeError("The camera did not confirm the light change.")

    def set_light(self, enabled: bool) -> bool:
        return self._wait(self._set_light, enabled)

    def disable_native_tracking(self) -> None:
        cfg = self._wait(self._client.get_smart_motion_config)
        if cfg.get("SmartTrack") and not self._wait(self._client.set_smart_track, False):
            raise RuntimeError("Camera did not turn off its own tracking.")

    async def _video_profile(self, profile: str) -> bool:
        width, height, name = VIDEO_SIZES[profile]
        table = await self._client.get_config("Encode")
        for entry in table[0]["MainFormat"]:
            entry["Video"].update(Width=width, Height=height, CustomResolutionName=name)
        if not await self._client.set_config("Encode", table):
            return False
        video = (await self._client.get_config("Encode"))[0]["MainFormat"][0]["Video"]
        return (video.get("Width"), video.get("Height")) == (width, height)

    async def _frame_rate(self, fps: int) -> bool:
        table = await self._client.get_config("Encode")
        for entry in table[0]["MainFormat"]:
            video = entry["Video"]
            old_rate = max(float(video.get("FPS", fps)), 1)
            video["GOP"] = max(1, round(video.get("GOP", fps * 2) * fps / old_rate))
            video["FPS"] = fps
        if not await self._client.set_config("Encode", table):
            return False
        actual = (await self._client.get_config("Encode"))[0]["MainFormat"][0]["Video"]["FPS"]
        return actual == fps

    def set_option(self, name: str, value) -> None:
        camera = self._client
        switches = {
            "privacy_shutter": camera.set_privacy_mode,
            "motion_detection": camera.set_motion_detection,
            "human_detection": camera.set_human_detection,
            "pet_detection": camera.set_pet_detection,
            "camera_tracking": camera.set_smart_track,
            "audio_denoise": camera.set_audio_denoise,
            "stream_audio": camera.set_stream_audio,
        }
        if name in switches and type(value) is bool:
            ok = self._wait(switches[name], value)
        elif name in {"mirror", "flip"} and type(value) is bool:
            ok = self._wait(camera.set_mirror_flip, **{name: value})
        elif name == "sound_detection" and type(value) is bool:
            ok = self._wait(camera.set_audio_detection, enabled=value)
        elif name == "night_vision" and value in ("auto", "night", "day"):
            ok = self._wait(camera.set_night_vision, value)
        elif name in {"mic_volume", "speaker_volume"} and type(value) is int and 0 <= value <= 100:
            setter = camera.set_mic_volume if name == "mic_volume" else camera.set_speaker_volume
            ok = self._wait(setter, value)
        elif name == "video_profile" and isinstance(value, str) and value in VIDEO_SIZES:
            ok = self._wait(self._video_profile, value)
        elif name == "frame_rate" and type(value) is int and 1 <= value <= 30:
            ok = self._wait(self._frame_rate, value)
        elif name == "siren" and type(value) is bool:
            ok = self._wait(camera.trigger_siren, value)
        else:
            raise ValueError("Invalid or unsupported camera option.")
        if not ok:
            raise RuntimeError("The camera did not apply this setting.")

    def wide_view(self) -> None:
        if self.position()["zoom"] > 1.02:
            self.move(0, 0, -1)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True

        async def shutdown():
            async with self._lock:
                if self._deadline:
                    self._deadline.cancel()
                try:
                    await self._stop_motor()
                finally:
                    await self._client.close()

        try:
            asyncio.run_coroutine_threadsafe(shutdown(), self._loop).result(timeout=10)
        except Exception as exc:
            log.debug("Dahua session close: %s", exc)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=1)
