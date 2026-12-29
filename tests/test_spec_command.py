from __future__ import annotations

import functools
import io
import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypedDict

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django.shortcuts import get_object_or_404
from django.test import override_settings
from django_service_specs import (
    DEFAULT_POOL_SEEDS,
    TRANSPORT_KEY,
    ActingFor,
    ContextArguments,
    DataclassPresenter,
    FilePresenter,
    Impersonating,
    Output,
    OutputField,
    Parameter,
    Parameters,
    PermissionCheck,
    PresentationContext,
    Presenter,
    PrincipalUnavailable,
    SelectorKind,
    SelectorSpec,
    ServerArguments,
    ServiceSpec,
    ServiceValidationError,
    SpecRegistry,
    UnguardedReason,
    UnguardedSpec,
    Unrestricted,
    ValidationContext,
    Validator,
    call_transport,
    dispatch,
    present,
)

from django_spec_cli.render.render_json_lines import render_json_lines
from django_spec_cli.report.unguarded_message import unguarded_message
from django_spec_cli.spec_command import SpecCommand
from django_spec_cli.tui.spec_tui import SpecTui
from django_spec_cli.types.cli_transport import CLI_TRANSPORT
from django_spec_cli.types.exit_code import ExitCode
from tests.commands_app.management.commands import notes
from tests.dispatch_app.models import Note
from tests.utils import CodedUnderCli, run_project

pytestmark = pytest.mark.django_db

# --- helpers -------------------------------------------------------------------------------------


def run(*argv: str, command: str | SpecCommand = "notes") -> str:
    """``argv`` through ``call_command``; what the command wrote to stdout."""
    out = io.StringIO()
    call_command(command, *argv, stdout=out, stderr=io.StringIO())
    return out.getvalue()


def refused(*argv: str, command: str | SpecCommand = "notes") -> CommandError:
    with pytest.raises(CommandError) as caught:
        run(*argv, command=command)
    return caught.value


def lines(out: str) -> list[Any]:
    return [json.loads(line) for line in out.splitlines()]


def help_of(capsys: pytest.CaptureFixture[str], *argv: str, command: SpecCommand) -> str:
    """What ``--help`` prints for ``argv``, which argparse writes to ``sys.stdout`` and exits."""
    parser = command.create_parser("manage.py", "notes")
    with pytest.raises(SystemExit):
        parser.parse_args([*argv, "--help"])
    return capsys.readouterr().out


def command_over(registry: SpecRegistry, **attributes: Any) -> SpecCommand:
    """A ``SpecCommand`` over ``registry``, declared as a project declares one."""
    return type("Command", (SpecCommand,), {"registry": registry, **attributes})()


def registry_of(**specs: Any) -> SpecRegistry:
    registry = SpecRegistry()
    for name, spec in specs.items():
        registry.register(name, spec)
    return registry


def open_spec(service: Any) -> ServiceSpec:
    return ServiceSpec(service=service, permissions=[Unrestricted()])


def echo_spec(*parameters: Parameter, **declared: Any) -> ServiceSpec:
    """An open spec whose service returns the arguments it was sent, and nothing from the pool."""
    reads = Parameters.of(*parameters)

    def echo(**pool: Any) -> dict[str, Any]:
        return {name: pool[name] for name in reads.names() if name in pool}

    return ServiceSpec(service=echo, permissions=[Unrestricted()], reads=reads, **declared)


class Filled(TypedDict):
    project: int


def fill_project(**_: Any) -> Filled:
    return {"project": 1}


class Team(TypedDict):
    team_id: int


def provide_team(**_: Any) -> Team:
    return {"team_id": 999}


def team_spec(*, required: bool) -> ServiceSpec:
    """A Validator field ``team_id`` beside a provider typed to fill ``team_id``: a namesake."""

    class TeamValidator(Validator):
        def parameters(self, *, call_context: Any = None) -> Parameters:
            return Parameters.of(Parameter("team_id", "integer", required=required))

        def validate(self, arguments: Any, context: ValidationContext) -> dict[str, Any]:
            return dict(arguments)

    def service(*, team_id: int, data: dict[str, Any]) -> dict[str, Any]:
        return {"service": team_id, "data": data.get("team_id")}

    return ServiceSpec(
        service=service,
        permissions=[Unrestricted()],
        validator=TeamValidator(),
        kwargs=provide_team,
    )


@pytest.fixture
def owner(django_user_model: Any) -> Any:
    return django_user_model.objects.create_user(username="ada")


@pytest.fixture
def other(django_user_model: Any) -> Any:
    return django_user_model.objects.create_user(username="grace")


@pytest.fixture
def note(owner: Any) -> Note:
    return Note.objects.create(owner=owner, title="draft")


# --- declaring -----------------------------------------------------------------------------------


class TestDeclaring:
    def test_a_command_naming_no_registry_is_refused_when_its_parser_is_built(self) -> None:
        with pytest.raises(ImproperlyConfigured, match=r"unguarded_no_registry\.Command") as caught:
            call_command("unguarded_no_registry")
        assert "names no registry" in str(caught.value)

    def test_a_registry_that_is_no_spec_registry_is_refused(self) -> None:
        registry: Any = {"ping": notes.ping_spec}
        command = command_over(registry)
        with pytest.raises(ImproperlyConfigured, match="names no registry"):
            command.create_parser("manage.py", "notes")

    def test_each_entry_is_a_subcommand_with_underscores_shown_as_hyphens(
        self, owner: Any, note: Note
    ) -> None:
        out = run("rename-note", "--as-user", str(owner.pk), "--pk", str(note.pk), "--title", "x")
        assert lines(out) == [{"id": note.pk, "title": "x"}]
        assert "invalid choice: 'rename_note'" in str(
            refused("rename_note", "--as-user", str(owner.pk))
        )

    def test_two_names_that_read_alike_are_refused(self) -> None:
        registry = SpecRegistry()
        registry.register("a_b", notes.ping_spec)
        registry.register("a-b", notes.ping_spec)
        with pytest.raises(ImproperlyConfigured, match="'a_b' and 'a-b'.*'a-b'"):
            command_over(registry).create_parser("manage.py", "notes")

    @pytest.mark.parametrize(
        "name", ["as_user", "json", "table", "settings", "pythonpath", "verbosity", "traceback"]
    )
    def test_a_parameter_on_an_option_the_command_owns_is_refused(self, name: str) -> None:
        command = command_over(registry_of(echo=echo_spec(Parameter(name, "string"))))
        with pytest.raises(ImproperlyConfigured, match="is the command's own"):
            command.create_parser("manage.py", "notes")

    def test_a_spec_declared_by_a_source_is_read_as_the_spec_it_compiles_to(
        self, owner: Any, note: Note
    ) -> None:
        out = run("my-notes", "--as-user", str(owner.pk), "--search", "dra")
        assert lines(out) == [{"id": note.pk, "title": "draft"}]


# --- running -------------------------------------------------------------------------------------


class TestRunning:
    def test_a_write_changes_the_row_and_prints_what_it_presents(
        self, owner: Any, note: Note
    ) -> None:
        out = run(
            "rename-note", "--as-user", str(owner.pk), "--pk", str(note.pk), "--title", "final"
        )
        note.refresh_from_db()
        assert note.title == "final"
        assert lines(out) == [{"id": note.pk, "title": "final"}]

    def test_a_read_prints_one_line_per_row_for_its_principal_only(
        self, owner: Any, other: Any, note: Note
    ) -> None:
        mine = Note.objects.create(owner=owner, title="second")
        Note.objects.create(owner=other, title="theirs")
        out = run("list-notes", "--as-user", str(owner.pk))
        assert lines(out) == [{"id": note.pk, "title": "draft"}, {"id": mine.pk, "title": "second"}]

    def test_a_one_spec_registry_is_one_subcommand(self, owner: Any, note: Note) -> None:
        command = command_over(notes.registry.subset("rename_note"))
        out = run(
            "rename-note",
            "--as-user",
            str(owner.pk),
            "--pk",
            str(note.pk),
            "--title",
            "x",
            command=command,
        )
        assert lines(out) == [{"id": note.pk, "title": "x"}]

    def test_a_boolean_is_a_flag_pair(self, owner: Any) -> None:
        base = ("schedule", "--as-user", str(owner.pk), "--due-at", "2026-10-14T09:30:00Z")
        assert lines(run(*base, "--urgent"))[0]["urgent"] is True
        assert lines(run(*base, "--no-urgent"))[0]["urgent"] is False
        assert lines(run(*base))[0]["urgent"] is False

    def test_an_array_is_a_repeated_option(self, owner: Any) -> None:
        out = run(
            "schedule",
            "--as-user",
            str(owner.pk),
            "--due-at",
            "2026-10-14T09:30:00Z",
            "--tags",
            "a",
            "--tags",
            "b c",
        )
        assert lines(out)[0]["tags"] == ["a", "b c"]

    def test_an_offset_date_time_keeps_its_offset(self, owner: Any) -> None:
        out = run("schedule", "--as-user", str(owner.pk), "--due-at", "2026-10-14T09:30:00+02:00")
        [row] = lines(out)
        assert row["due_at"] == "2026-10-14T09:30:00+02:00"
        assert row["offset"] == "2:00:00"

    def test_argv_dispatches_what_the_same_values_off_a_json_wire_dispatch(
        self, owner: Any
    ) -> None:
        out = run(
            "schedule",
            "--as-user",
            str(owner.pk),
            "--due-at",
            "2026-10-14T09:30:00+02:00",
            "--urgent",
            "--tags",
            "a",
            "--tags",
            "b",
            "--count",
            "3",
            "--json",
        )
        wire = {
            "due_at": "2026-10-14T09:30:00+02:00",
            "urgent": True,
            "tags": ["a", "b"],
            "count": 3,
        }
        result = dispatch(
            notes.schedule_spec, principal=owner, arguments=json.loads(json.dumps(wire))
        )
        expected = io.StringIO()
        render_json_lines([present(notes.schedule_spec, result)], expected)
        assert out == expected.getvalue()

    def test_a_service_returning_a_scalar_prints_its_json(self, owner: Any) -> None:
        assert run("ping", "--as-user", str(owner.pk)) == '"pong"\n'

    def test_a_service_returning_nothing_writes_nothing(self, owner: Any) -> None:
        def archive_all() -> None:
            return None

        command = command_over(registry_of(archive=open_spec(archive_all)))
        assert run("archive", "--as-user", str(owner.pk), command=command) == ""

    def test_an_async_service_is_run_as_dispatch_runs_one(self, owner: Any) -> None:
        async def aping() -> str:
            return "pong"

        command = command_over(registry_of(aping=open_spec(aping)))
        assert run("aping", "--as-user", str(owner.pk), command=command) == '"pong"\n'

    def test_an_error_nothing_maps_is_left_to_propagate(self, owner: Any) -> None:
        def broken() -> None:
            raise RuntimeError("a bug")

        command = command_over(registry_of(broken=open_spec(broken)))
        with pytest.raises(RuntimeError, match="a bug"):
            run("broken", "--as-user", str(owner.pk), command=command)


class TestSeeds:
    def _registry(self) -> SpecRegistry:
        def greet(*, tenant: str) -> str:
            return f"hello {tenant}"

        return registry_of(greet=open_spec(greet))

    def test_the_seeds_a_command_names_resolve_the_services_callables(self, owner: Any) -> None:
        # The HTTP entry points take pool_seeds; a command over the same registry must too.
        seeds = DEFAULT_POOL_SEEDS.extend(tenant=lambda: "acme")
        command = command_over(self._registry(), pool_seeds=seeds)
        assert run("greet", "--as-user", str(owner.pk), command=command) == '"hello acme"\n'

    def test_a_reflected_read_a_seed_fills_is_an_option_only_without_the_seed(
        self, capsys: pytest.CaptureFixture[str], owner: Any
    ) -> None:
        # Under the seeds it would be refused if passed, as dispatch takes no such argument.
        def greet(*, tenant: str) -> str:
            return f"hello {tenant}"

        reads = Parameters.of(Parameter("tenant", "string", required=True, reflected=True))
        spec = ServiceSpec(service=greet, permissions=[Unrestricted()], reads=reads)
        registry = registry_of(greet=spec)
        seeded = command_over(registry, pool_seeds=DEFAULT_POOL_SEEDS.extend(tenant=lambda: "acme"))
        assert "--tenant" not in help_of(capsys, "greet", command=seeded)
        assert run("greet", "--as-user", str(owner.pk), command=seeded) == '"hello acme"\n'
        unseeded = " ".join(help_of(capsys, "greet", command=command_over(registry)).split())
        assert "--tenant STRING (required)" in unseeded

    def test_with_no_seeds_named_a_callable_reading_one_is_refused(self, owner: Any) -> None:
        # The stock seeds are the default, so an unregistered seed is refused before the call.
        with pytest.raises(ImproperlyConfigured, match=r"\['tenant'\], which nothing fills"):
            run("greet", "--as-user", str(owner.pk), command=command_over(self._registry()))


class TestADeclarationTheKernelRefuses:
    """A spec ``check_seeds`` refuses under the command's seeds never reaches dispatch."""

    REFUSAL = (
        "'echo' in manage.py test_spec_command cannot run as declared, and a run of it is refused: "
        "ServiceSpec.kwargs requires the keyword(s) ['project'], declared as optional reads "
        "that nothing else fills, so a call leaving one out fails with the provider's own "
        "TypeError. Declare the read required and drop any default it declares, or give the "
        "keyword a default."
    )

    def _command(self, **attributes: Any) -> SpecCommand:
        def needs_project(*, project: int) -> dict[str, Any]:
            return {"project": project}

        spec = echo_spec(Parameter("project", "integer", required=False), kwargs=needs_project)
        return command_over(registry_of(echo=spec, ping=open_spec(lambda: "pong")), **attributes)

    @pytest.mark.parametrize("sent", [[], ["--project", "3"]], ids=["read-left-out", "read-sent"])
    def test_a_run_of_it_is_refused_with_the_kernel_s_reason(
        self, owner: Any, sent: list[str]
    ) -> None:
        # Sending the read would run; refused anyway, as every run leaving it out crashes.
        with pytest.raises(ImproperlyConfigured) as caught:
            run("echo", "--as-user", str(owner.pk), *sent, command=self._command())
        assert str(caught.value) == self.REFUSAL

    def test_it_is_refused_before_the_user_is_looked_up(self) -> None:
        looked_up: list[str] = []

        def resolve_as_user(self: SpecCommand, value: str) -> Any:
            looked_up.append(value)
            raise PrincipalUnavailable("nobody")

        command = self._command(resolve_as_user=resolve_as_user)
        with pytest.raises(ImproperlyConfigured):
            run("echo", "--as-user", "7", command=command)
        assert looked_up == []

    def test_the_command_s_other_specs_still_run(self, owner: Any) -> None:
        assert run("ping", "--as-user", str(owner.pk), command=self._command()) == '"pong"\n'

    def test_help_and_explain_still_answer(self, capsys: pytest.CaptureFixture[str]) -> None:
        # Asked of the spec run, not where the parser is built, so the listing still works.
        command = self._command()
        parser = command.create_parser("manage.py", "notes")
        with pytest.raises(SystemExit):
            parser.parse_args(["--help"])
        assert "echo" in capsys.readouterr().out
        assert "'echo' in manage.py " in run("--explain", command=command)

    @override_settings(SILENCED_SYSTEM_CHECKS=["django_spec_cli.W004"])
    def test_silencing_the_warning_does_not_let_it_run(self, owner: Any) -> None:
        with pytest.raises(ImproperlyConfigured):
            run("echo", "--as-user", str(owner.pk), "--project", "3", command=self._command())

    @pytest.mark.usefixtures("keep_the_test_connection")
    def test_from_argv_it_propagates_for_a_traceback_and_not_an_exit_code(self, owner: Any) -> None:
        # run_from_argv turns only CommandError into sys.exit; anything else is a traceback, exit 1.
        argv = ["manage.py", "notes", "--skip-checks", "echo", "--as-user", str(owner.pk)]
        with pytest.raises(ImproperlyConfigured, match="cannot run as declared"):
            self._command().run_from_argv(argv)


class TestAbbreviation:
    """A prefix of an option is never read as the option, the command's own or a spec's."""

    @pytest.fixture
    def command(self) -> SpecCommand:
        echo = echo_spec(Parameter("as_user_id", "integer"), Parameter("title", "string"))
        return command_over(registry_of(echo=echo))

    def test_as_user_names_the_principal_and_never_the_parameter(
        self, command: SpecCommand, owner: Any, other: Any
    ) -> None:
        out = run("echo", "--as-user", str(other.pk), "--as-user-id", "7", command=command)
        assert lines(out) == [{"as_user_id": 7}]

    @pytest.mark.parametrize("prefix", ["--as-user-i", "--titl"])
    def test_a_prefix_of_a_spec_option_is_refused(
        self, command: SpecCommand, owner: Any, prefix: str
    ) -> None:
        error = refused("echo", "--as-user", str(owner.pk), prefix, "3", command=command)
        assert f"unrecognized arguments: {prefix} 3" in str(error)

    def test_a_prefix_of_the_command_s_own_option_is_refused(
        self, command: SpecCommand, owner: Any
    ) -> None:
        error = refused("echo", "--as-us", str(owner.pk), command=command)
        assert "the following arguments are required: --as-user" in str(error)

    def test_a_prefix_of_one_of_django_s_options_is_refused(self) -> None:
        # ``--expl`` would be ``--explain``, and ``--verb`` ``--verbosity``.
        assert "unrecognized arguments: --expl" in str(refused("--expl"))


class TestThePrincipal:
    def test_as_user_is_required(self) -> None:
        error = refused("ping")
        assert "the following arguments are required: --as-user" in str(error)

    def test_as_user_before_the_spec_name_says_where_it_goes(self) -> None:
        error = refused("--as-user", "1", "ping")
        assert str(error) == (
            "Error: --as-user goes after the spec name: manage.py notes ping --as-user 1"
        )

    def test_a_subclass_may_look_the_user_up_by_username(self, owner: Any) -> None:
        def resolve_as_user(self: SpecCommand, value: str) -> Any:
            try:
                return get_user_model().objects.get(username=value)
            except get_user_model().DoesNotExist:
                raise PrincipalUnavailable(f"No user {value!r}.") from None

        command = command_over(notes.registry, resolve_as_user=resolve_as_user)
        out = run("list-notes", "--as-user", "ada", command=command)
        assert lines(out) == []
        error = refused("list-notes", "--as-user", "nobody", command=command)
        assert (error.returncode, str(error)) == (5, "No user 'nobody'.")

    def test_a_deactivated_user_a_lookup_returns_is_refused_by_dispatch(self, owner: Any) -> None:
        owner.is_active = False
        owner.save()
        command = command_over(notes.registry, resolve_as_user=lambda self, value: owner)
        error = refused("ping", "--as-user", "ada", command=command)
        assert error.returncode == 5


POLICY = "SERVICE_SPECS_IMPERSONATION_POLICY"


def staff_may_impersonate(actor: Any, subject: Any) -> bool:
    return actor.is_staff and not subject.is_staff


def who_is_who(*, user: Any, impersonator: Any) -> dict[str, Any]:
    return {"user": user.pk, "impersonator": impersonator and impersonator.pk}


class TestTheImpersonator:
    """``owner`` is the subject and ``staff``, whom the policy allows, the actor."""

    @pytest.fixture(autouse=True)
    def _policy(self, settings: Any) -> None:
        setattr(settings, POLICY, f"{__name__}.staff_may_impersonate")

    @pytest.fixture
    def staff(self, django_user_model: Any) -> Any:
        return django_user_model.objects.create_user(username="sam", is_staff=True)

    @pytest.fixture
    def command(self) -> SpecCommand:
        closed = replace(open_spec(who_is_who), allow_impersonation=False)
        return command_over(registry_of(who=open_spec(who_is_who), closed=closed))

    def test_the_call_runs_as_the_subject_and_the_service_reads_the_actor(
        self, command: SpecCommand, owner: Any, staff: Any
    ) -> None:
        argv = ("who", "--as-user", str(owner.pk), "--impersonator", str(staff.pk))
        assert lines(run(*argv, command=command)) == [{"user": owner.pk, "impersonator": staff.pk}]

    def test_the_checks_are_asked_about_the_subject(
        self, owner: Any, other: Any, staff: Any, note: Note
    ) -> None:
        rename = ("rename-note", "--pk", str(note.pk), "--title", "x")
        by_staff = ("--impersonator", str(staff.pk))
        assert lines(run(*rename, "--as-user", str(owner.pk), *by_staff)) == [
            {"id": note.pk, "title": "x"}
        ]
        assert refused(*rename, "--as-user", str(other.pk), *by_staff).returncode == 4

    @pytest.mark.parametrize("spec", ["who", "closed"])
    def test_as_user_alone_asks_no_policy_and_hands_no_actor(
        self, command: SpecCommand, owner: Any, spec: str
    ) -> None:
        with override_settings(**{POLICY: None}):
            out = run(spec, "--as-user", str(owner.pk), command=command)
        assert lines(out) == [{"user": owner.pk, "impersonator": None}]

    def test_a_policy_that_refuses_is_not_permitted(
        self, command: SpecCommand, owner: Any, other: Any
    ) -> None:
        argv = ("who", "--as-user", str(owner.pk), "--impersonator", str(other.pk))
        assert refused(*argv, command=command).returncode == int(ExitCode.NOT_PERMITTED)

    def test_with_no_policy_nobody_may(self, command: SpecCommand, owner: Any, staff: Any) -> None:
        argv = ("who", "--as-user", str(owner.pk), "--impersonator", str(staff.pk))
        with override_settings(**{POLICY: None}):
            assert refused(*argv, command=command).returncode == int(ExitCode.NOT_PERMITTED)

    def test_a_spec_that_opts_out_is_not_permitted(
        self, command: SpecCommand, owner: Any, staff: Any
    ) -> None:
        argv = ("closed", "--as-user", str(owner.pk), "--impersonator", str(staff.pk))
        assert refused(*argv, command=command).returncode == int(ExitCode.NOT_PERMITTED)

    def test_without_as_user_it_is_a_usage_error(self, command: SpecCommand, staff: Any) -> None:
        error = refused("who", "--impersonator", str(staff.pk), command=command)
        assert "the following arguments are required: --as-user" in str(error)

    @pytest.mark.parametrize(
        ("before", "line"),
        [
            (("--impersonator", "2"), "--impersonator goes after the spec name: {}2"),
            (("--impersonator", ""), "--impersonator goes after the spec name: {}"),
            (
                ("--impersonator", "2", "--as-user", "1"),
                "--as-user goes after the spec name: {}2",
            ),
        ],
        ids=["alone", "empty", "both"],
    )
    def test_before_the_spec_name_it_says_where_it_goes(
        self, before: tuple[str, ...], line: str
    ) -> None:
        moved = "--as-user 1 --impersonator " if len(before) == 4 else "--impersonator "
        expected = "Error: " + line.format(f"manage.py notes ping {moved}")
        assert str(refused(*before, "ping", "--as-user", "1")) == expected

    @pytest.mark.parametrize("named", [("as_user", "impersonator"), ("impersonator",)])
    def test_a_call_command_keyword_is_read_as_the_option_is(
        self, command: SpecCommand, owner: Any, staff: Any, named: tuple[str, ...]
    ) -> None:
        people = {"as_user": str(owner.pk), "impersonator": str(staff.pk)}
        argv = [] if "as_user" in named else ["--as-user", str(owner.pk)]
        out = io.StringIO()
        keywords: dict[str, Any] = {name: people[name] for name in named}
        call_command(command, "who", *argv, stdout=out, **keywords)
        assert lines(out.getvalue()) == [{"user": owner.pk, "impersonator": staff.pk}]

    @pytest.mark.parametrize(
        ("spec", "sent", "code"),
        [
            ("closed", None, ExitCode.NOT_PERMITTED),
            ("who", "999", ExitCode.PRINCIPAL_UNAVAILABLE),
            ("who", "", ExitCode.PRINCIPAL_UNAVAILABLE),
        ],
        ids=["opted-out", "no-row", "empty"],
    )
    def test_a_call_command_keyword_is_refused_as_the_option_is(
        self,
        command: SpecCommand,
        owner: Any,
        staff: Any,
        spec: str,
        sent: str | None,
        code: ExitCode,
    ) -> None:
        actor = str(staff.pk) if sent is None else sent
        with pytest.raises(CommandError) as caught:
            call_command(command, spec, "--as-user", str(owner.pk), impersonator=actor)
        assert caught.value.returncode == int(code)

    def test_the_project_s_lookup_names_both_people(self, owner: Any, staff: Any) -> None:
        def resolve_as_user(self: SpecCommand, value: str) -> Any:
            return get_user_model().objects.get(username=value)

        registry = registry_of(who=open_spec(who_is_who))
        command = command_over(registry, resolve_as_user=resolve_as_user)
        out = run("who", "--as-user", "ada", "--impersonator", "sam", command=command)
        assert lines(out) == [{"user": owner.pk, "impersonator": staff.pk}]

    @pytest.mark.parametrize("value", ["999", ""], ids=["no-row", "empty"])
    def test_an_actor_nobody_can_be_ends_the_run_and_is_never_dropped(
        self, command: SpecCommand, owner: Any, value: str
    ) -> None:
        argv = ("who", "--as-user", str(owner.pk), "--impersonator", value)
        assert refused(*argv, command=command).returncode == int(ExitCode.PRINCIPAL_UNAVAILABLE)

    @pytest.mark.parametrize("option", ["--as-user", "--impersonator"])
    @pytest.mark.parametrize("pair", [ActingFor, lambda two: Impersonating(*two)])
    def test_a_lookup_answering_two_people_for_either_option_is_refused(
        self, owner: Any, staff: Any, pair: Any, option: str
    ) -> None:
        people = {"--as-user": owner, "--impersonator": staff, option: pair((staff, owner))}
        command = command_over(
            notes.registry, resolve_as_user=lambda self, value: people[f"--{value}"]
        )
        argv = ("--as-user", "as-user", "--impersonator", "impersonator")
        error = refused("ping", *argv, command=command)
        assert error.returncode == int(ExitCode.PRINCIPAL_UNAVAILABLE)

    def test_a_deactivated_actor_a_lookup_returns_is_refused(self, owner: Any, staff: Any) -> None:
        staff.is_active = False
        people = {"ada": owner, "sam": staff}
        command = command_over(notes.registry, resolve_as_user=lambda self, value: people[value])
        error = refused("ping", "--as-user", "ada", "--impersonator", "sam", command=command)
        assert error.returncode == int(ExitCode.PRINCIPAL_UNAVAILABLE)

    def test_a_parameter_of_its_name_is_refused_for_its_spec_alone(
        self, owner: Any, staff: Any
    ) -> None:
        class NamedUnderCli(Validator):
            def parameters(self, *, call_context: Any = None) -> Parameters:
                cli = call_transport(call_context) == "cli"
                return Parameters.of(*[Parameter("impersonator", "string")] * cli)

            def validate(self, arguments: Any, context: ValidationContext) -> dict[str, Any]:
                return dict(arguments)

        bad = replace(open_spec(lambda *, data: data), validator=NamedUnderCli())
        command = command_over(registry_of(bad=bad, who=open_spec(who_is_who)))
        people = ("--as-user", str(owner.pk), "--impersonator", str(staff.pk))
        with pytest.raises(ImproperlyConfigured, match=r"\['impersonator'\], which dispatch seeds"):
            run("bad", *people, command=command)
        assert lines(run("who", *people, command=command))[0]["impersonator"] == staff.pk


class TestHelp:
    def test_a_percent_sign_in_a_docstring_is_help_text_and_not_a_format(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def discount() -> None:
            """Take 10% off."""

        command = command_over(registry_of(discount=open_spec(discount)))
        assert "Take 10% off. (write)" in help_of(capsys, command=command)

    def test_each_subcommand_says_what_its_spec_s_callable_says_and_its_kind(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        text = help_of(capsys, command=notes.Command())
        assert "Give a note a new title. (write)" in text
        assert "list_notes (read)" in text

    def test_only_a_function_s_or_a_method_s_own_docstring_is_read(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class Shelf:
            def tidy(self) -> None:
                """Put every note back in order."""

        # A method's own docstring describes the operation; a partial's is its class's.
        registry = registry_of(
            tidy=open_spec(Shelf().tidy), later=open_spec(functools.partial(notes.ping))
        )
        text = help_of(capsys, command=command_over(registry))
        assert "Put every note back in order. (write)" in text
        assert "later (write)" in text

    def test_a_partial_spec_requires_only_what_names_its_row(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        text = " ".join(help_of(capsys, "retitle", command=notes.Command()).split())
        assert "--pk INTEGER (required)" in text
        assert "--title STRING --archived" in text

    def test_a_spec_that_is_not_partial_marks_its_required_option(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        text = " ".join(help_of(capsys, "rename-note", command=notes.Command()).split())
        assert "--title STRING (required)" in text

    def test_a_parameter_argv_cannot_send_is_named_in_the_epilog(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        echo = echo_spec(
            Parameter("photo", "file"), Parameter("meta", "object"), Parameter("n", "integer")
        )
        text = help_of(capsys, "echo", command=command_over(registry_of(echo=echo)))
        assert "--photo" not in text
        assert "--meta JSON" in text
        assert "Takes arguments a command line cannot send: photo." in text

    def test_a_key_the_server_fills_is_no_option(self, capsys: pytest.CaptureFixture[str]) -> None:
        spec = echo_spec(
            Parameter("project", "integer", required=True),
            Parameter("n", "integer"),
            kwargs=fill_project,
        )
        text = help_of(capsys, "echo", command=command_over(registry_of(echo=spec)))
        assert "--project" not in text
        assert "--n INTEGER" in text

    def test_a_validator_field_a_provider_names_stays_the_caller_s_option(
        self, capsys: pytest.CaptureFixture[str], owner: Any
    ) -> None:
        command = command_over(registry_of(team=team_spec(required=True)))
        text = " ".join(help_of(capsys, "team", command=command).split())
        assert "--team-id INTEGER (required)" in text
        out = run("team", "--as-user", str(owner.pk), "--team-id", "5", command=command)
        assert lines(out) == [{"service": 999, "data": 5}]

    def test_an_optional_namesake_is_offered_and_not_required(
        self, capsys: pytest.CaptureFixture[str], owner: Any
    ) -> None:
        command = command_over(registry_of(team=team_spec(required=False)))
        text = " ".join(help_of(capsys, "team", command=command).split())
        assert "--team-id INTEGER" in text
        assert "(required)" not in text
        out = run("team", "--as-user", str(owner.pk), command=command)
        assert lines(out) == [{"service": 999, "data": None}]

    def test_a_read_a_provider_may_fill_is_offered_and_not_required(
        self, capsys: pytest.CaptureFixture[str], owner: Any
    ) -> None:
        # A return saying nothing of its keys may fill any read, so none is demanded.
        def may_fill(**_: Any) -> dict[str, Any]:
            return {"project": 1}

        spec = echo_spec(Parameter("project", "integer", required=True), kwargs=may_fill)
        command = command_over(registry_of(echo=spec))
        text = " ".join(help_of(capsys, "echo", command=command).split())
        assert "--project INTEGER" in text
        assert "(required)" not in text
        assert lines(run("echo", "--as-user", str(owner.pk), command=command)) == [{"project": 1}]

    def test_a_read_a_provider_requires_itself_is_required(
        self, capsys: pytest.CaptureFixture[str], owner: Any
    ) -> None:
        # A provider taking the read by name with no default cannot fill it, so it is demanded.
        def needs_project(*, project: int) -> dict[str, Any]:
            return {"project": project}

        spec = echo_spec(Parameter("project", "integer", required=True), kwargs=needs_project)
        command = command_over(registry_of(echo=spec))
        text = " ".join(help_of(capsys, "echo", command=command).split())
        assert "--project INTEGER (required)" in text
        error = refused("echo", "--as-user", str(owner.pk), command=command)
        assert error.returncode == 3
        assert str(error).splitlines()[1:] == ["project: This field is required."]


class TestAFieldDeclaredToOneTransport:
    """Options offered are the schema under the stamped dict, as ``--help`` already reads it."""

    @staticmethod
    def spec() -> ServiceSpec:
        class PerTransport(Validator):
            def parameters(self, *, call_context: Any = None) -> Parameters:
                declared = [Parameter("n", "integer", required=False)]
                if call_transport(call_context) == "cli":
                    declared.append(Parameter("tag", "string", required=True))
                if call_transport(call_context) != "cli":
                    declared.append(Parameter("web_only", "string", required=True))
                return Parameters.of(*declared)

            def validate(self, arguments: Any, context: ValidationContext) -> dict[str, Any]:
                return dict(arguments)

        def service(**pool: Any) -> dict[str, Any]:
            return {name: pool[name] for name in ("n", "tag") if name in pool}

        return ServiceSpec(service=service, permissions=[Unrestricted()], validator=PerTransport())

    def test_a_required_field_declared_only_under_cli_is_an_option_marked_required(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        command = command_over(registry_of(probe=self.spec()))
        text = " ".join(help_of(capsys, "probe", command=command).split())
        assert "--tag STRING (required)" in text
        assert "--n INTEGER" in text

    def test_the_run_with_it_succeeds(self, owner: Any) -> None:
        command = command_over(registry_of(probe=self.spec()))
        out = run("probe", "--as-user", str(owner.pk), "--tag", "x", command=command)
        assert lines(out) == [{"tag": "x"}]

    def test_the_run_without_it_is_refused_with_the_shape_check_s_own_message(
        self, owner: Any
    ) -> None:
        command = command_over(registry_of(probe=self.spec()))
        error = refused("probe", "--as-user", str(owner.pk), command=command)
        assert error.returncode == 3
        assert str(error).splitlines()[1:] == ["tag: This field is required."]

    def test_a_field_declared_under_another_transport_is_no_option(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        command = command_over(registry_of(probe=self.spec()))
        assert "--web-only" not in help_of(capsys, "probe", command=command)


class TestAFieldDeclaredOnlyUnderCliThatTheKernelRefuses:
    """A declaration only the cli-stamped read reaches is refused for its spec alone."""

    REFUSAL = (
        "'bad' in manage.py test_spec_command cannot run as declared, and a run of it is "
        "refused: ServiceSpec.validator declares the parameter(s) ['user'], which dispatch "
        "seeds itself. An argument must never outrank a seeded value; rename the parameter."
    )

    @staticmethod
    def _command() -> SpecCommand:
        class SeedNamedUnderCli(Validator):
            def parameters(self, *, call_context: Any = None) -> Parameters:
                declared = [Parameter("n", "integer", required=False)]
                if call_transport(call_context) == "cli":
                    declared.append(Parameter("user", "string", required=False))
                return Parameters.of(*declared)

            def validate(self, arguments: Any, context: ValidationContext) -> dict[str, Any]:
                return dict(arguments)

        bad = ServiceSpec(
            service=lambda **_: {"ok": True},
            permissions=[Unrestricted()],
            validator=SeedNamedUnderCli(),
        )
        return command_over(registry_of(bad=bad, ping=open_spec(lambda: "pong")))

    def test_a_sibling_spec_s_help_still_answers(self, capsys: pytest.CaptureFixture[str]) -> None:
        text = help_of(capsys, "ping", command=self._command())
        assert "ping" in text
        assert "--as-user" in text

    def test_the_command_s_own_help_lists_both_specs(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        parser = self._command().create_parser("manage.py", "notes")
        with pytest.raises(SystemExit):
            parser.parse_args(["--help"])
        text = capsys.readouterr().out
        assert "bad" in text
        assert "ping" in text

    def test_the_refused_spec_s_help_says_why(self, capsys: pytest.CaptureFixture[str]) -> None:
        text = " ".join(help_of(capsys, "bad", command=self._command()).split())
        assert "cannot run as declared" in text
        assert "which dispatch seeds itself" in text

    @pytest.mark.parametrize("flag", ["-h", "--help"])
    def test_either_help_flag_prints_the_reason_beside_anything_sent(
        self, capsys: pytest.CaptureFixture[str], flag: str
    ) -> None:
        parser = self._command().create_parser("manage.py", "notes")
        with pytest.raises(SystemExit):
            parser.parse_args(["bad", "--n", "3", flag, "--as-user"])
        assert "cannot run as declared" in " ".join(capsys.readouterr().out.split())

    def test_a_percent_sign_in_the_reason_is_printed_as_it_is(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def discount() -> None:
            """Take 10% off."""

        class SeedNamedUnderCli(Validator):
            def parameters(self, *, call_context: Any = None) -> Parameters:
                declared = [Parameter("n", "integer", required=False)]
                if call_transport(call_context) == "cli":
                    declared.append(Parameter("user", "string", required=False))
                return Parameters.of(*declared)

            def validate(self, arguments: Any, context: ValidationContext) -> dict[str, Any]:
                return dict(arguments)

        spec = ServiceSpec(
            service=discount, permissions=[Unrestricted()], validator=SeedNamedUnderCli()
        )
        command = command_over(registry_of(**{"b%d": spec}))
        parser = command.create_parser("manage.py", "notes")
        with pytest.raises(SystemExit):
            parser.parse_args(["--help"])
        assert "Take 10% off. (write)" in capsys.readouterr().out
        with pytest.raises(SystemExit):
            parser.parse_args(["b%d", "--help"])
        assert "'b%d' in manage.py notes cannot run" in " ".join(capsys.readouterr().out.split())

    def test_a_sibling_spec_still_runs(self, owner: Any) -> None:
        out = run("ping", "--as-user", str(owner.pk), command=self._command())
        assert out == '"pong"\n'

    @pytest.mark.parametrize(
        "sent", [[], ["--as-user", "7"], ["--as-user", "7", "--n", "3", "--user", "x"]]
    )
    def test_a_run_of_it_is_refused_with_the_kernel_s_reason_whatever_is_sent(
        self, sent: list[str]
    ) -> None:
        with pytest.raises(ImproperlyConfigured) as caught:
            run("bad", *sent, command=self._command())
        assert str(caught.value) == self.REFUSAL

    @pytest.mark.usefixtures("keep_the_test_connection")
    def test_from_argv_it_propagates_for_a_traceback_and_not_an_exit_code(self) -> None:
        argv = ["manage.py", "notes", "--skip-checks", "bad", "--as-user", "7"]
        with pytest.raises(ImproperlyConfigured, match="cannot run as declared"):
            self._command().run_from_argv(argv)

    def test_a_spec_the_kernel_refuses_outside_a_call_is_asked_first(self) -> None:
        # Both refuse this spec; check_seeds is asked first, as before the parser's read.
        def needs_project(*, project: int) -> dict[str, Any]:
            return {"project": project}

        class SeedNamedUnderCli(Validator):
            def parameters(self, *, call_context: Any = None) -> Parameters:
                declared = [Parameter("n", "integer", required=False)]
                if call_transport(call_context) == "cli":
                    declared.append(Parameter("user", "string", required=False))
                return Parameters.of(*declared)

            def validate(self, arguments: Any, context: ValidationContext) -> dict[str, Any]:
                return dict(arguments)

        both = ServiceSpec(
            service=lambda **_: {"ok": True},
            permissions=[Unrestricted()],
            validator=SeedNamedUnderCli(),
            reads=Parameters.of(Parameter("project", "integer", required=False)),
            kwargs=needs_project,
        )
        command = command_over(registry_of(both=both, ping=open_spec(lambda: "pong")))
        with pytest.raises(ImproperlyConfigured) as caught:
            run("both", "--as-user", "7", command=command)
        assert "requires the keyword(s) ['project']" in str(caught.value)


# --- output --------------------------------------------------------------------------------------


class TestOutput:
    @pytest.fixture
    def argv(self, owner: Any, note: Note) -> tuple[str, ...]:
        return ("list-notes", "--as-user", str(owner.pk))

    def test_a_buffer_gets_json_lines_by_default(self, argv: tuple[str, ...]) -> None:
        assert lines(run(*argv))[0]["title"] == "draft"

    def test_table_by_flag(self, argv: tuple[str, ...]) -> None:
        out = run(*argv, "--table")
        assert out.splitlines()[0].split() == ["id", "title"]

    @override_settings(SPEC_CLI_OUTPUT="table")
    def test_table_by_setting_and_json_by_flag_over_it(self, argv: tuple[str, ...]) -> None:
        assert run(*argv).splitlines()[0].split() == ["id", "title"]
        assert lines(run(*argv, "--json"))[0]["title"] == "draft"

    def test_json_and_table_are_exclusive(self, argv: tuple[str, ...]) -> None:
        assert "not allowed with argument" in str(refused(*argv, "--json", "--table"))


# --- refusals and exit codes ---------------------------------------------------------------------


class TestRefusals:
    def test_invalid_arguments_name_each_field(self, owner: Any, note: Note) -> None:
        error = refused("rename-note", "--as-user", str(owner.pk), "--pk", str(note.pk))
        assert error.returncode == 3
        assert str(error).splitlines()[1:] == ["title: This field is required."]

    def test_a_malformed_flat_value_is_invalid_arguments(self, owner: Any) -> None:
        error = refused("rename-note", "--as-user", str(owner.pk), "--pk", "x", "--title", "t")
        assert error.returncode == 3
        assert str(error).splitlines()[1].startswith("pk: ")

    def test_a_non_owner_is_not_permitted(self, other: Any, note: Note) -> None:
        error = refused(
            "rename-note", "--as-user", str(other.pk), "--pk", str(note.pk), "--title", "x"
        )
        assert (error.returncode, str(error)) == (4, "Only the note's owner may change it.")
        note.refresh_from_db()
        assert note.title == "draft"

    def test_a_deactivated_user_is_refused(self, owner: Any, note: Note) -> None:
        owner.is_active = False
        owner.save()
        error = refused(
            "rename-note", "--as-user", str(owner.pk), "--pk", str(note.pk), "--title", "x"
        )
        assert error.returncode == 5
        assert "deactivated" in str(error)

    def test_no_such_user_is_principal_unavailable(self) -> None:
        error = refused("ping", "--as-user", "999")
        assert (error.returncode, str(error)) == (5, "No principal with identifier '999'.")

    def test_a_lookup_answering_none_is_refused(self, owner: Any) -> None:
        # ``Unrestricted`` is the spec an unattributed run would succeed on.
        command = command_over(notes.registry, resolve_as_user=lambda self, value: None)
        error = refused("ping", "--as-user", "typo", command=command)
        assert error.returncode == 5
        assert "'typo'" in str(error)

    def test_a_lookup_answering_an_anonymous_user_is_refused(self) -> None:
        command = command_over(notes.registry, resolve_as_user=lambda self, value: AnonymousUser())
        assert refused("ping", "--as-user", "x", command=command).returncode == 5

    def test_a_lookup_answering_a_chain_is_refused(self, owner: Any) -> None:
        def resolve_as_user(self: SpecCommand, value: str) -> Any:
            return ActingFor((owner, owner))

        command = command_over(notes.registry, resolve_as_user=resolve_as_user)
        error = refused("ping", "--as-user", "1", command=command)
        assert error.returncode == int(ExitCode.PRINCIPAL_UNAVAILABLE)

    def test_a_setting_naming_no_format_is_refused_before_the_write(self, owner: Any) -> None:
        # Read after the run, it failed a rename that had already committed.
        note = Note.objects.create(owner=owner, title="draft")
        with (
            override_settings(SPEC_CLI_OUTPUT="TABLE"),
            pytest.raises(ImproperlyConfigured),
        ):
            run(
                "rename-note",
                "--as-user",
                str(owner.pk),
                "--pk",
                str(note.pk),
                "--title",
                "renamed",
            )
        note.refresh_from_db()
        assert note.title == "draft"

    def test_a_missing_row_is_not_found(self, owner: Any) -> None:
        error = refused("rename-note", "--as-user", str(owner.pk), "--pk", "999", "--title", "x")
        assert (error.returncode, str(error)) == (6, "Not found.")

    @pytest.mark.parametrize(
        ("kind", "code", "message"),
        [
            ("validation", 3, "The title is taken."),
            (
                "validation_map",
                3,
                "Service validation error.\nCheck the shelf.\ntitle: Too long.\n"
                "books.1: Missing.\nbooks.1.isbn: Malformed.",
            ),
            ("validation_list", 3, "Service validation error.\nFirst.\nSecond."),
            ("not_found", 6, "No such shelf."),
            ("conflict", 7, "Already archived."),
            ("unavailable", 7, "The note is archived. (code: archived)"),
            ("input", 8, "40 notes match. Confirm to proceed. Run it again with: --confirmed"),
            ("input_bare", 8, "Confirm to proceed."),
            ("other", 9, "The shelf is full."),
        ],
    )
    def test_a_service_s_refusal_is_its_exit_code(
        self, owner: Any, kind: str, code: int, message: str
    ) -> None:
        error = refused("refuse", "--as-user", str(owner.pk), "--kind", kind)
        assert (error.returncode, str(error)) == (code, message)


class TestUsage:
    def test_neither_a_spec_nor_explain_is_a_usage_error(self) -> None:
        error = refused()
        assert "name a spec to run, or pass --explain" in str(error)
        # Through call_command every parser error is CommandError with returncode 1.
        assert error.returncode == 1

    def test_explain_with_a_spec_is_a_usage_error(self, owner: Any) -> None:
        error = refused("--explain", "ping", "--as-user", str(owner.pk))
        assert "--explain runs no spec" in str(error)

    def test_an_empty_registry_is_a_usage_error_saying_so(self) -> None:
        assert "serves no spec" in str(refused(command=command_over(SpecRegistry())))


class TestExplain:
    def test_lists_every_spec_that_authorizes_nothing(self) -> None:
        expected = unguarded_message(UnguardedSpec("ping", UnguardedReason.UNRESTRICTED), "notes")
        assert run("--explain") == expected + "\n"

    def test_says_so_when_every_spec_is_guarded(self) -> None:
        command = command_over(notes.registry.subset("rename_note", "list_notes"))
        out = run("--explain", command=command)
        assert out.startswith("Every spec manage.py ")
        assert "declares a permission check" in out

    def test_an_empty_registry_serves_nothing_to_explain(self) -> None:
        assert "serves no spec" in run("--explain", command=command_over(SpecRegistry()))


# --- the transport stamp -------------------------------------------------------------------------


class _Probe:
    """One spec whose every stage that can read ``call_context`` writes what it saw to ``seen``."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, dict[str, Any]]] = []
        probe = self

        class Check(PermissionCheck):
            def has_permission(self, principal: Any, spec: Any, *, call_context: Any) -> bool:
                probe.seen.append(("permission", call_context))
                return True

        class Probed(Validator):
            def parameters(self, *, call_context: Any = None) -> Parameters:
                if call_context is not None:
                    probe.seen.append(("validator parameters", call_context))
                return Parameters.of(Parameter("n", "integer", required=False))

            def validate(self, arguments: Any, context: ValidationContext) -> dict[str, Any]:
                probe.seen.append(("validator", context.call_context))
                return dict(arguments)

        class Presents(Presenter):
            def output(self) -> Output:
                return Output((OutputField("n", "integer"),))

            def present(self, value: Any) -> Any:
                return value

            def presented(self, value: Any, context: PresentationContext | None) -> Any:
                assert context is not None
                probe.seen.append(("presenter", context.call_context))
                return value

        def service(*, call_context: Any, extra: Any = None, **_: Any) -> dict[str, Any]:
            probe.seen.append(("service", call_context))
            return {"n": 1}

        def provide(*, call_context: Any) -> int:
            probe.seen.append(("provider", call_context))
            return 1

        self.spec = ServiceSpec(
            service=service,
            permissions=[Check()],
            validator=Probed(),
            presenter=Presents(),
        )
        self.pool_seeds = DEFAULT_POOL_SEEDS.extend(extra=provide)

    def run(self, owner: Any) -> None:
        """One run of the spec through ``call_command``, the principal lookup marked in ``seen``."""
        probe = self

        class Command(SpecCommand):
            registry = registry_of(probe=probe.spec)
            pool_seeds = probe.pool_seeds

            def resolve_as_user(self, value: str) -> Any:
                probe.seen.append(("principal", {}))
                return super().resolve_as_user(value)

        run("probe", "--as-user", str(owner.pk), command=Command())

    def of_the_parser(self) -> list[dict[str, Any]]:
        """The declarations read while the command's parser was built, which are all of one dict."""
        assert self.seen[0][0] == "validator parameters"
        first = self.seen[0][1]
        marker = self.stages_with_marker().index("principal")
        return [context for _, context in self.seen[:marker] if context is first]

    def of_the_run(self) -> list[tuple[str, dict[str, Any]]]:
        """What the run saw, less the reads made under the parser's dict."""
        parser = self.of_the_parser()[0]
        return [
            (stage, context)
            for stage, context in self.seen
            if stage != "principal" and context is not parser
        ]

    def asked_ahead_of_dispatch(self) -> list[dict[str, Any]]:
        """The declarations read before the principal was looked up: the command's own reads."""
        marker = self.stages_with_marker().index("principal")
        return [context for _, context in self.seen[:marker]]

    def stages_with_marker(self) -> list[str]:
        return [stage for stage, _ in self.seen]

    def stages(self) -> list[str]:
        return [stage for stage, _ in self.of_the_run()]

    def contexts(self) -> list[dict[str, Any]]:
        return [context for _, context in self.of_the_run()]


class TestTheTransportStamp:
    """A callable reading ``call_context`` is told the transport is ``cli``, on one dict."""

    def test_every_stage_of_a_call_reads_cli_from_one_dict(self, owner: Any) -> None:
        probe = _Probe()
        probe.run(owner)
        # Each stage a callable can read the context in, and the declaration asked inside the call.
        assert {"permission", "validator", "provider", "service", "presenter"} <= set(
            probe.stages()
        )
        assert {call_transport(context) for context in probe.contexts()} == {"cli"}
        assert len({id(context) for context in probe.contexts()}) == 1

    def test_the_validator_s_declaration_is_asked_with_the_stamped_dict(self, owner: Any) -> None:
        probe = _Probe()
        probe.run(owner)
        asked = [c for stage, c in probe.of_the_run() if stage == "validator parameters"]
        # The command's own ask ahead of dispatch, then dispatch's.
        assert len(asked) >= 2
        assert {call_transport(context) for context in asked} == {"cli"}
        assert len({id(context) for context in asked}) == 1

    def test_the_command_reads_the_declaration_stamped_ahead_of_the_run(self, owner: Any) -> None:
        # Before the principal lookup: the parser's reads, two dicts stamped cli in all.
        probe = _Probe()
        probe.run(owner)
        ahead = probe.asked_ahead_of_dispatch()
        assert {call_transport(context) for context in ahead} == {"cli"}
        assert len({id(context) for context in ahead}) == 2

    def test_the_schema_for_help_is_read_under_the_dict_help_describes_the_declaration_with(
        self, owner: Any
    ) -> None:
        # The caller schema reads the Validator under the dict the parser reads with, not a second.
        probe = _Probe()
        probe.run(owner)
        parser_asks = probe.asked_ahead_of_dispatch()[:-1]
        assert len(parser_asks) > 1
        assert len({id(context) for context in parser_asks}) == 1

    def test_the_four_standard_entries_are_there_and_none(self, owner: Any) -> None:
        probe = _Probe()
        probe.run(owner)
        context = probe.contexts()[0]
        assert {key: context[key] for key in ("request", "view", "format", "action")} == {
            "request": None,
            "view": None,
            "format": None,
            "action": None,
        }

    def test_a_call_context_is_built_for_each_run(self, owner: Any) -> None:
        probe = _Probe()
        probe.run(owner)
        first = probe.contexts()
        probe.seen.clear()
        probe.run(owner)
        second = probe.contexts()
        # ``first`` is held, so no address is reused between the two runs.
        assert all(context is first[0] for context in first)
        assert all(context is second[0] for context in second)
        assert first[0] is not second[0]

    def test_a_callable_declaring_request_and_view_is_handed_none(self, owner: Any) -> None:
        # Both keys stay present as None, and a None entry reads as missing, so HTTP callables bind.
        got: dict[str, Any] = {}

        def service(*, request: Any, view: Any, **_: Any) -> dict[str, Any]:
            got.update(request=request, view=view)
            return {"ok": True}

        run(
            "probe",
            "--as-user",
            str(owner.pk),
            command=command_over(registry_of(probe=open_spec(service))),
        )
        assert got == {"request": None, "view": None}

    def test_format_and_action_are_never_bound_to_a_callable(self, owner: Any) -> None:
        # Both keys are None and neither is a pool name, so a callable keeps its own default.
        got: dict[str, Any] = {}

        def service(*, format: str = "own", action: str = "own", **_: Any) -> dict[str, Any]:
            got.update(format=format, action=action)
            return {"ok": True}

        run(
            "probe",
            "--as-user",
            str(owner.pk),
            command=command_over(registry_of(probe=open_spec(service))),
        )
        assert got == {"format": "own", "action": "own"}

    def test_the_declaration_read_for_help_is_asked_with_the_stamped_dict(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # ``--help`` is built before any call, and a Validator describing its
        # field per transport must read the same ``cli`` there as in the run.
        class PerTransport(Validator):
            def parameters(self, *, call_context: Any = None) -> Parameters:
                text = f"read as {call_transport(call_context)}"
                return Parameters.of(Parameter("n", "integer", required=False, help=text))

            def validate(self, arguments: Any, context: ValidationContext) -> dict[str, Any]:
                return dict(arguments)

        spec = ServiceSpec(
            service=lambda **_: {"ok": True}, permissions=[Unrestricted()], validator=PerTransport()
        )
        command = command_over(registry_of(probe=spec))
        assert "read as cli" in " ".join(help_of(capsys, "probe", command=command).split())

    def test_the_constant_is_the_plain_string_the_kernel_key_holds(self, owner: Any) -> None:
        probe = _Probe()
        probe.run(owner)
        assert CLI_TRANSPORT == "cli"
        assert {context[TRANSPORT_KEY] for context in probe.contexts()} == {CLI_TRANSPORT}

    def test_the_stamp_names_cli_whatever_a_seed_called_transport_says(self, owner: Any) -> None:
        # A seed is a pool entry, in another namespace from the context.
        got: list[Any] = []

        def service(*, transport: str, call_context: Any, **_: Any) -> dict[str, Any]:
            got.append((transport, call_transport(call_context)))
            return {"ok": True}

        pool_seeds = DEFAULT_POOL_SEEDS.extend(transport=lambda: "pool")
        run(
            "probe",
            "--as-user",
            str(owner.pk),
            command=command_over(registry_of(probe=open_spec(service)), pool_seeds=pool_seeds),
        )
        assert got == [("pool", "cli")]


class _Recording(Validator):
    """Hands each call's arguments on as given, and keeps them in ``seen``."""

    def __init__(self, parameters: Parameters) -> None:
        self.declared = parameters
        self.seen: list[dict[str, Any]] = []

    def parameters(self, *, call_context: Any = None) -> Parameters:
        return self.declared

    def validate(self, arguments: Any, context: ValidationContext) -> dict[str, Any]:
        self.seen.append(dict(arguments))
        return dict(arguments)


CITY = Parameters.of(Parameter("city", "string", required=True))


class TestJsonOptions:
    """A parameter no flat string spells takes ``--<name>`` holding JSON text."""

    def _command(self, validator: _Recording, **declared: Any) -> SpecCommand:
        def keep(*, data: Any) -> Any:
            return data

        spec = ServiceSpec(
            service=keep, permissions=[Unrestricted()], validator=validator, **declared
        )
        return command_over(registry_of(ship=spec))

    def test_a_required_object_reaches_the_validator_as_the_dict(self, owner: Any) -> None:
        validator = _Recording(
            Parameters.of(
                Parameter("address", "object", fields=CITY, required=True),
                Parameter("count", "integer"),
            )
        )
        argv = ["--address", '{"city": "x"}', "--count", "3"]
        out = run("ship", "--as-user", str(owner.pk), *argv, command=self._command(validator))
        assert validator.seen == [{"address": {"city": "x"}, "count": 3}]
        assert lines(out) == [{"address": {"city": "x"}, "count": 3}]

    def test_a_required_object_left_out_is_refused_by_the_shape_check(self, owner: Any) -> None:
        validator = _Recording(Parameters.of(Parameter("address", "object", required=True)))
        error = refused("ship", "--as-user", str(owner.pk), command=self._command(validator))
        assert error.returncode == ExitCode.INVALID_ARGUMENTS
        assert validator.seen == []

    def test_a_many_spec_takes_its_rows_as_a_json_array(self, owner: Any) -> None:
        validator = _Recording(CITY)
        rows = '[{"city": "a"}, {"city": "b"}]'
        command = self._command(validator, many=True)
        run("ship", "--as-user", str(owner.pk), "--items", rows, command=command)
        assert validator.seen == [{"city": "a"}, {"city": "b"}]

    def test_text_that_is_not_json_is_a_usage_error_naming_the_option(self, owner: Any) -> None:
        validator = _Recording(Parameters.of(Parameter("address", "object", fields=CITY)))
        error = refused(
            "ship",
            "--as-user",
            str(owner.pk),
            "--address",
            "city=x",
            command=self._command(validator),
        )
        assert "--address takes JSON text: Expecting value: line 1 column 1" in str(error)
        assert validator.seen == []

    @pytest.mark.usefixtures("keep_the_test_connection")
    def test_from_argv_text_that_is_not_json_exits_with_the_usage_code(
        self, capsys: pytest.CaptureFixture[str], owner: Any
    ) -> None:
        validator = _Recording(Parameters.of(Parameter("address", "object", fields=CITY)))
        argv = ["ship", "--as-user", str(owner.pk), "--address", "{city"]
        with pytest.raises(SystemExit) as caught:
            self._command(validator).run_from_argv(["manage.py", "ship", "--skip-checks", *argv])
        assert caught.value.code == ExitCode.USAGE
        assert "--address takes JSON text:" in capsys.readouterr().err

    def test_flat_options_beside_it_are_coerced_as_before(self, owner: Any) -> None:
        validator = _Recording(
            Parameters.of(
                Parameter("meta", "object"),
                Parameter("ids", "array", items="integer"),
                Parameter("on", "boolean"),
            )
        )
        argv = ["--ids", "1", "--ids", "2", "--no-on", "--meta", '{"ids": ["1"]}']
        run("ship", "--as-user", str(owner.pk), *argv, command=self._command(validator))
        assert validator.seen == [{"meta": {"ids": ["1"]}, "ids": [1, 2], "on": False}]


# --- from argv, as manage.py runs it -------------------------------------------------------------


@pytest.mark.usefixtures("keep_the_test_connection")
class TestFromArgv:
    """``run_from_argv``: a ``CommandError``'s message to stderr, its code to ``sys.exit``."""

    def argv_exit(
        self, capsys: pytest.CaptureFixture[str], *argv: str
    ) -> tuple[int | str | None, str, str]:
        with pytest.raises(SystemExit) as caught:
            notes.Command().run_from_argv(["manage.py", "notes", "--skip-checks", *argv])
        out, err = capsys.readouterr()
        return caught.value.code, out, err

    def test_success_exits_by_returning(
        self, capsys: pytest.CaptureFixture[str], owner: Any
    ) -> None:
        notes.Command().run_from_argv(
            ["manage.py", "notes", "--skip-checks", "ping", "--as-user", str(owner.pk)]
        )
        assert capsys.readouterr().out == '"pong"\n'

    @pytest.mark.parametrize(
        ("argv", "code"),
        [
            (("ping",), 2),
            ((), 2),
            (("--explain", "ping", "--as-user", "1"), 2),
            (("ping", "--as-user", "999"), 5),
            (("refuse", "--as-user", "{owner}", "--kind", "bogus"), 3),
            (("refuse", "--as-user", "{owner}", "--kind", "conflict"), 7),
            (("refuse", "--as-user", "{owner}", "--kind", "input"), 8),
            (("refuse", "--as-user", "{owner}", "--kind", "other"), 9),
            (("rename-note", "--as-user", "{owner}", "--pk", "999", "--title", "x"), 6),
        ],
    )
    def test_each_refusal_exits_with_its_code(
        self, capsys: pytest.CaptureFixture[str], owner: Any, argv: tuple[str, ...], code: int
    ) -> None:
        actual, out, err = self.argv_exit(capsys, *(a.format(owner=owner.pk) for a in argv))
        assert actual == code
        assert out == ""
        assert err

    def test_a_refusal_is_written_once_to_stderr(
        self, capsys: pytest.CaptureFixture[str], other: Any, note: Note
    ) -> None:
        code, _, err = self.argv_exit(
            capsys, "rename-note", "--as-user", str(other.pk), "--pk", str(note.pk), "--title", "x"
        )
        assert (code, err) == (4, "CommandError: Only the note's owner may change it.\n")

    def test_a_usage_error_prints_the_usage(self, capsys: pytest.CaptureFixture[str]) -> None:
        _, _, err = self.argv_exit(capsys, "ping")
        assert err.startswith("usage: manage.py notes ping")


CONTRIB_APPS = ["django.contrib.contenttypes", "django.contrib.auth"]
TEST_APPS = ["tests.commands_app", "tests.dispatch_app"]


def test_manage_py_exits_with_the_code_and_runs_the_system_check() -> None:
    """A real ``manage.py`` run in a fresh interpreter: system checks on, Django's own exit."""
    completed = run_project(
        [*CONTRIB_APPS, "django_spec_cli", *TEST_APPS],
        """
django.setup()
from django.core.management import call_command, execute_from_command_line
call_command("migrate", verbosity=0, run_syncdb=True)
execute_from_command_line(["manage.py", "notes", "ping", "--as-user", "999"])
""",
    )
    assert completed.returncode == 5, completed.stderr
    assert "(django_spec_cli.W001) 'ping' in manage.py notes authorizes nothing" in (
        completed.stderr
    )
    assert completed.stderr.endswith("CommandError: No principal with identifier '999'.\n")


def test_a_command_runs_with_neither_package_s_app_installed() -> None:
    """The page's claim: listing ``django_spec_cli`` adds the check and nothing it needs."""
    completed = run_project(
        [*CONTRIB_APPS, *TEST_APPS],
        """
django.setup()
from django.apps import apps
assert not apps.is_installed("django_spec_cli")
assert not apps.is_installed("django_service_specs")
from django.contrib.auth import get_user_model
from django.core.management import call_command, execute_from_command_line
call_command("migrate", verbosity=0, run_syncdb=True)
user = get_user_model().objects.create_user("ada")
execute_from_command_line(["manage.py", "notes", "ping", "--as-user", str(user.pk)])
""",
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == '"pong"\n'
    assert "W001" not in completed.stderr


# --- a file --------------------------------------------------------------------------------------


class Terminal(io.TextIOWrapper):
    def isatty(self) -> bool:
        return True


class TestAFileSpec:
    """A spec presenting a ``FileResult`` writes its bytes, never JSON Lines or a table."""

    PDF = b"%PDF\x00\xff\n"

    def _command(self, made: list[str] | None = None, **declared: Any) -> SpecCommand:
        calls = [] if made is None else made

        def export() -> bytes:
            calls.append("export")
            return self.PDF

        presenter = FilePresenter("application/pdf", filename="report.pdf")
        spec = ServiceSpec(
            service=export, permissions=[Unrestricted()], presenter=presenter, **declared
        )
        return command_over(registry_of(export=spec, ping=open_spec(lambda: "pong")))

    def _piped(self, *argv: str, command: SpecCommand, stdout: Any = None) -> tuple[bytes, str]:
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding="utf-8") if stdout is None else stdout
        err = io.StringIO()
        call_command(command, *argv, stdout=out, stderr=err)
        out.flush()
        return raw.getvalue(), err.getvalue()

    def test_piped_stdout_receives_the_exact_bytes_and_stderr_the_name(self, owner: Any) -> None:
        out, err = self._piped("export", "--as-user", str(owner.pk), command=self._command())
        assert out == self.PDF
        assert err == "report.pdf (application/pdf, 7 bytes)\n"

    def test_output_file_writes_the_bytes_and_stdout_gets_none(
        self, owner: Any, tmp_path: Any
    ) -> None:
        target = tmp_path / "out.bin"
        argv = ("export", "--as-user", str(owner.pk), "--output-file", str(target))
        out, err = self._piped(*argv, command=self._command())
        assert (target.read_bytes(), out) == (self.PDF, b"")
        assert err == "report.pdf (application/pdf, 7 bytes)\n"

    def test_output_file_replaces_what_is_there(self, owner: Any, tmp_path: Any) -> None:
        target = tmp_path / "out.bin"
        target.write_bytes(b"older and longer than the new file")
        argv = ("export", "--as-user", str(owner.pk), "--output-file", str(target))
        self._piped(*argv, command=self._command())
        assert target.read_bytes() == self.PDF

    def test_a_terminal_without_output_file_is_refused_and_nothing_runs(self, owner: Any) -> None:
        made: list[str] = []
        raw = io.BytesIO()
        terminal = Terminal(raw, encoding="utf-8")
        argv = ("export", "--as-user", str(owner.pk))
        with pytest.raises(CommandError, match="stdout is a terminal: pass --output-file PATH"):
            self._piped(*argv, command=self._command(made), stdout=terminal)
        assert (made, raw.getvalue()) == ([], b"")

    def test_a_terminal_with_output_file_writes_it(self, owner: Any, tmp_path: Any) -> None:
        target = tmp_path / "out.bin"
        raw = io.BytesIO()
        argv = ("export", "--as-user", str(owner.pk), "--output-file", str(target))
        terminal = Terminal(raw, encoding="utf-8")
        self._piped(*argv, command=self._command(), stdout=terminal)
        assert (target.read_bytes(), raw.getvalue()) == (self.PDF, b"")

    @pytest.mark.parametrize("flag", ["--table", "--json"])
    def test_a_format_flag_is_refused_and_nothing_runs(self, owner: Any, flag: str) -> None:
        made: list[str] = []
        with pytest.raises(CommandError, match=f"export writes a file, so {flag} does not apply"):
            self._piped("export", "--as-user", str(owner.pk), flag, command=self._command(made))
        assert made == []

    @override_settings(SPEC_CLI_OUTPUT="xml")
    def test_the_output_setting_is_not_read(self, owner: Any) -> None:
        # A setting the table route refuses outright: reading it would raise here.
        out, _ = self._piped("export", "--as-user", str(owner.pk), command=self._command())
        assert out == self.PDF

    def test_a_stdout_that_takes_no_bytes_is_refused_and_nothing_runs(self, owner: Any) -> None:
        made: list[str] = []
        with pytest.raises(CommandError, match="stdout takes no bytes: pass --output-file PATH"):
            run("export", "--as-user", str(owner.pk), command=self._command(made))
        assert made == []

    def test_the_filename_is_never_joined_to_a_path(
        self, owner: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        self._piped(
            "export",
            "--as-user",
            str(owner.pk),
            "--output-file",
            "out.bin",
            command=self._command(),
        )
        assert sorted(p.name for p in tmp_path.iterdir()) == ["out.bin"]

    @pytest.mark.parametrize("where", ["", "missing/out.bin"], ids=["a-directory", "no-directory"])
    def test_a_path_that_names_no_writable_file_is_refused_and_nothing_runs(
        self, owner: Any, tmp_path: Any, where: str
    ) -> None:
        made: list[str] = []
        argv = ("export", "--as-user", str(owner.pk), "--output-file", str(tmp_path / where))
        with pytest.raises(CommandError, match="is a directory, or its directory does not exist"):
            self._piped(*argv, command=self._command(made))
        assert (made, list(tmp_path.iterdir())) == ([], [])

    def test_a_terminal_is_refused_before_the_user_is_looked_up(self) -> None:
        terminal = Terminal(io.BytesIO(), encoding="utf-8")
        with pytest.raises(CommandError, match="stdout is a terminal"):
            self._piped("export", "--as-user", "999", command=self._command(), stdout=terminal)

    def test_a_refused_run_leaves_the_file_there_as_it_was(self, owner: Any, tmp_path: Any) -> None:
        target = tmp_path / "out.bin"
        target.write_bytes(b"old")
        spec = ServiceSpec(
            service=functools.partial(_refuse, ServiceValidationError("No export today.")),
            permissions=[Unrestricted()],
            presenter=FilePresenter("application/pdf", filename="report.pdf"),
        )
        argv = ("export", "--as-user", str(owner.pk), "--output-file", str(target))
        with pytest.raises(CommandError, match="No export today."):
            self._piped(*argv, command=command_over(registry_of(export=spec)))
        assert target.read_bytes() == b"old"

    def test_nothing_found_writes_nothing_and_creates_no_file(
        self, owner: Any, tmp_path: Any
    ) -> None:
        spec = ServiceSpec(
            service=lambda: None,
            permissions=[Unrestricted()],
            presenter=FilePresenter("application/pdf", filename="report.pdf"),
            allow_none=True,
        )
        target = tmp_path / "out.bin"
        command = command_over(registry_of(export=spec))
        argv = ("export", "--as-user", str(owner.pk))
        assert self._piped(*argv, command=command) == (b"", "")
        assert self._piped(*argv, "--output-file", str(target), command=command) == (b"", "")
        assert not target.exists()

    def test_help_offers_output_file_and_lists_no_format(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        text = help_of(capsys, "export", command=self._command())
        assert "--output-file PATH" in text
        assert "application/pdf" in text
        assert "--table" not in text
        assert "--json" not in text

    def test_help_wraps_with_many_options(self, capsys: pytest.CaptureFixture[str]) -> None:
        # A wrapped usage line asserts in Python 3.12.0's argparse when hidden flags share a group.
        reads = Parameters.of(*(Parameter(f"long_option_number_{i}", "string") for i in range(8)))
        spec = ServiceSpec(
            service=lambda **_: b"",
            permissions=[Unrestricted()],
            reads=reads,
            presenter=FilePresenter("text/plain", filename="a.txt"),
        )
        text = help_of(capsys, "export", command=command_over(registry_of(export=spec)))
        assert "--long-option-number-7" in text
        assert "--output-file PATH" in text

    def test_a_percent_sign_in_the_content_type_is_help_text(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        spec = ServiceSpec(
            service=lambda: b"",
            permissions=[Unrestricted()],
            presenter=FilePresenter("text/plain; q=100%", filename="a.txt"),
        )
        text = help_of(capsys, "export", command=command_over(registry_of(export=spec)))
        assert "text/plain; q=100% file" in text

    def test_another_spec_of_the_command_writes_json_lines(self, owner: Any) -> None:
        assert run("ping", "--as-user", str(owner.pk), command=self._command()) == '"pong"\n'

    def test_only_a_file_spec_owns_output_file(self) -> None:
        reads = Parameters.of(Parameter("output_file", "string"))
        plain = echo_spec(Parameter("output_file", "string"))
        command_over(registry_of(echo=plain)).create_parser("manage.py", "notes")
        filed = ServiceSpec(
            service=lambda **_: b"",
            permissions=[Unrestricted()],
            reads=reads,
            presenter=FilePresenter("text/plain", filename="a.txt"),
        )
        with pytest.raises(ImproperlyConfigured, match="--output-file"):
            command_over(registry_of(export=filed)).create_parser("manage.py", "notes")

    def test_a_file_the_kernel_refuses_is_refused_for_its_spec_alone(self, owner: Any) -> None:
        command = self._command(returns_many=True)
        with pytest.raises(ImproperlyConfigured, match="is declared returns_many"):
            run("export", "--as-user", str(owner.pk), command=command)
        assert run("ping", "--as-user", str(owner.pk), command=command) == '"pong"\n'


def _refuse(error: Exception) -> None:
    raise error


# --- --tui ---------------------------------------------------------------------------------------


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[SpecTui]:
    """Each ``SpecTui`` a run opens, recorded in place of running it."""
    apps: list[SpecTui] = []
    monkeypatch.setattr(SpecTui, "run", lambda self, *a, **k: apps.append(self))
    return apps


def _unloaded(monkeypatch: pytest.MonkeyPatch, *prefixes: str) -> None:
    for name in [name for name in sys.modules if name.startswith(prefixes)]:
        monkeypatch.delitem(sys.modules, name)


class TestTui:
    def test_it_opens_every_entry_as_the_principal(self, owner: Any, opened: list[SpecTui]) -> None:
        assert run("--tui", "--as-user", str(owner.pk)) == ""
        [app] = opened
        assert list(app.entries) == [
            "rename-note",
            "list-notes",
            "schedule",
            "refuse",
            "retitle",
            "ping",
            "my-notes",
        ]
        assert app.principal == owner
        assert app.refusals == {}
        assert app.title == "manage.py notes"

    def test_with_an_impersonator_every_call_is_the_two_people_s(
        self, owner: Any, other: Any, opened: list[SpecTui]
    ) -> None:
        run("--tui", "--as-user", str(owner.pk), "--impersonator", str(other.pk))
        assert opened[0].principal == Impersonating(actor=other, subject=owner)

    def test_it_reads_the_two_as_call_command_keywords(
        self, owner: Any, other: Any, opened: list[SpecTui]
    ) -> None:
        call_command("notes", "--tui", as_user=str(owner.pk), impersonator=str(other.pk))
        assert opened[0].principal == Impersonating(actor=other, subject=owner)

    @pytest.mark.parametrize("value", ["999", ""], ids=["no-row", "empty"])
    def test_an_impersonator_nobody_can_be_opens_nothing(
        self, owner: Any, value: str, opened: list[SpecTui]
    ) -> None:
        error = refused("--tui", "--as-user", str(owner.pk), "--impersonator", value)
        assert error.returncode == int(ExitCode.PRINCIPAL_UNAVAILABLE)
        assert not opened

    def test_both_kinds_of_declaration_refusal_are_handed_over(
        self, owner: Any, opened: list[SpecTui]
    ) -> None:
        specs = {
            entry.name: entry.spec
            for source in (
                TestADeclarationTheKernelRefuses()._command(),
                TestAFieldDeclaredOnlyUnderCliThatTheKernelRefuses._command(),
            )
            for entry in source.registry
        }
        run("--tui", "--as-user", str(owner.pk), command=command_over(registry_of(**specs)))
        assert opened[0].refusals == {
            "echo": TestADeclarationTheKernelRefuses.REFUSAL,
            "bad": TestAFieldDeclaredOnlyUnderCliThatTheKernelRefuses.REFUSAL,
        }

    def test_a_project_s_lookup_names_the_principal(
        self, owner: Any, opened: list[SpecTui]
    ) -> None:
        def resolve_as_user(self: SpecCommand, value: str) -> Any:
            return get_user_model().objects.get(username=value)

        command = command_over(notes.registry, resolve_as_user=resolve_as_user)
        run("--tui", "--as-user", "ada", command=command)
        assert opened[0].principal == owner

    @pytest.mark.parametrize("as_user", ["999", "anonymous"])
    def test_a_principal_nobody_can_sign_in_as_is_refused(
        self, as_user: str, opened: list[SpecTui]
    ) -> None:
        def resolve_as_user(self: SpecCommand, value: str) -> Any:
            return (
                AnonymousUser() if value == "anonymous" else notes.Command().resolve_as_user(value)
            )

        command = command_over(notes.registry, resolve_as_user=resolve_as_user)
        error = refused("--tui", "--as-user", as_user, command=command)
        assert error.returncode == int(ExitCode.PRINCIPAL_UNAVAILABLE)
        assert not opened

    @pytest.mark.parametrize(
        ("argv", "message"),
        [
            (["--as-user", "1", "ping", "--as-user", "1"], "--tui runs no spec from the command"),
            (["--explain", "--as-user", "1"], "--tui runs no spec from the command line"),
            ([], "--tui needs --as-user USER"),
            (["--impersonator", "1"], "--tui needs --as-user USER"),
        ],
        ids=["spec-name", "explain", "no-as-user", "impersonator-alone"],
    )
    def test_a_line_it_cannot_open_is_a_usage_error(
        self, argv: list[str], message: str, opened: list[SpecTui]
    ) -> None:
        assert message in str(refused("--tui", *argv))
        assert not opened

    @pytest.mark.parametrize("missing", ["textual", "rich"])
    def test_without_the_extra_it_names_the_extra(
        self, monkeypatch: pytest.MonkeyPatch, missing: str
    ) -> None:
        _unloaded(monkeypatch, "django_spec_cli.tui", "textual", "rich")
        monkeypatch.setitem(sys.modules, missing, None)
        error = refused("--tui", "--as-user", "1")
        assert str(error) == "--tui needs the tui extra: pip install 'django-spec-cli[tui]'."
        assert isinstance(error.__cause__, ImportError)

    def test_an_import_error_of_its_own_is_left_to_propagate(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Only Textual missing means the extra; a broken module of the package is a bug.
        _unloaded(monkeypatch, "django_spec_cli.tui")
        monkeypatch.setitem(sys.modules, "django_spec_cli.tui.spec_tui", None)
        with pytest.raises(ImportError) as caught:
            run("--tui", "--as-user", "1")
        assert caught.value.name == "django_spec_cli.tui.spec_tui"

    def test_with_no_stylesheet_named_none_is_handed_over(
        self, owner: Any, opened: list[SpecTui]
    ) -> None:
        run("--tui", "--as-user", str(owner.pk))
        assert opened[0].css_path == []

    def test_a_relative_stylesheet_is_read_beside_the_command_s_module(
        self, owner: Any, opened: list[SpecTui]
    ) -> None:
        # This module is tests/test_spec_command.py, so the path is tests/tui/consumer.tcss.
        command = command_over(notes.registry, tui_css="tui/consumer.tcss")
        run("--tui", "--as-user", str(owner.pk), command=command)
        assert opened[0].css_path == [Path(__file__).parent / "tui" / "consumer.tcss"]

    def test_an_absolute_stylesheet_is_read_where_it_is(
        self, owner: Any, opened: list[SpecTui], tmp_path: Path
    ) -> None:
        css = tmp_path / "ops.tcss"
        css.write_text("Screen { background: black; }")
        run("--tui", "--as-user", str(owner.pk), command=command_over(notes.registry, tui_css=css))
        assert opened[0].css_path == [css]

    def test_a_stylesheet_that_is_no_file_is_refused_before_anyone_is_looked_up(
        self, opened: list[SpecTui]
    ) -> None:
        looked_up: list[str] = []

        def resolve_as_user(self: SpecCommand, value: str) -> Any:
            looked_up.append(value)
            raise PrincipalUnavailable("nobody")

        command = command_over(
            notes.registry, tui_css="tui/missing.tcss", resolve_as_user=resolve_as_user
        )
        with pytest.raises(ImproperlyConfigured) as caught:
            run("--tui", "--as-user", "1", command=command)
        missing = Path(__file__).parent / "tui" / "missing.tcss"
        assert str(caught.value) == (
            f"tests.test_spec_command.Command.tui_css is 'tui/missing.tcss', and "
            f"{str(missing)!r} is no file."
        )
        assert not looked_up
        assert not opened

    def test_a_spec_parameter_named_tui_is_its_subcommand_s_option(
        self, owner: Any, opened: list[SpecTui]
    ) -> None:
        command = command_over(registry_of(echo=echo_spec(Parameter("tui", "string"))))
        assert run("echo", "--as-user", str(owner.pk), "--tui", "x", command=command) == (
            '{"tui":"x"}\n'
        )
        run("--tui", "--as-user", str(owner.pk), command=command)
        assert list(opened[0].entries) == ["echo"]


class _Refuses(PermissionCheck):
    def has_permission(self, principal: Any, spec: Any) -> bool:
        return False


def _scoped_notes_spec(
    permissions: list[Any] | None = None, asked: list[int] | None = None
) -> SelectorSpec:
    def scope(*, view: Any) -> dict[str, Any]:
        return {"note_pk": view.kwargs["id"]}

    def one_note(*, user: Any, note_pk: int) -> Any:
        return Note.objects.filter(pk=note_pk, owner=user)

    def view_of(*, user: Any, arguments: Any) -> dict[str, Any]:
        if asked is not None:
            asked.append(arguments["id"])
        get_object_or_404(Note.objects.filter(owner=user), pk=arguments["id"])
        return {"view": SimpleNamespace(kwargs={"id": arguments["id"]})}

    return SelectorSpec(
        kind=SelectorKind.LIST,
        selector=one_note,
        kwargs=scope,
        permissions=permissions or [notes.IsSignedIn()],
        presenter=DataclassPresenter(notes.NoteOut),
        context_arguments=ContextArguments(
            parameters=Parameters.of(Parameter("id", "integer", required=True)), build=view_of
        ),
    )


def _scoped_notes() -> Any:
    return command_over(registry_of(one_note=_scoped_notes_spec()))


class TestContextArguments:
    def test_a_provider_reading_the_view_gets_the_value_of_the_flag(
        self, owner: Any, note: Note
    ) -> None:
        Note.objects.create(owner=owner, title="other")
        out = run(
            "one-note", "--as-user", str(owner.pk), "--id", str(note.pk), command=_scoped_notes()
        )
        assert lines(out) == [{"id": note.pk, "title": "draft"}]

    def test_the_argument_is_an_option_the_command_requires(
        self, owner: Any, capsys: pytest.CaptureFixture[str]
    ) -> None:
        help_text = help_of(capsys, "one-note", command=_scoped_notes())
        assert any(
            "--id INTEGER" in line and "(required)" in line for line in help_text.splitlines()
        )
        error = refused("one-note", "--as-user", str(owner.pk), command=_scoped_notes())
        assert "id: This field is required." in str(error)
        assert error.returncode == int(ExitCode.INVALID_ARGUMENTS)

    def test_a_row_the_caller_cannot_see_is_not_found(self, other: Any, note: Note) -> None:
        error = refused(
            "one-note", "--as-user", str(other.pk), "--id", str(note.pk), command=_scoped_notes()
        )
        assert str(error) == "Not found."
        assert error.returncode == int(ExitCode.NOT_FOUND)

    def test_build_runs_before_the_check_and_a_refused_caller_is_not_permitted(
        self, owner: Any, note: Note
    ) -> None:
        asked: list[int] = []
        spec = _scoped_notes_spec(permissions=[_Refuses()], asked=asked)
        command = command_over(registry_of(one_note=spec))
        error = refused(
            "one-note", "--as-user", str(owner.pk), "--id", str(note.pk), command=command
        )
        assert error.returncode == int(ExitCode.NOT_PERMITTED)
        error = refused("one-note", "--as-user", str(owner.pk), "--id", "9999", command=command)
        assert error.returncode == int(ExitCode.NOT_FOUND)
        assert asked == [note.pk, 9999]


def _invoice_spec() -> ServiceSpec:
    return echo_spec(
        Parameter("sent", "boolean", required=True),
        Parameter("region", "string"),
        Parameter("json", "string"),
        Parameter("title", "string"),
    )


INVOICE_BINDING = ServerArguments(values={"sent": False}, withheld=frozenset({"region", "json"}))


def _bound_command(binding: ServerArguments = INVOICE_BINDING, **attributes: Any) -> SpecCommand:
    registry = registry_of(list_invoices=_invoice_spec(), ping=open_spec(lambda: "pong"))
    return command_over(registry, server_arguments={"list_invoices": binding}, **attributes)


def _place_command(name: str, default: Any, withheld: str) -> SpecCommand:
    """A command withholding ``withheld`` from ``name``, an object or a list of them."""
    secret = Parameter("secret", "string")
    geo = Parameter("geo", "object", fields=Parameters.of(Parameter("lat", "string"), secret))
    inside = Parameters.of(Parameter("city", "string"), geo, secret)
    shape: dict[str, Any] = (
        {"type": "array", "items": inside}
        if name == "lines"
        else {"type": "object", "fields": inside}
    )
    spec = echo_spec(Parameter(name, required=True, default=default, **shape))
    binding = ServerArguments(withheld=frozenset({withheld}))
    return command_over(registry_of(place=spec), server_arguments={"place": binding})


class TestServerArguments:
    def test_a_bound_value_reaches_the_callable_and_is_not_asked_for(self, owner: Any) -> None:
        out = run(
            "list-invoices", "--as-user", str(owner.pk), "--title", "a", command=_bound_command()
        )
        assert lines(out) == [{"sent": False, "title": "a"}]

    def test_a_bound_value_outranks_what_the_caller_sent(
        self, owner: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # No option can send either, so the parse is what is made to answer them.
        monkeypatch.setattr(
            "django_spec_cli.spec_command.parsed_arguments",
            lambda namespace, parameters: {"sent": "true", "region": "eu", "title": "a"},
        )
        out = run("list-invoices", "--as-user", str(owner.pk), command=_bound_command())
        assert lines(out) == [{"sent": False, "title": "a"}]

    @pytest.mark.parametrize("option", ["--sent", "--no-sent", "--region"])
    def test_typing_a_bound_or_withheld_name_is_a_usage_error(
        self, owner: Any, option: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        argv = ["manage.py", "notes", "--skip-checks", "list-invoices", "--as-user", str(owner.pk)]
        with pytest.raises(SystemExit) as caught:
            _bound_command().run_from_argv([*argv, option])
        assert caught.value.code == 2
        assert f"unrecognized arguments: {option}" in capsys.readouterr().err

    def test_help_shows_neither_and_a_withheld_name_may_be_an_option_of_the_command_s(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        help_text = help_of(capsys, "list-invoices", command=_bound_command())
        assert "--title" in help_text
        assert "sent" not in help_text
        assert "region" not in help_text
        # Withheld, ``json`` claims no option; offered, it is refused as the command's own.
        with pytest.raises(ImproperlyConfigured, match="the option '--json' is the command's"):
            help_of(capsys, command=_bound_command(ServerArguments(values={"sent": False})))

    @pytest.mark.parametrize(
        ("path", "default"),
        [
            ("address.secret", {"city": "Riga", "secret": "hunter2"}),
            ("address.geo.secret", {"geo": {"lat": "57", "secret": "hunter2"}}),
            ("lines.secret", [{"city": "Riga"}, {"city": "Oslo", "secret": "hunter2"}]),
            ("lines.geo.secret", ({"geo": {"secret": "hunter2"}},)),
        ],
        ids=["object", "deeper", "list", "through-a-list"],
    )
    def test_help_shows_no_default_holding_a_withheld_field(
        self, path: str, default: Any, capsys: pytest.CaptureFixture[str]
    ) -> None:
        name = path.partition(".")[0]
        command = _place_command(name, default, path)
        help_text = help_of(capsys, "place", command=command)
        assert f"--{name} JSON" in help_text
        assert "secret" not in help_text
        assert "hunter2" not in help_text
        assert "default:" not in help_text
        # The parameter still declares one, so leaving it out is no mistake.
        assert "required" not in help_text

    @pytest.mark.parametrize(
        ("default", "shown"),
        [({"city": "Riga"}, '{"city": "Riga"}'), ({1: "one"}, '{"1": "one"}')],
        ids=["without-the-field", "one-the-schema-does-not-state"],
    )
    def test_help_shows_a_default_that_does_not_hold_the_withheld_field(
        self, default: Any, shown: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        command = _place_command("address", default, "address.secret")
        assert f"default: {shown}" in " ".join(help_of(capsys, "place", command=command).split())

    def test_a_withheld_field_the_caller_sends_does_not_reach_the_callable(
        self, owner: Any
    ) -> None:
        command = _place_command("address", {"city": "Riga"}, "address.secret")
        sent = '{"city": "Oslo", "secret": "mine"}'
        out = run("place", "--as-user", str(owner.pk), "--address", sent, command=command)
        assert lines(out) == [{"address": {"city": "Oslo"}}]

    def test_the_epilog_does_not_name_a_withheld_file(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        registry = registry_of(upload=echo_spec(Parameter("scan", "file")))
        assert "cannot send: scan." in help_of(capsys, "upload", command=command_over(registry))
        withheld = {"upload": ServerArguments(withheld=frozenset({"scan"}))}
        command = command_over(registry, server_arguments=withheld)
        assert "scan" not in help_of(capsys, "upload", command=command)

    def test_a_spec_with_no_binding_is_served_as_before(self, owner: Any) -> None:
        assert run("ping", "--as-user", str(owner.pk), command=_bound_command()) == '"pong"\n'
        assert dict(SpecCommand.server_arguments) == {}

    def test_a_key_naming_no_entry_is_refused_when_the_command_is_built(self) -> None:
        binding = {"list-invoices": INVOICE_BINDING, "nope": INVOICE_BINDING}
        command = command_over(registry_of(list_invoices=_invoice_spec()), server_arguments=binding)
        with pytest.raises(ImproperlyConfigured) as caught:
            command.create_parser("manage.py", "notes")
        assert "['list-invoices', 'nope']" in str(caught.value)
        assert "server_arguments" in str(caught.value)

    @pytest.mark.parametrize(
        ("spec", "binding", "reason"),
        [
            (
                _scoped_notes_spec(),
                ServerArguments(values={"id": 1}),
                "The context arguments ['id'] are names",
            ),
            (
                _scoped_notes_spec(),
                ServerArguments(withheld=frozenset({"id"})),
                "The context arguments ['id'] are names",
            ),
            (
                echo_spec(Parameter("title", "string")),
                ServerArguments(values={"nope": 1}),
                "names nope, which the spec does not",
            ),
            (
                echo_spec(Parameter("tenant", "string", reflected=True)),
                ServerArguments(values={"tenant": "acme"}),
                "names tenant, a reflected read which a registered pool seed fills",
            ),
        ],
        ids=["bound-context", "withheld-context", "undeclared", "seeded"],
    )
    def test_a_binding_the_kernel_refuses_is_refused_for_its_spec_alone(
        self,
        owner: Any,
        capsys: pytest.CaptureFixture[str],
        spec: ServiceSpec | SelectorSpec,
        binding: ServerArguments,
        reason: str,
    ) -> None:
        command = command_over(
            registry_of(one_note=spec, ping=open_spec(lambda: "pong")),
            server_arguments={"one_note": binding},
            pool_seeds=DEFAULT_POOL_SEEDS.extend(tenant=lambda: "acme"),
        )
        help_text = " ".join(help_of(capsys, "one-note", command=command).split())
        assert reason in help_text
        with pytest.raises(ImproperlyConfigured) as caught:
            run("one-note", "--as-user", str(owner.pk), command=command)
        assert str(caught.value).startswith("'one_note' in manage.py ")
        assert reason in str(caught.value)
        assert run("ping", "--as-user", str(owner.pk), command=command) == '"pong"\n'

    def test_a_bound_value_is_checked_against_what_the_spec_declares_to_this_command(
        self, owner: Any
    ) -> None:
        # ``check_server_arguments`` reads the declaration made to no call, which takes "abc".
        coded = replace(open_spec(lambda *, data: data), validator=CodedUnderCli())
        command = command_over(
            registry_of(coded=coded, ping=open_spec(lambda: "pong")),
            server_arguments={"coded": ServerArguments(values={"code": "abc"})},
        )
        command.create_parser("manage.py", "notes")
        assert list(command._refused_by_declaration) == ["coded"]
        with pytest.raises(ImproperlyConfigured, match="'coded' in manage.py .*code"):
            run("coded", "--as-user", str(owner.pk), command=command)
        assert run("ping", "--as-user", str(owner.pk), command=command) == '"pong"\n'

    def test_the_screens_are_handed_the_bindings_and_the_refusal(
        self, owner: Any, opened: list[SpecTui]
    ) -> None:
        bindings = {"one_note": ServerArguments(values={"id": 1})}
        command = command_over(
            registry_of(one_note=_scoped_notes_spec()), server_arguments=bindings
        )
        run("--tui", "--as-user", str(owner.pk), command=command)
        assert opened[0].server_arguments == bindings
        assert "The context arguments ['id']" in opened[0].refusals["one_note"]


def test_building_the_parser_imports_no_textual() -> None:
    """Textual is the extra's: a command that never takes ``--tui`` must not load it."""
    completed = run_project(
        [*CONTRIB_APPS, "django_spec_cli", *TEST_APPS],
        """
django.setup()
import sys
from django.core.management import load_command_class
load_command_class("tests.commands_app", "notes").create_parser("manage.py", "notes")
assert "django_spec_cli.spec_command" in sys.modules
assert "textual" not in sys.modules, "building the parser imported textual"
""",
    )
    assert completed.returncode == 0, completed.stderr
