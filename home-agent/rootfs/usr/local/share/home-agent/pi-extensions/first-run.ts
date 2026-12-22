import { existsSync } from "node:fs";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const MARKER_PATH = process.env.HOME_AGENT_FIRST_RUN_MARKER || "/data/state/first-run-completed.json";

export default function firstRunInitExtension(pi: ExtensionAPI) {
  let nudgedThisSession = false;

  pi.on("before_agent_start", async (event) => {
    if (nudgedThisSession || event.messageType !== "user") {
      return undefined;
    }
    if (existsSync(MARKER_PATH)) {
      return undefined;
    }
    nudgedThisSession = true;
    const guidelines = event.systemPromptOptions?.promptGuidelines;
    if (Array.isArray(guidelines)) {
      guidelines.push(
        `First-run onboarding has not been completed on this Home Agent instance (${MARKER_PATH} is absent). ` +
          "Load and follow the `first-run` skill: run `ha-first-run diag --json`, summarize self and Home Assistant diagnostics, " +
          "guide the user through remote setup (PI WEB, Antigravity Remote Control, Playwright Browser), offer concrete initial suggestions, " +
          "and run `ha-first-run complete` once reviewed.",
      );
    }
    return undefined;
  });
}
