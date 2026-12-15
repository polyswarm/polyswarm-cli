# polyswarm-cli — SDK contract (CLI as a consumer of polyswarm-api)

## Scope

How the CLI depends on the `polyswarm-api` SDK: which parts of the SDK's public surface it consumes, the rules for consuming them correctly, how the two repos ship coordinated changes, and how the version pin is managed. This is the mirror image of the SDK's own `specs/05-downstream-contract.md` — read that for the authoritative list of what the SDK guarantees.

## Invariants

- **The CLI consumes only the SDK's public surface.** That means `polyswarm_api.api.PolyswarmAPI` (subclassed as `Polyswarm`), `polyswarm_api.resources`, `polyswarm_api.exceptions`, `polyswarm_api.settings`, and the documented power-user helpers on the client (`_single`, `session`). It does **not** reverse-engineer private internals or transport details.
- **The SDK owns the wire; the CLI owns the UX.** If the CLI needs a new server capability, the SDK gets the method first (`AGENTS.md` §"When adding a command family", step 1).
- **SDK + CLI changes that depend on each other ship as a pair.** The SDK PR opens first; the CLI PR links it under `## Requires` and must not merge before the SDK surface it needs is released / on the SDK's `develop` (CI installs the SDK from there — see below).
- **The SDK version pin in `pyproject.toml` is the compatibility contract.** Floor it at the lowest SDK version that exposes every method/behaviour the CLI relies on.
- **The `click` floor follows the same rule: `click>=8.0`**, the lowest version with `ParameterSource` / `ctx.get_parameter_source` (`client/polyswarm.py`); 7.1 cannot import it. The `tests` extra pins `click>=8.2` because two `tests/api_uri_test.py` tests read `CliRunner` `result.stderr`, which older versions do not separate.

## What the CLI imports from the SDK

| Import | Used for |
|---|---|
| `from polyswarm_api.api import PolyswarmAPI` | Base class of the `Polyswarm` wrapper (`src/polyswarm/polyswarm.py`). |
| `from polyswarm_api import settings` | Defaults: `DEFAULT_SCAN_TIMEOUT`, `DEFAULT_REPORT_TIMEOUT`, etc. |
| `from polyswarm_api import resources` | Result-parser classes for power-user calls (e.g. `resources.ArtifactInstance`); resource attributes the formatters read. |
| `from polyswarm_api import exceptions as api_exceptions` | Caught in `ExceptionHandlingGroup` and `utils.parallel_executor` (`NoResultsException`, `NotFoundException`, `FailedInstanceException`, `PolyswarmException`). Also `RequestException`, caught by `rules favorite` (`client/rules.py`) to read the machine-readable `FAVORITE_LIMIT` refusal off `exc.request.errors['code']` — and, when the envelope carries no counters, `exc.request.json['result']` as the server's own message. `search ioc` (`client/search.py`) catches it the same way for the `AMBIGUOUS_HASH` refusal of the forward sha1/md5 lookup, reading `code`, `sha256s` and `truncated` off `exc.request.errors` (an empty or missing `sha256s` falls back to a message without the list). Note the spelling: the request object exposes the response envelope as `.json` and keeps only a private `._result`, so `exc.request.result` is not a thing — reading it yields `None` silently. The SDK does not raise a typed exception for that refusal by design: `.request.errors` is a plain dict the server's error envelope populates. It is pinned without a recording — the SDK's stubbed-transport suite fixes the wire shape, and both `rules favorite` branches and the `search ioc` branch are unit-pinned against a real `PolyswarmRequest` (not a hand-built mock, which fabricates whatever attribute it is asked for and so cannot detect a rename). It cannot be cassette-pinned: the server sends the counters on every `FAVORITE_LIMIT`, so the envelope the fallback exists for is one no recording can produce. The fallback is defensive against a server that omits them, and the unit test is what fixes the spelling it reads. `deletion create` / `deletion get` (`client/deletion.py`) catch it for every refusal status (400, 401, 403, and 422, which arrives as the subclass `FailedInstanceException`), reading `exc.request.status_code`, `exc.request.json['result']` and `exc.request.errors['code']`; see [`02-commands.md`](./02-commands.md) §Deletion refusals. |
| `from polyswarm_api.core import parse_isoformat` | Date rendering in `formatters/text.py`. |
| `import polyswarm_api` (`__version__`) | `--api-version`. |
| `from polyswarm_api import refang` | `utils.refang_input` — the SDK's `refang_ioc`, for the values the CLI handles itself (pre-SDK URL validation, the CLI-owned `submit_url` request); gated on the client's public `refang_iocs` attribute, which `--refang/--no-refang` sets through the constructor. See [`02-commands.md`](./02-commands.md) §Global `--refang/--no-refang`. |

All of the above are part of the SDK's documented public surface. If a future change needs something not on that list, that's a signal to add a method/export to the SDK rather than reach into internals.

## Consuming the SDK correctly

### Endpoint methods return generators — iterate them

The SDK's search / list / paginated methods (`search`, `search_url`, `search_scans`, `search_by_metadata`, `search_by_ioc`, `iocs_by_hash`, `check_known_hosts`, `*_list`, `historical_results`, `live_feed`, `stream`, …) are **lazy generators**. Consume them by iteration:

```python
for item in api.iocs_by_hash(type, value):
    output.ioc(item)
```

**Never** pass a generator to a singular formatter (`output.ioc(api.iocs_by_hash(...))` raises `'generator' object has no attribute …`), and never `len()` or index one. Single-resource methods (e.g. `report_get`, `sandbox_task_status`, `metadata_mapping`, `*_create`/`*_update`/`*_delete`) return one object — render those directly.

Because the generators are **lazy**, calling one does no I/O and raises nothing until iterated. Code that runs SDK calls through a thread pool must consume the generator **inside the worker** so per-item exception handling fires where it's expected — this is why `utils.parallel_executor_iterable_results` materialises each generator inside the submitted callable (see `01-architecture.md`).

### A mutable order makes the walk the caller's problem

Most list endpoints are keyset-paginated on an immutable key, so a walk sees every row once.
`ruleset_list(sort='active_first')` is the exception in the current surface: its key is the
live-hunt link, which the hunt itself flips, and the SDK's own docstring puts the consequence
on the caller — *"This generator streams pages and does not dedupe — dedupe by `id` if you
consume more than one page"*.

A command that walks every page of such an endpoint must therefore:

- **Dedupe by `id`.** A row whose key changes mid-walk drops below the cursor and is served
  again. `rules list` keeps a `seen` set (`client/rules.py`); the dedupe is unconditional,
  because the id is unique under either order and a gate is one more thing to update when the
  next mutable order appears.
- **Keep the FIRST copy, and know what that costs.** A streaming printer has already written
  copy one when copy two arrives, so first-wins is the only option — and copy one carries the
  PRE-transition values. A ruleset whose hunt stopped mid-walk prints with its old
  `Live Hunt Id`. Under a mutable order neither the position nor the row's own fields are
  authoritative for a row that moved; a fresh run shows the settled state.
- **Say both in the command's help**, not only here. The user reading `--help` is the one who
  will act on a stale field.

What cannot be repaired client-side: a row whose key changes so that it moves ABOVE the
cursor is never served at all, so it is missing from that walk entirely. Document it; a
re-run lists it.

### No-results signalling

A search that the server answers `204 No Content` raises `NoResultsException` from the SDK **when the generator is iterated**. The CLI's `ExceptionHandlingGroup` maps that (and the CLI's own aggregate `NoResultsException` from `parallel_executor`) to exit code `1`. Don't swallow it in command code.

### Execution helpers

For the rare CLI-owned endpoint with no dedicated SDK method (e.g. the inline IP-analysis submit in `Polyswarm.submit_url`), build the request through the client's own helper rather than hand-rolling transport:

```python
return self._single(
    {'method': 'POST', 'url': f'{self.uri}/instance/url', 'params': {...}, 'json': {...}},
    result_parser=resources.ArtifactInstance,
)
```

`_single` builds the request descriptor, executes it via `self.session`, and returns the parsed resource. Production code must **not** import `PolyswarmRequest` and call `.execute()`/`.result()` itself — those are not part of the supported surface.

**Test-only dependency:** `tests/refang_test.py` (testing Style 4) patches `PolyswarmSession.execute(request)` and reads `request.params` / `request.input_json`. That is the SDK's session customization point, used here only as a test seam, never called from production code. An SDK rename of the seam or those fields breaks those tests, which is the intended signal.

`tests/deletion_test.py` builds each server refusal it raises from the SDK-method mock by feeding an `httpx.Response` to the SDK's own `core.parse_response` (documented power-user surface), so the exception class for each status and the `.request` attributes the CLI reads are the SDK's rather than the test's. A change to the SDK's status mapping, such as a typed exception for 403, therefore reaches those tests.

## Coordinated changes (paired PRs)

When a CLI feature needs an SDK surface that doesn't exist yet:

1. Land it in the SDK first (`polyswarm-api` PR, possibly preceded by an `artifact-index` change).
2. Open the CLI PR with a `## Requires` section linking the SDK PR.
3. The CLI PR must not merge until the SDK surface it depends on is on the SDK's `develop` (or released), because **CI installs the SDK from the SDK repo's branch archive** — `.gitlab-ci.yml` does `pip install …/$CI_COMMIT_BRANCH.zip || …/develop.zip`. A CLI branch with no matching SDK branch name falls back to the SDK's `develop` archive, so a CLI change that needs an unreleased SDK surface will fail CI until that surface is on the SDK's `develop` (or you temporarily point the archive ref at the SDK feature branch).

## Version pin

- The pin lives in `pyproject.toml` `dependencies` (`polyswarm_api>=…`). Floor it at the lowest SDK version exposing everything the CLI uses; cap it below the next known-incompatible major when one is anticipated.
- The CLI is **sync-only** — it imports `polyswarm_api.api.PolyswarmAPI`, never `polyswarm_api.aio`. Don't add the `polyswarm_api[async]` extra.
- Bumping the pin is a normal code change; bumping the CLI's *own* version is a release step (`AGENTS.md` §Gitflow). They're unrelated.
- There is **no lock file / compiled requirements** to keep in step: `pyproject.toml` is the only place the SDK version is expressed, and CI installs the SDK straight from the SDK repo's branch archive (see §Coordinated changes). A pin change is a one-file change *in this repo*, but it is not free of interactions — see below.
- **The floor must be satisfied by the SDK archive CI installs, and by PyPI.** CI installs the archive build and *then* runs `pip install .[tests]`; if the archive's declared version is below the floor, that second install silently pulls a newer SDK from PyPI **over** the archive build, and CI stops testing the SDK branch at all — the mechanism §Coordinated changes rests on, defeated with no error. Symmetrically, a floor above the newest **published** version breaks `pip install polyswarm-cli` for every consumer the moment it reaches `master`. So a floor bump has two preconditions, and they fall due at **different moments** — conflating them is what makes a correct bump look wrong:

  - **To merge here:** the SDK's `develop` must declare at least the floor. Nothing about PyPI applies yet; merging to `develop` publishes nothing.
  - **To release here:** the floor version must be on PyPI, which needs the SDK's own `develop → master` first.

  A floor naming a version that is declared on the SDK's `develop` but not yet released is therefore correct and mergeable — that is the normal state of a paired change between the two merges.

  **Read the declared version off the archive's own tree, and mind pre-release suffixes.** PEP 440 orders `4.2.0.dev1 < 4.2.0`, so a `develop` head carrying a dev suffix (the SDK's `pyproject.toml` has a `[tool.bumpversion.parts.dev]`) would *not* satisfy a `>=4.2.0` floor even though it looks like 4.2.0 — and the archive build would be silently replaced from PyPI. Check the version string in the SDK branch's `pyproject.toml` / `__init__.py`, not the last release tag. When the floor was last verified this way both were read from `origin/develop` as `4.2.0`, no suffix; the pin has since moved on (§Current floor is the one authoritative statement of its value), and every bump should be re-checked the same way.

### Assertion display name

`formatters/text.py` reads `Assertion.engine_display_name` (SDK; falls back to `engine_name` for servers that omit `engine.display_name`). The attribute ships in SDK 4.9.0, which the current floor covers (§Current floor).

### Current floor — `polyswarm_api>=4.10.0`

The floor is whatever `pyproject.toml` pins; this header follows it. It lives in ONE authoritative place for a reason — a copy here drifted behind the pin once already. The 4.2.0 rationale below still holds transitively; on 4.1.0 both behaviours fail *silently*, which is why the floor is a hard requirement rather than a preference:

1. **`llm_report_create` sends the client's community.** 4.2.0 passes `community=self.community` when it builds the report resource; 4.1.0 omits it. `report llm-create` (`client/report.py`) supplies no community of its own — it relies entirely on the client's — so on 4.1.0 a report requested for a sample in a private community is created without one. No error, wrong resource.
2. **A streaming download answered `204 No Content` raises `NoResultsException`.** The streaming path bypasses `parse_response`, so the 204 has to be raised by the session itself; 4.2.0 does that, 4.1.0 has no such raise anywhere in its session. The CLI's `download` commands depend on it for the no-results **exit code `1`** (§No-results signalling); against 4.1.0 an empty response reads as a successful download and exits `0`.

The known-good rendering attributes (`ArtifactInstance.state`, `.known_good`/`.known_good_sources`, read by `formatters/text.py` — see [`03-formatters.md`](./03-formatters.md) §Known-good artifact instances) ship in **4.1.0**, so they are *not* what sets the floor; they are simply covered by it.

**The floor is how this repo expresses every SDK dependency.** No runtime probes for the
surfaces the floor names, and no per-test skip guards: if the CLI uses an SDK surface, the
floor names a version that has it, and `pip` enforces that at install time. (One carve-out
predates this and is documented where it lives: the known-good rendering attributes in
[`03-formatters.md`](./03-formatters.md), guarded belt-and-braces against a configuration
that is not supported rather than against a version the floor permits.) The hunt-page surfaces —
`ruleset_favorite` and the `YaraRulesetFavorite` resource, the `ruleset_list` filters,
`live_feed(livescan_id=, max_results=)`, and the tracking/provenance fields the
formatters render — are what moved the floor to 4.4.0, together with
`matched_strings` / `matched_strings_dropped` on the four hunt-result classes
(the yara evidence behind a hit; see [`03-formatters.md`](./03-formatters.md)
§Matched strings on hunt results). `rules list --sort active-first` forwards
`ruleset_list(sort='active_first')`, a keyword 4.5.0 adds, and that is what moved the
floor to 4.5.0 (the `tests/formatter_hunt_fields_test.py` autospec assertion is the
signature check: against a 4.4.0 SDK it fails at the mock, not at the server). IoC
refanging — the `polyswarm_api.refang` module, the `refang_iocs=` constructor keyword and
the refang inside the SDK's endpoint methods, which `--refang/--no-refang` relies on — is
4.6.0, and that is what moved the floor to 4.6.0 (on 4.5.0 the constructor rejects
`refang_iocs=` and every command fails). `search ioc … --with-artifacts` forwards
`search_by_ioc(with_artifacts=True)`, a keyword 4.7.0 adds, and that is what moved the
floor to 4.7.0 (the autospec assertions in `tests/search_test.py` are its signature
check). `historical start --window-days` forwards `historical_create(window_days=)`, a
keyword 4.8.0 adds together with the `HistoricalHunt.window_days` attribute the text
formatter reads, and that is what moved the floor to 4.8.0 (the autospec assertions in
`tests/historical_window_test.py` are its signature check, and on 4.7.0 every hunt render
would raise on the missing attribute). `Assertion.engine_display_name`, which the text
formatter prints, is 4.9.0, and that is what moved the floor to 4.9.0 (on 4.8.0 every
assertion render would raise on the missing attribute). `deletion create` / `deletion get`
call `instance_deletion_create` / `instance_deletion_get` and render the `ArtifactDeletion`
and `ArtifactDeletionResult` resources they return; all four are 4.10.0, and that is what
moved the floor to 4.10.0 (the autospec assertions in `tests/deletion_test.py` are its
signature check; on 4.9.0 both commands fail on the missing methods). Each is a paired change: the SDK branch of the
same name declares the floor. Code and tests use them directly.

**Raising the floor is the whole procedure** when this repo needs something new from
the SDK:

1. Add the surface in `polyswarm-api`.
2. Bump the SDK's version **in that same PR** — minor for an additive surface. The
   floor here cannot name a version the SDK has not declared, so this is the one case
   where a feature PR carries the bump rather than the release step.
3. Raise `polyswarm_api>=` here to that version.
4. Use it. No guard, no `getattr`, no signature inspection.

**Two consequences, both worth knowing before you do it.**

*The two `develop` branches move in lockstep, by design.* CI installs the SDK by branch
name — `$CI_COMMIT_BRANCH.zip`, falling back to `develop.zip` — so a paired feature
branch tests against its opposite number, and once merged, each repo's `develop` tests
against the other's. That is the point: both ends carry the latest features and are
exercised against each other continuously, without waiting on a release. A change that
spans the pair is pushed to both ends together and merged to both `develop`s together.

Out of lockstep, the mechanism says so immediately: this repo's `develop` asks for the
SDK's `develop.zip`, and if that archive does not yet declare the floor, `pip install
.[tests]` fails. That is the pairing being broken, not a trap to design around — the fix
is to land the SDK side, not to loosen the floor.

*Publication is a separate, later cutoff.* Merging to `develop` publishes nothing; PyPI
only sees a version when `develop → master` merges. So the floor a feature PR sets is a
working value that `develop` integration validates. **At cutoff:** bump the SDK version
if the repo files do not already carry it, then set this repo's dependency to the version
actually being released. This repo cannot be released before that SDK release exists.

*Behaviour changes to existing invocations are called out at the same cutoff.* This repo
has no CHANGELOG, so a change that alters what an unchanged command line does — a default
that moves, an argument that starts being rejected — is visible to users only if the
`develop → master` PR says so. List them there, and let the release be at least a minor.
A note that lives only in a spec is not a release note.

*A missing paired branch now fails loudly.* If the SDK branch does not exist, CI falls
back to the SDK's `develop`, whose version does not satisfy the new floor, and
`pip install .[tests]` fails. That is the intended behaviour and an improvement: the
old fallback silently tested against an SDK that lacked the surfaces.

*Version strings must be clean.* PEP 440 orders `4.4.0.dev0` **below** `4.4.0`, so a
dev-suffixed SDK build does not satisfy `>=4.4.0` — CI then goes to PyPI for a version
that does not exist yet. The SDK's `bump-my-version` config can emit that form; its
`AGENTS.md` carries the check.

## Worked example — the httpx SDK migration

The SDK's move to an `httpx`-based, three-layer architecture (pure-dataclass `PolyswarmRequest`, session-based execution, lazy generators) removed several 3.x affordances the CLI had reached into:

- `PolyswarmRequest(api, dict).execute().result()` → `self._single({...}, result_parser=…)`.
- `ReportTask.download_report(...).result()` → `api.report_download(id, folder)`.
- `output.ioc(api.iocs_by_hash(...))` (singular) → iterate the generator.
- requests' exception names in the error handler → match the `httpx` `HTTPError` root by **ancestry** (MRO class names), so leaf classes never need enumerating.

That migration is the canonical example of this spec's rules: consume generators by iteration, execute through `_single`/`session`, and ship the CLI change paired with the SDK release. (Tracked in the internal tracker; not named here because this repo is public.)
