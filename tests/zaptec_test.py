from datetime import datetime, timezone
from json import dumps, loads
from pathlib import Path
from typing import Any

import pytest
import zaptec
from requests import HTTPError, Response
from zaptec import ChargeHistory, ChargeHistoryParser, time_floor


def test_parser():
    test_file = Path(__file__).parent / "data" / "zaptec-2023-11.json"
    with open(test_file) as stream:
        result = ChargeHistoryParser().parse(stream.read())
        assert len(result) == 1
        history = result["matti.meikalainen@example.com"]
        consumption = history.consumption
        assert len(history.consumption) == 142 - 20
        assert (
            consumption[datetime.fromisoformat("2023-12-09T13:00Z")]
            == 0.2990000000000066
        )
        assert (
            consumption[datetime.fromisoformat("2023-12-07T22:45Z")]
            == 2.8170000000000073
        )
        assert (
            consumption[datetime.fromisoformat("2023-12-05T03:45Z")]
            == 0.9230000000000018
        )


def test_time_floor():
    floored1 = time_floor(datetime.fromisoformat("2023-12-01T20:29:59.999Z"))
    floored2 = time_floor(
        datetime(2023, 12, 10, 9, 31, 22, 473000, tzinfo=timezone.utc)
    )
    assert floored1 == datetime.fromisoformat("2023-12-01T20:15Z")
    assert floored2 == datetime.fromisoformat("2023-12-10T09:30Z")


class _FakeResponse:
    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict[str, Any]:
        return self._body


class _FakeSession:
    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self._pages = pages
        self.headers: dict[str, str] = {}
        self.requests: list[tuple[str, dict[str, str]]] = []

    def __enter__(self) -> "_FakeSession":
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def get(self, url: str, params: dict[str, str], headers: dict[str, str]) -> Any:  # noqa: ANN401
        self.requests.append((url, dict(params)))
        return _FakeResponse(self._pages[len(self.requests) - 1])


def _fetch(monkeypatch: pytest.MonkeyPatch, pages: list[dict[str, Any]]) -> Any:  # noqa: ANN401
    monkeypatch.setenv("ZAPTEC_APIKEY", "test-key")
    session = _FakeSession(pages)
    monkeypatch.setattr(ChargeHistory, "_create_session", lambda self: session)  # type:ignore
    result = ChargeHistory().fetch(
        "installation-1",
        datetime.fromisoformat("2026-11-01T00:00Z"),
        datetime.fromisoformat("2026-12-01T00:00Z"),
    )
    return session, loads(result)


def _archived_session(session_id: str, **fields: Any) -> dict[str, Any]:  # noqa: ANN401
    return {
        "id": session_id,
        "startDateTime": "2026-11-05T18:05:00Z",
        "endDateTime": "2026-11-05T18:50:00Z",
        "voided": False,
        "energy": 3.0,
        "authorizedUser": {
            "id": "user-1",
            "email": "matti.meikalainen@example.com",
            "fullName": "Matti Meikäläinen",
        },
        "energyDetails": [
            {"timestamp": "2026-11-05T18:05:00Z", "energy": 0.0},
            {"timestamp": "2026-11-05T18:15:00Z", "energy": 0.5},
            {"timestamp": "2026-11-05T18:30:00Z", "energy": 1.5},
            {"timestamp": "2026-11-05T18:50:00Z", "energy": 1.0},
        ],
        **fields,
    }


def test_fetch_follows_cursor_over_archived_sessions(monkeypatch: pytest.MonkeyPatch):
    session, result = _fetch(
        monkeypatch,
        [
            {"sessions": [_archived_session("s1")], "cursor": "c1", "hasMore": True},
            {"sessions": [_archived_session("s2")], "cursor": None, "hasMore": False},
        ],
    )
    assert [item["Id"] for item in result["Data"]] == ["s1", "s2"]
    (first_url, first_params), (second_url, second_params) = session.requests
    assert first_url == second_url == "https://api.zaptec.com/api/sessions/archived"
    assert first_params["InstallationId"] == "installation-1"
    assert first_params["From"] == "2026-11-01T00:00:00+00:00"
    assert first_params["To"] == "2026-12-01T00:00:00+00:00"
    assert "Cursor" not in first_params
    assert second_params["Cursor"] == "c1"


def test_fetch_fails_when_more_pages_but_no_cursor(monkeypatch: pytest.MonkeyPatch):
    with pytest.raises(RuntimeError, match="no cursor"):
        _fetch(monkeypatch, [{"sessions": [], "cursor": None, "hasMore": True}])


def test_fetch_converts_to_legacy_format(monkeypatch: pytest.MonkeyPatch):
    _, result = _fetch(
        monkeypatch,
        [{"sessions": [_archived_session("s1")], "cursor": None, "hasMore": False}],
    )
    (item,) = result["Data"]
    assert item["UserUserName"] == "matti.meikalainen@example.com"
    assert item["UserEmail"] == "matti.meikalainen@example.com"
    assert item["UserFullName"] == "Matti Meikäläinen"
    assert item["StartDateTime"] == "2026-11-05T18:05:00Z"
    assert item["EndDateTime"] == "2026-11-05T18:50:00Z"
    # Per-interval energies pass through unchanged and sum to the session energy
    assert [detail["Energy"] for detail in item["EnergyDetails"]] == [
        0.0,
        0.5,
        1.5,
        1.0,
    ]
    assert item["EnergyDetails"][1]["Timestamp"] == "2026-11-05T18:15:00+00:00"


def test_fetch_accepts_pascal_case_fields(monkeypatch: pytest.MonkeyPatch):
    pascal = {
        "Sessions": [
            {
                "Id": "s1",
                "StartDateTime": "2026-11-05T18:05:00",
                "EndDateTime": "2026-11-05T18:50:00",
                "Energy": 1.0,
                "AuthorizedUser": {
                    "Id": "u",
                    "Email": "a@example.com",
                    "FullName": "A",
                },
                "EnergyDetails": [{"Timestamp": "2026-11-05T18:50:00", "Energy": 1.0}],
            }
        ],
        "Cursor": None,
        "HasMore": False,
    }
    _, result = _fetch(monkeypatch, [pascal])
    (item,) = result["Data"]
    assert item["UserUserName"] == "a@example.com"
    assert item["EnergyDetails"] == [
        {"Timestamp": "2026-11-05T18:50:00+00:00", "Energy": 1.0}
    ]


def test_fetch_skips_voided_and_omits_empty_energy_details(
    monkeypatch: pytest.MonkeyPatch,
):
    sessions = [
        _archived_session("voided", voided=True, energy=0.0),
        _archived_session("no-details", energyDetails=[]),
    ]
    _, result = _fetch(
        monkeypatch, [{"sessions": sessions, "cursor": None, "hasMore": False}]
    )
    (item,) = result["Data"]
    assert item["Id"] == "no-details"
    # Without EnergyDetails the parser uses its session-energy fallback
    assert "EnergyDetails" not in item


def test_fetched_sessions_are_parsed(monkeypatch: pytest.MonkeyPatch):
    _, result = _fetch(
        monkeypatch,
        [{"sessions": [_archived_session("s1")], "cursor": None, "hasMore": False}],
    )
    history = ChargeHistoryParser().parse(dumps(result))
    consumption = history["matti.meikalainen@example.com"].consumption
    assert consumption == {
        datetime.fromisoformat("2026-11-05T18:00Z"): 0.5,
        datetime.fromisoformat("2026-11-05T18:15Z"): 1.5,
        datetime.fromisoformat("2026-11-05T18:45Z"): 1.0,
    }


def _token_response(status_code: int, expires_in: int = 3600) -> Response:
    response = Response()
    response.status_code = status_code
    response._content = dumps(  # type:ignore
        {"access_token": f"token-{status_code}", "expires_in": expires_in}
    ).encode()
    return response


class _FakeTokenEndpoint:
    def __init__(self, responses: list[Response]) -> None:
        self._responses = responses
        self.requests: list[dict[str, Any]] = []

    def __call__(self, url: str, **kwargs: Any) -> Response:  # noqa: ANN401
        self.requests.append({"url": url, **kwargs})
        return self._responses[len(self.requests) - 1]


def _password_charge_history(
    monkeypatch: pytest.MonkeyPatch, token_responses: list[Response]
) -> tuple[ChargeHistory, _FakeTokenEndpoint, list[float]]:
    monkeypatch.delenv("ZAPTEC_APIKEY", raising=False)
    monkeypatch.setenv("ZAPTEC_USERNAME", "user")
    monkeypatch.setenv("ZAPTEC_PASSWORD", "password")
    token_endpoint = _FakeTokenEndpoint(token_responses)
    sleeps: list[float] = []
    monkeypatch.setattr(zaptec, "post", token_endpoint)
    monkeypatch.setattr(zaptec, "sleep", sleeps.append)
    return ChargeHistory(), token_endpoint, sleeps


def test_token_is_reused_between_installation_lookup_and_fetch(
    monkeypatch: pytest.MonkeyPatch,
):
    charge_history, token_endpoint, _ = _password_charge_history(
        monkeypatch, [_token_response(200)]
    )
    session = _FakeSession(
        [
            {"Data": [{"Id": "installation-1"}]},
            {"sessions": [], "cursor": None, "hasMore": False},
        ]
    )
    monkeypatch.setattr(zaptec, "Session", lambda: session)
    installation_id = charge_history.available_installation_ids()[0]
    charge_history.fetch(
        installation_id,
        datetime.fromisoformat("2026-11-01T00:00Z"),
        datetime.fromisoformat("2026-12-01T00:00Z"),
    )
    assert len(token_endpoint.requests) == 1
    assert token_endpoint.requests[0]["headers"]["User-Agent"] == zaptec.USER_AGENT
    assert session.headers["Authorization"] == "Bearer token-200"
    assert session.headers["User-Agent"] == zaptec.USER_AGENT


def test_expired_token_is_requested_again(monkeypatch: pytest.MonkeyPatch):
    charge_history, token_endpoint, _ = _password_charge_history(
        monkeypatch, [_token_response(200, expires_in=0), _token_response(200)]
    )
    charge_history._get_token()  # type:ignore
    charge_history._get_token()  # type:ignore
    assert len(token_endpoint.requests) == 2


@pytest.mark.parametrize("status_code", [429, 503])
def test_rejected_token_request_is_retried_once(
    monkeypatch: pytest.MonkeyPatch, status_code: int
):
    charge_history, token_endpoint, sleeps = _password_charge_history(
        monkeypatch, [_token_response(status_code), _token_response(200)]
    )
    assert charge_history._get_token() == "token-200"  # type:ignore
    assert len(token_endpoint.requests) == 2
    assert sleeps == [1.0]


def test_token_request_fails_when_retry_is_rejected(monkeypatch: pytest.MonkeyPatch):
    charge_history, _, _ = _password_charge_history(
        monkeypatch, [_token_response(503), _token_response(503)]
    )
    with pytest.raises(HTTPError):
        charge_history._get_token()  # type:ignore


def test_other_token_errors_are_not_retried(monkeypatch: pytest.MonkeyPatch):
    charge_history, token_endpoint, sleeps = _password_charge_history(
        monkeypatch, [_token_response(401)]
    )
    with pytest.raises(HTTPError):
        charge_history._get_token()  # type:ignore
    assert len(token_endpoint.requests) == 1
    assert sleeps == []
