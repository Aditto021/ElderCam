"""The engine: camera -> pose AI -> tracking -> analysis -> events, clips, alerts, live view."""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime

import cv2

from . import MEDIA_DIR, ROOT
from .alerts import Escalation, Notifier
from .analysis import SEVERITY, SceneAnalyzer
from .camera import VideoSource
from .dahua import DahuaPtz, is_dahua_hero
from .overlay import draw, encode_jpeg
from .ptz import MOVE_TIMEOUT, OnvifCamera, connect_camera_ptz
from .recorder import ClipRecorder
from .tracker import Tracker

log = logging.getLogger("eldercam.engine")
CLIP_MAX_WIDTH = 960
LIVE_FPS_LIMIT = 30
FALL_TYPES = {"fall", "on_floor"}
PTZ_FIELDS = ("source", "host", "model", "onvif_port", "username", "password", "onvif_username", "onvif_password")


class Engine:
    def __init__(self, settings, store):
        self.settings, self.store = settings, store
        self._started_at = time.time()
        cfg = settings.get()
        self.notifier = Notifier(settings, on_ack=self._telegram_ack, on_command=self._telegram_command)
        self.escalation = Escalation(settings, self.notifier, store)
        self.recorder = ClipRecorder(cfg["recording"]["pre_s"], cfg["recording"]["post_s"])
        self.analyzer = SceneAnalyzer(cfg)
        self.tracker = Tracker()
        self.detector = None
        self.detector_error = ""
        self._last_detection = 0.0
        self.source: VideoSource | None = None
        self.ptz: OnvifCamera | DahuaPtz | None = None
        self.ptz_info: dict = {}
        self.ptz_error = ""
        self.ptz_moving_until = 0.0
        self._manual_until = 0.0
        self._ptz_lock = threading.Lock()
        self._follow_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="auto-follow")
        self._follow_command = None
        self._follow_track: int | None = None
        self._selected_track: int | None = None
        self._last_follow_cmd = 0.0
        self._last_ptz_attempt = 0.0
        self._ptz_connecting = threading.Event()
        self._rtsp_was_online = False

        self.live_jpeg = b""
        self.live_seq = 0
        self.live_fps = 0.0
        self.live_resolution: tuple[int, int] | None = None
        self._overlay = None
        self.raw_frame = None
        self.people: list[dict] = []
        self.ai_fps = 0.0
        self.event_feed: deque = deque(maxlen=100)    # (seq, event dict) for websockets
        self.event_seq = 0
        self._cooldowns: dict[str, float] = {}
        self._stop = threading.Event()
        self._reload = threading.Event()
        self._camera_cfg = None
        self._detect_cfg = None
        self._offline_reported = False
        self._ever_connected = False
        self._minute = int(time.time() // 60)
        self._last_report_day = None
        self._last_cleanup_day = None
        self.camera_search: dict = {}
        self.started = time.time()

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._apply_camera(force=True)
        threading.Thread(target=self._run, name="engine", daemon=True).start()
        threading.Thread(target=self._stream_live, name="live-video", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self.notifier.stop()
        self._follow_worker.shutdown(wait=False, cancel_futures=True)
        if self.source:
            self.source.stop()
        if isinstance(self.ptz, DahuaPtz):
            self.ptz.close()

    def settings_changed(self) -> None:
        """Called after the Settings page saves."""
        cfg = self.settings.get()
        self.analyzer.configure(cfg)
        self.recorder.configure(cfg["recording"]["pre_s"], cfg["recording"]["post_s"])
        self._apply_camera()
        if cfg["detection"] != self._detect_cfg:
            self._reload.set()

    def _apply_camera(self, force: bool = False) -> None:
        cam = self.settings.get("camera")
        previous = self._camera_cfg
        if not force and cam == previous:
            return
        self._camera_cfg = cam
        if self.source:
            self.source.stop()
        self.source = VideoSource(cam)
        self.source.start()
        if previous and all(previous.get(key) == cam.get(key) for key in PTZ_FIELDS):
            return
        with self._ptz_lock:
            if isinstance(self.ptz, DahuaPtz):
                self.ptz.close()
            self.ptz, self.ptz_info, self.ptz_error = None, {}, ""
        if cam["source"] in {"rtsp", "auto"} and (cam.get("onvif_password") or cam.get("password")):
            self._start_ptz_connection(cam)

    def _start_ptz_connection(self, cam: dict) -> None:
        if self._ptz_connecting.is_set():
            return
        self._ptz_connecting.set()
        self._last_ptz_attempt = time.monotonic()
        threading.Thread(target=self._connect_ptz, args=(cam,), daemon=True).start()

    def _connect_ptz(self, cam: dict) -> None:
        def still_selected():
            current = self._camera_cfg or {}
            return all(current.get(key) == cam.get(key) for key in PTZ_FIELDS)

        try:
            controller, info = connect_camera_ptz(cam)
            if still_selected() and not self._stop.is_set():
                self.ptz_info = info
                if info.get("ptz"):
                    self.ptz = controller
                    self.ptz_error = ""
                    log.info("Pan and tilt connected using %s", info.get("transport", "ONVIF"))
                else:
                    self.ptz_error = "Camera connected, but its ONVIF service did not offer pan/tilt."
            elif isinstance(controller, DahuaPtz):
                controller.close()
        except Exception as exc:
            if still_selected():
                self.ptz_error = str(exc)
                log.warning("Camera movement unavailable: %s", exc)
        finally:
            self._ptz_connecting.clear()

    def _load_detector(self) -> None:
        from .detector import PoseDetector
        self._detect_cfg = self.settings.get("detection")
        d = self._detect_cfg
        self._last_detection = 0.0
        try:
            self.detector_error = ""
            self.detector = None
            self.detector = PoseDetector(d["model"], int(d["imgsz"]), d["device"], float(d["conf"]))
        except Exception as exc:
            self.detector_error = f"AI model failed to load: {exc}"
            log.exception("Detector load failed")

    # ------------------------------------------------------------------ main loop
    def _run(self) -> None:
        self._load_detector()
        last_load = time.time()
        last_seq, last_proc, frames, window = -1, 0.0, 0, time.time()
        previous_source, previous_mode = None, None
        while not self._stop.is_set():
            # Retry a failed model load every minute (e.g. graphics driver not ready right after boot).
            if self._reload.is_set() or (self.detector is None and time.time() - last_load > 60):
                self._reload.clear()
                self._load_detector()
                last_load = time.time()
            self._housekeeping()
            source = self.source
            frame, _, seq, mode = source.latest() if source else (None, 0, 0, None)
            max_fps = max(1, float(self.settings.get("detection.max_fps")))
            if frame is None or (source is previous_source and seq == last_seq) \
                    or time.time() - last_proc < 1.0 / max_fps or not source.connected:
                time.sleep(0.01)
                continue
            now = time.time()
            if previous_source is not None and (source is not previous_source or mode != previous_mode):
                self.tracker.reset()
                self._follow_track = None
                self.analyzer.suspend(now + 2.0)
                last_proc = 0.0
            previous_source, previous_mode = source, mode
            last_seq = seq
            dt = min(now - last_proc, 1.0) if last_proc else 0.0
            last_proc = now
            try:
                self._process(frame, now, dt, source, mode)
                if self.detector is not None:
                    self._last_detection = time.monotonic()
            except Exception:
                self._last_detection = 0.0
                log.exception("Frame processing failed")
                time.sleep(0.5)
            frames += 1
            if now - window >= 2:
                self.ai_fps, frames, window = frames / (now - window), 0, now

    def _stream_live(self) -> None:
        previous, last_seq, next_frame = None, -1, 0.0
        count, window = 0, time.monotonic()
        while not self._stop.is_set():
            source = self.source
            if source is None or not source.connected:
                self.live_jpeg, self.live_fps = b"", 0.0
                self.live_resolution = None
                count, window = 0, time.monotonic()
                self._stop.wait(0.04)
                continue
            frame, _, seq, mode = source.latest()
            now = time.monotonic()
            if frame is None or (previous is source and seq == last_seq) or now < next_frame:
                self._stop.wait(0.004)
                continue
            previous, last_seq = source, seq
            next_frame = max(now, next_frame + 1 / LIVE_FPS_LIMIT) if next_frame else now + 1 / LIVE_FPS_LIMIT
            overlay = self._overlay
            tracks, people = (overlay[4], overlay[5]) if (
                overlay and overlay[0] is source and overlay[1] == mode and overlay[2] == frame.shape[:2]
                and time.time() - overlay[3] < 0.35
            ) else ([], [])
            cfg = self.settings.get()
            privacy = cfg["privacy"]["live_mode"]
            if privacy == "blur" and not (overlay and time.time() - overlay[3] < 0.35 and overlay[0] is source):
                privacy = "skeleton"
            height, width = frame.shape[:2]
            preview_height = cfg["camera"]["preview_height"]
            preview_height = int(preview_height) if preview_height in (720, 1080) else height
            output = (round(width * preview_height / height), preview_height) if preview_height < height else (width, height)
            # Keep preview resizing lightweight while capture and pose inference are running.
            preview = draw(frame, tracks, people, cfg["zones"], privacy, cfg["camera"]["name"],
                           output_size=output, interpolation=cv2.INTER_NEAREST)
            jpeg = encode_jpeg(preview, quality=70)
            if jpeg:
                self.live_jpeg = jpeg
                self.live_resolution = output
                self.live_seq += 1
                count += 1
            if now - window >= 2:
                self.live_fps, count, window = count / (now - window), 0, now

    def _process(self, frame, ts: float, dt: float, source: VideoSource, camera_mode: str) -> None:
        cfg = self.settings.get()
        h, w = frame.shape[:2]
        self.raw_frame = frame
        persons = self.detector.detect(frame) if self.detector else []
        tracks = self.tracker.update(persons, ts)
        if ts < self.ptz_moving_until:
            self.analyzer.suspend(self.ptz_moving_until)
        result = self.analyzer.update(tracks, ts, w, h, datetime.fromtimestamp(ts), dt)
        self.people = result.people
        self._overlay = (source, camera_mode, (h, w), ts, [replace(track) for track in tracks], result.people)

        clip_size = (CLIP_MAX_WIDTH, max(1, int(h * CLIP_MAX_WIDTH / w))) if w > CLIP_MAX_WIDTH else (w, h)
        clip_frame = draw(frame, tracks, result.people, cfg["zones"], "normal", cfg["camera"]["name"],
                          output_size=clip_size)
        jpeg = encode_jpeg(clip_frame)
        self.recorder.add(ts, jpeg)
        for ev in result.events:
            self.raise_event(ev.type, ev.title, ev.message, ev.severity, ev.track_id, ev.zone, jpeg)
        if cfg["ptz"]["follow"] and self._active_ptz():
            self._follow(tracks, w, h, cfg["ptz"]["speed"], ts)
        else:
            self._follow_track = None

    # ------------------------------------------------------------------ events
    def raise_event(self, type_, title, message, severity=None, track_id=None, zone=None, jpeg=None) -> dict | None:
        severity = severity or SEVERITY.get(type_, "info")
        cfg = self.settings.get()
        key = f"{type_}:{zone or ''}"
        if type_ not in FALL_TYPES and type_ != "recovered":
            cooldown = cfg["alerts"]["cooldown_s"] if severity != "critical" else 20
            if time.time() - self._cooldowns.get(key, 0) < cooldown:
                return None
            self._cooldowns[key] = time.time()

        ts = time.time()
        event_id = self.store.add_event(ts, type_, severity, title, message, track_id, zone)
        day_dir = MEDIA_DIR / date.today().isoformat()
        snapshot = None
        jpeg = jpeg or self.live_jpeg
        if jpeg:
            path = day_dir / f"event_{event_id}.jpg"
            try:
                day_dir.mkdir(parents=True, exist_ok=True)
                path.write_bytes(jpeg)
            except OSError:
                log.warning("Could not save the snapshot for event %s", event_id, exc_info=True)
            else:
                snapshot = path
                self.store.update_event(event_id, snapshot=path.relative_to(MEDIA_DIR).as_posix())
        if severity == "info" and type_ not in ("recovered",):
            self.store.update_event(event_id, status="resolved")

        event = self.store.get_event(event_id)
        log.info("EVENT %s [%s] %s", event_id, severity, title)
        self._publish(event)
        if type_ == "recovered":
            for e in self.store.open_critical():
                if e["type"] in FALL_TYPES and e["track_id"] == track_id and e["ts"] >= self._started_at:
                    self.store.update_event(e["id"], status="resolved", handled_by="Person got up",
                                            handled_ts=time.time())
                    self.escalation.stop(e["id"])
                    self._publish(self.store.get_event(e["id"]))
        if severity == "critical":
            self.notifier.notify(event, snapshot)
            self.escalation.start(event)
        elif severity == "warning" or type_ == "recovered":
            self.notifier.notify(event, snapshot)
        if cfg["recording"]["clips"] and severity in ("critical", "warning") and self.source and self.source.connected:
            clip = day_dir / f"event_{event_id}.mp4"
            self.recorder.record(clip, on_done=lambda p, eid=event_id: self._clip_done(eid, p))
        return event

    def _clip_done(self, event_id: int, path) -> None:
        self.store.update_event(event_id, clip=str(path.relative_to(MEDIA_DIR)).replace("\\", "/"))
        self._publish(self.store.get_event(event_id))

    def _publish(self, event: dict) -> None:
        self.event_seq += 1
        self.event_feed.append((self.event_seq, event))

    def acknowledge(self, event_id: int, who: str, false_alarm: bool = False) -> str:
        event = self.store.get_event(event_id)
        if not event:
            return "Event not found"
        if event["status"] not in ("open",):
            return f"Already handled by {event['handled_by'] or 'someone'}"
        status = "false_alarm" if false_alarm else "acknowledged"
        self.store.update_event(event_id, status=status, handled_by=who, handled_ts=time.time())
        self.escalation.stop(event_id)
        if false_alarm and event["type"] in FALL_TYPES and event["ts"] >= self._started_at:
            self.analyzer.dismiss_fall(event["track_id"])
        self._publish(self.store.get_event(event_id))
        if event["severity"] == "critical":
            verb = "marked it as a false alarm" if false_alarm else "is handling it"
            self.notifier.send_text(f"✅ {who} {verb}: {event['title']} (event #{event_id}).")
        return "Thanks, marked as false alarm" if false_alarm else "Thanks, others have been told you're on it"

    def _telegram_ack(self, event_id: int, who: str, false_alarm: bool) -> str:
        return self.acknowledge(event_id, f"{who} (Telegram)", false_alarm)

    def _telegram_command(self, command: str, chat_id: str):
        if command in ("/snapshot", "/live", "/photo"):
            return ("Live view " + time.strftime("%H:%M:%S"), self.live_jpeg or None)
        if command == "/status":
            return (self.status_text(), None)
        if command == "/ack":
            open_events = self.store.open_critical()
            for e in open_events:
                self.acknowledge(e["id"], "Telegram /ack")
            return (f"Acknowledged {len(open_events)} alert(s)." if open_events else "No open alerts.", None)
        if command == "/report":
            return (self.report_text(date.today().isoformat()), None)
        return ("ElderCam commands:\n/status - who is in the room now\n/snapshot - live picture\n"
                "/ack - I'm handling the open alerts\n/report - today's activity summary", None)

    def status_text(self) -> str:
        cam = self.source.status() if self.source else {}
        if not cam.get("connected"):
            return f"Camera offline: {cam.get('error') or 'connecting'}"
        if not self.people:
            return "Camera online. Nobody is in view right now."
        parts = [f"Person {p['id']}: {p['posture']} for {int(p['since'])}s" for p in self.people]
        down = "\nPERSON DOWN ALERT ACTIVE" if self.analyzer.person_down else ""
        return "Camera online.\n" + "\n".join(parts) + down

    def report_text(self, day: str) -> str:
        r = self.store.daily_report(day)
        m = r["minutes"]
        return (f"ElderCam daily summary {day}\n"
                f"Monitored: {m['seconds'] / 60:.1f} h, person in view {m['present'] / 60:.1f} h\n"
                f"Standing {m['standing']:.0f} min, sitting {m['sitting']:.0f} min, "
                f"lying {m['lying']:.0f} min (in bed {m['in_bed']:.0f} min)\n"
                f"Falls / on floor: {r['falls']}, alerts: {r['alerts']}\n"
                f"First / last active: {r['first_active'] or '-'} / {r['last_active'] or '-'}")

    # ------------------------------------------------------------------ PTZ
    def _active_ptz(self) -> OnvifCamera | DahuaPtz | None:
        if self.ptz and self.source and self.source.status()["active_source"] == "rtsp":
            return self.ptz
        return None

    def ptz_move(self, pan: float, tilt: float, zoom: float = 0.0) -> None:
        with self._ptz_lock:
            camera = self._active_ptz()
            if camera is None:
                raise RuntimeError(self.ptz_error or "Pan/tilt not connected yet")
            self._manual_until = self.ptz_moving_until = time.time() + MOVE_TIMEOUT + 0.8
            camera.move(pan, tilt, zoom)
            self.ptz_error = ""

    def ptz_stop(self) -> None:
        with self._ptz_lock:
            if not self.ptz:
                raise RuntimeError(self.ptz_error or "Pan/tilt not connected yet")
            self.ptz.stop()
            self._manual_until = self.ptz_moving_until = time.time() + 1.0

    def ptz_action(self, action: str, *args):
        with self._ptz_lock:
            camera = self._active_ptz()
            if not camera:
                raise RuntimeError(self.ptz_error or "Pan/tilt not connected yet")
            self._manual_until = self.ptz_moving_until = time.time() + 4.0
            return getattr(camera, action)(*args)

    def _follow(self, tracks, w, h, speed: float, now: float) -> None:
        if now < self._manual_until or now - self._last_follow_cmd < MOVE_TIMEOUT + 0.25:
            return
        if self._follow_command and not self._follow_command.done():
            return
        candidates = [track for track in tracks if track.hits >= 3]
        target_id = self._selected_track if self._selected_track is not None else self._follow_track
        target = next((track for track in candidates if track.id == target_id), None)
        if target is None and self._selected_track is None and len(candidates) == 1:
            target = candidates[0]
        self._follow_track = target.id if target else None
        if not target:
            return
        cx = (target.box[0] + target.box[2]) / (2 * w) - 0.5
        cy = (target.box[1] + target.box[3]) / (2 * h) - 0.5
        speed = min(0.6, max(0.0, speed))
        pan = speed * cx if abs(cx) > 0.13 else 0.0
        tilt = -speed * cy if abs(cy) > 0.18 else 0.0
        if pan or tilt:
            self._last_follow_cmd = now
            self._follow_command = self._follow_worker.submit(self._follow_move, target.id, pan, tilt)

    def select_follow_target(self, track_id: int | None) -> None:
        if track_id is not None and not any(person["id"] == track_id for person in self.people):
            raise ValueError("That person is no longer in view. Select a visible person.")
        with self._ptz_lock:
            if track_id is not None and isinstance(self.ptz, DahuaPtz):
                self.ptz.disable_native_tracking()
            self._selected_track = track_id
            self._follow_track = None
            if track_id is not None:
                self.settings.set("ptz.follow", True)

    def _follow_move(self, target_id: int, pan: float, tilt: float) -> None:
        with self._ptz_lock:
            camera = self._active_ptz()
            if not camera or self._stop.is_set() or time.time() < self._manual_until or not self.settings.get("ptz.follow"):
                return
            if self._selected_track is not None and self._selected_track != target_id:
                return
            self.ptz_moving_until = time.time() + MOVE_TIMEOUT + 0.6
            try:
                camera.move(pan, tilt)
                self.ptz_error = ""
            except Exception as exc:
                self.ptz_error = str(exc)
                self._last_follow_cmd = time.time() + 4.0

    # ------------------------------------------------------------------ periodic tasks
    def _housekeeping(self) -> None:
        now = time.time()
        self.escalation.tick()
        minute = int(now // 60)
        if minute != self._minute:
            stats = self.analyzer.take_stats()
            if stats.get("seconds"):
                self.store.add_activity(self._minute, stats)
            self._minute = minute

        cam = self.source.status() if self.source else {"connected": False}
        rtsp_online = cam.get("active_source") == "rtsp"
        if rtsp_online and self.ptz is None and (
                not self._rtsp_was_online or time.monotonic() - self._last_ptz_attempt >= 10):
            config = self._camera_cfg
            if config and (config.get("password") or config.get("onvif_password")):
                native = is_dahua_hero(config) and not (config.get("onvif_username") or config.get("onvif_password"))
                if native or not self.ptz_error:
                    self._start_ptz_connection(config)
        self._rtsp_was_online = rtsp_online
        self._maybe_rediscover(cam, now)
        if cam["connected"]:
            self._ever_connected = True
            if self._offline_reported:
                self._offline_reported = False
                self.raise_event("camera_online", "Camera back online", "The camera is sending video again.")
        elif self._ever_connected and not self._offline_reported and self.source \
                and now - (self.source.last_frame_time or now) > 60:
            self._offline_reported = True
            self.raise_event("camera_offline", "Camera offline",
                             f"No video for over a minute: {cam.get('error') or 'connection lost'}. "
                             "Monitoring is paused until it reconnects.")

        today = date.today().isoformat()
        rcfg = self.settings.get("report")
        if rcfg["daily_telegram"] and self._last_report_day != today \
                and datetime.now().strftime("%H:%M") >= rcfg["time"]:
            if self._last_report_day is not None:
                self.notifier.send_text(self.report_text(today))
            self._last_report_day = today
        if self._last_cleanup_day != today:
            self._last_cleanup_day = today
            self.store.cleanup(int(self.settings.get("recording.retention_days")))

    def _maybe_rediscover(self, cam: dict, now: float) -> None:
        """If the camera is unreachable (e.g. it got a new IP after a reset or router restart), look for the
        same camera model on the network every 2 minutes and switch to its new address."""
        cfg = self.settings.get("camera")
        if cam.get("connected") or cfg["source"] not in {"rtsp", "auto"} or cfg.get("rtsp_url") or not cfg.get("model"):
            self._lost_since = None
            return
        self._lost_since = getattr(self, "_lost_since", None) or now
        if now - self._lost_since < 45 or now - getattr(self, "_last_discovery", 0) < 120:
            return
        self._last_discovery = now

        def search():
            from .ptz import discover
            try:
                found = [c for c in discover() if cfg["model"].lower() in c.get("model", "").lower()]
            except Exception as exc:
                log.warning("Camera search failed: %s", exc)
                return
            self.camera_search = {"time": time.time(), "found": found}
            if found and self.settings.get("camera") == cfg and all(c["ip"] != cfg["host"] for c in found):
                new_ip = found[0]["ip"]
                log.info("Camera %s found at new address %s (was %s); switching.", cfg["model"], new_ip, cfg["host"])
                self.settings.update({"camera": {"host": new_ip}})
                self.settings_changed()
            elif not found:
                log.info("Camera %s not found on the network yet.", cfg["model"])

        threading.Thread(target=search, name="camera-search", daemon=True).start()

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        cfg = self.settings.get()
        camera = self.source.status() if self.source else {}
        return {
            "time": time.time(),
            "camera": {**camera, "name": cfg["camera"]["name"],
                       "host": cfg["camera"]["host"], "search": self.camera_search,
                       "subtype": cfg["camera"]["subtype"], "live_fps": round(self.live_fps, 1),
                       "live_resolution": self.live_resolution},
            "ai": {"loaded": self.detector is not None, "device": getattr(self.detector, "device", None),
                   "active": bool(camera.get("connected") and self._last_detection
                                  and time.monotonic() - self._last_detection < 5),
                   "fps": round(self.ai_fps, 1), "error": self.detector_error},
            "people": self.people,
            "person_down": self.analyzer.person_down,
            "open_alerts": self.store.open_critical(),
            "escalations": self.escalation.status(),
            "ptz": {"connected": self.ptz is not None and camera.get("active_source") == "rtsp",
                    "info": self.ptz_info, "error": self.ptz_error,
                    "presets": self.ptz.presets if self.ptz else [], "follow": cfg["ptz"]["follow"],
                    "selected_track": self._selected_track},
            "privacy_mode": cfg["privacy"]["live_mode"],
            "alert_errors": dict(self.notifier.last_errors),
            "channels": {k: cfg["alerts"][k]["enabled"] for k in ("telegram", "email", "call")},
        }
