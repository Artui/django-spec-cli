from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured, SynchronousOnlyOperation
from django_service_specs import (
    DispatchResult,
    Impersonating,
    InvalidArguments,
    NotPermitted,
    ServerArguments,
    ServiceSpec,
    SpecRegistry,
    Unrestricted,
    dispatch,
    present,
)
from textual.color import Color
from textual.widgets import OptionList, Static
from textual.worker import WorkerFailed

from django_spec_cli.tui.changelist_screen import ChangelistScreen
from django_spec_cli.tui.specs_screen import SpecsScreen
from tests.commands_app.management.commands import notes
from tests.dispatch_app.models import Note
from tests.tui.utils import app_over, entries_of
from tests.utils import CodedUnderCli

LIST_NOTES = entries_of(notes.registry)["list-notes"]


@pytest.fixture
def owner(django_user_model: Any) -> Any:
    owner = django_user_model.objects.create_user(username="ada")
    Note.objects.create(owner=owner, title="written by the test")
    return owner


@pytest.mark.django_db(transaction=True)
class TestOffTheLoop:
    async def test_a_dispatch_runs_in_a_thread_and_reads_the_row_the_test_wrote(
        self, owner: Any
    ) -> None:
        threads: list[int] = []

        def then(result: DispatchResult) -> Any:
            threads.append(threading.get_ident())
            return present(LIST_NOTES.spec, result)

        app = app_over(notes.registry, owner)
        async with app.run_test():
            rows = await app.call_off_loop(LIST_NOTES, {}, then).wait()
        assert [row["title"] for row in rows] == ["written by the test"]
        assert threads != [threading.get_ident()]

    async def test_the_same_dispatch_on_the_loop_is_refused_by_the_orm(self, owner: Any) -> None:
        # What the thread is for: the loop is no place for a sync ORM call.
        with pytest.raises(SynchronousOnlyOperation):
            present(LIST_NOTES.spec, dispatch(LIST_NOTES.spec, principal=owner, arguments={}))

    async def test_the_server_s_value_outranks_the_arguments_a_screen_hands_over(
        self, owner: Any
    ) -> None:
        bindings = {"list_notes": ServerArguments(values={"search": "nothing like it"})}
        app = app_over(notes.registry, owner, server_arguments=bindings)
        async with app.run_test():
            worker = app.call_off_loop(LIST_NOTES, {"search": "written"}, lambda r: list(r.value))
            assert await worker.wait() == []

    async def test_a_bound_value_is_checked_against_what_the_spec_declares_to_the_screens(
        self, owner: Any
    ) -> None:
        spec = ServiceSpec(
            service=lambda *, data: data, permissions=[Unrestricted()], validator=CodedUnderCli()
        )
        coded = SpecRegistry()
        coded.register("coded", spec)
        bindings = {"coded": ServerArguments(values={"code": "abc"})}
        app = app_over(coded, owner, server_arguments=bindings)
        async with app.run_test():
            worker = app.call_off_loop(coded.get("coded"), {}, lambda result: result)
            with pytest.raises(WorkerFailed) as caught:
                await worker.wait()
        assert isinstance(caught.value.error, ImproperlyConfigured)

    async def test_a_refusal_reaches_whoever_waits(self, owner: Any) -> None:
        app = app_over(notes.registry, owner)
        async with app.run_test():
            worker = app.call_off_loop(LIST_NOTES, {"nope": 1}, lambda result: result)
            with pytest.raises(WorkerFailed) as caught:
                await worker.wait()
        assert isinstance(caught.value.error, InvalidArguments)


@pytest.mark.django_db(transaction=True)
class TestAnImpersonation:
    @pytest.mark.parametrize("allowed", [True, False])
    async def test_the_policy_is_asked_and_the_actor_read_on_each_call(
        self, owner: Any, django_user_model: Any, settings: Any, allowed: bool
    ) -> None:
        def who(*, user: Any, impersonator: Any) -> tuple[str, str]:
            return user.username, impersonator.username

        settings.SERVICE_SPECS_IMPERSONATION_POLICY = "tests.tui.utils.staff_may_impersonate"
        actor = django_user_model(pk=owner.pk + 1, username="sam", is_staff=allowed)
        registry = SpecRegistry()
        registry.register("who", ServiceSpec(service=who, permissions=[Unrestricted()]))
        app = app_over(registry, Impersonating(actor=actor, subject=owner))
        async with app.run_test():
            worker = app.call_off_loop(registry.get("who"), {}, lambda result: result.value)
            if allowed:
                assert await worker.wait() == ("ada", "sam")
                return
            with pytest.raises(WorkerFailed) as caught:
                await worker.wait()
        assert isinstance(caught.value.error, NotPermitted)


class TestTheApp:
    async def test_it_opens_on_the_specs_screen_titled_for_the_command(self) -> None:
        app = app_over(notes.registry)
        async with app.run_test():
            assert isinstance(app.screen, SpecsScreen)
            assert app.title == "manage.py notes"

    async def test_q_quits(self) -> None:
        app = app_over(notes.registry)
        async with app.run_test() as pilot:
            await pilot.press("q")
        assert app.return_code == 0

    async def test_choosing_a_list_opens_its_changelist(self) -> None:
        app = app_over(notes.registry, AnonymousUser())
        async with app.run_test() as pilot:
            await pilot.press("j", "enter")
            assert isinstance(app.screen, ChangelistScreen)
            assert app.screen.subcommand == "list-notes"


CONSUMER_CSS = Path(__file__).with_name("consumer.tcss")


class TestAStylesheet:
    async def test_a_consumer_s_rules_style_the_screens_over_their_defaults(self) -> None:
        app = app_over(notes.registry, css_path=CONSUMER_CSS)
        async with app.run_test() as pilot:
            assert app.screen.query_one(OptionList).styles.background == Color.parse("#102030")
            await pilot.press("enter")
            assert app.screen.query_one("#refusal", Static).styles.color == Color.parse("#a0b0c0")

    async def test_without_one_the_screens_keep_their_own(self) -> None:
        app = app_over(notes.registry)
        async with app.run_test() as pilot:
            assert app.screen.query_one(OptionList).styles.background != Color.parse("#102030")
            await pilot.press("enter")
            assert app.screen.query_one("#refusal", Static).styles.color != Color.parse("#a0b0c0")
