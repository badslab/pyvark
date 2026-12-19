"""Integration test: the dataset status of anthive REST API 2.53.0
(``owner`` / ``agreement`` / ``visibility`` fields and filters) against
a running server. Only GET requests; nothing is written.

The server is ``ANTHIVE_STATUS_TEST_URL`` (default
``http://localhost:8080``, a dev ant-serve without a proxy, where a
loopback call counts as signed in and sees private datasets). The tests
are skipped when the server does not answer or predates the dataset
status (its ``/databases`` rows lack ``visibility``).

Run with::

    ANTHIVE_STATUS_TEST_URL=http://localhost:8080 \\
        uv run --with pytest --with requests --with pandas --no-project \\
        python -m pytest tests/test_integration_dataset_status.py -v
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vark import AnthiveClient  # noqa: E402

BASE_URL = os.environ.get('ANTHIVE_STATUS_TEST_URL', 'http://localhost:8080')
STATUS_FIELDS = ('visibility', 'agreement', 'agreement_class',
                 'agreement_ref', 'owner', 'data_use')


def _all_rows() -> List[Dict]:
    """Every dataset row, or skip when the server is down or too old."""
    try:
        response = requests.get(f'{BASE_URL.rstrip("/")}/databases',
                                timeout=5)
        response.raise_for_status()
        body = response.json()
    except (requests.RequestException, ValueError) as error:
        pytest.skip(f'no anthive server at {BASE_URL}: {error}')
    rows = body.get('databases', body) if isinstance(body, dict) else body
    if not rows or 'visibility' not in rows[0]:
        pytest.skip(f'{BASE_URL} predates the dataset status (REST API '
                    f'2.53.0)')
    return rows


@pytest.fixture(scope='module')
def all_rows() -> List[Dict]:
    return _all_rows()


@pytest.fixture(scope='module')
def client(all_rows) -> AnthiveClient:
    return AnthiveClient(BASE_URL, vark_config=False, timeout=120)


def test_rows_carry_status_fields(all_rows):
    for row in all_rows:
        for field in STATUS_FIELDS:
            assert field in row, (row['id'], field)
        assert row['visibility'] in AnthiveClient.DATASET_VISIBILITIES
        assert (row['visibility'] == 'public') == (row.get('access')
                                                   == 'public')
        assert row['agreement_class'] in ('open', 'restricted', None)
        assert (row['agreement_class'] is None) == (row['agreement'] is None)


def test_owner_filter_matches_client_side(client, all_rows):
    owner = Counter(row['owner'] for row in all_rows
                    if row['owner']).most_common()[-1][0]
    rows = client.get_databases(owner=owner)
    assert {row['id'] for row in rows} == {
        row['id'] for row in all_rows if row['owner'] == owner}


def test_agreement_list_is_or(client, all_rows):
    agreements = sorted({row['agreement'] for row in all_rows
                         if row['agreement']})[:2]
    rows = client.get_databases(agreement=agreements)
    assert {row['id'] for row in rows} == {
        row['id'] for row in all_rows if row['agreement'] in agreements}


def test_none_matches_missing_agreement(client, all_rows):
    rows = client.get_databases(agreement='none')
    assert {row['id'] for row in rows} == {
        row['id'] for row in all_rows if not row['agreement']}


def test_filters_across_are_and(client, all_rows):
    rows = client.get_databases(visibility='public', agreement='open')
    assert {row['id'] for row in rows} == {
        row['id'] for row in all_rows
        if row['visibility'] == 'public' and row['agreement'] == 'open'}


def test_visibility_upper_case_and_dataframe(client, all_rows):
    pytest.importorskip('pandas')
    frame = client.get_databases(visibility='PRIVATE', format='dataframe')
    assert set(frame['visibility']) <= {'private'}
    assert len(frame) == sum(row['visibility'] == 'private'
                             for row in all_rows)
    for field in STATUS_FIELDS:
        assert field in frame.columns


def test_bad_visibility_is_422_on_the_server(all_rows):
    response = requests.get(f'{BASE_URL.rstrip("/")}/databases',
                            params={'visibility': 'bogus'}, timeout=10)
    assert response.status_code == 422


def test_info_carries_status(client, all_rows):
    db_id = all_rows[0]['id']
    info = client.get_database_info(db_id)
    for field in STATUS_FIELDS:
        assert info[field] == all_rows[0][field], field


def test_collections_carry_the_mix(client, all_rows):
    collections = client.list_collections(kind='datasets')['collections']
    by_group: Dict[str, set] = {}
    for row in all_rows:
        group_id = row['id'].split('/')[0]
        by_group.setdefault(group_id, set()).add(row['visibility'])
    for collection in collections:
        assert 'visibilities' in collection
        if collection['group_id'] in by_group:
            assert (set(collection['visibilities'])
                    == by_group[collection['group_id']])


def test_gene_stats_all_echoes_filters(client):
    result = client.get_gene_stats_all('TREM2', visibility='public',
                                       agreement=['open', 'cellxgene'])
    assert result['filters']['visibility'] == ['public']
    assert sorted(result['filters']['agreement']) == ['cellxgene', 'open']
