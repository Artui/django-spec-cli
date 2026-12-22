from __future__ import annotations

import ast
import importlib
import pkgutil
from pathlib import Path
from types import ModuleType

import django_service_specs
import django_service_specs.adapters.pydantic

import django_spec_cli


def _subpackages() -> list[ModuleType]:
    return [
        importlib.import_module(info.name)
        for info in pkgutil.walk_packages(
            django_spec_cli.__path__, prefix=f"{django_spec_cli.__name__}."
        )
        if info.ispkg
    ]


def _re_exported() -> list[ModuleType]:
    # The root never imports Textual, the ``[tui]`` extra's, so ``tui`` is public alone.
    return [package for package in _subpackages() if package.__name__ != "django_spec_cli.tui"]


def test_the_package_has_the_subpackages_it_re_exports() -> None:
    # The two tests below walk the subpackages, so an empty walk would pass them both.
    assert sorted(package.__name__ for package in _subpackages()) == [
        "django_spec_cli.argv",
        "django_spec_cli.render",
        "django_spec_cli.report",
        "django_spec_cli.tui",
        "django_spec_cli.types",
    ]


def test_every_subpackage_name_is_re_exported_at_the_root() -> None:
    # A name in a subpackage's __all__ but not the root is public in one place only.
    missing = {
        f"{package.__name__}.{name}"
        for package in _re_exported()
        for name in package.__all__
        if name not in django_spec_cli.__all__
    }
    assert not missing


def test_each_root_name_is_the_subpackage_s_own_object() -> None:
    # Identity, not equality: each root name is the subpackage's own object.
    for package in _re_exported():
        for name in package.__all__:
            assert getattr(django_spec_cli, name) is getattr(package, name), name


def test_the_root_names_nothing_it_does_not_define() -> None:
    assert [name for name in django_spec_cli.__all__ if not hasattr(django_spec_cli, name)] == []


def test_the_root_serves_the_command_its_outcome_map_and_the_version() -> None:
    # The three root names no subpackage exports, so the walk above cannot see one go missing.
    assert {"SpecCommand", "exit_code_for", "__version__"} <= set(django_spec_cli.__all__)


def _kernel_imports() -> set[tuple[str, str, str]]:
    # (file, module, name), with an empty name for ``import <module>``, which hides what is read.
    found = set()
    for path in Path(django_spec_cli.__path__[0]).rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                found |= {(path.name, node.module or "", alias.name) for alias in node.names}
            elif isinstance(node, ast.Import):
                found |= {(path.name, alias.name, "") for alias in node.names}
    return {entry for entry in found if entry[1].partition(".")[0] == "django_service_specs"}


def test_every_kernel_import_is_a_name_the_kernel_exports() -> None:
    # The import hook misses a subpackage taken as a name, and one read off the kernel's module.
    public = {
        (module.__name__, name)
        for module in (django_service_specs, django_service_specs.adapters.pydantic)
        for name in module.__all__
    }
    taken = _kernel_imports()
    assert ("exit_code_for.py", "django_service_specs", "DispatchError") in taken
    assert {entry for entry in taken if entry[1:] not in public} == set()
