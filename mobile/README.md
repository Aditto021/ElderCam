# ElderCam mobile

The app opens straight to Live after an approved carer verifies their email. Live shows the annotated feed, YOLO pose monitoring status, and urgent events. Alerts includes fall and floor-event filters, snapshots and clips, notes, and acknowledgement. Settings links to activity reports, pan and tilt, presets, privacy modes, camera configuration, zones, and alert channels in the full dashboard.

Administrators can use Listen, Talk, and the white camera light from Live. The light appears when a compatible Dahua camera reports its state. The app asks for microphone permission when the user taps Talk. The camera service keeps running detection and sending configured Telegram, email, or phone alerts when the app is closed. The app can play an alarm while open.

## Connect to an ElderCam service

1. Run this repository's FastAPI service and give it a stable HTTPS address that forwards `/mobile`, `/static`, `/api`, `/media` and `/ws` to that service. Preserve the `Host` header and WebSocket upgrades. Ensure the service's trusted reverse proxy sets `X-Forwarded-Proto` to `https`. The static welcome-site deployment alone cannot serve the camera app.
2. Merge `mobile` into the existing `auth` section of the service's `data/settings.json`. Use lowercase addresses and give only the carers who need camera controls the `admin` role.

   ```json
   {
     "auth": {
       "mobile": {
         "enabled": true,
         "approved": {
           "primary-carer@example.com": "admin",
           "family@example.com": "viewer"
         }
       }
     }
   }
   ```

3. Configure `alerts.email` with your SMTP host, STARTTLS port, and sender. Supply its username and password when the mail provider requires authentication. The mobile code is sent directly to the approved address, independently of the email alert toggle and recipient list. Restart the service after editing `data/settings.json`.
4. Open `https://YOUR_ELDERCAM_HOST/mobile` to check the server-side app. Request a sign-in code and match the reference shown in the app to the email. Each code is valid for five minutes and can be used once. Removing an address from `approved` and restarting the server revokes mobile access.

Check the exact hostname you plan to use in `ELDERCAM_ORIGIN`. A signed-out `GET /api/mobile/session` should return `401` once mobile access is enabled. A `503` means mobile sign-in is still disabled. A `403` with an HTTPS error means the service did not recognize the original request as HTTPS. Keep the proxy trust limited to the reverse proxy addresses. A `404` on `/mobile` means that hostname is not serving the updated FastAPI service.

## Build the apps

Use Flutter from this directory. `ELDERCAM_ORIGIN` is the exact service origin, without a path. It defaults to `https://eldercam.live`. The iOS project targets iOS 16 and later.

```powershell
flutter pub get
flutter analyze
flutter build apk --debug --dart-define=ELDERCAM_ORIGIN=https://YOUR_ELDERCAM_HOST
```

The APK is at `build/app/outputs/flutter-apk/app-debug.apk`. Configure Android release signing before distribution. On macOS, open `ios/Runner.xcworkspace` to set the iOS signing team, then build with `flutter build ipa --dart-define=ELDERCAM_ORIGIN=https://YOUR_ELDERCAM_HOST`.

For Android development against the server on the same workstation, set `auth.mobile.allow_loopback_http` to `true` in the development settings, run `adb reverse tcp:8000 tcp:8000`, then run `flutter run --dart-define=ELDERCAM_ORIGIN=http://localhost:8000`. Use a debug build with a USB-connected device or emulator. Release builds require HTTPS.

## Verify on a phone

- Request a code for an approved address and sign in. Verify that an unapproved address receives no code and that the same code cannot sign in again.
- Check that the live camera and YOLO status come from the same installation. Open a recorded fall event and verify that acknowledging it updates the dashboard and stops escalation.
- As an administrator, try Listen and Talk, deny and then allow microphone access, and verify that audio stops when leaving Live. Test both light states with the camera in view.
- Check the offline screen, reconnect after a network drop, and verify that a Viewer cannot use administrator-only camera controls.
