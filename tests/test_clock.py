from quest.clock import IncidentClock


def test_clock_freezes_during_stability_and_resumes_after_regression():
    clock = IncidentClock(limit=1800, stability=120)
    clock.page(100)
    clock.tick(130, True)
    assert clock.phase == "checking"
    assert clock.remaining(200) == 1770
    clock.tick(210, False)
    assert clock.phase == "active"
    assert clock.remaining(220) == 1760
    clock.tick(230, True)
    clock.tick(350, True)
    assert clock.phase == "resolved"
    assert clock.used(350) == 50


def test_clock_never_calls_missing_evidence_recovered():
    clock = IncidentClock()
    clock.page(0)
    clock.tick(1801, False)
    assert clock.phase == "active"
    assert clock.remaining(1801) == 0
    clock.tick(1802, True)
    clock.tick(1922, True)
    assert clock.phase == "resolved_late"


def test_give_up_ends_clock():
    clock = IncidentClock()
    clock.page(1)
    clock.give_up()
    assert clock.ended
