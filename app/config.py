"""
Settings for the flask app is set here.
"""
import os

basedir = os.path.abspath(os.path.dirname(__file__))


class Config:
    """
    Base class for all the configs
    """

    SECRET_KEY = os.environ.get("SECRET_KEY")

    # Login and session cookies are only sent over HTTPS, as the live site is
    # (traefik redirects http to https). For local testing over plain http,
    # run the container with COOKIE_SECURE=0 or logging in won't stick.
    SESSION_COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "1") != "0"
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE
    SESSION_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_HTTPONLY = True
    YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY")
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    BREVO_API_KEY = os.environ.get("BREVO_API_KEY")
    BREVO_SENDER_EMAIL = os.environ.get("BREVO_SENDER_EMAIL")
    BREVO_SENDER_NAME = os.environ.get("BREVO_SENDER_NAME", "Tactification")

    # Cloudflare Turnstile ("I'm human" check on the newsletter form).
    # Leave both unset to turn the check off.
    TURNSTILE_SITE_KEY = os.environ.get("TURNSTILE_SITE_KEY")
    TURNSTILE_SECRET_KEY = os.environ.get("TURNSTILE_SECRET_KEY")
    # Comma-separated hostnames a token must have been solved on.
    TURNSTILE_HOSTNAMES = os.environ.get("TURNSTILE_HOSTNAMES", "tactification.com,www.tactification.com")

    UPLOAD_FOLDER = os.getenv("APP_PATH") + "/docs"
    ALLOWED_EXTENSIONS = {
        "txt",
        "pdf",
        "png",
        "jpg",
        "jpeg",
        "gif",
        "webp",
        "docx",
        "doc",
    }

    SQLALCHEMY_DATABASE_URI = "sqlite:///" + os.path.join(basedir, 'docs', "tactification.data.sqlite")
    # sqlite3's default busy timeout is effectively 0 -- a second writer gets
    # "database is locked" immediately instead of waiting. 30s lets a writer
    # queue behind another brief write (e.g. a page-visit counter) instead
    # of erroring out the request.
    SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": {"timeout": 30}}
