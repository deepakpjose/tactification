import sys
import logging
from flask import Flask, redirect, render_template, request
from flask_bootstrap import Bootstrap
from flask_wtf import CSRFProtect
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from sqlalchemy import event
from sqlalchemy.engine import Engine
from .config import Config

from logging.config import dictConfig

dictConfig({
    'version': 1,
    'formatters': {'default': {
        'format': '[%(asctime)s] %(levelname)s in %(module)s: %(message)s',
    }},
    'handlers': {'wsgi': {
        'class': 'logging.StreamHandler',
        'stream': 'ext://flask.logging.wsgi_errors_stream',
        'formatter': 'default'
    }},
    'root': {
        'level': 'INFO',
        'handlers': ['wsgi']
    }
})

app = Flask(__name__)
app.config.from_object(Config)
app.config['JSONIFY_PRETTYPRINT_REGULAR'] = True

bootstrap = Bootstrap(app)
csrf = CSRFProtect(app)
db = SQLAlchemy(app)


@event.listens_for(Engine, "connect")
def _enable_sqlite_wal(dbapi_connection, connection_record):
    """
    WAL mode lets readers proceed without blocking on a concurrent writer
    (and vice versa), instead of SQLite's default rollback-journal mode
    where any write locks out all other readers/writers for its duration.
    """
    if not app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite"):
        return
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.close()


login_manager = LoginManager(app)
login_manager.session_protection = "strong"
login_manager.login_view = "auth.login"


@app.context_processor
def inject_current_year():
    from datetime import datetime
    return {'current_year': datetime.now().year}


@app.context_processor
def inject_nav_tags():
    try:
        from app import tags
        return {'nav_tags': tags.get_all_tags()}
    except Exception:
        return {'nav_tags': []}


def create_app():
    # Without a secret key, sessions, logins and CSRF protection all fail
    # (or worse, are signed with a guessable value). Better to stop here
    # with a clear message than to start a half-working site.
    if not app.config.get("SECRET_KEY"):
        raise RuntimeError("SECRET_KEY is not set. Put it in the environment (.env) before starting the app.")

    from .main import main as main_blueprint

    if "main" not in app.blueprints:
        app.register_blueprint(main_blueprint)

    from .auth import auth as auth_blueprint

    if "auth" not in app.blueprints:
        app.register_blueprint(auth_blueprint, url_prefix="/auth")

    from .newsletter import newsletter as newsletter_blueprint

    if "newsletter" not in app.blueprints:
        app.register_blueprint(newsletter_blueprint, url_prefix="/newsletter")

    # Footballe, the puzzle game: /footballe for players, /footballe/admin
    # for writing and approving puzzles. See app/footballe/__init__.py.
    from .footballe import footballe as footballe_blueprint

    if "footballe" not in app.blueprints:
        app.register_blueprint(footballe_blueprint, url_prefix="/footballe")

    # The game was called Tactification Daily at /daily until 2026-11-22.
    # Old links, shared results and search results go to the same page under
    # /footballe. 308 is permanent and keeps the method, so a guess posted
    # from a page opened before the rename still arrives.
    def old_daily_url(rest=""):
        target = "/footballe/" + rest
        if request.query_string:
            target += "?" + request.query_string.decode("latin-1")
        return redirect(target, code=308)

    if "old_daily" not in app.view_functions:
        app.add_url_rule("/daily", "old_daily", old_daily_url, methods=["GET", "POST"])
        app.add_url_rule("/daily/", "old_daily_root", old_daily_url, methods=["GET", "POST"])
        app.add_url_rule("/daily/<path:rest>", "old_daily_path", old_daily_url, methods=["GET", "POST"])

    return app


def external_url_handler(error, endpoint, values):
    "Looks up an external URL when `url_for` cannot build a URL."
    # This is an example of hooking the build_error_handler.
    # Here, lookup_url is some utility function you've built
    # which looks up the endpoint in some external URL registry.
    print("endpoint type:", endpoint)
    for value in values:
        print("value:", value)

    url = lookup_url(endpoint, **values)
    if url is None:
        # External lookup did not have a URL.
        # Re-raise the BuildError, in context of original traceback.
        exc_type, exc_value, tb = sys.exc_info()
        if exc_value is error:
            raise exc_type(exc_value).with_traceback(tb)
        else:
            raise error
    # url_for will use this result, instead of raising BuildError.
    return url

app.url_build_error_handlers.append(external_url_handler)
