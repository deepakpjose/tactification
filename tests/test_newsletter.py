from datetime import datetime, timedelta

from app import db
from app.models import NewsletterSubscriber
from app.newsletter.purge import purge_pending_subscribers


def _subscriber(email, confirmed, age_hours, now):
    return NewsletterSubscriber(
        email=email,
        token=NewsletterSubscriber.generate_token(),
        confirmed=confirmed,
        created_at=now - timedelta(hours=age_hours),
    )


def test_purge_removes_only_stale_pending(app_instance):
    now = datetime.utcnow()
    with app_instance.app_context():
        db.session.add_all([
            _subscriber("stale@example.com", False, 49, now),
            _subscriber("fresh@example.com", False, 47, now),
            _subscriber("confirmed@example.com", True, 24 * 30, now),
        ])
        db.session.commit()

        assert purge_pending_subscribers(now=now) == 1

        remaining = {s.email for s in NewsletterSubscriber.query.all()}
        assert remaining == {"fresh@example.com", "confirmed@example.com"}


def test_resubscribe_restarts_pending_window(client, app_instance, monkeypatch):
    monkeypatch.setattr("app.newsletter.views.send_email", lambda **kwargs: None)
    now = datetime.utcnow()
    with app_instance.app_context():
        db.session.add(_subscriber("again@example.com", False, 72, now))
        db.session.commit()

    client.post("/newsletter/subscribe", data={"email": "again@example.com"})

    with app_instance.app_context():
        assert purge_pending_subscribers() == 0
        assert NewsletterSubscriber.query.filter_by(email="again@example.com").count() == 1


def test_purge_removes_pending_with_no_created_at(app_instance):
    with app_instance.app_context():
        sub = _subscriber("legacy@example.com", False, 0, datetime.utcnow())
        db.session.add(sub)
        db.session.commit()
        sub.created_at = None
        db.session.commit()

        assert purge_pending_subscribers() == 1
        assert NewsletterSubscriber.query.count() == 0


# ---- Subscribe, confirm, unsubscribe ------------------------------------------

import pytest
import requests


def _flashes(client):
    with client.session_transaction() as session:
        return [message for _, message in session.pop("_flashes", [])]


@pytest.fixture
def outbox(monkeypatch):
    """Captures confirmation emails instead of sending them."""
    sent = []
    monkeypatch.setattr("app.newsletter.views.send_email", lambda **kw: sent.append(kw))
    return sent


def test_subscribe_rejects_invalid_email(client, app_instance, outbox):
    response = client.post("/newsletter/subscribe", data={"email": "not-an-email"})

    assert response.status_code == 302
    assert _flashes(client) == ["Please enter a valid email address."]
    assert outbox == []
    with app_instance.app_context():
        assert NewsletterSubscriber.query.count() == 0


def test_subscribe_stores_pending_and_emails_confirm_link(client, app_instance, outbox):
    client.post("/newsletter/subscribe", data={"email": "New@Example.COM"})

    with app_instance.app_context():
        sub = NewsletterSubscriber.query.one()
        assert sub.email == "new@example.com"  # lower-cased
        assert sub.confirmed is False
        token = sub.token
    assert len(outbox) == 1
    assert outbox[0]["to_email"] == "new@example.com"
    assert "/newsletter/confirm/" + token in outbox[0]["html_content"]
    assert _flashes(client) == ["Check your inbox to confirm your subscription."]


def test_subscribe_returns_to_the_page_it_came_from(client, outbox):
    response = client.post("/newsletter/subscribe", data={"email": "a@example.com"},
                           headers={"Referer": "http://localhost/postindex"})
    assert response.headers["Location"] == "http://localhost/postindex"


def test_already_subscribed_gets_no_new_email(client, app_instance, outbox):
    with app_instance.app_context():
        db.session.add(_subscriber("done@example.com", True, 1, datetime.utcnow()))
        db.session.commit()

    client.post("/newsletter/subscribe", data={"email": "done@example.com"})

    assert outbox == []
    assert _flashes(client) == ["You're already subscribed."]


def test_resubscribe_after_unsubscribing_reactivates_with_new_token(client, app_instance, outbox):
    with app_instance.app_context():
        sub = _subscriber("back@example.com", True, 100, datetime.utcnow())
        sub.active = False
        db.session.add(sub)
        db.session.commit()
        old_token = sub.token

    client.post("/newsletter/subscribe", data={"email": "back@example.com"})

    with app_instance.app_context():
        sub = NewsletterSubscriber.query.filter_by(email="back@example.com").one()
        assert sub.active is True
        assert sub.token != old_token  # old emailed links stop working
    assert len(outbox) == 1


def test_subscribe_reports_email_failure(client, app_instance, monkeypatch):
    def broken(**kw):
        raise requests.HTTPError("503")
    monkeypatch.setattr("app.newsletter.views.send_email", broken)

    client.post("/newsletter/subscribe", data={"email": "x@example.com"})

    assert _flashes(client) == [
        "Something went wrong sending the confirmation email. Please try again later."
    ]
    with app_instance.app_context():
        # Kept, so trying again reuses the row instead of clashing on the email.
        assert NewsletterSubscriber.query.filter_by(email="x@example.com").count() == 1


def test_confirm_link_confirms(client, app_instance):
    with app_instance.app_context():
        sub = _subscriber("c@example.com", False, 1, datetime.utcnow())
        db.session.add(sub)
        db.session.commit()
        token = sub.token

    response = client.get(f"/newsletter/confirm/{token}")

    assert response.status_code == 302
    with app_instance.app_context():
        sub = NewsletterSubscriber.query.filter_by(email="c@example.com").one()
        assert sub.confirmed is True and sub.active is True
        assert sub.confirmed_at is not None


def test_unsubscribe_link_deactivates(client, app_instance):
    with app_instance.app_context():
        sub = _subscriber("u@example.com", True, 1, datetime.utcnow())
        db.session.add(sub)
        db.session.commit()
        token = sub.token

    client.get(f"/newsletter/unsubscribe/{token}")

    with app_instance.app_context():
        assert NewsletterSubscriber.query.filter_by(email="u@example.com").one().active is False
    assert _flashes(client) == ["You've been unsubscribed."]


@pytest.mark.parametrize("path", ["/newsletter/confirm/nope", "/newsletter/unsubscribe/nope"])
def test_unknown_tokens_are_404(client, path):
    assert client.get(path).status_code == 404


# ---- Brevo wrapper -------------------------------------------------------------

class _FakeResponse:
    def __init__(self, status):
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(str(self.status))

    def json(self):
        return {"messageId": "abc"}


def test_send_email_posts_to_brevo(app_instance, monkeypatch):
    from app import brevo
    calls = []
    monkeypatch.setattr(brevo.requests, "post",
                        lambda url, **kw: calls.append((url, kw)) or _FakeResponse(201))
    monkeypatch.setitem(app_instance.config, "BREVO_API_KEY", "key-123")
    monkeypatch.setitem(app_instance.config, "BREVO_SENDER_EMAIL", "from@example.com")

    assert brevo.send_email("to@example.com", "Hi", "<p>Hi</p>") == {"messageId": "abc"}

    url, kw = calls[0]
    assert url == brevo.BREVO_SEND_URL
    assert kw["headers"]["api-key"] == "key-123"
    assert kw["json"]["to"] == [{"email": "to@example.com"}]
    assert kw["json"]["sender"]["email"] == "from@example.com"
    assert kw["timeout"] == 10


def test_send_email_raises_on_brevo_error(app_instance, monkeypatch):
    from app import brevo
    monkeypatch.setattr(brevo.requests, "post", lambda url, **kw: _FakeResponse(401))
    with pytest.raises(requests.HTTPError):
        brevo.send_email("to@example.com", "Hi", "<p>Hi</p>")
