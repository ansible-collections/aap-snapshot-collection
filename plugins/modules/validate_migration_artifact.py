#!/usr/bin/python
# -*- coding: utf-8 -*-
# Copyright: (c) 2026, Red Hat, Inc.
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)

from __future__ import absolute_import, division, print_function

__metaclass__ = type

DOCUMENTATION = r"""
---
module: validate_migration_artifact
author: Red Hat (@RedHatOfficial)
short_description: Validate an AAP migration artifact
description:
  - Validates the structure and integrity of an AAP migration artifact.
  - Checks manifest schema, required files, component data, checksums,
    and optionally validates AAP version compatibility with a target.
  - Returns a human-readable validation report.
version_added: "1.0.0"

options:
  artifact_dir:
    description:
      - Path to the extracted artifact directory.
    required: true
    type: str
  supported_schema_versions:
    description:
      - List of schema versions this collection supports.
    type: list
    elements: str
    default: ["1.0", "1.1"]
  target_aap_version:
    description:
      - If set, validates that the artifact's AAP version (X.Y) matches this value.
      - Use for import-side validation to prevent cross-version migration.
    type: str
"""

EXAMPLES = r"""
- name: Validate an extracted artifact
  ansible.aap_snapshot.validate_migration_artifact:
    artifact_dir: /tmp/artifact
  register: validation

- name: Print validation report
  ansible.builtin.debug:
    msg: "{{ validation.report }}"

- name: Validate with version check for import
  ansible.aap_snapshot.validate_migration_artifact:
    artifact_dir: /tmp/artifact
    target_aap_version: "2.6"
"""

RETURN = r"""
valid:
  description: Whether the artifact passed all validation checks.
  returned: always
  type: bool
manifest:
  description: Parsed manifest content.
  returned: when manifest.yml is valid
  type: dict
report:
  description: Human-readable validation report.
  returned: always
  type: str
errors:
  description: List of validation error messages. Empty if valid.
  returned: always
  type: list
  elements: str
warnings:
  description: Non-fatal artifact warnings, including Hub content skipped during export.
  returned: always
  type: list
  elements: str
"""

import hashlib
import os
import re
import traceback

YAML_IMP_ERR = None
try:
    import yaml

    HAS_YAML = True
except ImportError:
    HAS_YAML = False
    YAML_IMP_ERR = traceback.format_exc()

from ansible.module_utils.basic import AnsibleModule, missing_required_lib


def _check_file_exists(artifact_dir, filename):
    path = os.path.join(artifact_dir, filename)
    return os.path.isfile(path), path


def _is_safe_artifact_filename(filename):
    return (
        isinstance(filename, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", filename) is not None
        and os.path.basename(filename) == filename
        and "/" not in filename
        and "\\" not in filename
    )


def _validate_checksums(artifact_dir):
    checksum_file = os.path.join(artifact_dir, "sha256sum.txt")
    failures = []

    with open(checksum_file, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            parts = line.split("  ", 1)
            if len(parts) != 2:
                failures.append(f"Malformed checksum line: {line}")
                continue

            expected_hash, filepath = parts
            full_path = os.path.join(artifact_dir, filepath)

            if not os.path.realpath(full_path).startswith(os.path.realpath(artifact_dir) + os.sep):
                failures.append(f"Path traversal detected in checksum file: {filepath}")
                continue

            if not os.path.isfile(full_path):
                failures.append(f"File listed in checksums not found: {filepath}")
                continue

            sha256 = hashlib.sha256()
            with open(full_path, "rb") as bf:
                for chunk in iter(lambda: bf.read(65536), b""):
                    sha256.update(chunk)

            actual_hash = sha256.hexdigest()
            if actual_hash != expected_hash:
                failures.append(f"Checksum mismatch for {filepath}: " f"expected {expected_hash[:16]}..., got {actual_hash[:16]}...")

    return failures


def _validate_source_aap_cr(artifact_dir, source_topology):
    if source_topology != "operator":
        return []

    failures = []
    cr_path = os.path.join(artifact_dir, "aap_cr.yml")
    if not os.path.isfile(cr_path):
        return ["OCP-source artifact is missing aap_cr.yml"]

    try:
        with open(cr_path, "r") as f:
            cr_definition = yaml.safe_load(f)
    except yaml.YAMLError as e:
        failures.append(f"aap_cr.yml contains invalid YAML: {e}")
        cr_definition = None

    if not isinstance(cr_definition, dict):
        failures.append("aap_cr.yml must contain a YAML mapping")
    else:
        for field in ("apiVersion", "kind", "metadata", "spec"):
            if field not in cr_definition:
                failures.append(f"aap_cr.yml is missing required field '{field}'")

    checksum_path = os.path.join(artifact_dir, "sha256sum.txt")
    if not os.path.isfile(checksum_path):
        failures.append("OCP-source artifact is missing the aap_cr.yml checksum")
    else:
        with open(checksum_path, "r") as f:
            checksum_entries = {line.strip().split("  ", 1)[1] for line in f if "  " in line.strip()}
        if "aap_cr.yml" not in checksum_entries:
            failures.append("aap_cr.yml is not listed in sha256sum.txt")

    return failures


def _validate_hub_content_metadata(component):
    """Validate optional Hub content skip metadata while preserving old artifacts."""
    if component.get("name") != "hub":
        return [], []

    errors = []
    warnings = []
    has_content_data = component.get("has_content_data", False)
    skipped = component.get("content_export_skipped", False)
    skip_reason = component.get("content_export_skip_reason")

    if "has_content_data" in component and not isinstance(has_content_data, bool):
        errors.append("Hub has_content_data must be a boolean")
        has_content_data = False

    if "content_export_skipped" in component and not isinstance(skipped, bool):
        errors.append("Hub content_export_skipped must be a boolean")
        skipped = False

    if skipped:
        if has_content_data:
            errors.append("Hub content is marked skipped but has_content_data is true")
        if not isinstance(skip_reason, str) or not skip_reason.strip():
            errors.append("Hub content_export_skip_reason must be a non-empty string when content is skipped")
        elif not has_content_data:
            warnings.append(f"Hub content was skipped during export: {skip_reason.strip()}")
        if "content_filename" in component:
            errors.append("Hub content is marked skipped but content_filename is set")
    elif skip_reason not in (None, ""):
        errors.append("Hub content_export_skip_reason is set but content_export_skipped is not true")

    return errors, warnings


def _build_report(manifest, component_results, hub_content_ok, checksum_ok, secrets_ok, errors, warnings=None):
    warnings = warnings or []
    lines = [
        "",
        "=" * 63,
        "  AAP Migration Artifact Validation Report",
        "=" * 63,
        f"  Schema Version:    {manifest.get('schema_version', 'unknown')}",
        f"  AAP Version:       {manifest.get('aap_version', '?')}.{manifest.get('aap_version_patch', '0')}",
        f"  Source Topology:   {manifest.get('source_topology', 'unknown')}",
        f"  Exported By:       {manifest.get('exported_by', 'unknown')}",
        f"  Export Timestamp:  {manifest.get('export_timestamp', 'unknown')}",
        "-" * 63,
        "  Components:",
    ]

    for comp in manifest.get("components", []):
        name = comp.get("name", "?")
        version = comp.get("version", "?")
        db_name = comp.get("database_name", "?")
        dump_status = "OK" if component_results.get(name, False) else "MISSING"
        entry = f"    - {name:<16} v{version:<12} {db_name}  [dump: {dump_status}]"

        if comp.get("has_content_data", False):
            content_status = "OK" if hub_content_ok else "MISSING"
            entry += f" [content: {content_status}]"
        elif name == "hub" and comp.get("content_export_skipped") is True:
            entry += " [content: SKIPPED]"
        elif name == "hub":
            entry += " [content: NOT INCLUDED]"

        lines.append(entry)

    db_info = manifest.get("database", {})
    if not isinstance(db_info, dict):
        db_info = {}
    lines.extend(
        [
            "-" * 63,
            f"  Database:          {db_info.get('type', '?')} (PostgreSQL {db_info.get('postgresql_version', '?')})",
            f"  Checksums:         {'PASS' if checksum_ok else 'FAIL'}",
            f"  Secrets:           {'present' if secrets_ok else 'MISSING'}",
            "=" * 63,
            f"  Result: {'VALID' if not errors else 'INVALID'}",
            "=" * 63,
        ]
    )

    if errors:
        lines.append("")
        lines.append("  Errors:")
        for err in errors:
            lines.append(f"    - {err}")

    if warnings:
        lines.append("")
        lines.append("  Warnings:")
        for warning in warnings:
            lines.append(f"    - {warning}")

    return "\n".join(lines)


def main():
    module = AnsibleModule(
        argument_spec=dict(
            artifact_dir=dict(type="str", required=True),
            supported_schema_versions=dict(type="list", elements="str", default=["1.0", "1.1"]),
            target_aap_version=dict(type="str", default=None),
        ),
        supports_check_mode=True,
    )

    if not HAS_YAML:
        module.fail_json(msg=missing_required_lib("PyYAML"), exception=YAML_IMP_ERR)

    artifact_dir = module.params["artifact_dir"]
    supported_versions = module.params["supported_schema_versions"]
    target_version = module.params["target_aap_version"]

    errors = []
    warnings = []
    manifest = {}
    component_results = {}
    hub_content_ok = False
    checksum_ok = False
    secrets_ok = False

    if not os.path.isdir(artifact_dir):
        module.fail_json(msg=f"Artifact directory does not exist: {artifact_dir}")

    exists, _path = _check_file_exists(artifact_dir, "manifest.yml")
    if not exists:
        errors.append("Artifact is missing manifest.yml")
    else:
        manifest_path = os.path.join(artifact_dir, "manifest.yml")
        try:
            with open(manifest_path, "r") as f:
                manifest = yaml.safe_load(f) or {}
        except yaml.YAMLError as e:
            errors.append(f"manifest.yml contains invalid YAML: {e}")

        if manifest:
            schema = manifest.get("schema_version")
            if schema not in supported_versions:
                errors.append(f"Schema version '{schema}' not supported. " f"Supported: {', '.join(supported_versions)}")

            if target_version:
                artifact_version = manifest.get("aap_version", "")
                if artifact_version != target_version:
                    errors.append(
                        "".join(
                            (
                                f"Artifact from AAP {artifact_version} but target is ",
                                f"AAP {target_version}. Migrate to same version first, ",
                                "then upgrade in place.",
                            )
                        )
                    )

    exists, _path = _check_file_exists(artifact_dir, "secrets.yml")
    if not exists:
        errors.append("Artifact is missing secrets.yml")
    else:
        secrets_ok = True

    exists, _path = _check_file_exists(artifact_dir, "sha256sum.txt")
    if not exists:
        errors.append("Artifact is missing sha256sum.txt")
    else:
        checksum_failures = _validate_checksums(artifact_dir)
        if checksum_failures:
            errors.extend(checksum_failures)
        else:
            checksum_ok = True

    errors.extend(_validate_source_aap_cr(artifact_dir, manifest.get("source_topology")))

    database_metadata = manifest.get("database", {})
    if not isinstance(database_metadata, dict):
        errors.append("Artifact database metadata must be a mapping")

    for comp in manifest.get("components", []):
        name = comp.get("name", "")
        if name == "hub":
            hub_metadata_errors, hub_metadata_warnings = _validate_hub_content_metadata(comp)
            errors.extend(hub_metadata_errors)
            warnings.extend(hub_metadata_warnings)

        dump_path = os.path.join(artifact_dir, name, f"{name}.pgc")

        if not os.path.realpath(dump_path).startswith(os.path.realpath(artifact_dir)):
            errors.append(f"Component name '{name}' would escape artifact directory")
            component_results[name] = False
            continue

        dump_exists = os.path.isfile(dump_path)
        component_results[name] = dump_exists

        if not dump_exists:
            errors.append(f"Component '{name}' listed in manifest but {name}.pgc not found")

        if name == "hub" and comp.get("has_content_data", False):
            content_filename = comp.get("content_filename", "hub_content.tar")
            if not _is_safe_artifact_filename(content_filename):
                errors.append("Hub content filename in manifest must be a simple filename")
                hub_content_ok = False
            else:
                content_path = os.path.join(artifact_dir, "hub", content_filename)
                hub_content_ok = os.path.isfile(content_path)
                if not hub_content_ok:
                    errors.append(f"Hub content data flagged in manifest but {content_filename} not found")

    report = _build_report(manifest, component_results, hub_content_ok, checksum_ok, secrets_ok, errors, warnings)

    result = dict(
        changed=False,
        valid=len(errors) == 0,
        manifest=manifest,
        report=report,
        errors=errors,
        warnings=warnings,
    )

    if errors:
        module.fail_json(msg="Artifact validation failed", **result)
    else:
        module.exit_json(**result)


if __name__ == "__main__":
    main()
