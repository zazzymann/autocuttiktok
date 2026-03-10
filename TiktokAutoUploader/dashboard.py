from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from flask import Flask, jsonify, render_template, request, send_from_directory


BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent
HEATMAP_DIR = ROOT_DIR / "youtube-heatmap-clipper"

os.chdir(BASE_DIR)
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(HEATMAP_DIR))

import run as clip_core  # noqa: E402
from tiktok_uploader import tiktok  # noqa: E402
from tiktok_uploader.Browser import Browser  # noqa: E402
from tiktok_uploader.Config import Config  # noqa: E402
from tiktok_uploader.cookies import delete_cookies_file  # noqa: E402


app = Flask(
    __name__,
    static_folder="dashboard_static",
    template_folder="dashboard_templates",
)

DATA_DIR = BASE_DIR / "dashboard_data"
STATE_PATH = DATA_DIR / "state.json"
COOKIES_DIR = BASE_DIR / "CookiesDir"
VIDEOS_DIR = BASE_DIR / "VideosDirPath"
PROJECTS_DIR = VIDEOS_DIR / "projects"
UPLOAD_CACHE_DIR = VIDEOS_DIR / "upload_cache"
FONTS_DIR = HEATMAP_DIR / "fonts"

state_lock = threading.RLock()
clip_lock = threading.Lock()
upload_lock = threading.Lock()
preview_lock = threading.Lock()
login_job_lock = threading.Lock()
preview_cache: dict[str, dict[str, Any]] = {}
state: dict[str, Any] = {}


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def ensure_dirs() -> None:
    for path in (DATA_DIR, PROJECTS_DIR, UPLOAD_CACHE_DIR, COOKIES_DIR, VIDEOS_DIR):
        path.mkdir(parents=True, exist_ok=True)


def init_tiktok_config() -> None:
    if Config._instance is None:
        Config()
    cfg = Config.get()
    cfg._insert_option("COOKIES_DIR", str(COOKIES_DIR))
    cfg._insert_option("VIDEOS_DIR", str(VIDEOS_DIR))
    cfg._insert_option("POST_PROCESSING_VIDEO_PATH", str(VIDEOS_DIR))


def default_settings() -> dict[str, Any]:
    return {
        "ratio": "9:16",
        "crop": "default",
        "padding": 10,
        "max_clips": 6,
        "subtitle": False,
        "whisper_model": "small",
        "subtitle_font": "Plus Jakarta Sans",
        "subtitle_location": "bottom",
        "subtitle_fontsdir": str(FONTS_DIR),
        "schedule_mode": "hybrid",
        "interval_hours": 2,
        "jitter_minutes": 12,
        "account_stagger_minutes": 10,
        "window_start": "08:00",
        "window_end": "22:00",
        "start_delay_minutes": 30,
        "delete_after_upload": False,
        "visibility_type": 0,
        "allow_comment": 1,
        "allow_duet": 0,
        "allow_stitch": 0,
        "brandorganic": 0,
        "brandcontent": 0,
        "ailabel": 0,
        "proxy": "",
    }


def default_state() -> dict[str, Any]:
    return {
        "settings": default_settings(),
        "accounts": [],
        "projects": [],
        "clip_jobs": [],
        "upload_jobs": [],
        "login_jobs": [],
    }


def load_state() -> dict[str, Any]:
    data = default_state()
    if not STATE_PATH.exists():
        return data
    try:
        loaded = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return data
    settings = loaded.get("settings")
    if isinstance(settings, dict):
        merged = default_settings()
        merged.update(settings)
        data["settings"] = merged
    for key in ("accounts", "projects", "clip_jobs", "upload_jobs", "login_jobs"):
        if isinstance(loaded.get(key), list):
            data[key] = loaded[key]
    return data


def save_state_unlocked() -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_PATH)


def save_state() -> None:
    with state_lock:
        save_state_unlocked()


def sanitize_name(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]+", "-", (value or "").strip())
    cleaned = cleaned.strip("-._")
    return cleaned[:40]


def safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return default


def safe_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except Exception:
        return default


def parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "y", "yes", "on"}


def parse_time_to_seconds(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    parts = text.split(":")
    try:
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(float(parts[1]))
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(float(parts[2]))
    except Exception:
        return None
    return None


def parse_datetime_local(value: str | None) -> datetime:
    if not value:
        return datetime.now().astimezone()
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return dt.astimezone()


def parse_hhmm(value: str) -> tuple[int, int] | None:
    text = (value or "").strip()
    if not re.match(r"^\d{2}:\d{2}$", text):
        return None
    hour, minute = text.split(":")
    hour_i = int(hour)
    minute_i = int(minute)
    if hour_i > 23 or minute_i > 59:
        return None
    return hour_i, minute_i


def apply_schedule_window(dt: datetime, start_value: str, end_value: str) -> datetime:
    start_bits = parse_hhmm(start_value)
    end_bits = parse_hhmm(end_value)
    if not start_bits or not end_bits:
        return dt
    start_dt = dt.replace(hour=start_bits[0], minute=start_bits[1], second=0, microsecond=0)
    end_dt = dt.replace(hour=end_bits[0], minute=end_bits[1], second=0, microsecond=0)
    if end_dt <= start_dt:
        return dt
    if dt < start_dt:
        return start_dt
    if dt > end_dt:
        next_day = dt + timedelta(days=1)
        return next_day.replace(hour=start_bits[0], minute=start_bits[1], second=0, microsecond=0)
    return dt


def build_slots(
    count: int,
    start_at: datetime,
    interval_hours: float,
    jitter_minutes: int,
    window_start: str,
    window_end: str,
) -> list[datetime]:
    slots: list[datetime] = []
    cursor = apply_schedule_window(start_at, window_start, window_end)
    interval = max(20, int(interval_hours * 60))
    for index in range(count):
        if index > 0:
            jitter = random.randint(-max(0, jitter_minutes), max(0, jitter_minutes))
            cursor = cursor + timedelta(minutes=interval + jitter)
        cursor = apply_schedule_window(cursor, window_start, window_end)
        if slots and cursor <= slots[-1]:
            cursor = slots[-1] + timedelta(minutes=20)
            cursor = apply_schedule_window(cursor, window_start, window_end)
        slots.append(cursor)
    return slots


def account_cookie_path(name: str) -> Path:
    return COOKIES_DIR / f"tiktok_session-{name}.cookie"


def project_dir(project_id: str) -> Path:
    return PROJECTS_DIR / project_id


def list_project_files(project_id: str) -> list[dict[str, Any]]:
    folder = project_dir(project_id)
    if not folder.exists():
        return []
    files = []
    for path in sorted(folder.glob("*.mp4")):
        files.append(
            {
                "id": path.name,
                "name": path.name,
                "path": str(path),
                "size": path.stat().st_size,
                "exists": True,
                "download_url": f"/media/projects/{project_id}/{path.name}?download=1",
                "stream_url": f"/media/projects/{project_id}/{path.name}",
            }
        )
    return files


def safe_clip_path(project_id: str, clip_name: str) -> Path:
    root = project_dir(project_id).resolve()
    target = (root / clip_name).resolve()
    if root not in target.parents and target != root:
        raise ValueError("Caminho de clip inválido")
    return target


def sync_accounts_from_disk() -> bool:
    changed = False
    known = {account["name"]: account for account in state["accounts"] if account.get("name")}
    for cookie_path in sorted(COOKIES_DIR.glob("tiktok_session-*.cookie")):
        name = cookie_path.stem.replace("tiktok_session-", "", 1)
        account = known.get(name)
        if account:
            if account.get("status") == "missing_cookie":
                account["status"] = "ready"
                changed = True
            continue
        state["accounts"].append(
            {
                "id": new_id("acc"),
                "name": name,
                "status": "ready",
                "created_at": now_iso(),
                "last_login_at": now_iso(),
            }
        )
        changed = True
    for account in state["accounts"]:
        if not account_cookie_path(account.get("name", "")).exists():
            if account.get("status") != "missing_cookie":
                account["status"] = "missing_cookie"
                changed = True
    if changed:
        save_state_unlocked()
    return changed


def find_in(collection: str, item_id: str) -> dict[str, Any] | None:
    for item in state[collection]:
        if item.get("id") == item_id:
            return item
    return None


def get_preview(url: str) -> dict[str, Any]:
    key = (url or "").strip()
    if not key:
        raise ValueError("Informe uma URL")
    with preview_lock:
        cached = preview_cache.get(key)
        if cached:
            return cached
    cmd = [sys.executable, "-m", "yt_dlp", "--skip-download", "-J", key]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "Falha ao ler metadata").strip())
    raw = json.loads(proc.stdout)
    item = raw["entries"][0] if isinstance(raw, dict) and raw.get("entries") else raw
    preview = {
        "title": item.get("title"),
        "thumbnail": item.get("thumbnail"),
        "uploader": item.get("uploader"),
        "duration": item.get("duration"),
        "webpage_url": item.get("webpage_url") or key,
        "id": item.get("id"),
    }
    with preview_lock:
        preview_cache[key] = preview
        if len(preview_cache) > 200:
            preview_cache.clear()
    return preview


def refresh_project_unlocked(project_id: str) -> dict[str, Any] | None:
    project = find_in("projects", project_id)
    if not project:
        return None
    clips = list_project_files(project_id)
    project["clips"] = clips
    project["clip_count"] = len(clips)
    if project.get("status") not in {"queued", "processing", "error"}:
        project["status"] = "ready" if clips else "empty"
    project["updated_at"] = now_iso()
    return project


def cleanup_temp_files() -> None:
    patterns = ("temp_*.mkv", "temp_*.srt", "temp_cropped_*.mp4")
    for pattern in patterns:
        for path in BASE_DIR.glob(pattern):
            try:
                path.unlink()
            except OSError:
                pass


def update_clip_job(job_id: str, **patch: Any) -> None:
    with state_lock:
        job = find_in("clip_jobs", job_id)
        if not job:
            return
        job.update(patch)
        save_state_unlocked()


def append_clip_log(job_id: str, message: str) -> None:
    with state_lock:
        job = find_in("clip_jobs", job_id)
        if not job:
            return
        job.setdefault("logs", []).append(message)
        job["logs"] = job["logs"][-120:]
        save_state_unlocked()


def update_project_status(project_id: str, **patch: Any) -> None:
    with state_lock:
        project = find_in("projects", project_id)
        if not project:
            return
        project.update(patch)
        refresh_project_unlocked(project_id)
        save_state_unlocked()


def build_clip_targets(payload: dict[str, Any], video_id: str) -> tuple[list[dict[str, Any]], int]:
    mode = payload.get("mode") or "heatmap"
    total_duration = clip_core.get_duration(video_id)
    selected = payload.get("segments")
    targets: list[dict[str, Any]] = []
    if isinstance(selected, list) and selected:
        for segment in selected:
            try:
                start = float(segment.get("start"))
                duration = float(segment.get("duration"))
                score = float(segment.get("score", 1.0))
            except Exception:
                continue
            if duration <= 0:
                continue
            targets.append({"start": start, "duration": duration, "score": score})
        if not targets:
            raise ValueError("Os segmentos selecionados são inválidos")
        return targets, total_duration
    if mode == "custom":
        start_s = parse_time_to_seconds(payload.get("start"))
        end_s = parse_time_to_seconds(payload.get("end"))
        if start_s is None or end_s is None:
            raise ValueError("Preencha início e fim do corte")
        if end_s <= start_s:
            raise ValueError("O fim precisa ser maior que o início")
        return [{"start": float(start_s), "duration": float(end_s - start_s), "score": 1.0}], total_duration
    segments = clip_core.ambil_most_replayed(video_id)
    if not segments:
        raise RuntimeError("Esse vídeo não trouxe dados de Most Replayed")
    limit = max(1, safe_int(payload.get("max_clips"), 6))
    return segments[:limit], total_duration


def run_clip_job(project_id: str, clip_job_id: str, payload: dict[str, Any]) -> None:
    with clip_lock:
        try:
            url = (payload.get("url") or "").strip()
            if not url:
                raise ValueError("Informe uma URL do YouTube")

            update_clip_job(clip_job_id, status="running", started_at=now_iso(), stage="preparing")
            update_project_status(project_id, status="processing")

            crop = payload.get("crop") or "default"
            ratio = payload.get("ratio") or "9:16"
            subtitle = parse_bool(payload.get("subtitle"))
            whisper_model = payload.get("whisper_model") or "small"
            subtitle_font = payload.get("subtitle_font") or "Arial"
            subtitle_location = payload.get("subtitle_location") or "bottom"
            subtitle_fontsdir = (payload.get("subtitle_fontsdir") or "").strip() or str(FONTS_DIR)
            padding = max(0, safe_int(payload.get("padding"), 10))

            clip_core.WHISPER_MODEL = whisper_model
            clip_core.SUBTITLE_FONT = subtitle_font
            clip_core.SUBTITLE_FONTS_DIR = subtitle_fontsdir
            clip_core.SUBTITLE_LOCATION = subtitle_location
            clip_core.PADDING = padding
            clip_core.set_ratio_preset(ratio)
            clip_core.cek_dependensi._args = SimpleNamespace(no_update_ytdlp=True)

            if not clip_core.cek_dependensi(install_whisper=subtitle, fatal=False):
                raise RuntimeError("FFmpeg não foi encontrado")

            video_id = clip_core.extract_video_id(url)
            if not video_id:
                raise ValueError("A URL não parece ser um vídeo/short válido")

            targets, total_duration = build_clip_targets(payload, video_id)
            update_clip_job(
                clip_job_id,
                total=len(targets),
                done=0,
                success=0,
                current=0,
                status_text=f"{len(targets)} clip(s)",
                subtitle_enabled=subtitle,
            )
            update_project_status(
                project_id,
                video_id=video_id,
                ratio=ratio,
                crop=crop,
                subtitle=subtitle,
                settings_snapshot={
                    "ratio": ratio,
                    "crop": crop,
                    "padding": padding,
                    "subtitle": subtitle,
                    "whisper_model": whisper_model,
                    "subtitle_font": subtitle_font,
                    "subtitle_location": subtitle_location,
                    "subtitle_fontsdir": subtitle_fontsdir,
                },
            )

            out_dir = project_dir(project_id)
            out_dir.mkdir(parents=True, exist_ok=True)
            clip_core.OUTPUT_DIR = str(out_dir)

            def event_hook(kind: str, data: dict[str, Any]) -> None:
                if kind != "stage":
                    return
                update_clip_job(
                    clip_job_id,
                    stage=data.get("stage") or "",
                    stage_clip=safe_int(data.get("clip_index"), 0),
                    stage_at=now_iso(),
                )

            success = 0
            for index, item in enumerate(targets, start=1):
                update_clip_job(clip_job_id, current=index, status_text=f"clip {index}/{len(targets)}")
                ok = clip_core.proses_satu_clip(
                    video_id,
                    item,
                    index,
                    total_duration,
                    crop_mode=crop,
                    use_subtitle=subtitle,
                    event_hook=event_hook,
                )
                if ok:
                    success += 1
                update_clip_job(
                    clip_job_id,
                    done=index,
                    success=success,
                    outputs=list_project_files(project_id),
                )

            with state_lock:
                refresh_project_unlocked(project_id)
                project = find_in("projects", project_id)
                if project:
                    project["status"] = "ready" if project.get("clip_count") else "empty"
                job = find_in("clip_jobs", clip_job_id)
                if job:
                    job["status"] = "done"
                    job["finished_at"] = now_iso()
                    job["outputs"] = list_project_files(project_id)
                save_state_unlocked()
        except Exception as exc:
            update_clip_job(clip_job_id, status="error", error=str(exc), finished_at=now_iso())
            update_project_status(project_id, status="error", error=str(exc))
        finally:
            cleanup_temp_files()


def collect_targets_for_schedule(payload: dict[str, Any]) -> list[dict[str, Any]]:
    source_kind = payload.get("source_kind") or "links"
    title_override = (payload.get("title") or "").strip()
    targets: list[dict[str, Any]] = []
    if source_kind == "clips":
        project_id = payload.get("project_id") or ""
        project = find_in("projects", project_id)
        if not project:
            raise ValueError("Projeto não encontrado")
        selected = set(payload.get("clip_ids") or [])
        clips = project.get("clips") or []
        if selected:
            clips = [clip for clip in clips if clip.get("id") in selected]
        if not clips:
            raise ValueError("Selecione pelo menos um clip")
        for index, clip in enumerate(clips, start=1):
            targets.append(
                {
                    "source_kind": "clip",
                    "project_id": project_id,
                    "clip_id": clip["id"],
                    "file_path": clip["path"],
                    "display_name": clip["name"],
                    "title": title_override or f"{project.get('title') or 'Projeto'} | Clip {index}",
                }
            )
        return targets

    urls = payload.get("urls")
    if isinstance(urls, str):
        raw_urls = [line.strip() for line in urls.splitlines() if line.strip()]
    elif isinstance(urls, list):
        raw_urls = [str(item).strip() for item in urls if str(item).strip()]
    else:
        raw_urls = []
    if not raw_urls:
        raise ValueError("Cole pelo menos uma URL")
    for url in raw_urls:
        try:
            preview = get_preview(url)
        except Exception:
            preview = {"title": url, "thumbnail": None, "duration": None, "uploader": None}
        targets.append(
            {
                "source_kind": "link",
                "source_url": url,
                "display_name": preview.get("title") or url,
                "title": title_override or (preview.get("title") or url),
                "preview": preview,
            }
        )
    return targets


def build_post_options(payload: dict[str, Any], settings_snapshot: dict[str, Any]) -> dict[str, Any]:
    return {
        "visibility_type": safe_int(payload.get("visibility_type"), safe_int(settings_snapshot.get("visibility_type"), 0)),
        "allow_comment": safe_int(payload.get("allow_comment"), safe_int(settings_snapshot.get("allow_comment"), 1)),
        "allow_duet": safe_int(payload.get("allow_duet"), safe_int(settings_snapshot.get("allow_duet"), 0)),
        "allow_stitch": safe_int(payload.get("allow_stitch"), safe_int(settings_snapshot.get("allow_stitch"), 0)),
        "brandorganic": safe_int(payload.get("brandorganic"), safe_int(settings_snapshot.get("brandorganic"), 0)),
        "brandcontent": safe_int(payload.get("brandcontent"), safe_int(settings_snapshot.get("brandcontent"), 0)),
        "ailabel": safe_int(payload.get("ailabel"), safe_int(settings_snapshot.get("ailabel"), 0)),
        "proxy": (payload.get("proxy") or settings_snapshot.get("proxy") or "").strip(),
    }


def queue_upload_jobs(payload: dict[str, Any]) -> list[dict[str, Any]]:
    settings_snapshot = dict(state["settings"])
    account_ids = payload.get("account_ids") or []
    accounts = [account for account in state["accounts"] if account.get("id") in account_ids]
    if not accounts:
        raise ValueError("Selecione ao menos uma conta")

    targets = collect_targets_for_schedule(payload)
    interval_hours = max(0.34, safe_float(payload.get("interval_hours"), safe_float(settings_snapshot.get("interval_hours"), 2.0)))
    jitter_minutes = max(0, safe_int(payload.get("jitter_minutes"), safe_int(settings_snapshot.get("jitter_minutes"), 12)))
    account_stagger = max(0, safe_int(payload.get("account_stagger_minutes"), safe_int(settings_snapshot.get("account_stagger_minutes"), 10)))
    start_delay = max(0, safe_int(settings_snapshot.get("start_delay_minutes"), 30))
    start_at = parse_datetime_local(payload.get("start_at")) if payload.get("start_at") else datetime.now().astimezone() + timedelta(minutes=start_delay)
    schedule_mode = payload.get("schedule_mode") or settings_snapshot.get("schedule_mode") or "hybrid"
    delete_after = parse_bool(payload.get("delete_after_upload", settings_snapshot.get("delete_after_upload")))
    post_options = build_post_options(payload, settings_snapshot)

    created: list[dict[str, Any]] = []
    for account_index, account in enumerate(accounts):
        base = start_at + timedelta(minutes=account_stagger * account_index)
        slots = build_slots(
            len(targets),
            base,
            interval_hours,
            jitter_minutes,
            str(settings_snapshot.get("window_start") or "08:00"),
            str(settings_snapshot.get("window_end") or "22:00"),
        )
        for index, target in enumerate(targets):
            job = {
                "id": new_id("upload"),
                "status": "pending",
                "created_at": now_iso(),
                "scheduled_for": slots[index].isoformat(timespec="seconds"),
                "schedule_mode": schedule_mode,
                "delete_after_upload": delete_after,
                "account_id": account["id"],
                "account_name": account["name"],
                "title": target["title"],
                "display_name": target["display_name"],
                "source_kind": target["source_kind"],
                "source_url": target.get("source_url"),
                "file_path": target.get("file_path"),
                "project_id": target.get("project_id"),
                "clip_id": target.get("clip_id"),
                "preview": target.get("preview"),
                "logs": [],
                "error": None,
                "started_at": None,
                "finished_at": None,
                "post_options": post_options,
            }
            created.append(job)
    state["upload_jobs"][0:0] = created
    save_state_unlocked()
    return created


def append_upload_log(job_id: str, message: str) -> None:
    with state_lock:
        job = find_in("upload_jobs", job_id)
        if not job:
            return
        job.setdefault("logs", []).append(message)
        job["logs"] = job["logs"][-120:]
        save_state_unlocked()


def update_upload_job(job_id: str, **patch: Any) -> None:
    with state_lock:
        job = find_in("upload_jobs", job_id)
        if not job:
            return
        job.update(patch)
        save_state_unlocked()


def maybe_delete_file(path_str: str | None) -> None:
    if not path_str:
        return
    path = Path(path_str)
    try:
        if path.exists():
            path.unlink()
    except OSError:
        return


def ensure_upload_source(job: dict[str, Any]) -> Path:
    if job.get("source_kind") == "clip":
        path = Path(job.get("file_path") or "")
        if not path.exists():
            raise FileNotFoundError("O clip não existe mais no disco")
        return path

    cached_path = job.get("downloaded_file_path")
    if cached_path:
        existing = Path(cached_path)
        if existing.exists():
            return existing

    url = job.get("source_url") or ""
    if not url:
        raise ValueError("Job sem URL de origem")
    out_tpl = str(UPLOAD_CACHE_DIR / f"{job['id']}.%(ext)s")
    cmd = [
        sys.executable,
        "-m",
        "yt_dlp",
        "--no-playlist",
        "--quiet",
        "--no-warnings",
        "--merge-output-format",
        "mp4",
        "-f",
        "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/best",
        "-o",
        out_tpl,
        url,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "Falha no download").strip())
    matches = sorted(UPLOAD_CACHE_DIR.glob(f"{job['id']}.*"))
    if not matches:
        raise FileNotFoundError("O download terminou sem gerar arquivo")
    match = matches[0]
    update_upload_job(job["id"], downloaded_file_path=str(match))
    return match


def upload_worker(job_id: str, native_schedule_seconds: int) -> None:
    with upload_lock:
        try:
            with state_lock:
                job = find_in("upload_jobs", job_id)
                if not job:
                    return
                job["status"] = "uploading"
                job["started_at"] = now_iso()
                job["error"] = None
                save_state_unlocked()

            append_upload_log(job_id, "Preparando origem do upload")
            source_path = ensure_upload_source(find_in("upload_jobs", job_id) or {})
            account = None
            with state_lock:
                account = next((item for item in state["accounts"] if item.get("id") == (find_in("upload_jobs", job_id) or {}).get("account_id")), None)
            if not account:
                raise ValueError("Conta removida do painel")

            job = find_in("upload_jobs", job_id) or {}
            options = job.get("post_options") or {}
            append_upload_log(job_id, f"Enviando para @{account['name']}")
            ok = tiktok.upload_video(
                account["name"],
                str(source_path),
                job.get("title") or job.get("display_name") or "Post automático",
                native_schedule_seconds,
                safe_int(options.get("allow_comment"), 1),
                safe_int(options.get("allow_duet"), 0),
                safe_int(options.get("allow_stitch"), 0),
                safe_int(options.get("visibility_type"), 0),
                safe_int(options.get("brandorganic"), 0),
                safe_int(options.get("brandcontent"), 0),
                safe_int(options.get("ailabel"), 0),
                options.get("proxy") or "",
            )
            if not ok:
                raise RuntimeError("O upload para o TikTok falhou")

            final_status = "scheduled_on_tiktok" if native_schedule_seconds > 0 else "posted"
            append_upload_log(job_id, "Upload concluído")
            with state_lock:
                job = find_in("upload_jobs", job_id)
                if job:
                    job["status"] = final_status
                    job["finished_at"] = now_iso()
                    job["native_schedule_seconds"] = native_schedule_seconds
                    save_state_unlocked()

            job = find_in("upload_jobs", job_id) or {}
            if parse_bool(job.get("delete_after_upload")):
                maybe_delete_file(job.get("downloaded_file_path"))
                if job.get("source_kind") == "clip":
                    maybe_delete_file(job.get("file_path"))
                    if job.get("project_id"):
                        with state_lock:
                            refresh_project_unlocked(job["project_id"])
                            save_state_unlocked()
                append_upload_log(job_id, "Arquivo local removido após o envio")
        except BaseException as exc:
            update_upload_job(job_id, status="error", error=str(exc), finished_at=now_iso())
            append_upload_log(job_id, str(exc))


def scheduler_step() -> None:
    with state_lock:
        if any(job.get("status") in {"dispatching", "uploading"} for job in state["upload_jobs"]):
            return
        pending = sorted(
            (job for job in state["upload_jobs"] if job.get("status") == "pending"),
            key=lambda item: item.get("scheduled_for") or "",
        )
        now = datetime.now().astimezone()
        for job in pending:
            schedule_at = parse_datetime_local(job.get("scheduled_for"))
            delta = int((schedule_at - now).total_seconds())
            mode = job.get("schedule_mode") or "hybrid"
            if mode in {"hybrid", "tiktok"} and 1200 <= delta <= 864000:
                job["status"] = "dispatching"
                save_state_unlocked()
                threading.Thread(target=upload_worker, args=(job["id"], delta), daemon=True).start()
                return
            if delta <= 0:
                job["status"] = "dispatching"
                save_state_unlocked()
                threading.Thread(target=upload_worker, args=(job["id"], 0), daemon=True).start()
                return


def scheduler_loop() -> None:
    while True:
        try:
            with state_lock:
                sync_accounts_from_disk()
            scheduler_step()
        except Exception:
            pass
        time.sleep(15)


def account_login_worker(login_job_id: str, account_name: str) -> None:
    with login_job_lock:
        try:
            with state_lock:
                job = find_in("login_jobs", login_job_id)
                if job:
                    job["status"] = "running"
                    job["started_at"] = now_iso()
                    save_state_unlocked()
            session_id = tiktok.login(account_name)
            if not session_id:
                raise RuntimeError("Login finalizado sem capturar sessionid")
            with state_lock:
                account = next((item for item in state["accounts"] if item.get("name") == account_name), None)
                if account:
                    account["status"] = "ready"
                    account["last_login_at"] = now_iso()
                job = find_in("login_jobs", login_job_id)
                if job:
                    job["status"] = "done"
                    job["finished_at"] = now_iso()
                save_state_unlocked()
        except Exception as exc:
            Browser.reset()
            with state_lock:
                account = next((item for item in state["accounts"] if item.get("name") == account_name), None)
                if account:
                    account["status"] = "login_error"
                job = find_in("login_jobs", login_job_id)
                if job:
                    job["status"] = "error"
                    job["finished_at"] = now_iso()
                    job["error"] = str(exc)
                save_state_unlocked()


def sanitize_settings(payload: dict[str, Any]) -> dict[str, Any]:
    current = default_settings()
    current.update(state.get("settings") or {})
    current["ratio"] = payload.get("ratio") or current["ratio"]
    current["crop"] = payload.get("crop") or current["crop"]
    current["padding"] = max(0, safe_int(payload.get("padding"), safe_int(current["padding"], 10)))
    current["max_clips"] = max(1, safe_int(payload.get("max_clips"), safe_int(current["max_clips"], 6)))
    current["subtitle"] = parse_bool(payload.get("subtitle", current["subtitle"]))
    current["whisper_model"] = payload.get("whisper_model") or current["whisper_model"]
    current["subtitle_font"] = payload.get("subtitle_font") or current["subtitle_font"]
    current["subtitle_location"] = payload.get("subtitle_location") or current["subtitle_location"]
    current["subtitle_fontsdir"] = payload.get("subtitle_fontsdir") or current["subtitle_fontsdir"]
    current["schedule_mode"] = payload.get("schedule_mode") or current["schedule_mode"]
    current["interval_hours"] = max(0.34, safe_float(payload.get("interval_hours"), safe_float(current["interval_hours"], 2)))
    current["jitter_minutes"] = max(0, safe_int(payload.get("jitter_minutes"), safe_int(current["jitter_minutes"], 12)))
    current["account_stagger_minutes"] = max(0, safe_int(payload.get("account_stagger_minutes"), safe_int(current["account_stagger_minutes"], 10)))
    current["window_start"] = payload.get("window_start") or current["window_start"]
    current["window_end"] = payload.get("window_end") or current["window_end"]
    current["start_delay_minutes"] = max(0, safe_int(payload.get("start_delay_minutes"), safe_int(current["start_delay_minutes"], 30)))
    current["delete_after_upload"] = parse_bool(payload.get("delete_after_upload", current["delete_after_upload"]))
    current["visibility_type"] = safe_int(payload.get("visibility_type"), safe_int(current["visibility_type"], 0))
    current["allow_comment"] = safe_int(payload.get("allow_comment"), safe_int(current["allow_comment"], 1))
    current["allow_duet"] = safe_int(payload.get("allow_duet"), safe_int(current["allow_duet"], 0))
    current["allow_stitch"] = safe_int(payload.get("allow_stitch"), safe_int(current["allow_stitch"], 0))
    current["brandorganic"] = safe_int(payload.get("brandorganic"), safe_int(current["brandorganic"], 0))
    current["brandcontent"] = safe_int(payload.get("brandcontent"), safe_int(current["brandcontent"], 0))
    current["ailabel"] = safe_int(payload.get("ailabel"), safe_int(current["ailabel"], 0))
    current["proxy"] = (payload.get("proxy") or current["proxy"] or "").strip()
    return current


def build_state_payload() -> dict[str, Any]:
    with state_lock:
        sync_accounts_from_disk()
        for project in state["projects"]:
            refresh_project_unlocked(project["id"])
        return {
            "settings": state["settings"],
            "accounts": sorted(state["accounts"], key=lambda item: item.get("created_at") or "", reverse=True),
            "projects": sorted(state["projects"], key=lambda item: item.get("created_at") or "", reverse=True),
            "clip_jobs": sorted(state["clip_jobs"], key=lambda item: item.get("created_at") or "", reverse=True),
            "upload_jobs": sorted(state["upload_jobs"], key=lambda item: item.get("created_at") or "", reverse=True),
            "login_jobs": sorted(state["login_jobs"], key=lambda item: item.get("created_at") or "", reverse=True),
            "summary": {
                "accounts": len(state["accounts"]),
                "projects": len(state["projects"]),
                "pending_uploads": sum(1 for item in state["upload_jobs"] if item.get("status") == "pending"),
                "running_jobs": sum(
                    1
                    for item in [*state["clip_jobs"], *state["upload_jobs"]]
                    if item.get("status") in {"running", "dispatching", "uploading"}
                ),
            },
        }


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/assets/fonts/<path:filename>")
def serve_fonts(filename: str):
    return send_from_directory(FONTS_DIR, filename)


@app.get("/media/projects/<project_id>/<path:filename>")
def serve_project_media(project_id: str, filename: str):
    return send_from_directory(project_dir(project_id), filename, as_attachment=request.args.get("download") == "1")


@app.get("/api/state")
def api_state():
    return jsonify({"ok": True, "state": build_state_payload()})


@app.post("/api/settings")
def api_settings():
    payload = request.get_json(silent=True) or {}
    with state_lock:
        state["settings"] = sanitize_settings(payload)
        save_state_unlocked()
    return jsonify({"ok": True, "settings": build_state_payload()["settings"]})


@app.post("/api/preview")
def api_preview():
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify({"ok": True, "preview": get_preview(payload.get("url") or "")})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/api/scan")
def api_scan():
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()
    video_id = clip_core.extract_video_id(url)
    if not video_id:
        return jsonify({"ok": False, "error": "URL inválida"}), 400
    clip_core.cek_dependensi._args = SimpleNamespace(no_update_ytdlp=True)
    if not clip_core.cek_dependensi(install_whisper=False, fatal=False):
        return jsonify({"ok": False, "error": "FFmpeg não encontrado"}), 400
    try:
        segments = clip_core.ambil_most_replayed(video_id)
        duration = clip_core.get_duration(video_id)
        return jsonify({"ok": True, "video_id": video_id, "duration": duration, "segments": segments})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/api/clip")
def api_clip():
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()
    if not url:
        return jsonify({"ok": False, "error": "Informe a URL"}), 400
    try:
        preview = get_preview(url)
    except Exception:
        preview = {"title": url, "thumbnail": None, "uploader": None, "duration": None, "id": None}
    project_id = new_id("project")
    clip_job_id = new_id("clip")
    project = {
        "id": project_id,
        "status": "queued",
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "title": preview.get("title") or url,
        "thumbnail": preview.get("thumbnail"),
        "uploader": preview.get("uploader"),
        "duration": preview.get("duration"),
        "source_url": preview.get("webpage_url") or url,
        "video_id": preview.get("id"),
        "clips": [],
        "clip_count": 0,
        "error": None,
    }
    clip_job = {
        "id": clip_job_id,
        "project_id": project_id,
        "status": "queued",
        "created_at": now_iso(),
        "started_at": None,
        "finished_at": None,
        "error": None,
        "total": 0,
        "done": 0,
        "success": 0,
        "current": 0,
        "status_text": "",
        "stage": "",
        "stage_at": None,
        "stage_clip": 0,
        "subtitle_enabled": False,
        "outputs": [],
        "logs": [],
    }
    with state_lock:
        state["projects"].insert(0, project)
        state["clip_jobs"].insert(0, clip_job)
        save_state_unlocked()
    threading.Thread(target=run_clip_job, args=(project_id, clip_job_id, payload), daemon=True).start()
    return jsonify({"ok": True, "project_id": project_id, "clip_job_id": clip_job_id})


@app.post("/api/schedule")
def api_schedule():
    payload = request.get_json(silent=True) or {}
    try:
        with state_lock:
            created = queue_upload_jobs(payload)
        return jsonify({"ok": True, "created": len(created), "jobs": created})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/api/accounts/login")
def api_accounts_login():
    payload = request.get_json(silent=True) or {}
    name = sanitize_name(payload.get("name") or "")
    if not name:
        return jsonify({"ok": False, "error": "Escolha um nome simples para a conta"}), 400
    with state_lock:
        if any(job.get("status") in {"queued", "running"} for job in state["login_jobs"]):
            return jsonify({"ok": False, "error": "Já existe um login em andamento"}), 409
        account = next((item for item in state["accounts"] if item.get("name") == name), None)
        if not account:
            account = {
                "id": new_id("acc"),
                "name": name,
                "status": "logging_in",
                "created_at": now_iso(),
                "last_login_at": None,
            }
            state["accounts"].insert(0, account)
        else:
            account["status"] = "logging_in"
        login_job = {
            "id": new_id("login"),
            "account_name": name,
            "status": "queued",
            "created_at": now_iso(),
            "started_at": None,
            "finished_at": None,
            "error": None,
        }
        state["login_jobs"].insert(0, login_job)
        save_state_unlocked()
    threading.Thread(target=account_login_worker, args=(login_job["id"], name), daemon=True).start()
    return jsonify({"ok": True, "account": account, "login_job": login_job})


@app.delete("/api/accounts/<account_id>")
def api_delete_account(account_id: str):
    with state_lock:
        account = find_in("accounts", account_id)
        if not account:
            return jsonify({"ok": False, "error": "Conta não encontrada"}), 404
        if any(job.get("status") in {"dispatching", "uploading"} and job.get("account_id") == account_id for job in state["upload_jobs"]):
            return jsonify({"ok": False, "error": "Existe upload ativo para essa conta"}), 409
        state["accounts"] = [item for item in state["accounts"] if item.get("id") != account_id]
        for job in state["upload_jobs"]:
            if job.get("account_id") == account_id and job.get("status") == "pending":
                job["status"] = "cancelled"
                job["finished_at"] = now_iso()
        save_state_unlocked()
    delete_cookies_file(f"tiktok_session-{account['name']}", cookies_path=str(COOKIES_DIR))
    return jsonify({"ok": True})


@app.delete("/api/projects/<project_id>")
def api_delete_project(project_id: str):
    with state_lock:
        clip_job = next((item for item in state["clip_jobs"] if item.get("project_id") == project_id and item.get("status") == "running"), None)
        if clip_job:
            return jsonify({"ok": False, "error": "Esse projeto ainda está processando"}), 409
        if any(
            job.get("status") in {"dispatching", "uploading"} and job.get("project_id") == project_id
            for job in state["upload_jobs"]
        ):
            return jsonify({"ok": False, "error": "Existe upload ativo usando esse projeto"}), 409
        if not find_in("projects", project_id):
            return jsonify({"ok": False, "error": "Projeto não encontrado"}), 404
        state["projects"] = [item for item in state["projects"] if item.get("id") != project_id]
        for job in state["upload_jobs"]:
            if job.get("project_id") == project_id and job.get("status") == "pending":
                job["status"] = "cancelled"
                job["finished_at"] = now_iso()
        save_state_unlocked()
    shutil.rmtree(project_dir(project_id), ignore_errors=True)
    return jsonify({"ok": True})


@app.delete("/api/projects/<project_id>/clips/<clip_id>")
def api_delete_project_clip(project_id: str, clip_id: str):
    try:
        target = safe_clip_path(project_id, clip_id)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    if not target.exists():
        return jsonify({"ok": False, "error": "Arquivo não encontrado"}), 404
    with state_lock:
        if any(
            job.get("status") in {"dispatching", "uploading"} and job.get("file_path") == str(target)
            for job in state["upload_jobs"]
        ):
            return jsonify({"ok": False, "error": "Esse clip está sendo usado agora"}), 409
        for job in state["upload_jobs"]:
            if job.get("status") == "pending" and job.get("file_path") == str(target):
                job["status"] = "cancelled"
                job["finished_at"] = now_iso()
        save_state_unlocked()
    target.unlink(missing_ok=True)
    with state_lock:
        refresh_project_unlocked(project_id)
        save_state_unlocked()
    return jsonify({"ok": True})


@app.post("/api/upload-jobs/<job_id>/retry")
def api_retry_upload_job(job_id: str):
    with state_lock:
        job = find_in("upload_jobs", job_id)
        if not job:
            return jsonify({"ok": False, "error": "Job não encontrado"}), 404
        if job.get("status") != "error":
            return jsonify({"ok": False, "error": "Só jobs com erro podem ser reenviados"}), 409
        job["status"] = "pending"
        job["error"] = None
        job["started_at"] = None
        job["finished_at"] = None
        save_state_unlocked()
    return jsonify({"ok": True})


@app.delete("/api/upload-jobs/<job_id>")
def api_cancel_upload_job(job_id: str):
    with state_lock:
        job = find_in("upload_jobs", job_id)
        if not job:
            return jsonify({"ok": False, "error": "Job não encontrado"}), 404
        if job.get("status") in {"dispatching", "uploading"}:
            return jsonify({"ok": False, "error": "Esse job já está rodando"}), 409
        job["status"] = "cancelled"
        job["finished_at"] = now_iso()
        save_state_unlocked()
    return jsonify({"ok": True})


def bootstrap() -> None:
    global state
    ensure_dirs()
    init_tiktok_config()
    state = load_state()
    with state_lock:
        sync_accounts_from_disk()
        for project in state["projects"]:
            refresh_project_unlocked(project["id"])
        save_state_unlocked()
    threading.Thread(target=scheduler_loop, daemon=True).start()


bootstrap()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False, use_reloader=False)
