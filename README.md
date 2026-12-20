# Telegram → YouTube Auto-Uploader (runs 100% on GitHub, nothing on your Mac)

Watches the public Telegram channel **@Alharam29** and uploads every new video to the YouTube
channel **UCg83onlv1P0FKMQwX6ql37g** as a separate **public** video titled exactly:

```
تلاوات الشيخ ياسر الدوسري | #قرآن #ياسر_الدوسري #الحرم_المكي
```

Everything runs on GitHub's free cloud servers ("GitHub Actions"). You only use Chrome.

---

## 0. Read this first: honest limits and risks

| Topic | What to know |
|---|---|
| **Copyright (important)** | You said you don't own the Telegram channel. Recordings of Haram recitations are usually owned by the broadcaster (e.g. Saudi Quran TV / Haramain). Re-uploading them can trigger **Content ID claims, blocks, or copyright strikes**, and 3 strikes can terminate your YouTube channel. Ask for permission, or test with a single video and watch your YouTube Studio *Content* and *Copyright* pages before leaving it on. This is your decision and your responsibility; the tool cannot judge it. |
| **Telegram account risk** | Telegram has no way to read a channel you don't administer except through a *user account*. Logging in from GitHub's servers (changing IP addresses) can occasionally make Telegram revoke that session or limit the account. **Recommended: use a secondary Telegram account** (not your main one) for this. This tool only *reads* a public channel; it never sends, joins, or deletes anything. Respecting the channel owner: if the owner enabled "Restrict saving content", the tool refuses to run. |
| **GitHub schedule is not exact** | GitHub's shortest schedule is every 5 minutes, but runs are often **delayed 5–30+ minutes** when GitHub is busy, and occasionally skipped. Videos are never lost, they're just picked up on the next run that does start. |
| **Schedule can switch itself off** | In public repos GitHub disables scheduled workflows after **60 days without repository activity**. The tool writes a tiny "heartbeat" update every 14 days to avoid this (best effort). Check the **Actions** tab once a month; if it says "disabled", click **Enable workflow**. |
| **Free usage** | GitHub Actions is **free and unlimited for public repositories** on standard runners. Each idle check takes about 30–60 seconds. |
| **YouTube quota** | Default quota is 10,000 units/day. Per Google's current documentation an upload costs about **100 units** (it was 1,600 before Dec 2025), so roughly **100 uploads/day**. Check your real numbers in Google Cloud Console → *IAM & Admin → Quotas* (search "videos.insert"). If quota runs out, the tool pauses and continues automatically after the daily reset (midnight Pacific Time). |
| **"Public immediately"** | Until 2 Nov 2026 Google forced uploads from unaudited API projects to *private*. Google's changelog says that restriction was **removed on 2 Nov 2026**, so public uploads should work with no audit. If you ever see videos locked as private anyway, Google has re-imposed it for your project and you would need its (free) compliance audit form. |
| **Videos over 15 minutes** | YouTube only accepts longer videos from channels with a **verified phone number** (YouTube Studio → Settings → Channel → Feature eligibility). |
| **What the tool skips** | GIFs, stickers, round "video notes", self-destructing media, and audio-only posts. |
| **Public logs** | Because the repo is public, the run logs are public too. They contain only message numbers and YouTube video IDs, never credentials. |

---

## 1. How it works (short)

1. Every ~5 minutes GitHub starts a fresh cloud machine and runs `python -m src.main`.
2. It logs in to Telegram with *your* session (stored in GitHub Secrets) and lists messages newer than the last one it saw.
3. Each video (an album with 5 videos = 5 separate uploads) is downloaded, uploaded to YouTube as **public** with the fixed title, then deleted from the temporary machine.
4. `data/state.json` (public IDs only) is committed back to the repository. It records every Telegram message and video file already handled, so nothing is uploaded twice.
5. Duplicate protection has three layers: the state file; the Telegram file ID (a re-posted identical file is skipped); and a marker in each video's description (`Source: https://t.me/Alharam29/<number>`) that the tool checks on YouTube before uploading, in case a run was cut off right after an upload.
6. Failures are retried on later runs (up to 5 times), then listed under `"failed"` in `data/state.json`. Quota and Telegram rate limits just pause the run.

**First run behaviour:** the tool starts from the newest message at that moment, so it uploads **new** videos only, not the channel's whole history. (Section 9 explains how to include some older ones.)

---

## 2. Create the GitHub repository (Chrome)

1. Go to <https://github.com> and sign in (or create a free account).
2. Click the **+** (top right) → **New repository**.
3. Repository name: `telegram-youtube-uploader` (any name is fine).
4. Choose **Public**.
5. Do **not** tick "Add a README". Click **Create repository**.

## 3. Upload the project files

1. Unzip `telegram-youtube-uploader.zip` by double-clicking it in Finder (this runs nothing).
2. Open the unzipped folder. Press **Cmd + Shift + .** (period) so Finder shows hidden items (`.gitignore`, `.github`).
3. In your new repository page click **uploading an existing file**.
4. Press **Cmd + A** inside the Finder folder to select everything, then **drag it all** into the Chrome upload box. Wait until every file is listed. You should see `README.md`, `requirements.txt`, `requirements-optional.txt`, `.gitignore`, and the folders `src`, `data` (may be empty/not shown) and `.github`.
5. Click **Commit changes**.

**If `.gitignore` or `.github/workflows/telegram-to-youtube.yml` did not upload** (GitHub sometimes skips hidden items): click **Add file → Create new file**, type the file name (typing `/` makes folders, e.g. `.github/workflows/telegram-to-youtube.yml`), open the original file from the unzipped folder in TextEdit, copy its text, paste it, and click **Commit changes**.

> Until you finish the secrets in section 7, automatic runs will fail with "Missing required setting". That is expected and harmless.

## 4. Get Telegram API credentials (official)

1. Open <https://my.telegram.org> and log in with the phone number of the Telegram account you want to use (a secondary account is recommended). Telegram sends a code to your Telegram app.
2. Click **API development tools**.
3. Fill in: *App title* `uploader`, *Short name* `ytuploader`, *Platform* `Other`. Leave the rest. Click **Create application**.
4. You now see **api_id** (a number) and **api_hash** (long text). Keep this page open. These are private: never post them anywhere.

## 5. Create the Telegram session safely (in Chrome, via Google Colab)

The session is a long text that lets the tool act as your Telegram account, so it must never be public. You create it inside your own private Google Colab notebook (Google's cloud, not your Mac).

1. Open <https://colab.research.google.com> → **New notebook**.
2. In the first cell paste this and press the ▶ play button:
   ```python
   !pip -q install telethon
   ```
3. Click **+ Code**, paste this, press ▶:
   ```python
   from telethon import TelegramClient
   from telethon.sessions import StringSession

   api_id = int(input("api_id: "))
   api_hash = input("api_hash: ")

   client = TelegramClient(StringSession(), api_id, api_hash)
   await client.start()          # asks for your phone number, the code Telegram sends you, and 2-step password if set
   print("\nYOUR SESSION STRING (keep private):\n")
   print(client.session.save())
   await client.disconnect()
   ```
4. Type your `api_id`, `api_hash`, phone number (with country code, e.g. `+9715...`), the login code from Telegram, and your 2-step password if you have one. **Type these only into Colab, never into a chat or website.**
5. Copy the long session string it prints and keep it for section 7.
6. **Clean up:** in Colab click **Runtime → Disconnect and delete runtime**, then **Edit → Clear all outputs**, then delete the notebook (File → Move to trash). Never use this same session anywhere else: two places using one session at once makes Telegram kill it.

## 6. Set up YouTube access (Google Cloud + OAuth)

### 6a. Create the project and enable the API
1. Open <https://console.cloud.google.com> signed in with the Google account that owns the YouTube channel.
2. Top bar project selector → **New project** → name `telegram-uploader` → **Create**, then select it.
3. Menu (☰) → **APIs & Services → Library** → search **YouTube Data API v3** → **Enable**.

### 6b. Configure the consent screen
(Google is renaming this area "Google Auth Platform"; labels may differ slightly.)
1. ☰ → **APIs & Services → OAuth consent screen** (or **Google Auth Platform → Get started**).
2. App name `Telegram Uploader`, support e-mail = yours. Audience/User type: **External**. Contact e-mail = yours. Accept the terms → **Create**.
3. **Data Access / Scopes → Add or remove scopes**: add these two (paste them in "manually add scopes" if not listed):
   - `https://www.googleapis.com/auth/youtube.upload`
   - `https://www.googleapis.com/auth/youtube.readonly`
   Save.
4. **Audience → Publish app → Confirm** so the status is **In production**.
   *Why this matters:* in "Testing" status Google expires your token after **7 days** and the automation silently stops. Because the app is only for you, Google will show an "unverified app" warning during sign-in; that is normal.

### 6c. Create the OAuth client
1. ☰ → **APIs & Services → Credentials** → **Create credentials → OAuth client ID** (or **Google Auth Platform → Clients → Create client**).
2. Application type: **Web application**. Name: `uploader`.
3. Under **Authorized redirect URIs** click **Add URI** and enter exactly:
   `https://developers.google.com/oauthplayground`
4. **Create**. Copy the **Client ID** and **Client secret** right away (Google may not show the secret again). Keep them for section 7.

### 6d. Get the refresh token with Google's OAuth Playground (official Google tool)
1. Open <https://developers.google.com/oauthplayground>.
2. Click the ⚙ gear (top right) → tick **Use your own OAuth credentials** → paste your Client ID and Client secret. Make sure *Access type* is **Offline**. Close the panel.
3. In **Step 1**, scroll to the bottom-left box **Input your own scopes** and paste (one line, space between them):
   ```
   https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly
   ```
   Click **Authorize APIs**.
4. Sign in with the Google account that owns the channel. If Google asks **which channel**, choose the one with ID `UCg83onlv1P0FKMQwX6ql37g`. On the "Google hasn't verified this app" page click **Advanced → Go to … (unsafe)** (it is your own app) and **Allow** both permissions.
5. In **Step 2** click **Exchange authorization code for tokens**. Copy the **Refresh token** value. Keep it for section 7.

You never typed your Google password anywhere except Google's own sign-in page.

## 7. Add the six secrets to GitHub

1. Open your repository → **Settings** → **Secrets and variables** → **Actions**.
2. Click **New repository secret** for each row below. *Name* must match exactly (capitals, underscores):

| Secret name | Paste this value |
|---|---|
| `TELEGRAM_API_ID` | the `api_id` number from section 4 |
| `TELEGRAM_API_HASH` | the `api_hash` from section 4 |
| `TELEGRAM_SESSION` | the long session string from section 5 |
| `YOUTUBE_CLIENT_ID` | Client ID from 6c |
| `YOUTUBE_CLIENT_SECRET` | Client secret from 6c |
| `YOUTUBE_REFRESH_TOKEN` | Refresh token from 6d |

The channel names are not secret; they are set in the workflow file (`TELEGRAM_CHANNEL`, `YOUTUBE_CHANNEL_ID`).

Recommended hardening: **Settings → Actions → General → Fork pull request workflows from outside collaborators → Require approval for all external contributors**. Don't add collaborators you don't trust. (Secrets are not exposed to forks, and this workflow only runs on schedule or when you click Run.)

## 8. Test it

1. Repository → **Actions** tab. If GitHub shows a green "I understand my workflows, go ahead and enable them" button, click it.
2. Left side: **Telegram to YouTube** → **Run workflow** (right) → *mode* **check** → **Run workflow**.
3. Wait ~1 minute, refresh, click the run, then the job. Expected: `Telegram session is valid`, `Authorised YouTube channel verified`, and `CHECK PASSED`. **Nothing is uploaded in check mode.**
4. For a real end-to-end test you can wait for the channel's next video, or run *mode* **upload** with *initial_backfill* `1` **only if** `data/state.json` doesn't exist yet (see section 9).

Common check errors are in section 11.

## 9. Turn on automatic runs and manage them

* The schedule is already in the workflow (`*/5 * * * *`), so once the check passes there's nothing to switch on. The next scheduled run starts within a few minutes to half an hour.
* **Uploading older videos:** the first real run starts at "now". To also upload some recent history: delete `data/state.json` in the repository (open it → trash-can icon → Commit), then run the workflow manually with *mode* `upload` and *initial_backfill* = how many recent *messages* to include (e.g. `20`). Keep the number small because of YouTube's daily quota.
* **Pause:** Actions → *Telegram to YouTube* → **⋯ → Disable workflow**. Re-enable the same way.
* **Change the title:** edit `VIDEO_TITLE` in `src/config.py` (pencil icon). Videos already uploaded are not changed.

## 10. See upload history and errors

* **Actions tab** → click a run → each step's log; green ✓ = fine, red ✗ = something to read. The run's **Summary** page lists videos uploaded in that run. GitHub e-mails you when a run fails.
* **`data/state.json`** in the repo: `"uploaded"` lists every Telegram message with its YouTube video ID (open `https://youtu.be/<id>`), `"pending"` are waiting/retrying, `"failed"` gave up after 5 attempts with the reason.
* To retry items under `"failed"` (after fixing the cause): Actions → **Run workflow** → mode `upload`, tick **retry_failed**.
* **YouTube Studio → Content** shows the videos themselves.

## 11. Troubleshooting

| Message | Meaning / fix |
|---|---|
| `Missing required setting X` | Secret X is missing or misspelled (section 7). |
| `Telegram session is not authorised` | Session expired or was revoked (e.g. you used it elsewhere). Repeat section 5 and update `TELEGRAM_SESSION`. |
| `Google refused the refresh token` | Token revoked, or the consent screen is still in *Testing* (section 6b step 4). Fix, then repeat 6d and update `YOUTUBE_REFRESH_TOKEN`. |
| `authorised account controls channel(s) [...] but not UCg83...` | You picked the wrong channel/account during 6d. Repeat 6d (choose the correct channel). |
| `invalid_scope` / permission errors | Both scopes in 6b/6d must be present. Redo 6d. |
| `quota/limit reached` | Normal; it resumes after the daily reset. |
| `has 'Restrict saving content'` | The channel owner forbids copying. The tool intentionally stops. |
| Run is slow with big files | Normal: the whole file is downloaded and re-uploaded. The job may take up to ~5.5 hours; later schedules queue behind it. |
| Workflow says "disabled" | 60 days of inactivity; click **Enable workflow**. |

## 12. Security design (summary)

* All six credentials live only in **GitHub Actions Secrets**, are handed to the job as environment variables, and are masked by GitHub in logs. The code also redacts them itself and never prints them.
* The repository contains no session files, tokens or passwords; `.gitignore` blocks common secret/media file types.
* Minimum permissions: the workflow can only read code and commit `data/state.json`. YouTube scopes are *upload* (cannot delete or edit videos) and *read-only* (used only to confirm the channel). **There is no code that deletes or modifies existing videos.**
* The YouTube channel ID is verified before every upload; a mismatch uploads nothing.
* Downloaded files are only passed to the YouTube upload API, never opened or executed, and are deleted right after upload.
* No third-party upload services. Libraries: Telethon (Telegram MTProto client), Google's official `google-api-python-client` / `google-auth`.
* Only one job can run at a time (`concurrency`), preventing duplicate uploads and Telegram session clashes.

### How to revoke everything

* **Google/YouTube:** <https://myaccount.google.com/permissions> → *Telegram Uploader* → **Delete all connections**. Also delete the OAuth client / project in Google Cloud Console.
* **Telegram:** Telegram app → **Settings → Devices** (or Privacy & Security → Active Sessions) → terminate the session. Optionally delete the app at my.telegram.org.
* **GitHub:** Settings → Secrets and variables → Actions → delete the six secrets, or disable the workflow, or delete the repository.

## 13. Project layout

```
.github/workflows/telegram-to-youtube.yml   schedule + job definition
src/config.py            fixed title, channel IDs, settings from environment
src/telegram_source.py   Telegram login, scanning, video filtering, download
src/youtube_uploader.py  OAuth refresh, channel check, resumable upload, error mapping
src/state.py             duplicate-proof state + commit back to GitHub
src/main.py              the run loop, logging, retries
data/state.json          created automatically (public IDs only)
requirements*.txt        dependencies;  .gitignore  secret/media blocker
```
