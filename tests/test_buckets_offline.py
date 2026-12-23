"""Offline tests for anthive REST API 2.54.0: the ``access_tier`` filter,
the named-bucket fields, :class:`DatasetUnavailable` (503),
:class:`CopiedDataset` (409) and :class:`DatasetsSkippedWarning`.
HTTP is mocked with the recorder from ``test_library_offline``.

Run with::

    uv run --with pytest --with requests --with pandas --no-project \\
        python -m pytest tests/test_buckets_offline.py -v
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from vark import (  # noqa: E402
    AnthiveAPIError, AnthiveClient, CopiedDataset, DatasetsSkippedWarning,
    DatasetUnavailable, ServerTooOldError)
from vark.exceptions import raise_for_bucket_answer  # noqa: E402
from test_library_offline import (  # noqa: E402,F401  (fixtures)
    BASE,
    client,
    http,
    make_response,
)

ROWS = [
    {'id': 'V25/SAL', 'access_tier': 'internal', 'owner': 'voet',
     'available': True},
    {'id': 'L21/ENT', 'access_tier': 'public', 'owner': 'de_strooper',
     'available': False, 'unavailable_reason': 'missing',
     'served_from': {'site': 'kuleuven'}},
]


def _unavailable(reason='unreachable', retry='60', nested=True):
    fields = {'status': 'unavailable', 'unavailable_reason': reason,
              'message': 'the data of this dataset cannot be read now'}
    return make_response(503, {'detail': fields} if nested else fields,
                         headers={'Retry-After': retry} if retry else None)


def _copied(message='V25/SAL: copied from site kuleuven; change it there'):
    return make_response(409, {'detail': {'code': 'copied_dataset',
                                          'message': message}})


# ── access_tier filter ──────────────────────────────────────────────────


@pytest.mark.parametrize('value, sent', [
    ('public', 'public'),
    (['Internal', 'private'], 'internal,private'),
    ('public, internal', 'public,internal'),
])
def test_get_databases_access_tier_forms(http, client, value, sent):
    http.queue(make_response(200, {'databases': ROWS}))
    client.get_databases(access_tier=value)
    assert http.last['params'] == {'access_tier': sent}


def test_get_databases_access_tier_empty_left_out(http, client):
    http.queue(make_response(200, {'databases': ROWS}))
    client.get_databases(access_tier=[])
    assert http.last['params'] is None


@pytest.mark.parametrize('bad', ['secret', ['public', 'hidden']])
def test_access_tier_typo_raises_before_request(http, client, bad):
    with pytest.raises(ValueError, match='access_tier is'):
        client.get_databases(access_tier=bad)
    with pytest.raises(ValueError, match='access_tier is'):
        client.get_gene_stats_all('TREM2', access_tier=bad)
    assert http.calls == []


def test_get_databases_tier_with_old_server_raises_2_54(http, client):
    old_rows = [{'id': 'a', 'owner': 'x'}]
    http.queue(make_response(200, {'databases': old_rows}),
               make_response(200, {'version': '2.53.0'}))
    with pytest.raises(ServerTooOldError) as caught:
        client.get_databases(owner='x', access_tier='public')
    assert caught.value.required_version == '2.54.0'
    assert 'access_tier' in str(caught.value)


def test_get_databases_tier_and_owner_missing_names_2_53(http, client):
    http.queue(make_response(200, {'databases': [{'id': 'a'}]}),
               make_response(200, {'version': '2.52.0'}))
    with pytest.raises(ServerTooOldError) as caught:
        client.get_databases(owner='x', access_tier='public')
    assert caught.value.required_version == '2.53.0'


def test_get_databases_keeps_bucket_columns_in_dataframe(http, client):
    pytest.importorskip('pandas')
    http.queue(make_response(200, {'databases': ROWS}))
    frame = client.get_databases(format='dataframe')
    for column in ('access_tier', 'available', 'unavailable_reason',
                   'served_from'):
        assert column in frame.columns
    assert frame['served_from'].tolist()[1] == {'site': 'kuleuven'}


def _gene_stats(echo_tier):
    filters = {'organism': None, 'access': None}
    if echo_tier:
        filters['access_tier'] = ['public']
    return make_response(200, {'genes': ['TREM2'], 'filters': filters,
                               'results': []})


def test_gene_stats_all_forwards_access_tier(http, client):
    http.queue(_gene_stats(True))
    client.get_gene_stats_all('TREM2', access_tier=['public'])
    assert http.last['params']['access_tier'] == 'public'


def test_gene_stats_all_tier_not_echoed_is_too_old(http, client):
    http.queue(_gene_stats(False), make_response(200, {'version': '2.53.0'}))
    with pytest.raises(ServerTooOldError) as caught:
        client.get_gene_stats_all('TREM2', access_tier='public')
    assert caught.value.required_version == '2.54.0'


def test_access_tiers_constant():
    assert AnthiveClient.DATASET_ACCESS_TIERS == ('public', 'internal',
                                                  'private')


def test_collection_search_and_stats_fields_pass_through(http, client):
    pytest.importorskip('pandas')
    http.queue(make_response(200, {'collections': [
        {'group_id': 'V25', 'access_tiers': ['internal', 'public']}]}))
    frame = client.list_collections(format='dataframe')
    assert frame['access_tiers'].tolist() == [['internal', 'public']]
    stats = {'n_datasets': 3, 'n_unavailable': 1,
             'dataset_status': {'access_tier': {'public': 2}}}
    http.queue(make_response(200, stats))
    assert client.stats() == stats
    http.queue(make_response(200, {'datasets': ROWS}))
    frame = client.search('trem2', kind='datasets', format='dataframe')
    assert 'unavailable_reason' in frame.columns


# ── 503 unavailable ─────────────────────────────────────────────────────


def test_503_unavailable_raises_with_reason_and_retry_after(http, client):
    http.queue(_unavailable('forbidden', '60'))
    with pytest.raises(DatasetUnavailable) as caught:
        client.get_layers('L21/ENT')
    error = caught.value
    assert isinstance(error, AnthiveAPIError)
    assert isinstance(error, requests.HTTPError)
    assert (error.reason, error.retry_after, error.status_code) == (
        'forbidden', 60.0, 503)
    assert 'cannot be read' in error.message


def test_503_unavailable_is_not_retried(http, client, monkeypatch):
    slept = []
    monkeypatch.setattr('time.sleep', slept.append)
    http.queue(_unavailable(), make_response(200, {'layers': {}}))
    with pytest.raises(DatasetUnavailable):
        client.get_layers('L21/ENT')
    assert len(http.calls) == 1 and slept == []


def test_503_unavailable_flat_body_without_header(http, client):
    http.queue(_unavailable('missing', retry=None, nested=False))
    with pytest.raises(DatasetUnavailable) as caught:
        client.get_layers('L21/ENT')
    assert caught.value.reason == 'missing'
    assert caught.value.retry_after is None


def test_503_unavailable_on_post(http, client):
    http.queue(_unavailable())
    with pytest.raises(DatasetUnavailable):
        client._post('/databases/x/cells', json={})


def test_503_unavailable_on_unchecked_request(http, client):
    http.queue(_unavailable())
    with pytest.raises(DatasetUnavailable):
        client._request('POST', '/x')


@pytest.mark.parametrize('body', [
    {'detail': 'Service Unavailable'},
    {'status': 'disabled'},
    ['not', 'a', 'dict'],
])
def test_other_503_answers_are_left_alone(http, client, body):
    http.queue(make_response(503, body))
    with pytest.raises(requests.HTTPError) as caught:
        client.get_layers('a')
    assert not isinstance(caught.value, DatasetUnavailable)


def test_503_with_text_body_is_left_alone():
    response = make_response(503, content=b'<html>bad gateway</html>')
    raise_for_bucket_answer(response)


def test_unavailable_without_message_has_default_text():
    response = make_response(503, {'status': 'unavailable'})
    with pytest.raises(DatasetUnavailable, match='cannot be read'):
        raise_for_bucket_answer(response)


# ── 409 copied_dataset (2.54.x only; deprecated, never sent by 2.55+) ──


def test_409_copied_dataset_names_the_owner_site(http, client):
    http.queue(_copied())
    with pytest.raises(CopiedDataset) as caught:
        client._request('POST', '/admin/refresh-views/V25/SAL')
    assert caught.value.site == 'kuleuven'
    assert caught.value.status_code == 409
    assert isinstance(caught.value, AnthiveAPIError)


def test_409_copied_dataset_without_site_in_message(http, client):
    http.queue(_copied('copied from another site'))
    with pytest.raises(CopiedDataset) as caught:
        client._post('/x', json={})
    assert caught.value.site is None


def test_409_copied_dataset_message_ending_at_site():
    response = make_response(409, {'code': 'copied_dataset',
                                   'message': 'x: copied from site vib'})
    with pytest.raises(CopiedDataset) as caught:
        raise_for_bucket_answer(response)
    assert caught.value.site == 'vib'


@pytest.mark.parametrize('status, body', [
    (409, {'detail': {'code': 'duplicate'}}),
    (409, {'detail': 'conflict'}),
    (404, {'detail': {'code': 'copied_dataset'}}),
])
def test_other_answers_are_left_alone(status, body):
    raise_for_bucket_answer(make_response(status, body))


def test_409_with_text_body_is_left_alone():
    raise_for_bucket_answer(make_response(409, content=b'conflict'))


@pytest.mark.parametrize('status', [409, 503])
def test_2_55_deposit_refusal_body_is_left_alone(status):
    # 2.55+ refuses a deposit against a leftover copy with a status body,
    # not the 409 ``code`` answer of 2.54.x: no CopiedDataset.
    raise_for_bucket_answer(make_response(status, {
        'status': 'copied_dataset', 'message': 'V25/SAL is a copy'}))


def test_copied_dataset_is_marked_deprecated():
    doc = ' '.join(CopiedDataset.__doc__.split()).lower()
    assert 'deprecated' in doc and 'never raised by servers 2.55+' in doc


# ── skipped_unavailable ─────────────────────────────────────────────────


def test_skipped_unavailable_warns_with_ids(http, client):
    http.queue(make_response(200, {'genes': ['TREM2'], 'filters': {},
                                   'results': [],
                                   'skipped_unavailable': ['L21/ENT']}))
    with pytest.warns(DatasetsSkippedWarning, match='L21/ENT') as record:
        client.get_gene_stats_all('TREM2')
    assert record[0].message.db_ids == ['L21/ENT']


def test_skipped_unavailable_nested_under_donors_warns(http, client):
    http.queue(make_response(200, {
        'donors': {'skipped_unavailable': ['a/b']}}))
    with pytest.warns(DatasetsSkippedWarning, match='a/b'):
        client._get('/donor-groups')


def test_skipped_unavailable_on_post_warns(http, client):
    http.queue(make_response(200, {'skipped_unavailable': ['a/b']}))
    with pytest.warns(DatasetsSkippedWarning):
        client._post('/x', json={})


@pytest.mark.parametrize('body', [
    {'skipped_unavailable': []},
    {'skipped_unavailable': None},
    {'results': []},
    [1, 2],
])
def test_no_warning_without_skipped_datasets(http, client, body):
    http.queue(make_response(200, body))
    with warnings.catch_warnings():
        warnings.simplefilter('error')
        client._get('/x')


# ── structured db_id and site fields ────────────────────────────────────


def test_503_unavailable_reads_db_id_from_the_body(http, client):
    http.queue(make_response(503, {'detail': {
        'status': 'unavailable', 'unavailable_reason': 'missing',
        'message': 'gone', 'db_id': 'L21/ENT'}}))
    with pytest.raises(DatasetUnavailable) as caught:
        client.get_layers('L21/ENT')
    assert caught.value.db_id == 'L21/ENT'


def test_503_unavailable_older_server_has_no_db_id(http, client):
    http.queue(_unavailable())
    with pytest.raises(DatasetUnavailable) as caught:
        client.get_layers('L21/ENT')
    assert caught.value.db_id is None


def test_409_site_and_db_id_from_structured_fields(http, client):
    http.queue(make_response(409, {'detail': {
        'code': 'copied_dataset', 'db_id': 'V25/SAL', 'site': 'vib',
        'message': 'V25/SAL: copied from site kuleuven; change it there'}}))
    with pytest.raises(CopiedDataset) as caught:
        client._post('/x', json={})
    assert (caught.value.site, caught.value.db_id) == ('vib', 'V25/SAL')


def test_409_null_site_falls_back_to_message(http, client):
    http.queue(make_response(409, {'detail': {
        'code': 'copied_dataset', 'db_id': 'V25/SAL', 'site': None,
        'message': 'V25/SAL: copied from site kuleuven; change it there'}}))
    with pytest.raises(CopiedDataset) as caught:
        client._post('/x', json={})
    assert (caught.value.site, caught.value.db_id) == ('kuleuven', 'V25/SAL')


def test_409_older_server_has_no_db_id(http, client):
    http.queue(_copied())
    with pytest.raises(CopiedDataset) as caught:
        client._post('/x', json={})
    assert caught.value.db_id is None and caught.value.site == 'kuleuven'
