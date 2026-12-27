"""Fresh password login is shared by metadata workers without exposing credentials."""
import importlib
import io
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests


@pytest.fixture(autouse=True)
def isolated_credentials(monkeypatch):
    for name in ('NPIA_METADATA_EMAIL', 'NPIA_METADATA_PASSWORD', 'NPIA_METADATA_LOGINKEY'):
        monkeypatch.delenv(name, raising=False)


def scraper_module():
    class Output(io.StringIO):
        def reconfigure(self, **kwargs):
            pass
    with patch.object(sys, 'stdout', Output()):
        return importlib.import_module('scripts.rescrape_npia_noauth')


def credentials(monkeypatch):
    monkeypatch.setenv('NPIA_METADATA_EMAIL', 'fixture@example.invalid')
    monkeypatch.setenv('NPIA_METADATA_PASSWORD', ' fixture-password ')


def response(status=200, body='Login accepted'):
    return SimpleNamespace(status_code=status, text=body)


def accepted(session, monkeypatch):
    posts = []
    def post(url, **kwargs):
        posts.append(kwargs['data'])
        return response()
    monkeypatch.setattr(session, 'post', post)
    monkeypatch.setattr(session, 'get', lambda *a, **k: response(body="var mem_no = '42';"))
    return posts


def test_no_credentials_remains_anonymous_and_old_key_is_ignored(monkeypatch):
    scraper = scraper_module()
    monkeypatch.setenv('NPIA_METADATA_LOGINKEY', 'obsolete-fixture-key')
    with scraper.make_search_session() as session:
        monkeypatch.setattr(session, 'post', lambda *a, **k: pytest.fail('Unexpected login'))
        assert not scraper.login_metadata_session(session)
        assert not list(session.cookies)


@pytest.mark.parametrize('missing', ['NPIA_METADATA_EMAIL', 'NPIA_METADATA_PASSWORD'])
def test_partial_credentials_fail_instead_of_silently_running_anonymously(monkeypatch, missing):
    scraper = scraper_module()
    credentials(monkeypatch)
    monkeypatch.delenv(missing)
    with scraper.make_search_session() as session:
        with pytest.raises(RuntimeError, match='Both metadata email and password secrets'):
            scraper.login_metadata_session(session)


def test_fresh_login_does_not_read_config_or_expose_credentials(monkeypatch, capsys):
    import builtins
    scraper = scraper_module()
    credentials(monkeypatch)
    original = builtins.open
    def guarded(file, *args, **kwargs):
        assert str(file).replace('\\', '/').split('/')[-1] != 'config.json'
        return original(file, *args, **kwargs)
    monkeypatch.setattr(builtins, 'open', guarded)
    with scraper.make_search_session() as session:
        posts = accepted(session, monkeypatch)
        assert scraper.login_metadata_session(session)
        assert posts == [{'redirectrurl': '', 'email': 'fixture@example.invalid', 'wd': ' fixture-password '}]
        key = session.cookies['LOGINKEY']
        assert len(key) == 65 and key[32] == '_'
        own = session.prepare_request(requests.Request('GET', scraper.COVER_PREFIX + '/proc/novel'))
        foreign = session.prepare_request(requests.Request('GET', 'https://example.com/image'))
        insecure = session.prepare_request(requests.Request('GET', scraper.COVER_PREFIX.replace('https:', 'http:')))
        assert own.headers['Cookie'] == 'LOGINKEY=' + key
        assert 'Cookie' not in foreign.headers and 'Cookie' not in insecure.headers
    assert not any(value in capsys.readouterr().out for value in ('fixture@example.invalid', 'fixture-password', key))


def test_one_login_is_shared_by_all_independent_search_workers(monkeypatch, capsys):
    scraper = scraper_module()
    credentials(monkeypatch)
    clients = []
    with scraper.make_search_session() as source:
        posts = accepted(source, monkeypatch)
        assert scraper.login_metadata_session(source)
        key = source.cookies['LOGINKEY']
        def search(session, term, retries):
            assert session is not source and session.cookies['LOGINKEY'] == key
            assert session.cookies is not source.cookies
            clients.append(session)
            return [{'novel_no': term}]
        monkeypatch.setattr(scraper, 'search_novels', search)
        results = scraper.fetch_terms('Search', ['a', 'b', 'c', 'd'], 4, 1, 0, source)
        assert len(posts) == 1 and len({id(client) for client in clients}) == len(results) == 4
    assert key not in capsys.readouterr().out
    for client in clients:
        client.close()


def test_login_retries_temporary_errors_and_verifies_account(monkeypatch, capsys):
    scraper = scraper_module()
    credentials(monkeypatch)
    calls, waits = [], []
    with scraper.make_search_session() as session:
        def post(*args, **kwargs):
            calls.append(session.cookies['LOGINKEY'])
            if len(calls) == 1:
                raise requests.ConnectionError('fixture@example.invalid fixture-password')
            return response(503) if len(calls) == 2 else response()
        monkeypatch.setattr(session, 'post', post)
        monkeypatch.setattr(session, 'get', lambda *a, **k: response(body='var mem_no = 42;'))
        assert scraper.login_metadata_session(session, sleep=waits.append)
    assert len(set(calls)) == 3 and waits == [1, 2]
    output = capsys.readouterr().out
    assert 'attempt 1/4' in output and 'attempt 2/4' in output
    assert 'fixture@example.invalid' not in output and 'fixture-password' not in output


def test_rejected_login_does_not_retry_password_or_fall_back_to_old_key(monkeypatch):
    scraper = scraper_module()
    credentials(monkeypatch)
    monkeypatch.setenv('NPIA_METADATA_LOGINKEY', 'obsolete-fixture-key')
    posts = []
    with scraper.make_search_session() as session:
        monkeypatch.setattr(session, 'post', lambda *a, **k: posts.append(True) or response())
        monkeypatch.setattr(session, 'get', lambda *a, **k: response(body='var mem_no = 0;'))
        with pytest.raises(RuntimeError, match='rejected or requires an interactive check'):
            scraper.login_metadata_session(session, sleep=lambda _: pytest.fail('Rejected login retried'))
    assert len(posts) == 1


def test_exhausted_login_retries_have_safe_error_messages(monkeypatch, capsys):
    scraper = scraper_module()
    credentials(monkeypatch)
    posts = []
    with scraper.make_search_session() as session:
        def fail(*args, **kwargs):
            posts.append(True)
            raise requests.ConnectionError('fixture@example.invalid fixture-password')
        monkeypatch.setattr(session, 'post', fail)
        with pytest.raises(RuntimeError, match='unavailable after retries') as error:
            scraper.login_metadata_session(session, sleep=lambda _: None)
    assert len(posts) == 4
    text = str(error.value) + capsys.readouterr().out
    assert 'fixture@example.invalid' not in text and 'fixture-password' not in text
    assert error.value.__suppress_context__


def test_workflow_passes_password_secrets_only_to_collection_step():
    from pathlib import Path
    source = Path('.github/workflows/rescrape-npia.yml').read_text(encoding='utf-8')
    for name in ('NPIA_METADATA_EMAIL', 'NPIA_METADATA_PASSWORD'):
        assert source.count('${{ secrets.' + name + ' }}') == 1
        assert source.index('AUTHOR_SWEEP_ID:') < source.index(name + ':') < source.index('python scripts/rescrape_npia_noauth.py')
    assert 'NPIA_METADATA_LOGINKEY' not in source and 'config.json' not in source


@pytest.mark.parametrize('mode', ['rejected', 'temporary', 'partial'])
def test_initialization_falls_back_to_clean_session(monkeypatch, capsys, mode):
    scraper = scraper_module()
    credentials(monkeypatch)
    old = scraper.make_search_session()
    new = scraper.make_search_session()
    calls = []
    if mode == 'partial':
        monkeypatch.delenv('NPIA_METADATA_PASSWORD')
    monkeypatch.setattr(old, 'post', lambda *a, **k: calls.append(True) or response(
        503 if mode == 'temporary' else 200))
    monkeypatch.setattr(old, 'get', lambda *a, **k: response(body='var mem_no = 0;'))
    login = scraper.login_metadata_session
    monkeypatch.setattr(scraper, 'login_metadata_session', lambda session: login(session, sleep=lambda _: None))
    closed = []
    monkeypatch.setattr(old, 'close', lambda: closed.append(True))
    sessions = iter((old, new))
    monkeypatch.setattr(scraper, 'make_search_session', lambda: next(sessions))
    session, authenticated, degraded = scraper.initialize_metadata_session()
    assert session is new and not authenticated and degraded and closed == [True]
    assert not list(new.cookies)
    assert len(calls) == {'rejected': 1, 'temporary': 4, 'partial': 0}[mode]
    output = capsys.readouterr().out
    assert 'continuing with public metadata only' in output
    assert 'fixture-password' not in output and 'fixture@example.invalid' not in output


@pytest.mark.parametrize('has_full', [True, False])
def test_degraded_workflow_merges_public_records_without_losing_saved_metadata(tmp_path, monkeypatch, has_full):
    import json
    scraper = scraper_module()
    credentials(monkeypatch)
    data = tmp_path / 'docs' / 'data'
    data.mkdir(parents=True)
    def row(nid, age=0):
        return [nid, f'Title {nid}', 'Saved author', '/saved-cover', ['saved-tag'],
                100, 10, 5, 1, 'saved-date', 7, age, 8, 9, 10, 11, 12, 13, 14, 15, 'saved-publication']
    saved = [row(1), row(2), row(3, '19')]
    catalog = data / 'novels.json'
    catalog.write_text(json.dumps(saved), encoding='utf-8')
    state = data / 'npia_public_state.json'
    state.write_text(json.dumps({'author_sweep': {'id': 'saved', 'completed': ['42']},
                                'author_search_ids': ['1', '3']}), encoding='utf-8')
    registry = data / 'npia_authors.json'
    registry.write_text(json.dumps({'version': 1, 'authors': {}}), encoding='utf-8')
    state_before, registry_before = state.read_bytes(), registry.read_bytes()
    if has_full:
        (data / 'novels_full.json').write_text(json.dumps([
            {'id': 1, 'synopsis': 'Saved synopsis', 'author_id': '42'},
            {'id': 3, 'synopsis': 'Saved account-only synopsis', 'age': 19},
        ]), encoding='utf-8')
    rejected = scraper.make_search_session()
    public = scraper.make_search_session()
    monkeypatch.setattr(rejected, 'post', lambda *a, **k: response())
    monkeypatch.setattr(rejected, 'get', lambda *a, **k: response(body='var mem_no = 0;'))
    monkeypatch.setattr(public, 'get', lambda *a, **k: response())
    sessions = iter((rejected, public))
    monkeypatch.setattr(scraper, 'make_search_session', lambda: next(sessions))
    monkeypatch.setattr(scraper, '__file__', str(tmp_path / 'scripts' / 'rescrape_npia_noauth.py'))
    monkeypatch.setattr(scraper, 'SEEN_COVER_ORIGINALS', {})
    def fetch(label, terms, workers, retries, delay, session):
        assert session is public and not list(session.cookies)
        return {terms[0]: [
            dict(novel_no=1, novel_name='Updated title', count_view=120),
            dict(novel_no=3, novel_name='Wrong account-only title'),
            dict(novel_no=4, novel_name='New public title', writer_nick='New author'),
            dict(novel_no=5, novel_name='Account-only result', novel_age='19'),
        ]}
    monkeypatch.setattr(scraper, 'fetch_terms', fetch)
    def ranking(session, period, audience):
        assert session is public and audience != 'adult/plus'
        if (audience, period) == ('all/plus', 'weekly'):
            return {'1': 1, '4': 2}
        raise RuntimeError('fixture unavailable')
    monkeypatch.setattr(scraper, 'scrape_ranking', ranking)
    def unexpected(*args, **kwargs):
        pytest.fail('Degraded mode ran an account-only author sweep')
    for name in ('enrich', 'discover_intro', 'enrich_author_catalogs'):
        monkeypatch.setattr(scraper, name, unexpected)
    decision = tmp_path / 'continuation.json'
    monkeypatch.setattr(sys, 'argv', ['scraper', '--author-continuation-file', str(decision)])
    scraper.main()
    rows = {r[0]: r for r in json.loads(catalog.read_text(encoding='utf-8'))}
    assert set(rows) == {1, 2, 3, 4}
    assert rows[1][1] == 'Updated title' and rows[1][5] == 120
    for field in (2, 3, 4, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20):
        assert rows[1][field] == saved[0][field], field
    assert rows[1][10] == 1
    assert rows[2][4] == saved[1][4]  # absent listing is not a deletion
    assert rows[3] == saved[2]  # account-only data stays untouched
    assert rows[4][1] == 'New public title' and rows[4][10] == 2
    assert state.read_bytes() == state_before and registry.read_bytes() == registry_before
    assert json.loads(decision.read_text(encoding='utf-8')) == {
        'degraded_anonymous': True, 'continuation_required': False}
    full = {r['id']: r for r in json.loads((data / 'novels_full.json').read_text(encoding='utf-8'))}
    if has_full:
        assert full[1]['synopsis'] == 'Saved synopsis' and full[1]['author_id'] == '42'
        assert full[3]['synopsis'] == 'Saved account-only synopsis'
    else:
        assert not full[1]['synopsis']  # downstream extractor preserves existing text


def test_degraded_workflow_refuses_empty_public_results(tmp_path, monkeypatch):
    import json
    scraper = scraper_module()
    data = tmp_path / 'docs' / 'data'
    data.mkdir(parents=True)
    catalog = data / 'novels.json'
    catalog.write_text(json.dumps([[1, 'Saved']]), encoding='utf-8')
    before = catalog.read_bytes()
    session = SimpleNamespace(get=lambda *a, **k: response())
    monkeypatch.setattr(scraper, '__file__', str(tmp_path / 'scripts' / 'rescrape_npia_noauth.py'))
    monkeypatch.setattr(scraper, 'initialize_metadata_session', lambda: (session, False, True))
    monkeypatch.setattr(scraper, 'fetch_terms', lambda *a: {})
    monkeypatch.setattr(scraper, 'collect_rankings', lambda *a, **k: {})
    monkeypatch.setattr(sys, 'argv', ['scraper'])
    with pytest.raises(RuntimeError, match='publication aborted'):
        scraper.main()
    assert catalog.read_bytes() == before
    assert not (data / 'novels_full.json').exists()


def test_workflow_reports_degraded_mode_before_author_continuation():
    from pathlib import Path
    source = Path('.github/workflows/rescrape-npia.yml').read_text(encoding='utf-8')
    assert source.index('if (sweep.degraded_anonymous)') < source.index('sweep.completed.length')
    assert 'No author continuation queued.' in source
