import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from webapp.jobs import JobLimitError, JobManager, JobNotFoundError
from webapp.schemas import JobCreate
from webapp.settings import load_settings


settings = load_settings()
manager = JobManager(settings)


async def cleanup_loop():
    while True:
        manager.cleanup_old_jobs()
        await asyncio.sleep(6 * 60 * 60)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    cleanup_task = asyncio.create_task(cleanup_loop())
    try:
        yield
    finally:
        cleanup_task.cancel()


app = FastAPI(title="GovReportCollector Web", lifespan=lifespan)

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


def _normalize_site_profile(profile: str) -> str:
    value = str(profile or "").strip()
    if not value or value == "自动":
        return "AUTO"
    return value


def _normalize_region_text(value: str) -> str:
    return str(value or "").strip()


def _fallback_region_for_profile(profile: str):
    return {
        "南京": ("江苏省", "南京市"),
        "淮安": ("江苏省", "淮安市"),
        "宿迁": ("江苏省", "宿迁市"),
    }.get(profile)


def _display_region(rule):
    profile = _normalize_site_profile(rule.profile)
    province = _normalize_region_text(rule.province)
    city = _normalize_region_text(rule.city)
    fallback = _fallback_region_for_profile(profile)
    if fallback and (not province or province == "未分类"):
        province = fallback[0]
    if fallback and (not city or city == "未分类"):
        city = fallback[1]
    return province or "未分类", city or "未分类"


def list_region_rule_options():
    from rules.loader import RuleLoader

    loader = RuleLoader()
    rules = sorted(
        loader.rules,
        key=lambda item: (
            str(item.province or ""),
            str(item.city or ""),
            str(item.name or ""),
            str(item.domain or ""),
        ),
    )

    city_meta = {}
    for rule in rules:
        province, city = _display_region(rule)
        profile = _normalize_site_profile(rule.profile)
        key = (province, city)
        current = city_meta.get(key)
        if current is None or (current["site_profile"] == "AUTO" and profile != "AUTO"):
            city_meta[key] = {
                "province": province,
                "city": city,
                "site_profile": profile,
            }

    options = []
    for (province, city), meta in sorted(city_meta.items(), key=lambda item: item[0]):
        options.append(
            {
                "value": f"city::{province}::{city}",
                "label": f"{province} / {city} / 全部",
                "site_profile": meta["site_profile"],
                "subregion": "全部",
                "entry_url": "",
            }
        )

    for rule in rules:
        province, city = _display_region(rule)
        name = str(rule.name or "").strip()
        if not name:
            continue
        options.append(
            {
                "value": f"rule::{province}::{city}::{name}::{rule.domain}",
                "label": f"{province} / {city} / {name}",
                "site_profile": _normalize_site_profile(rule.profile),
                "subregion": name,
                "entry_url": str(rule.entry_url or "").strip(),
            }
        )
    return options


def has_access(request: Request) -> bool:
    return bool(settings.public_token) and request.cookies.get("grc_token") == settings.public_token


def require_access(request: Request):
    if not has_access(request):
        raise HTTPException(status_code=404, detail="Not found")


@app.get("/t/{token}")
def token_entry(token: str):
    if not settings.public_token or token != settings.public_token:
        raise HTTPException(status_code=404, detail="Not found")
    response = RedirectResponse(url="/")
    response.set_cookie("grc_token", token, httponly=True, samesite="lax")
    return response


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    if not has_access(request):
        return HTMLResponse("Not found", status_code=404)
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "jobs": manager.list_jobs(),
            "max_active_jobs": settings.max_active_jobs,
            "active_count": manager.active_count(),
            "region_options": list_region_rule_options(),
        },
    )


@app.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_detail(job_id: str, request: Request):
    require_access(request)
    try:
        job = manager.get_job(job_id)
    except JobNotFoundError:
        raise HTTPException(status_code=404, detail="Job not found")
    return templates.TemplateResponse("job.html", {"request": request, "job": job, "job_id": job_id})


@app.get("/api/jobs")
def api_jobs(_access=Depends(require_access)):
    return {"jobs": [job.model_dump() if hasattr(job, "model_dump") else job.dict() for job in manager.list_jobs()]}


@app.get("/api/meta/regions")
def api_region_options(_access=Depends(require_access)):
    return {"regions": list_region_rule_options()}


@app.post("/api/jobs")
def api_create_job(payload: JobCreate, _access=Depends(require_access)):
    try:
        job_id = manager.create_job(payload)
    except JobLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def api_job(job_id: str, _access=Depends(require_access)):
    try:
        return manager.get_job(job_id)
    except JobNotFoundError:
        raise HTTPException(status_code=404, detail="Job not found")


@app.post("/api/jobs/{job_id}/stop")
def api_stop_job(job_id: str, _access=Depends(require_access)):
    try:
        return {"accepted": manager.stop_job(job_id)}
    except JobNotFoundError:
        raise HTTPException(status_code=404, detail="Job not found")


@app.post("/api/jobs/{job_id}/skip")
def api_skip_job(job_id: str, _access=Depends(require_access)):
    try:
        return {"accepted": manager.skip_current(job_id)}
    except JobNotFoundError:
        raise HTTPException(status_code=404, detail="Job not found")


@app.get("/api/jobs/{job_id}/events")
async def api_job_events(job_id: str, request: Request, _access=Depends(require_access)):
    try:
        manager.get_job(job_id)
    except JobNotFoundError:
        raise HTTPException(status_code=404, detail="Job not found")

    async def event_stream():
        while True:
            if await request.is_disconnected():
                break
            try:
                payload = manager.get_job(job_id)
            except JobNotFoundError:
                break
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            if payload["meta"].get("status") != "running":
                break
            await asyncio.sleep(2)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/api/jobs/{job_id}/download")
def api_download_job(job_id: str, _access=Depends(require_access)):
    try:
        zip_path = manager.ensure_zip(job_id)
    except JobNotFoundError:
        raise HTTPException(status_code=404, detail="Job not found")
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not zip_path.exists():
        raise HTTPException(status_code=404, detail="Result not ready")
    return FileResponse(zip_path, filename=f"{job_id}.zip", media_type="application/zip")


@app.post("/api/cleanup")
def api_cleanup(_access=Depends(require_access)):
    return {"removed": manager.cleanup_old_jobs()}


@app.get("/healthz")
def healthz():
    return Response("ok", media_type="text/plain")


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)
