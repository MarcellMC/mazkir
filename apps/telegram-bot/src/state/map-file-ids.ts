// Telegram file_ids of map images already sent, keyed by
// `trip-version-view-stop-theme` (trip card spec §5.4). A redraw that keeps the
// map sends the file_id instead of uploading the image again. In memory only:
// a restart costs one re-upload per card, nothing more.

const MAX_ENTRIES = 500;
const ids = new Map<string, string>();

export function mapCacheKey(
  trip: string, version: number, view: string, stop: string | null | undefined, theme: string,
): string {
  return [trip, version, view, stop ?? "", theme].join("-");
}

export function getMapFileId(key: string): string | undefined {
  const id = ids.get(key);
  if (id !== undefined) {
    // Re-insert so the Map's order is least-recently-used first.
    ids.delete(key);
    ids.set(key, id);
  }
  return id;
}

export function setMapFileId(key: string, fileId: string): void {
  ids.delete(key);
  ids.set(key, fileId);
  while (ids.size > MAX_ENTRIES) {
    const oldest = ids.keys().next().value;
    if (oldest === undefined) break;
    ids.delete(oldest);
  }
}

export function forgetMapFileId(key: string): void {
  ids.delete(key);
}

export function resetMapFileIds(): void {
  ids.clear();
}
