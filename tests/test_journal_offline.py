"""Offline tests for the dataset journal (anthive REST API 2.49.0):
``journal_status``, ``journal_list``, ``journal_add``, ``journal_get``,
``journal_reply``, ``journal_edit``, ``journal_set_status``,
``journal_hide``, ``journal_history``, ``journal_open_issues``,
``journal_downloads`` and ``declare_use``. HTTP is mocked with the
recorder from ``test_library_offline``.

Run with::

    uv run --with pytest --with requests --with pandas --no-project \\
        python -m pytest tests/test_journal_offline.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import vark  # noqa: E402
from vark import (  # noqa: E402
    AnthiveClient,
    JournalError,
    JournalForbiddenError,
    JournalNotesOffError,
    JournalNotFoundError,
    JournalOffError,
    JournalRateLimitedError,
    JournalSignInRequiredError,
    ServerTooOldError,
)
from test_library_offline import (  # noqa: E402,F401  (fixtures)
    BASE,
    client,
    http,
    make_response,
)


DB_ID = 'AL1/CBL'

ENTRY = {
    'id': 7, 'target_type': 'dataset', 'target_id': DB_ID,
    'dataset_version': '1.2.0', 'author': 'tester',
    'created': '2026-10-30T10:00:00Z', 'kind': 'note',
    'category': 'data-error', 'body': 'Sex of donors D3 and D4 is swapped.',
    'links': [{'url': 'https://eln.example/exp/1', 'label': 'ELN',
               'type': 'eln'}],
    'refs': {'column': 'sex'}, 'parent_id': None, 'edited': None,
    'may_edit': True, 'replies': [],
    'status': 'open', 'status_by': None, 'status_at': None,
    'status_note': None, 'fixed_in_version': None, 'changelog_ref': None,
}

PAGE_ONE = {'target_type': 'dataset', 'target_id': DB_ID,
            'entries': [dict(ENTRY, id=9), dict(ENTRY, id=8)],
            'downloads': {'n_downloads': 3, 'n_people': 2, 'n_anonymous': 1,
                          'last_download': '2026-10-29T09:00:00Z'},
            'next_before_id': 8}
PAGE_TWO = dict(PAGE_ONE, entries=[ENTRY], next_before_id=None)


# ── version and exports ─────────────────────────────────────────────────


def test_version_at_least_0_14_0():
    assert tuple(int(part) for part in vark.__version__.split('.')) >= (0, 14, 0)


def test_journal_errors_are_http_errors():
    for error_class in (JournalError, JournalOffError, JournalNotesOffError,
                        JournalSignInRequiredError, JournalForbiddenError,
                        JournalNotFoundError, JournalRateLimitedError):
        assert issubclass(error_class, requests.HTTPError)
        assert issubclass(error_class, JournalError)
    assert issubclass(JournalNotesOffError, JournalOffError)


def test_methods_name_the_api_version():
    for name in ('journal_status', 'journal_list', 'journal_add',
                 'journal_get', 'journal_reply', 'journal_edit',
                 'journal_set_status', 'journal_hide', 'journal_history',
                 'journal_open_issues', 'journal_downloads', 'declare_use'):
        method = getattr(AnthiveClient, name)
        assert '2.49.0' in (method.__doc__ or ''), name


# ── status ──────────────────────────────────────────────────────────────


def test_journal_status(http, client):
    answer = {'enabled': True, 'notes': True, 'signed_in': True,
              'is_admin': False, 'may_triage': False}
    http.queue(make_response(200, answer))
    assert client.journal_status() == answer
    assert http.last['method'] == 'GET'
    assert http.last['url'] == f'{BASE}/journal/status'
    assert http.last['auth'] == ('tester', 'not-a-real-password')


def test_journal_status_on_old_server_raises_too_old(http, client):
    http.queue(make_response(404, {'detail': 'Not Found'}),
               make_response(200, {'version': '2.48.0'}))
    with pytest.raises(ServerTooOldError) as info:
        client.journal_status()
    assert info.value.required_version == '2.49.0'
    assert info.value.server_version == '2.48.0'
    assert '2.49.0+' in str(info.value)


# ── list ────────────────────────────────────────────────────────────────


def test_journal_list_dataset_minimal(http, client):
    http.queue(make_response(200, PAGE_ONE))
    result = client.journal_list(DB_ID)
    assert result == PAGE_ONE
    assert http.last['method'] == 'GET'
    assert http.last['url'] == f'{BASE}/databases/{DB_ID}/journal'
    assert not http.last['params']


def test_journal_list_dataset_filters(http, client):
    http.queue(make_response(200, PAGE_ONE))
    client.journal_list(DB_ID, category=['data-error', 'finding'],
                        status='open', kind='note', before_id=12, limit=5)
    assert http.last['params'] == {'category': 'data-error,finding',
                                   'status': 'open', 'kind': 'note',
                                   'before_id': 12, 'limit': 5}


def test_journal_list_other_target(http, client):
    http.queue(make_response(200, dict(PAGE_TWO, target_type='geneset',
                                       target_id='brown/lyso')))
    client.journal_list(target_type='geneset', target_id='brown/lyso')
    assert http.last['url'] == f'{BASE}/journal'
    assert http.last['params'] == {'target_type': 'geneset',
                                   'target_id': 'brown/lyso'}


@pytest.mark.parametrize('kwargs', [
    {},
    {'target_type': 'geneset'},
    {'target_id': 'x'},
    {'db_id': DB_ID, 'target_type': 'dataset', 'target_id': DB_ID},
    {'db_id': '  '},
])
def test_journal_list_needs_exactly_one_target(http, client, kwargs):
    with pytest.raises(ValueError):
        client.journal_list(**kwargs)
    assert http.calls == []


def test_journal_list_all_pages(http, client):
    http.queue(make_response(200, PAGE_ONE), make_response(200, PAGE_TWO))
    result = client.journal_list(DB_ID, limit=2, all_pages=True)
    assert [entry['id'] for entry in result['entries']] == [9, 8, 7]
    assert result['next_before_id'] is None
    assert len(http.calls) == 2
    assert http.calls[1]['params'] == {'limit': 2, 'before_id': 8}


def test_journal_list_all_pages_stops_on_repeated_cursor(http, client):
    http.queue(make_response(200, PAGE_ONE), make_response(200, PAGE_ONE))
    result = client.journal_list(DB_ID, all_pages=True)
    assert len(http.calls) == 2
    assert len(result['entries']) == 4


def test_journal_list_dataframe(http, client):
    pytest.importorskip('pandas')
    http.queue(make_response(200, PAGE_ONE))
    frame = client.journal_list(DB_ID, format='dataframe')
    assert list(frame['id']) == [9, 8]
    assert 'replies' in frame.columns


def test_journal_list_bad_format(http, client):
    with pytest.raises(ValueError):
        client.journal_list(DB_ID, format='csv')
    assert http.calls == []


# ── errors ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize('status_code, word, error_class', [
    (404, 'journal_off', JournalOffError),
    (404, 'journal_notes_off', JournalNotesOffError),
    (401, 'sign_in_required', JournalSignInRequiredError),
    (403, 'forbidden', JournalForbiddenError),
    (404, 'not_found', JournalNotFoundError),
    (429, 'too_many_writes', JournalRateLimitedError),
    (400, 'bad_category', JournalError),
])
def test_journal_errors_by_status_word(http, client, status_code, word,
                                       error_class):
    http.queue(make_response(status_code, {'status': word,
                                           'message': f'{word} message'}))
    with pytest.raises(error_class) as info:
        client.journal_list(DB_ID)
    assert info.value.status == word
    assert info.value.status_code == status_code
    assert f'{word} message' in str(info.value)
    assert len(http.calls) == 1   # a status word never asks /version


def test_journal_off_is_clear(http, client):
    http.queue(make_response(404, {
        'status': 'journal_off',
        'message': 'the journal is switched off on this site '
                   '(journal.enabled)'}))
    with pytest.raises(JournalOffError, match='switched off'):
        client.declare_use(DB_ID)


def test_rate_limit_carries_retry_after(http, client):
    http.queue(make_response(429, {'status': 'too_many_writes',
                                   'message': 'slow down'},
                             headers={'Retry-After': '12'}))
    with pytest.raises(JournalRateLimitedError) as info:
        client.journal_add(DB_ID, 'comment', 'hi')
    assert info.value.retry_after == 12.0


def test_generic_404_on_new_server_is_journal_error(http, client):
    http.queue(make_response(404, {'detail': 'Not Found'}),
               make_response(200, {'version': '2.49.0'}))
    with pytest.raises(JournalError) as info:
        client.journal_get(3)
    assert not isinstance(info.value, ServerTooOldError)


def test_old_server_dataset_route_raises_too_old(http, client):
    # a 2.48 server routes /databases/X/journal to its dataset catch-all
    http.queue(make_response(404, {'detail': "Database 'AL1/CBL/journal' "
                                             "not found"}),
               make_response(200, {'version': '2.48.0'}))
    with pytest.raises(ServerTooOldError):
        client.journal_list(DB_ID)


def test_validation_422_is_journal_error(http, client):
    http.queue(make_response(422, {'detail': [{'msg': 'field required'}]}))
    with pytest.raises(JournalError) as info:
        client.journal_add(DB_ID, 'comment', 'x')
    assert info.value.status == ''
    assert info.value.status_code == 422


# ── writing ─────────────────────────────────────────────────────────────


def test_journal_add_dataset(http, client):
    http.queue(make_response(201, ENTRY))
    links = [{'url': 'https://eln.example/exp/1', 'label': 'ELN',
              'type': 'eln'}]
    result = client.journal_add(DB_ID, 'data-error',
                                'Sex of donors D3 and D4 is swapped.',
                                links=links, refs={'column': 'sex'})
    assert result == ENTRY
    assert http.last['method'] == 'POST'
    assert http.last['url'] == f'{BASE}/databases/{DB_ID}/journal'
    assert http.last['json'] == {
        'category': 'data-error',
        'body': 'Sex of donors D3 and D4 is swapped.',
        'links': links, 'refs': {'column': 'sex'}}


def test_journal_add_minimal_leaves_out_none(http, client):
    http.queue(make_response(201, ENTRY))
    client.journal_add(DB_ID, 'comment', 'hello')
    assert http.last['json'] == {'category': 'comment', 'body': 'hello'}


def test_journal_add_other_target(http, client):
    http.queue(make_response(201, ENTRY))
    client.journal_add(None, 'link', links=['https://doi.org/10.1/x'],
                       target_type='artefact',
                       target_id='AT6/_group/atlas-umap')
    assert http.last['url'] == f'{BASE}/journal'
    assert http.last['json'] == {
        'target_type': 'artefact', 'target_id': 'AT6/_group/atlas-umap',
        'category': 'link', 'links': ['https://doi.org/10.1/x']}


def test_journal_add_needs_category_and_target(http, client):
    with pytest.raises(ValueError):
        client.journal_add(DB_ID, '', 'x')
    with pytest.raises(ValueError):
        client.journal_add(None, 'comment', 'x')
    assert http.calls == []


def test_journal_get(http, client):
    http.queue(make_response(200, ENTRY))
    assert client.journal_get(7) == ENTRY
    assert http.last['method'] == 'GET'
    assert http.last['url'] == f'{BASE}/journal/entries/7'


def test_journal_reply(http, client):
    http.queue(make_response(201, dict(ENTRY, id=10, parent_id=7)))
    client.journal_reply(7, 'Confirmed in the raw metadata.',
                         category='finding')
    assert http.last['method'] == 'POST'
    assert http.last['url'] == f'{BASE}/journal/entries/7/replies'
    assert http.last['json'] == {'category': 'finding',
                                 'body': 'Confirmed in the raw metadata.'}


def test_journal_reply_default_comment(http, client):
    http.queue(make_response(201, ENTRY))
    client.journal_reply(7, 'ok')
    assert http.last['json'] == {'category': 'comment', 'body': 'ok'}


def test_journal_edit_uses_patch(http, client):
    http.queue(make_response(200, ENTRY))
    client.journal_edit(7, 'new text', links=[])
    assert http.last['method'] == 'PATCH'
    assert http.last['url'] == f'{BASE}/journal/entries/7'
    assert http.last['json'] == {'body': 'new text', 'links': []}


def test_journal_edit_needs_a_change(http, client):
    with pytest.raises(ValueError):
        client.journal_edit(7)
    assert http.calls == []


def test_journal_set_status_fixed(http, client):
    http.queue(make_response(200, dict(ENTRY, status='fixed')))
    client.journal_set_status(7, 'fixed', 'swapped back',
                              changelog_ref='1.3.0: sex of D3/D4 fixed',
                              fixed_in_version='1.3.0')
    assert http.last['method'] == 'POST'
    assert http.last['url'] == f'{BASE}/journal/entries/7/status'
    assert http.last['json'] == {
        'status': 'fixed', 'note': 'swapped back',
        'changelog_ref': '1.3.0: sex of D3/D4 fixed',
        'fixed_in_version': '1.3.0'}


def test_journal_set_status_minimal(http, client):
    http.queue(make_response(200, ENTRY))
    client.journal_set_status(7, 'acknowledged')
    assert http.last['json'] == {'status': 'acknowledged'}


def test_journal_set_status_changelog_required(http, client):
    http.queue(make_response(400, {'status': 'changelog_required',
                                   'message': 'needs changelog_ref'}))
    with pytest.raises(JournalError) as info:
        client.journal_set_status(7, 'fixed')
    assert info.value.status == 'changelog_required'


def test_journal_hide_and_show(http, client):
    http.queue(make_response(200, dict(ENTRY, hidden=True)),
               make_response(200, ENTRY))
    client.journal_hide(7, reason='spam')
    assert http.calls[0]['url'] == f'{BASE}/journal/entries/7/hide'
    assert http.calls[0]['json'] == {'hidden': True, 'reason': 'spam'}
    client.journal_hide(7, hidden=False)
    assert http.calls[1]['json'] == {'hidden': False}


def test_journal_history(http, client):
    answer = {'id': 7, 'history': [{'ts': '2026-10-30T11:00:00Z',
                                    'actor': 'tester', 'action': 'edit',
                                    'before': {'body': 'old'}}]}
    http.queue(make_response(200, answer))
    assert client.journal_history(7) == answer
    assert http.last['url'] == f'{BASE}/journal/entries/7/history'


# ── open issues ─────────────────────────────────────────────────────────


def test_journal_open_issues(http, client):
    answer = {'issues': [ENTRY], 'counts': {'data-error': 1}}
    http.queue(make_response(200, answer))
    assert client.journal_open_issues() == answer
    assert http.last['url'] == f'{BASE}/journal/open'
    assert not http.last['params']


def test_journal_open_issues_filters_and_dataframe(http, client):
    pytest.importorskip('pandas')
    http.queue(make_response(200, {'issues': [ENTRY],
                                   'counts': {'data-error': 1}}))
    frame = client.journal_open_issues(
        category=('data-error', 'annotation-concern'),
        target_type='dataset', limit=50, format='dataframe')
    assert http.last['params'] == {
        'category': 'data-error,annotation-concern',
        'target_type': 'dataset', 'limit': 50}
    assert list(frame['id']) == [7]


# ── downloads ───────────────────────────────────────────────────────────


def test_journal_downloads_dataset(http, client):
    answer = {'target_type': 'dataset', 'target_id': DB_ID,
              'n_downloads': 3, 'n_people': 2, 'n_anonymous': 1,
              'last_download': None, 'retention_days': 730,
              'names_visible': False}
    http.queue(make_response(200, answer))
    assert client.journal_downloads(DB_ID) == answer
    assert http.last['url'] == f'{BASE}/databases/{DB_ID}/journal/downloads'
    assert not http.last['params']


def test_journal_downloads_artefact_with_limit(http, client):
    http.queue(make_response(200, {}))
    client.journal_downloads(target_type='artefact',
                             target_id='AT6/_group/atlas-umap', limit=10)
    assert http.last['url'] == f'{BASE}/journal/downloads'
    assert http.last['params'] == {'target_type': 'artefact',
                                   'target_id': 'AT6/_group/atlas-umap',
                                   'limit': 10}


# ── declare use ─────────────────────────────────────────────────────────


def test_declare_use_minimal(http, client):
    http.queue(make_response(200, dict(ENTRY, kind='event',
                                       category='used-in-analysis')))
    client.declare_use(DB_ID)
    assert http.last['method'] == 'POST'
    assert http.last['url'] == f'{BASE}/databases/{DB_ID}/journal/use'
    assert http.last['json'] == {'tool': 'pyvark'}


def test_declare_use_with_note_and_links(http, client):
    http.queue(make_response(200, ENTRY))
    client.declare_use(DB_ID, note='TREM2 per donor',
                       links=[{'url': 'https://eln.example/exp/9',
                               'type': 'eln'}])
    assert http.last['json'] == {
        'note': 'TREM2 per donor',
        'links': [{'url': 'https://eln.example/exp/9', 'type': 'eln'}],
        'tool': 'pyvark'}


def test_declare_use_needs_db_id(http, client):
    with pytest.raises(ValueError):
        client.declare_use('')
    assert http.calls == []
