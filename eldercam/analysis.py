"""Turns tracked poses into safety events: falls, person on floor, help gesture, inactivity, zones, night rules.

Everything here is pure Python driven by timestamps, so it can be unit-tested with synthetic poses.
"""
from __future__ import annotations

import math
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime, time as dtime

import numpy as np

from .detector import (L_ANKLE, L_EAR, L_EYE, L_HIP, L_KNEE, L_SHOULDER, L_WRIST, NOSE, R_ANKLE, R_EAR,
                       R_EYE, R_HIP, R_KNEE, R_SHOULDER, R_WRIST)
from .tracker import Track

KP_CONF = 0.35
REST_ZONES = {"bed", "sofa"}

SEVERITY = {
    "fall": "critical", "on_floor": "critical", "help_gesture": "critical",
    "inactivity": "warning", "absence": "warning", "bed_exit": "warning", "door_night": "warning",
    "danger_zone": "warning", "camera_offline": "warning",
    "recovered": "info", "visitor": "info", "camera_online": "info", "manual_test": "critical",
}


@dataclass
class Event:
    type: str
    title: str
    message: str
    track_id: int | None = None
    zone: str | None = None
    severity: str = ""

    def __post_init__(self):
        self.severity = self.severity or SEVERITY.get(self.type, "info")


@dataclass
class PoseInfo:
    posture: str            # standing | sitting | lying | unknown
    torso_angle: float | None
    aspect: float
    head_y: float
    height: float
    centre: tuple[float, float]
    ground: tuple[float, float]
    hands_up: bool


# ---------------------------------------------------------------------- geometry helpers
def point_in_polygon(x: float, y: float, pts: list) -> bool:
    inside, j = False, len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-9) + xi:
            inside = not inside
        j = i
    return inside


def _mid(k: np.ndarray, a: int, b: int):
    pts = [k[i, :2] for i in (a, b) if k[i, 2] >= KP_CONF]
    return np.mean(pts, axis=0) if pts else None


def _angle_from_vertical(top, bottom) -> float:
    dx, dy = top[0] - bottom[0], top[1] - bottom[1]
    return math.degrees(math.atan2(abs(dx), max(-dy, 1e-6))) if dy < 0 else 90 + math.degrees(math.atan2(dy, abs(dx) + 1e-6))


def pose_info(track: Track, cfg: dict) -> PoseInfo:
    k = track.kpts
    x1, y1, x2, y2 = track.box
    w, h = max(x2 - x1, 1.0), max(y2 - y1, 1.0)
    aspect = w / h
    shoulders, hips = _mid(k, L_SHOULDER, R_SHOULDER), _mid(k, L_HIP, R_HIP)
    knees = _mid(k, L_KNEE, R_KNEE)

    torso = None
    if shoulders is not None and hips is not None and np.linalg.norm(shoulders - hips) > 0.05 * max(w, h):
        torso = _angle_from_vertical(shoulders, hips)

    lying_angle, upright_angle = cfg["lying_angle"], cfg["upright_angle"]
    if torso is not None:
        if torso >= lying_angle or (torso >= 45 and aspect > 1.0) or aspect > 1.6:
            posture = "lying"
        elif torso <= upright_angle or aspect < 0.9:
            posture = "standing"
            if knees is not None and hips is not None:
                thigh = _angle_from_vertical(hips, knees) if knees[1] > hips[1] else 90.0
                if thigh > 50:
                    posture = "sitting"
        else:
            posture = "sitting" if aspect < 1.2 else "lying"
    else:
        posture = "lying" if aspect > 1.4 else "standing" if aspect < 0.6 else "unknown"

    head_pts = [k[i, :2] for i in (NOSE, L_EYE, R_EYE, L_EAR, R_EAR) if k[i, 2] >= KP_CONF]
    head_y = float(np.mean(head_pts, axis=0)[1]) if head_pts else (float(shoulders[1]) if shoulders is not None else y1)

    hands_up = False
    lw, rw = k[L_WRIST], k[R_WRIST]
    if lw[2] >= KP_CONF and rw[2] >= KP_CONF and shoulders is not None and posture != "lying":
        top = min(head_y, shoulders[1])
        hands_up = bool(lw[1] < top - 0.05 * h and rw[1] < top - 0.05 * h)

    feet = _mid(k, L_ANKLE, R_ANKLE)
    ground = (float((x1 + x2) / 2), float(feet[1] if feet is not None and posture != "lying" else y2))
    centre = (float((x1 + x2) / 2), float((y1 + y2) / 2))
    return PoseInfo(posture, torso, aspect, head_y, h, centre, ground, hands_up)


def in_time_window(now: datetime, start: str, end: str) -> bool:
    s, e = dtime.fromisoformat(start), dtime.fromisoformat(end)
    t = now.time()
    return s <= t < e if s <= e else (t >= s or t < e)


# ---------------------------------------------------------------------- per-person state
@dataclass
class PersonState:
    raw: deque = field(default_factory=lambda: deque(maxlen=10))      # (t, posture) for smoothing
    last_seen: float = 0.0
    last_drop_at: float | None = None
    last_drop_ratio: float = 0.0
    in_rest: bool = False
    history: deque = field(default_factory=lambda: deque(maxlen=120))   # (t, posture, head_y)
    samples: deque = field(default_factory=lambda: deque(maxlen=12))    # (t, normalised keypoints) for movement
    posture: str = "unknown"
    posture_since: float = 0.0
    ref_height: float = 0.0
    pending_fall_at: float | None = None
    hands_up_since: float | None = None
    help_reported: bool = False
    upright_since: float | None = None
    movement: float = 0.0
    zones: set = field(default_factory=set)
    zone_since: dict = field(default_factory=dict)
    zone_reported: set = field(default_factory=set)


@dataclass
class AnalysisResult:
    events: list
    people: list            # dicts for the dashboard / overlay
    movement: float
    person_down: bool


class SceneAnalyzer:
    def __init__(self, settings: dict):
        self.settings = settings
        self.states: dict[int, PersonState] = {}
        self.person_down = False
        self.down_since: float | None = None
        self.last_active = None
        self.inactivity_reported = False
        self.last_seen_anyone = None
        self.absence_reported = False
        self.bed_occupied_since: float | None = None
        self.bed_empty_since: float | None = None
        self.bed_was_occupied = False
        self.multi_since: float | None = None
        self.multi_reported = False
        self.single_since: float | None = None
        self.suspend_until = 0.0
        self.suppress_until = 0.0
        self.down_clear_since: float | None = None
        self.vanished: tuple[float, int] | None = None   # (last seen, track id) after a sudden drop
        self.stats = Counter()
        self.max_people = 0

    def configure(self, settings: dict) -> None:
        self.settings = settings

    def suspend(self, until: float) -> None:
        """Pause fall analysis while the camera pans (the picture shifts and would look like movement)."""
        self.suspend_until = max(self.suspend_until, until)
        for st in self.states.values():
            st.history.clear()
            st.samples.clear()
            st.pending_fall_at = None

    def take_stats(self) -> dict:
        stats = dict(self.stats)
        stats["people"] = self.max_people
        self.stats.clear()
        self.max_people = 0
        return stats

    # ------------------------------------------------------------------ zones
    def _zones_at(self, x: float, y: float, w: int, h: int, types: set | None = None) -> list[dict]:
        out = []
        for z in self.settings.get("zones", []):
            if not z.get("enabled", True) or len(z.get("points", [])) < 3:
                continue
            if types and z.get("type") not in types:
                continue
            if point_in_polygon(x / w, y / h, z["points"]):
                out.append(z)
        return out

    # ------------------------------------------------------------------ main update
    def update(self, tracks: list[Track], ts: float, frame_w: int, frame_h: int,
               now: datetime | None = None, dt: float = 0.0) -> AnalysisResult:
        now = now or datetime.fromtimestamp(ts)
        cfg = self.settings
        fcfg = cfg["fall"]
        events: list[Event] = []
        people = []
        night = in_time_window(now, cfg["night"]["start"], cfg["night"]["end"])
        suspended = ts < self.suspend_until
        active_ids = {t.id for t in tracks}
        for tid, st in list(self.states.items()):
            if tid in active_ids:
                continue
            gone_for = ts - st.last_seen
            # A person who dropped fast and then vanished (fell behind furniture or out of frame).
            if (gone_for >= 1.0 and self.vanished is None and not suspended and not st.in_rest
                    and st.last_drop_at is not None and st.last_seen - st.last_drop_at <= fcfg["drop_window_s"]
                    and (st.pending_fall_at is not None or st.last_drop_ratio >= fcfg["drop_ratio"] * 1.4)):
                self.vanished = (st.last_seen, tid)
            if gone_for > 3.0:  # keep state through short detection gaps
                del self.states[tid]

        scene_movement = 0.0
        anyone_in_bed = False
        anyone_outside_bed = False
        any_upright_long = False
        anyone_on_floor = False

        for track in tracks:
            st = self.states.setdefault(track.id, PersonState(posture_since=ts))
            st.last_seen = ts
            info = pose_info(track, fcfg)

            # Smooth posture with a majority vote over the last 0.8 s to ignore single-frame glitches.
            st.raw.append((ts, info.posture))
            votes = Counter(p for t, p in st.raw if ts - t <= 0.8 and p != "unknown")
            smoothed = votes.most_common(1)[0][0] if votes else st.posture
            if smoothed != st.posture:
                st.posture, st.posture_since = smoothed, ts
            if st.posture == "standing":
                st.ref_height = info.height if not st.ref_height else 0.9 * st.ref_height + 0.1 * info.height
            ref_h = st.ref_height or max(info.height, frame_h * 0.3)

            # Movement: net keypoint displacement over ~2 s (filters out detector jitter).
            good = track.kpts[:, 2] >= KP_CONF
            st.samples.append((ts, track.kpts[:, :2].copy(), good))
            past = next((s for s in st.samples if ts - s[0] <= 2.5), None)
            if past is not None and ts - past[0] >= 1.0:
                both = good & past[2]
                if both.sum() >= 4:
                    disp = np.linalg.norm(track.kpts[both, :2] - past[1][both], axis=1).mean()
                    st.movement = float(disp / ref_h / (ts - past[0]))
            scene_movement = max(scene_movement, st.movement)

            rest_zones = self._zones_at(*info.centre, frame_w, frame_h, REST_ZONES)
            in_rest = st.in_rest = bool(rest_zones)
            in_bed = any(z["type"] == "bed" for z in rest_zones)
            if in_bed and st.posture in ("lying", "sitting"):
                anyone_in_bed = True
            else:
                anyone_outside_bed = True
            if st.posture == "lying" and not in_rest:
                anyone_on_floor = True

            if not suspended:
                st.history.append((ts, st.posture, info.head_y))
                # Sudden head drop compared with upright positions in the last few seconds.
                # Measured from standing only: sitting down and then lying down is normal behaviour.
                upright = [hy for t, p, hy in st.history if ts - t <= fcfg["drop_window_s"] and p == "standing"]
                if upright:
                    ratio = (info.head_y - min(upright)) / ref_h
                    if ratio >= fcfg["drop_ratio"]:
                        if st.last_drop_at is None or ts - st.last_drop_at > 3:
                            st.last_drop_ratio = 0.0
                        st.last_drop_at = ts
                        st.last_drop_ratio = max(st.last_drop_ratio, ratio)
                # Sat down in a controlled way (stable sitting >= 1 s): not a fall, even if they lie down next.
                if st.posture == "sitting" and ts - st.posture_since >= 1.0:
                    st.last_drop_at = None
                events += self._fall_logic(track.id, st, info, ts, ref_h, in_rest, fcfg)
            if st.posture == "standing" and self.vanished and ts - self.vanished[0] > 0.5 \
                    and ts - st.posture_since >= 0.5:
                self.vanished = None  # someone is standing: the vanished person got up (or help is there)

            # Upright tracking for recovery.
            if st.posture in ("standing", "sitting"):
                st.upright_since = st.upright_since or ts
                if ts - st.upright_since >= fcfg["recover_s"]:
                    any_upright_long = True
            else:
                st.upright_since = None

            # Help gesture: both hands above head, held.
            if cfg["help_gesture"]["enabled"] and info.hands_up:
                st.hands_up_since = st.hands_up_since or ts
                if not st.help_reported and ts - st.hands_up_since >= cfg["help_gesture"]["hold_s"]:
                    st.help_reported = True
                    events.append(Event("help_gesture", "Help gesture detected",
                                        f"Person {track.id} is holding both hands above their head (help signal).",
                                        track.id))
            else:
                st.hands_up_since = None
                st.help_reported = False

            events += self._zone_rules(track.id, st, info, ts, frame_w, frame_h, night)

            # Per-minute statistics (seconds spent in each posture).
            if dt:
                self.stats[st.posture] += dt
                if in_bed:
                    self.stats["in_bed"] += dt

            people.append({
                "id": track.id,
                "box": [round(v, 1) for v in track.box],
                "posture": st.posture,
                "since": round(ts - st.posture_since, 1),
                "movement": round(st.movement, 3),
                "zones": sorted(st.zones),
                "resting": in_rest,
                "alert": self.person_down and st.posture == "lying",
                "hands_up": info.hands_up,
            })

        # Recovery: only one person present and they have been upright for a while.
        if self.person_down and any_upright_long and len(tracks) == 1:
            self.person_down = False
            self.down_since = None
            events.append(Event("recovered", "Person is up again",
                                "The person who was on the floor is now standing or sitting.", tracks[0].id))

        # Person dropped suddenly and vanished, and nobody has stood up since.
        if self.vanished and not self.person_down and ts >= self.suppress_until \
                and ts - self.vanished[0] >= fcfg["confirm_s"] + 1.0:
            tid = self.vanished[1]
            self.vanished = None
            self.person_down, self.down_since = True, ts
            events.append(Event("fall", "Fall detected",
                                f"Person {tid} dropped suddenly and is no longer visible standing "
                                "(may be on the floor behind furniture or out of view).", tid))
        elif self.vanished and ts - self.vanished[0] > 60:
            self.vanished = None

        # Nobody on the floor for a minute (e.g. helped into bed): allow new fall alerts again.
        # Open alerts and their escalation are unaffected; only a carer can close those.
        if self.person_down and not anyone_on_floor:
            self.down_clear_since = self.down_clear_since or ts
            if ts - self.down_clear_since >= 60:
                self.person_down = False
                self.down_since = None
        else:
            self.down_clear_since = None

        events += self._scene_rules(tracks, ts, now, night, scene_movement,
                                    anyone_in_bed, anyone_outside_bed, dt)
        return AnalysisResult(events, people, scene_movement, self.person_down)

    # ------------------------------------------------------------------ falls
    def _fall_logic(self, tid, st: PersonState, info: PoseInfo, ts, ref_h, in_rest, fcfg) -> list[Event]:
        events = []
        if st.posture != "lying" or ts < self.suppress_until:
            st.pending_fall_at = None
            return events

        lying_for = ts - st.posture_since
        # Lying shortly after a sudden head drop = probable fall; confirm if they stay down.
        if st.pending_fall_at is None and st.last_drop_at is not None \
                and st.posture_since - st.last_drop_at <= fcfg["drop_window_s"] \
                and lying_for <= fcfg["drop_window_s"] + 1:
            st.pending_fall_at = st.posture_since

        if (st.pending_fall_at is not None and not self.person_down
                and ts - st.pending_fall_at >= fcfg["confirm_s"]):
            st.pending_fall_at = None
            if not in_rest:
                self.person_down, self.down_since = True, ts
                events.append(Event("fall", "Fall detected",
                                    f"Person {tid} fell and is lying on the floor.", tid))

        if not self.person_down and not in_rest and lying_for >= fcfg["floor_alert_s"]:
            self.person_down, self.down_since = True, ts
            events.append(Event("on_floor", "Person lying on the floor",
                                f"Person {tid} has been lying outside the bed for {int(lying_for)} seconds.", tid))
        return events

    # ------------------------------------------------------------------ zones
    def _zone_rules(self, tid, st: PersonState, info: PoseInfo, ts, w, h, night) -> list[Event]:
        events = []
        current = {z["id"]: z for z in self._zones_at(*info.ground, w, h, {"door", "danger"})}
        for zid, z in current.items():
            st.zone_since.setdefault(zid, ts)
            if zid in st.zone_reported or ts - st.zone_since[zid] < 2.0:
                continue
            if z["type"] == "danger":
                st.zone_reported.add(zid)
                events.append(Event("danger_zone", f"Entered {z['name']}",
                                    f"Person {tid} entered the '{z['name']}' area.", tid, z["name"]))
            elif z["type"] == "door" and night and self.settings["night"]["door_alert"]:
                st.zone_reported.add(zid)
                events.append(Event("door_night", f"At {z['name']} during the night",
                                    f"Person {tid} is at '{z['name']}' during night hours (possible wandering).",
                                    tid, z["name"]))
        for zid in list(st.zone_since):
            if zid not in current:
                st.zone_since.pop(zid)
                st.zone_reported.discard(zid)
        st.zones = {z["name"] for z in current.values()} | {
            z["name"] for z in self._zones_at(*info.centre, w, h, REST_ZONES)}
        return events

    def _scene_rules(self, tracks, ts, now, night, movement, in_bed, outside_bed, dt) -> list[Event]:
        cfg = self.settings
        events = []
        present = bool(tracks)
        self.max_people = max(self.max_people, len(tracks))
        if dt:
            self.stats["present"] += dt if present else 0
            self.stats["movement"] += movement * dt
            self.stats["seconds"] += dt

        # Inactivity: someone visible, outside bed, not moving for N minutes.
        icfg = cfg["inactivity"]
        if not present or movement > icfg["motion_threshold"] or self.last_active is None or (in_bed and not outside_bed):
            self.last_active = ts
            self.inactivity_reported = False
        elif icfg["enabled"] and not self.inactivity_reported and not self.person_down \
                and ts - self.last_active >= icfg["minutes"] * 60:
            self.inactivity_reported = True
            events.append(Event("inactivity", "No movement",
                                f"No movement for {icfg['minutes']} minutes. Please check on them."))

        # Absence: nobody seen for N minutes during the day.
        acfg = cfg["absence"]
        if present or self.last_seen_anyone is None:
            self.last_seen_anyone = ts
            self.absence_reported = False
        elif acfg["enabled"] and not self.absence_reported and in_time_window(now, acfg["start"], acfg["end"]) \
                and ts - self.last_seen_anyone >= acfg["minutes"] * 60:
            self.absence_reported = True
            events.append(Event("absence", "Not seen recently",
                                f"Nobody has been seen in the room for {acfg['minutes']} minutes."))

        # Bed exit at night.
        if in_bed:
            self.bed_occupied_since = self.bed_occupied_since or ts
            self.bed_empty_since = None
            if ts - self.bed_occupied_since >= 60:
                self.bed_was_occupied = True
        else:
            self.bed_occupied_since = None
            if self.bed_was_occupied:
                self.bed_empty_since = self.bed_empty_since or ts
                if outside_bed and ts - self.bed_empty_since >= 8:
                    self.bed_was_occupied = False
                    if night and cfg["night"]["bed_exit_alert"]:
                        events.append(Event("bed_exit", "Got out of bed at night",
                                            f"The person left the bed at {now:%H:%M}."))
                elif ts - self.bed_empty_since >= 120:
                    self.bed_was_occupied = False

        # Visitors: two or more people for 10 s.
        if cfg["visitors"]["enabled"]:
            if len(tracks) >= 2:
                self.multi_since = self.multi_since or ts
                self.single_since = None
                if not self.multi_reported and ts - self.multi_since >= 10:
                    self.multi_reported = True
                    events.append(Event("visitor", "Visitor in the room",
                                        f"{len(tracks)} people are in the room."))
            else:
                self.multi_since = None
                self.single_since = self.single_since or ts
                if ts - self.single_since >= 60:
                    self.multi_reported = False
        return events

    def acknowledge_down(self) -> None:
        """Called when a carer marks a false alarm, so new incidents can be detected again."""
        self.person_down = False
        self.down_since = None

    def suppress_falls(self, until: float) -> None:
        self.suppress_until = until
