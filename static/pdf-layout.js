"use strict";

class PdfLayout {
  constructor(grid, status, reset, change) {
    this.grid = grid;
    this.status = status;
    this.reset = reset;
    this.change = change;
    this.preview = null;
    this.pages = [];
    this.drag = null;
    this.uid = 0;
    reset.addEventListener("click", () => { this.restore(); this.change(); });
    grid.addEventListener("pointermove", (event) => this.dragMove(event));
    grid.addEventListener("pointerup", (event) => this.dragEnd(event, true));
    grid.addEventListener("pointercancel", (event) => this.dragEnd(event, false));
  }

  load(preview) {
    this.preview = preview;
    this.restore();
  }

  restore() {
    this.pages = Array.from({length: this.preview?.count ?? 0}, (_, index) =>
      ({key: this.uid++, index, rotation: 0}));
    this.drag = null;
  }

  layout() {
    return this.pages.map(({index, rotation}) => ({index, rotation}));
  }

  control(icon, label, action, disabled = false) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "page-control";
    button.textContent = icon;
    button.title = label;
    button.setAttribute("aria-label", label);
    button.disabled = disabled;
    if (action) button.addEventListener("click", action);
    return button;
  }

  focus(key, action) {
    const tile = this.grid.querySelector(`[data-key="${key}"]`);
    const target = tile?.querySelector(`[data-action="${action}"]:not(:disabled)`) ?? tile?.querySelector(".page-grip");
    (target ?? this.reset).focus();
  }

  move(from, to, action = "move") {
    if (from === to || to < 0 || to >= this.pages.length) return;
    const before = new Map([...this.grid.children].map((tile) => [tile.dataset.key, tile.getBoundingClientRect()]));
    const [page] = this.pages.splice(from, 1);
    this.pages.splice(to, 0, page);
    this.change();
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
      for (const tile of this.grid.children) {
        const previous = before.get(tile.dataset.key);
        const current = tile.getBoundingClientRect();
        if (previous && (previous.x !== current.x || previous.y !== current.y)) {
          tile.animate([{transform: `translate(${previous.x - current.x}px,${previous.y - current.y}px)`},
            {transform: "translate(0,0)"}], {duration: 210, easing: "cubic-bezier(.2,.75,.25,1)"});
        }
      }
    }
    this.focus(page.key, action);
  }

  dragStart(event, index, card) {
    if (event.button !== 0 || this.drag || event.target.closest("button:disabled")) return;
    card.querySelector(".page-grip").focus({preventScroll: true});
    event.currentTarget.setPointerCapture(event.pointerId);
    this.drag = {card, index, id: event.pointerId, x: event.clientX, y: event.clientY, over: null};
  }

  dragMove(event) {
    const drag = this.drag;
    if (!drag || drag.id !== event.pointerId) return;
    if (!drag.started && Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 6) return;
    drag.started = true;
    drag.card.classList.add("page-dragging");
    const hovered = document.elementFromPoint(event.clientX, event.clientY)?.closest("[data-slot]");
    drag.over?.classList.remove("page-drop-target");
    drag.over = hovered?.parentNode === this.grid ? hovered : null;
    if (drag.over !== drag.card) drag.over?.classList.add("page-drop-target");
    if (event.clientY < 65) window.scrollBy(0, -18);
    else if (event.clientY > window.innerHeight - 55) window.scrollBy(0, 18);
  }

  dragEnd(event, commit) {
    const drag = this.drag;
    if (!drag || drag.id !== event.pointerId) return;
    drag.over?.classList.remove("page-drop-target");
    drag.card.classList.remove("page-dragging");
    this.drag = null;
    if (commit && drag.started && drag.over) this.move(drag.index, Number(drag.over.dataset.slot));
  }

  render(busy) {
    this.grid.replaceChildren();
    const count = this.pages.length;
    this.status.textContent = count ? `Output pages: ${count}` : "Add at least one page before saving.";
    this.reset.disabled = busy || (count === this.preview?.count &&
      this.pages.every((page, index) => page.index === index && !page.rotation));
    this.pages.forEach((page, index) => {
      const card = document.createElement("li");
      card.className = "page-tile";
      card.dataset.slot = index;
      card.dataset.key = page.key;
      const original = page.index + 1;
      const grip = this.control("⠿", `Move page ${original}`, null, busy);
      grip.classList.add("page-grip");
      grip.dataset.action = "move";
      grip.addEventListener("pointerdown", (event) => this.dragStart(event, index, card));
      grip.addEventListener("keydown", (event) => {
        const offset = {ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1}[event.key];
        if (offset) {
          event.preventDefault();
          this.move(index, index + offset);
        }
      });
      const image = document.createElement("img");
      image.loading = "lazy";
      image.draggable = false;
      image.alt = `Page ${original}`;
      image.src = `/api/pdf/preview/${this.preview.id}/${this.preview.document}/${page.index}`;
      image.className = `page-turn-${page.rotation}`;
      const preview = document.createElement("div");
      preview.className = "page-preview";
      preview.append(image, grip);
      if (!busy) preview.addEventListener("pointerdown", (event) => {
        if (event.target !== grip && event.pointerType === "mouse") this.dragStart(event, index, card);
      });
      const caption = document.createElement("p");
      caption.className = "page-caption";
      const label = () => `${index + 1} · Page ${original}${page.rotation ? ` · ${page.rotation}°` : ""}`;
      caption.textContent = label();
      const actions = document.createElement("div");
      actions.className = "page-actions";
      const back = this.control("←", `Move page ${original} back`,
        () => this.move(index, index - 1, "back"), busy || index === 0);
      back.dataset.action = "back";
      const next = this.control("→", `Move page ${original} forward`,
        () => this.move(index, index + 1, "next"), busy || index === count - 1);
      next.dataset.action = "next";
      const rotate = this.control("↻", `Rotate page ${original} clockwise`, () => {
        const before = page.rotation;
        page.rotation = (page.rotation + 90) % 360;
        image.className = `page-turn-${page.rotation}`;
        caption.textContent = label();
        this.reset.disabled = false;
        if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
          image.animate([{transform: `rotate(${before}deg)`}, {transform: `rotate(${before + 90}deg)`}],
            {duration: 190, easing: "cubic-bezier(.2,.75,.25,1)"});
        }
      }, busy);
      rotate.dataset.action = "rotate";
      const duplicate = this.control("⧉", `Duplicate page ${original}`, () => {
        const copy = {...page, key: this.uid++};
        this.pages.splice(index + 1, 0, copy);
        this.change();
        this.focus(copy.key, "move");
      }, busy || count >= this.preview.max_pages);
      const remove = this.control("×", `Remove page ${original}`, () => {
        this.pages.splice(index, 1);
        this.change();
        this.focus(this.pages[Math.min(index, count - 2)]?.key, "move");
      }, busy);
      actions.append(back, next, rotate, duplicate, remove);
      card.append(preview, caption, actions);
      this.grid.append(card);
    });
  }
}
