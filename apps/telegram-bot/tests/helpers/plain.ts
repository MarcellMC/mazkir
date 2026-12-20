/** The text without the invisible direction marks userText adds (LRM, FSI, PDI),
 *  for tests that check what a screen says rather than how it keeps direction
 *  (that is tests/formatters/bidi.test.ts). */
export const plain = (s: string): string => s.replace(/[‎⁨⁩]/g, "");
