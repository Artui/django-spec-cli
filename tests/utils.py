from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

from django_service_specs import Parameter, Parameters, ValidationContext, Validator, call_transport

from django_spec_cli.types.cli_transport import CLI_TRANSPORT

REPO_ROOT = Path(__file__).resolve().parents[1]


def run_python(source: str) -> subprocess.CompletedProcess[str]:
    """``source`` run by a fresh interpreter at the repository root, its output captured."""
    return subprocess.run(
        [sys.executable, "-c", source], cwd=REPO_ROOT, capture_output=True, text=True
    )


def run_project(installed: list[str], body: str) -> subprocess.CompletedProcess[str]:
    """``body`` run by a fresh interpreter with ``installed`` apps and an in-memory database."""
    return run_python(f"""
import django
from django.conf import settings
settings.configure(
    INSTALLED_APPS={installed!r},
    SECRET_KEY="probe",
    DATABASES={{"default": {{"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}}},
)
{body}
""")


class CodedUnderCli(Validator):
    """Declares ``code`` a string, and an integer to a command."""

    def parameters(self, *, call_context: Any = None) -> Parameters:
        cli = call_transport(call_context) == CLI_TRANSPORT
        return Parameters.of(Parameter("code", "integer" if cli else "string"))

    def validate(self, arguments: Any, context: ValidationContext) -> dict[str, Any]:
        return dict(arguments)
