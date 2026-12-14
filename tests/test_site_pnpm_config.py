"""Keep the site's pnpm settings where every pnpm version reads them.

pnpm 11+ ignores the ``pnpm`` field of package.json. Dependabot regenerated
site/pnpm-lock.yaml with such a pnpm for #806, dropped the ``overrides:``
block, and CI's ``pnpm install --frozen-lockfile`` (pnpm 10) then failed with
ERR_PNPM_LOCKFILE_CONFIG_MISMATCH (#807). site/pnpm-workspace.yaml is read by
pnpm 10, 11 and 12 alike, so the settings live only there, and the lockfile
must record the same overrides.
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

SITE = Path(__file__).resolve().parents[1] / "site"


def _workspace() -> dict:
    return yaml.safe_load((SITE / "pnpm-workspace.yaml").read_text()) or {}


def test_site_package_json_has_no_pnpm_field():
    pkg = json.loads((SITE / "package.json").read_text())
    assert "pnpm" not in pkg, (
        "move pnpm settings to site/pnpm-workspace.yaml; pnpm 11+ ignores "
        "package.json's pnpm field (#807)"
    )


def test_lockfile_overrides_match_workspace_overrides():
    lock = yaml.safe_load((SITE / "pnpm-lock.yaml").read_text())
    assert lock.get("overrides", {}) == _workspace().get("overrides", {}), (
        "regenerate site/pnpm-lock.yaml with `pnpm --dir site install --lockfile-only`"
    )
