import requests
import pytest

import smart_error_search as search_service
from app import Bug, User, create_app, db, smart_error_search


@pytest.fixture(autouse=True)
def clear_search_cache():
    search_service.clear_search_cache()
    yield
    search_service.clear_search_cache()


@pytest.fixture
def app():
    app = create_app({
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "SECRET_KEY": "test-secret",
        "SEED_DEMO_USERS": True,
    })
    yield app
    with app.app_context():
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


def login(client, email):
    passwords = {
        "admin@trace.local": "admin123",
        "tester@trace.local": "tester123",
        "dev@trace.local": "dev123",
    }
    return client.post(
        "/login",
        data={"email": email, "password": passwords[email]},
        follow_redirects=True,
    )


def create_bug(app):
    with app.app_context():
        tester = db.session.scalar(
            db.select(User).where(User.email == "tester@trace.local")
        )
        bug = Bug(
            title="Flask TypeError while loading a page",
            description="Traceback shows TypeError: Cannot read properties of undefined.",
            severity="High",
            priority="High",
            steps="Open the page",
            expected="The page loads",
            actual="An exception is raised",
            reporter_id=tester.id,
        )
        db.session.add(bug)
        db.session.commit()
        return bug.id


class FakeResponse:
    def __init__(self, data=None, text="", status_code=200):
        self.data = data or {}
        self.text = text
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError("upstream failure")

    def json(self):
        return self.data


def test_query_extracts_errors_and_technologies_without_private_values():
    query, technologies = search_service.prepare_search_query({
        "title": "Flask TypeError while loading a page",
        "description": (
            "Traceback (most recent call last):\n"
            "  File \"C:\\Users\\private\\project\\app.py\", line 42\n"
            "TypeError: Cannot read properties of undefined "
            "(reading 'private customer record')"
        ),
        "technical_details": (
            "Authorization: Bearer secret-bearer-token "
            "OPENAI_API_KEY=secret-api-key"
        ),
        "comments": ["Contact private@example.com; session_token=top-secret"],
    })

    assert "TypeError" in query
    assert "Python" in query
    assert "Flask" in query
    assert "cannot" in query
    assert "properties" in query
    assert {"Python", "Flask"} <= set(technologies)
    for private_value in (
        "private",
        "customer",
        "record",
        "bearer-token",
        "api-key",
        "private@example.com",
        "top-secret",
        "traceback",
    ):
        assert private_value not in query.casefold()


def test_query_uses_description_context_before_comments():
    query, _ = search_service.prepare_search_query({
        "title": "Sign-in failure",
        "description": (
            "Login module error: TypeError while validating credentials; "
            "the authentication request is rejected."
        ),
        "comments": [
            "AttributeError: unrelated cache serialization overflow",
        ],
    })

    terms = query.casefold().split()
    assert {"login", "module", "error", "credentials", "authentication"} <= set(terms)
    assert terms.index("login") < terms.index("overflow")


def test_common_javascript_typeerror_signature_detects_javascript():
    query, technologies = search_service.prepare_search_query({
        "title": "TypeError: Cannot read properties of undefined (reading 'name')",
    })

    assert "JavaScript" in technologies
    assert "JavaScript" in query


def test_stackoverflow_results_are_sanitized_and_answered_questions_rank_first(monkeypatch):
    monkeypatch.setattr(
        search_service,
        "_request",
        lambda *args, **kwargs: FakeResponse(data={"items": [
            {
                "title": "Question without an answer",
                "body": "<p>Not resolved.</p>",
                "link": "https://stackoverflow.com/questions/1/first",
                "answer_count": 0,
                "score": 20,
                "tags": ["python"],
            },
            {
                "title": "Useful answered question",
                "body": "<p>Try this fix.</p><script>doNotRun()</script>",
                "link": "https://stackoverflow.com/questions/2/second",
                "answer_count": 3,
                "accepted_answer_id": 88,
                "score": 2,
                "tags": ["python", "flask"],
            },
            {
                "title": "Untrusted host",
                "body": "<p>Ignore</p>",
                "link": "https://evil.example/questions/3",
                "answer_count": 10,
                "score": 100,
                "tags": [],
            },
        ]}),
    )

    results = search_service.search_stackoverflow("TypeError Python Flask")

    assert len(results) == 2
    assert results[0]["title"] == "Useful answered question"
    assert "Accepted answer" in results[0]["meta"]
    assert "doNotRun" not in results[0]["excerpt"]
    assert all(result["url"].startswith("https://stackoverflow.com/") for result in results)


def test_stackoverflow_ranks_description_matches_before_generic_answered_questions(monkeypatch):
    monkeypatch.setattr(
        search_service,
        "_request",
        lambda *args, **kwargs: FakeResponse(data={"items": [
            {
                "title": "Generic error while loading a page",
                "body": "The page failed to load.",
                "link": "https://stackoverflow.com/questions/10/generic",
                "answer_count": 8,
                "accepted_answer_id": 88,
                "score": 20,
                "tags": ["web"],
            },
            {
                "title": "Login module authentication failure",
                "body": "The authentication module rejects login credentials.",
                "link": "https://stackoverflow.com/questions/11/login",
                "answer_count": 0,
                "score": 0,
                "tags": ["authentication"],
            },
        ]}),
    )

    results = search_service.search_stackoverflow(
        "login module error authentication credentials"
    )

    assert results[0]["title"] == "Login module authentication failure"


def test_github_results_include_repository_and_reject_non_github_urls(monkeypatch):
    monkeypatch.setattr(
        search_service,
        "_request",
        lambda *args, **kwargs: FakeResponse(data={"items": [
            {
                "title": "Flask issue",
                "body": "<p>Request handling fails.</p>",
                "html_url": "https://github.com/pallets/flask/issues/10",
                "repository_url": "https://api.github.com/repos/pallets/flask",
            },
            {
                "title": "Bad link",
                "body": "Ignore",
                "html_url": "https://attacker.example/issues/1",
                "repository_url": "https://api.github.com/repos/attacker/repo",
            },
        ]}),
    )

    results = search_service.search_github("Flask request failure")

    assert len(results) == 1
    assert results[0]["source"] == "GitHub"
    assert results[0]["meta"] == "pallets/flask"
    assert results[0]["url"] == "https://github.com/pallets/flask/issues/10"


def test_github_ranks_description_matches_first(monkeypatch):
    monkeypatch.setattr(
        search_service,
        "_request",
        lambda *args, **kwargs: FakeResponse(data={"items": [
            {
                "title": "Generic error on page load",
                "body": "An error occurred.",
                "html_url": "https://github.com/example/app/issues/1",
                "repository_url": "https://api.github.com/repos/example/app",
            },
            {
                "title": "Fix login module authentication failure",
                "body": "The login request fails authentication.",
                "html_url": "https://github.com/example/app/issues/2",
                "repository_url": "https://api.github.com/repos/example/app",
            },
        ]}),
    )

    results = search_service.search_github("login module error authentication")

    assert results[0]["title"] == "Fix login module authentication failure"


def test_official_docs_results_are_restricted_to_detected_official_hosts(monkeypatch):
    response = FakeResponse(text="""
        <div class="result">
          <a class="result__a" href="https://docs.python.org/3/library/exceptions.html">Python exceptions</a>
          <div class="result__snippet">Built-in exception classes.</div>
        </div>
        <div class="result">
          <a class="result__a" href="https://malicious.example/docs">Fake documentation</a>
          <div class="result__snippet">Do not show.</div>
        </div>
    """)
    monkeypatch.setattr(search_service, "_request", lambda *args, **kwargs: response)

    results = search_service.search_official_docs("TypeError Python", ["Python"])

    assert len(results) == 1
    assert results[0]["source"] == "Official documentation"
    assert results[0]["url"] == "https://docs.python.org/3/library/exceptions.html"
    assert results[0]["excerpt"] == "Built-in exception classes."


def test_duplicate_urls_are_removed():
    sources = [
        {"results": [{"url": "https://stackoverflow.com/questions/1#answer"}]},
        {"results": [{"url": "https://stackoverflow.com/questions/1"}]},
        {"results": [{"url": "https://github.com/pallets/flask/issues/2"}]},
    ]

    results = search_service._deduplicate_results(sources)

    assert len(results) == 2


def test_empty_source_results_are_reported_and_cached(monkeypatch):
    monkeypatch.setattr(search_service, "search_stackoverflow", lambda query: [])
    monkeypatch.setattr(search_service, "search_github", lambda query: [])
    monkeypatch.setattr(search_service, "search_official_docs", lambda query, technologies: [])

    first = search_service.search_for_solutions({"title": "Python TypeError"})
    second = search_service.search_for_solutions({"title": "Python TypeError"})

    assert first["results"] == []
    assert [source["status"] for source in first["sources"]] == ["empty", "empty", "empty"]
    assert second["cache_hit"] is True


def test_unrecognized_report_does_not_send_an_external_search(monkeypatch):
    def unexpected_request(*args, **kwargs):
        raise AssertionError("A query without safe technical terms must not be sent.")

    monkeypatch.setattr(search_service.requests, "get", unexpected_request)

    results = search_service.search_for_solutions({
        "title": "Something feels wrong",
        "description": "It does not work as expected.",
    })

    assert results["query"] == ""
    assert results["results"] == []
    assert all(source["status"] == "skipped" for source in results["sources"])


def test_source_timeouts_are_reported_without_failing_other_sources(monkeypatch):
    def timed_out(query):
        raise requests.Timeout("upstream timed out")

    monkeypatch.setattr(search_service, "search_stackoverflow", timed_out)
    monkeypatch.setattr(search_service, "search_github", lambda query: [])
    monkeypatch.setattr(search_service, "search_official_docs", lambda query, technologies: [])

    results = search_service.search_for_solutions({"title": "Python TypeError"})

    assert results["sources"][0]["status"] == "unavailable"
    assert results["sources"][0]["message"] == "This source is temporarily unavailable."
    assert results["sources"][1]["status"] == "empty"


def test_search_endpoint_is_role_protected_and_ajax_only(app, client, monkeypatch):
    bug_id = create_bug(app)
    monkeypatch.setattr(
        smart_error_search,
        "search_for_solutions",
        lambda fields: {
            "query": "TypeError Python Flask",
            "technologies": ["Python", "Flask"],
            "sources": [{"name": "Stack Overflow", "status": "empty", "message": "", "results": []}],
            "results": [],
            "cache_hit": False,
        },
    )

    assert client.post(f"/api/bugs/{bug_id}/smart-search").status_code == 302
    login(client, "tester@trace.local")
    assert client.post(
        f"/api/bugs/{bug_id}/smart-search",
        headers={"X-Requested-With": "XMLHttpRequest"},
    ).status_code == 302

    client.get("/logout")
    login(client, "dev@trace.local")
    assert client.post(f"/api/bugs/{bug_id}/smart-search").status_code == 400
    response = client.post(
        f"/api/bugs/{bug_id}/smart-search",
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert response.status_code == 200
    assert response.json["query"] == "TypeError Python Flask"
    assert b"Smart Error Search" in client.get(f"/bugs/{bug_id}").data


def test_search_endpoint_returns_not_found_for_missing_bug(client):
    login(client, "admin@trace.local")
    response = client.post(
        "/api/bugs/999999/smart-search",
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert response.status_code == 404


def test_external_url_validation_rejects_non_https_and_lookalike_hosts():
    assert search_service._safe_external_url(
        "http://stackoverflow.com/questions/1",
        {"stackoverflow.com"},
    ) is None
    assert search_service._safe_external_url(
        "https://stackoverflow.com.attacker.example/questions/1",
        {"stackoverflow.com"},
    ) is None
    assert search_service._safe_external_url(
        "https://stackoverflow.com:444/questions/1",
        {"stackoverflow.com"},
    ) is None
