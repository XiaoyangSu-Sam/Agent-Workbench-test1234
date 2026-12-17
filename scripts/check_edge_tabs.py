"""Verify tab-only cleanup inside the disposable Windows Edge fixture."""
import asyncio
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import check_confluence_edge as smoke


async def verify(ctx, browsers, data, launches, *_):
    original = ctx.pages[0]
    await original.evaluate("window.keep = 'unsaved'")
    other = await ctx.new_page()
    await other.set_content("<title>Local draft</title><textarea></textarea>")
    await other.fill("textarea", "unsaved notes")
    await browsers.open("test", data, smoke.URL, for_agent=True)
    first = ctx.pages[-1]
    assert len(ctx.pages) == 3 and browsers.active._task_tab
    await browsers.stop("test")
    for _ in range(30):
        if first.is_closed():
            break
        await asyncio.sleep(.1)
    assert ctx.pages == [original, other] and await original.evaluate("window.keep") == "unsaved"
    assert await other.input_value("textarea") == "unsaved notes"
    await browsers.stop("test")
    assert not original.is_closed() and not other.is_closed()
    print("PASS - One native task tab closed. Both original tabs, window and unsaved notes survived.")
    await other.close()
    await original.bring_to_front()
    await asyncio.sleep(.4)

    await browsers.open("test", data, smoke.URL, for_agent=True)
    task = ctx.pages[-1]
    assert browsers.active._task_tab
    await smoke.open_fixture_tab(ctx, smoke.URL)
    duplicate = ctx.pages[-1]
    await browsers.stop("test")
    assert ctx.pages == [original, task, duplicate]
    print("PASS - Selecting a different tab at the same URL protected every tab.")

    await duplicate.close()
    await task.bring_to_front()
    await asyncio.sleep(.4)
    status = await browsers.open("test", data, smoke.URL, for_agent=True)
    assert status["attachment"] == "existing_tab"
    await browsers.stop("test")
    assert ctx.pages == [original, task]
    print("PASS - Reusing a selected tab never transferred ownership.")

    await task.close()
    await original.bring_to_front()
    await asyncio.sleep(.4)
    await browsers.open("test", data, smoke.URL, for_agent=True)
    last = ctx.pages[-1]
    assert browsers.active._task_tab
    await original.close()
    await browsers.stop("test")
    assert ctx.pages == [last] and not last.is_closed()
    print("PASS - The last tab stayed open.")


if __name__ == "__main__":
    with patch.object(smoke, "verify", verify):
        asyncio.run(smoke.main(False, False))
