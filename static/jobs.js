"use strict";

const headers = {"X-StreamedJams": "1"};
const num = new Intl.NumberFormat("en", {maximumFractionDigits: 2});

function fileSize(bytes) {
  if (bytes == null) return "Unknown";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${num.format(bytes / 1024)} KiB`;
  return `${num.format(bytes / 1024 ** 2)} MiB`;
}

function setProgress(bar, percentage) {
  if (percentage === null) bar.removeAttribute("value");
  else bar.value = percentage;
}

async function api(url, data) {
  const opts = data === undefined ? {} : {
    method: "POST", headers: {...headers, "Content-Type": "application/json"}, body: JSON.stringify(data),
  };
  const response = await fetch(url, opts);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error ?? "The request failed.");
  return payload;
}

async function observe(id, progress) {
  for (;;) {
    const job = await api(`/api/job/${id}`);
    if (job.state === "done" || job.state === "error") {
      document.dispatchEvent(new CustomEvent("streamedjams-job-result", {detail: job.state === "done"}));
      if (job.state === "error") throw new Error(job.error);
      return {...job.result, id};
    }
    progress(job.progress, job.label);
    await new Promise((resolve) => setTimeout(resolve, 650));
  }
}

function uploadJob(url, form, progress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.setRequestHeader("X-StreamedJams", headers["X-StreamedJams"]);
    xhr.responseType = "json";
    xhr.upload.onprogress = (event) => {
      progress(event.lengthComputable ? Math.floor(event.loaded / event.total * 100) : null,
        "Reading local files");
    };
    xhr.onload = () => xhr.status < 300 && xhr.response?.id
      ? resolve(xhr.response) : reject(new Error(xhr.response?.error ?? "The files could not be uploaded."));
    xhr.onerror = () => reject(new Error("The connection to StreamedJams was interrupted."));
    xhr.send(form);
  });
}
