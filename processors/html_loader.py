import os
from playwright.sync_api import sync_playwright

def save_html_and_pdf(url: str, output_dir: str, filename_base: str, log_func=print):
    """
    使用 Playwright:
    1. 渲染网页
    2. 保存标准 HTML (content)
    3. 打印 PDF
    """
    html_path = os.path.join(output_dir, f"{filename_base}.html")
    pdf_path = os.path.join(output_dir, f"{filename_base}.pdf")
    
    # 如果已存在，跳过（可选）
    # if os.path.exists(html_path) and os.path.exists(pdf_path):
    #     return True

    try:
        with sync_playwright() as p:
            # 启动浏览器
            # channel="chrome" 使用本机 Chrome，减小打包体积
            # 如果本机没装 Chrome，可以不指定 channel，使用 playwright 自带的 chromium
            try:
                browser = p.chromium.launch(headless=True, channel="chrome")
            except:
                log_func("未找到系统 Chrome，尝试使用 Playwright 内置 Chromium...")
                browser = p.chromium.launch(headless=True)
                
            page = browser.new_page()
            
            log_func(f"正在渲染页面: {url}")
            page.goto(url, timeout=60000, wait_until="networkidle")
            
            # 1. 保存 HTML
            # 尝试获取纯净内容区，如果找不到就拿整个 body
            content_html = page.content() 
            # 简单的模板包裹
            final_html = f"""
            <!DOCTYPE html>
            <html>
            <head><meta charset="utf-8"><title>{filename_base}</title></head>
            <body>
            <div style="background:#f0f0f0;padding:10px;margin-bottom:20px;">
                <h1>{filename_base}</h1>
                <p>来源: <a href="{url}">{url}</a></p>
            </div>
            {content_html}
            </body>
            </html>
            """
            with open(html_path, "w", encoding="utf-8") as f:
                f.write(final_html)
            
            # 2. 打印 PDF
            log_func(f"正在生成 PDF...")
            page.pdf(path=pdf_path, format="A4", print_background=True)
            
            browser.close()
            
        return True
    except Exception as e:
        log_func(f"Playwright 处理失败: {e}")
        return False
