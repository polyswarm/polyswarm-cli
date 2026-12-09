import sys
import functools
import re
import json
from datetime import datetime

import click
from polyswarm_api.core import parse_isoformat

from polyswarm.formatters import base


def pretty_print_datetime(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = parse_isoformat(value)
    return datetime.strftime(value, '%Y-%m-%d %H:%M:%S UTC')


# `data` and `identifier` are sample-derived, so attacker-controlled; the escaping that
# makes them safe is upstream's contract, not ours. Whitelist, not blacklist -- an
# earlier blacklist stopped at \x7f and let U+009B (8-bit CSI) through.
# Rationale: specs/03-formatters.md, Matched strings.
_UNPRINTABLE = re.compile(r'[^\x20-\x7e]')


def _safe_data(value):
    """Matched bytes as yara rendered them, with anything unprintable neutralised."""
    return _UNPRINTABLE.sub('.', value)


def is_grouped(fn):
    @functools.wraps(fn)
    def wrapper(self, text):
        return self._depth*'\t'+fn(self, text)

    return wrapper


class TextOutput(base.BaseOutput):
    name = 'text'

    def __init__(self, color=True, output=sys.stdout, **kwargs):
        super().__init__(output)
        self.color = color
        self._depth = 0

    def _get_score_format(self, score):
        if score < 0.3:
            return self._white
        elif score < 0.7:
            return self._yellow
        else:
            return self._red

    # Three-state, and NOT interchangeable: None renders nothing (it is dominated by list
    # routes, which can never carry strings), [] keeps its line, a list renders entries.
    # Do not collapse them or add a line for None. Why: specs/03-formatters.md.
    def _matched_strings(self, strings, dropped=None):
        if strings is None:
            return []
        if not strings:
            if dropped:
                # Contradictory input (the analyzer keeps a match's first string).
                # Report only what is certain rather than assert a rule property.
                return [self._yellow(
                    f'Matched Strings: none shown ({dropped:d} withheld, result size limit)')]
            return [self._white('Matched Strings: none -- the rule matched without byte '
                                'evidence (a structural or negative match, or private strings)')]
        lines = [self._white('Matched Strings:')]
        for string in strings:
            size = f'{string["length"]:d} bytes'
            if string['truncated']:
                size += ', truncated'
            lines.append(self._white(
                f'  {_safe_data(string["identifier"])} @ 0x{string["offset"]:x} ({size}): {_safe_data(string["data"])}'))
        if dropped:
            # Yellow: the one line here reporting something the platform withheld.
            lines.append(self._yellow(
                f'  ... {dropped:d} more not shown (result size limit)'))
        return lines

    def _output(self, output, write):
        if write:
            click.echo('\n'.join(output) + '\n', file=self.out)
        else:
            return output

    def artifact(self, artifact, write=True):
        output = []
        output.append(self._blue(f'SHA256: {artifact.sha256}'))
        output.append(self._white(f'SHA1: {artifact.sha1}'))
        output.append(self._white(f'MD5: {artifact.md5}'))
        output.append(self._white(f'File type: mimetype: {artifact.mimetype}, extended_info: {artifact.extended_type}'))

        h = artifact.metadata.hash
        if 'ssdeep' in h:
            output.append(self._white(f'SSDEEP: {h["ssdeep"]}'))
        if 'tlsh' in h:
            output.append(self._white(f'TLSH: {h["tlsh"]}'))
        if 'authentihash' in h:
            output.append(self._white(f'Authentihash: {h["authentihash"]}'))
        p = artifact.metadata.pefile
        if 'imphash' in p:
            output.append(self._white(f'Imphash: {p["imphash"]}'))
        output.append(self._white(f'First seen: {pretty_print_datetime(artifact.first_seen)}'))
        output.append(self._white(f'Last scanned: {pretty_print_datetime(artifact.last_scanned)}'))
        # Deprecated
        output.append(self._white(f'Last seen: {pretty_print_datetime(artifact.last_scanned)}'))
        return self._output(output, write)

    def artifact_instance(self, instance, write=True, timeout=False):
        output = []
        output.append(self._white('============================= Artifact Instance ============================='))
        if not instance.failed:
            output.append(self._white(f'Scan permalink: {instance.permalink}'))

        # Defensive getattr, kept deliberately: these attributes ship in 4.1.0, well
        # below the dependency floor, so the pin already guarantees them. This is
        # belt-and-braces for an unsupported configuration, NOT the version-probing
        # the floor replaced -- don't add siblings for a version the floor permits.
        # The bounty state (KNOWN_GOOD) is the only reliable signal that this artifact is
        # a known-good binary whose bytes are withheld — it alone decides. known_good_sources
        # (the flagging feeds) is emitted for any instance whose sha256 matches a known-good
        # record, including a fully scanned one carrying real detections, so it only shapes
        # the message; reading it as the signal would render a scanned artifact "not scanned".
        is_known_good = getattr(instance, 'state', None) == 'KNOWN_GOOD'
        known_good_sources = (getattr(instance, 'known_good_sources', None) or []) if is_known_good else []

        if is_known_good and not instance.failed:
            # A known-good binary can still carry results: an instance scanned before the
            # artifact was catalogued is reconciled to KNOWN_GOOD with its assertions,
            # detections and PolyScore preserved. Report those instead of the "not scanned"
            # clause, which would contradict the per-engine verdicts printed just below.
            attribution = f' (flagged by: {", ".join(known_good_sources)})' if known_good_sources else ''
            # The clause and its colour are decided in the SAME branch, deliberately. They
            # were two differently-shaped conditions that had to agree — the text keyed on
            # `valid_assertions and window_closed`, the colour on `malicious_assertions and
            # window_closed` — and only the SDK's guarantee that malicious_assertions is a
            # subset of valid_assertions (both filter on `mask`, one additionally on `verdict`)
            # kept them in step. That is a fact about another repo holding this rendering
            # together; deciding both at once removes the dependency.
            if len(instance.valid_assertions) > 0 and instance.window_closed:
                detections = f'{len(instance.malicious_assertions)}/{len(instance.valid_assertions)} engines reported malicious'
                # ANY malicious verdict outranks the withheld-bytes signal, which is the same
                # threshold the ordinary branch applies to this same count: green on "40/50
                # engines reported malicious" is a weaker warning than the instance gave before
                # it was reconciled. Red only here, because this is the only branch that renders
                # a final count.
                paint = self._red if instance.malicious_assertions else self._green
            elif len(instance.valid_assertions) > 0:
                # Every other branch guards its counts on window_closed, because an open
                # window's numbers are not final. Not reachable through reconciliation today
                # (a STORED row carries no assertions and a SETTLED one has a closed window),
                # stated rather than left implied.
                detections = 'its scan has not finished running yet'
                paint = self._green
            else:
                detections = 'it is not scanned'
                paint = self._green
            output.append(paint(
                f'Detections: This artifact is a known-good binary{attribution}; {detections}.'))
        elif instance.community == 'stream':
            output.append(self._white('Detections: This artifact has not been scanned. You can trigger a scan now.'))
        elif len(instance.valid_assertions) == 0 and instance.window_closed and not instance.failed:
            output.append(self._white('Detections: No engines responded to this scan. You can trigger a rescan now.'))
        elif len(instance.valid_assertions) > 0 and instance.window_closed and not instance.failed:
            malicious = f'Detections: {len(instance.malicious_assertions)}/{len(instance.valid_assertions)} engines reported malicious'
            if len(instance.malicious_assertions) > 0:
                output.append(self._red(malicious))
            else:
                output.append(self._white(malicious))
        elif instance.json.get('bounty_state') == 6 and not instance.failed:
            output.append(self._white('Detections: This artifact was stored but not submitted for scanning.'))
        elif not instance.window_closed and not instance.failed:
            output.append(self._white('Detections: This scan has not finished running yet.'))
        else:
            output.append(self._white('Detections: This scan has failed. Please try again.'))

        self._open_group()
        for assertion in instance.assertions:
            if assertion.verdict is False:
                output.append(f'{self._green(assertion.engine_display_name)}: {"Clean"}')
            elif assertion.verdict is None or assertion.mask is False:
                output.append(f"{self._blue(assertion.engine_display_name)}: Engine chose not to respond to this bounty.")
            else:
                value = 'Malicious'
                if assertion.metadata:
                    value += f', metadata: {json.dumps(assertion.metadata, sort_keys=True)}'
                output.append(f'{self._red(assertion.engine_display_name)}: {value}')
        self._close_group()
        output.append(self._blue(f'Scan id: {instance.id}'))
        output.extend(self.artifact(instance, write=False))
        if instance.failed:
            output.append(self._red('Status: Failed'))
            if instance.failed_reason:
                output.append(self._red(f'Failure Reason: {instance.failed_reason}'))
        elif is_known_good:
            output.append(self._green('Status: Known good'))
        elif instance.window_closed:
            output.append(self._white('Status: Assertion window closed'))
        elif instance.community == 'stream':
            output.append(self._white('Status: This artifact has not been scanned. You can trigger a scan now.'))
        elif timeout:
            output.append(self._yellow('Status: Lookup timed-out, please retry'))
        elif instance.json.get('bounty_state') == 6:
            output.append(self._white('Status: Stored'))
        else:
            output.append(self._white('Status: Running'))
        if instance.type == 'URL':
            output.append(self._white(f'URL: {instance.filename}'))
        else:
            output.append(self._white(f'Filename: {instance.filename}'))
        output.append(self._white(f'Community: {instance.community}'))
        output.append(self._white(f'Country: {instance.country}'))

        if instance.polyscore is not None:
            formatter = self._get_score_format(instance.polyscore)
            output.append(formatter(f'PolyScore: {instance.polyscore:.20f}'))

        return self._output(output, write)

    def hunt(self, result, write=True):
        output = []
        output.append(self._blue(f'Hunt Id: {result.id}'))
        output.append(self._white(f'Status: {result.status}'))
        if result.progress is not None:
            output.append(self._white(f'Progress: {result.progress:.2f}%'))
        if result.active is not None:
            output.append(self._white(f'Active: {result.active}'))
        output.append(self._white(f'Created at: {result.created}'))
        # None: no window was requested, so the hunt reaches the platform maximum.
        if result.window_days is None:
            output.append(self._white('Time Range: Platform maximum'))
        else:
            output.append(self._white(f'Time Range: Last {result.window_days} days'))
        if result.summary:
            output.append(self._white(f'Total count: {result.summary["count"]}'))
            self._open_group()
            for rule, data in result.summary.get('rule', []).items():
                output.append(self._white(f'{rule}: {data["count"]}'))
            self._close_group()
        if result.results_csv_uri:
            output.append(self._white('Download Results CSV:'))
            self._open_group()
            output.append(self._white(result.results_csv_uri))
            self._close_group()
        if result.ruleset_name is not None:
            output.append(self._white(f'Ruleset Name: {result.ruleset_name}'))
        # Source-rule provenance. The pin guarantees the SDK parses these,
        # so None means the SERVER had no answer (specs/03).
        if result.rule_id is not None:
            output.append(self._white(f'Source Ruleset Id: {result.rule_id}'))
        if result.rule_modified is not None:
            output.append(self._white(f'Source ruleset last modified at freeze: {result.rule_modified}'))
        if result.source_rule_changed is not None:
            # Tri-state upstream: None (unknown) prints nothing; the label
            # names the reference point so it can't read as "edited recently".
            changed = 'yes' if result.source_rule_changed else 'no'
            output.append(self._white(f'Source ruleset changed since this hunt froze it: {changed}'))
        if result.yara:
            output.append(self._white(f'Ruleset Contents:\n{result.yara}'))
        return self._output(output, write)

    def hunt_deletion(self, result, write=True):
        output = []
        output.append(self._yellow('Successfully deleted Hunt:'))
        output.extend(self.hunt(result, write=False))

        return self._output(output, write)

    def historical_result(self, result, write=True):
        output = []
        output.append(self._blue(f'Id: {result.id}'))
        output.append(self._blue(f'Instance Id: {result.instance_id}'))
        output.append(self._white(f'Created at: {result.created}'))
        output.append(self._white(f'SHA256: {result.sha256}'))
        if result.sha1:
            output.append(self._white(f'SHA1: {result.sha1}'))
        if result.md5:
            output.append(self._white(f'MD5: {result.md5}'))
        output.append(self._white(f'Rule: {result.rule_name}'))
        if result.malware_family:
            output.append(self._red(f'Malware Family: {result.malware_family}'))
        if result.polyscore is not None:
            formatter = self._get_score_format(result.polyscore)
            output.append(formatter(f'PolyScore: {result.polyscore:.20f}'))
        if result.detections:
            if result.detections['total'] == 0:
                output.append(self._white('Detections: No engines responded to this scan. You can trigger a rescan now.'))
            else:
                malicious = f'Detections: {result.detections["malicious"]}/{result.detections["total"]} engines reported malicious'
                if result.detections['malicious'] > 0:
                    output.append(self._red(malicious))
                else:
                    output.append(self._white(malicious))
        if result.tags:
            output.append(self._white(f'Tags: {result.tags}'))
        output.extend(self._matched_strings(result.matched_strings,
                                            result.matched_strings_dropped))
        if result.download_url:
            output.append(self._white(f'Download Url: {result.download_url}'))
        return self._output(output, write)

    def live_result(self, result, write=True):
        output = []
        output.append(self._blue(f'Id: {result.id}'))
        output.append(self._blue(f'Instance Id: {result.instance_id}'))
        output.append(self._white(f'Created at: {result.created}'))
        output.append(self._white(f'SHA256: {result.sha256}'))
        if result.sha1:
            output.append(self._white(f'SHA1: {result.sha1}'))
        if result.md5:
            output.append(self._white(f'MD5: {result.md5}'))
        output.append(self._white(f'Rule: {result.rule_name}'))
        if result.malware_family:
            output.append(self._red(f'Malware Family: {result.malware_family}'))
        if result.polyscore is not None:
            formatter = self._get_score_format(result.polyscore)
            output.append(formatter(f'PolyScore: {result.polyscore:.20f}'))
        if result.detections:
            if result.detections['total'] == 0:
                output.append(self._white('Detections: No engines responded to this scan. You can trigger a rescan now.'))
            else:
                malicious = f'Detections: {result.detections["malicious"]}/{result.detections["total"]} engines reported malicious'
                if result.detections['malicious'] > 0:
                    output.append(self._red(malicious))
                else:
                    output.append(self._white(malicious))
        if result.tags:
            output.append(self._white(f'Tags: {result.tags}'))
        output.extend(self._matched_strings(result.matched_strings,
                                            result.matched_strings_dropped))
        if result.download_url:
            output.append(self._white(f'Download Url: {result.download_url}'))
        return self._output(output, write)

    def ruleset(self, result, write=True, contents=False):
        output = []
        output.append(self._blue(f'Ruleset Id: {result.id}'))
        if result.livescan_id:
            output.append(self._yellow(f'Live Hunt Id: {result.livescan_id}'))
            output.append(self._white(f'Live Hunt Created at: {result.livescan_created}'))
        output.append(self._white(f'Name: {result.name}'))
        output.append(self._white(f'Description: {result.description}'))
        output.append(self._white(f'Created at: {result.created}'))
        output.append(self._white(f'Modified at: {result.modified}'))
        # The pin guarantees the SDK parses these, so None means the SERVER
        # had no answer — never an older SDK (specs/03).
        if result.favorite:
            output.append(self._yellow('Favorite: yes'))
            if result.favorited_at is not None:
                output.append(self._white(f'Favorited at: {result.favorited_at}'))
        if result.rule_count is not None:
            output.append(self._white(f'Rules in ruleset: {result.rule_count}'))
        if result.historical_hunt_count is not None:
            output.append(self._white(f'Historical hunts triggered: {result.historical_hunt_count}'))
        if result.new_results_count is not None:
            # The badge is a stored counter the server's scheduled refresh
            # maintains. The response carries no window and a caller cannot
            # choose one, so the label must not imply a window; the marker
            # below is what says how fresh the number is.
            output.append(self._white(f'New live results: {result.new_results_count}'))
            if result.new_results_counted_at is not None:
                output.append(self._white(f'New-results count refreshed at: {result.new_results_counted_at}'))
        if contents:
            output.append(self._white(f'Ruleset Contents:\n{result.yara}'))
        return self._output(output, write)

    def ruleset_favorite(self, result, write=True):
        output = []
        output.append(self._blue(f'Ruleset Id: {result.id}'))
        starred = result.favorite
        # Nested under `starred`, matching `ruleset` above: the timestamp
        # describes the star, so an unstar response still carrying one must not
        # render "Favorite: no" with a "Favorited at" beneath it.
        if starred:
            output.append(self._yellow('Favorite: yes'))
            if result.favorited_at is not None:
                output.append(self._white(f'Favorited at: {result.favorited_at}'))
        else:
            output.append(self._white('Favorite: no'))
        used = result.favorites_used
        limit = result.favorites_limit
        if used is not None and limit is not None:
            # server-owned budget counters — the client never counts
            output.append(self._white(f'Favorites used: {used} of {limit}'))
        return self._output(output, write)

    def tag_link(self, result, write=True):
        output = []
        output.append(self._blue(f'SHA256: {result.sha256}'))
        output.append(self._white(f'First seen: {result.first_seen}'))
        output.append(self._white(f'Tags: {result.tags}'))
        output.append(self._white(f'Families: {result.families}'))
        output.append(self._white(f'Emerging: {result.emerging}'))
        return self._output(output, write)

    def family(self, result, write=True):
        output = []
        output.append(self._blue(f'Family: {result.name}'))
        output.append(self._white(f'Emerging: {result.emerging}'))
        return self._output(output, write)

    def tag(self, result, write=True):
        output = []
        output.append(self._blue(f'Tag: {result.name}'))
        return self._output(output, write)

    def known_good(self, result, write=True):
        output = []
        output.append(self._blue(f'Known Good SHA256: {result.sha256}'))
        if result.sources:
            output.append(self._white(f'Sources: {", ".join(result.sources)}'))
        if result.artifact_instance_id:
            output.append(self._white(f'Artifact Instance ID: {result.artifact_instance_id}'))
        if result.created:
            output.append(self._white(f'Created: {pretty_print_datetime(result.created)}'))
        # The delete response is minimal ({sha256, deleted}); surface it.
        if result.json.get('deleted'):
            output.append(self._white('Deleted: True'))
        return self._output(output, write)

    def local_artifact(self, artifact, write=True):
        output = []
        output.append(self._white(f'Successfully downloaded artifact {artifact.artifact_name} to {artifact.name}'))
        return self._output(output, write)

    def _dfs_mapping_render(self, output, path, tree, depth=0):
        tree_string = (' | ' * (depth - 1)) + ' +-' if depth > 0 else ''
        current_path = '.'.join(path)
        if not tree or tree.keys() == {'type'} or 'example' in tree.keys():
            output.append(self._white(tree_string + current_path))
        else:
            if path:
                output.append(self._white(tree_string + current_path))
            for k, v in tree.items():
                self._dfs_mapping_render(output, path + [k], v, depth=depth + 1)

    def mapping(self, mapping, write=True):
        output = []
        output.append(self._white('============================= Mapping ============================='))
        self._dfs_mapping_render(output, [], mapping.json)
        return self._output(output, write)

    def iocs(self, iocs, write=True):
        output = []
        output.append(self._white('============================= IOCs ============================='))
        for result in iocs:
            data = result.json
            if type(data) is dict:
                output.append(self._white(f'ImpHash: {data["imphash"]}'))
                output.append(self._white(f'IPs: {", ".join(data["ips"])}'))
                output.append(self._white(f'URLs: {", ".join(data["urls"])}'))
                output.append(self._white(f'TTPs: {", ".join(data["ttps"])}'))
            else:
                output.append(self._white(f'SHA256: {data}'))
        return self._output(output, write)
    
    def ioc(self, ioc, write=True):
        output = []
        output.append(self._white('============================= IOC ============================='))
        data = ioc.json
        if type(data) is dict:
            output.append(self._white(f'ImpHash: {data["imphash"]}'))
            output.append(self._white(f'IPs: {", ".join(data["ips"])}'))
            output.append(self._white(f'URLs: {", ".join(data["urls"])}'))
            output.append(self._white(f'TTPs: {", ".join(data["ttps"])}'))
        else:
            output.append(self._white(f'SHA256: {data}'))
        return self._output(output, write)
    
    def known_host(self, ioc_known, write=True):
        output = []
        output.append(self._white('============================= Known IOC ============================='))
        output.append(self._white(f'ID: {ioc_known.json["id"]}'))
        output.append(self._white(f'type: {ioc_known.json["type"]}'))
        output.append(self._white(f'host: {ioc_known.json["host"]}'))
        output.append(self._white(f'source: {ioc_known.json["source"]}'))
        output.append(self._white(f'good: {ioc_known.json["good"]}'))
        return self._output(output, write)

    def artifact_metadata(self, instance, write=True, only=None):
        output = []
        output.append(self._white('============================= Metadata Status ============================='))
        output.append(self._blue(f'Scan id: {instance.id}'))

        self._open_group()
        max_len = 0
        entries = sorted(iter(m for m in instance.json['metadata']),
                         key=lambda m: m['updated'], reverse=True)
        for metadata in entries:
            if only is None or metadata['tool'] in only:
                max_len = max(max_len, len(metadata['tool']))
        for metadata in entries:
            if only is None or metadata['tool'] in only:
                tool = self._white(metadata['tool'].rjust(max_len))
                output.append(f'{tool}: Updated at {pretty_print_datetime(metadata["updated"])}')
        self._close_group()

        return self._output(output, write)

    def sandbox_providers(self, result, write=True):
        output = []
        for provider in result.json['result'].values():
            output.append(self._white('============================= Provider ============================='))
            output.append(self._blue(f'slug: {provider["slug"]}'))
            output.append(self._white(f'name: {provider["name"]}'))
            output.append(self._white(f'tool: {provider["tool"]}'))
            self._open_group()
            for vm in provider['vms'].values():
                output.append(self._white('============================= VM ============================='))
                for k, v in vm.items():
                    output.append(self._white(f'{k}: {v}'))
            self._close_group()
        return self._output(output, write)
    
    def sandbox_task(self, task, write=True):
        output = []
        output.append(self._white('============================= Sandbox Task ============================='))
        output.append(self._blue(f'ID: {task.id}'))
        output.append(self._blue(f'SHA256: {task.sha256}'))
        artifact_type = task.config.get("artifact_type", 'FILE') if task.config else 'FILE'
        output.append(self._white(f'Type: {artifact_type}'))
        if artifact_type == 'URL':
            output.append(self._white(f'URL: {task.artifact["filename"]}'))
        else:
            output.append(self._white(f'Filename: {task.artifact["filename"]}'))
            output.append(self._white(f'File type: mimetype: {task.artifact["mimetype"]}, '
                                      f'extended_info: {task.artifact["extended_type"]}'))
        output.append(self._white(f'Sandbox Provider: {task.sandbox}'))
        output.append(self._white(f'Created: {task.created}'))
        output.append(self._white(f'Community: {task.community}'))
        output.append(self._white(f'Instance ID: {task.instance_id}'))
        if task.status in ('FAILED', 'FAILED_REIMBURSED', 'TIMEDOUT_REIMBURSED', 'TIMEDOUT'):
            output.append(self._red(f'Status: {task.status}'))
            if task.artifact.get("failed_reason"):
                output.append(self._red(f'Failure Reason: {task.artifact["failed_reason"]}'))
            if task.config and task.config.get('errors'):
                output.append(self._white(f'Errors:'))
                self._open_group()
                for error in task.config['errors']:
                    output.append(self._yellow(error))
                self._close_group()
        elif task.status == 'SUCCEEDED':
            output.append(self._green(f'Status: {task.status}'))
        else:
            output.append(self._yellow(f'Status: {task.status}'))

        if task.account_number:
            output.append(self._white(f'Account Number: {task.account_number}'))
        if task.team_account_number:
            output.append(self._white(f'Team Account Number: {task.team_account_number}'))

        if task.sandbox_artifacts:
            output.append(self._white('Sandbox Artifacts:'))
        self._open_group()
        for artifact in task.sandbox_artifacts:
            output_string = f'{artifact.type}: '
            if artifact.name:
                output_string += f'{artifact.name}, '
            if artifact.mimetype:
                output_string += f'{artifact.mimetype}, '
            output_string += f'Instance ID: {artifact.instance_id}'
            output.append(self._white(output_string))
        self._close_group()

        if task.report:
            output.append(self._white('report: use `--fmt pretty-json` to see report content'))

        return self._output(output, write)

    def metadata(self, instance, write=True):
        output = []
        output.append(self._white('============================= Metadata ============================='))
        output.append(self._blue(f'Artifact id: {instance.id}'))
        output.append(self._white(f'Created: {instance.created}'))

        if instance.sha256:
            output.append(self._white(f'SHA256: {instance.sha256}'))
        if instance.sha1:
            output.append(self._white(f'SHA1: {instance.sha1}'))
        if instance.md5:
            output.append(self._white(f'MD5: {instance.md5}'))
        if instance.ssdeep:
            output.append(self._white(f'SSDEEP: {instance.ssdeep}'))
        if instance.tlsh:
            output.append(self._white(f'TLSH: {instance.tlsh}'))

        if instance.first_seen:
            output.append(self._white(f'First seen: {instance.first_seen}'))
        if instance.last_scanned:
            output.append(self._white(f'Last scanned: {instance.last_scanned}'))
            # Deprecated
            output.append(self._white(f'Last seen: {instance.last_scanned}'))

        if instance.mimetype:
            output.append(self._white(f'Mimetype: {instance.mimetype}'))
        if instance.extended_mimetype:
            output.append(self._white(f'Extended mimetype: {instance.extended_mimetype}'))
        if instance.malicious:
            output.append(self._white(f'Malicious: {instance.malicious}'))
        if instance.benign:
            output.append(self._white(f'Benign: {instance.benign}'))
        if instance.total_detections:
            output.append(self._white(f'Total detections: {instance.total_detections}'))

        if instance.domains:
            output.append(self._white('Domains:'))
            self._open_group()
            output.append(self._white(', '.join(instance.domains)))
            self._close_group()
        if instance.ipv4:
            output.append(self._white('Ipv4:'))
            self._open_group()
            output.append(self._white(', '.join(instance.ipv4)))
            self._close_group()
        if instance.ipv6:
            output.append(self._white('Ipv6:'))
            self._open_group()
            output.append(self._white(', '.join(instance.ipv6)))
            self._close_group()
        if instance.urls:
            output.append(self._white('Urls:'))
            self._open_group()
            output.append(self._white(', '.join(instance.urls)))
            self._close_group()

        if instance.filenames:
            output.append(self._white('Filenames:'))
            self._open_group()
            output.append(self._white(', '.join(instance.filenames)))
            self._close_group()

        return self._output(output, write)

    def assertions(self, instance, write=True):
        output = []
        output.append(self._white('============================= Assertions Job ============================='))
        output.append(self._blue(f'Assertions Job id: {instance.id}'))
        output.append(self._white(f'Engine id: {instance.engine_id}'))
        output.append(self._white(f'Created at: {instance.created}'))
        output.append(self._white(f'Start date: {instance.date_start}'))
        output.append(self._white(f'End date: {instance.date_end}'))

        if instance.storage_path is not None:
            output.append(self._white(f'Download: {instance.storage_path}'))
            output.append(self._white(f'True Positive: {instance.true_positive}'))
            output.append(self._white(f'True Negative: {instance.true_negative}'))
            output.append(self._white(f'False Positive: {instance.false_positive}'))
            output.append(self._white(f'False Negative: {instance.false_negative}'))
            output.append(self._white(f'Suspicious: {instance.suspicious}'))
            output.append(self._white(f'Unknown: {instance.unknown}'))
            output.append(self._white(f'Total: {instance.total}'))

        return self._output(output, write)

    def votes(self, instance, write=True):
        output = []
        output.append(self._white('============================= Votes Job ============================='))
        output.append(self._blue(f'Votes Job id: {instance.id}'))
        output.append(self._white(f'Engine id: {instance.engine_id}'))
        output.append(self._white(f'Created at: {instance.created}'))
        output.append(self._white(f'Start date: {instance.date_start}'))
        output.append(self._white(f'End date: {instance.date_end}'))

        if instance.storage_path is not None:
            output.append(self._white(f'Download: {instance.storage_path}'))
            output.append(self._white(f'True Positive: {instance.true_positive}'))
            output.append(self._white(f'True Negative: {instance.true_negative}'))
            output.append(self._white(f'False Positive: {instance.false_positive}'))
            output.append(self._white(f'False Negative: {instance.false_negative}'))
            output.append(self._white(f'Suspicious: {instance.suspicious}'))
            output.append(self._white(f'Unknown: {instance.unknown}'))
            output.append(self._white(f'Total: {instance.total}'))

        return self._output(output, write)

    def event(self, event, write=True):
        output = []
        output.append(self._white('============================= Event ============================='))
        output.append(self._white(f'event_timestamp: {event.json["event_timestamp"]}'))
        output.append(self._white(f'event_type: {event.json["event_type"]}'))
        output.append(self._white(f'source: {event.json["source"]}'))
        output.append(self._white(f'team_account_id: {event.json["team_account_id"]}'))
        output.append(self._white(f'user_account_id: {event.json["user_account_id"]}'))
        for key in event.json:
            if key not in {'event_timestamp', 'event_type', 'source', 'team_account_id', 'user_account_id'}:
                output.append(self._white(f'{key}: {event.json[key]}'))
        return self._output(output, write)

    def bundle_task(self, zip_task, write=True):
        output = []
        output.append(self._white('============================= Sample Bundle ============================='))
        output.append(self._blue(f'ID: {zip_task.id}'))
        output.append(self._white(f'Community: {zip_task.community}'))
        output.append(self._white(f'Created: {zip_task.created}'))
        if zip_task.instance_ids:
            output.append(self._white(f'Instance IDs: {zip_task.instance_ids}'))
        state_writer = self._red if zip_task.state == 'FAILED' else self._yellow
        output.append(state_writer(f'State: {zip_task.state}'))
        if zip_task.url:
            output.append(self._white(f'URL: {zip_task.url}'))
        return self._output(output, write)

    def artifact_deletion(self, deletion, write=True):
        output = []
        output.append(self._white('============================= Artifact Deletion ============================='))
        output.append(self._blue(f'ID: {deletion.id}'))
        output.append(self._white(f'Instance ID: {deletion.instance_id}'))
        output.append(self._white(f'SHA256: {deletion.sha256}'))
        output.append(self._white(f'Artifact Type: {deletion.artifact_type}'))
        output.append(self._white(f'Community: {deletion.community}'))
        if deletion.created:
            output.append(self._white(f'Created: {pretty_print_datetime(deletion.created)}'))
        if deletion.updated:
            output.append(self._white(f'Updated: {pretty_print_datetime(deletion.updated)}'))
        state = deletion.state
        state_writer = self._green if state == 'COMPLETED' else (self._red if state == 'FAILED' else self._yellow)
        output.append(state_writer(f'State: {state}'))
        if deletion.completed:
            output.append(self._white(f'Completed: {pretty_print_datetime(deletion.completed)}'))
        if deletion.error:
            output.append(self._red(f'Error: {deletion.error}'))
        result = deletion.result
        if result is not None:
            counters = (('Instances Deleted', result.instances_deleted),
                        ('Objects Purged', result.objects_purged),
                        ('Objects Already Absent', result.objects_already_absent),
                        ('Archives Requeued', result.archives_requeued),
                        ('Bundles Withdrawn', result.bundles_withdrawn))
            for label, count in counters:
                if count is not None:
                    output.append(self._white(f'{label}: {count}'))
            if result.objects_retained:
                # Yellow: bytes the deletion left in place, each under the server's reason code.
                # see specs/03-formatters.md § Artifact deletions
                output.append(self._yellow('Objects Retained:'))
                self._open_group()
                for retained in result.objects_retained:
                    output.append(self._yellow(f'{retained["reason"]}: {retained["count"]}'))
                self._close_group()
            else:
                output.append(self._white('Objects Retained: none'))
        return self._output(output, write)

    def report_task(self, report, write=True):
        output = []
        output.append(self._white('============================= Report ============================='))
        output.append(self._blue(f'ID: {report.id}'))
        output.append(self._white(f'Community: {report.community}'))
        output.append(self._white(f'Created: {report.created}'))
        output.append(self._white(f'Type: {report.type}'))
        output.append(self._white(f'Format: {report.format}'))
        if report.template_id:
            output.append(self._white(f'Template ID: {report.template_id}'))
        if 'includes' in report.template_metadata:
            output.append(self._white(f'Includes: {", ".join(report.template_metadata["includes"])}'))
        if report.instance_id:
            output.append(self._white(f'Scan ID: {report.instance_id}'))
        elif report.sandbox_task_id:
            output.append(self._white(f'Sandbox ID: {report.sandbox_task_id}'))
        state_writer = self._red if report.state == 'FAILED' else self._yellow
        output.append(state_writer(f'State: {report.state}'))
        if report.url:
            output.append(self._white(f'URL: {report.url}'))
        return self._output(output, write)

    def llm_report_task(self, report, write=True):
        output = []
        output.append(self._white('============================= LLM Report ============================='))
        output.append(self._blue(f'ID: {report.id}'))
        output.append(self._white(f'Community: {report.community}'))
        output.append(self._blue(f'Created: {report.created}'))
        output.append(self._white(f'State: {report.state}'))
        if report.cape_sandbox_task_id:
            output.append(self._blue(f'Cape Sandbox Task ID: {report.cape_sandbox_task_id}'))
        if report.triage_sandbox_task_id:
            output.append(self._blue(f'Triage Sandbox Task ID: {report.triage_sandbox_task_id}'))
        if report.instance_id:
            output.append(self._blue(f'Instance ID: {report.instance_id}'))
        if report.url:
            output.append(self._white(f'URL: {report.url}'))
        return self._output(output, write)

    def report_template(self, template, write=True):
        output = []
        output.append(self._white('============================= Report Template ============================='))
        output.append(self._blue(f'ID: {template.id}'))
        output.append(self._white(f'Template Name: {template.template_name}'))
        output.append(self._white(f'Created: {template.created}'))
        if template.primary_color:
            output.append(self._white(f'Primary Color: {template.primary_color}'))
        if template.is_default:
            output.append(f'Is Default: {template.is_default}')
        if template.includes:
            output.append(self._white(f'Includes: {", ".join(template.includes)}'))
        if template.footer_text:
            output.append(self._white(f'Footer Text: {template.footer_text}'))
        if template.last_page_text:
            output.append(self._white(f'Last Page Text: {template.last_page_text}'))
        if template.logo_content_length:
            output.append(self._white(f'Logo Content Length: {template.logo_content_length}'))
            output.append(self._white(f'Logo Content Type: {template.logo_content_type}'))
            output.append(self._white(f'Logo URL: {template.logo_url}'))
            output.append(self._white(f'Logo Height: {template.logo_height}'))
            output.append(self._white(f'Logo Width: {template.logo_width}'))
        return self._output(output, write)

    def account_whois(self, account, write=True):
        output = []
        output.append(self._white('============================= Account Details ============================='))
        if account.account_type == 'user':
            output.append(self._blue(f'User Account Number: {account.account_number}'))
        else:
            output.append(self._blue(f'Account Number: {account.account_number}'))
            if account.account_type == 'team':
                output.append(self._blue(f'User Account Number: {account.user_account_number}'))
        output.append(self._white(f'Account Name: {account.account_name}'))
        output.append(self._white(f'Account Type: {account.account_type}'))
        if account.tenant:
            output.append(self._white(f'Tenant: {account.tenant}'))
        output.append(self._white(f'Communities: {", ".join(account.communities)}'))
        return self._output(output, write)

    def account_features(self, quota, write=True):
        output = []
        output.append(self._white('========================= Account Plan ========================='))

        if quota.user_account_number == quota.account_number:
            output.append(self._blue(f'User Account Number: {quota.user_account_number}'))
        else:
            output.append(self._blue(f'Account Number: {quota.account_number}'))
            output.append(self._blue(f'User Account Number: {quota.user_account_number}'))
        if quota.tenant:
            output.append(self._white(f'Tenant: {quota.tenant}'))
        output.append(self._white(f'Account Plan Name: {quota.account_plan_name}'))
        output.append(self._white(f'Plan Period Start: {quota.plan_period_start}'))
        if quota.plan_period_end:
            output.append(self._white(f'Plan Period End: {quota.plan_period_end}'))
        output.append(self._white(f'Window Start: {quota.window_start}'))
        output.append(self._white(f'Window End: {quota.window_end}'))
        output.append(self._white(f'Daily API Limit: {quota.daily_api_limit}'))
        output.append(self._white(f'Daily API Remaining: {quota.daily_api_remaining}'))
        output.append(self._white(f'Has Stream Access?: {"Yes" if quota.has_stream_access else "No"}'))
        if quota.is_trial:
            output.append(self._white('Is Trial?: Yes'))
            if quota.is_trial_expired:
                output.append(self._red('Is Trial Expired?: Yes'))
            else:
                output.append(self._white('Is Trial Expired?: No'))
            output.append(self._white(f'Trial Started At: {quota.trial_started_at}'))
            output.append(self._white(f'Trial Ended At: {quota.trial_ended_at}'))
        else:
            output.append(self._white('Is Trial?: No'))
        output.append(self._white('\n================== Account Features and Quota =================='))
        for feature in quota.features:
            output.append(self._yellow(f'Name: {feature["name"]}'))
            output.append(self._white(f'Tag: {feature["tag"]}'))
            output.append(self._white(f'Value: {feature["value"]}'))
            if feature.get("backing_feature"):
                output.append(self._white(f'Backing Feature: {feature["backing_feature"]}'))
            if feature["base_uses"]:
                output.append(self._white(f'Base Uses: {feature["base_uses"]}'))
                if feature["remaining_uses"]:
                    output.append(self._white(f'Remaining Uses: {feature["remaining_uses"]}'))
                else:
                    output.append(self._red(f'Remaining Uses: {feature["remaining_uses"]}'))
                if feature["overage"]:
                    output.append(self._white(f'Overage: {feature["overage"]}'))
            output.append(self._white("---"))
        return self._output(output, write)

    def llm_prompt_config(self, config, write=True):
        output = []
        output.append(self._white('============================= LLM Prompt Config ============================='))
        output.append(self._blue(f'ID: {config.id}'))
        output.append(self._white(f'Name: {config.name}'))
        output.append(self._white(f'Is Active: {config.is_active}'))
        if config.created:
            output.append(self._white(f'Created: {config.created}'))
        output.append(self._white(f'System Prompt: {config.system_prompt}'))
        if config.cape_only_prompt:
            output.append(self._white(f'Cape-Only Prompt: {config.cape_only_prompt}'))
        if config.triage_only_prompt:
            output.append(self._white(f'Triage-Only Prompt: {config.triage_only_prompt}'))
        if config.scan_only_prompt:
            output.append(self._white(f'Scan-Only Prompt: {config.scan_only_prompt}'))
        return self._output(output, write)

    def metadata_field_properties(self, props, write=True):
        output = []
        output.append(self._white('========================= Metadata Field Properties ========================='))
        output.append(self._blue(f'Field Path: {props.field_path}'))
        output.append(self._white(f'Description: {props.description}'))
        if props.example:
            output.append(self._white(f'Example: {props.example}'))
        if props.category:
            output.append(self._white(f'Category: {props.category}'))
        if props.aliases:
            output.append(self._white(f'Aliases: {", ".join(props.aliases)}'))
        if props.created:
            output.append(self._white(f'Created: {props.created}'))
        if props.updated:
            output.append(self._white(f'Updated: {props.updated}'))
        return self._output(output, write)

    def webhook(self, webhook, write=True):
        output = []
        output.append(self._white('============================= Webhook ============================='))
        output.append(self._blue(f'ID: {webhook.id}'))
        output.append(self._white(f'Webhook URI: {webhook.webhook_uri}'))
        output.append(self._white(f'Account Number: {webhook.account_number}'))
        if webhook.team_account_number:
            output.append(self._white(f'Team Account Number: {webhook.team_account_number}'))
        status_writer = self._green if webhook.status == 'enabled' else self._yellow
        output.append(status_writer(f'Status: {webhook.status}'))
        if webhook.events:
            output.append(self._white(f'Events: {json.dumps(webhook.events, indent=2)}'))
        return self._output(output, write)

    def sample(self, result, write=True):
        output = []
        output.append(self._white('============================= Sample ============================='))

        # Artifact Instance section
        artifact_instance = result.artifact_instance
        if artifact_instance:
            output.append(self._blue('--- Artifact Instance ---'))
            if artifact_instance.get('sha256'):
                output.append(self._white(f'SHA256: {artifact_instance.get("sha256")}'))
            if artifact_instance.get('id'):
                output.append(self._white(f'Instance ID: {artifact_instance.get("id")}'))
            if artifact_instance.get('sha1'):
                output.append(self._white(f'SHA1: {artifact_instance.get("sha1")}'))
            if artifact_instance.get('md5'):
                output.append(self._white(f'MD5: {artifact_instance.get("md5")}'))
            if artifact_instance.get('mimetype'):
                output.append(self._white(f'Mimetype: {artifact_instance.get("mimetype")}'))
            if artifact_instance.get('extended_type'):
                output.append(self._white(f'Extended Type: {artifact_instance.get("extended_type")}'))
            if artifact_instance.get('size'):
                output.append(self._white(f'Size: {artifact_instance.get("size")}'))
            if artifact_instance.get('first_seen'):
                output.append(self._white(f'First Seen: {artifact_instance.get("first_seen")}'))
            if artifact_instance.get('polyscore') is not None:
                formatter = self._get_score_format(artifact_instance.get('polyscore'))
                output.append(formatter(f'PolyScore: {artifact_instance.get("polyscore"):.20f}'))
        else:
            output.append(self._yellow('--- Artifact Instance: Not found ---'))

        # Sandbox section
        sandbox = result.sandbox
        if sandbox:
            output.append(self._blue('--- Sandbox ---'))
            # Cape
            cape = sandbox.get('cape', {})
            if cape:
                output.append(self._white('  Cape:'))
                self._open_group()
                output.append(self._white(f'ID: {cape.get("id")}'))
                output.append(self._white(f'Status: {cape.get("status")}'))
                output.append(self._white(f'Created: {cape.get("created")}'))
                self._close_group()
            else:
                output.append(self._yellow('  Cape: Not found'))
            # Triage
            triage = sandbox.get('triage', {})
            if triage:
                output.append(self._white('  Triage:'))
                self._open_group()
                output.append(self._white(f'ID: {triage.get("id")}'))
                output.append(self._white(f'Status: {triage.get("status")}'))
                output.append(self._white(f'Created: {triage.get("created")}'))
                self._close_group()
            else:
                output.append(self._yellow('  Triage: Not found'))
        else:
            output.append(self._yellow('--- Sandbox: Not found ---'))

        # Metadata section
        metadata = result.metadata
        if metadata:
            output.append(self._blue('--- Metadata ---'))
            if metadata.get('artifact', {}).get('id'):
                output.append(self._white(f'Artifact ID: {metadata.get("artifact", {}).get("id")}'))
            if metadata.get('artifact', {}).get('sha256'):
                output.append(self._white(f'SHA256: {metadata.get("artifact", {}).get("sha256")}'))
            if metadata.get('scan', {}).get('detections'):
                detections = metadata.get('scan', {}).get('detections', {})
                output.append(self._white(f'Detections: {detections.get("malicious", 0)}/{detections.get("total", 0)} malicious'))
        else:
            output.append(self._yellow('--- Metadata: Not found ---'))

        # LLM Report Task section
        llm_report_task = result.llm_report_task
        if llm_report_task:
            output.append(self._blue('--- LLM Report Task ---'))
            self._open_group()
            if llm_report_task.get('id'):
                output.append(self._white(f'ID: {llm_report_task.get("id")}'))
            if llm_report_task.get('model'):
                output.append(self._white(f'Model: {llm_report_task.get("model")}'))
            state = llm_report_task.get('state')
            if state:
                state_writer = self._green if state == 'SUCCEEDED' else (self._red if state == 'FAILED' else self._yellow)
                output.append(state_writer(f'State: {state}'))
            if llm_report_task.get('created'):
                output.append(self._white(f'Created: {llm_report_task.get("created")}'))
            if llm_report_task.get('community'):
                output.append(self._white(f'Community: {llm_report_task.get("community")}'))
            if llm_report_task.get('instance_id'):
                output.append(self._white(f'Instance ID: {llm_report_task.get("instance_id")}'))
            if llm_report_task.get('cape_sandbox_task_id'):
                output.append(self._white(f'Cape Sandbox Task ID: {llm_report_task.get("cape_sandbox_task_id")}'))
            if llm_report_task.get('triage_sandbox_task_id'):
                output.append(self._white(f'Triage Sandbox Task ID: {llm_report_task.get("triage_sandbox_task_id")}'))
            if llm_report_task.get('url'):
                output.append(self._white(f'URL: {llm_report_task.get("url")}'))
            self._close_group()

        # Tasks section
        tasks = result.tasks
        if tasks:
            output.append(self._blue('--- Tasks ---'))
            self._open_group()
            task_items = [
                ('Artifact Instance', 'artifact_instance'),
                ('IP Analyzer',       'ip_analyzer'),
                ('LLM Report',        'llm_report'),
                ('Metadata',          'metadata'),
                ('Sandbox Cape',      'sandbox_cape'),
                ('Sandbox Triage',    'sandbox_triage'),
            ]
            for label, key in task_items:
                task = tasks.get(key)
                if task is None:
                    continue
                rendered_id = task.get('rendered_id')
                requested_id = task.get('requested_id')
                requested_status = task.get('requested_status')
                id_to_show = requested_id or rendered_id
                if requested_status and id_to_show:
                    output.append(self._yellow(f'{label}: ID {id_to_show} ({requested_status})'))
                elif requested_status:
                    output.append(self._yellow(f'{label}: {requested_status}'))
                elif id_to_show:
                    output.append(self._green(f'{label}: ID {id_to_show} (ready)'))
                else:
                    output.append(self._white(f'{label}: not available'))
            self._close_group()

        return self._output(output, write)

    def _paint(self, text, fg):
        """Apply a colour, or don't — the one place `self.color` is honoured.

        It used to be assigned and never read, so every one of these helpers styled
        unconditionally and `--no-color` was a no-op for text output — invisible in practice
        because click strips ANSI when stdout is not a tty. (`PrettyJSONOutput` did honour it,
        which is why the flag looked wired up; plain `JSONOutput` emits unstyled JSON and has
        nothing to honour.) Not decorated with `is_grouped`: the callers already are, and the
        indent must be applied exactly once.
        """
        return click.style(text, fg=fg) if self.color else text

    @is_grouped
    def _white(self, text):
        return self._paint(text, 'white')

    @is_grouped
    def _yellow(self, text):
        return self._paint(text, 'yellow')

    @is_grouped
    def _red(self, text):
        return self._paint(text, 'red')

    @is_grouped
    def _blue(self, text):
        return self._paint(text, 'blue')

    @is_grouped
    def _green(self, text):
        return self._paint(text, 'green')

    def _open_group(self):
        self._depth += 1

    def _close_group(self):
        self._depth -= 1
