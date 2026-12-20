import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { EventEmitter } from "node:events";

vi.mock("../../src/config.js", () => ({ config: { vaultServerUrl: "http://localhost:8001" } }));
const proc = vi.hoisted(() => ({ spawn: vi.fn(), exitCode: 0 }));
vi.mock("node:child_process", () => ({ spawn: proc.spawn }));

function child() {
  const c = new EventEmitter();
  setTimeout(() => c.emit("close", proc.exitCode), 0);
  return c;
}

describe("the sandbox's data refresh", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.clearAllMocks();
    proc.exitCode = 0;
    proc.spawn.mockImplementation(child);
    vi.stubGlobal("fetch", vi.fn(async () => new Response('{"status":"ok"}', { status: 200 })));
  });
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
  });

  it("knows whether it is in the sandbox, and lists the sandbox commands only there", async () => {
    const m = await import("../../src/bot-utils/sandbox-refresh.js");
    vi.stubEnv("MAZKIR_SANDBOX", "");
    expect(m.inSandbox()).toBe(false);
    expect(m.sandboxMenu()).toEqual([]);
    vi.stubEnv("MAZKIR_SANDBOX", "1");
    expect(m.inSandbox()).toBe(true);
    expect(m.sandboxMenu().map((c) => c.command)).toEqual(["try_stop", "try_home"]);
  });

  it("runs `sandbox.sh refresh` detached, then waits for the server to answer", async () => {
    const { refreshSandboxData, SCRIPT } = await import("../../src/bot-utils/sandbox-refresh.js");
    const r = await refreshSandboxData();
    expect(r).toEqual({ ok: true, why: "" });
    expect(SCRIPT).toMatch(/infra\/sandbox\/sandbox\.sh$/);
    expect(proc.spawn).toHaveBeenCalledWith(SCRIPT, ["refresh"], expect.objectContaining({ detached: true }));
    expect(fetch).toHaveBeenCalledWith("http://localhost:8001/health", expect.anything());
  });

  it("a failed script says so and does not wait for the server", async () => {
    proc.exitCode = 1;
    const { refreshSandboxData } = await import("../../src/bot-utils/sandbox-refresh.js");
    const r = await refreshSandboxData();
    expect(r.ok).toBe(false);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("one refresh at a time", async () => {
    const { refreshSandboxData, sandboxRefreshBusy } = await import("../../src/bot-utils/sandbox-refresh.js");
    expect(sandboxRefreshBusy()).toBe(false);
    const first = refreshSandboxData();
    expect(sandboxRefreshBusy()).toBe(true);
    expect(await refreshSandboxData()).toEqual({ ok: false, why: "already refreshing" });
    await first;
    expect(sandboxRefreshBusy()).toBe(false);
    expect(proc.spawn).toHaveBeenCalledTimes(1);
  });
});
