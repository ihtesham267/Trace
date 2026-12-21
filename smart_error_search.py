import copy
import hashlib
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup


REQUEST_TIMEOUT = (2, 4)
MAX_RESULTS_PER_SOURCE = 3
MAX_QUERY_LENGTH = 180
CACHE_TTL_SECONDS = 600
CACHE_MAX_ENTRIES = 128

_HEADERS = {
    "Accept": "application/json, text/html;q=0.9",
    "User-Agent": "TRACE-Smart-Error-Search/1.0",
}

_EXCEPTION_NAMES = {
    "assertionerror", "attributeerror", "connectionerror", "databaseerror",
    "dataerror", "filenotfounderror", "importerror", "indexerror",
    "integrityerror", "interfaceerror", "keyerror", "memoryerror",
    "modulenotfounderror", "nameerror", "notimplementederror", "operationalerror",
    "oserror", "permissionerror", "programmingerror", "referenceerror",
    "runtimeerror", "syntaxerror", "timeouterror", "typeerror", "valueerror",
    "zerodivisionerror", "nullpointerexception", "arrayindexoutofboundsexception",
    "classcastexception", "illegalargumentexception", "illegalstateexception",
    "noclassdeffounderror", "nosuchmethoderror", "ioexception", "sqlexception",
    "nullreferenceexception", "invalidoperationexception", "argumentnullexception",
    "httprequestexception", "rangeerror", "urierror", "evalerror",
}

_TECHNICAL_TERMS = {
    "async", "await", "attribute", "authentication", "authorization", "argument",
    "account", "api", "array", "auth", "build", "class", "client", "compile",
    "connection", "constraint", "credential", "credentials",
    "database", "decode", "dependency", "dict", "encode", "error", "exception",
    "email", "endpoint", "failed", "failure", "form", "function", "import",
    "index", "invalid", "json", "key", "list", "login", "logout", "memory",
    "method", "missing", "module", "null", "object", "package", "parameter",
    "parse", "password", "permission", "port", "profile", "property", "query",
    "redirect", "register", "registration", "request", "response", "route",
    "serialize", "server", "session", "signin", "sign-in", "signout", "socket", "ssl",
    "syntax", "template", "timeout", "type", "undefined", "unexpected", "unable",
    "user", "username", "value", "cannot", "crash", "found", "refused", "denied",
    "resolve", "render", "install", "duplicate", "foreign", "overflow", "properties",
    "read", "write", "access", "token", "certificate", "network", "promise", "state",
    "submit", "reset", "validation", "verification", "verify",
}

_TECHNOLOGIES = (
    ("Python", r"\bpython\b|\.py\b"),
    ("Flask", r"\bflask\b"),
    ("Django", r"\bdjango\b"),
    ("FastAPI", r"\bfastapi\b"),
    ("SQLAlchemy", r"\bsqlalchemy\b"),
    ("JavaScript", r"\bjavascript\b|\.js\b"),
    ("TypeScript", r"\btypescript\b|\.ts\b"),
    ("Node.js", r"\bnode(?:\.js)?\b"),
    ("React", r"\breact\b"),
    ("Next.js", r"\bnext\.js\b"),
    ("Express", r"\bexpress(?:\.js)?\b"),
    ("Java", r"\bjava\b|\.java\b"),
    ("Spring", r"\bspring(?:\s+boot)?\b"),
    ("Hibernate", r"\bhibernate\b"),
    ("C#", r"(?<!\w)c#"),
    (".NET", r"\.net\b|asp\.net"),
    ("PHP", r"\bphp\b|\.php\b"),
    ("Ruby", r"\bruby\b|\.rb\b"),
    ("Go", r"\bgolang\b|\.go\b"),
    ("Rust", r"\brust\b|\.rs\b"),
    ("PostgreSQL", r"\bpostgres(?:ql)?\b"),
    ("MySQL", r"\bmysql\b"),
    ("SQLite", r"\bsqlite\b"),
    ("Redis", r"\bredis\b"),
    ("Docker", r"\bdocker\b"),
    ("Kubernetes", r"\bkubernetes\b|\bk8s\b"),
    ("HTML", r"\bhtml\b"),
    ("CSS", r"\bcss\b"),
)

_DOC_HOSTS = {
    "Python": "docs.python.org",
    "Flask": "flask.palletsprojects.com",
    "Django": "docs.djangoproject.com",
    "FastAPI": "fastapi.tiangolo.com",
    "SQLAlchemy": "docs.sqlalchemy.org",
    "JavaScript": "developer.mozilla.org",
    "TypeScript": "www.typescriptlang.org",
    "Node.js": "nodejs.org",
    "React": "react.dev",
    "Next.js": "nextjs.org",
    "Express": "expressjs.com",
    "Java": "docs.oracle.com",
    "Spring": "docs.spring.io",
    "Hibernate": "hibernate.org",
    "C#": "learn.microsoft.com",
    ".NET": "learn.microsoft.com",
    "PHP": "www.php.net",
    "Ruby": "docs.ruby-lang.org",
    "Go": "go.dev",
    "Rust": "doc.rust-lang.org",
    "PostgreSQL": "www.postgresql.org",
    "MySQL": "dev.mysql.com",
    "SQLite": "sqlite.org",
    "Redis": "redis.io",
    "Docker": "docs.docker.com",
    "Kubernetes": "kubernetes.io",
    "HTML": "developer.mozilla.org",
    "CSS": "developer.mozilla.org",
}

_EXCEPTION_PATTERN = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:Error|Exception|Fault|Failure)\b")
_ERROR_LINE_PATTERN = re.compile(
    r"\b(?:error|exception|traceback|failed|failure|cannot|unable|undefined|null pointer)\b",
    re.IGNORECASE,
)
_LOW_SIGNAL_QUERY_TERMS = {
    "cannot", "error", "exception", "failed", "failure", "invalid", "unable",
}
_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()


class SearchSourceError(Exception):
    """Raised when a public search source cannot be queried safely."""


def _redact_text(value):
    soup = BeautifulSoup(str(value or ""), "html.parser")
    for element in soup(["script", "style"]):
        element.decompose()
    text = soup.get_text(" ", strip=True)
    text = re.sub(
        r"(?is)-----BEGIN [^-]+-----.*?-----END [^-]+-----",
        " ",
        text,
    )
    text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+", " ", text)
    text = re.sub(
        r"(?i)\b[A-Z0-9_]*(?:password|passwd|secret|token|api[_-]?key|"
        r"access[_-]?key|client[_-]?secret|authorization)[A-Z0-9_]*\b\s*[:=]\s*"
        r"(?:Bearer\s+)?(?:'[^']*'|\"[^\"]*\"|[^\s,;]+)",
        " ",
        text,
    )
    text = re.sub(
        r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b",
        " ",
        text,
    )
    text = re.sub(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b", " ", text)
    text = re.sub(
        r"\b(?=[A-Za-z0-9_-]{32,}\b)(?=[A-Za-z0-9_-]*[A-Z])"
        r"(?=[A-Za-z0-9_-]*[a-z])(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]+\b",
        " ",
        text,
    )
    text = re.sub(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", " ", text)
    text = re.sub(r"https?://\S+", " ", text, flags=re.IGNORECASE)
    text = re.sub(
        r"(?i)(?:\b[A-Z]:\\(?:[^\s\\]+\\)*[^\s\\]+|/(?:[^/\s]+/)+[^/\s]+)",
        " ",
        text,
    )
    text = re.sub(r"\b\d{3,}\b", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _extract_exceptions(text):
    exceptions = []
    seen = set()
    for match in _EXCEPTION_PATTERN.findall(text):
        key = match.casefold()
        if key in _EXCEPTION_NAMES and key not in seen:
            exceptions.append(match)
            seen.add(key)
    return exceptions


def _detect_technologies(text):
    detected = []
    for name, pattern in _TECHNOLOGIES:
        if re.search(pattern, text, re.IGNORECASE) and name not in detected:
            detected.append(name)

    if re.search(
        r"\bcannot read (?:property|properties) of (?:undefined|null)\b",
        text,
        re.IGNORECASE,
    ) and "JavaScript" not in detected:
        detected.insert(0, "JavaScript")

    python_frameworks = {"Flask", "Django", "FastAPI", "SQLAlchemy"}
    if python_frameworks.intersection(detected) and "Python" not in detected:
        detected.insert(0, "Python")
    javascript_frameworks = {"React", "Next.js", "Express"}
    if javascript_frameworks.intersection(detected) and "JavaScript" not in detected:
        detected.insert(0, "JavaScript")
    if "TypeScript" in detected and "JavaScript" not in detected:
        detected.insert(0, "JavaScript")
    if {"Spring", "Hibernate"}.intersection(detected) and "Java" not in detected:
        detected.insert(0, "Java")
    if ".NET" in detected and "C#" not in detected:
        detected.insert(0, "C#")
    return detected


def prepare_search_query(fields):
    """Return a short query made from standard errors, known tech, and safe terms."""
    field_order = (
        "technical_details",
        "description",
        "actual",
        "title",
        "steps",
        "expected",
        "comments",
    )
    raw_parts = []
    for field in field_order:
        value = fields.get(field, "")
        values = value if isinstance(value, (list, tuple)) else (value,)
        raw_parts.extend(str(part or "")[:4000] for part in values)

    raw_text = "\n".join(raw_parts)
    safe_text = _redact_text(raw_text)
    exceptions = _extract_exceptions(safe_text)
    technologies = _detect_technologies(raw_text)

    candidates = []
    for field in field_order:
        value = fields.get(field, "")
        values = value if isinstance(value, (list, tuple)) else (value,)
        field_text = _redact_text(
            "\n".join(str(part or "")[:4000] for part in values)
        )
        field_lines = [line for line in field_text.splitlines() if line.strip()]
        exception_candidates = []
        other_candidates = []
        for line in field_lines:
            exception_match = _EXCEPTION_PATTERN.search(line)
            if exception_match:
                message = line[exception_match.end():].lstrip(" \t:=-")
                if message:
                    exception_candidates.append(message)
            elif _ERROR_LINE_PATTERN.search(line):
                other_candidates.append(line)
        candidates.extend(exception_candidates)
        candidates.extend(field_lines if field == "description" else other_candidates)

    if not candidates:
        candidates = [
            _redact_text(str(fields.get(field, "")))[:300]
            for field in ("description", "actual", "title")
        ]

    terms = []
    seen_terms = set()
    for exception in exceptions[:3] + technologies:
        key = exception.casefold()
        if key not in seen_terms:
            terms.append(exception)
            seen_terms.add(key)

    for candidate in candidates:
        candidate = re.sub(r"""(['"])[^'"\r\n]{1,160}\1""", " ", candidate)
        for token in re.findall(r"[A-Za-z][A-Za-z+#.-]{2,}", candidate):
            key = token.casefold()
            if key in _TECHNICAL_TERMS and key not in seen_terms:
                terms.append(token.lower())
                seen_terms.add(key)
            if len(terms) >= 16:
                break
        if len(terms) >= 16:
            break

    query = " ".join(terms)[:MAX_QUERY_LENGTH].strip()
    return query, technologies


def _safe_external_url(value, allowed_hosts):
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        parsed = urlsplit(value)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() != "https" or not hostname:
        return None
    if parsed.username or parsed.password or port not in (None, 443):
        return None
    if not any(hostname == host or hostname.endswith("." + host) for host in allowed_hosts):
        return None
    return urlunsplit(("https", parsed.netloc, parsed.path, parsed.query, ""))


def _public_text(value, limit):
    soup = BeautifulSoup(str(value or ""), "html.parser")
    for element in soup(["script", "style"]):
        element.decompose()
    text = _redact_text(soup.get_text(" ", strip=True))
    if len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text


def _search_relevance(query, title, body):
    query_terms = {
        term.casefold()
        for term in re.findall(r"[A-Za-z0-9]+", query)
        if len(term) > 2
    } - _LOW_SIGNAL_QUERY_TERMS
    if not query_terms:
        return 0
    title_terms = set(re.findall(r"[A-Za-z0-9]+", _public_text(title, 500).casefold()))
    body_terms = set(re.findall(r"[A-Za-z0-9]+", _public_text(body, 2000).casefold()))
    return 4 * len(query_terms.intersection(title_terms)) + len(
        query_terms.intersection(body_terms)
    )


def _request(url, *, params=None, headers=None):
    response = requests.get(
        url,
        params=params,
        headers=headers or _HEADERS,
        timeout=REQUEST_TIMEOUT,
        allow_redirects=False,
    )
    if 300 <= response.status_code < 400:
        raise SearchSourceError("Search source redirected unexpectedly.")
    response.raise_for_status()
    return response


def search_stackoverflow(query):
    response = _request(
        "https://api.stackexchange.com/2.3/search/advanced",
        params={
            "site": "stackoverflow",
            "q": query,
            "pagesize": 5,
            "sort": "relevance",
            "filter": "withbody",
        },
    )
    data = response.json()
    items = data.get("items", []) if isinstance(data, dict) else []
    if not isinstance(items, list):
        return []

    items = sorted(
        (item for item in items if isinstance(item, dict)),
        key=lambda item: (
            _search_relevance(query, item.get("title"), item.get("body")),
            bool(item.get("accepted_answer_id")),
            int(item.get("answer_count") or 0),
            int(item.get("score") or 0),
        ),
        reverse=True,
    )
    results = []
    for item in items:
        link = _safe_external_url(item.get("link"), {"stackoverflow.com"})
        if not link:
            continue
        tags = item.get("tags", [])
        tags = [str(tag)[:40] for tag in tags if isinstance(tag, str)] if isinstance(tags, list) else []
        answer_count = int(item.get("answer_count") or 0)
        details = f"{answer_count} answers" if answer_count else "No answers yet"
        if item.get("accepted_answer_id"):
            details = "Accepted answer · " + details
        results.append({
            "source": "Stack Overflow",
            "title": _public_text(item.get("title"), 180),
            "excerpt": _public_text(item.get("body"), 320),
            "url": link,
            "meta": details,
            "tags": tags[:5],
        })
        if len(results) >= MAX_RESULTS_PER_SOURCE:
            break
    return results


def _github_repository_name(repository_url):
    try:
        parsed = urlsplit(repository_url or "")
    except ValueError:
        return ""
    if parsed.scheme != "https" or parsed.hostname != "api.github.com":
        return ""
    parts = parsed.path.strip("/").split("/")
    if len(parts) != 3 or parts[0] != "repos":
        return ""
    if not all(re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", part) for part in parts[1:]):
        return ""
    return "/".join(parts[1:])


def search_github(query):
    response = _request(
        "https://api.github.com/search/issues",
        params={
            "q": f"{query} is:issue",
            "per_page": 5,
        },
        headers={**_HEADERS, "Accept": "application/vnd.github+json"},
    )
    data = response.json()
    items = data.get("items", []) if isinstance(data, dict) else []
    if not isinstance(items, list):
        return []

    items = sorted(
        (item for item in items if isinstance(item, dict)),
        key=lambda item: _search_relevance(
            query, item.get("title"), item.get("body")
        ),
        reverse=True,
    )
    results = []
    for item in items:
        if item.get("pull_request"):
            continue
        link = _safe_external_url(item.get("html_url"), {"github.com"})
        if not link:
            continue
        results.append({
            "source": "GitHub",
            "title": _public_text(item.get("title"), 180),
            "excerpt": _public_text(item.get("body"), 320),
            "url": link,
            "meta": _github_repository_name(item.get("repository_url")),
            "tags": [],
        })
        if len(results) >= MAX_RESULTS_PER_SOURCE:
            break
    return results


def _unwrap_search_link(href):
    full_url = urljoin("https://html.duckduckgo.com", href or "")
    try:
        parsed = urlsplit(full_url)
    except ValueError:
        return ""
    if parsed.hostname not in {"html.duckduckgo.com", "duckduckgo.com"}:
        return full_url
    target = parse_qs(parsed.query).get("uddg", [])
    return target[0] if target else ""


def search_official_docs(query, technologies):
    hosts = list(dict.fromkeys(_DOC_HOSTS[name] for name in technologies if name in _DOC_HOSTS))
    if not hosts:
        return []
    site_filter = " OR ".join(f"site:{host}" for host in hosts)
    response = _request(
        "https://html.duckduckgo.com/html/",
        params={"q": f"{query} ({site_filter})"},
        headers={**_HEADERS, "Accept": "text/html"},
    )
    html = response.text
    if response.status_code in {202, 403, 429} or re.search(
        r"captcha|unusual traffic|automated queries",
        html[:12000],
        re.IGNORECASE,
    ):
        raise SearchSourceError("Search interface unavailable.")

    soup = BeautifulSoup(html, "html.parser")
    results = []
    for anchor in soup.select("a.result__a"):
        link = _safe_external_url(_unwrap_search_link(anchor.get("href")), set(hosts))
        if not link:
            continue
        container = anchor.find_parent(class_="result")
        snippet = container.select_one(".result__snippet") if container else None
        results.append({
            "source": "Official documentation",
            "title": _public_text(anchor.get_text(" ", strip=True), 180),
            "excerpt": _public_text(snippet.get_text(" ", strip=True) if snippet else "", 320),
            "url": link,
            "meta": urlsplit(link).hostname,
            "tags": [],
        })
        if len(results) >= MAX_RESULTS_PER_SOURCE:
            break
    return results


def _source_outcome(name, search, *args):
    try:
        results = search(*args)
    except (SearchSourceError, requests.RequestException, ValueError):
        return {
            "name": name,
            "status": "unavailable",
            "message": "This source is temporarily unavailable.",
            "results": [],
        }
    return {
        "name": name,
        "status": "results" if results else "empty",
        "message": "" if results else "No relevant results found.",
        "results": results,
    }


def _deduplicate_results(sources):
    results = []
    seen = set()
    for source in sources:
        for result in source["results"]:
            url = result.get("url", "")
            normalized = urlsplit(url)._replace(fragment="").geturl().rstrip("/").casefold()
            if not url or normalized in seen:
                continue
            seen.add(normalized)
            results.append(result)
    return results[:MAX_RESULTS_PER_SOURCE * 3]


def _cache_key(query, technologies):
    payload = (query + "\0" + "\0".join(technologies)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _get_cached(key):
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if not entry:
            return None
        expires_at, value = entry
        if expires_at <= now:
            del _CACHE[key]
            return None
        _CACHE.move_to_end(key)
        cached = copy.deepcopy(value)
        cached["cache_hit"] = True
        return cached


def _store_cached(key, value):
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic() + CACHE_TTL_SECONDS, copy.deepcopy(value))
        _CACHE.move_to_end(key)
        while len(_CACHE) > CACHE_MAX_ENTRIES:
            _CACHE.popitem(last=False)


def clear_search_cache():
    with _CACHE_LOCK:
        _CACHE.clear()


def search_for_solutions(fields):
    query, technologies = prepare_search_query(fields)
    cache_key = _cache_key(query, technologies)
    cached = _get_cached(cache_key)
    if cached:
        return cached

    if not query:
        sources = [
            {
                "name": name,
                "status": "skipped",
                "message": "Add a recognizable error, language, or framework to search.",
                "results": [],
            }
            for name in ("Stack Overflow", "GitHub", "Official documentation")
        ]
        return {"query": "", "technologies": technologies, "sources": sources, "results": [], "cache_hit": False}

    searches = {
        "Stack Overflow": (search_stackoverflow, (query,)),
        "GitHub": (search_github, (query,)),
    }
    doc_hosts = any(name in _DOC_HOSTS for name in technologies)
    if doc_hosts:
        searches["Official documentation"] = (search_official_docs, (query, technologies))
    else:
        searches["Official documentation"] = (None, ())

    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = {
            name: executor.submit(_source_outcome, name, search, *args)
            for name, (search, args) in searches.items()
            if search
        }
        sources = [futures[name].result() for name in searches if name in futures]

    if not doc_hosts:
        sources.append({
            "name": "Official documentation",
            "status": "skipped",
            "message": "No recognized language or framework for official documentation search.",
            "results": [],
        })

    results = _deduplicate_results(sources)
    output = {
        "query": query,
        "technologies": technologies,
        "sources": sources,
        "results": results,
        "cache_hit": False,
    }
    if not any(source["status"] == "unavailable" for source in sources):
        _store_cached(cache_key, output)
    return output
