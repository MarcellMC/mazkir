import { describe, it, expect, beforeEach } from "vitest";
import {
  getMapFileId, setMapFileId, mapCacheKey, resetMapFileIds,
} from "../../src/state/map-file-ids.js";
import { getMapTheme, setMapTheme, resetMapThemes } from "../../src/state/map-theme.js";

beforeEach(() => { resetMapFileIds(); resetMapThemes(); });

describe("map file ids", () => {
  it("builds the key from trip, version, view, stop and theme", () => {
    expect(mapCacheKey("t1", 3, "stop", "s2", "dark")).toBe("t1-3-stop-s2-dark");
    expect(mapCacheKey("t1", 3, "trip", null, "light")).toBe("t1-3-trip--light");
  });
  it("stores and reads an id", () => {
    setMapFileId("a", "F1");
    expect(getMapFileId("a")).toBe("F1");
    expect(getMapFileId("b")).toBeUndefined();
  });
  it("keeps 500 entries and drops the least recently used", () => {
    for (let i = 0; i < 500; i++) setMapFileId(`k${i}`, `f${i}`);
    expect(getMapFileId("k0")).toBe("f0"); // touch: k1 is now the oldest
    setMapFileId("new", "fn");
    expect(getMapFileId("k1")).toBeUndefined();
    expect(getMapFileId("k0")).toBe("f0");
    expect(getMapFileId("new")).toBe("fn");
  });
});

describe("map theme", () => {
  it("defaults to light and remembers per chat", () => {
    expect(getMapTheme(1)).toBe("light");
    setMapTheme(1, "dark");
    expect(getMapTheme(1)).toBe("dark");
    expect(getMapTheme(2)).toBe("light");
  });
});
