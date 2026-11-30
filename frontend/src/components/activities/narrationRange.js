export const narrationPlace = (activity) => activity ? `${activity.id}.${activity.interaction?.id || ''}.${activity.interaction?.stage || activity.stage || ''}` : '';
const normalize = (text) => String(text || '').normalize('NFKC').replace(/\u00ad/g, '').replace(/\s+/g, ' ').trim();

/** Never borrow a planned recording for a changed prompt or a live follow-up. */
export function narrationRange(guide, activity) {
  if (!activity) return null;
  const interaction = activity.interaction;
  const replay = interaction?.is_replay || interaction?.replay_of;
  const responses = replay ? activity.responses?.filter((row) => row.interaction_id === interaction.id) : activity.responses;
  const messages = replay ? activity.messages?.filter((row) => row.sequence > interaction.dialogue_start_sequence) : activity.messages;
  if (activity.kind !== 'read_source' && (responses?.length || messages?.length || !replay && (interaction?.sequence || 1) > 1)) return null;
  const planned = guide.activities?.find((item) => item.id === activity.id);
  if (!planned || planned.kind !== activity.kind) return null;
  const start = planned.start_sentence;
  const end = planned.end_sentence;
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end < start || end >= guide.sentences.length) return null;
  const recordedText = (from, to) => normalize(guide.sentences.slice(from, to + 1).map((item) => item.text).join(' '));
  const promptMatches = (step, prompt) => {
    const recorded = recordedText(step.start_sentence, step.end_sentence);
    if (!step.narration) return recorded === normalize(prompt);
    const original = step.content?.prompt || step.content?.text;
    return normalize(original) === normalize(prompt) && recorded === normalize(step.narration);
  };
  const current = activity.interaction?.prompt || activity.content?.prompt || activity.content?.text;
  if (activity.kind !== 'read_source' && !promptMatches(planned, current)) return null;
  // Questions one photo covers together are voiced together, while their
  // recordings follow on unchanged; each keeps its own part for highlighting.
  const parts = [{ id: activity.id, start, end }];
  for (const item of activity.together || []) {
    const next = guide.activities?.find((planned) => planned.id === item.id);
    const last = parts[parts.length - 1];
    if (!next || next.start_sentence !== last.end + 1 || !Number.isInteger(next.end_sentence) || next.end_sentence < next.start_sentence
      || next.end_sentence >= guide.sentences.length || !promptMatches(next, item.prompt)) break;
    parts.push({ id: item.id, start: next.start_sentence, end: next.end_sentence });
  }
  return parts.length > 1 ? { start, end: parts[parts.length - 1].end, parts } : { start, end };
}

const escape = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** Where the sentence being spoken sits in the text on screen. `spoken` lists
 *  the step's sentences up to and including the current one, so a repeated
 *  sentence is found in its own place. Null when the text does not contain it. */
export function spokenParts(text, spoken) {
  if (!text || !spoken?.length) return null;
  let from = 0;
  let match = null;
  for (const sentence of spoken) {
    const words = normalize(sentence).split(' ').filter(Boolean).map(escape);
    const pattern = new RegExp(words.join('\\s+'), 'g');
    pattern.lastIndex = from;
    match = words.length ? pattern.exec(text) : null;
    // An earlier sentence shown elsewhere (another line of the card) is passed over.
    if (match) from = match.index + match[0].length;
  }
  if (!match) return null;
  return { before: text.slice(0, match.index), spoken: match[0], after: text.slice(from) };
}

/** The text on screen cut at the step's sentences, in order: each recorded sentence
 *  keeps its index, so a tap can play from it. Text between sentences has no index.
 *  Null when a sentence is not found, so the text is shown as it is. */
export function sentencePieces(text, sentences) {
  if (!text || !sentences?.length) return null;
  const pieces = [];
  let from = 0;
  for (let index = 0; index < sentences.length; index += 1) {
    const words = normalize(sentences[index]).split(' ').filter(Boolean).map(escape);
    if (!words.length) continue;
    const pattern = new RegExp(words.join('\\s+'), 'g');
    pattern.lastIndex = from;
    const match = pattern.exec(text);
    if (!match) return null;
    if (match.index > from) pieces.push({ text: text.slice(from, match.index), index: null });
    pieces.push({ text: match[0], index });
    from = match.index + match[0].length;
  }
  if (from < text.length) pieces.push({ text: text.slice(from), index: null });
  return pieces;
}
