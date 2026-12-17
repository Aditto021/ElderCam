"""Alert delivery (Telegram, email, phone call) and escalation when nobody responds."""
from __future__ import annotations

import logging
import queue
import smtplib
import threading
import time
from email.message import EmailMessage
from pathlib import Path
from xml.sax.saxutils import escape

import requests

log = logging.getLogger("eldercam.alerts")
TELEGRAM = "https://api.telegram.org/bot{token}/{method}"
ICONS = {"critical": "\U0001F6A8", "warning": "⚠️", "info": "ℹ️"}


class Notifier:
    """Sends messages in a background thread so detection never waits on the network."""

    def __init__(self, settings, on_ack=None, on_command=None):
        self.settings = settings            # config.Settings
        self.on_ack = on_ack                # callback(event_id, who)
        self.on_command = on_command        # callback(command, chat_id) -> (text, photo_bytes|None)
        self.queue: queue.Queue = queue.Queue()
        self.pending_chats: dict[str, str] = {}
        self.last_errors: dict[str, str] = {}
        self._stop = threading.Event()
        threading.Thread(target=self._worker, name="alerts", daemon=True).start()
        threading.Thread(target=self._telegram_poll, name="telegram", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _cfg(self, name: str) -> dict:
        return self.settings.get(f"alerts.{name}")

    # ------------------------------------------------------------------ public API
    def notify(self, event: dict, snapshot: Path | None = None, channels=("telegram", "email")) -> None:
        self.queue.put(("event", event, snapshot, channels))

    def send_text(self, text: str) -> None:
        self.queue.put(("text", text, None, ("telegram",)))

    def call(self, event: dict) -> None:
        self.queue.put(("call", event, None, ("call",)))

    def test(self, channel: str) -> dict:
        """Send a test synchronously so the Settings page can show the result."""
        event = {"id": 0, "type": "manual_test", "severity": "critical", "title": "ElderCam test alert",
                 "message": "This is a test. If you received it, alerts are working.", "ts": time.time()}
        try:
            if channel == "telegram":
                self._telegram_event(event, None, buttons=False)
            elif channel == "email":
                self._email(event, None)
            elif channel == "call":
                self._call(event)
            else:
                return {"ok": False, "error": "Unknown channel"}
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ------------------------------------------------------------------ worker
    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                kind, payload, snapshot, channels = self.queue.get(timeout=1)
            except queue.Empty:
                continue
            for channel in channels:
                try:
                    if kind == "text":
                        if self._cfg("telegram")["enabled"]:
                            self._telegram_send("sendMessage", {"text": payload})
                    elif kind == "call":
                        if self._cfg("call")["enabled"]:
                            self._call(payload)
                    elif channel == "telegram" and self._cfg("telegram")["enabled"]:
                        self._telegram_event(payload, snapshot, buttons=payload["severity"] == "critical")
                    elif channel == "email" and self._cfg("email")["enabled"]:
                        self._email(payload, snapshot)
                    self.last_errors.pop(channel, None)
                except Exception as exc:
                    self.last_errors[channel] = f"{time.strftime('%H:%M')} {exc}"
                    log.warning("%s alert failed: %s", channel, exc)

    @staticmethod
    def _text(event: dict) -> str:
        when = time.strftime("%H:%M:%S", time.localtime(event.get("ts", time.time())))
        return f"{ICONS.get(event['severity'], '')} {event['title']}\n{event['message']}\nTime: {when}"

    # ------------------------------------------------------------------ Telegram
    def _telegram_send(self, method: str, data: dict, files=None, chat_ids=None) -> None:
        cfg = self._cfg("telegram")
        if not cfg["bot_token"]:
            raise RuntimeError("Telegram bot token not set")
        ids = chat_ids or cfg["chat_ids"]
        if not ids:
            raise RuntimeError("No Telegram chat IDs set")
        url = TELEGRAM.format(token=cfg["bot_token"], method=method)
        errors = []
        for chat_id in ids:
            r = requests.post(url, data={**data, "chat_id": chat_id}, files=files, timeout=20)
            if not r.ok:
                errors.append(r.json().get("description", r.text[:100]))
        if errors:
            raise RuntimeError("; ".join(errors))

    def _telegram_event(self, event: dict, snapshot: Path | None, buttons: bool) -> None:
        import json
        data = {}
        if buttons and event.get("id"):
            data["reply_markup"] = json.dumps({"inline_keyboard": [[
                {"text": "✅ I'm handling it", "callback_data": f"ack:{event['id']}"},
                {"text": "False alarm", "callback_data": f"false:{event['id']}"}]]})
        text = self._text(event)
        if event["severity"] == "critical" and event.get("id"):
            esc = self.settings.get("alerts.escalation_s")
            if self._cfg("call")["enabled"]:
                text += f"\nIf nobody responds within {esc // 60} min {esc % 60}s, ElderCam will phone you."
        if snapshot and Path(snapshot).exists():
            photo = Path(snapshot).read_bytes()
            self._telegram_send("sendPhoto", {**data, "caption": text}, files={"photo": ("snapshot.jpg", photo)})
        else:
            self._telegram_send("sendMessage", {**data, "text": text})

    def _telegram_poll(self) -> None:
        """Receives button presses and commands (/status, /snapshot, /ack) from family members."""
        offset = 0
        while not self._stop.is_set():
            cfg = self._cfg("telegram")
            if not cfg["bot_token"]:
                self._stop.wait(5)
                continue
            try:
                r = requests.get(TELEGRAM.format(token=cfg["bot_token"], method="getUpdates"),
                                 params={"offset": offset, "timeout": 25}, timeout=35)
                if not r.ok:
                    self._stop.wait(10)
                    continue
                for upd in r.json().get("result", []):
                    offset = upd["update_id"] + 1
                    self._handle_update(upd, cfg)
            except Exception:
                self._stop.wait(10)

    def _handle_update(self, upd: dict, cfg: dict) -> None:
        allowed = {str(c) for c in cfg["chat_ids"]}
        token = cfg["bot_token"]
        if "callback_query" in upd:
            cq = upd["callback_query"]
            chat_id = str(cq["message"]["chat"]["id"])
            who = cq["from"].get("first_name", "Telegram user")
            answer = "Not authorised"
            if chat_id in allowed and self.on_ack:
                action, _, eid = cq.get("data", "").partition(":")
                answer = self.on_ack(int(eid), who, action == "false")
            requests.post(TELEGRAM.format(token=token, method="answerCallbackQuery"),
                          data={"callback_query_id": cq["id"], "text": answer}, timeout=10)
            return
        msg = upd.get("message") or {}
        chat = msg.get("chat", {})
        chat_id = str(chat.get("id", ""))
        if not chat_id:
            return
        if chat_id not in allowed:
            name = chat.get("title") or " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")]))
            self.pending_chats[chat_id] = name or chat.get("username", "unknown")
            return
        text = (msg.get("text") or "").strip().lower()
        if self.on_command and text.startswith("/"):
            reply, photo = self.on_command(text.split()[0].split("@")[0], chat_id)
            if photo:
                self._telegram_send("sendPhoto", {"caption": reply}, files={"photo": ("live.jpg", photo)},
                                    chat_ids=[chat_id])
            elif reply:
                self._telegram_send("sendMessage", {"text": reply}, chat_ids=[chat_id])

    # ------------------------------------------------------------------ email
    def _email(self, event: dict, snapshot: Path | None) -> None:
        cfg = self._cfg("email")
        if not (cfg["smtp_host"] and cfg["recipients"]):
            raise RuntimeError("Email server or recipients not set")
        msg = EmailMessage()
        msg["Subject"] = f"[ElderCam] {event['title']}"
        msg["From"] = cfg["sender"] or cfg["username"]
        msg["To"] = ", ".join(cfg["recipients"])
        msg.set_content(self._text(event) + "\n\nOpen the ElderCam dashboard to see the live view and video clip.")
        if snapshot and Path(snapshot).exists():
            msg.add_attachment(Path(snapshot).read_bytes(), maintype="image", subtype="jpeg",
                               filename="snapshot.jpg")
        with smtplib.SMTP(cfg["smtp_host"], int(cfg["smtp_port"]), timeout=30) as smtp:
            smtp.starttls()
            if cfg["username"]:
                smtp.login(cfg["username"], cfg["password"])
            smtp.send_message(msg)

    # ------------------------------------------------------------------ phone call
    def _call(self, event: dict) -> None:
        cfg = self._cfg("call")
        speech = (f"Emergency alert from Elder Cam. {event['title']}. {event['message']} "
                  "Nobody has responded yet. Please check immediately.")
        if cfg["provider"] == "twilio":
            if not (cfg["twilio_sid"] and cfg["twilio_token"] and cfg["twilio_from"] and cfg["twilio_to"]):
                raise RuntimeError("Twilio settings incomplete")
            twiml = f'<Response><Say loop="3">{escape(speech)}</Say></Response>'
            for number in cfg["twilio_to"]:
                r = requests.post(f"https://api.twilio.com/2010-04-01/Accounts/{cfg['twilio_sid']}/Calls.json",
                                  data={"To": number, "From": cfg["twilio_from"], "Twiml": twiml},
                                  auth=(cfg["twilio_sid"], cfg["twilio_token"]), timeout=20)
                if not r.ok:
                    raise RuntimeError(f"Twilio: {r.json().get('message', r.text[:120])}")
        else:  # CallMeBot: free voice call through Telegram
            if not cfg["callmebot_users"]:
                raise RuntimeError("No CallMeBot Telegram usernames set")
            for user in cfg["callmebot_users"]:
                user = user if user.startswith(("@", "+")) else "@" + user
                r = requests.get("https://api.callmebot.com/start.php",
                                 params={"user": user, "text": speech, "lang": "en-GB-Standard-B", "rpt": 2},
                                 timeout=30)
                if not r.ok or "error" in r.text.lower()[:200]:
                    raise RuntimeError(f"CallMeBot: {r.text[:150]}")


class Escalation:
    """Phones carers if a critical alert is not acknowledged within the escalation time."""

    def __init__(self, settings, notifier: Notifier, store):
        self.settings, self.notifier, self.store = settings, notifier, store
        self.active: dict[int, dict] = {}
        self._lock = threading.Lock()

    def start(self, event: dict) -> None:
        with self._lock:
            delay = self.settings.get("alerts.escalation_s")
            self.active[event["id"]] = {"event": event, "deadline": time.time() + delay, "calls": 0}

    def stop(self, event_id: int | None = None) -> None:
        with self._lock:
            if event_id is None:
                self.active.clear()
            else:
                self.active.pop(event_id, None)

    def status(self) -> list[dict]:
        with self._lock:
            return [{"event_id": eid, "seconds_left": max(0, round(a["deadline"] - time.time())),
                     "calls": a["calls"]} for eid, a in self.active.items()]

    def tick(self) -> None:
        now = time.time()
        with self._lock:
            due = [a for a in self.active.values() if now >= a["deadline"]]
        for a in due:
            event = self.store.get_event(a["event"]["id"])
            if not event or event["status"] != "open":
                self.stop(a["event"]["id"])
                continue
            a["calls"] += 1
            waited = int(time.time() - event["ts"])
            if self.settings.get("alerts.call.enabled"):
                self.store.update_event(event["id"], escalated=a["calls"])
                log.warning("No response to event %s: escalating (call %d)", event["id"], a["calls"])
                self.notifier.call(event)
                self.notifier.send_text(f"\U0001F6A8 No response to '{event['title']}' after {waited}s. Calling now.")
            else:  # no phone channel configured: repeat the alert instead of pretending to call
                log.warning("No response to event %s after %ss (phone calls not configured)", event["id"], waited)
                self.notifier.send_text(f"\U0001F6A8 STILL UNANSWERED after {waited}s: {event['title']}. "
                                        f"{event['message']} Press 'I'm handling it' or reply /ack.")
            if a["calls"] >= max(1, int(self.settings.get("alerts.call_repeats"))):
                self.stop(event["id"])
            else:
                a["deadline"] = now + self.settings.get("alerts.escalation_s")
