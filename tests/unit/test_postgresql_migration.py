"""Contracts for migration into independently provisioned PostgreSQL databases."""

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture(scope='module')
def pg():
    path = Path(__file__).parents[2] / 'plugins/filter/postgresql_migration.py'
    assert path.exists(), 'PostgreSQL migration helpers have not been implemented'
    spec = importlib.util.spec_from_file_location('postgresql_migration', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


KNOWN = '''pg_restore: while PROCESSING TOC:
pg_restore: from TOC entry 10; 2606 123 CONSTRAINT child child_pkey source
pg_restore: error: could not execute query: ERROR:  cannot drop inherited constraint "child_pkey" of relation "child"
Command was: ALTER TABLE ONLY public.child DROP CONSTRAINT IF EXISTS child_pkey;
pg_restore: warning: errors ignored on restore: 1
'''


@pytest.mark.parametrize(
    'rc,stderr,failed',
    [
        (0, '', False),
        (1, KNOWN, False),
        (2, KNOWN, True),
        (1, '', True),
        (1, 'pg_restore: error: connection to server failed: FATAL: password authentication failed', True),
        (1, 'pg_restore: error: could not execute query: ERROR: permission denied for table foo', True),
        (1, 'pg_restore: error: could not execute query: ERROR: role "source" does not exist', True),
        (1, 'pg_restore: error: COPY failed for table foo: ERROR: invalid input syntax', True),
        (0, 'pg_restore: error: bad SQL', True),
        (1, KNOWN.replace('DROP CONSTRAINT IF EXISTS child_pkey', 'ADD CONSTRAINT child_pkey'), True),
        (1, KNOWN.replace('child_pkey;', 'other_key;'), True),
        (1, KNOWN.replace('public.child DROP', 'public.other DROP'), True),
        (1, KNOWN + 'pg_restore: error: unexpected EOF', True),
        (1, KNOWN.replace('restore: 1', 'restore: 2'), True),
    ],
)
def test_only_identified_inherited_constraint_cleanup_can_be_ignored(pg, rc, stderr, failed):
    assert pg.restore_failed({'rc': rc, 'stderr': stderr}) is failed


def test_real_pg15_partition_drop_uses_if_exists_before_only(pg):
    stderr = KNOWN.replace('ALTER TABLE ONLY', 'ALTER TABLE IF EXISTS ONLY')
    assert not pg.restore_failed({'rc': 1, 'stderr': stderr})
