import contextlib
import threading
import traceback
from pathlib import Path

from config import cfg


class _NoopButton:
    def config(self, **_kwargs):
        return None


class _ThreadAwareMessageBox:
    def __init__(self, original):
        self.original = original
        self.local = threading.local()

    def _is_headless(self):
        return bool(getattr(self.local, "enabled", False))

    def showinfo(self, title, message):
        if self._is_headless():
            return None
        return self.original.showinfo(title, message)

    def showwarning(self, title, message):
        if self._is_headless():
            return None
        return self.original.showwarning(title, message)

    def showerror(self, title, message):
        if self._is_headless():
            return None
        return self.original.showerror(title, message)

    def askyesno(self, title, message):
        if self._is_headless():
            return False
        return self.original.askyesno(title, message)


_desktop_app = None
_messagebox_proxy = None


def _load_desktop_app():
    global _desktop_app, _messagebox_proxy
    if _desktop_app is None:
        import app as desktop_app

        _desktop_app = desktop_app
        _messagebox_proxy = _ThreadAwareMessageBox(desktop_app.messagebox)
        desktop_app.messagebox = _messagebox_proxy
    return _desktop_app


class HeadlessCollectorMixin:
    def _init_headless(self, *, log_sink, progress_sink):
        self.log_sink = log_sink
        self.progress_sink = progress_sink
        self.seen_error = False
        self.seen_warning = False
        self.stop_event = threading.Event()
        self.skip_event = threading.Event()
        self.progress_data = {}
        self.progress_items = {}
        self.current_entry = None
        self.btn_start = _NoopButton()
        self.btn_stop = _NoopButton()
        self.btn_skip = _NoopButton()
        self.btn_fill_dates = _NoopButton()

    def log(self, msg, level="INFO"):
        text = str(msg)
        if level == "ERROR" or text.startswith("[ERROR]") or text.startswith("[FAIL]"):
            self.seen_error = True
        if level == "WARN" or text.startswith("[WARN]"):
            self.seen_warning = True
        self.log_sink(text, level=level)

    def _ui_call(self, func, *args, **kwargs):
        return func(*args, **kwargs)

    def reset_progress(self):
        self.progress_data = {}
        self.progress_items = {}
        self.progress_sink({"type": "reset", "entries": []})

    def reset_ui(self):
        return None

    def _ensure_progress_entry(self, name, total=None):
        if name not in self.progress_data:
            self.progress_data[name] = {"done": 0, "total": total, "status": "pending"}
        elif total is not None:
            self.progress_data[name]["total"] = total
        self._emit_progress(name)

    def _emit_progress(self, name):
        data = self.progress_data.get(name, {})
        self.progress_sink(
            {
                "type": "entry",
                "name": name,
                "done": data.get("done", 0),
                "total": data.get("total"),
                "status": data.get("status", ""),
            }
        )

    def progress_set_entries(self, entries):
        normalized = [str(e) for e in entries or [] if str(e or "").strip()]
        self.progress_sink({"type": "entries", "entries": normalized})
        for name in normalized:
            self._ensure_progress_entry(name)

    def progress_mark_start(self, name):
        self._ensure_progress_entry(name)
        self.progress_data[name]["status"] = "running"
        self._emit_progress(name)

    def progress_mark_done(self, name, total_found=None):
        self._ensure_progress_entry(name)
        if total_found is not None:
            self.progress_data[name]["total"] = total_found
        self.progress_data[name]["status"] = "completed"
        self._emit_progress(name)

    def progress_mark_pending_download(self, name, total_found=None):
        self._ensure_progress_entry(name)
        if total_found is not None:
            self.progress_data[name]["total"] = total_found
        if self.progress_data[name].get("status") != "completed":
            self.progress_data[name]["status"] = "pending_download"
        self._emit_progress(name)

    def progress_mark_failed(self, name):
        self._ensure_progress_entry(name)
        self.seen_warning = True
        self.progress_data[name]["status"] = "failed"
        self._emit_progress(name)

    def progress_inc_done(self, name, delta=1):
        self._ensure_progress_entry(name)
        self.progress_data[name]["done"] += delta
        self._emit_progress(name)


def create_headless_collector(*, log_sink, progress_sink):
    desktop_app = _load_desktop_app()

    class HeadlessCollector(HeadlessCollectorMixin, desktop_app.App):
        def __init__(self):
            self._init_headless(log_sink=log_sink, progress_sink=progress_sink)

    return HeadlessCollector()


@contextlib.contextmanager
def _headless_messagebox():
    _load_desktop_app()
    previous = getattr(_messagebox_proxy.local, "enabled", False)
    _messagebox_proxy.local.enabled = True
    try:
        yield
    finally:
        _messagebox_proxy.local.enabled = previous


def build_config_overrides(request, output_dir: Path):
    return {
        "save_dir": str(output_dir),
        "target_year": request.year,
        "crawl_interval": request.crawl_interval,
        "include_keywords": request.include_keywords,
        "exclude_keywords": request.exclude_keywords,
        "debug_logs": request.debug_logs,
        "site_profile": request.site_profile,
        "suqian_subregion": request.suqian_subregion,
        "ai_model": request.ai_model,
        "openai_api_key": cfg.get("openai_api_key", ""),
        "openai_base_url": cfg.get("openai_base_url", "https://api.openai.com/v1"),
        "openai_api_mode": request.openai_api_mode,
        "openai_reasoning_effort": request.openai_reasoning_effort,
        "ocr_output_format": request.ocr_output_format,
        "enable_image_report_ocr": request.enable_image_report_ocr,
        "keep_image_report_images": request.keep_image_report_images,
        "generate_image_report_metadata": request.generate_image_report_metadata,
        "export_only_no_import": request.export_only_no_import,
        "budget_report_mode": request.mode == "budget",
        "budget_report_type": request.budget_report_type,
        "budget_report_only_unfinished": request.budget_report_only_unfinished,
    }


def run_headless_job(request, output_dir: Path, log_sink, progress_sink, stop_event, skip_event):
    collector = create_headless_collector(log_sink=log_sink, progress_sink=progress_sink)
    collector.stop_event = stop_event
    collector.skip_event = skip_event
    single_page_mode = request.mode == "single"
    overrides = build_config_overrides(request, output_dir)
    try:
        with cfg.temporary(overrides), _headless_messagebox():
            collector.run_pipeline(request.url, request.year, single_page_mode=single_page_mode)
        if collector.seen_error:
            return {"ok": False, "error": "Pipeline logged an error."}
        if collector.seen_warning:
            return {"ok": True, "warning": True, "error": "Pipeline completed with warnings."}
        return {"ok": True, "error": ""}
    except Exception as exc:
        log_sink(f"[ERROR] {exc}", level="ERROR")
        log_sink(traceback.format_exc(), level="ERROR")
        return {"ok": False, "error": str(exc)}
