# TARS Mobile (experimental)

An experimental Android thin client for TARS. It is not published to any app
store, has no release signing configuration, and may change or be removed.

The app talks directly to a self-hosted TARS backend (`tars serve` or the
Docker backend). It lists the workspaces the backend manages for your API key,
lets you pick or create a session, and streams chat. It never runs tools or
edits files on the phone: turns run with backend-side tool execution, in the
backend's checkout of the selected workspace.

## Build

Open `mobile/android` in Android Studio (JDK 17), let Gradle sync, and run the
`app` configuration on a device with API 26 or newer. The build uses Android
Gradle Plugin 8.7.3 and Kotlin 2.0.21 with compile SDK 35, so it needs Gradle
8.9 or newer; there is no Gradle wrapper in the repository. With a local
Gradle:

```bash
gradle :app:assembleDebug
```

No backend URL or key is built in. On first launch, enter the HTTPS URL of your
backend and an API key it accepts (`TARS_API_KEY` or
`TARS_USER_KEYS`). The app requires HTTPS; put the backend behind a TLS reverse proxy or
tunnel to reach it from a phone.

## Optional: embed the URL and key in a private debug build

Create a repository-root `.env` (ignored by Git):

```dotenv
TARS_REMOTE_URL=https://tars.example.com
TARS_API_KEY=your-user-api-key
```

Then run:

```bash
mobile/android/install-debug.sh
```

The script (macOS only for its automatic JDK download) passes both values to
Gradle as build properties and runs `:app:installDebug`. Embedded values take
precedence over saved app settings. The API key can be recovered from the APK,
so use this only for a private debug build and never distribute it.

## Backend endpoints used

- `GET /api/workspaces` and `GET|POST /api/workspaces/{id}/sessions`
- `POST /api/sessions/select` (with `GET /api/sessions/export/{id}` as a
  fallback) for history
- `POST /api/chat` to start a turn, then `GET /api/sessions/{id}/watch` (SSE,
  resumed with `event_offset` and the progress/text/reasoning offsets) to
  stream it
- Send `clone <repository-url>` in chat to have the backend clone a repository
  into a new workspace; the backend host needs Git access to it

The app does not send `X-Tool-Execution: remote`, so the backend runs tools
itself. A session that an editor already bound to editor-side tool execution
rejects mobile turns with HTTP 409; start a new session from the app instead.
