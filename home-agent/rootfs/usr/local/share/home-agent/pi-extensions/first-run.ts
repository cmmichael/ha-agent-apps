import { existsSync } from "node:fs";
import { join } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

function resolveMarkerPath(): string {
  const explicit = (process.env.HOME_AGENT_FIRST_RUN_MARKER || "").trim();
  if (explicit) {
    return explicit;
  }
  const dataDir = (process.env.HOME_AGENT_DATA_DIR || "").trim();
  if (dataDir) {
    return join(dataDir, "state", "first-run-completed.json");
  }
  return "/data/state/first-run-completed.json";
}

export default function firstRunInitExtension(pi: ExtensionAPI) {
  let nudgedThisSession = false;

  const resetSession = () => {
    nudgedThisSession = false;
  };
  pi.on("session_start", resetSession);
  pi.on("session_switch", resetSession);

  pi.on("before_agent_start", async (event) => {
    const rawEvent = event as {
      messageType?: string;
      systemPrompt?: string;
      systemPromptOptions?: { promptGuidelines?: string[] };
    };
    if (nudgedThisSession) {
      return undefined;
    }
    if (rawEvent.messageType !== undefined && rawEvent.messageType !== "user") {
      return undefined;
    }
    const markerPath = resolveMarkerPath();
    if (existsSync(markerPath)) {
      return undefined;
    }

    const reminder =
      `First-run onboarding has not been completed on this Home Agent instance (${markerPath} is absent). ` +
      "Answer the user's actual request first, then load and follow the `first-run` skill: run `ha-first-run diag --json`, " +
      "share a concise self + Home Assistant diagnostic summary, skip setup walkthroughs for harnesses already active, " +
      "offer concrete next steps, and run `ha-first-run complete` once reviewed or skipped.";

    const guidelines = rawEvent.systemPromptOptions?.promptGuidelines;
    if (Array.isArray(guidelines)) {
      guidelines.push(reminder);
      nudgedThisSession = true;
      return undefined;
    }

    if (typeof rawEvent.systemPrompt === "string") {
      nudgedThisSession = true;
      return {
        systemPrompt: `${rawEvent.systemPrompt}\n\n${reminder}`,
      };
    }

    return undefined;
  });
}
