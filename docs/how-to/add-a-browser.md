# Add a browser

First see whether you need one: an API is faster and does not break when a page is redesigned, and `fetch_page` reads pages that work without scripts. For the rest, a browser runs as an MCP server of its own, apart from the application and its secrets.

**General browser servers such as Playwright MCP do not fit here.** They keep the page between two calls of one connection, and this application opens a connection for each call, so that any process can go on with a conversation. The second call finds an empty page, and with `--shared-browser-context` too. What fits is a server that does all steps in one call:

```mermaid
sequenceDiagram
  participant M as Model
  participant S as browser server
  participant W as Website
  M->>S: browse(url, steps: click "Orders", fill "Number")
  S->>S: new, empty browser context
  S->>W: open, click, fill
  W-->>S: page
  S-->>M: address and outline of the last page
  S->>S: context is thrown away
```

Users cannot see each other's pages or cookies, because nothing outlives a call.

```python
# browser/server.py
"""One tool that opens a page, does some steps and says what is there. Every call has a browser context of its own."""

import asyncio
import os
from contextlib import asynccontextmanager
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from playwright.async_api import Browser, Error, Page, async_playwright
from pydantic import BaseModel, Field

# The browser finds no other address, whether a link, a redirect or a script asks for it.
ONLY = "MAP * ~NOTFOUND, " + ", ".join(f"EXCLUDE {h}" for h in os.environ["ALLOWED_HOSTS"].split(","))
atonce = asyncio.Semaphore(4)
browser: Browser


class Step(BaseModel):
    do: Literal["click", "fill", "press", "wait"]
    name: str = Field(description="click, fill: the visible text or label. press: a key. wait: a text that has to appear")
    value: str = Field(default="", description="fill only")


@asynccontextmanager
async def started(_: MCPServer):
    global browser
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=[f"--host-resolver-rules={ONLY}"])
        yield


mcp = MCPServer("browser", lifespan=started)


async def one(page: Page, step: Step) -> None:
    match step.do:
        case "click":
            await page.get_by_role("link", name=step.name).or_(page.get_by_role("button", name=step.name)).first.click()
        case "fill":
            await page.get_by_label(step.name).first.fill(step.value)
        case "press":
            await page.keyboard.press(step.name)
        case "wait":
            await page.get_by_text(step.name).first.wait_for()


@mcp.tool()
async def browse(url: str, steps: list[Step] | None = None) -> str:
    """Opens a page in a browser, does the steps in order, and returns the address and the outline of the page it ends on."""
    async with atonce:
        context = await browser.new_context()
        try:
            context.set_default_timeout(10_000)
            page = await context.new_page()
            await page.goto(url)
            for step in steps or []:
                await one(page, step)
            await page.wait_for_load_state()
            return f"{page.url}\n{(await page.locator('body').aria_snapshot())[:20_000]}"
        except Error as e:  # the model can read it and try something else
            raise ToolError(e.message.splitlines()[0]) from None
        finally:
            await context.close()


if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=8931, stateless_http=True)
```

```dockerfile
# browser/Dockerfile
FROM mcr.microsoft.com/playwright/python:v1.66.1-noble
RUN pip install --no-cache-dir "mcp>=2.4.1,<3" "playwright==1.66.1"
COPY server.py /server.py
USER pwuser
CMD ["python3", "/server.py"]
```

Both versions of Playwright, in the image and in `pip install`, must be the same. Start it with little power, in `docker-compose.override.yml`:

```yaml
services:
  browser:
    build: ./browser
    init: true
    read_only: true
    tmpfs: [/tmp, /home/pwuser]
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    mem_limit: 2g
    environment: { ALLOWED_HOSTS: "shop.example.com,static.example.com" }
    networks: [edge]
```

```yaml
# deploy/config.yaml
features: { mcp: true }
mcp_servers:
  browser: { url: "http://browser:8931/mcp", tools: [browse], timeout: 60 }
hitl:
  untrusted: ["mcp:browser/*"] # a page may contain instructions for the model
```

Then `"tools": ["browse"]` in the agent. Every call asks the user, because a click can order something. `read_only: true` stops that; do it only for websites where nothing can be changed without signing in.

- **Name every host the pages need**, also those of scripts and pictures. The browser cannot find any other address, neither through a link nor a redirect, so it does not reach your internal services. A page that was not allowed shows up as `chrome-error://`.
- **It is not signed in anywhere.** Do not give it a password: the model decides where to click. When a site needs an account, use its API with [the user's own account](connect-accounts-of-users.md).
- The server has no sign-in of its own. Leave its port closed to everybody but the application, as above.
- Four pages open at a time; each takes some hundred megabytes.
