from datetime import datetime
from pathlib import Path

from entsoe import DayAheadPricesParser


def test_parser():
    test_file = Path(__file__).parent / "data" / "entsoe-2023-11.xml"
    with open(test_file) as stream:
        result = DayAheadPricesParser().parse(stream.read())
        assert len(result) == (31 * 24)
        assert result[datetime.fromisoformat("2023-10-31T23:00Z")] == 2.22
        assert result[datetime.fromisoformat("2023-11-01T22:00Z")] == 16.95
        assert result[datetime.fromisoformat("2023-11-17T07:00Z")] == 141.92
        assert result[datetime.fromisoformat("2023-12-01T22:00Z")] == 98.91


def test_parser_fills_omitted_a03_positions():
    data = """<?xml version="1.0" encoding="utf-8"?>
<Publication_MarketDocument xmlns="urn:test:publicationdocument">
  <TimeSeries>
    <curveType>A03</curveType>
    <Period>
      <timeInterval>
        <start>2026-10-31T22:00Z</start>
        <end>2026-10-31T23:00Z</end>
      </timeInterval>
      <resolution>PT15M</resolution>
      <Point><position>1</position><price.amount>10.5</price.amount></Point>
      <Point><position>2</position><price.amount>20.25</price.amount></Point>
    </Period>
  </TimeSeries>
</Publication_MarketDocument>"""
    result = DayAheadPricesParser().parse(data)
    assert result == {
        datetime.fromisoformat("2026-10-31T22:00Z"): 10.5,
        datetime.fromisoformat("2026-10-31T22:15Z"): 20.25,
        datetime.fromisoformat("2026-10-31T22:30Z"): 20.25,
        datetime.fromisoformat("2026-10-31T22:45Z"): 20.25,
    }
