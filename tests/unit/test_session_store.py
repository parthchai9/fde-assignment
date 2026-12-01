import pytest

from servicing.runtime.messages import UserMsg
from servicing.runtime.session import InMemorySessionStore, VersionConflict


async def test_save_increments_version_and_round_trips_history():
    store = InMemorySessionStore()
    s = await store.create("C001", "loans")
    s.history.append(UserMsg(text="hi"))
    saved = await store.save(s)
    assert saved.version == 1
    loaded = await store.get(s.id)
    assert loaded is not None and loaded.history == [UserMsg(text="hi")]


async def test_stale_save_is_rejected():
    store = InMemorySessionStore()
    s = await store.create("C001", "loans")
    a, b = await store.get(s.id), await store.get(s.id)
    await store.save(a)
    with pytest.raises(VersionConflict):
        await store.save(b)


async def test_reads_are_copies():
    store = InMemorySessionStore()
    s = await store.create("C001", "loans")
    s.history.append(UserMsg(text="not saved"))
    assert (await store.get(s.id)).history == []


async def test_unknown_session_is_none():
    assert await InMemorySessionStore().get("nope") is None
