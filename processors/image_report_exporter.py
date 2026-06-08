import hashlib
import io
import json
import os
import re
from datetime import datetime
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from PIL import Image

from processors.ai_ocr import (
    get_configured_model_name,
    normalize_ocr_output,
    ocr_pil_image_to_markdown,
)


DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

ANNUAL_KEYWORDS = (
    "xxgknb",
    "gknb",
    "ndbg",
    "政府信息公开工作年度报告",
    "政府信息公开年度报告",
    "政府信息公开年报",
    "信息公开年报",
)

NOISE_IMAGE_HINTS = (
    "logo",
    "icon",
    "weixin",
    "wechat",
    "weibo",
    "qrcode",
    "qr",
    "ewm",
    "share",
    "print",
    "close",
    "home",
    "nav",
    "footer",
    "header",
    "banner",
    "spacer",
    "blank",
)

CONTENT_IMAGE_HINTS = (
    "xxgk",
    "gknb",
    "ndbg",
    "upload",
    "uploads",
    "uploadfile",
    "images",
    "content",
    "article",
)

LONG_IMAGE_ASPECT_RATIO = 3.2
LONG_IMAGE_MIN_HEIGHT = 2200
LONG_IMAGE_TARGET_TILE_HEIGHT = 2200
LONG_IMAGE_MAX_TILE_HEIGHT = 3600
LONG_IMAGE_MIN_TILE_HEIGHT = 900
LONG_IMAGE_WHITE_BAND_MIN_HEIGHT = 35
LONG_IMAGE_WHITE_BAND_THRESHOLD = 248
LONG_IMAGE_SPLIT_MARGIN = 18


def sanitize_filename(value, max_len=160):
    safe = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(value or "").strip())
    safe = re.sub(r"\s+", "", safe).strip(" ._")
    return (safe or "report")[:max_len].rstrip(" ._")


def choose_article_container(soup):
    selectors = [
        {"id": "zoomcon"},
        {"id": "zoom"},
        {"id": "article"},
        {"id": "content"},
        {"class_": re.compile(r"article-content|article|content|TRS_Editor|ucapcontent|zoomcon|zwgk", re.I)},
    ]
    for selector in selectors:
        node = soup.find(**selector)
        if node:
            return node
    return soup.body or soup


def extract_title(soup, fallback=""):
    candidates = []
    for attrs in ({"name": "ArticleTitle"}, {"property": "og:title"}):
        meta = soup.find("meta", attrs=attrs)
        if meta and meta.get("content"):
            candidates.append(meta.get("content"))
    for tag_name in ("h1", "h2"):
        tag = soup.find(tag_name)
        if tag:
            candidates.append(tag.get_text(" ", strip=True))
    if soup.title and soup.title.string:
        candidates.append(soup.title.string)
    if fallback:
        candidates.append(fallback)

    for raw in candidates:
        title = re.sub(r"\s+", "", str(raw or "").strip())
        title = re.sub(r"[-_—|｜].*$", "", title).strip()
        if title:
            return title
    return ""


def infer_year(*values):
    for value in values:
        match = re.search(r"(20\d{2})", str(value or ""))
        if match:
            return int(match.group(1))
    return None


def infer_region_and_unit(title, region_name="", unit_name=""):
    title = str(title or "").strip()
    region = str(region_name or "").strip()
    unit = str(unit_name or "").strip()

    prefix = ""
    match = re.match(r"^(.{2,30}?)(?:20\d{2})年", title)
    if match:
        prefix = match.group(1).strip()

    if not region and prefix:
        region_match = re.search(r"([\u4e00-\u9fff]{2,12}(?:省|市|区|县|镇|乡|街道|新区|开发区))", prefix)
        if region_match:
            region = region_match.group(1)

    if not unit:
        if prefix:
            if any(token in prefix for token in ("政府", "局", "委", "办", "中心", "镇", "乡", "街道")):
                unit = prefix
            elif region and prefix == region and region.endswith(("县", "区", "市")):
                unit = f"{region}人民政府"
            else:
                unit = prefix
        elif region and region.endswith(("县", "区", "市")):
            unit = f"{region}人民政府"

    return region, unit


def _parse_dim(value):
    if value is None:
        return None
    match = re.search(r"(\d+)", str(value))
    return int(match.group(1)) if match else None


def _parse_style_dim(style, key):
    match = re.search(rf"{key}\s*:\s*([0-9.]+)\s*(px|%)?", str(style or ""), re.I)
    if not match:
        return None, None
    try:
        return float(match.group(1)), (match.group(2) or "px")
    except Exception:
        return None, None


def _image_noise_score(img, src):
    hay = " ".join(
        [
            src,
            img.get("alt") or "",
            img.get("title") or "",
            " ".join(img.get("class") or []),
            img.get("id") or "",
        ]
    ).lower()
    return sum(1 for hint in NOISE_IMAGE_HINTS if hint in hay)


def _looks_like_content_image_tag(img, src):
    src_lower = src.lower()
    if not src_lower or src_lower.startswith("data:"):
        return False
    if not re.search(r"\.(png|jpe?g|webp|bmp|gif)(?:[?#].*)?$", src_lower):
        return False
    if _image_noise_score(img, src_lower) > 0:
        return False

    width = _parse_dim(img.get("width"))
    height = _parse_dim(img.get("height"))
    style = img.get("style") or ""
    style_width, style_width_unit = _parse_style_dim(style, "width")
    style_height, style_height_unit = _parse_style_dim(style, "height")

    if width and height and (width < 160 or height < 160):
        return False
    if width and height:
        ratio = width / max(height, 1)
        if height >= 650 and 0.45 <= ratio <= 1.1:
            return True
        if width >= 550 or height >= 450:
            return True

    if style_width is not None:
        if (style_width_unit == "%" and style_width >= 70) or (style_width_unit != "%" and style_width >= 520):
            return True
    if style_height is not None:
        if (style_height_unit == "%" and style_height >= 60) or (style_height_unit != "%" and style_height >= 450):
            return True

    if any(hint in src_lower for hint in CONTENT_IMAGE_HINTS):
        return True

    # Some government pages only provide bare PNG tags without dimensions.
    return True


def detect_image_report(html_text, source_url, title=""):
    soup = BeautifulSoup(html_text or "", "html.parser")
    container = choose_article_container(soup)
    for bad in container.find_all(["script", "style", "noscript"]):
        bad.decompose()

    page_title = title or extract_title(soup)
    text_content = container.get_text("", strip=True)
    text_length = len(text_content)
    combined = f"{source_url}\n{page_title}\n{text_content}"
    annual_like = any(keyword in combined for keyword in ANNUAL_KEYWORDS)

    images = []
    raw_images = container.find_all("img")
    large_img_count = 0
    for index, img in enumerate(raw_images, 1):
        src = (img.get("data-src") or img.get("data-original") or img.get("src") or "").strip()
        if not _looks_like_content_image_tag(img, src):
            continue
        width = _parse_dim(img.get("width"))
        height = _parse_dim(img.get("height"))
        style = img.get("style") or ""
        style_width, style_width_unit = _parse_style_dim(style, "width")
        style_height, style_height_unit = _parse_style_dim(style, "height")
        effective_width = width or (int(style_width) if style_width and style_width_unit != "%" else None)
        effective_height = height or (int(style_height) if style_height and style_height_unit != "%" else None)
        if effective_width and effective_height:
            ratio = effective_width / max(effective_height, 1)
            if (effective_height >= 650 and 0.55 <= ratio <= 0.9) or effective_height >= 900:
                large_img_count += 1
        full_url = urljoin(source_url, src)
        images.append(
            {
                "url": full_url,
                "source_index": index,
                "width_hint": effective_width,
                "height_hint": effective_height,
                "alt": img.get("alt") or "",
            }
        )

    image_count = len(images)
    ocr_required = False
    if annual_like and image_count > 1 and text_length < 2500:
        ocr_required = True
    elif image_count > 1 and text_length < 600:
        ocr_required = True
    elif annual_like and large_img_count > 0 and image_count >= 1 and text_length < 5000:
        ocr_required = True
    elif annual_like and image_count >= 1 and text_length < 200:
        ocr_required = True

    return {
        "source_type": "image_report" if ocr_required else "html",
        "ocr_required": ocr_required,
        "annual_like": annual_like,
        "text_length": text_length,
        "raw_img_count": len(raw_images),
        "image_count": image_count,
        "large_img_count": large_img_count,
        "images": images,
        "title": page_title,
    }


def _download_image(url, referer):
    headers = {
        "User-Agent": DEFAULT_UA,
        "Referer": referer,
        "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    }
    response = requests.get(url, headers=headers, timeout=45, verify=False)
    response.raise_for_status()
    return response.content


def _image_extension(img, url):
    fmt = (getattr(img, "format", "") or "").lower()
    if fmt in ("jpeg", "jpg"):
        return ".jpg"
    if fmt in ("png", "webp", "bmp", "gif"):
        return f".{fmt}"
    path = urlsplit(url).path.lower()
    match = re.search(r"\.(png|jpe?g|webp|bmp|gif)$", path)
    return match.group(0) if match else ".png"


def _is_page_sized_image(width, height):
    if width < 250 or height < 250:
        return False
    ratio = width / max(height, 1)
    if height >= 800 and 0.5 <= ratio <= 0.95:
        return True
    if height >= 1100:
        return True
    if width >= 650 and height >= 700:
        return True
    return False


def _is_ocr_candidate_image(width, height):
    if width < 220 or height < 220:
        return False
    if _is_page_sized_image(width, height):
        return True
    # Mixed HTML annual reports often embed table screenshots instead of full-page scans.
    if width >= 520 and height >= 320:
        return True
    if height >= 650 and width >= 420:
        return True
    return False


def _is_long_ocr_image(width, height):
    if width <= 0 or height <= 0:
        return False
    ratio = height / max(width, 1)
    return height >= LONG_IMAGE_MIN_HEIGHT and ratio >= LONG_IMAGE_ASPECT_RATIO


def _find_long_image_split_points(image):
    width, height = image.size
    gray = image.convert("L")
    band_height = 10
    white_ranges = []
    start = None

    for y in range(0, height, band_height):
        bottom = min(y + band_height, height)
        crop = gray.crop((0, y, width, bottom))
        hist = crop.histogram()
        pixels = max(1, crop.size[0] * crop.size[1])
        white_ratio = sum(hist[LONG_IMAGE_WHITE_BAND_THRESHOLD:]) / pixels
        if white_ratio >= 0.985:
            if start is None:
                start = y
        elif start is not None:
            if y - start >= LONG_IMAGE_WHITE_BAND_MIN_HEIGHT:
                white_ranges.append((start, y))
            start = None

    if start is not None and height - start >= LONG_IMAGE_WHITE_BAND_MIN_HEIGHT:
        white_ranges.append((start, height))

    points = []
    last = 0
    min_tile = LONG_IMAGE_MIN_TILE_HEIGHT
    target = LONG_IMAGE_TARGET_TILE_HEIGHT
    max_tile = LONG_IMAGE_MAX_TILE_HEIGHT

    while height - last > max_tile:
        preferred = last + target
        candidates = [
            ((top + bottom) // 2, abs(((top + bottom) // 2) - preferred))
            for top, bottom in white_ranges
            if last + min_tile <= (top + bottom) // 2 <= min(last + max_tile, height - min_tile)
        ]
        if candidates:
            split_at = min(candidates, key=lambda item: item[1])[0]
        else:
            split_at = min(last + target, height - min_tile)
        if split_at <= last + min_tile:
            break
        points.append(split_at)
        last = split_at

    return points


def _split_long_ocr_image(image):
    width, height = image.size
    if not _is_long_ocr_image(width, height):
        return [(image, 0, height, False)]

    split_points = _find_long_image_split_points(image)
    bounds = [0] + split_points + [height]
    tiles = []
    for index in range(len(bounds) - 1):
        top = bounds[index]
        bottom = bounds[index + 1]
        crop_top = 0 if index == 0 else max(0, top - LONG_IMAGE_SPLIT_MARGIN)
        crop_bottom = height if index == len(bounds) - 2 else min(height, bottom + LONG_IMAGE_SPLIT_MARGIN)
        if crop_bottom - crop_top < LONG_IMAGE_MIN_TILE_HEIGHT and tiles:
            prev_image, prev_top, _, _ = tiles.pop()
            try:
                prev_image.close()
            except Exception:
                pass
            crop_top = prev_top
        tile = image.crop((0, crop_top, width, crop_bottom))
        tiles.append((tile, crop_top, crop_bottom, True))

    return tiles or [(image, 0, height, False)]


def _ensure_unique_dir(path):
    target = path
    seq = 2
    while os.path.exists(target):
        target = f"{path}_{seq}"
        seq += 1
    os.makedirs(target, exist_ok=True)
    return target


def _yaml_quote(value):
    if value is None:
        return '""'
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def _strip_duplicate_h1(body, title):
    if not title:
        return body
    lines = body.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and lines[0].lstrip("# ").strip() == title:
        lines.pop(0)
    return "\n".join(lines).strip()


def _clean_text(value):
    text = re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()
    return text


def _escape_md_cell(value):
    return _clean_text(value).replace("|", "\\|")


def _html_table_to_markdown(table):
    rows = []
    for tr in table.find_all("tr"):
        cells = tr.find_all(["th", "td"], recursive=False)
        if not cells:
            cells = tr.find_all(["th", "td"])
        values = [_escape_md_cell(cell.get_text(" ", strip=True)) for cell in cells]
        if values and any(values):
            rows.append(values)
    if not rows:
        return ""

    width = max(len(row) for row in rows)
    normalized = [row + [""] * (width - len(row)) for row in rows]
    header = normalized[0]
    separator = ["---"] * width
    body = normalized[1:]

    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(separator) + " |",
    ]
    for row in body:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _looks_like_noise_text(text):
    text = _clean_text(text)
    if not text:
        return True
    noise_patterns = (
        "扫一扫",
        "分享到",
        "打印",
        "关闭",
        "责任编辑",
        "上一篇",
        "下一篇",
        "浏览次数",
        "来源：",
        "发布日期",
        "索引号",
    )
    return any(pattern in text for pattern in noise_patterns) and len(text) < 80


def _heading_for_text(text):
    text = _clean_text(text)
    if re.match(r"^[一二三四五六]、", text):
        return f"## {text}"
    if re.match(r"^表[二三四]", text):
        if "主动公开" in text:
            return "## 表二：主动公开政府信息情况"
        if "申请" in text:
            return "## 表三：收到和处理政府信息公开申请情况"
        if "行政复议" in text or "行政诉讼" in text:
            return "## 表四：政府信息公开行政复议、行政诉讼情况"
        return f"## {text}"
    return text


def _append_markdown_block(parts, block):
    block = str(block or "").strip()
    if not block:
        return
    if parts and parts[-1] == block:
        return
    parts.append(block)


def _image_identity_from_tag(img, source_url):
    src = (img.get("data-src") or img.get("data-original") or img.get("src") or "").strip()
    return urljoin(source_url, src) if src else ""


def _html_body_to_markdown(html_text, source_url):
    soup = BeautifulSoup(html_text or "", "html.parser")
    container = choose_article_container(soup)
    container = BeautifulSoup(str(container), "html.parser")
    root = container.body or container
    for bad in root.find_all(["script", "style", "noscript", "iframe", "button"]):
        bad.decompose()

    parts = []
    image_markers = {}
    marker_index = 0

    def walk(node):
        nonlocal marker_index
        if getattr(node, "name", None) is None:
            text = _clean_text(str(node))
            if text and not _looks_like_noise_text(text):
                _append_markdown_block(parts, _heading_for_text(text))
            return

        name = node.name.lower()
        if name == "img":
            img_url = _image_identity_from_tag(node, source_url)
            if img_url:
                marker_index += 1
                marker = f"{{{{IMAGE_{marker_index}}}}}"
                image_markers[img_url] = marker
                _append_markdown_block(parts, marker)
            return
        if name == "table":
            table_md = _html_table_to_markdown(node)
            _append_markdown_block(parts, table_md)
            return
        if name in ("h1", "h2"):
            text = _clean_text(node.get_text(" ", strip=True))
            if text and not _looks_like_noise_text(text):
                _append_markdown_block(parts, f"## {text}" if not text.startswith("#") else text)
            return
        if name in ("h3", "h4", "h5", "h6"):
            text = _clean_text(node.get_text(" ", strip=True))
            if text and not _looks_like_noise_text(text):
                _append_markdown_block(parts, f"### {text}")
            return
        if name in ("p", "li"):
            text = _clean_text(node.get_text(" ", strip=True))
            if text and not _looks_like_noise_text(text):
                _append_markdown_block(parts, _heading_for_text(text))
            return
        if name == "br":
            return

        for child in node.children:
            walk(child)

    for child in root.children:
        walk(child)

    markdown = "\n\n".join(parts)
    markdown = re.sub(r"\n{3,}", "\n\n", markdown).strip()
    return markdown, image_markers


def _merge_html_and_ocr_markdown(html_body, image_markdowns):
    body = html_body or ""
    appended = []
    for image_url, marker, page_index, ocr_text in image_markdowns:
        block = normalize_ocr_output(ocr_text.strip()) if ocr_text else ""
        if block:
            replacement = f"Page {page_index}\n\n{block.strip()}"
        else:
            replacement = f"Page {page_index}\n\n无法识别"
        if marker and marker in body:
            body = body.replace(marker, replacement, 1)
        else:
            appended.append(replacement)

    body = re.sub(r"\{\{IMAGE_\d+\}\}", "", body)
    if appended:
        body = "\n\n".join([part for part in [body.strip(), "\n\n".join(appended)] if part])
    return normalize_ocr_output(body) if body.strip() else ""


def _compose_markdown(metadata, body):
    title = metadata.get("title") or "政府信息公开工作年度报告"
    body = _strip_duplicate_h1(body, title)
    frontmatter = [
        "---",
        f"source_url: {_yaml_quote(metadata.get('source_url'))}",
        f"source_type: {_yaml_quote(metadata.get('source_type'))}",
        f"region_name: {_yaml_quote(metadata.get('region_name'))}",
        f"unit_name: {_yaml_quote(metadata.get('unit_name'))}",
        f"year: {metadata.get('year') or ''}",
        f"title: {_yaml_quote(title)}",
        f"crawl_time: {_yaml_quote(metadata.get('crawl_time'))}",
        f"ocr_engine: {_yaml_quote(metadata.get('ocr_engine'))}",
        f"image_count: {metadata.get('image_count') or 0}",
        f"quality_status: {_yaml_quote(metadata.get('quality_status') or 'warning')}",
        "---",
        "",
        f"# {title}",
        "",
    ]
    if body:
        frontmatter.append(body.strip())
        frontmatter.append("")
    return "\n".join(frontmatter)


def _table_has_data_after_heading(lines, heading_keywords):
    for i, line in enumerate(lines):
        if not any(keyword in line for keyword in heading_keywords):
            continue
        table_lines = []
        for follow in lines[i + 1 : i + 30]:
            stripped = follow.strip()
            if stripped.startswith("## ") and table_lines:
                break
            if stripped.startswith("|") and stripped.endswith("|"):
                table_lines.append(stripped)
        data_rows = [
            row
            for row in table_lines
            if not re.fullmatch(r"\|?[\s|:-]+\|?", row)
            and not all(not cell.strip() for cell in row.strip("|").split("|"))
        ]
        if len(data_rows) >= 2:
            return True
    return False


def evaluate_markdown_quality(markdown, title, year, unit_name, images_meta, failed_pages, source_type="image_report"):
    warnings = []
    text = re.sub(r"---.*?---", "", markdown, count=1, flags=re.S).strip()
    plain = re.sub(r"[#|:：\-\s`>*_]+", "", text)
    lines = markdown.splitlines()

    if not title:
        warnings.append("missing_title")
    if not year:
        warnings.append("missing_year")
    if not unit_name:
        warnings.append("missing_unit_name")
    if len(plain) < 300:
        warnings.append("body_too_short")
    elif len(plain) < 900:
        warnings.append("body_short")
    if source_type == "image_report" and not images_meta:
        warnings.append("no_report_images")

    table_keywords = {
        "table_2": ["表二", "主动公开政府信息情况"],
        "table_3": ["表三", "收到和处理政府信息公开申请情况"],
        "table_4": ["表四", "行政复议", "行政诉讼"],
    }
    table_checks = {
        name: _table_has_data_after_heading(lines, keywords)
        for name, keywords in table_keywords.items()
    }
    present_tables = [name for name, ok in table_checks.items() if ok]
    if len(present_tables) < 2:
        warnings.append("missing_key_tables")
    if any(
        any(keyword in markdown for keyword in table_keywords[name]) and not ok
        for name, ok in table_checks.items()
    ):
        warnings.append("empty_or_incomplete_table")
    if failed_pages:
        warnings.append("ocr_failed_pages")

    uncertain_fields = []
    for line in lines:
        if "无法识别" in line or "不确定" in line:
            uncertain_fields.append(line.strip()[:120])

    fatal = {"missing_title", "body_too_short"}
    if source_type == "image_report":
        fatal.add("no_report_images")
    if failed_pages and len(failed_pages) >= max(1, len(images_meta)):
        fatal.add("ocr_failed_pages")

    if any(item in warnings for item in fatal):
        status = "failed"
    elif warnings:
        status = "warning"
    else:
        status = "pass"

    return {
        "quality_status": status,
        "warnings": warnings,
        "table_checks": table_checks,
        "uncertain_fields": uncertain_fields,
    }


def export_image_report_package(
    source_url,
    html_text,
    output_dir,
    filename_base="",
    title="",
    region_name="",
    unit_name="",
    year=None,
    log_func=print,
    enable_ocr=True,
    keep_images=True,
    generate_metadata=True,
):
    soup = BeautifulSoup(html_text or "", "html.parser")
    detected = detect_image_report(html_text, source_url, title=title)
    resolved_title = title or detected.get("title") or extract_title(soup, filename_base)
    resolved_year = infer_year(year, resolved_title, source_url)
    resolved_region, resolved_unit = infer_region_and_unit(resolved_title, region_name, unit_name)
    crawl_time = datetime.now().astimezone().isoformat(timespec="seconds")
    model_name = get_configured_model_name()

    stem_parts = [
        resolved_region or "未知地区",
        str(resolved_year or "未知年份"),
        resolved_unit or "未知单位",
        "政府信息公开工作年度报告",
    ]
    markdown_stem = sanitize_filename("_".join(stem_parts), max_len=120)
    package_stem = sanitize_filename(filename_base or markdown_stem, max_len=120)
    package_dir = _ensure_unique_dir(os.path.join(output_dir, package_stem))
    images_dir = os.path.join(package_dir, "images")
    if keep_images:
        os.makedirs(images_dir, exist_ok=True)

    raw_html_path = os.path.join(package_dir, "raw_html.html")
    with open(raw_html_path, "w", encoding="utf-8") as f:
        f.write(html_text or "")

    images_meta = []
    failed_pages = []
    image_markdowns = []
    candidate_images = detected.get("images") or []
    html_body, image_markers = _html_body_to_markdown(html_text, source_url)
    source_type = "mixed_report" if html_body.strip() and candidate_images else "image_report"
    ocr_units_total = 0
    long_image_count = 0

    log_func(
        "  -> image_report export: "
        f"source_type={source_type} image_count={len(candidate_images)} "
        f"text_length={detected.get('text_length', 0)} ocr_required={str(enable_ocr).lower()}"
    )

    page_index = 0
    for candidate in candidate_images:
        img_url = candidate.get("url")
        if not img_url:
            continue
        try:
            img_bytes = _download_image(img_url, source_url)
            sha256 = hashlib.sha256(img_bytes).hexdigest()
            image = Image.open(io.BytesIO(img_bytes))
            image.load()
            width, height = image.size
            if not _is_ocr_candidate_image(width, height):
                log_func(f"  -> 跳过非正文图片: {img_url} ({width}x{height})")
                continue

            tiles = _split_long_ocr_image(image)
            is_split = len(tiles) > 1 or any(tile[3] for tile in tiles)
            if is_split:
                long_image_count += 1
                log_func(f"  -> long image detected: {width}x{height}, split into {len(tiles)} OCR slices")

            marker = image_markers.get(img_url, "")
            marker_used = False
            original_ext = _image_extension(image, img_url)

            for tile_no, (tile_image, tile_top, tile_bottom, from_long_image) in enumerate(tiles, 1):
                page_index += 1
                ocr_units_total += 1
                tile_width, tile_height = tile_image.size
                ext = ".png" if from_long_image else original_ext
                local_image_path = os.path.join(images_dir, f"page_{page_index:03d}{ext}")

                if keep_images:
                    if from_long_image:
                        tile_to_save = tile_image.convert("RGB") if tile_image.mode in ("RGBA", "P") else tile_image
                        tile_to_save.save(local_image_path, format="PNG")
                    else:
                        with open(local_image_path, "wb") as f:
                            f.write(img_bytes)
                else:
                    local_image_path = ""

                image_meta = {
                    "url": img_url,
                    "local_path": os.path.abspath(local_image_path) if local_image_path else "",
                    "width": tile_width,
                    "height": tile_height,
                    "page_index": page_index,
                    "sha256": sha256,
                }
                if from_long_image:
                    image_meta.update(
                        {
                            "source_width": width,
                            "source_height": height,
                            "source_slice_top": tile_top,
                            "source_slice_bottom": tile_bottom,
                            "source_slice_index": tile_no,
                            "source_slice_count": len(tiles),
                        }
                    )
                images_meta.append(image_meta)

                if enable_ocr:
                    if from_long_image:
                        log_func(
                            f"  -> OCR Page {page_index}: {tile_width}x{tile_height} "
                            f"(long image slice {tile_no}/{len(tiles)}, y={tile_top}-{tile_bottom})"
                        )
                    else:
                        log_func(f"  -> OCR Page {page_index}: {tile_width}x{tile_height}")
                    ocr_text = ocr_pil_image_to_markdown(
                        tile_image,
                        page_index=tile_no if from_long_image else page_index,
                        page_count=len(tiles) if from_long_image else len(candidate_images),
                    )
                    markdown_marker = marker if marker and not marker_used else ""
                    marker_used = marker_used or bool(markdown_marker)
                    if ocr_text and not ocr_text.startswith("["):
                        image_markdowns.append((img_url, markdown_marker, page_index, ocr_text))
                    else:
                        failed_pages.append(page_index)
                        image_markdowns.append((img_url, markdown_marker, page_index, "OCR failed"))
                        log_func(f"  -> OCR Page {page_index} failed: {ocr_text}")

                if from_long_image:
                    try:
                        tile_image.close()
                    except Exception:
                        pass
        except Exception as exc:
            failed_pages.append(page_index + 1)
            log_func(f"  -> 图片下载或OCR失败: {img_url} ({exc})")

    body = _merge_html_and_ocr_markdown(html_body, image_markdowns)
    provisional_meta = {
        "source_url": source_url,
        "source_type": source_type,
        "region_name": resolved_region,
        "unit_name": resolved_unit,
        "year": resolved_year,
        "title": resolved_title,
        "crawl_time": crawl_time,
        "ocr_engine": model_name,
        "image_count": len(images_meta),
        "quality_status": "warning",
    }
    provisional_markdown = _compose_markdown(provisional_meta, body)
    quality = evaluate_markdown_quality(
        provisional_markdown,
        resolved_title,
        resolved_year,
        resolved_unit,
        images_meta,
        failed_pages,
        source_type=source_type,
    )

    quality_status = quality["quality_status"]
    markdown_name = f"{markdown_stem}{'_需复核' if quality_status in ('warning', 'failed') else ''}.md"
    markdown_path = os.path.join(package_dir, markdown_name)

    final_meta_for_frontmatter = dict(provisional_meta)
    final_meta_for_frontmatter["quality_status"] = quality_status
    final_markdown = _compose_markdown(final_meta_for_frontmatter, body)
    with open(markdown_path, "w", encoding="utf-8") as f:
        f.write(final_markdown)

    ready_for_upload = quality_status in ("pass", "warning") and bool(body.strip())
    metadata = {
        "source_url": source_url,
        "source_type": source_type,
        "title": resolved_title,
        "region_name": resolved_region,
        "unit_name": resolved_unit,
        "year": resolved_year,
        "output_markdown": os.path.abspath(markdown_path),
        "raw_html": os.path.abspath(raw_html_path),
        "images": images_meta,
        "ocr": {
            "model": model_name,
            "page_count": len(images_meta),
            "source_image_count": len(candidate_images),
            "long_image_count": long_image_count,
            "ocr_unit_count": ocr_units_total,
            "status": "success" if not failed_pages and body.strip() else ("failed" if not body.strip() else "partial"),
            "failed_pages": failed_pages,
            "uncertain_fields": quality["uncertain_fields"],
            "warnings": quality["warnings"],
        },
        "quality_status": quality_status,
        "import_hint": {
            "preferred_format": "markdown",
            "target_system": "KIROGOVCOMPARE",
            "ready_for_upload": ready_for_upload,
            "requires_review": quality_status != "pass",
            "supported_uploads": [
                "POST /reports multipart file=.md",
                "POST /reports/text raw_text=<markdown>",
            ],
        },
    }

    metadata_path = os.path.join(package_dir, "metadata.json")
    if generate_metadata:
        with open(metadata_path, "w", encoding="utf-8") as f:
            json.dump(metadata, f, ensure_ascii=False, indent=2)

    if quality_status != "pass":
        log_func(f"  -> OCR质量状态: {quality_status}; 需要人工复核: {', '.join(quality['warnings'])}")
    else:
        log_func("  -> OCR质量状态: pass")
    log_func(f"  -> Markdown: {markdown_path}")
    if generate_metadata:
        log_func(f"  -> metadata.json: {metadata_path}")

    return {
        "ok": quality_status != "failed" and bool(body.strip()),
        "source_type": source_type,
        "quality_status": quality_status,
        "warnings": quality["warnings"],
        "markdown_path": markdown_path,
        "metadata_path": metadata_path if generate_metadata else "",
        "raw_html_path": raw_html_path,
        "images": images_meta,
        "package_dir": package_dir,
        "metadata": metadata,
        "detection": detected,
    }
