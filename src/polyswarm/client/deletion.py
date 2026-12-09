import contextlib

import click
from polyswarm_api import exceptions as api_exceptions

from polyswarm import exceptions
from polyswarm.client import utils

# Refusals render the server's own message and errors.code at exit 2; a 404 keeps exit 1.
# see specs/02-commands.md § Deletion refusals
_REFUSAL_STATUSES = frozenset({400, 401, 403, 422})


@contextlib.contextmanager
def _refusals_as_messages():
    try:
        yield
    except api_exceptions.RequestException as exc:
        status = getattr(exc.request, 'status_code', None)
        if status not in _REFUSAL_STATUSES:
            raise
        envelope = getattr(exc.request, 'json', None)
        message = envelope.get('result') if isinstance(envelope, dict) else None
        errors = getattr(exc.request, 'errors', None)
        code = errors.get('code') if isinstance(errors, dict) else None
        reason = f'HTTP {status}, {code}' if code else f'HTTP {status}'
        text = f'The server refused the request ({reason})'
        if isinstance(message, str) and message:
            text = f'{text}: {message}'
        raise exceptions.PolyswarmException(text) from exc


@click.group(short_help='Delete a file from your private community, and follow the deletion.')
def deletion():
    """Delete a file you uploaded to your team's private community.

    A deletion removes the file's bytes -- every stored copy of that sha256 in
    the community, whoever submitted it -- and keeps its scan results and
    metadata. It cannot be undone. It needs the Artifact Deletion account
    feature and a team owner or admin API key; public communities are refused.
    """
    pass


@deletion.command('create', short_help='Delete the file behind an instance.')
@click.argument('instance-id', callback=utils.validate_id)
@click.pass_context
def create(ctx, instance_id):
    """Delete the file behind INSTANCE_ID from its community. Irreversible.

    The deletion runs in the background: follow it with
    `polyswarm deletion get <deletion id>`. Repeating the request is safe; it
    returns the deletion in progress or runs it again.
    """
    api = ctx.obj['api']
    output = ctx.obj['output']
    with _refusals_as_messages():
        output.artifact_deletion(api.instance_deletion_create(instance_id))


@deletion.command('get', short_help='Fetch a deletion and its progress.')
@click.argument('deletion-id', callback=utils.validate_id)
@click.pass_context
def get(ctx, deletion_id):
    """Fetch DELETION_ID: its state, its error if it failed, and what it removed."""
    api = ctx.obj['api']
    output = ctx.obj['output']
    with _refusals_as_messages():
        output.artifact_deletion(api.instance_deletion_get(deletion_id))
