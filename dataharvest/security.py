"""Secure credential resolution without storing secrets in code, databases, or logs."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class CredentialSecurityError(RuntimeError):
    """Raised when credentials are missing, malformed, or stored insecurely."""


@dataclass(frozen=True, slots=True)
class LoadedGoogleCredentials:
    """Validated Google service-account metadata (never prints private key in repr)."""

    source: str
    client_email: str
    project_id: str
    info: dict[str, Any]

    def __repr__(self) -> str:
        return (
            f"LoadedGoogleCredentials(source={self.source!r}, "
            f"client_email={self.client_email!r}, project_id={self.project_id!r})"
        )


def resolve_google_credentials(
    env_var: str = "DATAHARVEST_SHEETS_CREDENTIALS_PATH",
    fallback_env_var: str = "GOOGLE_APPLICATION_CREDENTIALS",
    json_env_var: str = "DATAHARVEST_SHEETS_CREDENTIALS_JSON",
    workspace_root: Path | None = None,
    explicit_path: str | Path | None = None,
) -> LoadedGoogleCredentials:
    """Resolve Google service-account credentials from an explicit key path or environment variables.

    Rejects credential files placed inside tracked workspace directories unless
    covered by ignore rules or stored outside the repository.
    """
    if explicit_path:
        cred_path = Path(explicit_path).expanduser().resolve()
        if not cred_path.exists() or not cred_path.is_file():
            raise CredentialSecurityError(f"Configured credential file does not exist: {cred_path}")
        if workspace_root is not None:
            ws = workspace_root.resolve()
            if ws in cred_path.parents and not _is_gitignored_name(cred_path.name):
                raise CredentialSecurityError(
                    f"Refusing to load credential file {cred_path.name} inside workspace without secret naming pattern."
                )
        try:
            parsed = json.loads(cred_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CredentialSecurityError(f"Credential file {cred_path} is not valid JSON") from exc
        return _validate_service_account_dict(parsed, source=f"file:{cred_path.name}")

    inline_json = os.environ.get(json_env_var)
    if inline_json:
        try:
            parsed = json.loads(inline_json)
        except json.JSONDecodeError as exc:
            raise CredentialSecurityError(f"Invalid JSON in {json_env_var}") from exc
        return _validate_service_account_dict(parsed, source=f"env:{json_env_var}")

    raw_path = os.environ.get(env_var) or os.environ.get(fallback_env_var)
    if not raw_path:
        raise CredentialSecurityError(
            f"No Google Sheets credentials configured. Select a Service Account JSON key file or set "
            f"{env_var}, {fallback_env_var}, or {json_env_var}."
        )

    cred_path = Path(raw_path).expanduser().resolve()
    if not cred_path.exists() or not cred_path.is_file():
        raise CredentialSecurityError(f"Credential file does not exist: {cred_path}")

    if workspace_root is not None:
        ws = workspace_root.resolve()
        if ws in cred_path.parents and not _is_gitignored_name(cred_path.name):
            raise CredentialSecurityError(
                f"Refusing to load credential file {cred_path.name} inside workspace without secret naming pattern."
            )

    try:
        parsed = json.loads(cred_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CredentialSecurityError(f"Credential file {cred_path} is not valid JSON") from exc

    return _validate_service_account_dict(parsed, source=f"file:{cred_path.name}")


def has_configured_google_credentials(
    env_var: str = "DATAHARVEST_SHEETS_CREDENTIALS_PATH",
    fallback_env_var: str = "GOOGLE_APPLICATION_CREDENTIALS",
    json_env_var: str = "DATAHARVEST_SHEETS_CREDENTIALS_JSON",
    explicit_path: str | Path | None = None,
) -> bool:
    """Return True if Google Sheets credentials are present and valid."""
    try:
        resolve_google_credentials(
            env_var=env_var,
            fallback_env_var=fallback_env_var,
            json_env_var=json_env_var,
            explicit_path=explicit_path,
        )
        return True
    except CredentialSecurityError:
        return False


def _is_gitignored_name(filename: str) -> bool:
    lower = filename.lower()
    return any(token in lower for token in ("credentials", "service_account", "secret"))


def _validate_service_account_dict(data: Any, source: str) -> LoadedGoogleCredentials:
    if not isinstance(data, dict):
        raise CredentialSecurityError("Google credentials payload must be a JSON object.")
    required_keys = {"type", "client_email", "private_key", "token_uri"}
    missing = required_keys - set(data.keys())
    if missing:
        raise CredentialSecurityError(f"Credentials missing required fields: {sorted(missing)}")
    if data.get("type") != "service_account":
        raise CredentialSecurityError(f"Unsupported credential type: {data.get('type')!r} (expected 'service_account')")
    return LoadedGoogleCredentials(
        source=source,
        client_email=str(data["client_email"]),
        project_id=str(data.get("project_id", "unknown")),
        info=data,
    )
