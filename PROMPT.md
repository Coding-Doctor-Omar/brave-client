# Prompt

The exact prompt that was used to build this implementation is shown below:

=========================================================================

Install the `brave-api-python` package via `pip install brave-api-python`, inspect its code base, and replace its existing client with this implementation (but make it fit the package style) via explicit `await session.__aenter__()` and `await session.__aexit__()` inside the classes:


```python
from patchright.async_api import Route
from shardx import ShardX
import asyncio
import json

SDK = ShardX()

async def fake_brave_page(route: Route):
    await route.fulfill(status=200, content_type="text/html", body="<html><body></body></html>")

async def main():
    profile = SDK.create_profile(platform="Windows").with_override(
        timezone="auto",
        navigator={"language": "auto"},
        geolocation={"mode": "auto"}
    )
    async with SDK.session(profile, headless=False) as browser:
        page = browser.contexts[0].pages[0]
        await page.route("https://search.brave.com/ask", fake_brave_page)
        await page.goto("https://search.brave.com/ask")
        await page.unroute_all()
        test_url = "https://search.brave.com/ask/__data.json?q=Hi%2C+brave+AI%21&x-sveltekit-invalidated=11"
        data, status_code = await page.evaluate(r'async (url) => {const res = await fetch(url); return [await res.json(), res.status];}', test_url)
        print(status_code)
        
    with open("debug.json", mode="w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


asyncio.run(main())
```

The reason I want this implementation to replace the current curl_cffi `AsyncSession` client is because the `AsyncSession` client  always gets 403 when accessing the `/__data.json` endpoint, whereas with Shard Browser using `page.evaluate()`, it passes with status code 200.

When implementing this, use `contextlib.redirect_stdout(io.StringIO())` whenever you use `await session.__aenter__()` to hide the logs of shardx. Ensure you also use `ShardX().delete_profile()` at the end of each run to not clutter the disc space with profiles. Profile platforms should match the OS platform. Ensure all parameters in the current version of the package still get applied cleanly to the new version.

Add a new CLI command to the new package that says something like `brave-api-python install` to automatically run `shardx install` under the hood and run the browser once using the same platform as that of the target OS and go to any random simple site like `https://httpbin.org/headers` then exit and delete the used profile also.

If you have any question about a decision, ask me instead of improvising.

=========================================================================