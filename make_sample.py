"""Generate a six-second test video with a moving square."""
from pathlib import Path

import cv2
import numpy as np

SAMPLE = Path(__file__).parent / "samples" / "motion.mp4"


def make_sample(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 20, (320, 180))
    try:
        if not writer.isOpened():
            raise RuntimeError("Could not create the sample video.")
        for frame_number in range(120):
            frame = np.zeros((180, 320, 3), dtype=np.uint8)
            x = 25 + 4 * min(max(frame_number - 40, 0), 39)
            cv2.rectangle(frame, (x, 67), (x + 45, 112), (245, 245, 245), -1)
            writer.write(frame)
    finally:
        writer.release()


if __name__ == "__main__":
    make_sample(SAMPLE)
    print(f"Created {SAMPLE}")
