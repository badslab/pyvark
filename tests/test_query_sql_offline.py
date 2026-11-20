"""Offline tests for the user SQL methods after anthive REST API 2.49.0:
``execute_sql`` (``POST /databases/{db_id}/query/sql``) and
``analytics_query`` (``POST /databases/{db_id}/analytics/query``).
HTTP is mocked with the recorder from ``test_library_offline``.

Run with::

    uv run --with pytest --with requests --with pandas --no-project \\
        python -m pytest tests/test_query_sql_offline.py -v
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import vark  # noqa: E402
from vark import AnthiveAPIError, QueryTruncatedWarning  # noqa: E402
from test_library_offline import (  # noqa: E402,F401  (fixtures)
    BASE,
    client,
    http,
    make_response,
)

DB_ID = 'AL1/CBL'
SQL_URL = f'{BASE}/databases/{DB_ID}/query/sql'
ANALYTICS_URL = f'{BASE}/databases/{DB_ID}/analytics/query'


def sql_answer(truncated=False, n_rows=2, **extra):
    body = {'query': 'SELECT cell_name, n_genes FROM obsnum',
            'n_rows': n_rows, 'n_columns': 2,
            'columns': ['cell_name', 'n_genes'],
            'dtypes': {'cell_name': 'object', 'n_genes': 'int64'},
            'data': [['c1', 10], ['c2', 20]][:n_rows]}
    if truncated is not None:
        body['truncated'] = truncated
    body.update(extra)
    return body


# ── execute_sql: truncated ──────────────────────────────────────────────


def test_execute_sql_sends_query_and_limit(client, http):
    http.queue(make_response(200, sql_answer()))
    client.execute_sql(DB_ID, 'SELECT 1', limit=5)
    assert http.last['method'] == 'POST'
    assert http.last['url'] == SQL_URL
    assert http.last['json'] == {'query': 'SELECT 1', 'limit': 5}


def test_execute_sql_dict_keeps_truncated(client, http):
    http.queue(make_response(200, sql_answer(truncated=True)))
    with pytest.warns(QueryTruncatedWarning, match='truncated at 2 rows'):
        result = client.execute_sql(DB_ID, 'SELECT 1')
    assert isinstance(result, dict)
    assert result['truncated'] is True


def test_execute_sql_dataframe_attrs_and_warning(client, http):
    http.queue(make_response(200, sql_answer(truncated=True)))
    with pytest.warns(QueryTruncatedWarning):
        frame = client.execute_sql(DB_ID, 'SELECT 1', format='dataframe')
    assert list(frame.columns) == ['cell_name', 'n_genes']
    assert len(frame) == 2
    assert frame.attrs['truncated'] is True
    assert frame.attrs['n_rows'] == 2


def test_execute_sql_not_truncated_no_warning(client, http):
    http.queue(make_response(200, sql_answer(truncated=False)))
    with warnings.catch_warnings():
        warnings.simplefilter('error', QueryTruncatedWarning)
        frame = client.execute_sql(DB_ID, 'SELECT 1', format='dataframe')
    assert frame.attrs['truncated'] is False


def test_execute_sql_older_server_without_truncated(client, http):
    http.queue(make_response(200, sql_answer(truncated=None)))
    with warnings.catch_warnings():
        warnings.simplefilter('error', QueryTruncatedWarning)
        frame = client.execute_sql(DB_ID, 'SELECT 1', format='dataframe')
    assert frame.attrs['truncated'] is None


# ── execute_sql: errors ─────────────────────────────────────────────────


def test_execute_sql_refused_carries_detail(client, http):
    detail = "Query refused: table 'information_schema.columns' is not allowed"
    http.queue(make_response(400, {'detail': detail}, url=SQL_URL))
    with pytest.raises(AnthiveAPIError) as caught:
        client.execute_sql(DB_ID, 'SELECT * FROM information_schema.columns')
    error = caught.value
    assert isinstance(error, requests.HTTPError)
    assert error.status_code == 400
    assert 'Query refused' in str(error)
    assert error.retry_after is None


def test_execute_sql_429_says_retry(client, http):
    http.queue(make_response(429, {'detail': 'Too many queries running'},
                             headers={'Retry-After': '5'}, url=SQL_URL))
    with pytest.raises(AnthiveAPIError) as caught:
        client.execute_sql(DB_ID, 'SELECT 1')
    error = caught.value
    assert isinstance(error, requests.HTTPError)
    assert error.status_code == 429
    assert error.retry_after == 5.0
    assert 'busy' in str(error)
    assert 'retry after 5 s' in str(error)


def test_execute_sql_429_without_retry_after(client, http):
    http.queue(make_response(429, {}, url=SQL_URL))
    with pytest.raises(AnthiveAPIError) as caught:
        client.execute_sql(DB_ID, 'SELECT 1')
    assert 'retry after a few seconds' in str(caught.value)
    assert caught.value.retry_after is None


def test_execute_sql_408_time_limit(client, http):
    http.queue(make_response(408, {'detail': 'Query timed out'}, url=SQL_URL))
    with pytest.raises(AnthiveAPIError) as caught:
        client.execute_sql(DB_ID, 'SELECT 1')
    assert caught.value.status_code == 408
    assert 'time limit' in str(caught.value)


# ── analytics_query ─────────────────────────────────────────────────────


ANALYTICS_ANSWER = {
    'session_id': 'a' * 32, 'columns': ['cell_name', 'n_genes'],
    'row_count': 500000, 'preview': [['c1', 10]],
    'truncated': True, 'preview_complete': False,
}


def test_analytics_query_dict_has_flags(client, http):
    http.queue(make_response(200, ANALYTICS_ANSWER))
    result = client.analytics_query(DB_ID, 'SELECT 1')
    assert http.last['url'] == ANALYTICS_URL
    assert http.last['json'] == {'sql': 'SELECT 1'}
    assert result['truncated'] is True
    assert result['preview_complete'] is False


def test_analytics_query_dataframe_attrs(client, http):
    http.queue(make_response(200, ANALYTICS_ANSWER))
    frame = client.analytics_query(DB_ID, 'SELECT 1', format='dataframe')
    assert len(frame) == 1
    assert frame.attrs['truncated'] is True
    assert frame.attrs['preview_complete'] is False
    assert frame.attrs['row_count'] == 500000


def test_analytics_query_429_says_retry(client, http):
    http.queue(make_response(429, {'detail': 'session busy'},
                             headers={'Retry-After': '5'},
                             url=ANALYTICS_URL))
    with pytest.raises(AnthiveAPIError) as caught:
        client.analytics_query(DB_ID, 'SELECT 1')
    assert caught.value.retry_after == 5.0
    assert 'retry after 5 s' in str(caught.value)


# ── docs ────────────────────────────────────────────────────────────────


def test_docstrings_point_at_schema_columns():
    for method in (vark.AnthiveClient.execute_sql,
                   vark.AnthiveClient.analytics_query):
        doc = method.__doc__ or ''
        assert 'schema_columns' in doc
        assert 'Query refused' in doc


def test_warning_exported():
    assert issubclass(QueryTruncatedWarning, UserWarning)
    assert 'QueryTruncatedWarning' in vark.__all__
