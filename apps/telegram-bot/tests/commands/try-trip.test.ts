import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { Api, Context } from "grammy";
import type { Update, UserFromGetMe } from "grammy/types";

vi.mock("../../src/config.js", () => ({ config: { vaultTimezone: "Asia/Jerusalem" } }));
const api = vi.hoisted(() => ({ tripsOn: vi.fn(), ackLocationOutbox: vi.fn() }));
vi.mock("../../src/api/client.js", () => ({ api }));
const screens = vi.hoisted(() => ({
  sendTripScreen: vi.fn(async () => {}),
  screenForStop: vi.fn(() => ({ html: "stop", map: null })),
  cardScreen: vi.fn(() => ({ html: "card", map: null })),
}));
vi.mock("../../src/callbacks/trip-card.js", () => screens);

const me = { id: 1, is_bot: true, first_name: "Mazkir", username: "mazkir_bot" } as UserFromGetMe;
const chat = { id: 123, type: "private", first_name: "M" } as const;

async function command(composer: { middleware(): (ctx: Context, next: () => Promise<void>) => Promise<unknown> }, text: string) {
  const name = text.split(" ")[0]!;
  const update = {
    update_id: 1,
    message: { message_id: 9, date: 1, chat, from: { id: 123, is_bot: false, first_name: "M" }, text,
      entities: [{ type: "bot_command", offset: 0, length: name.length }] },
  } as unknown as Update;
  const ctx = new Context(update, new Api("test-token"), me);
  vi.spyOn(ctx, "reply").mockResolvedValue({} as never);
  const next = vi.fn(async () => {});
  await composer.middleware()(ctx, next);
  return { ctx, next };
}

const stop = (id: string, state: string) => ({ id, kind: "stop", name: null, state, start: "", end: "", depth: 1, guesses: [], places: [], open: false });
const TRIP = { id: "1a2b3c4d", version: 1, parts: [stop("s1", "approved"), stop("s2", "asked")] };

describe("sandbox-only /try_stop and /try_home", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.clearAllMocks();
    api.tripsOn.mockResolvedValue({ date: "2026-12-08", trips: [TRIP] });
  });
  afterEach(() => vi.unstubAllEnvs());

  it("outside the sandbox the commands do not exist", async () => {
    vi.stubEnv("MAZKIR_SANDBOX", "");
    const { tryTripCommand } = await import("../../src/commands/try-trip.js");
    const { next } = await command(tryTripCommand, "/try_stop");
    expect(next).toHaveBeenCalled();
    expect(screens.sendTripScreen).not.toHaveBeenCalled();
  });

  it("/try_stop sends the newest trip's unnamed stop, and acks nothing", async () => {
    vi.stubEnv("MAZKIR_SANDBOX", "1");
    const { tryTripCommand } = await import("../../src/commands/try-trip.js");
    await command(tryTripCommand, "/try_stop 2026-12-08");
    expect(api.tripsOn).toHaveBeenCalledWith("2026-12-08");
    expect(screens.screenForStop).toHaveBeenCalledWith(TRIP, "s2");
    expect(screens.sendTripScreen).toHaveBeenCalledOnce();
    expect(api.ackLocationOutbox).not.toHaveBeenCalled();
  });

  it("/try_home sends that trip's card", async () => {
    vi.stubEnv("MAZKIR_SANDBOX", "1");
    const { tryTripCommand } = await import("../../src/commands/try-trip.js");
    await command(tryTripCommand, "/try_home 2026-12-08");
    expect(screens.cardScreen).toHaveBeenCalledWith(TRIP);
    expect(screens.sendTripScreen).toHaveBeenCalledOnce();
  });

  it("there is no /crumbs: the breadcrumbs have one look", async () => {
    vi.stubEnv("MAZKIR_SANDBOX", "1");
    const { tryTripCommand } = await import("../../src/commands/try-trip.js");
    const { next } = await command(tryTripCommand, "/crumbs a");
    expect(next).toHaveBeenCalled();
  });
});
