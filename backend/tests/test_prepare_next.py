"""Finishing a lesson starts preparing the subject's next lesson in the background."""
from tests.test_interactive import prepare, start, pause, change, correct
from tutoring import curriculum_preparation, interactive


def finish(harness, seeded, guide, monkeypatch):
    state = pause(harness, start(harness, seeded, guide), guide)
    monkeypatch.setattr(interactive, "gemini_turn", correct)
    response = harness.call("POST", f"/api/tutor/sessions/{state['session_id']}/answer", key="answer-next",
                            json={"expected_revision": state["revision"], "action_id": "action-1", "message_id": "answer-1", "text": "He united them."})
    state = change(harness, response.json(), "continue")
    state = change(harness, state, "playback", sentence_index=len(guide["sentences"]), reading_finished=True)
    return change(harness, state, "interactive-finish")


def test_finishing_a_lesson_queues_the_next_lesson_once(harness, monkeypatch):
    seeded, guide = prepare(harness, monkeypatch)
    harness.config.update(preparation={'auto_next': True})
    launched = []
    monkeypatch.setattr(curriculum_preparation, 'launch', lambda ctx, job_id: launched.append(job_id))
    assert finish(harness, seeded, guide, monkeypatch)["status"] == "completed"
    jobs = harness.ctx.store.all('lesson_preparation_jobs')
    ordered = harness.ctx.tutor._topics(seeded['history']['id'])
    position = next(i for i, t in enumerate(ordered) if t['id'] == seeded['genghis']['id'])
    upcoming = next(t for t in ordered[position + 1:] if not t.get('completed'))
    assert [(j['topic_id'], j['target'], j['status']) for j in jobs] == [(upcoming['id'], 'both', 'queued')]
    assert launched == [jobs[0]['id']]
    # Another finish while that job is active does not queue a second one.
    assert curriculum_preparation.prepare_next(harness.ctx, seeded['lucas']['id'], seeded['history']['id'], seeded['genghis']['id'])['id'] == jobs[0]['id']
    assert len(launched) == 1


def test_turned_off_or_in_rehearsal_nothing_is_queued(harness, monkeypatch):
    seeded, guide = prepare(harness, monkeypatch)
    monkeypatch.setattr(curriculum_preparation, 'launch', lambda ctx, job_id: (_ for _ in ()).throw(AssertionError('no launch')))
    assert finish(harness, seeded, guide, monkeypatch)["status"] == "completed"
    assert not harness.ctx.store.all('lesson_preparation_jobs')


def test_lesson_states_summarise_readiness_for_the_dots(harness, monkeypatch):
    seeded, guide = prepare(harness, monkeypatch)
    topic = seeded['genghis']['id']
    states = harness.call('GET', '/api/tutor/preparation/states', params={'topic_ids': [topic]}).json()['states']
    assert states[str(topic)] in ('script', 'ready')
    finish(harness, seeded, guide, monkeypatch)
    assert harness.call('GET', '/api/tutor/preparation/states', params={'topic_ids': [topic]}).json()['states'][str(topic)] == 'done'


def test_ready_dot_requires_a_complete_saved_manifest(harness, monkeypatch):
    import json
    from storage import layout
    from tests.test_ai_costs import wav_data

    seeded, guide = prepare(harness, monkeypatch)
    topic = seeded['genghis']['id']
    guide_hash = guide['passage_sha256']
    count = len(guide['sentences'])
    folder = layout.for_topic(harness.ctx.store, topic, layout.AUDIO)
    partial = {'version': 4, 'passageHash': guide_hash, 'sentenceCount': count,
               'job_status': 'ready_with_fallback', 'fallback_parts': 1,
               'tracks': [{'startSentence': 0, 'sentenceCount': count, 'fallback': True,
                           'timing': 'device', 'duration': 0}]}
    with harness.ctx.store.transaction() as tx:
        path, _ = tx.add_blob(json.dumps(partial).encode(), folder, 'calendar-partial.json', 'application/json')
        tx.insert('audio_tracks', {'id': 'calendar-voice', 'topic_id': topic, 'passage_sha256': guide_hash,
                  'provider': 'google-gemini', 'voice': 'Achird', 'speaking_rate': .9, 'manifest_path': path,
                  'status': 'ready', 'characters': 20, 'sentence_count': count, 'timing': 'local-alignment'})
    url = '/api/tutor/preparation/states'
    assert harness.call('GET', url, params={'topic_ids': [topic]}).json()['states'][str(topic)] == 'script'
    with harness.ctx.store.transaction() as tx:
        wav, _ = tx.add_blob(wav_data(), folder, 'calendar-preview.wav', 'audio/wav')
        full = {**partial, 'job_status': 'ready', 'fallback_parts': 0,
                'tracks': [{'startSentence': 0, 'sentenceCount': count, 'duration': 1,
                            'sentenceStarts': [index / count for index in range(count)], 'path': wav}]}
        path, _ = tx.add_blob(json.dumps(full).encode(), folder, 'calendar-full.json', 'application/json')
        tx.update('audio_tracks', 'calendar-voice', {'manifest_path': path})
    assert harness.call('GET', url, params={'topic_ids': [topic]}).json()['states'][str(topic)] == 'ready'
