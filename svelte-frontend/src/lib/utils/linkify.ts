/**
 * Split message text into plain text and links (URLs and phone numbers), so
 * the chat can render links as elements instead of injecting HTML.
 */
export type TextPart =
	| { type: 'text'; text: string }
	| { type: 'link'; text: string; href: string; external: boolean };

// One pattern with three alternatives, tried left to right:
// 1. URLs: "https://..." or "www...."
// 2. Phone numbers starting with + or 0, like "0800-0113" or "+31 20 123 4567"
// 3. Short emergency numbers, only right after "call"/"bel", like "call 112"
const LINK_PATTERN =
	/(?<url>\bhttps?:\/\/[^\s<>"']+|\bwww\.[^\s<>"']+)|(?<phone>(?<![\w-])(?:\+\d{1,3}[\s-]?)?0?\d{2,4}(?:[\s-]?\d{2,4}){1,3}(?![\w-]))|(?<=\b(?:call|bel)\s+)(?<short>11[23])\b/gi;

// Characters at the end of a match that most likely belong to the sentence.
const TRAILING_PUNCTUATION = /[.,;:!?)\]}'"]+$/;

const MIN_PHONE_DIGITS = 8;

export function linkify(text: string): TextPart[] {
	const parts: TextPart[] = [];
	let last = 0;

	for (const match of text.matchAll(LINK_PATTERN)) {
		const { url, phone, short } = match.groups ?? {};
		const start = match.index ?? 0;
		let value = match[0];
		let link: TextPart | null = null;

		if (url) {
			value = value.replace(TRAILING_PUNCTUATION, '');
			const href = /^https?:\/\//i.test(value) ? value : `https://${value}`;
			link = { type: 'link', text: value, href, external: true };
		} else if (phone) {
			const digits = phone.replace(/\D/g, '');
			// Skip years, times and other numbers that aren't phone numbers.
			const looksLikePhone =
				digits.length >= MIN_PHONE_DIGITS && (phone.startsWith('+') || phone.startsWith('0'));

			if (looksLikePhone) {
				const tel = phone.startsWith('+') ? `+${digits}` : digits;
				link = { type: 'link', text: value, href: `tel:${tel}`, external: false };
			}
		} else if (short) {
			link = { type: 'link', text: value, href: `tel:${short}`, external: false };
		}

		if (!link) continue;

		if (start > last) parts.push({ type: 'text', text: text.slice(last, start) });
		parts.push(link);
		last = start + value.length;
	}

	if (last < text.length) parts.push({ type: 'text', text: text.slice(last) });

	return parts;
}
