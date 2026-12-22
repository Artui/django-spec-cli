# django-spec-cli

Serves a `django-service-specs` registry (the kernel's) from `manage.py`: a project subclasses
`SpecCommand`, names a `SpecRegistry`, and gets one subcommand per spec, or the terminal screens
that `--tui` opens. It depends on Django and the kernel alone, never on DRF. Textual and Rich
come with the `tui` extra, which a project may leave out.

Dispatch, authorization, argument coercion and the refusal types are the kernel's. This package
maps them onto options, stdout and an exit code, and restates none of them.

## Commands

- What CI checks, except the version matrix, the lowest declared versions, the scan of the
  history for secrets and the version bump of a release branch:
  `make lint format-check test docs-build && uv run pre-commit run --all-files`
- One test file: `uv run pytest tests/test_checks.py --no-cov`. Without `--no-cov` it fails the
  100% coverage gate, which counts the whole package.
- The lowest declared versions: `uv lock --resolution lowest-direct --refresh`, then
  `uv sync --frozen --all-groups --all-extras --python 3.11` and `uv run --no-sync pytest`. Name
  the oldest supported Python, as CI does: the lowest pydantic does not build on the newest.
  Restore `uv.lock` afterwards, because it records the resolution mode.
- After changing a screen: `uv run python scripts/tui_screenshots.py` redraws the pictures in
  `docs/img/`. A test runs the script, but does not compare its pictures with the committed ones.

Style, layering, comment length and the like are checks, in `pyproject.toml` and
`.pre-commit-config.yaml`; their messages say what to do.

## Where code goes

- `argv/` turns a spec's parameters into options and back. `render/` writes a result or a
  refusal. `report/` words what the system check, `--explain` and a refused spec say. `tui/`
  holds the terminal screens. `types/` holds value types, and nothing that acts.
- The package root holds the command, its outcome map, the settings reader, the app and its
  check. Anything else goes in a subpackage named for a concern.
- A helper that one file uses stays in it, with a leading underscore. One that several files
  share goes in that subpackage's `utils.py`.
- An exported name is in its subpackage's `__all__` and in the root's, and has an entry in
  `docs/reference.md`. `tui` is the exception: the root does not name it, because importing the
  package must not import Textual.
- `checks.py` only re-exports `check_unguarded_specs`, for projects that import it from there.
- One name for each thing: a rename replaces it everywhere and leaves no alias. The check ids and
  the setting `SPEC_CLI_OUTPUT` are written out in full, never built from parts.

## Boundaries

- **The command is not an authorization boundary.** Whoever can run `manage.py` can run any code
  the project can, and names any user with `--as-user` or `--impersonator`. It prevents mistakes
  and says who acted, so an open spec is reported and never refused.
- **Every run has a user and is checked against that user's permissions.** `--as-user` is
  required, and the command passes the kernel no `Grant`. It opens no transaction of its own.
- **`--impersonator` names who is really acting, and the kernel decides whether they may.** The
  command and the screens dispatch an `Impersonating` and ask no policy themselves. The option
  has the name the kernel reserves, so it takes no parameter name away from a spec.
- **What a caller may send is read in one place**, `sendable` in `argv/utils.py`, for the options
  and the screens alike. It asks the kernel under the context that a run is stamped with, `cli`,
  because a Validator may declare a field for that transport only.
- **A spec's argument goes into argparse under `destination(name)`**, never under its own name:
  a parameter called `settings` or `verbosity` would otherwise change how the command runs.
- **A screen calls a spec through `SpecTui.call_off_loop`**, which works in a thread: Django's
  ORM refuses a synchronous call on Textual's event loop.

## Decisions that look like mistakes

- **The app config here registers the system check**, and the kernel's app registers none, so a
  project that lists only the kernel's gets no warning. The question the check asks,
  `unguarded_specs`, stays in the kernel, because another transport can ask it too.
- **`W003` reports any project command that fails to load**, even a plain one: before it loads,
  nothing says whether it is a `SpecCommand`.
- **There is no `W002`.** The kernel refuses a spec with empty `permissions` when it is built.
- **`_CODES` in `exit_code_for.py` lists only the refusals that change the answer**, with a
  subclass above its base. `EXPECTED` in its test names every refusal of the kernel, so one that
  the kernel adds fails there until its exit code is chosen.
- **An exception that no one declared is not caught.** It is a bug, and its traceback is how it
  is found.
- **A file spec's `--json` and `--table` are hidden, and in no exclusive group.** argparse in
  early 3.11 and 3.12 releases fails an assertion when it wraps the usage of a group whose
  options are all hidden.
- **The test settings do not install the kernel as an app**, to show that nothing needs it.

## Tests

- No DRF in any environment the suite runs in.
- Every `console` block in `docs/index.md` is run, and its output and exit code compared, against
  the commands in `docs/examples/commands.py`. Change the page and the example together.
- When several checks can refuse the same input, choose an input that only the check under
  test refuses, and assert its message.
- Coverage sees `if a and b` as one branch. Have a test that fails without each condition.

## Types

- `Any` only where the type really is `Any`, as a user or a spec's arguments are; a dataclass
  rather than a `dict[str, Any]`.

## Traps

- The lowest kernel version is written in `pyproject.toml`, `README.md` and `docs/index.md`, and
  no check compares them. The comment in `pyproject.toml` says what each raise was for.

## Releasing

- A merge to `main` publishes only when the version in `version.py` has no tag yet. A release
  is a PR from `release/X.Y.Z` that includes `make release-bump VERSION=X.Y.Z`.
- If a step of the release job fails, re-run the job, whichever step it was. Once the tag exists,
  a re-run on the tagged commit skips the upload and does the rest. Never push the tag by hand:
  it stands for a finished upload, so the re-run would never make one.
- PyPI trusts the workflow file `release.yml` and the environment `pypi` by name. Renaming
  either breaks the next release, and no check here fails first.
