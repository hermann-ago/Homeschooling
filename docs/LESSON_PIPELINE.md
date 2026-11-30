# How a lesson is made

This is the current, complete description of lesson preparation. Older write-ups
are in `docs/archive/` for history only; when they disagree with this file, this
file is right. The plan that produced it is `docs/plans/LESSON_PACKAGE_PLAN.md`.

**Guiding rule: hard rules live in code; judgment lives in the prompt.** When a
prepared lesson goes wrong, first decide which it is. A broken rule (missing
reading, missing exercise, an answer leak, a question that doesn't wait) is fixed
in a validator. A judgment problem (thin teaching, awkward pacing, wrong tone) is
fixed in the family style, a subject's notes, or the teaching guidance — and
checked with the eval set — not by adding another prohibition to the prompt.

## 1. Sources (no AI)

- **Books** belong to a subject with a role: textbook, workbook, test, combined,
  answer_key, reference. A **topic** is one lesson: a page range of the main
  book with optional `start_at` / `stop_before` headings, and a recorded
  `language` (which sets the lesson and narration language).
- **Adding books** (Curriculum → Books & lessons → Add books / Organize books):
  saving the collection sets up each new book in the background
  (`BookService.prepare_collection` → import job): its chapter map from the
  contents (bookmarks only when they are real chapters; contents pages that wrap
  titles and leader dots are handled; numbered lessons are preferred over unit
  headings), lessons from the main book, the PDF filed into the child's subject
  folder, and the book's text fingerprint for answer keys. No AI is involved.
  The map also records the book's page offset (printed page labels on a lesson's
  pages come from it when the page's own number is unclear) and any contents
  entries past the PDF's last page, which the chapter maps panel reports as
  missing pages. A new book's lessons are planned at once only when nothing else
  in the subject still is; otherwise they wait as an extra book until the family
  makes it the main book or lets it continue the course. They take the subject's
  recorded language and the book's file name. A corrected chapter map replaces a
  book's map-made lessons only while nothing uses them.
- **Lesson pages** (`navigation.selections`) add exercise or reference pages from
  other books in the subject. Chapter maps make choosing them quick.
- **Answer keys** (`answer_keys.py`) are found locally, from a per-book
  fingerprint cached by checksum (headings, labels and phrase hashes per page):
  - a *labelled key section* — a page headed "Answer Key / Answers / Gabarito /
    Respostas" with answers under labels such as "Chapter 24 Test" or "Lição 3";
    the lesson's own label picks the pages;
  - a *filled-in copy* — a separate key PDF (role `answer_key`) that reproduces
    the student pages with answers: each lesson page is matched to the key page
    repeating its printed text (e.g. Math 4 Lesson 1 → key page 3).
  Pages the family selects with role `answer_key` take precedence.
- **Shared exercise pages** (`exercise_assignment`): when lessons share
  exercise pages (a chapter test linked to each section of its chapter), the
  first preparation on that page set makes one small AI call with every
  sharing lesson's reading side by side. It assigns each printed item to
  exactly one lesson: the lesson whose reading teaches it, or the last one when
  no single reading does. The assignment is saved per page set and reused. The
  family can view or replace it at `/api/topics/{id}/exercise-assignment`
  (`lesson_workflow.py assign` runs it for the Codex workflow). Lessons whose
  exercise pages are their own need no assignment.
- **Bundles** (`navigation.attach`): the *student* PDF (assigned + linked pages)
  and the *private* PDF (the same plus key pages). The child only ever sees the
  student bundle.
- **Numbered page text**: the lesson's own sentences from the PDF text layer
  (`passages.load`), with paragraph numbers. No whole-book extraction.
  **Page furniture** (`passages.page_furniture`) is left out: a line printed on
  at least 80% of the book's text pages, from a 24-page sample across the book,
  such as a buyer's watermark (which can carry a name, email or ID number), a
  running head or a copyright footer. Book-work quotations are checked against
  the same text, and `guide.save` removes furniture from transcribed readings and
  quotations, whichever way the lesson was written. A lesson prepared from the
  same pages before furniture was left out stays current (`passages.written_for`).

## 2. Writing (one AI call, or Codex)

`lesson_prompt.writer_prompt` composes, once each:

1. Lesson facts and the preparation policy (`page_script.VERSION`).
2. **Non-negotiables** — the six rules the app checks, including teaching from
   the book's point of view (no disclaimers distancing the tutor from the book).
3. **How to teach** — the model's judgment: find the passage's purpose, teach at
   the natural breaks, explain what the child would miss, choose the evidence
   each exercise needs.
4. Read-along rules (extra reading books only).
5. The family teaching style (editable in Settings) and the subject's notes
   (editable per subject; teaching parts apply now, grading parts later).
   Every extra reading book starts from one shared template
   (`library.teaching_template`, first written for Jonathan Gullible): warm
   explanations, concrete examples, the book taught as it presents itself, and
   an end-of-chapter check.
6. What the app knows about the learner (preferences, learning memory, and the
   lessons recently finished in their other subjects, so a lesson can link to
   the same person, event or idea). Extra reading books get this too unless
   `library.reuse_prepared_lessons` is on; a lesson saved for the next child
   is written for "the reader" without any learner context.
7. Page map (with each page's printed number), boundaries, this lesson's items
   on shared exercise pages, answer-key pages (teacher-only), source notes,
   revision feedback, output format, numbered page text.

Answer secrecy is stated as narrowly as the code checks it: no answer in an
exercise or the explanation just before it. Teaching the reading fully is
required even when a later exercise asks about it.

The writer receives the private bundle when key pages exist, otherwise the
student bundle. Output: `welcome`, `turns`, `closing`, where a turn is

- `say` — teaching; waits for Continue.
- `read` — either `first/last` numbered sentences (the app inserts the exact
  words) or transcribed `text` with its pages (for garbled or missing text
  layers, captions, other books).
- `ask` — the tutor's own question (discussion, retelling, reasoning).
- `book_work` — an original exercise with its page, the printed `items` it
  covers and its response format, plus teacher-only `answer` / `answer_page`
  copied from the key. Independent calculations can have separate spoken
  directions. The full exercise still appears on screen and the voice reads the
  directions before handing the work over. When the lesson has the book's video (`tutoring/videos.py`),
  the writer sets `video: true` on the book_work turn that asks the child to
  watch it, and the video plays inside that step; unmarked scripts get a video
  step after the welcome.

Model and budget: `gpt-6.1-sol`, high reasoning, `MAX_PLAN_OUTPUT` 32,768 tokens.

## 3. Compiling and checking (no AI)

`page_script.compile_script` turns the script into the activity engine's guide:
references become exact text (split at paragraphs into ≤11,000-character
segments); reading pages must be attached student pages; book work must point at
student pages; on shared exercise pages the script covers exactly the lesson's
assigned items, each once; a key answer may not appear in its own open prompt or in the
explanation just before it; read-along books may not ask for answers. Answers
stay in the frozen raw script (`guides.context_snapshot.teaching_script`), never
in child content.

## 4. Review (one AI call, or the family)

`script_review` checks the compiled lesson against the private bundle: omitted
reading or exercises, changed options, answer leaks, factual contradictions,
questions that don't wait. Tone and pacing are advice only. Codex imports are
recorded as a family review. Narration can be bought only after approval. The
voice is sent each sentence through `speech_text.for_voice`: blanks to fill in
become a short pause, answer lines, tick boxes, bullets and emoji are left out, and
the text on screen keeps them.

## 5. The lesson

The running session pins its guide, sources and skill version. When a newer
script is prepared while a session is unfinished, the start screen offers
**Start the updated lesson** (the old thread is kept as superseded) or
**Continue the earlier version**; starting never swaps versions silently.
Subject notes hold only what is particular to a subject; general teaching
guidance lives once, in the family style and the writer prompt. Book work is answered with a photo by default and checked in the
background while the lesson continues (ACTIVITY_ENGINE.md, "Book work answered
with a photo"). For book work the
grader receives the pinned key answer (`page_script.answer_for`) as teacher-only
context, plus the private bundle for disputes. Evidence type comes from the
exercise's declared response format. Hands-on work judged by looking (lines,
colouring, tracing) uses `parent_check`: the child sends a photo and the tutor
checks the marks; what the photo cannot settle waits for a grown-up's
**Looks good** (ACTIVITY_ENGINE.md, "Hands-on work"). A grown-up can also
confirm it in the step, and that records no grade. A grown-up can
also confirm any other unassigned book exercise from the lesson help. In a subject set to **Book exercises: Done in the book**, the
child does each exercise in the book and moves on without sending answers;
the closing step offers an optional photo check of the pages
(ACTIVITY_ENGINE.md, "Book work done in the book"). The family sees every recorded answer in
Curriculum → Prepare lesson → Script review → **Answer key (teacher only)**.

## After a lesson

Finishing a lesson queues the subject's next lesson (script, review, voice) as
a background preparation job (`curriculum_preparation.prepare_next`, off with
config `preparation.auto_next = false`). Editing a teaching skill (the
subject's or the family style) does not rewrite a lesson whose saved script
passed its review: it stays current, marked as written with an earlier skill,
and the family can still choose "Generate a new tutor script". A script its
review sent back is written again under the edited skill. Each saved script shows its origin:
written by the app, revised (an app script changed afterwards, with
`revision_of`), or written by hand.

## Storage

Narration stays for every lesson not yet completed and for each subject's five
most recently completed lessons (`audio_retention`); older finished lessons
keep their scripts and every learner record, and can be narrated again. The
AI-usage ledger drops its raw copy of a recording once it is published. Two
backups of each database are kept. Book lessons are prepared fresh for each
child unless `library.reuse_prepared_lessons` is turned on.

## Preparing with Codex or Claude instead of the API

See `CODEX_LESSON_WORKFLOW.md`: export the packet (free), write `script.json`
to `schema.json` following `prompt.txt` and `source.pdf`, validate, import.

## Measuring changes

`backend/tools/lesson_eval.py` scores a prepared guide against hand-written
expectations in `docs/plans/eval/` (reading coverage, exercises, answer leaks,
questions in narration, explanation density). Use it with
`docs/plans/lesson-eval-rubric.md` before and after any prompt or contract change.
