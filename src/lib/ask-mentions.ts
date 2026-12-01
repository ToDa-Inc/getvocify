/**
 * Contacts picked with @ in the Ask composer. The composer writes "@Name" into the text and remembers the contact here;
 * when the question is sent, the contacts whose "@Name" is still in it go with it (the model gets their CRM ids).
 * Pure helpers plus one page-wide map, so the composers and the conversation hook need no extra props.
 */
export type Mention = { id: string; name: string };

const picked = new Map<string, Mention>();

export function rememberMention(mention: Mention) {
  picked.set(mention.name, mention);
}

/** The picked contacts still named in the text, at most five. */
export function mentionsIn(text: string): Mention[] {
  return [...picked.values()].filter((m) => text.includes(`@${m.name}`)).slice(0, 5);
}

/** The "@word" being typed at the caret: where it starts and what follows the @. Null when the caret is not in one. */
export function mentionAt(text: string, caret: number): { start: number; query: string } | null {
  const before = text.slice(0, caret);
  const at = before.lastIndexOf("@");
  if (at < 0) return null;
  if (at > 0 && !/\s/.test(before[at - 1])) return null;
  const query = before.slice(at + 1);
  if (query.length > 40 || /\n/.test(query) || /\s{2}/.test(query)) return null;
  return { start: at, query };
}

/** The text with the "@word" at [start, caret) replaced by "@Name ", and where the caret goes. */
export function insertMention(text: string, start: number, caret: number, name: string): { text: string; caret: number } {
  const inserted = `@${name} `;
  return { text: text.slice(0, start) + inserted + text.slice(caret), caret: start + inserted.length };
}
