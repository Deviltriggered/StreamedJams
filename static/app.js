"use strict";

const $ = (id) => document.getElementById(id);
const remote = document.body.dataset.page === "download";
const outputFormats = {
  video: ["mp4", "mkv", "webm"], silent: ["mp4", "mkv", "webm"],
  audio: ["mp3", "m4a", "opus", "wav", "flac"], image: ["jpg", "png", "webp"], album: [], playlist: [],
};
const labels = {webm: "WebM", opus: "Opus"};
const modeInputs = [...document.querySelectorAll('input[name="mode"]')];
const jobKey = `streamedjams-output-${document.body.dataset.page}`;
const platformCards = [...document.querySelectorAll("[data-platform]")].map((button) => ({
  button, id: button.dataset.platform, home: button.dataset.home, domains: button.dataset.domains.split(" "),
  name: button.querySelector("strong").textContent,
}));
const searchablePlatforms = new Set(["youtube", "yandex-music", "spotify"]);
const bareWebAddress = /^(?:[a-z\d-]+\.)+[a-z]{2,}(?:[/?#]|$)/i;
let activePlatform = null;
let clickedPlatform = null;
let source = null;
let recordingSource = null;
let youtubeRecordingSource = null;
let linkedRecordingSource = null;
let reading = false;
let working = false;
let formatMode = null;
let webpResultId = null;
let stickerResultId = null;
let stickerInputId = null;
let desktopSaveId = null;
let fragmentSource = null;
let trimSourceId = null;
let trimEnabledConversion = false;
const stickerTimeline = remote ? null : new VideoTimeline($("sticker-timeline"), (start, end) => {
  $("sticker-start").value = String(Number(start.toFixed(6)));
  $("sticker-end").value = String(Number(end.toFixed(6)));
  clearFragmentPreview();
  update();
});
const trimTimeline = new VideoTimeline($("trim-timeline"), (start, end) => {
  $("trim-start").value = String(Number(start.toFixed(6)));
  $("trim-end").value = String(Number(end.toFixed(6)));
  update();
}, {limit: Infinity, namespace: "trim", remoteVideo: remote ? () => $("preview-player").querySelector("video") : null});

function duration(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return "";
  const mins = Math.floor(seconds / 60);
  return `${mins}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
}

function mode() {
  return modeInputs.find((radio) => radio.checked)?.value;
}

function busy() {
  return reading || working;
}

function converting() {
  return !remote || (!archiveMode() && $("use-conversion").checked);
}

function archiveMode() {
  return ["album", "playlist"].includes(mode());
}

function parseWebAddress(raw) {
  if (!/^https?:\/\/[^/?#]/i.test(raw) || raw.length > 8192 || /[\s\\\x00-\x1f]/.test(raw) || /^https?:\/\/[^/?#]*@/i.test(raw)) {
    return null;
  }
  try {
    const url = new URL(raw);
    return !url.username && !url.password && ["", "80", "443"].includes(url.port) ? url : null;
  } catch {
    return null;
  }
}

function sourceAddress(raw) {
  const saveFrom = /^(?:https?:\/\/)?(?:(?:[a-z\d-]+\.)*savefrom\.net|sfrom\.net)\//i;
  const wrapper = saveFrom.exec(raw);
  if (!wrapper) return parseWebAddress(bareWebAddress.test(raw) ? `https://${raw}` : raw);
  if (raw.length > 8192) return null;
  let target = raw.slice(wrapper[0].length);
  if (!/^https?:\/\//i.test(target)) {
    const outer = parseWebAddress(wrapper[0].includes("://") ? raw : `https://${raw}`);
    if (!outer) return null;
    const matches = [...outer.searchParams.getAll("url"), ...new URLSearchParams(outer.hash.slice(1)).getAll("url")];
    if (matches.length !== 1) return null;
    [target] = matches;
  }
  return saveFrom.test(target) ? null : parseWebAddress(target);
}

function platformFor(address) {
  const host = address.hostname.replace(/\.$/, "");
  return platformCards.find(({domains}) => domains.some((domain) => (
    host === domain || (!domain.startsWith("music.yandex.") && host.endsWith(`.${domain}`))
  ))) ?? null;
}

function selectPlatform(platform) {
  if (activePlatform === platform) return;
  activePlatform?.button.setAttribute("aria-pressed", "false");
  activePlatform = platform;
  clickedPlatform = null;
  activePlatform?.button.setAttribute("aria-pressed", "true");
}

function updatePlatform() {
  const address = sourceAddress($("source-url").value.trim());
  if (address) {
    selectPlatform(platformFor(address));
    clickedPlatform = null;
  }
}

function isUrlInput(text) {
  return !!sourceAddress(text) || /^(?:https?:|[a-z][a-z0-9+.-]*:\/\/|javascript:|data:|file:)/i.test(text)
    || bareWebAddress.test(text) && !/\s/.test(text);
}
function showError(id, message) {
  $(id).textContent = message;
  $(id).hidden = !message;
}

function prefillBrowserSource() {
  const fragments = new URLSearchParams(location.hash.slice(1));
  if (!fragments.has("source")) return;
  const addresses = fragments.getAll("source");
  fragments.delete("source");
  const clean = new URL(location.href);
  clean.hash = fragments.toString();
  history.replaceState(history.state, "", clean);
  const [address] = addresses;
  try {
    const url = parseWebAddress(address);
    if (addresses.length !== 1 || !url) throw new Error();
    $("source-url").value = url.href;
    $("source-url").focus();
  } catch {
    showError("source-error", "Use a single HTTP or HTTPS link.");
  }
}

function bitrateText(choice, current) {
  const rates = [];
  if (choice.video_kbps > 0) rates.push(`${Math.round(choice.video_kbps)} kbps video`);
  if (choice.audio_kbps > 0) rates.push(`${Math.round(choice.audio_kbps)} kbps audio`);
  if (!rates.length && choice.total_kbps > 0) rates.push(`${Math.round(choice.total_kbps)} kbps total`);
  return rates.length ? `${choice.bitrate_estimated ? "≈ " : ""}${rates.join(" + ")}`
    : ["video", "silent", "audio"].includes(current) ? "Bitrate unknown" : "";
}

function showPreview(item = source) {
  const panel = $("media-preview");
  const player = $("preview-player");
  const error = $("preview-error");
  panel.hidden = true;
  error.hidden = true;
  const previous = player.querySelector("audio, video");
  if (previous) {
    previous.pause();
    previous.removeAttribute("src");
    previous.load();
  }
  player.replaceChildren();
  if (!item || !(item.preview_kind || item.preview_image || item.embed_video)) return;
  if (item.publications && !$("source-quality").value) return;
  const url = `/api/preview/${item.id}`;
  const poster = item.preview_image ? `${url}/poster` : "";
  const media = `${url}/media?${new URLSearchParams({choice: $("source-quality").value})}`;
  const unavailable = () => {
    if (!player.childElementCount) return;
    error.hidden = false;
  };
  function cover(src) {
    const image = document.createElement("img");
    image.alt = "Media preview";
    image.addEventListener("error", () => {
      if (!image.isConnected) return;
      image.hidden = true;
      if (!item.embed_video) unavailable();
    });
    image.src = src;
    return image;
  }
  if (item.embed_video) {
    const button = document.createElement("button");
    button.className = "button outline preview-play";
    button.type = "button";
    button.textContent = "Play video preview";
    if (poster) player.append(cover(poster));
    const id = item.embed_video;
    button.addEventListener("click", () => {
      const frame = document.createElement("iframe");
      frame.title = "YouTube video preview";
      frame.referrerPolicy = "strict-origin-when-cross-origin";
      frame.allowFullscreen = true;
      frame.allow = "autoplay; encrypted-media; picture-in-picture";
      frame.src = `https://www.youtube-nocookie.com/embed/${id}?autoplay=1`;
      player.replaceChildren(frame);
      frame.focus();
    });
    player.append(button);
  } else if (item.preview_kind === "video" || item.preview_kind === "audio") {
    const element = document.createElement(item.preview_kind);
    element.controls = true;
    element.preload = item.publications ? "none" : "metadata";
    if (poster && item.preview_kind === "video") element.poster = poster;
    element.addEventListener("loadedmetadata", () => {
      if (!element.isConnected || !(element.duration > 0) || !Number.isFinite(element.duration)) return;
      item.duration ||= element.duration;
      const current = item.preview_kind;
      const original = item.formats[current]?.[0];
      if (original?.label === "Source quality" && original.size && !original.audio_kbps && !original.video_kbps && !original.total_kbps) {
        original.total_kbps = original.size * 8 / element.duration / 1000;
        original.bitrate_estimated = true;
        const selected = $("source-quality").value;
        sourceFormats(true);
        $("source-quality").value = selected;
        sourceFormats(false);
      }
      if ($("use-trim").checked && item === source) {
        if (!$("trim-end").value) $("trim-end").value = String(item.duration);
        updateTrim();
      }
      settings();
    });
    element.addEventListener("error", () => {
      if (!element.isConnected) return;
      if (poster) player.replaceChildren(cover(poster));
      unavailable();
    });
    player.append(element);
    element.src = media;
  } else {
    player.append(cover(item.preview_kind === "image" ? media : poster));
  }
  panel.hidden = false;
}

function sourceFormats(reset) {
  const select = $("source-quality");
  const choices = source?.formats[mode()] ?? [];
  const publications = source?.publications;
  const isPost = ["Instagram", "TikTok"].includes(source?.source);
  if (reset) {
    const previous = select.value;
    select.replaceChildren();
    if (!choices.length) select.add(new Option("Check a link to see available formats", ""));
    if (publications) select.add(new Option("Choose a licensed recording", ""));
    choices.forEach((choice, index) => {
      const description = [choice.label, bitrateText(choice, mode()), choice.ext?.toUpperCase()].filter(Boolean).join(" · ");
      const label = index === 0 && !archiveMode() && !isPost && choice.label !== "Source quality"
        ? `Best · ${description}` : description;
      select.add(new Option(label, choice.key));
    });
    if (publications) {
      select.value = publications[previous] ? previous
        : choices.find(({key}) => publications[key].match === "exact" && publications[key].downloadable !== false)?.key ?? "";
      showRecordingChoices(choices, publications);
    } else {
      $("recording-items").replaceChildren();
    }
  }
  select.disabled = !choices.length || busy();
  const selected = choices.find((choice) => choice.key === select.value);
  $("source-quality-controls").hidden = Boolean(publications);
  $("recording-choices").hidden = !publications;
  if (publications) {
    for (const radio of $("recording-items").querySelectorAll('input[type="radio"]')) {
      radio.checked = radio.value === select.value;
      radio.disabled = busy() || publications[radio.value].downloadable === false;
    }
    if (selected) source.duration = selected.duration;
  }
  $("source-quality-label").textContent = source?.music_collection ? "Format in ZIP" : mode() === "album" ? "Archive contents"
    : isPost && choices.length > 1 ? "Attachment" : "Source quality";
  $("source-size").textContent = (selected?.estimate && selected.size ? "≈ " : "") + fileSize(selected?.size);
}

function chosenTracks() {
  return [...$("music-track-items").querySelectorAll("input:checked")].map((input) => Number(input.value));
}

function showMusicTracks(collection) {
  $("music-tracks").hidden = !collection;
  $("music-track-items").replaceChildren(...(collection?.tracks ?? []).map((track) => {
    const item = document.createElement("li");
    const label = document.createElement("label");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.value = track.position;
    checkbox.checked = collection.tracks.length <= collection.limit;
    const title = document.createElement("strong");
    title.textContent = `${track.position}. ${track.title}`;
    label.append(checkbox, title);
    if (track.artist) {
      const artist = document.createElement("span");
      artist.className = "hint";
      artist.textContent = track.artist;
      label.append(artist);
    }
    item.append(label);
    return item;
  }));
}

function showRecordingChoices(choices, publications) {
  $("recording-items").replaceChildren(...choices.map((choice) => {
    const edition = publications[choice.key];
    const item = document.createElement("li");
    const label = document.createElement("label");
    const radio = document.createElement("input");
    radio.type = "radio";
    radio.name = "recording-version";
    radio.value = choice.key;
    radio.addEventListener("change", () => {
      $("source-quality").value = radio.value;
      update();
      showPreview();
    });
    const title = document.createElement("strong");
    title.textContent = edition.title;
    const facts = document.createElement("span");
    facts.className = "hint";
    facts.textContent = [edition.match === "exact" ? "Catalog version" : "Different version", edition.artist,
      choice.ext.toUpperCase(), bitrateText(choice, "audio"), duration(choice.duration), fileSize(choice.size)].join(" · ");
    if (edition.downloadable === false) facts.textContent += " · Publisher page only";
    label.append(radio, title, facts);
    const links = document.createElement("span");
    links.className = "recording-links hint";
    for (const [url, text] of [[edition.page, edition.label], [edition.license_url, edition.license]]) {
      const link = document.createElement("a");
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = text;
      links.append(link);
    }
    item.append(label, links);
    return item;
  }));
}

function settings() {
  const current = mode();
  const enabled = converting();
  const preset = $("conversion-preset")?.value;
  if (remote) $("output-step").hidden = archiveMode();
  $("settings").hidden = !enabled || Boolean(preset);
  if (!remote) showError("preset-detail", preset ? $("conversion-preset").selectedOptions[0].dataset.description : "");
  if (current !== formatMode) {
    formatMode = current;
    $("format").replaceChildren(...outputFormats[current].map((fmt) =>
      new Option(labels[fmt] ?? fmt.toUpperCase(), fmt)));
  }
  const format = $("format").value;
  const sizeAvailable = !["wav", "flac"].includes(format);
  const qualityAvailable = sizeAvailable && format !== "png";
  const target = Number($("target").value);
  const seconds = outputDuration();
  const budget = target > 0 && seconds > 0 ? Math.floor(target * 1024 ** 2 * 8 * 0.93 / seconds / 1000) : null;
  for (const option of $("quality").options) {
    const label = {high: "High", standard: "Standard", small: "Compact"}[option.value];
    const rate = Number(option.dataset.bitrate);
    let detail = "";
    if (current !== "image") {
      if (!sizeAvailable) detail = "Lossless audio";
      else if (target > 0) {
        if (budget === null) detail = "Bitrate depends on duration";
        else {
          let audio = current === "silent" ? 0 : Math.min(rate, current === "video" ? Math.max(32, Math.floor(budget / 5)) : budget);
          if (format === "mp3") audio = [32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224].filter((value) => value <= audio).at(-1) ?? 0;
          const video = budget - audio;
          detail = (current !== "silent" && audio < 24 || current !== "audio" && video < 32) ? "Increase target size"
            : [current !== "audio" ? `${video} kbps video` : "", audio ? `${audio} kbps audio` : ""].filter(Boolean).join(" + ");
          if (detail !== "Increase target size") detail = `≈ ${detail}`;
        }
      } else {
        detail = [current !== "audio" ? "Variable video bitrate" : "", current !== "silent" ? `${rate} kbps audio` : ""].filter(Boolean).join(" + ");
      }
    }
    option.textContent = detail ? `${label} · ${detail}` : label;
  }
  $("target").disabled = !enabled || !sizeAvailable || working;
  $("quality").disabled = !enabled || !qualityAvailable || working;
  $("format").disabled = !enabled || working;
  $("target-hint").textContent = !sizeAvailable
    ? "Choose MP3, M4A, or Opus to set a size limit."
    : current === "image"
      ? "A size limit may reduce the image resolution."
      : "Set an upper size limit. The final size appears after processing.";
  if (format === "webm" || format === "opus") {
    $("rate").value = "";
  }
  for (const group of document.querySelectorAll("[data-for]")) {
    const applies = group.dataset.for.split(" ").includes(current);
    const field = group.querySelector("input, select");
    field.disabled = !enabled || !applies || working || (field.id === "rate" && ["webm", "opus"].includes(format));
    group.hidden = !applies;
  }
  if (preset) {
    for (const field of $("settings").querySelectorAll("input, select")) field.disabled = true;
  }
  if (!remote) estimateOutput(preset, format, current, sizeAvailable ? target : 0);
}

function estimateOutput(preset, format, current, target) {
  const live = $("output-estimate");
  live.hidden = !source;
  if (!source) return;
  if (preset === "telegram-video" || preset === "telegram-static") {
    live.textContent = `Telegram limit · ${preset === "telegram-video" ? "256 KB" : "512 KB"}. The measured size appears after encoding.`;
  } else if (preset && $("conversion-preset").selectedOptions[0].textContent.includes("Copy")) {
    live.textContent = `Estimated size · about ${fileSize(source.size)} with copied tracks.`;
  } else if (preset) {
    live.textContent = "The exact size appears after conversion.";
  } else if (!preset && target > 0) {
    live.textContent = `Size limit · ${fileSize(target * 1024 ** 2)}.`;
  } else if (current !== "image" && outputDuration() > 0) {
    const frames = String(source.frame_rate || "30/1").split("/").map(Number);
    const fps = numberField("fps") || frames[0] / frames[1] || 30;
    const audioRate = Number($("quality").selectedOptions[0]?.dataset.bitrate);
    let bits = current === "silent" ? 0 : audioRate * 1000;
    if (format === "wav") {
      bits = (numberField("rate") || Number(source.sample_rate) || 48000) * (numberField("channels") || source.channels || 2) * 16;
    }
    if (format === "flac") {
      live.textContent = "FLAC size depends on the audio content. The exact size appears after encoding.";
      return;
    }
    if (current !== "audio" && source.width && source.height) {
      const resolution = numberField("resolution");
      const scale = resolution ? Math.min(1, resolution / Math.min(source.width, source.height)) : 1;
      bits += source.width * source.height * scale ** 2 * fps * {high: 0.14, standard: 0.08, small: 0.045}[$("quality").value];
      live.textContent = `Rough estimate · ${fileSize(bits * outputDuration() / 8 * 0.65)} to ${fileSize(bits * outputDuration() / 8 * 1.45)}. Video complexity affects the result.`;
    } else {
      live.textContent = `Estimated size · about ${fileSize(bits * outputDuration() / 8)}.`;
    }
  } else if (current === "image") {
    live.textContent = "The compressed size depends on the image content. The exact size appears after encoding.";
  } else {
    live.textContent = "The source duration is unavailable. The exact size appears after encoding.";
  }
}

function videoClip() {
  if (!$("use-trim").checked) return null;
  const start = $("trim-start").valueAsNumber;
  const end = $("trim-end").valueAsNumber;
  return Number.isFinite(start) && Number.isFinite(end) && start >= 0 && start < end
    && end <= 9e9 && (!(source?.duration > 0) || end <= source.duration + 0.000001) ? {start, end} : null;
}

function outputDuration() {
  const clip = videoClip();
  return clip ? clip.end - clip.start : source?.duration;
}

function updateTrim() {
  const control = $("use-trim");
  const supported = Boolean(source && ["video", "silent"].includes(mode()) && !$("conversion-preset")?.value);
  $("trim-option").hidden = !supported;
  if (!supported) control.checked = false;
  if (!control.checked && trimEnabledConversion) {
    $("use-conversion").checked = false;
    trimEnabledConversion = false;
  }
  control.disabled = busy();
  $("trim-fields").hidden = !control.checked;
  const end = $("trim-end");
  if (control.checked && trimSourceId !== source.id) {
    trimSourceId = source.id;
    $("trim-start").value = "0";
    end.value = source.duration > 0 ? String(source.duration) : "";
  }
  const clip = videoClip();
  end.max = source?.duration > 0 ? String(source.duration) : "";
  $("trim-start").disabled = end.disabled = busy() || !control.checked;
  $("trim-note").textContent = clip ? `${(clip.end - clip.start).toFixed(2)} s selected` : "Enter a start and end within the source video.";
  trimTimeline.render(control.checked ? source : null, clip, busy());
}

function stickerFragment() {
  const start = $("sticker-start").valueAsNumber;
  const end = $("sticker-end").valueAsNumber;
  return Number.isFinite(start) && Number.isFinite(end) && start >= 0 && end > start
    && end - start <= 3.000001 && (!source?.duration || end <= source.duration + 0.000001) ? {start, end} : null;
}

function clearFragmentPreview() {
  const player = $("fragment-player");
  if (!player) return;
  player.hidden = true;
  player.pause();
  if (player.hasAttribute("src")) {
    player.removeAttribute("src");
    player.load();
  }
  showError("fragment-status", "");
}

function update(resetChoices = false) {
  const available = source ? remote ? Object.keys(source.formats) : source.modes : Object.keys(outputFormats);
  if (!remote) {
    const presets = $("conversion-preset");
    presets.disabled = busy();
    for (const option of presets.options) {
      if (!option.value) continue;
      option.disabled = !source?.presets?.[option.value];
      option.textContent = option.dataset.label + (option.disabled ? " (unavailable)" : "");
    }
    if (presets.selectedOptions[0]?.disabled) presets.value = "";
    const presetMode = source?.presets?.[presets.value];
    if (presetMode) modeInputs.find((input) => input.value === presetMode).checked = true;
  }
  const music = source?.music_collection;
  const selectedTracks = music ? chosenTracks().length : 0;
  if (!available.includes(mode())) modeInputs.find((input) => available.includes(input.value)).checked = true;
  for (const input of modeInputs) input.disabled = busy() || !available.includes(input.value);
  if (remote) {
    const collection = source && archiveMode() && available.length === 1;
    $("modes").classList.toggle("archive-modes", Boolean(collection));
    for (const input of modeInputs) {
      input.closest("label").hidden = collection ? input.value !== mode() : input.value === "playlist";
    }
    $("source-url").disabled = busy();
    $("analyze").disabled = busy();
    $("find-recording").disabled = busy();
    $("find-youtube-recording").disabled = busy();
    $("find-linked-recording").disabled = busy();
    for (const {button} of platformCards) button.disabled = busy();
    const text = $("source-url").value.trim();
    $("analyze").textContent = text && !isUrlInput(text) ? "Search" : "Check link";
    $("url-hint").textContent = !activePlatform ? "Search YouTube by title or paste a media link. Choose Yandex Music or Spotify to search its catalog."
      : searchablePlatforms.has(activePlatform.id) ? `Search ${activePlatform.name} by title or paste a media link.`
        : `Paste a media link for ${activePlatform.name}. Choose YouTube, Yandex Music, or Spotify to search by title.`;
    sourceFormats(resetChoices);
    const canTag = mode() === "audio" && Boolean(source?.music_tags) && $("source-quality").value
      && source.publications?.[$("source-quality").value]?.match !== "alternate";
    $("music-tag-option").hidden = !canTag;
    $("music-tags").disabled = !canTag || busy();
    $("music-tracks").disabled = busy();
    if (music) {
      const availableTracks = music.tracks.length < music.total
        ? ` · ${music.tracks.length} of ${music.total} tracks visible on the public page` : "";
      $("music-track-count").textContent = `${selectedTracks} selected · Up to ${music.limit} per ZIP${availableTracks}`;
      for (const checkbox of $("music-track-items").querySelectorAll("input")) {
        checkbox.disabled = !checkbox.checked && selectedTracks >= music.limit;
      }
    }
  } else {
    $("choose-file").disabled = busy();
    $("upload-file").disabled = busy();
    showError("local-path", source?.local_path ?? "");
    const fragment = $("conversion-preset").value === "telegram-video" && Boolean(source);
    $("sticker-fragment").hidden = !fragment;
    if (!fragment || fragmentSource !== source.id) {
      clearFragmentPreview();
      if (fragment) {
        fragmentSource = source.id;
        $("sticker-start").value = "0";
        $("sticker-end").value = String(Math.min(3, source.duration || 3));
      } else fragmentSource = null;
    }
    if (fragment) {
      const selection = stickerFragment();
      $("sticker-start").disabled = busy();
      $("sticker-end").disabled = busy();
      $("preview-fragment").disabled = busy() || !selection;
      const length = source.duration > 0 ? `Source ${source.duration.toFixed(2)} s` : "Source duration unavailable";
      $("sticker-range-hint").textContent = selection ? `${(selection.end - selection.start).toFixed(2)} s selected · ${length}`
        : "Choose a fragment within the source, up to 3 seconds.";
    }
    stickerTimeline.render(fragment ? source : null, fragment ? stickerFragment() : null, busy());
    if ($("console-option")) $("console-option").hidden = !source || (mode() === "image" && !fragment);
    if (stickerInputId !== source?.id) $("sticker-shorten").hidden = true;
  }
  updateTrim();
  if (remote) $("use-conversion").disabled = working || $("use-trim").checked;
  settings();
  const needsRecording = source?.publications && !$("source-quality").value;
  $("start").disabled = !source || busy() || Boolean(needsRecording) || Boolean(music && !selectedTracks)
    || ($("use-trim").checked && !videoClip())
    || (!remote && !$("sticker-fragment").hidden && !stickerFragment());
  $("start").querySelector("span").textContent = remote
    ? (music ? "Download selected tracks as ZIP" : {album: "Download album ZIP", playlist: "Download playlist ZIP"}[mode()] ??
      (converting() ? "Download and convert" : source?.publications ? "Download selected recording" : "Download media"))
    : "Convert";
  $("action-hint").textContent = music && !selectedTracks ? "Select tracks to download" : needsRecording ? "Choose a recording first"
    : source || (remote && (!$("source-guide").hidden || !$("source-results").hidden)) ? ""
    : remote ? "Search or check a link first" : "Choose a source file";
}

function sourceProgress(percent, label) {
  const panel = $("source-progress");
  panel.hidden = false;
  panel.querySelector(".progress-text").textContent = percent === null ? label : `${label} · ${percent}%`;
  setProgress(panel.querySelector("progress"), percent);
}

function clearSource() {
  source = null;
  trimSourceId = null;
  $("use-trim").checked = false;
  recordingSource = null;
  youtubeRecordingSource = null;
  linkedRecordingSource = null;
  $("source-info").hidden = true;
  if (remote) {
    $("source-guide").hidden = true;
    $("source-results").hidden = true;
    $("linked-recording-actions").hidden = true;
    showError("recording-catalog-status", "");
    showMusicTracks(null);
    $("music-tags").checked = false;
  }
  if (remote) showPreview();
  else showLocalTools(null);
  showError("source-error", "");
  update(true);
}

async function readSource(submit, {keepGuide = false, licensedParent = null} = {}) {
  reading = true;
  if (keepGuide) {
    $("source-results").hidden = true;
    showError("source-error", "");
    update();
  } else clearSource();
  showError("job-error", "");
  sourceProgress(null, "Preparing source");
  let result;
  try {
    const {id} = await submit();
    result = await observe(id, sourceProgress);
    if (remote && result.unavailable_catalogs?.length) {
      showError("recording-catalog-status", `Catalogs unavailable during this search · ${result.unavailable_catalogs.join(", ")}`);
    }
    if (remote && Array.isArray(result.results)) {
      showSearchResults(result);
      return;
    }
    if (remote && result.guide) {
      recordingSource = result.can_find_recording ? result.id : null;
      youtubeRecordingSource = result.can_find_youtube ? result.id : null;
      $("find-recording").hidden = !recordingSource;
      $("find-youtube-recording").hidden = !youtubeRecordingSource;
      $("source-guide-text").textContent = result.guide.instructions;
      $("source-guide-link").href = result.guide.url;
      $("source-guide-link").textContent = result.source === "Yandex Music" ? "Listen on Yandex Music" : `Open in ${result.source}`;
      $("source-guide-convert").hidden = ["Spotify", "Yandex Music"].includes(result.source);
      $("source-guide").hidden = false;
      if (result.title !== result.source) {
        $("source-title").textContent = result.title;
        $("source-meta").textContent = [result.artist, result.source, duration(result.duration)].filter(Boolean).join(" · ");
        $("source-info").hidden = false;
      }
      return;
    }
    source = result;
    if (remote && source.music_collection) showMusicTracks(source.music_collection);
    $("source-title").textContent = source.title;
    const dimensions = source.width && source.height ? `${source.width} × ${source.height}` : "";
    $("source-meta").textContent = [
      source.source, source.photo_count ? `${source.photo_count} photos` : "",
      source.video_count ? `Videos: ${source.video_count}` : "",
      source.format?.toUpperCase(), dimensions, duration(source.duration),
      source.total_kbps > 0 ? `${Math.round(source.total_kbps)} kbps` : "",
      source.size == null ? "" : fileSize(source.size),
    ].filter(Boolean).join(" · ");
    $("source-info").hidden = false;
    if (!remote) showLocalTools(result);
  } catch (error) {
    showError("source-error", error.message);
  } finally {
    reading = false;
    $("source-progress").hidden = true;
    update(true);
    if (remote) showPreview(result);
    if (licensedParent) {
      linkedRecordingSource = licensedParent;
      $("linked-recording-actions").hidden = false;
    }
  }
}

function showSearchResults(result) {
  const count = result.results.length;
  const licensedParent = result.source === "YouTube Music / YouTube" ? recordingSource : null;
  $("search-heading").textContent = `${result.source} results (${count})`;
  const menu = $("search-menu");
  menu.open = Boolean(count);
  menu.hidden = !count;
  showError("search-note", result.search_note ?? (count ? "" : "No results. Try a different title or paste a link."));
  $("search-items").replaceChildren(...result.results.map(({title, artist, kind, url, album, seconds, match, version_match}) => {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.className = "button outline";
    button.type = "button";
    button.textContent = title;
    const description = [artist, album, kind, duration(seconds), match].filter(Boolean).join(" · ");
    if (description) {
      const byline = document.createElement("span");
      byline.className = "hint";
      byline.textContent = description;
      button.append(byline);
    }
    button.addEventListener("click", () => {
      if (busy()) return;
      $("source-url").value = url;
      runSource(version_match === "exact" ? licensedParent : null);
    });
    item.append(button);
    return item;
  }));
  $("source-results").hidden = false;
  if (count) $("search-heading").focus();
}

function runSource(licensedParent = null) {
  if (busy()) return;
  const text = $("source-url").value.trim();
  if (!text) return;
  if (isUrlInput(text)) {
    const address = sourceAddress(text);
    if (address) selectPlatform(platformFor(address));
    readSource(() => api("/api/inspect", {url: address?.href ?? text}), {licensedParent});
  } else {
    readSource(() => api("/api/search", {query: text, platform: activePlatform?.id ?? "youtube"}));
  }
}

function showLocalTools(result) {
  const preview = $("local-preview");
  preview.hidden = !result?.local_preview;
  const image = preview.querySelector("img");
  if (result?.local_preview) image.src = `/api/local-preview/${result.id}`;
  else image.removeAttribute("src");
  const fields = Object.entries(result?.details ?? {});
  $("file-details").replaceChildren(...fields.flatMap(([label, value]) => {
    const term = document.createElement("dt");
    term.textContent = label;
    const definition = document.createElement("dd");
    definition.textContent = value;
    return [term, definition];
  }));
  $("local-tools").hidden = !fields.length && !result?.can_fingerprint;
  $("local-tools").open = false;
  $("fingerprint-start").hidden = !result?.can_fingerprint;
  $("fingerprint-start").disabled = false;
  $("fingerprint-result").hidden = true;
  showError("fingerprint-status", "");
}

async function calculateFingerprint() {
  const parent = source?.id;
  if (!parent) return;
  $("fingerprint-start").disabled = true;
  showError("fingerprint-status", "Calculating audio fingerprint…");
  try {
    const {id} = await api("/api/fingerprint", {source: parent});
    const result = await observe(id, () => {});
    if (source?.id !== parent) return;
    $("fingerprint-result").querySelector("textarea").value = result.fingerprint;
    $("fingerprint-result").hidden = false;
    showError("fingerprint-status", "");
  } catch (error) {
    if (source?.id === parent) showError("fingerprint-status", error.message);
  } finally {
    if (source?.id === parent) $("fingerprint-start").disabled = false;
  }
}

function uploadFile(file) {
  const body = new FormData();
  body.append("file", file);
  return uploadJob("/api/upload", body, sourceProgress);
}

function pickFile(file) {
  if (!file || busy()) return;
  if (file.size > 2 * 1024 ** 3) {
    clearSource();
    showError("source-error", "Use Choose on disk for files larger than 2 GiB.");
    return;
  }
  readSource(() => uploadFile(file));
}

function outcomeProgress(percent, label) {
  $("job-panel").hidden = false;
  $("job-title").textContent = label;
  $("job-percent").textContent = percent === null ? "" : `${percent}%`;
  setProgress($("job-bar"), percent);
}

function resetOutcome() {
  webpResultId = null;
  stickerResultId = null;
  stickerInputId = null;
  desktopSaveId = null;
  $("save-on-disk").hidden = true;
  $("sticker-adjustments").hidden = true;
  $("save").hidden = true;
  $("offer-png").hidden = true;
  $("save-original-webp").hidden = true;
  $("save-lyrics").hidden = true;
  $("job-detail").textContent = "";
  showError("job-error", "");
}

async function showOutcome(id) {
  const result = await observe(id, outcomeProgress);
  outcomeProgress(100, "File ready");
  const count = result.requested_tracks ? ` · Saved ${result.saved_tracks} of ${result.requested_tracks} tracks` : "";
  const size = result.sticker_limit ? `${result.size.toLocaleString()} B` : fileSize(result.size);
  $("job-detail").textContent = `${result.saved_path ?? result.name} · ${size}${count}`;
  const oversized = result.sticker_limit && result.size > result.sticker_limit;
  if (result.url) $("save").href = result.url;
  $("save").hidden = !result.url || Boolean(result.desktop_save || result.saved_path);
  $("save").querySelector("span").textContent = oversized ? "Save as is" : result.offer_png ? "Save WebP" : "Save file";
  desktopSaveId = result.desktop_save && !result.saved_path ? id : null;
  $("save-on-disk").hidden = !desktopSaveId;
  $("save-on-disk").textContent = oversized ? "Save as is to destination" : "Save to destination";
  stickerResultId = oversized ? id : null;
  stickerInputId = result.sticker_source ?? null;
  $("sticker-adjustments").hidden = !oversized;
  if (oversized) {
    $("sticker-size-note").textContent = `Over Telegram’s ${result.sticker_limit.toLocaleString()} B limit. Choose an adjustment or save as is.`;
    $("sticker-fit").textContent = result.sticker_video ? "Fit with a lower bitrate" : "Reduce artwork to fit PNG";
    $("sticker-fps").hidden = !result.sticker_video;
    $("sticker-shorten").hidden = !result.sticker_video || source?.id !== result.sticker_source;
  }
  webpResultId = result.offer_png ? id : null;
  $("offer-png").hidden = !webpResultId;
  $("save-original-webp").hidden = !result.original_webp_url;
  if (result.original_webp_url) $("save-original-webp").href = result.original_webp_url;
  $("save-lyrics").hidden = !result.lyrics_url;
  if (result.lyrics_url) $("save-lyrics").href = result.lyrics_url;
}

function numberField(id) {
  const field = $(id);
  return field.disabled || field.value === "" ? null : Number(field.value);
}

function makeOutput() {
  const preset = $("conversion-preset")?.value;
  if (preset) return {preset, ...(preset === "telegram-video" ? stickerFragment() : {})};
  return converting() ? {
    format: $("format").value, quality: $("quality").value, target: numberField("target"),
    dimension: numberField(mode() === "image" ? "image-size" : "resolution"),
    fps: numberField("fps"), rate: numberField("rate"), channels: numberField("channels"), clip: videoClip(),
  } : null;
}

if (remote) {
  prefillBrowserSource();
  updatePlatform();
  $("source-form").addEventListener("submit", (event) => {
    event.preventDefault();
    runSource();
  });
  for (const platform of platformCards) {
    platform.button.addEventListener("click", () => {
      if (activePlatform !== platform || clickedPlatform !== platform) {
        const changed = activePlatform !== platform;
        selectPlatform(platform);
        clickedPlatform = platform;
        if (changed) clearSource();
        return;
      }
      const address = sourceAddress($("source-url").value.trim());
      const destination = address && platformFor(address) === platform ? address.href : platform.home;
      window.open(destination, "_blank", "noopener,noreferrer");
    });
  }
  $("source-url").addEventListener("input", () => {
    updatePlatform();
    clearSource();
  });
  $("find-recording").addEventListener("click", () => {
    const sourceId = recordingSource;
    if (sourceId && !busy()) readSource(() => api("/api/recordings", {source: sourceId}));
  });
  $("find-youtube-recording").addEventListener("click", () => {
    const sourceId = youtubeRecordingSource;
    if (sourceId && !busy()) readSource(() => api("/api/youtube-recordings", {source: sourceId}), {keepGuide: true});
  });
  $("find-linked-recording").addEventListener("click", () => {
    const sourceId = linkedRecordingSource;
    if (sourceId && !busy()) readSource(() => api("/api/recordings", {source: sourceId}));
  });
  $("search-menu").addEventListener("keydown", (event) => {
    if (event.key === "Escape" && $("search-menu").open) {
      $("search-menu").open = false;
      $("search-heading").focus();
    }
  });
  $("source-quality").addEventListener("change", () => {
    update();
    if (source?.publications || ["Vimeo", "Instagram", "TikTok"].includes(source?.source)) showPreview();
  });
  $("use-conversion").addEventListener("change", () => update());
  $("music-track-items").addEventListener("change", () => update());
} else {
  $("conversion-preset").addEventListener("change", () => update(true));
  $("fingerprint-start").addEventListener("click", calculateFingerprint);
  $("choose-file").addEventListener("click", () => {
    if (!busy()) readSource(() => api("/api/desktop-file", {}));
  });
  $("upload-file").addEventListener("click", () => $("local-file").click());
  for (const input of [$("sticker-start"), $("sticker-end")]) input.addEventListener("input", () => {
    clearFragmentPreview();
    update();
    const fragment = stickerFragment();
    if (fragment) stickerTimeline.seek(input === $("sticker-start") ? fragment.start : fragment.end);
  });
  $("preview-fragment").addEventListener("click", async () => {
    const range = stickerFragment();
    if (!source || busy() || !range) return;
    $("sticker-source").pause();
    working = true;
    update();
    clearFragmentPreview();
    try {
      const {id} = await api("/api/sticker-preview", {source: source.id, ...range});
      const result = await observe(id, (_, label) => showError("fragment-status", label));
      const player = $("fragment-player");
      player.src = result.url;
      player.hidden = false;
      showError("fragment-status", "");
      player.play().catch(() => {});
    } catch (error) {
      showError("fragment-status", error.message);
    } finally {
      working = false;
      update();
    }
  });
  $("sticker-source").addEventListener("play", () => $("fragment-player").pause());
  for (const id of ["quality", "fps", "resolution", "rate", "channels", "image-size"]) {
    $(id).addEventListener("change", settings);
  }
  $("local-file").addEventListener("change", (event) => {
    pickFile(event.target.files[0]);
    event.target.value = "";
  });
  const dropzone = $("dropzone");
  for (const type of ["dragover", "dragleave", "drop"]) {
    dropzone.addEventListener(type, (event) => {
      event.preventDefault();
      dropzone.classList.toggle("dragging", type === "dragover" && !busy());
      if (type === "drop") pickFile(event.dataTransfer.files[0]);
    });
  }
}

for (const input of modeInputs) input.addEventListener("change", () => {
  if (!remote) $("conversion-preset").value = "";
  update(true);
  if (remote && ["Instagram", "TikTok"].includes(source?.source)) showPreview();
});
$("use-trim").addEventListener("change", () => {
  if (remote && $("use-trim").checked && !$("use-conversion").checked) {
    $("use-conversion").checked = true;
    trimEnabledConversion = true;
  }
  update();
});
for (const id of ["trim-start", "trim-end"]) $(id).addEventListener("input", () => {
  update();
  const clip = videoClip();
  if (clip) trimTimeline.seek(id === "trim-start" ? clip.start : clip.end);
});
$("format").addEventListener("change", settings);
$("target").addEventListener("input", settings);
$("operation-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!source || busy() || (remote && !$("source-quality").value)) return;
  const data = {source: source.id, mode: mode(), output: makeOutput()};
  if (remote) {
    data.choice = $("source-quality").value;
    if (source.music_collection) data.tracks = chosenTracks();
    if (!$("music-tags").disabled && $("music-tags").checked) data.music_tags = true;
  } else data.console = Boolean($("conversion-console")?.checked);
  runOperation(remote ? "/api/download" : "/api/convert", data);
});

$("offer-png").addEventListener("click", () => {
  if (webpResultId && !busy()) runOperation("/api/result-to-png", {source: webpResultId}, webpResultId);
});

for (const [id, variant] of [["sticker-fit", "fit"], ["sticker-fps", "fps"]]) {
  $(id).addEventListener("click", () => {
    if (stickerResultId && !busy()) runOperation("/api/sticker-fit", {source: stickerResultId, variant}, stickerResultId);
  });
}

$("sticker-shorten").addEventListener("click", () => {
  if (!source || source.id !== stickerInputId || busy() || !$("conversion-preset")) return;
  $("conversion-preset").value = "telegram-video";
  update();
  const fragment = stickerFragment();
  if (fragment) $("sticker-end").value = String(Number((fragment.start + (fragment.end - fragment.start) * 0.75).toFixed(6)));
  clearFragmentPreview();
  update();
  $("sticker-end").focus();
});

$("save-on-disk").addEventListener("click", async () => {
  if (!desktopSaveId || busy()) return;
  const id = desktopSaveId;
  working = true;
  update();
  try {
    await api("/api/sticker-save", {source: id});
    await showOutcome(id);
  } catch (error) {
    showError("job-error", error.message);
  } finally {
    working = false;
    update();
  }
});

async function runOperation(endpoint, data, previous = null) {
  working = true;
  update();
  resetOutcome();
  outcomeProgress(null, "Preparing job");
  try {
    const {id} = await api(endpoint, data);
    sessionStorage.setItem(jobKey, id);
    await showOutcome(id);
  } catch (error) {
    if (previous) {
      sessionStorage.setItem(jobKey, previous);
      await showOutcome(previous).catch(() => { $("job-panel").hidden = true; });
    } else {
      sessionStorage.removeItem(jobKey);
      $("job-panel").hidden = true;
    }
    showError("job-error", error.message);
  } finally {
    working = false;
    update();
  }
}

update(true);
const lastJob = sessionStorage.getItem(jobKey);
if (lastJob) {
  working = true;
  update();
  showOutcome(lastJob).catch((error) => {
    sessionStorage.removeItem(jobKey);
    $("job-panel").hidden = true;
    showError("job-error", error.message);
  }).finally(() => {
    working = false;
    update();
  });
}
