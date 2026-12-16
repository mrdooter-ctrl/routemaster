from __future__ import annotations

import json

import azure.functions as func
import pytest

from backend import function_app


@pytest.fixture
def isolated_function_app(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(function_app, "ROUTER", function_app._build_router())
    monkeypatch.setattr(function_app, "RECENT_DECISIONS", [])


def make_request(method: str, body: dict[str, object] | bytes | None = None) -> func.HttpRequest:
    if isinstance(body, dict):
        request_body = json.dumps(body).encode()
    elif body is None:
        request_body = b""
    else:
        request_body = body
    return func.HttpRequest(
        method=method,
        url="http://localhost/api/test",
        headers={"content-type": "application/json"},
        params={},
        route_params={},
        body=request_body,
    )


def decode_response(response: func.HttpResponse) -> dict[str, object]:
    return json.loads(response.get_body())


def test_route_task_processes_json_request_and_records_decision(
    isolated_function_app: None,
) -> None:
    request = make_request(
        "POST",
        {
            "task_id": "http-task-1",
            "idempotency_key": "http-key-1",
            "prompt": "Summarize this short request.",
            "complexity": "medium",
        },
    )

    response = function_app.route_task(request)
    payload = decode_response(response)
    decision = payload["decision"]

    assert response.status_code == 200
    assert isinstance(decision, dict)
    assert decision["task_id"] == "http-task-1"
    assert decision["status"] == "DONE"
    assert payload["finops"]["total_tasks"] == 1
    assert function_app.RECENT_DECISIONS == [decision]


def test_route_task_rejects_invalid_json(isolated_function_app: None) -> None:
    response = function_app.route_task(make_request("POST", b"{invalid json"))

    assert response.status_code == 400
    assert decode_response(response)["error"] == "Invalid JSON payload"


def test_telemetry_returns_circuit_finops_and_recent_decisions(
    isolated_function_app: None,
) -> None:
    function_app.route_task(
        make_request("POST", {"task_id": "telemetry-task", "prompt": "hello"})
    )

    response = function_app.telemetry(make_request("GET"))
    payload = decode_response(response)

    assert response.status_code == 200
    assert payload["finops"]["total_tasks"] == 1
    assert "fast_cloud" in payload["circuits"]
    assert payload["recent_decisions"][0]["task_id"] == "telemetry-task"


def test_simulate_outage_can_trip_and_reset_a_tier(
    isolated_function_app: None,
) -> None:
    trip_response = function_app.simulate_outage(
        make_request("POST", {"action": "trip", "tier": "fast_cloud"})
    )
    trip_payload = decode_response(trip_response)

    assert trip_response.status_code == 200
    assert trip_payload["status"] == "tripped"
    assert trip_payload["circuits"]["fast_cloud"]["open"] is True

    reset_response = function_app.simulate_outage(
        make_request("POST", {"action": "reset", "tier": "fast_cloud"})
    )
    reset_payload = decode_response(reset_response)

    assert reset_response.status_code == 200
    assert reset_payload["status"] == "reset"
    assert reset_payload["circuits"]["fast_cloud"]["open"] is False