import { spawnSync } from "node:child_process";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const TRIGGER_RE = /\b(?:git|gh)\b/;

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

    const result = spawnSync("/usr/local/bin/ha-public-hygiene", ["--pi-tool-call"], {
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
