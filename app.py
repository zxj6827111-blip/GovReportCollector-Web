import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import os
import shutil
import random
import threading
import sys
import time
import json
import re
from collections import deque
from datetime import datetime

# 占位符：后续引入核心模块
# from core.crawler import ...
# from core.orchestrator import ...

from config import cfg

class App:
    def _get_ocr_output_ext(self):
        if hasattr(self, "combo_ocr_output"):
            display = self.combo_ocr_output.get().strip()
            ext = self.ocr_output_format_map.get(display, "")
            if ext in ("txt", "md"):
                return ext
        saved = str(cfg.get("ocr_output_format", "txt") or "txt").lower().strip()
        return "md" if saved == "md" else "txt"

    def _get_bool_option(self, attr_name, config_key, default=False):
        if hasattr(self, attr_name):
            try:
                return bool(getattr(self, attr_name).get())
            except Exception:
                pass
        return bool(cfg.get(config_key, default))

    def _get_selected_ai_model(self):
        try:
            from config import AI_MODELS
            display = self.combo_ai_model.get().strip() if hasattr(self, "combo_ai_model") else ""
            return AI_MODELS.get(display, cfg.get("ai_model", "Qwen/Qwen2.5-VL-7B-Instruct"))
        except Exception:
            return cfg.get("ai_model", "Qwen/Qwen2.5-VL-7B-Instruct")

    def _current_provider_key(self, model_value=None):
        model_value = str(model_value or self._get_selected_ai_model() or "").lower()
        if "gemini" in model_value:
            return "google"
        if model_value.startswith("gpt-") or model_value.startswith("o"):
            return "openai"
        return "modelscope"

    def _provider_key_config_name(self, provider):
        return {
            "modelscope": "ms_api_key",
            "google": "google_api_key",
            "openai": "openai_api_key",
        }.get(provider, "ms_api_key")

    def _capture_provider_fields(self):
        provider = getattr(self, "active_provider", None)
        if not provider:
            return
        if hasattr(self, "entry_provider_key"):
            self.provider_key_values[provider] = self.entry_provider_key.get().strip()
        if hasattr(self, "entry_provider_base_url"):
            self.provider_base_url_values[provider] = self.entry_provider_base_url.get().strip()

    def _render_provider_fields(self, provider):
        if not hasattr(self, "entry_provider_key"):
            return
        self.active_provider = provider
        key_value = self.provider_key_values.get(provider)
        if key_value is None:
            key_value = cfg.get(self._provider_key_config_name(provider), "")
        base_url_value = self.provider_base_url_values.get(provider)
        if base_url_value is None:
            base_url_value = cfg.get("openai_base_url", "https://api.openai.com/v1") if provider == "openai" else ""

        self.entry_provider_key.delete(0, tk.END)
        self.entry_provider_key.insert(0, key_value or "")
        self.entry_provider_base_url.configure(state="normal")
        self.entry_provider_base_url.delete(0, tk.END)
        self.entry_provider_base_url.insert(0, base_url_value or "")
        self.entry_provider_base_url.configure(state="normal" if provider == "openai" else "disabled")

    def _on_ai_model_changed(self, _event=None):
        self._capture_provider_fields()
        provider = self._current_provider_key()
        self._render_provider_fields(provider)

    def _save_provider_fields(self):
        self._capture_provider_fields()
        provider_keys = {
            "modelscope": "ms_api_key",
            "google": "google_api_key",
            "openai": "openai_api_key",
        }
        for provider, config_key in provider_keys.items():
            if provider in self.provider_key_values:
                cfg.set(config_key, self.provider_key_values.get(provider, ""))
        if "openai" in self.provider_base_url_values:
            cfg.set("openai_base_url", self.provider_base_url_values.get("openai", ""))

    def _extract_publish_date_from_html(self, html_text):
        if not html_text:
            return ""
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html_text, "html.parser")
            for tag_name in ("publishtime", "pubtime"):
                tag = soup.find(tag_name)
                if tag:
                    date_value = self._normalize_publish_date(tag.get_text(" ", strip=True))
                    if date_value:
                        return date_value
            text = soup.get_text(" ", strip=True)
            labelled_match = re.search(
                r"(?:公开日期|发布日期|发布时间|发布于)\s*[:：]?\s*(\d{4}[-./年]\d{1,2}[-./月]\d{1,2})",
                text,
            )
            if labelled_match:
                date_value = self._normalize_publish_date(labelled_match.group(1))
                if date_value:
                    return date_value
            meta_names = ("PubDate", "publishdate", "PublishDate", "ArticlePubDate", "PubTime")
            for name in meta_names:
                meta = soup.find("meta", attrs={"name": re.compile(f"^{re.escape(name)}$", re.I)})
                if meta and meta.get("content"):
                    date_value = self._normalize_publish_date(meta.get("content"))
                    if date_value:
                        return date_value
            generic_match = re.search(r"(\d{4}[-./年]\d{1,2}[-./月]\d{1,2})", text)
            if generic_match:
                date_value = self._normalize_publish_date(generic_match.group(1))
                if date_value:
                    return date_value
        except Exception:
            text = re.sub(r"<[^>]+>", " ", html_text)

        patterns = (
            r"(?:公开日期|发布日期|发布时间|发布于)\s*[:：]?\s*(\d{4}[-./年]\d{1,2}[-./月]\d{1,2})",
            r"(\d{4}[-./年]\d{1,2}[-./月]\d{1,2})",
        )
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                date_value = self._normalize_publish_date(match.group(1))
                if date_value:
                    return date_value
        return ""

    def _normalize_publish_date(self, value):
        text = str(value or "").strip()
        if not text:
            return ""
        match = re.search(r"(\d{4})[-./年](\d{1,2})[-./月](\d{1,2})", text)
        if not match:
            return ""
        return f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"

    def _toggle_budget_type_state(self):
        enabled = bool(self.var_budget_report_mode.get()) if hasattr(self, "var_budget_report_mode") else False
        if hasattr(self, "combo_budget_type"):
            state = "readonly" if enabled else "disabled"
            self.combo_budget_type.configure(state=state)
        if hasattr(self, "cb_budget_only_unfinished"):
            self.cb_budget_only_unfinished.configure(state=("normal" if enabled else "disabled"))

    def _get_budget_report_type(self):
        if hasattr(self, "combo_budget_type"):
            value = self.combo_budget_type.get().strip()
            if value in ("\u9884\u7b97", "\u51b3\u7b97"):
                return value
        saved = str(cfg.get("budget_report_type", "\u9884\u7b97") or "\u9884\u7b97").strip()
        return saved if saved in ("\u9884\u7b97", "\u51b3\u7b97") else "\u9884\u7b97"

    def _get_budget_only_unfinished(self):
        if hasattr(self, "var_budget_only_unfinished"):
            return bool(self.var_budget_only_unfinished.get())
        return bool(cfg.get("budget_report_only_unfinished", False))

    def clear_budget_resume_state(self):
        title = "\u6e05\u7a7a\u589e\u91cf\u72b6\u6001"
        confirm = messagebox.askyesno(
            title,
            "\u5c06\u5220\u9664\u201c\u9884\u7b97/\u51b3\u7b97\u201d\u7684\u589e\u91cf\u72b6\u6001\u6587\u4ef6\uff0c"
            "\u4e0b\u6b21\u4f1a\u6309\u5168\u91cf\u65b9\u5f0f\u6293\u53d6\u3002\n\n"
            "\u662f\u5426\u7ee7\u7eed\uff1f",
        )
        if not confirm:
            return

        save_dir_base = cfg.get("save_dir", "Output")
        if hasattr(self, "label_dir"):
            current_dir = self.label_dir.cget("text")
            if current_dir:
                save_dir_base = current_dir

        removed_paths = []
        failed_paths = []

        for report_type in ("\u9884\u7b97", "\u51b3\u7b97"):
            report_root = os.path.join(
                save_dir_base,
                "\u4e0a\u6d77\u5e02",
                "\u4e0a\u6d77\u5e02",
                "\u666e\u9640\u533a",
                "\u9884\u51b3\u7b97\u62a5\u544a",
                report_type,
            )
            state_file = os.path.join(report_root, f"\u6293\u53d6\u72b6\u6001_{report_type}.json")
            if os.path.exists(state_file):
                try:
                    os.remove(state_file)
                    removed_paths.append(state_file)
                    self.log(f"[OK] Removed state file: {state_file}")
                except Exception as e:
                    failed_paths.append((state_file, str(e)))
                    self.log(f"[WARN] Failed to remove state file: {state_file} ({e})")

            if os.path.isdir(report_root):
                for name in os.listdir(report_root):
                    if not name.startswith("\u5f85\u590d\u6293\u5355\u4f4d_") or not name.endswith(".xlsx"):
                        continue
                    pending_file = os.path.join(report_root, name)
                    try:
                        os.remove(pending_file)
                        removed_paths.append(pending_file)
                        self.log(f"[OK] Removed pending list: {pending_file}")
                    except Exception as e:
                        failed_paths.append((pending_file, str(e)))
                        self.log(f"[WARN] Failed to remove pending list: {pending_file} ({e})")

        if failed_paths:
            messagebox.showwarning(
                title,
                f"\u5df2\u5220\u9664 {len(removed_paths)} \u4e2a\u6587\u4ef6\uff0c"
                f"\u4f46 {len(failed_paths)} \u4e2a\u6587\u4ef6\u5220\u9664\u5931\u8d25\uff0c"
                "\u8bf7\u67e5\u770b\u65e5\u5fd7\u3002",
            )
            return

        if removed_paths:
            messagebox.showinfo(
                title,
                f"\u5df2\u6e05\u7a7a\u589e\u91cf\u72b6\u6001\uff0c\u5171\u5220\u9664 {len(removed_paths)} \u4e2a\u6587\u4ef6\u3002",
            )
        else:
            messagebox.showinfo(
                title,
                "\u672a\u627e\u5230\u53ef\u5220\u9664\u7684\u589e\u91cf\u72b6\u6001\u6587\u4ef6\u3002",
            )

    def _parse_target_years(self, year_text):
        raw = str(year_text or "").strip()
        if not raw:
            return []
        normalized = (
            raw.replace("\uFF0C", ",")
            .replace("\u3001", ",")
            .replace("\uFF1B", ",")
            .replace(";", ",")
            .replace("\uFF5E", "-")
            .replace("~", "-")
            .replace("\u81F3", "-")
        )
        years = set()
        for token in [t.strip() for t in normalized.split(",") if t.strip()]:
            m = re.fullmatch(r"(20\d{2})\s*-\s*(20\d{2})", token)
            if m:
                start = int(m.group(1))
                end = int(m.group(2))
                if start > end:
                    start, end = end, start
                if end - start <= 20:
                    for y in range(start, end + 1):
                        years.add(str(y))
                continue
            for y in re.findall(r"(20\d{2})", token):
                years.add(y)
        return sorted(years)

    def _sanitize_filename(self, value, max_len=160):
        safe = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(value or "").strip())
        safe = re.sub(r"\s+", " ", safe).strip().strip(".")
        if not safe:
            safe = "report"
        return safe[:max_len].rstrip(" .")

    def _clean_visible_text(self, value):
        return re.sub(r"\s+", " ", str(value or "")).strip()

    def _extract_article_title(self, soup, fallback=""):
        candidates = []
        for attrs in ({"name": "ArticleTitle"}, {"property": "og:title"}, {"name": "title"}):
            meta = soup.find("meta", attrs=attrs)
            if meta and meta.get("content"):
                candidates.append(meta.get("content"))
        for selector in (".nr-bt", ".bt", ".cont-title", "h1", "h2", "title"):
            node = soup.select_one(selector)
            if node:
                candidates.append(node.get_text(" ", strip=True))
        if fallback:
            candidates.append(fallback)
        for raw in candidates:
            title = self._clean_visible_text(raw)
            if title:
                return title
        return "单页下载"

    def _score_article_node(self, node):
        from bs4 import BeautifulSoup

        fragment = BeautifulSoup(str(node or ""), "html.parser")
        for bad in fragment.find_all(["script", "style", "noscript", "iframe"]):
            bad.decompose()
        text = self._clean_visible_text(fragment.get_text(" ", strip=True))
        text_len = len(text)
        links = fragment.find_all("a", href=True)
        pdf_link_count = 0
        for a in links:
            href = (a.get("href") or "").lower()
            link_text = a.get_text(" ", strip=True).lower()
            if ".pdf" in href or ".pdf" in link_text:
                pdf_link_count += 1
        paragraph_count = sum(
            1 for p in fragment.find_all(["p", "div"]) if len(self._clean_visible_text(p.get_text(" ", strip=True))) >= 20
        )
        table_count = len(fragment.find_all("table"))
        marker = " ".join(
            [
                getattr(node, "name", "") or "",
                node.get("id") or "",
                " ".join(node.get("class") or []),
            ]
        ).lower()
        noise_hints = (
            "nav", "menu", "footer", "header", "share", "bdshare", "fenxiang",
            "breadcrumb", "position", "route", "side", "sidebar", "toolbar",
        )
        score = min(text_len, 5000) + paragraph_count * 80 + table_count * 160
        if any(hint in marker for hint in noise_hints):
            score -= 1200
        if pdf_link_count and text_len < 350:
            score += 120
        return {
            "node": node,
            "text": text,
            "text_len": text_len,
            "paragraph_count": paragraph_count,
            "table_count": table_count,
            "link_count": len(links),
            "pdf_link_count": pdf_link_count,
            "score": score,
        }

    def _select_article_container(self, soup):
        selectors = [
            "#zoomcon",
            "#zoom",
            "#article",
            "#content",
            ".article-content",
            ".TRS_Editor",
            ".ucapcontent",
            ".wz3",
            ".nr-zw",
            ".zwgk",
            ".article",
            ".content",
            ".content-wrap",
            ".main-content",
            ".detail-content",
            ".news-content",
        ]
        candidates = []
        seen = set()
        for selector in selectors:
            try:
                nodes = soup.select(selector)
            except Exception:
                nodes = []
            for node in nodes[:8]:
                marker = id(node)
                if marker in seen:
                    continue
                seen.add(marker)
                candidates.append(self._score_article_node(node))
        if candidates:
            return max(candidates, key=lambda item: item.get("score", 0))
        node = soup.body or soup
        return self._score_article_node(node)

    def _is_pdf_only_article(self, article_info, pdf_links):
        if not pdf_links:
            return False
        text = self._clean_visible_text((article_info or {}).get("text", ""))
        compact_text = re.sub(r"\s+", "", text)
        non_pdf_text = compact_text
        for pdf in pdf_links:
            for raw in (pdf.get("name"), os.path.basename(str(pdf.get("url") or ""))):
                value = re.sub(r"\s+", "", str(raw or ""))
                if value:
                    non_pdf_text = non_pdf_text.replace(value, "")
        for token in (
            "PDF", "pdf", "附件", "下载", "点击", "查看", "打开", "文件",
            "年度报告", "政府信息公开工作年度报告",
        ):
            non_pdf_text = non_pdf_text.replace(token, "")
        non_pdf_text = re.sub(r"[：:，,。.;；、\-_—（）()《》【】\[\]\s]+", "", non_pdf_text)
        text_len = len(compact_text)
        non_pdf_len = len(non_pdf_text)
        paragraph_count = int((article_info or {}).get("paragraph_count", 0) or 0)
        article_pdf_count = int((article_info or {}).get("pdf_link_count", 0) or 0)
        if article_pdf_count >= 1 and text_len <= 500 and non_pdf_len <= 80:
            return True
        if text_len <= 160 and non_pdf_len <= 100:
            return True
        if paragraph_count <= 3 and text_len <= 700 and non_pdf_len <= 120:
            return True
        return False

    def _clean_article_html(self, node, base_url):
        from bs4 import BeautifulSoup
        from urllib.parse import urljoin

        fragment = BeautifulSoup(str(node or ""), "html.parser")
        for bad in fragment.find_all(["script", "style", "noscript", "iframe"]):
            bad.decompose()
        for tag in fragment.find_all(True):
            for attr in list(tag.attrs):
                if str(attr).lower().startswith("on"):
                    del tag.attrs[attr]
            for attr in ("href", "src"):
                if tag.has_attr(attr):
                    tag[attr] = urljoin(base_url, tag.get(attr) or "")
        return str(fragment)

    def _build_clean_single_page_html(self, source_url, title, article_info):
        import html

        safe_title = self._clean_visible_text(title) or "单页下载"
        node = (article_info or {}).get("node")
        article_html = self._clean_article_html(node, source_url) if node else ""
        if not article_html:
            article_html = "<p>未识别到正文内容。</p>"
        return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>{html.escape(safe_title)}</title>
<style>
body {{ font-family: "Microsoft YaHei", Arial, sans-serif; max-width: 980px; margin: 32px auto; line-height: 1.75; color: #222; }}
h1 {{ font-size: 26px; text-align: center; margin: 24px 0; }}
.source {{ background: #f6f8fa; border: 1px solid #d8dee4; padding: 10px 12px; margin-bottom: 24px; word-break: break-all; }}
table {{ border-collapse: collapse; max-width: 100%; }}
td, th {{ border: 1px solid #999; padding: 4px 8px; }}
img {{ max-width: 100%; height: auto; }}
</style>
</head>
<body>
<h1>{html.escape(safe_title)}</h1>
<div class="source">来源：<a href="{html.escape(source_url, quote=True)}">{html.escape(source_url)}</a></div>
{article_html}
</body>
</html>"""

    def _process_single_page_download(
        self,
        url,
        year,
        save_dir,
        headers,
        rule,
        enable_image_report_ocr,
        keep_image_report_images,
        generate_image_report_metadata,
        manifest_records,
    ):
        import requests
        from bs4 import BeautifulSoup
        from urllib.parse import urlsplit
        from processors.image_report_exporter import detect_image_report, export_image_report_package

        if url.lower().endswith(".pdf"):
            self.log("  -> 检测到直接 PDF 链接，下载 PDF...")
            filename_base = os.path.basename(urlsplit(url).path) or "single_page"
            pdf_path = self._download_pdf_file_with_browser_fallback(
                url,
                save_dir,
                filename_base,
                headers=headers,
                referer=url,
            )
            if pdf_path:
                self.log(f"  -> PDF 保存成功: {pdf_path}")
                return True
            self.log("  -> PDF 下载失败")
            return False

        response = requests.get(url, headers=headers, timeout=30, verify=False)
        if response.status_code != 200:
            self.log(f"  -> 页面抓取失败: 状态码={response.status_code}")
            return False
        if response.encoding is None or response.encoding.lower() == "iso-8859-1":
            response.encoding = response.apparent_encoding

        html_text = response.text
        soup = BeautifulSoup(html_text, "html.parser")
        title = self._extract_article_title(soup, "单页下载")
        safe_title = self._sanitize_filename(title, max_len=80)
        article_info = self._select_article_container(soup)
        container = article_info.get("node") or soup.body or soup
        text_content = article_info.get("text", "")
        text_len = int(article_info.get("text_len", 0) or 0)

        pdf_links = self._extract_pdf_links_from_detail(
            url,
            headers=headers,
            fallback_name=safe_title,
            html_text=html_text,
        )

        if self._is_pdf_only_article(article_info, pdf_links):
            self.log(f"  -> 检测到附件型页面，发现 {len(pdf_links)} 个 PDF，优先下载附件...")
            pdf_saved = 0
            for idx, pdf in enumerate(pdf_links, 1):
                pdf_url = str(pdf.get("url") or "").strip()
                if not pdf_url:
                    continue
                pdf_name_base = safe_title if len(pdf_links) == 1 else f"{safe_title}_Att{idx}"
                local_path = self._download_pdf_file_with_browser_fallback(
                    pdf_url,
                    save_dir,
                    pdf_name_base,
                    headers=headers,
                    referer=url,
                )
                if local_path:
                    pdf_saved += 1
                    self.log(f"  -> PDF 下载成功: {local_path}")
            if pdf_saved > 0:
                return True
            self.log("  -> PDF 附件下载失败，回退为 HTML 处理")

        detection = detect_image_report(html_text, url, title=safe_title)
        img_stats = self._analyze_container_images(container)
        raw_img_count = img_stats["img_count"]
        img_count = img_stats["content_img_count"]
        img_ref_score = img_stats["img_ref_score"]
        table_hint_score = img_stats["table_hint_score"]
        large_img_count = img_stats["large_img_count"]

        combined_text = f"{title}{text_content}"
        annual_keywords = ["政府信息公开年报", "政府信息公开工作年度报告", "年报", "年度报告"]
        has_annual = any(k in combined_text for k in annual_keywords)
        hint_score = img_ref_score + table_hint_score + (large_img_count * 2)

        need_ocr = bool(detection.get("ocr_required")) and enable_image_report_ocr
        if img_count >= 1 and text_len < 400 and enable_image_report_ocr:
            need_ocr = True
        elif img_ref_score >= 5 and text_len < 1000 and enable_image_report_ocr:
            need_ocr = True
        elif has_annual and hint_score >= 3 and text_len < 8000 and enable_image_report_ocr:
            need_ocr = True
        elif has_annual and img_count >= 2 and text_len < 3000 and enable_image_report_ocr:
            need_ocr = True

        source_type = "image_report" if need_ocr else "html"
        self.log(
            "  -> 分析结果: "
            f"source_type={source_type}, image_count={img_count}, text_length={text_len}, "
            f"ocr_required={str(need_ocr).lower()}, raw_images={raw_img_count}, "
            f"img_score={img_ref_score}, table_hint={table_hint_score}, "
            f"large_img={large_img_count}, pdf_links={len(pdf_links)}"
        )

        if need_ocr:
            self.log("  -> 检测到图片型年报，导出 Markdown 导入包...")
            result = export_image_report_package(
                source_url=url,
                html_text=html_text,
                output_dir=save_dir,
                filename_base=safe_title,
                title=safe_title,
                region_name=(getattr(rule, "name", "") if rule else ""),
                unit_name="",
                year=year,
                log_func=self.log,
                enable_ocr=enable_image_report_ocr,
                keep_images=keep_image_report_images,
                generate_metadata=generate_image_report_metadata,
            )
            manifest_records.append({
                "source_url": url,
                "markdown_path": result.get("markdown_path"),
                "metadata_path": result.get("metadata_path"),
                "quality_status": result.get("quality_status"),
                "warnings": result.get("warnings", []),
            })
            self.log(f"  -> OCR质量状态: {result.get('quality_status')}")
            return bool(result.get("ok")) or result.get("quality_status") != "failed"

        html_path = os.path.join(save_dir, f"{safe_title}.html")
        final_html = self._build_clean_single_page_html(url, title, article_info)
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(final_html)
        self.log(f"  -> HTML 保存成功: {html_path}")
        return True

    def _normalize_putuo_org_name(self, value):
        text = str(value or "").strip()
        if not text:
            return ""
        text = re.sub(r"[（(]\s*本部\s*[）)]", "", text)
        text = re.sub(r"[（(].*?[）)]", "", text)
        text = re.sub(r"\s+", "", text)
        return text

    def _infer_putuo_report_scope(self, department_name, unit_name, report_title):
        title = str(report_title or "").strip()
        if "部门" in title:
            return "部门"
        if "单位" in title:
            return "单位"

        unit_text = str(unit_name or "").strip()
        dept_norm = self._normalize_putuo_org_name(department_name)
        unit_norm = self._normalize_putuo_org_name(unit_name)

        if unit_norm and dept_norm and unit_norm != dept_norm:
            return "单位"
        if "本部" in unit_text or "本级" in title:
            return "单位"
        return "部门"

    def _load_putuo_budget_result_records(self, excel_path):
        import openpyxl

        if not excel_path or not os.path.exists(excel_path):
            return []

        wb = openpyxl.load_workbook(excel_path, read_only=True, data_only=True)
        ws = wb.active
        rows = ws.iter_rows(values_only=True)
        header = next(rows, None)
        if not header:
            return []

        index_map = {str(name or "").strip(): idx for idx, name in enumerate(header)}

        def get_value(row, *names):
            for name in names:
                idx = index_map.get(name)
                if idx is None or idx >= len(row):
                    continue
                value = row[idx]
                return "" if value is None else str(value)
            return ""

        records = []
        for row in rows:
            if not row or not any(v not in (None, "") for v in row):
                continue

            department_name = get_value(row, "部门")
            unit_name = get_value(row, "单位")
            report_title = get_value(row, "标题")
            record = {
                "department_name": department_name,
                "unit_name": unit_name,
                "report_scope": get_value(row, "口径", "部门/单位") or self._infer_putuo_report_scope(department_name, unit_name, report_title),
                "report_title": report_title,
                "year": get_value(row, "年份"),
                "report_type": get_value(row, "类型"),
                "status": get_value(row, "状态") or "已下载",
                "pub_date": get_value(row, "发布日期"),
                "detail_url": get_value(row, "详情页"),
                "pdf_url": get_value(row, "PDF链接"),
                "local_path": get_value(row, "本地路径"),
            }
            records.append(record)
        return records

    def _load_putuo_unit_catalog_rows(self, excel_path):
        import openpyxl

        if not excel_path or not os.path.exists(excel_path):
            return []

        wb = openpyxl.load_workbook(excel_path, read_only=True, data_only=True)
        ws = wb.active
        rows = ws.iter_rows(values_only=True)
        header = next(rows, None)
        if not header:
            return []

        index_map = {str(name or "").strip(): idx for idx, name in enumerate(header)}

        def get_value(row, name):
            idx = index_map.get(name)
            if idx is None or idx >= len(row):
                return ""
            value = row[idx]
            return "" if value is None else str(value)

        records = []
        for row in rows:
            if not row or not any(v not in (None, "") for v in row):
                continue
            records.append(
                {
                    "department_name": get_value(row, "部门"),
                    "unit_name": get_value(row, "单位"),
                    "channel_id": get_value(row, "ChannelID"),
                    "url": get_value(row, "URL"),
                    "depth": get_value(row, "Depth"),
                }
            )
        return records

    def _load_putuo_retry_targets(self, save_root, report_type, years):
        year_label = "_".join(years)
        excel_path = os.path.join(save_root, f"采集清单_{report_type}_{year_label}.xlsx")
        unit_catalog_path = os.path.join(save_root, "单位清单.xlsx")

        existing_records = self._load_putuo_budget_result_records(excel_path)
        if not existing_records:
            return [], [], set(), []

        pending_rows = [
            row for row in existing_records
            if row.get("report_type") == report_type
            and row.get("year") in years
            and str(row.get("status") or "").strip() == "未上传"
        ]
        if not pending_rows:
            return [], existing_records, set(), []

        catalog_rows = self._load_putuo_unit_catalog_rows(unit_catalog_path)
        catalog_map = {
            (row.get("department_name", ""), row.get("unit_name", "")): row
            for row in catalog_rows
            if row.get("channel_id")
        }

        retry_targets = []
        replace_keys = set()
        unresolved = []
        for row in pending_rows:
            replace_key = (
                row.get("department_name", ""),
                row.get("unit_name", ""),
                row.get("year", ""),
                row.get("report_type", ""),
            )
            replace_keys.add(replace_key)

            catalog_row = catalog_map.get((row.get("department_name", ""), row.get("unit_name", "")))
            if not catalog_row:
                unresolved.append(replace_key)
                continue

            retry_targets.append(
                {
                    "department_name": row.get("department_name", ""),
                    "name": row.get("unit_name", ""),
                    "channel_id": catalog_row.get("channel_id", ""),
                    "url": catalog_row.get("url", ""),
                    "depth": catalog_row.get("depth", ""),
                }
            )

        return retry_targets, existing_records, replace_keys, unresolved

    def _extract_putuo_channel_id(self, html_text):
        if not html_text:
            return None
        match = re.search(r"""ids\s*:\s*['"]?(\d+)['"]?""", html_text, re.I)
        return match.group(1) if match else None

    def _extract_putuo_page_name(self, html_text, page_url, fallback_name=""):
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html_text, "html.parser")
            if soup.title and soup.title.string:
                title = soup.title.string.strip()
                title = title.replace("_上海普陀", "").strip()
                if title:
                    return title
        except Exception:
            pass
        if fallback_name:
            return fallback_name
        try:
            from urllib.parse import urlsplit
            path = (urlsplit(page_url).path or "").strip("/")
            if path:
                seg = path.split("/")[-2] if path.endswith("/index.html") and "/" in path else path.split("/")[-1]
                return seg or "未知单位"
        except Exception:
            pass
        return "未知单位"

    def _looks_like_putuo_index_url(self, url):
        try:
            from urllib.parse import urlsplit
            parts = urlsplit(url)
            host = (parts.netloc or "").lower()
            path = (parts.path or "").lower()
            if not host.endswith("shpt.gov.cn"):
                return False
            return path.startswith("/zhengwu/") and path.endswith("/index.html")
        except Exception:
            return False

    def _looks_like_putuo_department_root_url(self, url):
        try:
            from urllib.parse import urlsplit
            parts = urlsplit(url)
            host = (parts.netloc or "").lower()
            path = (parts.path or "").lower()
            if not host.endswith("shpt.gov.cn"):
                return False
            if not (path.startswith("/zhengwu/") and path.endswith("/index.html")):
                return False
            return any(
                path.endswith(suffix)
                for suffix in (
                    "-zfbm/index.html",
                    "-dwbm/index.html",
                    "-jdz/index.html",
                    "-rdzx/index.html",
                    "-rmtt/index.html",
                )
            )
        except Exception:
            return False

    def _is_putuo_budget_index_url(self, url):
        try:
            from urllib.parse import urlsplit
            parts = urlsplit(str(url or "").strip())
            host = (parts.netloc or "").lower()
            path = (parts.path or "").lower()
            return host.endswith("shpt.gov.cn") and path == "/zhengwu/zfbm-czyjs/index.html"
        except Exception:
            return False

    def _normalize_putuo_page_title(self, title):
        text = str(title or "").strip()
        if not text:
            return ""
        for suffix in ("_上海普陀", "—上海普陀", "-上海普陀"):
            if text.endswith(suffix):
                text = text[: -len(suffix)].strip()
        return text

    def _collect_putuo_department_roots(self, start_url, headers):
        from urllib.parse import urljoin
        import requests
        from bs4 import BeautifulSoup

        resp = requests.get(start_url, headers=headers, timeout=20, verify=False)
        if resp.status_code != 200 or not resp.text:
            raise RuntimeError(f"Failed to open start page: HTTP {resp.status_code}")

        soup = BeautifulSoup(resp.text, "html.parser")
        roots = []
        seen_urls = set()
        for a in soup.find_all("a", href=True):
            href = (a.get("href") or "").strip()
            if not href:
                continue
            full_url = urljoin(start_url, href)
            if full_url in seen_urls:
                continue
            if not self._looks_like_putuo_department_root_url(full_url):
                continue
            seen_urls.add(full_url)
            roots.append(
                {
                    "name": self._normalize_putuo_page_title(a.get_text(" ", strip=True) or a.get("title") or ""),
                    "url": full_url,
                }
            )
        roots.sort(key=lambda x: x.get("name") or "")
        return roots

    def _is_putuo_department_budget_title(self, title, report_type):
        text = str(title or "").strip()
        if not self._is_budget_report_title(text, report_type):
            return False
        # 普陀部分栏目标题只写“2026年度预算/决算”，不带“单位/部门”字样。
        # 这类页面本身就是预决算栏目，命中年份和预算/决算关键字即可视为有效材料。
        return True

    def _is_budget_report_title(self, title, report_type):
        text = str(title or "").strip()
        if not text:
            return False
        if report_type == "预算":
            return "预算" in text and "决算" not in text
        return "决算" in text

    def _format_putuo_publish_date(self, raw_value):
        if raw_value in (None, ""):
            return ""
        if isinstance(raw_value, (int, float)):
            ts = float(raw_value)
            if ts > 1e12:
                ts /= 1000.0
            try:
                return time.strftime("%Y-%m-%d", time.localtime(ts))
            except Exception:
                return ""
        raw_str = str(raw_value).strip()
        if not raw_str:
            return ""
        if re.match(r"\d{4}-\d{2}-\d{2}", raw_str):
            return raw_str[:10]
        if raw_str.isdigit():
            try:
                ts = float(raw_str)
                if ts > 1e12:
                    ts /= 1000.0
                return time.strftime("%Y-%m-%d", time.localtime(ts))
            except Exception:
                return ""
        return ""

    def _extract_pdf_links_from_detail(self, detail_url, headers, fallback_name="", html_text=None):
        from urllib.parse import parse_qs, unquote, urljoin, urlsplit
        import requests
        from bs4 import BeautifulSoup

        if detail_url.lower().endswith(".pdf"):
            return [{"name": fallback_name or "附件", "url": detail_url}]

        def normalize_pdf_url(raw_url):
            full_url = urljoin(detail_url, raw_url)
            try:
                parts = urlsplit(full_url)
                query = parse_qs(parts.query or "")
                file_values = query.get("file") or query.get("url")
                if file_values and ("viewer.html" in parts.path.lower() or "pdfjs" in parts.path.lower()):
                    real_pdf = unquote(file_values[0] or "").strip()
                    if real_pdf:
                        return urljoin(full_url, real_pdf)
            except Exception:
                pass
            return full_url

        if html_text is None:
            try:
                resp = requests.get(detail_url, headers=headers, timeout=30, verify=False)
                if resp.status_code != 200:
                    return []
                html_text = resp.text
            except Exception:
                return []

        found = []
        seen = set()

        try:
            soup = BeautifulSoup(html_text, "html.parser")
            for a in soup.find_all("a", href=True):
                href = (a.get("href") or "").strip()
                if ".pdf" not in href.lower():
                    continue
                full_url = normalize_pdf_url(href)
                if full_url in seen:
                    continue
                seen.add(full_url)
                name = a.get_text(" ", strip=True) or fallback_name or os.path.basename(full_url)
                found.append({"name": name, "url": full_url})
        except Exception:
            pass

        if found:
            return found

        for match in re.finditer(r"""['"]([^'"]+\.pdf(?:\?[^'"]*)?)['"]""", html_text, re.I):
            full_url = normalize_pdf_url(match.group(1))
            if full_url in seen:
                continue
            seen.add(full_url)
            found.append({"name": fallback_name or os.path.basename(full_url), "url": full_url})
        return found

    def _download_pdf_file(self, pdf_url, save_dir, filename_base, headers, browser_fetcher=None, referer=None):
        import requests

        try:
            resp = requests.get(pdf_url, headers=headers, timeout=60, verify=False)
            if resp.status_code == 200 and len(resp.content) >= 256:
                content = resp.content
            else:
                self.log(f"  -> PDF 直连下载结果异常，准备尝试浏览器兜底: status={resp.status_code}, size={len(resp.content)}")
        except Exception as e:
            self.log(f"  -> PDF 下载失败: {e}")
            return None

        if resp.status_code != 200 or len(resp.content) < 256:
            self.log(f"  -> PDF 下载失败: status={resp.status_code}, size={len(resp.content)}")
            return None

        os.makedirs(save_dir, exist_ok=True)

        filename = self._sanitize_filename(filename_base, max_len=140)
        if not filename.lower().endswith(".pdf"):
            filename = f"{filename}.pdf"
        target = os.path.join(save_dir, filename)

        base, ext = os.path.splitext(target)
        seq = 2
        while os.path.exists(target):
            target = f"{base}_{seq}{ext}"
            seq += 1

        try:
            with open(target, "wb") as f:
                f.write(resp.content)
            return target
        except Exception as e:
            self.log(f"  -> PDF 保存失败: {e}")
            return None

    def _download_pdf_file_with_browser_fallback(self, pdf_url, save_dir, filename_base, headers, browser_fetcher=None, referer=None):
        import requests

        def _looks_like_pdf_bytes(data):
            if not data:
                return False
            head = data[:16].lstrip()
            return head.startswith(b"%PDF")

        content = None
        try:
            resp = requests.get(pdf_url, headers=headers, timeout=60, verify=False)
            if resp.status_code == 200 and len(resp.content) >= 256 and _looks_like_pdf_bytes(resp.content):
                content = resp.content
            else:
                self.log(f"  -> PDF 直连下载结果异常，准备尝试浏览器兜底: status={resp.status_code}, size={len(resp.content)}")
        except Exception as e:
            self.log(f"  -> PDF 直连下载失败: {e}")

        if content is None and callable(browser_fetcher):
            try:
                content = browser_fetcher(pdf_url, referer=referer or pdf_url, min_bytes=256)
                if content and _looks_like_pdf_bytes(content):
                    self.log(f"  -> 浏览器兜底下载成功: {len(content)} bytes")
                else:
                    content = None
            except Exception as e:
                self.log(f"  -> 浏览器兜底下载失败: {e}")

        if not content or len(content) < 256:
            return None

        os.makedirs(save_dir, exist_ok=True)

        filename = self._sanitize_filename(filename_base, max_len=140)
        if not filename.lower().endswith(".pdf"):
            filename = f"{filename}.pdf"
        target = os.path.join(save_dir, filename)

        base, ext = os.path.splitext(target)
        seq = 2
        while os.path.exists(target):
            target = f"{base}_{seq}{ext}"
            seq += 1

        try:
            with open(target, "wb") as f:
                f.write(content)
            return target
        except Exception as e:
            self.log(f"  -> PDF 保存失败: {e}")
            return None

    def _collect_putuo_budget_channels(self, start_url, headers, max_depth=3, max_nodes=1200):
        from urllib.parse import urljoin, urlsplit, urlunsplit
        import requests
        from bs4 import BeautifulSoup

        queue = deque([(start_url, 0, "")])
        visited = set()
        channels = []
        seen_channel_ids = set()
        scanned_nodes = 0

        skip_paths = {
            "/",
            "/zhengwu/",
            "/zhengwu/czzj/index.html",
            "/zhengwu/czyjs-czzj/index.html",
            "/zhengwu/zfbm-czyjs/index.html",
            "/zhengwu/dwbm-czyjs/index.html",
            "/zhengwu/jdz-czyjs/index.html",
            "/zhengwu/rdzx-czyjs/index.html",
            "/zhengwu/rmtt-czyjs/index.html",
        }

        while queue:
            if hasattr(self, "stop_event") and self.stop_event and self.stop_event.is_set():
                break

            if scanned_nodes >= max_nodes:
                self.log(f"  -> Unit discovery reached max nodes ({max_nodes}), stop early")
                break

            page_url, depth, name_hint = queue.popleft()
            try:
                parts = urlsplit(page_url)
                canonical = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
            except Exception:
                canonical = page_url

            if canonical in visited:
                continue
            visited.add(canonical)
            scanned_nodes += 1

            html_text = None
            last_error = None
            for attempt in range(2):
                try:
                    resp = requests.get(page_url, headers=headers, timeout=18, verify=False)
                    if resp.status_code == 200 and resp.text:
                        html_text = resp.text
                        break
                    last_error = f"HTTP {resp.status_code}"
                except Exception as e:
                    last_error = str(e)
                time.sleep(0.2 * (attempt + 1))

            if not html_text:
                self.log(f"  -> Skip page: {page_url} ({last_error})")
                continue

            page_name = self._extract_putuo_page_name(html_text, page_url, fallback_name=name_hint)
            if scanned_nodes <= 10 or scanned_nodes % 25 == 0:
                self.log(
                    f"  -> Discovery progress: scanned={scanned_nodes}, depth={depth}, "
                    f"units={len(channels)}, queue={len(queue)}"
                )

            channel_id = self._extract_putuo_channel_id(html_text)
            if channel_id and channel_id not in seen_channel_ids:
                seen_channel_ids.add(channel_id)
                channels.append(
                    {
                        "channel_id": str(channel_id),
                        "url": page_url,
                        "name": page_name,
                        "depth": depth,
                    }
                )

            # 子页面经常带有“返回党委部门/财政预决算”等总栏目链接。
            # 如果当前页面本身已经是可查询 channel，且没有明确的 _blank 下级栏目，
            # 再继续跟这些普通 index 链接会把别的部门整批卷进来。
            if depth > 0 and channel_id:
                try:
                    soup = BeautifulSoup(html_text, "html.parser")
                    has_blank_child = any(
                        ((a.get("target") or "").strip().lower() == "_blank")
                        and self._looks_like_putuo_index_url(urljoin(page_url, (a.get("href") or "").strip()))
                        for a in soup.find_all("a", href=True)
                    )
                except Exception:
                    has_blank_child = False
                if not has_blank_child:
                    continue

            if depth >= max_depth:
                continue

            try:
                soup = BeautifulSoup(html_text, "html.parser")
            except Exception:
                continue

            links = []
            blank_links = []
            for a in soup.find_all("a", href=True):
                href = (a.get("href") or "").strip()
                if not href or href.startswith("#") or href.lower().startswith("javascript"):
                    continue

                full_url = urljoin(page_url, href)
                if full_url == page_url:
                    continue
                if not self._looks_like_putuo_index_url(full_url):
                    continue

                try:
                    p = urlsplit(full_url)
                    if (p.path or "").lower() in skip_paths:
                        continue
                except Exception:
                    pass

                link_name = (a.get_text(" ", strip=True) or a.get("title") or "").strip()
                if depth == 0 and link_name in ("??", "??", "????", "?????", "????"):
                    continue

                target_blank = (a.get("target") or "").strip().lower() == "_blank"
                row = (full_url, link_name, target_blank)
                links.append(row)
                if target_blank:
                    blank_links.append(row)

            if blank_links:
                links = blank_links

            uniq_links = []
            seen_urls = set()
            for child_url, child_name, _ in links:
                if child_url in seen_urls:
                    continue
                seen_urls.add(child_url)
                uniq_links.append((child_url, child_name))

            if len(uniq_links) > 300:
                uniq_links = uniq_links[:300]

            for child_url, child_name in uniq_links:
                if child_url not in visited:
                    queue.append((child_url, depth + 1, child_name))

        channels.sort(key=lambda x: (x.get("name") or "", x.get("channel_id") or ""))
        return channels

    def _export_putuo_unit_catalog(self, unit_catalog_path, channels):
        import openpyxl

        wb_units = openpyxl.Workbook()
        ws_units = wb_units.active
        ws_units.title = "\u5355\u4f4d\u6e05\u5355"
        ws_units.append(["\u5e8f\u53f7", "\u90e8\u95e8", "\u5355\u4f4d", "ChannelID", "URL", "Depth"])
        for i, c in enumerate(channels, 1):
            ws_units.append(
                [
                    i,
                    c.get("department_name", ""),
                    c.get("name", ""),
                    c.get("channel_id", ""),
                    c.get("url", ""),
                    c.get("depth", ""),
                ]
            )
        wb_units.save(unit_catalog_path)

    def _export_putuo_budget_result_excel(self, excel_path, all_records):
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "\u9884\u51b3\u7b97\u4e0b\u8f7d\u7ed3\u679c"
        ws.append(
            [
                "\u90e8\u95e8",
                "\u5355\u4f4d",
                "\u53e3\u5f84",
                "\u6807\u9898",
                "\u5e74\u4efd",
                "\u7c7b\u578b",
                "\u72b6\u6001",
                "\u53d1\u5e03\u65e5\u671f",
                "\u8be6\u60c5\u9875",
                "PDF\u94fe\u63a5",
                "\u672c\u5730\u8def\u5f84",
            ]
        )
        for row in all_records:
            ws.append(
                [
                    row.get("department_name", ""),
                    row["unit_name"],
                    row.get("report_scope", ""),
                    row["report_title"],
                    row["year"],
                    row["report_type"],
                    row.get("status", "\u5df2\u4e0b\u8f7d"),
                    row["pub_date"],
                    row["detail_url"],
                    row["pdf_url"],
                    row["local_path"],
                ]
            )
        wb.save(excel_path)

    def _crawl_putuo_budget_reports(self, start_url, year_text, report_type, save_dir_base, interval, only_unfinished=False):
        import requests
        from urllib.parse import urljoin

        if not self._is_putuo_budget_index_url(start_url):
            raise ValueError("当前预决算规则仅适用于普陀区预决算入口页")

        years = self._parse_target_years(year_text)
        if not years:
            raise ValueError("Year format invalid. Use 2025 or 2023,2024 or 2022-2025")
        target_year_set = set(years)
        min_year = min(int(y) for y in target_year_set)
        year_label = "_".join(years)

        report_type = str(report_type or "").strip()
        budget_type_budget = "\u9884\u7b97"
        budget_type_final = "\u51b3\u7b97"
        if report_type not in (budget_type_budget, budget_type_final):
            lower_type = report_type.lower()
            if "final" in lower_type or "dec" in lower_type:
                report_type = budget_type_final
            else:
                report_type = budget_type_budget

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": start_url,
        }
        api_headers = {
            "User-Agent": headers["User-Agent"],
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": headers["Accept-Language"],
            "Content-Type": "application/json;charset=UTF-8",
            "Referer": start_url,
        }
        api_url = "https://www.shpt.gov.cn/front/api/data/search"

        self.log(f"  -> Target years: {', '.join(years)}")
        self.log(f"  -> Report type: {report_type}")
        province_root = os.path.join(save_dir_base, "\u4e0a\u6d77\u5e02")
        save_root = os.path.join(province_root, "\u666e\u9640\u533a")
        os.makedirs(save_root, exist_ok=True)

        retry_targets = []
        direct_channels_by_department = {}
        existing_records = []
        replace_keys = set()
        unresolved_retry_keys = []

        if only_unfinished:
            retry_targets, existing_records, replace_keys, unresolved_retry_keys = self._load_putuo_retry_targets(
                save_root, report_type, years
            )
            if retry_targets:
                self.log(f"  -> Step1: retry only unfinished units ({len(retry_targets)} targets)")
                for channel in retry_targets:
                    direct_channels_by_department.setdefault(channel.get("department_name", ""), []).append(channel)
                department_roots = [
                    {"name": dept_name, "url": ""}
                    for dept_name in sorted(direct_channels_by_department.keys())
                ]
            else:
                summary_path = os.path.join(save_root, f"采集清单_{report_type}_{year_label}.xlsx")
                catalog_path = os.path.join(save_root, "单位清单.xlsx")
                raise RuntimeError(
                    "仅抓未上传单位未找到可补抓的目标，已停止本次任务。"
                    f" 请先确认基准文件存在且完整：{summary_path} / {catalog_path}"
                )
        else:
            self.log("  -> Step1: discovering top-level government departments...")
            department_roots = self._collect_putuo_department_roots(start_url, headers=headers)

        if not department_roots:
            raise RuntimeError("No top-level government department was discovered from this page")

        self.log(f"  -> Step1 done: discovered {len(department_roots)} top-level departments")
        for i, dept in enumerate(department_roots, 1):
            self.log(f"    [{i:03d}] {dept.get('name', '')} -> {dept.get('url', '')}")
        if unresolved_retry_keys:
            self.log(f"  -> WARN: {len(unresolved_retry_keys)} unfinished rows were not found in unit catalog")

        progress_entries = [d.get("name") or d.get("url") or f"Department{i+1}" for i, d in enumerate(department_roots)]
        self._ui_call(self.progress_set_entries, progress_entries)

        all_records = [
            row for row in existing_records
            if (
                row.get("department_name", ""),
                row.get("unit_name", ""),
                row.get("year", ""),
                row.get("report_type", ""),
            ) not in replace_keys
        ] if replace_keys else []
        all_channels = []
        scanned_channels = 0
        seen_pdf_urls = set()
        department_results = []

        for dept_idx, dept in enumerate(department_roots, 1):
            if hasattr(self, "stop_event") and self.stop_event and self.stop_event.is_set():
                break

            dept_name = dept.get("name") or f"Department{dept_idx}"
            dept_url = dept.get("url") or ""
            progress_name = dept_name
            self.log(f"[{dept_idx}/{len(department_roots)}] Department: {dept_name}")
            self._ui_call(self.progress_mark_start, progress_name)

            if direct_channels_by_department:
                channels = [dict(channel) for channel in direct_channels_by_department.get(dept_name, [])]
            else:
                channels = self._collect_putuo_budget_channels(dept_url, headers=headers, max_depth=3, max_nodes=1200)
            for channel in channels:
                channel["department_name"] = dept_name
            all_channels.extend(channels)
            scanned_channels += len(channels)

            dept_dir_name = self._sanitize_filename(dept_name, max_len=100)
            dept_root = os.path.join(save_root, dept_dir_name)
            os.makedirs(dept_root, exist_ok=True)

            dept_records = []

            for channel in channels:
                if hasattr(self, "stop_event") and self.stop_event and self.stop_event.is_set():
                    break
                if hasattr(self, "skip_event") and self.skip_event and self.skip_event.is_set():
                    self.skip_event.clear()
                    self.log(f"  -> Skip requested, stop current department: {dept_name}")
                    break

                channel_name = channel.get("name") or f"Unit{channel.get('channel_id')}"
                channel_id = str(channel.get("channel_id") or "").strip()
                if not channel_id:
                    continue

                matched_years = set()
                page_no = 1
                while True:
                    payload = {"channelList": [channel_id], "pageNo": page_no, "pageSize": 15}
                    try:
                        resp = requests.post(api_url, headers=api_headers, json=payload, timeout=25, verify=False)
                    except Exception as e:
                        self.log(f"  -> API request failed for {channel_name}: {e}")
                        break

                    if resp.status_code != 200:
                        self.log(f"  -> API error for {channel_name}: HTTP {resp.status_code}")
                        break

                    try:
                        body = resp.json()
                    except Exception:
                        self.log(f"  -> API returned non-JSON response for {channel_name}")
                        break

                    if body.get("code") not in (0, "0"):
                        self.log(f"  -> API returned error for {channel_name}: {body.get('message', 'unknown')}")
                        break

                    data = body.get("data", {}) or {}
                    items = data.get("list", []) or []
                    total_page = int(data.get("totalPage") or 0)
                    if not items:
                        break

                    older_than_target_hits = 0
                    for item in items:
                        title = str(item.get("title") or "").strip()
                        if not title:
                            continue
                        if not self._is_putuo_department_budget_title(title, report_type):
                            continue

                        matched_year = None
                        for y in years:
                            if y in title:
                                matched_year = y
                                break

                        pub_date = ""
                        date_raw = (
                            item.get("display_date")
                            or item.get("displayDate")
                            or item.get("publishDate")
                            or item.get("createTime")
                            or ""
                        )
                        pub_date = self._format_putuo_publish_date(date_raw)

                        if not matched_year and pub_date and pub_date[:4] in target_year_set:
                            matched_year = pub_date[:4]

                        if not matched_year:
                            m = re.search(r"(20\d{2})", title)
                            if m and int(m.group(1)) < min_year:
                                older_than_target_hits += 1
                            continue

                        detail_url = str(item.get("url") or "").strip()
                        if not detail_url:
                            continue
                        if not detail_url.startswith("http"):
                            detail_url = urljoin("https://www.shpt.gov.cn", detail_url)

                        pdf_links = self._extract_pdf_links_from_detail(detail_url, headers=headers, fallback_name=title)
                        if not pdf_links:
                            self.log(f"  -> No PDF attachment found: {title}")
                            continue

                        for pdf_idx, pdf in enumerate(pdf_links, 1):
                            pdf_url = str(pdf.get("url") or "").strip()
                            if not pdf_url or pdf_url in seen_pdf_urls:
                                continue

                            filename_base = title
                            if len(pdf_links) > 1:
                                filename_base = f"{filename_base}_Att{pdf_idx}"

                            local_path = self._download_pdf_file(pdf_url, dept_root, filename_base, headers=headers)
                            if not local_path:
                                continue

                            seen_pdf_urls.add(pdf_url)
                            matched_years.add(matched_year)
                            self._ui_call(self.progress_inc_done, progress_name, 1)

                            row = {
                                "unit_name": channel_name,
                                "report_scope": self._infer_putuo_report_scope(dept_name, channel_name, title),
                                "report_title": title,
                                "year": matched_year,
                                "report_type": report_type,
                                "status": "\u5df2\u4e0b\u8f7d",
                                "pub_date": pub_date,
                                "detail_url": detail_url,
                                "pdf_url": pdf_url,
                                "local_path": local_path,
                                "department_name": dept_name,
                            }
                            dept_records.append(row)
                            all_records.append(row)

                    if total_page and page_no >= total_page:
                        break
                    if page_no > 1 and older_than_target_hits >= len(items):
                        break

                    page_no += 1
                    sleep_base = max(0.2, float(interval) * 0.3)
                    time.sleep(random.uniform(sleep_base * 0.6, sleep_base * 1.4))

                for target_year in years:
                    if target_year in matched_years:
                        continue
                    missing_row = {
                        "unit_name": channel_name,
                        "report_scope": self._infer_putuo_report_scope(dept_name, channel_name, ""),
                        "report_title": "",
                        "year": target_year,
                        "report_type": report_type,
                        "status": "\u672a\u4e0a\u4f20",
                        "pub_date": "",
                        "detail_url": "",
                        "pdf_url": "",
                        "local_path": "\u672a\u4e0a\u4f20",
                        "department_name": dept_name,
                    }
                    dept_records.append(missing_row)
                    all_records.append(missing_row)

            department_results.append(
                {
                    "department_name": dept_name,
                    "department_url": dept_url,
                    "save_root": dept_root,
                    "unit_catalog_path": None,
                    "excel_path": None,
                    "records": dept_records,
                    "channels": channels,
                }
            )
            self._ui_call(
                self.progress_mark_done,
                progress_name,
                sum(1 for row in dept_records if row.get("status") == "\u5df2\u4e0b\u8f7d"),
            )

        unit_catalog_path = os.path.join(save_root, "\u5355\u4f4d\u6e05\u5355.xlsx")
        if direct_channels_by_department and os.path.exists(unit_catalog_path):
            pass
        else:
            try:
                self._export_putuo_unit_catalog(unit_catalog_path, all_channels)
            except Exception as e:
                self.log(f"[WARN] Unit catalog export failed: {e}")
                unit_catalog_path = None

        all_records.sort(
            key=lambda row: (
                row.get("department_name", ""),
                row.get("unit_name", ""),
                row.get("year", ""),
                row.get("report_scope", ""),
                row.get("report_title", ""),
            )
        )

        excel_path = os.path.join(save_root, f"\u91c7\u96c6\u6e05\u5355_{report_type}_{year_label}.xlsx")
        try:
            self._export_putuo_budget_result_excel(excel_path, all_records)
        except Exception as e:
            self.log(f"[WARN] Excel export failed: {e}")
            excel_path = None

        return {
            "records": all_records,
            "channels": all_channels,
            "scanned_channels": scanned_channels,
            "skipped_done_channels": 0,
            "save_root": save_root,
            "excel_path": excel_path,
            "years": years,
            "report_type": report_type,
            "unit_catalog_path": unit_catalog_path,
            "pending_catalog_path": None,
            "state_path": None,
            "departments": department_results,
            "department_roots": department_roots,
        }

    def setup_styles(self):
        style = ttk.Style()
        style.theme_use('clam')  # 'clam' works best for dark themes on Windows

        # Colors
        BG_COLOR = "#2b2b2b"      # Dark Grey Background
        CARD_COLOR = "#363636"    # Lighter Grey for Cards
        TEXT_COLOR = "#ffffff"    # Pure White for best contrast
        ACCENT_COLOR = "#4cc9f0"  # Cyan Accent
        INPUT_BG = "#505050"      # Medium Grey for Inputs (Lighter than BG)
        INPUT_FG = "#ffffff"      # Input Text Color

        self.root.configure(bg=BG_COLOR)

        # Common Styles
        style.configure("TFrame", background=BG_COLOR)
        style.configure("TLabel", background=BG_COLOR, foreground=TEXT_COLOR, font=("Microsoft YaHei UI", 9))
        
        # Buttons
        style.configure("TButton", font=("Microsoft YaHei UI", 9), padding=5, borderwidth=0, background="#444444", foreground=TEXT_COLOR)
        style.map("TButton", 
            background=[('active', '#666666'), ('disabled', '#333333')],
            foreground=[('disabled', '#888888')]
        )
        
        # Card (LabelFrame)
        style.configure("Card.TLabelframe", background=CARD_COLOR, relief="flat", borderwidth=0)
        style.configure("Card.TLabelframe.Label", background=CARD_COLOR, foreground=ACCENT_COLOR, font=("Microsoft YaHei UI", 10, "bold"))
        
        # Inner Frames should match their parent Card
        style.configure("Inner.TFrame", background=CARD_COLOR)

        # Input Fields (Entry)
        style.configure("TEntry", fieldbackground=INPUT_BG, foreground=INPUT_FG, padding=5, borderwidth=1, relief="flat")
        style.map("TEntry", fieldbackground=[('readonly', INPUT_BG)], foreground=[('readonly', INPUT_FG)])

        # Combobox - Critical for readability
        style.configure("TCombobox", 
            fieldbackground=INPUT_BG, # Background of the text area
            background=INPUT_BG,      # Background of the arrow button
            foreground=INPUT_FG,      # Text color
            arrowcolor=TEXT_COLOR,    # Arrow color
            padding=5,
            borderwidth=1,
            relief="flat"
        )
        style.map("TCombobox", 
            fieldbackground=[('readonly', INPUT_BG), ('disabled', '#333333')],
            background=[('readonly', INPUT_BG), ('disabled', '#333333')],
            foreground=[('readonly', INPUT_FG), ('disabled', '#888888')]
        )
        
        # Primary Action Button
        style.configure("Acc.TButton", background=ACCENT_COLOR, foreground="#2b2b2b", font=("Microsoft YaHei UI", 9, "bold"))
        style.map("Acc.TButton", background=[('active', '#3ab0d1'), ('disabled', '#333333')])

        # Checkbutton
        style.configure("TCheckbutton", background=CARD_COLOR, foreground=TEXT_COLOR, indicatorcolor=INPUT_BG)
        style.map("TCheckbutton", background=[('active', CARD_COLOR)], indicatorcolor=[('selected', ACCENT_COLOR)])

        # Treeview
        style.configure("Treeview", 
            background="#202020", 
            fieldbackground="#202020", 
            foreground="#dddddd",
            font=("Consolas", 9),
            rowheight=25,
            borderwidth=0
        )
        style.configure("Treeview.Heading", 
            background="#404040", 
            foreground=TEXT_COLOR,
            relief="flat",
            font=("Microsoft YaHei UI", 9, "bold")
        )
        style.map("Treeview", background=[('selected', '#3d3d3d')], foreground=[('selected', ACCENT_COLOR)])
        
        # Treeview Row Tags for Status
        # Rely on style.map above. If specific row coloring is needed, it will be handled by item tags.

    def _analyze_container_images(self, container):
        imgs = container.find_all("img")
        img_count = len(imgs)
        content_img_count = 0
        img_ref_score = 0
        table_hint_score = 0
        large_img_count = 0

        def _parse_dim(value):
            if value is None:
                return None
            m = re.search(r"(\d+)", str(value))
            return int(m.group(1)) if m else None

        def _parse_style_dim(style, key):
            if not style:
                return None, None
            m = re.search(rf"{key}\s*:\s*([0-9.]+)\s*(px|%)?", style)
            if not m:
                return None, None
            try:
                return float(m.group(1)), (m.group(2) or "px")
            except Exception:
                return None, None

        icon_hints = ("logo", "icon", "weixin", "wechat", "weibo", "wx", "wb", "qrcode", "qr", "ewm", "banner", "footer")
        content_hints = ("gknb", "xxgk", "ndbg", "upload", "uploads", "uploadfile", "file", "files", "image", "images", "pic", "picture", "content", "article")
        table_hints = ("table", "tbl", "biaoge", "biao", "tjb", "stat", "tongji", "chart", "表", "表格", "统计")

        for img in imgs:
            src = (img.get("data-src") or img.get("src") or "").strip()
            src_lower = src.lower()
            alt_lower = (img.get("alt") or "").lower()
            if not src_lower:
                continue
            if any(h in src_lower for h in icon_hints):
                continue
            content_img_count += 1

            if "gknb" in src_lower or "xxgk" in src_lower or "ndbg" in src_lower:
                img_ref_score += 2
            elif any(ext in src_lower for ext in (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp")):
                img_ref_score += 1
            if any(h in src_lower for h in content_hints):
                img_ref_score += 1
            if any(h in src_lower for h in table_hints) or any(h in alt_lower for h in table_hints):
                table_hint_score += 2

            w = _parse_dim(img.get("width"))
            h = _parse_dim(img.get("height"))
            style = (img.get("style") or "").lower()
            sw, sw_unit = _parse_style_dim(style, "width")
            sh, sh_unit = _parse_style_dim(style, "height")

            is_large = False
            if w and w >= 600:
                is_large = True
            elif h and h >= 300:
                is_large = True
            elif sw is not None:
                if sw_unit == "%" and sw >= 80:
                    is_large = True
                elif sw_unit != "%" and sw >= 600:
                    is_large = True
            elif sh is not None:
                if sh_unit == "%" and sh >= 60:
                    is_large = True
                elif sh_unit != "%" and sh >= 300:
                    is_large = True

            if is_large:
                large_img_count += 1

        return {
            "img_count": img_count,
            "content_img_count": content_img_count,
            "img_ref_score": img_ref_score,
            "table_hint_score": table_hint_score,
            "large_img_count": large_img_count,
        }

    def _write_manifest(self, manifest_records, output_dir, year=None):
        if not manifest_records:
            return None
        total = len(manifest_records)
        review_count = sum(1 for r in manifest_records if r.get("quality_status") == "warning")
        failed_count = sum(1 for r in manifest_records if r.get("quality_status") == "failed")
        success_count = sum(1 for r in manifest_records if r.get("quality_status") == "pass")
        manifest = {
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "year": year,
            "total_tasks": total,
            "success_count": success_count,
            "review_count": review_count,
            "failed_count": failed_count,
            "items": manifest_records,
        }
        os.makedirs(output_dir, exist_ok=True)
        manifest_path = os.path.join(output_dir, "manifest.json")
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        return manifest_path

    def __init__(self, root):
        self.root = root
        self.root.title("政府年报一键采集工具 (All-in-One) - Dark Edition")
        self.root.geometry("1100x700")
        self.startup_logs = []  # 暂存启动日志
        self.text_log = None    # 初始化为 None
        self.setup_styles()
        
        # --- 顶部：核心配置区 (Card Style) ---
        frame_top = ttk.LabelFrame(root, text="任务配置", padding=15, style="Card.TLabelframe")
        frame_top.pack(fill="x", padx=15, pady=10)
        
        # Grid Layout for Top Frame
        # Row 0: URL & Year & SinglePage
        ttk.Label(frame_top, text="目标网址:", background="#363636").grid(row=0, column=0, sticky="w")
        self.entry_url = ttk.Entry(frame_top, width=65)
        self.entry_url.grid(row=0, column=1, padx=10, sticky="ew")
        
        ttk.Label(frame_top, text="年份:", background="#363636").grid(row=0, column=2, sticky="w", padx=(15, 5))
        self.entry_year = ttk.Entry(frame_top, width=8, justify="center")
        self.entry_year.grid(row=0, column=3, sticky="w")
        self.entry_year.insert(0, cfg.get("target_year", "2024"))

        self.var_single_page = tk.BooleanVar(value=False)
        self.cb_single_page = ttk.Checkbutton(
            frame_top,
            text="单页模式",
            variable=self.var_single_page,
            style="TCheckbutton",
            cursor="hand2"
        )
        self.cb_single_page.grid(row=0, column=4, sticky="w", padx=(15, 0))

        self.var_budget_report_mode = tk.BooleanVar(value=bool(cfg.get("budget_report_mode", False)))
        self.cb_budget_report_mode = ttk.Checkbutton(
            frame_top,
            text="\u9884\u51b3\u7b97\u62a5\u544a",
            variable=self.var_budget_report_mode,
            style="TCheckbutton",
            cursor="hand2",
            command=self._toggle_budget_type_state
        )
        self.cb_budget_report_mode.grid(row=0, column=5, sticky="w", padx=(12, 0))

        self.combo_budget_type = ttk.Combobox(
            frame_top,
            values=["\u9884\u7b97", "\u51b3\u7b97"],
            width=8,
            state="readonly",
        )
        self.combo_budget_type.grid(row=0, column=6, sticky="w", padx=(8, 0))
        self.combo_budget_type.set(self._get_budget_report_type())

        self.var_budget_only_unfinished = tk.BooleanVar(
            value=bool(cfg.get("budget_report_only_unfinished", False))
        )
        self.cb_budget_only_unfinished = ttk.Checkbutton(
            frame_top,
            text="\u4ec5\u6293\u672a\u4e0a\u4f20\u5355\u4f4d",
            variable=self.var_budget_only_unfinished,
            style="TCheckbutton",
            cursor="hand2",
        )
        self.cb_budget_only_unfinished.grid(row=1, column=4, columnspan=2, sticky="w", padx=(15, 0), pady=(8, 0))

        self.btn_clear_budget_state = ttk.Button(
            frame_top,
            text="\u6e05\u7a7a\u589e\u91cf\u72b6\u6001",
            command=self.clear_budget_resume_state,
            cursor="hand2",
            width=14,
        )
        self.btn_clear_budget_state.grid(row=1, column=6, sticky="w", padx=(8, 0), pady=(8, 0))
        self._toggle_budget_type_state()

        # Row 2: Save Dir & Open Button
        ttk.Button(frame_top, text="选择目录", command=self.choose_dir, cursor="hand2").grid(row=2, column=0, pady=(15, 0), sticky="w")
        
        # Container for Path + Open Button
        frame_path = ttk.Frame(frame_top, style="Inner.TFrame")
        frame_path.grid(row=2, column=1, columnspan=8, sticky="w", padx=10, pady=(15, 0))
        
        self.label_dir = ttk.Label(frame_path, text=cfg.get("save_dir", "Output"), background="#363636", foreground="#888")
        self.label_dir.pack(side="left")
        
        ttk.Button(frame_path, text="📂 打开文件夹", command=self.open_save_dir, cursor="hand2", width=12).pack(side="left", padx=(10, 0))

        # --- 中部：高级设置 (Card Style) ---
        frame_settings = ttk.LabelFrame(root, text="高级与防反爬", padding=15, style="Card.TLabelframe")
        frame_settings.pack(fill="x", padx=15, pady=(0, 10))

        # Row 0: Interval, provider key
        ttk.Label(frame_settings, text="间隔(s):", background="#363636").grid(row=0, column=0, sticky="w")
        self.entry_interval = ttk.Entry(frame_settings, width=8, justify="center")
        self.entry_interval.grid(row=0, column=1, padx=5, sticky="w")
        self.entry_interval.insert(0, str(cfg.get("crawl_interval", 3)))

        self.provider_key_values = {
            "modelscope": cfg.get("ms_api_key", ""),
            "google": cfg.get("google_api_key", ""),
            "openai": cfg.get("openai_api_key", ""),
        }
        self.provider_base_url_values = {
            "modelscope": "",
            "google": "",
            "openai": cfg.get("openai_base_url", "https://api.openai.com/v1"),
        }
        self.active_provider = None

        self.lbl_provider_key = ttk.Label(frame_settings, text="模型 Key:", background="#363636")
        self.lbl_provider_key.grid(row=0, column=2, sticky="w", padx=(20, 5))
        self.entry_provider_key = ttk.Entry(frame_settings, width=40)
        self.entry_provider_key.grid(row=0, column=3, padx=5, sticky="w", columnspan=2)

        ttk.Button(frame_settings, text="保存配置", command=self.save_settings_inline, style="Acc.TButton", cursor="hand2").grid(row=0, column=5, padx=15, sticky="e")

        # Row 1: fixed endpoint slot. Non OpenAI-compatible models keep it disabled.
        self.lbl_provider_base_url = ttk.Label(frame_settings, text="Base URL:", background="#363636")
        self.lbl_provider_base_url.grid(row=1, column=0, sticky="w", pady=(5, 0))
        self.entry_provider_base_url = ttk.Entry(frame_settings, width=40)
        self.entry_provider_base_url.grid(row=1, column=1, padx=5, sticky="w", columnspan=4, pady=(5, 0))

        # Row 2: Filter Keywords
        ttk.Label(frame_settings, text="仅下载:", background="#363636").grid(row=2, column=0, sticky="w", pady=(10, 0))
        self.entry_include = ttk.Entry(frame_settings, width=25)
        self.entry_include.grid(row=2, column=1, padx=5, sticky="w", pady=(10, 0), columnspan=2)
        self.entry_include.insert(0, cfg.get("include_keywords", ""))

        ttk.Label(frame_settings, text="跳过:", background="#363636").grid(row=2, column=3, sticky="w", padx=(20, 5), pady=(10, 0))
        self.entry_exclude = ttk.Entry(frame_settings, width=25)
        self.entry_exclude.grid(row=2, column=4, padx=5, sticky="w", pady=(10, 0))
        self.entry_exclude.insert(0, cfg.get("exclude_keywords", ""))

        # Row 3: Region Box (Compact)
        # 从规则加载器动态获取地区数据（自动识别所有已配置的规则）
        from rules import get_rule_loader
        rule_loader = get_rule_loader()
        hierarchy = rule_loader.get_region_hierarchy()
        
        # 构建 region_data：为每个城市添加"全部"选项
        self.region_data = {}
        for province, cities in hierarchy.items():
            if province == "未分类":
                continue  # 跳过未分类的规则
            self.region_data[province] = {}
            for city, districts in cities.items():
                if city == "未分类":
                    continue
                # 为每个城市添加"全部"选项作为第一项
                self.region_data[province][city] = ["全部"] + districts
        
        # 调试信息：输出加载到的规则数量和路径
        rule_count = len(rule_loader.rules)
        self.log(f"系统：已加载 {rule_count} 条地区规则，规则目录: {rule_loader.rules_dir}")
        if rule_count == 0:
            self.log("警告：未发现有效的地区规则文件，请检查 rules 文件夹是否存在并包含子文件夹和 JSON 格式的规则。", "red")

        # Sub-frame for region selection with Card background
        frame_region = ttk.Frame(frame_settings, style="Card.TFrame") 
        frame_region.configure(style="TFrame") # Override to card bg? No, TFrame is base bg. 
        # Actually Card.TLabelframe has bg #363636. We need a frame that matches that.
        style = ttk.Style()
        style.configure("Inner.TFrame", background="#363636")
        
        frame_region_box = ttk.Frame(frame_settings, style="Inner.TFrame")
        frame_region_box.grid(row=3, column=0, columnspan=6, sticky="w", pady=(15, 0))

        ttk.Label(frame_region_box, text="地区联动:", background="#363636", foreground="#4cc9f0").pack(side="left", padx=(0, 8))
        
        # 省份列表从 region_data 动态生成
        province_list = ["自动"] + sorted(self.region_data.keys())
        self.combo_province = ttk.Combobox(frame_region_box, values=province_list, width=8, state="readonly")
        self.combo_province.pack(side="left", padx=2)
        self.combo_province.set("自动")

        ttk.Label(frame_region_box, text="›", background="#363636", font=("Arial", 12)).pack(side="left", padx=4)
        self.combo_city = ttk.Combobox(frame_region_box, values=[], width=8, state="readonly")
        self.combo_city.pack(side="left", padx=2)

        ttk.Label(frame_region_box, text="›", background="#363636", font=("Arial", 12)).pack(side="left", padx=4)
        self.combo_district = ttk.Combobox(frame_region_box, values=[], width=15, state="readonly")
        self.combo_district.pack(side="left", padx=2)

        # Debug Logs
        self.var_debug_logs = tk.BooleanVar(value=bool(cfg.get("debug_logs", False)))
        ttk.Checkbutton(frame_settings, text="调试模式", variable=self.var_debug_logs, style="TCheckbutton", cursor="hand2").grid(row=3, column=5, sticky="e", pady=(15,0))

        # Row 4: AI Model
        from config import AI_MODELS
        ttk.Label(frame_settings, text="AI模型:", background="#363636").grid(row=4, column=0, sticky="w", pady=(10, 0))
        self.ai_model_names = list(AI_MODELS.keys())
        self.ai_model_values = list(AI_MODELS.values())
        self.combo_ai_model = ttk.Combobox(frame_settings, values=self.ai_model_names, width=30, state="readonly")
        self.combo_ai_model.grid(row=4, column=1, columnspan=3, sticky="w", pady=(10, 0))
        
        current_model = cfg.get("ai_model", "Qwen/Qwen2.5-VL-7B-Instruct")
        default_display = self.ai_model_names[0] if self.ai_model_names else ""
        for name, val in AI_MODELS.items():
            if val == current_model:
                default_display = name
                break
        self.combo_ai_model.set(default_display)
        self.combo_ai_model.bind("<<ComboboxSelected>>", self._on_ai_model_changed)
        self._on_ai_model_changed()

        # Row 5: OCR Output Format
        ttk.Label(frame_settings, text="OCR输出:", background="#363636").grid(row=5, column=0, sticky="w", pady=(10, 0))
        self.ocr_output_format_map = {
            "TXT (.txt)": "txt",
            "Markdown (.md)": "md",
        }
        self.combo_ocr_output = ttk.Combobox(
            frame_settings,
            values=list(self.ocr_output_format_map.keys()),
            width=18,
            state="readonly",
        )
        self.combo_ocr_output.grid(row=5, column=1, sticky="w", pady=(10, 0))
        current_output_ext = str(cfg.get("ocr_output_format", "txt") or "txt").lower().strip()
        if current_output_ext == "md":
            self.combo_ocr_output.set("Markdown (.md)")
        else:
            self.combo_ocr_output.set("TXT (.txt)")

        self.var_enable_image_report_ocr = tk.BooleanVar(value=bool(cfg.get("enable_image_report_ocr", True)))
        ttk.Checkbutton(
            frame_settings,
            text="图片型年报OCR",
            variable=self.var_enable_image_report_ocr,
            style="TCheckbutton",
            cursor="hand2",
        ).grid(row=5, column=2, sticky="w", padx=(20, 0), pady=(10, 0))

        self.var_keep_image_report_images = tk.BooleanVar(value=bool(cfg.get("keep_image_report_images", True)))
        ttk.Checkbutton(
            frame_settings,
            text="保留原始图片",
            variable=self.var_keep_image_report_images,
            style="TCheckbutton",
            cursor="hand2",
        ).grid(row=5, column=3, sticky="w", padx=(10, 0), pady=(10, 0))

        self.var_generate_image_report_metadata = tk.BooleanVar(value=bool(cfg.get("generate_image_report_metadata", True)))
        ttk.Checkbutton(
            frame_settings,
            text="生成metadata.json",
            variable=self.var_generate_image_report_metadata,
            style="TCheckbutton",
            cursor="hand2",
        ).grid(row=5, column=4, sticky="w", padx=(10, 0), pady=(10, 0))

        self.var_export_only_no_import = tk.BooleanVar(value=bool(cfg.get("export_only_no_import", True)))
        ttk.Checkbutton(
            frame_settings,
            text="只导出不上传",
            variable=self.var_export_only_no_import,
            style="TCheckbutton",
            cursor="hand2",
        ).grid(row=5, column=5, sticky="e", pady=(10, 0))

        # --- 底部：操作按钮 ---
        frame_action = ttk.Frame(root, padding=0)
        frame_action.pack(fill="x", padx=15, pady=5)
        
        self.btn_start = ttk.Button(frame_action, text="⚡ 开始采集", command=self.start_task, style="Acc.TButton", cursor="hand2")
        self.btn_start.pack(side="left", padx=(0, 10))
        
        self.btn_stop = ttk.Button(frame_action, text="⏹ 停止任务", state="disabled", command=self.stop_task, cursor="hand2")
        self.btn_stop.pack(side="left", padx=5)

        self.btn_skip = ttk.Button(frame_action, text="⏭ 跳过当前", state="disabled", command=self.skip_current, cursor="hand2")
        self.btn_skip.pack(side="left", padx=5)

        self.btn_fill_dates = ttk.Button(frame_action, text="📅 补提发布日期", command=self.fill_publish_dates_from_manifest, cursor="hand2")
        self.btn_fill_dates.pack(side="left", padx=5)

        # --- 主显示区 (日志 & 进度) ---
        frame_main = ttk.Frame(root)
        frame_main.pack(fill="both", expand=True, padx=15, pady=(5, 15))

        # Log Area
        frame_log = ttk.LabelFrame(frame_main, text="系统日志", padding=0, style="Card.TLabelframe")
        frame_log.pack(fill="both", expand=True, side="left", padx=(0, 10))
        
        self.text_log = tk.Text(frame_log, height=15, bg="#1e1e1e", fg="#ffffff", font=("Consolas", 9), borderwidth=0, insertbackground="white")
        self.text_log.pack(fill="both", expand=True, padx=5, pady=5)
        
        # 此时 UI 已就绪，输出暂存的日志
        if self.startup_logs:
            for msg, level in self.startup_logs:
                self.log(msg, level)
            self.startup_logs = []
        
        # Configure Log Tags
        self.text_log.tag_config("INFO", foreground="#ffffff")
        self.text_log.tag_config("WARN", foreground="#ffcc00")
        self.text_log.tag_config("ERROR", foreground="#ff4d4d")
        self.text_log.tag_config("SUCCESS", foreground="#00ff00")
        
        # Progress Area
        frame_progress = ttk.LabelFrame(frame_main, text="采集进度监控", padding=0, style="Card.TLabelframe")
        frame_progress.pack(fill="y", side="right")
        frame_progress.config(width=400)
        frame_progress.pack_propagate(False)

        self.progress_summary_var = tk.StringVar(value="总体进度：0/0")
        self.progress_summary_label = tk.Label(
            frame_progress,
            textvariable=self.progress_summary_var,
            bg="#2b2b2b",
            fg="#4cc9f0",
            anchor="w",
            font=("Microsoft YaHei", 10, "bold"),
            padx=8,
            pady=4,
        )
        self.progress_summary_label.pack(fill="x", padx=5, pady=(4, 0))

        columns = ("name", "progress", "status")
        self.progress_tree = ttk.Treeview(frame_progress, columns=columns, show="headings", height=20)
        self.progress_tree.heading("name", text="区域/部门")
        self.progress_tree.heading("progress", text="进度")
        self.progress_tree.heading("status", text="状态")
        
        self.progress_tree.column("name", width=220, anchor="w")
        self.progress_tree.column("progress", width=80, anchor="center")
        self.progress_tree.column("status", width=80, anchor="center")
        self.progress_tree.pack(fill="both", expand=True, padx=5, pady=5)

        # Configure Tree Tags using style map logic or direct tag configure (standard tk way for treeview items)
        self.progress_tree.tag_configure("processing", foreground="#4cc9f0", background="#2b2b2b") # Blue Text
        self.progress_tree.tag_configure("success", foreground="#00ff00", background="#2b2b2b")     # Green Text
        self.progress_tree.tag_configure("failed", foreground="#ff4d4d", background="#2b2b2b")      # Red Text

        self.progress_data = {}
        self.progress_items = {}
        self.current_entry = None

        # 联动绑定与初始化（放在最后，确保 log 等 UI 已准备好）
        def _on_province_change(event):
            prov = self.combo_province.get()
            if prov in self.region_data:
                cities = list(self.region_data[prov].keys())
                self.combo_city.config(values=cities, state="readonly")
                self.combo_city.set(cities[0])
                _on_city_change(None)
            else:
                self.combo_city.config(values=[], state="disabled")
                self.combo_city.set("")
                self.combo_district.config(values=[], state="disabled")
                self.combo_district.set("")
            self.entry_url.delete(0, "end")
            self.log(f"提示：切换到 {prov}，已自动清空【目标网址】。")

        def _on_city_change(event):
            prov = self.combo_province.get()
            city = self.combo_city.get()
            if prov in self.region_data and city in self.region_data[prov]:
                districts = self.region_data[prov][city]
                self.combo_district.config(values=districts, state="readonly")
                self.combo_district.set("全部")
            else:
                self.combo_district.config(values=[], state="disabled")
                self.combo_district.set("")
            self.entry_url.delete(0, "end")
            self.log(f"提示：切换到 {city}，已自动清空【目标网址】。")

        def _on_district_change(event):
            self.entry_url.delete(0, "end")
            self.log("提示：已自动清空【目标网址】。")

        self.combo_province.bind("<<ComboboxSelected>>", _on_province_change)
        self.combo_city.bind("<<ComboboxSelected>>", _on_city_change)
        self.combo_district.bind("<<ComboboxSelected>>", _on_district_change)

        # 初始化加载
        last_profile = cfg.get("site_profile", "AUTO")
        if last_profile == "AUTO": last_profile = "自动"
        
        if last_profile in ["南京", "淮安", "宿迁"]:
            self.combo_province.set("江苏省")
            _on_province_change(None)
            self.combo_city.set(f"{last_profile}市")
            _on_city_change(None)
            self.combo_district.set(cfg.get("suqian_subregion", "全部"))
        else:
            self.combo_province.set("自动")
            _on_province_change(None)


    def save_settings_inline(self):
        # 保存基础设置
        new_interval = self.entry_interval.get().strip()
        try:
            interval_val = float(new_interval)
            if interval_val < 0.1: interval_val = 0.1
        except:
            interval_val = 3
        
        include_val = self.entry_include.get().strip()
        exclude_val = self.entry_exclude.get().strip()
        debug_logs = bool(self.var_debug_logs.get())
        
        from config import AI_MODELS
        ai_model_display = self.combo_ai_model.get().strip()
        ai_model_value = AI_MODELS.get(ai_model_display, "Qwen/Qwen2.5-VL-7B-Instruct")
        ocr_output_ext = self._get_ocr_output_ext()
        budget_report_mode = bool(self.var_budget_report_mode.get()) if hasattr(self, "var_budget_report_mode") else False
        budget_report_type = self._get_budget_report_type()
        budget_only_unfinished = self._get_budget_only_unfinished()
        enable_image_report_ocr = self._get_bool_option("var_enable_image_report_ocr", "enable_image_report_ocr", True)
        keep_image_report_images = self._get_bool_option("var_keep_image_report_images", "keep_image_report_images", True)
        generate_image_report_metadata = self._get_bool_option("var_generate_image_report_metadata", "generate_image_report_metadata", True)
        export_only_no_import = self._get_bool_option("var_export_only_no_import", "export_only_no_import", True)

        # 保存城市/区县
        prov_val = self.combo_province.get().strip() or "自动"
        city_val = self.combo_city.get().strip().replace("市", "")
        dist_val = self.combo_district.get().strip() or "全部"
        
        if prov_val == "自动":
            site_profile = "AUTO"
        else:
            site_profile = city_val
        
        cfg.set("crawl_interval", interval_val)
        self._save_provider_fields()
        cfg.set("include_keywords", include_val)
        cfg.set("exclude_keywords", exclude_val)
        cfg.set("debug_logs", debug_logs)
        cfg.set("site_profile", site_profile)
        cfg.set("suqian_subregion", dist_val)
        cfg.set("ai_model", ai_model_value)
        cfg.set("ocr_output_format", ocr_output_ext)
        cfg.set("enable_image_report_ocr", enable_image_report_ocr)
        cfg.set("keep_image_report_images", keep_image_report_images)
        cfg.set("generate_image_report_metadata", generate_image_report_metadata)
        cfg.set("export_only_no_import", export_only_no_import)
        cfg.set("budget_report_mode", budget_report_mode)
        cfg.set("budget_report_type", budget_report_type)
        cfg.set("budget_report_only_unfinished", budget_only_unfinished)
        messagebox.showinfo("成功", "设置已保存生效！")

    # open_settings 已移除，改用主界面内联设置
    pass

    def open_save_dir(self):
        path = self.label_dir.cget("text")
        if path and os.path.exists(path):
            os.startfile(path)
        else:
            messagebox.showwarning("提示", "目录不存在")

    def log(self, msg, level="INFO"):
        # 如果 text_log 还没初始化，就先存起来
        if getattr(self, "text_log", None) is None:
            self.startup_logs.append((msg, level))
            return

        tag = "INFO"
        # 简单根据关键词判断 tag，如果传入了 level 参数也可以利用
        msg_str = str(msg)
        if level == "ERROR" or "失败" in msg_str or "错误" in msg_str or "Error" in msg_str:
            tag = "ERROR"
        elif level == "WARN" or "警告" in msg_str or "WARN" in msg_str or "Tip" in msg_str or "提示" in msg_str:
            tag = "WARN"
        elif level == "SUCCESS" or "成功" in msg_str or "完成" in msg_str:
            tag = "SUCCESS"
            
        try:
            self.text_log.insert("end", msg_str + "\n", tag)
            self.text_log.see("end")
        except Exception:
            pass

    def _update_cascading_levels(self):
        # 此方法已被内联逻辑取代，保留空壳防止报错
        pass

    def _ui_call(self, func, *args, **kwargs):
        self.root.after(0, lambda: func(*args, **kwargs))

    def reset_progress(self):
        self.progress_data = {}
        self.progress_items = {}
        self.current_entry = None
        self._update_progress_summary()
        for item in self.progress_tree.get_children():
            self.progress_tree.delete(item)

    def _update_progress_summary(self):
        if not hasattr(self, "progress_summary_var"):
            return
        total = len(self.progress_items)
        done = sum(1 for data in self.progress_data.values() if data.get("status") == "完成")
        failed = sum(1 for data in self.progress_data.values() if data.get("status") == "失败")
        if failed:
            self.progress_summary_var.set(f"总体进度：{done}/{total}（失败 {failed}）")
        else:
            self.progress_summary_var.set(f"总体进度：{done}/{total}")

    def _ensure_progress_entry(self, name, total=None):
        if not name:
            return
        if name not in self.progress_items:
            item_id = self.progress_tree.insert("", "end", values=(name, "0/?", "待扫描"))
            self.progress_items[name] = item_id
            self.progress_data[name] = {"done": 0, "total": total, "status": "待扫描"}
        elif total is not None:
                self.progress_data[name]["total"] = total
        self._refresh_progress_entry(name)

    def _refresh_progress_entry(self, name):
        item_id = self.progress_items.get(name)
        if not item_id:
            return
        data = self.progress_data.get(name, {})
        done = data.get("done", 0)
        total = data.get("total")
        status = data.get("status", "待扫描")
        progress_text = f"{done}/{total if total is not None else '?'}"
        self.progress_tree.item(item_id, values=(name, progress_text, status))
        self.progress_tree.see(item_id)
        self._update_progress_summary()

    def progress_set_entries(self, entries):
        for entry in entries:
            name = None
            total = None
            if isinstance(entry, (list, tuple)):
                if len(entry) >= 1:
                    name = str(entry[0]).strip()
                if len(entry) >= 3:
                    try:
                        total = int(entry[2])
                    except Exception:
                        total = None
            else:
                name = str(entry).strip()
            self._ensure_progress_entry(name, total=total)

    def progress_mark_start(self, name):
        self._ensure_progress_entry(name)
        self.progress_data[name]["status"] = "扫描中"
        self._refresh_progress_entry(name)
        # Add visual tag
        item_id = self.progress_items.get(name)
        if item_id:
            self.progress_tree.item(item_id, tags=("processing",))

    def progress_mark_done(self, name, total_found=None):
        self._ensure_progress_entry(name)
        if total_found is not None:
            self.progress_data[name]["total"] = total_found
            if self.progress_data[name]["done"] > total_found:
                self.progress_data[name]["done"] = total_found
        self.progress_data[name]["status"] = "完成"
        self._refresh_progress_entry(name)
        # Add visual tag
        item_id = self.progress_items.get(name)
        if item_id:
            self.progress_tree.item(item_id, tags=("success",))

    def progress_mark_pending_download(self, name, total_found=None):
        self._ensure_progress_entry(name)
        if total_found is not None:
            self.progress_data[name]["total"] = total_found
        if self.progress_data[name].get("status") != "完成":
            self.progress_data[name]["status"] = "待下载"
        self._refresh_progress_entry(name)
        item_id = self.progress_items.get(name)
        if item_id and self.progress_data[name].get("status") != "完成":
            self.progress_tree.item(item_id, tags=())

    def progress_mark_failed(self, name):
        self._ensure_progress_entry(name)
        self.progress_data[name]["status"] = "失败"
        self._refresh_progress_entry(name)
        # Add visual tag
        item_id = self.progress_items.get(name)
        if item_id:
            self.progress_tree.item(item_id, tags=("failed",))

    def progress_inc_done(self, name, delta=1):
        self._ensure_progress_entry(name)
        self.progress_data[name]["done"] += delta
        self._refresh_progress_entry(name)

    def choose_dir(self):
        path = filedialog.askdirectory()
        if path:
            self.label_dir.config(text=path)
            cfg.set("save_dir", path)

    def fill_publish_dates_from_manifest(self):
        year = self.entry_year.get().strip()
        save_dir = self.label_dir.cget("text").strip() if hasattr(self, "label_dir") else cfg.get("save_dir", "Output")
        excel_path = os.path.join(save_dir, f"采集清单_{year}.xlsx")
        if not os.path.exists(excel_path):
            picked = filedialog.askopenfilename(
                title="选择采集清单",
                initialdir=save_dir if os.path.isdir(save_dir) else os.getcwd(),
                filetypes=[("Excel 文件", "*.xlsx")],
            )
            if not picked:
                return
            excel_path = picked

        def worker():
            try:
                self._ui_call(lambda: self.btn_fill_dates.config(state="disabled"))
                filled, skipped, failed = self._fill_publish_dates_excel(excel_path)
                self.log(f"[OK] 发布日期补提完成: 新增 {filled} 条，已有/跳过 {skipped} 条，失败 {failed} 条")
                self._ui_call(messagebox.showinfo, "完成", f"发布日期补提完成\n新增: {filled}\n已有/跳过: {skipped}\n失败: {failed}")
            except Exception as exc:
                self.log(f"[ERROR] 发布日期补提失败: {exc}")
                self._ui_call(messagebox.showerror, "错误", f"发布日期补提失败：{exc}")
            finally:
                self._ui_call(lambda: self.btn_fill_dates.config(state="normal"))

        threading.Thread(target=worker, daemon=True).start()

    def _fill_publish_dates_excel(self, excel_path):
        import openpyxl
        import requests

        wb = openpyxl.load_workbook(excel_path)
        ws = wb.active
        headers = [str(cell.value or "").strip() for cell in ws[1]]

        def find_col(*names):
            for name in names:
                if name in headers:
                    return headers.index(name) + 1
            return None

        date_col = find_col("发布日期", "发布时间", "公开日期")
        url_col = find_col("原文链接", "来源URL", "source_url", "URL")
        if not url_col:
            raise ValueError("清单中未找到“原文链接”列")
        if not date_col:
            date_col = len(headers) + 1
            ws.cell(row=1, column=date_col, value="发布日期")

        session = requests.Session()
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
        })

        filled = skipped = failed = 0
        for row in range(2, ws.max_row + 1):
            current = str(ws.cell(row=row, column=date_col).value or "").strip()
            url = str(ws.cell(row=row, column=url_col).value or "").strip()
            if current:
                skipped += 1
                continue
            if not url or not url.lower().startswith(("http://", "https://")):
                skipped += 1
                continue
            try:
                resp = session.get(url, timeout=30, verify=False)
                if resp.encoding is None or resp.encoding.lower() == "iso-8859-1":
                    resp.encoding = resp.apparent_encoding
                date_value = self._extract_publish_date_from_html(resp.text)
                if date_value:
                    ws.cell(row=row, column=date_col, value=date_value)
                    filled += 1
                    self.log(f"  -> 补提发布日期: {date_value} | {url}")
                else:
                    failed += 1
                    self.log(f"  -> 未识别发布日期: {url}")
            except Exception as exc:
                failed += 1
                self.log(f"  -> 日期补提失败: {url} ({exc})")

        wb.save(excel_path)
        return filled, skipped, failed

    def start_task(self):
        url = self.entry_url.get().strip()
        year = self.entry_year.get().strip()
        if not url:
            messagebox.showerror("错误", "请输入网址")
            return
        
        cfg.set("target_year", year)
        cfg.set("include_keywords", self.entry_include.get().strip())
        cfg.set("exclude_keywords", self.entry_exclude.get().strip())
        cfg.set("debug_logs", bool(self.var_debug_logs.get()))
        cfg.set("ai_model", self._get_selected_ai_model())
        self._save_provider_fields()
        cfg.set("ocr_output_format", self._get_ocr_output_ext())
        cfg.set("enable_image_report_ocr", self._get_bool_option("var_enable_image_report_ocr", "enable_image_report_ocr", True))
        cfg.set("keep_image_report_images", self._get_bool_option("var_keep_image_report_images", "keep_image_report_images", True))
        cfg.set("generate_image_report_metadata", self._get_bool_option("var_generate_image_report_metadata", "generate_image_report_metadata", True))
        cfg.set("export_only_no_import", self._get_bool_option("var_export_only_no_import", "export_only_no_import", True))
        budget_report_mode = bool(self.var_budget_report_mode.get()) if hasattr(self, "var_budget_report_mode") else False
        budget_report_type = self._get_budget_report_type()
        budget_only_unfinished = self._get_budget_only_unfinished()
        cfg.set("budget_report_mode", budget_report_mode)
        cfg.set("budget_report_type", budget_report_type)
        cfg.set("budget_report_only_unfinished", budget_only_unfinished)
        
        prov_val = self.combo_province.get().strip() or "自动"
        city_val = self.combo_city.get().strip().replace("市", "")
        if prov_val == "自动":
            cfg.set("site_profile", "AUTO")
        else:
            cfg.set("site_profile", city_val)
        cfg.set("suqian_subregion", self.combo_district.get().strip() or "全部")
        
        self.btn_start.config(state="disabled")
        if hasattr(self, "btn_fill_dates"):
            self.btn_fill_dates.config(state="disabled")
        self.btn_stop.config(state="normal")
        self.btn_skip.config(state="normal")
        self.text_log.delete(1.0, "end")
        self.reset_progress()
        self.log(f"开始采集任务...")
        self.log(f"目标: {url}")
        self.log(f"年份: {year}")
        if budget_report_mode:
            self.log(f"Budget type: {budget_report_type}")
            if budget_only_unfinished:
                self.log("Budget mode: only unfinished units")
        self.log("-" * 30)
        
        # 启动处理线程
        self.stop_event = threading.Event()
        self.skip_event = threading.Event()
        single_page_mode = self.var_single_page.get()
        t = threading.Thread(target=self.run_pipeline, args=(url, year, single_page_mode))
        t.daemon = True
        t.start()

    def stop_task(self):
        if hasattr(self, 'stop_event'):
            self.stop_event.set()
        self.log("正在请求停止（当前任务完成后退出）...")
        self.btn_stop.config(state="disabled")
        self.btn_skip.config(state="disabled")

    def skip_current(self):
        if hasattr(self, 'skip_event'):
            self.skip_event.set()
        self.log("已请求跳过当前部门/单位...")

    def run_pipeline(self, url, year, single_page_mode=False):
        try:
            from core.crawler import Crawler
            from processors.ai_ocr import process_url_to_txt
            from processors.html_loader import save_html_and_pdf
            from processors.image_report_exporter import detect_image_report, export_image_report_package
            
            # 1. 爬取链接
            # 从配置获取间隔
            interval = cfg.get("crawl_interval", 3)
            save_dir_base = cfg.get("save_dir", "Output")
            if not os.path.exists(save_dir_base):
                os.makedirs(save_dir_base)

            def split_keywords(val):
                if not val:
                    return []
                for sep in ["，", ";", "；", "|", "\n", "\t"]:
                    val = val.replace(sep, ",")
                return [k.strip() for k in val.split(",") if k.strip()]

            include_keywords = split_keywords(cfg.get("include_keywords", ""))
            exclude_keywords = split_keywords(cfg.get("exclude_keywords", ""))
            debug_logs = bool(cfg.get("debug_logs", False))
            site_profile = (cfg.get("site_profile", "AUTO") or "AUTO").strip()
            ocr_output_ext = str(cfg.get("ocr_output_format", "txt") or "txt").lower().strip()
            if ocr_output_ext not in ("txt", "md"):
                ocr_output_ext = "txt"
            ocr_output_name = "Markdown" if ocr_output_ext == "md" else "TXT"
            self.log(f"OCR输出格式: {ocr_output_name} (.{ocr_output_ext})")
            enable_image_report_ocr = bool(cfg.get("enable_image_report_ocr", True))
            keep_image_report_images = bool(cfg.get("keep_image_report_images", True))
            generate_image_report_metadata = bool(cfg.get("generate_image_report_metadata", True))
            export_only_no_import = bool(cfg.get("export_only_no_import", True))
            self.log(
                "图片型年报导出: "
                f"OCR={'启用' if enable_image_report_ocr else '关闭'}, "
                f"保留图片={'是' if keep_image_report_images else '否'}, "
                f"metadata={'生成' if generate_image_report_metadata else '不生成'}, "
                f"{'只导出不上传' if export_only_no_import else '允许可选上传'}"
            )

            success_count = 0
            processed_count = 0
            skipped_count = 0
            tasks = []
            manifest_records = []

            budget_report_mode = bool(cfg.get("budget_report_mode", False))
            budget_report_type = str(cfg.get("budget_report_type", "\u9884\u7b97") or "\u9884\u7b97").strip()
            budget_report_only_unfinished = bool(cfg.get("budget_report_only_unfinished", False))
            if budget_report_type not in ("\u9884\u7b97", "\u51b3\u7b97"):
                budget_report_type = "\u9884\u7b97"

            # ============ Putuo Budget Mode ============
            if budget_report_mode:
                self.log("=" * 40)
                self.log(f"[Budget Mode] Start batch download ({budget_report_type})")
                if budget_report_only_unfinished:
                    self.log("[Budget Mode] Resume unfinished units only")
                self.log("=" * 40)
                try:
                    result = self._crawl_putuo_budget_reports(
                        start_url=url,
                        year_text=year,
                        report_type=budget_report_type,
                        save_dir_base=save_dir_base,
                        interval=interval,
                        only_unfinished=budget_report_only_unfinished,
                    )
                    records = result.get("records", [])
                    excel_path = result.get("excel_path")
                    save_root = result.get("save_root")
                    channels = result.get("channels", [])
                    scanned_channels = int(result.get("scanned_channels", len(channels)) or 0)
                    skipped_done_channels = int(result.get("skipped_done_channels", 0) or 0)
                    unit_catalog_path = result.get("unit_catalog_path")
                    pending_catalog_path = result.get("pending_catalog_path")
                    state_path = result.get("state_path")
                    department_results = result.get("departments", []) or []
                    department_roots = result.get("department_roots", []) or []

                    self.log("")
                    self.log("=" * 40)
                    if scanned_channels == 0 and skipped_done_channels > 0 and budget_report_only_unfinished:
                        self.log("[OK] Budget mode finished: no pending unit to scan")
                        self.log(f"Skipped completed units: {skipped_done_channels}")
                        self.log(f"Save dir: {save_root}")
                        if unit_catalog_path:
                            self.log(f"Unit catalog: {unit_catalog_path}")
                        if pending_catalog_path:
                            self.log(f"Pending list: {pending_catalog_path}")
                        if state_path:
                            self.log(f"State file: {state_path}")
                        messagebox.showinfo("Done", "Budget mode finished.\nNo pending unit to scan.")
                    elif records:
                        self.log(f"[OK] Budget mode finished: {len(records)} PDF files")
                        self.log(f"Scanned units: {scanned_channels}")
                        if department_roots:
                            self.log(f"Departments: {len(department_roots)}")
                        if skipped_done_channels:
                            self.log(f"Skipped completed units: {skipped_done_channels}")
                        self.log(f"Save dir: {save_root}")
                        for dept in department_results:
                            dept_records = dept.get("records", []) or []
                            downloaded_count = sum(1 for row in dept_records if row.get("status") == "已下载")
                            self.log(f"Department: {dept.get('department_name', '')} | Files: {downloaded_count}")
                        if unit_catalog_path:
                            self.log(f"Unit catalog: {unit_catalog_path}")
                        if pending_catalog_path:
                            self.log(f"Pending list: {pending_catalog_path}")
                        if state_path:
                            self.log(f"State file: {state_path}")
                        if excel_path:
                            self.log(f"Excel: {excel_path}")
                        messagebox.showinfo(
                            "Done",
                            f"Budget mode finished.\nFiles: {len(records)}\nDepartments: {len(department_roots) or len(department_results)}\nScanned units: {scanned_channels}",
                        )
                    else:
                        self.log("[WARN] Budget mode finished, no matched PDF found")
                        self.log(f"Scanned units: {scanned_channels}")
                        if department_roots:
                            self.log(f"Departments: {len(department_roots)}")
                        if skipped_done_channels:
                            self.log(f"Skipped completed units: {skipped_done_channels}")
                        self.log(f"Save dir: {save_root}")
                        if unit_catalog_path:
                            self.log(f"Unit catalog: {unit_catalog_path}")
                        if pending_catalog_path:
                            self.log(f"Pending list: {pending_catalog_path}")
                        if state_path:
                            self.log(f"State file: {state_path}")
                        messagebox.showwarning("Done", "Budget mode finished, but no matched PDF was found.")
                except Exception as e:
                    self.log(f"[ERROR] Budget mode failed: {e}")
                    import traceback
                    self.log(traceback.format_exc())
                    messagebox.showerror("Failed", "Budget mode failed. Please check logs.")

                self.btn_start.config(state="normal")
                self.btn_stop.config(state="disabled")
                self.btn_skip.config(state="disabled")
                return

            if single_page_mode:
                self.log("=" * 40)
                self.log("【单页模式】直接下载指定页面")
                self.log("=" * 40)
                
                # 确定保存目录
                from urllib.parse import urlsplit
                netloc_lower = urlsplit(url).netloc.lower()
                
                # 使用规则加载器识别区县
                from rules import get_region_by_url
                rule = get_region_by_url(url)
                
                save_dir = save_dir_base
                if rule:
                    # 使用层级结构: 省/市/区县
                    province = rule.province or "未分类省份"
                    city = rule.city or "未分类城市"
                    region_name = rule.name or "未分类区县"
                    save_dir = os.path.join(save_dir_base, province, city, region_name)
                    self.log(f"  -> 识别到规则: {province}/{city}/{region_name}")
                else:
                    # 如果规则库没有匹配，使用通用判断
                    if netloc_lower.endswith("suqian.gov.cn"):
                        save_dir = os.path.join(save_dir_base, "江苏省", "宿迁市", "未分类")
                        self.log("  -> 识别到宿迁站点，使用默认路径")
                
                if not os.path.exists(save_dir):
                    os.makedirs(save_dir)
                self.log(f"保存目录: {save_dir}")
                
                # 分析页面类型并下载
                import requests
                from bs4 import BeautifulSoup
                
                try:
                    self.log(f"正在分析页面: {url}")
                    headers = {
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    }
                    success_count = 1 if self._process_single_page_download(
                        url=url,
                        year=year,
                        save_dir=save_dir,
                        headers=headers,
                        rule=rule,
                        enable_image_report_ocr=enable_image_report_ocr,
                        keep_image_report_images=keep_image_report_images,
                        generate_image_report_metadata=generate_image_report_metadata,
                        manifest_records=manifest_records,
                    ) else 0

                    self.log("")
                    self.log("=" * 40)
                    if success_count > 0:
                        try:
                            manifest_path = self._write_manifest(manifest_records, save_dir, year=year)
                            if manifest_path:
                                self.log(f"[OK] manifest 宸插鍑? {manifest_path}")
                        except Exception as e:
                            self.log(f"[WARN] manifest 瀵煎嚭澶辫触: {e}")
                        self.log("[OK] single page download completed")
                        messagebox.showinfo("Done", "Single page download completed.")
                    else:
                        self.log("[FAIL] single page download failed")
                        messagebox.showerror("Failed", "Single page download failed. Please check logs.")

                    self.btn_start.config(state="normal")
                    self.btn_stop.config(state="disabled")
                    self.btn_skip.config(state="disabled")
                    return
                except Exception as e:
                    self.log(f"[ERROR] single page download failed: {e}")
                    import traceback
                    self.log(traceback.format_exc())
                    messagebox.showerror("Failed", "Single page download failed. Please check logs.")
                    self.btn_start.config(state="normal")
                    self.btn_stop.config(state="disabled")
                    self.btn_skip.config(state="disabled")
                    return

            # ============ 正常批量采集模式 ============
            
            # 预先判断全局区域，锁定保存目录
            from urllib.parse import urlsplit
            from rules import get_region_by_url, get_rule_loader
            
            rule = get_region_by_url(url)
            global_rule = rule # 保存全局规则引用

            save_dir = save_dir_base
            region_name = None
            
            if rule:
                # 使用层级结构: 省/市/区县
                province = rule.province or "未分类省份"
                city = rule.city or "未分类城市"
                region_name = rule.name or "未分类区县"
                save_dir = os.path.join(save_dir_base, province, city, region_name)
                self.log(f"  -> 根据规则锁定保存目录: {save_dir}")
            elif urlsplit(url).netloc.lower().endswith("suqian.gov.cn"):
                 save_dir = os.path.join(save_dir_base, "江苏省", "宿迁市", "未分类")
                 region_name = "宿迁市"
                 self.log(f"  -> 识别到宿迁站点，使用默认路径: {save_dir}")

            if not os.path.exists(save_dir):
                os.makedirs(save_dir)
            
            written_paths = []
            html_fetcher = None
            browser_binary_fetcher = None
            
            # 过滤：只处理目标年份的报告
            # 从标题中提取年份（如"南京市2018年政府信息公开" -> 2018），与目标年份比较
            def extract_year_from_title(title):
                match = re.search(r'(20\d{2})', title)
                return match.group(1) if match else None

            def extract_region_name(text):
                if not text:
                    return None
                matches = re.findall(r'([\u4e00-\u9fff]{2,6}(区|县|市))', text)
                return matches[-1][0] if matches else None

            def ensure_region_dir(task):
                nonlocal region_name, save_dir, global_rule
                
                # 如果已经有了全局规则（通常是入口URL确定的），就不再变动目录
                # 除非是完全未知的外部链接，但这里逻辑是优先信赖入口规则
                if global_rule:
                    return

                # 尝试从任务名中提取区县信息，并查找对应的规则
                candidate_name = extract_region_name(task.unit_name) or extract_region_name(task.report_title)
                
                if candidate_name:
                    # 如果当前还没定目录，或者发现新的区县名（且不仅仅是"外链"）
                    if region_name is None or (region_name == "外链" and candidate_name != region_name):
                        # 尝试去规则库找这个名字对应的层级
                        loader = get_rule_loader()
                        # 这里存在歧义，因为名字可能重复（如"鼓楼区"），但在单次采集中通常是在某个市内
                        # 我们可以先尝试按名字找，如果能找到规则，就用规则的层级
                        # 为了简单，这里先假设名字能匹配到一个规则
                        
                        # 简单的名字查找
                        matches = [r for r in loader.rules if r.name == candidate_name]
                        if matches:
                            matched_rule = matches[0] # 取第一个匹配的
                            province = matched_rule.province or "未分类省份"
                            city = matched_rule.city or "未分类城市"
                            
                            new_dir = os.path.join(save_dir_base, province, city, candidate_name)
                            
                            # 如果之前的目录是临时的（如"外链"），可能需要迁移文件? 
                            # 暂不处理迁移，太复杂且风险高，直接切换目录
                            
                            save_dir = new_dir
                            region_name = candidate_name
                            self.log(f"  -> 根据名称识别到层级目录: {save_dir}")
                        else:
                            # 没找到规则，但在名字里发现了“区县”，就按旧逻辑或者放个平铺目录?
                            # 为了保持一致性，还是尽量放层级，但不知道省市...
                            # 暂时回退到 flat 结构，或者放到 "未知省份/未知城市/candidate"
                             pass # 保持当前 save_dir 或者 logic 

                        if not os.path.exists(save_dir):
                            os.makedirs(save_dir)
                    return

                if region_name is None:
                    region_name = "外链"
                    save_dir = os.path.join(save_dir_base, "其他来源", "外链")
                    if not os.path.exists(save_dir):
                        os.makedirs(save_dir)
                    self.log(f"  -> 保存目录切换为: {save_dir}")

            def process_task(task):
                ensure_region_dir(task)
                delay = max(0.6, interval * 0.6)
                if global_rule:
                    try:
                        delay = float(global_rule.features.get("process_delay_seconds", delay))
                    except Exception:
                        pass
                if delay > 0:
                    time.sleep(random.uniform(max(0, delay * 0.6), delay * 1.4))
                common_headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    "Referer": url,
                }

                # 直接保存到根目录，不创建子文件夹
                safe_unit = re.sub(r'[\\/:*?"<>|\r\n\t]+', '_', task.unit_name)
                # 使用报告标题生成文件名，确保每个文件都是唯一的
                safe_title = re.sub(r'[\\/:*?"<>|\r\n\t]+', '_', task.report_title)[:60]
                filename_base = f"{safe_unit}_{safe_title}"
                if task.source_type == "pdf":
                    self.log("  -> 正在下载 PDF...")
                    headers = dict(common_headers)
                    headers["Accept"] = "application/pdf,*/*"
                    pdf_save = self._download_pdf_file_with_browser_fallback(
                        task.url,
                        save_dir,
                        filename_base,
                        headers=headers,
                        browser_fetcher=browser_binary_fetcher,
                        referer=task.url,
                    )
                    if pdf_save:
                        self.log(f"  -> PDF 下载成功: {pdf_save}")
                        written_paths.append(pdf_save)
                        return True
                    self.log("  -> PDF 下载失败")
                    return False
                
                # 根据 source_type 决定处理方式
                if task.source_type == "pdf":
                    # PDF: 直接下载，不需要AI OCR
                    self.log("  -> 正在下载 PDF...")
                    try:
                        import requests
                        headers = dict(common_headers)
                        headers["Accept"] = "application/pdf,*/*"
                        r = requests.get(task.url, headers=headers, timeout=60, verify=False)
                        if r.status_code == 200 and len(r.content) > 1000:
                            pdf_save = os.path.join(save_dir, f"{filename_base}.pdf")
                            with open(pdf_save, "wb") as f:
                                f.write(r.content)
                            self.log(f"  -> PDF 下载成功: {pdf_save} ({len(r.content)//1024} KB)")
                            written_paths.append(pdf_save)
                        else:
                            self.log(f"  -> PDF 下载失败: 状态码={r.status_code}, 大小={len(r.content)}")
                    except Exception as e:
                        self.log(f"  -> PDF 下载失败: {e}")
                        
                elif task.source_type == "image":
                    # 图片类年报: 需要 AI OCR 转文本
                    self.log("  -> 检测到图片型年报，导出 Markdown 导入包...")
                    try:
                        import requests
                        r = requests.get(task.url, headers=common_headers, timeout=30, verify=False)
                        if hasattr(r, "encoding") and (r.encoding is None or r.encoding.lower() == 'iso-8859-1'):
                            r.encoding = r.apparent_encoding
                        result = export_image_report_package(
                            source_url=task.url,
                            html_text=r.text,
                            output_dir=save_dir,
                            filename_base=filename_base,
                            title=task.report_title,
                            region_name=region_name or "",
                            unit_name=task.unit_name,
                            year=task.year or year,
                            log_func=self.log,
                            enable_ocr=enable_image_report_ocr,
                            keep_images=keep_image_report_images,
                            generate_metadata=generate_image_report_metadata,
                        )
                        written_paths.append(result.get("markdown_path"))
                        manifest_records.append({
                            "source_url": task.url,
                            "markdown_path": result.get("markdown_path"),
                            "metadata_path": result.get("metadata_path"),
                            "quality_status": result.get("quality_status"),
                            "warnings": result.get("warnings", []),
                        })
                        return bool(result.get("ok")) or result.get("quality_status") == "warning"
                    except Exception as e:
                        self.log(f"  -> 图片型年报导出失败: {e}")
                        return False
                    
                else:
                    # HTML: 先抓取内容，判断是否需要OCR
                    # 如果需要OCR，只保存OCR文本；如果不需要，只保存HTML
                    # 避免 "一个txt一个html" 的情况
                    """
                    headers = dict(common_headers)
                    headers["Accept"] = "application/pdf,*/*"
                    pdf_save = self._download_pdf_file_with_browser_fallback(
                        task.url,
                        save_dir,
                        filename_base,
                        headers=headers,
                        browser_fetcher=browser_binary_fetcher,
                        referer=url,
                    )
                    if pdf_save:
                        self.log(f"  -> PDF 涓嬭浇鎴愬姛: {pdf_save}")
                        written_paths.append(pdf_save)
                        return True
                    self.log("  -> PDF 涓嬭浇澶辫触")
                    return False
                    """
                    try:
                        import requests
                        from bs4 import BeautifulSoup
                        
                        # 1. 抓取内容
                        cached_html_text = getattr(task, "cached_html_text", None)
                        if cached_html_text:
                            class CachedResponse:
                                status_code = 200
                                encoding = "utf-8"
                                apparent_encoding = "utf-8"

                                def __init__(self, text, base_url=None):
                                    self.text = text
                                    self.base_url = base_url

                            self.log("  -> 使用扫描阶段缓存页面，直接保存/解析...")
                            r = CachedResponse(cached_html_text, getattr(task, "cached_base_url", task.url))
                        elif html_fetcher:
                            r = html_fetcher(task.url, getattr(task, "year", None))
                        else:
                            r = requests.get(task.url, headers=common_headers, timeout=30, verify=False)
                        if not r:
                            self.log("  -> 页面抓取失败")
                            return False
                        if getattr(r, "status_code", 200) != 200:
                            self.log(f"  -> 页面抓取失败: 状态码={getattr(r, 'status_code', '未知')}")
                            return False
                        if hasattr(r, "encoding") and (r.encoding is None or r.encoding.lower() == 'iso-8859-1'):
                            r.encoding = r.apparent_encoding
                        html_text = r.text
                        if not getattr(task, "pub_date", ""):
                            detail_pub_date = self._extract_publish_date_from_html(html_text)
                            if detail_pub_date:
                                task.pub_date = detail_pub_date

                        # 优先下载详情页中的 PDF 附件，避免只保存一层 HTML 壳页面
                        pdf_links = self._extract_pdf_links_from_detail(
                            task.url,
                            headers=common_headers,
                            fallback_name=task.report_title,
                            html_text=html_text,
                        )
                        if pdf_links:
                            self.log(f"  -> 发现 {len(pdf_links)} 个 PDF 附件，优先下载附件...")
                            pdf_saved = 0
                            for idx, pdf in enumerate(pdf_links, 1):
                                pdf_url = str(pdf.get("url") or "").strip()
                                if not pdf_url:
                                    continue
                                pdf_name_base = filename_base
                                if len(pdf_links) > 1:
                                    pdf_name_base = f"{filename_base}_Att{idx}"
                                local_path = self._download_pdf_file_with_browser_fallback(
                                    pdf_url,
                                    save_dir,
                                    pdf_name_base,
                                    headers=common_headers,
                                    browser_fetcher=None if cached_html_text else browser_binary_fetcher,
                                    referer=task.url,
                                )
                                if not local_path:
                                    continue
                                written_paths.append(local_path)
                                pdf_saved += 1
                                self.log(f"  -> PDF 下载成功: {local_path}")

                            if pdf_saved > 0:
                                return True

                            self.log("  -> PDF 附件下载失败，回退为 HTML/OCR 处理...")
                        
                        # 2. 判断是否需要 OCR
                        detection = detect_image_report(html_text, task.url, title=task.report_title)
                        need_ocr = bool(detection.get("ocr_required")) and enable_image_report_ocr
                        text_len = 0
                        img_count = 0
                        img_ref_score = 0
                        raw_img_count = 0
                        table_hint_score = 0
                        large_img_count = 0
                        try:
                            soup = BeautifulSoup(html_text, "html.parser")
                            container = None
                            for sel in [
                                ("id", "zoomcon"),
                                ("class", "article-content"),
                                ("class", "content"),
                                ("class", "TRS_Editor"),
                                ("class", "ucapcontent"),
                            ]:
                                key, val = sel
                                if key == "id":
                                    container = soup.find(id=val)
                                else:
                                    container = soup.find(class_=re.compile(val))
                                if container:
                                    break
                            if not container:
                                container = soup.body or soup
                            text_content = container.get_text(strip=True)
                            text_len = len(text_content)
                            img_stats = self._analyze_container_images(container)
                            raw_img_count = img_stats["img_count"]
                            img_count = img_stats["content_img_count"]
                            img_ref_score = img_stats["img_ref_score"]
                            table_hint_score = img_stats["table_hint_score"]
                            large_img_count = img_stats["large_img_count"]

                            title_text = ""
                            if soup.title and soup.title.string:
                                title_text = soup.title.string.strip()
                            combined_text = title_text + text_content
                            annual_keywords = ["政府信息公开年报", "政府信息公开工作年度报告", "年报", "年度报告"]
                            has_annual = any(k in combined_text for k in annual_keywords)

                            try:
                                from urllib.parse import urlsplit
                                parts = urlsplit(task.url)
                                netloc_lower = (parts.netloc or "").lower()
                                path_lower = (parts.path or "").lower()
                                is_shuyang_gknb = netloc_lower.endswith("shuyang.gov.cn") and "/gknb/" in path_lower
                                is_siyang_gknb = netloc_lower.endswith("siyang.gov.cn") and ("/gknb/" in path_lower or "/xxgknb/" in path_lower)
                                is_njna = "njna.nanjing.gov.cn" in netloc_lower
                                is_shhuangpu = netloc_lower.endswith("shhuangpu.gov.cn")
                            except Exception:
                                is_shuyang_gknb = False
                                is_siyang_gknb = False
                                is_njna = False
                                is_shhuangpu = False

                            hint_score = img_ref_score + table_hint_score + (large_img_count * 2)
                            save_non_pdf_as_html = bool(
                                is_shhuangpu
                                or (
                                    global_rule
                                    and (getattr(global_rule, "features", None) or {}).get("save_non_pdf_as_html")
                                )
                            )

                            # 核心识别逻辑优化
                            if save_non_pdf_as_html:
                                need_ocr = False
                            elif is_shuyang_gknb and has_annual and img_count >= 1 and enable_image_report_ocr:
                                need_ocr = True
                            elif is_siyang_gknb and has_annual and img_count >= 1 and enable_image_report_ocr:
                                need_ocr = True
                            elif img_count >= 1 and text_len < 400 and enable_image_report_ocr:
                                # 只有当容器内确实有图片标签且文本极少时，才考虑那是图片年报
                                need_ocr = True
                            elif img_ref_score >= 5 and text_len < 1200 and enable_image_report_ocr:
                                need_ocr = True
                            elif img_count >= 5 and has_annual and text_len < 1000 and enable_image_report_ocr:
                                # 较多图片且文本量不足时开启
                                need_ocr = True
                            elif has_annual and hint_score >= 3 and text_len < 8000 and enable_image_report_ocr:
                                need_ocr = True
                            elif has_annual and img_count >= 2 and text_len < 3000 and enable_image_report_ocr:
                                need_ocr = True
                            # 江北新区/浦口区特殊处理：如果图片不多，坚决不使用OCR，防止误判
                            if is_njna and img_count < 3:
                                need_ocr = False

                            if getattr(task, 'force_ocr', False) and not save_non_pdf_as_html and enable_image_report_ocr:
                                need_ocr = True

                        except Exception as ocr_check_err:
                            self.log(f"  -> OCR 预检测出错: {ocr_check_err}")

                        # 3. 分支处理 - 恢复互斥逻辑，避免产生多余文件
                        source_type = "image_report" if need_ocr else "html"
                        self.log(f"  -> OCR判断: source_type={source_type}, image_count={img_count}, text_length={text_len}, ocr_required={str(need_ocr).lower()}, raw_images={raw_img_count}, img_score={img_ref_score}, table_hint={table_hint_score}, large_img={large_img_count}")
                        
                        if need_ocr:
                            self.log("  -> 检测到图片型年报，导出 Markdown 导入包...")
                            try:
                                result = export_image_report_package(
                                    source_url=task.url,
                                    html_text=html_text,
                                    output_dir=save_dir,
                                    filename_base=filename_base,
                                    title=task.report_title,
                                    region_name=region_name or "",
                                    unit_name=task.unit_name,
                                    year=task.year or year,
                                    log_func=self.log,
                                    enable_ocr=enable_image_report_ocr,
                                    keep_images=keep_image_report_images,
                                    generate_metadata=generate_image_report_metadata,
                                )
                                written_paths.append(result.get("markdown_path"))
                                manifest_records.append({
                                    "source_url": task.url,
                                    "markdown_path": result.get("markdown_path"),
                                    "metadata_path": result.get("metadata_path"),
                                    "quality_status": result.get("quality_status"),
                                    "warnings": result.get("warnings", []),
                                })
                                self.log(f"  -> OCR质量状态: {result.get('quality_status')}")
                                if not result.get("ok") and result.get("quality_status") == "failed":
                                    return False
                            except Exception as ocr_err:
                                self.log(f"  -> OCR 失败: {ocr_err}")
                                # 保底存一份 HTML
                                html_save = os.path.join(save_dir, f"{filename_base}.html")
                                with open(html_save, "w", encoding="utf-8") as f:
                                    f.write(html_text)
                                written_paths.append(html_save)
                        else:
                            # 正常 HTML
                            self.log("  -> 正在保存 HTML...")
                            html_save = os.path.join(save_dir, f"{filename_base}.html")
                            with open(html_save, "w", encoding="utf-8") as f:
                                f.write(html_text)
                            written_paths.append(html_save)
                            self.log(f"  -> HTML 保存成功: {html_save}")


                    except Exception as e:
                        self.log(f"  -> 处理失败: {e}")
                        return False
                
                return True


            def match_task(task):
                text = f"{task.unit_name} {task.report_title} {task.url}"
                if include_keywords and not any(k in text for k in include_keywords):
                    return False
                if exclude_keywords and any(k in text for k in exclude_keywords):
                    return False
                return True

            def on_task_found(task):
                nonlocal success_count, processed_count, skipped_count
                if not match_task(task):
                    skipped_count += 1
                    return
                tasks.append(task)
                if self.stop_event.is_set():
                    return
                ensure_region_dir(task)
                if extract_year_from_title(task.report_title) != year:
                    return
                processed_count += 1
                self.log(f"[{processed_count}] 处理: {task.unit_name} - {task.report_title}")
                ok = process_task(task)
                if ok:
                    entry_name = current_entry.get("name") or task.unit_name
                    is_huangpu_flow = bool(global_rule and getattr(global_rule, "page_type", "") == "shanghai_huangpu_browser_nav")
                    
                    # [修改] 始终显示具体的单位进度条目
                    # 即使是在"部门2024年..."这样的分类下抓取到的，也要把具体的“某某局”显示出来
                    if task.unit_name != current_entry.get("name"):
                         self._ui_call(self.progress_mark_start, task.unit_name)
                         self._ui_call(self.progress_inc_done, task.unit_name, 1)
                         self._ui_call(self.progress_mark_done, task.unit_name, 1)

                    # 如果有分类父级（如“部门年报”），同时也更新父级的进度计数
                    if current_entry.get("name"):
                          self._ui_call(self.progress_inc_done, current_entry.get("name"), 1)
                          if is_huangpu_flow:
                              self._ui_call(self.progress_mark_done, current_entry.get("name"), 1)
                    
                    success_count += 1
                else:
                    self.log(f"[WARN] 下载/保存失败: {task.unit_name} - {task.report_title}")
                    # 显示为失败状态
                    entry_name = current_entry.get("name") or task.unit_name
                    self._ui_call(self.progress_mark_failed, entry_name)
                self.log("") # 空行分隔任务

            current_entry = {"name": None}

            def on_entries(entries):
                self._ui_call(self.progress_set_entries, entries)

            def on_entry_start(name, url=None, index=None, total=None):
                current_entry["name"] = name
                self._ui_call(self.progress_mark_start, name)

            def on_entry_done(name, found_count=None):
                if global_rule and getattr(global_rule, "page_type", "") == "shanghai_huangpu_browser_nav":
                    self._ui_call(self.progress_mark_pending_download, name, found_count)
                else:
                    self._ui_call(self.progress_mark_done, name, found_count)
                if current_entry.get("name") == name:
                    current_entry["name"] = None
            
            self.log("  -> 启用边扫描边下载模式")
            display_profile = "自动" if site_profile.upper() == "AUTO" else site_profile
            if region_name:
                display_profile = f"{display_profile}-{region_name}"
            
            self.log(f"  -> 采集类型: {display_profile}")
            crawler = Crawler(
                log_func=self.log,
                delay=interval,
                stop_event=self.stop_event,
                skip_event=self.skip_event,
                on_task=on_task_found,
                include_keywords=include_keywords,
                exclude_keywords=exclude_keywords,
                on_entries=on_entries,
                on_entry_start=on_entry_start,
                on_entry_done=on_entry_done,
                debug=debug_logs,
                site_profile=site_profile
            )
            html_fetcher = crawler._request
            browser_binary_fetcher = getattr(crawler, "download_binary_with_browser", None)
            crawler.crawl(url, year)
            
            if not tasks:
                self.log("[ERROR] 未找到任何符合条件的报告链接。")
                self.reset_ui()
                return

            if region_name in (None, "外链"):
                candidate = None
                for t in tasks:
                    candidate = extract_region_name(t.unit_name) or extract_region_name(t.report_title)
                    if candidate:
                        break
                if candidate and candidate != region_name:
                    old_dir = save_dir
                    new_dir = os.path.join(save_dir_base, candidate)
                    if not os.path.exists(new_dir):
                        os.makedirs(new_dir)
                    for p in list(written_paths):
                        if not os.path.exists(p):
                            continue
                        dest = os.path.join(new_dir, os.path.basename(p))
                        shutil.move(p, dest)
                        written_paths[written_paths.index(p)] = dest
                    if old_dir != save_dir_base and old_dir != new_dir:
                        try:
                            os.rmdir(old_dir)
                        except Exception:
                            pass
                    region_name = candidate
                    save_dir = new_dir
                    self.log(f"  -> 保存目录切换为: {save_dir}")

            try:
                manifest_path = self._write_manifest(manifest_records, save_dir, year=year)
                if manifest_path:
                    self.log(f"[OK] manifest 已导出: {manifest_path}")
            except Exception as e:
                self.log(f"[WARN] manifest 导出失败: {e}")

            filtered_tasks = [t for t in tasks if extract_year_from_title(t.report_title) == year]
            if len(filtered_tasks) < len(tasks):
                self.log(f"[WARN] 过滤后保留 {len(filtered_tasks)}/{len(tasks)} 条目标年份({year})的报告")
            self.log(f"\n[OK] 共发现 {len(tasks)} 个任务，已处理 {success_count} 条。\n")

            # 生成结果清单 Excel
            try:
                import openpyxl
                wb = openpyxl.Workbook()
                ws = wb.active
                ws.title = "采集结果"
                excel_path = os.path.join(save_dir, f"采集清单_{year}.xlsx")
                ws.append(["单位", "报告标题", "年份", "发布日期", "原文链接", "本地路径"])
                for t in tasks:
                    safe_unit = t.unit_name.replace("/", "_").replace("\\", "_").replace(":", "_")
                    safe_title = t.report_title.replace("/", "_").replace("\\", "_").replace(":", "_").replace("?", "_").replace("？", "_")[:50]
                    filename_base = f"{safe_unit}_{safe_title}"
                    ext = ".pdf" if t.source_type == "pdf" else ".html"
                    local_p = os.path.join(save_dir, f"{filename_base}{ext}")
                    pdate = getattr(t, "pub_date", "")
                    ws.append([t.unit_name, t.report_title, t.year, pdate, t.url, local_p])
                
                wb.save(excel_path)
                self.log(f"[OK] 结果清单已导出: {excel_path}")
            except Exception as e:
                self.log(f"[WARN] Excel 导出失败: {e}")

            self.log("="*30)
            self.log(f"任务结束。成功处理: {success_count}/{len(tasks)}")
            messagebox.showinfo("完成", f"采集完成！共处理 {success_count} 条。")

        except Exception as e:
            self.log(f"[ERROR] 发生严重错误: {e}")
            import traceback
            traceback.print_exc()
        finally:
            self.reset_ui()


    def reset_ui(self):
        self.btn_start.config(state="normal")
        if hasattr(self, "btn_fill_dates"):
            self.btn_fill_dates.config(state="normal")
        self.btn_stop.config(state="disabled")
        self.btn_skip.config(state="disabled")

if __name__ == "__main__":
    root = tk.Tk()
    app = App(root)
    root.mainloop()
