from servicing.gateway.breaker import BreakerState, CircuitBreaker


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def make(threshold=3, cooldown=10.0):
    clock = FakeClock()
    return CircuitBreaker(threshold, cooldown, clock), clock


def test_opens_after_consecutive_failures():
    b, _ = make()
    for _ in range(2):
        b.record_failure()
        assert b.state is BreakerState.CLOSED and b.allow()
    b.record_failure()
    assert b.state is BreakerState.OPEN and not b.allow()


def test_success_resets_the_failure_count():
    b, _ = make()
    b.record_failure()
    b.record_failure()
    b.record_success()
    b.record_failure()
    assert b.state is BreakerState.CLOSED


def test_half_open_lets_exactly_one_trial_through_after_cooldown():
    b, clock = make()
    for _ in range(3):
        b.record_failure()
    clock.now = 9.9
    assert not b.allow()
    clock.now = 10.0
    assert b.allow() and b.state is BreakerState.HALF_OPEN
    assert not b.allow()  # second caller while the trial is in flight


def test_trial_success_closes_and_failure_reopens():
    b, clock = make()
    for _ in range(3):
        b.record_failure()
    clock.now = 10
    b.allow()
    b.record_failure()
    assert b.state is BreakerState.OPEN and not b.allow()
    clock.now = 20
    b.allow()
    b.record_success()
    assert b.state is BreakerState.CLOSED and b.allow()


def test_abandoned_trial_frees_the_slot():
    b, clock = make()
    for _ in range(3):
        b.record_failure()
    clock.now = 10
    assert b.allow()
    b.abandon()  # e.g. the customer interrupted mid-call
    assert b.allow()
