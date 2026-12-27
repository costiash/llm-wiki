"""Web pages: fetching them, and getting the article out of the HTML."""

from __future__ import annotations

import codecs
import contextlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from email.message import Message
from pathlib import Path
from typing import IO, Any

from llm_wiki import __version__
from llm_wiki.readers import Document, Origin, UnreadableError, key, last_line, run_tool, tidy, title_from_name

MAX_BYTES = 20_000_000  # trafilatura reads no more
FETCH_SECONDS = 60
READ_SECONDS = 120
SHORT_TEXT = 500
_ALLOW_PRIVATE = False  # tests with local HTTP servers opt in explicitly
# Otherwise a "© 2019" in the footer becomes the date of the article.
_SETTINGS = "[DEFAULT]\nEXTENSIVE_DATE_SEARCH = off\n"
MAX_DEPTH = 200  # the parser below trafilatura drops what is deeper than 256
_TAG = re.compile(rb"<(?:(!--)|(/?)([A-Za-z][A-Za-z0-9]{0,20})\b)")
_VALUE_OR_END = re.compile(rb"=\s{0,9}([\"'])|>")
# Between these there are no tags.
_ENDS = {name: re.compile(rb"</" + name + rb"\b", re.IGNORECASE) for name in (b"script", b"style")}
# An end tag does not reach out of a tag of a higher rank: </b> does not close a <div> that is open inside the <b>.
_RANKS = {b"div": 1, b"td": 2, b"th": 2, b"tr": 3, b"thead": 4, b"tbody": 4, b"tfoot": 4, b"table": 5}
# The parser stops at the first of these. In a broken page half of the text can come after it.
_LAST_TAGS = re.compile(rb"</(?:body|html)\s{0,9}>", re.IGNORECASE)
# The parser has a html and a body from the start, and ignores any other that opens.
_NEVER_OPEN = {b"html", b"body", b"area", b"base", b"br", b"col", b"embed", b"hr", b"img", b"input", b"link", b"meta",
               b"param", b"source", b"track", b"wbr"}
# What a new tag closes by itself, if it is the innermost one that is open. Pages leave out these end tags.
_CELLS, _ITEMS = {b"td", b"th"}, {b"dt", b"dd"}
_ROWS = _CELLS | {b"tr"}
_CLOSES = {b"li": {b"li"}, b"dt": _ITEMS, b"dd": _ITEMS, b"td": _CELLS, b"th": _CELLS, b"tr": _ROWS,
           **dict.fromkeys((b"tbody", b"thead", b"tfoot"), _ROWS | {b"tbody", b"thead", b"tfoot"}),
           b"option": {b"option"}}
_CLOSE_P = {b"p", b"div", b"ul", b"ol", b"dl", b"table", b"li", b"dt", b"dd", b"td", b"th", b"tr", b"blockquote",
            b"pre", b"h1", b"h2", b"h3", b"h4", b"h5", b"h6", b"center", b"form"}
# What these names mean on the web. Python takes them literally, and then quotes, dashes or rare letters are lost.
_WEB_CHARSETS = {
    "ascii": "cp1252", "iso8859-1": "cp1252", "iso8859-9": "cp1254", "tis-620": "cp874", "iso8859-11": "cp874",
    "shift_jis": "cp932", "gb2312": "gb18030", "gbk": "gb18030", "euc_kr": "cp949", "big5": "big5hkscs",
}
_NO_CHARSETS = {"idna", "punycode", "raw-unicode-escape", "unicode-escape", "undefined", "utf-7"}
_META_CHARSET = re.compile(rb"<meta[^>]{0,200}?charset\s*=\s*[\"']?\s*([A-Za-z0-9_:.-]+)", re.IGNORECASE)
_SECOND_LEVEL = {"ac", "co", "com", "edu", "gov", "net", "org"}


@dataclass(frozen=True)
class Fetched:
    data: bytes
    url: str  # after redirects
    media_type: str
    charset: str | None


def is_url(text: str) -> bool:
    return re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", text) is not None


class _HttpOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(  # noqa: PLR0913, PLR0917 - urllib's signature
        self, req: urllib.request.Request, fp: IO[bytes], code: int, msg: str, headers: Message, newurl: str,
    ) -> urllib.request.Request | None:
        _check(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)  # type: ignore[arg-type]


def _is_forbidden_ip(raw_ip: str) -> bool:
    if _ALLOW_PRIVATE:
        return False
    addr = ipaddress.ip_address(raw_ip.split("%", maxsplit=1)[0])
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast
            or addr.is_reserved or addr.is_unspecified)


def _resolve_public(host: str, port: int) -> Sequence[tuple[int, int, int, str, Any]]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for info in infos:
        ip = str(info[4][0])
        if _is_forbidden_ip(ip):
            raise UnreadableError(f"{host} points to a local or private network address, which is not allowed")
    return infos


def _connect_pinned(host: str, port: int, timeout: float | None, source_address: Any = None) -> socket.socket:
    infos = _resolve_public(host, port)
    last_error: OSError | None = None
    for family, socktype, proto, _, sockaddr in infos:
        sock: socket.socket | None = None
        try:
            sock = socket.socket(family, socktype, proto)
            if timeout is not None:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
        except OSError as error:
            last_error = error
            if sock is not None:
                sock.close()
        else:
            return sock
    raise last_error or OSError(f"cannot connect to {host}:{port}")


class _SafeHTTPConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = _connect_pinned(self.host, self.port, self.timeout, getattr(self, "source_address", None))


class _SafeHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int | None = None, *, context: ssl.SSLContext | None = None,
                 **kwargs: Any) -> None:
        self._tls_context = context or ssl.create_default_context()
        super().__init__(host, port, context=self._tls_context, **kwargs)

    def connect(self) -> None:
        raw_sock = _connect_pinned(self.host, self.port, self.timeout, getattr(self, "source_address", None))
        try:
            self.sock = self._tls_context.wrap_socket(raw_sock, server_hostname=self.host)
        except Exception:
            raw_sock.close()
            raise


class _SafeHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(_SafeHTTPConnection, req)


class _SafeHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(_SafeHTTPSConnection, req, context=ssl.create_default_context())


def _check(url: str) -> None:
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
    except ValueError as error:
        raise UnreadableError(f"{url} is not a web address: {error}") from None
    if parts.scheme.lower() not in {"http", "https"} or not host:
        raise UnreadableError(f"{url} is not a web address; only http and https work")
    if parts.username or parts.password:
        raise UnreadableError("this address holds a user name or password, and it would be stored in the wiki")
    if not _ALLOW_PRIVATE:
        lower = host.rstrip(".").lower()
        if lower == "localhost" or lower.endswith(".localhost"):
            raise UnreadableError(f"{host} points to a local or private network address, which is not allowed")
        with contextlib.suppress(ValueError):
            if _is_forbidden_ip(host):
                raise UnreadableError(f"{host} points to a local or private network address, which is not allowed")


def clean_url(url: str) -> str:
    """Return the address a page is known by: no #part, and only characters that may be sent."""
    _check(url)
    parts = urllib.parse.urlsplit(url.strip())
    host = parts.hostname or ""
    try:
        url.encode()
        host = host.encode("idna").decode() if not host.isascii() else host
        port = f":{parts.port}" if parts.port else ""
    except (UnicodeError, ValueError) as error:
        raise UnreadableError(f"{url} is not a web address: {error}") from None
    host = f"[{host}]" if ":" in host else host
    path, query = (urllib.parse.quote(part, safe="/%:=&?~#+!$,;'@()*[]") for part in (parts.path or "/", parts.query))
    return urllib.parse.urlunsplit((parts.scheme.lower(), host + port, path, query, ""))


def fetch(url: str) -> Fetched:
    """Download one page, within limits of time and size."""
    request = urllib.request.Request(clean_url(url), headers={  # noqa: S310 - clean_url() allows only http and https
        "User-Agent": f"Mozilla/5.0 (compatible; llm-wiki/{__version__})",
        "Accept": "text/html,application/xhtml+xml,application/pdf,text/plain;q=0.9,*/*;q=0.5",
        "Accept-Encoding": "gzip",
    })
    try:
        opener = urllib.request.build_opener(_SafeHTTPHandler, _SafeHTTPSHandler, _HttpOnly)
        with opener.open(request, timeout=20) as response:
            data = _download(response, url)
            return Fetched(_unpack(data, response.headers.get("Content-Encoding", ""), url), response.geturl(),
                           response.headers.get_content_type(), response.headers.get_content_charset())
    except urllib.error.HTTPError as error:
        raise UnreadableError(f"{url} answered with error {error.code} ({error.reason})") from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as error:
        # A ValueError is an address that makes no sense, in a redirect.
        raise UnreadableError(f"cannot get {url}: {getattr(error, 'reason', None) or error}") from None


def _download(response: Any, url: str) -> bytes:
    deadline = time.monotonic() + FETCH_SECONDS
    chunks, size = [], 0
    while chunk := response.read1(65536):
        chunks.append(chunk)
        size += len(chunk)
        if size > MAX_BYTES:
            raise UnreadableError(f"{url} is larger than {MAX_BYTES // 1_000_000} MB")
        if time.monotonic() > deadline:
            raise UnreadableError(f"{url} took longer than {FETCH_SECONDS} seconds")
    promised = response.headers.get("Content-Length", "")
    if promised.isdecimal() and size < int(promised):
        raise UnreadableError(f"{url} was cut off: {size} of {promised} bytes arrived")
    return b"".join(chunks)


def _unpack(data: bytes, encoding: str, url: str) -> bytes:
    encoding = encoding.strip().lower()
    if encoding in {"", "identity"}:
        return data
    if encoding not in {"gzip", "x-gzip"}:
        raise UnreadableError(f"{url} came packed as {encoding!r}, which llm-wiki did not ask for")
    unpacker = zlib.decompressobj(wbits=31)
    try:
        plain = unpacker.decompress(data, MAX_BYTES + 1)
    except zlib.error as error:
        raise UnreadableError(f"{url} came damaged: {error}") from None
    if len(plain) > MAX_BYTES:
        raise UnreadableError(f"{url} is larger than {MAX_BYTES // 1_000_000} MB")
    if not unpacker.eof:
        raise UnreadableError(f"{url} was cut off")
    return plain


def read(data: bytes, origin: Origin) -> Document:
    if len(data) > MAX_BYTES:
        raise UnreadableError(f"{origin.name} is larger than {MAX_BYTES // 1_000_000} MB")
    html, warnings = _utf8(data, origin.charset)
    html = _LAST_TAGS.sub(b"", html)
    with tempfile.TemporaryDirectory(prefix="llm-wiki-") as folder:
        settings = Path(folder) / "settings.cfg"
        settings.write_text(_SETTINGS, encoding="utf-8")
        command = ["trafilatura", "--config-file", str(settings), "--no-comments"]
        facts = run_tool([*command, "--json", "--with-metadata"], READ_SECONDS, html)
        # Only this form keeps the headings.
        article = run_tool([*command, "--markdown"], READ_SECONDS, html)
    text = tidy(article.stdout.decode("utf-8", "replace"))
    if facts.returncode or article.returncode:
        reason = last_line((facts.stderr + article.stderr).decode("utf-8", "replace"))
        raise UnreadableError(f"trafilatura failed: {reason}")
    if not facts.stdout.strip() or not text.strip():
        raise UnreadableError("no article in this page; it may need JavaScript or a login. Save the text as a "
                              "Markdown file, or print the page to a PDF, and add that")
    try:
        found = json.loads(facts.stdout)
        title, date, host = found["title"], found["date"], found["hostname"]
    except (ValueError, TypeError, KeyError) as error:
        raise UnreadableError(f"trafilatura answered in a form llm-wiki does not know: {error!r}") from None
    if _is_too_deep(html):
        warnings.append("the parts of this page are nested so deeply that its end may be missing; compare the text "
                        "with the page")
    if len(text) < SHORT_TEXT:
        warnings.append(f"only {len(text)} characters of text, so this may be a login or cookie page: "
                        f"{' '.join(text.split())[:100]!r}")
    year = str(date)[:4] if date else str(origin.year or "")
    title = " ".join(str(title or "").split()) or title_from_name(origin.name)
    return Document(title, site_key(origin.url or host or "") + year, text, warnings=warnings)


def _is_too_deep(html: bytes) -> bool:
    """Follow the tags the way the parser does, only as far as it takes to see that it will give up."""
    opened: list[bytes] = []
    for is_end, name in _tags(html):
        if is_end:
            _close(opened, name)
            continue
        while opened and (opened[-1] in _CLOSES.get(name, ()) or (opened[-1] == b"p" and name in _CLOSE_P)):
            opened.pop()
        opened.append(name)
        if len(opened) > MAX_DEPTH:
            return True
    return False


def _tags(html: bytes) -> Iterator[tuple[bool, bytes]]:
    """Yield the tags that open or close something, each one with whether it is an end tag."""
    at = 0
    while match := _TAG.search(html, at):
        if match[1]:
            end = html.find(b"-->", match.end() - 2)  # <!--> is a whole comment
            at = end + 3
        else:
            end = _tag_end(html, match.end())
            at = end + 1
        if end < 0:
            return  # the rest of the page is a comment, or half a tag
        if match[1] or html[end - 1:end] == b"/":
            continue
        name = match[3].lower()
        if name in _ENDS and not match[2]:
            closing = _ENDS[name].search(html, at)
            if closing is None:
                return
            at = closing.end()
        elif name not in _NEVER_OPEN:
            yield bool(match[2]), name


def _tag_end(html: bytes, at: int) -> int:
    while match := _VALUE_OR_END.search(html, at):
        if not match[1]:
            return match.start()
        at = html.find(match[1], match.end()) + 1  # a value in quotes may hold a >
        if not at:
            break
    return -1


def _close(opened: list[bytes], name: bytes) -> None:
    for number in range(len(opened) - 1, -1, -1):
        if opened[number] == name:
            del opened[number:]
            return
        if _RANKS.get(opened[number], 0) > _RANKS.get(name, 0):
            return


def _utf8(data: bytes, charset: str | None) -> tuple[bytes, list[str]]:
    """Return the page as UTF-8, whatever it says about itself: the server knows best, then the bytes do."""
    if wide := _utf16(data):
        return data.decode(wide, "replace").encode(), []
    in_page = _META_CHARSET.search(data[:4096])
    server, page = _charset(charset), _charset(in_page[1].decode("ascii") if in_page else None)
    # ISO-2022 writes everything with ASCII letters and escapes, so it would pass for UTF-8.
    escaped = page if page and page.startswith("iso2022") and b"\x1b" in data else None
    for name in (server, escaped, "utf-8-sig", page):
        if name:
            with contextlib.suppress(UnicodeError):
                return data.decode(name).encode(), []
    # Damaged, or not what it says it is. UTF-8 is easy to tell: other text hardly ever looks like it.
    text = data.decode("utf-8-sig", "replace")
    broken = text.count("\ufffd")
    if sum(char > "\x7f" for char in text) > 2 * broken:
        return text.encode(), [_broken(broken)]
    named = server or page
    if named and named != "utf-8":
        text = data.decode(named, "replace")
        return text.encode(), [_broken(text.count("\ufffd"))]
    says = "says that its letters are UTF-8, and they are not" if named else "does not say how its letters are stored"
    # Mostly letters above 127: some other script, and trafilatura guesses those well. In a western text, where only
    # the accents are, it guesses badly.
    high, low = (len(re.findall(letters, data)) for letters in (rb"[\x80-\xff]", rb"(?<=[>\s])[A-Za-z]+(?=[\s.,<])"))
    return (data if high > 5 * low else data.decode("cp1252", "replace").encode(),
            [f"the page {says}; check that accents and quotes look right"])


def _broken(count: int) -> str:
    return f"characters of this page that are damaged, and shown as \ufffd: {count}"


def _utf16(data: bytes) -> str | None:
    """Return the kind of UTF-16 this is: by its mark, or because every other byte of the tags is zero."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    start = data[:2000]
    even, odd = start[::2].count(0), start[1::2].count(0)
    if max(even, odd) * 10 > len(start) and min(even, odd) * 10 < max(even, odd):
        return "utf-16-le" if odd > even else "utf-16-be"
    return None


def _charset(name: str | None) -> str | None:
    """Return Python's name for what a server or a page calls its charset; None for a name nobody knows."""
    try:
        found = codecs.lookup(name.strip()).name if name else None
        b"abcd".decode(found or "utf-8", "replace")  # Python also has codecs that make no text, such as "hex"
    except (LookupError, ValueError):
        return None
    if found in _NO_CHARSETS:
        return None
    return _WEB_CHARSETS.get(found, found) if found else None


def site_key(url_or_host: str) -> str:
    """Return the name of a site: `example` for www.example.co.uk."""
    host = urllib.parse.urlsplit(url_or_host).hostname if "//" in url_or_host else url_or_host
    names = [name for name in (host or "").lower().split(".") if name]
    if len(names) < 2 or names[-1].isdecimal():
        return key("".join(names))
    return key(names[-3] if len(names) > 2 and names[-2] in _SECOND_LEVEL else names[-2])
