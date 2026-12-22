from __future__ import annotations

import io
import re
import shlex
from pathlib import Path
from typing import Any

import pytest
from django.core.checks import Warning
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django_service_specs import UnguardedReason, UnguardedSpec

from django_spec_cli.check_unguarded_specs import check_unguarded_specs
from django_spec_cli.report.unguarded_message import unguarded_message
from docs.examples import commands
from tests.dispatch_app.models import Note

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("keep_the_test_connection")]

PAGE = Path(__file__).resolve().parents[2] / "docs" / "index.md"
PROMPT = "$ python manage.py notes "
RETITLE_ARGV = "retitle --as-user 1 --title Final"


def _runs() -> list[tuple[str, list[str], int]]:
    """Each command line the page shows: its argv, the lines printed under it, its exit status."""
    runs: list[tuple[str, list[str], int]] = []
    for block in re.findall(r"```console\n(.*?)```", PAGE.read_text(), re.S):
        shown = iter(block.splitlines())
        for line in shown:
            if line == "$ echo $?":
                argv, printed, _ = runs[-1]
                runs[-1] = (argv, printed, int(next(shown)))
            elif line.startswith("$ "):
                assert line.startswith(PROMPT), line
                runs.append((line.removeprefix(PROMPT), [], 0))
            else:
                runs[-1][1].append(line)
    return runs


RUNS = _runs()


@pytest.fixture
def world(django_user_model: Any, settings: Any) -> None:
    """The page's world: 1 is ada, who is staff, 2 is grace, and ada owns notes 1 and 2."""
    settings.SERVICE_SPECS_IMPERSONATION_POLICY = "docs.examples.commands.may_impersonate"
    ada = django_user_model.objects.create_user(pk=1, username="ada", is_staff=True)
    django_user_model.objects.create_user(pk=2, username="grace")
    Note.objects.create(pk=1, owner=ada, title="Draft")
    Note.objects.create(pk=2, owner=ada, title="Shopping")


def test_the_page_shows_runs_of_every_outcome_it_documents() -> None:
    # A regex that stopped matching would leave every run below unchecked.
    assert len(RUNS) >= 8
    assert {status for _, _, status in RUNS} >= {0, 3, 4, 6}


@pytest.mark.parametrize(("argv", "printed", "status"), RUNS, ids=[r[0] for r in RUNS])
@pytest.mark.usefixtures("world")
def test_a_run_prints_and_exits_as_the_page_shows(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    argv: str,
    printed: list[str],
    status: int,
) -> None:
    # A page run changes the world only when shown succeeding, so each earlier write runs first.
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    for earlier, _, earlier_status in RUNS[: RUNS.index((argv, printed, status))]:
        if earlier_status == 0 and earlier.startswith("rename-note"):
            _run_from_argv(earlier)
    capsys.readouterr()
    assert _run_from_argv(argv) == status
    out, err = capsys.readouterr()
    assert (out + err).splitlines() == printed


def _run_from_argv(argv: str) -> int:
    # --skip-checks: this suite's project-wide check fails on other apps' models.
    command = commands.Command()
    try:
        command.run_from_argv(["manage.py", "notes", "--skip-checks", *shlex.split(argv)])
    except SystemExit as exit:
        return int(exit.code or 0)
    return 0


def test_the_explain_line_is_the_sentence_the_report_writes() -> None:
    expected = unguarded_message(UnguardedSpec("whoami", UnguardedReason.UNRESTRICTED), "notes")
    assert expected in PAGE.read_text().splitlines()


@pytest.mark.usefixtures("world")
def test_the_username_lookup_runs_as_the_user_it_names() -> None:
    out = io.StringIO()
    call_command(commands.ByUsername(), "whoami", "--as-user", "grace", stdout=out)
    assert out.getvalue() == '"grace"\n'
    with pytest.raises(CommandError) as caught:
        call_command(commands.ByUsername(), "whoami", "--as-user", "nobody")
    assert (caught.value.returncode, str(caught.value)) == (5, "No user named 'nobody'.")


def _refused_line() -> str:
    """The line the page prints for the W004 example: the one opening with its spec and command."""
    (line,) = [
        line
        for line in PAGE.read_text().splitlines()
        if line.startswith("'retitle' in manage.py drafts ")
    ]
    return line


def test_the_refused_spec_is_reported_as_w004_with_the_page_s_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The examples are no installed app, so the walk is pointed at the one command.
    check = "django_spec_cli.check_unguarded_specs"
    monkeypatch.setattr(f"{check}.get_commands", lambda: {"drafts": "yourapp"})
    monkeypatch.setattr(f"{check}.load_command_class", lambda app_name, name: commands.Drafts())
    assert check_unguarded_specs(None) == [
        Warning(
            _refused_line(),
            hint=(
                "Change the declaration as the message says. Until then a run of the spec "
                "is refused, whether or not django_spec_cli.W004 is silenced."
            ),
            obj=commands.Drafts,
            id="django_spec_cli.W004",
        )
    ]


@pytest.mark.usefixtures("world")
def test_a_run_of_the_refused_spec_raises_the_page_s_sentence() -> None:
    # The run the page names, which sends every option the spec declares, and is still refused.
    assert f"`manage.py drafts {RETITLE_ARGV}`" in PAGE.read_text()
    command = commands.Drafts()
    with pytest.raises(ImproperlyConfigured) as caught:
        command.run_from_argv(["manage.py", "drafts", "--skip-checks", *shlex.split(RETITLE_ARGV)])
    assert str(caught.value) == _refused_line()


@pytest.mark.usefixtures("world")
def test_the_file_runs_write_what_the_page_shows(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Run here rather than from the page: the page's first run is a shell redirect.
    page = PAGE.read_text()
    argv = "export-note --as-user 1 --note 2"
    assert f"$ python manage.py notes {argv} > note-2.txt\nnote-2.txt (text/plain, 8 bytes)" in page
    assert _run_from_argv(argv) == 0
    assert capsys.readouterr() == ("Shopping", "note-2.txt (text/plain, 8 bytes)\n")
    monkeypatch.chdir(tmp_path)
    assert _run_from_argv(f"{argv} --output-file note-2.txt") == 0
    assert f"{argv} --output-file note-2.txt\nnote-2.txt (text/plain, 8 bytes)" in page
    assert (tmp_path / "note-2.txt").read_text() == "Shopping"


@pytest.mark.usefixtures("world")
def test_whoami_is_the_user_named(capsys: pytest.CaptureFixture[str]) -> None:
    assert _run_from_argv("whoami --as-user 1") == 0
    assert capsys.readouterr().out == '"ada"\n'


@pytest.mark.usefixtures("world")
def test_the_shopping_command_answers_the_shared_spec_s_arguments_itself(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    argv = ["manage.py", "shopping", "--skip-checks", "list-notes", "--as-user", "1", "--json"]
    commands.Shopping().run_from_argv(argv)
    printed = capsys.readouterr().out
    page = PAGE.read_text()
    assert f"$ python manage.py shopping list-notes --as-user 1 --json\n{printed}" in page
    with pytest.raises(SystemExit) as caught:
        commands.Shopping().run_from_argv([*argv, "--search", "draft"])
    assert caught.value.code == 2
    line = capsys.readouterr().err.splitlines()[-1]
    assert line == "manage.py shopping: error: unrecognized arguments: --search draft"
    assert line in page


@pytest.mark.usefixtures("world")
def test_the_transport_example_reads_cli() -> None:
    out = io.StringIO()
    call_command(commands.Where(), "where", "--as-user", "1", stdout=out)
    assert out.getvalue() == '"cli"\n'
