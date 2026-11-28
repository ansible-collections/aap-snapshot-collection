"""Contracts for migration into independently provisioned PostgreSQL databases."""

import importlib.util
from pathlib import Path
import sys
import types

import pytest

# The unit test job does not install ansible-core, so stand in for the one
# ansible import the filter plugin needs. Matches test_aap_version_filter.py.
if 'ansible.errors' not in sys.modules:
    _ansible = types.ModuleType('ansible')
    _errors = types.ModuleType('ansible.errors')

    class _AnsibleFilterError(Exception):
        pass

    _errors.AnsibleFilterError = _AnsibleFilterError
    _ansible.errors = _errors
    sys.modules['ansible'] = _ansible
    sys.modules['ansible.errors'] = _errors

FilterError = sys.modules['ansible.errors'].AnsibleFilterError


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


@pytest.mark.parametrize('server,client', [('15.7', 'pg_dump (PostgreSQL) 14.12'), ('16.1', 'pg_dump (PostgreSQL) 15.7'), ('15', 'pg_dump (PostgreSQL) 14.12')])
def test_source_requires_compatible_dump_client(pg, server, client):
    with pytest.raises(FilterError, match='dump client'):
        pg.validate_dump_client(server, client)


def test_dump_client_failure_names_both_versions_and_the_override(pg):
    with pytest.raises(FilterError) as excinfo:
        pg.validate_dump_client('16.1', 'pg_dump (PostgreSQL) 15.7')
    message = str(excinfo.value)
    assert '15' in message and '16' in message
    assert 'postgresql_temp_container_image' in message


def test_source_accepts_same_or_newer_dump_client(pg):
    assert pg.validate_dump_client('15.7', 'pg_dump (PostgreSQL) 15.19')
    assert pg.validate_dump_client('15.7', 'pg_dump (PostgreSQL) 16.1')
    assert pg.validate_dump_client('15', 'pg_dump (PostgreSQL) 15.7')


@pytest.mark.parametrize('value', ['', 'not a version', 'pg_dump (PostgreSQL) 9.6'])
def test_unsupported_versions_are_rejected(pg, value):
    with pytest.raises(FilterError, match='supported PostgreSQL version'):
        pg.validate_dump_client('15.7', value)
