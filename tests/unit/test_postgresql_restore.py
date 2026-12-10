"""Unit tests for the strict pg_restore result classifier."""

import importlib.util
from pathlib import Path

import pytest


def _load(name):
    path = Path(__file__).parents[2] / 'plugins/filter' / (name + '.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_failed = _load('postgresql_restore_failed')
_error = _load('postgresql_restore_error')


def _drop(table='job', constraint='job_fk', relation=None):
    relation = relation or table
    return (
        'pg_restore: while PROCESSING TOC:\n'
        'pg_restore: from TOC entry 1; 1259 1 CONSTRAINT x y\n'
        'pg_restore: error: could not execute query: ERROR:  cannot drop inherited '
        'constraint "%s" of relation "%s"\n'
        'Command was: ALTER TABLE ONLY public.%s DROP CONSTRAINT %s;\n' % (constraint, table, relation, constraint)
    )


def _summary(n):
    return 'pg_restore: warning: errors ignored on restore: %d\n' % n


@pytest.mark.parametrize('rc,stderr,failed', [
    # rc 0
    (0, '', False),
    (0, None, False),
    (0, 'pg_restore: warning: something harmless\n', False),
    (0, 'pg_restore: error: could not execute query: ERROR: boom\n', True),
    # rc 1, documented inherited-partition exception
    (1, _drop() + _summary(1), False),
    (1, _drop() + _drop('t2', 'c2') + _summary(2), False),
    (1, _drop('My Table', 'x', relation='"My Table"') + _summary(1), False),
    # rc 1, summary does not account for the errors
    (1, _drop() + _summary(2), True),
    (1, _drop(), True),
    (1, _drop() + _drop() + _summary(1), True),
    (1, '', True),
    (1, _summary(1), True),
    # rc 1, real errors
    (1, _drop() + 'pg_restore: error: could not execute query: ERROR:  permission denied for schema public\n' + _summary(2), True),
    (1, 'pg_restore: error: could not execute query: ERROR:  role "awx" does not exist\n' + _summary(1), True),
    (1, 'pg_restore: error: could not execute query: ERROR:  extension "hstore" is not available\n' + _summary(1), True),
    (1, 'pg_restore: error: COPY failed for table "x": ERROR:  bad data\n' + _summary(1), True),
    (1, _drop('a', 'b', relation='other') + _summary(1), True),
    (1, 'pg_restore: error: connection to server failed: FATAL:  password authentication failed\n', True),
    # other return codes
    (2, '', True),
    (None, '', True),
    (-9, '', True),
])
def test_classifier(rc, stderr, failed):
    assert _failed.postgresql_restore_failed({'rc': rc, 'stderr': stderr}) is failed


def test_error_message_names_component_and_stderr():
    msg = _error.postgresql_restore_error({'rc': 1, 'stderr': 'ERROR: extension "hstore" missing\n'}, 'hub')
    assert 'hub' in msg and 'extension "hstore" missing' in msg and 'rc=1' in msg


def test_error_message_falls_back_to_msg():
    assert 'timed out' in _error.postgresql_restore_error({'rc': None, 'msg': 'timed out'}, 'eda')


def test_filter_modules_register_filters():
    assert set(_failed.FilterModule().filters()) == {'postgresql_restore_failed'}
    assert set(_error.FilterModule().filters()) == {'postgresql_restore_error'}
