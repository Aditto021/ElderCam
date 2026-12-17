"""FastAPI web server: dashboard pages, JSON API, live video and event WebSockets."""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import smtplib
import time
from contextlib import asynccontextmanager
from datetime import date
from urllib.parse import urlparse

import cv2
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictBool

from . import MEDIA_DIR, ROOT, STATIC_DIR, __version__
from .audio import Speaker, start_listening, stop_listening
from .auth import Accounts, LoginLimiter, SESSION_TTL
from .camera import test_connection
from .config import MASK, Settings
from .firebase_access import AccessDenied, FirebaseAccess, FirebaseUnavailable
from . import mobile_auth
from .pipeline import Engine
from .dahua import DahuaPtz
from .ptz import connect_camera_ptz, discover
from .store import Store
from .tunnel import Tunnel

log = logging.getLogger("eldercam.server")
COOKIE = "eldercam_session"
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
LAN_NETWORKS = tuple(ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
PUBLIC_ASSETS = {"demo.js", "styles.css", "motion.mp4", "eldercam-living-room.webp", "icon.svg"}


class CodeRequest(BaseModel):
    email: str = Field(max_length=254)


class CodeVerification(BaseModel):
    challenge: str = Field(pattern=r"^[A-Za-z0-9_-]{32}$")
    code: str = Field(pattern=r"^[0-9]{6}$")


class CameraLight(BaseModel):
    enabled: StrictBool


def own_addresses() -> set[str]:
    """This computer's own IP addresses: a request from one of them was made on this laptop."""
    import socket
    addrs = set(LOOPBACK)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            addrs.add(info[4][0].split("%")[0])
    except OSError:
        pass
    return addrs


def create_app(settings: Settings | None = None, store: Store | None = None, engine: Engine | None = None,
               start_engine: bool = True) -> FastAPI:
    settings = settings or Settings()
    store = store or Store()
    accounts = Accounts(settings, store)
    firebase = FirebaseAccess(settings.get("auth.firebase"))
    mobile = mobile_auth.MobileAccess(settings, store)
    engine = engine or Engine(settings, store)
    limiter = LoginLimiter()
    settings_lock = asyncio.Lock()
    speaker_lock = asyncio.Lock()
    listeners = asyncio.Semaphore(3)
    wifi_alarm_test = 0
    port = int(settings.get("server.port"))
    tunnel = Tunnel(settings, port, on_url=lambda url: engine.notifier.send_text(
        f"\U0001F310 ElderCam remote dashboard is online:\n{url}"))

    def has_login() -> bool:
        return firebase.enabled or accounts.has_users()

    def tunnel_allowed() -> bool:
        return has_login() or bool(settings.get("auth.mobile.enabled") and settings.get("auth.mobile.approved"))

    @asynccontextmanager
    async def lifespan(app):
        watchdog = None
        if start_engine:
            engine.start()
            tunnel.apply(allowed=tunnel_allowed())

            async def keep_tunnel_up():
                # Restart the internet tunnel if cloudflared exits (network drop, laptop wake-up...).
                while True:
                    await asyncio.sleep(30)
                    await asyncio.to_thread(tunnel.apply, tunnel_allowed())

            watchdog = asyncio.create_task(keep_tunnel_up())
        yield
        if watchdog:
            watchdog.cancel()
        tunnel.stop()
        if start_engine:
            engine.stop()

    app = FastAPI(title="ElderCam", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.engine, app.state.settings, app.state.store, app.state.accounts = engine, settings, store, accounts
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    # ------------------------------------------------------------------ helpers
    def is_local(request) -> bool:
        """True only for requests made on this laptop itself (not via the tunnel, which also connects locally)."""
        h = request.headers
        if h.get("cf-connecting-ip") or h.get("x-forwarded-for") or h.get("cf-ray"):
            return False
        return bool(request.client) and request.client.host in own_addresses()

    def is_lan(request) -> bool:
        if not request.client or any(request.headers.get(name) for name in (
                "cf-connecting-ip", "x-forwarded-for", "cf-ray", "forwarded")):
            return False
        try:
            address = ipaddress.ip_address(request.client.host.split("%")[0])
        except ValueError:
            return False
        return (address.is_loopback or address.is_link_local or
                any(address in network for network in LAN_NETWORKS))

    def current_identity(request) -> tuple[str, str] | None:
        if mobile_auth.COOKIE in request.cookies:
            return mobile.session(request.cookies[mobile_auth.COOKIE]) if mobile_transport(request) else None
        token = request.cookies.get(COOKIE)
        if firebase.enabled:
            session = firebase.session(token)
            return (session.email, session.role) if session else None
        user = accounts.session_user(token)
        role = accounts.role(user) if user else None
        return (user, role) if user and role else None

    def require(request: Request, role: str = "viewer") -> str:
        identity = current_identity(request)
        if not identity:
            raise HTTPException(401, "Please log in")
        user, actual_role = identity
        if role == "admin" and actual_role != "admin":
            raise HTTPException(403, "Admin account required")
        return user

    def same_origin(origin: str | None, host: str | None) -> bool:
        return not origin or urlparse(origin).netloc == host

    @app.middleware("http")
    async def security(request: Request, call_next):
        # Block cross-site requests that try to change things (CSRF).
        if request.method in ("POST", "PUT", "DELETE") and not same_origin(
                request.headers.get("origin"), request.headers.get("host")):
            return JSONResponse({"detail": "Cross-site request blocked"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(self), geolocation=()"
        return response

    def page(name: str) -> HTMLResponse:
        return HTMLResponse((STATIC_DIR / name).read_text(encoding="utf-8"),
                            headers={"Cache-Control": "no-store"})

    def mobile_transport(request) -> bool:
        if request.url.scheme in ("https", "wss"):
            return True
        return bool(settings.get("auth.mobile.allow_loopback_http") and request.url.hostname in LOOPBACK
                    and request.client and request.client.host in LOOPBACK and is_local(request))

    def mobile_response(**data) -> JSONResponse:
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    def require_mobile_transport(request: Request) -> None:
        if not settings.get("auth.mobile.enabled"):
            raise HTTPException(503, "Mobile sign-in is not enabled on this ElderCam service.")
        if not mobile_transport(request):
            raise HTTPException(403, "Open ElderCam over HTTPS to sign in.")

    @app.get("/mobile")
    def mobile_page():
        response = page("mobile.html")
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; connect-src 'self' wss: ws:; media-src 'self'; "
            "frame-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
        )
        return response

    @app.get("/mobile/dashboard")
    def mobile_dashboard(request: Request):
        if not mobile_transport(request) or not mobile.session(request.cookies.get(mobile_auth.COOKIE)):
            return RedirectResponse("/mobile", headers={"Cache-Control": "no-store"})
        return page("index.html")

    @app.get("/api/mobile/session")
    def mobile_session(request: Request):
        require_mobile_transport(request)
        identity = mobile.session(request.cookies.get(mobile_auth.COOKIE))
        if not identity:
            raise HTTPException(401, "Sign in with your email.", headers={"Cache-Control": "no-store"})
        return mobile_response(email=identity[0], role=identity[1])

    @app.post("/api/mobile/request-code")
    def request_mobile_code(body: CodeRequest, request: Request, tasks: BackgroundTasks):
        require_mobile_transport(request)
        email = mobile_auth.normalize_email(body.email)
        if not email:
            raise HTTPException(422, "Enter a valid email address.")
        cfg = settings.get("alerts.email")
        if not cfg["smtp_host"] or not (cfg["sender"] or cfg["username"]):
            raise HTTPException(503, "Sign-in email is temporarily unavailable. Contact your ElderCam administrator.")
        client = request.client.host if request.client else "unknown"
        result = mobile.start(email, client)
        if result is None:
            raise HTTPException(429, "Too many requests. Try again in a few minutes.")
        challenge, code = result
        reference = challenge[:6].upper()

        def deliver() -> None:
            try:
                mobile_auth.send_sign_in_code(cfg, email, code, reference)
            except (OSError, smtplib.SMTPException, ValueError) as exc:
                mobile.discard(challenge)
                log.warning("Mobile sign-in email could not be sent (%s)", type(exc).__name__)

        if code is not None:
            tasks.add_task(deliver)
        return mobile_response(challenge=challenge, reference=reference, resendIn=mobile_auth.RESEND_SECONDS)

    @app.post("/api/mobile/verify-code")
    def verify_mobile_code(body: CodeVerification, request: Request):
        require_mobile_transport(request)
        email = mobile.verify(body.challenge, body.code)
        if not email:
            raise HTTPException(401, "This code is incorrect or expired. Check the email or request a new code.",
                                headers={"Cache-Control": "no-store"})
        token = mobile.new_session(email, request.cookies.get(mobile_auth.COOKIE))
        response = mobile_response(ok=True)
        response.set_cookie(mobile_auth.COOKIE, token, max_age=mobile_auth.SESSION_TTL, httponly=True,
                            secure=request.url.scheme == "https", samesite="strict")
        return response

    @app.post("/api/mobile/logout")
    def mobile_logout(request: Request):
        if token := request.cookies.get(mobile_auth.COOKIE):
            mobile.logout(token)
        response = mobile_response(ok=True)
        response.delete_cookie(mobile_auth.COOKIE, httponly=True, secure=request.url.scheme == "https", samesite="strict")
        return response

    # ------------------------------------------------------------------ pages & auth
    @app.get("/")
    def welcome():
        return FileResponse(ROOT / "web" / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/dashboard")
    def dashboard(request: Request):
        if not has_login():
            return RedirectResponse("/setup")
        if not current_identity(request):
            return RedirectResponse("/login")
        return page("index.html")

    @app.get("/connect")
    def connect_page(request: Request):
        if not has_login():
            return RedirectResponse("/setup")
        identity = current_identity(request)
        if not identity:
            return RedirectResponse("/login?next=connect")
        if identity[1] != "admin":
            return RedirectResponse("/dashboard#live")
        return page("connect.html")

    @app.get("/login")
    def login_page(request: Request):
        if not has_login():
            return RedirectResponse("/setup")
        return page("login.html")

    @app.get("/setup")
    def setup_page(request: Request):
        if has_login():
            return RedirectResponse("/login")
        if not is_local(request):
            return HTMLResponse("<h1>ElderCam setup</h1><p>Open <b>http://localhost:%d</b> on the ElderCam "
                                "computer itself to create the first account.</p>" % port, status_code=403)
        return page("setup.html")

    @app.post("/api/setup")
    async def setup(request: Request):
        if has_login() or not is_local(request):
            raise HTTPException(403, "Setup is only available on the ElderCam computer before any account exists")
        body = await request.json()
        try:
            accounts.create(body.get("username", ""), body.get("password", ""), "admin")
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return login_response(body["username"], request)

    def secure_transport(request: Request) -> bool:
        return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https" \
            or bool(request.headers.get("cf-ray"))

    def session_response(token: str, request: Request, max_age: int, **result) -> JSONResponse:
        resp = JSONResponse({"ok": True, **result}, headers={"Cache-Control": "no-store"})
        resp.set_cookie(COOKIE, token, max_age=max_age, httponly=True, samesite="lax",
                        secure=firebase.enabled or secure_transport(request))
        return resp

    def login_response(username: str, request: Request) -> JSONResponse:
        return session_response(accounts.new_session(username), request, SESSION_TTL)

    @app.get("/api/auth/config")
    def auth_config():
        return JSONResponse({"googleOnly": firebase.enabled,
                             "firebase": firebase.web_config if firebase.ready else None},
                            headers={"Cache-Control": "no-store"})

    @app.post("/api/auth/google")
    async def google_login(request: Request):
        if not firebase.enabled:
            raise HTTPException(404, "Google sign-in is disabled.")
        if not secure_transport(request) and request.url.hostname not in LOOPBACK:
            raise HTTPException(403, "Google sign-in requires HTTPS.")
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "Please sign in with Google.")
        key = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")
        if limiter.blocked(key):
            raise HTTPException(429, "Too many failed attempts. Try again in 5 minutes.")
        previous = request.cookies.get(COOKIE)
        try:
            identity = await asyncio.to_thread(firebase.authorize, token)
        except AccessDenied as exc:
            limiter.fail(key)
            if previous:
                firebase.logout(previous)
            raise HTTPException(403, str(exc)) from exc
        except FirebaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        remaining = identity.expires - int(time.time())
        if remaining <= 0:
            raise HTTPException(401, "Google sign-in expired. Please try again.")
        limiter.clear(key)
        return session_response(firebase.new_session(identity, previous), request, remaining,
                                role=identity.role, expiresIn=remaining)

    @app.post("/api/login")
    async def login(request: Request):
        if firebase.enabled:
            raise HTTPException(403, "Use Continue with Google.")
        key = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")
        if limiter.blocked(key):
            raise HTTPException(429, "Too many failed attempts. Try again in 5 minutes.")
        body = await request.json()
        username, password = body.get("username", ""), body.get("password", "")
        if not accounts.check(username, password):
            limiter.fail(key)
            await asyncio.sleep(1)
            raise HTTPException(401, "Wrong username or password")
        limiter.clear(key)
        return login_response(username.strip().lower(), request)

    @app.post("/api/logout")
    def logout(request: Request):
        token = request.cookies.get(COOKIE)
        if token:
            if firebase.enabled:
                firebase.logout(token)
            else:
                store.delete_session(token)
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE)
        if mobile_token := request.cookies.get(mobile_auth.COOKIE):
            mobile.logout(mobile_token)
            resp.delete_cookie(mobile_auth.COOKIE, httponly=True, secure=request.url.scheme == "https", samesite="strict")
        return resp

    @app.get("/api/me")
    def me(request: Request):
        identity = current_identity(request)
        if not identity:
            raise HTTPException(401, "Please log in")
        user, role = identity
        mobile_session = mobile_auth.COOKIE in request.cookies
        return {"username": user, "role": role, "version": __version__,
                "google": firebase.enabled and not mobile_session, "mobile": mobile_session}

    # ------------------------------------------------------------------ status & events
    @app.get("/api/status")
    def status(request: Request):
        require(request)
        return {**engine.status(), "remote": tunnel.status()}

    @app.get("/api/events")
    def events(request: Request, day: str | None = None, severity: str | None = None, type: str | None = None,
               status: str | None = None, limit: int = 50, offset: int = 0):
        require(request)
        return store.list_events(day, severity, type, status, min(limit, 200), offset)

    @app.get("/api/events/{event_id}")
    def event(request: Request, event_id: int):
        require(request)
        ev = store.get_event(event_id)
        if not ev:
            raise HTTPException(404, "Event not found")
        return ev

    @app.post("/api/events/{event_id}/ack")
    async def ack(request: Request, event_id: int):
        user = require(request)
        body = await request.json() if request.headers.get("content-length", "0") != "0" else {}
        msg = engine.acknowledge(event_id, user, bool(body.get("false_alarm")))
        return {"ok": True, "message": msg}

    @app.post("/api/events/{event_id}/notes")
    async def notes(request: Request, event_id: int):
        require(request)
        body = await request.json()
        store.update_event(event_id, notes=str(body.get("notes", ""))[:1000])
        return {"ok": True}

    @app.post("/api/test-alarm")
    def test_alarm(request: Request):
        user = require(request, "admin")
        ev = engine.raise_event("manual_test", "Test alarm", f"Test alarm started by {user}. "
                                "Press 'I'm handling it' to stop the escalation.", "critical")
        return {"ok": bool(ev), "event": ev}

    @app.post("/api/wifi-alarm-test")
    def test_wifi_alarm(request: Request):
        nonlocal wifi_alarm_test
        require(request, "admin")
        if not is_lan(request):
            raise HTTPException(403, "Open the local dashboard to send a Wi-Fi test alarm.")
        wifi_alarm_test += 1
        return {"ok": True}

    @app.get("/media/{path:path}")
    def media(request: Request, path: str):
        require(request)
        target = (MEDIA_DIR / path).resolve()
        if not target.is_relative_to(MEDIA_DIR.resolve()) or not target.is_file():
            raise HTTPException(404, "Not found")
        return FileResponse(target, headers={"Cache-Control": "private, no-store"})

    @app.get("/api/snapshot.jpg")
    def snapshot(request: Request, raw: bool = False):
        require(request, "admin" if raw else "viewer")
        if raw and engine.raw_frame is not None:
            ok, buf = cv2.imencode(".jpg", engine.raw_frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
            return Response(buf.tobytes(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
        if not engine.live_jpeg:
            raise HTTPException(503, "No video yet")
        return Response(engine.live_jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------------ reports
    @app.get("/api/report")
    def report(request: Request, day: str | None = None):
        require(request)
        return store.daily_report(day or date.today().isoformat())

    @app.get("/api/report/range")
    def report_range(request: Request, days: int = 7):
        require(request)
        return store.range_report(max(1, min(days, 60)))

    # ------------------------------------------------------------------ settings
    @app.get("/api/settings")
    def get_settings(request: Request):
        require(request, "admin")
        return settings.public()

    @app.put("/api/settings")
    async def put_settings(request: Request):
        require(request, "admin")
        body = await request.json()
        body.pop("server", None)  # port/host changes need a restart; edit data/settings.json
        async with settings_lock:
            settings.update(body)
            await asyncio.to_thread(engine.settings_changed)
            await asyncio.to_thread(tunnel.apply, allowed=tunnel_allowed())
        return settings.public()

    @app.post("/api/camera/test")
    async def camera_test(request: Request):
        require(request, "admin")
        cam = {**settings.get("camera"), **(await request.json())}
        if cam.get("password") == MASK:
            cam["password"] = settings.get("camera.password")
        return await asyncio.to_thread(test_connection, cam)

    @app.post("/api/camera/connect")
    async def camera_connect(request: Request):
        require(request, "admin")
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "Invalid camera settings.") from exc
        if not isinstance(body, dict):
            raise HTTPException(400, "Invalid camera settings.")
        host, username, password = body.get("host"), body.get("username"), body.get("password")
        if (not isinstance(host, str) or not 0 < len(host) <= 253
                or not all(c.isascii() and (c.isalnum() or c in ".-") for c in host)
                or not isinstance(username, str) or not 0 < len(username) <= 128
                or not isinstance(password, str) or not 0 < len(password) <= 512 or password == MASK):
            raise HTTPException(400, "Enter the camera address, username, and device password.")
        changes = {"source": "rtsp", "host": host, "username": username, "password": password, "rtsp_url": ""}
        async with settings_lock:
            original = settings.get("camera")
            if (host, username) != (original["host"], original["username"]):
                changes.update(onvif_username="", onvif_password="")
            candidate = {**original, **changes}
            probe = await asyncio.to_thread(test_connection, candidate)
            if not probe["ok"]:
                raise HTTPException(422, probe["error"])
            require(request, "admin")
            settings.update({"camera": changes})
            try:
                await asyncio.to_thread(engine.settings_changed)
            except Exception:
                settings.update({"camera": original})
                await asyncio.to_thread(engine.settings_changed)
                raise
        return {"ok": True}

    @app.post("/api/camera/discover")
    async def camera_discover(request: Request):
        require(request, "admin")
        return await asyncio.to_thread(discover)

    @app.post("/api/camera/ptz-test")
    async def camera_ptz_test(request: Request):
        require(request, "admin")
        saved = settings.get("camera")
        cam = {**saved, **(await request.json())}
        for key in ("password", "onvif_password"):
            if cam.get(key) == MASK:
                cam[key] = saved[key]
        if not (cam.get("onvif_password") or cam.get("password")):
            return {"ok": False, "error": "Enter the camera's ONVIF password or its device password."}
        controller = None
        try:
            controller, info = await asyncio.to_thread(connect_camera_ptz, cam)
        except (OSError, RuntimeError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            if isinstance(controller, DahuaPtz):
                await asyncio.to_thread(controller.close)
        return {"ok": info["ptz"], "transport": info.get("transport", "ONVIF"),
                "error": "Camera did not report pan/tilt support." if not info["ptz"] else ""}

    @app.get("/api/audio/listen")
    async def listen(request: Request):
        require(request, "admin")
        allowed = stream_validation(request, "admin")
        if listeners.locked():
            raise HTTPException(429, "All camera audio connections are in use.")
        await listeners.acquire()
        proc = None
        try:
            proc = start_listening(settings.get("camera"))
            first = await asyncio.wait_for(asyncio.to_thread(proc.stdout.read, 512), 8)
            if len(first) < 128:
                raise RuntimeError("No microphone audio is available from the camera's main stream.")
        except (OSError, RuntimeError, TimeoutError) as exc:
            if proc:
                await asyncio.to_thread(stop_listening, proc)
            listeners.release()
            raise HTTPException(503, str(exc) or "Camera microphone did not start in time.") from exc

        async def audio_chunks():
            try:
                if not allowed():
                    return
                yield first
                while data := await asyncio.to_thread(proc.stdout.read1, 4096):
                    if not allowed():
                        break
                    yield data
            finally:
                try:
                    await asyncio.shield(asyncio.to_thread(stop_listening, proc))
                finally:
                    listeners.release()

        return StreamingResponse(audio_chunks(), media_type="audio/mpeg",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/alerts/test/{channel}")
    async def alerts_test(request: Request, channel: str):
        require(request, "admin")
        return await asyncio.to_thread(engine.notifier.test, channel)

    @app.get("/api/telegram/pending")
    def telegram_pending(request: Request):
        require(request, "admin")
        return [{"chat_id": k, "name": v} for k, v in engine.notifier.pending_chats.items()]

    # ------------------------------------------------------------------ PTZ
    def ptz_call(fn, *args):
        try:
            return {"ok": True, "result": fn(*args)}
        except Exception as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/ptz/move")
    async def ptz_move(request: Request):
        require(request)
        b = await request.json()
        return await asyncio.to_thread(ptz_call, engine.ptz_move, float(b.get("pan", 0)), float(b.get("tilt", 0)),
                                       float(b.get("zoom", 0)))

    @app.post("/api/ptz/stop")
    async def ptz_stop(request: Request):
        require(request)
        return await asyncio.to_thread(ptz_call, engine.ptz_stop)

    @app.post("/api/ptz/follow-target")
    async def follow_target(request: Request):
        require(request, "admin")
        body = await request.json()
        track_id = body.get("track_id")
        if track_id is not None and (type(track_id) is not int or track_id < 1):
            raise HTTPException(400, "Select a visible person.")
        async with settings_lock:
            return await asyncio.to_thread(ptz_call, engine.select_follow_target, track_id)

    def dahua_control() -> DahuaPtz:
        controller = engine.ptz
        if not isinstance(controller, DahuaPtz):
            raise HTTPException(503, "The Dahua local control connection is unavailable.")
        return controller

    @app.get("/api/camera/device-options")
    async def device_options(request: Request):
        require(request, "admin")
        return await asyncio.to_thread(ptz_call, dahua_control().device_options)

    @app.get("/api/camera/light")
    async def camera_light(request: Request):
        require(request, "admin")
        controller = getattr(engine, "ptz", None)
        if not isinstance(controller, DahuaPtz):
            return {"enabled": None}
        try:
            enabled = await asyncio.to_thread(controller.light_state)
        except Exception as exc:
            log.debug("Camera light status unavailable (%s)", type(exc).__name__)
            enabled = None
        return {"enabled": enabled}

    @app.put("/api/camera/light")
    async def change_camera_light(body: CameraLight, request: Request):
        require(request, "admin")
        async with settings_lock:
            result = await asyncio.to_thread(ptz_call, dahua_control().set_light, body.enabled)
        return {"enabled": result["result"]}

    @app.put("/api/camera/device-options")
    async def set_device_option(request: Request):
        require(request, "admin")
        body = await request.json()
        name, value = body.get("name"), body.get("value")
        if not isinstance(name, str):
            raise HTTPException(400, "Select a camera option.")
        controller = dahua_control()
        async with settings_lock:
            result = await asyncio.to_thread(ptz_call, controller.set_option, name, value)
            if name == "camera_tracking" and value is True:
                settings.set("ptz.follow", False)
                await asyncio.to_thread(engine.select_follow_target, None)
            return result

    @app.post("/api/ptz/wide")
    async def wide_view(request: Request):
        require(request, "admin")
        return await asyncio.to_thread(ptz_call, dahua_control().wide_view)

    @app.post("/api/ptz/home")
    async def ptz_home(request: Request):
        require(request)
        return await asyncio.to_thread(ptz_call, engine.ptz_action, "home")

    @app.post("/api/ptz/preset/{token}")
    async def ptz_goto(request: Request, token: str):
        require(request)
        return await asyncio.to_thread(ptz_call, engine.ptz_action, "goto_preset", token)

    @app.post("/api/ptz/presets")
    async def ptz_save_preset(request: Request):
        require(request, "admin")
        name = str((await request.json()).get("name", "Preset"))[:32]
        return await asyncio.to_thread(ptz_call, engine.ptz_action, "set_preset", name)

    # ------------------------------------------------------------------ users
    def require_password_accounts(request: Request) -> None:
        if mobile_auth.COOKIE in request.cookies:
            raise HTTPException(403, "Manage approved mobile emails on the ElderCam server.")
        if firebase.enabled:
            raise HTTPException(403, "Manage Google access in Firebase.")

    @app.get("/api/users")
    def list_users(request: Request):
        require(request, "admin")
        require_password_accounts(request)
        return [{"username": u, "role": r["role"]} for u, r in accounts.users().items()]

    @app.post("/api/users")
    async def add_user(request: Request):
        require(request, "admin")
        require_password_accounts(request)
        b = await request.json()
        try:
            accounts.create(b.get("username", ""), b.get("password", ""), b.get("role", "viewer"))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        tunnel.apply(allowed=True)
        return {"ok": True}

    @app.delete("/api/users/{username}")
    def delete_user(request: Request, username: str):
        user = require(request, "admin")
        require_password_accounts(request)
        if username == user:
            raise HTTPException(400, "You cannot delete your own account")
        try:
            accounts.delete(username)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True}

    @app.post("/api/account/password")
    async def change_password(request: Request):
        user = require(request)
        require_password_accounts(request)
        b = await request.json()
        if not accounts.check(user, b.get("current", "")):
            raise HTTPException(400, "Current password is wrong")
        try:
            accounts.set_password(user, b.get("new", ""))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return login_response(user, request)

    # ------------------------------------------------------------------ websockets
    def ws_user(ws: WebSocket) -> tuple[str, str] | None:
        if not same_origin(ws.headers.get("origin"), ws.headers.get("host")):
            return None
        return current_identity(ws)

    def stream_validation(connection, role: str = "viewer"):
        using_mobile = mobile_auth.COOKIE in connection.cookies
        revalidate_at = 0.0
        permitted = True

        def allowed() -> bool:
            nonlocal revalidate_at, permitted
            if using_mobile:
                now = time.monotonic()
                if now >= revalidate_at:
                    identity = current_identity(connection)
                    permitted = identity is not None and (role == "viewer" or identity[1] == role)
                    revalidate_at = now + 1
                return permitted
            if firebase.enabled:
                identity = firebase.session(connection.cookies.get(COOKIE))
                return identity is not None and (role == "viewer" or identity.role == role)
            return True

        return allowed

    @app.websocket("/ws/audio/talk")
    async def talk(ws: WebSocket):
        user = ws_user(ws)
        if not user or user[1] != "admin":
            await ws.close(code=4401)
            return
        await ws.accept()
        allowed = stream_validation(ws, "admin")
        if speaker_lock.locked():
            await ws.send_json({"error": "The camera speaker is in use."})
            await ws.close()
            return

        async with speaker_lock:
            speaker = None
            try:
                speaker = Speaker(settings.get("camera"))
                await asyncio.to_thread(speaker.open)
                await ws.send_json({"sample_rate": speaker.sample_rate})
                next_keepalive = time.monotonic() + 15
                async with asyncio.timeout(120):
                    while True:
                        chunk = await asyncio.wait_for(ws.receive_bytes(), timeout=35)
                        if not allowed():
                            await ws.close(code=4401)
                            return
                        await asyncio.to_thread(speaker.send_pcm, chunk)
                        if time.monotonic() >= next_keepalive:
                            await asyncio.to_thread(speaker.keepalive)
                            next_keepalive = time.monotonic() + 15
            except WebSocketDisconnect:
                pass
            except (OSError, RuntimeError, ValueError, KeyError, TimeoutError) as exc:
                await ws.send_json({"error": str(exc) or "Talk session ended. Press Talk to reconnect."})
                await ws.close()
            finally:
                if speaker:
                    await asyncio.to_thread(speaker.close)

    @app.websocket("/ws/video")
    async def ws_video(ws: WebSocket):
        if not ws_user(ws):
            await ws.close(code=4401)
            return
        await ws.accept()
        allowed = stream_validation(ws)
        last = -1
        pull = ws.query_params.get("mode") == "pull"
        try:
            while True:
                if pull:
                    if await asyncio.wait_for(ws.receive_text(), timeout=10) != "next":
                        await ws.close(code=1008)
                        return
                    deadline = time.monotonic() + 1
                while True:
                    if not allowed():
                        await ws.close(code=4401)
                        return
                    seq, jpeg = engine.live_seq, engine.live_jpeg
                    if seq != last and jpeg:
                        last = seq
                        await ws.send_bytes(jpeg)
                        break
                    if pull and time.monotonic() >= deadline:
                        await ws.send_bytes(b"")
                        break
                    await asyncio.sleep(0.01)
        except TimeoutError:
            await ws.close(code=1008)
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass

    @app.websocket("/ws/events")
    async def ws_events(ws: WebSocket):
        if not ws_user(ws):
            await ws.close(code=4401)
            return
        await ws.accept()
        allowed = stream_validation(ws)
        last_seq = engine.event_seq
        last_test = wifi_alarm_test
        local_connection = is_lan(ws)
        last_status = 0.0
        try:
            while True:
                if not allowed():
                    await ws.close(code=4401)
                    return
                if local_connection and last_test != wifi_alarm_test:
                    last_test = wifi_alarm_test
                    await ws.send_json({"kind": "wifi_alarm_test", "id": last_test})
                for seq, ev in list(engine.event_feed):
                    if seq > last_seq:
                        last_seq = seq
                        await ws.send_json({"kind": "event", "event": ev})
                if time.time() - last_status >= 1.0:
                    last_status = time.time()
                    await ws.send_json({"kind": "status", "status": {**engine.status(), "remote": tunnel.status()}})
                await asyncio.sleep(0.25)
        except (WebSocketDisconnect, RuntimeError):
            pass

    @app.get("/{asset}")
    def public_asset(asset: str):
        if asset not in PUBLIC_ASSETS:
            raise HTTPException(404, "Not found")
        return FileResponse(ROOT / "web" / asset)

    return app


def _listen_sockets(host: str, port: int) -> list:
    """IPv4 plus IPv6, so http://localhost works whichever one the browser tries first."""
    import socket
    socks = []
    targets = [(socket.AF_INET, host)]
    if host in ("0.0.0.0", "127.0.0.1", "localhost") and socket.has_ipv6:
        targets.append((socket.AF_INET6, "::" if host == "0.0.0.0" else "::1"))
    for family, addr in targets:
        s = socket.socket(family, socket.SOCK_STREAM)
        try:
            if family == socket.AF_INET6:
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            s.bind((addr, port))
            s.listen(128)
            s.set_inheritable(True)
            socks.append(s)
        except OSError as exc:
            s.close()
            if family == socket.AF_INET:
                raise SystemExit(f"ElderCam: port {port} is already in use ({exc}). "
                                 "Is ElderCam already running? Close the other window first.")
    return socks


def run() -> None:
    import uvicorn
    settings = Settings()
    host, port = settings.get("server.host"), int(settings.get("server.port"))
    sockets = _listen_sockets(host, port)
    from .service import keep_awake
    keep_awake()  # monitoring must not stop because the laptop went to sleep
    log.info("ElderCam dashboard: http://localhost:%d", port)
    server = uvicorn.Server(uvicorn.Config(create_app(settings), log_level="warning", ws_per_message_deflate=False))
    server.run(sockets=sockets)
