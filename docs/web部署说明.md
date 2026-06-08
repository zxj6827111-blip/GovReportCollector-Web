# GovReportCollector Web 部署说明

## 运行方式

Web 版入口是 `webapp.app:app`。本地调试：

```bat
set GRC_PUBLIC_TOKEN=请换成随机长字符串
python -m uvicorn webapp.app:app --host 127.0.0.1 --port 8000
```

访问：

```text
http://127.0.0.1:8000/t/请换成随机长字符串
```

## 服务器环境变量

阿里云 Ubuntu 22.04.5 建议用 systemd 环境文件管理：

```text
GRC_DATA_DIR=/opt/gov-report-collector/data
GRC_PUBLIC_TOKEN=一段足够长的随机字符串
GRC_MAX_ACTIVE_JOBS=5
GRC_RETENTION_DAYS=7
OPENAI_API_KEY=
OPENAI_BASE_URL=https://api.openai.com/v1
```

`GRC_PUBLIC_TOKEN` 是隐藏入口令牌，不是账号系统。未配置时 Web 入口会保持不可访问，公网部署必须设置一段足够长的随机值。

生产环境只启动一个 Uvicorn worker。当前并发上限依赖单进程任务管理器，如果改成多 worker 或多个服务实例，需要先加跨进程锁或外部队列。

## 文件流转

任务提交后，服务器会在 `GRC_DATA_DIR/jobs/<job_id>/` 下写入：

- `request.json`：任务参数。
- `job.json`：任务状态。
- `logs.ndjson`：日志。
- `progress.json`：进度。
- `output/`：采集结果。
- `result.zip`：页面下载的结果包。

用户点击“下载结果”时，浏览器下载的是服务器打包好的 zip。

服务启动后会周期性清理超过 `GRC_RETENTION_DAYS` 的已结束任务；运行中的任务不会被清理。

## Ubuntu 依赖

安装 Python 依赖后，还需要安装 Playwright Chromium：

```bash
python -m playwright install --with-deps chromium
```

当前 Web 执行器复用桌面版 `app.py` 里的采集 helper，实际执行任务时仍可能需要 Python Tk 运行库。Ubuntu 上如果导入 `tkinter` 失败，请先安装：

```bash
sudo apt-get update
sudo apt-get install -y python3-tk
```

生产环境建议使用 Nginx 反向代理到 Uvicorn，并限制单 IP 请求频率。

## Web 页面选项

- 默认任务是政府年报采集；只有打开“预算/决算报告”开关，提交时才会启用预算/决算模式。
- “地区规则”下拉来自 `rules/<地区>/<规则名>.json`。新增规则文件放到服务器的 `rules` 目录后，刷新页面即可显示。
- 选择具体地区规则时，如果规则文件里配置了 `entry_url`，页面会自动带入目标网址；提交任务时仍会按规则里的 `profile` 传给采集器。
