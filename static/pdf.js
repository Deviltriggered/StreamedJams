"use strict";

const $ = (id) => document.getElementById(id);
const form = $("pdf-form");
const input = $("pdf-files");
const drop = $("pdf-drop");
const list = $("pdf-list");
const tools = [...document.querySelectorAll('input[name="tool"]')];
const maxFiles = Number(drop.dataset.maxFiles);
const maxBytes = 256 * 1024 ** 2;
const jobKey = "streamedjams-output-pdf";
let files = [];
let busy = false;
let savedTool = tools[0].value;
let previewBatch = null;
let unlockedPreview = null;
let previewLayoutKey = "";
const editor = new PdfLayout($("page-grid"), $("pages-status"), $("reset-pages"), render);

function tool() {
  return tools.find((option) => option.checked);
}

function showError(message) {
  $("pdf-error").textContent = message;
  $("pdf-error").hidden = !message;
}

function validType(file, images) {
  return images ? /\.(?:jpe?g|png|webp)$/i.test(file.name) || /^image\/(?:jpeg|png|webp)$/.test(file.type)
    : file.type === "application/pdf" || /\.pdf$/i.test(file.name);
}

function previewIndices() {
  return files.map((file) => previewBatch?.sources.indexOf(file) ?? -1);
}

function renderPreviews(operation, indices) {
  const available = Boolean(previewBatch && files.length && indices.every((index) => index >= 0));
  const canUnlock = operation === "unlock" && available && files.length === 1 && previewBatch.files[indices[0]].error;
  $("pdf-previews").hidden = !available || operation === "organize" && files.length === 1 && editor.preview;
  $("preview-protected").hidden = !canUnlock || Boolean(unlockedPreview);
  $("preview-protected").disabled = busy;
  if ($("pdf-previews").hidden) return;

  const key = [previewBatch.id, ...indices, operation === "unlock" ? unlockedPreview?.id : ""].join(":");
  if (key === previewLayoutKey) return;
  previewLayoutKey = key;
  $("pdf-preview-groups").replaceChildren(...indices.map((index) => {
    const entry = previewBatch.files[index];
    const unlocked = operation === "unlock" && unlockedPreview?.index === index ? unlockedPreview : null;
    const section = document.createElement("section");
    section.className = "pdf-preview-group";
    const heading = document.createElement("h3");
    heading.textContent = entry.title;
    section.append(heading);
    if (entry.error && !unlocked) {
      const note = document.createElement("p");
      note.className = "hint";
      note.textContent = entry.error;
      section.append(note);
      return section;
    }
    const grid = document.createElement("ol");
    grid.className = "page-grid";
    for (let page = 0; page < (unlocked?.count ?? entry.count); page++) {
      const item = document.createElement("li");
      item.className = "page-tile";
      const frame = document.createElement("div");
      frame.className = "page-preview";
      const image = document.createElement("img");
      image.loading = "lazy";
      image.alt = previewBatch.images ? "Image preview" : `Page ${page + 1}`;
      const path = unlocked ? unlocked.id : `${previewBatch.id}/${index}`;
      image.src = `/api/pdf/preview/${path}/${page}`;
      frame.append(image);
      const caption = document.createElement("div");
      caption.className = "page-caption";
      caption.textContent = page + 1;
      item.append(frame, caption);
      grid.append(item);
    }
    section.append(grid);
    return section;
  }));
}

function button(icon, label, action, disabled) {
  const control = document.createElement("button");
  control.type = "button";
  control.className = "button outline";
  control.textContent = icon;
  control.setAttribute("aria-label", label);
  control.title = label;
  control.disabled = disabled || busy;
  control.addEventListener("click", action);
  return control;
}

function renderList() {
  list.replaceChildren();
  list.hidden = files.length === 0;
  function move(index, direction) {
    const newIndex = index + direction;
    [files[index], files[newIndex]] = [files[newIndex], files[index]];
    render();
    const controls = list.children[newIndex].querySelectorAll("button");
    const next = controls[direction < 0 ? 0 : 1];
    (next.disabled ? controls[2] : next).focus();
  }
  files.forEach((file, index) => {
    const row = document.createElement("li");
    const count = document.createElement("span");
    count.className = "item-index";
    count.textContent = index + 1;
    const caption = document.createElement("div");
    caption.className = "item-name";
    caption.textContent = file.name;
    const size = document.createElement("span");
    size.className = "hint";
    size.textContent = fileSize(file.size);
    caption.append(size);
    const actions = document.createElement("div");
    actions.className = "file-actions";
    if (files.length > 1) {
      actions.append(button("↑", `Move up ${file.name}`, () => move(index, -1), index === 0));
      actions.append(button("↓", `Move down ${file.name}`, () => move(index, 1), index === files.length - 1));
    }
    actions.append(button("×", `Remove ${file.name}`, () => {
      files.splice(index, 1);
      unlockedPreview = null;
      showError("");
      render();
      const sibling = list.children[Math.min(index, files.length - 1)];
      (sibling?.querySelector("button:last-child") ?? $("choose-files")).focus();
    }));
    row.append(count, caption, actions);
    list.append(row);
  });
}

function render() {
  const selected = tool();
  const operation = selected.value;
  const images = operation === "from-images";
  const multi = images || operation === "merge";
  const minimum = operation === "merge" ? 2 : 1;
  if (savedTool !== operation) {
    if (files.some((file) => !validType(file, images))) {
      files = [];
      editor.load(null);
    }
    form.reset();
    unlockedPreview = null;
    $("pdf-outcome").hidden = true;
    savedTool = operation;
  }
  $("operation-title").textContent = selected.dataset.title;
  $("operation-description").textContent = selected.dataset.description;
  $("pdf-start").textContent = selected.dataset.action;
  $("file-limit").textContent = images ? `Up to ${maxFiles} JPG, PNG, or WebP images · 256 MiB total`
    : operation === "merge" ? `2–${maxFiles} PDFs · up to 256 MiB total` : "One PDF · up to 256 MiB";
  $("choose-files").textContent = multi ? "Choose files" : "Choose file";
  $("choose-files").disabled = busy;
  input.multiple = multi;
  input.accept = images ? "image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp" : ".pdf,application/pdf";
  for (const control of tools) control.disabled = busy;
  const settings = [...form.querySelectorAll("[data-for]")];
  for (const field of settings) {
    field.hidden = !field.dataset.for.split(" ").includes(operation);
    field.querySelector("input, select").disabled = field.hidden || busy;
  }
  $("pdf-settings").hidden = settings.every((field) => field.hidden);
  $("pages-label").textContent = operation === "split" ? "Page groups" : "Pages";
  $("pages-hint").textContent = {
    split: "Example: 1-3; 5,7. A semicolon separates output PDFs. Leave blank for one PDF per page.",
  }[operation] ?? "Example: 1-3, 5. Leave blank to process all pages.";
  $("password-label").textContent = operation === "unlock" ? "Current password" : "New password";
  const indices = previewIndices();
  const documentIndex = files.length === 1 ? indices[0] : -1;
  const entry = documentIndex >= 0 ? previewBatch.files[documentIndex] : null;
  const arranging = operation === "organize" && Boolean(entry?.count);
  if (arranging && (editor.preview?.id !== previewBatch.id || editor.preview.document !== documentIndex)) {
    editor.load({...entry, id: previewBatch.id, document: documentIndex, max_pages: previewBatch.max_pages});
  } else if (!arranging && editor.preview) {
    editor.load(null);
  }
  drop.classList.toggle("has-preview", Boolean(arranging));
  drop.querySelector("strong").textContent = arranging ? "Source PDF" : "Drop files here";
  if (arranging) $("choose-files").textContent = "Replace PDF";
  $("page-editor").hidden = !arranging;
  if (arranging) editor.render(busy);
  else $("page-grid").replaceChildren();
  renderPreviews(operation, indices);
  const hasEnough = operation === "organize" ? arranging && editor.pages.length > 0
    : files.length >= minimum && (multi || files.length === 1);
  $("pdf-start").disabled = busy || !hasEnough;
  $("pdf-ready").textContent = hasEnough ? "" : operation === "merge" ? "Add at least two PDFs"
    : arranging ? "Keep at least one page"
      : images ? "Add images" : "Choose one PDF";
  renderList();
}

function addFiles(incoming) {
  if (busy || !incoming.length) return;
  const operation = tool().value;
  const images = operation === "from-images";
  const multi = images || operation === "merge";
  const added = [...incoming];
  if (added.some((file) => !validType(file, images))) {
    showError(images ? "Choose JPG, PNG, or WebP images." : "Choose PDF files.");
    return;
  }
  const next = multi ? [...files, ...added] : added;
  if (next.length > (multi ? maxFiles : 1) || next.reduce((sum, file) => sum + file.size, 0) > maxBytes) {
    showError(multi ? `Choose up to ${maxFiles} files totaling up to 256 MiB.` : "Choose one file up to 256 MiB.");
    return;
  }
  files = next;
  unlockedPreview = null;
  showError("");
  render();
  preparePreviews();
}

function progress(percent, label) {
  $("pdf-outcome").hidden = false;
  $("pdf-status").textContent = label;
  $("pdf-percent").textContent = percent === null ? "" : `${percent}%`;
  setProgress($("pdf-progress"), percent);
}

async function showOutcome(id, operation) {
  const result = await observe(id, progress);
  progress(100, "File ready");
  const original = operation === "compress" ? ` · Original size ${fileSize(result.original_size)}` : "";
  $("pdf-detail").textContent = `${result.name} · ${fileSize(result.size)}${original}`;
  $("pdf-save").href = result.url;
  $("pdf-save").hidden = false;
}

async function preparePreviews() {
  if (busy || !files.length || previewIndices().every((index) => index >= 0)) return;
  const sources = [...files];
  const images = tool().value === "from-images";
  const body = new FormData();
  body.set("kind", images ? "images" : "pdf");
  for (const file of sources) body.append("files", file);
  busy = true;
  render();
  $("pdf-save").hidden = true;
  $("pdf-detail").textContent = "";
  progress(null, "Preparing thumbnails");
  try {
    const {id} = await uploadJob("/api/pdf/preview", body, progress);
    previewBatch = {...await observe(id, progress), sources, images};
  } catch (error) {
    showError(error.message);
  } finally {
    $("pdf-outcome").hidden = true;
    busy = false;
    render();
  }
}

$("preview-protected").addEventListener("click", async () => {
  const password = form.elements.password;
  if (!password.reportValidity() || busy || !previewBatch) return;
  const index = previewIndices()[0];
  busy = true;
  render();
  showError("");
  $("pdf-save").hidden = true;
  $("pdf-detail").textContent = "";
  progress(null, "Preparing thumbnails");
  try {
    const {id} = await api("/api/pdf/preview", {source: previewBatch.id, index, password: password.value});
    unlockedPreview = {...await observe(id, progress), index};
  } catch (error) {
    showError(error.message);
  } finally {
    $("pdf-outcome").hidden = true;
    busy = false;
    render();
  }
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if ($("pdf-start").disabled) return;
  const operation = tool().value;
  const body = new FormData(form);
  body.set("operation", operation);
  const indices = previewIndices();
  if (operation === "protect" || operation === "unlock") form.elements.password.value = "";
  busy = true;
  render();
  showError("");
  $("pdf-save").hidden = true;
  $("pdf-detail").textContent = "";
  progress(null, "Preparing job");
  try {
    const {id} = operation === "organize"
      ? await api("/api/pdf/arrange", {source: editor.preview.id, index: editor.preview.document, pages: editor.layout()})
      : indices.every((index) => index >= 0)
        ? await api("/api/pdf", {...Object.fromEntries(body), source: previewBatch.id, indices})
        : await uploadJob("/api/pdf", addInputs(body), progress);
    sessionStorage.setItem(jobKey, JSON.stringify({id, operation}));
    await showOutcome(id, operation);
  } catch (error) {
    sessionStorage.removeItem(jobKey);
    $("pdf-outcome").hidden = true;
    showError(error.message);
  } finally {
    busy = false;
    render();
  }
});

function addInputs(body) {
  for (const file of files) body.append("files", file);
  return body;
}

for (const option of tools) option.addEventListener("change", () => { showError(""); render(); preparePreviews(); });
$("choose-files").addEventListener("click", () => input.click());
input.addEventListener("change", () => { addFiles(input.files); input.value = ""; });
for (const type of ["dragover", "dragleave", "drop"]) {
  drop.addEventListener(type, (event) => {
    event.preventDefault();
    drop.classList.toggle("dragging", type === "dragover" && !busy);
    if (type === "drop") addFiles(event.dataTransfer.files);
  });
}

const previous = JSON.parse(sessionStorage.getItem(jobKey) ?? "null");
if (previous) {
  const last = tools.find((option) => option.value === previous.operation);
  if (last) last.checked = true;
  busy = true;
  render();
  showOutcome(previous.id, previous.operation).catch((error) => {
    sessionStorage.removeItem(jobKey);
    $("pdf-outcome").hidden = true;
    showError(error.message);
  }).finally(() => { busy = false; render(); });
} else {
  render();
}
