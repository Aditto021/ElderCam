"""Draws skeletons, posture labels and zones on frames, with privacy modes."""
from __future__ import annotations

import time
from dataclasses import replace

import cv2
import numpy as np

from .detector import SKELETON
from .tracker import Track

COLORS = {  # BGR
    "standing": (94, 197, 34), "sitting": (36, 191, 251), "lying": (60, 76, 231),
    "unknown": (180, 180, 180), "alert": (0, 0, 255),
}
ZONE_COLORS = {"bed": (246, 130, 59), "sofa": (246, 92, 139), "door": (11, 158, 245), "danger": (68, 68, 239)}
LABELS = {"standing": "Standing", "sitting": "Sitting", "lying": "Lying", "unknown": "Person"}


def draw(frame: np.ndarray, tracks: list[Track], people: list[dict], zones: list[dict],
         mode: str = "normal", camera_name: str = "", show_zones: bool = True,
         output_size: tuple[int, int] | None = None, interpolation: int = cv2.INTER_LINEAR) -> np.ndarray:
    h, w = frame.shape[:2]
    if output_size is not None and output_size != (w, h):
        out_w, out_h = output_size
        scale_x, scale_y = out_w / w, out_h / h
        scaled_tracks = [replace(track, box=tuple(np.multiply(track.box, (scale_x, scale_y, scale_x, scale_y))),
                                 kpts=track.kpts * (scale_x, scale_y, 1)) for track in tracks]
        if mode == "skeleton":
            out = np.full((out_h, out_w, frame.shape[2]), 24, dtype=frame.dtype)
        else:
            out = cv2.resize(frame, output_size, interpolation=interpolation)
        tracks = scaled_tracks
        w, h = out_w, out_h
    elif mode == "skeleton":
        out = np.full_like(frame, 24)
    else:
        out = frame.copy()
    info = {p["id"]: p for p in people}

    if mode == "blur":
        for t in tracks:
            x1, y1, x2, y2 = [int(v) for v in t.box]
            x1, y1, x2, y2 = max(x1, 0), max(y1, 0), min(x2, w), min(y2, h)
            if x2 - x1 > 4 and y2 - y1 > 4:
                out[y1:y2, x1:x2] = cv2.GaussianBlur(out[y1:y2, x1:x2], (0, 0), 25)

    if show_zones and zones:
        layer = out.copy()
        for z in zones:
            if len(z.get("points", [])) < 3 or not z.get("enabled", True):
                continue
            pts = np.array([[int(x * w), int(y * h)] for x, y in z["points"]], np.int32)
            color = ZONE_COLORS.get(z.get("type"), (200, 200, 200))
            cv2.fillPoly(layer, [pts], color)
            cv2.polylines(out, [pts], True, color, 1, cv2.LINE_AA)
            cv2.putText(out, z.get("name", ""), tuple(pts[0] + [4, 14]), cv2.FONT_HERSHEY_SIMPLEX, 0.42,
                        color, 1, cv2.LINE_AA)
        out = cv2.addWeighted(layer, 0.18, out, 0.82, 0)

    scale = max(w / 640, 0.6)
    for t in tracks:
        p = info.get(t.id, {})
        posture = p.get("posture", "unknown")
        color = COLORS["alert"] if p.get("alert") else COLORS.get(posture, COLORS["unknown"])
        k = t.kpts
        for a, b in SKELETON:
            if k[a, 2] > 0.35 and k[b, 2] > 0.35:
                cv2.line(out, (int(k[a, 0]), int(k[a, 1])), (int(k[b, 0]), int(k[b, 1])), color,
                         max(1, int(2 * scale)), cv2.LINE_AA)
        for x, y, c in k:
            if c > 0.35:
                cv2.circle(out, (int(x), int(y)), max(2, int(2.5 * scale)), (255, 255, 255), -1, cv2.LINE_AA)
        x1, y1, x2, y2 = [int(v) for v in t.box]
        if mode != "skeleton":
            cv2.rectangle(out, (x1, y1), (x2, y2), color, 1, cv2.LINE_AA)
        label = f"#{t.id} {'FALL!' if p.get('alert') else LABELS.get(posture, 'Person')}"
        if p.get("hands_up"):
            label += " HELP?"
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.45 * scale, 1)
        ty = max(y1, th + 6)
        cv2.rectangle(out, (x1, ty - th - 6), (x1 + tw + 8, ty), color, -1)
        cv2.putText(out, label, (x1 + 4, ty - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.45 * scale, (255, 255, 255), 1,
                    cv2.LINE_AA)

    stamp = time.strftime("%Y-%m-%d %H:%M:%S") + (f"  {camera_name}" if camera_name else "")
    cv2.putText(out, stamp, (8, h - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.45 * scale, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(out, stamp, (8, h - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.45 * scale, (255, 255, 255), 1, cv2.LINE_AA)
    return out


def encode_jpeg(frame: np.ndarray, quality: int = 75) -> bytes:
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else b""
