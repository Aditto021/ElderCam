"""Lightweight multi-person tracker (IoU + centre distance). Rooms rarely hold more than a few people."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .detector import Person


@dataclass
class Track:
    id: int
    box: tuple[float, float, float, float]
    conf: float
    kpts: np.ndarray = field(repr=False)
    first_seen: float = 0.0
    last_seen: float = 0.0
    hits: int = 1


def iou(a, b) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _centre_distance(a, b) -> float:
    """Centre distance relative to the larger box's diagonal (a fall turns a tall box into a wide one)."""
    ca = ((a[0] + a[2]) / 2, (a[1] + a[3]) / 2)
    cb = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    diag = max(np.hypot(a[2] - a[0], a[3] - a[1]), np.hypot(b[2] - b[0], b[3] - b[1]), 1.0)
    return float(np.hypot(ca[0] - cb[0], ca[1] - cb[1]) / diag)


class Tracker:
    def __init__(self, max_age: float = 2.5, iou_threshold: float = 0.2, max_centre_distance: float = 0.6):
        self.max_age = max_age
        self.iou_threshold = iou_threshold
        self.max_centre_distance = max_centre_distance
        self.tracks: dict[int, Track] = {}
        self._next_id = 1

    def reset(self) -> None:
        self.tracks.clear()

    def update(self, persons: list[Person], ts: float) -> list[Track]:
        """Match detections to tracks; return the tracks seen in this frame."""
        for tid in [t for t, tr in self.tracks.items() if ts - tr.last_seen > self.max_age]:
            del self.tracks[tid]

        pairs = []
        for di, person in enumerate(persons):
            for tid, track in self.tracks.items():
                score = iou(person.box, track.box)
                if score < self.iou_threshold:
                    dist = _centre_distance(person.box, track.box)
                    if dist > self.max_centre_distance:
                        continue
                    score = 0.01 * (1 - dist)  # weaker than any IoU match
                pairs.append((score, di, tid))
        pairs.sort(reverse=True)

        matched_d, matched_t, seen = set(), set(), []
        for _, di, tid in pairs:
            if di in matched_d or tid in matched_t:
                continue
            matched_d.add(di)
            matched_t.add(tid)
            track, person = self.tracks[tid], persons[di]
            track.box, track.conf, track.kpts = person.box, person.conf, person.kpts
            track.last_seen = ts
            track.hits += 1
            seen.append(track)

        for di, person in enumerate(persons):
            if di not in matched_d:
                track = Track(self._next_id, person.box, person.conf, person.kpts, ts, ts)
                self._next_id += 1
                self.tracks[track.id] = track
                seen.append(track)
        return sorted(seen, key=lambda t: t.id)
