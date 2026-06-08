from typing import Literal

from pydantic import BaseModel, Field


class JobCreate(BaseModel):
    url: str = Field(..., min_length=1)
    year: str = Field("2024", min_length=4, max_length=128)
    mode: Literal["batch", "single", "budget"] = "batch"
    include_keywords: str = ""
    exclude_keywords: str = ""
    crawl_interval: float = Field(3, ge=0.1, le=60)
    debug_logs: bool = False
    site_profile: str = "AUTO"
    suqian_subregion: str = "全部"
    ai_model: str = "gpt-5.5"
    openai_api_mode: str = "auto"
    openai_reasoning_effort: str = "xhigh"
    ocr_output_format: Literal["txt", "md"] = "txt"
    enable_image_report_ocr: bool = True
    keep_image_report_images: bool = True
    generate_image_report_metadata: bool = True
    export_only_no_import: bool = True
    budget_report_type: Literal["预算", "决算"] = "预算"
    budget_report_only_unfinished: bool = False


class JobSummary(BaseModel):
    job_id: str
    status: str
    created_at: str
    updated_at: str
    url: str
    year: str
    mode: str
    active: bool = False
    has_result_zip: bool = False
