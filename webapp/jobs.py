import json
import shutil
import threading
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from webapp.schemas import JobCreate, JobSummary
from webapp.settings import WebSettings


TERMINAL_STATUSES = {"completed", "completed_with_warnings", "failed", "stopped", "interrupted"}


def run_headless_job(*args, **kwargs):
    from webapp.headless import run_headless_job as actual_run_headless_job

    return actual_run_headless_job(*args, **kwargs)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def safe_job_id() -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{uuid4().hex[:8]}"


class JobLimitError(RuntimeError):
    pass


class JobNotFoundError(RuntimeError):
    pass


class JobManager:
    def __init__(self, settings: WebSettings):
        self.settings = settings
        self.jobs_dir = settings.data_dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._threads = {}
        self._stop_events = {}
        self._skip_events = {}
        self._mark_interrupted_jobs()

    def _job_dir(self, job_id: str) -> Path:
        return self.jobs_dir / job_id

    def _request_path(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "request.json"

    def _meta_path(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "job.json"

    def _log_path(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "logs.ndjson"

    def _progress_path(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "progress.json"

    def output_dir(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "output"

    def zip_path(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "result.zip"

    def _read_json(self, path: Path, default):
        if not path.exists():
            return default
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _write_json(self, path: Path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        tmp_path.replace(path)

    def _read_meta(self, job_id: str):
        path = self._meta_path(job_id)
        if not path.exists():
            raise JobNotFoundError(job_id)
        return self._read_json(path, {})

    def _write_meta(self, job_id: str, **updates):
        with self._lock:
            meta = self._read_meta(job_id)
            meta.update(updates)
            meta["updated_at"] = now_iso()
            self._write_json(self._meta_path(job_id), meta)
            return meta

    def _active_count(self) -> int:
        count = 0
        for meta_path in self.jobs_dir.glob("*/job.json"):
            try:
                meta = self._read_json(meta_path, {})
            except Exception:
                continue
            if meta.get("status") == "running":
                count += 1
        return count

    def _mark_interrupted_jobs(self):
        for meta_path in self.jobs_dir.glob("*/job.json"):
            try:
                meta = self._read_json(meta_path, {})
                if meta.get("status") == "running":
                    meta["status"] = "interrupted"
                    meta["updated_at"] = now_iso()
                    meta["error"] = "Service restarted while the job was running."
                    self._write_json(meta_path, meta)
            except Exception:
                continue

    def create_job(self, request: JobCreate) -> str:
        with self._lock:
            if self._active_count() >= self.settings.max_active_jobs:
                raise JobLimitError("当前并发任务已满，请稍后再试。")
            job_id = safe_job_id()
            job_dir = self._job_dir(job_id)
            job_dir.mkdir(parents=True, exist_ok=False)
            self.output_dir(job_id).mkdir(parents=True, exist_ok=True)
            (job_dir / "tmp").mkdir(parents=True, exist_ok=True)
            created = now_iso()
            request_payload = request.model_dump() if hasattr(request, "model_dump") else request.dict()
            self._write_json(self._request_path(job_id), request_payload)
            self._write_json(
                self._meta_path(job_id),
                {
                    "job_id": job_id,
                    "status": "running",
                    "created_at": created,
                    "updated_at": created,
                    "url": request.url,
                    "year": request.year,
                    "mode": request.mode,
                    "error": "",
                },
            )
            self._write_json(self._progress_path(job_id), {"entries": {}, "events": []})
            stop_event = threading.Event()
            skip_event = threading.Event()
            self._stop_events[job_id] = stop_event
            self._skip_events[job_id] = skip_event
            thread = threading.Thread(
                target=self._run_job,
                args=(job_id, request, stop_event, skip_event),
                daemon=True,
                name=f"gov-report-job-{job_id}",
            )
            self._threads[job_id] = thread
            thread.start()
            return job_id

    def _append_log(self, job_id: str, message: str, level: str = "INFO"):
        event = {"ts": now_iso(), "level": level, "message": message}
        with self._lock:
            with open(self._log_path(job_id), "a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")

    def _append_progress(self, job_id: str, event):
        event = dict(event or {})
        event["ts"] = now_iso()
        with self._lock:
            progress = self._read_json(self._progress_path(job_id), {"entries": {}, "events": []})
            progress.setdefault("events", []).append(event)
            if len(progress["events"]) > 500:
                progress["events"] = progress["events"][-500:]
            if event.get("type") == "entry":
                entries = progress.setdefault("entries", {})
                entries[event.get("name") or ""] = {
                    "done": event.get("done", 0),
                    "total": event.get("total"),
                    "status": event.get("status", ""),
                }
            elif event.get("type") == "entries":
                for name in event.get("entries") or []:
                    progress.setdefault("entries", {}).setdefault(
                        name, {"done": 0, "total": None, "status": "待扫描"}
                    )
            elif event.get("type") == "reset":
                progress["entries"] = {}
            self._write_json(self._progress_path(job_id), progress)

    def _run_job(self, job_id: str, request: JobCreate, stop_event, skip_event):
        self._append_log(job_id, "任务开始")
        result = run_headless_job(
            request=request,
            output_dir=self.output_dir(job_id),
            log_sink=lambda message, level="INFO": self._append_log(job_id, message, level),
            progress_sink=lambda event: self._append_progress(job_id, event),
            stop_event=stop_event,
            skip_event=skip_event,
        )
        if stop_event.is_set():
            status = "stopped"
            error = ""
        elif result.get("ok"):
            status = "completed_with_warnings" if result.get("warning") else "completed"
            error = ""
        else:
            status = "failed"
            error = result.get("error", "")
        try:
            if any(self.output_dir(job_id).iterdir()):
                self.build_zip(job_id)
        except Exception as exc:
            self._append_log(job_id, f"结果打包失败: {exc}", level="ERROR")
            if status == "completed":
                status = "failed"
                error = f"结果打包失败: {exc}"
        self._write_meta(job_id, status=status, error=error)
        with self._lock:
            self._threads.pop(job_id, None)
            self._stop_events.pop(job_id, None)
            self._skip_events.pop(job_id, None)
        self._append_log(job_id, f"任务结束: {status}")

    def list_jobs(self) -> list[JobSummary]:
        jobs = []
        for meta_path in sorted(self.jobs_dir.glob("*/job.json"), reverse=True):
            try:
                meta = self._read_json(meta_path, {})
                job_id = meta["job_id"]
                jobs.append(
                    JobSummary(
                        job_id=job_id,
                        status=meta.get("status", ""),
                        created_at=meta.get("created_at", ""),
                        updated_at=meta.get("updated_at", ""),
                        url=meta.get("url", ""),
                        year=meta.get("year", ""),
                        mode=meta.get("mode", ""),
                        active=meta.get("status") == "running",
                        has_result_zip=self.zip_path(job_id).exists(),
                    )
                )
            except Exception:
                continue
        return jobs

    def get_job(self, job_id: str):
        meta = self._read_meta(job_id)
        request = self._read_json(self._request_path(job_id), {})
        progress = self._read_json(self._progress_path(job_id), {"entries": {}, "events": []})
        logs = self.get_logs(job_id, limit=200)
        return {"meta": meta, "request": request, "progress": progress, "logs": logs}

    def get_logs(self, job_id: str, limit: int = 200):
        self._read_meta(job_id)
        path = self._log_path(job_id)
        if not path.exists():
            return []
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()[-limit:]
        logs = []
        for line in lines:
            try:
                logs.append(json.loads(line))
            except Exception:
                continue
        return logs

    def stop_job(self, job_id: str):
        meta = self._read_meta(job_id)
        if meta.get("status") != "running":
            return False
        event = self._stop_events.get(job_id)
        if event:
            event.set()
            self._append_log(job_id, "已请求停止任务", level="WARN")
        return True

    def skip_current(self, job_id: str):
        meta = self._read_meta(job_id)
        if meta.get("status") != "running":
            return False
        event = self._skip_events.get(job_id)
        if event:
            event.set()
            self._append_log(job_id, "已请求跳过当前单位", level="WARN")
        return True

    def build_zip(self, job_id: str) -> Path:
        self._read_meta(job_id)
        output_dir = self.output_dir(job_id)
        zip_path = self.zip_path(job_id)
        tmp_zip = zip_path.with_suffix(".zip.tmp")
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            if output_dir.exists():
                for path in output_dir.rglob("*"):
                    if path.is_file():
                        zf.write(path, Path("output") / path.relative_to(output_dir))
            for extra_name in ("request.json", "job.json", "logs.ndjson", "progress.json"):
                extra_path = self._job_dir(job_id) / extra_name
                if extra_path.exists():
                    zf.write(extra_path, extra_name)
        tmp_zip.replace(zip_path)
        return zip_path

    def ensure_zip(self, job_id: str) -> Path:
        meta = self._read_meta(job_id)
        if meta.get("status") == "running":
            raise RuntimeError("任务仍在运行，完成后才能下载。")
        zip_path = self.zip_path(job_id)
        if not zip_path.exists():
            return self.build_zip(job_id)
        return zip_path

    def cleanup_old_jobs(self):
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.settings.retention_days)
        removed = []
        with self._lock:
            for meta_path in self.jobs_dir.glob("*/job.json"):
                try:
                    meta = self._read_json(meta_path, {})
                    if meta.get("status") == "running":
                        continue
                    updated = datetime.fromisoformat(meta.get("updated_at"))
                    if updated < cutoff:
                        job_dir = meta_path.parent
                        shutil.rmtree(job_dir, ignore_errors=True)
                        removed.append(job_dir.name)
                except Exception:
                    continue
        return removed

    def active_count(self) -> int:
        with self._lock:
            return self._active_count()
