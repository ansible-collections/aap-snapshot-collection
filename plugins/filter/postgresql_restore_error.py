# -*- coding: utf-8 -*-
# Copyright: (c) 2026, Red Hat, Inc.
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)

from __future__ import absolute_import, division, print_function

__metaclass__ = type

DOCUMENTATION = r"""
name: postgresql_restore_error
short_description: Build a failure message for a failed pg_restore
version_added: "1.0.0"
description:
  - Builds a message naming the component and including the real pg_restore error output.
positional: _input, component
options:
  _input:
    description: Registered task result containing C(rc), C(stderr) and optionally C(msg).
    type: dict
    required: true
  component:
    description: Name of the component being restored.
    type: str
    required: true
"""

EXAMPLES = r"""
- name: Report restore failure
  ansible.builtin.fail:
    msg: "{{ restore_result | ansible.aap_snapshot.postgresql_restore_error('hub') }}"
"""

RETURN = r"""
_value:
  description: Failure message.
  type: str
"""


def postgresql_restore_error(result, component):
    rc = result.get('rc')
    stderr = (result.get('stderr') or '').strip()
    msg = result.get('msg') or ''
    detail = stderr or msg or 'no output captured'
    return 'pg_restore for component %s failed (rc=%s): %s' % (component, rc, detail)


class FilterModule(object):
    def filters(self):
        return {'postgresql_restore_error': postgresql_restore_error}
