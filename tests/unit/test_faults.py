import pytest
from fastapi import HTTPException

from servicing.mocks.faults import FaultInjector, FaultProfile


async def outcomes(faults: FaultInjector, n: int) -> list[bool]:
    results = []
    for _ in range(n):
        try:
            await faults.before("sys", 0)
            results.append(True)
        except HTTPException:
            results.append(False)
    return results


async def test_down_always_fails_with_503():
    faults = FaultInjector(latency_scale=0)
    faults.register("sys")
    faults.set("sys", FaultProfile.DOWN)
    with pytest.raises(HTTPException) as exc:
        await faults.before("sys", 0)
    assert exc.value.status_code == 503


async def test_flaky_is_seeded_and_repeatable():
    a, b = FaultInjector(latency_scale=0, seed=1), FaultInjector(latency_scale=0, seed=1)
    for f in (a, b):
        f.register("sys")
        f.set("sys", FaultProfile.FLAKY)
    first, second = await outcomes(a, 50), await outcomes(b, 50)
    assert first == second and 0 < first.count(False) < 50


async def test_reset_restores_normal():
    faults = FaultInjector(latency_scale=0)
    faults.register("sys")
    faults.set("sys", FaultProfile.DOWN)
    faults.reset()
    assert await outcomes(faults, 3) == [True, True, True]


def test_unknown_system_is_rejected():
    with pytest.raises(KeyError):
        FaultInjector().set("nope", FaultProfile.DOWN)
