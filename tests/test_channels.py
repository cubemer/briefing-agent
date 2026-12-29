from app.channels import load_channels, parse_channels


def test_shipped_config_loads_eight_channels():
    config = load_channels()
    assert [c.name for c in config.channels] == [
        "food", "energy", "money", "people", "positioning", "machines", "crown", "palantir",
    ]
    assert config.brief.max_bullets == 12


def test_every_signal_has_a_trust_label():
    config = load_channels()
    assert config.signals()
    assert config.signal("tsmc_revenue").trust() == "10 days old, hard number"
    assert config.signal("auctions").trust() == "same day, hard number"
    assert config.signal("cot").evidence == "weak"


def test_dropped_signals_are_not_kept():
    config = load_channels()
    kept = {s.name for s in config.signals()}
    for channel in config.channels:
        assert not kept & set(channel.dropped)
    assert config.signal("JTSJOL") is None


def test_parse_handles_empty_keep_and_missing_brief():
    config = parse_channels({"channels": {"x": {"weight": "low", "keep": None}}})
    assert config.channels[0].signals == []
    assert config.brief.max_bullets == 12
