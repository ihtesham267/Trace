import os
from io import BytesIO
from datetime import datetime, timezone
from functools import wraps

from dotenv import load_dotenv
from flask import Flask, abort, flash, jsonify, redirect, render_template, request, send_file, session, url_for
from flask_sqlalchemy import SQLAlchemy
from PIL import Image, UnidentifiedImageError
from sqlalchemy import inspect, or_
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import smart_error_search


load_dotenv()
db = SQLAlchemy()
ACTIVE_BUG_STATUSES = ("Open", "In Progress", "Reopened")
MAX_ACTIVE_BUGS_PER_DEVELOPER = 3
MAX_PNG_IMAGES_PER_BUG = 5
MAX_PNG_IMAGE_SIZE = 5 * 1024 * 1024
MAX_PNG_IMAGE_PIXELS = 20_000_000


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Bug(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False)
    severity = db.Column(db.String(20), nullable=False)
    priority = db.Column(db.String(20), nullable=False)
    steps = db.Column(db.Text, nullable=False)
    expected = db.Column(db.Text, nullable=False)
    actual = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="Open")
    reporter_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    assignee_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))
    fixed_at = db.Column(db.DateTime)
    closed_at = db.Column(db.DateTime)

    reporter = db.relationship("User", foreign_keys=[reporter_id])
    assignee = db.relationship("User", foreign_keys=[assignee_id])
    comments = db.relationship("Comment", back_populates="bug", cascade="all, delete-orphan")
    histories = db.relationship("History", back_populates="bug", cascade="all, delete-orphan")
    images = db.relationship("BugImage", back_populates="bug", cascade="all, delete-orphan", order_by="BugImage.id")

    @property
    def key(self):
        return f"TRC-{self.id}"


class BugImage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    bug_id = db.Column(db.Integer, db.ForeignKey("bug.id"), nullable=False, index=True)
    filename = db.Column(db.String(255), nullable=False)
    image_data = db.Column(db.LargeBinary, nullable=False)
    bug = db.relationship("Bug", back_populates="images")


class Comment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    body = db.Column(db.Text, nullable=False)
    bug_id = db.Column(db.Integer, db.ForeignKey("bug.id"), nullable=False)
    author_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    bug = db.relationship("Bug", back_populates="comments")
    author = db.relationship("User")


class History(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    bug_id = db.Column(db.Integer, db.ForeignKey("bug.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    action = db.Column(db.String(100), nullable=False)
    detail = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    bug = db.relationship("Bug", back_populates="histories")
    user = db.relationship("User")


def active_bug_counts(developer_ids):
    developer_ids = tuple(developer_ids)
    if not developer_ids:
        return {}
    rows = db.session.execute(
        db.select(Bug.assignee_id, db.func.count(Bug.id))
        .where(
            Bug.assignee_id.in_(developer_ids),
            Bug.status.in_(ACTIVE_BUG_STATUSES),
        )
        .group_by(Bug.assignee_id)
    ).all()
    return {developer_id: count for developer_id, count in rows}


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    vercel_runtime = os.getenv("VERCEL", "").strip().casefold() in {"1", "true", "yes"}
    auto_initialize_database = os.getenv(
        "TRACE_INITIALIZE_DATABASE", "false" if vercel_runtime else "true"
    ).strip().casefold() in {"1", "true", "yes"}

    if (
        vercel_runtime
        and not os.getenv("DATABASE_URL")
        and not (test_config and test_config.get("SQLALCHEMY_DATABASE_URI"))
    ):
        raise RuntimeError("Set DATABASE_URL before deploying TRACE on Vercel.")

    app.config.from_mapping(
        SECRET_KEY=os.getenv("SECRET_KEY"),
        SQLALCHEMY_DATABASE_URI=os.getenv("DATABASE_URL", "sqlite:///trace.db"),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        AUTO_INITIALIZE_DATABASE=auto_initialize_database,
        SESSION_COOKIE_SECURE=vercel_runtime,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=26 * 1024 * 1024,
        PAGE_SIZE=20,
        SEED_DEMO_USERS=(
            os.getenv("SEED_DEMO_USERS", "").strip().casefold()
            in {"1", "true", "yes"}
        ),
    )
    if test_config:
        app.config.update(test_config)
    if not app.config.get("SECRET_KEY"):
        raise RuntimeError("Set a unique SECRET_KEY before starting TRACE.")

    db.init_app(app)

    if app.config["AUTO_INITIALIZE_DATABASE"]:
        with app.app_context():
            os.makedirs(app.instance_path, exist_ok=True)
            db.create_all()
            ensure_database_schema()
            if app.config["SEED_DEMO_USERS"]:
                seed_demo_users()

    def current_user():
        user_id = session.get("user_id")
        user = db.session.get(User, user_id) if user_id else None
        return user if user and user.active else None

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not current_user():
                return redirect(url_for("login"))
            return view(*args, **kwargs)
        return wrapped

    def role_required(*roles):
        def decorator(view):
            @wraps(view)
            def wrapped(*args, **kwargs):
                user = current_user()
                if not user or user.role not in roles:
                    flash("You do not have permission to perform this action.", "error")
                    return redirect(url_for("dashboard"))
                return view(*args, **kwargs)
            return wrapped
        return decorator

    def add_history(bug, action, detail):
        db.session.add(History(bug_id=bug.id, user_id=current_user().id, action=action, detail=detail))

    @app.context_processor
    def inject_globals():
        return {
            "current_user": current_user(),
            "now": datetime.now(timezone.utc),
        }

    @app.route("/")
    def index():
        return redirect(url_for("dashboard") if current_user() else url_for("login"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if current_user():
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            user = db.session.scalar(db.select(User).where(db.func.lower(User.email) == email))
            if user and user.active and user.check_password(password):
                session.clear()
                session["user_id"] = user.id
                return redirect(url_for("dashboard"))
            flash("Invalid email or password.", "error")
        return render_template("login.html")

    @app.route("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    def filtered_issues_query():
        query = db.select(Bug)
        search = request.args.get("q", "").strip()
        status = request.args.get("status", "").strip()
        severity = request.args.get("severity", "").strip()
        priority = request.args.get("priority", "").strip()
        assignee = request.args.get("assignee", "").strip()
        reporter = request.args.get("reporter", "").strip()
        if search:
            like = f"%{search}%"
            query = query.where(or_(Bug.title.ilike(like), Bug.description.ilike(like), Bug.id.cast(db.String).ilike(like)))
        if status:
            query = query.where(Bug.status == status)
        if severity:
            query = query.where(Bug.severity == severity)
        if priority:
            query = query.where(Bug.priority == priority)
        if assignee:
            if assignee == "unassigned":
                query = query.where(Bug.assignee_id.is_(None))
            else:
                query = query.where(Bug.assignee_id == parse_user_id_filter(assignee, "Assignee"))
        if reporter:
            query = query.where(Bug.reporter_id == parse_user_id_filter(reporter, "Reporter"))
        sort = request.args.get("sort", "updated")
        sort_columns = {
            "id": Bug.id.desc(),
            "title": Bug.title.asc(),
            "updated": Bug.updated_at.desc(),
            "created": Bug.created_at.desc(),
            "priority": Bug.priority.asc(),
            "severity": Bug.severity.asc(),
        }
        return query.order_by(sort_columns.get(sort, Bug.updated_at.desc()))

    def parse_user_id_filter(value, label):
        try:
            user_id = int(value)
        except ValueError:
            abort(400, description=f"{label} filter must be a valid user ID.")
        if not 1 <= user_id <= 2_147_483_647:
            abort(400, description=f"{label} filter must be a valid user ID.")
        return user_id

    @app.route("/dashboard")
    @app.route("/overview")
    @login_required
    def dashboard():
        user = current_user()
        if user.role == "Developer":
            bugs = db.session.scalars(db.select(Bug).where(Bug.assignee_id == user.id).order_by(Bug.updated_at.desc())).all()
        elif user.role == "Tester":
            bugs = db.session.scalars(db.select(Bug).where(Bug.reporter_id == user.id).order_by(Bug.updated_at.desc())).all()
        else:
            bugs = db.session.scalars(db.select(Bug).order_by(Bug.updated_at.desc())).all()
        status_counts = {status: sum(1 for b in bugs if b.status == status) for status in ("Open", "In Progress", "Fixed", "Closed", "Reopened")}
        severity_counts = {value: sum(1 for b in bugs if b.severity == value) for value in ("Critical", "High", "Medium", "Low")}
        priority_counts = {value: sum(1 for b in bugs if b.priority == value) for value in ("Urgent", "High", "Medium", "Low")}
        developers = db.session.scalars(db.select(User).where(User.role == "Developer", User.active.is_(True))).all()
        developer_workloads = active_bug_counts(developer.id for developer in developers)
        workload = {developer.name: developer_workloads.get(developer.id, 0) for developer in developers}
        recent_activity = db.session.scalars(db.select(History).order_by(History.created_at.desc()).limit(8)).all()
        stats = {"total": len(bugs), **status_counts, "users": db.session.scalar(db.select(db.func.count()).select_from(User))}
        return render_template("dashboard.html", bugs=bugs, stats=stats, status_counts=status_counts,
                               severity_counts=severity_counts, priority_counts=priority_counts,
                               workload=workload, recent_activity=recent_activity,
                               max_active_bugs=MAX_ACTIVE_BUGS_PER_DEVELOPER)

    @app.route("/issues")
    @login_required
    def issues():
        page = request.args.get("page", 1, type=int)
        query = filtered_issues_query()
        pagination = db.paginate(query, page=page, per_page=app.config["PAGE_SIZE"], error_out=False)
        users = db.session.scalars(db.select(User).order_by(User.name)).all()
        return render_template("issues.html", pagination=pagination, issues=pagination.items, users=users)

    @app.route("/issues/new", methods=["GET", "POST"])
    @app.route("/bugs/new", methods=["GET", "POST"])
    @role_required("Tester", "Admin")
    def new_issue():
        if request.method == "POST":
            fields = ("title", "description", "severity", "priority", "steps", "expected", "actual")
            values = {field: request.form.get(field, "").strip() for field in fields}
            if not all(values.values()):
                flash("Complete all required fields.", "error")
                return render_template("issue_form.html", issue=values)
            image_files = [image for image in request.files.getlist("images") if image.filename]
            if len(image_files) > MAX_PNG_IMAGES_PER_BUG:
                flash(f"Attach no more than {MAX_PNG_IMAGES_PER_BUG} PNG images.", "error")
                return render_template("issue_form.html", issue=values)

            uploaded_images = []
            for image_file in image_files:
                image_data = image_file.stream.read(MAX_PNG_IMAGE_SIZE + 1)
                if not image_data:
                    flash("Each attached image must contain image data.", "error")
                    return render_template("issue_form.html", issue=values)
                if len(image_data) > MAX_PNG_IMAGE_SIZE:
                    flash("Each PNG image must be no larger than 5 MB.", "error")
                    return render_template("issue_form.html", issue=values)
                try:
                    with Image.open(BytesIO(image_data)) as image:
                        if image.format != "PNG":
                            flash("Only PNG images can be attached.", "error")
                            return render_template("issue_form.html", issue=values)
                        if image.width * image.height > MAX_PNG_IMAGE_PIXELS:
                            flash("Each PNG image must be no larger than 20 megapixels.", "error")
                            return render_template("issue_form.html", issue=values)
                        image.verify()
                except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                    flash("Each attachment must be a valid PNG image.", "error")
                    return render_template("issue_form.html", issue=values)
                uploaded_images.append((secure_filename(image_file.filename) or "image.png", image_data))

            bug = Bug(**values, reporter_id=current_user().id, status="Open")
            db.session.add(bug)
            db.session.flush()
            db.session.add_all(
                BugImage(bug_id=bug.id, filename=filename, image_data=image_data)
                for filename, image_data in uploaded_images
            )
            add_history(bug, "Issue created", f"Created issue {bug.key}")
            db.session.commit()
            flash("Issue created successfully.", "success")
            return redirect(url_for("issue_detail", bug_id=bug.id))
        return render_template("issue_form.html", issue=None)

    @app.route("/bugs/<int:bug_id>/images/<int:image_id>")
    @login_required
    def bug_image(bug_id, image_id):
        image = db.session.scalar(
            db.select(BugImage).where(BugImage.id == image_id, BugImage.bug_id == bug_id)
        )
        if not image:
            abort(404)
        response = send_file(
            BytesIO(image.image_data),
            mimetype="image/png",
            download_name=image.filename,
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.route("/api/bugs/<int:bug_id>/smart-search", methods=["POST"])
    @role_required("Developer", "Admin")
    def smart_search_bug(bug_id):
        if request.headers.get("X-Requested-With") != "XMLHttpRequest":
            abort(400)
        bug = db.session.get(Bug, bug_id)
        if not bug:
            abort(404)
        comments = db.session.scalars(
            db.select(Comment.body)
            .where(Comment.bug_id == bug_id)
            .order_by(Comment.created_at.desc())
            .limit(10)
        ).all()
        fields = {
            "title": bug.title,
            "description": bug.description,
            "steps": bug.steps,
            "expected": bug.expected,
            "actual": bug.actual,
            "comments": comments,
        }
        return jsonify(smart_error_search.search_for_solutions(fields))

    @app.route("/issues/<int:bug_id>")
    @app.route("/bugs/<int:bug_id>")
    @login_required
    def issue_detail(bug_id):
        bug = db.session.get(Bug, bug_id)
        if not bug:
            flash("Issue not found.", "error")
            return redirect(url_for("issues"))
        developers = db.session.scalars(db.select(User).where(User.role == "Developer", User.active.is_(True)).order_by(User.name)).all()
        developer_workloads = active_bug_counts(developer.id for developer in developers)
        has_assignable_developer = any(
            developer_workloads.get(developer.id, 0) < MAX_ACTIVE_BUGS_PER_DEVELOPER
            or developer.id == bug.assignee_id
            for developer in developers
        )
        histories = db.session.scalars(db.select(History).where(History.bug_id == bug_id).order_by(History.created_at.desc())).all()
        comments = db.session.scalars(db.select(Comment).where(Comment.bug_id == bug_id).order_by(Comment.created_at.asc())).all()
        return render_template(
            "issue_detail.html",
            bug=bug,
            developers=developers,
            developer_workloads=developer_workloads,
            max_active_bugs=MAX_ACTIVE_BUGS_PER_DEVELOPER,
            has_assignable_developer=has_assignable_developer,
            histories=histories,
            comments=comments,
        )

    @app.route("/my-issues")
    @login_required
    def my_issues():
        user = current_user()
        tab = request.args.get("tab", "assigned")
        if tab == "created":
            query = db.select(Bug).where(Bug.reporter_id == user.id)
        elif tab == "completed":
            query = db.select(Bug).where(or_(Bug.status == "Closed", Bug.status == "Fixed"))
            if user.role == "Developer":
                query = query.where(Bug.assignee_id == user.id)
        elif tab == "verification" and user.role == "Tester":
            query = db.select(Bug).where(Bug.status == "Fixed")
        else:
            query = db.select(Bug).where(Bug.assignee_id == user.id) if user.role == "Developer" else db.select(Bug).where(Bug.reporter_id == user.id)
        issues = db.session.scalars(query.order_by(Bug.updated_at.desc())).all()
        return render_template("my_issues.html", issues=issues, tab=tab)

    @app.route("/issues/<int:bug_id>/assign", methods=["POST"])
    @app.route("/bugs/<int:bug_id>/assign", methods=["POST"])
    @role_required("Admin")
    def assign_bug(bug_id):
        bug = db.session.scalar(
            db.select(Bug).where(Bug.id == bug_id).with_for_update()
        )
        developer_id = request.form.get("developer_id", type=int)
        developer = db.session.scalar(
            db.select(User).where(User.id == developer_id).with_for_update()
        ) if developer_id else None
        if not bug or not developer or developer.role != "Developer" or not developer.active:
            flash("Invalid issue or developer.", "error")
            return redirect(url_for("issue_detail", bug_id=bug_id))
        if bug.assignee_id == developer.id:
            db.session.rollback()
            flash("Issue is already assigned to this developer.", "info")
            return redirect(url_for("issue_detail", bug_id=bug_id))
        workload = active_bug_counts((developer.id,)).get(developer.id, 0)
        if workload >= MAX_ACTIVE_BUGS_PER_DEVELOPER:
            db.session.rollback()
            flash(
                f"{developer.name} has reached the limit of {MAX_ACTIVE_BUGS_PER_DEVELOPER} active bugs. Choose another developer.",
                "error",
            )
            return redirect(url_for("issue_detail", bug_id=bug_id))
        old_name = bug.assignee.name if bug.assignee else "Unassigned"
        bug.assignee_id = developer.id
        bug.updated_at = datetime.now(timezone.utc)
        add_history(bug, "Issue assigned" if old_name == "Unassigned" else "Issue reassigned",
                    f"{old_name} → {developer.name}")
        db.session.commit()
        flash("Issue assigned.", "success")
        return redirect(url_for("issue_detail", bug_id=bug_id))

    @app.route("/issues/<int:bug_id>/status", methods=["POST"])
    @app.route("/bugs/<int:bug_id>/status", methods=["POST"])
    @login_required
    def update_status(bug_id):
        bug = db.session.get(Bug, bug_id)
        if not bug:
            flash("Issue not found.", "error")
            return redirect(url_for("issues"))
        user = current_user()
        status = request.form.get("status")
        allowed_transitions = {
            "Open": {"In Progress"},
            "In Progress": {"Fixed"},
            "Fixed": {"Closed", "Reopened"},
            "Reopened": {"In Progress", "Fixed"},
            "Closed": set(),
        }
        if status not in allowed_transitions.get(bug.status, set()):
            flash("That status transition is not permitted.", "error")
            return redirect(url_for("issue_detail", bug_id=bug_id))

        if user.role == "Developer":
            allowed = bug.assignee_id == user.id and status in {"In Progress", "Fixed"}
        elif user.role == "Tester":
            allowed = bug.status == "Fixed" and status in {"Closed", "Reopened"}
        else:
            allowed = True
        if not allowed:
            flash("You are not authorized to set that status.", "error")
            return redirect(url_for("issue_detail", bug_id=bug_id))

        old_status = bug.status
        bug.status = status
        bug.updated_at = datetime.now(timezone.utc)
        if status == "Fixed":
            bug.fixed_at = datetime.now(timezone.utc)
        if status == "Closed":
            bug.closed_at = datetime.now(timezone.utc)
        if status == "Reopened":
            bug.closed_at = None
        add_history(bug, "Status changed", f"{old_status} → {status}")
        db.session.commit()
        flash("Issue status updated.", "success")
        return redirect(url_for("issue_detail", bug_id=bug_id))

    @app.route("/issues/<int:bug_id>/comments", methods=["POST"])
    @app.route("/bugs/<int:bug_id>/comments", methods=["POST"])
    @login_required
    def add_comment(bug_id):
        bug = db.session.get(Bug, bug_id)
        body = request.form.get("body", "").strip()
        if not bug:
            flash("Issue not found.", "error")
        elif not body:
            flash("Comment cannot be empty.", "error")
        else:
            db.session.add(Comment(body=body, bug_id=bug.id, author_id=current_user().id))
            add_history(bug, "Comment added", body[:180])
            db.session.commit()
            flash("Comment added.", "success")
        return redirect(url_for("issue_detail", bug_id=bug_id))

    @app.route("/team")
    @role_required("Admin")
    def team():
        role_filter = request.args.get("role", "")
        if role_filter not in {"Developer", "Tester"}:
            role_filter = ""
        query = db.select(User)
        if role_filter:
            query = query.where(User.role == role_filter)
        users = db.session.scalars(query.order_by(User.created_at.desc())).all()
        developers = [user for user in users if user.role == "Developer"]
        developer_workloads = active_bug_counts(developer.id for developer in developers)
        return render_template(
            "team.html",
            users=users,
            role_filter=role_filter,
            developer_workloads=developer_workloads,
            max_active_bugs=MAX_ACTIVE_BUGS_PER_DEVELOPER,
        )

    @app.route("/team/new", methods=["POST"])
    @role_required("Admin")
    def create_user():
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        role = request.form.get("role")
        password = request.form.get("password", "")
        if not name or not email or role not in {"Admin", "Developer", "Tester"} or len(password) < 6:
            flash("Provide a valid name, email, role, and password of at least 6 characters.", "error")
            return redirect(url_for("team"))
        if db.session.scalar(db.select(User).where(db.func.lower(User.email) == email)):
            flash("A user with that email already exists.", "error")
            return redirect(url_for("team"))
        user = User(name=name, email=email, role=role)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        flash("Team member created.", "success")
        return redirect(url_for("team"))

    @app.route("/team/<int:user_id>/edit", methods=["POST"])
    @role_required("Admin")
    def edit_user(user_id):
        user = db.session.get(User, user_id)
        if not user:
            flash("User not found.", "error")
            return redirect(url_for("team"))
        user.name = request.form.get("name", user.name).strip() or user.name
        role = request.form.get("role")
        if role in {"Admin", "Developer", "Tester"}:
            user.role = role
        user.active = request.form.get("active") == "true"
        password = request.form.get("password", "")
        if password:
            if len(password) < 6:
                flash("Password must be at least 6 characters.", "error")
                return redirect(url_for("team"))
            user.set_password(password)
        db.session.commit()
        flash("Team member updated.", "success")
        return redirect(url_for("team"))

    @app.route("/activity")
    @login_required
    def activity():
        page = request.args.get("page", 1, type=int)
        pagination = db.paginate(db.select(History).order_by(History.created_at.desc()),
                                 page=page, per_page=30, error_out=False)
        return render_template("activity.html", pagination=pagination, activities=pagination.items)

    @app.route("/settings")
    @login_required
    def settings():
        return render_template("settings.html")

    return app


def ensure_database_schema():
    engine = db.engine
    sqlite_columns = {
        "user": {
            "active": "BOOLEAN NOT NULL DEFAULT 1",
            "created_at": "DATETIME",
        },
        "bug": {
            "created_at": "DATETIME",
            "updated_at": "DATETIME",
            "fixed_at": "DATETIME",
            "closed_at": "DATETIME",
        },
        "comment": {"created_at": "DATETIME"},
    }
    postgresql_columns = {
        "user": {
            "active": "BOOLEAN NOT NULL DEFAULT TRUE",
            "created_at": "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP",
        },
        "bug": {
            "created_at": "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP",
            "updated_at": "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP",
            "fixed_at": "TIMESTAMP",
            "closed_at": "TIMESTAMP",
        },
        "comment": {"created_at": "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"},
    }
    columns = {
        "sqlite": sqlite_columns,
        "postgresql": postgresql_columns,
    }.get(engine.dialect.name)
    if columns is None:
        return

    inspector = inspect(engine)
    with engine.begin() as connection:
        for table, table_columns in columns.items():
            existing = {column["name"] for column in inspector.get_columns(table)}
            for column, column_type in table_columns.items():
                if column not in existing:
                    connection.exec_driver_sql(
                        f'ALTER TABLE "{table}" ADD COLUMN "{column}" {column_type}'
                    )


def seed_demo_users():
    if db.session.scalar(db.select(db.func.count()).select_from(User)):
        return
    users = [
        ("Admin User", "admin@trace.local", "Admin", "admin123"),
        ("QA Tester", "tester@trace.local", "Tester", "tester123"),
        ("Dev One", "dev@trace.local", "Developer", "dev123"),
    ]
    for name, email, role, password in users:
        user = User(name=name, email=email, role=role)
        user.set_password(password)
        db.session.add(user)
    db.session.commit()


app = create_app()

if __name__ == "__main__":
    app.run(debug=True)
