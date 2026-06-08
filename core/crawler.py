import requests
import os
import json
from bs4 import BeautifulSoup, Tag
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qs, urlencode
import re
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

import random

@dataclass
class ReportTask:
    unit_name: str
    report_title: str
    url: str
    year: str
    source_type: str = "unknown" # html, pdf, image, mixed

class Crawler:
    def __init__(
        self,
        log_func=print,
        delay=3,
        stop_event=None,
        on_task=None,
        include_keywords=None,
        exclude_keywords=None,
        on_entries=None,
        on_entry_start=None,
        on_entry_done=None,
        skip_event=None,
        debug=False,
        site_profile="AUTO"
    ):
        self.log = log_func
        self.visited = set()
        self.base_delay = delay
        self.stop_event = stop_event
        self.on_task = on_task
        self.include_keywords = [k for k in (include_keywords or []) if k]
        # 默认排除的无关内容（总是应用）
        default_excludes = [
            "个人办事", "企业办事", "办事指南", "网上办事",
            "手机客户端", "微博", "微信", "APP下载", "扫码",
            "登录", "注册", "用户中心", "个人中心",
            "首页", "网站地图", "联系我们", "关于我们",
            "英文版", "无障碍", "长者版", "政务服务",
            "互动交流", "公众参与", "在线咨询", "投诉举报",
            "常见问题", "FAQ", "帮助中心",
            "ICP备", "公网安备", "备案", "beian", "miit"
        ]
        self.exclude_keywords = default_excludes + [k for k in (exclude_keywords or []) if k]
        self.on_entries = on_entries
        self.on_entry_start = on_entry_start
        self.on_entry_done = on_entry_done
        self.skip_event = skip_event
        self.debug = bool(debug)
        self.site_profile = (site_profile or "AUTO").strip()
        self._skip_current_entry = False
        self._browser_cookies = []
        self._browser_user_agent = DEFAULT_HEADERS["User-Agent"]

    def _sleep_random(self):
        """模拟人工操作的随机延时"""
        # 在基础延时的基础上，增加 ±50% 的随机抖动
        # 如果 base_delay = 3, 则 实际延时在 1.5s ~ 4.5s 之间
        # 这种不规律的请求间隔是防止反爬的最有效手段之一
        jitter = self.base_delay * 0.5
        actual_sleep = random.uniform(self.base_delay - jitter, self.base_delay + jitter)
        if actual_sleep < 0.5: actual_sleep = 0.5 # 至少睡0.5s
        time.sleep(actual_sleep)

    def _emit_task(self, task):
        if not callable(self.on_task):
            return
        try:
            self.on_task(task)
        except Exception as e:
            self.log(f"  -> 任务回调失败: {e}")

    def _emit_entries(self, entries):
        if not callable(self.on_entries):
            return
        try:
            self.on_entries(entries)
        except Exception as e:
            self.log(f"  -> 条目列表回调失败: {e}")

    def _emit_entry_start(self, name, url=None, index=None, total=None):
        if not callable(self.on_entry_start):
            return
        try:
            self.on_entry_start(name, url, index, total)
        except Exception as e:
            self.log(f"  -> 条目开始回调失败: {e}")

    def _emit_entry_done(self, name, found_count=None):
        if not callable(self.on_entry_done):
            return
        try:
            self.on_entry_done(name, found_count)
        except Exception as e:
            self.log(f"  -> 条目完成回调失败: {e}")

    def _dlog(self, msg):
        if self.debug:
            self.log(f"  [DEBUG] {msg}")

    def _should_stop(self):
        return hasattr(self, 'stop_event') and self.stop_event and self.stop_event.is_set()

    def _check_skip_requested(self):
        if self.skip_event and self.skip_event.is_set():
            self.skip_event.clear()
            self._skip_current_entry = True
            return True
        return False

    def _consume_skip_current(self):
        if self._skip_current_entry:
            self._skip_current_entry = False
            return True
        return False

    def _is_nav_container(self, node):
        try:
            for parent in node.parents:
                name = (parent.name or "").lower()
                if name in ("nav", "header", "footer"):
                    return True
                cls = " ".join(parent.get("class", [])).lower()
                pid = (parent.get("id") or "").lower()
                for token in ["nav", "menu", "header", "footer", "breadcrumb", "crumb", "path", "tabs", "tab", "search"]:
                    if token in cls or token in pid:
                        return True
        except Exception:
            return False
        return False

    def _extract_link_href(self, node):
        if node is None:
            return None
        href = (node.get("href") or "").strip()
        if href and href not in ("#", "javascript:void(0)", "javascript:void(0);", "javascript:;"):
            if not href.lower().startswith("javascript"):
                return href
        for attr in ["data-href", "data-url", "data-link", "data-src"]:
            val = (node.get(attr) or "").strip()
            if val:
                return val
        onclick = node.get("onclick", "")
        if onclick:
            match = re.search(r"""['"]([^'"]+\.(s?html?|php|aspx|pdf)(\?[^'"]*)?)['"]""", onclick, re.I)
            if not match:
                match = re.search(r"""['"]([^'"]+)['"]""", onclick)
            if match:
                cand = match.group(1)
                if cand and not cand.lower().startswith("javascript"):
                    return cand
        return None

    def _filter_entry_links(self, links, label="entry", allow_all=False):
        if not links:
            return links
        if not self.include_keywords and not self.exclude_keywords:
            return links
        filtered = []
        for name, url in links:
            hay = f"{name} {url}"
            if self.exclude_keywords and any(k in hay for k in self.exclude_keywords):
                continue
            if allow_all:
                filtered.append((name, url))
                continue
            if self.include_keywords and not any(k in hay for k in self.include_keywords):
                continue
            filtered.append((name, url))
        if not allow_all and self.include_keywords and not filtered:
            self.log(f"  [WARN] {label} filter matched 0; please check keywords")
        elif len(filtered) != len(links):
            self.log(f"  -> {label} filter: {len(filtered)}/{len(links)}")
        return filtered

    def _looks_like_waf_challenge_page(self, resp, html_text):
        """识别被 WAF/反爬拦截后的挑战页，避免误当作正常列表页。"""
        if not html_text:
            return False
        if self._looks_like_real_site_content(html_text):
            return False

        try:
            status_code = int(getattr(resp, "status_code", 0) or 0)
        except Exception:
            status_code = 0

        try:
            headers = getattr(resp, "headers", {}) or {}
        except Exception:
            headers = {}

        server = str(headers.get("Server", "") or "").lower()
        html_lower = html_text.lower()
        score = 0

        if status_code == 202:
            score += 2
        if "waf" in server:
            score += 1
        if "!x7z," in html_lower:
            score += 2
        if re.search(r"""<script[^>]+src=["']/[^"']+\.[^"']+\.js["']""", html_text, re.I):
            score += 1
        if " r='m'" in html_lower or ' r="m"' in html_lower:
            score += 1
        if "<a " not in html_lower and len(html_text) > 5000:
            score += 1

        return score >= 3

    def _looks_like_real_site_content(self, html_text, body_text=""):
        """黄浦等站点的正常页面会残留安全脚本特征，先用真实内容特征兜底。"""
        html = html_text or ""
        body = body_text or ""
        combined = f"{body}\n{html}"
        link_count = len(re.findall(r"<a\b", html, re.I))

        site_markers = [
            "上海市黄浦区人民政府",
            "政府信息公开年度报告",
            "区政府信息公开年度报告",
            "部门街道政府信息公开年度报告",
            "当前位置",
        ]
        report_markers = ["政府信息公开", "年度报告", "年报"]

        if link_count >= 20 and any(m in combined for m in site_markers):
            return True
        if link_count >= 5 and any(m in combined for m in site_markers) and any(m in combined for m in report_markers):
            return True
        return False

    def _looks_like_waf_challenge_html(self, html_text, body_text=""):
        """仅根据 HTML/文本判断是否仍停留在 WAF 挑战页。"""
        if self._looks_like_real_site_content(html_text, body_text):
            return False

        combined = f"{html_text or ''}\n{body_text or ''}".lower()
        if not combined.strip():
            return False

        score = 0
        if "!x7z," in combined:
            score += 2
        if "fssbb" in combined:
            score += 2
        if "_$w8(" in combined or "_$fo()" in combined:
            score += 1
        if " r='m'" in combined or ' r="m"' in combined:
            score += 1
        if "document.createelement(\"section\")" in combined:
            score += 1
        if "<a " not in combined and len(combined) > 5000:
            score += 1
        return score >= 2

    def _looks_like_browser_error_content(self, page_url, html_text, body_text=""):
        page_url = str(page_url or "").strip().lower()
        html_lower = (html_text or "").lower()
        body_lower = (body_text or "").lower()
        if page_url.startswith("chrome-error://"):
            return True
        error_tokens = [
            "err_connection_closed",
            "this site can’t be reached",
            "this site can't be reached",
            "无法访问此网站",
            "网页无法打开",
            "chrome-error://chromewebdata/",
        ]
        return any(token in html_lower or token in body_lower for token in error_tokens)

    def _is_shhuangpu_url(self, url):
        try:
            return (urlsplit(url).netloc or "").lower().endswith("shhuangpu.gov.cn")
        except Exception:
            return "shhuangpu.gov.cn" in str(url or "").lower()

    def _swap_url_scheme(self, url, scheme):
        try:
            parts = urlsplit(url)
            if not parts.netloc:
                return url
            path = parts.path or "/"
            return urlunsplit((scheme, parts.netloc, path, parts.query, parts.fragment))
        except Exception:
            return url

    def _build_shhuangpu_bootstrap_urls(self, target_url):
        try:
            parts = urlsplit(target_url)
            netloc = parts.netloc
            path = parts.path or "/"
            query = parts.query
            if not netloc:
                return []
        except Exception:
            return []

        candidates = [
            urlunsplit(("http", netloc, "/", "", "")),
            urlunsplit(("http", netloc, "/zw/", "", "")),
        ]
        if path not in ("", "/", "/zw/"):
            candidates.append(urlunsplit(("http", netloc, path, query, "")))
        candidates.extend([
            urlunsplit(("https", netloc, "/", "", "")),
            urlunsplit(("https", netloc, "/zw/", "", "")),
        ])

        results = []
        seen = set()
        for item in candidates:
            if item and item not in seen:
                seen.add(item)
                results.append(item)
        return results

    def _sync_browser_cookies_from_context(self, context):
        try:
            cookies = context.cookies()
        except Exception:
            cookies = []
        if cookies:
            self._browser_cookies = cookies

    def _restore_browser_cookies_to_context(self, context, target_url=None):
        cookies = list(getattr(self, "_browser_cookies", []) or [])
        if not cookies:
            return
        try:
            if target_url:
                host = (urlsplit(target_url).netloc or "").lower()
                filtered = []
                for cookie in cookies:
                    domain = str(cookie.get("domain") or "").lstrip(".").lower()
                    if not domain or host == domain or host.endswith("." + domain):
                        filtered.append(cookie)
                if filtered:
                    cookies = filtered
            context.add_cookies(cookies)
        except Exception as e:
            self.log(f"  [WARN] 恢复浏览器 Cookie 失败: {e}")

    def _warmup_shhuangpu_browser_session(self, page, context, target_url, label="黄浦站点预热"):
        if not self._is_shhuangpu_url(target_url):
            return False

        warmed = False
        for warmup_url in self._build_shhuangpu_bootstrap_urls(target_url):
            try:
                self.log(f"  -> {label}: {warmup_url}")
                page.goto(warmup_url, wait_until="domcontentloaded", timeout=40000)
            except Exception as e:
                self.log(f"  [WARN] 预热打开失败: {e}")
                continue

            for wait_ms in (1500, 2500, 4000, 6000, 9000):
                try:
                    page.wait_for_timeout(wait_ms)
                except Exception:
                    pass
                try:
                    page.wait_for_load_state("networkidle", timeout=3000)
                except Exception:
                    pass

                try:
                    html = page.content()
                except Exception:
                    html = ""
                try:
                    body_text = page.locator("body").inner_text(timeout=1000) or ""
                except Exception:
                    body_text = ""
                try:
                    link_count = page.locator("a").count()
                except Exception:
                    link_count = 0
                try:
                    cookie_count = len(context.cookies())
                except Exception:
                    cookie_count = 0

                is_error = self._looks_like_browser_error_content(page.url, html, body_text)
                is_waf = self._looks_like_waf_challenge_html(html, body_text)
                self.log(
                    f"  -> 预热探测[{label}]: url={page.url}, html={len(html)}, "
                    f"text={len(body_text.strip())}, links={link_count}, cookies={cookie_count}, "
                    f"waf={is_waf}, error={is_error}"
                )
                if is_error:
                    break
                self._sync_browser_cookies_from_context(context)
                if not is_waf and (link_count > 0 or len(body_text.strip()) > 80 or len(html) > 1200):
                    return True

            self._sync_browser_cookies_from_context(context)
            if getattr(self, "_browser_cookies", None):
                warmed = True

        return warmed

    def _request(self, url, target_year=None, force_browser=False):
        """尝试获取页面内容，优先用 requests，失败则用 Playwright"""
        
        # 如果强制使用浏览器，直接走 Playwright
        if force_browser:
            self.log(f"  -> 强制使用浏览器渲染...")
            return self._request_with_browser(url, target_year)

        try:
            parts = urlsplit(url)
            netloc_lower = (parts.netloc or "").lower()
            path_lower = (parts.path or "").lower()
            if netloc_lower == "shcm.gov.cn" and ("goverlist" in path_lower or "goveryearreport" in path_lower):
                url = urlunsplit((parts.scheme, "www.shcm.gov.cn", parts.path, parts.query, parts.fragment))
                parts = urlsplit(url)
                netloc_lower = (parts.netloc or "").lower()
                path_lower = (parts.path or "").lower()
            if netloc_lower.endswith("shcm.gov.cn") and ("goverlist" in path_lower or "goveryearreport" in path_lower):
                self.log("  -> 崇明站点列表/导航页，切换到浏览器渲染以确保列表加载...")
                return self._request_with_browser(url, target_year)
        except Exception:
            pass
        
        try:
            resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=20, verify=False)
            if resp.encoding is None or resp.encoding.lower() == 'iso-8859-1':
                resp.encoding = resp.apparent_encoding
            try:
                resp.base_url = resp.url
            except Exception:
                pass
            
            html_text = resp.text
            html_lower = html_text.lower()

            if self._looks_like_waf_challenge_page(resp, html_text):
                self.log("  -> 检测到 WAF/挑战页，切换到浏览器渲染...")
                return self._request_with_browser(url, target_year)
            
            # 检查是否获取到了有效内容
            # 如果页面太短（可能被拦截）或者不包含任何链接，尝试用浏览器
            has_link_hint = (
                '<a ' in html_lower
                or 'onclick=' in html_lower
                or 'data-href' in html_lower
                or 'data-url' in html_lower
                or 'data-link' in html_lower
                or 'data-src' in html_lower
            )
            if len(html_text) < 500 and not has_link_hint:
                self.log(f"  -> 页面内容过短或无链接，尝试使用浏览器渲染...")
                return self._request_with_browser(url, target_year)
            
            # 淮安列表页：优先使用浏览器渲染，确保列表加载
            if self.site_profile == "淮安" and "cmsweb/zwgk" in url and "topic=" in url:
                self.log("  -> 淮安列表页，切换到浏览器渲染以确保列表加载...")
                return self._request_with_browser(url, target_year)

            # 关键修复：检测 iframe 导航页结构
            # 如果页面包含 iframe (特别是 name="dataList" 或类似)，说明真正内容在 iframe 里
            # 必须用 Playwright 才能获取 iframe 内容
            iframe_patterns = ['<iframe', 'name="datalist"', 'name="mainframe"', 'name="content"', 'id="datalist"']
            if any(pattern in html_lower for pattern in iframe_patterns):
                self.log(f"  -> 检测到 iframe 导航结构，切换到浏览器渲染以获取 iframe 内容...")
                return self._request_with_browser(url, target_year)
            
            return resp
        except Exception as e:
            self.log(f"  -> 请求失败 ({e})，尝试使用浏览器渲染...")
            return self._request_with_browser(url, target_year)
    
    def _request_with_browser(self, url, target_year=None):
        """使用 Playwright 获取 JS 渲染后的页面内容"""
        try:
            old_env = {}
            temp_root = None
            try:
                local_appdata = os.environ.get("LOCALAPPDATA") or ""
                base = local_appdata.strip() or os.path.expanduser("~")
                temp_root = os.path.join(base, "GovReportCollector", "playwright_tmp")
                os.makedirs(temp_root, exist_ok=True)
                for k in ["TMP", "TEMP", "TMPDIR"]:
                    old_env[k] = os.environ.get(k)
                    os.environ[k] = temp_root
            except Exception:
                temp_root = None
            from playwright.sync_api import sync_playwright
            
            class FakeResponse:
                def __init__(self, text, base_url=None, frame_sources=None):
                    self.text = text
                    self.status_code = 200
                    self.base_url = base_url
                    self.frame_sources = frame_sources or []
            
            with sync_playwright() as p:
                browser = None
                launch_kwargs = {
                    "headless": True,
                    "args": [
                        "--disable-blink-features=AutomationControlled",
                        "--disable-http2",
                    ],
                }
                launch_errors = []
                for channel_name in ("chrome", "msedge", None):
                    try:
                        if channel_name:
                            browser = p.chromium.launch(channel=channel_name, **launch_kwargs)
                        else:
                            browser = p.chromium.launch(**launch_kwargs)
                        break
                    except Exception as launch_err:
                        launch_errors.append(f"{channel_name or 'chromium'}: {launch_err}")
                if not browser:
                    raise RuntimeError(" ; ".join(launch_errors) or "浏览器启动失败")
                
                # 创建上下文，模拟真实浏览器特征
                context = browser.new_context(
                    user_agent=self._browser_user_agent,
                    viewport={"width": 1920, "height": 1080},
                    ignore_https_errors=True,
                    locale="zh-CN",
                    timezone_id="Asia/Shanghai",
                    accept_downloads=True,
                )
                context.set_extra_http_headers({
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                })
                context.add_init_script("""
                    Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
                    Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en-US', 'en']});
                    Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
                    window.chrome = window.chrome || { runtime: {} };
                """)
                self._restore_browser_cookies_to_context(context, url)
                
                page = context.new_page()
                if self._is_shhuangpu_url(url):
                    try:
                        self._warmup_shhuangpu_browser_session(page, context, url, label="黄浦站点预热")
                    except Exception as warm_err:
                        self.log(f"  [WARN] 黄浦站点预热失败: {warm_err}")
                
                def _page_metrics():
                    metrics = {
                        "html_len": 0,
                        "link_count": 0,
                        "text_len": 0,
                        "frame_count": 0,
                        "page_url": "",
                        "html_text": "",
                        "body_text": "",
                    }
                    try:
                        metrics["page_url"] = page.url or ""
                    except Exception:
                        pass
                    try:
                        metrics["html_text"] = page.content() or ""
                        metrics["html_len"] = len(metrics["html_text"])
                    except Exception:
                        pass
                    try:
                        metrics["link_count"] = page.locator("a").count()
                    except Exception:
                        pass
                    try:
                        metrics["body_text"] = page.locator("body").inner_text(timeout=1000) or ""
                        metrics["text_len"] = len(metrics["body_text"].strip())
                    except Exception:
                        pass
                    try:
                        metrics["frame_count"] = len(page.frames)
                    except Exception:
                        pass
                    return metrics

                def _wait_for_real_content(expect_year=None, stage_label="initial"):
                    snapshots = []
                    for wait_ms in (1500, 2500, 4000, 6000):
                        try:
                            page.wait_for_timeout(wait_ms)
                        except Exception:
                            pass
                        try:
                            page.wait_for_load_state("networkidle", timeout=3000)
                        except Exception:
                            pass
                        metrics = _page_metrics()
                        snapshots.append(metrics)
                        self.log(
                            f"  -> 浏览器内容探测[{stage_label}]: "
                            f"url={metrics['page_url']}, html={metrics['html_len']}, "
                            f"text={metrics['text_len']}, links={metrics['link_count']}, "
                            f"frames={metrics['frame_count']}"
                        )
                        if self._looks_like_browser_error_content(metrics["page_url"], metrics["html_text"], metrics["body_text"]):
                            self.log("  -> 当前仍是浏览器错误页，继续等待/重试")
                            continue
                        if self._looks_like_waf_challenge_html(metrics["html_text"], metrics["body_text"]):
                            self.log("  -> 当前仍是 WAF 挑战页，继续等待/重试")
                            self._sync_browser_cookies_from_context(context)
                            continue
                        self._sync_browser_cookies_from_context(context)
                        if metrics["link_count"] > 0 and (metrics["html_len"] > 500 or metrics["text_len"] > 100):
                            return True
                        if expect_year:
                            try:
                                if page.locator(f"text={expect_year}").count() > 0:
                                    return True
                            except Exception:
                                pass
                    return False

                try:
                    # 使用 domcontentloaded 而不是 networkidle，以防某些资源加载失败导致超时
                    page.goto(url, wait_until="domcontentloaded", timeout=40000)
                    url_lower = (url or "").lower()
                    if "goverlist" in url_lower:
                        try:
                            page.wait_for_load_state("networkidle", timeout=15000)
                        except Exception:
                            pass
                        try:
                            if target_year:
                                year_str = str(target_year)
                                page.wait_for_function(
                                    "y => document.body && document.body.innerText && document.body.innerText.includes(y)",
                                    year_str,
                                    timeout=15000,
                                )
                        except Exception:
                            pass
                        try:
                            page.wait_for_timeout(1500)
                        except Exception:
                            pass
                except Exception as pg_err:
                    self.log(f"  [WARN] 页面导航出现警告 (尝试继续): {pg_err}")
                
                # 等待一下确保动态内容加载
                page.wait_for_timeout(3000)
                target_year_str = str(target_year) if target_year else ""
                has_real_content = _wait_for_real_content(expect_year=target_year_str, stage_label="first-load")
                if not has_real_content:
                    if self._is_shhuangpu_url(url):
                        self.log("  -> 黄浦页面仍未取到真实内容，重新预热后再试一次...")
                        try:
                            self._warmup_shhuangpu_browser_session(page, context, url, label="黄浦重试预热")
                        except Exception as warm_err:
                            self.log(f"  [WARN] 黄浦重试预热失败: {warm_err}")
                    self.log("  -> 首次浏览器渲染内容过短，尝试沿用当前会话重新加载原页面...")
                    try:
                        page.goto(url, wait_until="domcontentloaded", timeout=40000)
                    except Exception as reload_err:
                        self.log(f"  [WARN] 重新加载页面失败 (尝试继续): {reload_err}")
                    has_real_content = _wait_for_real_content(expect_year=target_year_str, stage_label="reload")
                    if not has_real_content and target_year_str:
                        self.log("  -> 二次加载仍未拿到有效内容，尝试主动点击目标年份入口...")

                if self.site_profile == "淮安":
                    try:
                        page.wait_for_function("document.querySelectorAll('a').length > 5", timeout=6000)
                    except:
                        pass
                
                url_lower = (url or "").lower()
                is_shcm_page = ("shcm.gov.cn" in url_lower) and ("goverlist" in url_lower or "goveryearreport" in url_lower)
                if not is_shcm_page:
                    frames_to_check = [page.main_frame] + page.frames
                    avoid_year_click = False
                    if (self.site_profile or "").strip() == "宿迁":
                        try:
                            avoid_year_click = (urlsplit(url).netloc or "").lower().endswith("suqian.gov.cn")
                        except Exception:
                            avoid_year_click = False
                    keywords_to_click = []
                    if target_year_str:
                        keywords_to_click.append(f"\u90e8\u95e8{target_year_str}\u5e74\u653f\u5e9c\u4fe1\u606f\u516c\u5f00\u5e74\u62a5")
                        keywords_to_click.append(target_year_str)
                    keywords_to_click.extend(["\u653f\u5e9c\u4fe1\u606f\u516c\u5f00\u5e74\u62a5", "\u653f\u5e9c\u4fe1\u606f\u516c\u5f00\u5de5\u4f5c\u5e74\u5ea6\u62a5\u544a"])
                    if self.site_profile == "淮安":
                        keywords_to_click.append("公开年报")

                    tried_texts = set()
                    clicked_any = False

                    def allow_click_text(txt):
                        if not txt:
                            return False
                        year_in_txt = self._extract_year_from_text(txt)
                        if target_year_str and year_in_txt and str(year_in_txt) != target_year_str:
                            return False
                        if avoid_year_click and target_year_str and target_year_str in txt:
                            return False
                        if target_year_str:
                            if target_year_str in txt:
                                return True
                            if "\u653f\u5e9c\u4fe1\u606f\u516c\u5f00\u5e74\u62a5" in txt or "\u653f\u5e9c\u4fe1\u606f\u516c\u5f00\u5de5\u4f5c\u5e74\u5ea6\u62a5\u544a" in txt:
                                return True
                            return False
                        return any(k in txt for k in ["\u653f\u5e9c\u4fe1\u606f\u516c\u5f00\u5e74\u62a5", "\u5e74\u5ea6\u62a5\u544a", "\u5e74\u62a5"])

                    for frame in frames_to_check:
                        try:
                            if frame.is_detached():
                                continue

                            for keyword in keywords_to_click:
                                try:
                                    xpath = f"//*[contains(text(), '{keyword}')]"
                                    elements = frame.locator(xpath).all()

                                    clicked_count = 0
                                    for elem in elements:
                                        if clicked_count >= 1:
                                            break

                                        try:
                                            if not elem.is_visible():
                                                continue
                                            txt = elem.text_content().strip()

                                            if len(txt) > 25:
                                                continue

                                            if txt in tried_texts:
                                                continue
                                            tried_texts.add(txt)

                                            if not allow_click_text(txt):
                                                continue

                                            tag_name = elem.evaluate("el => el.tagName.toLowerCase()")
                                            if tag_name in ['script', 'style', 'title', 'meta']:
                                                continue

                                            self.log(f"  [AI] click in Frame({frame.url[-20:]}...): <{tag_name}> '{txt}'")

                                            elem.click(timeout=1000, no_wait_after=True, force=True)
                                            try:
                                                frame.wait_for_load_state("domcontentloaded", timeout=4000)
                                            except:
                                                pass
                                            try:
                                                page.wait_for_load_state("domcontentloaded", timeout=4000)
                                            except:
                                                pass
                                            page.wait_for_timeout(1500)
                                            clicked_any = True
                                            clicked_count += 1

                                        except:
                                            pass
                                except:
                                    pass
                        except:
                            pass

                    if not clicked_any:
                        category_keywords = ["\u653f\u5e9c\u4fe1\u606f\u516c\u5f00\u5e74\u62a5", "\u653f\u5e9c\u4fe1\u606f\u516c\u5f00\u5de5\u4f5c\u5e74\u5ea6\u62a5\u544a"]
                        for frame in frames_to_check:
                            try:
                                if frame.is_detached():
                                    continue

                                for keyword in category_keywords:
                                    try:
                                        xpath_cat = f"//*[contains(text(), '{keyword}')]"
                                        cat_elements = frame.locator(xpath_cat).all()

                                        clicked_count = 0
                                        for elem in cat_elements:
                                            if clicked_count >= 1:
                                                break
                                            try:
                                                if not elem.is_visible():
                                                    continue
                                                txt = elem.text_content().strip()

                                                if len(txt) > 25:
                                                    continue

                                                if txt in tried_texts:
                                                    continue
                                                tried_texts.add(txt)

                                                if not allow_click_text(txt):
                                                    continue

                                                tag_name = elem.evaluate("el => el.tagName.toLowerCase()")
                                                if tag_name in ['script', 'style', 'title', 'meta']:
                                                    continue

                                                self.log(f"  [AI] click menu: <{tag_name}> '{txt}'")
                                                elem.click(timeout=2000, no_wait_after=True, force=True)
                                                try:
                                                    frame.wait_for_load_state("domcontentloaded", timeout=4000)
                                                except:
                                                    pass
                                                try:
                                                    page.wait_for_load_state("domcontentloaded", timeout=4000)
                                                except:
                                                    pass
                                                page.wait_for_timeout(2000)
                                                clicked_any = True
                                                clicked_count += 1

                                            except:
                                                pass
                                    except:
                                        pass
                            except:
                                pass
                # 模拟滚动以触发懒加载
                try:
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    page.wait_for_timeout(1000)
                except:
                    pass

                # 优先锁定 dataList iframe，并等待其切换到列表页
                frame_sources = []
                data_list_frame = None
                for frame in page.frames:
                    try:
                        if frame == page.main_frame or frame.is_detached():
                            continue
                        name = (frame.name or "").lower()
                        if "datalist" in name:
                            data_list_frame = frame
                            break
                        try:
                            elem = frame.frame_element()
                            frame_id = (elem.get_attribute("id") or "").lower() if elem else ""
                            frame_name = (elem.get_attribute("name") or "").lower() if elem else ""
                            if "datalist" in frame_id or "datalist" in frame_name:
                                data_list_frame = frame
                                break
                        except:
                            pass
                    except:
                        pass
                
                if data_list_frame:
                    try:
                        initial_url = data_list_frame.url
                        for _ in range(8):
                            if data_list_frame.url and data_list_frame.url != initial_url:
                                break
                            page.wait_for_timeout(500)
                        if data_list_frame.url and data_list_frame.url != initial_url:
                            self.log(f"  -> dataList iframe 已切换: {initial_url} -> {data_list_frame.url}")
                        try:
                            data_list_frame.wait_for_load_state("domcontentloaded", timeout=5000)
                        except:
                            pass
                    except:
                        pass
                
                # 获取主框架内容
                html = page.content()

                metrics = _page_metrics()
                self.log(
                    f"  -> 浏览器最终快照: url={metrics['page_url']}, html={metrics['html_len']}, "
                    f"text={metrics['text_len']}, links={metrics['link_count']}, frames={metrics['frame_count']}"
                )
                self._sync_browser_cookies_from_context(context)
                if self._looks_like_browser_error_content(metrics["page_url"], metrics["html_text"], metrics["body_text"]):
                    browser.close()
                    self.log("  -> 浏览器最终仍停留在错误页，判定为抓取失败")
                    return None
                if self._looks_like_waf_challenge_html(metrics["html_text"], metrics["body_text"]):
                    browser.close()
                    self.log("  -> 浏览器最终仍停留在 WAF 挑战页，判定为抓取失败")
                    return None
                
                # 显式合并所有 iframe 的内容，以防关键信息在 iframe 里
                # 关键：必须正确合并，否则 BeautifulSoup 会忽略第二个 <body>
                iframe_bodies = []
                if data_list_frame:
                    try:
                        frame_html = data_list_frame.content()
                        frame_sources.append((data_list_frame.url, frame_html))
                        
                        # 提取 iframe 的 body 内部内容，而不是整个 HTML
                        from bs4 import BeautifulSoup as BS4
                        frame_soup = BS4(frame_html, "html.parser")
                        if frame_soup.body:
                            # 获取 body 内部的所有内容
                            body_content = ''.join(str(child) for child in frame_soup.body.children)
                            iframe_bodies.append(f"<!-- IFRAME FROM: {data_list_frame.url} -->\n{body_content}")
                            self.log(f"  -> 提取 dataList iframe 内容成功 ({len(body_content)} 字符)")
                    except Exception as e:
                        pass
                
                for frame in page.frames:
                    try:
                        # 跳过主框架（因为 page.content() 已经包含了）
                        if frame == page.main_frame:
                            continue
                        if data_list_frame and frame == data_list_frame:
                            continue
                        frame_html = frame.content()
                        frame_sources.append((frame.url, frame_html))
                        
                        # 提取 iframe 的 body 内部内容，而不是整个 HTML
                        from bs4 import BeautifulSoup as BS4
                        frame_soup = BS4(frame_html, "html.parser")
                        if frame_soup.body:
                            # 获取 body 内部的所有内容
                            body_content = ''.join(str(child) for child in frame_soup.body.children)
                            iframe_bodies.append(f"<!-- IFRAME FROM: {frame.url} -->\n{body_content}")
                            self.log(f"  -> 提取 iframe 内容成功 ({len(body_content)} 字符)")
                    except Exception as e:
                        pass
                
                # 将 iframe 内容插入到主 HTML 的 body 末尾
                if iframe_bodies:
                    combined_iframe_content = "\n".join(iframe_bodies)
                    # 在 </body> 之前插入 iframe 内容
                    if "</body>" in html.lower():
                        html = html.replace("</body>", f"\n{combined_iframe_content}\n</body>")
                        html = html.replace("</BODY>", f"\n{combined_iframe_content}\n</BODY>")
                    else:
                        # 如果没有 </body>，直接追加
                        html += f"\n{combined_iframe_content}"
                    
                    self.log(f"  -> 浏览器渲染成功 (已合并 {len(iframe_bodies)} 个iframe, 总计 {len(html)} 字符)")

                browser.close()
                
                self.log(f"  -> 浏览器渲染成功 (含iframe, {len(html)} 字符)")
                return FakeResponse(html, base_url=page.url, frame_sources=frame_sources)
        except Exception as e:
            self.log(f"  -> 浏览器渲染也失败: {e}")
            return None
        finally:
            try:
                for k, v in old_env.items():
                    if v is None:
                        if k in os.environ:
                            del os.environ[k]
                    else:
                        os.environ[k] = v
            except Exception:
                pass

    def download_binary_with_browser(self, url, referer=None, min_bytes=256):
        """使用浏览器会话下载二进制内容，复用已拿到的 Cookie。"""
        if not url:
            return None

        try:
            old_env = {}
            try:
                local_appdata = os.environ.get("LOCALAPPDATA") or ""
                base = local_appdata.strip() or os.path.expanduser("~")
                temp_root = os.path.join(base, "GovReportCollector", "playwright_tmp")
                os.makedirs(temp_root, exist_ok=True)
                for k in ["TMP", "TEMP", "TMPDIR"]:
                    old_env[k] = os.environ.get(k)
                    os.environ[k] = temp_root
            except Exception:
                pass

            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                browser = None
                launch_kwargs = {
                    "headless": True,
                    "args": [
                        "--disable-blink-features=AutomationControlled",
                        "--disable-http2",
                    ],
                }
                launch_errors = []
                for channel_name in ("chrome", "msedge", None):
                    try:
                        if channel_name:
                            browser = p.chromium.launch(channel=channel_name, **launch_kwargs)
                        else:
                            browser = p.chromium.launch(**launch_kwargs)
                        break
                    except Exception as launch_err:
                        launch_errors.append(f"{channel_name or 'chromium'}: {launch_err}")
                if not browser:
                    raise RuntimeError(" ; ".join(launch_errors) or "浏览器下载器启动失败")

                extra_headers = {"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
                if referer:
                    extra_headers["Referer"] = referer

                context = browser.new_context(
                    user_agent=self._browser_user_agent,
                    viewport={"width": 1920, "height": 1080},
                    ignore_https_errors=True,
                    locale="zh-CN",
                    timezone_id="Asia/Shanghai",
                    accept_downloads=True,
                )
                context.set_extra_http_headers(extra_headers)
                context.add_init_script("""
                    Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
                    Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en-US', 'en']});
                    Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
                    window.chrome = window.chrome || { runtime: {} };
                """)
                self._restore_browser_cookies_to_context(context, url)
                page = context.new_page()

                if self._is_shhuangpu_url(url) or self._is_shhuangpu_url(referer):
                    try:
                        self._warmup_shhuangpu_browser_session(page, context, referer or url, label="黄浦下载预热")
                    except Exception as warm_err:
                        self.log(f"  [WARN] 黄浦下载预热失败: {warm_err}")

                response = None
                data = None
                for attempt in range(2):
                    try:
                        response = page.goto(url, wait_until="domcontentloaded", timeout=60000)
                    except Exception as nav_err:
                        self.log(f"  [WARN] 浏览器下载打开失败#{attempt+1}: {nav_err}")
                        response = None
                    try:
                        page.wait_for_timeout(2000)
                    except Exception:
                        pass

                    if response:
                        try:
                            data = response.body()
                        except Exception:
                            data = None
                    if data and len(data) >= min_bytes:
                        self._sync_browser_cookies_from_context(context)
                        browser.close()
                        return data

                    try:
                        html = page.content()
                    except Exception:
                        html = ""
                    try:
                        body_text = page.locator("body").inner_text(timeout=1000) or ""
                    except Exception:
                        body_text = ""

                    is_error = self._looks_like_browser_error_content(page.url, html, body_text)
                    is_waf = self._looks_like_waf_challenge_html(html, body_text)
                    self.log(
                        f"  -> 浏览器下载探测#{attempt+1}: url={page.url}, html={len(html)}, "
                        f"text={len(body_text.strip())}, waf={is_waf}, error={is_error}"
                    )
                    if attempt == 0 and (is_error or is_waf or self._is_shhuangpu_url(url)):
                        try:
                            self._warmup_shhuangpu_browser_session(page, context, url, label="黄浦下载重试预热")
                        except Exception as warm_err:
                            self.log(f"  [WARN] 黄浦下载重试预热失败: {warm_err}")

                self._sync_browser_cookies_from_context(context)
                browser.close()
                self.log("  -> 浏览器下载未返回有效二进制内容")
                return None
        except Exception as e:
            self.log(f"  -> 浏览器下载失败: {e}")
            return None
        finally:
            try:
                for k, v in old_env.items():
                    if v is None:
                        if k in os.environ:
                            del os.environ[k]
                    else:
                        os.environ[k] = v
            except Exception:
                pass

    def clean_unit_name(self, text):
        """清洗单位名称"""
        text = text.strip()
        # 移除常见的“2024年”、“政府信息公开年报”等后缀
        match = re.search(r"^(.*?)(20\d{2}年).*政府信息公开", text)
        if match:
            return match.group(1).strip()
        if "年度报告" in text:
            return text.split("年度报告")[0].strip()
        return text

    def is_report_url(self, url, text, year, strict=True):
        """判断链接是否是目标年份的年报"""
        if not url or url.startswith("javascript") or url == "#":
            return False
        
        # 排除明显不是报告的格式
        url_lower = url.lower()
        if any(k in url_lower for k in ["login", "passport", "sso", "usercenter", "ucenter", "oauth", "jsis"]):
            return False
        if any(ext in url_lower for ext in ['.jpg', '.png', '.gif', '.css', '.js', '.ico']):
            return False
        if re.search(r"\.(docx?|wps|xls|xlsx|pptx?)(\?|$)", url_lower):
            return False

        text = text.strip()
        if any(k in text for k in ["一图读懂", "图解", "解读"]):
            return False
        
        # 核心逻辑：同时满足两个条件
        # 1. 包含目标年份
        # 2. 包含任意一个报告关键词
        has_year = year in text
        report_keywords = ["年度报告", "年报", "信息公开", "公开报告", "工作报告"]
        has_keyword = any(k in text for k in report_keywords)
        
        if has_year and has_keyword:
            return True
        
        # 非严格模式：允许纯年份链接（用于侧边栏切换）
        if not strict:
            t = text.replace(" ", "").replace("\t", "").replace("\n", "")
            if t == year or t == f"{year}年":
                return True
        
        return False

    def is_category_url(self, url, text):
        """
        判断链接是否是可能包含年报列表的分类入口页
        这类链接标题通常不含年份，但包含"年度报告"、"年报"等关键词
        例如："政府信息公开工作年度报告"、"信息公开年报专栏"
        """
        if not url or url.startswith("javascript") or url == "#":
            return False
        
        url_lower = url.lower()
        if any(k in url_lower for k in ["login", "passport", "sso", "usercenter", "ucenter", "oauth", "jsis"]):
            return False
        if any(ext in url_lower for ext in ['.jpg', '.png', '.gif', '.css', '.js', '.ico', '.pdf']):
            return False
        
        text = text.strip()
        
        # 分类入口通常包含这些关键词
        category_keywords = ["年度报告", "年报", "信息公开年度", "政府信息公开工作"]
        
        # 只需要包含关键词即可（不要求年份）
        return any(k in text for k in category_keywords)

    def is_annual_report_menu(self, text, target_year=None):
        """判断是否为“政府信息公开年报”栏目或目标年份年报入口"""
        if not text:
            return False
        text = text.strip()
        year_in_text = self._extract_year_from_text(text)
        if target_year and year_in_text and int(target_year) != year_in_text:
            return False
        menu_tokens = {"政府信息公开年报", "公开年报", "政府信息公开工作年度报告", "部门信息公开年报", "部门年报"}
        if text in menu_tokens:
            return True
        # 允许以这些词结尾的（例如“街道政府信息公开工作年度报告”）
        if any(text.endswith(t) for t in menu_tokens):
            return True
            
        if ("政府信息公开年报" in text or "政府信息公开工作年度报告" in text) and self._extract_year_from_text(text) is None and len(text) <= 30:
            return True
        if "部门" in text and "信息公开" in text and "年报" in text and self._extract_year_from_text(text) is None:
            return True
        if target_year:
            year = str(target_year)
            if year in text and "年报" in text and len(text) <= 30:
                return True
        return False

    def _find_annual_menu_links(self, soup, base_url, target_year):
        """在页面内查找年报栏目入口（含部门年份入口）"""
        annual_menu_links = []
        target_year_str = str(target_year)
        
        # 检查是否启用了多分类模式（如玄武区）
        is_multi_category = self.rule and self.rule.features.get("multi_category_mode")
        
        for a in soup.find_all("a"):
            txt = a.get_text(strip=True)
            href = self._extract_link_href(a)
            if not href or len(txt) < 2:
                continue
            
            # 检查是否应该跳过（因为看起来像具体报告而非栏目入口）
            # 但是，在 multi_category_mode 下，以"部门"开头的年份分类入口不应被跳过
            is_dept_category = txt.startswith("部门") and "年政府信息公开年报" in txt
            if is_multi_category and is_dept_category:
                pass  # 不跳过，继续检查是否是菜单入口
            elif target_year and self.is_report_url(href, txt, target_year, strict=True):
                continue
            
            if self.is_annual_report_menu(txt, target_year):
                full_url = urljoin(base_url, href)
                if not any(d[1] == full_url for d in annual_menu_links):
                    annual_menu_links.append((txt, full_url))

        if annual_menu_links:
            # 如果启用了多分类模式，跳过激进的过滤
            if is_multi_category:
                # 依然需要过滤掉非目标年份的特定年份链接
                # 例：目标2024，保留 "部门2024年..." 和 "区政府信息公开年报"
                # 但要去掉 "部门2023年..."
                filtered = []
                for txt, link in annual_menu_links:
                    year_in_txt = self._extract_year_from_text(txt)
                    # 如果包含年份，必须是目标年份
                    if year_in_txt is not None and year_in_txt != int(target_year_str):
                        continue
                    filtered.append((txt, link))
                annual_menu_links = filtered
            else:
                has_year_specific = any(target_year_str in t for t, _ in annual_menu_links)
                if has_year_specific:
                    filtered = []
                    for txt, link in annual_menu_links:
                        year_in_txt = self._extract_year_from_text(txt)
                        if year_in_txt is not None and year_in_txt == int(target_year_str):
                            filtered.append((txt, link))
                            continue
                        if "\u653f\u5e9c\u4fe1\u606f\u516c\u5f00\u5de5\u4f5c\u5e74\u5ea6\u62a5\u544a" in txt and year_in_txt is None:
                            filtered.append((txt, link))
                    annual_menu_links = filtered

        return annual_menu_links

    def _collect_menu_links_from_resp(self, resp, base_url, target_year):
        """从响应正文与 iframe 中提取年报栏目入口"""
        menu_links = []
        try:
            soup = BeautifulSoup(resp.text, "html.parser")
            menu_links = self._find_annual_menu_links(soup, base_url, target_year)
        except Exception:
            menu_links = []

        frame_sources = getattr(resp, "frame_sources", None) or []
        for frame_url, frame_html in frame_sources:
            if not frame_url or not frame_html:
                continue
            try:
                frame_soup = BeautifulSoup(frame_html, "html.parser")
            except Exception:
                continue
            frame_links = self._find_annual_menu_links(frame_soup, frame_url, target_year)
            for txt, link in frame_links:
                if not any(existing[1] == link for existing in menu_links):
                    menu_links.append((txt, link))

        return menu_links

    def _pick_scan_soup(self, resp, fallback_soup, fallback_url, target_year):
        """优先选择包含目标年份年报链接最多的 iframe 内容作为扫描源"""
        scan_soup = fallback_soup
        scan_base_url = getattr(resp, "base_url", fallback_url) or fallback_url
        frame_sources = getattr(resp, "frame_sources", None) or []
        if frame_sources:
            best_soup = None
            best_url = None
            best_score = (-1, -1, -1)
            target_year_str = str(target_year)
            for frame_url, frame_html in frame_sources:
                if not frame_url or not frame_html:
                    continue
                try:
                    frame_soup = BeautifulSoup(frame_html, "html.parser")
                except Exception:
                    continue
                link_count = len(frame_soup.find_all("a"))
                report_like = 0
                menu_like = 0
                for a in frame_soup.find_all("a"):
                    t = a.get_text(strip=True)
                    if not t:
                        continue
                    if target_year_str in t and ("年报" in t or "年度报告" in t):
                        report_like += 1
                    if "\u653f\u5e9c\u4fe1\u606f\u516c\u5f00\u5e74\u62a5" in t or "\u653f\u5e9c\u4fe1\u606f\u516c\u5f00\u5de5\u4f5c\u5e74\u5ea6\u62a5\u544a" in t:
                        menu_like += 1
                score = (report_like, menu_like, link_count)
                if score > best_score:
                    best_score = score
                    best_soup = frame_soup
                    best_url = frame_url
            if best_soup:
                scan_soup = best_soup
                scan_base_url = best_url
        return scan_soup, scan_base_url

    def _guess_nav_url(self, url):
        """尝试从列表页 URL 推断对应的导航入口 (如 ?id=xxgknb)"""
        try:
            parts = urlsplit(url)
        except Exception:
            return None
        if "id=xxgknb" in (parts.query or ""):
            return None
        m = re.search(r"/[^/]+rmzf/", parts.path or "")
        if not m:
            return None
        base_path = m.group(0)
        return urlunsplit((parts.scheme, parts.netloc, base_path, "id=xxgknb", ""))

    def _get_site_profile(self):
        name = (self.site_profile or "AUTO").strip()
        if name == "自动":
            name = "AUTO"
        profiles = {
            "AUTO": {
                "ignore_menu_self": True,
                "section_titles": ["政府部门", "街道镇", "县区", "党委部门", "人大政协", "人民团体", "直属事业单位", "垂直管理单位"],
            },
            "南京": {
                "ignore_menu_self": False,
                "section_titles": ["政府部门", "街道镇", "区县", "县区", "直属事业单位", "垂直管理单位"],
            },
            "淮安": {
                "ignore_menu_self": True,
                "section_titles": [],
                "prefer_cms_api": True,
                "cms_api_hosts": [
                    "haqjp.gov.cn",
                    "zghaq.gov.cn",
                    "zghy.gov.cn",
                ],
            },
            "宿迁": {
                "ignore_menu_self": True,
                "section_titles": [
                    "宿迁市政府", "县区", "宿迁市政府部门",
                    "人民政府部门", "人民政府", "乡镇", "街道",
                    "政府部门", "街道镇", "党委部门", "人大政协", "人民团体", "直属事业单位", "垂直管理单位"
                ],
            },
        }
        return profiles.get(name, profiles["AUTO"])

    def _is_suqian_annual_list_url(self, url: str) -> bool:
        if (self.site_profile or "").strip() != "宿迁":
            return False
        try:
            parts = urlsplit(url)
        except Exception:
            return False
        netloc = (parts.netloc or "").lower()
        if not netloc.endswith("suqian.gov.cn"):
            return False
        path = (parts.path or "").lower()
        if not path:
            return False
        filename = path.rsplit("/", 1)[-1]
        if not filename:
            return False
        if filename in ("xxgk_list.shtml", "xxgk_list.html"):
            return True
        if filename.endswith(("_list.shtml", "_list.html")):
            return True
        if re.match(r"^xxgk_list\d*\.(s?html)$", filename, re.I):
            return True
        return False

    def _is_suqian_nav_list_url(self, url: str) -> bool:
        """宿迁主站年报导航页（非直接列表）"""
        if (self.site_profile or "").strip() != "宿迁":
            return False
        try:
            parts = urlsplit(url)
        except Exception:
            return False
        netloc = (parts.netloc or "").lower()
        if not netloc.endswith("suqian.gov.cn"):
            return False
        path = (parts.path or "").lower()
        if "/cnsq/gknb/" not in path:
            return False
        filename = path.rsplit("/", 1)[-1]
        if not filename:
            return False
        if re.match(r"^xxgknb\d*_list\.(s?html)$", filename, re.I):
            return True
        return False

    def _is_suqian_annual_index_url(self, url: str) -> bool:
        if (self.site_profile or "").strip() != "宿迁":
            return False
        try:
            parts = urlsplit(url)
        except Exception:
            return False
        netloc = (parts.netloc or "").lower()
        if not netloc.endswith("suqian.gov.cn"):
            return False
        path = (parts.path or "").lower()
        if not path:
            return False
        filename = path.rsplit("/", 1)[-1]
        if not filename:
            return False
        return filename in (
            "xxgknb.shtml",
            "xxgknb.html",
            "xxgkbg.shtml",
            "xxgkbg.html",
        )

    def _is_sihong_annual_list_url(self, url: str) -> bool:
        """判断是否为泗洪县的年报列表页 URL"""
        if (self.site_profile or "").strip() != "宿迁":
            return False
        try:
            parts = urlsplit(url)
        except Exception:
            return False
        netloc = (parts.netloc or "").lower()
        # 支持泗洪县和宿豫区
        if not (netloc.endswith("sihong.gov.cn") or netloc.endswith("suyu.gov.cn") or netloc.endswith("sqsc.gov.cn")):
            return False
        path = (parts.path or "").lower()
        if not path:
            return False
        filename = path.rsplit("/", 1)[-1]
        if not filename:
            return False
        # 泗洪县年报列表页模式：xxgk_list.shtml, xxgk_list.html, xxx_list.shtml
        if filename in ("xxgk_list.shtml", "xxgk_list.html"):
            return True
        if filename.endswith(("_list.shtml", "_list.html")):
            return True
        if re.match(r"^xxgk_list\d*\.(s?html)$", filename, re.I):
            return True
        return False

    def _is_sihong_annual_index_url(self, url: str) -> bool:
        """判断是否为泗洪县的年报导航入口页 URL"""
        if (self.site_profile or "").strip() != "宿迁":
            return False
        try:
            parts = urlsplit(url)
        except Exception:
            return False
        netloc = (parts.netloc or "").lower()
        # 支持泗洪县和宿豫区
        if not (netloc.endswith("sihong.gov.cn") or netloc.endswith("suyu.gov.cn") or netloc.endswith("sqsc.gov.cn")):
            return False
        path = (parts.path or "").lower()
        if not path:
            return False
        filename = path.rsplit("/", 1)[-1]
        if not filename:
            return False
        # 泗洪县年报导航入口页模式
        return filename in (
            "xxgknb.shtml",
            "xxgknb.html",
            "xxgkbg.shtml",
            "xxgkbg.html",
        )

    def _try_crawl_huaian_cms_topic_api(self, start_url: str, target_year: str) -> Optional[List[ReportTask]]:
        if (self.site_profile or "").strip() != "淮安":
            return None
        try:
            parts = urlsplit(start_url)
        except Exception:
            return None
        profile = self._get_site_profile()
        allowed_hosts = profile.get("cms_api_hosts") or []
        netloc = (parts.netloc or "").lower()
        if allowed_hosts and not any(netloc.endswith(h.lower()) for h in allowed_hosts):
            return None
        if "/cmsweb/zwgk/" not in (parts.path or ""):
            return None
        query = parse_qs(parts.query or "")
        topic_vals = query.get("topic") or []
        if not topic_vals:
            return None
        topic = str(topic_vals[0]).strip()
        if not topic.isdigit():
            return None
        api_base = urlunsplit((parts.scheme, parts.netloc, "", "", ""))
        endpoint = api_base + "/articleCommonController/lists.do"
        referer = start_url
        page = 1
        page_size = 10
        all_tasks: List[ReportTask] = []
        seen_task_urls = set()
        total = None
        while True:
            if self._should_stop():
                break
            payload = {"topic": topic, "page": page, "pagesize": page_size}
            headers = dict(DEFAULT_HEADERS)
            headers["X-Requested-With"] = "XMLHttpRequest"
            headers["Referer"] = referer
            try:
                r = requests.post(endpoint, data=payload, headers=headers, timeout=30)
                r.raise_for_status()
            except Exception as e:
                self.log(f"  [WARN] 淮安CMS API 请求失败: {e}")
                return None
            try:
                data = json.loads(r.text)
            except Exception:
                return None
            value = (data or {}).get("value") or {}
            if total is None:
                total = value.get("total")
                if isinstance(total, int):
                    self.log(f"  [INFO] 淮安CMS API 模式: topic={topic}, total={total}")
            items = value.get("list") or []
            if not isinstance(items, list) or not items:
                break
            for item in items:
                if not isinstance(item, dict):
                    continue
                title = (item.get("title") or "").strip()
                rel_path = (item.get("path") or "").strip()
                domain = (item.get("domain") or api_base + "/").strip()
                if not title or not rel_path:
                    continue
                full_url = urljoin(domain, rel_path)
                if full_url in seen_task_urls:
                    continue
                if not self.is_report_url(full_url, title, str(target_year), strict=True):
                    continue
                unit_from_title = self.clean_unit_name(title)
                unit_name = unit_from_title or (item.get("orgname") or "").strip() or unit_from_title
                task = ReportTask(
                    unit_name=unit_name,
                    report_title=title,
                    url=full_url,
                    year=str(target_year),
                    source_type="pdf" if full_url.lower().endswith(".pdf") else "html",
                )
                pub_date = item.get("releaseTime") or item.get("rtime") or item.get("pubtime") or ""
                if isinstance(pub_date, str):
                    task.pub_date = pub_date.split(" ")[0].strip()
                self._emit_task(task)
                all_tasks.append(task)
                seen_task_urls.add(full_url)
            if isinstance(total, int) and page * page_size >= total:
                break
            page += 1
        return all_tasks if all_tasks else None

    def _extract_suqian_town_links(self, soup, base_url):
        heading_pattern = re.compile(r"(人民政府|人民政府部门|政府部门|乡镇|街道|园区|开发区|农场|牧场|林场|场)")
        heading_tags = ["div", "h1", "h2", "h3", "h4", "h5", "h6", "span", "p", "strong", "b", "td"]
        seen_urls = set()
        town_links = []
        for tag in soup.find_all(heading_tags):
            if tag.name == "a" or tag.find_parent("a"):
                continue
            text = tag.get_text(" ", strip=True)
            if not text or len(text) > 30:
                continue
            if not heading_pattern.search(text):
                continue
            for el in tag.next_elements:
                if not isinstance(el, Tag):
                    continue
                if el is tag:
                    continue
                if el.name in heading_tags:
                    next_text = el.get_text(" ", strip=True)
                    if next_text and heading_pattern.search(next_text):
                        break
                if el.name != "a":
                    continue
                txt = el.get_text(strip=True)
                href = el.get("href")
                if not href or len(txt) < 2:
                    continue
                if len(txt) > 20:
                    continue
                if any(x in txt for x in ["首页", "更多", "返回", "登录"]):
                    continue
                if not self._looks_like_unit_name(txt):
                    continue
                full_url = urljoin(base_url, href)
                if full_url in seen_urls:
                    continue
                seen_urls.add(full_url)
                town_links.append((txt, full_url))
        return town_links

    def _looks_like_unit_name(self, text):
        if not text:
            return False
        t = text.strip()
        if len(t) > 20:
            return False
        exclude_tokens = [
            "政府信息公开指南", "政府信息公开制度", "法定主动公开内容",
            "政府公报", "政府文件", "政府会议", "规划计划", "统计信息",
            "财政信息", "人事考试", "政策解读", "通知公告", "要闻",
            "信息公开", "公开指南", "公开制度", "依申请公开",
            "政府网站", "网站地图", "网站声明", "办事指南",
            "互动交流", "民生", "政务服务", "数据开放",
            "领导", "机构概况", "组织机构"
        ]
        if any(tok in t for tok in exclude_tokens):
            return False
        include_tokens = [
            "局", "委", "办", "办事处", "办公室", "中心", "管委会",
            "人民政府", "开发区", "园区", "产业园", "度假区", "街道", "镇", "乡",
            "农场", "牧场", "林场", "原种场", "社区", "分局", "总站"
        ]
        return any(tok in t for tok in include_tokens)

    def _rule_accepts_entry_link(self, text, full_url):
        """根据规则特征过滤入口链接，适配像黄浦这类需要限定部门区块/路径的站点。"""
        if not text or not full_url:
            return False
        if not self.rule:
            return True

        features = getattr(self.rule, "features", {}) or {}
        text_value = str(text or "").strip()
        if not text_value:
            return False

        exclude_names = features.get("exclude_entry_names") or []
        if any(text_value == str(name).strip() for name in exclude_names if str(name).strip()):
            return False

        strict_unit_links = bool(features.get("strict_unit_links", False))
        if strict_unit_links and not self._looks_like_unit_name(text_value):
            return False

        text_prefixes = [str(x).strip() for x in (features.get("entry_text_prefixes") or []) if str(x).strip()]
        if text_prefixes and not any(text_value.startswith(prefix) for prefix in text_prefixes):
            return False

        text_regex = str(features.get("entry_text_regex", "") or "").strip()
        if text_regex:
            try:
                if not re.search(text_regex, text_value):
                    return False
            except Exception:
                pass

        url_path_regex = str(features.get("entry_url_path_regex", "") or "").strip()
        if url_path_regex:
            try:
                path_value = urlsplit(full_url).path or ""
            except Exception:
                path_value = full_url
            try:
                if not re.search(url_path_regex, path_value, re.I):
                    return False
            except Exception:
                pass

        return True

    def _extract_suqian_section_links(self, soup, base_url, allowed_types=None):
        def classify_heading(text):
            if re.search(r"人民政府部门|政府部门", text):
                return "dept"
            if re.search(r"乡镇|街道|园区|开发区|农场|牧场|林场|场", text):
                return "town"
            if re.search(r"(县区|区县|县人民政府|区人民政府|县政府|区政府)", text):
                return "county"
            if re.search(r"(市政府|市人民政府)", text):
                return "city"
            if re.search(r"人民政府", text):
                return "county"
            return None

        seen_urls = set()
        seen_headings = set()
        section_links = []
        heading_tags = ["div", "h1", "h2", "h3", "h4", "h5", "h6", "span", "p", "strong", "b", "td"]

        for tag in soup.find_all(heading_tags):
            if tag.name == "a" or tag.find_parent("a"):
                continue
            text = tag.get_text(" ", strip=True)
            if not text:
                continue
            if len(text) > 30:
                continue
            heading_type = classify_heading(text)
            if not heading_type:
                continue
            if allowed_types and heading_type not in allowed_types:
                continue
            heading_key = re.sub(r"\s+", "", text)
            if heading_key in seen_headings:
                continue
            seen_headings.add(heading_key)
            self.log(f"  -> 找到分区: {text}")

            try:
                base_parts = urlsplit(base_url)
                base_netloc = (base_parts.netloc or "").lower()
                base_path = (base_parts.path or "").lower()
            except Exception:
                base_netloc = ""
                base_path = ""

            for el in tag.next_elements:
                if not isinstance(el, Tag):
                    continue
                if el is tag:
                    continue
                if el.name in heading_tags:
                    next_text = el.get_text(" ", strip=True)
                    if next_text and classify_heading(next_text):
                        break
                if el.name != "a":
                    continue
                txt = el.get_text(strip=True)
                href = el.get("href")
                if not href or len(txt) < 2:
                    continue
                if len(txt) > 20:
                    continue
                if any(x in txt for x in ["首页", "更多", "返回", "登录"]):
                    continue
                if not self._looks_like_unit_name(txt):
                    continue
                full_url = urljoin(base_url, href)
                if full_url in seen_urls:
                    continue
                seen_urls.add(full_url)
                section_links.append((txt, full_url))

        return section_links

    def crawl(self, start_url, target_year) -> List[ReportTask]:
        """
        入口方法：智能识别是“列表页”还是“集中发布页（部门列表）”
        """
        self.log(f"正在分析页面: {start_url}")
        start_parts = urlsplit(start_url)
        start_netloc_lower = (start_parts.netloc or "").lower()
        start_path_lower = (start_parts.path or "").lower()
        start_query = parse_qs(start_parts.query)
        start_categorynum = (start_query.get("categorynum") or [None])[0]
        is_shcm_start = start_netloc_lower.endswith("shcm.gov.cn")
        profile = self._get_site_profile()

        # 先按 URL 识别规则，避免像黄浦这类专用站点先走一遍 requests 再失败
        from rules import get_region_by_url
        self.rule = get_region_by_url(start_url)
        if self.rule:
            self.log(f"  -> 识别到规则: {self.rule.name} (Type: {self.rule.page_type})")

            rule_excludes = self.rule.features.get("exclude_keywords", [])
            if rule_excludes:
                if self.exclude_keywords is None:
                    self.exclude_keywords = []
                if isinstance(self.exclude_keywords, str):
                    self.exclude_keywords = [k.strip() for k in self.exclude_keywords.split(",") if k.strip()]
                for k in rule_excludes:
                    if k not in self.exclude_keywords:
                        self.exclude_keywords.append(k)
                self.log(f"  -> 应用规则排除词: {rule_excludes}")

            if self.rule.page_type == "huaian_cms":
                return self._crawl_huaian_cms(start_url, target_year)

            if self.rule.page_type == "shanghai_putuo_api":
                return self._crawl_shanghai_putuo_api(start_url, target_year)

            if self.rule.page_type == "shanghai_huangpu_browser_nav":
                tasks = self._crawl_shanghai_huangpu_browser_nav(start_url, target_year)
                # 黄浦专用扫描本身运行在 Playwright 同步会话里。
                # 已缓存页面的任务可在扫描中安全触发；未触发的任务在扫描会话关闭后再下载。
                for task in tasks:
                    if not getattr(task, "_emitted", False):
                        self._emit_task(task)
                return tasks

        if profile.get("prefer_cms_api"):
            tasks = self._try_crawl_huaian_cms_topic_api(start_url, target_year) or []
            if tasks:
                return tasks
        resp = self._request(start_url, target_year)
        if not resp:
            return []

        soup = BeautifulSoup(resp.text, "html.parser")
        tasks = []
        
        # 策略1：先尝试寻找“政府信息公开年报”栏目入口
        profile = self._get_site_profile()
        profile_name = (self.site_profile or "AUTO").strip()
        # 扩展 is_suqian 判断：包括 suqian.gov.cn 和泗洪县的 sihong.gov.cn
        is_suqian = (profile_name == "宿迁") or (self.rule and self.rule.profile == "宿迁")
        
        # 使用规则判断
        is_sihong = self.rule and self.rule.name == "泗洪县"
        is_suyu = self.rule and self.rule.name == "宿豫区"
        is_sqsc = self.rule and self.rule.name == "宿城区"
        is_kfq = self.rule and self.rule.name == "宿迁经济开发区"
        is_hbxq = self.rule and self.rule.name == "湖滨新区"
        is_ssipac = self.rule and self.rule.name == "苏州宿迁工业园区"
        is_yanghe = self.rule and self.rule.name == "洋河新区"
        
        # 如果没有规则（旧模式或未能识别），回退到硬编码判断（保持兼容性）
        if not self.rule:
            is_suqian = (profile_name == "宿迁") and (start_netloc_lower.endswith("suqian.gov.cn") or start_netloc_lower.endswith("sihong.gov.cn") or start_netloc_lower.endswith("suyu.gov.cn") or start_netloc_lower.endswith("sqsc.gov.cn"))
            is_sihong = (profile_name == "宿迁") and start_netloc_lower.endswith("sihong.gov.cn")
            is_suyu = (profile_name == "宿迁") and start_netloc_lower.endswith("suyu.gov.cn")
            is_sqsc = (profile_name == "宿迁") and start_netloc_lower.endswith("sqsc.gov.cn")
            is_kfq = (profile_name == "宿迁") and "kfq.suqian.gov.cn" in start_netloc_lower
            is_hbxq = (profile_name == "宿迁") and "hbxq.suqian.gov.cn" in start_netloc_lower
            is_ssipac = (profile_name == "宿迁") and "ssipac.suqian.gov.cn" in start_netloc_lower
            is_yanghe = (profile_name == "宿迁") and "yanghe.suqian.gov.cn" in start_netloc_lower
        
        # 处理泗洪县年报列表页（直接扫描模式）
        if is_sihong and self._is_sihong_annual_list_url(start_url):
            self.log(f"  -> 识别为泗洪县年报列表页，直接扫描...")
            base_url = getattr(resp, "base_url", start_url)
            direct_reports = self._scan_page_for_reports(
                soup,
                base_url,
                target_year,
                default_unit="未知单位",
                max_pages=50,
                allow_category=False,
                stop_after_found=False,
            )
            if not direct_reports:
                force_resp = self._request(start_url, target_year, force_browser=True)
                if force_resp:
                    force_soup = BeautifulSoup(force_resp.text, "html.parser")
                    force_base_url = getattr(force_resp, "base_url", start_url)
                    direct_reports = self._scan_page_for_reports(
                        force_soup,
                        force_base_url,
                        target_year,
                        default_unit="未知单位",
                        max_pages=50,
                        allow_category=False,
                        stop_after_found=False,
                    )
            if direct_reports:
                self.log(f"识别为【泗洪县年报列表页】，发现 {len(direct_reports)} 个潜在报告")
            return direct_reports
        
        # 处理宿迁 suqian.gov.cn 年报列表页
        if is_suqian and not is_sihong and self._is_suqian_annual_list_url(start_url) and not self._is_suqian_nav_list_url(start_url):
            base_url = getattr(resp, "base_url", start_url)
            direct_reports = self._scan_page_for_reports(
                soup,
                base_url,
                target_year,
                default_unit="未知单位",
                max_pages=50,
                allow_category=False,
                stop_after_found=False,
            )
            if not direct_reports:
                force_resp = self._request(start_url, target_year, force_browser=True)
                if force_resp:
                    force_soup = BeautifulSoup(force_resp.text, "html.parser")
                    force_base_url = getattr(force_resp, "base_url", start_url)
                    direct_reports = self._scan_page_for_reports(
                        force_soup,
                        force_base_url,
                        target_year,
                        default_unit="未知单位",
                        max_pages=50,
                        allow_category=False,
                        stop_after_found=False,
                    )
            if direct_reports:
                self.log(f"识别为【普通列表页】，发现 {len(direct_reports)} 个潜在报告")
            return direct_reports
        annual_menu_links = self._collect_menu_links_from_resp(resp, start_url, target_year)
        if annual_menu_links and profile.get("ignore_menu_self", True):
            def _norm_url(u):
                try:
                    parts = urlsplit(u)
                    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
                except Exception:
                    return u
            start_norm = _norm_url(start_url)
            filtered_menu_links = [(t, u) for t, u in annual_menu_links if _norm_url(u) != start_norm]
            if len(filtered_menu_links) != len(annual_menu_links):
                self.log("  [INFO] annual report menu points to current page; ignored")
            annual_menu_links = filtered_menu_links
        has_annual_menu = bool(annual_menu_links)
        if annual_menu_links:
            self.log(f"  [INFO] \u53d1\u73b0\u5e74\u62a5\u680f\u76ee\u5165\u53e3\uff0c\u4f18\u5148\u4f7f\u7528\u5e74\u62a5\u83dc\u5355\u626b\u63cf ({len(annual_menu_links)} \u4e2a)")

        dept_keywords = [
            # 街道镇
            "街道", "镇", "乡", "村", "区", "县",
            "局", "办", "中心", "管委会", "人民政府", "委员会",
            "开发区", "办公厅", "分局", "总站", "社",
            # 党委部门
            "区委", "党委", "纪委", "组织部", "宣传部", "统战部",
            # 其他机构
            "协会", "学会", "研究院", "服务中心"
        ]
        dept_links = []
        dept_links_are_menu = False
        used_section_links = False

        is_shuyang_summary = False
        try:
            if start_netloc_lower.endswith("shuyang.gov.cn") and "/shuyang/gknb/" in start_path_lower:
                title_text = ""
                if soup.title and soup.title.string:
                    title_text = soup.title.string.strip()
                page_head_text = (soup.get_text(" ", strip=True) or "")[:2000]
                is_shuyang_summary = ("年度报告汇总" in title_text) or ("年度报告汇总" in page_head_text)
        except Exception:
            is_shuyang_summary = False

        # 识别泗洪县年报导航页（xxgknb.shtml）
        is_sihong_index = False
        try:
            if (is_sihong or is_suyu or is_sqsc) and self._is_sihong_annual_index_url(start_url):
                is_sihong_index = True
                self.log(f"  -> 识别为年报导航页")
        except Exception:
            is_sihong_index = False

        if is_shuyang_summary:
            seen_urls = set()
            for a in soup.find_all("a"):
                if self._is_nav_container(a):
                    continue
                txt = (a.get_text(strip=True) or "").strip()
                if len(txt) < 2 or len(txt) > 30:
                    continue
                if any(k in txt for k in ["年度报告", "年报", "政府信息公开", "汇总", "一图"]):
                    continue
                if not self._looks_like_unit_name(txt):
                    continue
                href = self._extract_link_href(a)
                if not href:
                    continue
                full_url = urljoin(start_url, href)
                try:
                    p = urlsplit(full_url)
                    if not (p.netloc or "").lower().endswith("shuyang.gov.cn"):
                        continue
                except Exception:
                    continue
                hay = f"{txt} {full_url}"
                if self.exclude_keywords and any(k in hay for k in self.exclude_keywords):
                    continue
                if full_url in seen_urls:
                    continue
                seen_urls.add(full_url)
                dept_links.append((txt, full_url))
            if dept_links:
                used_section_links = True
                dept_links_are_menu = True
                self.log(f"  -> 沭阳年报汇总页：从页面提取入口 {len(dept_links)} 个")
        elif is_sihong_index:
            # 泗洪县年报导航页：从侧边栏提取单位年报入口链接
            # 泗洪县导航页URL格式：
            #   - 县政府本部: /sihong/xzfnb/xxgk_list.shtml
            #   - 各部门/乡镇: /sihong/cXXXXXX/xxgk_list.shtml
            seen_urls = set()
            # 需要排除的非单位栏目
            exclude_nav_keywords = [
                "首页", "更多", "返回", "登录",
                "政府信息公开指南", "政府信息公开制度", "申请公开",
                "网站地图", "联系我们", "隐私保护", "保密声明",
                # 非年报相关栏目
                "政府概况", "提交人大报告", "政府文件", "政府会议",
                "规划计划", "人事信息", "统计信息", "财政预决算",
                "权责清单", "行政许可", "行政处罚", "重大项目",
                "法治建设", "政府采购", "应急管理", "民生公益",
                "新闻发布会", "其他", "主动公开目录", "重大决策",
                "公共企事业", "江苏省预决算", "走进泗洪", "互动交流",
                "办事服务", "数据开放", "智能问答", "繁體中文",
                "无障碍浏览", "中国政府网", "江苏省人民政府",
                "宿迁市人民政府", "行政规范性文件",
                # 排除其他区域/开发区的外部链接
                "经济技术开发区", "工业园区", "苏州宿迁",
                "湖滨新区", "洋河新区", "宿迁高新区",
                "人民政府网", "省人民政府", "市人民政府",
            ]
            # 单位名称关键词
            unit_keywords = [
                "人民政府", "局", "办公室", "委员会", "中心",
                "镇", "乡", "街道", "园区", "开发区", "经开区", "新区",
            ]
            for a in soup.find_all("a"):
                txt = (a.get_text(strip=True) or "").strip()
                href = self._extract_link_href(a)
                if not href:
                    continue
                if len(txt) < 2 or len(txt) > 30:
                    continue
                # 排除年报详情链接（包含年份）
                if re.search(r"20\d{2}年", txt):
                    continue
                # 排除导航栏干扰链接
                if any(k in txt for k in exclude_nav_keywords):
                    continue
                # 必须包含单位名称关键词
                if not any(k in txt for k in unit_keywords):
                    continue
                full_url = urljoin(start_url, href)
                try:
                    p = urlsplit(full_url)
                    # 确保链接在同域名下
                    link_netloc = (p.netloc or "").lower()
                    if not (link_netloc.endswith("sihong.gov.cn") or link_netloc.endswith("suyu.gov.cn") or link_netloc.endswith("sqsc.gov.cn")):
                        continue
                    # 筛选年报列表页链接（包含 xxgk_list.shtml）
                    path_lower = (p.path or "").lower()
                    if "xxgk_list" not in path_lower:
                        continue
                except Exception:
                    continue
                # 排除过滤关键词匹配的链接
                hay = f"{txt} {full_url}"
                if self.exclude_keywords and any(k in hay for k in self.exclude_keywords):
                    continue
                if full_url in seen_urls:
                    continue
                seen_urls.add(full_url)
                dept_links.append((txt, full_url))
            if dept_links:
                used_section_links = True
                dept_links_are_menu = True
                self.log(f"  -> 年报导航页：提取单位入口 {len(dept_links)} 个")
        elif annual_menu_links:
            dept_links = annual_menu_links
            dept_links_are_menu = True
        else:
            has_dept_like = False
            if is_suqian:
                suqian_allowed_types = None
                try:
                    if start_netloc_lower.endswith("suqian.gov.cn") and "/cnsq/gknb/" in start_path_lower:
                        suqian_allowed_types = {"city", "dept"}
                except Exception:
                    suqian_allowed_types = None
                suqian_links = self._extract_suqian_section_links(
                    soup,
                    start_url,
                    allowed_types=suqian_allowed_types,
                )
                if suqian_links:
                    dept_links = suqian_links
                    used_section_links = True
                    self.log(f"  -> 基于宿迁分区提取链接 {len(dept_links)} 个")
                    dept_pattern = re.compile(r"(局|委|办|中心|所|站|分局|办事处)")
                    has_dept_like = any(dept_pattern.search(name) for name, _ in dept_links)

            if not dept_links or (is_suqian and not has_dept_like):
                # 优先策略：基于页面分区提取链接
                # 查找"政府部门"、"街道镇"、"党委部门"等分区标题，只从这些分区中提取链接
                section_titles = None
                if self.rule:
                    section_titles = self.rule.features.get("section_titles")
                if not section_titles:
                    section_titles = profile.get("section_titles")
                if section_titles is None:
                    section_titles = ["政府部门", "街道镇", "县区", "党委部门", "人大政协", "人民团体", "直属事业单位", "垂直管理单位"]
                section_containers = []
                
                if section_titles:
                    title_regex = re.compile("|".join(re.escape(t) for t in section_titles))
                    # 查找包含分区标题的元素（通常是 h2, h3, div, span 等）
                    for tag in soup.find_all(string=title_regex):
                        parent = tag.find_parent()
                        if not parent:
                            continue
                        parent_name = (parent.name or "").lower()
                        if parent_name in ("script", "style", "noscript"):
                            continue
                        if parent.name == "a" or parent.find_parent("a"):
                            continue
                        # 向上查找包含链接的容器（通常是 div, section, ul）
                        container = parent.find_parent(["div", "section", "ul", "table"])
                        if container and container not in section_containers:
                            section_containers.append(container)
                            t = str(tag).strip()
                            if len(t) > 30:
                                t = t[:30] + "..."
                            self.log(f"  -> 找到分区: {t}")
                
                # 如果找到了分区容器，只从这些容器中提取链接
                if section_containers:
                    self.log(f"  -> 基于 {len(section_containers)} 个分区提取链接")
                    for container in section_containers:
                        for a in container.find_all("a"):
                            txt = a.get_text(strip=True)
                            href = self._extract_link_href(a)
                            if not href or len(txt) < 2:
                                continue
                            if len(txt) > 20:
                                continue  # 排除过长的文本
                            
                            # 排除干扰链接
                            if any(x in txt for x in ["首页", "更多", "返回", "登录"]):
                                continue
                            if (is_suqian or (self.rule and self.rule.features.get("strict_unit_links"))) and not self._looks_like_unit_name(txt):
                                continue
                            
                            full_url = urljoin(start_url, href)
                            if not self._rule_accepts_entry_link(txt, full_url):
                                continue
                            if not any(d[1] == full_url for d in dept_links):
                                dept_links.append((txt, full_url))
                    
                    if dept_links:
                        self.log(f"  -> 从分区中提取到 {len(dept_links)} 个部门/街道链接")
                        used_section_links = True
            
            # 如果分区提取失败，回退到关键词匹配模式
            if not dept_links or (is_suqian and not has_dept_like):
                # 针对 Scenario 1 (淮安模式)：按钮形式的链接
                # 扫描所有链接，包括 nav, div 中的
                for a in soup.find_all("a"):
                    txt = a.get_text(strip=True)
                    href = self._extract_link_href(a)
                    if not href or len(txt) < 2:
                        continue
                    
                    # 关键修复：排除过长的链接文本（通常是新闻标题，不是部门名称）
                    # 合法的部门/街道名称一般不超过15个字
                    if len(txt) > 18:
                        continue
                    if (is_suqian or (self.rule and self.rule.features.get("strict_unit_links"))) and not self._looks_like_unit_name(txt):
                        continue
                    
                    # 排除年报详情链接（真正的报告正文），但保留分类入口/专栏
                    has_year = bool(re.search(r"20[12]\d年", txt))
                    report_like = any(k in txt for k in ["年度报告", "年报", "信息公开"])
                    entry_hints = ["专栏", "栏目", "目录", "列表", "汇总", "索引", "更多"]
                    if has_year and report_like and not any(h in txt for h in entry_hints):
                        continue
                    
                    # 排除常见干扰
                    if any(x in txt for x in ["首页", "地图", "联系", "导航", "登录", "用户中心", "注册", "账号"]): continue
                    href_lower = href.lower()
                    if any(k in href_lower for k in ["login", "passport", "sso", "usercenter", "ucenter", "oauth", "jsis"]):
                        continue

                    if any(k in txt for k in dept_keywords):
                        full_url = urljoin(start_url, href)
                        if not self._rule_accepts_entry_link(txt, full_url):
                            continue
                        # 简单去重
                        if not any(d[1] == full_url for d in dept_links):
                            dept_links.append((txt, full_url))
                    
                    # 新增：扫描分类入口页（如"政府信息公开工作年度报告"）
                    # 这类链接不含年份，但可能是年报列表的入口
                    elif self.is_category_url(href, txt) and not (self.rule and self.rule.features.get("strict_unit_links")):
                        year_in_txt = self._extract_year_from_text(txt)
                        if year_in_txt is not None and str(year_in_txt) != str(target_year):
                            continue
                        full_url = urljoin(start_url, href)
                        if not any(d[1] == full_url for d in dept_links):
                            self.log(f"  -> found category entry: '{txt}' -> {full_url}")
                            dept_links.append((f"[分类]{txt}", full_url))
        
        if is_shcm_start and "goveryearreport" in start_path_lower and dept_links:
            filtered = []
            for name, link in dept_links:
                try:
                    p = urlsplit(link)
                    q = parse_qs(p.query)
                    if "goverlist" not in (p.path or "").lower():
                        continue
                    if not q.get("deptcode"):
                        continue
                    filtered.append((name, link))
                except Exception:
                    continue
            if filtered:
                dept_links = filtered


        # 策略2：如果部门链接很少 (<3)，或者全是年报链接，则视为“普通列表页”
        # 我们先扫描当前页有没有直接的年报链接
        if (self.include_keywords or self.exclude_keywords) and dept_links:
            include_match_any = False
            if self.include_keywords:
                for name, link in dept_links:
                    hay = f"{name} {link}"
                    if any(k in hay for k in self.include_keywords):
                        include_match_any = True
                        break
            apply_include = bool(self.include_keywords) and (include_match_any or not dept_links_are_menu)
            if self.include_keywords and dept_links_are_menu and not include_match_any:
                self.log("  [WARN] entry filter matched 0 on menu links; ignore include filter for this page")
            filtered_links = []
            for name, link in dept_links:
                hay = f"{name} {link}"
                if self.exclude_keywords and any(k in hay for k in self.exclude_keywords):
                    continue
                if apply_include and self.include_keywords and not any(k in hay for k in self.include_keywords):
                    continue
                filtered_links.append((name, link))
            if len(filtered_links) != len(dept_links):
                self.log(f"  -> entry filter: {len(filtered_links)}/{len(dept_links)}")
            if self.include_keywords and apply_include and not filtered_links:
                self.log("  [WARN] entry filter matched 0; please check keywords")
            dept_links = filtered_links

        try:
            is_shuyang_start = start_netloc_lower.endswith("shuyang.gov.cn")
            if is_shuyang_start and "/shuyang/gknb/" in start_path_lower:
                title_text = ""
                if soup.title and soup.title.string:
                    title_text = soup.title.string.strip()
                page_head_text = (soup.get_text(" ", strip=True) or "")[:2000]
                is_shuyang_summary = ("年度报告汇总" in title_text) or ("年度报告汇总" in page_head_text)
                if is_shuyang_summary and dept_links:
                    filtered = []
                    for name, link in dept_links:
                        if "沭阳" not in (name or ""):
                            continue
                        try:
                            p = urlsplit(link)
                            if not (p.netloc or "").lower().endswith("shuyang.gov.cn"):
                                continue
                        except Exception:
                            pass
                        filtered.append((name, link))
                    if filtered:
                        dept_links = filtered
        except Exception:
            pass

        # ---------------------------------------------------------
        # 核心修复：防止将当前汇总页本身作为部门链接进行递归
        # ---------------------------------------------------------
        
        def _get_url_identity(u):
            """获取 URL 的核心身份标识 (去除末尾 index.html 等)"""
            try:
                p = urlsplit(u)
                net = (p.netloc or "").lower()
                path = (p.path or "").lower()
                # 去除末尾斜杠
                path = path.rstrip("/")
                # 去除末尾 index.html, index.shtml 等
                if "/" in path:
                    base, name = path.rsplit("/", 1)
                    if name in ("index.html", "index.shtml", "default.html", "default.shtml"):
                        path = base
                return (net, path)
            except:
                return u

        start_identity = _get_url_identity(start_url)
        clean_links = []
        for name, link in dept_links:
            # 基础过滤：去除锚点
            link_norm = link.split('#')[0]
            
            # 身份比对
            link_identity = _get_url_identity(link_norm)
            if link_identity == start_identity:
                self.log(f"  -> [Recursion Guard] 跳过指向自身的链接: {link}")
                continue
            
            # 额外检查：如果链接完全包含 start_url (视为子集也不行，除非确实是子目录)
            # 这里简单起见，如果 normalization 后完全一致则跳过
            
            clean_links.append((name, link))
        dept_links = clean_links
        start_url_norm = start_url.split('#')[0].split('?')[0].rstrip('/')

        if dept_links:
            try:
                is_siyang_summary = start_netloc_lower.endswith("siyang.gov.cn") and "/siyang/xxgknb/" in start_path_lower
            except Exception:
                is_siyang_summary = False
            
            if is_siyang_summary:
                # 尝试查找“泗阳县人民政府”的真实年报链接（非汇总）
                real_report_url = None
                # 遍历页面所有链接寻找特征
                for a in soup.find_all("a"):
                    txt = a.get_text(strip=True)
                    href = self._extract_link_href(a)
                    if not href: continue
                    
                    # 规则1：精确匹配“泗阳县”按钮（这是汇总页上的核心入口）
                    if txt == "泗阳县":
                        full = urljoin(start_url, href)
                        if full.split('#')[0].split('?')[0].rstrip('/') != start_url_norm:
                            real_report_url = full
                            self.log(f"  -> [泗阳修复] 命中精确按钮: '泗阳县' -> {full}")
                            break
                            
                    # 规则2：包含“泗阳县人民政府”且包含“年报”且不含“汇总”
                    if "泗阳县人民政府" in txt and "年报" in txt and "汇总" not in txt:
                        full = urljoin(start_url, href)
                        if full.split('#')[0].split('?')[0].rstrip('/') != start_url_norm:
                            real_report_url = full
                            self.log(f"  -> [泗阳修复] 命中文字链接: '{txt}' -> {full}")
                            break
                
                # 检查是否已有入口
                has_root = any((name or "") == "泗阳县人民政府" for name, _ in dept_links)
                if not has_root:
                    if real_report_url:
                        self.log(f"  -> [泗阳修复] 找到泗阳县人民政府年报链接: {real_report_url}")
                        dept_links.insert(0, ("泗阳县人民政府", f"__siyang_root_report__|{real_report_url}"))
                    else:
                        # 没找到真实链接，但为了UI显示，保留占位符（不会下载错误的HTML）
                        dept_links.insert(0, ("泗阳县人民政府", "__siyang_root__"))
            
            self._emit_entries(dept_links)

        scan_soup, scan_base_url = self._pick_scan_soup(resp, soup, start_url, target_year)
        # 对于子域名站点（kfq/hbxq等），强制使用50页，因为它们是直接列表页
        is_suqian_subsite = (self.rule and self.rule.is_subsite) or is_kfq or is_hbxq or is_ssipac or is_yanghe
        
        if self.rule:
            scan_max_pages = self.rule.max_pages
            allow_category = self.rule.allow_category
            stop_val = self.rule.stop_after_found
        else:
            scan_max_pages = 50 if is_suqian_subsite else (1 if dept_links and len(dept_links) >= 3 else 50)
            allow_category = not (dept_links and len(dept_links) >= 3)
            if is_suqian:
                allow_category = False
            stop_val = is_suqian and not (is_kfq or is_hbxq)
            
        direct_reports = []
        skip_direct_scan = is_suqian and used_section_links and len(dept_links) >= 3
        if skip_direct_scan:
            self.log("  [INFO] 宿迁导航页，跳过首页报告扫描")
        else:
            direct_reports = self._scan_page_for_reports(
                scan_soup,
                scan_base_url,
                target_year,
                default_unit="未知单位",
                max_pages=scan_max_pages,
                allow_category=allow_category,
                stop_after_found=stop_val
            )
            if not direct_reports and scan_soup is not soup:
                direct_reports = self._scan_page_for_reports(
                    soup,
                    getattr(resp, "base_url", start_url),
                    target_year,
                    default_unit="未知单位",
                    max_pages=scan_max_pages,
                    allow_category=allow_category,
                    stop_after_found=is_suqian and not (is_kfq or is_hbxq)
                )
        
        # Scenario 1 fix: 淮安那种首页全是“某某区人民政府”，数量肯定 > 3
        # Scenario 2/3: 金湖/洪泽是列表页，直接抓取
        
        if direct_reports and (not has_annual_menu) and (len(dept_links) < 3 or len(direct_reports) >= len(dept_links)):
             # 明显是列表页
            self.log(f"识别为【普通列表页】，发现 {len(direct_reports)} 个潜在报告")
            if not dept_links:
                unique_units = {}
                for t in direct_reports:
                    if t.unit_name not in unique_units:
                        unique_units[t.unit_name] = 0
                    unique_units[t.unit_name] += 1
                entry_list = [(name, "", count) for name, count in unique_units.items()]
                if entry_list:
                    self._emit_entries(entry_list)
            return direct_reports
        elif len(dept_links) >= 1:
            self.log(f"识别为【集中发布页/导航页】，发现 {len(dept_links)} 个部门入口，开始递归抓取...")
            
            try:
                siyang_summary = start_netloc_lower.endswith("siyang.gov.cn") and "/siyang/xxgknb/" in start_path_lower
                # 汇总页本身不作为报告下载；县本级“泗阳县”按钮会在上方改写为一个直接报告任务。
            except Exception:
                pass
            
            # 递归抓取部门页
            count = 0
            tasks = list(direct_reports) # 保留当前页可能存在的总报告
            dept_allow_category = not is_suqian
            # 对于子域名站点（kfq/hbxq等），不使用 stop_after_found，因为它们是直接列表页
            # 对于子域名站点（kfq/hbxq等），不使用 stop_after_found，因为它们是直接列表页
            is_suqian_subsite = (self.rule and self.rule.is_subsite) or is_kfq or is_hbxq or is_ssipac or is_yanghe
            
            # 停止策略
            if self.rule:
                dept_stop_after_found = self.rule.stop_after_found
            else:
                dept_stop_after_found = is_suqian and not is_suqian_subsite
            
            # 所有模式都允许翻页查找目标年份（最多5页）
            # 如果第一页没有目标年份，会继续翻页直到找到或超过5页
            if self.rule:
                dept_max_pages = self.rule.max_pages
            else:
                dept_max_pages = 50 if is_suqian_subsite else 5
            
            # [关键修复] 预先将所有 dept_links 的 URL 标记为"保留"，防止内部扫描时误标记
            # 这样可以避免在扫描第一个栏目时，把第二个栏目的 URL 加入 visited 导致跳过
            dept_reserved_urls = set(url for _, url in dept_links if url and not url.startswith("__"))
            
            # 递归扫描
            for i, (dept_name, dept_url) in enumerate(dept_links):
                # 检查停止信号
                if hasattr(self, 'stop_event') and self.stop_event and self.stop_event.is_set():
                    self.log("[WARN] 收到停止信号，中断扫描。")
                    break
                    
                self.log(f"  正在扫描第 {i+1} 个部门...")
                
                if is_shcm_start:
                    try:
                        p = urlsplit(dept_url)
                        q = parse_qs(p.query)
                        netloc_lower = (p.netloc or "").lower()
                        if netloc_lower == "shcm.gov.cn":
                            netloc = "www.shcm.gov.cn"
                        else:
                            netloc = p.netloc
                        if start_categorynum and "goverlist" in (p.path or "").lower():
                            if "categorynum" not in q or not q["categorynum"] or not str(q["categorynum"][0]).strip():
                                q["categorynum"] = [str(start_categorynum)]
                        dept_url = urlunsplit((p.scheme or start_parts.scheme or "https", netloc, p.path, urlencode(q, doseq=True), p.fragment))
                    except Exception:
                        pass

                if isinstance(dept_url, str) and dept_url.startswith("__siyang_root__"):
                    unit_name = self.clean_unit_name(dept_name)
                    self.log(f"正在扫描部门: {unit_name} -> [泗阳县汇总页本身]")
                    self._emit_entry_start(dept_name, None, i + 1, len(dept_links))
                    found_for_unit = 0
                    for t in tasks:
                        if t.unit_name == unit_name and str(getattr(t, "year", target_year)) == str(target_year):
                            found_for_unit += 1
                    self._emit_entry_done(dept_name, found_for_unit or None)
                    continue

                if isinstance(dept_url, str) and dept_url.startswith("__siyang_root_report__|"):
                    real_url = dept_url.split("|", 1)[1].strip()
                    unit_name = "泗阳县人民政府"
                    final_title = f"泗阳县{target_year}年政府信息公开工作年度报告"
                    self.log(f"正在扫描部门: {unit_name} -> {real_url}")
                    self._emit_entry_start(dept_name, real_url, i + 1, len(dept_links))
                    task = ReportTask(
                        unit_name=unit_name,
                        report_title=final_title,
                        url=real_url,
                        year=target_year,
                        source_type="html",
                    )
                    tasks.append(task)
                    self._emit_task(task)
                    self._emit_entry_done(dept_name, 1)
                    self._sleep_random()
                    continue

                # 清洗单位名
                unit_name = self.clean_unit_name(dept_name)
                self.log(f"正在扫描部门: {unit_name} -> {dept_url}")
                
                # [关键修复] 先更新 UI，再检查 visited
                # 这样即使 URL 被之前的扫描访问过，UI 也能正确显示该条目的状态
                self._emit_entry_start(dept_name, dept_url, i + 1, len(dept_links))
                
                # 检查是否已访问（但保留的 dept_links URL 不受此限制）
                already_scanned = dept_url in self.visited and dept_url not in dept_reserved_urls
                if already_scanned:
                    self.log(f"  -> 该 URL 已在之前扫描过，跳过")
                    self._emit_entry_done(dept_name, 0)
                    continue
                    
                self.visited.add(dept_url)
                before_count = len(tasks)
                if self._check_skip_requested() or self._skip_current_entry:
                    self.log("  -> 已跳过当前部门。")
                    self._consume_skip_current()
                    self._emit_entry_done(dept_name, 0)
                    continue
                
                try:
                    # Special Case: 链接本身就是 PDF (淮安模式 - 汇总页直接给PDF)
                    if dept_url.lower().endswith(".pdf"):
                        self.log(f"  -> [检测到] 链接直接为 PDF 文件")
                        # 如果链接文字里没年份，且我们正在找 year，那就默认它就是该年的
                        # 构造一个标准标题
                        final_title = dept_name
                        if target_year not in final_title:
                            final_title = f"{unit_name}{target_year}年政府信息公开工作年度报告"
                        
                        tasks.append(ReportTask(
                            unit_name=unit_name,
                            report_title=final_title,
                            url=dept_url,
                            year=target_year,
                            source_type="pdf"
                        ))
                        self._emit_task(tasks[-1])
                        # 模拟看完一个部门后再看下一个
                        self._sleep_random()
                        continue

                    # 进入部门页
                    dept_resp = self._request(dept_url, target_year)
                    if not dept_resp:
                        continue
                    dept_soup = BeautifulSoup(dept_resp.text, "html.parser")

                    if is_suqian:
                        town_links = self._extract_suqian_town_links(dept_soup, dept_url)
                    else:
                        town_links = []
                    skip_dept_scan = is_suqian and len(town_links) >= 5
                    if skip_dept_scan:
                        self.log(f"  -> 识别为宿迁导航页，跳过本页扫描，直接处理 {len(town_links)} 个子单位入口")
                    
                    # 新增：检查是否有 iframe，直接提取其 src 并扫描
                    # 这解决了"年报列表在 iframe 的 src 页面里"的问题
                    if not skip_dept_scan:
                        for iframe in dept_soup.find_all("iframe"):
                            iframe_src = iframe.get("src")
                            if iframe_src and iframe_src != "#" and not iframe_src.startswith("javascript"):
                                iframe_full_url = urljoin(dept_url, iframe_src)
                                if iframe_full_url not in self.visited:
                                    self.log(f"  -> 发现 iframe 子页面: {iframe_full_url}")
                                    self.visited.add(iframe_full_url)
                                    try:
                                        # 直接请求 iframe 的 src 页面
                                        iframe_resp = self._request(iframe_full_url, target_year)
                                        if iframe_resp:
                                            iframe_soup = BeautifulSoup(iframe_resp.text, "html.parser")
                                            # 扫描这个 iframe 页面里的报告
                                            iframe_tasks = self._scan_page_for_reports(
                                                iframe_soup,
                                                iframe_full_url,
                                                target_year,
                                                default_unit=unit_name,
                                                max_pages=dept_max_pages,
                                                allow_category=dept_allow_category,
                                                stop_after_found=dept_stop_after_found
                                            )
                                            if self._skip_current_entry:
                                                break
                                            if iframe_tasks:
                                                self.log(f"    -> 在 iframe 页面中找到 {len(iframe_tasks)} 个报告！")
                                                tasks.extend(iframe_tasks)
                                    except Exception as iframe_err:
                                        self.log(f"    -> iframe 页面扫描失败: {iframe_err}")
                                    self._sleep_random()
                        if self._skip_current_entry:
                            self.log("  -> 已跳过当前部门。")
                            self._consume_skip_current()
                            continue
                    
                    # Scenario 4 Support: 检查当前部门页本身是否就是【年报页】
                    # 有时候集中发布页链接点进去直接就是年报内容
                    if not skip_dept_scan:
                        page_title = dept_soup.title.string if dept_soup.title else ""
                        h1 = dept_soup.find("h1")
                        h1_text = h1.get_text(strip=True) if h1 else ""

                        self_is_report = False
                        title_has_year = target_year in page_title
                        h1_has_year = target_year in h1_text
                        def looks_like_annual(text):
                            if not text:
                                return False
                            if "年度报告" in text:
                                return True
                            if "年报" in text and "政府信息公开" in text:
                                return True
                            return False
                        if title_has_year and looks_like_annual(page_title):
                            self_is_report = True
                        elif h1_has_year and looks_like_annual(h1_text):
                            self_is_report = True
                            
                        if self_is_report:
                            self.log(f"  -> [检测到] 页面本身即为报告: {page_title or h1_text}")
                            tasks.append(ReportTask(
                                unit_name=unit_name, 
                                report_title=h1_text or page_title or f"{unit_name}{target_year}年报",
                                url=dept_url,
                                year=target_year,
                                source_type="html"
                            ))
                            self._emit_task(tasks[-1])
                            self._sleep_random()
                            continue

                    # 如果部门页包含年报菜单入口，优先扫描这些入口
                    if not skip_dept_scan:
                        menu_links = self._collect_menu_links_from_resp(dept_resp, dept_url, target_year)
                        nav_url = self._guess_nav_url(dept_url)
                        if nav_url and nav_url not in self.visited:
                            self.log(f"  -> 尝试导航入口: {nav_url}")
                            self.visited.add(nav_url)
                            nav_resp = self._request(nav_url, target_year)
                            if nav_resp:
                                nav_links = self._collect_menu_links_from_resp(nav_resp, nav_url, target_year)
                                if nav_links:
                                    for txt, link in nav_links:
                                        if not any(existing[1] == link for existing in menu_links):
                                            menu_links.append((txt, link))
                        if menu_links:
                            self.log(f"  -> 发现年报栏目入口 ({len(menu_links)} 个)，优先扫描栏目")
                            total_menu_reports = 0
                            for menu_txt, menu_url in menu_links:
                                if menu_url in self.visited:
                                    continue
                                self.visited.add(menu_url)
                                menu_resp = self._request(menu_url, target_year)
                                if not menu_resp:
                                    continue
                                menu_soup = BeautifulSoup(menu_resp.text, "html.parser")
                                menu_soup, menu_base_url = self._pick_scan_soup(menu_resp, menu_soup, menu_url, target_year)
                                menu_reports = self._scan_page_for_reports(
                                    menu_soup,
                                    menu_base_url,
                                    target_year,
                                    default_unit=unit_name,
                                    max_pages=dept_max_pages,
                                    allow_category=dept_allow_category,
                                    stop_after_found=dept_stop_after_found
                                )
                                if self._skip_current_entry:
                                    break
                                if menu_reports:
                                    self.log(f"  -> 栏目找到 {len(menu_reports)} 份报告")
                                    tasks.extend(menu_reports)
                                    total_menu_reports += len(menu_reports)
                            if self._skip_current_entry:
                                self.log("  -> 已跳过当前部门。")
                                self._consume_skip_current()
                                continue
                            if total_menu_reports == 0:
                                page_soup, page_base_url = self._pick_scan_soup(dept_resp, dept_soup, dept_url, target_year)
                                page_reports = self._scan_page_for_reports(
                                    page_soup,
                                    page_base_url,
                                    target_year,
                                    default_unit=unit_name,
                                    max_pages=dept_max_pages,
                                    allow_category=dept_allow_category,
                                    stop_after_found=dept_stop_after_found
                                )
                                if self._skip_current_entry:
                                    self.log("  -> 已跳过当前部门。")
                                    self._consume_skip_current()
                                    continue
                                if page_reports:
                                    self.log(f"  -> 回退扫描找到 {len(page_reports)} 份报告")
                                    tasks.extend(page_reports)
                        else:
                            # 在部门页找报告 (依然执行，以防侧边栏有其他年份链接)
                            page_soup, page_base_url = self._pick_scan_soup(dept_resp, dept_soup, dept_url, target_year)
                            page_reports = self._scan_page_for_reports(
                                page_soup,
                                page_base_url,
                                target_year,
                                default_unit=unit_name,
                                max_pages=dept_max_pages,
                                allow_category=dept_allow_category,
                                stop_after_found=dept_stop_after_found
                            )
                            if self._skip_current_entry:
                                self.log("  -> 已跳过当前部门。")
                                self._consume_skip_current()
                                continue
                            
                            if page_reports:
                                self.log(f"  -> 找到 {len(page_reports)} 份报告")
                                tasks.extend(page_reports)
                            else:
                                self.log(f"  -> 未找到 {target_year} 年报")

                    if town_links:
                        self.log(f"  -> 发现乡镇/街道入口 ({len(town_links)} 个)，开始递归抓取...")
                        for sub_name, sub_url in town_links:
                            if self._should_stop():
                                break
                            if sub_url in self.visited:
                                continue
                            self.visited.add(sub_url)
                            sub_unit = self.clean_unit_name(sub_name)
                            self.log(f"    正在扫描子单位: {sub_unit} -> {sub_url}")
                            sub_resp = self._request(sub_url, target_year)
                            if not sub_resp:
                                continue
                            sub_soup = BeautifulSoup(sub_resp.text, "html.parser")
                            sub_soup, sub_base_url = self._pick_scan_soup(sub_resp, sub_soup, sub_url, target_year)
                            sub_reports = self._scan_page_for_reports(
                                sub_soup,
                                sub_base_url,
                                target_year,
                                default_unit=sub_unit,
                                max_pages=dept_max_pages,
                                allow_category=dept_allow_category,
                                stop_after_found=dept_stop_after_found
                            )
                            if self._skip_current_entry:
                                break
                            if sub_reports:
                                self.log(f"    -> 子单位找到 {len(sub_reports)} 份报告")
                                tasks.extend(sub_reports)
                            else:
                                self.log(f"    -> 子单位未找到 {target_year} 年报")
                            self._sleep_random()
                        if self._skip_current_entry:
                            self.log("  -> 已跳过当前部门。")
                            self._consume_skip_current()
                            continue
                except Exception as e:
                    self.log(f"  -> 扫描失败: {e}")
                finally:
                    self._emit_entry_done(dept_name, len(tasks) - before_count)

                count += 1
                self._sleep_random() # 模拟看完一个部门后再看下一个

            return tasks
        else:
            # 既没部门也没报告，可能是空的或者解析失败，返回直接识别的结果
            return direct_reports

    def _norm_date(self, text):
        """提取日期"""
        if not text: return ""
        match = re.search(r"(\d{4})[-\./年](\d{1,2})[-\./月](\d{1,2})", text)
        if match:
            return f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
        return ""

    def _get_next_page_url(self, soup, current_url, current_index_hint=None):
        """寻找'下一页'链接"""
        
        def infer_create_page_offset(prefix, ext, curr_page):
            # Some sites use page-1 suffix (page2 -> _1), others use page number (page2 -> _2).
            suffix_num = None
            try:
                filename = (urlsplit(current_url).path or "").rsplit("/", 1)[-1]
                m = re.match(rf"^{re.escape(prefix)}_(\d+)\.{re.escape(ext)}$", filename, re.I)
                if m:
                    suffix_num = int(m.group(1))
            except Exception:
                suffix_num = None
            if suffix_num is not None:
                if suffix_num == curr_page - 1:
                    return 1
                if suffix_num == curr_page:
                    return 0
            try:
                for script in soup.find_all("script"):
                    src = (script.get("src") or "").lower()
                    if "/xhtml/js/page.js" in src:
                        return 0
            except Exception:
                pass
            try:
                netloc = (urlsplit(current_url).netloc or "").lower()
                if "hbxq.suqian.gov.cn" in netloc:
                    return 0
            except Exception:
                pass
            return 1

        # 0) 优先检查宿迁特有的 createPageHTML 分页脚本
        # 格式: createPageHTML('page_div',4, 1,'xxgk_list','shtml',63);
        try:
            for script in soup.find_all("script"):
                if not script.string: continue
                match = re.search(r"createPageHTML\s*\(\s*['\"][^'\"]+['\"]\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]", script.string)
                if match:
                    total_pages = int(match.group(1))
                    curr_page = int(match.group(2))
                    prefix = match.group(3)
                    ext = match.group(4)
                    
                    if curr_page < total_pages:
                        next_page = curr_page + 1
                        suffix_offset = infer_create_page_offset(prefix, ext, curr_page)
                        suffix = max(1, next_page - suffix_offset)
                        new_filename = f"{prefix}_{suffix}.{ext}"
                        return urljoin(current_url, new_filename)
        except Exception as e:
            self.log(f"  [WARN] 解析 createPageHTML 分页出错: {e}")

        tokens = ["\u4e0b\u4e00\u9875", "\u4e0b\u9875", "Next", "\u4e0b\u4e00\u6b65", ">", ">>"]

        def extract_href(node):
            href = (node.get("href") or "").strip()
            if href and href not in ("#", "javascript:void(0)", "javascript:void(0);", "javascript:;"):
                if not href.lower().startswith("javascript"):
                    return href
            for attr in ["data-href", "data-url", "data-link", "data-src"]:
                val = node.get(attr)
                if val:
                    return val
            onclick = node.get("onclick", "")
            if onclick:
                match = re.search(r"""['"]([^'"]+\.(s?html?|php|aspx)(\?[^'"]*)?)['"]""", onclick, re.I)
                if not match:
                    match = re.search(r"""['"]([^'"]+)['"]""", onclick)
                if match:
                    cand = match.group(1)
                    if cand and not cand.lower().startswith("javascript"):
                        return cand
            return None

        def parse_page_num(text):
            if not text:
                return None
            m = re.match(r"^\s*\[?\s*(\d{1,3})\s*\]?\s*$", text)
            if not m:
                return None
            num = int(m.group(1))
            return num if 0 < num <= 500 else None

        def infer_page_from_url(url):
            try:
                parts = urlsplit(url)
            except Exception:
                return None
            query = parse_qs(parts.query)
            for key in ["page", "pageNo", "p", "pageIndex", "pages"]:
                if key in query and query[key]:
                    try:
                        num = int(str(query[key][0]))
                        if 0 < num <= 500:
                            return num
                    except Exception:
                        pass
            path = parts.path or ""
            filename = path.rsplit("/", 1)[-1]
            if not filename:
                return None
            name, ext = os.path.splitext(filename)
            if not ext:
                return None
            m = re.match(r"^(index|list|page)_(\d+)$", name, re.I)
            if m:
                return 1
            m = re.match(r"^(index|list|page)_(\d+)_(\d+)$", name, re.I)
            if m:
                try:
                    num = int(m.group(3))
                    if 0 < num <= 500:
                        return num
                except Exception:
                    pass
            if name in ("index", "list", "page"):
                return 1
            m = re.search(r"_(\d+)$", name)
            if m:
                try:
                    num = int(m.group(1))
                    if 0 < num <= 500:
                        return num
                except Exception:
                    pass
            return None

        def build_page_url_from_current(url, next_page, current_page=None):
            try:
                parts = urlsplit(url)
            except Exception:
                return None
            suqian_mode = (self.site_profile or "").strip() == "宿迁"
            suqian_offset = 1
            if self.rule:
                suqian_offset = self.rule.pagination_offset
            elif suqian_mode:
                try:
                    netloc = (parts.netloc or "").lower()
                    if "hbxq.suqian.gov.cn" in netloc:
                        suqian_offset = 0
                except Exception:
                    suqian_offset = 1
            query = parse_qs(parts.query)
            for key in ["page", "pageNo", "p", "pageIndex", "pages"]:
                if key in query:
                    query[key] = [str(next_page)]
                    new_query = urlencode(query, doseq=True)
                    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))
            path = parts.path or ""
            if not path:
                return None
            base, filename = path.rsplit("/", 1) if "/" in path else ("", path)
            name, ext = os.path.splitext(filename)
            if not ext:
                return None
            m = re.match(r"^(index|list|page)_(\d+)$", name, re.I)
            if m:
                # TRS 分页常用: index_xxx.html, index_xxx_1.html (第2页)
                suffix = max(1, next_page - 1)
                new_name = f"{name}_{suffix}{ext}"
            else:
                m = re.match(r"^(index|list|page)_(\d+)_(\d+)$", name, re.I)
                if m:
                    cur_suffix = int(m.group(3))
                    offset = 0
                    if current_page is not None:
                        diff = current_page - cur_suffix
                        if diff in (0, 1):
                            offset = diff
                        else:
                            offset = 1
                    new_suffix = max(1, next_page - offset)
                    base_name = f"{m.group(1)}_{m.group(2)}"
                    new_name = f"{base_name}_{new_suffix}{ext}"
                else:
                    m = re.search(r"_(\d+)$", name)
                    if m:
                        num = int(m.group(1))
                        if num <= 500:
                            name = name[:m.start()]
                            if suqian_mode and (name.endswith("_list") or name.startswith("xxgk")) and ext.lower() in (".shtml", ".html"):
                                suffix = max(1, next_page - suqian_offset)
                                new_name = f"{name}_{suffix}{ext}"
                            else:
                                new_name = f"{name}_{next_page}{ext}"
                        else:
                            new_name = f"{name}_{next_page}{ext}"
                    else:
                        if suqian_mode and (name.endswith("_list") or name.startswith("xxgk")) and ext.lower() in (".shtml", ".html"):
                            suffix = max(1, next_page - suqian_offset)
                            new_name = f"{name}_{suffix}{ext}"
                        else:
                            new_name = f"{name}_{next_page}{ext}"
            new_path = f"{base}/{new_name}" if base else new_name
            return urlunsplit((parts.scheme, parts.netloc, new_path, parts.query, parts.fragment))

        # 1) 优先寻找明确的“下一页”
        next_page_hint = None
        for a in soup.find_all("a"):
            text = a.get_text(" ", strip=True) or a.get("title", "")
            cls = " ".join(a.get("class", [])).lower()
            rel = " ".join(a.get("rel", [])).lower() if a.get("rel") else ""
            if "next" not in cls and "next" not in rel and not any(tok in text for tok in tokens):
                continue
            href = extract_href(a)
            if href:
                return urljoin(current_url, href)
            onclick = a.get("onclick", "")
            num_match = re.search(r"\b(\d{1,3})\b", onclick)
            if num_match:
                try:
                    next_page_hint = int(num_match.group(1))
                except Exception:
                    pass

        # 2) 解析数字页码
        page_links = {}
        page_nums = set()
        current_classes = {"curr", "current", "active", "on", "selected"}
        current_page = infer_page_from_url(current_url)
        dom_current_page = None
        for el in soup.find_all(["a", "span", "li", "em", "strong"]):
            text = el.get_text(strip=True)
            num = parse_page_num(text)
            if not num:
                continue
            page_nums.add(num)
            cls = {c.lower() for c in (el.get("class") or [])}
            aria_current = (el.get("aria-current") or "").lower()
            if el.name != "a" or cls.intersection(current_classes) or aria_current == "page":
                if dom_current_page is None:
                    dom_current_page = num
            if el.name == "a":
                href = extract_href(el)
                if href:
                    page_links[num] = href

        if dom_current_page is not None and dom_current_page != current_page:
            current_page = dom_current_page

        if current_index_hint is not None:
            if dom_current_page is None and page_nums and current_index_hint in page_nums:
                current_page = current_index_hint

        if current_page is not None:
            if current_page + 1 in page_links:
                return urljoin(current_url, page_links[current_page + 1])
            built = build_page_url_from_current(current_url, current_page + 1, current_page=current_page)
            if built and built != current_url:
                return built
            if page_nums:
                max_page = max(page_nums)
                if current_page < max_page:
                    built = build_page_url_from_current(current_url, current_page + 1, current_page=current_page)
                    if built and built != current_url:
                        return built
            next_candidates = sorted(n for n in page_links if n > current_page)
            if next_candidates:
                return urljoin(current_url, page_links[next_candidates[0]])

        if page_links:
            for n in sorted(page_links.keys()):
                if n > 1:
                    return urljoin(current_url, page_links[n])
        if page_nums:
            max_page = max(page_nums)
            if max_page > 1:
                built = build_page_url_from_current(current_url, 2, current_page=current_page)
                if built and built != current_url:
                    return built

        if next_page_hint:
            built = build_page_url_from_current(current_url, next_page_hint, current_page=current_page)
            if built and built != current_url:
                return built

        return None

    def _extract_year_from_text(self, text):
        """尝试从文本提取年份"""
        m = re.search(r"(20\d{2})", text)
        if m:
            return int(m.group(1))
        return None

    def _scan_page_for_reports(self, soup, base_url, target_year, default_unit, max_pages=50, allow_category=True, stop_after_found=False) -> List[ReportTask]:
        profile_name = (self.site_profile or "AUTO").strip()
        is_suqian_profile = False
        if profile_name == "宿迁":
            try:
                is_suqian_profile = (urlsplit(base_url).netloc or "").lower().endswith("suqian.gov.cn")
            except Exception:
                is_suqian_profile = False
        def _norm_url(u):
            try:
                parts = urlsplit(u)
                return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
            except Exception:
                return u

        all_found = []
        current_url = base_url
        current_soup = soup
        page_count = 0
        seen_target_year = False
        
        # 初始化待扫描的分类入口 URL 集合 (使用列表以保持顺序)
        self._pending_category_urls = []
        
        target_year_int = int(target_year)

        def is_attachment_href(href):
            if not href:
                return False
            href_lower = href.lower()
            return re.search(r"\.(docx?|wps|xls|xlsx|pptx?)(\?|$)", href_lower) is not None

        def pick_anchor(a_tags):
            if not a_tags:
                return None
            non_attach = [a for a in a_tags if not is_attachment_href(a.get("href") or "")]
            candidates = non_attach or a_tags
            best = None
            best_len = -1
            for a in candidates:
                text = a.get_text(strip=True) or ""
                if len(text) > best_len:
                    best_len = len(text)
                    best = a
            return best
        
        def infer_page_index_from_url(url):
            try:
                parts = urlsplit(url)
            except Exception:
                return None
            query = parse_qs(parts.query)
            for key in ["page", "pageNo", "p", "pageIndex", "pages"]:
                if key in query and query[key]:
                    try:
                        num = int(str(query[key][0]))
                        if 0 < num <= 500:
                            return num
                    except Exception:
                        pass
            path = parts.path or ""
            filename = path.rsplit("/", 1)[-1]
            if not filename:
                return None
            name, ext = os.path.splitext(filename)
            if not ext:
                return None
            m = re.match(r"^(index|list|page)_(\d+)_(\d+)$", name, re.I)
            if m:
                try:
                    return int(m.group(3))
                except Exception:
                    return None
            m = re.match(r"^(index|list|page)_(\d+)$", name, re.I)
            if m:
                return 1
            if name in ("index", "list", "page"):
                return 1
            m = re.search(r"_(\d+)$", name)
            if m:
                try:
                    num = int(m.group(1))
                    if 0 < num <= 500:
                        return num
                except Exception:
                    pass
            return None

        start_page_index = infer_page_index_from_url(current_url) or 1

        # 翻页循环
        while page_count < max_pages:
            # 检查停止信号
            if hasattr(self, 'stop_event') and self.stop_event and self.stop_event.is_set():
                self.log("[WARN] 收到停止信号，中断翻页扫描。")
                break
            if self._check_skip_requested():
                break
                
            self.log(f"  正在扫描第 {page_count+1} 页...")
            
            # 在常见容器中查找
            # 分为 table 模式 (常见于目录) 和 list 模式
            # 策略调整：先尝试找特定容器，如果找不到或也没找到几个条目，最后兜底全页扫描
            
            # 1. 尝试确定容器
            container = None
            for cls in ["zoomcon", "article-content", "view", "TRS_Editor", "content", "main", "detail", "list", "xxgkCon", "gl_list"]:
                container = current_soup.find(class_=cls) or current_soup.find(id=cls)
                if container: break
            
            if not container: container = current_soup.body or current_soup
            
            items = container.find_all("tr")
            if len(items) < 2:
                items = container.find_all(["li", "div"], class_=re.compile("item|list|row"))
            
            structured_candidates = items if len(items) >= 2 else []
            
            # 暴力搜集所有 A 标签作为备选
            # 关键修复：从整个页面搜索，而不只是从 container 搜索
            all_a_tags = current_soup.find_all("a")
            used_full_page = False
            if len(structured_candidates) < 2:
                 # 如果没找到明显的列表结构，直接把全页所有 a 标签当做 items 处理
                 self.log(f"  (容器扫描未命中，启用全页扫描: {len(all_a_tags)} 个链接)")
                 structured_candidates = all_a_tags
                 used_full_page = True

            clickable_candidates = []
            for attr in ["onclick", "data-href", "data-url", "data-link", "data-src"]:
                clickable_candidates.extend(current_soup.find_all(attrs={attr: True}))
            used_clickable = False
            if not structured_candidates and clickable_candidates:
                self.log(f"  (容器扫描未命中，启用点击元素扫描: {len(clickable_candidates)} 个链接)")
                structured_candidates = clickable_candidates
                used_clickable = True

            def scan_candidates(candidates):
                found = []
                found_older_year = None
                found_newer_year = None
                found_target_count = 0
                items_count = 0
                debug_rejected = []

                for item in candidates:
                    # 检查停止信号（在每个条目处理前）
                    if hasattr(self, 'stop_event') and self.stop_event and self.stop_event.is_set():
                        self.log("[WARN] 收到停止信号，中断条目扫描。")
                        break
                    if self._check_skip_requested():
                        break
                    # 提取链接和文本
                    a_tags = [item] if item.name == "a" else item.find_all("a")
                    txt_context = item.get_text(" ", strip=True) if item.name != "a" else item.get_text(strip=True)
                    
                    # 如果是 <a> 标签，尝试从父元素获取包含日期的完整上下文
                    parent_context = ""
                    if item.name == "a" and item.parent:
                        parent_context = item.parent.get_text(" ", strip=True)

                    a_tag = pick_anchor(a_tags) if a_tags else None
                    href = None
                    txt_for_match = ""
                    if a_tag:
                        href = self._extract_link_href(a_tag) or self._extract_link_href(item)
                        txt = a_tag.get_text(strip=True)
                        title_attr = (a_tag.get("title") or "").strip()
                        aria_label = (a_tag.get("aria-label") or "").strip()
                        text_candidates = [t for t in [txt, title_attr, aria_label] if t]
                        txt_for_match = max(text_candidates, key=len) if text_candidates else ""
                    else:
                        href = self._extract_link_href(item)

                    if not href:
                        click_node = item.find(attrs={
                            "onclick": True
                        }) or item.find(attrs={
                            "data-href": True
                        }) or item.find(attrs={
                            "data-url": True
                        }) or item.find(attrs={
                            "data-link": True
                        }) or item.find(attrs={
                            "data-src": True
                        })
                        if click_node:
                            href = self._extract_link_href(click_node)
                            if not txt_for_match:
                                txt_for_match = click_node.get_text(strip=True)

                    if not txt_for_match and txt_context:
                        txt_for_match = txt_context

                    if not href or len(txt_for_match) < 2:
                        continue
                    
                    if any(tok in txt_for_match or tok in txt_context for tok in ["一图读懂", "一图了解", "一图看懂", "图解", "解读"]):
                        continue

                    items_count += 1

                    # 提取日期/年份判断
                    # 优先从父元素上下文提取日期（因为日期通常在链接后面）
                    pub_date = self._norm_date(parent_context) if parent_context else self._norm_date(txt_context)
                    if not pub_date:
                        pub_date = self._norm_date(txt_context)
                    item_year = self._extract_year_from_text(txt_for_match)
                    if item_year is None and txt_context:
                        # 避免发布日期干扰，先去掉日期再提取年份
                        context_no_date = re.sub(r"\d{4}[-\./年]\d{1,2}[-\./月]\d{1,2}日", "", txt_context)
                        item_year = self._extract_year_from_text(context_no_date)

                    # 停止条件逻辑：
                    # 如果当前条目的年份明确小于目标年份（且不是置顶的，一般置顶的没有日期或者日期是最新的）
                    # 考虑到置顶可能没有日期，或者日期很新。
                    # 只有当我们明确解析出了一个“旧年份”时，才计数
                    if item_year:
                        if item_year == target_year_int:
                            found_target_count += 1
                        elif item_year < target_year_int and found_older_year is None:
                            found_older_year = item_year
                        elif item_year > target_year_int and found_newer_year is None:
                            found_newer_year = item_year
                    
                    # 采集逻辑
                    # strict=False 允许“2024年”这种侧边栏链接被识别
                    is_report = self.is_report_url(href, txt_for_match, target_year, strict=False)
                    matched_text = txt_for_match
                    if not is_report and txt_context and txt_context != txt_for_match:
                        is_report = self.is_report_url(href, txt_context, target_year, strict=False)
                        if is_report:
                            matched_text = txt_context

                    if is_report:
                        full_url = urljoin(current_url, href)
                        # [核心修复] 优先从标题提取具体的单位名称
                        # 如果标题里包含"某某局2024年报"，提取出"某某局"作为单位名，而不是使用通用的 default_unit（如"部门"）
                        extracted_unit = self.clean_unit_name(matched_text)
                        
                        # 判断是否应该使用提取的名称
                        should_use_extracted = False
                        if extracted_unit and len(extracted_unit) >= 2:
                            # 1. 如果默认单位是通用的/未知的
                            is_generic_default = (default_unit == "未知单位" or 
                                                  "部门" in default_unit or 
                                                  "年报" in default_unit or 
                                                  "信息公开" in default_unit)
                            
                            # 2. 或者提取出的名称看起来是合法的单位名（包含关键字）
                            unit_suffixes = ["政府", "局", "委", "办", "中心", "社", "室", "队", "所", "站", "处", "行", "校", "院"]
                            looks_like_unit = any(extracted_unit.endswith(s) for s in unit_suffixes) or \
                                              any(k in extracted_unit for k in ["街道", "镇", "乡", "园区", "开发区"])
                                              
                            if is_generic_default:
                                should_use_extracted = True
                            elif looks_like_unit and len(extracted_unit) > len(default_unit):
                                # 如果提取的名字比默认的名字更具体（且看起来像单位），也使用提取的
                                should_use_extracted = True
                        
                        if should_use_extracted:
                            this_unit = extracted_unit
                        else:
                            this_unit = default_unit

                        task = ReportTask(
                            unit_name=this_unit,
                            report_title=matched_text,
                            url=full_url,
                            year=target_year,
                            source_type="pdf" if full_url.lower().endswith(".pdf") else "html"
                        )
                        task.pub_date = pub_date 
                        self._emit_task(task)
                        found.append(task)
                    else:
                        category_keywords = ["年报", "年度报告", "目录", "列表"]
                        
                        has_keyword = any(k in txt_for_match for k in category_keywords)
                        
                        # 检查是否包含非目标年份的年份（防止把2023年报当成入口）
                        has_other_year = False
                        years_in_text = re.findall(r"20\d{2}", txt_for_match)
                        for y in years_in_text:
                            if int(y) != int(target_year):
                                has_other_year = True
                                break
                                
                        # 只有包含关键词，且不包含其他年份（或者是通用链接无年份，或者只包含目标年份）才视为分类入口
                        is_category_entry = has_keyword and not has_other_year
                        
                        # [Jianye Fix] 对于导航索引页，如果没有任何报告发现，且链接看起来像是一个单位/部门名称，也将其视为分类入口进行递归
                        # 这样可以支持：主导航页 -> 部门列表页(无报告) -> 部门详情页(有报告) 的两级跳转
                        if not is_category_entry and self.rule and getattr(self.rule, "page_type", "") == "navigation_index":
                            # 只有当目前为止还没找到报告时(或者非常少)，或者为了保险起见，我们允许进入部门页
                            # 这里放宽条件：如果看起来像单位，就进去看看
                            if self._looks_like_unit_name(txt_for_match):
                                is_category_entry = True
                        
                        if is_category_entry and allow_category:
                            full_url = urljoin(current_url, href)
                            if _norm_url(full_url) == _norm_url(current_url):
                                continue
                            
                            # [Fix Order] 使用列表保持顺序，同时防止重复
                            if not hasattr(self, '_pending_category_urls') or self._pending_category_urls is None:
                                self._pending_category_urls = []
                            if full_url not in self._pending_category_urls:
                                self._pending_category_urls.append(full_url)
                                self.log(f"  -> 发现分类入口: '{txt_for_match}' -> 稍后递归扫描")
                        
                        if allow_category and str(target_year_int) in txt_for_match and "主动公开公文目录" in txt_for_match:
                            full_url = urljoin(current_url, href)
                            if _norm_url(full_url) != _norm_url(current_url):
                                    if full_url not in self._pending_category_urls and full_url not in self.visited:
                                        self._pending_category_urls.add(full_url)
                                        self.log(f"  -> 发现目录入口: '{txt_for_match}' -> 稍后递归扫描")
                        
                        if "年" in txt_for_match and len(debug_rejected) < 10:
                            debug_rejected.append(f"Title='{txt_for_match}' Href='{href}'")
                
                return found, found_older_year, found_newer_year, found_target_count, items_count, debug_rejected
            
            page_found, found_older_year, found_newer_year, found_target_count, items_in_page, debug_rejected = scan_candidates(structured_candidates)
            if not page_found and not used_full_page:
                self.log(f"  (容器扫描未命中，改为全页扫描: {len(all_a_tags)} 个链接)")
                page_found, found_older_year, found_newer_year, found_target_count, items_in_page, debug_rejected = scan_candidates(all_a_tags)
            
            if not page_found and clickable_candidates and not used_clickable:
                self.log(f"  (全页扫描无结果，启用点击元素扫描: {len(clickable_candidates)} 个链接)")
                page_found, found_older_year, found_newer_year, found_target_count, items_in_page, debug_rejected = scan_candidates(clickable_candidates)
            
            all_found.extend(page_found)
            if found_target_count > 0:
                seen_target_year = True
            if self._skip_current_entry:
                break
            
            # 打印调试信息
            if not page_found and debug_rejected:
                self.log(f"  [WARN] 未找到任务，但发现了相关链接被拒绝 (前10个):")
                for info in debug_rejected:
                    self.log(f"     [拒绝] {info}")
            if stop_after_found and page_found:
                self.log("  -> 已找到目标年份报告，停止翻页。")
                break
            if items_in_page == 0 and not page_found:
                self.log("  -> 本页无可解析链接，停止翻页。")
                break
            # 停止检查：如果本页发现了超过 2 个旧年份的条目（排除偶尔可能的录入错误），则停止翻页
            # 或者如果已经翻了超过 3 页且一直没找到任何目标年份数据，也可能说明找错地方了（但这里我们主要响应用户需求：找到旧年份为止）
            if seen_target_year and found_target_count == 0 and found_older_year is not None:
                self.log(f"  -> 已越过目标年份，发现更早年份({found_older_year})的数据，停止翻页。")
                break
                
            # 翻页逻辑
            current_index_hint = start_page_index + page_count
            next_url = self._get_next_page_url(current_soup, current_url, current_index_hint=current_index_hint)
            if next_url and next_url != current_url:
                page_count += 1
                current_url = next_url
                self.log(f"  -> 翻页: {next_url}")
                try:
                    # 模拟人工思考/鼠标移动时间
                    self._sleep_random()
                    
                    resp = self._request(next_url, target_year)
                    if resp:
                        current_soup = BeautifulSoup(resp.text, "html.parser")
                    else:
                        break
                except:
                    break
            else:
                break # 没有下一页了

        # 处理待扫描的分类入口（如"政府信息公开年报"链接）
        if allow_category and is_suqian_profile:
            return all_found
        
        should_process_categories = False
        if allow_category and hasattr(self, '_pending_category_urls') and self._pending_category_urls:
            if not all_found:
                should_process_categories = True
            elif self.rule and getattr(self.rule, "page_type", "") == "navigation_index":
                # 对于导航索引页，即使发现了直接报告（如各种汇总或置顶），也必须扫描分类入口
                should_process_categories = True
                
        if should_process_categories:
            self.log(f"  -> 扫描 {len(self._pending_category_urls)} 个分类入口...")
            for cat_url in list(self._pending_category_urls):
                if self._should_stop():
                    break
                if cat_url in self.visited:
                    continue
                self.visited.add(cat_url)
                
                try:
                    self._sleep_random()
                    cat_resp = self._request(cat_url, target_year)
                    if cat_resp:
                        cat_soup = BeautifulSoup(cat_resp.text, "html.parser")
                        # 递归扫描分类页面（但不再递归分类入口，避免死循环）
                        old_pending = self._pending_category_urls
                        self._pending_category_urls = []  # 防止无限递归
                        cat_found = self._scan_page_for_reports(cat_soup, cat_url, target_year, default_unit, max_pages=10)
                        self._pending_category_urls = old_pending
                        if cat_found:
                            self.log(f"    -> 在分类页面找到 {len(cat_found)} 个报告")
                            all_found.extend(cat_found)
                except Exception as e:
                    self.log(f"    -> 分类页面扫描失败: {e}")

        return all_found

    def _crawl_huaian_cms(self, start_url, target_year):
        """
        淮安 CMS 专用抓取逻辑
        使用 /articleCommonController/lists.do 接口
        需要 topic 和 rdeptid 参数
        """
        self.log(f"  -> 进入淮安CMS抓取模式: {start_url}")
        
        # 1. 获取必要的参数
        features = self.rule.features if self.rule else {}
        root_id = features.get("root_id")
        topic_param = features.get("topic_param", "topic")
        api_endpoint = features.get("api_endpoint", "/articleCommonController/lists.do")
        parse_topic_from_url = features.get("parse_topic_from_url", True)
        topic_override = features.get("topic_override") or features.get("fixed_topic")
        deptid_override = features.get("deptid_override") or features.get("org_id")
        
        def _parse_param(url_value, param_names):
            try:
                parsed = urlsplit(url_value)
                qs = parse_qs(parsed.query)
            except Exception:
                return None
            for name in param_names:
                if name in qs:
                    return qs.get(name)[0]
            return None

        # 获取 topic
        topic = None
        if topic_override:
            topic = str(topic_override).strip()
            self.log(f"  -> 使用规则强制 topic={topic}")
        else:
            source_url = start_url
            if not parse_topic_from_url and self.rule and self.rule.entry_url:
                source_url = self.rule.entry_url
                self.log("  -> 使用规则 entry_url 解析 topic")
            topic = _parse_param(source_url, [topic_param, "classId", "topic"])
            
        # 获取 deptid
        deptid = None
        if deptid_override:
            deptid = str(deptid_override).strip()
            self.log(f"  -> 使用规则强制 deptid={deptid}")
        else:
            deptid = _parse_param(start_url, ["deptid", "orgId", "orgid"])
            if not deptid and self.rule and self.rule.entry_url:
                deptid = _parse_param(self.rule.entry_url, ["deptid", "orgId", "orgid"])
               
        if not root_id:
            # 尝试从 features 获取默认值或报错
            self.log("  -> 错误: 未配置 root_id，无法进行 API 请求")
            return []

        # 构造 API URL
        try:
            parsed_url = urlsplit(start_url)
        except Exception:
            self.log("  -> 错误: 无法解析入口 URL")
            return []
        domain = f"{parsed_url.scheme}://{parsed_url.netloc}"
        api_url = f"{domain}{api_endpoint}"
        
        self.log(f"  -> API: {api_url}")
        self.log(f"  -> Params: topic={topic}, rdeptid={root_id}")
        
        all_tasks = []
        page = 1
        max_pages = 5
        if self.rule and self.rule.max_pages:
            max_pages = self.rule.max_pages
            
        while page <= max_pages:
            if self._should_stop():
                break
                
            self.log(f"  -> 正在请求第 {page} 页...")
            
            payload = {
                "page": page,
                "pagesize": 15,
                "rdeptid": root_id
            }
            if topic:
                payload["topic"] = topic
            if deptid:
                payload["deptid"] = deptid
            
            try:
                # 注意：这里可能需要 verify=False，因为之前探测发现证书问题
                # 使用 self._request 稍微复杂，因为它是 GET 且处理了 response
                # 直接使用 requests post
                import requests
                resp = requests.post(api_url, data=payload, headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "X-Requested-With": "XMLHttpRequest"
                }, verify=False, timeout=15)
                
                if resp.status_code != 200:
                    self.log(f"  -> API 请求失败: {resp.status_code}")
                    break
                    
                data = resp.json()
                # 兼容直接返回 list 或 value.list 的情况
                if "value" in data and isinstance(data["value"], dict):
                    data_list = data["value"].get("list", [])
                else:
                    data_list = data.get("list", [])
                
                if not data_list:
                    self.log("  -> 未获取到数据，停止翻页")
                    break
                    
                found_in_page = 0
                for item in data_list:
                    title = item.get("title", "").strip()
                    release_time = item.get("releaseTime", "") 
                    # 有些返回的是时间戳或格式化时间，需注意
                    # 淮安 API 返回如 "2024-01-01"
                    
                    # 检查年份
                    # 如果 target_year 是数字，且 release_time 包含该年份
                    # 或者 title 包含该年份
                    is_target = False
                    if str(target_year) in release_time:
                        is_target = True
                    elif str(target_year) in title:
                        is_target = True
                    
                    # 检查是否是年报
                    link = item.get("link", "") or item.get("path", "")
                    if not link:
                        continue
                    text_for_match = title
                    if isinstance(release_time, str) and release_time:
                        text_for_match = f"{title} {release_time}"
                    if is_target and self.is_report_url(link, text_for_match, str(target_year), strict=True):
                        # 处理相对路径
                        if not link.startswith("http"):
                            # 有些 link 是 /cmsweb/... 或 zwgk/...
                            # domain 已经包含 scheme
                            if link.startswith("/"):
                                full_link = f"{domain}{link}"
                            else:
                                full_link = f"{domain}/{link}"
                        else:
                            full_link = link
                            
                        # 创建任务
                        self.log(f"    [发现] {title} ({release_time})")
                        task = ReportTask(
                            report_title=title,
                            url=full_link,
                            year=release_time,
                            unit_name=item.get("orgname", "未知单位"),
                            source_type="pdf" if full_link.lower().endswith(".pdf") else "html"
                        )
                        if isinstance(release_time, str) and release_time:
                            task.pub_date = release_time.split(" ")[0].strip()
                             
                        self._emit_task(task)
                        all_tasks.append(task)
                        found_in_page += 1
                
                if found_in_page > 0:
                     self.log(f"    -> 本页找到 {found_in_page} 个报告")
                else:
                     self.log("    -> 本页未找到目标年份报告")
                     
                # 简单的停止策略：如果是非目标年份且时间明显早于目标年份，可以停止
                # 但 API 返回通常是按时间倒序
                # 检查最后一个元素的时间
                if data_list:
                    last_item = data_list[-1]
                    last_time = last_item.get("releaseTime", "")
                    # 如果 last_time (e.g. 2023-01-01) < target_year (e.g. 2024)
                    # 且我们要找 2024，那么可以停止
                    # 简单判断: date string start with year
                    try:
                        last_year_str = last_time[:4] # "2023"
                        if last_year_str.isdigit() and int(last_year_str) < int(target_year):
                            self.log(f"  -> 已达到更早年份 ({last_time})，停止翻页")
                            break
                    except:
                        pass
                
                page += 1
                self._sleep_random()
                
            except Exception as e:
                self.log(f"  -> API 请求异常: {e}")
                break
                
        return all_tasks


    def _crawl_shanghai_putuo_api(self, start_url, target_year):
        """
        上海普陀 API 专用抓取逻辑
        Endpoint: /front/api/data/affair
        Method: POST
        Payload: ids, pageNum, pageSize
        """
        self.log(f"  -> 进入上海普陀 API 抓取模式: {start_url}")
        
        features = self.rule.features if self.rule else {}
        api_endpoint = features.get("api_endpoint", "https://www.shpt.gov.cn/front/api/data/affair")
        api_ids = features.get("api_ids", ["1780"]) # Default to 'All'
        payload_template = features.get("api_payload_template", {}) or {}
        try:
            page_size = int(payload_template.get("pageSize", 15) or 15)
        except Exception:
            page_size = 15

        def _normalize_pub_date(value):
            if value is None:
                return ""
            if isinstance(value, (int, float)):
                ts = float(value)
            elif isinstance(value, str) and value.strip().isdigit():
                try:
                    ts = float(value.strip())
                except Exception:
                    return value.strip()
            else:
                return str(value).strip()

            if ts > 1e12:
                ts = ts / 1000.0
            try:
                return time.strftime("%Y-%m-%d", time.localtime(ts))
            except Exception:
                return str(value).strip()
        
        all_tasks = []
        seen_urls = set()
        
        for ch_id in api_ids:
            if self._should_stop(): break
            
            page = 1
            max_pages = self.rule.max_pages if self.rule else 5
            
            self.log(f"  -> 正在扫描分类 ID {ch_id} ...")
            
            while page <= max_pages:
                if self._should_stop(): break
                
                self.log(f"    ->请求第 {page} 页...")
                
                payload = dict(payload_template)
                payload.update({
                    "channelList": [str(ch_id)],
                    "pageNo": page,
                    "pageSize": page_size
                })
                
                try:
                    import requests
                    resp = requests.post(api_endpoint, json=payload, headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
                        "Content-Type": "application/json",
                        "Accept": "application/json"
                    }, verify=False, timeout=15)
                    
                    if resp.status_code != 200:
                        self.log(f"    -> API 请求失败: {resp.status_code}")
                        break
                    
                    data = resp.json()
                    
                    # Response structure: { data: { list: [], totalPage: N, totalCount: M } }
                    inner_data = data.get("data", {})
                    data_list = inner_data.get("list", [])
                    total_page = inner_data.get("totalPage", 0)
                    
                    if not data_list:
                        self.log("    -> 本页无数据")
                        break
                        
                    found_in_page = 0
                    for item in data_list:
                        # item keys: title, url, display_date (maybe), publishDate?
                        title = item.get("title", "").strip()
                        url = item.get("url", "").strip()
                        
                        # Date handling
                        pub_date_raw = item.get("display_date") or item.get("displayDate") or item.get("publishDate") or item.get("createTime") or ""
                        pub_date = _normalize_pub_date(pub_date_raw)
                        # Try to find any key that looks like a date if above fail
                        if not pub_date:
                            for k, v in item.items():
                                if isinstance(v, str) and re.match(r"\d{4}-\d{2}-\d{2}", v):
                                    pub_date = v
                                    break
                        
                        # Year check
                        is_target = False
                        if str(target_year) in str(pub_date):
                            is_target = True
                        elif str(target_year) in title:
                            is_target = True
                            
                        if not is_target:
                            continue
                            
                        # Full URL handling
                        if url and not url.startswith("http"):
                             # Usually relative to root
                             if url.startswith("/"):
                                 url = f"https://www.shpt.gov.cn{url}"
                             else:
                                 url = f"https://www.shpt.gov.cn/zhengwu/{url}" # Fallback
                        
                        # Check report keywords in title
                        match_text = f"{title} {pub_date}".strip() if pub_date else title
                        if not self.is_report_url(url, match_text, str(target_year), strict=True):
                             continue
                             
                        task = ReportTask(
                            report_title=title,
                            url=url,
                            year=str(target_year),
                            unit_name="普陀区政府" if ch_id == "1781" else (
                                item.get("orgName")
                                or item.get("orgname")
                                or item.get("dispatch_agency")
                                or item.get("drafting_unit")
                                or "上海市普陀区"
                            ),
                            source_type="pdf" if url.lower().endswith(".pdf") else "html"
                        )
                        if pub_date:
                            task.pub_date = str(pub_date).split(" ")[0]
                            
                        if url and url not in seen_urls:
                            seen_urls.add(url)
                            self._emit_task(task)
                            all_tasks.append(task)
                            found_in_page += 1
                        
                    if found_in_page > 0:
                        self.log(f"    -> 本页发现 {found_in_page} 个报告")
                    
                    if page >= total_page:
                        break
                        
                    page += 1
                    self._sleep_random()
                    
                except Exception as e:
                    self.log(f"    -> API 异常: {e}")
                    break
                    
        return all_tasks

    def _crawl_shanghai_huangpu_browser_nav(self, start_url, target_year):
        """黄浦区专用：在同一浏览器会话中逐个进入部门页，查找目标年份年报。"""
        self.log(f"  -> 进入上海黄浦浏览器导航抓取模式: {start_url}")

        target_year_str = str(target_year)
        features = self.rule.features if self.rule else {}
        try:
            dept_max_pages = int(features.get("dept_max_pages", 1) or 1)
        except Exception:
            dept_max_pages = 1

        def _new_task(unit_name, title, url, pub_date=""):
            task = ReportTask(
                unit_name=unit_name,
                report_title=title,
                url=url,
                year=target_year_str,
                source_type="pdf" if url.lower().endswith(".pdf") else "html",
            )
            if pub_date:
                task.pub_date = str(pub_date).split(" ")[0]
            return task

        def _collect_tasks_from_soup(soup, base_url, unit_name, seen_urls):
            def _date_context_for_link(a):
                texts = []

                def _append_text(node):
                    if not node:
                        return
                    try:
                        text = node.get_text(" ", strip=True)
                    except Exception:
                        text = str(node).strip()
                    if text and text not in texts:
                        texts.append(text)

                _append_text(a.parent)
                try:
                    for sibling in list(a.next_siblings)[:6]:
                        _append_text(sibling)
                        if self._norm_date(" ".join(texts)):
                            break
                except Exception:
                    pass

                try:
                    for parent in [a.parent] + list(a.parents):
                        if not parent or getattr(parent, "name", None) in ("body", "html"):
                            break
                        text = parent.get_text(" ", strip=True)
                        if text and len(text) <= 300:
                            _append_text(parent)
                        if self._norm_date(" ".join(texts)):
                            break
                except Exception:
                    pass

                return " ".join(texts)

            found_tasks = []
            for a in soup.find_all("a"):
                href = self._extract_link_href(a)
                if not href:
                    continue
                title = (a.get_text(" ", strip=True) or a.get("title") or "").strip()
                if len(title) < 2:
                    continue
                parent_text = ""
                try:
                    if a.parent:
                        parent_text = a.parent.get_text(" ", strip=True)
                except Exception:
                    parent_text = ""
                match_text = title
                if not self.is_report_url(href, match_text, target_year_str, strict=True):
                    short_context = ""
                    try:
                        for parent in [a.parent] + list(a.parents):
                            if not parent or getattr(parent, "name", None) in ("body", "html"):
                                break
                            txt = parent.get_text(" ", strip=True)
                            if 2 <= len(txt) <= 180:
                                short_context = txt
                                break
                    except Exception:
                        short_context = parent_text if len(parent_text) <= 180 else ""

                    if short_context and self.is_report_url(href, short_context, target_year_str, strict=True):
                        match_text = short_context
                    else:
                        continue
                full_url = urljoin(base_url, href)
                if full_url in seen_urls:
                    continue
                pub_date = self._norm_date(_date_context_for_link(a) or parent_text or match_text)
                found_tasks.append(_new_task(unit_name, match_text, full_url, pub_date=pub_date))
            return found_tasks

        def _collect_menu_links_from_soup(soup, base_url):
            menu_links = []
            seen = set()
            for a in soup.find_all("a"):
                href = self._extract_link_href(a)
                if not href:
                    continue
                text = (a.get_text(" ", strip=True) or "").strip()
                if not text:
                    continue
                normalized = text.replace(" ", "")
                is_year_switch = normalized in (target_year_str, f"{target_year_str}年")
                is_menu = self.is_annual_report_menu(text, target_year_str) or self.is_category_url(href, text)
                if not is_year_switch and not is_menu:
                    continue
                full_url = urljoin(base_url, href)
                if full_url in seen or full_url == base_url:
                    continue
                seen.add(full_url)
                menu_links.append((text, full_url))
            return menu_links

        def _cache_and_emit_tasks(page_tasks, label):
            if not page_tasks:
                return []

            prepared = []
            prefetch_detail = bool(features.get("prefetch_detail_html", True))
            emit_cached = bool(features.get("emit_cached_tasks_during_scan", True))

            for task in page_tasks:
                if prefetch_detail and not getattr(task, "cached_html_text", None):
                    detail_html, detail_base_url = _load_html(
                        task.url,
                        f"detail-{label}",
                        expect_year=target_year_str,
                    )
                    if detail_html:
                        task.cached_html_text = detail_html
                        task.cached_base_url = detail_base_url or task.url

                if emit_cached and getattr(task, "cached_html_text", None):
                    self._emit_task(task)
                    task._emitted = True

                prepared.append(task)

            return prepared

        def _extract_huangpu_department_links(soup, base_url):
            section_titles = features.get("section_titles") or ["部门街道政府信息公开年度报告"]
            section_containers = []
            dept_links = []

            try:
                title_regex = re.compile("|".join(re.escape(t) for t in section_titles))
            except Exception:
                title_regex = None

            if title_regex:
                for tag in soup.find_all(string=title_regex):
                    parent = tag.find_parent()
                    if not parent:
                        continue
                    if parent.name == "a" or parent.find_parent("a"):
                        continue
                    container = parent.find_parent(["div", "section", "table", "tbody", "ul"])
                    if container and container not in section_containers:
                        section_containers.append(container)

            def _append_from_container(container):
                for a in container.find_all("a"):
                    txt = (a.get_text(" ", strip=True) or "").strip()
                    href = self._extract_link_href(a)
                    if not href or len(txt) < 2:
                        continue
                    full_url = urljoin(base_url, href)
                    if not self._rule_accepts_entry_link(txt, full_url):
                        continue
                    if not any(existing[1] == full_url for existing in dept_links):
                        dept_links.append((txt, full_url))

            for container in section_containers:
                _append_from_container(container)

            if not dept_links:
                for a in soup.find_all("a"):
                    txt = (a.get_text(" ", strip=True) or "").strip()
                    href = self._extract_link_href(a)
                    if not href or len(txt) < 2:
                        continue
                    full_url = urljoin(base_url, href)
                    if not self._rule_accepts_entry_link(txt, full_url):
                        continue
                    if not any(existing[1] == full_url for existing in dept_links):
                        dept_links.append((txt, full_url))

            return dept_links

        try:
            old_env = {}
            try:
                local_appdata = os.environ.get("LOCALAPPDATA") or ""
                base = local_appdata.strip() or os.path.expanduser("~")
                temp_root = os.path.join(base, "GovReportCollector", "playwright_tmp")
                os.makedirs(temp_root, exist_ok=True)
                for k in ["TMP", "TEMP", "TMPDIR"]:
                    old_env[k] = os.environ.get(k)
                    os.environ[k] = temp_root
            except Exception:
                pass

            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                def _create_browser_session(headless=True):
                    launch_kwargs = {
                        "headless": headless,
                        "args": [
                            "--disable-blink-features=AutomationControlled",
                            "--disable-http2",
                        ],
                    }
                    browser_obj = None
                    launch_errors = []
                    for channel_name in ("chrome", "msedge", None):
                        try:
                            if channel_name:
                                browser_obj = p.chromium.launch(channel=channel_name, **launch_kwargs)
                            else:
                                browser_obj = p.chromium.launch(**launch_kwargs)
                            break
                        except Exception as launch_err:
                            launch_errors.append(f"{channel_name or 'chromium'}: {launch_err}")
                    if not browser_obj:
                        raise RuntimeError(" ; ".join(launch_errors) or "浏览器启动失败")

                    context_obj = browser_obj.new_context(
                        user_agent=self._browser_user_agent,
                        viewport={"width": 1920, "height": 1080},
                        ignore_https_errors=True,
                        locale="zh-CN",
                        timezone_id="Asia/Shanghai",
                        accept_downloads=True,
                    )
                    context_obj.set_extra_http_headers({
                        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    })
                    context_obj.add_init_script("""
                        Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
                        Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en-US', 'en']});
                        Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
                        window.chrome = window.chrome || { runtime: {} };
                    """)
                    self._restore_browser_cookies_to_context(context_obj, start_url)
                    return browser_obj, context_obj, context_obj.new_page()

                browser, context, page = _create_browser_session(headless=True)
                try:
                    self._warmup_shhuangpu_browser_session(page, context, start_url, label="黄浦站点预热")
                except Exception as warm_err:
                    self.log(f"  [WARN] 黄浦站点预热失败: {warm_err}")

                def _load_html(target_url, label, expect_year=None):
                    html = ""
                    body_text = ""
                    origin_warmed = False
                    for attempt in range(3):
                        try:
                            page.goto(target_url, wait_until="domcontentloaded", timeout=40000)
                        except Exception as nav_err:
                            self.log(f"  [WARN] 打开页面异常 ({label}): {nav_err}")
                        for wait_ms in (1500, 2500, 4000, 6000):
                            try:
                                page.wait_for_timeout(wait_ms)
                            except Exception:
                                pass
                            try:
                                page.wait_for_load_state("networkidle", timeout=3000)
                            except Exception:
                                pass
                            try:
                                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                            except Exception:
                                pass
                            try:
                                html = page.content()
                            except Exception:
                                html = ""
                            try:
                                body_text = page.locator("body").inner_text(timeout=1000) or ""
                            except Exception:
                                body_text = ""
                            try:
                                link_count = page.locator("a").count()
                            except Exception:
                                link_count = 0
                            is_error = self._looks_like_browser_error_content(page.url, html, body_text)
                            is_waf = self._looks_like_waf_challenge_html(html, body_text)
                            self._sync_browser_cookies_from_context(context)
                            self.log(
                                f"  -> 浏览器加载[{label}#{attempt+1}]: "
                                f"url={page.url}, html={len(html)}, text={len(body_text.strip())}, links={link_count}, "
                                f"waf={is_waf}, cookies={len(getattr(self, '_browser_cookies', []) or [])}"
                            )
                            if is_error:
                                self.log("  -> 当前是浏览器错误页，不视为有效站点内容")
                                break
                            if is_waf:
                                self.log("  -> 当前仍是 WAF 挑战页，继续等待/重试")
                                break
                            if link_count > 0 and (len(html) > 500 or len(body_text.strip()) > 80):
                                return html, page.url
                            if expect_year and expect_year in body_text:
                                return html, page.url
                        if self._looks_like_browser_error_content(page.url, html, body_text) or self._looks_like_waf_challenge_html(html, body_text):
                            if not origin_warmed:
                                origin_warmed = True
                                try:
                                    self._warmup_shhuangpu_browser_session(page, context, target_url, label=f"{label} 站点预热")
                                except Exception as warm_err:
                                    self.log(f"  [WARN] 黄浦重试预热失败: {warm_err}")
                            else:
                                self.log(f"  -> 页面仍未脱离错误页/WAF 页，准备继续重试: {label}")
                        self.log(f"  -> 页面内容较短，准备在当前会话中重试: {label}")
                    if self._looks_like_browser_error_content(page.url, html, body_text):
                        return "", target_url
                    if self._looks_like_waf_challenge_html(html, body_text):
                        return "", target_url
                    return html, page.url or target_url

                root_html, root_base_url = _load_html(start_url, "huangpu-root", expect_year=target_year_str)
                if not root_html:
                    self.log("  -> 无头模式未进入黄浦站点，切换可见浏览器重试一次...")
                    try:
                        browser.close()
                    except Exception:
                        pass
                    browser, context, page = _create_browser_session(headless=False)
                    try:
                        self._warmup_shhuangpu_browser_session(page, context, start_url, label="黄浦可见浏览器预热")
                    except Exception as warm_err:
                        self.log(f"  [WARN] 黄浦可见浏览器预热失败: {warm_err}")
                    root_html, root_base_url = _load_html(start_url, "huangpu-root-headed", expect_year=target_year_str)
                    if not root_html:
                        browser.close()
                        return []

                root_soup = BeautifulSoup(root_html, "html.parser")
                all_tasks = []
                seen_task_urls = set()
                root_tasks = []

                root_unit_name = str(features.get("root_unit_name") or "").strip()
                if not root_unit_name:
                    root_unit_name = self.rule.name if self.rule else "黄浦区"

                if bool(features.get("collect_root_reports", True)):
                    root_tasks = _collect_tasks_from_soup(root_soup, root_base_url, root_unit_name, seen_task_urls)
                    new_root_tasks = []
                    for task in root_tasks:
                        if task.url in seen_task_urls:
                            continue
                        seen_task_urls.add(task.url)
                        all_tasks.append(task)
                        new_root_tasks.append(task)
                    root_tasks = new_root_tasks
                    if root_tasks:
                        self.log(f"  -> 黄浦汇总页找到 {len(root_tasks)} 个 {target_year_str} 年区本级报告")

                dept_links = _extract_huangpu_department_links(root_soup, root_base_url)
                if dept_links:
                    progress_entries = []
                    if root_tasks:
                        progress_entries.append((root_unit_name, start_url, len(root_tasks)))
                    progress_entries.extend(dept_links)
                    self._emit_entries(progress_entries)
                    self.log(f"  -> 黄浦专用模式识别到 {len(dept_links)} 个部门入口")
                else:
                    self.log("  -> 黄浦专用模式未识别到部门入口")
                    browser.close()
                    return all_tasks

                if root_tasks:
                    self._emit_entry_start(root_unit_name, start_url, 0, len(dept_links) + 1)
                    _cache_and_emit_tasks(root_tasks, root_unit_name)
                    self._emit_entry_done(root_unit_name, len(root_tasks))

                for i, (dept_name, dept_url) in enumerate(dept_links):
                    if self._should_stop():
                        break
                    if self._check_skip_requested():
                        self._consume_skip_current()
                        continue

                    unit_name = self.clean_unit_name(dept_name)
                    self._emit_entry_start(dept_name, dept_url, i + 1, len(dept_links))
                    self.log(f"正在扫描部门: {unit_name} -> {dept_url}")

                    before_count = len(all_tasks)
                    dept_html, dept_base_url = _load_html(dept_url, f"dept-{unit_name}", expect_year=target_year_str)
                    dept_soup = BeautifulSoup(dept_html or "", "html.parser")

                    page_tasks = _collect_tasks_from_soup(dept_soup, dept_base_url, unit_name, seen_task_urls)

                    if not page_tasks:
                        menu_links = _collect_menu_links_from_soup(dept_soup, dept_base_url)
                        if menu_links:
                            self.log(f"  -> {unit_name} 发现 {len(menu_links)} 个年份/年报入口，继续深一层扫描")
                        for menu_text, menu_url in menu_links:
                            menu_html, menu_base_url = _load_html(menu_url, f"{unit_name}-{menu_text}", expect_year=target_year_str)
                            menu_soup = BeautifulSoup(menu_html or "", "html.parser")
                            page_tasks = _collect_tasks_from_soup(menu_soup, menu_base_url, unit_name, seen_task_urls)
                            if page_tasks:
                                break

                    new_page_tasks = []
                    for task in page_tasks:
                        if task.url in seen_task_urls:
                            continue
                        seen_task_urls.add(task.url)
                        all_tasks.append(task)
                        new_page_tasks.append(task)
                    page_tasks = new_page_tasks

                    found_count = len(all_tasks) - before_count
                    if page_tasks:
                        _cache_and_emit_tasks(page_tasks, unit_name)
                    self._emit_entry_done(dept_name, found_count or 0)
                    if found_count > 0:
                        self.log(f"  -> {unit_name} 找到 {found_count} 个 {target_year_str} 年报告")
                    else:
                        self.log(f"  -> {unit_name} 未找到 {target_year_str} 年报告")

                self._sync_browser_cookies_from_context(context)
                browser.close()
                return all_tasks

        except Exception as e:
            self.log(f"  -> 黄浦专用浏览器模式失败: {e}")
            return []
        finally:
            try:
                for k, v in old_env.items():
                    if v is None:
                        if k in os.environ:
                            del os.environ[k]
                    else:
                        os.environ[k] = v
            except Exception:
                pass
