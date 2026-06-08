import requests
import json

url = "https://stxc.huaian.gov.cn/articleCommonController/lists.do"
payload = {
    "page": 1,
    "pagesize": 15,
    "rdeptid": "0000000064a8f16d0164ad1d9d730006",
    "topic": "217",
    "deptid": "5e38cfb96809310c01681852d6b707b6"
}
headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"
}

try:
    print(f"Testing STWLQ API: {url}")
    resp = requests.post(url, data=payload, headers=headers, verify=False, timeout=15)
    print(f"Status Code: {resp.status_code}")
    if resp.status_code == 200:
        data = resp.json()
        print(f"Response Data Type: {type(data)}")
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
