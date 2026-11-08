from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from json import dumps, loads
from os import getenv
from time import monotonic, sleep
from typing import Any, cast

from requests import Response, Session, post

USER_AGENT = "spot-pricing/0.1"


class ChargeHistory:
    """Fetch charge history from Zaptec

    API documented at https://docs.zaptec.com/reference/api_sessions_archived_get
    """

    PAGE_SIZE = 100
    # Zaptec rate limits the token endpoint to one request per second per IP
    # and rejects anything over it, so retry rejected token requests once
    TOKEN_RETRY_STATUSES = (429, 503)
    TOKEN_RETRY_DELAY_SECONDS = 1.0
    # Request a new token this long before the current one expires
    TOKEN_EXPIRY_MARGIN_SECONDS = 60.0

    def __init__(self) -> None:
        self._token: str | None = None
        self._token_expires_at = 0.0
        self.user_name = getenv("ZAPTEC_USERNAME")
        self.password = getenv("ZAPTEC_PASSWORD")
        self.api_key = getenv("ZAPTEC_APIKEY")
        if not ((self.user_name and self.password) or self.api_key):
            raise RuntimeError(
                "Missing Zaptec username and password or API key! "
                "Set either environment variables ZAPTEC_USERNAME and ZAPTEC_PASSWORD "
                "or ZAPTEC_APIKEY."
            )

    def fetch(self, installation_id: str, start: datetime, end: datetime) -> str:
        """Fetch completed sessions that ended within [start, end)

        The result is in the legacy chargehistory format ({"Data": [...]}) so
        that ChargeHistoryParser and previously cached months keep working.
        """
        data: list[dict[str, Any]] = []
        cursor: str | None = None
        with self._create_session() as session:
            while True:
                page = self._fetch_page(session, cursor, installation_id, start, end)
                sessions: list[dict[str, Any]] = _field(page, "sessions") or []
                data.extend(
                    _to_legacy_session(item)
                    for item in sessions
                    if not _field(item, "voided")
                )
                if not _field(page, "hasMore"):
                    break
                cursor = _field(page, "cursor")
                if not cursor:
                    raise RuntimeError(
                        "Zaptec reported more sessions but returned no cursor!"
                    )
        return dumps({"Data": data}, ensure_ascii=False)

    def available_installation_ids(self) -> list[str]:
        with self._create_session() as session:
            installations_json = self._fetch_installations(session)
            data = installations_json["Data"]
            return [item["Id"] for item in data]

    def _fetch_page(
        self,
        session: Session,
        cursor: str | None,
        installation_id: str,
        start: datetime,
        end: datetime,
    ) -> Any:  # noqa: ANN401
        params = {
            "InstallationId": installation_id,
            "From": start.isoformat(),
            "To": end.isoformat(),
            "PageSize": str(self.PAGE_SIZE),
        }
        if cursor:
            params["Cursor"] = cursor
        headers = {"Accept": "application/json"}
        r = session.get(
            "https://api.zaptec.com/api/sessions/archived",
            params=params,
            headers=headers,
        )
        r.raise_for_status()
        return r.json()

    def _fetch_installations(self, session: Session) -> Any:  # noqa: ANN401
        params = {"ReturnIdNameOnly": True}
        headers = {"Accept": "text/plain"}
        r = session.get(
            "https://api.zaptec.com/api/installation", params=params, headers=headers
        )
        r.raise_for_status()
        return r.json()

    def _get_token(self) -> str:
        """Return an access token, reusing the previous one while it is valid"""
        if self._token and monotonic() < self._token_expires_at:
            return self._token
        token_response = self._request_token()
        if token_response.status_code in self.TOKEN_RETRY_STATUSES:
            sleep(self.TOKEN_RETRY_DELAY_SECONDS)
            token_response = self._request_token()
        token_response.raise_for_status()
        token_json = token_response.json()
        expires_in = float(token_json.get("expires_in", 0))
        self._token = token_json["access_token"]
        self._token_expires_at = (
            monotonic() + expires_in - self.TOKEN_EXPIRY_MARGIN_SECONDS
        )
        return cast(str, self._token)

    def _request_token(self) -> Response:
        return post(
            "https://api.zaptec.com/oauth/token",
            data={
                "grant_type": "password",
                "username": self.user_name,
                "password": self.password,
            },
            headers={
                "content-type": "application/x-www-form-urlencoded",
                "User-Agent": USER_AGENT,
            },
            allow_redirects=False,
        )

    def _create_session(self) -> Session:
        session = Session()
        session.headers.update({"User-Agent": USER_AGENT})
        if self.api_key:
            session.headers.update({"X-Api-Key": self.api_key})
        else:
            token = self._get_token()
            session.headers.update({"Authorization": f"Bearer {token}"})
        return session


def _field(item: dict[str, Any], name: str) -> Any:  # noqa: ANN401
    """Case-insensitive field lookup

    Zaptec documents camelCase field names, but the legacy endpoint returned
    PascalCase, so accept either.
    """
    if name in item:
        return item[name]
    lower_name = name.lower()
    for key, value in item.items():
        if key.lower() == lower_name:
            return value
    return None


def _to_legacy_session(item: dict[str, Any]) -> dict[str, Any]:
    """Convert an archived session into the legacy chargehistory session format"""
    energy = _field(item, "energy") or 0.0
    session: dict[str, Any] = {
        "Id": _field(item, "id"),
        "Energy": energy,
        "StartDateTime": _field(item, "startDateTime"),
    }
    end_time = _field(item, "endDateTime")
    if end_time is not None:
        session["EndDateTime"] = end_time
    user = _field(item, "authorizedUser")
    if user and _field(user, "email"):
        session["UserId"] = _field(user, "id")
        session["UserEmail"] = _field(user, "email")
        session["UserUserName"] = _field(user, "email")
        session["UserFullName"] = _field(user, "fullName")
    energy_details = _field(item, "energyDetails")
    if energy_details:
        # Zaptec documents these as cumulative kWh, but the API returns the
        # energy of each interval, the same as the legacy endpoint did
        details: list[dict[str, Any]] = []
        for point in energy_details:
            timestamp = fallback_utc(datetime.fromisoformat(_field(point, "timestamp")))
            details.append(
                {
                    "Timestamp": timestamp.isoformat(),
                    "Energy": float(_field(point, "energy") or 0.0),
                }
            )
        session["EnergyDetails"] = details
    return session


def time_floor(time: datetime, floor_to_seconds: int = 15 * 60) -> datetime:
    seconds = (time.replace(tzinfo=None) - datetime.min).seconds
    rounding = seconds // floor_to_seconds * floor_to_seconds
    return time + timedelta(seconds=rounding - seconds, microseconds=-time.microsecond)


def fallback_utc(time: datetime) -> datetime:
    if time.tzinfo is not None:
        return time
    return datetime(
        time.year,
        time.month,
        time.day,
        time.hour,
        time.minute,
        time.second,
        time.microsecond,
        timezone.utc,
    )


@dataclass
class UserChargeHistory:
    user_name: str
    full_name: str
    consumption: dict[datetime, float]


class ChargeHistoryParser:
    """Parse document received from Zaptec

    Retrieve charge history for all users found from the document.
    """

    def parse(self, data: str) -> dict[str, UserChargeHistory]:
        result = {}
        parsed = loads(data)
        data_item = parsed["Data"]
        for item in data_item:
            id = item["Id"] if "Id" in item else "<unknown-id>"
            if "UserUserName" not in item:
                if float(item["Energy"]) > 0:
                    raise RuntimeError(
                        f"Found charging session {id} without user identification!"
                    )
                continue
            try:
                user_name = item["UserUserName"]  # type:ignore
                history = result.get(  # type:ignore
                    user_name,
                    UserChargeHistory(user_name, item["UserFullName"], {}),  # type:ignore
                )
                session_energy = float(item["Energy"])  # type:ignore
                if "EnergyDetails" in item:
                    energy_details = item["EnergyDetails"]  # type:ignore
                    self._update_history_with_energy_details(
                        cast(UserChargeHistory, history),
                        energy_details,
                        session_energy,
                    )
                else:
                    print(
                        f"WARNING: EnergyDetails not found for {id}. "
                        "Zaptec has not recorded details, using fallback."
                    )
                    self._update_history_with_session_energy(
                        cast(UserChargeHistory, history),
                        session_energy,
                        fallback_utc(datetime.fromisoformat(item["StartDateTime"])),
                        fallback_utc(
                            datetime.fromisoformat(item["EndDateTime"])
                            + timedelta(seconds=1)
                        ),
                    )
                result[user_name] = history  # type:ignore
            except KeyError as ex:
                raise Exception(f"Error with id {id}") from ex
        return dict(sorted(result.items()))  # type:ignore

    def _update_history_with_energy_details(
        self,
        history: UserChargeHistory,
        energy_details: Any,  # noqa: ANN401
        session_energy: float,
    ) -> None:
        detail_energy_total = 0.0
        for i, energy_detail in enumerate(energy_details):
            timestamp = datetime.fromisoformat(energy_detail["Timestamp"])  # type:ignore
            energy = float(energy_detail["Energy"])  # type:ignore
            if energy > 0:
                consumption_start = (
                    time_floor(timestamp)
                    if i == len(energy_details) - 1
                    else time_floor(timestamp) - timedelta(minutes=15)
                )
                if consumption_start in history.consumption:  # type:ignore
                    raise RuntimeError
                history.consumption[consumption_start] = energy  # type:ignore
                detail_energy_total += energy
        assert abs(session_energy - detail_energy_total) < 0.0001

    def _update_history_with_session_energy(
        self,
        history: UserChargeHistory,
        session_energy: float,
        start_time: datetime,
        end_time: datetime,
    ) -> None:
        detail_energy_total = 0.0
        charge_duration = end_time - start_time
        time = time_floor(start_time)
        while time < end_time:
            duration = self._duration(time, start_time, end_time)
            ratio = duration / charge_duration
            energy = ratio * session_energy
            history.consumption[time] = energy
            time += timedelta(minutes=15)
            detail_energy_total += energy
        assert abs(session_energy - detail_energy_total) < 0.0001

    @staticmethod
    def _duration(
        time: datetime, start_time: datetime, end_time: datetime
    ) -> timedelta:
        start = time if time > start_time else start_time
        end = (
            time + timedelta(minutes=15)
            if time + timedelta(minutes=15) < end_time
            else end_time
        )
        return end - start
