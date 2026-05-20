from __future__ import annotations

from app.config import Settings
from app.notifications.whatsapp_notifier import (
    WhatsAppNotifier,
    format_auto_executed,
    format_manual_alert,
)


def test_format_auto_executed():
    msg = format_auto_executed("Fed hike?", "BUY", 250.0, 0.523, 0.91)
    assert msg.startswith("⚡ AUTO-EXECUTED:")
    assert "Fed hike?" in msg
    assert "BUY" in msg
    assert "$250.00" in msg
    assert "0.523" in msg
    assert "score=0.91" in msg


def test_format_manual_alert_contains_all_fields():
    msg = format_manual_alert(
        market="Fed hike?",
        price=0.50,
        fair_value=0.62,
        edge=0.12,
        whale_size=15000.0,
        win_rate=0.68,
        score=0.72,
        side="BUY",
        suggested_size_usd=180.0,
    )
    assert "Fed hike?" in msg
    assert "0.500" in msg  # price
    assert "0.620" in msg  # fair value
    assert "68.0%" in msg  # win rate
    assert "$180.00" in msg  # suggested size
    assert "BUY <amt>" in msg and "IGNORE" in msg


def test_format_manual_alert_handles_missing_values():
    msg = format_manual_alert(
        market="X",
        price=None,
        fair_value=None,
        edge=None,
        whale_size=None,
        win_rate=None,
        score=0.6,
        side=None,
        suggested_size_usd=0.0,
    )
    assert "n/a" in msg


def test_notifier_dry_run_without_credentials():
    notifier = WhatsAppNotifier(Settings(_env_file=None))
    assert notifier.dry_run is True
