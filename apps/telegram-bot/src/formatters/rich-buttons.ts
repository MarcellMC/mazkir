/** Rich-message button helpers shared by the formatters that draw buttons in
 *  the message body. */

export function button(label: string, data: string, style?: string): string {
  const s = style ? ` style="${style}"` : "";
  return `<tg-button type="callback_data" data="${data}"${s}>${label}</tg-button>`;
}

/** A `<tg-button-row>` wrapped in the `<td>` it must live in. Buttons only
 *  render as compact pills inside a cell — at top level the row stretches to
 *  full width, and inside an `<li>` Telegram hoists it out of the list and
 *  stretches it anyway. Verified on device 2026-09-10. */
export function cellButtons(...buttons: string[]): string {
  return `<td><tg-button-row>${buttons.join("")}</tg-button-row></td>`;
}
