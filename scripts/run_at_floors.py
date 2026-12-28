from __future__ import annotations

import json
import re
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from importlib.metadata import version
from io import StringIO
from pathlib import Path
from typing import Annotated, Any

import django
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django_service_specs import (
    DataclassPresenter,
    DataclassValidator,
    FieldMarking,
    Parameter,
    Parameters,
    SelectorKind,
    SelectorSpec,
    ServiceSpec,
    SpecRegistry,
    Unrestricted,
)

from django_spec_cli import ExitCode, SpecCommand


@dataclass
class _NewGroup:
    name: str
    number: int


@dataclass
class _GroupRow:
    id: Annotated[int, FieldMarking.handle()]
    name: Annotated[str, FieldMarking.label()]


def _check_the_floors() -> None:
    """Exit unless each dependency is installed at its floor, where ``4.2`` means ``4.2.0``."""
    pyproject = Path(__file__).parents[1] / "pyproject.toml"
    dependencies = tomllib.loads(pyproject.read_text())["project"]["dependencies"]
    above = []
    for entry in dependencies:
        found = re.match(r"([\w.-]+)(?:\[[^\]]*\])?>=([\d.]+)", entry)
        if found is None:
            sys.exit(f"FAILED: no floor to read in {entry!r}")
        name, floor = found[1], found[2]
        installed = version(name)
        print(f"{name} {installed}, declared floor {floor}")
        if re.sub(r"(\.0)+$", "", installed) != re.sub(r"(\.0)+$", "", floor):
            above.append(name)
    if above:
        sys.exit(f"FAILED: not installed at the declared floor: {', '.join(above)}")


def _command() -> SpecCommand:
    group = apps.get_model("auth", "Group")

    def create_group(*, name: str, number: int) -> Any:
        return group.objects.create(name=f"{name}-{number}")

    def list_groups(*, prefix: str = "") -> Any:
        return group.objects.filter(name__startswith=prefix).order_by("name")

    registry = SpecRegistry()
    registry.register(
        "create_group",
        ServiceSpec(
            service=create_group,
            permissions=[Unrestricted()],
            validator=DataclassValidator(_NewGroup),
            presenter=DataclassPresenter(_GroupRow),
        ),
    )
    registry.register(
        "list_groups",
        SelectorSpec(
            kind=SelectorKind.LIST,
            selector=list_groups,
            permissions=[Unrestricted()],
            reads=Parameters.of(Parameter("prefix", "string")),
            presenter=DataclassPresenter(_GroupRow),
        ),
    )
    return type("Command", (SpecCommand,), {"registry": registry})()


def _run(command: SpecCommand, user: Any, *argv: str) -> list[dict[str, Any]]:
    """Run one subcommand as ``user``, and return the JSON Lines it wrote."""
    stdout = StringIO()
    call_command(command, *argv, "--as-user", str(user.pk), "--json", stdout=stdout)
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


def _serve() -> None:
    call_command("migrate", verbosity=0)
    user = get_user_model().objects.create(username="floor")
    groups = apps.get_model("auth", "Group").objects
    command = _command()

    written = _run(command, user, "create-group", "--name", "editors", "--number", "1")
    row = groups.get()
    assert row.name == "editors-1", row.name
    assert written == [{"id": row.pk, "name": "editors-1"}], written
    print("RAN a command that writes:", written)

    read = _run(command, user, "list-groups", "--prefix", "edit")
    assert read == [{"id": row.pk, "name": "editors-1"}], read
    print("RAN a command that reads:", read)

    try:
        _run(command, user, "create-group", "--name", "writers", "--number", "two")
    except CommandError as error:
        assert error.returncode == ExitCode.INVALID_ARGUMENTS, (error.returncode, str(error))
        assert "number" in str(error), str(error)
        assert groups.count() == 1, list(groups.values_list("name", flat=True))
        print(f"REFUSED invalid input with exit code {error.returncode}: {error}")
    else:
        sys.exit("FAILED: invalid input was not refused")


def main() -> None:
    _check_the_floors()
    with tempfile.TemporaryDirectory() as directory:
        database = {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": str(Path(directory) / "floor.sqlite3"),
        }
        settings.configure(
            SECRET_KEY="x",
            INSTALLED_APPS=[
                "django.contrib.contenttypes",
                "django.contrib.auth",
                "django_spec_cli",
            ],
            DATABASES={"default": database},
        )
        django.setup()
        _serve()


if __name__ == "__main__":
    main()
