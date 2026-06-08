import os
import re
import time
import json
import hashlib
import base64
import io
import requests
from bs4 import BeautifulSoup
from PIL import Image

try:
    from openai import OpenAI
    HAS_OPENAI_LIB = True
except ImportError:
    HAS_OPENAI_LIB = False

# Import Config to get dynamic API KEY
import sys
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import cfg

AI_BASE_URL = 'https://api-inference.modelscope.cn/v1'
OPENAI_COMPATIBLE_BASE_URL = 'https://api.openai.com/v1'
# 模型名称从配置动态读取，此处仅作后备默认值
DEFAULT_MODEL_NAME = 'Qwen/Qwen2.5-VL-7B-Instruct'
DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

# ----------------- Core Logic from v4.1 -----------------

def safe_filename(name: str, max_len: int = 120) -> str:
    name = (name or "").strip()
    if not name: return "report"
    name = re.sub(r"[\\/:*?\"<>|\r\n\t]", "", name)
    name = re.sub(r"\s+", "_", name).strip()
    return name[:max_len].rstrip()

def guess_title(html: str) -> str:
    try:
        soup = BeautifulSoup(html, "html.parser")
        meta = soup.find("meta", attrs={"name": "ArticleTitle"})
        if meta and meta.get("content"): return meta["content"].strip()
        h1 = soup.find("h1")
        if h1: return h1.get_text(strip=True)
    except: pass
    return "report"

def fetch_html(url: str) -> str:
    headers = {"User-Agent": DEFAULT_UA}
    r = requests.get(url, headers=headers, timeout=25)
    r.encoding = r.apparent_encoding 
    r.raise_for_status()
    return r.text

def download_image_bytes(url: str, referer: str) -> bytes:
    headers = {"User-Agent": DEFAULT_UA, "Referer": referer}
    r = requests.get(url, headers=headers, stream=True, timeout=30)
    r.raise_for_status()
    # 立即读取所有内容
    return r.content

def pil_to_base64(img: Image.Image) -> str:
    img_buffer = io.BytesIO()
    if img.mode in ("RGBA", "P"):
        img = img.convert("RGB")
    img.save(img_buffer, format='JPEG', quality=95)
    return base64.b64encode(img_buffer.getvalue()).decode('utf-8')

def build_vision_prompt(page_index=None, page_count=None) -> str:
    """
    构建针对政府年报表格优化的OCR Prompt
    解决复杂表格结构（多层表头、合并单元格）的识别问题
    """
    page_hint = ""
    if page_index is not None:
        page_hint = f"\n当前图片是 Page {page_index}"
        if page_count is not None:
            page_hint += f" / {page_count}"
        page_hint += "。请只输出这一页可见内容的 Markdown。"

    return f"""你是政府年报数据录入员，只输出识别结果，不要输出任何解释、注释、示例或代码块。{page_hint}

## 输出通用规则
- 严格按图片中的原始阅读顺序输出内容，禁止重排。
- 不要把任意表格移动到文档末尾；表格必须出现在它原本出现的位置附近。
- 保持原文段落和标题层级（如“一、总体情况”“（一）主动公开”）。
- 表格必须是 Markdown，且每行都以“|”开头并以“|”结尾。
- 表头下方必须有分隔行（如：|---|---|）。
- 表格前后留空行，不要把表格插入到句子中间。
- 禁止输出字面量转义字符：\\n、\\t、\\r；要输出真实换行。

## 表格锚点规则（必须）
- 识别到表二、表三、表四时，输出对应标题：
## 表二：主动公开政府信息情况
## 表三：收到和处理政府信息公开申请情况
## 表四：政府信息公开行政复议、行政诉讼情况
- 同一份连续内容中，同名“## 表X”标题最多输出 1 次。
- 如果是续表且没有新标题，不要重复输出“## 表X”标题。

## 表二规则
- 若出现“第二十条第（一/五/六/八）项”，先输出该小标题（### ...），再输出该小表。
- 不要把“第二十条第（...）项”当作数据行。

## 表三规则（关键）
- 列名固定为：| 项目 | 自然人 | 商业企业 | 科研机构 | 社会公益 | 法律服务机构 | 其他 | 总计 |
- 以下是分段标题，不是数据行，禁止放入表格数据：
  （一）予以公开、（二）部分公开、（三）不予公开、（四）无法提供、（五）不予处理、（六）其他、（七）总计、四、结转下年度继续办理。
- 续表场景中：如果当前图片没有表头，只输出数据行；不要重复输出“## 表三”和表头。

## 表四规则（必须拆分）
- 不要输出一个大表，必须拆成三个小表：
### 行政复议
### 行政诉讼（未经复议直接起诉）
### 行政诉讼（复议后起诉）
- 每个小表固定 5 列：结果维持、结果纠正、其他结果、尚未审结、总计。

## 空值规则
- 原始为空：保持空白（不要输出“空”或“-”）。
- 原始为 / 或 —：原样输出。
- 原始为 0：输出 0。

## 输出末尾规则
- 不要输出开场白或结束语。
- 数字必须准确，保持原样。"""


def get_configured_model_name() -> str:
    return os.environ.get("OPENAI_MODEL") or cfg.get("ai_model", DEFAULT_MODEL_NAME)


def _normalize_base_url(base_url: str) -> str:
    value = str(base_url or "").strip()
    if not value:
        return OPENAI_COMPATIBLE_BASE_URL
    if not re.match(r"^https?://", value, re.I):
        value = f"http://{value}"
    return value.rstrip("/")


def _is_openai_compatible_model(model_name: str) -> bool:
    lowered = str(model_name or "").lower()
    return lowered.startswith("gpt-") or lowered.startswith("o")


def _extract_text_from_responses(payload):
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            return payload
    if isinstance(payload, dict):
        if isinstance(payload.get("output_text"), str):
            return payload["output_text"]
        chunks = []
        for item in payload.get("output") or []:
            if not isinstance(item, dict):
                continue
            for content in item.get("content") or []:
                if isinstance(content, dict) and isinstance(content.get("text"), str):
                    chunks.append(content["text"])
        if chunks:
            return "\n".join(chunks)
    return json.dumps(payload, ensure_ascii=False)


def _extract_text_from_chat(payload):
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            return payload
    try:
        return payload["choices"][0]["message"]["content"]
    except Exception:
        return json.dumps(payload, ensure_ascii=False)


def _post_json(url, api_key, payload, timeout=120):
    response = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=timeout,
    )
    response.raise_for_status()
    try:
        return response.json()
    except Exception:
        return response.text


def _call_openai_compatible_vision(base_url, api_key, model_name, base64_image, prompt):
    data_url = f"data:image/jpeg;base64,{base64_image}"
    api_mode = str(os.environ.get("OPENAI_API_MODE") or cfg.get("openai_api_mode", "auto")).strip().lower()
    attempts = ["responses", "chat_completions"] if api_mode == "auto" else [api_mode]
    last_error = None

    for mode in attempts:
        try:
            if mode == "responses":
                payload = {
                    "model": model_name,
                    "input": [
                        {
                            "role": "system",
                            "content": "You are an OCR reviewer for Chinese government information disclosure annual reports. Return only Markdown.",
                        },
                        {
                            "role": "user",
                            "content": [
                                {"type": "input_text", "text": prompt},
                                {"type": "input_image", "image_url": data_url, "detail": "high"},
                            ],
                        },
                    ],
                    "temperature": 0,
                    "max_output_tokens": 4096,
                    "store": False,
                }
                return _extract_text_from_responses(_post_json(f"{base_url}/responses", api_key, payload))

            if mode == "chat_completions":
                payload = {
                    "model": model_name,
                    "messages": [
                        {
                            "role": "system",
                            "content": "You are an OCR reviewer for Chinese government information disclosure annual reports. Return only Markdown.",
                        },
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": prompt},
                                {
                                    "type": "image_url",
                                    "image_url": {"url": data_url, "detail": "high"},
                                },
                            ],
                        },
                    ],
                    "temperature": 0,
                    "max_tokens": 4096,
                }
                return _extract_text_from_chat(_post_json(f"{base_url}/chat/completions", api_key, payload))
        except Exception as exc:
            last_error = exc
            continue

    raise last_error or RuntimeError("OpenAI-compatible vision request failed")


def call_vision_llm(base64_image: str, page_index=None, page_count=None) -> str:
    if not HAS_OPENAI_LIB:
        return "[Error: Missing openai lib]"
    
    # 获取动态配置的 KEY
    ms_api_key = cfg.get("ms_api_key", "")
    google_api_key = cfg.get("google_api_key", "")
    openai_api_key = os.environ.get("OPENAI_API_KEY") or cfg.get("openai_api_key", "")
    
    # 确定当前使用的模型
    model_name = get_configured_model_name()
    
    # 判断是否为 Gemini 模型 / OpenAI-compatible 模型
    is_gemini = "gemini" in model_name.lower()
    is_openai_compatible = _is_openai_compatible_model(model_name)
    
    if is_gemini:
        current_key = google_api_key
        current_base_url = "https://generativelanguage.googleapis.com/v1beta/openai/"
    elif is_openai_compatible:
        current_key = openai_api_key
        current_base_url = _normalize_base_url(os.environ.get("OPENAI_BASE_URL") or cfg.get("openai_base_url", ""))
    else:
        current_key = ms_api_key
        current_base_url = AI_BASE_URL
    
    if not current_key:
        provider_name = "Google" if is_gemini else ("OpenAI-compatible" if is_openai_compatible else "ModelScope")
        return f"[Error: {provider_name} API Key not set]"

    try:
        max_retries = 10  # Increased from 3 to 10
        base_delay = 5
        # 每次 API 调用后的主动等待时间（秒），避免触发速率限制
        api_call_interval = 2
        
        # 使用优化后的Prompt
        vision_prompt = build_vision_prompt(page_index=page_index, page_count=page_count)
        
        for attempt in range(max_retries):
            try:
                if is_openai_compatible:
                    result = _call_openai_compatible_vision(
                        current_base_url,
                        current_key,
                        model_name,
                        base64_image,
                        vision_prompt,
                    )
                    time.sleep(api_call_interval)
                    return result

                client = OpenAI(base_url=current_base_url, api_key=current_key)
                request_payload = {
                    "model": model_name,
                    "messages": [{
                        "role": "user",
                        "content": [
                            {"type": "text", "text": vision_prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"}},
                        ],
                    }],
                    "stream": False,
                }

                response = client.chat.completions.create(**request_payload)
                result = response.choices[0].message.content
                # 成功调用后，主动等待一段时间，避免请求过于频繁
                time.sleep(api_call_interval)
                return result
            except Exception as e:
                err_str = str(e)
                # Check for 429 (Rate Limit) or 503 (Service Unavailable)
                if ("429" in err_str or "503" in err_str) and attempt < max_retries - 1:
                    wait_time = base_delay * (2 ** attempt) # Exponential backoff: 5, 10, 20, 40...
                    if wait_time > 60: wait_time = 60 # Cap at 60s
                    # print(f"AI API Rate Limit/Error (Attempt {attempt+1}/{max_retries}). Waiting {wait_time}s...")
                    time.sleep(wait_time)
                    continue
                if attempt == max_retries - 1:
                    raise e
    except Exception as e:
        return f"[AI Error: {e}]"


def ocr_pil_image_to_markdown(img: Image.Image, page_index=None, page_count=None) -> str:
    return call_vision_llm(
        pil_to_base64(img),
        page_index=page_index,
        page_count=page_count,
    )


def _is_md_table_line(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and s.endswith("|") and s.count("|") >= 2


def _split_md_row(line: str) -> list:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _is_separator_row(cells: list) -> bool:
    if not cells:
        return False
    return all(re.fullmatch(r"[-:\s]+", c or "") for c in cells)


def _block_has_data(block_lines: list) -> bool:
    for line in block_lines:
        if _is_md_table_line(line):
            cells = _split_md_row(line)
            if _is_separator_row(cells):
                continue
            if any(c.strip() for c in cells):
                return True
    return False


def _extract_table_blocks(lines: list, start_re: re.Pattern) -> list:
    blocks = []
    i = 0
    while i < len(lines):
        if start_re.match(lines[i].strip()):
            start = i
            block = [lines[i]]
            i += 1
            while i < len(lines):
                line = lines[i]
                stripped = line.strip()
                if start_re.match(stripped) and i != start:
                    break
                if stripped.startswith("## ") and not start_re.match(stripped):
                    break
                if stripped == "" or stripped.startswith("|") or stripped.startswith("###"):
                    block.append(line)
                    i += 1
                    continue
                break
            end = i
            blocks.append((start, end, block))
            continue
        i += 1
    return blocks


def _remove_blocks(lines: list, blocks: list) -> list:
    remove = set()
    for start, end, _ in blocks:
        remove.update(range(start, end))
    return [line for idx, line in enumerate(lines) if idx not in remove]


def _normalize_table3(blocks: list) -> list:
    header = ["项目", "自然人", "商业企业", "科研机构", "社会公益", "法律服务机构", "其他", "总计"]
    data_rows = []
    for _, __, block in blocks:
        for line in block:
            if not _is_md_table_line(line):
                continue
            cells = _split_md_row(line)
            if _is_separator_row(cells):
                continue
            if any("自然人" in c for c in cells) and any("总计" in c for c in cells):
                continue
            if all(c.strip() == "" for c in cells):
                continue
            if len(cells) < len(header):
                cells = cells + [""] * (len(header) - len(cells))
            elif len(cells) > len(header):
                cells = cells[: len(header)]
            if data_rows and data_rows[-1] == cells:
                continue
            data_rows.append(cells)

    if not data_rows:
        return []

    out = ["## 表三：收到和处理政府信息公开申请情况"]
    out.append("| " + " | ".join(header) + " |")
    out.append("|" + "|".join(["---"] * len(header)) + "|")
    for row in data_rows:
        out.append("| " + " | ".join(row) + " |")
    return out


def _merge_table_blocks(blocks: list, heading: str) -> list:
    if not blocks:
        return []
    merged = [heading]
    first = True
    for _, __, block in blocks:
        for line in block:
            stripped = line.strip()
            if stripped.startswith("## "):
                if first:
                    first = False
                continue
            if stripped == "" and (not merged or merged[-1].strip() == ""):
                continue
            merged.append(line)
        first = False
    return merged


def _find_section_index(lines: list, keywords: list) -> int:
    for i, line in enumerate(lines):
        for kw in keywords:
            if kw in line:
                return i
    return -1


def _insert_block(lines: list, index: int, block: list) -> list:
    if not block:
        return lines
    insert_at = index + 1 if index >= 0 else len(lines)
    if insert_at > 0 and lines[insert_at - 1].strip() != "":
        block = [""] + block
    if insert_at < len(lines) and lines[insert_at].strip() != "":
        block = block + [""]
    return lines[:insert_at] + block + lines[insert_at:]


def _replace_blocks_preserve_position(lines: list, blocks: list, replacement: list) -> list:
    if not blocks or not replacement:
        return lines

    first_start = min(start for start, _, _ in blocks)
    remove = set()
    for start, end, _ in blocks:
        remove.update(range(start, end))

    kept = [line for idx, line in enumerate(lines) if idx not in remove]
    removed_before = sum(1 for idx in remove if idx < first_start)
    insert_at = max(0, first_start - removed_before)

    out_block = replacement[:]
    if insert_at > 0 and kept[insert_at - 1].strip() != "":
        out_block = [""] + out_block
    if insert_at < len(kept) and kept[insert_at].strip() != "":
        out_block = out_block + [""]

    return kept[:insert_at] + out_block + kept[insert_at:]


def _is_page_number_line(line: str) -> bool:
    s = (line or "").strip()
    if not s:
        return False

    compact = re.sub(r"\s+", "", s)
    patterns = [
        r"^[-—_]*\d{1,3}[-—_]*$",                 # -2- / 2 / — 9 —
        r"^第\d{1,3}页(\/共?\d{1,3}页?)?$",        # 第2页 / 第2页/共9页
        r"^\d{1,3}\/\d{1,3}$",                    # 2/9
        r"^共\d{1,3}页第\d{1,3}页$",               # 共9页第2页
        r"^页码[:：]?\d{1,3}(\/\d{1,3})?$",        # 页码:2 / 页码2/9
    ]
    return any(re.fullmatch(p, compact) for p in patterns)


def _drop_orphan_md_table_headers(lines: list) -> list:
    """
    Drop markdown header+separator pairs that have no following data rows.
    """
    out = []
    i = 0
    n = len(lines)
    while i < n:
        if i + 1 < n and _is_md_table_line(lines[i]) and _is_md_table_line(lines[i + 1]):
            sep_cells = _split_md_row(lines[i + 1])
            if _is_separator_row(sep_cells):
                j = i + 2
                while j < n and lines[j].strip() == "":
                    j += 1
                has_data_row = (
                    j < n
                    and _is_md_table_line(lines[j])
                    and not _is_separator_row(_split_md_row(lines[j]))
                )
                if not has_data_row:
                    i += 2
                    while i < n and lines[i].strip() == "":
                        i += 1
                    continue
        out.append(lines[i])
        i += 1
    return out


def normalize_ocr_output(text: str) -> str:
    text = text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "    ")
    lines = text.splitlines()

    table2_re = re.compile(r"^##\s*表二")
    table3_re = re.compile(r"^##\s*表三")
    table4_re = re.compile(r"^##\s*表四")

    # Re-extract after each replacement so block indexes always match current lines.
    table2_blocks = _extract_table_blocks(lines, table2_re)
    table2_clean = [b for b in table2_blocks if _block_has_data(b[2])]
    table2_block = _merge_table_blocks(table2_clean, "## 表二：主动公开政府信息情况")
    lines = _replace_blocks_preserve_position(lines, table2_blocks, table2_block)

    table3_blocks = _extract_table_blocks(lines, table3_re)
    table3_block = _normalize_table3(table3_blocks)
    lines = _replace_blocks_preserve_position(lines, table3_blocks, table3_block)

    table4_blocks = _extract_table_blocks(lines, table4_re)
    table4_clean = [b for b in table4_blocks if _block_has_data(b[2])]
    table4_block = _merge_table_blocks(table4_clean, "## 表四：政府信息公开行政复议、行政诉讼情况")
    lines = _replace_blocks_preserve_position(lines, table4_blocks, table4_block)

    cleaned_lines = []
    for line in lines:
        if _is_md_table_line(line):
            cleaned_lines.append(line)
            continue
        if _is_page_number_line(line):
            continue
        cleaned_lines.append(line)
    lines = cleaned_lines
    lines = _drop_orphan_md_table_headers(lines)

    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out + "\n"
# ----------------- Extraction -----------------

def extract_segments(html: str, base_url: str):
    """
    提取页面段落：{'type': 'text'|'img', 'data': ...}
    核心逻辑复用自 v4.1 core.py
    """
    soup = BeautifulSoup(html, "html.parser")
    # 查找常见容器
    container = None
    for sel in [dict(id="zoomcon"), dict(class_=re.compile(r"article-content|content|TRS_Editor|ucapcontent"))]:
        val = soup.find(**sel) if "name" not in sel else soup.find(sel["name"])
        if val:
            container = val
            break
    if not container:
        container = soup.body or soup

    for bad in container.find_all(["script", "style"]):
        bad.decompose()

    segments = []
    buf = []

    def flush_text():
        t = "\n".join(buf).strip()
        if t: segments.append({"type": "text", "text": t})
        buf.clear()

    from bs4 import NavigableString, Tag
    block_tags = {"p", "div", "section", "h1", "h2", "h3", "h4", "li", "tr"}

    for el in container.descendants:
        if isinstance(el, Tag):
            if el.name == "img":
                flush_text()
                src = el.get("src") or el.get("data-src") or ""
                if src and not src.startswith("data:"):
                    segments.append({
                        "type": "img", 
                        "url": requests.compat.urljoin(base_url, src),
                        "width": el.get("width"),
                        "height": el.get("height"),
                        "alt": el.get("alt", "")
                    })
            elif el.name == "br" or el.name in block_tags:
                buf.append("\n")
        elif isinstance(el, NavigableString):
            s = str(el).strip()
            if s: buf.append(s)
    
    flush_text()
    return segments

# ----------------- Main Processor -----------------

def process_url_to_txt(url: str, output_path: str, log_func=print) -> bool:
    """
    抓取 -> 解析 -> OCR -> 生成文本文件（.txt / .md）
    return: Success (bool)
    """
    try:
        log_func(f"正在抓取 HTML: {url}")
        html = fetch_html(url)
        
        # 纯内容列表（不再添加 URL 头部）
        file_content = []
        has_content = False
        
        segments = extract_segments(html, url)
        
        # Scenario 3 Support:
        # 检查是否是"包装页"（Wrapper Page）：正文极短，但包含附件下载链接
        total_text_len = sum(len(s["text"]) for s in segments if s["type"] == "text")
        
        # 提取页面中所有可能是附件的链接
        soup = BeautifulSoup(html, "html.parser")
        attachments = []
        for a in soup.find_all("a"):
            href = a.get("href")
            txt = a.get_text(strip=True)
            if href and href.lower().endswith(('.pdf', '.doc', '.docx')):
                full_href = requests.compat.urljoin(url, href)
                attachments.append((txt, full_href))
        
        # 附件信息仍然保留，因为这对用户有用
        if attachments:
            has_content = True
            file_content.append("【检测到附件下载链接】：")
            for name, link in attachments:
                file_content.append(f"- {name}: {link}")
            file_content.append("")
            
            # 如果正文内容很少 (< 200 字)，且有附件，很可能正文就在附件里
            if total_text_len < 200:
                file_content.append("注意：页面正文较短，请重点查看上述附件内容。")
                file_content.append("")

        log_func(f"解析到 {len(segments)} 个片段 (文本长度: {total_text_len}, 附件: {len(attachments)})")

        for idx, seg in enumerate(segments):
            if seg["type"] == "text":
                file_content.append(seg["text"])
                file_content.append("")
                has_content = True
            elif seg["type"] == "img":
                img_url = seg["url"]
                log_func(f"处理图片 {idx+1}: {img_url}")
                # 不再输出 ![Image](url) 标记
                
                # 下载图片
                try:
                    img_bytes = download_image_bytes(img_url, url)
                    pil_img = Image.open(io.BytesIO(img_bytes))
                    pil_img.load()
                    
                    # 简单判断是否需要 OCR (太小的图跳过)
                    w, h = pil_img.size
                    if w > 100 and h > 50:
                        ocr_res = call_vision_llm(pil_to_base64(pil_img))
                        # OCR output (no extra markers)
                        if ocr_res and not ocr_res.startswith("["):
                            file_content.append(ocr_res)
                            file_content.append("")
                            has_content = True
                        elif ocr_res:
                            log_func(f"OCR failed: {ocr_res}")
                            file_content.append(f"[OCR failed] {ocr_res}")
                            file_content.append("")
                            has_content = True
                except Exception as e:
                    log_func(f"图片处理失败: {e}")
                    # 不输出错误信息到文件
        
        # 保存
        if not has_content:
            file_content.append("[NO TEXT] Possible reasons: invalid API key / model unavailable / rate limited / images too small / empty page.")
        final_text = normalize_ocr_output("\n".join(file_content))
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(final_text)

        output_name = "Markdown" if str(output_path).lower().endswith(".md") else "TXT"
        log_func(f"{output_name} 生成完毕: {output_path}")
        return True

    except Exception as e:
        log_func(f"处理失败: {e}")
        return False










