// The map theme each chat last chose; in memory, light until told otherwise.
export type MapTheme = "light" | "dark";

const themes = new Map<number, MapTheme>();

export function getMapTheme(chatId: number): MapTheme {
  return themes.get(chatId) ?? "light";
}

export function setMapTheme(chatId: number, theme: MapTheme): void {
  themes.set(chatId, theme);
}

export function resetMapThemes(): void {
  themes.clear();
}
