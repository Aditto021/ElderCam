"""YOLO pose detection (people + 17 body keypoints), accelerated with OpenVINO on Intel hardware."""
from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import MODELS_DIR, ROOT

log = logging.getLogger("eldercam.detector")

# COCO keypoint indices
NOSE, L_EYE, R_EYE, L_EAR, R_EAR = 0, 1, 2, 3, 4
L_SHOULDER, R_SHOULDER, L_ELBOW, R_ELBOW, L_WRIST, R_WRIST = 5, 6, 7, 8, 9, 10
L_HIP, R_HIP, L_KNEE, R_KNEE, L_ANKLE, R_ANKLE = 11, 12, 13, 14, 15, 16
SKELETON = [(5, 6), (5, 7), (7, 9), (6, 8), (8, 10), (5, 11), (6, 12), (11, 12),
            (11, 13), (13, 15), (12, 14), (14, 16), (0, 5), (0, 6)]


@dataclass
class Person:
    box: tuple[float, float, float, float]          # x1, y1, x2, y2 in pixels
    conf: float
    kpts: np.ndarray = field(repr=False)             # (17, 3): x, y, confidence


def ensure_model(model_path: str, imgsz: int) -> Path:
    """Return the OpenVINO model folder, downloading and converting YOLO26n-pose on first run."""
    path = Path(model_path)
    if not path.is_absolute():
        path = ROOT / path
    if path.exists():
        return path
    from ultralytics import YOLO

    MODELS_DIR.mkdir(exist_ok=True)
    log.info("Preparing pose model %s (first run downloads ~7 MB)...", path.name)
    weights = MODELS_DIR / "yolo26n-pose.pt"
    model = YOLO(str(weights) if weights.exists() else "yolo26n-pose.pt")
    if not weights.exists() and Path("yolo26n-pose.pt").exists():
        shutil.move("yolo26n-pose.pt", weights)
    exported = Path(model.export(format="openvino", imgsz=imgsz, half=False, dynamic=False))
    shutil.move(str(exported), str(path))
    return path


def _enable_openvino_cache() -> None:
    """Cache compiled GPU kernels on disk: first start takes ~1 minute, later starts a few seconds."""
    try:
        import openvino as ov
    except ImportError:
        return
    if getattr(ov.Core.compile_model, "_eldercam_cache", False):
        return
    original = ov.Core.compile_model
    cache_dir = str(MODELS_DIR / "ov_cache")

    def compile_model(self, model, device_name=None, config=None, *args, **kwargs):
        config = dict(config or {})
        config.setdefault("CACHE_DIR", cache_dir)
        return original(self, model, device_name, config, *args, **kwargs)

    compile_model._eldercam_cache = True
    ov.Core.compile_model = compile_model


class PoseDetector:
    def __init__(self, model_path: str, imgsz: int = 480, device: str = "intel:gpu", conf: float = 0.4):
        from ultralytics import YOLO

        _enable_openvino_cache()
        self.imgsz = imgsz
        self.conf = conf
        self.device = "xpu" if device in ("intel:gpu", "gpu") else device  # xpu = Intel GPU via OpenVINO
        self.model = YOLO(str(ensure_model(model_path, imgsz)), task="pose")
        try:
            self._predict(np.zeros((imgsz, imgsz, 3), np.uint8))
        except Exception as exc:
            if device == "cpu":
                raise
            log.warning("GPU inference unavailable (%s); using CPU.", exc)
            self.device = "cpu"
            self.model = YOLO(str(ensure_model(model_path, imgsz)), task="pose")
            self._predict(np.zeros((imgsz, imgsz, 3), np.uint8))
        log.info("Pose model ready on %s", self.device)

    def _predict(self, frame):
        return self.model(frame, imgsz=self.imgsz, conf=self.conf, device=self.device,
                          classes=[0], verbose=False)[0]

    def detect(self, frame: np.ndarray) -> list[Person]:
        result = self._predict(frame)
        if result.boxes is None or len(result.boxes) == 0:
            return []
        boxes = result.boxes.xyxy.cpu().numpy()
        confs = result.boxes.conf.cpu().numpy()
        if result.keypoints is not None and result.keypoints.data is not None:
            kpts = result.keypoints.data.cpu().numpy()
        else:
            kpts = np.zeros((len(boxes), 17, 3), np.float32)
        return [Person(tuple(map(float, b)), float(c), k.astype(np.float32))
                for b, c, k in zip(boxes, confs, kpts)]
