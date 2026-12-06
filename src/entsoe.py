import re
from datetime import datetime, timedelta
from os import getenv
from xml.etree import ElementTree

from requests import get


class DayAheadPrices:
    """Fetch day ahead prices from ENTSO-E service

    RESTful API documentation at
    https://transparency.entsoe.eu/content/static_content/Static%20content/web%20api/Guide.html
    """

    def __init__(self) -> None:
        self.api_token = getenv("ENTSOE_API_TOKEN")
        if not self.api_token:
            raise RuntimeError(
                "Missing ENTSO-E API token! "
                "Set environment variable ENTSOE_API_TOKEN."
            )

    def fetch(self, start: datetime, end: datetime) -> str:
        time_start = start.strftime("%Y-%m-%dT%H:%MZ")
        time_end = end.strftime("%Y-%m-%dT%H:%MZ")
        time_interval = f"{time_start}/{time_end}"
        r = get(
            "https://web-api.tp.entsoe.eu/api",
            params={
                "securityToken": self.api_token,
                "documentType": "A44",
                "TimeInterval": time_interval,
                "in_domain": "10YFI-1--------U",
                "out_domain": "10YFI-1--------U",
            },
        )
        r.raise_for_status()
        return r.text


class DayAheadPricesParser:
    """Parse document received from ENTSO-E

    Retrieve pricing information for every interval of the given resolution.
    Curve type A03 omits a point whose price equals the previous point's, so
    each interval without a point gets the price of the point before it, up to
    the end of its period.
    """

    def parse(self, data: str) -> dict[datetime, float]:
        result: dict[datetime, float] = {}
        root = ElementTree.fromstring(data)
        ns = {"doc": re.match(r"\{(.*)\}", root.tag).group(1)}  # type: ignore
        for period in root.findall(".//doc:TimeSeries/doc:Period", ns):
            start_time = datetime.fromisoformat(
                period.find("doc:timeInterval/doc:start", ns).text  # type: ignore
            )
            end_time = datetime.fromisoformat(
                period.find("doc:timeInterval/doc:end", ns).text  # type: ignore
            )
            resolution = period.find("doc:resolution", ns)
            resolution_minutes = int(re.match(r"PT(\d*)M", resolution.text).group(1))  # type: ignore
            step = timedelta(minutes=resolution_minutes)
            prices: dict[int, float] = {}
            for point in period.findall("doc:Point", ns):
                position = int(point.find("doc:position", ns).text)  # type: ignore
                prices[position] = float(point.find("doc:price.amount", ns).text)  # type: ignore
            if not prices:
                continue
            first_position = min(prices)
            price = prices[first_position]
            position = first_position
            time = start_time + step * (position - 1)
            while time < end_time:
                price = prices.get(position, price)
                result[time] = price
                position += 1
                time += step
        return dict(sorted(result.items()))
