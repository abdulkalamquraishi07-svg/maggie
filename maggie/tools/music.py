import re
from urllib.parse import quote_plus

import httpx

from ..registry import S, tool
from .system import BROWSER_PARAM, open_in_browser


@tool("Play a song, artist, playlist or video by name on YouTube, in the default browser or one the user names.",
      {"query": S("Song or artist, e.g. 'Arijit Singh Tum Hi Ho'"), "browser": BROWSER_PARAM}, ["query"])
def play_music(query: str, browser: str = "default"):
    search = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
    try:
        html = httpx.get(search, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"},
                         timeout=15, follow_redirects=True).text
        m = re.search(r'"videoId":"([\w-]{11})"', html)
    except httpx.HTTPError:
        m = None
    if m:
        used = open_in_browser(f"https://www.youtube.com/watch?v={m.group(1)}", browser)
        return f"Playing {query} on YouTube in {used}."
    used = open_in_browser(search, browser)  # fall back to showing the results
    return f"I opened the YouTube results for {query} in {used}."
