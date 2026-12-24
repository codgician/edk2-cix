import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { isAbsolute, relative, resolve } from "node:path";

// The triage agent runs without a shell. It may read the repository and write
// only .ai-state/result; this keeps /proc and the model credential out of reach.
const root = process.cwd();
const resultRoot = resolve(root, ".ai-state", "result");

function within(base: string, path: string): boolean {
  const rel = relative(base, path);
  return !rel.startsWith("..") && !isAbsolute(rel);
}

export default function (pi: ExtensionAPI) {
  pi.on("tool_call", async (event) => {
    if (!["read", "write", "grep", "find", "ls"].includes(event.toolName)) {
      return { block: true, reason: `${event.toolName} is not allowed` };
    }
    const input = event.input as { path?: unknown } | undefined;
    const path = resolve(root, typeof input?.path === "string" ? input.path : ".");
    const allowed = event.toolName === "write" ? resultRoot : root;
    if (!within(allowed, path) || /(^|\/)\.git\/config$/.test(path)) {
      return { block: true, reason: `${event.toolName} may not access ${path}` };
    }
    return undefined;
  });
}
