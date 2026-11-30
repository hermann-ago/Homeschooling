import json
from datetime import datetime, timedelta, timezone

import pytest

from services.ai_budget import BudgetError, BudgetLedger
from tests.test_ai_costs import enable_voice, audio_response
from tests.test_tutoring import seed_history
from tutoring import aligned_audio, narration_alignment, guide, narration
from tutoring import audio


def prepared(h, monkeypatch):
    seed = seed_history(h)
    topic = h.ctx.store.get('topics', seed['genghis']['id'])
    sentences = [{'text': 'Notice the map.', 'pause_after': 'first'}, {'text': 'What changed?', 'pause_after': 'second'}]
    passage = {'passage_sha256': guide.guide_sha(sentences), 'sentences': sentences,
               'activities': [{'start_sentence': 0}, {'start_sentence': 1}]}
    monkeypatch.setattr(narration_alignment, 'available', lambda *args: True)
    monkeypatch.setattr(narration_alignment, 'validate_script', lambda *args: None)
    def aligned(ctx, data, rows, language):
        assert not ctx.store._lock._is_owned()
        return {'sentenceStarts': [i*.5 for i in range(len(rows))], 'sentenceEnds': [.4, .9],
                'duration': 1., 'alignment': {'version': narration_alignment.VERSION}}
    monkeypatch.setattr(narration_alignment, 'align', aligned)
    return topic, passage


def test_one_purchase_produces_multiple_safe_activity_clips_and_cached_replay(harness, monkeypatch):
    h = harness
    topic, passage = prepared(h, monkeypatch)
    calls = []
    enable_voice(h, lambda request: calls.append(json.loads(request.content)) or audio_response())
    h.config.update(tts={**h.config.get('tts'), 'aligned_blocks': True})
    preview = narration.generate(h.ctx, topic, passage, dry_run=True)
    assert preview['parts'] == 1 and not calls
    made = narration.generate(h.ctx, topic, passage)
    assert len(calls) == 1 and made['job_status'] == 'ready'
    row = h.ctx.store.get('audio_tracks', made['track_id'])
    manifest = json.loads(h.ctx.file_bytes(row['manifest_path']))
    assert manifest['generation_blocks'] == 1 and len(manifest['tracks']) == 2
    assert [t['sentenceStarts'] for t in manifest['tracks']] == [[0.], [0.]]
    assert [t['duration'] for t in manifest['tracks']] == [.5, .5]
    assert narration.generate(h.ctx, topic, passage)['reused']
    assert len(calls) == 1 and not h.ctx.store.all('attempts')
    assert h.call('GET', f"/api/tutor/audio/{made['track_id']}/manifest").json()['timing'] == 'local-alignment'


@pytest.mark.parametrize('language,printed,spoken', [
    ('en-US', 'Skip count backward by 5s.', 'Skip count backward by fives.'),
    ('en-US', 'Count by 20s.', 'Count by twenties.'),
    ('pt-BR', 'A 2a edição.', 'A segunda edição.'),
    ('pt-BR', 'Leia a 21.ª edição.', 'Leia a vigésima primeira edição.'),
    ('pt-BR', '(...)', 'Trecho omitido.'),
])
def test_printed_notation_uses_the_same_spoken_form_for_recording_and_alignment(
        harness, monkeypatch, language, printed, spoken):
    topic, passage = prepared(harness, monkeypatch)
    passage['sentences'][0]['text'] = printed
    passage['passage_sha256'] = guide.guide_sha(passage['sentences'])
    calls = []
    enable_voice(harness, lambda request: calls.append(json.loads(request.content)) or audio_response())
    original_align = narration_alignment.align

    def align(ctx, data, rows, lang):
        assert rows[0]['text'] == spoken
        return original_align(ctx, data, rows, lang)

    monkeypatch.setattr(narration_alignment, 'align', align)
    preview = aligned_audio.generate(harness.ctx, topic, passage, language=language, dry_run=True)
    assert preview['allowed'] and not calls
    made = aligned_audio.generate(harness.ctx, topic, passage, language=language)
    assert made['job_status'] == 'ready'
    assert spoken in calls[0]['input'][0]['content'][0]['text']
    assert passage['sentences'][0]['text'] == printed


@pytest.mark.parametrize('aligned',[False,True])
def test_free_estimate_stays_responsive_during_another_voice_purchase(harness,monkeypatch,aligned):
    import threading
    from tutoring import expressive_audio
    h=harness;topic,passage=prepared(h,monkeypatch)
    calls=[];enable_voice(h,lambda request:calls.append(request) or audio_response())
    h.config.update(tts={**h.config.get('tts'),'aligned_blocks':aligned})
    held=threading.Event();release=threading.Event();finished=threading.Event();result=[]
    def purchase():
        with expressive_audio._lock:
            held.set();release.wait(8)
    def preview():
        try:result.append(narration.generate(h.ctx,topic,passage,dry_run=True))
        except Exception as error:result.append(error)
        finally:finished.set()
    owner=threading.Thread(target=purchase);owner.start();assert held.wait(2)
    estimator=threading.Thread(target=preview);estimator.start()
    try:
        assert finished.wait(3),'A free preview waited for unrelated audio generation'
        assert isinstance(result[0],dict) and result[0]['dry_run']
        assert not calls and not h.ctx.ai.ledger.requests()
    finally:
        release.set();owner.join(3);estimator.join(3)


def test_refused_block_stays_text_only_other_blocks_finish_and_retry_never_resends(harness,monkeypatch):
    import httpx
    h=harness;topic,passage=prepared(h,monkeypatch)
    monkeypatch.setattr(aligned_audio,'MAX_CHARACTERS',20)
    calls=[]
    def respond(request):
        calls.append(request)
        return httpx.Response(400,json={'error':{'message':'Blocked by safety controls'}}) if len(calls)==1 else audio_response()
    enable_voice(h,respond)
    result=aligned_audio.generate(h.ctx,topic,passage)
    assert result['job_status']=='ready_with_fallback' and result['fallback_parts']==1 and len(calls)==2
    row=h.ctx.store.get('audio_tracks',result['track_id'])
    manifest=json.loads(h.ctx.file_bytes(row['manifest_path']))
    assert manifest['version']==4 and manifest['tracks'][0]['fallback']
    assert manifest['tracks'][0]['sentenceCount']==1 and not manifest['tracks'][0].get('path')
    assert manifest['tracks'][1]['sentenceStarts']==[0]
    assert audio.validate_manifest(manifest,passage['passage_sha256'],2)[0]
    assert aligned_audio.generate(h.ctx,topic,passage)['reused'] and len(calls)==2
    bad=json.loads(json.dumps(manifest));bad['tracks'][0]['duration']=1
    assert not audio.validate_manifest(bad,passage['passage_sha256'],2)[0]


@pytest.mark.parametrize('declined_again',[False,True])
def test_explicit_missing_retry_keeps_identical_request_and_reuses_working_blocks(harness,monkeypatch,declined_again):
    import httpx
    h=harness;topic,passage=prepared(h,monkeypatch)
    monkeypatch.setattr(aligned_audio,'MAX_CHARACTERS',20)
    calls=[]
    def respond(request):
        calls.append(json.loads(request.content))
        if len(calls)==1 or len(calls)==3 and declined_again:
            return httpx.Response(400,json={'error':{'message':'Blocked by safety controls'}})
        return audio_response()
    enable_voice(h,respond)
    original=aligned_audio.generate(h.ctx,topic,passage)
    old_ids=h.ctx.ai.ledger.jobs()[-1]['request_ids']
    working=h.ctx.ai.ledger.part(old_ids[1])
    preview=aligned_audio.generate(h.ctx,topic,passage,retry_missing=True,dry_run=True,maximum_usd=.75)
    assert preview['estimated_cost_usd']>0 and len(calls)==2
    result=aligned_audio.generate(h.ctx,topic,passage,retry_missing=True,maximum_usd=.75)
    assert len(calls)==3 and calls[0]==calls[2]  # No filter-avoidance rewriting or rebatching.
    assert h.ctx.ai.ledger.part(old_ids[1])==working
    assert h.ctx.ai.ledger.part(old_ids[0])['fallback']  # Original refusal remains inspectable.
    assert result['track_id']==original['track_id']
    assert result['job_status']==('ready_with_fallback' if declined_again else 'ready')
    aligned_audio.generate(h.ctx,topic,passage,retry_missing=True)
    assert len(calls)==3  # Repeated/manual/ambiguous retries cannot buy another attempt.
    assert not h.ctx.store.all('activity_responses')


def test_uncertain_missing_retry_cannot_hide_behind_an_old_partial_manifest(harness,monkeypatch):
    import httpx
    h=harness;topic,passage=prepared(h,monkeypatch)
    monkeypatch.setattr(aligned_audio,'MAX_CHARACTERS',20)
    calls=[]
    def respond(request):
        calls.append(request)
        if len(calls)==1:return httpx.Response(400,json={'error':{'message':'Blocked by safety controls'}})
        if len(calls)==3:raise httpx.ReadTimeout('Synthetic ambiguous outcome')
        return audio_response()
    enable_voice(h,respond)
    aligned_audio.generate(h.ctx,topic,passage)
    with pytest.raises(ValueError,match='connection timeout.*outcome is unknown'):
        aligned_audio.generate(h.ctx,topic,passage,retry_missing=True)
    with pytest.raises(BudgetError,match='already sent'):
        aligned_audio.generate(h.ctx,topic,passage)
    assert len(calls)==3


def test_failed_alignment_retains_raw_audio_and_retry_after_restart_is_free(harness, monkeypatch):
    h = harness
    topic, passage = prepared(h, monkeypatch)
    good = narration_alignment.align
    monkeypatch.setattr(narration_alignment, 'align', lambda *args: (_ for _ in ()).throw(narration_alignment.AlignmentError('uncertain boundary')))
    calls = []
    enable_voice(h, lambda request: calls.append(request) or audio_response())
    with pytest.raises(narration_alignment.AlignmentError): aligned_audio.generate(h.ctx, topic, passage)
    assert not h.ctx.store.all('audio_tracks') and len(calls) == 1
    assert h.ctx.ai.ledger.jobs()[-1]['status'] == 'alignment_review'
    assert h.ctx.ai.ledger.part(h.ctx.ai.ledger.jobs()[-1]['request_ids'][0])['timing'] == 'alignment_pending'
    h.restart()
    enable_voice(h, lambda request: calls.append(request) or audio_response())
    monkeypatch.setattr(narration_alignment, 'align', good)
    made = aligned_audio.generate(h.ctx, topic, passage)
    assert made['job_status'] == 'ready' and len(calls) == 1


def test_explicit_repair_buys_only_one_replacement_and_retains_original_purchase(harness, monkeypatch):
    h = harness
    topic, passage = prepared(h, monkeypatch)
    good = narration_alignment.align
    calls = []
    enable_voice(h, lambda request: calls.append(json.loads(request.content)) or audio_response())
    with pytest.raises(ValueError, match='Only the saved block'):
        aligned_audio.generate(h.ctx,topic,passage,repair_block=0)
    assert not calls
    monkeypatch.setattr(narration_alignment,'align',lambda *args: (_ for _ in ()).throw(narration_alignment.AlignmentError('missing example')))
    with pytest.raises(narration_alignment.AlignmentError):
        aligned_audio.generate(h.ctx,topic,passage)
    original = h.ctx.ai.ledger.jobs()[-1]['request_ids'][0]
    with pytest.raises(ValueError, match='Only the saved block'):
        aligned_audio.generate(h.ctx,topic,passage,repair_block=1)
    preview = aligned_audio.generate(h.ctx,topic,passage,repair_block=0,dry_run=True)
    assert preview['estimated_cost_usd'] > 0 and len(calls) == 1
    # A normal retry still reuses the original audio; repair needs explicit intent.
    with pytest.raises(narration_alignment.AlignmentError):
        aligned_audio.generate(h.ctx,topic,passage)
    assert len(calls) == 1
    monkeypatch.setattr(narration_alignment,'align',good)
    made = aligned_audio.generate(h.ctx,topic,passage,repair_block=0)
    assert made['job_status'] == 'ready' and len(calls) == 2
    assert aligned_audio.REPAIR_STYLE in calls[1]['input'][0]['content'][0]['annotations'][0]['style']
    assert calls[0]['input'][0]['content'][0]['annotations'][0]['style'].count(aligned_audio.REPAIR_STYLE)==1
    job = h.ctx.ai.ledger.jobs()[-1]
    assert original != job['request_ids'][0]
    assert h.ctx.ai.ledger.part(original) and h.ctx.ai.ledger.part(job['request_ids'][0])
    assert aligned_audio.generate(h.ctx,topic,passage)['reused']
    assert len(calls) == 2


def test_older_partial_recording_keeps_its_purchase_identity_and_reuses_saved_bytes(harness,monkeypatch):
    from tests.test_ai_costs import wav_data
    from storage import layout
    h=harness;topic,passage=prepared(h,monkeypatch)
    text=' '.join(s['text'] for s in passage['sentences'])
    old=aligned_audio.identity(text,'Achird','en-US',.9,verbatim=False)
    with h.ctx.store.transaction() as tx:
        path,sha=tx.add_blob(wav_data(),layout.for_topic(h.ctx.store,topic['id'],layout.AUDIO),'old-block.wav','audio/wav')
    h.ctx.ai.ledger.save_part(old,{'path':path,'sha256':sha,'duration':1.,'timing':'alignment_pending',
        'script_sha256':'saved-synthetic-script'})
    calls=[]
    enable_voice(h,lambda request:calls.append(request) or audio_response())
    result=aligned_audio.generate(h.ctx,topic,passage)
    assert result['job_status']=='ready' and not calls
    assert h.ctx.ai.ledger.jobs()[-1]['request_ids']==[old]
    assert h.ctx.ai.ledger.part(old)['path']==path


def test_low_legacy_cap_allows_generation_but_unknown_purchase_is_not_repeated(harness, monkeypatch):
    import httpx
    h = harness
    topic, passage = prepared(h, monkeypatch)
    calls = []
    enable_voice(h, lambda request: calls.append(request) or audio_response())
    assert aligned_audio.generate(h.ctx, topic, passage, maximum_usd=.000001)['job_status'] == 'ready'
    assert len(calls) == 1
    calls.clear()
    # New job identity in a separate synthetic context, without the frozen low cap.
    changed = {**passage, 'passage_sha256': 'another-scope', 'sentences': [{'text': 'A different invented recording.'}]}
    def lost(request):
        calls.append(request)
        raise httpx.ReadTimeout('unknown result')
    enable_voice(h, lost)
    with pytest.raises(ValueError): aligned_audio.generate(h.ctx, topic, changed)
    with pytest.raises(BudgetError): aligned_audio.generate(h.ctx, topic, changed)
    assert len(calls) == 1


def test_voice_pacing_is_durable_without_a_local_daily_ceiling(tmp_path):
    now = [datetime(2026,10,19,18,tzinfo=timezone.utc)]
    ledger = BudgetLedger(tmp_path/'usage.sqlite3', lambda: now[0])
    for i in range(9): assert ledger.claim_voice_slot(str(i), 'google-gemini', 'model') == 0
    assert ledger.claim_voice_slot('wait', 'google-gemini', 'model') > 0
    for i in range(9,100):
        now[0] += timedelta(seconds=62)
        assert ledger.claim_voice_slot(str(i), 'google-gemini', 'model') == 0
    restarted = BudgetLedger(ledger.path, lambda: now[0])
    assert restarted.claim_voice_slot('beyond-old-ceiling', 'google-gemini', 'model') == 0
    now[0] = datetime(2026,10,20,7,tzinfo=timezone.utc)
    assert restarted.claim_voice_slot('next-day', 'google-gemini', 'model') == 0


def test_layout_changes_realign_saved_purchase_without_rebuying(harness, monkeypatch):
    h = harness
    topic, passage = prepared(h, monkeypatch)
    calls = []
    enable_voice(h, lambda request: calls.append(request) or audio_response())
    aligned_audio.generate(h.ctx, topic, passage)
    # Same narration text, a different semantic sentence boundary.
    changed = {**passage, 'passage_sha256': 'changed-layout',
               'sentences': [{'text': 'Notice the'}, {'text': 'map. What changed?'}]}
    made = aligned_audio.generate(h.ctx, topic, changed)
    assert made['job_status'] == 'ready' and len(calls) == 1
    part = h.ctx.ai.ledger.part(h.ctx.ai.ledger.jobs()[-1]['request_ids'][0])
    assert part['sentence_layout'] == aligned_audio.sentence_layout(changed['sentences'])


def test_unsupported_script_and_exhausted_quota_do_not_purchase(harness, monkeypatch):
    h = harness
    topic, passage = prepared(h, monkeypatch)
    calls = []
    enable_voice(h, lambda request: calls.append(request) or audio_response())
    with pytest.raises(narration_alignment.AlignmentError):
        aligned_audio.generate(h.ctx, topic, {**passage, 'sentences': [{'text': 'Look up a/b.'}]})
    monkeypatch.setattr(h.ctx.ai.ledger, 'claim_voice_slot', lambda *args, **kwargs: (_ for _ in ()).throw(BudgetError('daily quota')))
    preview = aligned_audio.generate(h.ctx, topic, passage, dry_run=True)
    assert not preview['allowed'] and preview['reason'] == 'daily quota'
    with pytest.raises(BudgetError, match='daily'):
        aligned_audio.generate(h.ctx, topic, passage)
    assert not calls
    assert not h.ctx.ai.ledger.requests()


@pytest.mark.parametrize('starts,duration,count', [([0,0], 1,2), ([0,float('nan')],1,2),
    ([0,1],1,2), ([.2],1,1), ([0],float('inf'),1), ([0],1,2)])
def test_invalid_local_timings_are_not_published(starts, duration, count):
    manifest = {'version': 4, 'passageHash': 'script', 'sentenceCount': count,
        'tracks': [{'startSentence': 0, 'sentenceCount': count, 'sentenceStarts': starts, 'duration': duration}]}
    assert not audio.validate_manifest(manifest, 'script', count)[0]


def test_decimal_pronunciation_is_language_specific():
    from tutoring.narration_alignment import speak_decimals
    assert speak_decimals('48.05 pounds', 'en-US') == 'forty-eight point zero five pounds'
    assert speak_decimals('2,05 metros', 'pt-BR') == 'dois vírgula zero cinco metros'
    assert speak_decimals('1,000 students', 'en-US') == '1,000 students'
    assert speak_decimals('R$2,50', 'pt-BR') == 'R$2,50'

def test_voice_reads_math_notation_without_answering_the_equation():
    from tutoring.speech_text import say_math
    assert say_math('A = 2 3/6; write < or >.', 'en-US') == (
        'A equals two and three over six; write less than or greater than.')
    assert say_math('8 + 9; 4 − 1', 'en-US') == 'eight plus nine; four minus one'
    assert say_math('1/4 e 2 1/3', 'pt-BR') == 'um sobre quatro e dois e um sobre três'
    assert say_math('12/25/2026', 'en-US') == '12/25/2026'


def test_portuguese_spelled_letter_list_aligns_on_spoken_names():
    assert narration_alignment.normalize('A, B, C, D, E, F, G, H, I, J, Q.', 'pt-BR') == (
        'a bê cê dê e efe gê agá i jota ke')
    assert narration_alignment.normalize('Choose A or B.', 'en-US') == 'choose a or b'


def test_zero_audio_budget_only_synchronizes_saved_recordings(harness, monkeypatch):
    h = harness
    topic, passage = prepared(h, monkeypatch)
    calls = []
    enable_voice(h, lambda request: calls.append(request) or audio_response())

    preview = aligned_audio.generate(h.ctx, topic, passage, maximum_usd=0, dry_run=True)
    assert not preview['allowed']
    with pytest.raises(BudgetError, match='zero audio budget'):
        aligned_audio.generate(h.ctx, topic, passage, maximum_usd=0)
    assert not calls

    aligned_audio.generate(h.ctx, topic, passage)
    changed = {**passage, 'passage_sha256': 'local-retiming',
               'sentences': [{'text': 'Notice the'}, {'text': 'map. What changed?'}]}
    result = aligned_audio.generate(h.ctx, topic, changed, maximum_usd=0)
    assert result['job_status'] == 'ready'
    assert result['estimated_cost_usd'] == 0
    assert len(calls) == 1


def test_saved_common_block_does_not_revert_spoken_math_plan(harness, monkeypatch):
    h = harness
    topic, passage = prepared(h, monkeypatch)
    passage['sentences'][1]['text'] = '8 + 9.'
    monkeypatch.setattr(aligned_audio, 'MAX_CHARACTERS', 20)
    calls = []
    enable_voice(h, lambda request: calls.append(request) or audio_response())
    accept = narration_alignment.align

    def fail_second(ctx, data, sentences, language):
        if len(calls) == 2:
            raise narration_alignment.AlignmentError('The second recording needs review')
        return accept(ctx, data, sentences, language)

    monkeypatch.setattr(narration_alignment, 'align', fail_second)
    initial = aligned_audio.generate(h.ctx, topic, passage, dry_run=True)
    with pytest.raises(narration_alignment.AlignmentError):
        aligned_audio.generate(h.ctx, topic, passage)

    repair = aligned_audio.generate(h.ctx, topic, passage, repair_block=1, dry_run=True)
    assert repair['track_id'] == initial['track_id']
    assert repair['completed_parts'] == 1
    assert len(calls) == 2


def test_rerecording_voices_standalone_exercise_numbers(harness, monkeypatch):
    from tutoring import speech_text

    h = harness
    topic, passage = prepared(h, monkeypatch)
    passage['sentences'][0]['text'] = '1.'
    spoken_number = speech_text.say_printed_number
    monkeypatch.setattr(speech_text, 'say_printed_number', lambda text, language: text)
    calls = []
    enable_voice(h, lambda request: calls.append(json.loads(request.content)) or audio_response())
    accept = narration_alignment.align

    def reject_first(ctx, data, sentences, language):
        if len(calls) == 1:
            raise narration_alignment.AlignmentError('The recording skipped an exercise number')
        return accept(ctx, data, sentences, language)

    monkeypatch.setattr(narration_alignment, 'align', reject_first)
    with pytest.raises(narration_alignment.AlignmentError):
        aligned_audio.generate(h.ctx, topic, passage)

    monkeypatch.setattr(speech_text, 'say_printed_number', spoken_number)
    result = aligned_audio.generate(h.ctx, topic, passage, repair_block=0)
    assert result['job_status'] == 'ready'
    assert len(calls) == 2
    assert calls[0]['input'][0]['content'][0]['text'].startswith('1. ')
    assert calls[1]['input'][0]['content'][0]['text'].startswith('One. ')


def test_repair_renders_marked_portuguese_syllables_as_paused_speech():
    from tutoring.speech_text import say_marked_syllables

    assert say_marked_syllables('Uma palma a cada sílaba. RA — PO — SA.', 'pt-BR') == (
        'Uma palma a cada sílaba. ra, po, sa.')
    assert say_marked_syllables('CÉU — DOURADO', 'pt-BR') == 'CÉU — DOURADO'
    assert say_marked_syllables('USA — UK', 'en-US') == 'USA — UK'


def test_google_narration_sends_grouped_numbers_as_exact_words(harness, monkeypatch):
    from tutoring.speech_text import say_grouped_integers

    h = harness
    topic, passage = prepared(h, monkeypatch)
    passage['sentences'][0]['text'] = 'Read 51,487,354.'
    passage['sentences'][1]['text'] = '2.'
    calls = []
    enable_voice(h, lambda request: calls.append(json.loads(request.content)) or audio_response())

    preview = aligned_audio.generate(h.ctx, topic, passage, dry_run=True)
    result = aligned_audio.generate(h.ctx, topic, passage)
    text = calls[0]['input'][0]['content'][0]['text']
    assert 'fifty-one million' in text and '51,487,354' not in text
    assert text.endswith('Two.')
    assert result['track_id'] == preview['track_id']
    assert aligned_audio.generate(h.ctx, topic, passage)['reused']
    assert len(calls) == 1
    assert say_grouped_integers('1.000 e 2,05', 'pt-BR') == 'mil e 2,05'
    assert say_grouped_integers('1,234.56', 'en-US') == '1,234.56'
    assert say_grouped_integers('2,000 3,000 4,000', 'en-US') == 'two thousand. three thousand. four thousand'
    assert say_grouped_integers('2,000 3,000', 'en-US', pause_lists=False) == 'two thousand three thousand'


def test_grouped_number_repair_keeps_working_blocks_and_rejects_uncertain_replacement(harness, monkeypatch):
    from tutoring import speech_text

    h = harness
    topic, passage = prepared(h, monkeypatch)
    passage['sentences'][1]['text'] = '51,487,354.'
    monkeypatch.setattr(aligned_audio, 'MAX_CHARACTERS', 20)
    grouped = speech_text.say_grouped_integers
    monkeypatch.setattr(speech_text, 'say_grouped_integers', lambda text, language, **options: text)
    calls = []
    enable_voice(h, lambda request: calls.append(json.loads(request.content)) or audio_response())
    accept = narration_alignment.align

    def reject_old_recording(ctx, data, sentences, language):
        if len(calls) in (2, 3):
            raise narration_alignment.AlignmentError('The table was read incorrectly')
        return accept(ctx, data, sentences, language)

    monkeypatch.setattr(narration_alignment, 'align', reject_old_recording)
    with pytest.raises(narration_alignment.AlignmentError):
        aligned_audio.generate(h.ctx, topic, passage)
    with pytest.raises(narration_alignment.AlignmentError):
        aligned_audio.generate(h.ctx, topic, passage, repair_block=1)
    job = h.ctx.ai.ledger.jobs()[-1]
    first, prior_repair = job['request_ids']
    monkeypatch.setattr(speech_text, 'say_grouped_integers', grouped)
    state = h.ctx.ai.ledger.request_state
    monkeypatch.setattr(h.ctx.ai.ledger, 'request_state',
                        lambda request_id: 'uncertain' if request_id == prior_repair else state(request_id))
    with pytest.raises(BudgetError, match='charge needs review'):
        aligned_audio.generate(h.ctx, topic, passage, repair_block=1, dry_run=True)

    monkeypatch.setattr(h.ctx.ai.ledger, 'request_state', state)
    result = aligned_audio.generate(h.ctx, topic, passage, repair_block=1)
    assert result['job_status'] == 'ready'
    assert result['track_id'] == job['id']
    assert len(calls) == 4
    assert 'fifty-one million' in calls[-1]['input'][0]['content'][0]['text']
    assert h.ctx.ai.ledger.jobs()[-1]['request_ids'][0] == first
    assert h.ctx.ai.ledger.part(prior_repair)


def test_new_number_pauses_reuse_already_purchased_spoken_block(harness, monkeypatch):
    from tutoring import speech_text

    h = harness
    topic, passage = prepared(h, monkeypatch)
    passage['sentences'][0]['text'] = '1,000 2,000.'
    passage['sentences'][1]['text'] = 'A second sentence about a map.'
    monkeypatch.setattr(aligned_audio, 'MAX_CHARACTERS', 36)
    grouped = speech_text.say_grouped_integers
    monkeypatch.setattr(speech_text, 'say_grouped_integers',
                        lambda text, language, **options: grouped(text, language, pause_lists=False))
    calls = []
    enable_voice(h, lambda request: calls.append(request) or audio_response())
    accept = narration_alignment.align

    def reject_second(ctx, data, sentences, language):
        if len(calls) == 2:
            raise narration_alignment.AlignmentError('The second block needs review')
        return accept(ctx, data, sentences, language)

    monkeypatch.setattr(narration_alignment, 'align', reject_second)
    with pytest.raises(narration_alignment.AlignmentError):
        aligned_audio.generate(h.ctx, topic, passage)
    previous = h.ctx.ai.ledger.jobs()[-1]

    monkeypatch.setattr(speech_text, 'say_grouped_integers', grouped)
    monkeypatch.setattr(narration_alignment, 'align', accept)
    preview = aligned_audio.generate(h.ctx, topic, passage, maximum_usd=0, dry_run=True)
    assert preview['track_id'] == previous['id']
    assert preview['completed_parts'] == 1
    assert preview['estimated_cost_usd'] == 0

    result = aligned_audio.generate(h.ctx, topic, passage, maximum_usd=0)
    assert result['job_status'] == 'ready' and len(calls) == 2
    assert h.ctx.ai.ledger.jobs()[-1]['request_ids'] == previous['request_ids']


def test_number_row_records_one_value_per_request_and_publishes_full_lesson(harness, monkeypatch):
    h = harness
    topic, passage = prepared(h, monkeypatch)
    passage['sentences'][0]['text'] = '1,000 2,000 3,000.'
    calls = []
    enable_voice(h, lambda request: calls.append(json.loads(request.content)) or audio_response())
    preview = aligned_audio.generate(h.ctx, topic, passage, dry_run=True)
    assert preview['parts'] == 1 and preview['estimated_cost_usd'] > 0
    assert not calls
    result = aligned_audio.generate(h.ctx, topic, passage)
    assert result['job_status'] == 'ready'
    assert result['cost_usd'] > 0
    assert [body['input'][0]['content'][0]['text'] for body in calls] == [
        'one thousand.', 'two thousand.', 'three thousand.', 'What changed?',
    ]
    assert aligned_audio.generate(h.ctx, topic, passage)['reused']
    assert len(calls) == 4
    assert len(h.ctx.ai.ledger.jobs()[-1]['segments']['0']) == 4
