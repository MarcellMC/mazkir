/**
 * which value a menu's pressed ✎ is waiting for.
 * Per chat, one at a time: the message it was pressed in, the trip, the value
 * (`name:s3`, `name:trip`, `times:s3`, `split:s3`) and the question armed for it.
 * It counts only while that question is still the chat's open question, so an
 * answer, or anything else the bot says, ends it without touching this map.
 */
export interface Typing { messageId: number; trip8: string; target: string; question: string }

const held = new Map<number, Typing>();

export function setTyping(chatId: number, t: Typing): void { held.set(chatId, t); }
export function getTyping(chatId: number): Typing | undefined { return held.get(chatId); }
export function clearTyping(chatId: number): void { held.delete(chatId); }
