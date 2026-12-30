import pytest

from app.agent.figures import Collected


@pytest.fixture(autouse=True)
def no_live_numbers(monkeypatch):
    """The compute_deltas step must never reach the network or the real database in tests."""

    async def empty():
        return Collected()

    monkeypatch.setattr("app.agent.nodes.collect_figures", empty)


@pytest.fixture(autouse=True)
def scratch_data_dir(monkeypatch, tmp_path):
    """Anything that opens the history store writes to a throwaway folder."""
    monkeypatch.setattr("app.config.settings.data_dir", str(tmp_path / "data"))
