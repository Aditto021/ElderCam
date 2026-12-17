"""Minimal ONVIF client: discovery, pan/tilt (PTZ), presets and stream URI.

PTZ uses ONVIF SOAP with HTTP Digest or legacy WS-Security UsernameToken.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import socket
import threading
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit
from xml.sax.saxutils import escape

import requests
from requests.auth import HTTPDigestAuth

from .dahua import DahuaPtz, is_dahua_hero

log = logging.getLogger("eldercam.ptz")

NS = {
    "s": "http://www.w3.org/2003/05/soap-envelope",
    "tds": "http://www.onvif.org/ver10/device/wsdl",
    "trt": "http://www.onvif.org/ver10/media/wsdl",
    "tptz": "http://www.onvif.org/ver20/ptz/wsdl",
    "tt": "http://www.onvif.org/ver10/schema",
}
WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
PW_DIGEST = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest"
NONCE_ENC = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary"
MOVE_TIMEOUT = 1.0
AUTH_ERROR = "Camera rejected the ONVIF login. Enter its ONVIF username and password in Camera settings."


def password_digest(nonce: bytes, created: str, password: str) -> str:
    return base64.b64encode(hashlib.sha1(nonce + created.encode() + password.encode()).digest()).decode()


def discover(timeout: float = 3.0) -> list[dict]:
    """WS-Discovery probe for ONVIF cameras on the local network."""
    probe = f'''<?xml version="1.0" encoding="UTF-8"?>
<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
<e:Header><w:MessageID>uuid:{uuid.uuid4()}</w:MessageID><w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To><w:Action e:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action></e:Header>
<e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body></e:Envelope>'''
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    found = {}
    try:
        sock.sendto(probe.encode(), ("239.255.255.250", 3702))
        while True:
            data, addr = sock.recvfrom(65535)
            text = data.decode(errors="ignore")
            scopes = " ".join(re.findall(r"Scopes>([^<]+)<", text))
            name = re.search(r"onvif://www.onvif.org/name/(\S+)", scopes)
            hw = re.search(r"onvif://www.onvif.org/hardware/(\S+)", scopes)
            found[addr[0]] = {"ip": addr[0], "brand": name[1] if name else "", "model": hw[1] if hw else ""}
    except (socket.timeout, OSError):
        pass
    finally:
        sock.close()
    return sorted(found.values(), key=lambda d: tuple(int(p) for p in d["ip"].split(".")))


def connect_camera_ptz(cam: dict) -> tuple[OnvifCamera | DahuaPtz, dict]:
    if is_dahua_hero(cam) and cam.get("password") and not (cam.get("onvif_password") or cam.get("onvif_username")):
        native = None
        try:
            native = DahuaPtz(cam)
            return native, native.connect()
        except Exception as exc:
            if native:
                native.close()
            raise RuntimeError(f"Dahua local control unavailable: {exc}") from exc
    camera = OnvifCamera(cam["host"], int(cam["onvif_port"]),
                         cam.get("onvif_username") or cam["username"],
                         cam.get("onvif_password") or cam["password"])
    return camera, camera.connect()


class OnvifCamera:
    def __init__(self, host: str, port: int, username: str, password: str):
        self.host, self.port, self.username, self.password = host, port, username, password
        self.device_url = f"http://{host}:{port}/onvif/device_service"
        self.media_url = self.ptz_url = None
        self.profile = None
        self.time_offset = timedelta(0)
        self.presets: list[dict] = []
        self._digest = HTTPDigestAuth(username, password)
        self._use_ws_security = False
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ SOAP
    def _security(self) -> str:
        nonce = os.urandom(16)
        created = (datetime.now(timezone.utc) + self.time_offset).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        return (f'<wsse:Security s:mustUnderstand="1" xmlns:wsse="{WSSE}" xmlns:wsu="{WSU}"><wsse:UsernameToken>'
                f"<wsse:Username>{escape(self.username)}</wsse:Username>"
                f'<wsse:Password Type="{PW_DIGEST}">{password_digest(nonce, created, self.password)}</wsse:Password>'
                f'<wsse:Nonce EncodingType="{NONCE_ENC}">{base64.b64encode(nonce).decode()}</wsse:Nonce>'
                f"<wsu:Created>{created}</wsu:Created></wsse:UsernameToken></wsse:Security>")

    def _call(self, url: str, body: str, auth: bool = True) -> ET.Element:
        def send(ws_security: bool):
            header = f"<s:Header>{self._security()}</s:Header>" if ws_security else ""
            xml = (f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="{NS["s"]}" '
                   f'xmlns:tds="{NS["tds"]}" xmlns:trt="{NS["trt"]}" xmlns:tptz="{NS["tptz"]}" xmlns:tt="{NS["tt"]}">'
                   f"{header}<s:Body>{body}</s:Body></s:Envelope>")
            response = requests.post(
                url, data=xml.encode(), timeout=(2, 3), allow_redirects=False,
                auth=self._digest if auth and not ws_security else None,
                headers={"Content-Type": "application/soap+xml; charset=utf-8"},
            )
            if response.status_code in (401, 403):
                raise PermissionError(AUTH_ERROR)
            try:
                return ET.fromstring(response.content)
            except ET.ParseError as exc:
                raise RuntimeError(f"Camera did not return an ONVIF response (HTTP {response.status_code}).") from exc

        root = send(auth and self._use_ws_security)
        fault = root.find(".//s:Fault", NS)
        if auth and not self._use_ws_security and fault is not None and "NotAuthorized" in "".join(fault.itertext()):
            # Legacy ONVIF signals the need for WS-Security with a SOAP fault instead of an HTTP challenge.
            root = send(True)
            fault = root.find(".//s:Fault", NS)
            if fault is None:
                self._use_ws_security = True
        if fault is not None:
            reason = " ".join(t.strip() for t in fault.itertext() if t.strip())
            if "NotAuthorized" in reason:
                raise PermissionError(AUTH_ERROR)
            raise RuntimeError(f"ONVIF error: {reason[:200]}")
        return root

    def _service_url(self, node: ET.Element | None) -> str | None:
        if node is None or not node.text:
            return None
        url = urljoin(self.device_url, node.text)
        if urlsplit(url).hostname != urlsplit(self.device_url).hostname or urlsplit(url).scheme not in {"http", "https"}:
            raise RuntimeError("Camera returned an ONVIF service address on a different host.")
        return url

    # ------------------------------------------------------------------ setup
    def connect(self) -> dict:
        root = self._call(self.device_url, "<tds:GetSystemDateAndTime/>", auth=False)
        utc = root.find(".//tt:UTCDateTime", NS)
        if utc is not None:
            d, t = utc.find("tt:Date", NS), utc.find("tt:Time", NS)
            cam = datetime(int(d.find("tt:Year", NS).text), int(d.find("tt:Month", NS).text),
                           int(d.find("tt:Day", NS).text), int(t.find("tt:Hour", NS).text),
                           int(t.find("tt:Minute", NS).text), int(t.find("tt:Second", NS).text), tzinfo=timezone.utc)
            self.time_offset = cam - datetime.now(timezone.utc)

        capabilities = "<tds:GetCapabilities><tds:Category>All</tds:Category></tds:GetCapabilities>"
        try:
            root = self._call(self.device_url, capabilities, auth=False)
        except PermissionError:
            root = self._call(self.device_url, capabilities)
        media = root.find(".//tt:Media/tt:XAddr", NS)
        ptz = root.find(".//tt:PTZ/tt:XAddr", NS)
        self.media_url = self._service_url(media) or self.device_url
        self.ptz_url = self._service_url(ptz)

        root = self._call(self.media_url, "<trt:GetProfiles/>")
        profiles = root.findall(".//trt:Profiles", NS)
        if not profiles:
            raise RuntimeError("Camera returned no media profiles")
        profile = next((item for item in profiles if item.find("tt:PTZConfiguration", NS) is not None), profiles[0])
        self.profile = profile.get("token")
        if not self.profile:
            raise RuntimeError("Camera did not return a usable ONVIF profile.")

        info = {}
        try:
            root = self._call(self.device_url, "<tds:GetDeviceInformation/>")
            for key in ("Manufacturer", "Model", "FirmwareVersion", "SerialNumber"):
                el = root.find(f".//tds:{key}", NS)
                info[key.lower()] = el.text if el is not None else ""
        except Exception:
            pass
        info["ptz"] = bool(self.ptz_url)
        if self.ptz_url:
            self._call(self.ptz_url, f"<tptz:GetStatus><tptz:ProfileToken>{escape(self.profile)}</tptz:ProfileToken>"
                                    "</tptz:GetStatus>")
            try:
                self.refresh_presets()
            except Exception:
                pass
        return info

    def stream_uri(self) -> str:
        body = (f"<trt:GetStreamUri><trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport>"
                f"<tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>"
                f"<trt:ProfileToken>{escape(self.profile)}</trt:ProfileToken></trt:GetStreamUri>")
        return self._call(self.media_url, body).find(".//tt:Uri", NS).text

    # ------------------------------------------------------------------ PTZ
    def _need_ptz(self):
        if not self.ptz_url:
            raise RuntimeError("This camera did not report PTZ support over ONVIF")

    def move(self, pan: float, tilt: float, zoom: float = 0.0) -> None:
        self._need_ptz()
        pan, tilt, zoom = (max(-1, min(1, value)) for value in (pan, tilt, zoom))
        body = (f"<tptz:ContinuousMove><tptz:ProfileToken>{escape(self.profile)}</tptz:ProfileToken><tptz:Velocity>"
                f'<tt:PanTilt x="{pan:.2f}" y="{tilt:.2f}"/>'
                + (f'<tt:Zoom x="{zoom:.2f}"/>' if zoom else "")
                + f"</tptz:Velocity><tptz:Timeout>PT{MOVE_TIMEOUT:g}S</tptz:Timeout></tptz:ContinuousMove>")
        with self._lock:
            self._call(self.ptz_url, body)

    def stop(self) -> None:
        self._need_ptz()
        with self._lock:
            self._call(self.ptz_url, f"<tptz:Stop><tptz:ProfileToken>{escape(self.profile)}</tptz:ProfileToken>"
                                     "<tptz:PanTilt>true</tptz:PanTilt></tptz:Stop>")

    def refresh_presets(self) -> list[dict]:
        self._need_ptz()
        root = self._call(self.ptz_url, f"<tptz:GetPresets><tptz:ProfileToken>{escape(self.profile)}</tptz:ProfileToken>"
                                        "</tptz:GetPresets>")
        presets = []
        for p in root.findall(".//tptz:Preset", NS):
            name = p.find("tt:Name", NS)
            presets.append({"token": p.get("token"), "name": name.text if name is not None else p.get("token")})
        self.presets = presets
        return presets

    def goto_preset(self, token: str) -> None:
        self._need_ptz()
        self._call(self.ptz_url, f"<tptz:GotoPreset><tptz:ProfileToken>{escape(self.profile)}</tptz:ProfileToken>"
                                 f"<tptz:PresetToken>{escape(token)}</tptz:PresetToken></tptz:GotoPreset>")

    def set_preset(self, name: str) -> None:
        self._need_ptz()
        self._call(self.ptz_url, f"<tptz:SetPreset><tptz:ProfileToken>{escape(self.profile)}</tptz:ProfileToken>"
                                 f"<tptz:PresetName>{escape(name)}</tptz:PresetName></tptz:SetPreset>")
        self.refresh_presets()

    def home(self) -> None:
        self._need_ptz()
        self._call(self.ptz_url, f"<tptz:GotoHomePosition><tptz:ProfileToken>{escape(self.profile)}</tptz:ProfileToken>"
                                 "</tptz:GotoHomePosition>")
