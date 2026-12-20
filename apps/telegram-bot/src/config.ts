import "dotenv/config";

interface Config {
  botToken: string;
  authorizedUserId: number;
  vaultServerUrl: string;
  vaultServerApiKey: string;
  webappUrl: string;
  logLevel: string;
  streamResponses: boolean;
  vaultTimezone: string;
  locationIngest: boolean;
  tripCard: boolean;
}

function loadConfig(): Config {
  const botToken = process.env.TELEGRAM_BOT_TOKEN;
  const authorizedUserId = Number(process.env.AUTHORIZED_USER_ID);

  if (!botToken) throw new Error("TELEGRAM_BOT_TOKEN is required");
  if (!authorizedUserId || authorizedUserId <= 0)
    throw new Error("AUTHORIZED_USER_ID must be a positive number");

  return {
    botToken,
    authorizedUserId,
    vaultServerUrl: process.env.VAULT_SERVER_URL ?? "http://localhost:8000",
    vaultServerApiKey: process.env.VAULT_SERVER_API_KEY ?? "",
    webappUrl: process.env.WEBAPP_URL ?? "http://localhost:5173",
    logLevel: process.env.LOG_LEVEL ?? "INFO",
    // On unless explicitly "false": a fast-lane receipt reaches the chat the
    // moment it exists only when streaming; otherwise the reply waits for
    // the Google syncs.
    streamResponses: process.env.STREAM_RESPONSES !== "false",
    // The default here must match the server's VAULT_TIMEZONE default
    // (apps/vault-server/src/config.py) — see day-rich.ts for why the two
    // must agree.
    vaultTimezone: process.env.VAULT_TIMEZONE ?? "Asia/Jerusalem",
    // Same switch, same name, as the server's (location spec §4.1): off
    // leaves every location message on its old path to the agent.
    locationIngest: process.env.LOCATION_INGEST === "log",
    // The trip card screens (spec 2026-12-07). On by default (owner, 2026-12-10);
    // TRIP_CARD=off puts /day and every callback back as they were.
    tripCard: process.env.TRIP_CARD !== "off",
  };
}

export const config = loadConfig();
