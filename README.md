# ElderCam

ElderCam is a local video-analysis prototype. This first demo compares
consecutive frames and reports when enough pixels change. Camera shake
and lighting changes can also trigger it.

## Run the demo on your Mac

Open the ElderCam folder in VS Code and choose **Terminal → New Terminal**.
If you are setting up a fresh copy, run these first:

```sh
python3.15 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Run the included six-second sample:

```sh
.venv/bin/python motion.py
```

Expect `Motion from 2.05s to 4.00s`. The square is still before and after
that interval. Double-click `samples/motion.mp4` in Finder to watch it.

## Run the tests

```sh
.venv/bin/python -m unittest -v
```

To regenerate the sample, run `.venv/bin/python make_sample.py`.
You can also pass the path to another local video after `motion.py`.

## Roadmap

The shared ElderCam plan calls for a dashboard that presents events from
local videos, followed by consent-based CCTV/RTSP integration and
eventual camera pairing and pan/tilt controls. Confirm RTSP or ONVIF
support and SDK access for the exact camera and firmware before purchase.
Keep personal footage and camera credentials local.

[Original project discussion](https://chatgpt.com/share/6b017feb-1a1c-83ec-a078-b163ec1fc0e7)
