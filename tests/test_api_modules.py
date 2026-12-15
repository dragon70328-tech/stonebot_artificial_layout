"""Compatibility checks for the ``http_api`` models/auth module split."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import src.api_auth as api_auth
import src.api_models as api_models
import src.http_api as http_api

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_http_api_keeps_legacy_request_model_reexports():
    for name in (
        "AdminOperationRequest",
        "ConfirmationRequest",
        "ConversationCreateRequest",
        "ConversationMessageRequest",
        "CorrectionRequest",
        "JobCreateRequest",
        "ModelRollbackRequest",
        "ReviewRequest",
        "TextureGenerationRequest",
    ):
        assert getattr(http_api, name) is getattr(api_models, name)


def test_http_api_keeps_legacy_auth_reexports():
    for name in (
        "TenantAuth",
        "get_authenticated_tenant",
        "load_tenant_api_keys",
        "_ensure_tenant_match",
        "_normalize_credential",
        "_require_role",
    ):
        assert getattr(http_api, name) is getattr(api_auth, name)


def test_new_api_modules_can_be_imported_before_http_api():
    code = (
        "import src.api_models; "
        "import src.api_auth; "
        "import src.http_api; "
        "assert src.http_api.JobCreateRequest "
        "is src.api_models.JobCreateRequest; "
        "assert src.http_api.TenantAuth is src.api_auth.TenantAuth"
    )
    completed = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert completed.returncode == 0, completed.stderr
