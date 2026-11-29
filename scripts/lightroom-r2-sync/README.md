# Lightroom → R2 outbox sync

Publish photos from Lightroom Classic straight into the Publisher's R2 image root,
without the web upload step. Edited photos replace the version already in R2, and
their stale caption sidecar is removed so the app captions the new version.

```
Lightroom Classic            Mac                         R2                        Publisher app
Published collection ─Publish─▶ ~/Pictures/r2-outbox ─rclone move─▶ <bucket>/<image root> ─▶ listing (≤30 s)
(tracks what was sent)       (queue, drains to empty)    (overwrites changed files)
```

## How it behaves

| Situation | Result |
|---|---|
| New photo published | Uploaded to the image root, local copy deleted |
| Published again, unchanged | Lightroom does not export it — nothing happens |
| Edited, re-published, still in the image root | **Overwrites** the R2 file; `<stem>.txt` caption deleted, so the next Analyze captions the new version. Thumbnail follows the new ETag |
| Edited, re-published, already published by the app (in `archive/`) | Lands in the image root as a new image and counts as unpublished (new content hash) — it **will be posted again**. Don't re-publish edits of photos already out |
| Upload fails (offline, R2 error) | File stays in the outbox; retried every 2 minutes |
| Two different photos with the same file name | The second **overwrites** the first. Unique file naming in Lightroom is mandatory |
| Photo removed from the Lightroom collection | Not deleted from R2 (add-only sync) |

## Setup

### 1. rclone

Install rclone from <https://rclone.org/downloads/> (macOS zip, put the `rclone` binary
in `~/bin`), then create a scoped R2 token: Cloudflare dashboard → R2 → Manage API
tokens → **Object Read & Write**, limited to the image bucket only. Then:

```bash
rclone config
```

New remote: name `r2`, type `s3`, provider `Cloudflare`, the token's access key + secret,
endpoint `https://<account-id>.r2.cloudflarestorage.com`. Keys stay in
`~/.config/rclone/rclone.conf` — never in the script or plist.

Check the destination is the image root (the folder the app lists, not a subfolder):

```bash
rclone lsf --files-only r2:heroku/fetlife/fetlife/ | head
```

### 2. Lightroom Classic publish service

Publish Services panel → Hard Drive → **Set Up…**

- Export To: `~/Pictures/r2-outbox`, no subfolder
- File Naming: custom, unique for life, e.g. `{Date (YYYYMMDD)}_{Original filename}`
- JPEG, quality 80–85, sRGB, long edge 2048–3000 px
- Metadata: copyright only, remove location info

Create published collections (or Smart Published Collections, e.g. keyword `shibari`
and rating ≥ 4) under it. Daily use: add photos → **Publish**.

### 3. Script and launchd agent

```bash
mkdir -p ~/bin ~/Pictures/r2-outbox
```

```bash
cp scripts/lightroom-r2-sync/r2-outbox-sync.sh ~/bin/ && chmod +x ~/bin/r2-outbox-sync.sh
```

Optional overrides in `~/.config/r2-outbox-sync.env`:

```bash
OUTBOX="$HOME/Pictures/r2-outbox"
DEST="r2:heroku/fetlife/fetlife"
```

Dry run first (uploads and deletes nothing):

```bash
DRY_RUN=1 ~/bin/r2-outbox-sync.sh
```

Install the agent (replace `YOUR_USER` in the plist first):

```bash
cp scripts/lightroom-r2-sync/com.publisher.r2-outbox-sync.plist ~/Library/LaunchAgents/
```

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.publisher.r2-outbox-sync.plist
```

Log: `~/Library/Logs/r2-outbox-sync.log`. Stop with
`launchctl bootout gui/$(id -u)/com.publisher.r2-outbox-sync`.

## Notes

- Files younger than 1 minute are skipped so a half-written export never uploads;
  expect a publish to reach the app in roughly 1–3 minutes.
- Overwrite detection is rclone's default size + modtime compare. Lightroom writes a
  fresh file on every re-publish, so a re-export always counts as changed.
- Uploads are integrity-checked (Content-MD5 on upload, ETag read back).
- The caption sidecar is deleted only after the new image left the outbox, i.e. after
  a verified upload. If a re-export is byte-identical and rclone drops the local copy
  without uploading, the caption is still deleted — the only cost is one re-analysis.
