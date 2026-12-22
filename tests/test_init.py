from __future__ import annotations

import ast
import importlib
import pkgutil
from pathlib import Path
from types import ModuleType

import django_service_specs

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


def test_every_name_taken_from_the_kernel_s_root_is_one_it_exports() -> None:
    # ``from django_service_specs import schema`` is a module path the import hook cannot see.
    taken = {
        (path.name, alias.name)
        for path in Path(django_spec_cli.__path__[0]).rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.ImportFrom) and node.module == "django_service_specs"
        for alias in node.names
    }
    assert ("exit_code_for.py", "DispatchError") in taken
    assert {(p, n) for p, n in taken if n not in django_service_specs.__all__} == set()
