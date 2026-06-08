function formValue(form, name) {
  const field = form.elements[name];
  if (!field) return "";
  if (field.type === "checkbox") return field.checked;
  if (field.type === "number") return Number(field.value);
  return field.value;
}

function selectedOption(form, name) {
  const field = form.elements[name];
  if (!field || !field.options) return null;
  return field.options[field.selectedIndex] || null;
}

function modeLabel(mode) {
  const labels = {
    batch: "批量采集",
    single: "单页下载",
    budget: "预算/决算报告",
  };
  return labels[mode] || mode;
}

async function refreshJobs() {
  const body = document.querySelector("#jobsBody");
  if (!body) return;
  const res = await fetch("/api/jobs");
  if (!res.ok) return;
  const data = await res.json();
  body.innerHTML = data.jobs.map((job) => {
    const download = job.has_result_zip ? `<a href="/api/jobs/${job.job_id}/download">下载</a>` : "";
    return `<tr>
      <td><a href="/jobs/${job.job_id}">${job.job_id}</a></td>
      <td><span class="status status-${job.status}">${job.status}</span></td>
      <td>${modeLabel(job.mode)}</td>
      <td>${job.year}</td>
      <td>${job.updated_at}</td>
      <td><a href="/jobs/${job.job_id}">详情</a> ${download}</td>
    </tr>`;
  }).join("");
}

const refreshBtn = document.querySelector("#refreshBtn");
if (refreshBtn) {
  refreshBtn.addEventListener("click", () => window.location.reload());
}

function setupBudgetSwitch(form) {
  const toggle = form.elements.budget_report_enabled;
  const mode = form.elements.mode;
  const budgetFields = document.querySelectorAll("[data-budget-field]");
  if (!toggle) return;

  const sync = () => {
    const enabled = toggle.checked;
    budgetFields.forEach((field) => {
      field.hidden = !enabled;
    });
    if (mode) {
      mode.disabled = enabled;
      mode.classList.toggle("muted-control", enabled);
    }
  };

  toggle.addEventListener("change", sync);
  sync();
}

function setupRegionRules(form) {
  const regionSelect = form.elements.region_rule;
  const urlInput = form.elements.url;
  if (!regionSelect || !urlInput) return;

  regionSelect.addEventListener("change", () => {
    const option = selectedOption(form, "region_rule");
    const entryUrl = option ? option.dataset.entryUrl || "" : "";
    if (entryUrl) {
      urlInput.value = entryUrl;
    }
  });
}

const form = document.querySelector("#jobForm");
if (form) {
  setupBudgetSwitch(form);
  setupRegionRules(form);

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const message = document.querySelector("#formMessage");
    message.textContent = "正在提交任务...";
    const budgetEnabled = Boolean(formValue(form, "budget_report_enabled"));
    const regionOption = selectedOption(form, "region_rule");
    const siteProfile = regionOption ? regionOption.dataset.siteProfile || "AUTO" : "AUTO";
    const subregion = regionOption ? regionOption.dataset.subregion || "全部" : "全部";
    const payload = {
      url: formValue(form, "url"),
      year: formValue(form, "year"),
      mode: budgetEnabled ? "budget" : formValue(form, "mode"),
      include_keywords: formValue(form, "include_keywords"),
      exclude_keywords: formValue(form, "exclude_keywords"),
      crawl_interval: formValue(form, "crawl_interval"),
      debug_logs: formValue(form, "debug_logs"),
      site_profile: siteProfile,
      suqian_subregion: subregion,
      ai_model: formValue(form, "ai_model"),
      ocr_output_format: formValue(form, "ocr_output_format"),
      enable_image_report_ocr: formValue(form, "enable_image_report_ocr"),
      keep_image_report_images: formValue(form, "keep_image_report_images"),
      generate_image_report_metadata: formValue(form, "generate_image_report_metadata"),
      budget_report_type: formValue(form, "budget_report_type"),
      budget_report_only_unfinished: budgetEnabled ? formValue(form, "budget_report_only_unfinished") : false,
    };
    const res = await fetch("/api/jobs", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      message.textContent = data.detail || "任务提交失败";
      return;
    }
    const data = await res.json();
    window.location.href = `/jobs/${data.job_id}`;
  });
}

function renderJob(job) {
  const status = document.querySelector("#jobStatus");
  const updated = document.querySelector("#jobUpdated");
  const logBox = document.querySelector("#logBox");
  const progressList = document.querySelector("#progressList");
  if (status) status.textContent = job.meta.status;
  if (updated) updated.textContent = job.meta.updated_at;
  if (logBox) {
    logBox.textContent = (job.logs || [])
      .map((row) => `[${row.ts}] ${row.level}: ${row.message}`)
      .join("\n");
    logBox.scrollTop = logBox.scrollHeight;
  }
  if (progressList) {
    const entries = job.progress && job.progress.entries ? job.progress.entries : {};
    progressList.innerHTML = Object.entries(entries).map(([name, item]) => {
      const total = item.total === null || item.total === undefined ? "?" : item.total;
      return `<div class="progress-item">
        <strong>${name}</strong>
        <span>${item.done || 0}/${total}</span>
        <span>${item.status || ""}</span>
      </div>`;
    }).join("") || "<p>暂无进度</p>";
  }
}

const jobId = document.body.dataset.jobId;
if (jobId) {
  const events = new EventSource(`/api/jobs/${jobId}/events`);
  events.onmessage = (event) => {
    const job = JSON.parse(event.data);
    renderJob(job);
    if (job.meta.status !== "running") {
      events.close();
    }
  };
  const stopBtn = document.querySelector("#stopBtn");
  const skipBtn = document.querySelector("#skipBtn");
  if (stopBtn) {
    stopBtn.addEventListener("click", async () => {
      await fetch(`/api/jobs/${jobId}/stop`, {method: "POST"});
    });
  }
  if (skipBtn) {
    skipBtn.addEventListener("click", async () => {
      await fetch(`/api/jobs/${jobId}/skip`, {method: "POST"});
    });
  }
}

if (document.querySelector("#jobsBody")) {
  setInterval(refreshJobs, 5000);
}
