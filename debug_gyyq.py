import requests
import json

url = "http://hipac.huaian.gov.cn/articleCommonController/lists.do"
payload = {
    "page": 1,
    "pagesize": 15,
    "rdeptid": "0000000064a8f16d0164ae1f25dd00ff",
    "topic": "500"
}
headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"
}

try:
    print(f"Testing GYYQ API: {url}")
    resp = requests.post(url, data=payload, headers=headers, timeout=15)
    print(f"Status Code: {resp.status_code}")
    if resp.status_code == 200:
        data = resp.json()
        if "value" in data and isinstance(data["value"], dict):
            items = data["value"].get("list", [])
        else:
            items = data.get("list", [])
        print(f"Total Items Found: {len(items)}")
        for item in items[:3]:
            print(f"  - [{item.get('releaseTime')}] {item.get('title')}")
    else:
        print(f"Error: {resp.text}")
except Exception as e:
    print(f"Exception: {e}")
