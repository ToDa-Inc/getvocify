/** A meeting's start as the rep reads it: weekday and time. */
export function meetingWhen(iso: string, locale: string) {
  return new Intl.DateTimeFormat(locale, { weekday: "short", hour: "2-digit", minute: "2-digit" }).format(new Date(iso));
}

/** Where a preparation lives: /dashboard/prep/<CRM contact id>. */
export const prepPath = (contactId: string) => `/dashboard/prep/${encodeURIComponent(contactId)}`;


/** The conversation id of a contact's preparation chat, kept on this device (one conversation per contact). */
export function prepChatId(contactId: string): string {
  const key = `vocify-prep-chat:${contactId}`;
  try {
    const stored = localStorage.getItem(key);
    if (stored) return stored;
    const id = crypto.randomUUID();
    localStorage.setItem(key, id);
    return id;
  } catch {
    return crypto.randomUUID();
  }
}
