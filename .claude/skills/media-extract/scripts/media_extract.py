#!/usr/bin/env python3
"""Download a video (YouTube, TikTok, Instagram, or any site yt-dlp supports) and
extract its content so Claude can "watch" it: metadata, audio, a transcript with
timestamps, key frames and a contact sheet.

For each input (URL or local file) it writes a folder:

    <out>/<platform>-<id>/
        manifest.json      metadata + paths + frame timestamps
        video.<ext>        downloaded media (removed with --no-keep-video)
        audio.mp3          audio track
        transcript.txt     plain text  (subtitles or Whisper)
        transcript.srt     with timestamps
        frames/frame_001.jpg ...      key frames
        contact_sheet.jpg  grid of all frames (one image to look at)
        images/            photos of image posts (Instagram carousel, TikTok photo)

Examples:
    media_extract.py https://www.youtube.com/watch?v=XXXX
    media_extract.py https://www.tiktok.com/@user/video/123 --frames 16
    media_extract.py https://www.instagram.com/reel/ABC/ --cookies-from-browser chrome
    media_extract.py video.mp4 --mode scene --transcript whisper --model small
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

try:
    import yt_dlp
except ImportError:  # pragma: no cover
    sys.exit("yt-dlp no está instalado. Ejecuta: scripts/setup.sh")

VIDEO_EXT = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".flv"}
AUDIO_EXT = {".mp3", ".m4a", ".aac", ".opus", ".ogg", ".wav", ".flac"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic"}


# --------------------------------------------------------------------------- utils
def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def need(binary: str) -> str:
    path = shutil.which(binary)
    if not path:
        sys.exit(
            f"No se encontró '{binary}'. Instala ffmpeg "
            "(Mac: brew install ffmpeg · Windows: winget install Gyan.FFmpeg · "
            "Linux: sudo apt install ffmpeg)."
        )
    return path


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def ts(seconds: float, srt: bool = False) -> str:
    seconds = max(0.0, seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if srt:
        return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int(round((s % 1) * 1000)) % 1000:03d}"
    return f"{int(h)}:{int(m):02d}:{int(s):02d}" if h else f"{int(m)}:{int(s):02d}"


def safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_")[:60] or "media"


def platform_of(url: str, extractor: str | None = None) -> str:
    host = urllib.parse.urlparse(url).netloc.lower()
    for key in ("youtube", "youtu.be", "tiktok", "instagram", "facebook", "twitter", "x.com", "vimeo"):
        if key in host:
            return {"youtu.be": "youtube", "x.com": "twitter"}.get(key, key)
    return safe((extractor or host or "web").split(":")[0].lower())


def probe_duration(path: Path) -> float | None:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", str(path)])
    try:
        return float(out.stdout.strip())
    except ValueError:
        return None


def has_stream(path: Path, kind: str) -> bool:
    out = run(["ffprobe", "-v", "error", "-select_streams", kind,
               "-show_entries", "stream=index", "-of", "csv=p=0", str(path)])
    return bool(out.stdout.strip())


# ------------------------------------------------------------------------ download
class _QuietLogger:
    """Keep yt-dlp silent; errors reach us as exceptions."""

    def debug(self, msg: str) -> None:
        pass

    info = warning = error = debug


def ydl_base_opts(args: argparse.Namespace) -> dict[str, Any]:
    opts: dict[str, Any] = {"quiet": True, "no_warnings": True, "noplaylist": True,
                            "logger": _QuietLogger()}
    if args.cookies:
        opts["cookiefile"] = args.cookies
    if args.cookies_from_browser:
        opts["cookiesfrombrowser"] = (args.cookies_from_browser,)
    return opts


def pick_sub_lang(info: dict[str, Any], wanted: str | None) -> tuple[str | None, bool]:
    """Return (language, is_automatic) for the best subtitle track, or (None, False)."""
    manual = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}
    manual = {k: v for k, v in manual.items() if k != "live_chat"}
    orig = (info.get("language") or "").split("-")[0] or None
    prefs = [p for p in (wanted, orig, "es", "en") if p]
    for pool, is_auto in ((manual, False), (auto, True)):
        for p in prefs:
            for key in (f"{p}-orig", p) if is_auto else (p,):
                if key in pool:
                    return key, is_auto
            for key in pool:
                if key.split("-")[0] == p and (not is_auto or "orig" in key or key == p):
                    return key, is_auto
        if pool and not is_auto:
            return next(iter(pool)), False
    return None, False


def download(url: str, args: argparse.Namespace) -> tuple[Path, dict[str, Any]]:
    """Download one URL with yt-dlp; fall back to gallery-dl for image posts."""
    probe_opts = ydl_base_opts(args)
    try:
        with yt_dlp.YoutubeDL(probe_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as exc:
        msg = re.sub(r"\s*;?\s*please report this issue.*", "", str(exc), flags=re.S)
        msg = re.sub(r"^ERROR:\s*", "", msg)[:400]
        if gallery := try_gallery_dl(url, args, reason=msg):
            return gallery
        hint = ""
        if any(k in msg.lower() for k in ("login", "cookie", "private", "rate-limit", "sign in")):
            hint = ("\n  Sugerencia: el sitio pide sesión. Repite con "
                    "--cookies-from-browser chrome (o firefox/edge/safari).")
        raise RuntimeError(f"yt-dlp no pudo leer {url}: {msg}{hint}") from exc

    if info.get("_type") == "playlist" and info.get("entries"):
        entries = [e for e in info["entries"] if e]
        if entries and not entries[0].get("formats") and not entries[0].get("url"):
            if gallery := try_gallery_dl(url, args, reason="playlist sin video"):
                return gallery
        info = entries[0]

    if not info.get("formats") and not info.get("url"):
        if gallery := try_gallery_dl(url, args, reason="sin formatos de video"):
            return gallery

    plat = platform_of(url, info.get("extractor_key"))
    folder = Path(args.out) / f"{plat}-{safe(str(info.get('id') or info.get('title')))}"
    folder.mkdir(parents=True, exist_ok=True)

    sub_lang, sub_auto = (None, False)
    if args.transcript in ("auto", "subs"):
        sub_lang, sub_auto = pick_sub_lang(info, args.lang)

    h = args.max_height
    opts = ydl_base_opts(args) | {
        "outtmpl": str(folder / "video.%(ext)s"),
        "format": (f"bv*[height<={h}][ext=mp4]+ba[ext=m4a]/bv*[height<={h}]+ba/"
                   f"b[height<={h}]/bv*+ba/b"),
        "merge_output_format": "mp4",
        "writethumbnail": True,
        "overwrites": True,
    }
    if sub_lang:
        opts |= {
            "writesubtitles": not sub_auto,
            "writeautomaticsub": sub_auto,
            "subtitleslangs": [sub_lang],
            "subtitlesformat": "vtt/srt/best",
        }
    log(f"  descargando ({plat}) …")
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(info.get("webpage_url") or url, download=True)
        if info.get("_type") == "playlist" and info.get("entries"):
            info = next(e for e in info["entries"] if e)

    media = [p for p in folder.glob("video.*")
             if p.suffix.lower() in VIDEO_EXT | AUDIO_EXT]
    if not media:
        raise RuntimeError("yt-dlp terminó sin archivo de video.")
    info["_sub_lang"], info["_sub_auto"], info["_platform"] = sub_lang, sub_auto, plat
    return media[0], info


def try_gallery_dl(url: str, args: argparse.Namespace, reason: str):
    exe = shutil.which("gallery-dl") or str(Path(sys.executable).with_name("gallery-dl"))
    if not Path(exe).exists() and not shutil.which(exe):
        return None
    plat = platform_of(url)
    m = re.search(r"/(?:p|reel|reels|tv|video|photo)/([A-Za-z0-9_-]+)", url)
    folder = Path(args.out) / f"{plat}-{safe(m.group(1) if m else url.rsplit('/', 1)[-1])}"
    images = folder / "images"
    images.mkdir(parents=True, exist_ok=True)
    cmd = [exe, "-D", str(images), "--write-metadata", "--no-mtime"]
    if args.cookies:
        cmd += ["--cookies", args.cookies]
    if args.cookies_from_browser:
        cmd += ["--cookies-from-browser", args.cookies_from_browser]
    log(f"  yt-dlp no encontró video ({reason.splitlines()[0][:80]}); probando gallery-dl …")
    res = run(cmd + [url])
    files = sorted(p for p in images.iterdir() if p.suffix.lower() != ".json")
    if res.returncode != 0 and not files:
        log(f"  gallery-dl falló: {res.stderr.strip()[-300:]}")
        shutil.rmtree(folder, ignore_errors=True)
        return None
    meta: dict[str, Any] = {}
    for js in sorted(images.glob("*.json")):
        try:
            meta = json.loads(js.read_text(encoding="utf-8"))
            break
        except (OSError, ValueError):
            pass
    videos = [p for p in files if p.suffix.lower() in VIDEO_EXT]
    info = {
        "id": folder.name.split("-", 1)[-1],
        "title": meta.get("description") or meta.get("desc") or meta.get("title") or "",
        "uploader": (meta.get("username") or meta.get("fullname")
                     or (meta["author"].get("uniqueId") if isinstance(meta.get("author"), dict)
                         else meta.get("author"))),
        "description": meta.get("description") or meta.get("desc"),
        "like_count": meta.get("likes") or meta.get("digg_count"),
        "webpage_url": url,
        "_platform": plat,
        "_images": [str(p) for p in files if p.suffix.lower() in IMAGE_EXT],
        "_sub_lang": None, "_sub_auto": False,
    }
    audios = [p for p in files if p.suffix.lower() in AUDIO_EXT]
    media = videos[0] if videos else (audios[0] if audios else None)
    return (media, info) if media else (None, info)


# ----------------------------------------------------------------- audio & frames
def extract_audio(video: Path, folder: Path) -> Path | None:
    if not has_stream(video, "a"):
        return None
    out = folder / "audio.mp3"
    res = run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vn",
               "-ac", "1", "-ar", "44100", "-b:a", "128k", str(out)])
    return out if res.returncode == 0 and out.exists() else None


def frames_interval(video: Path, folder: Path, count: int, duration: float) -> list[dict]:
    fdir = folder / "frames"
    shutil.rmtree(fdir, ignore_errors=True)
    fdir.mkdir()
    count = max(1, min(count, int(duration) or 1))
    step = duration / count
    frames = []
    for i in range(count):
        t = min(duration - 0.05, step * (i + 0.5))
        path = fdir / f"frame_{i + 1:03d}.jpg"
        run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video),
             "-frames:v", "1", "-vf", "scale='min(1280,iw)':-2", "-q:v", "3", str(path)])
        if path.exists():
            frames.append({"file": str(path), "time": round(t, 2), "timestamp": ts(t)})
    return frames


def frames_scene(video: Path, folder: Path, limit: int, threshold: float,
                 duration: float) -> list[dict]:
    fdir = folder / "frames"
    shutil.rmtree(fdir, ignore_errors=True)
    fdir.mkdir()
    res = run(["ffmpeg", "-v", "info", "-i", str(video), "-vf",
               f"select='eq(n,0)+gt(scene,{threshold})',showinfo", "-vsync", "vfr",
               "-f", "null", "-"])
    times = [float(x) for x in re.findall(r"pts_time:([\d.]+)", res.stderr)]
    if len(times) > limit:  # keep an even spread of the detected cuts
        idx = [round(i * (len(times) - 1) / (limit - 1)) for i in range(limit)] if limit > 1 else [0]
        times = [times[i] for i in sorted(set(idx))]
    if len(times) < 2:
        log("  pocas escenas detectadas; uso intervalos regulares.")
        return frames_interval(video, folder, limit, duration)
    frames = []
    for i, t in enumerate(times):
        path = fdir / f"frame_{i + 1:03d}.jpg"
        run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video),
             "-frames:v", "1", "-vf", "scale='min(1280,iw)':-2", "-q:v", "3", str(path)])
        if path.exists():
            frames.append({"file": str(path), "time": round(t, 2), "timestamp": ts(t)})
    return frames


def contact_sheet(images: list[str], folder: Path) -> Path | None:
    if not images:
        return None
    cols = min(4, len(images))
    rows = math.ceil(len(images) / cols)
    tmp = folder / ".sheet"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    for i, src in enumerate(images):  # normalise every tile to the same size
        run(["ffmpeg", "-y", "-v", "error", "-i", src, "-vf",
             "scale=480:270:force_original_aspect_ratio=decrease,"
             "pad=480:270:(ow-iw)/2:(oh-ih)/2:color=black", str(tmp / f"t_{i:03d}.png")])
    out = folder / "contact_sheet.jpg"
    res = run(["ffmpeg", "-y", "-v", "error", "-framerate", "1", "-i", str(tmp / "t_%03d.png"),
               "-vf", f"tile={cols}x{rows}:padding=4:margin=4:color=white",
               "-frames:v", "1", "-q:v", "3", str(out)])
    shutil.rmtree(tmp, ignore_errors=True)
    return out if res.returncode == 0 and out.exists() else None


# ---------------------------------------------------------------------- transcript
def parse_vtt(path: Path) -> list[dict]:
    """Parse WebVTT/SRT into segments, removing YouTube's rolling duplicates."""
    text = path.read_text(encoding="utf-8", errors="replace")
    blocks = re.split(r"\n\s*\n", text.replace("\r", ""))
    segs: list[dict] = []
    seen: list[str] = []
    rx = re.compile(r"(\d+:)?(\d{1,2}):(\d{2})[.,](\d{3})\s*-->\s*(\d+:)?(\d{1,2}):(\d{2})[.,](\d{3})")

    def secs(h, m, s, ms):
        return int((h or "0:")[:-1]) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000

    for block in blocks:
        lines = block.strip().split("\n")
        for i, line in enumerate(lines):
            m = rx.search(line)
            if not m:
                continue
            start, end = secs(*m.group(1, 2, 3, 4)), secs(*m.group(5, 6, 7, 8))
            for raw in lines[i + 1:]:
                clean = re.sub(r"<[^>]+>", "", raw).replace("&nbsp;", " ").strip()
                clean = re.sub(r"\s+", " ", clean)
                if clean and clean not in seen[-3:]:
                    seen.append(clean)
                    segs.append({"start": start, "end": end, "text": clean})
            break
    return segs


def whisper_transcribe(audio: Path, args: argparse.Namespace) -> tuple[list[dict], str | None]:
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise RuntimeError("faster-whisper no está instalado (scripts/setup.sh).")
    log(f"  transcribiendo con Whisper ({args.model}); la 1.ª vez descarga el modelo …")
    model = WhisperModel(args.model, device="auto", compute_type="int8")
    segments, info = model.transcribe(str(audio), language=args.lang, vad_filter=True,
                                      beam_size=5)
    segs = [{"start": s.start, "end": s.end, "text": s.text.strip()} for s in segments]
    return segs, info.language


def write_transcript(segs: list[dict], folder: Path) -> tuple[Path, Path]:
    txt, srt = folder / "transcript.txt", folder / "transcript.srt"
    txt.write_text("\n".join(f"[{ts(s['start'])}] {s['text']}" for s in segs) + "\n",
                   encoding="utf-8")
    srt.write_text("\n".join(
        f"{i}\n{ts(s['start'], True)} --> {ts(s['end'], True)}\n{s['text']}\n"
        for i, s in enumerate(segs, 1)), encoding="utf-8")
    return txt, srt


# --------------------------------------------------------------------------- main
def process(item: str, args: argparse.Namespace) -> dict[str, Any]:
    local = Path(item).expanduser()
    if local.exists():
        folder = Path(args.out) / f"local-{safe(local.stem)}"
        folder.mkdir(parents=True, exist_ok=True)
        media, info = local, {"id": local.stem, "title": local.stem, "_platform": "local",
                              "_sub_lang": None, "_sub_auto": False}
    else:
        media, info = download(item, args)
        folder = Path(media).parent if media else Path(args.out) / \
            f"{info['_platform']}-{safe(str(info['id']))}"
        if media and media.parent.name == "images":  # gallery-dl video
            folder = media.parent.parent

    result: dict[str, Any] = {
        "source": item,
        "platform": info.get("_platform"),
        "id": info.get("id"),
        "title": info.get("title"),
        "author": info.get("uploader") or info.get("channel") or info.get("creator"),
        "upload_date": info.get("upload_date"),
        "views": info.get("view_count"),
        "likes": info.get("like_count"),
        "comments": info.get("comment_count"),
        "description": info.get("description"),
        "url": info.get("webpage_url") or (item if not local.exists() else None),
        "folder": str(folder),
    }
    images = info.get("_images") or []
    if images:
        result["images"] = images

    if media:
        media = Path(media)
        duration = probe_duration(media) or float(info.get("duration") or 0)
        result["duration_seconds"] = round(duration, 2)
        result["duration"] = ts(duration)
        result["media_file"] = str(media)

        audio = extract_audio(media, folder) if not args.no_audio else None
        result["audio_file"] = str(audio) if audio else None

        frames: list[dict] = []
        if args.frames > 0 and has_stream(media, "v") and duration > 0:
            log(f"  extrayendo fotogramas ({args.mode}) …")
            frames = (frames_scene(media, folder, args.frames, args.scene_threshold, duration)
                      if args.mode == "scene"
                      else frames_interval(media, folder, args.frames, duration))
        result["frames"] = frames

        # transcript: subtitles first (fast, exact), Whisper otherwise
        segs: list[dict] = []
        if args.transcript in ("auto", "subs") and info.get("_sub_lang"):
            subs = sorted(glob.glob(str(folder / "video.*.vtt")) + glob.glob(str(folder / "video.*.srt")))
            if subs:
                segs = parse_vtt(Path(subs[0]))
                result["transcript_source"] = (
                    f"subtítulos {'automáticos' if info['_sub_auto'] else 'del autor'} "
                    f"({info['_sub_lang']})")
        if not segs and args.transcript in ("auto", "whisper") and audio:
            try:
                segs, lang = whisper_transcribe(audio, args)
                result["transcript_source"] = f"whisper-{args.model} ({lang})"
            except Exception as exc:  # model download blocked, etc.
                result["transcript_error"] = str(exc)
                log(f"  transcripción falló: {exc}")
        if segs:
            txt, srt = write_transcript(segs, folder)
            result["transcript_file"], result["transcript_srt"] = str(txt), str(srt)
            result["transcript_chars"] = sum(len(s["text"]) for s in segs)
        elif not audio:
            result["transcript_source"] = "sin audio"

        if args.no_keep_video and media.parent == folder and not local.exists():
            media.unlink(missing_ok=True)
            result["media_file"] = None
    else:
        result["frames"] = []

    sheet_src = [f["file"] for f in result.get("frames", [])] or images[:16]
    sheet = contact_sheet(sheet_src, folder) if sheet_src else None
    result["contact_sheet"] = str(sheet) if sheet else None
    thumbs = [p for p in folder.glob("video.*") if p.suffix.lower() in IMAGE_EXT]
    result["thumbnail"] = str(thumbs[0]) if thumbs else None

    (folder / "manifest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    return result


def summary_line(r: dict[str, Any]) -> str:
    parts = [f"{r.get('platform')}: {(r.get('title') or '')[:70]!r}"]
    if r.get("duration"):
        parts.append(r["duration"])
    parts.append(f"{len(r.get('frames') or [])} fotogramas")
    if r.get("images"):
        parts.append(f"{len(r['images'])} imágenes")
    parts.append("audio ✓" if r.get("audio_file") else "sin audio")
    parts.append(f"transcripción: {r.get('transcript_source', 'no')}")
    return " · ".join(parts) + f"\n    → {r['folder']}/manifest.json"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", help="URLs (YouTube, TikTok, Instagram…) o archivos locales")
    ap.add_argument("-o", "--out", default="media", help="carpeta de salida (por defecto: media)")
    ap.add_argument("--frames", type=int, default=12, help="máx. fotogramas por video (0 = ninguno)")
    ap.add_argument("--mode", choices=["interval", "scene"], default="interval",
                    help="interval: espaciados regularmente · scene: en cambios de escena")
    ap.add_argument("--scene-threshold", type=float, default=0.3)
    ap.add_argument("--transcript", choices=["auto", "subs", "whisper", "none"], default="auto",
                    help="auto: subtítulos si existen, si no Whisper")
    ap.add_argument("--model", default="small",
                    help="modelo Whisper: tiny, base, small, medium, large-v3, turbo")
    ap.add_argument("--lang", help="idioma (es, en…); por defecto se detecta")
    ap.add_argument("--max-height", type=int, default=720, help="resolución máx. del video")
    ap.add_argument("--no-audio", action="store_true", help="no extraer audio.mp3")
    ap.add_argument("--no-keep-video", action="store_true", help="borrar el video al terminar")
    ap.add_argument("--cookies", help="cookies.txt (formato Netscape) para contenido con sesión")
    ap.add_argument("--cookies-from-browser", help="chrome, firefox, edge, safari, brave…")
    ap.add_argument("--json", action="store_true", help="imprime los manifiestos en JSON")
    args = ap.parse_args(argv)

    need("ffmpeg"), need("ffprobe")
    Path(args.out).mkdir(parents=True, exist_ok=True)
    results, failed = [], 0
    for item in args.inputs:
        log(f"▶ {item}")
        try:
            results.append(process(item, args))
        except Exception as exc:
            failed += 1
            log(f"  ✗ {exc}")
            results.append({"source": item, "error": str(exc)})

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for r in results:
            print(f"✗ {r['source']}: {r['error']}" if "error" in r else "✓ " + summary_line(r))
    return 1 if failed == len(args.inputs) else 0


if __name__ == "__main__":
    sys.exit(main())
