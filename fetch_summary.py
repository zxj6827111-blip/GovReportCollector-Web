import requests

url = "http://www.siyang.gov.cn/siyang/xxgknb/202501/95986b69bdba47598bcfa8fd93fee5dd.shtml"
try:
    r = requests.get(url, timeout=30)
    r.encoding = r.apparent_encoding
    with open("summary_page.html", "w", encoding="utf-8") as f:
        f.write(r.text)
    print("Downloaded summary_page.html")
except Exception as e:
    print(f"Error: {e}")
