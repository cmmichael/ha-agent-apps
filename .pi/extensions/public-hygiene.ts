import { spawnSync } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const TRIGGER_RE = /\b(?:git|gh)\b/;
const SCRIPT_PATH = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "../../scripts/check_public_hygiene.py",
);

export default function publicHygieneExtension(pi: ExtensionAPI) {
  pi.on("tool_call", async (event, ctx) => {
    if (event.toolName !== "bash") {
      return undefined;
    }

    const input = event.input as { command?: unknown } | undefined;
    const command = typeof input?.command === "string" ? input.command : "";
    if (!command || !TRIGGER_RE.test(command)) {
      return undefined;
    }

    const result = spawnSync("python3", [SCRIPT_PATH, "--pi-tool-call"], {
      input: JSON.stringify({ command, cwd: ctx.cwd }),
      encoding: "utf-8",
      timeout: 15_000,
    });

    if (result.error || result.status !== 0) {
      const detail = result.error?.message || result.stderr?.trim() || `exit code ${result.status}`;
      return {
        block: true,
        reason: `Public hygiene guard failed closed: ${detail}`,
      };
    }

    try {
      const decision = JSON.parse(result.stdout || "{}") as {
        decision?: string;
        reason?: string;
      };
      if (decision.decision === "allow") {
        return undefined;
      }
      return {
        block: true,
        reason: decision.reason || "Blocked by public-hygiene guard.",
      };
    } catch (err) {
      return {
        block: true,
        reason: `Public hygiene guard returned invalid JSON (fail-closed): ${String(err)}`,
      };
    }
  });
}
