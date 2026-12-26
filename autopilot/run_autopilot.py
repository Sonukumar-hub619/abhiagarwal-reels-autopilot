#!/usr/bin/env python3
"""
Google Drive -> Frame-0 Cover Embed (ffmpeg) -> Buffer Direct Upload & GraphQL Autopilot
100% Free, 24x7 PC-OFF, Zero Google OAuth, Zero External Python Packages.
"""

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "autopilot" / "state.json"
COVER_IMAGE = ROOT / "assets" / "cover.jpg"

DRIVE_FOLDER_ID = os.environ.get("DRIVE_FOLDER_ID", "1bsWV9Zu0ZzPK0rGL4oOsIhWM5K0uP0p9").strip()
BUFFER_API_KEY = os.environ["BUFFER_API_KEY"].strip()
BUFFER_ORG_ID = os.environ["BUFFER_ORG_ID"].strip()
BUFFER_CHANNEL_ID = os.environ["BUFFER_CHANNEL_ID"].strip()
MAX_POSTS_PER_WAVE = int(os.environ.get("MAX_POSTS_PER_WAVE", "9"))
GAP_MINUTES = int(os.environ.get("GAP_MINUTES", "10"))
COVER_DURATION_SEC = float(os.environ.get("COVER_DURATION_SEC", "0.15"))
DRY_RUN = os.environ.get("DRY_RUN", "false").lower() == "true"

CAPTION = (
    "Define Christmas 🎄 🎁 \n"
    "cartoon networkで毎日放送中。映画はデジタル 配でもお楽しみいただけます。blu-ray & dvdも好 評発売中。#sprinkles"
)


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"posted_ids": [], "history": []}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def buffer_graphql(query: str, variables: dict | None = None) -> dict:
    payload = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
    for attempt in range(3):
        req = urllib.request.Request(
            "https://api.buffer.com/graphql",
            data=payload,
            headers={
                "Authorization": f"Bearer {BUFFER_API_KEY}",
                "Content-Type": "application/json",
                "User-Agent": "AbhiReelsAutopilot/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if data.get("errors"):
                    raise RuntimeError(f"GraphQL errors: {data['errors']}")
                return data
        except Exception as exc:
            if attempt == 2:
                raise
            print(f"  [retry {attempt + 1}] Buffer GraphQL error: {exc}", flush=True)
            time.sleep(4 * (attempt + 1))
    raise RuntimeError("Unreachable")


def get_current_queued_count() -> int:
    q = """
    query GetQueued($input: PostsInput!) {
      posts(input: $input) {
        edges { node { id status } }
      }
    }
    """
    res = buffer_graphql(
        q,
        {"input": {"organizationId": BUFFER_ORG_ID, "filter": {"status": ["scheduled", "sending"]}}},
    )
    edges = (res.get("data", {}).get("posts", {}).get("edges") or [])
    return len(edges)


def list_public_drive_videos(folder_id: str) -> list[dict]:
    url = f"https://drive.google.com/embeddedfolderview?id={folder_id}#list"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")
    pat = re.compile(r'id="entry-([^"]+)"[\s\S]*?flip-entry-title">([^<]+\.(?:mp4|mov|m4v|MP4|MOV|M4V))<')
    out = []
    seen = set()
    for fid, name in pat.findall(html):
        if fid not in seen:
            seen.add(fid)
            out.append({"id": fid, "name": name.strip()})
    return out


def download_drive_video(file_id: str, dst: Path) -> None:
    dl_url = f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"
    for attempt in range(3):
        try:
            req = urllib.request.Request(dl_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=180) as r, open(dst, "wb") as f:
                while True:
                    chunk = r.read(1024 * 256)
                    if not chunk:
                        break
                    f.write(chunk)
            if dst.stat().st_size < 10_000:
                raise RuntimeError(f"Downloaded file too small ({dst.stat().st_size} bytes)")
            return
        except Exception as exc:
            if attempt == 2:
                raise
            print(f"  [retry {attempt + 1}] Download failed: {exc}", flush=True)
            time.sleep(5 * (attempt + 1))


def embed_frame0_cover(src_video: Path, cover_img: Path, dst_mp4: Path) -> None:
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(src_video)],
        capture_output=True,
        text=True,
    )
    has_audio = "audio" in probe.stdout
    dur = f"{COVER_DURATION_SEC:.2f}"

    if has_audio:
        fc = (
            "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30,format=yuv420p[cov];"
            "[1:v]scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=30,format=yuv420p[vid];"
            f"[2:a]atrim=duration={dur},asetpts=PTS-STARTPTS[ca];"
            "[1:a]aresample=44100,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[va];"
            "[cov][ca][vid][va]concat=n=2:v=1:a=1[outv][outa]"
        )
        cmd = [
            "ffmpeg", "-y",
            "-loop", "1", "-t", dur, "-i", str(cover_img),
            "-i", str(src_video),
            "-f", "lavfi", "-t", dur, "-i", "anullsrc=r=44100:cl=stereo",
            "-filter_complex", fc,
            "-map", "[outv]", "-map", "[outa]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
            "-movflags", "+faststart",
            str(dst_mp4),
        ]
    else:
        fc = (
            "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30,format=yuv420p[cov];"
            "[1:v]scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=30,format=yuv420p[vid];"
            "[cov][vid]concat=n=2:v=1:a=0[outv]"
        )
        cmd = [
            "ffmpeg", "-y",
            "-loop", "1", "-t", dur, "-i", str(cover_img),
            "-i", str(src_video),
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-filter_complex", fc,
            "-map", "[outv]", "-map", "2:a", "-shortest",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
            "-movflags", "+faststart",
            str(dst_mp4),
        ]

    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {res.stderr[-400:]}")
    if dst_mp4.stat().st_size > 98 * 1024 * 1024:
        raise RuntimeError(f"Rendered MP4 exceeds 98 MB ({dst_mp4.stat().st_size} bytes)")


def upload_video_to_buffer(mp4_path: Path, filename: str) -> str:
    data = mp4_path.read_bytes()
    b64 = lambda s: base64.b64encode(s.encode("utf-8")).decode("ascii")
    meta = f"filename {b64(filename)},filetype {b64('video/mp4')},organizationId {b64(BUFFER_ORG_ID)}"

    for attempt in range(3):
        try:
            req_init = urllib.request.Request(
                "https://uploads.buffer.com/uploads",
                data=b"",
                headers={
                    "Authorization": f"Bearer {BUFFER_API_KEY}",
                    "Tus-Resumable": "1.0.0",
                    "Upload-Length": str(len(data)),
                    "Upload-Metadata": meta,
                    "User-Agent": "AbhiReelsAutopilot/1.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(req_init, timeout=30) as r:
                loc = r.headers.get("Location")
                if not loc:
                    raise RuntimeError("Missing Location header from Buffer tus init")
                if loc.startswith("/"):
                    loc = "https://uploads.buffer.com" + loc

            req_patch = urllib.request.Request(
                loc,
                data=data,
                headers={
                    "Authorization": f"Bearer {BUFFER_API_KEY}",
                    "Tus-Resumable": "1.0.0",
                    "Upload-Offset": "0",
                    "Content-Type": "application/offset+octet-stream",
                    "User-Agent": "AbhiReelsAutopilot/1.0",
                },
                method="PATCH",
            )
            with urllib.request.urlopen(req_patch, timeout=180) as r:
                payload = json.loads(r.read().decode("utf-8"))
                asset_id = payload.get("id")
                if not asset_id:
                    raise RuntimeError(f"No asset ID in Buffer upload response: {payload}")
                return asset_id
        except Exception as exc:
            if attempt == 2:
                raise
            print(f"  [retry {attempt + 1}] Buffer upload failed: {exc}", flush=True)
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("Unreachable")


def schedule_reel_in_buffer(asset_id: str, due_at_iso: str) -> str:
    mutation = """
    mutation CreateReel($input: CreatePostInput!) {
      createPost(input: $input) {
        ... on PostActionSuccess {
          post { id status dueAt }
        }
        ... on MutationError {
          message
        }
      }
    }
    """
    variables = {
        "input": {
            "channelId": BUFFER_CHANNEL_ID,
            "text": CAPTION,
            "mode": "customScheduled",
            "dueAt": due_at_iso,
            "schedulingType": "automatic",
            "saveToDraft": False,
            "needsApproval": False,
            "assets": [
                {
                    "video": {
                        "id": asset_id,
                        "metadata": {"thumbnailOffset": 0},
                    }
                }
            ],
            "metadata": {
                "instagram": {
                    "type": "reel",
                    "shouldShareToFeed": True,
                }
            },
        }
    }
    res = buffer_graphql(mutation, variables)
    cp = res.get("data", {}).get("createPost", {})
    if cp.get("post", {}).get("id"):
        return cp["post"]["id"]
    raise RuntimeError(f"Buffer createPost failed: {cp}")


def main() -> int:
    if not COVER_IMAGE.exists():
        raise FileNotFoundError(f"Missing cover image at {COVER_IMAGE}")

    state = load_state()
    posted_set = set(state.get("posted_ids", []))
    videos = list_public_drive_videos(DRIVE_FOLDER_ID)
    pending = [v for v in videos if v["id"] not in posted_set]

    print(f"Drive videos found: {len(videos)} | Already posted: {len(posted_set)} | Pending new: {len(pending)}", flush=True)
    if not pending:
        print("No new videos to schedule. Exiting cleanly.", flush=True)
        return 0

    current_queued = get_current_queued_count()
    free_slots = max(0, min(MAX_POSTS_PER_WAVE, 9 - current_queued))
    print(f"Buffer currently queued: {current_queued}/10 | Free slots this wave: {free_slots}", flush=True)
    if free_slots == 0:
        print("Buffer Free queue already has 9+ scheduled posts; waiting for next wave.", flush=True)
        return 0

    batch = pending[:free_slots]
    base_utc = datetime.now(timezone.utc)
    scheduled_count = 0

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for idx, item in enumerate(batch, 1):
            fid = item["id"]
            fname = item["name"]
            due_utc = base_utc + timedelta(minutes=(idx - 1) * GAP_MINUTES + 1)
            due_iso = due_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            due_ist = (due_utc + timedelta(hours=5, minutes=30)).strftime("%I:%M %p IST")

            print(f"\n[{idx}/{len(batch)}] Processing {fname} ({fid}) -> target {due_ist}", flush=True)
            raw_path = tmp_dir / f"raw_{fid}{Path(fname).suffix or '.mp4'}"
            out_path = tmp_dir / f"reel_{fid}.mp4"

            download_drive_video(fid, raw_path)
            print(f"  Downloaded: {raw_path.stat().st_size / 1e6:.1f} MB", flush=True)

            embed_frame0_cover(raw_path, COVER_IMAGE, out_path)
            print(f"  Embedded Frame-0 cover -> {out_path.stat().st_size / 1e6:.1f} MB H.264 MP4", flush=True)

            if DRY_RUN:
                print(f"  [DRY_RUN] Would upload & schedule for {due_iso}", flush=True)
                continue

            asset_id = upload_video_to_buffer(out_path, f"reel_{fid}.mp4")
            print(f"  Uploaded to Buffer S3 -> asset_id={asset_id}", flush=True)

            post_id = schedule_reel_in_buffer(asset_id, due_iso)
            print(f"  Scheduled in Buffer -> post_id={post_id} at {due_ist} (thumbnailOffset=0)", flush=True)

            state.setdefault("posted_ids", []).append(fid)
            state.setdefault("history", []).append(
                {
                    "file_id": fid,
                    "file_name": fname,
                    "asset_id": asset_id,
                    "post_id": post_id,
                    "due_at_utc": due_iso,
                }
            )
            save_state(state)
            scheduled_count += 1

            # Clean up temp files immediately to keep runner disk small
            raw_path.unlink(missing_ok=True)
            out_path.unlink(missing_ok=True)

    print(f"\n=== WAVE COMPLETE: Scheduled {scheduled_count}/{len(batch)} Reels (10-min gap, Frame-0 Cover) ===", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
