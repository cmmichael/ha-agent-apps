"""Visual PNG diffing (S1), deterministic freeze scripts (S2), and layout audits (S3)."""

from __future__ import annotations

import datetime
import json
import pathlib
import shutil
from typing import Any

from browser_relay import OPAQUE_RELAY_TOKEN


def parse_freeze_timestamp_ms(raw: str) -> int:
    """Parse an ISO-8601 timestamp or Unix epoch milliseconds string into epoch ms."""
    text = raw.strip()
    if text.lstrip("-").isdigit():
        val = int(text)
        # Treat 10-digit values as seconds, 13-digit as milliseconds
        return val * 1000 if abs(val) < 10**11 else val
    normalized = text.replace("Z", "+00:00")
    dt = datetime.datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return int(dt.timestamp() * 1000)


def build_freeze_time_script(timestamp_ms: int) -> str:
    """JS injected before page load to freeze Date.now() and new Date() (S2)."""
    return f"""
(() => {{
  const FIXED_MS = {int(timestamp_ms)};
  const RealDate = Date;
  class FrozenDate extends RealDate {{
    constructor(...args) {{
      if (args.length === 0) {{
        super(FIXED_MS);
      }} else {{
        super(...args);
      }}
    }}
    static now() {{
      return FIXED_MS;
    }}
  }}
  FrozenDate.UTC = RealDate.UTC;
  FrozenDate.parse = RealDate.parse;
  window.Date = FrozenDate;
}})();
"""


FREEZE_ANIMATIONS_SCRIPT = """
(() => {
  const css = `
    *, *::before, *::after {
      animation-duration: 0s !important;
      animation-delay: 0s !important;
      animation-iteration-count: 1 !important;
      transition-duration: 0s !important;
      transition-delay: 0s !important;
      scroll-behavior: auto !important;
      caret-color: transparent !important;
    }
  `;
  const inject = () => {
    if (document.getElementById("__ha_browser_freeze_css")) return;
    const style = document.createElement("style");
    style.id = "__ha_browser_freeze_css";
    style.textContent = css;
    (document.head || document.documentElement).appendChild(style);
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", inject, { once: true });
  } else {
    inject();
  }
})();
"""


def build_ha_relay_auth_script(relay_origin: str) -> str:
    """Seed HA frontend localStorage with an opaque relay-only dummy token (NEVER SUPERVISOR_TOKEN, M6)."""
    payload = json.dumps({
        "hassUrl": relay_origin.rstrip("/"),
        "clientId": relay_origin.rstrip("/") + "/",
        "expires": 4102444800000,
        "refresh_token": "",
        "access_token": OPAQUE_RELAY_TOKEN,
        "expires_in": 1800,
    })
    return f"""
(() => {{
  try {{
    if (!window.localStorage.getItem("hassTokens")) {{
      window.localStorage.setItem("hassTokens", {json.dumps(payload)});
    }}
  }} catch (_err) {{}}
}})();
"""


def build_layout_check_js(*, touch: bool = False, panel_selector: str = "") -> str:
    """Return JS expression performing reusable layout geometry checks (S3)."""
    selector = panel_selector or "[data-panel], .panel, .card, ha-card, main > section, main > article"
    return f"""
(() => {{
  const touchMode = {json.dumps(bool(touch))};
  const panelSelector = {json.dumps(selector)};
  const vw = window.innerWidth;
  const vh = window.innerHeight;

  const isVisible = (el) => {{
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity || "1") === 0) {{
      return false;
    }}
    const rect = el.getBoundingClientRect();
    return rect.width > 0.5 && rect.height > 0.5;
  }};

  const describe = (el) => {{
    const tag = el.tagName.toLowerCase();
    const id = el.id ? "#" + el.id : "";
    const cls = typeof el.className === "string" && el.className.trim()
      ? "." + el.className.trim().split(/\\s+/).slice(0, 2).join(".")
      : "";
    return tag + id + cls;
  }};

  const overflowViewport = [];
  const clippedText = [];
  const smallTapTargets = [];

  for (const el of document.querySelectorAll("body *")) {{
    if (!isVisible(el)) continue;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);

    if (rect.right > vw + 1.5 || rect.left < -1.5) {{
      overflowViewport.push({{
        element: describe(el),
        left: Math.round(rect.left),
        right: Math.round(rect.right),
        viewport_width: vw,
      }});
    }}

    const hasDirectText = Array.from(el.childNodes).some(
      (n) => n.nodeType === Node.TEXT_NODE && (n.textContent || "").trim().length > 0
    );
    if (hasDirectText) {{
      const ox = style.overflowX;
      const oy = style.overflowY;
      const clippedX = (ox === "hidden" || ox === "clip") && el.scrollWidth > el.clientWidth + 2;
      const clippedY = (oy === "hidden" || oy === "clip") && el.scrollHeight > el.clientHeight + 2;
      if (clippedX || clippedY) {{
        clippedText.push({{
          element: describe(el),
          text: (el.textContent || "").trim().slice(0, 60),
          scrollWidth: el.scrollWidth,
          clientWidth: el.clientWidth,
          scrollHeight: el.scrollHeight,
          clientHeight: el.clientHeight,
        }});
      }}
    }}

    if (touchMode && el.matches('a[href], button, input:not([type="hidden"]), select, textarea, [role="button"], [tabindex]:not([tabindex="-1"])')) {{
      if (rect.width < 40 || rect.height < 40) {{
        smallTapTargets.push({{
          element: describe(el),
          width: Math.round(rect.width),
          height: Math.round(rect.height),
          min_px: 40,
        }});
      }}
    }}
  }}

  const panels = Array.from(document.querySelectorAll(panelSelector)).filter(isVisible);
  const overlappingPanels = [];
  for (let i = 0; i < panels.length; i++) {{
    for (let j = i + 1; j < panels.length; j++) {{
      const a = panels[i];
      const b = panels[j];
      if (a.contains(b) || b.contains(a)) continue;
      const ra = a.getBoundingClientRect();
      const rb = b.getBoundingClientRect();
      const overlapX = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
      const overlapY = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
      if (overlapX > 4 && overlapY > 4) {{
        overlappingPanels.push({{
          first: describe(a),
          second: describe(b),
          overlap_px: {{ width: Math.round(overlapX), height: Math.round(overlapY) }},
        }});
      }}
    }}
  }}

  const issues = overflowViewport.length + clippedText.length + overlappingPanels.length + smallTapTargets.length;
  return {{
    viewport: {{ width: vw, height: vh, touch: touchMode }},
    overflow_viewport: overflowViewport.slice(0, 25),
    clipped_text: clippedText.slice(0, 25),
    overlapping_panels: overlappingPanels.slice(0, 25),
    small_tap_targets: smallTapTargets.slice(0, 25),
    issue_count: issues,
    passed: issues === 0,
  }};
}})()
"""


def _import_pil_image() -> Any:
    try:
        from PIL import Image  # type: ignore
        return Image
    except ImportError as exc:
        raise RuntimeError("Pillow (python3-pil) is required for PNG comparison and inspection") from exc


def inspect_png(path: pathlib.Path) -> dict[str, Any]:
    """Return dimensions, non-blank check, and unique-color count for a PNG image."""
    Image = _import_pil_image()
    with Image.open(path) as img:
        rgba = img.convert("RGBA")
        width, height = rgba.size
        extrema = rgba.getextrema()
        is_blank = all(lo == hi for lo, hi in extrema)
        colors = rgba.getcolors(maxcolors=256)
        return {
            "width": width,
            "height": height,
            "is_blank": is_blank,
            "unique_colors_capped_256": len(colors) if colors is not None else 256,
        }


def compare_pngs(
    actual_path: pathlib.Path,
    baseline_path: pathlib.Path,
    *,
    diff_out_path: pathlib.Path | None = None,
    threshold_percent: float = 0.1,
    pixel_tolerance: int = 4,
    update_baseline: bool = False,
) -> dict[str, Any]:
    """Compare an actual PNG against a baseline PNG and optionally write a diff image (S1)."""
    if update_baseline:
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(actual_path, baseline_path)
        return {
            "baseline_updated": True,
            "baseline": str(baseline_path),
            "actual": str(actual_path),
            "diff_pixels": 0,
            "total_pixels": 0,
            "diff_percent": 0.0,
            "threshold_percent": threshold_percent,
            "passed": True,
        }

    if not baseline_path.is_file():
        raise FileNotFoundError(
            f"Baseline PNG not found: {baseline_path}. Re-run with --update-baseline to accept the current screenshot."
        )

    Image = _import_pil_image()
    with Image.open(actual_path) as img_a, Image.open(baseline_path) as img_b:
        rgba_a = img_a.convert("RGBA")
        rgba_b = img_b.convert("RGBA")

        if rgba_a.size != rgba_b.size:
            w = max(rgba_a.width, rgba_b.width)
            h = max(rgba_a.height, rgba_b.height)
            if diff_out_path is not None:
                diff_out_path.parent.mkdir(parents=True, exist_ok=True)
                canvas = Image.new("RGBA", (rgba_a.width + rgba_b.width, h), (32, 0, 32, 255))
                canvas.paste(rgba_b, (0, 0))
                canvas.paste(rgba_a, (rgba_b.width, 0))
                canvas.save(diff_out_path)
            return {
                "baseline_updated": False,
                "baseline": str(baseline_path),
                "actual": str(actual_path),
                "diff_image": str(diff_out_path) if diff_out_path else None,
                "size_mismatch": {"actual": list(rgba_a.size), "baseline": list(rgba_b.size)},
                "diff_pixels": w * h,
                "total_pixels": w * h,
                "diff_percent": 100.0,
                "threshold_percent": threshold_percent,
                "passed": False,
            }

        width, height = rgba_a.size
        total = width * height
        raw_a = rgba_a.tobytes()
        raw_b = rgba_b.tobytes()
        diff_buf = bytearray(len(raw_a)) if diff_out_path is not None else None
        diff_pixels = 0

        for idx in range(0, len(raw_a), 4):
            ra, ga, ba, aa = raw_a[idx], raw_a[idx + 1], raw_a[idx + 2], raw_a[idx + 3]
            rb, gb, bb, ab = raw_b[idx], raw_b[idx + 1], raw_b[idx + 2], raw_b[idx + 3]
            if (
                abs(ra - rb) > pixel_tolerance
                or abs(ga - gb) > pixel_tolerance
                or abs(ba - bb) > pixel_tolerance
                or abs(aa - ab) > pixel_tolerance
            ):
                diff_pixels += 1
                if diff_buf is not None:
                    diff_buf[idx] = 255
                    diff_buf[idx + 1] = 0
                    diff_buf[idx + 2] = 128
                    diff_buf[idx + 3] = 255
            elif diff_buf is not None:
                diff_buf[idx] = ra // 3
                diff_buf[idx + 1] = ga // 3
                diff_buf[idx + 2] = ba // 3
                diff_buf[idx + 3] = 255

        if diff_out_path is not None and diff_buf is not None:
            diff_out_path.parent.mkdir(parents=True, exist_ok=True)
            diff_img = Image.frombytes("RGBA", (width, height), bytes(diff_buf))
            diff_img.save(diff_out_path)

        diff_percent = (diff_pixels / total * 100.0) if total else 0.0
        return {
            "baseline_updated": False,
            "baseline": str(baseline_path),
            "actual": str(actual_path),
            "diff_image": str(diff_out_path) if diff_out_path else None,
            "diff_pixels": diff_pixels,
            "total_pixels": total,
            "diff_percent": round(diff_percent, 4),
            "threshold_percent": threshold_percent,
            "passed": diff_percent <= threshold_percent,
        }
