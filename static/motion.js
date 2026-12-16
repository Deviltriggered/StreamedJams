"use strict";

(() => {
  const taskbar = document.querySelector(".taskbar");
  const main = document.querySelector("main");
  const menu = document.getElementById("start-menu");
  const sound = document.getElementById("desktop-sounds");
  const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)");
  const AudioContext = window.AudioContext || window.webkitAudioContext;
  const soundEvents = new Set(sound.dataset.soundEvents.split(" ").filter(Boolean));
  const canPlay = Boolean(AudioContext || soundEvents.size);
  const notesByEvent = {
    start: [[523, .07], [784, .13]],
    click: [[430, .045]],
    success: [[523, .055], [659, .11]],
    error: [[330, .09], [220, .15]],
  };
  const preference = "streamedjams-interface-sounds";
  let enabled = false;
  let synth, leaving, sample;

  try {
    const stored = localStorage.getItem(preference) ?? localStorage.getItem("mediaforma-interface-sounds");
    enabled = canPlay && stored === "on";
  } catch {}
  sound.disabled = !canPlay;

  function reflectSound() {
    sound.setAttribute("aria-pressed", String(enabled));
    sound.querySelector("span").textContent = enabled ? "Sound on" : "Sound off";
  }

  function playTone(event, interactive) {
    if (!enabled || !AudioContext || (!interactive && synth?.state !== "running")) return;
    try {
      synth ??= new AudioContext();
      if (interactive && synth.state !== "running") synth.resume().catch(() => {});
      let start = synth.currentTime;
      for (const [frequency, length] of notesByEvent[event]) {
        const oscillator = synth.createOscillator();
        const gain = synth.createGain();
        oscillator.type = "triangle";
        oscillator.frequency.value = frequency;
        gain.gain.setValueAtTime(0.001, start);
        gain.gain.exponentialRampToValueAtTime(0.073, start + 0.008);
        gain.gain.exponentialRampToValueAtTime(0.001, start + length);
        oscillator.connect(gain).connect(synth.destination);
        oscillator.onended = () => { oscillator.disconnect(); gain.disconnect(); };
        oscillator.start(start);
        oscillator.stop(start + length);
        start += length;
      }
    } catch {
      // Audio can be unavailable in some browser sessions.
    }
  }

  function play(event, interactive = false) {
    if (!enabled || (!interactive && !navigator.userActivation?.hasBeenActive)) return;
    if (!soundEvents.has(event)) return playTone(event, interactive);
    sample?.pause();
    const current = new Audio("/api/desktop-sound/" + event);
    sample = current;
    current.volume = .32;
    current.play().catch(() => {
      if (sample === current) playTone(event, interactive);
    });
  }

  reflectSound();
  sound.addEventListener("click", () => {
    enabled = !enabled;
    try { localStorage.setItem(preference, enabled ? "on" : "off"); } catch {}
    reflectSound();
    if (enabled) play("start", true);
    else {
      sample?.pause();
      sample = null;
      if (synth?.state === "running") synth.suspend().catch(() => {});
    }
  });

  document.addEventListener("click", (event) => {
    if (!menu.contains(event.target)) menu.open = false;
    const control = event.target.closest("button, summary, .task-buttons a, .start-links a, a.button");
    if (control && control !== sound && !control.disabled) play("click", true);
  }, {capture: true});
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && menu.open) {
      menu.open = false;
      menu.querySelector("summary").focus();
    }
  });
  document.addEventListener("streamedjams-job-result", (event) => {
    play(event.detail ? "success" : "error");
  });

  taskbar.addEventListener("click", async (event) => {
    const link = event.target.closest("nav a[href]");
    if (!link || link.origin !== location.origin || link.href === location.href || reduceMotion.matches ||
        !main.animate || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    menu.open = false;
    leaving?.cancel();
    leaving = main.animate(
      [{opacity: 1, transform: "translateY(0)"}, {opacity: 0, transform: "translateY(9px) scale(.992)"}],
      {duration: 130, easing: "steps(5, end)", fill: "forwards"}
    );
    try { await leaving.finished; location.assign(link.href); } catch {}
  });
  window.addEventListener("pageshow", () => leaving?.cancel());
})();
