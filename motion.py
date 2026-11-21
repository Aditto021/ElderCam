"""Report motion intervals in a local video file."""
import argparse
import math
from pathlib import Path

import cv2

from make_sample import SAMPLE


def detect_motion(path: Path) -> list[tuple[float, float]]:
    if not path.is_file():
        raise ValueError(f"Choose an existing local video file: {path}")

    video = cv2.VideoCapture(str(path))
    intervals = []
    motion_start = None
    previous = None
    frame_number = 0

    try:
        fps = video.get(cv2.CAP_PROP_FPS)
        if not video.isOpened() or not math.isfinite(fps) or fps <= 0:
            raise ValueError(f"Could not read video or determine its frame rate: {path}")

        while True:
            ok, frame = video.read()
            if not ok:
                break
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            if previous is not None:
                difference = cv2.absdiff(previous, gray)
                changed = cv2.countNonZero(cv2.inRange(difference, 25, 255))
                if changed / gray.size >= 0.003:
                    if motion_start is None:
                        motion_start = frame_number / fps
                elif motion_start is not None:
                    intervals.append((motion_start, frame_number / fps))
                    motion_start = None

            previous = gray
            frame_number += 1

        if frame_number < 2:
            raise ValueError("The video must contain at least two readable frames.")
        if motion_start is not None:
            intervals.append((motion_start, frame_number / fps))
        return intervals
    finally:
        video.release()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path, nargs="?", default=SAMPLE)
    args = parser.parse_args()
    try:
        intervals = detect_motion(args.video)
    except ValueError as error:
        parser.exit(1, f"ElderCam: {error}\n")

    if not intervals:
        print("No motion detected.")
    for start, end in intervals:
        print(f"Motion from {start:.2f}s to {end:.2f}s")


if __name__ == "__main__":
    main()
