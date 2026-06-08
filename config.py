import json
import os
import sys
import threading
from contextlib import contextmanager


def _app_base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


CONFIG_FILE = os.path.join(_app_base_dir(), "config.json")


def _bundled_config_file():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        bundled = os.path.join(sys._MEIPASS, "config.json")
        if os.path.exists(bundled):
            return bundled
    return None


DEFAULT_CONFIG = {
    "ms_api_key": "",
    "google_api_key": "",
    "save_dir": "Output",
    "target_year": "2024",
    "crawl_interval": 3,
    "include_keywords": "",
    "exclude_keywords": "",
    "debug_logs": False,
    "site_profile": "AUTO",
    "suqian_subregion": "全部",
    "ai_model": "gpt-5.5",
    "openai_api_key": "",
    "openai_base_url": "https://api.openai.com/v1",
    "openai_api_mode": "auto",
    "openai_reasoning_effort": "xhigh",
    "ocr_output_format": "txt",
    "enable_image_report_ocr": True,
    "keep_image_report_images": True,
    "generate_image_report_metadata": True,
    "export_only_no_import": True,
    "enable_import_to_kirogovcompare": False,
    "kirogovcompare_base_url": "http://localhost:8787",
    "kirogovcompare_dry_run": True,
    "budget_report_mode": False,
    "budget_report_type": "预算",
    "budget_report_only_unfinished": False,
}


AI_MODELS = {
    "GPT-5.5 xHigh (OpenAI-Compatible)": "gpt-5.5",
    "Gemini 2.5 Flash": "gemini-2.5-flash",
    "Qwen2.5-VL-7B (阿里-推荐)": "Qwen/Qwen2.5-VL-7B-Instruct",
    "Qwen2.5-VL-72B (阿里-精细)": "Qwen/Qwen2.5-VL-72B-Instruct",
}


class Config:
    def __init__(self):
        self.data = DEFAULT_CONFIG.copy()
        self._local = threading.local()
        self.load()

    def _override_stack(self):
        stack = getattr(self._local, "override_stack", None)
        if stack is None:
            stack = []
            self._local.override_stack = stack
        return stack

    def load(self):
        config_paths = []
        bundled = _bundled_config_file()
        if bundled:
            config_paths.append(bundled)
        config_paths.append(CONFIG_FILE)

        for path in config_paths:
            if not path or not os.path.exists(path):
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                    self.data.update(saved)
            except Exception as e:
                print(f"Error loading config: {e}")

    def save(self):
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"Error saving config: {e}")

    def get(self, key, default=None):
        stack = self._override_stack()
        if stack and key in stack[-1]:
            return stack[-1].get(key, default)
        return self.data.get(key, default)

    def set(self, key, value):
        stack = self._override_stack()
        if stack:
            stack[-1][key] = value
            return
        self.data[key] = value
        self.save()

    @contextmanager
    def temporary(self, overrides):
        current = self.data.copy()
        stack = self._override_stack()
        if stack:
            current.update(stack[-1])
        current.update(overrides or {})
        stack.append(current)
        try:
            yield
        finally:
            stack.pop()


cfg = Config()
