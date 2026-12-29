"""unify_async gives unify's result, awaiting the service's _async methods, several at a time."""

import asyncio

import pytest

from raggae.documents.unification import ContentUnifier
from tests.documents.unification.test_unifier import (
    Captioner, image, picture, picture_region, sequence, table, table_region, text,
)


class AsyncOnly(Captioner):
    """The same answers through the _async methods only; each waits a little, as a model call does."""

    def __init__(self, failures=(), error: type[Exception] = RuntimeError):
        super().__init__(failures, error)
        self.running = 0
        self.most_at_once = 0

    def describe_image(self, image, *, caption=None):
        raise AssertionError("describe_image called during unify_async")

    def describe_table(self, table):
        raise AssertionError("describe_table called during unify_async")

    async def describe_image_async(self, image, *, caption=None):
        return await self._waited(("image", picture_region(image)))

    async def describe_table_async(self, table):
        return await self._waited(("table", table_region(table)))

    def describe_columns(self, summary):
        raise AssertionError("describe_columns called during unify_async")

    async def describe_columns_async(self, summary):
        return await self._waited(("columns", table_region(summary))), {}

    async def _waited(self, call):
        self.running += 1
        self.most_at_once = max(self.most_at_once, self.running)
        try:
            await asyncio.sleep(0.01)
            return self._answer(call)
        finally:
            self.running -= 1


ITEMS = (
    text("Field report", "r1"), image("r2"), table("r3", caption="Parts"), image("r4"),
    image("r5", data=picture("r2")),  # the same picture as r2: described once
    table("r6"), text("  ", "r7"), text("Closing note", "r8", page=1),
)


@pytest.mark.parametrize("failures", [(), {"r3", "r4"}])
def test_unify_async_gives_the_same_result_as_unify(failures):
    expected = ContentUnifier(Captioner(failures=failures)).unify(sequence(*ITEMS), document_id="report.pdf")
    service = AsyncOnly(failures=failures)
    result = asyncio.run(ContentUnifier(service).unify_async(sequence(*ITEMS), document_id="report.pdf"))
    assert result == expected
    assert sorted(service.calls) == [("image", "r2"), ("image", "r4"), ("table", "r3"), ("table", "r6")]


def test_descriptions_run_together_up_to_max_concurrency():
    items = [image(f"r{index}") for index in range(6)]
    everything = AsyncOnly()
    asyncio.run(ContentUnifier(everything).unify_async(sequence(*items)))
    assert everything.most_at_once == 6
    limited = AsyncOnly()
    asyncio.run(ContentUnifier(limited, max_concurrency=2).unify_async(sequence(*items)))
    assert limited.most_at_once == 2 and len(limited.calls) == 6


def test_descriptions_start_in_sequence_order():
    service = AsyncOnly()
    asyncio.run(ContentUnifier(service, max_concurrency=1).unify_async(sequence(*ITEMS)))
    assert service.calls == [("image", "r2"), ("table", "r3"), ("image", "r4"), ("table", "r6")]


def test_an_error_that_stops_the_run_is_raised_as_is_and_cancels_the_rest():
    cancelled = []

    class Stuck(AsyncOnly):
        async def describe_table_async(self, table) -> str:
            try:
                await asyncio.Event().wait()  # never answers
            except asyncio.CancelledError:
                cancelled.append(table_region(table))
                raise
            return "never reached"

    service = Stuck(failures={"r2"}, error=ConnectionError)
    with pytest.raises(ConnectionError):
        asyncio.run(ContentUnifier(service).unify_async(sequence(image("r2"), table("r3"), table("r6"))))
    assert sorted(cancelled) == ["r3", "r6"]


def test_an_empty_sequence_needs_no_service():
    assert asyncio.run(ContentUnifier(AsyncOnly()).unify_async(sequence())).contents == ()


@pytest.mark.parametrize("value,error", [(0, ValueError), (True, TypeError), ("2", TypeError)])
def test_max_concurrency_must_be_a_positive_integer(value, error):
    with pytest.raises(error, match="max_concurrency"):
        ContentUnifier(Captioner(), max_concurrency=value)


@pytest.mark.parametrize("arguments,error", [
    (([],), TypeError),
    ((sequence(),), None),
])
def test_bad_input_fails_as_in_unify(arguments, error):
    unifier = ContentUnifier(AsyncOnly())
    if error is None:
        assert asyncio.run(unifier.unify_async(*arguments, document_id="doc")).contents == ()
        with pytest.raises(ValueError, match="document_id"):
            asyncio.run(unifier.unify_async(*arguments, document_id=""))
    else:
        with pytest.raises(error, match="sequence"):
            asyncio.run(unifier.unify_async(*arguments))
