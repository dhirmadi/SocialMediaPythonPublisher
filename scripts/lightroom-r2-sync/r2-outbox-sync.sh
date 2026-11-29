#!/bin/bash
# r2-outbox-sync.sh — move Lightroom Classic exports from a local outbox into the
# Publisher's R2 image root, overwriting edited versions and dropping their stale
# caption sidecars.
#
# Flow (one run):
#   1. Collect image files in the outbox that are older than MIN_AGE_MIN minutes
#      (so a file Lightroom is still writing is never picked up).
#   2. List the image root on R2 (root only, not archive/ keep/ reject/).
#   3. `rclone move` the collected files. rclone compares size + modtime and
#      overwrites a changed file of the same name; the local copy is deleted only
#      after a verified upload (Content-MD5 + ETag read-back).
#   4. For every file that replaced an existing image AND left the outbox (i.e. it
#      was uploaded), delete `<stem>.txt` on R2 so the app re-analyzes the new
#      version instead of reusing the old caption.
#
# Compatible with macOS /bin/bash 3.2 (no associative arrays).
# Config: environment variables below, or ~/.config/r2-outbox-sync.env.

set -u

CONFIG_FILE="${R2_SYNC_CONFIG:-$HOME/.config/r2-outbox-sync.env}"
# shellcheck source=/dev/null
[ -f "$CONFIG_FILE" ] && . "$CONFIG_FILE"

OUTBOX="${OUTBOX:-$HOME/Pictures/r2-outbox}"
# rclone remote + bucket + image root prefix. Verify before first real run.
DEST="${DEST:-r2:heroku/fetlife/fetlife}"
RCLONE="${RCLONE:-rclone}"
MIN_AGE_MIN="${MIN_AGE_MIN:-1}"
STALE_WARN_MIN="${STALE_WARN_MIN:-1440}"
DRY_RUN="${DRY_RUN:-0}"
LOCK_DIR="${LOCK_DIR:-${TMPDIR:-/tmp}/r2-outbox-sync.lock}"

log() { printf '%s %s\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "$*"; }

# --- single instance -------------------------------------------------------
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  log "another run holds $LOCK_DIR, exiting"
  exit 0
fi
WORK="$(mktemp -d "${TMPDIR:-/tmp}/r2-outbox-sync.XXXXXX")"
trap 'rm -rf "$WORK" "$LOCK_DIR"' EXIT

[ -d "$OUTBOX" ] || { log "outbox $OUTBOX missing, nothing to do"; exit 0; }
command -v "$RCLONE" >/dev/null 2>&1 || { log "ERROR: rclone not found ($RCLONE)"; exit 1; }

DEST="${DEST%/}"
DRY_FLAG=""
[ "$DRY_RUN" = "1" ] && DRY_FLAG="--dry-run"

# --- 1. candidates ----------------------------------------------------------
CANDIDATES="$WORK/candidates"
find "$OUTBOX" -maxdepth 1 -type f \
  \( -iname '*.jpg' -o -iname '*.jpeg' -o -iname '*.png' \) \
  -mmin +"$MIN_AGE_MIN" -exec basename {} \; | sort > "$CANDIDATES"

if [ ! -s "$CANDIDATES" ]; then
  exit 0
fi
log "candidates: $(wc -l < "$CANDIDATES" | tr -d ' ')"

# --- 2. what already exists in the image root ------------------------------
REMOTE="$WORK/remote"
if ! "$RCLONE" lsf --files-only "$DEST/" > "$REMOTE.raw" 2> "$WORK/lsf.err"; then
  log "ERROR: cannot list $DEST: $(tr '\n' ' ' < "$WORK/lsf.err")"
  exit 1
fi
sort "$REMOTE.raw" > "$REMOTE"
# Names present both locally and remotely: these uploads are overwrites.
OVERWRITES="$WORK/overwrites"
comm -12 "$CANDIDATES" "$REMOTE" > "$OVERWRITES"

# --- 3. upload --------------------------------------------------------------
# No --ignore-existing: a changed file of the same name replaces the old one.
# --files-from + --no-traverse: move exactly the candidate list, nothing else.
# shellcheck disable=SC2086
"$RCLONE" move "$OUTBOX" "$DEST/" \
  --files-from "$CANDIDATES" --no-traverse \
  --s3-no-check-bucket -v $DRY_FLAG
RC=$?
[ $RC -ne 0 ] && log "WARNING: rclone move exited $RC (failed files stay in the outbox and retry next run)"

# --- 4. drop stale captions of overwritten images --------------------------
while IFS= read -r name; do
  [ -n "$name" ] || continue
  if [ -e "$OUTBOX/$name" ] && [ "$DRY_RUN" != "1" ]; then
    # Still local: upload failed or rclone judged it identical. Keep the caption.
    continue
  fi
  sidecar="${name%.*}.txt"
  if grep -qxF "$sidecar" "$REMOTE"; then
    if [ "$DRY_RUN" = "1" ]; then
      log "dry-run: would replace $name and delete stale caption $sidecar"
    elif "$RCLONE" deletefile "$DEST/$sidecar" 2> "$WORK/del.err"; then
      log "replaced $name, deleted stale caption $sidecar"
    else
      log "WARNING: replaced $name but could not delete $sidecar: $(tr '\n' ' ' < "$WORK/del.err")"
    fi
  else
    log "replaced $name (no caption on R2)"
  fi
done < "$OVERWRITES"

# --- leftovers --------------------------------------------------------------
find "$OUTBOX" -maxdepth 1 -type f \
  \( -iname '*.jpg' -o -iname '*.jpeg' -o -iname '*.png' \) \
  -mmin +"$STALE_WARN_MIN" -exec basename {} \; | while IFS= read -r stale; do
  log "WARNING: $stale has been in the outbox over $STALE_WARN_MIN min — check the log above"
done

exit $RC
