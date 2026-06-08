import time

from fastapi.testclient import TestClient

from webapp.app import app
from webapp.schemas import JobCreate


def _set_test_manager(tmp_path, monkeypatch, max_jobs=5, token="test-token"):
    import webapp.app as web_app
    from webapp.jobs import JobManager
    from webapp.settings import WebSettings

    test_settings = WebSettings(
        data_dir=tmp_path / "data",
        public_token=token,
        max_active_jobs=max_jobs,
        retention_days=7,
    )
    test_manager = JobManager(test_settings)
    monkeypatch.setattr(web_app, "settings", test_settings)
    monkeypatch.setattr(web_app, "manager", test_manager)
    return test_manager


def test_default_public_token_is_fail_closed(monkeypatch):
    from webapp.settings import load_settings

    monkeypatch.delenv("GRC_PUBLIC_TOKEN", raising=False)

    assert load_settings().public_token == ""


def test_token_gate_blocks_without_cookie(tmp_path, monkeypatch):
    _set_test_manager(tmp_path, monkeypatch)
    client = TestClient(app)

    response = client.get("/")

    assert response.status_code == 404


def test_empty_token_disables_token_entry(tmp_path, monkeypatch):
    _set_test_manager(tmp_path, monkeypatch, token="")
    client = TestClient(app)

    response = client.get("/t/dev-token", follow_redirects=False)

    assert response.status_code == 404


def test_token_entry_sets_cookie(tmp_path, monkeypatch):
    _set_test_manager(tmp_path, monkeypatch)
    client = TestClient(app)

    response = client.get("/t/test-token", follow_redirects=False)

    assert response.status_code == 307
    assert "grc_token" in response.headers.get("set-cookie", "")


def test_index_defaults_to_annual_reports_with_budget_switch(tmp_path, monkeypatch):
    _set_test_manager(tmp_path, monkeypatch)
    client = TestClient(app)
    client.get("/t/test-token", follow_redirects=False)

    response = client.get("/")

    assert response.status_code == 200
    assert 'name="budget_report_enabled"' in response.text
    assert 'name="region_rule"' in response.text
    assert 'value="batch"' in response.text
    assert 'value="single"' in response.text
    assert 'option value="budget"' not in response.text
    assert "data-budget-field hidden" in response.text


def test_region_options_api_reads_rule_files(tmp_path, monkeypatch):
    _set_test_manager(tmp_path, monkeypatch)
    client = TestClient(app)
    client.get("/t/test-token", follow_redirects=False)

    response = client.get("/api/meta/regions")

    assert response.status_code == 200
    regions = response.json()["regions"]
    assert regions
    assert any(region["site_profile"] == "宿迁" for region in regions)
    assert any(region["label"].startswith("江苏省 / 宿迁市") for region in regions)
    assert not any(region["label"].startswith("未分类 / 未分类") for region in regions)
    assert all("label" in region and "site_profile" in region for region in regions)


def test_create_job_runs_headless_and_builds_zip(tmp_path, monkeypatch):
    test_manager = _set_test_manager(tmp_path, monkeypatch)

    def fake_run_headless_job(request, output_dir, log_sink, progress_sink, stop_event, skip_event):
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "result.txt").write_text(f"{request.url}\n", encoding="utf-8")
        log_sink("fake done")
        progress_sink({"type": "entry", "name": "unit-a", "done": 1, "total": 1, "status": "completed"})
        return {"ok": True, "error": ""}

    monkeypatch.setattr("webapp.jobs.run_headless_job", fake_run_headless_job)
    client = TestClient(app)
    client.get("/t/test-token", follow_redirects=False)

    response = client.post("/api/jobs", json={"url": "https://example.com", "year": "2024"})

    assert response.status_code == 200
    job_id = response.json()["job_id"]
    deadline = time.time() + 5
    while time.time() < deadline:
        meta = test_manager.get_job(job_id)["meta"]
        if meta["status"] == "completed":
            break
        time.sleep(0.05)
    assert test_manager.get_job(job_id)["meta"]["status"] == "completed"
    zip_path = test_manager.zip_path(job_id)
    assert zip_path.exists()
    download = client.get(f"/api/jobs/{job_id}/download")
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/zip"


def test_completed_with_warnings_status(tmp_path, monkeypatch):
    test_manager = _set_test_manager(tmp_path, monkeypatch)

    def fake_run_headless_job(request, output_dir, log_sink, progress_sink, stop_event, skip_event):
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "partial.txt").write_text("partial", encoding="utf-8")
        progress_sink({"type": "entry", "name": "unit-a", "done": 0, "total": 1, "status": "failed"})
        return {"ok": True, "warning": True, "error": "warning"}

    monkeypatch.setattr("webapp.jobs.run_headless_job", fake_run_headless_job)
    client = TestClient(app)
    client.get("/t/test-token", follow_redirects=False)

    response = client.post("/api/jobs", json={"url": "https://example.com", "year": "2024"})

    assert response.status_code == 200
    job_id = response.json()["job_id"]
    deadline = time.time() + 5
    while time.time() < deadline:
        status = test_manager.get_job(job_id)["meta"]["status"]
        if status != "running":
            break
        time.sleep(0.05)
    assert test_manager.get_job(job_id)["meta"]["status"] == "completed_with_warnings"


def test_concurrency_limit_rejects_extra_job(tmp_path, monkeypatch):
    test_manager = _set_test_manager(tmp_path, monkeypatch, max_jobs=1)
    job_id = "20260608-000000-running"
    job_dir = test_manager._job_dir(job_id)
    job_dir.mkdir(parents=True)
    test_manager._write_json(
        test_manager._meta_path(job_id),
        {
            "job_id": job_id,
            "status": "running",
            "created_at": "2026-06-08T00:00:00+08:00",
            "updated_at": "2026-06-08T00:00:00+08:00",
            "url": "https://example.com",
            "year": "2024",
            "mode": "batch",
            "error": "",
        },
    )

    try:
        test_manager.create_job(JobCreate(url="https://example.com", year="2024"))
    except Exception as exc:
        assert "concurrency" in str(exc).lower() or "并发" in str(exc)
    else:
        raise AssertionError("Expected concurrency limit error")


def test_config_temporary_does_not_persist(tmp_path):
    from config import cfg

    original = cfg.get("save_dir")
    with cfg.temporary({"save_dir": str(tmp_path)}):
        assert cfg.get("save_dir") == str(tmp_path)

    assert cfg.get("save_dir") == original


def test_headless_runner_uses_request_overrides(tmp_path, monkeypatch):
    from config import cfg
    from webapp.headless import HeadlessCollectorMixin, run_headless_job

    observed = {}

    class FakeCollector(HeadlessCollectorMixin):
        def __init__(self, *, log_sink, progress_sink):
            self._init_headless(log_sink=log_sink, progress_sink=progress_sink)

        def run_pipeline(self, url, year, single_page_mode=False):
            observed["collector_type"] = type(self).__name__
            observed["url"] = url
            observed["year"] = year
            observed["single_page_mode"] = single_page_mode
            observed["save_dir"] = cfg.get("save_dir")
            self.log("headless fake pipeline")
            self.progress_set_entries(["unit-a"])
            self.progress_mark_done("unit-a", 1)

    monkeypatch.setattr(
        "webapp.headless.create_headless_collector",
        lambda log_sink, progress_sink: FakeCollector(log_sink=log_sink, progress_sink=progress_sink),
    )
    request = JobCreate(url="https://example.com/report", year="2025", mode="single")
    logs = []
    progress = []

    result = run_headless_job(
        request=request,
        output_dir=tmp_path / "output",
        log_sink=lambda message, level="INFO": logs.append((level, message)),
        progress_sink=lambda event: progress.append(event),
        stop_event=None,
        skip_event=None,
    )

    assert result == {"ok": True, "error": ""}
    assert observed["collector_type"] == "FakeCollector"
    assert observed["url"] == "https://example.com/report"
    assert observed["year"] == "2025"
    assert observed["single_page_mode"] is True
    assert observed["save_dir"] == str(tmp_path / "output")
    assert logs == [("INFO", "headless fake pipeline")]
    assert any(event.get("type") == "entry" and event.get("status") == "completed" for event in progress)


def test_headless_runner_marks_logged_error_as_failed(tmp_path, monkeypatch):
    from webapp.headless import HeadlessCollectorMixin, run_headless_job

    class FakeCollector(HeadlessCollectorMixin):
        def __init__(self, *, log_sink, progress_sink):
            self._init_headless(log_sink=log_sink, progress_sink=progress_sink)

        def run_pipeline(self, url, year, single_page_mode=False):
            self.log("[ERROR] simulated failure")

    monkeypatch.setattr(
        "webapp.headless.create_headless_collector",
        lambda log_sink, progress_sink: FakeCollector(log_sink=log_sink, progress_sink=progress_sink),
    )

    result = run_headless_job(
        request=JobCreate(url="https://example.com", year="2025"),
        output_dir=tmp_path / "output",
        log_sink=lambda message, level="INFO": None,
        progress_sink=lambda event: None,
        stop_event=None,
        skip_event=None,
    )

    assert result["ok"] is False
    assert "logged an error" in result["error"]


def test_headless_runner_marks_progress_failure_as_warning(tmp_path, monkeypatch):
    from webapp.headless import HeadlessCollectorMixin, run_headless_job

    class FakeCollector(HeadlessCollectorMixin):
        def __init__(self, *, log_sink, progress_sink):
            self._init_headless(log_sink=log_sink, progress_sink=progress_sink)

        def run_pipeline(self, url, year, single_page_mode=False):
            self.progress_mark_failed("unit-a")

    monkeypatch.setattr(
        "webapp.headless.create_headless_collector",
        lambda log_sink, progress_sink: FakeCollector(log_sink=log_sink, progress_sink=progress_sink),
    )

    result = run_headless_job(
        request=JobCreate(url="https://example.com", year="2025"),
        output_dir=tmp_path / "output",
        log_sink=lambda message, level="INFO": None,
        progress_sink=lambda event: None,
        stop_event=None,
        skip_event=None,
    )

    assert result["ok"] is True
    assert result["warning"] is True


def test_running_job_download_is_rejected(tmp_path, monkeypatch):
    test_manager = _set_test_manager(tmp_path, monkeypatch)
    job_id = "20260608-000000-running"
    job_dir = test_manager._job_dir(job_id)
    job_dir.mkdir(parents=True)
    test_manager.output_dir(job_id).mkdir(parents=True)
    test_manager._write_json(
        test_manager._meta_path(job_id),
        {
            "job_id": job_id,
            "status": "running",
            "created_at": "2026-06-08T00:00:00+08:00",
            "updated_at": "2026-06-08T00:00:00+08:00",
            "url": "https://example.com",
            "year": "2024",
            "mode": "batch",
            "error": "",
        },
    )
    client = TestClient(app)
    client.get("/t/test-token", follow_redirects=False)

    response = client.get(f"/api/jobs/{job_id}/download")

    assert response.status_code == 409
