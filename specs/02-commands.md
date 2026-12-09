# polyswarm-cli — Command catalogue

## Scope

The top-level command groups, what each is for, and the primary `polyswarm-api` SDK methods each wraps. Files: `src/polyswarm/client/*.py`, wired into `polyswarm_cli` in `src/polyswarm/client/polyswarm.py`.

> **Incremental.** This is a catalogue seed: it maps each group to the SDK surface it sits on, which is what an automated reviewer needs to judge spec drift. Per-subcommand argument/option detail is intentionally **not** enumerated here yet — add a group's detail when you change it. Treat the code as authoritative on exact flags; treat this table as authoritative on "which group wraps which SDK area."

## Invariants

- **Every group is `add_command`-ed onto `polyswarm_cli`** in `client/polyswarm.py`. A new group isn't reachable until it's wired there.
- **A command wraps SDK methods; it doesn't reimplement them.** If a command needs logic the SDK doesn't expose, the logic belongs in the SDK (or, for CLI-only orchestration like parallel fan-out, in the `Polyswarm` wrapper) — not inline in the command.
- **Collection-returning SDK methods are generators** — commands iterate them (see [`05-sdk-contract.md`](./05-sdk-contract.md)).

## Catalogue

| Group / commands (module) | Purpose | Primary SDK methods wrapped |
|---|---|---|
| `search` (`search.py`) | Search by hash / URL / metadata / IOC / scans; metadata mapping; `field-property` subgroup. `search ioc <type> <value>` with an ip, domain, ttp or imphash type is the reverse IOC search and prints one sha256 per matching artifact; `--with-artifacts` asks the server for each artifact's metadata-search row instead (SDK 4.7.0, guaranteed by the pin — see [05-sdk-contract.md](./05-sdk-contract.md) §Current floor) and renders it with the `metadata` formatter, the same block `search metadata` prints, so the `sha256` / `sha1` / `md5` output formats work on it. The flag is refused (exit 2, a click `UsageError`) on the sha256 / sha1 / md5 forward lookup, which has no artifact rows to return. The forward lookup passes the hash type through; a sha1 / md5 the server finds on several artifacts is refused with `AMBIGUOUS_HASH` (artifact-index specs/20-ioc-by-hash.md), rendered as a message listing the candidate sha256s to re-run with (exit 2, a CLI `PolyswarmException`, as `FAVORITE_LIMIT` on `rules favorite`); a server predating that change answers a plain 400 for sha1 / md5. It needs a server that supports the parameter: an older one ignores it and answers sha256 strings, which the SDK cannot parse as metadata rows | `search_hashes`, `search_urls`, `search_by_metadata`, `search_by_ioc`, `iocs_by_hash`, `search_scans`, `metadata_mapping`, `metadata_field_properties_{write,get,delete,list}` |
| `known` + `search known` (`search.py`) | Manage / check known-good/-bad hosts | `add_known_good_host`, `add_known_bad_host`, `update_known_good_host`, `delete_known_good_host`, `check_known_hosts` |
| `kgb` (`kgb.py`) | Known Good **Binaries** — internal-only CRUD on a sha256-keyed known-good record (`create` / `get` / `delete`, no update). Distinct from `known`, which manages known-good/-bad *hosts*. | `known_good_create`, `known_good_get`, `known_good_delete` |
| `scan`, `lookup`, `wait`, `rescan`, `rescan-id` (`scan.py`) | Submit files/dirs and await results; look up / rescan existing scans | `scan_file`, `scan_lookup`, `wait_for`, `rescan`, `rescan_id` (wrapper methods over `submit`/`lookup`/`rescan`/`rescan_id`) |
| `sandbox`, `sandbox-list` (`sandbox.py`) | Detonate artifacts/URLs in a sandbox; query sandbox tasks/providers | `sandbox_instances` (→ `sandbox`), `sandbox_file`, `sandbox_url`, `sandbox_providers`, `sandbox_task_status`, `sandbox_task_latest`, `sandbox_task_list`, `sandbox_my_tasks_list` |
| `download`, `cat`, `stream`, `download-id`, `download-sandbox-artifact` (`download.py`) | Download artifacts by hash/id, stream the feed, fetch sandbox artifacts | `download_multiple`, `download_id_multiple`, `download_stream`, `download`, `download_id`, `download_archive`, `stream` |
| `report` (`report.py`) | Create/fetch/download reports; `prompt-config` subgroup; LLM reports | `report_create`, `report_wait_for`, `report_download`, `report_get`, `llm_report_{create,get,download}`, `prompt_config_{create,get,update,list}` |
| `report-template` (`report_template.py`) | Manage report templates + logos | `report_template_{create,update,get,list}`, `report_template_logo_{download,upload}` |
| `engine` → `votes` / `assertions` (`engine.py`) | Consolidated votes/assertions bundles per engine | `votes_{create,get,delete,list}`, `assertions_{create,get,delete,list}` |
| `live` (`live.py`) | Live YARA hunts: start/stop, feed, results. `feed` takes `--since` in **SECONDS** (default 86400 — 24h; `0` means no time filter at all, and a negative is refused at parse time rather than forwarded). **`0` is the API's contract, not a CLI convention:** the endpoint applies the window only when `since` is truthy, so `0` and an absent parameter behave identically. The CLI's own test can only pin that it forwards `0` rather than dropping it — which is the half that can regress here, plus `--livescan-id` (the drill-down for the per-ruleset new-results badge `rules list` renders — the detail view deliberately does not carry the badge; the badge counts the hunt across **every** community it runs in, public and private, while the feed shows one at a time, so a multi-community hunt lists fewer rows than the badge reports) and `--max-results` (stop after N; unset means every page, as before). Both are guaranteed by the pin (see [05-sdk-contract.md](./05-sdk-contract.md) §Current floor) and called directly; they are forwarded only when passed purely so a pre-existing invocation's call shape is unchanged — the request is identical either way | `live_start`, `live_stop`, `live_feed`, `live_result`, `live_feed_delete` |
| `historical` (`historical.py`) | Historical hunts: CRUD + results. `start` takes `--window-days {30,60,90,180}`, how many days back the hunt reaches (SDK 4.8.0, guaranteed by the pin — see [05-sdk-contract.md](./05-sdk-contract.md) §Current floor). The closed choice mirrors the server's enum, so a bad value is a usage error (exit 2) before any request; the value is forwarded as an int and only when passed, so a script that omits it makes the SDK call it always made and the hunt reaches the platform maximum, which the help does not put a day count on because the server owns it | `historical_{get,create,update,list}`, `historical_delete_multiple`, `historical_delete_list`, `historical_results_multiple`, `historical_result`, `historical_results_delete` |
| `tag` (`tags.py`) | Tag CRUD | `tag_{create,delete,get,list}` |
| `link` (`links.py`) | Tag/family links on artifacts | `tag_link_multiple`, `tag_link_get`, `tag_link_list` |
| `family` (`families.py`) | Malware-family CRUD | `family_{create,update,delete,get,list}` |
| `rules` (`rules.py`) | YARA ruleset CRUD (`list` takes the server-side filters plus `--sort active-first`, the hunt page's order: rulesets carrying a live hunt link first, deduped by id because the key is mutable — neither the position nor a moved row's own fields are evidence a hunt is running, see [05-sdk-contract.md](./05-sdk-contract.md) §A mutable order makes the walk the caller's problem. Ordering is the server's, never a local re-sort of one keyset page) plus `favorite <id> [--unfavorite]` (the star toggle: renders the new state + the server-owned "N of M used" budget, and converts the machine-readable `FAVORITE_LIMIT` refusal into a clean actionable message at exit 2, never 1 — 1 is reserved for no-results/not-found; 2 is the broad bucket `ExceptionHandlingGroup` maps the PolyswarmException hierarchies to. **2 does not identify a server refusal:** click exits 2 for a `UsageError` too, so a scripted caller cannot tell “the favorite budget is full” from “you passed a bad flag” without reading the message). `list` takes the server-side filters `--name` / `--status active` / `--favorites-only` / `--exclude-favorites` (its inverse, refused together with it — for a client that lists the favorites separately) / `--has-new-results` (conjunctive; the list is keyset-paginated, so filtering locally would mean walking every page). `rules favorite` and the `rules list` filters need SDK 4.4.0 and `rules list --sort` needs 4.5.0, which the pin requires (see [05-sdk-contract.md](./05-sdk-contract.md) §Current floor), so they are called directly. The formatters read the hunt-page fields directly: the pin guarantees the SDK parses them, so `None` means the *server* had no answer | `ruleset_{create,delete,update,get,list,favorite}` |
| `metadata` (`metadata.py`) | Rerun metadata; scan lookup; IP/URL analysis | `rerun_metadata`, `scan_lookup`, `submit_url` |
| `activity` (`event.py`) | List account activity/events | `event_list` |
| `account` (`account.py`) | Account whois / features | `account_whois`, `account_features` |
| `notification` / webhooks (`notification.py`, `notification_webhook.py`) | Notification webhook CRUD | `notification_webhook_{create,get,update,delete,list}` |
| `bundle` (`bundle.py`) | Sample bundle tasks | `sample_bundle_task_create`, `sample_bundle_task_get`, `sample_bundle_download` |
| `deletion` (`deletion.py`) | Delete a file from the team's private community: `create <instance-id>` requests it, `get <deletion-id>` follows it. The server runs the deletion in the background, so `create` returns at once and `get` reports progress; both render one `artifact_deletion` block (see [03-formatters.md](./03-formatters.md) §Artifact deletions). Ids take `validate_id`, as `bundle` does. Server refusals are rendered as described in §Deletion refusals below. SDK 4.10.0, guaranteed by the pin (see [05-sdk-contract.md](./05-sdk-contract.md) §Current floor) | `instance_deletion_create`, `instance_deletion_get` |
| `sample` (`sample.py`) | Fetch a consolidated sample view | `sample` |

> **`live feed --since` defaults to 86400 seconds (24h), not 1440.** The old
> default was written as `24 * 60` against an SDK docstring that said the
> parameter was minutes; the server has always read **seconds**, so the real
> default window was 24 minutes while the ruleset badge beside it counts 24
> hours. The fix is here rather than on the wire: the endpoint takes ~197k
> requests per 30 days carrying `since` from clients outside our control, and
> re-basing the server to minutes would widen every one of them 60x with no
> error. `historical list --since` is seconds too — those two agree.
>
> **Migration, for a caller who relied on the old behaviour:** pass
> `--since 1440` to get the 24-minute window back. Two effects compound and
> the second is the sharper one — the default window widens ~60x, and
> `--max-results` is unset by default, so a bare `live feed` pages through all
> of it rather than stopping. This repo has no CHANGELOG, so the note lives
> here and in the command's own `--help` rather than only in a release-time
> reminder.
>
> **A third `--since` is genuinely MINUTES and must stay that way:**
> `download stream --since` (`client/download.py`, `IntRange(1, 2880)`,
> default `1440`) hits a different endpoint that really does read minutes. That
> `1440` is the same literal `live feed` is being corrected away from, and is the
> likeliest origin of the original mistake — check which endpoint you are on
> before copying a default between them.

## Global `--refang/--no-refang` (IoC refanging)

Threat-intel reports print indicators defanged (`hxxps[:]//evil[.]com`, `127[.]0[.]0[.]1`); pasted verbatim they never match a search, and a submitted one becomes a broken URL artifact. The root group's `--refang/--no-refang` (default on) is passed to the client as `Polyswarm(..., refang_iocs=…)`. The SDK's own default is off (its refanging is opt-in, so the SDK release stays a minor bump); the CLI opts in unless `--no-refang` is given, and the SDK refangs the URL / domain / IP inputs of its own endpoint methods (`polyswarm_api.refang`; rules and gate in the SDK's downstream-contract spec). So `search url`, `search metadata -p/-u/-d` (never the free-form query), `search ioc ip|domain`, `search known`, `known add/update`, and the `-r/--url-file` lines of `scan url` (which reach the wire only through the SDK's `submit`) need no CLI code. Positional `scan url` / `sandbox url` URLs are the exception below.

**Write paths change too, not only searches.** With refanging on (the default), `known add` / `known update` store the live host (`known add domain evil[.]com feed` stores `evil.com`), so rows an earlier CLI wrote verbatim as `evil[.]com` are no longer reachable from `search known -d evil[.]com`, which now sends `evil.com`. And `scan url` / `sandbox url` given a defanged URL submit a different artifact (content, `artifact_name`, sha — and the quota it costs) than the same invocation did before. Pass `--no-refang` to keep the verbatim behaviour, e.g. to reach catalogue rows stored defanged.

Two places handle the value in the CLI and call `utils.refang_input(api, value)` — the SDK's `refang_ioc`, gated on `api.refang_iocs`:

- **Validation before the SDK sees the value.** `scan url` and `sandbox url` check positional URLs with `is_url`; they validate the refanged form, so `hxxps[:]//evil[.]com` is accepted instead of rejected as invalid. With `--no-refang` the defanged URL is still rejected, exactly as before.
- **CLI-owned requests.** `metadata analyze-ip` goes through `Polyswarm.submit_url`, which builds its request with `_single` rather than an SDK endpoint method, so it refangs explicitly.

Hashes and ids are never touched. Neither is a `--qrcode-file` path on `scan url` / `sandbox url`, and that exemption lives in the SDK, not in CLI code: a `preprocessing={'type': 'qrcode'}` submission skips refanging entirely (pinned here by the two qrcode tests in `tests/refang_test.py`). Tests: `tests/refang_test.py`, mocking at the SDK transport so the SDK's own refang is exercised — see [`04-testing.md`](./04-testing.md) §Style 4.

## Deletion refusals

`deletion create` and `deletion get` render a refusal from the server as one line, `The server refused the request (HTTP <status>, <errors.code>): <server message>`, leaving out the code or the message when the error envelope has none. It is raised as a CLI `PolyswarmException`, so `ExceptionHandlingGroup` exits 2 with no traceback (`_refusals_as_messages` in `client/deletion.py`). The statuses that count as refusals are 400, 401 (no Artifact Deletion feature, or no access to the community), 403 (a key without the team owner or admin role, a public community) and 422 (a URL artifact, an instance not processed yet).

Without the conversion, 400, 401 and 403 print the SDK's generic error, a dump of the request with the server's message near the end; and a 422, which the SDK raises as `FailedInstanceException`, exits 1, the no-results/not-found code. A refusal is neither. A 404 (no such instance or deletion) keeps exit 1. A 429 and a 5xx keep the generic path: they say nothing about whether this deletion is allowed.

The message and the codes belong to the server. The CLI prints them verbatim and never maps a code to wording of its own, so a new code or a reworded message needs no CLI change. `rules favorite` and `search ioc` convert one specific code into a message with a CLI-side remedy; here every refusal status is converted the same way, because the remedy (a feature grant, a different key, a different instance) is the server's to explain.

**No confirmation prompt.** A deletion cannot be undone, but no destructive command in this CLI prompts (`kgb delete`, `rules delete`, …), and the server is the gate. `--help` states the irreversibility and that the deletion covers every copy of the sha256 in the community, whoever submitted it. Repeating `create` is safe: the server returns the deletion in progress or runs it again.

**A FAILED deletion is a successful read.** `deletion get` on a FAILED deletion exits 0 and renders its state and `error` code. The failure belongs to the deletion, not to the command, and repeating `deletion create` on the instance retries it.

## Adding to the catalogue

When you add or materially change a group, update its row (and add per-subcommand detail here if the behaviour is non-obvious). The `AGENTS.md` §"When adding a new command family" checklist covers the wiring + formatter + test steps.
