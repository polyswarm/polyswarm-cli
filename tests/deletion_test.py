"""``deletion create`` / ``deletion get``: wiring, rendering and the server's refusals.

The commands run through autospec'd SDK-boundary mocks (specs/04-testing.md, Style 1), so every
call is also a signature check against the installed SDK. The deletions are real SDK resources
built from dicts, and each refusal is the exception the SDK's own ``parse_response`` raises for
that status, so a renamed attribute or a remapped status fails here rather than in the field.
The colour rules are Style 3 formatter tests on the same resources.
"""
import json
from unittest import TestCase, mock

import click
import httpx
from click.testing import CliRunner
from polyswarm_api import core, resources

from polyswarm.client import polyswarm as client
from polyswarm.formatters import text

_GLOBALS = ['-a', '1' * 32, '-u', 'http://ai:9696/v3', '-c', 'gamma', '--no-color']
_SHA256 = '275a021bbfb6489e54d471899f7db9d1663fc695ec2fe2a2c4538aabf651fd0f'
_DELETION_ID = '61437722155206311'
_INSTANCE_ID = '30711954081537520'


def _payload(**overrides):
    content = {
        'id': _DELETION_ID,
        'instance_id': _INSTANCE_ID,
        'sha256': _SHA256,
        'artifact_type': 'FILE',
        'community': 'private-acme',
        'state': 'COMPLETED',
        'created': '2026-12-08T19:00:00.123456+00:00',
        'updated': '2026-12-08T19:02:11.654321+00:00',
        'completed': '2026-12-08T19:02:11.654321+00:00',
        'error': None,
        'result': {
            'instances_deleted': 3,
            'objects_purged': 7,
            'objects_already_absent': 1,
            'objects_retained': [{'reason': 'PUBLIC_STORE', 'count': 1},
                                 {'reason': 'SHARED_WITH_LIVE_ARTIFACT', 'count': 2}],
            'archives_requeued': 1,
            'bundles_withdrawn': 2,
        },
    }
    content.update(overrides)
    return content


_QUEUED = _payload(state='QUEUED', updated='2026-12-08T19:00:00.123456+00:00', completed=None,
                   result={'instances_deleted': 0, 'objects_purged': 0, 'objects_already_absent': 0,
                           'objects_retained': [], 'archives_requeued': 0, 'bundles_withdrawn': 0})
_FAILED = _payload(state='FAILED', completed=None, error='STORAGE_UNAVAILABLE',
                   result={'instances_deleted': 3, 'objects_purged': 2, 'objects_already_absent': 0,
                           'objects_retained': [], 'archives_requeued': 0, 'bundles_withdrawn': 0})


def _deletion(content):
    return resources.ArtifactDeletion(content, api=None)


def _refusal(status, message, errors=None):
    """The exception the SDK raises when the server answers ``status`` with its error envelope."""
    request = core.PolyswarmRequest(api=None, method='DELETE', url='http://ai:9696/v3/instance',
                                    params={'id': _INSTANCE_ID})
    envelope = {'status': 'error', 'result': message, 'errors': errors}
    try:
        core.parse_response(httpx.Response(status, json=envelope), request)
    except Exception as exc:
        return exc
    raise AssertionError(f'the SDK accepted a {status}')


class DeletionCommandTest(TestCase):
    def _invoke(self, method, args, **patch_kwargs):
        with mock.patch(f'polyswarm_api.api.PolyswarmAPI.{method}', autospec=True,
                        **patch_kwargs) as sdk_method:
            result = CliRunner().invoke(client.polyswarm_cli, _GLOBALS + args,
                                        catch_exceptions=False)
        return result, sdk_method

    def test_create_forwards_the_instance_id_and_renders_the_queued_deletion(self):
        result, create = self._invoke('instance_deletion_create', ['deletion', 'create', _INSTANCE_ID],
                                      return_value=_deletion(_QUEUED))
        assert result.exit_code == 0, result.output
        create.assert_called_once_with(mock.ANY, _INSTANCE_ID)
        assert result.stdout.splitlines() == [
            '============================= Artifact Deletion =============================',
            f'ID: {_DELETION_ID}',
            f'Instance ID: {_INSTANCE_ID}',
            f'SHA256: {_SHA256}',
            'Artifact Type: FILE',
            'Community: private-acme',
            'Created: 2026-12-08 19:00:00 UTC',
            'Updated: 2026-12-08 19:00:00 UTC',
            'State: QUEUED',
            'Instances Deleted: 0',
            'Objects Purged: 0',
            'Objects Already Absent: 0',
            'Archives Requeued: 0',
            'Bundles Withdrawn: 0',
            'Objects Retained: none',
            '',
        ]

    def test_get_forwards_the_deletion_id_and_renders_what_it_removed(self):
        result, get = self._invoke('instance_deletion_get', ['deletion', 'get', _DELETION_ID],
                                   return_value=_deletion(_payload()))
        assert result.exit_code == 0, result.output
        get.assert_called_once_with(mock.ANY, _DELETION_ID)
        lines = result.stdout.splitlines()
        assert lines[lines.index('State: COMPLETED'):] == [
            'State: COMPLETED',
            'Completed: 2026-12-08 19:02:11 UTC',
            'Instances Deleted: 3',
            'Objects Purged: 7',
            'Objects Already Absent: 1',
            'Archives Requeued: 1',
            'Bundles Withdrawn: 2',
            'Objects Retained:',
            '\tPUBLIC_STORE: 1',
            '\tSHARED_WITH_LIVE_ARTIFACT: 2',
            '',
        ]
        assert 'Error:' not in result.stdout

    def test_a_failed_deletion_renders_its_error_and_still_exits_0(self):
        # Reading a FAILED deletion succeeds; the failure is the deletion's state, not the command's.
        result, _ = self._invoke('instance_deletion_get', ['deletion', 'get', _DELETION_ID],
                                 return_value=_deletion(_FAILED))
        assert result.exit_code == 0, result.output
        lines = result.stdout.splitlines()
        assert 'State: FAILED' in lines
        assert 'Error: STORAGE_UNAVAILABLE' in lines
        assert not any(line.startswith('Completed:') for line in lines)
        assert 'Objects Purged: 2' in lines

    def test_json_output_is_the_resource_json(self):
        for method, args in (('instance_deletion_create', ['deletion', 'create', _INSTANCE_ID]),
                             ('instance_deletion_get', ['deletion', 'get', _DELETION_ID])):
            for content in (_QUEUED, _payload(), _FAILED):
                with self.subTest(method=method, state=content['state']):
                    result, _ = self._invoke(method, ['--fmt', 'json'] + args,
                                             return_value=_deletion(content))
                    assert result.exit_code == 0, result.output
                    assert json.loads(result.stdout) == content

    def test_sha256_output_prints_the_deleted_hash(self):
        result, _ = self._invoke('instance_deletion_get', ['--fmt', 'sha256', 'deletion', 'get', _DELETION_ID],
                                 return_value=_deletion(_payload()))
        assert result.exit_code == 0, result.output
        assert result.stdout == f'{_SHA256}\n'

    def test_create_refusals_render_the_server_message_and_code_at_exit_2(self):
        # Exit 2, never 1: a refusal is not a no-result. 422 included, which the central
        # mapping would otherwise send to exit 1.
        cases = (
            (401, 'Unauthorized', None, '(HTTP 401): Unauthorized'),
            (403, 'Only a team owner or admin can delete.', {'code': 'TEAM_ROLE_REQUIRED'},
             '(HTTP 403, TEAM_ROLE_REQUIRED): Only a team owner or admin can delete.'),
            (403, 'Public communities cannot be deleted from.', {'code': 'PUBLIC_COMMUNITY'},
             '(HTTP 403, PUBLIC_COMMUNITY): Public communities cannot be deleted from.'),
            (422, 'URL artifacts cannot be deleted.', {'code': 'URL_NOT_SUPPORTED'},
             '(HTTP 422, URL_NOT_SUPPORTED): URL artifacts cannot be deleted.'),
            (422, 'The instance has not been processed yet.', {'code': 'NOT_PROCESSED'},
             '(HTTP 422, NOT_PROCESSED): The instance has not been processed yet.'),
            (400, 'id must be an integer', None, '(HTTP 400): id must be an integer'),
        )
        for status, message, errors, expected in cases:
            with self.subTest(status=status, errors=errors):
                result, _ = self._invoke('instance_deletion_create', ['deletion', 'create', _INSTANCE_ID],
                                         side_effect=_refusal(status, message, errors))
                assert result.exit_code == 2, result.output
                assert f'The server refused the request {expected}' in result.output
                assert 'Traceback' not in result.output
                assert 'Error when running the request' not in result.output
                assert result.stdout == ''

    def test_get_refusal_renders_the_server_message_at_exit_2(self):
        result, _ = self._invoke('instance_deletion_get', ['deletion', 'get', _DELETION_ID],
                                 side_effect=_refusal(401, 'Unauthorized'))
        assert result.exit_code == 2, result.output
        assert 'The server refused the request (HTTP 401): Unauthorized' in result.output
        assert 'Traceback' not in result.output

    def test_a_refusal_without_a_message_still_names_the_status(self):
        result, _ = self._invoke('instance_deletion_create', ['deletion', 'create', _INSTANCE_ID],
                                 side_effect=_refusal(403, None, {'code': 'PUBLIC_COMMUNITY'}))
        assert result.exit_code == 2, result.output
        assert 'The server refused the request (HTTP 403, PUBLIC_COMMUNITY)\n' in result.output

    def test_not_found_keeps_exit_1(self):
        for method, args in (('instance_deletion_create', ['deletion', 'create', _INSTANCE_ID]),
                             ('instance_deletion_get', ['deletion', 'get', _DELETION_ID])):
            with self.subTest(method=method):
                result, _ = self._invoke(method, args, side_effect=_refusal(404, 'Not found'))
                assert result.exit_code == 1, result.output
                assert 'Not found' in result.output
                assert 'refused' not in result.output

    def test_other_failures_are_not_relabelled_as_refusals(self):
        for status in (429, 500):
            with self.subTest(status=status):
                result, _ = self._invoke('instance_deletion_create', ['deletion', 'create', _INSTANCE_ID],
                                         side_effect=_refusal(status, 'Something went wrong'))
                assert result.exit_code == 2, result.output
                assert 'refused' not in result.output
                assert 'Traceback' not in result.output

    def test_a_malformed_id_is_a_usage_error_before_any_request(self):
        for method, args in (('instance_deletion_create', ['deletion', 'create', '12ab']),
                             ('instance_deletion_get', ['deletion', 'get', '12ab'])):
            with self.subTest(method=method):
                result, sdk_method = self._invoke(method, args)
                assert result.exit_code == 2, result.output
                sdk_method.assert_not_called()


class ArtifactDeletionTextTest(TestCase):
    @staticmethod
    def _render(content):
        return text.TextOutput(color=True).artifact_deletion(_deletion(content), write=False)

    def test_completed_is_green_and_retained_objects_are_yellow(self):
        lines = self._render(_payload())
        assert click.style('State: COMPLETED', fg='green') in lines
        assert click.style('Objects Retained:', fg='yellow') in lines
        assert '\t' + click.style('PUBLIC_STORE: 1', fg='yellow') in lines

    def test_failed_and_its_error_are_red(self):
        lines = self._render(_FAILED)
        assert click.style('State: FAILED', fg='red') in lines
        assert click.style('Error: STORAGE_UNAVAILABLE', fg='red') in lines

    def test_in_progress_states_are_yellow(self):
        for state in ('QUEUED', 'RUNNING'):
            with self.subTest(state=state):
                assert click.style(f'State: {state}', fg='yellow') in self._render(_payload(state=state))

    def test_without_a_result_no_counter_lines_render(self):
        lines = text.TextOutput(color=False).artifact_deletion(_deletion(_payload(result=None)), write=False)
        assert lines[-1] == 'Completed: 2026-12-08 19:02:11 UTC'
        assert not any('Objects' in line for line in lines)

    def test_a_counter_the_server_left_out_is_omitted_not_shown_as_none(self):
        content = _payload(result={'instances_deleted': 3, 'objects_retained': []})
        lines = text.TextOutput(color=False).artifact_deletion(_deletion(content), write=False)
        assert 'Instances Deleted: 3' in lines
        assert not any('None' in line for line in lines)
        assert not any(line.startswith('Objects Purged') for line in lines)
