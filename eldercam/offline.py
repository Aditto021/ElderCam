"""Run the full detection + analysis pipeline on a recorded video and print the events.

    python -m eldercam analyze path/to/video.mp4 [--hold 6] [--save out.mp4]
"""
from __future__ import annotations

from datetime import datetime

import cv2

from .analysis import SceneAnalyzer
from .config import Settings
from .detector import PoseDetector
from .overlay import draw
from .tracker import Tracker


def analyze(path: str, settings: dict, hold_s: float = 6.0, fps: float = 10.0, save: str | None = None,
            verbose: bool = False, detector: PoseDetector | None = None) -> list:
    d = settings["detection"]
    detector = detector or PoseDetector(d["model"], int(d["imgsz"]), d["device"], float(d["conf"]))
    tracker, analyzer = Tracker(), SceneAnalyzer(settings)
    cap = cv2.VideoCapture(path)
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30
    step = max(1, round(src_fps / fps))
    writer, events, idx, last = None, [], 0, None
    t0 = datetime(2026, 1, 1, 12, 0).timestamp()   # midday, so night rules stay quiet

    def run(frame, ts):
        nonlocal writer
        tracks = tracker.update(detector.detect(frame), ts)
        res = analyzer.update(tracks, ts, frame.shape[1], frame.shape[0], datetime.fromtimestamp(ts), step / src_fps)
        for e in res.events:
            events.append((round(ts - t0, 2), e.type, e.title))
        if verbose:
            print(f"{ts - t0:6.2f}s", [(p["id"], p["posture"]) for p in res.people])
        if save:
            img = draw(frame, tracks, res.people, settings["zones"])
            if writer is None:
                writer = cv2.VideoWriter(save, cv2.VideoWriter_fourcc(*"mp4v"), fps, (img.shape[1], img.shape[0]))
            writer.write(img)

    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if idx % step == 0:
            run(frame, t0 + idx / src_fps)
            last = frame
        idx += 1
    cap.release()
    # Recorded clips end soon after the fall; hold the last frame as if the person stays down.
    end = t0 + idx / src_fps
    t = end
    while last is not None and t < end + hold_s:
        run(last, t)
        t += step / src_fps
    if writer:
        writer.release()
    return events


def main(argv) -> None:
    import argparse
    p = argparse.ArgumentParser(prog="python -m eldercam analyze")
    p.add_argument("videos", nargs="+")
    p.add_argument("--hold", type=float, default=6.0, help="seconds to hold the last frame")
    p.add_argument("--save", help="write an annotated video (single input only)")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    settings = Settings().get()
    d = settings["detection"]
    detector = PoseDetector(d["model"], int(d["imgsz"]), d["device"], float(d["conf"]))
    for v in args.videos:
        events = analyze(v, settings, args.hold, save=args.save, verbose=args.verbose, detector=detector)
        print(f"{v}: " + (", ".join(f"{t}s {typ}" for t, typ, _ in events) or "no events"))
