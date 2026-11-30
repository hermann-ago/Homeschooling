import { describe, expect, it } from 'vitest';
import { narrationRange, sentencePieces, spokenParts } from './narrationRange';

const activity = { id: 'question', kind: 'ask_question', content: { prompt: 'What changed?' }, interaction: { prompt: 'What changed?', sequence: 1 } };
const guide = { sentences: [{ text: 'What changed?' }], activities: [{ id: 'question', kind: 'ask_question', start_sentence: 0, end_sentence: 0 }] };
describe('Exact saved step narration', () => {
  it('matches a planned prompt to its own recording range', () => expect(narrationRange(guide, activity)).toEqual({ start: 0, end: 0 }));
  it('reuses an unchanged planned recording for a fresh replay, keeping later help text-only', () => {
    const repeated = { ...activity, interaction: { id: 'i2', replay_of: 'i1', prompt: 'What changed?', sequence: 2, dialogue_start_sequence: 2 },
      responses: [{ interaction_id: 'i1' }], messages: [{ text: 'Earlier feedback', sequence: 2 }] };
    expect(narrationRange(guide, repeated)).toEqual({ start: 0, end: 0 });
    expect(narrationRange(guide, { ...repeated, messages: [...repeated.messages, { text: 'New hint', sequence: 3 }] })).toBeNull();
    expect(narrationRange(guide, { ...repeated, responses: [...repeated.responses, { interaction_id: 'i2' }] })).toBeNull();
  });
  it('keeps follow-ups, feedback and revised warm-ups text-only', () => {
    expect(narrationRange(guide, { ...activity, interaction: { prompt: 'What changed?', sequence: 2 } })).toBeNull();
    expect(narrationRange(guide, { ...activity, interaction: { prompt: 'A newly generated question' } })).toBeNull();
    expect(narrationRange(guide, { ...activity, responses: [{ status: 'assessed' }] })).toBeNull();
    expect(narrationRange(guide, { ...activity, messages: [{ text: 'A fresh hint' }] })).toBeNull();
    expect(narrationRange(guide, { ...activity, id: 'adaptive-question' })).toBeNull();
  });
  it('voices the questions one photo covers together, each with its own part', () => {
    const work = (id, prompt) => ({ id, kind: 'request_book_work', content: { prompt }, interaction: { prompt, sequence: 1 } });
    const book = { sentences: [{ text: '10.' }, { text: 'Why?' }, { text: '11.' }, { text: 'Where?' }, { text: 'Later words.' }, { text: '12.' }, { text: 'Who?' }],
      activities: [{ id: 'a1', kind: 'request_book_work', start_sentence: 0, end_sentence: 1 }, { id: 'a2', kind: 'request_book_work', start_sentence: 2, end_sentence: 3 },
        { id: 'a3', kind: 'request_book_work', start_sentence: 5, end_sentence: 6 }] };
    expect(narrationRange(book, { ...work('a1', '10. Why?'), together: [{ id: 'a2', prompt: '11. Where?' }] }))
      .toEqual({ start: 0, end: 3, parts: [{ id: 'a1', start: 0, end: 1 }, { id: 'a2', start: 2, end: 3 }] });
    // A recording that does not follow on, or no longer matches its question, is left out.
    expect(narrationRange(book, { ...work('a1', '10. Why?'), together: [{ id: 'a2', prompt: '11. Where?' }, { id: 'a3', prompt: '12. Who?' }] }).end).toBe(3);
    expect(narrationRange(book, { ...work('a1', '10. Why?'), together: [{ id: 'a2', prompt: '11. Changed?' }] })).toEqual({ start: 0, end: 1 });
  });
});

it('plays only recorded workbook directions and keeps the remainder of the prompt visible', () => {
  const first = { id: 'first', kind: 'request_book_work', content: { prompt: 'Solve these.\n\n81 + 14' },
    narration: 'Solve these.', start_sentence: 0, end_sentence: 0 };
  const next = { id: 'next', kind: 'request_book_work', content: { prompt: '51 − 22' },
    narration: 'Do the exercise shown on the page.', start_sentence: 1, end_sentence: 1 };
  const workbook = { activities: [first, next], sentences: [{ text: first.narration }, { text: next.narration }] };
  const step = { ...first, interaction: { prompt: first.content.prompt }, together: [{ id: next.id, prompt: next.content.prompt }] };
  expect(narrationRange(workbook, step)).toEqual({ start: 0, end: 1,
    parts: [{ id: 'first', start: 0, end: 0 }, { id: 'next', start: 1, end: 1 }] });
  expect(narrationRange(workbook, { ...step, interaction: { prompt: 'Solve these. 12 + 2' } })).toBeNull();
  expect(sentencePieces(first.content.prompt, [first.narration])).toEqual([
    { index: 0, text: 'Solve these.' }, { index: null, text: '\n\n81 + 14' },
  ]);
});

describe('spokenParts', () => {
  it('finds the spoken sentence in the text on screen, across line breaks', () => {
    const text = 'Lesson Practice\n\n1. Complete the problems by\nregrouping.\n\n500,000 - 137,573';
    expect(spokenParts(text, ['Lesson Practice', '1. Complete the problems by regrouping.']))
      .toEqual({ before: 'Lesson Practice\n\n', spoken: '1. Complete the problems by\nregrouping.', after: '\n\n500,000 - 137,573' });
  });
  it('marks a repeated sentence in its own place', () => {
    expect(spokenParts('Try again. Look closely. Try again.', ['Try again.', 'Look closely.', 'Try again.']).before).toBe('Try again. Look closely. ');
  });
  it('gives nothing when the text does not contain it', () => {
    expect(spokenParts('Something else entirely.', ['Not here.'])).toBeNull();
    expect(spokenParts('', ['Anything.'])).toBeNull();
  });
});

describe('sentencePieces', () => {
  it('cuts the text at each recorded sentence so a tap knows where to read from', () => {
    expect(sentencePieces('Hi, Lucas. Today we compare.\n\nLook closely.', ['Hi, Lucas.', 'Today we compare.', 'Look closely.']))
      .toEqual([{ text: 'Hi, Lucas.', index: 0 }, { text: ' ', index: null }, { text: 'Today we compare.', index: 1 },
        { text: '\n\n', index: null }, { text: 'Look closely.', index: 2 }]);
  });
  it('keeps a repeated sentence in its own place and gives up when a sentence is missing', () => {
    expect(sentencePieces('Try again. Look. Try again.', ['Try again.', 'Look.', 'Try again.']).map((p) => p.index)).toEqual([0, null, 1, null, 2]);
    expect(sentencePieces('Something else.', ['Not here.'])).toBeNull();
  });
});
