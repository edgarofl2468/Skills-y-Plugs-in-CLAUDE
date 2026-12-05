#!/usr/bin/env python3
"""Extract the content of videos and recordings: metadata, audio, transcript and key frames.

Inputs (any mix, repeatable):
  * URLs that yt-dlp understands: TikTok videos, TikTok collections
    (https://www.tiktok.com/@user/collection/<name>-<id>), TikTok profiles, YouTube videos
    and playlists, Vimeo, Facebook, Instagram, X, public Google Drive links, direct
    .mp4/.mp3 links and ~1800 other sites.
  * Local files (class recordings: .mp4 .mkv .mov .webm .mp3 .m4a .wav ...) or folders.
  * A .txt file with one URL or path per line.
  * The JSON of TikTok's "Download your data" export (use --json-section to pick
    "Favorite", "Like", ... ).

For every item it writes, in <out>/<item-id>/:
  ficha.md            title, author, date, stats, description, hashtags, music, chapters
  metadata.json       the same, machine readable
  transcript.md/.srt/.json  timestamped transcript (platform subtitles or local Whisper)
  audio.mp3           the audio track (unless --no-audio)
  frames/*.jpg        de-duplicated key frames, named by timestamp
  contact_sheet_N.jpg grids of the key frames with timestamps (to look at quickly)
  video.<ext>         only with --keep-video (downloads); local files are never copied
and <out>/index.json + <out>/index.md with one line per item.

Examples:
  media_extract.py "https://www.tiktok.com/@me/collection/Ideas-7371330159376370462" \
      -o media/ideas --cookies ~/.config/media-extract/cookies.txt
  media_extract.py "https://www.youtube.com/watch?v=XXXX" -o media/charla
  media_extract.py ~/Videos/clase-01.mp4 ~/Videos/clase-02.mp4 -o media/clases --model medium
  media_extract.py urls.txt -o media/varios --list-only
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any, Iterable

MEDIA_EXT = {
    ".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".flv", ".wmv", ".mpg", ".mpeg", ".3gp",
    ".ts", ".mp3", ".m4a", ".wav", ".ogg", ".opus", ".flac", ".aac", ".wma", ".amr",
}
DEFAULT_COOKIES = Path.home() / ".config" / "media-extract" / "cookies.txt"
URL_RE = re.compile(r"https?://[^\s\"'<>]+")
TIKTOK_VIDEO_RE = re.compile(r"https?://(?:[\w-]+\.)?tiktokv?\.com/[^\s\"'<>]*?(?:video|v|share/video)/\d+[^\s\"'<>]*")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- helpers

def slugify(text: str, max_len: int = 50) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[-\s_]+", "-", text)[:max_len].strip("-") or "item"


def hms(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def srt_time(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def find_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # pragma: no cover
        sys.exit("No se encontró ffmpeg. Ejecuta scripts/setup.sh (instala imageio-ffmpeg) "
                 "o instala ffmpeg en el sistema.")


def run_ffmpeg(ffmpeg: str, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args],
                          capture_output=True, text=True)


def probe(path: Path) -> dict[str, Any]:
    """Duration and which streams exist, using PyAV (installed with faster-whisper)."""
    info = {"duration": None, "has_video": False, "has_audio": False, "width": None, "height": None}
    try:
        import av

        with av.open(str(path)) as c:
            if c.duration:
                info["duration"] = c.duration / 1_000_000
            for s in c.streams:
                if s.type == "video" and not (s.disposition and "attached_pic" in str(s.disposition)):
                    if getattr(s, "frames", 0) == 1:  # cover art
                        continue
                    info["has_video"] = True
                    info["width"], info["height"] = s.codec_context.width, s.codec_context.height
                    if not info["duration"] and s.duration and s.time_base:
                        info["duration"] = float(s.duration * s.time_base)
                elif s.type == "audio":
                    info["has_audio"] = True
    except Exception as exc:  # noqa: BLE001
        info["error"] = str(exc)
    return info


# --------------------------------------------------------------------------- inputs

def urls_from_json(path: Path, section: str | None) -> list[str]:
    data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    found: list[str] = []

    def walk(node: Any, inside: bool) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, inside or (section is not None and section.lower() in str(k).lower()))
        elif isinstance(node, list):
            for v in node:
                walk(v, inside)
        elif isinstance(node, str) and inside:
            found.extend(TIKTOK_VIDEO_RE.findall(node) or [u for u in URL_RE.findall(node)
                                                           if "tiktok" not in u])

    walk(data, section is None)
    return list(dict.fromkeys(found))


def expand_inputs(raw: list[str], json_section: str | None) -> list[dict[str, str]]:
    """Turn CLI inputs into a list of {kind: url|file, value}."""
    out: list[dict[str, str]] = []
    for item in raw:
        if URL_RE.fullmatch(item.strip()):
            out.append({"kind": "url", "value": item.strip()})
            continue
        p = Path(item).expanduser()
        if p.is_dir():
            files = sorted(f for f in p.rglob("*") if f.suffix.lower() in MEDIA_EXT)
            out.extend({"kind": "file", "value": str(f)} for f in files)
        elif p.is_file() and p.suffix.lower() == ".json":
            out.extend({"kind": "url", "value": u} for u in urls_from_json(p, json_section))
        elif p.is_file() and p.suffix.lower() in {".txt", ".list", ".csv"}:
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if URL_RE.match(line):
                    out.append({"kind": "url", "value": URL_RE.match(line).group(0)})
                elif Path(line).expanduser().is_file():
                    out.append({"kind": "file", "value": str(Path(line).expanduser())})
        elif p.is_file():
            out.append({"kind": "file", "value": str(p)})
        else:
            log(f"[aviso] No reconozco la entrada (ni URL ni archivo existente): {item}")
    return out


# --------------------------------------------------------------------------- yt-dlp

class Downloader:
    def __init__(self, args: argparse.Namespace, ffmpeg: str):
        try:
            import yt_dlp  # noqa: F401
        except ImportError:
            sys.exit("yt-dlp no está instalado. Ejecuta scripts/setup.sh")
        self.args = args
        self.ffmpeg = ffmpeg
        # deno instalado con pip vive junto al Python del venv: que yt-dlp lo encuentre.
        bindir = str(Path(sys.executable).parent)
        if bindir not in os.environ.get("PATH", "").split(os.pathsep):
            os.environ["PATH"] = bindir + os.pathsep + os.environ.get("PATH", "")

    def base_opts(self) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": not self.args.verbose,
            "noprogress": True,
            "logger": _YdlLogger(self.args.verbose),
            "ffmpeg_location": self.ffmpeg,
            "retries": 5,
            "fragment_retries": 5,
            "ignoreerrors": False,
            "js_runtimes": {"deno": {}, "node": {}, "bun": {}},
        }
        if self.args.cookies_from_browser:
            opts["cookiesfrombrowser"] = (self.args.cookies_from_browser,)
        elif self.args.cookies:
            opts["cookiefile"] = str(self.args.cookies)
        try:  # imitar a Chrome si curl_cffi está disponible (TikTok lo pide a menudo)
            from yt_dlp.networking.impersonate import ImpersonateTarget

            import curl_cffi  # noqa: F401

            opts["impersonate"] = ImpersonateTarget("chrome")
        except Exception:  # noqa: BLE001
            pass
        return opts

    def enumerate(self, url: str) -> list[dict[str, Any]]:
        """Flat list of entries (a single video gives a list of one)."""
        import yt_dlp

        opts = self.base_opts() | {"extract_flat": "in_playlist", "skip_download": True}
        if self.args.max_items:
            opts["playlistend"] = self.args.max_items
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        if info.get("_type") in ("playlist", "multi_video"):
            entries = []
            for e in info.get("entries") or []:
                if not e:
                    continue
                e_url = e.get("webpage_url") or e.get("url")
                if e_url and not URL_RE.match(e_url) and e.get("ie_key") == "Youtube":
                    e_url = f"https://www.youtube.com/watch?v={e_url}"
                entries.append({"url": e_url, "id": e.get("id"), "title": e.get("title"),
                                "playlist": info.get("title"), "flat": e})
            return entries
        return [{"url": info.get("webpage_url") or url, "id": info.get("id"),
                 "title": info.get("title"), "playlist": None, "flat": info}]

    @staticmethod
    def choose_subs(info: dict[str, Any], pref: str | None) -> tuple[str | None, str | None]:
        manual = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat"}
        auto = info.get("automatic_captions") or {}
        orig = info.get("language")
        wanted = [w for w in dict.fromkeys([pref, orig, "es", "en"]) if w]

        def match(keys: Iterable[str], lang: str) -> str | None:
            for k in keys:
                base = re.split(r"[-_]", k)[0].lower()
                if k == lang or base == lang.lower() or (len(base) == 3 and base[:2] == lang.lower()):
                    return k
            return None

        for w in wanted:
            if k := match(manual, w):
                return k, "manual"
        if manual and not pref:
            return next(iter(manual)), "manual"
        # Subtítulos automáticos solo en el idioma original (evita traducciones automáticas).
        for cand in ([f"{orig}-orig", orig] if orig else []):
            if cand in auto:
                return cand, "auto"
        if not orig and pref and (k := match([a for a in auto if a.endswith("-orig")], pref)):
            return k, "auto"
        return None, None

    def download(self, url: str, item_dir: Path, want_subs: bool,
                 info: dict[str, Any] | None = None) -> dict[str, Any]:
        import yt_dlp

        if not (info and info.get("formats")):  # reaprovechar la extracción completa si ya la hay
            with yt_dlp.YoutubeDL(self.base_opts() | {"skip_download": True}) as ydl:
                info = ydl.extract_info(url, download=False)
        sub_key, sub_kind = self.choose_subs(info, self.args.language) if want_subs else (None, None)

        opts = self.base_opts() | {
            "outtmpl": {"default": str(item_dir / "video.%(ext)s"),
                        "thumbnail": str(item_dir / "thumbnail.%(ext)s"),
                        "subtitle": str(item_dir / "subs.%(ext)s")},
            "format": f"bv*[height<={self.args.max_height}]+ba/b[height<={self.args.max_height}]/bv*+ba/b",
            "merge_output_format": "mp4",
            "writethumbnail": True,
            "writesubtitles": sub_kind == "manual",
            "writeautomaticsub": sub_kind == "auto",
            "subtitleslangs": [sub_key] if sub_key else [],
            "subtitlesformat": "vtt/srt/best",
        }
        result: dict[str, Any] = {"info": info, "sub_key": sub_key, "sub_kind": sub_kind}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                full = ydl.process_ie_result(info, download=True)
            result["info"] = full
            result["media"] = self._downloaded_file(full, item_dir)
        except Exception as exc:  # noqa: BLE001 - keep metadata/subs even if media fails
            result["download_error"] = clean_error(exc)
            log(f"  [aviso] No se pudo descargar el video: {result['download_error']}")
            try:
                with yt_dlp.YoutubeDL(opts | {"skip_download": True}) as ydl:
                    result["info"] = ydl.process_ie_result(info, download=True)
            except Exception:  # noqa: BLE001
                pass
        if sub_key:
            subs = (result["info"].get("requested_subtitles") or {}).get(sub_key, {}) or {}
            cands = [Path(subs["filepath"])] if subs.get("filepath") else []
            cands += sorted(p for p in item_dir.glob("subs.*") if p.suffix.lower() in {".vtt", ".srt"})
            result["subs_file"] = next((str(p) for p in cands if p.exists()), None)
        return result

    @staticmethod
    def _downloaded_file(info: dict[str, Any], item_dir: Path) -> str | None:
        for key in ("filepath", "_filename"):
            p = info.get(key) or ((info.get("requested_downloads") or [{}])[0].get(key))
            if p and Path(p).exists():
                return p
        cands = [p for p in item_dir.glob("video.*") if p.suffix.lower() in MEDIA_EXT]
        return str(cands[0]) if cands else None


def clean_error(exc: Exception) -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(exc)).replace("ERROR: ", "").strip()
    msg = msg.splitlines()[0] if msg else exc.__class__.__name__
    for tail in ("; please report this issue", " See https://curl.se", " (caused by "):
        msg = msg.split(tail)[0]
    return msg.strip()[:300]


class _YdlLogger:
    """yt-dlp habla solo con --verbose; los errores se informan una vez, resumidos."""

    def __init__(self, verbose: bool):
        self.verbose = verbose

    def debug(self, msg: str) -> None:
        if self.verbose and not msg.startswith("[debug] "):
            log(msg)

    info = debug

    def warning(self, msg: str) -> None:
        if self.verbose:
            log(msg)

    def error(self, msg: str) -> None:
        if self.verbose:
            log(msg)


# --------------------------------------------------------------------------- transcripts

def parse_vtt(path: Path) -> list[dict[str, Any]]:
    """Parse WebVTT/SRT into segments, removing YouTube's rolling-caption repetition."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    ts = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})")

    def secs(h, m, s, ms):
        return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000

    segs: list[dict[str, Any]] = []
    recent: list[str] = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "")):
        lines = block.strip().splitlines()
        idx = next((i for i, l in enumerate(lines) if ts.search(l)), None)
        if idx is None:
            continue
        m = ts.search(lines[idx])
        start, end = secs(*m.groups()[:4]), secs(*m.groups()[4:])
        for raw in lines[idx + 1:]:
            line = re.sub(r"<[^>]+>", "", raw)
            line = re.sub(r"&nbsp;", " ", line).replace("&amp;", "&").strip()
            if not line or line in recent:
                continue
            recent = (recent + [line])[-3:]
            segs.append({"start": start, "end": end, "text": line})
    return segs


class Transcriber:
    def __init__(self, model: str, language: str | None, threads: int):
        self.model_name, self.language, self.threads = model, language, threads
        self._model = None
        self._load_error: str | None = None

    def __call__(self, audio: Path, duration: float | None) -> tuple[list[dict[str, Any]], str | None]:
        from faster_whisper import WhisperModel

        if self._load_error:
            raise RuntimeError(self._load_error)
        if self._model is None:
            log(f"  Cargando modelo Whisper '{self.model_name}' (la primera vez se descarga)...")
            try:
                self._model = WhisperModel(self.model_name, device="auto", compute_type="auto",
                                           cpu_threads=self.threads)
            except Exception as exc:  # noqa: BLE001 - no reintentar en cada video
                self._load_error = (f"no se pudo cargar el modelo '{self.model_name}' ({clean_error(exc)}); "
                                    "la primera vez se descarga de huggingface.co")
                raise RuntimeError(self._load_error) from exc
        segments, info = self._model.transcribe(str(audio), language=self.language, vad_filter=True,
                                                beam_size=5)
        out, next_report = [], 300.0
        for s in segments:
            out.append({"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()})
            if s.end >= next_report:
                log(f"    ...transcrito {hms(s.end)} de {hms(duration)}")
                next_report += 300
        return out, info.language


def write_transcript(item_dir: Path, segs: list[dict[str, Any]], header: str) -> None:
    (item_dir / "transcript.json").write_text(json.dumps(segs, ensure_ascii=False, indent=1),
                                              encoding="utf-8")
    srt = [f"{i}\n{srt_time(s['start'])} --> {srt_time(s['end'])}\n{s['text']}\n"
           for i, s in enumerate(segs, 1)]
    (item_dir / "transcript.srt").write_text("\n".join(srt), encoding="utf-8")
    # Markdown: párrafos de ~45 s con la marca de tiempo de inicio.
    paras, cur, cur_start, prev_end = [], [], None, 0.0
    for s in segs:
        if cur and s["start"] - prev_end > 4:  # silencio largo: párrafo nuevo
            paras.append(f"**[{hms(cur_start)}]** {' '.join(cur)}")
            cur, cur_start = [], None
        prev_end = s["end"]
        if cur_start is None:
            cur_start = s["start"]
        cur.append(s["text"])
        if s["end"] - cur_start >= 45 or s["text"].endswith((".", "?", "!")) and s["end"] - cur_start >= 25:
            paras.append(f"**[{hms(cur_start)}]** {' '.join(cur)}")
            cur, cur_start = [], None
    if cur:
        paras.append(f"**[{hms(cur_start)}]** {' '.join(cur)}")
    (item_dir / "transcript.md").write_text(header + "\n\n" + "\n\n".join(paras) + "\n",
                                            encoding="utf-8")


# --------------------------------------------------------------------------- frames

def dhash(img) -> int:
    small = img.convert("L").resize((9, 8))
    px = small.tobytes()
    return sum(1 << i for i in range(64) if px[(i // 8) * 9 + i % 8] > px[(i // 8) * 9 + i % 8 + 1])


def extract_frames(ffmpeg: str, media: Path, item_dir: Path, duration: float | None,
                   max_frames: int | None, step: float | None) -> list[dict[str, Any]]:
    from PIL import Image, ImageStat

    dur = duration or 60.0
    if not max_frames:
        max_frames = 8 if dur <= 60 else 12 if dur <= 180 else 20 if dur <= 900 else min(60, int(20 + dur / 180))
    step = step or max(0.5, dur / (max_frames * 3))
    frames_dir = item_dir / "frames"
    if frames_dir.exists():
        shutil.rmtree(frames_dir)
    frames_dir.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        pre = ["-skip_frame", "nokey"] if step >= 10 else []
        r = run_ffmpeg(ffmpeg, [*pre, "-i", str(media), "-an", "-sn",
                                "-vf", f"fps=1/{step:.3f}:start_time={min(step / 2, 1):.3f},scale='min(960,iw)':-2",
                                "-q:v", "3", str(Path(tmp) / "c_%05d.jpg")])
        cands = sorted(Path(tmp).glob("c_*.jpg"))
        if not cands:
            log(f"  [aviso] ffmpeg no extrajo fotogramas: {r.stderr.strip()[:200]}")
            return []
        kept: list[tuple[float, Path]] = []
        last_hash = None
        for i, c in enumerate(cands):
            t = min(step / 2, 1) + i * step
            with Image.open(c) as im:
                if max(ImageStat.Stat(im.convert("L")).stddev) < 6:  # negro/blanco plano
                    continue
                h = dhash(im)
            if last_hash is None or bin(h ^ last_hash).count("1") > 8:
                kept.append((t, c))
                last_hash = h
        if len(kept) < min(3, len(cands)):  # video casi estático: muestra uniforme
            idxs = sorted({round(i * (len(cands) - 1) / max(1, min(3, len(cands)) - 1))
                           for i in range(min(3, len(cands)))})
            kept = [(min(step / 2, 1) + i * step, cands[i]) for i in idxs]
        if len(kept) > max_frames:
            kept = [kept[round(i * (len(kept) - 1) / (max_frames - 1))] for i in range(max_frames)] \
                if max_frames > 1 else kept[:1]
        out = []
        for n, (t, c) in enumerate(kept, 1):
            name = f"{n:02d}_{int(t // 3600):d}h{int(t % 3600 // 60):02d}m{int(t % 60):02d}s.jpg" \
                if dur >= 3600 else f"{n:02d}_{int(t // 60):02d}m{int(t % 60):02d}s.jpg"
            shutil.copy(c, frames_dir / name)
            out.append({"file": f"frames/{name}", "time": round(t, 1), "timestamp": hms(t)})
    return out


def contact_sheets(item_dir: Path, frames: list[dict[str, Any]], per_sheet: int = 12) -> list[str]:
    from PIL import Image, ImageDraw, ImageFont

    for old in item_dir.glob("contact_sheet_*.jpg"):
        old.unlink()
    if not frames:
        return []
    cols, thumb_w = 4, 300
    try:
        font = ImageFont.load_default(size=22)
    except TypeError:  # Pillow < 10.1
        font = ImageFont.load_default()
    sheets = []
    for s in range(0, len(frames), per_sheet):
        chunk = frames[s:s + per_sheet]
        thumbs = []
        for f in chunk:
            with Image.open(item_dir / f["file"]) as im:
                im = im.convert("RGB")
                im.thumbnail((thumb_w, thumb_w * 2))
                thumbs.append((im.copy(), f["timestamp"]))
        th = max(t.height for t, _ in thumbs)
        rows = (len(thumbs) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * (thumb_w + 8) + 8, rows * (th + 8) + 8), (32, 32, 32))
        draw = ImageDraw.Draw(sheet)
        for i, (im, label) in enumerate(thumbs):
            x = 8 + (i % cols) * (thumb_w + 8) + (thumb_w - im.width) // 2
            y = 8 + (i // cols) * (th + 8)
            sheet.paste(im, (x, y))
            box = draw.textbbox((x + 6, y + 6), label, font=font)
            draw.rectangle((box[0] - 4, box[1] - 3, box[2] + 4, box[3] + 3), fill=(0, 0, 0))
            draw.text((x + 6, y + 6), label, fill=(255, 220, 0), font=font)
        name = f"contact_sheet_{s // per_sheet + 1}.jpg"
        sheet.save(item_dir / name, quality=85)
        sheets.append(name)
    return sheets


# --------------------------------------------------------------------------- per item

META_FIELDS = ["id", "title", "fulltitle", "description", "uploader", "uploader_id", "channel",
               "creator", "upload_date", "timestamp", "duration", "view_count", "like_count",
               "comment_count", "repost_count", "save_count", "tags", "categories", "track",
               "artist", "album", "webpage_url", "extractor_key", "language", "chapters",
               "playlist_title", "width", "height"]


def item_id_for(entry: dict[str, str], flat: dict[str, Any] | None) -> str:
    if entry["kind"] == "file":
        return "local-" + slugify(Path(entry["value"]).stem, 60)
    flat = flat or {}
    site = slugify(str(flat.get("ie_key") or flat.get("extractor_key") or "web"), 15)
    vid = flat.get("id") or slugify(entry["value"], 40)
    return f"{site}-{slugify(str(vid), 40)}"


def write_ficha(item_dir: Path, meta: dict[str, Any], extra: dict[str, Any]) -> None:
    def num(v):
        return f"{v:,}".replace(",", ".") if isinstance(v, int) else "—"

    date = meta.get("upload_date")
    if date and re.fullmatch(r"\d{8}", str(date)):
        date = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    desc = meta.get("description") or ""
    tags = meta.get("tags") or re.findall(r"#\w+", desc)
    lines = [f"# {meta.get('title') or item_dir.name}", "",
             "| Campo | Valor |", "|---|---|",
             f"| Autor | {meta.get('uploader') or meta.get('channel') or meta.get('creator') or '—'} |",
             f"| Fecha | {date or '—'} |",
             f"| Duración | {hms(meta.get('duration'))} |",
             f"| Vistas / Me gusta / Comentarios | {num(meta.get('view_count'))} / "
             f"{num(meta.get('like_count'))} / {num(meta.get('comment_count'))} |",
             f"| Fuente | {meta.get('webpage_url') or extra.get('source') or '—'} |",
             f"| Transcripción | {extra.get('transcript_source') or 'ninguna'} |",
             f"| Fotogramas | {len(extra.get('frames') or [])} (hojas: {', '.join(extra.get('sheets') or []) or '—'}) |"]
    if meta.get("track") or meta.get("artist"):
        lines.append(f"| Música | {meta.get('track') or '?'} — {meta.get('artist') or '?'} |")
    if meta.get("playlist_title"):
        lines.append(f"| Colección / lista | {meta['playlist_title']} |")
    if tags:
        lines.append(f"| Etiquetas | {', '.join(str(t) for t in tags[:30])} |")
    if desc:
        lines += ["", "## Descripción", "", desc.strip()]
    if meta.get("chapters"):
        lines += ["", "## Capítulos", ""] + [f"- [{hms(c.get('start_time'))}] {c.get('title')}"
                                            for c in meta["chapters"]]
    if extra.get("errors"):
        lines += ["", "## Avisos", ""] + [f"- {e}" for e in extra["errors"]]
    (item_dir / "ficha.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def process_item(entry: dict[str, str], item_dir: Path, args, ffmpeg: str, dl: Downloader | None,
                 transcriber: Transcriber, playlist: str | None,
                 known: dict[str, Any] | None = None) -> dict[str, Any]:
    item_dir.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    meta: dict[str, Any] = {}
    media: Path | None = None
    subs_file = sub_kind = sub_key = None
    downloaded = False

    if entry["kind"] == "file":
        media = Path(entry["value"]).resolve()
        meta = {"title": media.stem, "webpage_url": None, "source_file": str(media)}
    else:
        res = dl.download(entry["value"], item_dir, want_subs=args.transcribe != "always", info=known)
        info = res["info"]
        meta = {k: info.get(k) for k in META_FIELDS if info.get(k) not in (None, "", [])}
        if playlist and "playlist_title" not in meta:
            meta["playlist_title"] = playlist
        if res.get("download_error"):
            errors.append(f"Descarga del video: {res['download_error']}")
        if res.get("media"):
            media, downloaded = Path(res["media"]), True
        subs_file, sub_kind, sub_key = res.get("subs_file"), res.get("sub_kind"), res.get("sub_key")

    pinfo = probe(media) if media else {}
    if pinfo.get("duration") and not meta.get("duration"):
        meta["duration"] = round(pinfo["duration"], 2)

    # Audio
    audio = None
    if media and pinfo.get("has_audio"):
        audio = item_dir / "audio.mp3"
        r = run_ffmpeg(ffmpeg, ["-i", str(media), "-vn", "-ac", "1", "-c:a", "libmp3lame", "-b:a", "96k",
                                str(audio)])
        if r.returncode != 0 or not audio.exists():
            errors.append(f"Extracción de audio: {r.stderr.strip()[:200]}")
            audio = None
    elif media:
        errors.append("El archivo no tiene pista de audio.")

    # Transcript
    segs: list[dict[str, Any]] = []
    t_source = None
    if args.transcribe != "never":
        if subs_file and args.transcribe == "auto":
            segs = parse_vtt(Path(subs_file))
            t_source = f"subtítulos {'del autor' if sub_kind == 'manual' else 'automáticos de la plataforma'} ({sub_key})"
        if not segs and audio:
            try:
                segs, lang = transcriber(audio, meta.get("duration"))
                t_source = f"Whisper local, modelo {args.model} (idioma: {lang})"
            except Exception as exc:  # noqa: BLE001
                errors.append(f"Transcripción Whisper: {clean_error(exc)}")
        if segs:
            header = (f"# Transcripción: {meta.get('title') or item_dir.name}\n\n"
                      f"Fuente: {meta.get('webpage_url') or meta.get('source_file')}  \n"
                      f"Método: {t_source}")
            write_transcript(item_dir, segs, header)
        elif not errors:
            errors.append("Sin habla detectada ni subtítulos.")

    # Frames
    frames: list[dict[str, Any]] = []
    sheets: list[str] = []
    if media and pinfo.get("has_video") and not args.no_frames:
        frames = extract_frames(ffmpeg, media, item_dir, meta.get("duration"), args.frames, args.frame_step)
        sheets = contact_sheets(item_dir, frames)
    if not frames:
        thumb = next((p for p in item_dir.glob("thumbnail.*")), None)
        if thumb:
            frames = [{"file": thumb.name, "time": None, "timestamp": "miniatura"}]

    # Cleanup
    if args.no_audio and audio and audio.exists():
        audio.unlink()
    if downloaded and not args.keep_video and media and media.exists():
        media.unlink()
    for p in item_dir.glob("subs.*"):
        p.unlink()

    extra = {"source": entry["value"], "transcript_source": t_source, "frames": frames,
             "sheets": sheets, "errors": errors}
    write_ficha(item_dir, meta, extra)
    record = {"metadata": meta, "transcript_source": t_source, "segments": len(segs),
              "words": sum(len(s["text"].split()) for s in segs), "frames": frames,
              "contact_sheets": sheets, "audio": "audio.mp3" if audio and audio.exists() else None,
              "errors": errors, "extracted_at": dt.datetime.now().isoformat(timespec="seconds")}
    (item_dir / "metadata.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


# --------------------------------------------------------------------------- photo posts

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif"}


def gallery_dl_exe() -> str | None:
    local = Path(sys.executable).with_name("gallery-dl.exe" if os.name == "nt" else "gallery-dl")
    return str(local) if local.exists() else shutil.which("gallery-dl")


def gallery_item_id(url: str) -> str:
    host = re.sub(r"^www\.|^m\.|^vm\.", "", re.sub(r"^https?://", "", url).split("/")[0])
    site = slugify(host.split(".")[-2] if host.count(".") else host, 15)
    m = re.search(r"/(?:p|reel|reels|tv|video|photo|status)/([\w-]+)", url)
    return f"{site}-{slugify(m.group(1) if m else url.rstrip('/').rsplit('/', 1)[-1], 40)}"


def process_gallery(url: str, item_dir: Path, args, ffmpeg: str, transcriber: Transcriber,
                    reason: str) -> dict[str, Any]:
    """Photo posts (Instagram carousels, TikTok photo slideshows) that yt-dlp cannot download:
    gallery-dl fetches the images (and the music/video if any); they become the 'frames'."""
    exe = gallery_dl_exe()
    if not exe:
        raise RuntimeError(f"{reason} (instala gallery-dl con scripts/setup.sh para publicaciones de fotos)")
    log(f"  yt-dlp no obtuvo video ({reason[:90]}); probando gallery-dl (publicación de fotos)...")
    images_dir = item_dir / "images"
    shutil.rmtree(images_dir, ignore_errors=True)
    images_dir.mkdir(parents=True)
    cmd = [exe, "-D", str(images_dir), "--write-metadata", "--no-mtime", "-q"]
    if args.cookies_from_browser:
        cmd += ["--cookies-from-browser", args.cookies_from_browser]
    elif args.cookies:
        cmd += ["--cookies", str(args.cookies)]
    r = subprocess.run(cmd + [url], capture_output=True, text=True, timeout=900)
    files = sorted(p for p in images_dir.iterdir() if p.suffix.lower() != ".json")
    if not files:
        shutil.rmtree(item_dir, ignore_errors=True)
        err = (r.stderr or r.stdout).strip().splitlines()
        raise RuntimeError(f"{reason} · gallery-dl: {(err[-1] if err else 'sin archivos')[:200]}")

    raw: dict[str, Any] = {}
    for js in sorted(images_dir.glob("*.json")):
        try:
            raw = json.loads(js.read_text(encoding="utf-8"))
            break
        except (OSError, ValueError):
            continue
    for js in images_dir.glob("*.json"):
        js.unlink()
    author = raw.get("author")
    meta = {
        "id": item_dir.name.split("-", 1)[-1],
        "title": (raw.get("description") or raw.get("desc") or raw.get("title") or item_dir.name)[:120],
        "description": raw.get("description") or raw.get("desc"),
        "uploader": raw.get("username") or raw.get("fullname")
        or (author.get("uniqueId") if isinstance(author, dict) else author),
        "upload_date": re.sub(r"\D", "", str(raw.get("date") or raw.get("post_date") or ""))[:8] or None,
        "like_count": raw.get("likes") or raw.get("digg_count"),
        "comment_count": raw.get("comments") or raw.get("comment_count"),
        "webpage_url": url,
        "extractor_key": item_dir.name.split("-", 1)[0],
    }
    meta = {k: v for k, v in meta.items() if v not in (None, "", [])}
    errors: list[str] = []

    images = [p for p in files if p.suffix.lower() in IMAGE_EXT]
    frames = [{"file": f"images/{p.name}", "time": None, "timestamp": f"imagen {i}"}
              for i, p in enumerate(images, 1)]
    media = next((p for p in files if p.suffix.lower() in MEDIA_EXT), None)

    audio, segs, t_source = None, [], None
    if media and probe(media).get("has_audio"):
        audio = item_dir / "audio.mp3"
        res = run_ffmpeg(ffmpeg, ["-i", str(media), "-vn", "-ac", "1", "-c:a", "libmp3lame",
                                  "-b:a", "96k", str(audio)])
        if res.returncode != 0:
            audio = None
    if audio and args.transcribe != "never":
        try:
            segs, lang = transcriber(audio, probe(audio).get("duration"))
            t_source = f"Whisper local, modelo {args.model} (idioma: {lang})"
        except Exception as exc:  # noqa: BLE001
            errors.append(f"Transcripción Whisper: {clean_error(exc)}")
        if segs:
            write_transcript(item_dir, segs, f"# Transcripción: {meta.get('title')}\n\n"
                                             f"Fuente: {url}  \nMétodo: {t_source}")
    if media and media.suffix.lower() in MEDIA_EXT and probe(media).get("has_video") and not args.no_frames:
        frames += extract_frames(ffmpeg, media, item_dir, probe(media).get("duration"),
                                 args.frames, args.frame_step)
    if media and not args.keep_video:
        media.unlink()
    if args.no_audio and audio and audio.exists():
        audio.unlink()

    sheets = contact_sheets(item_dir, frames)
    errors.insert(0, f"Publicación de fotos descargada con gallery-dl ({len(images)} imágenes).")
    write_ficha(item_dir, meta, {"source": url, "transcript_source": t_source, "frames": frames,
                                 "sheets": sheets, "errors": errors})
    record = {"metadata": meta, "transcript_source": t_source, "segments": len(segs),
              "words": sum(len(s["text"].split()) for s in segs), "frames": frames,
              "images": [f"images/{p.name}" for p in images], "contact_sheets": sheets,
              "audio": "audio.mp3" if audio and audio.exists() else None, "errors": errors,
              "extracted_at": dt.datetime.now().isoformat(timespec="seconds")}
    (item_dir / "metadata.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def is_photo_post_error(msg: str) -> bool:
    low = msg.lower()
    return any(k in low for k in ("unsupported url", "no video formats", "no video could be found",
                                  "there is no video", "requested format is not available",
                                  "photo", "slideshow", "carousel"))


# --------------------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", help="URLs, archivos, carpetas, .txt con URLs o JSON de exportación de TikTok")
    ap.add_argument("-o", "--out", required=True, type=Path, help="carpeta de salida, p. ej. media/<tema>")
    ap.add_argument("--cookies", type=Path, help=f"cookies.txt (Netscape) de tu sesión; por defecto {DEFAULT_COOKIES} si existe")
    ap.add_argument("--cookies-from-browser", metavar="NAVEGADOR",
                    help="leer la sesión del navegador local: firefox, chrome, edge, brave, safari...")
    ap.add_argument("--json-section", help="en un JSON de exportación de TikTok, solo enlaces bajo claves que contengan este texto (p. ej. Favorite)")
    ap.add_argument("-n", "--max-items", type=int, help="máximo de videos por colección/lista")
    ap.add_argument("--list-only", action="store_true", help="solo listar lo que se procesaría")
    ap.add_argument("--transcribe", choices=["auto", "always", "never"], default="auto",
                    help="auto: subtítulos de la plataforma si existen, si no Whisper (por defecto)")
    ap.add_argument("--model", default="small", help="modelo Whisper: tiny, base, small, medium, large-v3, turbo (por defecto small)")
    ap.add_argument("--language", help="código de idioma del habla (es, en...); por defecto detección automática")
    ap.add_argument("--threads", type=int, default=0, help="hilos de CPU para Whisper (0 = automático)")
    ap.add_argument("--frames", type=int, help="máximo de fotogramas por video (por defecto según duración, 8–60)")
    ap.add_argument("--frame-step", type=float, help="segundos entre fotogramas candidatos")
    ap.add_argument("--no-frames", action="store_true", help="no extraer fotogramas")
    ap.add_argument("--max-height", type=int, default=720, help="altura máxima del video descargado (720)")
    ap.add_argument("--keep-video", action="store_true", help="conservar el video descargado")
    ap.add_argument("--no-audio", action="store_true", help="no conservar audio.mp3")
    ap.add_argument("--force", action="store_true", help="reprocesar elementos ya extraídos")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    if not args.cookies and not args.cookies_from_browser:
        env = os.environ.get("MEDIA_EXTRACT_COOKIES")
        if env and Path(env).expanduser().is_file():
            args.cookies = Path(env).expanduser()
        elif DEFAULT_COOKIES.is_file():
            args.cookies = DEFAULT_COOKIES
    if args.cookies:
        args.cookies = args.cookies.expanduser()
        if not args.cookies.is_file():
            sys.exit(f"No existe el archivo de cookies: {args.cookies}")

    entries = expand_inputs(args.inputs, args.json_section)
    if not entries:
        sys.exit("No hay entradas válidas.")
    ffmpeg = find_ffmpeg()
    dl = Downloader(args, ffmpeg) if any(e["kind"] == "url" for e in entries) else None

    # Expand collections / playlists into individual items.
    items: list[tuple[dict[str, str], dict[str, Any] | None, str | None]] = []
    failures: list[dict[str, str]] = []
    for e in entries:
        if e["kind"] == "file":
            items.append((e, None, None))
            continue
        try:
            listed = dl.enumerate(e["value"])
            if len(listed) > 1 or listed[0].get("playlist"):
                log(f"{e['value']}: {len(listed)} videos")
            for it in listed:
                if it.get("url"):
                    items.append(({"kind": "url", "value": it["url"]}, it.get("flat"), it.get("playlist")))
        except Exception as exc:  # noqa: BLE001
            msg = clean_error(exc)
            if is_photo_post_error(msg) and gallery_dl_exe():
                items.append(({"kind": "gallery", "value": e["value"], "reason": msg}, None, None))
                continue
            log(f"[error] {e['value']}: {msg}")
            failures.append({"input": e["value"], "error": msg})

    if args.list_only:
        for i, (e, flat, pl) in enumerate(items, 1):
            flat = flat or {}
            print(f"{i:3d}. {flat.get('title') or Path(e['value']).name}  [{hms(flat.get('duration'))}]  {e['value']}")
        for f in failures:
            print(f"  ERROR {f['input']}: {f['error']}")
        return 0 if items else 1

    args.out.mkdir(parents=True, exist_ok=True)
    transcriber = Transcriber(args.model, args.language, args.threads)
    index: list[dict[str, Any]] = []
    for n, (e, flat, pl) in enumerate(items, 1):
        iid = gallery_item_id(e["value"]) if e["kind"] == "gallery" else item_id_for(e, flat)
        item_dir = args.out / iid
        label = (flat or {}).get("title") or Path(e["value"]).name
        prev = None
        if (item_dir / "metadata.json").exists() and not args.force:
            prev = json.loads((item_dir / "metadata.json").read_text(encoding="utf-8"))
            # Si la transcripción falló (p. ej. sin modelo), se reintenta en la siguiente ejecución.
            if any(str(err).startswith("Transcripción") for err in prev.get("errors") or []):
                prev = None
        if prev:
            log(f"[{n}/{len(items)}] ya extraído, se omite: {iid}")
            rec = prev
        else:
            log(f"[{n}/{len(items)}] {label}")
            try:
                if e["kind"] == "gallery":
                    rec = process_gallery(e["value"], item_dir, args, ffmpeg, transcriber, e["reason"])
                else:
                    rec = process_item(e, item_dir, args, ffmpeg, dl, transcriber, pl, known=flat)
                    dl_err = next((x for x in rec["errors"] if x.startswith("Descarga del video")), "")
                    if dl_err and not rec.get("audio") and is_photo_post_error(dl_err) and gallery_dl_exe():
                        rec = process_gallery(e["value"], item_dir, args, ffmpeg, transcriber,
                                              dl_err.split(": ", 1)[-1])
            except Exception as exc:  # noqa: BLE001
                msg = clean_error(exc)
                log(f"  [error] {msg}")
                failures.append({"input": e["value"], "error": msg})
                shutil.rmtree(item_dir, ignore_errors=True) if not any(item_dir.glob("*")) else None
                continue
        meta = rec["metadata"]
        index.append({"n": n, "dir": iid, "title": meta.get("title"),
                      "author": meta.get("uploader") or meta.get("channel"),
                      "duration": hms(meta.get("duration")), "url": meta.get("webpage_url") or e["value"],
                      "transcript": rec.get("transcript_source"), "words": rec.get("words"),
                      "frames": len(rec.get("frames") or []), "errors": rec.get("errors")})
        log(f"  -> {iid}: {rec.get('words', 0)} palabras, {len(rec.get('frames') or [])} fotogramas"
            + (f", avisos: {len(rec['errors'])}" if rec.get("errors") else ""))

    summary = {"inputs": args.inputs, "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
               "ok": len(index), "failed": failures, "items": index}
    (args.out / "index.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    md = ["| # | Título | Autor | Duración | Transcripción | Palabras | Fotogramas | Carpeta |",
          "|---|---|---|---|---|---|---|---|"]
    for it in index:
        title = (it["title"] or "").replace("|", "/")[:70]
        link = f"[{title}]({it['url']})" if URL_RE.match(str(it["url"])) else title
        md.append(f"| {it['n']} | {link} | {it['author'] or '—'} | {it['duration']} | "
                  f"{it['transcript'] or '—'} | {it['words'] or 0} | {it['frames']} | `{it['dir']}` |")
    if failures:
        md += ["", "**Fallidos:**", ""] + [f"- {f['input']}: {f['error']}" for f in failures]
    (args.out / "index.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    return 0 if index else 1


if __name__ == "__main__":
    sys.exit(main())
