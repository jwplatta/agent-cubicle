import time

import pytest

from cubicle import quota_statusline, usage


@pytest.mark.parametrize("used,allowed", [(40, True), (80, False), (95, False)])
def test_codex_usage_threshold(monkeypatch, tmp_path, used, allowed):
    monkeypatch.setattr(
        usage,
        "codex_limits",
        lambda: {"rateLimitsByLimitId": {"codex": {"primary": {"usedPercent": used}}}},
    )
    if allowed:
        assert usage.check_codex(tmp_path)["max_used_percent"] == used
    else:
        with pytest.raises(ValueError, match="limit reached"):
            usage.check_codex(tmp_path)


def test_codex_unavailable_pauses_dispatch(monkeypatch, tmp_path):
    monkeypatch.setattr(usage, "codex_limits", lambda: {})
    with pytest.raises(ValueError, match="usage unavailable"):
        usage.check_codex(tmp_path)


def test_agy_quota_blocks_stale_missing_or_exhausted_and_allows_available(tmp_path):
    with pytest.raises(ValueError, match="unavailable or stale"):
        usage.check_agy(tmp_path)
    assert quota_statusline.record(tmp_path, {"quota": {"weekly": {"remaining_fraction": 0.5}}})
    usage.check_agy(tmp_path)
    assert quota_statusline.record(tmp_path, {"quota": {"weekly": {"remaining_fraction": 0.1}}})
    with pytest.raises(ValueError, match="limit reached"):
        usage.check_agy(tmp_path)
    path = tmp_path / "usage" / "agy.json"
    path.write_text(
        '{"observed_at": %s, "remaining_fractions": {"weekly": 0.5}}' % (time.time() - 301)
    )
    with pytest.raises(ValueError, match="unavailable or stale"):
        usage.check_agy(tmp_path)


def test_statusline_never_stores_other_payload_fields(tmp_path):
    assert quota_statusline.record(
        tmp_path, {"secret": "synthetic-secret", "quota": {"model": {"remaining_fraction": 0.9}}}
    )
    assert "synthetic-secret" not in (tmp_path / "usage" / "agy.json").read_text()
