"""A registry served as a management command, a command that looks its user up by username, a
command that answers two of a shared spec's arguments itself, a command whose service reads the
transport it is called over, and a command serving a spec the kernel refuses as declared.

``tests/docs/test_commands_examples.py`` runs every command line
``docs/index.md`` shows through this module's ``Command``, from argv as
``manage.py`` would, and asserts the output and exit status printed beside
it, so the page cannot show a run the command does not produce.

The two note specs above the page's markers, a selector and a write, are
declared here rather than imported, so the examples depend on nothing but the
installed packages.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any

from django.contrib.auth import get_user_model
from django.db.models import QuerySet
from django_service_specs import (
    DataclassPresenter,
    DataclassValidator,
    FieldMarking,
    FilePresenter,
    Parameter,
    Parameters,
    PermissionCheck,
    PrincipalUnavailable,
    SelectorKind,
    SelectorSpec,
    ServerArguments,
    ServiceSpec,
    SpecRegistry,
    Unrestricted,
    call_transport,
)

from django_spec_cli import SpecCommand
from tests.dispatch_app.models import Note


class IsSignedIn(PermissionCheck):
    def has_permission(self, principal: Any, spec: Any) -> bool:
        return principal.is_authenticated


@dataclass
class NoteRow:
    id: Annotated[int, FieldMarking.handle()]
    title: Annotated[str, FieldMarking.label()]


def notes_of(*, user: Any, search: str = "", ordering: str = "title") -> QuerySet[Note]:
    return Note.objects.filter(owner=user, title__icontains=search).order_by(ordering)


list_notes_spec = SelectorSpec(
    kind=SelectorKind.LIST,
    selector=notes_of,
    permissions=[IsSignedIn()],
    reads=Parameters.of(
        Parameter("search", "string", help="Part of the title, in any case."),
        Parameter("ordering", "string", choices=["title", "-title"], default="title"),
    ),
    select_related=["owner"],
    presenter=DataclassPresenter(NoteRow),
)


@dataclass
class Rename:
    title: str


@dataclass
class NoteOut:
    id: int
    title: str


class IsOwner(PermissionCheck):
    message = "Only the note's owner may rename it."

    def has_permission(self, principal: Any, spec: Any) -> bool:
        return principal.is_authenticated

    def has_object_permission(self, principal: Any, spec: Any, target: Any) -> bool:
        return target.owner_id == principal.pk


def rename_note(*, instance: Note, title: str) -> Note:
    instance.title = title
    instance.save(update_fields=["title"])
    return instance


rename_note_spec = ServiceSpec(
    service=rename_note,
    permissions=[IsOwner()],
    validator=DataclassValidator(Rename),
    instance_selector_spec=SelectorSpec(
        kind=SelectorKind.RETRIEVE,
        selector=lambda *, pk: Note.objects.filter(pk=pk),
        reads=Parameters.of(Parameter("pk", "integer", required=True)),
    ),
    presenter=DataclassPresenter(NoteOut),
)


def note_of(*, user: Any, note: int) -> QuerySet[Note]:
    return Note.objects.filter(owner=user, pk=note)


def add_notes(*, user: Any, data: list[Rename]) -> list[str]:
    return [Note.objects.create(owner=user, title=row.title).title for row in data]


# --8<-- [start:command]
def whoami(*, user: Any) -> str:
    """The username of the user the command runs as."""
    return user.get_username()


notes = SpecRegistry()
notes.register("rename_note", rename_note_spec)
notes.register("list_notes", list_notes_spec)
notes.register("whoami", ServiceSpec(service=whoami, permissions=[Unrestricted()]))
notes.register(
    "add_notes",
    ServiceSpec(
        service=add_notes,
        permissions=[IsSignedIn()],
        validator=DataclassValidator(Rename),
        many=True,
    ),
)
notes.register(
    "export_note",
    SelectorSpec(
        kind=SelectorKind.RETRIEVE,
        selector=note_of,
        permissions=[IsSignedIn()],
        reads=Parameters.of(Parameter("note", "integer", required=True)),
        presenter=FilePresenter(
            "text/plain",
            filename=lambda note: f"note-{note.pk}.txt",
            render=lambda note: note.title.encode(),
        ),
    ),
)


# yourapp/management/commands/notes.py
class Command(SpecCommand):
    registry = notes


# --8<-- [end:command]


# --8<-- [start:sign_off]
def sign_off(*, user: Any, impersonator: Any) -> str:
    """The name an entry is signed with, and whoever is really behind it."""
    name = user.get_username()
    return f"{name}, by {impersonator.get_username()}" if impersonator else name


notes.register("sign_off", ServiceSpec(service=sign_off, permissions=[IsSignedIn()]))
# --8<-- [end:sign_off]


# --8<-- [start:may_impersonate]
# yourapp/policy.py
def may_impersonate(actor: Any, subject: Any) -> bool:
    return actor.is_staff and not (subject.is_staff or subject.is_superuser)


# --8<-- [end:may_impersonate]


# --8<-- [start:server_arguments]
# yourapp/management/commands/shopping.py
class Shopping(SpecCommand):
    registry = notes
    server_arguments = {
        "list_notes": ServerArguments(
            values={"search": "shopping"}, withheld=frozenset({"ordering"})
        ),
    }


# --8<-- [end:server_arguments]


# --8<-- [start:by_username]
class ByUsername(SpecCommand):
    registry = notes

    def resolve_as_user(self, value: str) -> Any:
        users = get_user_model()
        try:
            return users.objects.get(username=value)
        except users.DoesNotExist:
            raise PrincipalUnavailable(f"No user named {value!r}.") from None


# --8<-- [end:by_username]


# --8<-- [start:refused]
def retitle(*, title: str) -> str:
    return title


drafts = SpecRegistry()
drafts.register(
    "retitle",
    ServiceSpec(
        service=retitle,
        permissions=[IsSignedIn()],
        # Optional, as a Parameter is unless it says otherwise, over a keyword
        # with no default: a call leaving it out could not run, so the kernel's
        # check_seeds refuses the spec, and manage.py check reports it as
        # django_spec_cli.W004.
        reads=Parameters.of(Parameter("title", "string")),
    ),
)


# yourapp/management/commands/drafts.py
class Drafts(SpecCommand):
    registry = drafts


# --8<-- [end:refused]


# --8<-- [start:transport]
def where(*, call_context: Any) -> str:
    """The transport this call came over, as its context says."""
    return call_transport(call_context) or "in-process"


where_registry = SpecRegistry()
where_registry.register("where", ServiceSpec(service=where, permissions=[IsSignedIn()]))


# yourapp/management/commands/where.py
class Where(SpecCommand):
    registry = where_registry


# --8<-- [end:transport]
