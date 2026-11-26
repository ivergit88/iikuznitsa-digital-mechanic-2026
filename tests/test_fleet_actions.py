import pytest

from mechanic.dialogue import fleet_action


@pytest.mark.parametrize(("status", "quality", "confidence", "action"), [
    ("anomaly", "warning", .48, "Повторить замер"),
    ("anomaly", "warning", .56, "Разобрать отклонение"),
    ("anomaly", "good", None, "Повторить замер"),
    ("normal", "bad", .9, "Повторить замер"),
    ("check_failed", "bad", None, "Повторить замер"),
    ("normal", "good", None, "Плановое наблюдение"),
])
def test_fleet_action_matches_measurement_quality(status, quality, confidence, action):
    assert fleet_action({"status": status, "signal_quality": quality, "confidence": confidence}) == action
