"""Live camera audio and ONVIF RTSP talkback. Audio is streamed without recording."""
from __future__ import annotations

import hashlib
import re
import secrets
import socket
import struct
import subprocess
from urllib.parse import unquote, urlsplit, urlunsplit
from urllib.request import parse_http_list, parse_keqv_list

import numpy as np
from imageio_ffmpeg import get_ffmpeg_exe

from .camera import rtsp_url

BACKCHANNEL = "www.onvif.org/ver20/backchannel"


def audio_camera(camera: dict) -> dict:
    if camera["source"] not in {"rtsp", "auto"} or not (camera.get("password") or camera.get("rtsp_url")):
        raise RuntimeError("Camera audio requires a connected RTSP camera.")
    # Some cameras carry their microphone only on the main stream.
    return {**camera, "subtype": 0}


def start_listening(camera: dict) -> subprocess.Popen:
    return subprocess.Popen(
        [get_ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-rtsp_transport", "tcp", "-timeout", "5000000",
         "-analyzeduration", "500000", "-probesize", "131072", "-i", rtsp_url(audio_camera(camera)),
         "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "48k",
         "-f", "mp3", "-flush_packets", "1", "pipe:1"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def stop_listening(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    if proc.stdout is not None:
        proc.stdout.close()


class Speaker:
    """An authenticated RTSP backchannel that accepts 20 ms PCM16 frames from the browser."""

    def __init__(self, camera: dict):
        parts = urlsplit(rtsp_url(audio_camera(camera)))
        if parts.scheme != "rtsp" or not parts.hostname:
            raise RuntimeError("Talkback requires an RTSP camera address.")
        self.username = unquote(parts.username or "")
        self.password = unquote(parts.password or "")
        self.address = (parts.hostname, parts.port or 554)
        self.uri = urlunsplit(parts._replace(netloc=parts.netloc.rsplit("@", 1)[-1]))
        self.sock = None
        self.stream = None
        self.cseq = 0
        self.challenge = {}
        self.nonce_count = 0
        self.session = ""
        self.channel = 0
        self.sample_rate = 8000
        self.payload_type = 8
        self.sequence = secrets.randbits(16)
        self.timestamp = secrets.randbits(32)
        self.ssrc = secrets.randbits(32)

    def _authorization(self, method: str, uri: str) -> str:
        ch = self.challenge
        algorithm = ch.get("algorithm", "MD5").upper()
        if algorithm not in {"MD5", "SHA-256"}:
            raise RuntimeError("Camera uses an unsupported RTSP authentication algorithm.")

        def digest(value):
            return hashlib.new(algorithm.replace("-", "").lower(), value.encode()).hexdigest()

        a1 = digest(f"{self.username}:{ch['realm']}:{self.password}")
        a2 = digest(f"{method}:{uri}")
        fields = {"username": self.username, "realm": ch["realm"], "nonce": ch["nonce"], "uri": uri}
        options = ""
        if ch.get("qop"):
            if "auth" not in ch["qop"].split(","):
                raise RuntimeError("Camera uses an unsupported RTSP authentication mode.")
            self.nonce_count += 1
            count = f"{self.nonce_count:08x}"
            cnonce = secrets.token_hex(8)
            fields["cnonce"] = cnonce
            options = f", qop=auth, nc={count}"
            response = digest(f"{a1}:{ch['nonce']}:{count}:{cnonce}:auth:{a2}")
        else:
            response = digest(f"{a1}:{ch['nonce']}:{a2}")
        if "opaque" in ch:
            fields["opaque"] = ch["opaque"]
        fields["response"] = response
        fields = {key: value.replace("\\", "\\\\").replace('"', '\\"') for key, value in fields.items()}
        return "Digest " + ", ".join(f'{key}="{value}"' for key, value in fields.items()) + options

    def _request(self, method: str, uri: str, extra: dict | None = None):
        for attempt in range(2):
            self.cseq += 1
            headers = {"CSeq": str(self.cseq), "Require": BACKCHANNEL, **(extra or {})}
            if self.session:
                headers["Session"] = self.session
            if self.challenge:
                headers["Authorization"] = self._authorization(method, uri)
            request = "\r\n".join(f"{key}: {value}" for key, value in headers.items())
            self.sock.sendall(f"{method} {uri} RTSP/1.0\r\n{request}\r\n\r\n".encode())
            while self.stream.peek(1)[:1] == b"$":
                header = self.stream.read(4)
                self.stream.read(int.from_bytes(header[2:], "big"))
            status = self.stream.readline(4096).split()
            if len(status) < 2 or status[0] != b"RTSP/1.0":
                raise RuntimeError("Camera did not return an RTSP response.")
            answer = {}
            for _ in range(64):
                line = self.stream.readline(8192)
                if line in (b"\r\n", b""):
                    break
                key, _, value = line.decode(errors="replace").partition(":")
                answer[key.lower()] = value.strip()
            length = int(answer.get("content-length", "0"))
            if not 0 <= length <= 128 * 1024:
                raise RuntimeError("Camera returned an oversized RTSP response.")
            body = self.stream.read(length).decode(errors="replace")
            challenge = answer.get("www-authenticate", "")
            if status[1] == b"401" and not attempt and challenge.lower().startswith("digest "):
                self.challenge = parse_keqv_list(parse_http_list(challenge[7:]))
                self.nonce_count = 0
                continue
            if status[1] == b"401":
                raise PermissionError("Camera rejected the video login for talkback.")
            if status[1] != b"200":
                raise RuntimeError(f"Camera could not start talkback ({method}, RTSP {status[1].decode()}).")
            return answer, body
        raise PermissionError("Camera rejected the video login for talkback.")

    def open(self) -> None:
        self.sock = socket.create_connection(self.address, timeout=4)
        self.stream = self.sock.makefile("rb")
        headers, sdp = self._request("DESCRIBE", self.uri, {"Accept": "application/sdp"})
        for block in re.split(r"(?m)(?=^m=)", sdp):
            if not block.startswith("m=audio ") or "a=sendonly" not in block.splitlines():
                continue
            control = re.search(r"(?m)^a=control:([^\r\n]+)", block)
            offer = re.search(r"(?m)^a=rtpmap:(\d+) PCMA/(8000|16000|48000)(?:/1)?\r?$", block)
            if control and offer:
                self.payload_type, self.sample_rate = map(int, offer.groups())
                track = control[1]
                break
        else:
            raise RuntimeError("Camera did not offer a compatible speaker channel over RTSP.")
        if not track.startswith("rtsp://"):
            track = headers.get("content-base", self.uri).rstrip("/") + "/" + track
        if urlsplit(track).hostname != self.address[0] or (urlsplit(track).port or 554) != self.address[1]:
            raise RuntimeError("Camera returned a speaker address on a different host.")
        setup, _ = self._request("SETUP", track, {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"})
        self.session = setup.get("session", "").split(";", 1)[0]
        channels = re.search(r"interleaved=(\d+)-\d+", setup.get("transport", ""))
        if not self.session or not channels:
            raise RuntimeError("Camera did not negotiate TCP talkback.")
        self.channel = int(channels[1])
        self._request("PLAY", self.uri, {"Range": "npt=0.000-"})

    def send_pcm(self, sample: bytes) -> None:
        if len(sample) != self.sample_rate // 50 * 2:
            raise ValueError("Invalid microphone audio frame.")
        pcm = np.frombuffer(sample, dtype="<i2").astype(np.int32)
        magnitude = np.where(pcm < 0, -pcm - 1, pcm) >> 3
        exponent = np.searchsorted([31, 63, 127, 255, 511, 1023, 2047, 4095], magnitude)
        mantissa = (magnitude >> np.maximum(exponent, 1)) & 15
        payload = ((exponent << 4 | mantissa) ^ np.where(pcm < 0, 0x55, 0xD5)).astype(np.uint8).tobytes()
        packet = struct.pack(">BBHII", 0x80, self.payload_type, self.sequence, self.timestamp, self.ssrc) + payload
        self.sock.sendall(struct.pack(">BBH", 0x24, self.channel, len(packet)) + packet)
        self.sequence = (self.sequence + 1) & 0xFFFF
        self.timestamp = (self.timestamp + len(payload)) & 0xFFFFFFFF

    def keepalive(self) -> None:
        self._request("OPTIONS", self.uri)

    def close(self) -> None:
        if self.sock is None:
            return
        try:
            if self.session:
                self._request("TEARDOWN", self.uri)
        except (OSError, RuntimeError, ValueError):
            pass
        finally:
            if self.stream is not None:
                self.stream.close()
            self.sock.close()
            self.sock = self.stream = None
