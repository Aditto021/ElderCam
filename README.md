# ElderCam

ElderCam watches over an elderly person at home using an ordinary Wi-Fi camera and a laptop.
A YOLO pose model finds people and their body posture in the video. ElderCam uses that to detect
**falls**, a person **lying on the floor**, a **help gesture**, **inactivity**, **getting out of bed at
night** and more. It then alerts family on a **web dashboard**, by **Telegram**, by **email**, and,
if nobody responds within 2 minutes, by **phone call**.

Everything runs on the laptop in the home. Video is processed locally and never uploaded. Family can
open the dashboard from anywhere through a password-protected, encrypted Cloudflare Tunnel.

```
Dahua HERO H5AS ──Wi-Fi (RTSP video, ONVIF pan/tilt)──▶ Laptop: ElderCam
                                                         ├─ YOLO26 pose AI (Intel GPU, OpenVINO)
                                                         ├─ fall / activity analysis
                                                         ├─ events, clips, reports (SQLite)
                                                         └─ dashboard :8000 ──▶ home Wi-Fi
                                                                         └──▶ Cloudflare Tunnel ──▶ family anywhere
                                         alerts ──▶ Telegram · Email · Phone call (escalation)
```

## Features

The [ElderCam mobile app](mobile/README.md) gives approved carers email-code sign-in, Live, fall alerts, activity history, and camera controls on Android and iOS. It connects to the same ElderCam service and YOLO pose model as the dashboard.

| Area | What it does |
|---|---|
| Live view | Annotated video with skeletons and posture (standing / sitting / lying); privacy modes (blur people, skeleton only) |
| Fall detection | Fast drop from standing to lying, outside a bed or sofa zone, confirmed after 2 s. Also catches a person who drops and disappears behind furniture |
| On the floor | Lying outside a bed/sofa zone for 20 s raises an emergency, even if the fall itself was not seen |
| Help gesture | Both hands held above the head for 3 s raises an emergency |
| Escalation | Emergencies go to the dashboard (alarm sound and pop-up), Telegram (with photo and "I'm handling it" button) and email. If nobody responds in 120 s: phone call (CallMeBot or Twilio) |
| Zones | Draw bed, sofa, door and danger areas on the picture: resting in bed is not a fall; getting out of bed or going to the door at night alerts; danger areas alert any time |
| Inactivity & absence | No movement for 60 min (outside bed); nobody seen for X hours during the day (optional) |
| Visitors | Logs when two or more people are in the room |
| Camera health | Alerts if the camera goes offline for more than a minute |
| Events | Snapshot and 16 s video clip (8 s before, 8 s after) for each warning or emergency; notes; false-alarm marking |
| Reports | Daily and 7-day charts of time standing, sitting, lying and in bed, plus first and last activity; daily Telegram summary |
| Pan/tilt | Move the camera from the dashboard, save positions, optional auto-follow |
| Accounts | Admin and viewer (family) accounts, rate-limited login, cross-site request protection |

### How accurate is it?

Tested on 25 clips from the public [UR Fall Detection dataset](http://fenix.ur.edu.pl/~mkepski/ds/uf.html):

* **13 of 13 falls raised an alert**: 9 within about 5 seconds (fall detected), 4 within about 30 seconds (person on the floor)
* **0 of 12 everyday activities** (walking, sitting, picking things up, lying down on a bed) raised a false alarm

That is a small test set filmed in a different room. Before relying on it, test in the real room:
draw the bed and sofa zones, then act out a few safe "falls" onto a mattress. ElderCam supports
carers; it does not replace them, and it cannot see what the camera cannot see.

## Install (Windows)

Requires Python 3.14 and about 2 GB of disk space. Open PowerShell in the project folder:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install torch==2.15.0 torchvision==0.29.2 --index-url https://download.pytorch.org/whl/cpu
.venv\Scripts\python -m pip install -r requirements.txt
```

The first start downloads the YOLO26 pose model (about 7 MB), converts it for Intel hardware, and
prepares the graphics chip. That takes 1–2 minutes once; later starts take a few seconds.

## Run

Double-click **`start_eldercam.bat`**, or run `.venv\Scripts\python -m eldercam`.

1. On this laptop, open **http://localhost:8000** and create the admin account. For safety, the first account can only be created on the laptop itself.
2. **Settings > Camera**: enter the camera's device password, press **Test connection**, then **Save settings**.
3. **Zones**: draw the bed (and sofa) first, then any doors or danger areas. Save.
4. **Settings > Telegram / Email / Emergency phone call**: set up at least one alert channel and press **Send test**.
5. **Live > Send test alarm** checks the whole chain, including the escalation countdown.
6. **Settings > Accounts**: add family members as viewers.

For local development, other devices on the same Wi-Fi can open `http://<laptop-IP>:8000`.

**Page does not open?** ElderCam must be running: keep the black `start_eldercam.bat` window open.
The page works right away; the AI takes about 40 s more to load. If the window says
`missing package`, you started it with the wrong Python: use `start_eldercam.bat`. If it says
`port 8000 is already in use`, ElderCam is already running in another window.

**Forgot the login, or want to start over?** Close ElderCam and double-click **`reset_eldercam.bat`**:
choose *1* to delete only the accounts (then create a new admin at http://localhost:8000), or *2* to
reset everything.

## The camera (Dahua HERO H5AS)

Use **Settings > Camera > Find cameras on Wi-Fi** to get the camera's current IP address. It reports
itself over ONVIF as "Dahua DH-H5AS". ElderCam reads video over RTSP (port 554) and controls pan/tilt over ONVIF
(port 80), using the device username (`admin`) and password. DMSS keeps working at the same time.

* **Device password**: in DMSS, open the camera's settings, then *Device Details* or *Modify Device Password*.
  If it is unknown, reset the camera (hold the reset button about 10 s), add it in DMSS again, and
  set a new password during setup. Dahua locks logins for a while after about 5 wrong passwords.
* **Keep the IP fixed**: reserve the camera's current IP in the router (DHCP reservation).
  If the IP changes, use **Settings > Camera > Find cameras on Wi-Fi**.
* **Placement**: mount it high in a corner, with the floor and the bed in view. Falls behind
  furniture are only partly visible.
* **Stream**: the main stream is selected on a fresh setup. **Live > Resolution** switches
  between the camera's streams and shows their actual sizes. Set the Dahua main stream to
  **2880 × 1620** in its encoding settings to use 3K. **Full screen** fits the whole frame.
* **Pan and tilt**: Dahua Hero cameras use Dahua local control on TCP 37777 with the existing
  camera device login. Other cameras can use ONVIF with the optional credentials under
  **Settings > Camera**. **Device controls** shows settings that the connected Dahua reports,
  including stream resolution, night vision, the privacy shutter, detection and audio.
  Click a person's box in Live to follow that person. If they leave the picture, tracking waits
  for that target or a new selection. **Clear target** resumes automatic selection of a sole person.
* **Two-way audio**: in Live, **Listen** plays the camera microphone and **Talk** sends your browser
  microphone to the camera speaker. These controls require an admin; Talk works on localhost or
  HTTPS. Audio stops when you leave Live, and ElderCam does not add it to recordings.

To test a fall alarm on the home network, open the local ElderCam address on each phone, sign in
and tap **Enable alarms**. Leave each dashboard open and press **Test Wi-Fi alarm** in the admin
dashboard. This test sends only a temporary browser alarm to connected local dashboards. Use a
recorded fall clip to verify detection timing.

Keep the Dahua on its wall power adapter when using the Wi-Fi stream. If you also have a camera
that Windows recognizes as a USB webcam, choose **USB with Wi-Fi fallback** in Camera settings,
set the webcam index and the Wi-Fi camera details, and test both before saving. ElderCam starts
with the USB feed when available, then keeps using the Wi-Fi feed after USB video is lost.
Both feeds use the same YOLO model and zone coordinates. Check which view each camera covers
before relying on zones when switching sources.

## Alerts set-up

* **Telegram (recommended, free)**: in Telegram, message `@BotFather`, send `/newbot`, and paste the token
  into Settings. Each family member opens the bot and presses *Start*; then use **Find chats** to add
  their IDs. Family can reply `/status`, `/snapshot`, `/ack` or `/report`.
* **Email**: for Gmail, turn on 2-step verification and create an *App password* to use here.
* **Phone call**:
  * *CallMeBot* (free): each carer sends `/start` to `@CallMeBot_txtbot` once and enters their `@username`. They get a Telegram voice call.
  * *Twilio* (paid): calls any phone number. Enter the account SID, auth token and numbers.

## Remote access (from anywhere)

ElderCam uses a [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/):
encrypted HTTPS with no router changes and no open ports.

1. Install cloudflared: `winget install --id Cloudflare.cloudflared`
2. **Settings > Remote access**: tick *Allow access from the internet* and save.
   * Without a token you get a free random `https://….trycloudflare.com` address. ElderCam sends it
     to Telegram each time it starts.
   * For a permanent address such as `app.eldercam.live`, add the domain to a free Cloudflare account
     (change the nameservers at Hostinger to Cloudflare's), create a tunnel under *Zero Trust > Networks >
     Tunnels* pointing to `http://localhost:8000`, and paste its token into Settings.

Every remote visitor must sign in. Use strong passwords.

### Google sign-in and approved camera users

1. In an ElderCam Firebase project, register a Web app, enable **Authentication → Google**, and add the dashboard's HTTPS hostname in **Authorized domains**.
2. Create the default Cloud Firestore database in production mode. Publish [firestore.rules](firestore.rules) from the Firebase console, or run `firebase deploy --only firestore:rules --project YOUR_PROJECT_ID`.
3. In Firestore, create the `cameraAccess` collection. Use each approved Google email in lowercase as its document ID. Set `enabled` to the boolean `true` and `role` to `admin` for the first administrator or `viewer` for someone who only needs camera viewing and event access.
4. On the ElderCam server, merge this block into `data/settings.json` under `auth`. Copy the four values from your Firebase Web app configuration, keep the existing `auth.users` entry, then restart ElderCam.

   ```json
   "firebase": {
     "enabled": true,
     "web": {
       "apiKey": "COPY_FROM_FIREBASE",
       "authDomain": "YOUR_PROJECT_ID.firebaseapp.com",
       "projectId": "YOUR_PROJECT_ID",
       "appId": "COPY_FROM_FIREBASE"
     }
   }
   ```

5. Open the site's HTTPS address, choose **Connect a camera**, and continue with Google. When the device responds with video, ElderCam saves the connection and opens the live dashboard.

When enabled, Google sign-in replaces dashboard passwords. ElderCam verifies the token and checks the email's enabled Firestore record before it issues a session. Set `enabled` to `false` or delete the Firestore record to revoke access. A session lasts at most five minutes without a fresh approval check. Firebase stores the sign-in accounts and access list. Live frames, clips, and camera settings stay with the ElderCam service.

### Hosted deployment

Run one ElderCam instance on a Linux x86-64 or ARM64 server. The [Dockerfile](Dockerfile) packages the site, the API, and the CPU inference tools, and the [container workflow](.github/workflows/container.yml) verifies both architectures. Mount persistent volumes at `/app/data` and `/app/models`, and set `detection.device` to `cpu` in the hosted settings unless the server has a supported Intel GPU. Keep the settings file on the server volume. The container runs as user `10001`.

Point the HTTPS reverse proxy for `eldercam.live` at the ElderCam service on port `8000` and forward WebSocket upgrades, the original `Host`, and `X-Forwarded-Proto`. The welcome page loads from `/`, the camera setup from `/connect`, and the signed-in camera dashboard from `/dashboard`.

Give the server a private route to the camera before testing the connection, for example through a VPN-capable router on the camera network. Test RTSP for video and the camera's supported control port for pan, tilt, and audio where applicable.

## Keep it running

* Laptop power settings: never sleep when plugged in; keep it on the charger.
* To start ElderCam automatically at sign-in, put a shortcut to `start_eldercam.bat` in
  `shell:startup` (press Win+R, type `shell:startup`).

## Command line

```powershell
.venv\Scripts\python -m eldercam                         # start the server and dashboard
.venv\Scripts\python -m eldercam create-user NAME admin  # create an account (asks for a password)
.venv\Scripts\python -m eldercam analyze VIDEO.mp4 -v    # run fall detection on a recorded video
.venv\Scripts\python -m unittest discover -v             # run the tests
```

## Project layout

```
eldercam/
  camera.py     RTSP / file / webcam reader with auto-reconnect
  detector.py   YOLO26 pose model on OpenVINO (Intel GPU, CPU fallback)
  tracker.py    keeps each person's identity between frames
  analysis.py   posture, falls, floor, help gesture, inactivity, zones, night rules
  pipeline.py   the engine tying camera, AI, events, clips and alerts together
  alerts.py     Telegram, email, phone calls, escalation
  ptz.py        ONVIF discovery and pan/tilt
  store.py      SQLite events, activity minutes, sessions
  server.py     FastAPI dashboard, API and WebSockets
  tunnel.py     Cloudflare Tunnel for remote access
  static/       dashboard (HTML, CSS, JS)
tests/          unit tests (analysis, server security, escalation)
web/            public project website (Vercel)
data/           local settings, database, snapshots and clips (not in git)
```

## Privacy

Video stays on the laptop. Snapshots and clips are kept for 30 days by default (configurable). Alerts
send one snapshot to the chosen Telegram chats or email addresses. Use **Skeleton only** view mode
where dignity matters, and tell the person being monitored and get their consent.

## Earlier demo and website

The first prototype, `motion.py`, still reports pixel-change intervals in a video:
`.venv\Scripts\python motion.py`. The public website in `web/` deploys to Vercel with `vercel.json`
(eldercam.live). It is a static page; the live dashboard runs on the home laptop and is reached
through the tunnel.

[Original project discussion](https://chatgpt.com/share/6b017feb-1a1c-83ec-a078-b163ec1fc0e7)
