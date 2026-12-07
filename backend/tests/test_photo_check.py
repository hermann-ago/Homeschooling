"""Book work answered with a photo: the lesson moves on while the check runs."""
import pytest

from tests.test_activity_engine import event, invoke
from tests.test_interactive import prepare, start
from tests.test_lesson_overview import reach_question
from tests.test_paced_book_work import PNG, photo
from tutoring import photo_check
from tutoring.activity_engine import service
from tutoring.service import TutorConflict, TutorError


def lesson(harness, monkeypatch, inline=True):
    """The seeded lesson with its question turned into required book work."""
    seeded, guide = prepare(harness, monkeypatch)
    legacy = start(harness, seeded, guide)
    engine = service(harness.ctx)
    engine.background_checks = not inline
    state = engine.state(legacy['session_id'])
    question = next(a for a in harness.ctx.store.find('lesson_actions', session_id=state['session_id']) if a['activity_kind'] == 'ask_question')
    with harness.ctx.store.transaction() as tx:
        tx.update('lesson_actions', question['id'], {'origin': 'required_book', 'activity_kind': 'request_book_work'})
    return engine, reach_question(engine, engine.state(state['session_id'])), question


def snap(harness, engine, state, name='page.png'):
    evidence = photo(harness, state, name)
    return event(engine, engine.state(state['session_id']), 'snap_work', {'evidence_ids': [evidence]})


def reader(result='Correct', answer='He united the tribes', uncertain=False, feedback='Well done.'):
    def read(prompt, **kwargs):
        assert 'teacher_key' in prompt and kwargs['images']
        import json
        tasks = json.loads(prompt.split(photo_check.TASKS)[1])
        return {'items': [{'item_id': t['item_id'], 'answer': answer, 'uncertain': uncertain, 'result': result, 'feedback': feedback} for t in tasks]}
    return read


@pytest.mark.parametrize('photo_model,reader_model', [('balanced', 'gpt-6.1-sol'), ('luna', 'gpt-6-luna')])
def test_a_photo_moves_the_lesson_on_and_a_right_answer_turns_green(harness, monkeypatch, photo_model, reader_model):
    engine, state, question = lesson(harness, monkeypatch)
    assert state['active_activity']['snap'] is True
    saved = harness.call('PUT', '/api/ai/settings', json={'photo_model': photo_model})
    assert saved.json()['photo_model'] == photo_model

    def read(prompt, **kwargs):
        assert harness.ctx.ai.selection() == ('openai', reader_model)
        return reader()(prompt, **kwargs)

    monkeypatch.setattr(harness.ctx.ai, 'generate', read)
    evidence = photo(harness, state)
    state = event(engine, engine.state(state['session_id']), 'snap_work', {'evidence_ids': [evidence]})
    assert state['active_activity']['kind'] == 'close_lesson' and state['checking'] is False
    row = harness.ctx.store.get('lesson_actions', question['id'])
    assert row['status'] == 'answered'
    assert state['progress']['items'] == [{'id': question['action_id'], 'outcome': 'first_try'}]
    attempt = harness.ctx.store.all('attempts')[0]
    assert attempt['first_result'] == 'Correct' and attempt['first_answer'] == 'He united the tribes'
    response = harness.ctx.store.find('activity_responses', session_id=state['session_id'])[0]
    assert response['method'] == 'photo' and response['status'] == 'assessed' and response['evidence_ids'] == [evidence]
    state = event(engine, state, 'finish')
    assert harness.ctx.store.get('tutor_sessions', state['session_id'])['status'] == 'completed'


@pytest.mark.parametrize('model_answer,uncertain,verdict', [
    ('81,234\n62', False, 'Correct'),
    ('81,234\n61', False, 'Not yet'),
    ('81,234', False, 'Unreadable'),
    ('81,234\n62', True, 'Unreadable'),
])
def test_keyed_whole_number_photo_uses_luna_without_sending_the_key(harness, monkeypatch, model_answer, uncertain, verdict):
    import httpx
    import json
    from services.ai_provider import DEFAULT_MODEL

    engine, state, question = lesson(harness, monkeypatch)
    monkeypatch.setattr(photo_check, '_key', lambda *_: {
        'answer_key': '81,234; 62', 'answer_items': ['81,234', '62']})
    with harness.ctx.store.transaction() as tx:
        current = tx.get('lesson_actions', question['id'])
        tx.update('lesson_actions', question['id'], {'activity_content': {
            **current['activity_content'], 'evidence_requirement': 'answer', 'require_reasoning': False}})
    calls = []
    monkeypatch.setenv('OPENAI_API_KEY', 'test-openai-never-real')
    def respond(request):
        assert request.url.path == '/v1/responses'
        body = json.loads(request.content)
        calls.append(body)
        assert body['model'] == DEFAULT_MODEL
        assert body['prompt_cache_options'] == {'mode': 'explicit'}
        assert body['text']['format']['name'] == 'NumberPhotoReplyExact'
        assert '81,234' not in body['input'][0]['content'][0]['text']
        reply = json.dumps({'items': [{
            'item_id': question['action_id'], 'answer': model_answer, 'uncertain': uncertain}]})
        return httpx.Response(200, json={'status': 'completed', 'usage': {'input_tokens': 100, 'output_tokens': 10},
            'output': [{'content': [{'type': 'output_text', 'text': reply}]}]})
    harness.ctx.ai.http = httpx.Client(transport=httpx.MockTransport(respond))
    state = snap(harness, engine, engine.state(state['session_id']))
    assert len(calls) == 1
    job = next(j for j in harness.ctx.store.find('activity_jobs', session_id=state['session_id']) if j['kind']=='photo_check')
    assert job['result']['items'][0]['result'] == verdict
    assert job['input_snapshot']['model'] == DEFAULT_MODEL


def test_non_numeric_work_keeps_the_careful_reader():
    task = {'item_id': 'a1', 'evidence': 'answer', 'answer_format': 'text',
            'teacher_key': {'answer_key': '4; 5', 'answer_items': ['4', '5']}}
    assert photo_check.number_keys([task]) == {'a1': ['4', '5']}
    assert not photo_check.number_keys([{**task, 'teacher_key': {
        'answer_key': '4,000', 'answer_items': ['4,000']}}], 'pt-BR')
    for evidence in ('spelling', 'handwriting', 'marks', 'written_steps', 'diagram'):
        assert not photo_check.number_keys([{**task, 'evidence': evidence}])
    assert not photo_check.number_keys([{**task, 'require_reasoning': True}])
    assert not photo_check.number_keys([{**task, 'teacher_key': {
        'answer_key': '4 + 5 = 9', 'answer_items': ['4', '5', '9']}}])


def test_a_wrong_answer_waits_in_the_tracker_and_can_be_fixed_then_returns(harness, monkeypatch):
    engine, state, question = lesson(harness, monkeypatch)
    monkeypatch.setattr(harness.ctx.ai, 'generate', reader('Not yet', 'He fought them', feedback='Look again at the tribes.'))
    state = snap(harness, engine, state)
    item = state['progress']['items'][0]
    assert item['outcome'] == 'fix' and item['check']['read'] == 'He fought them' and item['check']['feedback'] == 'Look again at the tribes.'
    # The tracker can voice the tutor's saved reply for this exercise.
    reply = harness.ctx.store.get('lesson_dialogue', item['check']['reply_id'])
    assert reply['role'] == 'teacher' and reply['text'] == 'Look again at the tribes.'
    assert harness.ctx.store.get('lesson_actions', question['id'])['status'] == 'fix'
    closing = state['active_activity']['id']
    state = event(engine, state, 'fix_work', {'activity_id': question['action_id']})
    active = state['active_activity']
    assert active['id'] == question['action_id'] and active['status'] == 'pending' and active['snap']
    assert active['fix'] == {'read': 'He fought them', 'result': 'Not yet', 'feedback': 'Look again at the tribes.'}
    with pytest.raises(TutorConflict):  # One fix at a time.
        event(engine, state, 'fix_work', {'activity_id': question['action_id']})
    monkeypatch.setattr(harness.ctx.ai, 'generate', reader())
    state = snap(harness, engine, state, 'again.png')
    assert state['active_activity']['id'] == closing
    assert state['progress']['items'][0]['outcome'] == 'again'
    row = harness.ctx.store.get('lesson_actions', question['id'])
    assert row['status'] == 'answered' and not row['return_cursor']
    assert len(harness.ctx.store.find('activity_responses', session_id=state['session_id'])) == 2
    # The second check knows it is a second try and what was said the first time.
    tasks = [job['input_snapshot']['tasks'][0] for job in sorted(harness.ctx.store.find('activity_jobs', session_id=state['session_id']),
             key=lambda j: str(j['created_at'])) if (job.get('input_snapshot') or {}).get('tasks')]
    assert [t['try_number'] for t in tasks] == [1, 2]
    assert tasks[0]['earlier_replies'] == [] and 'Look again at the tribes.' in tasks[1]['earlier_replies'][-1]


def test_fix_later_returns_without_changing_the_result(harness, monkeypatch):
    engine, state, question = lesson(harness, monkeypatch)
    monkeypatch.setattr(harness.ctx.ai, 'generate', reader('Not yet', 'He fought them'))
    state = snap(harness, engine, state)
    closing = state['active_activity']['id']
    state = event(engine, state, 'fix_work', {'activity_id': question['action_id']})
    state = event(engine, state, 'fix_later')
    assert state['active_activity']['id'] == closing
    assert harness.ctx.store.get('lesson_actions', question['id'])['status'] == 'fix'
    # Finishing with something left to fix is allowed; it stays to practise and can be continued later.
    state = event(engine, state, 'finish')
    summary = harness.ctx.store.get('tutor_sessions', state['session_id'])['completion_summary']
    assert [w['activity_id'] for w in summary['pending_work']] == [question['action_id']]
    assert summary['photo_checks']['to_practise'] == [question['action_id']]
    assert state['progress']['items'][0]['outcome'] == 'practise'


def test_an_unsure_reading_is_not_marked_wrong(harness, monkeypatch):
    engine, state, question = lesson(harness, monkeypatch)
    monkeypatch.setattr(harness.ctx.ai, 'generate', reader('Not yet', 'He ??? them', uncertain=True, feedback='I could not read this.'))
    state = snap(harness, engine, state)
    assert state['progress']['items'][0]['check']['result'] == 'Unreadable'
    assert harness.ctx.store.all('attempts')[0]['first_result'] == 'Unreadable'


def test_a_failed_check_keeps_the_photo_and_retries(harness, monkeypatch):
    engine, state, question = lesson(harness, monkeypatch)

    def fail(*args, **kwargs):
        raise RuntimeError('provider down')
    monkeypatch.setattr(harness.ctx.ai, 'generate', fail)
    state = snap(harness, engine, state)
    item = state['progress']['items'][0]
    assert item['outcome'] == 'unchecked' and 'Nothing was marked wrong' in item['check']['error']
    assert state['checking'] is False and not harness.ctx.store.all('attempts')
    monkeypatch.setattr(harness.ctx.ai, 'generate', reader())
    state = event(engine, state, 'retry_photo_check', {'activity_id': question['action_id']})
    assert state['progress']['items'][0]['outcome'] == 'first_try'


@pytest.mark.parametrize('formats,single,labeled', [
    (('true_false', 'true_false', 'true_false'), False, False),
    (('true_false', None, None), False, False),
    (('true_false', None, None), True, False),
    ((None, None, None), False, True),
])
def test_one_photo_covers_same_page_exercises_with_separate_results(harness, monkeypatch, formats, single, labeled):
    engine, state, _ = lesson(harness, monkeypatch)
    prompts = ('The Mongols lived in tents.', 'Where was Genghis Khan born?',
               'What did he unite?', 'Write the name of a tribe.')
    for prompt, answer_format in zip(prompts, (*formats, None), strict=True):
        state = invoke(engine, state, content={'prompt': prompt, **({'answer_format': answer_format} if answer_format else {})})
    rows = sorted((a for a in harness.ctx.store.find('lesson_actions', session_id=state['session_id'])
                   if a['prompt'] in prompts), key=lambda a: prompts.index(a['prompt']))
    with harness.ctx.store.transaction() as tx:
        for order, row in enumerate(rows):
            ref = {'document_id': 1, 'page': 9 if labeled or order < 3 else 10}
            if labeled:
                ref['quote'] = (f'Answer these: {chr(97 + order)}. {row["prompt"]}' if order < 3
                                else f'Complete the next exercise: a. {row["prompt"]}')
            tx.update('lesson_actions', row['id'], {'origin': 'required_book', 'source_refs': [ref],
                      'parent_activity_id': None, 'activity_order': -300 + order})
        tx.update('lesson_playback', state['session_id'], {'action_id': rows[0]['action_id']})
    state = engine.state(state['session_id'])

    submitted = rows[:1] if single else rows[:3]

    def read(prompt, **kwargs):
        assert (photo_check.TOGETHER.format(n=3) in prompt) is (not single)
        return {'items': [{'item_id': row['action_id'], 'answer': 'An answer', 'uncertain': False,
                           'result': 'Not yet' if index == 1 else 'Correct', 'feedback': 'Checked.'}
                          for index, row in enumerate(submitted)]}

    monkeypatch.setattr(harness.ctx.ai, 'generate', read)
    assert state['active_activity']['id'] == rows[0]['action_id']
    assert state['active_activity']['together'] == [{'id': row['action_id'], 'prompt': row['prompt']} for row in rows[1:3]]
    evidence = photo(harness, state)
    payload = {'evidence_ids': [evidence], **({'single_item': True} if single else {})}
    event(engine, engine.state(state['session_id']), 'snap_work', payload)
    statuses = [harness.ctx.store.get('lesson_actions', row['id'])['status'] for row in rows]
    assert statuses == (['answered', 'pending', 'pending', 'pending'] if single else ['answered', 'fix', 'answered', 'pending'])
    jobs = harness.ctx.store.find('activity_jobs', session_id=state['session_id'], kind='photo_check')
    assert len(jobs) == 1 and jobs[0]['input_snapshot']['items'] == [row['action_id'] for row in submitted]


def test_a_running_check_holds_the_finish_and_a_stale_result_is_not_applied(harness, monkeypatch):
    engine, state, question = lesson(harness, monkeypatch, inline=False)
    started = []
    monkeypatch.setattr(photo_check.threading, 'Thread', lambda **kwargs: type('T', (), {'start': lambda self: started.append(kwargs)})())
    state = snap(harness, engine, state)
    assert state['checking'] is True and state['progress']['items'][0]['outcome'] == 'checking' and len(started) == 1
    assert harness.ctx.store.get('lesson_actions', question['id'])['status'] == 'checking'
    with pytest.raises(TutorConflict):
        event(engine, state, 'finish')
    # The child goes back to the exercise before the result arrives: that result must not overwrite the new try.
    state = event(engine, engine.state(state['session_id']), 'go_back')
    assert state['active_activity']['id'] == question['action_id'] and state['active_activity']['status'] == 'pending'
    monkeypatch.setattr(harness.ctx.ai, 'generate', reader('Not yet', 'old photo'))
    job = harness.ctx.store.find('activity_jobs', session_id=state['session_id'], kind='photo_check')[0]
    photo_check.run(engine, job['id'])
    assert harness.ctx.store.get('activity_jobs', job['id'])['status'] == 'completed'
    assert harness.ctx.store.get('lesson_actions', question['id'])['status'] == 'pending' and not harness.ctx.store.all('attempts')


def test_paced_lessons_and_other_steps_do_not_take_photo_answers(harness, monkeypatch):
    engine, state, question = lesson(harness, monkeypatch)
    state = event(engine, state, 'skip')
    assert not state['active_activity'].get('snap')
    with pytest.raises(TutorError):
        event(engine, state, 'snap_work', {'evidence_ids': ['x']})
    assert PNG


def test_a_photo_answer_still_to_fix_is_where_continuing_the_lesson_starts(harness, monkeypatch):
    engine, state, question = lesson(harness, monkeypatch)
    monkeypatch.setattr(harness.ctx.ai, 'generate', reader('Not yet', 'He fought them', feedback='Look again at the tribes.'))
    state = snap(harness, engine, state)
    for _ in range(10):
        if state['active_activity'] and state['active_activity']['kind'] == 'close_lesson':
            break
        state = event(engine, state, 'continue')
    state = event(engine, state, 'finish')
    assert [w['activity_id'] for w in state['learning_summary']['pending_work']] == [question['action_id']]
    continued = engine.repeat(state['session_id'], 'continue-the-fix', unfinished_only=True)
    assert continued['active_activity']['id'] == question['action_id']


def hands_on_lesson(harness, monkeypatch):
    """The seeded lesson with its question turned into hands-on book work (lines drawn on the page)."""
    seeded, guide = prepare(harness, monkeypatch)
    legacy = start(harness, seeded, guide)
    engine = service(harness.ctx)
    engine.background_checks = False
    state = engine.state(legacy['session_id'])
    step = next(a for a in harness.ctx.store.find('lesson_actions', session_id=state['session_id']) if a['activity_kind'] == 'ask_question')
    with harness.ctx.store.transaction() as tx:
        tx.update('lesson_actions', step['id'], {'origin': 'required_book', 'activity_kind': 'explain_or_observe', 'kind': 'activity',
            'prompt': 'Draw a line from each word to its meaning.',
            'activity_content': {'text': 'Draw a line from each word to its meaning.', 'parent_check': True}})
    return engine, reach_question(engine, engine.state(state['session_id'])), step


def test_hands_on_work_is_checked_from_a_photo_first(harness, monkeypatch):
    engine, state, step = hands_on_lesson(harness, monkeypatch)
    assert state['active_activity']['id'] == step['action_id'] and state['active_activity']['snap']
    prompts = []
    def read(prompt, **kwargs):
        prompts.append(prompt)
        return reader('Correct', 'Three lines, each to the right meaning')(prompt, **kwargs)
    monkeypatch.setattr(harness.ctx.ai, 'generate', read)
    state = snap(harness, engine, state)
    assert photo_check.MARKS in prompts[0] and '"evidence": "marks"' in prompts[0]
    item = next(i for i in state['progress']['items'] if i['id'] == step['action_id'])
    assert item['outcome'] == 'first_try' and item['hands_on']
    assert harness.ctx.store.get('lesson_actions', step['id'])['status'] == 'answered'


def test_marks_the_photo_cannot_settle_go_to_a_grown_up(harness, monkeypatch):
    engine, state, step = hands_on_lesson(harness, monkeypatch)
    # Even a "Correct" the reader is unsure of is not passed: a grown-up looks.
    monkeypatch.setattr(harness.ctx.ai, 'generate', reader('Correct', 'Some faint lines', uncertain=True, feedback='I could not see your lines clearly.'))
    state = snap(harness, engine, state)
    item = next(i for i in state['progress']['items'] if i['id'] == step['action_id'])
    assert item['outcome'] == 'grown_up' and item['check']['feedback'] == 'I could not see your lines clearly.'
    assert harness.ctx.store.get('lesson_actions', step['id'])['status'] == 'fix'
    state = event(engine, state, 'grown_up_checked', {'activity_id': step['action_id']})
    item = next(i for i in state['progress']['items'] if i['id'] == step['action_id'])
    assert item['outcome'] == 'done' and harness.ctx.store.get('lesson_actions', step['id'])['status'] == 'answered'
    assert not harness.ctx.store.find('attempts', session_id=state['session_id'])  # looked at, never graded
    with pytest.raises(TutorConflict):
        event(engine, state, 'grown_up_checked', {'activity_id': step['action_id']})


def test_a_clear_miss_in_hands_on_work_is_fixed_like_any_answer_and_a_grown_up_may_still_pass_it(harness, monkeypatch):
    engine, state, step = hands_on_lesson(harness, monkeypatch)
    monkeypatch.setattr(harness.ctx.ai, 'generate', reader('Not yet', 'Two lines cross to the wrong meanings', feedback='Look again at the second word.'))
    state = snap(harness, engine, state)
    item = next(i for i in state['progress']['items'] if i['id'] == step['action_id'])
    assert item['outcome'] == 'fix' and item['hands_on']
    state = event(engine, state, 'fix_work', {'activity_id': step['action_id']})
    assert state['active_activity']['id'] == step['action_id'] and state['active_activity']['snap']
    state = event(engine, state, 'parent_check', {'result': 'checked'})  # the grown-up's look is still offered in the step
    assert harness.ctx.store.get('lesson_actions', step['id'])['status'] == 'answered'


def test_a_grown_up_can_pass_an_answer_the_check_misread(harness, monkeypatch):
    """Lucas's diagram: the reader missed a small AJ label three times; a parent saw it in the book."""
    engine, state, question = lesson(harness, monkeypatch)
    monkeypatch.setattr(harness.ctx.ai, 'generate', reader('Partly correct', 'He fought them', feedback='Look again.'))
    state = snap(harness, engine, state)
    assert state['progress']['items'][0]['outcome'] == 'fix'
    action = harness.ctx.store.get('lesson_actions', question['id'])
    assert action['review_id']  # the misread verdict scheduled practice
    graded = harness.ctx.store.find('attempts', session_id=state['session_id'])
    state = event(engine, state, 'grown_up_checked', {'activity_id': question['action_id']})
    assert state['progress']['items'][0]['outcome'] == 'done'
    assert harness.ctx.store.get('lesson_actions', question['id'])['status'] == 'answered'
    assert harness.ctx.store.find('attempts', session_id=state['session_id']) == graded  # the check's verdict is kept, no new grade
    review = harness.ctx.store.get('reviews', action['review_id'])
    assert review['status'] == 'Withdrawn' and review['next_due'] is None
    with pytest.raises(TutorConflict):  # passed once; nothing left to pass
        event(engine, state, 'grown_up_checked', {'activity_id': question['action_id']})


@pytest.mark.parametrize('unseen', ['Unanswered', 'Unreadable'])
def test_a_question_the_photo_did_not_show_is_not_a_first_try(harness, monkeypatch, unseen):
    engine, state, question = lesson(harness, monkeypatch)
    monkeypatch.setattr(harness.ctx.ai, 'generate', reader(unseen, '', feedback='This question is not in your photo.'))
    state = snap(harness, engine, state)
    # Not in the photo: take it again. Unreadable marks: a grown-up may also settle them.
    assert state['progress']['items'][0]['outcome'] == ('fix' if unseen == 'Unanswered' else 'grown_up')
    state = event(engine, state, 'fix_work', {'activity_id': question['action_id']})
    monkeypatch.setattr(harness.ctx.ai, 'generate', reader())
    state = snap(harness, engine, state, 'again.png')
    # The first answer the tutor could see was right: right on the first try, not "after another go".
    assert state['progress']['items'][0]['outcome'] == 'first_try'


def test_a_photo_check_reads_the_exercise_page_not_the_whole_lesson(harness, monkeypatch):
    """Photos go to the careful model: a keyed exercise is checked against its own page."""
    from tutoring import interactive
    engine, state, question = lesson(harness, monkeypatch)
    session = harness.ctx.store.get('tutor_sessions', state['session_id'])
    action = harness.ctx.store.get('lesson_actions', question['id'])
    doc = harness.ctx.store.get('topics', action['topic_id'])['document_id']
    monkeypatch.setattr(interactive, 'SHORT_PASSAGE', 10)  # the seeded lesson stands in for a long one
    message = {'id': 'photo-test', 'text': '', 'evidence_ids': []}
    full, _, _ = engine.tutor.interactive._prompt(session, action, message)
    lean, _, _ = engine.tutor.interactive._prompt(session, action, message, source_pages=[(doc, 3)], lean=True)
    assert 'The Mongols came from the north.' in full and 'recent_sessions' in full
    assert 'Genghis Khan united the tribes.' in lean and 'PDF page 3' in lean   # the exercise's own page
    assert 'The Mongols came from the north.' not in lean                     # not the rest of the lesson
    assert 'recent_sessions' not in lean and 'preferences' in lean
    assert 'Supported activity fields:' in full and 'Supported activity fields:' not in lean
    assert "Preserve a photo answer's exact wording in transcription." in lean
    assert len(lean) < len(full)


@pytest.mark.parametrize('result,answer,uncertain', [('Unanswered', '3', False), ('Unreadable', '', True)])
def test_a_written_answer_the_photo_cannot_settle_can_be_passed_by_a_grown_up(harness, monkeypatch, result, answer, uncertain):
    """A count made on a map with a grown-up, or pencil marks over printed letters."""
    engine, state, question = lesson(harness, monkeypatch)
    monkeypatch.setattr(harness.ctx.ai, 'generate', reader(result, answer, uncertain=uncertain,
                        feedback='Please have your parent check this with you.'))
    state = snap(harness, engine, state)
    item = state['progress']['items'][0]
    assert item['outcome'] == 'grown_up' and not item.get('hands_on')
    graded = harness.ctx.store.find('attempts', session_id=state['session_id'])
    state = event(engine, state, 'grown_up_checked', {'activity_id': question['action_id']})
    assert state['progress']['items'][0]['outcome'] == 'done'
    assert harness.ctx.store.get('lesson_actions', question['id'])['status'] == 'answered'
    assert harness.ctx.store.find('attempts', session_id=state['session_id']) == graded  # a grown-up's look adds no grade
    state = event(engine, state, 'finish')
    assert harness.ctx.store.get('tutor_sessions', state['session_id'])['status'] == 'completed'
