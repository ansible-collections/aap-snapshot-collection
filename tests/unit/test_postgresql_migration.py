"""Contracts for migration into independently provisioned PostgreSQL databases."""

import base64
import importlib.util
from pathlib import Path
import shlex
import subprocess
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


def test_resolved_status_wins_over_spec_and_other_deployments(pg):
    aap = {
        'metadata': {'name': 'selected', 'uid': 'chosen'},
        'status': {'controllerDatabaseSecret': 'resolved-db'},
        'spec': {'controller': {'postgres_configuration_secret': 'requested-db'}},
    }
    assert pg.resolve_pg_secret(aap, 'controller', []) == 'resolved-db'
    del aap['status']['controllerDatabaseSecret']
    crs = [
        {'metadata': {'ownerReferences': [{'uid': 'other'}]}, 'spec': {'postgres_configuration_secret': 'wrong'}},
        {'metadata': {'ownerReferences': [{'uid': 'chosen'}]}, 'spec': {'postgres_configuration_secret': 'effective-db'}},
    ]
    assert pg.resolve_pg_secret(aap, 'controller', crs) == 'effective-db'
    assert pg.resolve_pg_secret(aap, 'controller', []) == 'requested-db'
    assert pg.resolve_pg_secret({'metadata': {'name': 'selected'}}, 'hub', []) == 'selected-hub-postgres-configuration'


@pytest.mark.parametrize('component,field', [('gateway', 'databaseConfigurationSecret'), ('hub', 'hubDatabaseSecret'), ('eda', 'edaDatabaseSecret')])
def test_each_component_has_its_own_resolved_secret(pg, component, field):
    assert pg.resolve_pg_secret({'status': {field: component + '-external'}}, component, []) == component + '-external'


def test_ambiguous_component_crs_are_rejected(pg):
    aap = {'metadata': {'name': 'selected', 'uid': 'chosen'}}
    crs = [
        {'metadata': {'ownerReferences': [{'uid': 'chosen'}]}, 'spec': {'postgres_configuration_secret': 'one'}},
        {'metadata': {'ownerReferences': [{'uid': 'chosen'}]}, 'spec': {'postgres_configuration_secret': 'two'}},
    ]
    with pytest.raises(FilterError, match='Ambiguous'):
        pg.resolve_pg_secret(aap, 'controller', crs)


def test_password_only_secret_and_tls_without_admin_password(pg):
    data = {
        key: base64.b64encode(value.encode()).decode()
        for key, value in {
            'host': 'db.example',
            'port': '5432',
            'database': 'target-db',
            'username': 'target-user',
            'password': "a'\"$()\\word",
            'sslmode': 'verify-full',
        }.items()
    }
    settings = pg.decode_pg_secret(data)
    assert settings['default']['NAME'] == 'target-db'
    assert settings['default']['USER'] == 'target-user'
    assert settings['default']['OPTIONS'] == {'sslmode': 'verify-full'}
    assert 'postgres_admin_password' not in str(settings)
    del data['host']
    with pytest.raises(FilterError, match='host'):
        pg.decode_pg_secret(data)


@pytest.mark.parametrize('port', ['0', '65536', 'notaport'])
def test_secret_port_must_be_in_range(pg, port):
    data = {key: base64.b64encode(value.encode()).decode() for key, value in {'host': 'db', 'port': port, 'database': 'd', 'username': 'u', 'password': 'p'}.items()}
    with pytest.raises(FilterError, match='port'):
        pg.decode_pg_secret(data)


def test_invalid_sslmode_is_rejected(pg):
    data = {
        key: base64.b64encode(value.encode()).decode()
        for key, value in {'host': 'db', 'port': '5432', 'database': 'd', 'username': 'u', 'password': 'p', 'sslmode': 'bogus'}.items()
    }
    with pytest.raises(FilterError, match='sslmode'):
        pg.decode_pg_secret(data)


def test_tls_options_are_independent_and_reset_between_components(pg):
    assert pg.ssl_environment({'sslmode': 'verify-full', 'sslrootcert': '/root ca.pem'}) == {'PGSSLMODE': 'verify-full', 'PGSSLROOTCERT': '/root ca.pem'}
    assert pg.ssl_environment({'sslcert': '/client.pem'}) == {'PGSSLCERT': '/client.pem'}
    assert pg.ssl_environment({}) == {}


def test_command_preserves_password_and_identifiers_without_shell_execution(pg, tmp_path):
    executable = tmp_path / 'psql'
    executable.write_text('#!/usr/bin/env python3\nimport os,sys,json\nprint(json.dumps([os.environ["PGPASSWORD"], sys.argv[1:]]))\n')
    executable.chmod(0o700)
    settings = {
        'default': {
            'HOST': 'db; echo injected',
            'PORT': '5432',
            'USER': 'other user',
            'NAME': "dbname='source' \\ target",
            'PASSWORD': "'\"$(touch /tmp/unwanted);\\$word",
            'OPTIONS': {},
        }
    }
    command = pg.client_command(settings, [str(executable), '-At', '-c', 'SELECT 1'])
    result = subprocess.run(shlex.split(command), text=True, capture_output=True, check=True)
    import json

    password, argv = json.loads(result.stdout)
    assert password == settings['default']['PASSWORD']
    assert argv == ['--dbname', "dbname='dbname=\\'source\\' \\\\ target'", '-At', '-c', 'SELECT 1']
    assert not Path('/tmp/unwanted').exists()


def test_ca_secret_mounts_are_component_scoped_read_only(pg):
    result = pg.ca_mounts({'hub': {'name': 'aws-ca'}, 'controller': {'name': 'other-ca', 'key': 'bundle.pem'}})
    assert result['volumes'][0]['secret'] == {'secretName': 'aws-ca', 'items': [{'key': 'ca.crt', 'path': 'ca.crt'}]}
    assert result['mounts'][0] == {'name': 'postgres-ca-hub', 'mountPath': '/etc/aap-snapshot-ca/hub', 'readOnly': True}
    assert result['volumes'][1]['secret']['items'][0]['key'] == 'bundle.pem'


@pytest.mark.parametrize('references', [{'hub': {'key': 'ca.crt'}}, {'unknown': {'name': 'ca'}}, {'hub': 'ca'}])
def test_malformed_ca_references_are_rejected(pg, references):
    with pytest.raises(FilterError, match='CA Secret references'):
        pg.ca_mounts(references)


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


def test_rpm_dump_is_an_argv_command_with_independent_tls_environment():
    import yaml

    path = Path(__file__).parents[2] / 'roles/postgresql/tasks/db_export.yml'
    tasks = yaml.safe_load(path.read_text())[0]['block']
    dump = next(task for task in tasks if task['name'] == 'Perform a PostgreSQL dump.')
    assert 'ansible.builtin.command' in dump, 'module dump shell interpolation does not preserve source identifiers'
    assert 'argv' in dump['ansible.builtin.command']
    assert 'PGPASSWORD' in dump['environment']


def test_rpm_dump_does_not_expand_literal_dollar_identifiers():
    import yaml

    task = next(
        task
        for task in yaml.safe_load((Path(__file__).parents[2] / 'roles/postgresql/tasks/db_export.yml').read_text())[0]['block']
        if task['name'] == 'Perform a PostgreSQL dump.'
    )
    from jinja2.nativetypes import NativeEnvironment
    from packaging.version import Version

    environment = NativeEnvironment()
    environment.tests['version'] = lambda actual, expected, operator: Version(actual) >= Version(expected)
    environment.filters['ternary'] = lambda condition, yes, no: yes if condition else no
    option = task['ansible.builtin.command'].get('expand_argument_vars', 'missing')
    assert environment.from_string(option).render(ansible_version={'full': '2.16.0'}, omit='omitted') is False
    assert environment.from_string(option).render(ansible_version={'full': '2.14.0'}, omit='omitted') == 'omitted'
