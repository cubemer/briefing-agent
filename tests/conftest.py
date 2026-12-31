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


RUN_TOKEN = "test-run-token"
RUN = {"X-Run-Token": RUN_TOKEN}
PASSWORD = "correct horse battery"


@pytest.fixture(autouse=True)
def web_settings(monkeypatch):
    """A run token, a login password and a session key for tests; no failed logins carried over."""
    from app.web import auth

    monkeypatch.setattr(auth, "SCRYPT_N", 2**4)  # fast hashing; production uses 2**14
    monkeypatch.setattr("app.config.settings.run_token", RUN_TOKEN)
    monkeypatch.setattr("app.config.settings.dash_password_hash", auth.hash_password(PASSWORD))
    monkeypatch.setattr("app.config.settings.session_secret", "test-session-secret")
    monkeypatch.setattr("app.config.settings.heartbeat_url", "")
    auth.lockout.reset()
    yield
    auth.lockout.reset()
