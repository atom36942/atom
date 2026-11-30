# import
import asyncio
import hashlib
import os
import re
import urllib.parse
from typing import Any
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response

# function
def func_app_static_add(*, app: FastAPI, path: str = "/static", directories: tuple = ("static", "static_extend")) -> None:
    """Serve Atom's static/ and the project's static_extend/ at one path; a file in both, or two pages with one name (<name>.html and <name>/index.html), stops startup. Names compare ignoring case (one project behaves the same on Linux, macOS and Windows); hidden files such as .DS_Store are ignored."""
    existing, owner = [d for d in directories if os.path.isdir(d)], {}
    for directory in existing:
        for parent, _, filenames in os.walk(directory):
            for filename in filenames:
                if filename.startswith(".") or filename.lower() in ("thumbs.db", "desktop.ini"): continue    # OS files (.DS_Store, Thumbs.db) appear in any folder and are not the project's
                name = os.path.relpath(os.path.join(parent, filename), directory)
                if name.lower() in owner: raise Exception(f"{directory}/{name} clashes with {owner[name.lower()]}")
                owner[name.lower()] = f"{directory}/{name}"
    pages = {}
    for page in func_app_static_page_list(directories=directories):
        if page["url"].lower() in pages: raise Exception(f"{page['path']} clashes with {pages[page['url'].lower()]}: both are {page['url'].lower()}")
        pages[page["url"].lower()] = page["path"]
    static_files = StaticFiles(directory=directories[0], check_dir=False)
    static_files.all_directories = existing
    async def static_cache(scope, receive, send):
        # A link stamped ?v=<fingerprint> by func_app_page_response is kept a year, but only when that fingerprint is this server's copy of the file: during a rolling deploy an older
        # instance may get the new page's link, and must not let the browser keep its old file under the new address. Anything else revalidates every load (a 304 when unchanged).
        version = urllib.parse.parse_qs(scope.get("query_string", b"").decode("latin-1")).get("v", [None])[0]
        cache_control = b"no-cache"
        if version:
            route_path = scope["path"][len(scope.get("root_path", "")):] if scope["path"].startswith(scope.get("root_path", "")) else scope["path"]
            cache = getattr(scope["app"].state, "cache_static_version", None) if "app" in scope else None
            fingerprint = await asyncio.to_thread(func_app_static_fingerprint, name=urllib.parse.unquote(route_path.lstrip("/")), cache_static_version=cache if cache is not None else {}, directories=existing)
            if fingerprint == version: cache_control = b"public, max-age=31536000, immutable"
        async def send_with_header(message):
            if message["type"] == "http.response.start": message["headers"] = [*message.get("headers", []), (b"cache-control", cache_control)]
            await send(message)
        await static_files(scope, receive, send_with_header)
    app.mount(path, static_cache, name="static")

def func_app_static_page_list(*, directories: tuple = ("static", "static_extend")) -> list:
    """Every page, home page included: each top-level <name>.html and <name>/index.html in static/ or static_extend/, whatever the name; other files are skipped. Each opens at /page/<name>.

    Each is {"name" (the file name without .html, or the folder name, first letter capital and the rest lowercase), "url", "folder" (the directory it is in), "path" (the file served)}, sorted by name.
    """
    pages = []
    for directory in directories:
        if not os.path.isdir(directory): continue
        for entry in os.scandir(directory):
            if entry.is_file() and entry.name.endswith(".html"): name, path = entry.name.removesuffix(".html"), entry.path
            elif entry.is_dir() and os.path.isfile(os.path.join(entry.path, "index.html")): name, path = entry.name, os.path.join(entry.path, "index.html")
            else: continue
            pages.append({"name": name.capitalize(), "url": f"/page/{urllib.parse.quote(name, safe='')}", "folder": os.path.basename(os.path.normpath(directory)), "path": path})
    return sorted(pages, key=lambda page: page["name"])

def func_app_static_page_path(*, name: str, directories: tuple = ("static", "static_extend")) -> str | None:
    """The file GET /page/{name} serves: the listed page at /page/<name>, so /page and the home page share one rule; None for any other name. Only scanned files are served, so no name reaches outside the two folders."""
    return next((page["path"] for page in func_app_static_page_list(directories=directories) if page["url"] == f"/page/{urllib.parse.quote(name or '', safe='')}"), None)

def func_app_static_fingerprint(*, name: str, cache_static_version: dict, directories: tuple = ("static", "static_extend")) -> str | None:
    """Fingerprint of the file /static/<name> serves (first 10 hex of its MD5), or None when there is none; kept per file and redone only when its size or time changes."""
    if ".." in name.split("/"): return None
    file = next((os.path.join(d, name) for d in directories if os.path.isfile(os.path.join(d, name))), None)
    if not file: return None
    stat = os.stat(file)
    key = (stat.st_mtime_ns, stat.st_size)
    cached = cache_static_version.get(file)
    if cached and cached[0] == key: return cached[1]
    with open(file, "rb") as handle: digest = hashlib.md5(handle.read(), usedforsecurity=False).hexdigest()[:10]
    cache_static_version[file] = (key, digest)
    return digest

def func_app_page_html(*, path: str, cache_static_version: dict, directories: tuple = ("static", "static_extend")) -> bytes:
    """A page's HTML with every local link (src or href to /static/<file>) ending in ?v=<fingerprint of that file>, so the browser keeps the file until its content changes; links to missing files are left as they are."""
    def stamp(match):
        attribute, quote, name, query = match.group(1), match.group(2), match.group(3), match.group(4) or ""
        digest = func_app_static_fingerprint(name=urllib.parse.unquote(name), cache_static_version=cache_static_version, directories=directories)
        if not digest: return match.group(0)
        params = [(k, v) for k, v in urllib.parse.parse_qsl(query.lstrip("?"), keep_blank_values=True) if k != "v"] + [("v", digest)]
        return f"{attribute}={quote}/static/{name}?{urllib.parse.urlencode(params)}{quote}"
    with open(path, encoding="utf-8") as handle: html = handle.read()
    return re.sub(r"""\b(src|href)=(["'])/static/([^"'?#]+)(\?[^"'#]*)?\2""", stamp, html).encode("utf-8")

async def func_app_page_response(*, request: Any, path: str, cache_static_version: dict, config_page_csp: str | None = None, config_is_page_csp_report_only: bool = True) -> Response:
    """Serve a page (GET / and /page/<name>) with its local links stamped by func_app_page_html; the page itself revalidates every load (ETag, 304 when unchanged), so a deploy shows at once.
    config_page_csp is sent as its Content-Security-Policy (only this site's scripts, styles and connections, no framing): report-only (the browser console names what it would block) until config_is_page_csp_report_only is false."""
    body = await asyncio.to_thread(func_app_page_html, path=path, cache_static_version=cache_static_version)
    etag = f'"{hashlib.md5(body, usedforsecurity=False).hexdigest()}"'
    headers = {"cache-control": "no-cache", "etag": etag}
    if config_page_csp: headers["content-security-policy-report-only" if config_is_page_csp_report_only else "content-security-policy"] = config_page_csp
    if request.headers.get("if-none-match") == etag: return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="text/html", headers=headers)
