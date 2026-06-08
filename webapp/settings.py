import os
from dataclasses import dataclass
from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _int_env(name: str, default: int) -> int:
    value = os.environ.get(name)
    if not value:
        return default
    try:
        parsed = int(value)
    except ValueError:
        return default
    return parsed if parsed > 0 else default


@dataclass(frozen=True)
class WebSettings:
    data_dir: Path
    public_token: str
    max_active_jobs: int
    retention_days: int


def load_settings() -> WebSettings:
    data_dir = Path(os.environ.get("GRC_DATA_DIR") or (_repo_root() / "web_data"))
    return WebSettings(
        data_dir=data_dir,
        public_token=os.environ.get("GRC_PUBLIC_TOKEN", "").strip(),
        max_active_jobs=_int_env("GRC_MAX_ACTIVE_JOBS", 5),
        retention_days=_int_env("GRC_RETENTION_DAYS", 7),
    )
