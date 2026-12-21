from io import BytesIO

import pytest
from PIL import Image
from sqlalchemy import inspect, text
from app import create_app, db, Bug, BugImage, User, ensure_database_schema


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
    return client.post("/login", data={"email": email, "password": {
        "admin@trace.local": "admin123",
        "tester@trace.local": "tester123",
        "dev@trace.local": "dev123",
    }[email]}, follow_redirects=True)


def make_bug(title, reporter_id, status="Open", assignee_id=None):
    return Bug(
        title=title,
        description="Test description",
        severity="Low",
        priority="Low",
        steps="Test steps",
        expected="Expected result",
        actual="Actual result",
        status=status,
        reporter_id=reporter_id,
        assignee_id=assignee_id,
    )


def make_image(format="PNG"):
    image = BytesIO()
    Image.new("RGB", (2, 2), color="red").save(image, format=format)
    image.seek(0)
    return image


def test_login_and_dashboard(client):
    response = login(client, "admin@trace.local")
    assert response.status_code == 200
    assert b"Project overview" in response.data


def test_app_requires_a_configured_secret_key(monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app({
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        })


def test_demo_accounts_are_not_created_without_opt_in(monkeypatch):
    monkeypatch.delenv("SEED_DEMO_USERS", raising=False)
    app = create_app({
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "SECRET_KEY": "test-secret",
    })

    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(User)) == 0


def test_vercel_runtime_skips_database_initialization(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.delenv("TRACE_INITIALIZE_DATABASE", raising=False)
    monkeypatch.setattr(
        "app.db.create_all",
        lambda: pytest.fail("Vercel startup must not create database tables"),
    )
    monkeypatch.setattr(
        "app.ensure_database_schema",
        lambda: pytest.fail("Vercel startup must not alter database schema"),
    )

    app = create_app({
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "SECRET_KEY": "test-secret",
    })

    assert app.config["AUTO_INITIALIZE_DATABASE"] is False
    assert app.config["SESSION_COOKIE_SECURE"] is True


def test_login_form_has_work_email_and_hold_to_reveal_password(client):
    response = client.get("/login")
    assert response.status_code == 200
    assert b"Sign into your account" in response.data
    assert b"Work email" in response.data
    assert b'placeholder="name@company.com"' not in response.data
    assert b'data-password-reveal' in response.data


def test_legacy_schema_gets_required_columns(app):
    with app.app_context():
        db.drop_all()
        with db.engine.begin() as connection:
            connection.exec_driver_sql(
                'CREATE TABLE "user" (id INTEGER PRIMARY KEY, name VARCHAR(100) NOT NULL, '
                'email VARCHAR(120) NOT NULL, password_hash VARCHAR(255) NOT NULL, role VARCHAR(20) NOT NULL)'
            )
            connection.exec_driver_sql(
                'INSERT INTO "user" (id, name, email, password_hash, role) '
                "VALUES (1, 'Existing User', 'existing@example.com', 'hash', 'Tester')"
            )
            connection.exec_driver_sql(
                'CREATE TABLE "bug" (id INTEGER PRIMARY KEY, title VARCHAR(200) NOT NULL, '
                'description TEXT NOT NULL, severity VARCHAR(20) NOT NULL, priority VARCHAR(20) NOT NULL, '
                'steps TEXT NOT NULL, expected TEXT NOT NULL, actual TEXT NOT NULL, status VARCHAR(20) NOT NULL, '
                'reporter_id INTEGER NOT NULL, assignee_id INTEGER)'
            )
            connection.exec_driver_sql(
                'CREATE TABLE "comment" (id INTEGER PRIMARY KEY, body TEXT NOT NULL, '
                'bug_id INTEGER NOT NULL, author_id INTEGER NOT NULL)'
            )

        ensure_database_schema()
        user = db.session.execute(text('SELECT active FROM "user" WHERE id = 1')).one()
        assert user.active == 1
        assert "created_at" in {column["name"] for column in inspect(db.engine).get_columns("user")}
        assert {"fixed_at", "closed_at"} <= {
            column["name"] for column in inspect(db.engine).get_columns("bug")
        }


def test_invalid_issue_id_filters_return_bad_request(client):
    login(client, "admin@trace.local")
    assert client.get("/issues?assignee=invalid").status_code == 400
    assert client.get("/issues?reporter=invalid").status_code == 400
    assert client.get("/issues?assignee=2147483648").status_code == 400


def test_admin_management_links_filter_developers_and_testers(client):
    login(client, "admin@trace.local")

    developers = client.get("/team?role=Developer")
    assert developers.status_code == 200
    assert b"Dev One" in developers.data
    assert b"QA Tester" not in developers.data

    testers = client.get("/team?role=Tester")
    assert testers.status_code == 200
    assert b"QA Tester" in testers.data
    assert b"Dev One" not in testers.data


def test_admin_assignment_caps_developer_at_three_active_bugs(client, app):
    with app.app_context():
        admin = db.session.scalar(db.select(User).where(User.role == "Admin"))
        developer = db.session.scalar(db.select(User).where(User.role == "Developer"))
        bugs = [make_bug(f"Capacity issue {index}", admin.id) for index in range(4)]
        db.session.add_all(bugs)
        db.session.commit()
        bug_ids = [bug.id for bug in bugs]
        developer_id = developer.id

    login(client, "admin@trace.local")
    for bug_id in bug_ids[:3]:
        response = client.post(
            f"/bugs/{bug_id}/assign",
            data={"developer_id": developer_id},
            follow_redirects=True,
        )
        assert b"Issue assigned." in response.data

    detail = client.get(f"/bugs/{bug_ids[3]}")
    assert b"Dev One (3/3 active) - at capacity" in detail.data
    assert b"All active developers are at capacity." in detail.data
    response = client.post(
        f"/bugs/{bug_ids[3]}/assign",
        data={"developer_id": developer_id},
        follow_redirects=True,
    )
    assert b"limit of 3 active bugs" in response.data

    with app.app_context():
        active_assigned = db.session.scalar(
            db.select(db.func.count())
            .select_from(Bug)
            .where(
                Bug.assignee_id == developer_id,
                Bug.status.in_(("Open", "In Progress", "Reopened")),
            )
        )
        assert active_assigned == 3
        assert db.session.get(Bug, bug_ids[3]).assignee_id is None


def test_fixed_and_closed_bugs_do_not_count_toward_assignment_limit(client, app):
    with app.app_context():
        admin = db.session.scalar(db.select(User).where(User.role == "Admin"))
        developer = db.session.scalar(db.select(User).where(User.role == "Developer"))
        existing = [
            make_bug("Fixed issue", admin.id, "Fixed", developer.id),
            make_bug("Closed issue", admin.id, "Closed", developer.id),
            make_bug("Reopened issue", admin.id, "Reopened", developer.id),
            make_bug("In progress issue", admin.id, "In Progress", developer.id),
            make_bug("First new issue", admin.id),
            make_bug("Second new issue", admin.id),
        ]
        db.session.add_all(existing)
        db.session.commit()
        first_id, second_id = existing[4].id, existing[5].id
        developer_id = developer.id

    login(client, "admin@trace.local")
    response = client.post(
        f"/bugs/{first_id}/assign",
        data={"developer_id": developer_id},
        follow_redirects=True,
    )
    assert b"Issue assigned." in response.data
    response = client.post(
        f"/bugs/{second_id}/assign",
        data={"developer_id": developer_id},
        follow_redirects=True,
    )
    assert b"limit of 3 active bugs" in response.data


def test_tester_can_report_bug(client, app):
    login(client, "tester@trace.local")
    response = client.post("/bugs/new", data={
        "title": "Login fails",
        "description": "Users cannot log in",
        "severity": "High",
        "priority": "Urgent",
        "steps": "Open login; enter credentials",
        "expected": "User is logged in",
        "actual": "Error page",
    }, follow_redirects=True)
    assert response.status_code == 200
    assert b"Login fails" in response.data
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(Bug)) == 1


def test_tester_can_attach_png_image_to_bug_description(client, app):
    login(client, "tester@trace.local")
    response = client.post("/bugs/new", data={
        "title": "Screenshot evidence",
        "description": "The page displays an unexpected result.",
        "severity": "High",
        "priority": "Urgent",
        "steps": "Open the page",
        "expected": "The expected content is shown",
        "actual": "An error is shown",
        "images": [(make_image(), "evidence.png", "image/png")],
    }, content_type="multipart/form-data", follow_redirects=True)

    assert response.status_code == 200
    assert b"Description image 1" in response.data
    with app.app_context():
        bug = db.session.scalar(db.select(Bug))
        image = db.session.scalar(db.select(BugImage))
        assert bug.description == "The page displays an unexpected result."
        assert image.bug_id == bug.id
        image_url = f"/bugs/{bug.id}/images/{image.id}"

    image_response = client.get(image_url)
    assert image_response.status_code == 200
    assert image_response.mimetype == "image/png"
    assert image_response.data.startswith(b"\x89PNG\r\n\x1a\n")


def test_tester_cannot_attach_jpeg_disguised_as_png(client, app):
    login(client, "tester@trace.local")
    response = client.post("/bugs/new", data={
        "title": "Invalid image",
        "description": "This issue has a JPEG attachment.",
        "severity": "High",
        "priority": "Urgent",
        "steps": "Open the page",
        "expected": "The expected content is shown",
        "actual": "An error is shown",
        "images": [(make_image("JPEG"), "image.png", "image/png")],
    }, content_type="multipart/form-data")

    assert response.status_code == 200
    assert b"Only PNG images can be attached." in response.data
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(Bug)) == 0
        assert db.session.scalar(db.select(db.func.count()).select_from(BugImage)) == 0


def test_empty_bug_report_is_rejected(client):
    login(client, "tester@trace.local")
    response = client.post("/bugs/new", data={
        "title": "",
        "description": "",
        "severity": "High",
        "priority": "High",
        "steps": "",
        "expected": "",
        "actual": "",
    }, follow_redirects=True)
    assert b"Complete all required fields" in response.data


def test_admin_assignment_and_developer_lifecycle(client, app):
    login(client, "tester@trace.local")
    client.post("/bugs/new", data={
        "title": "Export fails",
        "description": "CSV export is broken",
        "severity": "Critical",
        "priority": "High",
        "steps": "Click export",
        "expected": "CSV downloaded",
        "actual": "Nothing happens",
    })
    with app.app_context():
        bug = db.session.scalar(db.select(Bug))
        developer = db.session.scalar(db.select(User).where(User.role == "Developer"))
        bug_id = bug.id
        developer_id = developer.id

    client.get("/logout")
    login(client, "admin@trace.local")
    response = client.post(f"/bugs/{bug_id}/assign", data={"developer_id": developer_id}, follow_redirects=True)
    assert b"Issue assigned" in response.data

    client.get("/logout")
    login(client, "dev@trace.local")
    client.post(f"/bugs/{bug_id}/status", data={"status": "In Progress"}, follow_redirects=True)
    client.post(f"/bugs/{bug_id}/status", data={"status": "Fixed"}, follow_redirects=True)
    with app.app_context():
        assert db.session.get(Bug, bug_id).status == "Fixed"

    client.get("/logout")
    login(client, "tester@trace.local")
    client.post(f"/bugs/{bug_id}/status", data={"status": "Closed"}, follow_redirects=True)
    with app.app_context():
        assert db.session.get(Bug, bug_id).status == "Closed"
