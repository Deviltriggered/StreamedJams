"use strict";

class VideoTimeline {
  constructor(container, change, {limit = 3, namespace = "sticker", remoteVideo = null} = {}) {
    this.container = container;
    this.change = change;
    this.track = container.querySelector(".timeline-track");
    this.handles = [...this.track.querySelectorAll("input")];
    this.position = container.querySelector("[data-position]");
    this.duration = container.querySelector("[data-duration]");
    this.video = document.getElementById(`${namespace}-source`);
    this.still = document.getElementById(`${namespace}-still`);
    this.status = document.getElementById(`${namespace}-monitor-status`);
    this.remoteVideo = remoteVideo;
    this.limit = limit;
    this.length = 0;
    this.sourceId = null;
    this.cursor = 0;
    this.useStill = false;
    this.track.addEventListener("pointerdown", (event) => this.startDrag(event));
    this.track.addEventListener("pointermove", (event) => this.drag(event));
    this.track.addEventListener("lostpointercapture", () => { this.dragged = null; });
    for (const [index, handle] of this.handles.entries()) {
      handle.addEventListener("input", () => this.move(index, handle.valueAsNumber));
      handle.addEventListener("keydown", (event) => this.keyboard(event, index));
    }
    this.video?.addEventListener("loadedmetadata", () => {
      this.status.hidden = true;
      this.seek(this.cursor);
    });
    this.video?.addEventListener("timeupdate", () => {
      if (!this.video.seeking && !this.useStill) this.showPosition(this.video.currentTime);
    });
    this.video?.addEventListener("error", () => {
      if (this.sourceId && !this.useStill && this.video.hasAttribute("src")) this.switchToStill();
    });
  }

  static time(second, precision = false) {
    const centiseconds = Math.round(second * 100);
    const minutes = Math.floor(centiseconds / 6000);
    const seconds = String(Math.floor(centiseconds / 100) % 60).padStart(2, "0");
    const fraction = String(centiseconds % 100).padStart(2, "0");
    return minutes + ":" + seconds + (precision ? "." + fraction : "");
  }

  render(source, selection, disabled) {
    const nextId = source?.id ?? null;
    this.length = Number.isFinite(source?.duration) ? source.duration : 0;
    if (!this.video && this.sourceId !== nextId) {
      this.sourceId = nextId;
      this.showPosition(0);
    } else if (this.sourceId !== nextId) {
      this.sourceId = nextId;
      clearTimeout(this.stillTimer);
      this.frameGeneration = (this.frameGeneration || 0) + 1;
      this.video.pause();
      this.video.removeAttribute("src");
      this.video.load();
      this.video.hidden = true;
      this.still.hidden = true;
      this.still.removeAttribute("src");
      this.status.hidden = true;
      this.useStill = false;
      this.showPosition(0);
      if (source?.kind === "video" && ["mp4", "mov", "webm", "ogg"].includes(source.format)) {
        this.status.textContent = "Loading source preview…";
        this.status.hidden = false;
        this.video.hidden = false;
        this.video.src = "/api/sticker-source/" + nextId;
      } else if (source) {
        this.switchToStill();
      }
    }
    this.container.hidden = !this.length;
    if (!this.length) return;
    this.duration.textContent = VideoTimeline.time(this.length, true);
    for (const handle of this.handles) {
      handle.max = this.length;
      handle.disabled = disabled;
    }
    if (selection) {
      this.handles[0].value = selection.start;
      this.handles[1].value = selection.end;
    }
    for (const handle of this.handles) {
      handle.setAttribute("aria-valuetext", VideoTimeline.time(handle.valueAsNumber, true));
    }
    this.track.style.setProperty("--left", this.handles[0].valueAsNumber / this.length * 100 + "%");
    this.track.style.setProperty("--right", this.handles[1].valueAsNumber / this.length * 100 + "%");
  }

  startDrag(event) {
    if (event.button !== 0 || this.handles[0].disabled || this.dragged != null) return;
    const value = this.pointerTime(event);
    const hit = this.handles.indexOf(event.target);
    const rect = this.track.getBoundingClientRect();
    this.dragged = hit >= 0 ? hit : Number(event.clientY >= rect.top + rect.height / 2);
    this.handles[this.dragged].focus({preventScroll: true});
    this.track.setPointerCapture(event.pointerId);
    event.preventDefault();
    if (hit < 0) this.move(this.dragged, value);
  }

  drag(event) {
    if (this.dragged != null && this.track.hasPointerCapture(event.pointerId) && !this.handles[0].disabled) {
      this.move(this.dragged, this.pointerTime(event));
    }
  }

  pointerTime(event) {
    const rect = this.track.querySelector(".timeline-scale").getBoundingClientRect();
    return Math.round((event.clientX - rect.left) / rect.width * this.length * 100) / 100;
  }

  keyboard(event, index) {
    const steps = {ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1, PageDown: -10, PageUp: 10};
    let next;
    if (event.key === "Home" || event.key === "End") next = event.key === "Home" ? 0 : this.length;
    else if (event.key in steps) next = this.handles[index].valueAsNumber + steps[event.key] * (event.shiftKey ? 1 : 0.1);
    else return;
    event.preventDefault();
    this.move(index, Math.round(next * 1000) / 1000);
  }

  move(index, next) {
    let [start, end] = this.handles.map((handle) => handle.valueAsNumber);
    const width = end - start;
    const gap = Math.min(0.01, this.length / 2);
    if (index === 0) {
      start = Math.max(0, Math.min(next, this.length - gap));
      end = start >= end ? Math.min(this.length, start + width) : Math.min(end, start + this.limit);
      end = Math.max(end, start + gap);
    } else {
      end = Math.max(gap, Math.min(next, this.length));
      start = end <= start ? Math.max(0, end - width) : Math.max(start, end - this.limit);
      start = Math.min(start, end - gap);
    }
    this.change(start, end);
    this.seek(index === 0 ? start : end);
  }

  showPosition(second) {
    this.cursor = second;
    this.position.textContent = VideoTimeline.time(second, true);
    this.track.style.setProperty("--position", Math.min(100, second / (this.length || 1) * 100) + "%");
  }

  seek(second) {
    this.showPosition(second);
    if (this.useStill) {
      clearTimeout(this.stillTimer);
      this.stillTimer = setTimeout(() => this.loadStill(), 110);
      return;
    }
    const video = this.video ?? this.remoteVideo?.();
    if (video?.readyState >= HTMLMediaElement.HAVE_METADATA) {
      video.pause();
      video.currentTime = Math.min(second, Math.max(0, video.duration - 0.04));
    }
  }

  switchToStill() {
    this.useStill = true;
    this.video.hidden = true;
    this.video.removeAttribute("src");
    this.video.load();
    this.status.textContent = "Loading source frame…";
    this.status.hidden = false;
    this.loadStill();
  }

  loadStill() {
    if (!this.useStill || this.framePending) return;
    this.framePending = true;
    const generation = this.frameGeneration;
    const second = this.cursor;
    const frame = new Image();
    const finish = (loaded) => {
      this.framePending = false;
      if (generation === this.frameGeneration) {
        this.status.hidden = loaded;
        this.status.textContent = "Frame unavailable at this position. Try another point or preview the fragment.";
        if (loaded) {
          frame.id = this.still.id;
          frame.alt = this.still.alt;
          this.still.replaceWith(frame);
          this.still = frame;
        }
      }
      if (generation !== this.frameGeneration || second !== this.cursor) this.loadStill();
    };
    frame.onload = () => finish(true);
    frame.onerror = () => finish(false);
    frame.src = "/api/sticker-frame/" + this.sourceId + "?time=" + second;
  }
}
