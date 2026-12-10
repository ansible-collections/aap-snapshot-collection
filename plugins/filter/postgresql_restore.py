# Copyright: (c) 2026, Ansible
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
"""Strict classification of pg_restore results."""

from __future__ import absolute_import, division, print_function

__metaclass__ = type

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
    """Return True unless the pg_restore result is clean or fully accounted-for.

    * rc 0 passes unless stderr contains error output.
    * rc 1 passes only if every error is an inherited-partition constraint
      cleanup (DROP CONSTRAINT) and the ``errors ignored on restore: N``
      summary matches the number of such errors.
    * Anything else (other rc, unknown errors, missing/mismatched summary) fails.
    """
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


def postgresql_restore_error(result, component):
    """Build a failure message naming the component and the real restore error."""
    rc = result.get('rc')
    stderr = (result.get('stderr') or '').strip()
    msg = result.get('msg') or ''
    detail = stderr or msg or 'no output captured'
    return 'pg_restore for component %s failed (rc=%s): %s' % (component, rc, detail)


class FilterModule(object):
    def filters(self):
        return {
            'postgresql_restore_failed': postgresql_restore_failed,
            'postgresql_restore_error': postgresql_restore_error,
        }
