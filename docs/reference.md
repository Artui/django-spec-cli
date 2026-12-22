# API reference

Everything below is exported from `django_spec_cli` directly, and from the
subpackage it is listed under. Import from the package root in application
code; the subpackage paths are where each name is defined. Kernel names the
command reads - `SpecRegistry`, `dispatch`, the refusals - are documented on
[the kernel's site](https://artui.github.io/django-service-specs/reference/).

## Settings

One Django setting, read at the call rather than at import, so
`override_settings` reaches a command built before it.

- **`SPEC_CLI_OUTPUT`**: the format a `SpecCommand` writes its result in.
  `"auto"` when unset, a table on a terminal and JSON Lines on anything else;
  `"table"` or `"json"` pins one project-wide, and a command's own `--table`
  or `--json` still wins. Anything else, a different case included, is
  refused as `ImproperlyConfigured` where it is read. See
  [`wants_table`][django_spec_cli.render.wants_table.wants_table].

## System checks

Registered by `DjangoSpecCliConfig`, so a project gets them by listing
`"django_spec_cli"` in `INSTALLED_APPS`.

- **`django_spec_cli.W001`**: a spec a `SpecCommand` serves authorizes
  nothing, every permission check it declares being `Unrestricted`. Once per
  open spec, worded by
  [`unguarded_message`][django_spec_cli.report.unguarded_message.unguarded_message].
- **`django_spec_cli.W003`**: a project command could not be loaded, so its
  specs, if it serves any, were not checked.
- **`django_spec_cli.W004`**: the kernel's
  [`check_seeds`][django_service_specs.dispatch.check_seeds.check_seeds]
  refuses a spec a `SpecCommand` serves, under the command's `pool_seeds`, or
  [`check_sources`][django_service_specs.sources.check_sources.check_sources] or
  [`check_server_arguments`][django_service_specs.dispatch.check_server_arguments.check_server_arguments]
  refuses the command's `server_arguments` for it.
  Once per refused spec. A run of it is refused with the same sentence,
  whether or not the warning is silenced.

## The command

::: django_spec_cli.spec_command.SpecCommand
::: django_spec_cli.exit_code_for.exit_code_for

## Rendering a result

::: django_spec_cli.render.render_result.render_result
::: django_spec_cli.render.render_table.render_table
::: django_spec_cli.render.render_json_lines.render_json_lines
::: django_spec_cli.render.wants_table.wants_table
::: django_spec_cli.render.write_file.write_file
::: django_spec_cli.render.refusal_text.refusal_text

## Parameters as options

::: django_spec_cli.argv.describe_parameters.describe_parameters
::: django_spec_cli.argv.parameter_descriptor.ParameterDescriptor
::: django_spec_cli.argv.add_spec_arguments.add_spec_arguments
::: django_spec_cli.argv.parsed_arguments.parsed_arguments

## Reporting open specs

::: django_spec_cli.report.unguarded_message.unguarded_message

## Types

::: django_spec_cli.types.exit_code.ExitCode
::: django_spec_cli.types.cli_transport.CLI_TRANSPORT
