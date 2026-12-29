import asyncio

from shared import Event, EventBus


def test_publish_then_consume_returns_same_event() -> None:
    async def scenario() -> None:
        bus = EventBus()
        event = Event(kind="run.submitted", payload={"run_id": "abc"})
        await bus.publish(event)
        consumed = await bus.consume()
        assert consumed == event

    asyncio.run(scenario())


def test_consume_waits_until_event_is_published() -> None:
    async def scenario() -> None:
        bus = EventBus()
        event = Event(kind="run.submitted", payload={"run_id": "later"})

        async def publish_later() -> None:
            await asyncio.sleep(0)
            await bus.publish(event)

        publisher = asyncio.create_task(publish_later())
        consumed = await bus.consume()
        await publisher
        assert consumed.payload["run_id"] == "later"

    asyncio.run(scenario())
