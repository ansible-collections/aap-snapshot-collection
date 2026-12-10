# -*- coding: utf-8 -*-
# Copyright: (c) 2026, Red Hat, Inc.
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)

from __future__ import absolute_import, division, print_function

__metaclass__ = type

DOCUMENTATION = r"""
name: postgresql_restore_failed
short_description: Strictly classify a pg_restore result as failed or not
version_added: "1.0.0"
description:
  - Returns V(true) unless the registered pg_restore result is clean or fully accounted for.
  - Return code 0 passes unless stderr contains error output.
  - Return code 1 passes only when every error is an inherited-partition
    C(cannot drop inherited constraint) cleanup and the
    C(errors ignored on restore N) summary matches the number of such errors.
  - Anything else fails.
positional: _input
options:
  _input:
    description: Registered task result containing C(rc) and C(stderr).
    type: dict
    required: true
"""

EXAMPLES = r"""
- name: Fail on any unexpected pg_restore error
  ansible.builtin.command: pg_restore --clean -d app dump.pgc
  register: restore_result
  failed_when: restore_result | ansible.aap_snapshot.postgresql_restore_failed
"""

RETURN = r"""
_value:
  description: V(true) if the restore should be treated as failed.
  type: bool
"""

import re

_IDENT = r'(?:"(?:[^"\n]|"")+"|[a-zA-Z_][a-zA-Z_0-9$]*)'
_ERROR_WORD = re.compile(r'(?i)\b(?:error|fatal|panic)\b')
_INHERITED_DROP = re.compile(
    r'pg_restore: error: could not execute query: ERROR:\s+cannot drop inherited constraint '
    r'"(?P<constraint>[^"\n]+)" of relation "(?P<table>[^"\n]+)"\s*\n'
    r'Command was: ALTER TABLE (?:IF EXISTS )?ONLY '
    r'(?P<schema>' + _IDENT + r')\.(?P<relation>' + _IDENT + r')\s+'
    r'DROP CONSTRAINT (?:IF EXISTS )?(?P<key>' + _IDENT + r');\s*\n?'
)
_TOC_CONTEXT = re.compile(r'^pg_restore: (?:while PROCESSING TOC:|from TOC entry [^\n]*)\n?', re.M)
_SUMMARY = re.compile(r'^pg_restore: warning: errors ignored on restore: (\d+)\s*$', re.M)


def _identifier(value):
    return value[1:-1].replace('""', '"') if value.startswith('"') else value


def postgresql_restore_failed(result):
    rc = result.get('rc')
    stderr = result.get('stderr') or ''
    if rc == 0:
        return bool(_ERROR_WORD.search(stderr))
    if rc != 1:
        return True

    count = 0

    def consume(match):
        nonlocal count
        if (_identifier(match['relation']) != match['table']
                or _identifier(match['key']) != match['constraint']):
            return match[0]
        count += 1
        return ''

    remaining = _INHERITED_DROP.sub(consume, stderr)
    remaining = _TOC_CONTEXT.sub('', remaining)
    summaries = _SUMMARY.findall(remaining)
    remaining = _SUMMARY.sub('', remaining)
    return not (count > 0 and summaries == [str(count)] and not remaining.strip())


class FilterModule(object):
    def filters(self):
        return {'postgresql_restore_failed': postgresql_restore_failed}
