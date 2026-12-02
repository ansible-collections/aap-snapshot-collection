# -*- coding: utf-8 -*-
# Copyright: (c) 2026, Red Hat, Inc.
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""Connection and archive validation for PostgreSQL logical migrations.

These filters deliberately never include credentials or raw SQL in errors.

Filters in this module are documented by adjacent sidecar YAML files named
after each filter, because a single DOCUMENTATION block can only declare one
plugin name.
"""

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import re

from ansible.errors import AnsibleFilterError

_IDENT = r'(?:"(?:[^"\n]|"")+"|[a-zA-Z_][a-zA-Z_0-9$]*)'


def _identifier(value):
    return value[1:-1].replace('""', '"') if value.startswith('"') else value


def restore_failed(result):
    """Accept only fully accounted-for inherited-constraint cleanup errors."""
    rc = result.get('rc')
    stderr = result.get('stderr') or ''
    if rc == 0:
        return bool(re.search(r'(?i)\b(?:error|fatal|panic)\b', stderr))
    if rc != 1:
        return True
    error = re.compile(
        r'pg_restore: error: could not execute query: ERROR:\s+cannot drop inherited constraint "(?P<constraint>[^"\n]+)" '
        r'of relation "(?P<table>[^"\n]+)"\s*\nCommand was: ALTER TABLE (?:IF EXISTS )?ONLY '
        r'(?P<schema>' + _IDENT + r')\.(?P<relation>' + _IDENT + r')\s+DROP CONSTRAINT (?:IF EXISTS )?(?P<key>' + _IDENT + r');\s*\n?',
    )
    count = 0

    def consume(match):
        nonlocal count
        if _identifier(match['relation']) != match['table'] or _identifier(match['key']) != match['constraint']:
            return match[0]
        count += 1
        return ''

    remaining = error.sub(consume, stderr)
    remaining = re.sub(r'^pg_restore: (?:while PROCESSING TOC:|from TOC entry [^\n]*)\n?', '', remaining, flags=re.M)
    summaries = re.findall(r'^pg_restore: warning: errors ignored on restore: (\d+)\s*$', remaining, flags=re.M)
    remaining = re.sub(r'^pg_restore: warning: errors ignored on restore: \d+\s*$', '', remaining, flags=re.M)
    return not (count > 0 and summaries == [str(count)] and not remaining.strip())


def _major(version):
    match = re.search(r'(?:PostgreSQL\)?\s+)?(\d+)(?:\.\d+)?', str(version))
    if not match or int(match[1]) < 10:
        raise AnsibleFilterError('Cannot determine a supported PostgreSQL version (10 or newer required)')
    return int(match[1])


def validate_dump_client(server_version, client_version):
    """Refuse to dump when the client predates the server, naming the remedy."""
    server = _major(server_version)
    client = _major(client_version)
    if client < server:
        raise AnsibleFilterError(
            'PostgreSQL dump client {0} is older than the source server {1}. '
            'pg_dump refuses to dump from a newer server. Override '
            'postgresql_temp_container_image with a client image of version {1} or newer.'.format(client, server)
        )
    return True


class FilterModule:
    def filters(self):
        return {
            'postgresql_restore_failed': restore_failed,
            'postgresql_validate_dump_client': validate_dump_client,
        }
