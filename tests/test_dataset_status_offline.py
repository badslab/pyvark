"""Offline tests for the dataset status of anthive REST API 2.53.0:
the ``owner`` / ``agreement`` / ``visibility`` filters of
``get_databases`` and ``get_gene_stats_all``, the status fields in
their answers, the too-old detection for a server that ignores the
filters, the collection fields and the ``find_database`` status line.
HTTP is mocked with the recorder from ``test_library_offline``.

Run with::

    uv run --with pytest --with requests --with pandas --no-project \\
        python -m pytest tests/test_dataset_status_offline.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from vark import AnthiveClient, ServerTooOldError  # noqa: E402
from vark.helpers import find_database  # noqa: E402
from test_library_offline import (  # noqa: E402,F401  (fixtures)
    BASE,
    client,
    http,
    make_response,
)


STATUS_ROWS = [
    {'id': 'V25/SAL', 'title': 'Voet2025_SAL', 'group': 'Voet2025',
     'access': 'internal', 'visibility': 'private', 'agreement': 'kuleuven',
     'agreement_class': 'restricted', 'agreement_ref': None,
     'owner': 'voet', 'data_use': None, 'is_secondary': False},
    {'id': 'L21/ENT', 'title': 'Lau2021_ENT', 'group': 'Lau2021',
     'access': 'public', 'visibility': 'public', 'agreement': 'cellxgene',
     'agreement_class': 'open', 'agreement_ref': None,
     'owner': 'de_strooper', 'data_use': 'open', 'is_secondary': False},
]
STATUS_FIELDS = ('visibility', 'agreement', 'agreement_class',
                 'agreement_ref', 'owner', 'data_use')
OLD_ROWS = [{'id': 'L21/ENT', 'title': 'Lau2021_ENT', 'access': 'public'}]


def _databases(rows):
    return make_response(200, {'databases': rows, 'total': len(rows)})


def _gene_stats(owner=None, agreement=None, visibility=None, *,
                with_status=True):
    filters = {'organism': None, 'cell_type': None, 'source': None,
               'access': None, 'tissue': None, 'include_remote': False}
    if with_status:
        filters.update({'owner': owner, 'agreement': agreement,
                        'visibility': visibility})
    return make_response(200, {
        'genes': ['TREM2'], 'filters': filters,
        'results': [{'db_id': 'V25/SAL', 'group': 'Voet2025',
                     'title': 'Voet2025_SAL', 'n_cells': 10, 'layer': 'X',
                     'is_secondary': False,
                     'stats': [{'gene': 'TREM2', 'mean': 1.5}]}]})


# ── get_databases ───────────────────────────────────────────────────────


def test_get_databases_without_filters_sends_no_params(http, client):
    http.queue(_databases(STATUS_ROWS))
    rows = client.get_databases()
    assert http.last['url'] == f'{BASE}/databases'
    assert http.last['params'] is None
    assert rows == STATUS_ROWS


def test_get_databases_refresh_alone_unchanged(http, client):
    http.queue(_databases(STATUS_ROWS))
    client.get_databases(refresh=True)
    assert http.last['params'] == {'refresh': 'true'}


@pytest.mark.parametrize('value, sent', [
    ('voet', 'voet'),
    (['cellxgene', 'synapse'], 'cellxgene,synapse'),
    ('cellxgene, synapse', 'cellxgene,synapse'),
    (('none',), 'none'),
])
def test_get_databases_agreement_forms(http, client, value, sent):
    http.queue(_databases(STATUS_ROWS))
    client.get_databases(agreement=value)
    assert http.last['params'] == {'agreement': sent}


def test_get_databases_all_filters_and_refresh(http, client):
    http.queue(_databases(STATUS_ROWS[:1]))
    rows = client.get_databases(refresh=True, owner=['voet', 'none'],
                                agreement='kuleuven', visibility='private')
    assert http.last['params'] == {'owner': 'voet,none',
                                   'agreement': 'kuleuven',
                                   'visibility': 'private',
                                   'refresh': 'true'}
    assert [row['id'] for row in rows] == ['V25/SAL']


def test_get_databases_empty_filters_left_out(http, client):
    http.queue(_databases(STATUS_ROWS))
    client.get_databases(owner='', agreement=[], visibility=' , ')
    assert http.last['params'] is None


def test_get_databases_filters_are_keyword_only(client):
    with pytest.raises(TypeError):
        client.get_databases(False, 'list', False, None, 'voet')


@pytest.mark.parametrize('bad', ['none', 'hidden', ['public', 'secret']])
def test_get_databases_bad_visibility_raises_before_request(http, client,
                                                            bad):
    with pytest.raises(ValueError, match='private or public'):
        client.get_databases(visibility=bad)
    assert http.calls == []


def test_get_databases_visibility_sent_lower_case(http, client):
    http.queue(_databases(STATUS_ROWS[1:]))
    client.get_databases(visibility='PUBLIC, Private')
    assert http.last['params'] == {'visibility': 'public,private'}


def test_get_databases_keeps_status_fields_in_dataframe(http, client):
    pytest.importorskip('pandas')
    http.queue(_databases(STATUS_ROWS))
    frame = client.get_databases(format='dataframe')
    for field in STATUS_FIELDS:
        assert field in frame.columns
    assert frame['agreement_class'].tolist() == ['restricted', 'open']
    assert frame['owner'].tolist() == ['voet', 'de_strooper']


def test_get_databases_filter_on_old_server_raises(http, client):
    http.queue(_databases(OLD_ROWS),
               make_response(200, {'version': '2.52.2'}))
    with pytest.raises(ServerTooOldError) as caught:
        client.get_databases(owner='voet')
    error = caught.value
    assert error.required_version == '2.53.0'
    assert error.server_version == '2.52.2'
    assert '2.53.0+' in str(error)
    assert http.calls[-1]['url'] == f'{BASE}/version'


def test_get_databases_old_server_without_filters_is_fine(http, client):
    http.queue(_databases(OLD_ROWS))
    assert client.get_databases() == OLD_ROWS


def test_get_databases_filter_with_no_rows_is_fine(http, client):
    http.queue(_databases([]))
    assert client.get_databases(owner='nobody') == []


def test_get_databases_server_422_raises_http_error(http, client):
    import requests
    http.queue(make_response(
        422, {'detail': 'visibility is private or public, not x'}))
    # The client check passes 'public'; a server that still refuses
    # answers with an HTTPError.
    with pytest.raises(requests.HTTPError):
        client.get_databases(visibility='public')


# ── get_database_info / collections / stats ─────────────────────────────


def test_get_database_info_passes_status_fields(http, client):
    info = dict(STATUS_ROWS[1])
    http.queue(make_response(200, info))
    result = client.get_database_info('L21/ENT')
    assert http.last['url'] == f'{BASE}/databases/L21/ENT/info'
    assert {field: result[field] for field in STATUS_FIELDS} == {
        field: info[field] for field in STATUS_FIELDS}


def test_list_collections_keeps_status_mix(http, client):
    pytest.importorskip('pandas')
    collections = {'n_collections': 1, 'collections': [
        {'group_id': 'H25', 'group': 'Habib2025', 'title': 'H',
         'collection_kind': 'datasets', 'access': 'internal',
         'n_datasets': 3, 'owners': ['de_strooper'],
         'agreements': ['open', 'vib'],
         'visibilities': ['private', 'public']}]}
    http.queue(make_response(200, collections))
    assert client.list_collections() == collections
    http.queue(make_response(200, collections))
    frame = client.list_collections(format='dataframe')
    assert frame.loc[0, 'agreements'] == ['open', 'vib']
    assert frame.loc[0, 'visibilities'] == ['private', 'public']


def test_get_group_keeps_status_mix(http, client):
    group = {'group_id': 'L21', 'datasets': [], 'owners': ['de_strooper'],
             'agreements': ['cellxgene'], 'visibilities': ['public']}
    http.queue(make_response(200, group))
    result = client.get_group('L21')
    assert result['agreements'] == ['cellxgene']


def test_stats_passes_admin_dataset_status(http, client):
    block = {'visibility': {'private': 91, 'public': 67},
             'agreement': {'cellxgene': 27, 'none': 3},
             'agreement_class': {'open': 85, 'restricted': 70, 'none': 3},
             'owner': {'de_strooper': 154, 'none': 2, 'voet': 2},
             'findings': {'agreement_missing': 3},
             'public_restricted': []}
    http.queue(make_response(200, {'n_datasets': 158,
                                   'dataset_status': block}))
    assert client.stats()['dataset_status'] == block


# ── get_gene_stats_all ──────────────────────────────────────────────────


def test_gene_stats_all_sends_status_filters(http, client):
    http.queue(_gene_stats(['voet'], ['kuleuven', 'synapse'], ['private']))
    result = client.get_gene_stats_all(
        'TREM2', owner='voet', agreement=['kuleuven', 'synapse'],
        visibility='private', organism='human')
    assert http.last['url'] == f'{BASE}/gene_stats_all'
    assert http.last['params'] == {
        'genes': 'TREM2', 'case_sensitive': False, 'organism': 'human',
        'owner': 'voet', 'agreement': 'kuleuven,synapse',
        'visibility': 'private'}
    assert result['filters']['owner'] == ['voet']


def test_gene_stats_all_without_status_filters_unchanged(http, client):
    http.queue(_gene_stats(with_status=False))
    client.get_gene_stats_all('TREM2')
    assert http.last['params'] == {'genes': 'TREM2',
                                   'case_sensitive': False}


def test_gene_stats_all_bad_visibility_raises_before_request(http, client):
    with pytest.raises(ValueError, match='private or public'):
        client.get_gene_stats_all('TREM2', visibility='open')
    assert http.calls == []


def test_gene_stats_all_filter_on_old_server_raises(http, client):
    http.queue(_gene_stats(with_status=False),
               make_response(200, {'version': '2.52.0'}))
    with pytest.raises(ServerTooOldError) as caught:
        client.get_gene_stats_all('TREM2', agreement='open')
    assert caught.value.required_version == '2.53.0'
    assert caught.value.server_version == '2.52.0'


def test_gene_stats_all_old_server_without_filters_echo(http, client):
    http.queue(make_response(200, {'results': []}),
               make_response(200, {'version': '2.40.0'}))
    with pytest.raises(ServerTooOldError):
        client.get_gene_stats_all('TREM2', visibility='public')


def test_gene_stats_all_dataframe_with_filters(http, client):
    pytest.importorskip('pandas')
    http.queue(_gene_stats(['voet']))
    frame = client.get_gene_stats_all('TREM2', owner='voet',
                                      format='dataframe')
    assert frame['db_id'].tolist() == ['V25/SAL']
    assert frame['mean'].tolist() == [1.5]


# ── constants and helpers ───────────────────────────────────────────────


def test_dataset_visibilities_constant():
    assert AnthiveClient.DATASET_VISIBILITIES == ('private', 'public')


class _ListingClient:
    """Stands in for AnthiveClient in find_database (hashable for its
    lru_cache)."""

    def __init__(self, rows):
        self.rows = rows

    def get_databases(self):
        return self.rows


def test_find_database_prints_status_line(capsys):
    find_database(_ListingClient(STATUS_ROWS), 'Voet')
    output = capsys.readouterr().out
    assert ('status      : private, kuleuven (restricted), owner voet\n'
            in output)


def test_find_database_without_status_fields(capsys):
    find_database(_ListingClient(OLD_ROWS), 'Lau')
    output = capsys.readouterr().out
    assert 'L21/ENT' in output
    assert 'status' not in output


def test_find_database_missing_agreement_and_owner(capsys):
    row = dict(STATUS_ROWS[1], agreement=None, agreement_class=None,
               owner=None)
    find_database(_ListingClient([row]), 'Lau')
    output = capsys.readouterr().out
    assert 'status      : public, no agreement, owner not set\n' in output
