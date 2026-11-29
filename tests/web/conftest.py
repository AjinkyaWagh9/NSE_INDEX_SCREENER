from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SHEET = REPO / "data" / "ETF_Index_Shortlist.xlsx"


class FakeClock:
    """Epoch-seconds clock that tests move by hand."""

    def __init__(self, t: float = 1_800_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def db(tmp_path, clock):
    from web.db import Database
    d = Database(tmp_path / "app.db", clock=clock)
    yield d
    d.close()


@pytest.fixture(scope="session")
def universe():
    from screener.core.universe import load_universe
    return load_universe()
