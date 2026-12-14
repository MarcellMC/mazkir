// The sandbox's data refresh. In the sandbox (MAZKIR_SANDBOX=1) the /day ⟲ button
// copies the live data in again and restarts the sandbox server on it
// (`sandbox.sh refresh`) before it redraws the day; on the live bot ⟲ only
// redraws. The bot itself keeps running, so the chat stays where it was.
import { spawn } from "node:child_process";
import { closeSync, openSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { config } from "../config.js";

export const SCRIPT = fileURLToPath(new URL("../../../../infra/sandbox/sandbox.sh", import.meta.url));
const HEALTH_TRIES = 90; // a second apart

export function inSandbox(): boolean {
  return process.env.MAZKIR_SANDBOX === "1";
}

/** Sandbox-only commands for the bot's menu; empty on the live bot. */
export function sandboxMenu(): { command: string; description: string }[] {
  if (!inSandbox()) return [];
  return [
    { command: "try_stop", description: "Sandbox: the question at a stop" },
    { command: "try_home", description: "Sandbox: the message back home" },
  ];
}

/** Runs the script in its own process group, so a bot reload mid-way cannot stop it half done. */
function runScript(): Promise<{ ok: boolean; why: string }> {
  const logPath = join(tmpdir(), `mazkir-sandbox-refresh-${process.pid}.log`);
  const fd = openSync(logPath, "w");
  return new Promise((resolve) => {
    const finish = (ok: boolean, why = "") => {
      closeSync(fd);
      if (!ok && !why) {
        try {
          why = readFileSync(logPath, "utf8").trim().split("\n").at(-1) ?? "";
        } catch {
          why = "";
        }
      }
      resolve({ ok, why });
    };
    const child = spawn(SCRIPT, ["refresh"], { detached: true, stdio: ["ignore", fd, fd] });
    child.on("error", (e) => finish(false, e.message));
    child.on("close", (code) => finish(code === 0));
  });
}

async function serverUp(): Promise<boolean> {
  for (let i = 0; i < HEALTH_TRIES; i++) {
    try {
      const r = await fetch(`${config.vaultServerUrl}/health`, { signal: AbortSignal.timeout(2000) });
      if (r.ok) return true;
    } catch {
      // still starting
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
  return false;
}

let running = false;

export function sandboxRefreshBusy(): boolean {
  return running;
}

/** Copy the live data into the sandbox and wait until its server answers again. */
export async function refreshSandboxData(): Promise<{ ok: boolean; why: string }> {
  if (running) return { ok: false, why: "already refreshing" };
  running = true;
  try {
    const r = await runScript();
    if (!r.ok) return r;
    if (!(await serverUp())) return { ok: false, why: "the data was copied, but the sandbox server did not come back up" };
    return { ok: true, why: "" };
  } finally {
    running = false;
  }
}
