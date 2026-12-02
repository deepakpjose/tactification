"""
"I'm human" check for the subscribe form, using Cloudflare Turnstile.

The widget puts a token in the form as `cf-turnstile-response`; the server
sends it to Cloudflare's siteverify endpoint with the secret key. When
TURNSTILE_SECRET_KEY is unset (local dev, tests) the check is skipped.
"""
import requests
from app import app

TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
# Must match data-action on the widget in base.html.
SUBSCRIBE_ACTION = "newsletter-subscribe"
MAX_TOKEN_LENGTH = 2048


def captcha_enabled():
    return bool(app.config.get("TURNSTILE_SITE_KEY") and app.config.get("TURNSTILE_SECRET_KEY"))


def _allowed_hostnames():
    raw = app.config.get("TURNSTILE_HOSTNAMES") or ""
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def verify_human(token, action=SUBSCRIBE_ACTION):
    """
    True if Cloudflare confirms the token was solved for this action on one
    of our hostnames. Fails closed: a missing, oversized or rejected token,
    or Cloudflare being unreachable, all count as not human.
    """
    if not captcha_enabled():
        return True
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        return False
    try:
        response = requests.post(
            TURNSTILE_VERIFY_URL,
            data={"secret": app.config["TURNSTILE_SECRET_KEY"], "response": token},
            timeout=10,
        )
        response.raise_for_status()
        result = response.json()
    except (requests.RequestException, ValueError):
        app.logger.exception("Turnstile verification failed")
        return False

    if result.get("success") is not True:
        app.logger.info("Turnstile rejected token: %s", result.get("error-codes"))
        return False
    if result.get("action") != action:
        app.logger.warning("Turnstile action %r, expected %r", result.get("action"), action)
        return False
    # Tokens solved on another site using our public site key don't count.
    hostnames = _allowed_hostnames()
    if hostnames and (result.get("hostname") or "").lower() not in hostnames:
        app.logger.warning("Turnstile hostname %r not in TURNSTILE_HOSTNAMES %s",
                           result.get("hostname"), sorted(hostnames))
        return False
    return True
