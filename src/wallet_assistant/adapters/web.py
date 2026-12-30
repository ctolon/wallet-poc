"""Web search and page reading, for the tools `web_search` and `fetch_page`."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote

import httpx

from wallet_assistant.adapters.public_http import request, resolve
from wallet_assistant.config.settings import WebSettings
from wallet_assistant.domain.errors import Unavailable, ValidationFailed
from wallet_assistant.domain.pii import redact

ADDRESSES = {"tavily": "https://api.tavily.com", "brave": "https://api.search.brave.com"}
MAX_REDIRECTS = 5
_SKIPPED = {"script", "style", "noscript", "template", "svg", "head", "nav", "footer", "form"}
_BLOCKS = {
    "p",
    "div",
    "br",
    "li",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "section",
    "article",
    "pre",
    "table",
}


class _Text(HTMLParser):
    """The readable text of a page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title, self.parts = "", list[str]()
        self._skipping: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        self._in_title = tag == "title"
        if tag in _SKIPPED:
            self._skipping.append(tag)
        elif tag == "body":
            self._skipping.clear()  # a page may leave out </head>
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        self._in_title = False
        if tag in self._skipping:
            del self._skipping[self._skipping.index(tag) :]
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._skipping:
            self.parts.append(data)


def readable(html: str) -> tuple[str, str]:
    """Title and text."""
    page = _Text()
    page.feed(html)
    page.close()
    lines = (" ".join(line.split()) for line in "".join(page.parts).split("\n"))
    return " ".join(page.title.split()), re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


class Web:
    def __init__(self, settings: WebSettings) -> None:
        self._s = settings

    async def search(self, query: str) -> list[dict[str, str]]:
        """The query leaves the organisation, so personal data is taken out of it."""
        s, query, limit = self._s, redact(query)[:400], self._s.results
        base = (s.url or ADDRESSES.get(s.provider, "")).rstrip("/")
        key = s.api_key.get_secret_value() if s.api_key else ""
        try:
            async with httpx.AsyncClient(
                timeout=s.timeout, trust_env=False, verify=httpx.create_ssl_context()
            ) as http:
                if s.provider == "tavily":
                    reply = await http.post(
                        f"{base}/search",
                        json={"query": query, "max_results": limit},
                        headers={"Authorization": f"Bearer {key}"},
                    )
                elif s.provider == "brave":
                    reply = await http.get(
                        f"{base}/res/v1/web/search",
                        params={"q": query, "count": limit},
                        headers={"X-Subscription-Token": key, "Accept": "application/json"},
                    )
                else:
                    reply = await http.get(f"{base}/search", params={"q": query, "format": "json"})
                reply.raise_for_status()
                found = reply.json()
        except (httpx.HTTPError, ValueError) as e:
            raise Unavailable(f"the web search failed ({type(e).__name__})") from e
        rows = (
            (found.get("web") or {}).get("results", []) if s.provider == "brave" else found.get("results", [])
        )
        if not rows and (
            silent := found.get("unresponsive_engines")
        ):  # SearXNG; not the same as "nothing found"
            raise Unavailable(f"the web search failed: no answer from {', '.join(str(e[0]) for e in silent)}")
        return [
            {
                "title": r.get("title") or "",
                "url": r["url"],
                "text": _plain(r.get("content") or r.get("description") or ""),
            }
            for r in rows[:limit]
            if r.get("url")
        ]

    async def read(self, url: str) -> dict[str, Any]:
        """The text of a public page."""
        if redact(unquote(url)) != unquote(url):
            raise ValidationFailed("the address contains personal data, so it is not opened")
        for _ in range(MAX_REDIRECTS + 1):
            target, address = await resolve(
                url, "page", private=self._s.allow_private_networks, schemes=("https", "http")
            )
            self._check_host(target.host)
            try:
                headers = {
                    "User-Agent": "Mozilla/5.0 (compatible; wallet_assistant)",
                    "Accept": "text/html, text/*;q=0.9, application/json;q=0.8",
                }
                async with request("GET", target, address, headers, self._s.timeout) as reply:
                    if reply.is_redirect:
                        url = str(target.join(reply.headers["location"]))
                        continue
                    if reply.is_error:
                        raise Unavailable(f"the page answered with status {reply.status_code}")
                    kind = reply.headers.get("content-type", "").split(";")[0].strip().lower()
                    if not (
                        kind.startswith("text/")
                        or kind in ("application/json", "application/xhtml+xml", "application/xml")
                    ):
                        raise ValidationFailed(f"only text pages can be read, this is {kind or 'unknown'}")
                    body, cut = b"", False
                    async for piece in reply.aiter_bytes():
                        body += piece
                        if cut := len(body) > self._s.max_page_kb * 1024:
                            break
                    text = body.decode(reply.charset_encoding or "utf-8", errors="replace")
            except (httpx.HTTPError, LookupError) as e:
                raise Unavailable(f"the page could not be read ({type(e).__name__})") from e
            title, text = readable(text) if "html" in kind else ("", text)
            limit = self._s.max_page_chars
            return {
                "url": str(target),
                "title": title,
                "text": text[:limit],
                "truncated": cut or len(text) > limit,
            }
        raise ValidationFailed("the page redirects too often")

    def _check_host(self, host: str) -> None:
        allowed = self._s.allowed_hosts
        if allowed and not any(host == a or host.endswith(f".{a}") for a in allowed):
            raise ValidationFailed(f"pages of {host} may not be read; allowed: {', '.join(allowed)}")


def _plain(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text)[:1000]
