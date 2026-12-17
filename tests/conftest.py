"""Tests never inherit the workstation owner's paid acquisition authority."""
import pytest

# Pytest still collects any of these when passed as an explicit test path.
HISTORICAL_REPLAYS = {
    "test_native_books.py",
    "test_native_gap.py",
    "test_native_metadata_repair.py",
    "test_public_contracts.py",
    "test_public_page.py",
    "test_research_loop.py",
}


def pytest_ignore_collect(collection_path, config):
    if collection_path.name in HISTORICAL_REPLAYS:
        return True
    return None


@pytest.fixture(autouse=True)
def isolated_acquisition_authority(tmp_path, monkeypatch):
    # Scenarios exercising explicit grants install their own authored file.
    monkeypatch.setattr('offline.odds_api.alternate_acquisition.AUTHORITY_PATH',
                        tmp_path / 'alternate-authority.json')
    # Background personal tracking must never write fixture observations into
    # the workstation owner's durable My Bets journal.
    monkeypatch.setenv('PREDICT_BET_JOURNAL_PATH', str(tmp_path / 'personal-bets.sqlite3'))
