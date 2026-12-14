"""Regression tests for SSH private key handling in artifact import transfers."""

from pathlib import Path

import yaml


_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_DB_TRANSFER_TASKS_PATH = _REPOSITORY_ROOT / "roles/artifact/tasks/transfer.yml"
_HUB_TRANSFER_TASKS_PATH = _REPOSITORY_ROOT / "roles/artifact/tasks/transfer_hub_content.yml"

# The rsync transfers run with delegate_to: localhost, which drops the target
# host's connection settings (including ansible_ssh_private_key_file) from the
# synchronize action plugin's play context. The key must be passed explicitly,
# with default(omit) so password and ssh-agent setups are unaffected.
# See https://github.com/ansible-collections/aap-snapshot-collection/issues/176
_EXPECTED_PRIVATE_KEY = "{{ ansible_ssh_private_key_file | default(omit) }}"

_DB_TRANSFER_TASK_NAME = "Transfer {{ _transfer_component_name }} database dump from control node (remote)"
_HUB_TRANSFER_TASK_NAME = "Transfer hub content tarball from control node (remote)"


def _iter_tasks(tasks):
    for task in tasks:
        yield task
        for section in ("block", "rescue", "always"):
            yield from _iter_tasks(task.get(section, []))


def _find_synchronize_task(tasks_path, task_name):
    tasks = yaml.safe_load(tasks_path.read_text())
    task = next(task for task in _iter_tasks(tasks) if task.get("name") == task_name)
    return task["ansible.posix.synchronize"]


def test_database_dump_transfer_passes_ssh_private_key():
    synchronize = _find_synchronize_task(_DB_TRANSFER_TASKS_PATH, _DB_TRANSFER_TASK_NAME)
    assert synchronize["private_key"] == _EXPECTED_PRIVATE_KEY


def test_hub_content_transfer_passes_ssh_private_key():
    synchronize = _find_synchronize_task(_HUB_TRANSFER_TASKS_PATH, _HUB_TRANSFER_TASK_NAME)
    assert synchronize["private_key"] == _EXPECTED_PRIVATE_KEY
