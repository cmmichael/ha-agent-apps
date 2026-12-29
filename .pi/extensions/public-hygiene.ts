import { spawn } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const TRIGGER_RE = /\b(?:git|gh)\b/;
const TIMEOUT_MS = 15_000;
const SCRIPT_PATH = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "../../scripts/check_public_hygiene.py",
);

function runHygieneCheck(
  inputJson: string,
): Promise<{ status: number | null; stdout: string; stderr: string; error?: string }> {
  return new Promise((resolvePromise) => {
    const child = spawn("python3", [SCRIPT_PATH, "--pi-tool-call"], {
      stdio: ["pipe", "pipe", "pipe"],
    });
    let stdout = "";
    let stderr = "";
    let settled = false;

    const finish = (res: { status: number | null; stdout: string; stderr: string; error?: string }) => {
      if (settled) {
        return;
      }
      settled = true;
      clearTimeout(timer);
      resolvePromise(res);
    };

    const timer = setTimeout(() => {
      child.kill("SIGKILL");
      finish({ status: null, stdout, stderr, error: `timed out after ${TIMEOUT_MS}ms` });
    }, TIMEOUT_MS);

    child.stdout.setEncoding("utf-8");
    child.stderr.setEncoding("utf-8");
    child.stdout.on("data", (chunk: string) => {
      stdout += chunk;
    });
    child.stderr.on("data", (chunk: string) => {
      stderr += chunk;
    });
    child.on("error", (err) => {
      finish({ status: null, stdout, stderr, error: err.message });
    });
    child.on("close", (code) => {
      finish({ status: code, stdout, stderr });
    });

    child.stdin.on("error", () => {});
    child.stdin.end(inputJson);
  });
}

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

    const result = await runHygieneCheck(JSON.stringify({ command, cwd: ctx.cwd }));

    if (result.error || result.status !== 0) {
      const detail = result.error || result.stderr.trim() || `exit code ${result.status}`;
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
