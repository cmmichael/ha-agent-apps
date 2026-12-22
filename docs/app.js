(() => {
  const SCENARIOS = {
    dashboards: {
      prompt:
        "Build a 3D Three.js floorplan dashboard under /local/floorplan/ wired to my live lights and sensors, and verify the tablet render.",
      steps: [
        { label: "Built /homeassistant/www/floorplan/index.html", detail: "Three.js + HA WS" },
        { label: "Verified 1280×800 WebGL screenshot", detail: "0 JS errors" },
      ],
      reply:
        "<p>Your interactive <strong>3D Three.js Floorplan</strong> is live at <code>/local/floorplan/</code> and pinned to your sidebar:</p>",
      visual:
        '<div class="hero-fp-card">' +
        '  <img class="fp-img" src="assets/threejs-floorplan.jpg" alt="3D Three.js floorplan rendered by Home Agent" width="1200" height="675" />' +
        '  <span class="fp-mini-tag on" style="left: 25%; top: 53%;"><span class="fp-mini-dot"></span>Living Room</span>' +
        '  <span class="fp-mini-tag on" style="left: 42%; top: 30%;"><span class="fp-mini-dot"></span>Kitchen</span>' +
        '  <span class="fp-mini-tag on" style="left: 71%; top: 23%;"><span class="fp-mini-dot"></span>Patio</span>' +
        '  <span class="fp-mini-tag on" style="left: 52%; top: 83%;"><span class="fp-mini-dot"></span>Office</span>' +
        '  <span class="hero-fp-badge">WebGL · 1280×800 ✓</span>' +
        "</div>",
      code: null,
    },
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
      visual:
        '<div class="msg-kv">' +
        '  <div class="msg-kv-item"><span class="msg-kv-k">Downstairs Lights</span><span class="msg-kv-v ok">All Off (6)</span></div>' +
        '  <div class="msg-kv-item"><span class="msg-kv-k">Alarm Panel</span><span class="msg-kv-v ok">Armed Night</span></div>' +
        '  <div class="msg-kv-item"><span class="msg-kv-k">Back Porch Door</span><span class="msg-kv-v warn">Unlocked · 84%</span></div>' +
        '  <div class="msg-kv-item"><span class="msg-kv-k">Front &amp; Garage</span><span class="msg-kv-v ok">Locked</span></div>' +
        "</div>",
      code: null,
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
      visual: null,
      code:
        '<span class="add">+ alias: Hallway Bedtime Dim</span>\n' +
        '<span class="add">+ trigger:</span>\n' +
        '<span class="add">+   - platform: time</span>\n' +
        '<span class="add">+     at: "22:00:00"</span>\n' +
        '<span class="add">+ action:</span>\n' +
        '<span class="add">+   - service: light.turn_on</span>\n' +
        '<span class="add">+     target: { area_id: hallway }</span>\n' +
        '<span class="add">+     data: { brightness_pct: 15, transition: 4 }</span>',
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
        "<p>Two non-breaking updates are ready whenever you want to apply them:</p>",
      visual:
        '<div class="msg-kv">' +
        '  <div class="msg-kv-item"><span class="msg-kv-k">Backup Archive</span><span class="msg-kv-v ok">418 MB · Verified</span></div>' +
        '  <div class="msg-kv-item"><span class="msg-kv-k">Storage Free</span><span class="msg-kv-v ok">64.2 GB</span></div>' +
        '  <div class="msg-kv-item"><span class="msg-kv-k">Matter Server</span><span class="msg-kv-v">7.0.1 → 7.1.0</span></div>' +
        '  <div class="msg-kv-item"><span class="msg-kv-k">ESPHome</span><span class="msg-kv-v">2026.11 → 2026.12</span></div>' +
        "</div>",
      code: null,
    },
    diagnose: {
      prompt:
        "Why did my living room motion lights stop triggering last night?",
      steps: [
        { label: "Inspected automation trace", detail: "last run 21:14" },
        { label: "Scanned Home Assistant core logs", detail: "2 warnings" },
        { label: "Checked sensor.living_motion", detail: "unavailable" },
      ],
      reply:
        "<p>Your automation is fine — <strong>Living Room Motion</strong> dropped off Zigbee at 21:18 after reporting <strong>4% battery</strong>.</p>" +
        "<p>I can add a low-battery notification rule for all motion sensors once you swap the cell.</p>",
      visual: null,
      code:
        '<span class="muted">21:14:02 INFO </span> living_motion_lights triggered (180s)\n' +
        '<span class="muted">21:18:04 WARN </span> zha.living_motion battery low (4%)\n' +
        '<span class="muted">21:18:19 WARN </span> sensor.living_motion → unavailable\n' +
        '<span class="add">✓ Root cause: </span> dead CR2450 cell (automation healthy)',
    },
  };

  const ORDER = ["dashboards", "devices", "config", "backup", "diagnose"];
  const CYCLE_MS = 5500;
  const reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const wrapEl = document.getElementById("showcase-wrap");
  const tabs = document.querySelectorAll(".scenario-tab");
  const bodyEl = document.getElementById("showcase-body");

  const panels = {};
  if (bodyEl) {
    bodyEl.innerHTML = "";
    ORDER.forEach((key) => {
      const item = SCENARIOS[key];
      const panel = document.createElement("div");
      panel.className = "scenario-panel";
      panel.dataset.scenario = key;
      panel.setAttribute("role", "tabpanel");
      panel.setAttribute("aria-hidden", "true");
      panel.innerHTML =
        `<div class="msg-user">${item.prompt}</div>` +
        `<div class="agent-steps">${item.steps
          .map(
            (step) =>
              `<div class="agent-step">` +
              `<span class="agent-step-left"><span class="step-check">✓</span><span>${step.label}</span></span>` +
              `<span class="step-detail">${step.detail}</span>` +
              `</div>`
          )
          .join("")}</div>` +
        `<div class="msg-agent">${item.reply}${item.visual || ""}${
          item.code ? `<div class="msg-code">${item.code}</div>` : ""
        }</div>`;
      bodyEl.appendChild(panel);
      panels[key] = panel;
    });
  }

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
    if (!panels[key]) return;

    const idx = ORDER.indexOf(key);
    if (idx !== -1) currentIdx = idx;

    tabs.forEach((btn) => {
      const active = btn.dataset.scenario === key;
      btn.classList.remove("active");
      btn.setAttribute("aria-selected", active ? "true" : "false");
      if (active) {
        void btn.offsetWidth;
        btn.classList.add("active");
      }
    });

    ORDER.forEach((k) => {
      const active = k === key;
      panels[k].classList.toggle("active", active);
      panels[k].setAttribute("aria-hidden", active ? "false" : "true");
    });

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

  renderScenario("dashboards", true);

  // Interactive room light toggles on the 3D Three.js floorplan mock
  const fpStage = document.getElementById("fp-interactive-stage");
  const fpCounter = document.getElementById("fp-lights-counter");
  if (fpStage) {
    const zones = fpStage.querySelectorAll(".fp-zone");
    const syncCount = () => {
      if (!fpCounter) return;
      const count = fpStage.querySelectorAll(".fp-zone.on").length;
      fpCounter.textContent = `${count} ${count === 1 ? "light" : "lights"} on · Click rooms`;
    };
    zones.forEach((zone) => {
      zone.addEventListener("click", () => {
        const isOn = zone.classList.toggle("on");
        zone.setAttribute("aria-pressed", isOn ? "true" : "false");
        syncCount();
      });
    });
    syncCount();
  }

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
