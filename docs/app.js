(() => {
  const SCENARIOS = {
    devices: {
      prompt:
        "Turn off the downstairs lights, arm night mode, and tell me if any doors are still unlocked.",
      steps: [
        { label: "Checked 14 lights & 3 locks", detail: "live state" },
        { label: "Turned off downstairs_lights", detail: "6 entities" },
        { label: "Armed alarm_control_panel.home", detail: "armed_night" },
      ],
      reply:
        "<p>Downstairs lights are off and <strong>Night Mode</strong> is armed.</p>" +
        "<p>One heads-up: <strong>Back Porch Door</strong> is still unlocked (battery 84%). Want me to lock it now?</p>",
      code: null,
    },
    dashboards: {
      prompt:
        "Build a custom 3D WebGL floorplan dashboard under /local/floorplan/ wired to my live lights and temps, and verify tablet + TV layouts.",
      steps: [
        { label: "Built /homeassistant/www/floorplan/index.html", detail: "WebGL + HA WS" },
        { label: "Added Lovelace sidebar panel", detail: "live" },
        { label: "Verified 1280×800 & 1920×1080 renders", detail: "0 JS errors" },
      ],
      reply:
        "<p>Your custom <strong>3D Floorplan</strong> dashboard is live at <code>/local/floorplan/</code> and pinned to your Home Assistant sidebar.</p>" +
        "<p>Rendered cleanly in headless WebGL with live room toggles and zero overlapping labels.</p>",
      code:
        '<span class="add">+ /local/floorplan/index.html</span> <span class="muted">(Three.js + HA WebSocket)</span>\n' +
        '<span class="add">+ ha-browser shot</span> <span class="muted">1280×800 ✓ · 1920×1080 ✓ · WebGL ✓</span>',
    },
    config: {
      prompt:
        "Add a bedtime automation that dims the hallway to 15% after 10pm and validate the YAML before reloading.",
      steps: [
        { label: "Edited /homeassistant/automations.yaml", detail: "+14 lines" },
        { label: "Validated Home Assistant config", detail: "0 errors" },
        { label: "Reloaded automations", detail: "live" },
      ],
      reply:
        "<p>Added <strong>Hallway Bedtime Dim</strong>, validated your configuration cleanly, and reloaded automations.</p>",
      code:
        '<span class="add">+ alias: Hallway Bedtime Dim</span>\n' +
        '<span class="add">+ trigger: { platform: time, at: "22:00:00" }</span>\n' +
        '<span class="add">+ action: light.turn_on (brightness_pct: 15)</span>',
    },
    backup: {
      prompt:
        "Take a full Home Assistant backup right now, verify it finished, and check which updates are pending.",
      steps: [
        { label: "Created Supervisor full backup", detail: "418 MB" },
        { label: "Verified backup archive", detail: "healthy" },
        { label: "Checked Core & App updates", detail: "2 available" },
      ],
      reply:
        "<p>Full backup <strong>Pre-Update Snapshot</strong> completed and verified on disk.</p>" +
        "<p>You have <strong>2 non-breaking updates</strong> waiting (Matter Server and ESPHome). Ready whenever you want to apply them.</p>",
      code: null,
    },
    diagnose: {
      prompt:
        "Why did my living room motion lights stop triggering last night?",
      steps: [
        { label: "Inspected automation trace", detail: "last run 21:14" },
        { label: "Scanned Home Assistant core logs", detail: "1 warning" },
        { label: "Checked sensor.living_motion", detail: "unavailable" },
      ],
      reply:
        "<p>Your automation is fine — <strong>Living Room Motion</strong> dropped off Zigbee at 21:18 after reporting <strong>4% battery</strong>.</p>" +
        "<p>I can add a low-battery notification rule for all motion sensors once you swap the cell.</p>",
      code:
        '<span class="muted">21:18:04 WARNING</span> Zigbee device living_motion offline (last battery: 4%)',
    },
  };

  const ORDER = ["devices", "dashboards", "config", "backup", "diagnose"];
  const CYCLE_MS = 5000;
  const reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const wrapEl = document.getElementById("showcase-wrap");
  const tabs = document.querySelectorAll(".scenario-tab");
  const bodyEl = document.getElementById("showcase-body");
  const promptEl = document.getElementById("showcase-prompt");
  const stepsEl = document.getElementById("showcase-steps");
  const replyEl = document.getElementById("showcase-reply");

  let currentIdx = 0;
  let cycleTimer = null;
  let remainingMs = CYCLE_MS;
  let cycleStartedAt = 0;
  let paused = false;

  if (wrapEl) {
    wrapEl.style.setProperty("--cycle-ms", `${CYCLE_MS}ms`);
  }

  function clearCycleTimer() {
    if (cycleTimer !== null) {
      window.clearTimeout(cycleTimer);
      cycleTimer = null;
    }
  }

  function scheduleNext(delayMs) {
    if (reducedMotion || paused) return;
    clearCycleTimer();
    remainingMs = delayMs;
    cycleStartedAt = Date.now();
    cycleTimer = window.setTimeout(() => {
      currentIdx = (currentIdx + 1) % ORDER.length;
      renderScenario(ORDER[currentIdx], true);
    }, delayMs);
  }

  function renderScenario(key, restartTimer) {
    const item = SCENARIOS[key];
    if (!item || !bodyEl) return;

    const idx = ORDER.indexOf(key);
    if (idx !== -1) currentIdx = idx;

    tabs.forEach((btn) => {
      const active = btn.dataset.scenario === key;
      btn.classList.remove("active");
      btn.setAttribute("aria-selected", active ? "true" : "false");
      if (active) {
        // Force reflow so the bottom progress bar cleanly restarts on every switch
        void btn.offsetWidth;
        btn.classList.add("active");
      }
    });

    bodyEl.classList.add("switching");
    window.setTimeout(() => {
      promptEl.textContent = item.prompt;
      stepsEl.innerHTML = item.steps
        .map(
          (step) =>
            `<div class="agent-step">` +
            `<span class="agent-step-left"><span class="step-check">✓</span><span>${step.label}</span></span>` +
            `<span class="step-detail">${step.detail}</span>` +
            `</div>`
        )
        .join("");

      replyEl.innerHTML = item.reply + (item.code ? `<div class="msg-code">${item.code}</div>` : "");
      bodyEl.classList.remove("switching");
    }, 110);

    if (restartTimer) {
      remainingMs = CYCLE_MS;
      scheduleNext(CYCLE_MS);
    }
  }

  function pauseCycle() {
    if (paused || reducedMotion) return;
    paused = true;
    clearCycleTimer();
    const elapsed = Date.now() - cycleStartedAt;
    remainingMs = Math.max(400, remainingMs - elapsed);
    if (wrapEl) wrapEl.classList.add("paused");
  }

  function resumeCycle() {
    if (!paused || reducedMotion) return;
    paused = false;
    if (wrapEl) wrapEl.classList.remove("paused");
    scheduleNext(remainingMs);
  }

  tabs.forEach((btn) => {
    btn.addEventListener("click", () => renderScenario(btn.dataset.scenario, true));
  });

  if (wrapEl) {
    wrapEl.addEventListener("mouseenter", pauseCycle);
    wrapEl.addEventListener("mouseleave", resumeCycle);
    wrapEl.addEventListener("focusin", pauseCycle);
    wrapEl.addEventListener("focusout", (ev) => {
      if (!wrapEl.contains(ev.relatedTarget)) resumeCycle();
    });
  }

  renderScenario("devices", true);

  // Copy repository URL button
  const copyBtn = document.getElementById("btn-copy-repo");
  const repoUrlEl = document.getElementById("repo-url-text");
  if (copyBtn && repoUrlEl) {
    copyBtn.addEventListener("click", async () => {
      const text = repoUrlEl.textContent.trim();
      try {
        await navigator.clipboard.writeText(text);
        copyBtn.textContent = "Copied!";
      } catch {
        const range = document.createRange();
        range.selectNodeContents(repoUrlEl);
        const sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
        copyBtn.textContent = "Selected";
      }
      window.setTimeout(() => {
        copyBtn.textContent = "Copy URL";
      }, 2000);
    });
  }

  // Subtle reveal on scroll
  const reveals = document.querySelectorAll(".reveal");
  if ("IntersectionObserver" in window && reveals.length > 0) {
    const obs = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) {
            entry.target.classList.add("visible");
            obs.unobserve(entry.target);
          }
        });
      },
      { threshold: 0.12 }
    );
    reveals.forEach((el) => obs.observe(el));
  } else {
    reveals.forEach((el) => el.classList.add("visible"));
  }
})();
