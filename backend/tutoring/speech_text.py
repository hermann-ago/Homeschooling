"""What the voice is sent: the lesson's words without the page furniture around them.

A lesson shows book text as printed, answer lines and boxes included ("Termina: ______",
"Bal( )o", "• a fact"). A voice reads those marks aloud or stumbles over them, so every
narration provider receives the sentences through `for_voice`. The text the child sees,
the guide and its hash are unchanged; only the spoken copy loses the marks. Numbers, math
signs and ordinary punctuation are words to a voice and stay.
"""
import re
import unicodedata

from num2words import num2words

# An answer line or box: underscores, a row of dots or dashes, empty brackets.
GAP = re.compile(r'_+|\.{4,}|…{2,}|-{3,}|–{2,}|—{2,}|\(\s*\)|\[\s*\]')
PAUSE = '\x00'  # where a gap stood, until we know whether a pause belongs there
# Marks that only lay out a page or a chat message.
LAYOUT = re.compile(r'[*#`|•◦▪▫■□☐☑☒✓✔✗✘➢➤►▶◆◇○●]')
KEEP_SYMBOLS = set('°%$€£¢&@')


def _dropped(ch):
    """Emoji and other pictures; private and broken characters."""
    return ch not in KEEP_SYMBOLS and unicodedata.category(ch) in ('So', 'Cs', 'Co')


def speakable(text):
    """One sentence as the voice should hear it; empty when it held only marks.

    A blank the child fills in becomes a short pause ("The … was a king", "Va … o",
    "died within…"); a box or line that only marks where to write is dropped: an answer
    line after a label ("Termina: ____") and a tick box opening a line ("( ) Lili…").
    A sentence without such marks is returned untouched, so its recording stays valid."""
    text = str(text or '')
    if not (GAP.search(text) or LAYOUT.search(text) or any(_dropped(ch) for ch in text)):
        return text
    text = GAP.sub(f' {PAUSE} ', text)
    text = LAYOUT.sub(lambda mark: ', ' if mark.group(0) == '|' else ' ', text)
    text = ''.join(ch for ch in text if not _dropped(ch))
    text = re.sub(r'\s+', ' ', text).strip()
    text = re.sub(rf'{PAUSE}(?:[\s,;]*{PAUSE})+', PAUSE, text)  # "___, ___, ___" is one pause
    text = re.sub(rf'(^|[:(\[«“"])\s*{PAUSE}\s*', r'\1 ', text)
    text = text.replace(PAUSE, '…')
    text = re.sub(r'\s+', ' ', text).strip()
    text = re.sub(r'\s+([,.;:!?)\]»”])', r'\1', text)
    text = text.replace('….', '…')
    text = re.sub(r'([,;:])(?:\s*[,;:])+', r'\1', text)  # left behind where a mark sat between two
    text = re.sub(r'^[,;:\s]+', '', text)
    return re.sub(r'[,;]\s*$', '', text)


def for_voice(passage):
    """The passage with each sentence made speakable. A sentence of marks alone is kept as
    a short pause so every sentence still has its own place in the recording."""
    sentences = []
    for sentence in passage['sentences']:
        original = sentence['text']
        text = speakable(original)
        if text.endswith(':') and GAP.search(original.rsplit(':', 1)[-1]):
            text = text[:-1] + '.'  # "Termina: ____" is said as a word in a list, not a lead-in
        sentences.append(sentence if text == original else {**sentence, 'text': text or '…'})
    return {**passage, 'sentences': sentences}


# Printed calculations, values to copy, and rows of a numeric table.
# Require a digit and only numeric notation after an optional item label.
PRACTICE_LABEL = re.compile(r'^(?:\([A-Za-z0-9]{1,3}\)|[A-Za-z][.)]|[A-Za-z]\s*=|[0-9]{1,3}[.)])\s+')
PRACTICE_ROW = re.compile(r'(?=.*\d)[\d\s.,:;|()\[\]<>≤≥=+±×x÷*/^−–_%$€£¢°?!…-]+')


def _practice_row(text):
    return PRACTICE_ROW.fullmatch(PRACTICE_LABEL.sub('', text, count=1)) is not None


def book_work_directions(prompt, directions, language):
    """Return the spoken part of a printed exercise without editing the exercise."""
    selected = ' '.join(directions.split()) if directions is not None else ''
    if selected:
        original = ' '.join(prompt.split())
        if not original.startswith(selected) or (len(original) > len(selected)
                and original[len(selected)].isalnum() and selected[-1].isalnum()):
            raise ValueError('Book work spoken_directions must be the opening words of its prompt.')
    lines = []
    for line in (prompt if directions is None else directions).splitlines():
        if _practice_row(line.strip()):
            # Keep directions on either side as separate sentences, so their
            # spoken parts still match the original text for highlighting.
            lines.append('')
            continue
        lead, colon, problem = line.rpartition(':')
        lines.append(lead + colon if colon and lead.strip() and _practice_row(problem.strip()) else line)
    spoken = '\n'.join(lines).strip()
    if spoken:
        return spoken
    return 'Faça o exercício que aparece na página.' if language == 'pt-BR' else 'Do the exercise shown on the page.'


ARITHMETIC = re.compile(r'(?<![\w,.€£$])\d+(?:[,.]\d{3})*(?:\s*[+=×÷−]\s*\d+(?:[,.]\d{3})*)+(?!\w|[,.]\d)')
OPERATOR_WORDS = {
    'en-US': {'+': 'plus', '=': 'equals', '×': 'times', '÷': 'divided by', '−': 'minus'},
    'pt-BR': {'+': 'mais', '=': 'igual a', '×': 'vezes', '÷': 'dividido por', '−': 'menos'},
}


def say_arithmetic(text, language):
    """Read whole-number equations aloud and keep the on-screen notation intact."""
    operators = OPERATOR_WORDS[language]
    separator, other, locale = ('.', ',', 'pt_BR') if language == 'pt-BR' else (',', '.', 'en')

    def render(match):
        tokens = re.split(r'\s*([+=×÷−])\s*', match.group())
        if any(other in number for number in tokens[::2]):
            return match.group()  # A decimal or foreign grouping needs explicit wording.
        return ' '.join(operators[token] if token in operators else
                        num2words(int(token.replace(separator, '')), lang=locale) for token in tokens)

    return ARITHMETIC.sub(render, text)



FRACTION = re.compile(
    r'(?<![\w./])(?:(?P<whole>\d+)\s+)?(?P<numerator>\d+)/(?P<denominator>[1-9]\d*)(?![\w/]|\.\d)'
)
MATH_SYMBOL = re.compile(r'(?<!\S)[+−×÷=<>](?=$|[\s,.;:?!])')


def _grouped_number(language):
    separator, locale = ('.', 'pt_BR') if language == 'pt-BR' else (',', 'en')
    pattern = rf'\d{{1,3}}(?:{re.escape(separator)}\d{{3}})+(?!\w|[.,]\d)'
    return separator, locale, pattern


def say_grouped_integers(text, language, *, pause_lists=True):
    """Spell out grouped digits and separate adjacent values in a printed row."""
    separator, locale, number = _grouped_number(language)
    groups = re.compile(rf'(?<![\w.,€£$]){number}')
    following_number = re.compile(rf'[ \t]+{number}')

    def render(match):
        words = num2words(int(match[0].replace(separator, '')), lang=locale)
        return words + '.' if pause_lists and following_number.match(text, match.end()) else words

    return groups.sub(render, text)


def split_number_row(text, language):
    """Separate dense printed values for synthesis without adding spoken words."""
    _, _, number = _grouped_number(language)
    matches = list(re.finditer(rf'(?<![\w.,€£$]){number}', text))
    if len(matches) < 3:
        return []
    ends = [match.end() for match in matches[:-1]] + [len(text)]
    return [text[start:end].strip() for start, end in zip([0, *ends[:-1]], ends)]


def say_printed_number(text, language):
    """Spell out a standalone printed item number so speech treats it as a word."""
    match = re.fullmatch(r'([0-9]{1,3})[.)]', text.strip())
    if not match:
        return text
    locale = 'pt_BR' if language == 'pt-BR' else 'en'
    return num2words(int(match[1]), lang=locale).capitalize() + '.'


MARKED_SYLLABLES = re.compile(r'(?<!\w)[A-ZÀ-ÖØ-Þ]{1,3}(?:\s+—\s+[A-ZÀ-ÖØ-Þ]{1,3})+(?!\w)')


def say_marked_syllables(text, language):
    """Render short, explicitly separated syllables as spoken fragments."""
    if language != 'pt-BR':
        return text
    return MARKED_SYLLABLES.sub(lambda match: ', '.join(part.strip().lower() for part in match[0].split('—')), text)


def say_numeric_abbreviations(text, language):
    """Expand unambiguous number forms before recording and alignment."""
    if language == 'en-US':
        def group(match):
            word = num2words(int(match[2]), lang='en')
            return match[1] + (word[:-1] + 'ies' if word.endswith('y') else word + 's')

        return re.sub(r'\b(by\s+)([1-9]\d{0,3})s\b', group, text, flags=re.IGNORECASE)
    if language == 'pt-BR':
        def edition(match):
            ordinal = num2words(int(match[1]), lang='pt_BR', to='ordinal')
            return re.sub(r'o\b', 'a', ordinal)

        return re.sub(r'\b([1-9]\d?)(?:\.\s*)?[aª](?=\s+ediç(?:ão|ões)\b)',
                      edition, text, flags=re.IGNORECASE)
    return text


def say_math(text, language):
    """Read common printed notation without changing the source or solving an exercise."""
    pt = language == 'pt-BR'
    locale, conjunction, fraction_bar = ('pt_BR', 'e', 'sobre') if pt else ('en', 'and', 'over')
    operators = {**OPERATOR_WORDS[language],
                 '<': 'menor que' if pt else 'less than', '>': 'maior que' if pt else 'greater than'}

    def fraction(match):
        words = [num2words(int(match['numerator']), lang=locale), fraction_bar,
                 num2words(int(match['denominator']), lang=locale)]
        if match['whole']:
            words[:0] = [num2words(int(match['whole']), lang=locale), conjunction]
        return ' '.join(words)

    text = FRACTION.sub(fraction, text)
    return MATH_SYMBOL.sub(lambda match: operators[match[0]], say_arithmetic(text, language))
