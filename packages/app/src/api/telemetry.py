"""The browser's traces, under ``/api/telemetry``: is it on, and the relay."""
from flask import Blueprint, Response, jsonify, request

from api.problem import too_large
from application import telemetry

bp = Blueprint('telemetry', __name__)


@bp.get('/telemetry')
def status():
    """Whether the page should start its tracer at all."""
    return jsonify({'enabled': telemetry.browser_enabled()})


@bp.post('/telemetry/v1/traces')
def traces():
    """One OTLP/HTTP batch, forwarded to the collector the backend pushes to."""
    if (request.content_length or 0) > telemetry.RELAY_MAX_BYTES:
        return too_large('A batch of spans is at most 1 MiB',
                         telemetry.RELAY_MAX_BYTES)
    body = request.get_data(cache=False)
    if len(body) > telemetry.RELAY_MAX_BYTES:
        return too_large('A batch of spans is at most 1 MiB',
                         telemetry.RELAY_MAX_BYTES)
    status, answer = telemetry.relay_traces(
        body, request.content_type or 'application/json')
    return Response(answer, status=status,
                    content_type=request.content_type or 'application/json')
