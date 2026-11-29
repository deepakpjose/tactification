"""
The logged-in side of the site that test_auth.py doesn't reach: the
dashboard, sending the newsletter digest, refreshing YouTube stats, and the
error paths of writing, editing and deleting posts and trivia.

Email sending and the YouTube fetch are replaced with fakes, so nothing
leaves the machine.
"""
import io
import os
from datetime import datetime, timedelta

from app import db
from app.auth.views import poster_delete, poster_update
from app.models import (
    Club, League, NewsletterDigest, NewsletterSubscriber, Post, PostType,
    Role, Trivia, User, YoutubeFollowerStat,
)


# ---- Helpers -----------------------------------------------------------------

def _create_user(email, role_name, password="secret"):
    role = Role.query.filter_by(name=role_name).first()
    user = User(email=email, username=email.split("@")[0], role=role)
    user.password = password
    db.session.add(user)
    db.session.commit()


def _login(client, app_instance, role="Administrator"):
    email = role.lower() + "@example.com"
    with app_instance.app_context():
        _create_user(email, role)
    client.post("/auth/login", data={"email": email, "password": "secret"})
    # Drop the "Successfully logged in." message so each test sees only its own.
    _flashes(client)


def _flashes(client):
    """The flash messages waiting to be shown, cleared as they're read."""
    with client.session_transaction() as session:
        return [message for _, message in session.pop("_flashes", [])]


def _add_post(header="Post", **fields):
    post = Post(body="body", header=header, description="desc", tags="tag",
                post_type=PostType.POSTER, **fields)
    db.session.add(post)
    db.session.commit()
    return post


def _add_trivia(header="Trivia", **fields):
    fields.setdefault("date", datetime(2024, 1, 2))
    trivia = Trivia(body="facts", header=header, tags="tag",
                    post_type=PostType.TRIVIA, **fields)
    db.session.add(trivia)
    db.session.commit()
    return trivia


def _add_subscriber(email, confirmed=True, active=True):
    db.session.add(NewsletterSubscriber(
        email=email, token=NewsletterSubscriber.generate_token(),
        confirmed=confirmed, active=active,
    ))
    db.session.commit()


# ---- Login -------------------------------------------------------------------

def test_login_with_wrong_password_stays_on_the_form(client, app_instance):
    with app_instance.app_context():
        _create_user("someone@example.com", "Administrator")

    response = client.post("/auth/login",
                           data={"email": "someone@example.com", "password": "wrong"})

    assert response.status_code == 200
    assert "Invalid username or password." in response.data.decode()


def test_login_with_unknown_email_is_refused(client):
    response = client.post("/auth/login",
                           data={"email": "nobody@example.com", "password": "secret"})
    assert response.status_code == 200
    assert "Invalid username or password." in response.data.decode()


def test_login_page_renders(client):
    assert client.get("/auth/login").status_code == 200


# ---- Dashboard ---------------------------------------------------------------

def test_dashboard_needs_login(client):
    response = client.get("/auth/dashboard")
    assert response.status_code == 302
    assert "/auth/login" in response.headers["Location"]


def test_dashboard_shows_stats_and_subscriber_emails_to_admin(client, app_instance):
    _login(client, app_instance)
    with app_instance.app_context():
        _add_post("Pending post")
        _add_trivia("Pending trivia", date=datetime.utcnow())
        _add_subscriber("reader@example.com")
        club = Club(name="Test FC", league=League.EPL)
        db.session.add(club)
        db.session.commit()
        db.session.add(YoutubeFollowerStat(club_id=club.id, year=2026, month=10,
                                           subscriber_count=1000))
        db.session.commit()

    html = client.get("/auth/dashboard").data.decode()

    assert "Pending post" in html
    assert "Pending trivia" in html
    assert "reader@example.com" in html


def test_dashboard_hides_subscriber_emails_from_non_admin(client, app_instance):
    _login(client, app_instance, role="Moderator")
    with app_instance.app_context():
        _add_subscriber("private@example.com")

    response = client.get("/auth/dashboard")

    assert response.status_code == 200
    assert "private@example.com" not in response.data.decode()


# ---- Newsletter digest -------------------------------------------------------

def test_digest_with_nothing_new_sends_nothing(client, app_instance, monkeypatch):
    sent = []
    monkeypatch.setattr("app.auth.views.send_email", lambda **kw: sent.append(kw))
    _login(client, app_instance)

    response = client.post("/auth/newsletter/send")

    assert response.status_code == 302
    assert sent == []
    assert _flashes(client) == ["No new posts since the last digest -- nothing to send."]
    with app_instance.app_context():
        assert NewsletterDigest.query.count() == 0


def test_digest_goes_only_to_confirmed_active_subscribers(client, app_instance, monkeypatch):
    sent = []
    monkeypatch.setattr("app.auth.views.send_email", lambda **kw: sent.append(kw))
    _login(client, app_instance)
    with app_instance.app_context():
        _add_post("New story")
        _add_subscriber("yes@example.com")
        _add_subscriber("pending@example.com", confirmed=False)
        _add_subscriber("left@example.com", active=False)

    client.post("/auth/newsletter/send")

    assert [mail["to_email"] for mail in sent] == ["yes@example.com"]
    assert "New story" in sent[0]["html_content"]
    assert "/newsletter/unsubscribe/" in sent[0]["html_content"]
    assert _flashes(client) == ["Digest (1 item) sent to 1 of 1 subscribers."]
    with app_instance.app_context():
        digest = NewsletterDigest.query.one()
        assert (digest.post_count, digest.recipient_count) == (1, 1)


def test_digest_counts_only_emails_that_went_out(client, app_instance, monkeypatch):
    def flaky_send(**kw):
        if kw["to_email"] == "broken@example.com":
            raise RuntimeError("mail server said no")
    monkeypatch.setattr("app.auth.views.send_email", flaky_send)
    _login(client, app_instance)
    with app_instance.app_context():
        _add_post("One")
        _add_post("Two")
        _add_subscriber("ok@example.com")
        _add_subscriber("broken@example.com")

    client.post("/auth/newsletter/send")

    assert _flashes(client) == ["Digest (2 items) sent to 1 of 2 subscribers."]
    with app_instance.app_context():
        assert NewsletterDigest.query.one().recipient_count == 1


def test_digest_only_includes_items_since_the_last_one(client, app_instance, monkeypatch):
    sent = []
    monkeypatch.setattr("app.auth.views.send_email", lambda **kw: sent.append(kw))
    _login(client, app_instance)
    with app_instance.app_context():
        _add_post("Old story", timestamp=datetime.utcnow() - timedelta(days=10))
        db.session.add(NewsletterDigest(sent_at=datetime.utcnow() - timedelta(days=5),
                                        post_count=1, recipient_count=1))
        db.session.commit()
        _add_post("Fresh story")
        _add_subscriber("reader@example.com")

    client.post("/auth/newsletter/send")

    assert "Fresh story" in sent[0]["html_content"]
    assert "Old story" not in sent[0]["html_content"]


def test_only_admins_can_send_the_digest(client, app_instance, monkeypatch):
    monkeypatch.setattr("app.auth.views.send_email", lambda **kw: None)
    _login(client, app_instance, role="Moderator")
    assert client.post("/auth/newsletter/send").status_code == 403


# ---- YouTube refresh ---------------------------------------------------------

def test_social_refresh_reports_updates_and_failures(client, app_instance, monkeypatch):
    monkeypatch.setattr("app.auth.views.social.refresh_all_clubs",
                        lambda: {"updated": 3, "failed": [("Club A", "404"), ("Club B", "quota")]})
    _login(client, app_instance)

    response = client.post("/auth/socialmedia/refresh")

    assert response.status_code == 302
    assert _flashes(client) == ["Updated 3 clubs' YouTube stats.", "Failed for: Club A, Club B"]


def test_social_refresh_shows_configuration_errors(client, app_instance, monkeypatch):
    def no_key():
        raise RuntimeError("YOUTUBE_API_KEY is not set")
    monkeypatch.setattr("app.auth.views.social.refresh_all_clubs", no_key)
    _login(client, app_instance)

    client.post("/auth/socialmedia/refresh")

    assert _flashes(client) == ["YOUTUBE_API_KEY is not set"]


def test_only_admins_can_refresh_social(client, app_instance):
    _login(client, app_instance, role="Moderator")
    assert client.post("/auth/socialmedia/refresh").status_code == 403


# ---- Writing permissions -----------------------------------------------------

def test_plain_users_cannot_write(client, app_instance):
    _login(client, app_instance, role="User")
    assert client.get("/auth/writeposters").status_code == 403
    assert client.get("/auth/writetrivias").status_code == 403


def test_writing_pages_need_login(client):
    response = client.get("/auth/writeposters")
    assert response.status_code == 302
    assert "/auth/login" in response.headers["Location"]


# ---- Posts: error paths ------------------------------------------------------

def test_write_poster_rejects_disallowed_file_type(client, app_instance):
    _login(client, app_instance)

    response = client.post(
        "/auth/writeposters",
        data={"header": "Bad", "desc": "c", "body": "b", "tags": "t",
              "poster": (io.BytesIO(b"#!/bin/sh"), "script.sh")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/auth/writeposters")
    assert _flashes(client) == ["Unacceptable file type"]
    with app_instance.app_context():
        assert Post.query.count() == 0


def test_edit_poster_form_renders_with_current_values(client, app_instance):
    _login(client, app_instance)
    with app_instance.app_context():
        post_id = _add_post("Existing header").id

    response = client.get(f"/auth/editposters/{post_id}")

    assert response.status_code == 200
    assert "Existing header" in response.data.decode()


def test_edit_poster_without_new_image_keeps_the_old_one(client, app_instance):
    _login(client, app_instance)
    with app_instance.app_context():
        post_id = _add_post("Before", doc="/keep/me.png", url="/keep").id

    response = client.post(
        f"/auth/editposters/{post_id}",
        data={"header": "After", "description": "d", "body": "b", "tags": "new"},
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    with app_instance.app_context():
        post = db.session.get(Post, post_id)
        assert post.header == "After"
        assert (post.doc, post.url) == ("/keep/me.png", "/keep")


def test_edit_poster_rejects_disallowed_file_type(client, app_instance):
    _login(client, app_instance)
    with app_instance.app_context():
        post_id = _add_post("Unchanged").id

    response = client.post(
        f"/auth/editposters/{post_id}",
        data={"header": "Changed", "description": "d", "body": "b", "tags": "t",
              "poster": (io.BytesIO(b"x"), "evil.exe")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/auth/writeposters")
    with app_instance.app_context():
        assert db.session.get(Post, post_id).header == "Unchanged"


def test_edit_missing_poster_goes_back_to_write_page(client, app_instance):
    _login(client, app_instance)
    response = client.get("/auth/editposters/999")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/auth/writeposters")


def test_delete_missing_poster_shows_error(client, app_instance):
    _login(client, app_instance)
    response = client.get("/auth/deleteposters/999")
    assert response.status_code == 200
    assert "Poster deletion failed" in response.data.decode()


def test_delete_poster_without_image(client, app_instance):
    # Used to crash: the success log line formatted post.doc (None) with {:s}.
    _login(client, app_instance)
    with app_instance.app_context():
        post_id = _add_post().id

    response = client.get(f"/auth/deleteposters/{post_id}")

    assert response.status_code == 302
    with app_instance.app_context():
        assert db.session.get(Post, post_id) is None


def test_delete_poster_honours_safe_next(client, app_instance):
    _login(client, app_instance)
    with app_instance.app_context():
        post_id = _add_post().id

    response = client.get(f"/auth/deleteposters/{post_id}?next=/auth/dashboard")

    assert response.headers["Location"].endswith("/auth/dashboard")


def test_poster_delete_without_file_is_a_no_op(app_instance):
    with app_instance.app_context():
        post = _add_post()
        assert post.doc is None
        assert poster_delete(post) is None


def test_poster_delete_tolerates_missing_file(app_instance):
    with app_instance.app_context():
        post = _add_post(doc="/does/not/exist.png")
        # Returns quietly instead of crashing the delete.
        poster_delete(post)


def test_poster_update_fails_when_old_file_is_gone(app_instance):
    from werkzeug.datastructures import FileStorage
    with app_instance.app_context():
        post = _add_post(doc="/does/not/exist.png", url="/old")
        new_file = FileStorage(stream=io.BytesIO(b"new"), filename="new.png")
        with app_instance.test_request_context("/"):
            assert poster_update(post, app_instance.config["UPLOAD_FOLDER"], new_file) is False
        assert post.url == "/old"


# ---- Trivia: error paths -----------------------------------------------------

def test_write_trivia_form_renders(client, app_instance):
    _login(client, app_instance)
    assert client.get("/auth/writetrivias").status_code == 200


def test_write_trivia_with_missing_date_is_not_saved(client, app_instance):
    _login(client, app_instance)

    response = client.post("/auth/writetrivias",
                           data={"header": "No date", "body": "b", "tags": "t"})

    assert response.status_code == 200  # form shown again
    with app_instance.app_context():
        assert Trivia.query.count() == 0


def test_edit_trivia_form_renders_with_current_values(client, app_instance):
    _login(client, app_instance)
    with app_instance.app_context():
        trivia_id = _add_trivia("Current trivia").id

    response = client.get(f"/auth/edittrivias/{trivia_id}")

    assert response.status_code == 200
    assert "Current trivia" in response.data.decode()


def test_edit_missing_trivia_goes_back_to_write_page(client, app_instance):
    _login(client, app_instance)
    response = client.get("/auth/edittrivias/999")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/auth/writetrivias")


def test_delete_missing_trivia_shows_error(client, app_instance):
    _login(client, app_instance)
    response = client.get("/auth/deletetrivias/999")
    assert response.status_code == 200
    assert "Trivia deletion failed" in response.data.decode()
