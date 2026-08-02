from sentrypulse.models import CheckResult, HealthSnapshot
from sentrypulse.recommendations import generate_recommendations


def snapshot(*results):
    return HealthSnapshot.create(95, "healthy", {r.key: r for r in results}, [], [])


def test_missing_optional_provider_is_hidden_by_default():
    data = snapshot(CheckResult("syncthing", "Syncthing", "not_configured", "Not installed", "Optional sync provider"))
    assert generate_recommendations(data) == []
    assert generate_recommendations(data, include_optional=True)[0].optional is True


def test_actual_problem_remains_visible():
    data = snapshot(CheckResult("services", "Services", "warning", "1 failed", "A configured service failed", severity=2, action_hint="Review failed service", category="maintenance"))
    recs = generate_recommendations(data)
    assert len(recs) == 1
    assert recs[0].priority == "High"


def test_missing_backup_recommends_strategy_not_product():
    data = snapshot(CheckResult("backup", "File backup", "not_configured", "Not detected", "No provider detected", category="backup"))
    recs = generate_recommendations(data)
    assert recs[0].title == "Choose a backup strategy"
    assert "Restic" not in recs[0].reason
