from __future__ import annotations

import argparse
import json
from typing import Any

from django_service_specs import Parameters

from django_spec_cli.argv.describe_parameters import describe_parameters
from django_spec_cli.argv.utils import destination, option_string


def parsed_arguments(namespace: argparse.Namespace, parameters: Parameters) -> dict[str, Any]:
    """The spec's arguments from a namespace filled by [`add_spec_arguments`][django_spec_cli.argv.add_spec_arguments.add_spec_arguments]'s options.

    The raw dict a command hands to
    [`coerce_flat`][django_service_specs.parameters.coerce_flat.coerce_flat],
    keyed by parameter name, so argv crosses the one coercion and the one
    shape check every transport shares and is refused, or validated, exactly
    as the same values off a JSON wire would be. A parameter whose option takes
    JSON text is decoded here instead, so the command hands ``coerce_flat``
    only the flat parameters, and the decoded value reaches the shape check
    as a JSON caller's does:

    - **An omitted option is absent**, so the shape check decides what its
      absence means, as it does for a JSON caller who left the key out.
    - A ``boolean`` is the string ``"true"`` or ``"false"``: one of the four
      spellings ``coerce_flat`` reads, rather than a Python ``bool`` only this
      transport would hand on.
    - An ``array`` is the list of strings given, one per repeated option.
    - An option taking JSON is the value its text decodes to.
    - Everything else is the string given, an empty one included.

    Only the namespaced destinations are read, so a command's own options in
    the same namespace - ``verbosity``, ``settings`` - never become arguments.
    A value set there by a caller other than argparse, as ``call_command``
    does with keyword arguments, is handed on as it was set, except that a
    ``bool`` for a ``boolean`` is spelled as argparse's would have been, and
    only a string is decoded as JSON text.

    Raises:
        ValueError: naming the option and the JSON error, for text that is not
            JSON; a command answers it as a usage error.
    """  # noqa: E501
    values = vars(namespace)
    takes_json = {d.name for d in describe_parameters(parameters) if d.json}
    raw: dict[str, Any] = {}
    for param in parameters:
        key = destination(param.name)
        if key not in values:
            continue
        value = values[key]
        if param.type == "boolean" and isinstance(value, bool):
            value = "true" if value else "false"
        if param.name in takes_json and isinstance(value, str):
            value = _decoded(param.name, value)
        raw[param.name] = value
    return raw


def _decoded(name: str, text: str) -> Any:
    try:
        return json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError) as error:
        raise ValueError(f"{option_string(name)} takes JSON text: {error}") from error


def _no_constant(name: str) -> Any:
    """Refuse ``NaN`` and ``Infinity``, which Python's decoder reads and JSON does not spell."""
    raise ValueError(f"{name} is not JSON")
