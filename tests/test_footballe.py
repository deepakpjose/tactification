from datetime import date, datetime, timedelta

import pytest

from app import db
from app.footballe import game, schedule
from app.models import FootballeStats, FactPuzzle, Role, User

DAY = date(2026, 11, 16)


def _puzzle(answer="LINEKER", display="Gary Lineker", approved=True, day=None, created=None, **kwargs):
    fields = dict(
        answer=answer, display=display, topic="Player",
        fact_1="Never booked.", fact_2="1986 Golden Boot.", sources="https://example.com/lineker",
        approved=approved, day=day,
    )
    fields.update(kwargs)
    puzzle = FactPuzzle(**fields)
    if created:
        puzzle.created_at = created
    db.session.add(puzzle)
    db.session.commit()
    return puzzle


@pytest.fixture
def today_is(monkeypatch):
    """Pins schedule.today() so tests don't depend on the real date."""
    def set_day(day):
        monkeypatch.setattr(schedule, "today", lambda: day)
    set_day(DAY)
    return set_day


# ---- Rules (app/footballe/game.py) ----------------------------------------------

def test_normalise_strips_accents_spaces_and_case():
    assert game.normalise("Ødegaard") == "ODEGAARD"
    assert game.normalise("Mac Allister") == "MACALLISTER"
    assert game.normalise("Pelé") == "PELE"
    assert game.normalise("Čech") == "CECH"
    assert game.normalise(None) == ""


def test_score_handles_repeated_letters():
    assert game.score("LINEKER", "LINEKER") == [game.HIT] * 7
    # Only one L in LAMB, so only one L can be coloured.
    assert game.score("LLLL", "LAMB") == [game.HIT, game.MISS, game.MISS, game.MISS]
    # GIGGS has three Gs: the misplaced ones are yellow while copies remain.
    assert game.score("SGGIG", "GIGGS") == [game.CLOSE, game.CLOSE, game.HIT, game.CLOSE, game.CLOSE]
    assert game.score("SALAH", "SAKAH") == [game.HIT, game.HIT, game.MISS, game.HIT, game.HIT]


def test_guess_limits_and_checks():
    assert game.max_guesses("PELE") == 6
    assert game.max_guesses("ZIDANE") == 6
    assert game.max_guesses("LINEKER") == 7
    assert game.check_guess("", "PELE") == "Type a name first."
    assert game.check_guess("PEL", "PELE") == "Needs 4 letters."
    assert game.check_guess("ABCD", "PELE") is None  # no name list: any letters count


def test_first_fact_after_two_guesses_second_before_the_last():
    # 6 guesses (up to 6 letters): fact 2 after the 5th.
    assert [game.facts_unlocked(n, "PELE", False) for n in range(6)] == [0, 0, 1, 1, 1, 2]
    # 7 guesses (7+ letters): fact 2 after the 6th.
    assert [game.facts_unlocked(n, "LINEKER", False) for n in range(7)] == [0, 0, 1, 1, 1, 1, 2]
    assert game.facts_unlocked(0, "PELE", True) == 2


def test_is_over_on_win_or_out_of_guesses():
    assert not game.is_over([], "PELE")
    assert game.is_over(["KAKA", "PELE"], "PELE")
    assert game.is_over(["KAKA"] * 6, "PELE")
    assert not game.is_over(["KAKA"] * 5, "PELE")


# ---- Scheduling (app/footballe/schedule.py) --------------------------------------

def test_pinned_puzzle_wins_over_queue(app_instance):
    with app_instance.app_context():
        _puzzle("KLOSE", "Miroslav Klose", created=datetime(2026, 1, 1))
        pinned = _puzzle("PELE", "Pelé", day=DAY)
        assert schedule.puzzle_for(DAY).id == pinned.id


def test_queue_runs_oldest_approved_and_skips_drafts(app_instance):
    with app_instance.app_context():
        _puzzle("DRAFT", "A draft", approved=False, created=datetime(2026, 1, 1))
        newer = _puzzle("KLOSE", "Miroslav Klose", created=datetime(2026, 3, 1))
        older = _puzzle("PELE", "Pelé", created=datetime(2026, 2, 1))

        first = schedule.puzzle_for(DAY)
        assert first.id == older.id and first.day == DAY
        # Same day again: the pick is fixed, not re-drawn.
        assert schedule.puzzle_for(DAY).id == older.id
        assert schedule.puzzle_for(DAY + timedelta(days=1)).id == newer.id
        # Queue now empty (the draft never runs).
        assert schedule.puzzle_for(DAY + timedelta(days=2)) is None


def test_puzzle_number_counts_days_run(app_instance):
    with app_instance.app_context():
        first = _puzzle("PELE", "Pelé", day=DAY)
        second = _puzzle("KLOSE", "Miroslav Klose", day=DAY + timedelta(days=1))
        assert schedule.puzzle_number(first) == 1
        assert schedule.puzzle_number(second) == 2


# ---- Playing (app/footballe/views.py) --------------------------------------------

def test_page_without_puzzle_says_so(client, app_instance, today_is):
    response = client.get("/footballe/")
    assert response.status_code == 200
    assert b"no puzzle today" in response.data


def test_page_never_contains_answer_or_locked_facts(client, app_instance, today_is):
    with app_instance.app_context():
        _puzzle(fact_1="UNIQUEFACTONE", fact_2="UNIQUEFACTTWO")
    page = client.get("/footballe/").get_data(as_text=True)
    assert "LINEKER" not in page and "Gary Lineker" not in page
    assert "UNIQUEFACTONE" not in page and "UNIQUEFACTTWO" not in page
    assert "Player" in page  # only the topic is shown at the start


def _guess(client, text):
    return client.post("/footballe/guess", json={"guess": text})


def test_guess_flow_unlocks_facts_and_reveals_at_the_end(client, app_instance, today_is):
    with app_instance.app_context():
        _puzzle()

    # Wrong length is refused and not counted.
    response = _guess(client, "KEEGAN")
    assert response.status_code == 400
    assert response.get_json()["error"] == "Needs 7 letters."
    assert response.get_json()["state"]["rows"] == []

    first = _guess(client, "GERRARD").get_json()["state"]
    assert first["facts"] == [] and "reveal" not in first
    assert first["rows"][0]["marks"][0] == game.MISS

    second = _guess(client, "LAMPARD").get_json()["state"]
    assert second["facts"] == ["Never booked."]

    for name in ("SCHOLES", "BECKHAM", "CARRICK"):
        fifth = _guess(client, name).get_json()["state"]
    assert fifth["facts"] == ["Never booked."]  # fact 2 still locked after 5 of 7
    sixth = _guess(client, "NEVILLE").get_json()["state"]
    assert sixth["facts"] == ["Never booked.", "1986 Golden Boot."]
    assert "reveal" not in sixth and not sixth["over"]
    assert sixth["fact_unlock_after"] == [2, 6]

    won = _guess(client, "line ker").get_json()["state"]  # case and spaces don't matter
    assert won["over"] and won["won"]
    assert won["reveal"]["display"] == "Gary Lineker"
    assert won["reveal"]["sources"] == ["https://example.com/lineker"]

    # Finished: more guesses are refused.
    assert _guess(client, "GERRARD").status_code == 409


def test_progress_survives_reload_and_resets_next_day(client, app_instance, today_is):
    with app_instance.app_context():
        _puzzle("PELE", "Pelé", day=DAY)
        _puzzle("KAKA", "Kaká", day=DAY + timedelta(days=1))

    _guess(client, "KAKA")
    page = client.get("/footballe/").get_data(as_text=True)
    assert '"guess": "KAKA"' in page or '"guess":"KAKA"' in page

    today_is(DAY + timedelta(days=1))
    state = _guess(client, "PELE").get_json()["state"]
    assert len(state["rows"]) == 1 and state["number"] == 2


def test_running_out_of_guesses_reveals_answer(client, app_instance, today_is):
    with app_instance.app_context():
        _puzzle("PELE", "Pelé")
    for _ in range(5):
        assert "reveal" not in _guess(client, "KAKA").get_json()["state"]
    state = _guess(client, "KAKA").get_json()["state"]
    assert state["over"] and not state["won"] and state["reveal"]["display"] == "Pelé"


# ---- Admin (app/footballe/admin.py) ----------------------------------------------

def _login_as_admin(client, app_instance):
    with app_instance.app_context():
        role = Role.query.filter_by(name="Administrator").first()
        user = User(email="admin@example.com", username="admin", role=role)
        user.password = "secret"
        db.session.add(user)
        db.session.commit()
    client.post("/auth/login", data={"email": "admin@example.com", "password": "secret"})


def _form(**overrides):
    data = {
        "answer": "Mac Allister", "display": "Alexis Mac Allister", "topic": "Player",
        "fact_1": "Fact one.", "fact_2": "Fact two.",
        "sources": "https://example.com/a\n\nhttps://example.com/b", "day": "",
    }
    data.update(overrides)
    return data


def test_admin_requires_login(client, app_instance):
    response = client.get("/footballe/admin")
    assert response.status_code == 302 and "/auth/login" in response.headers["Location"]


def test_admin_creates_draft_with_cleaned_answer(client, app_instance, today_is):
    _login_as_admin(client, app_instance)
    assert client.get("/footballe/admin").status_code == 200

    response = client.post("/footballe/admin/new", data=_form())
    assert response.status_code == 302
    with app_instance.app_context():
        puzzle = FactPuzzle.query.one()
        assert puzzle.answer == "MACALLISTER"
        assert not puzzle.approved and puzzle.day is None
        assert puzzle.source_list() == ["https://example.com/a", "https://example.com/b"]


def test_admin_rejects_bad_input(client, app_instance, today_is):
    _login_as_admin(client, app_instance)
    page = client.post("/footballe/admin/new", data=_form(answer="Son")).get_data(as_text=True)
    assert "Must be 4 to 12 letters" in page
    page = client.post("/footballe/admin/new", data=_form(sources="not a link")).get_data(as_text=True)
    assert "Not a web address" in page
    page = client.post("/footballe/admin/new", data=_form(day="2026-12-01")).get_data(as_text=True)
    assert "Approve the puzzle before giving it a date" in page
    with app_instance.app_context():
        assert FactPuzzle.query.count() == 0


def test_admin_blocks_two_puzzles_on_one_day_and_unapproving_clears_day(client, app_instance, today_is):
    _login_as_admin(client, app_instance)
    with app_instance.app_context():
        _puzzle("PELE", "Pelé", day=date(2026, 12, 1))
        other = _puzzle("KLOSE", "Miroslav Klose").id

    page = client.post("/footballe/admin/new", data=_form(approved="y", day="2026-12-01")).get_data(as_text=True)
    assert "Pelé is already set for that day" in page

    client.post("/footballe/admin/{:d}/edit".format(other),
                data=_form(answer="KLOSE", display="Miroslav Klose", day=""))  # approved unticked
    with app_instance.app_context():
        klose = FactPuzzle.query.get(other)
        assert not klose.approved and klose.day is None


def test_admin_cannot_delete_a_puzzle_that_has_run(client, app_instance, today_is):
    _login_as_admin(client, app_instance)
    with app_instance.app_context():
        ran = _puzzle("PELE", "Pelé", day=DAY - timedelta(days=1)).id
        draft = _puzzle("KLOSE", "Miroslav Klose", approved=False).id
    assert client.post("/footballe/admin/{:d}/delete".format(ran)).status_code == 400
    assert client.post("/footballe/admin/{:d}/delete".format(draft)).status_code == 302
    with app_instance.app_context():
        assert [p.answer for p in FactPuzzle.query.all()] == ["PELE"]


def test_any_football_topic_is_shown_as_written(client, app_instance, today_is):
    with app_instance.app_context():
        _puzzle("ANFIELD", "Anfield", topic="Stadium", day=DAY)
        db.session.commit()
    page = client.get("/footballe/").get_data(as_text=True)
    assert "Stadium" in page
    assert "ANFIELD" not in page.upper()  # the answer stays hidden


def test_guess_that_is_not_text_is_refused_not_crashed(client, app_instance, today_is):
    with app_instance.app_context():
        _puzzle(day=DAY)
        db.session.commit()
    for body in ({"guess": 1234567}, {"guess": ["LINEKER"]}, {"guess": {"a": 1}}, ["LINEKER"], {}):
        response = client.post("/footballe/guess", json=body)
        assert response.status_code == 400, body
        assert response.get_json()["state"]["rows"] == []  # not counted


# ---- Totals (app/footballe/stats.py) ----------------------------------------------

def _totals(app_instance):
    with app_instance.app_context():
        row = FootballeStats.query.one()
        return (row.started, row.won, row.lost, row.won_guesses)


def test_totals_count_starts_wins_and_losses(client, app_instance, today_is):
    from app.footballe import stats

    with app_instance.app_context():
        puzzle_id = _puzzle(day=DAY).id  # LINEKER, 7 guesses

    # Player 1 wins on the 3rd guess; a guess after the end isn't counted.
    for guess in ("STRIKER", "KEEPERS", "LINEKER", "LINEKER"):
        client.post("/footballe/guess", json={"guess": guess})
    assert _totals(app_instance) == (1, 1, 0, 3)

    # Player 2 (a fresh session) runs out of guesses.
    with app_instance.test_client() as other:
        for _ in range(7):
            other.post("/footballe/guess", json={"guess": "STRIKER"})
    assert _totals(app_instance) == (2, 1, 1, 3)

    # Player 3 makes one guess and leaves; a refused guess doesn't start a game.
    with app_instance.test_client() as quitter:
        quitter.post("/footballe/guess", json={"guess": "ABC"})
        assert _totals(app_instance) == (2, 1, 1, 3)
        quitter.post("/footballe/guess", json={"guess": "STRIKER"})
    assert _totals(app_instance) == (3, 1, 1, 3)

    with app_instance.app_context():
        summary = stats.summarise([db.session.get(FactPuzzle, puzzle_id)])[puzzle_id]
        assert summary == {"started": 3, "won": 1, "lost": 1, "unfinished": 1, "win_rate": 33, "average": 3.0}

    _login_as_admin(client, app_instance)
    page = client.get("/footballe/admin").get_data(as_text=True)
    assert "Didn't finish" in page and "(33%)" in page


def test_totals_are_zero_before_anyone_plays(app_instance, today_is):
    from app.footballe import stats

    with app_instance.app_context():
        puzzle = _puzzle(day=DAY)
        summary = stats.summarise([puzzle])[puzzle.id]
        assert summary["started"] == 0 and summary["win_rate"] is None and summary["average"] is None


# ---- Archive (/footballe/archive) --------------------------------------------------

def test_archive_lists_past_puzzles_newest_first_and_hides_today(client, app_instance, today_is):
    with app_instance.app_context():
        _puzzle("LINEKER", "Gary Lineker", day=DAY - timedelta(days=2),
                fact_1="Never booked.", sources="https://en.wikipedia.org/wiki/Gary_Lineker\njavascript:alert(1)")
        _puzzle("KLOSE", "Miroslav Klose", day=DAY - timedelta(days=1))
        _puzzle("PELE", "Pelé", day=DAY)                               # today: must not show
        _puzzle("DRAFT", "A draft", approved=False)                    # never ran
        _puzzle("ZIDANE", "Zinedine Zidane", day=DAY + timedelta(days=3))  # pinned ahead
    page = client.get("/footballe/archive").get_data(as_text=True)
    assert page.index("Miroslav Klose") < page.index("Gary Lineker")  # newest first
    assert "#2 ·" in page and "#1 ·" in page
    assert "Never booked." in page and "en.wikipedia.org" in page
    assert "javascript:" not in page
    for hidden in ("Pelé", "A draft", "Zinedine Zidane"):
        assert hidden not in page


def test_archive_pages_ten_at_a_time(client, app_instance, today_is):
    with app_instance.app_context():
        for n in range(1, 13):  # 12 past puzzles: #1 (oldest) .. #12 (yesterday)
            _puzzle("ANSWER" + "ABCDEFGHIJKL"[n - 1], "Puzzle {:d}".format(n), day=DAY - timedelta(days=13 - n))
    first = client.get("/footballe/archive").get_data(as_text=True)
    assert first.count('class="archive-card"') == 10
    assert "Puzzle 12" in first and "Puzzle 3" in first and "Puzzle 2<" not in first
    assert "Page 1 of 2" in first and "page=2" in first and "Newer" not in first

    second = client.get("/footballe/archive?page=2").get_data(as_text=True)
    assert second.count('class="archive-card"') == 2
    assert "#2 ·" in second and "#1 ·" in second
    assert "Newer" in second and "Older" not in second

    assert client.get("/footballe/archive?page=99").status_code == 200  # empty page, no error



# ---- Playing past puzzles (/footballe/<n>) ----------------------------------------

def test_past_puzzle_plays_without_answer_and_keeps_its_own_progress(client, app_instance, today_is):
    with app_instance.app_context():
        _puzzle("KLOSE", "Miroslav Klose", day=DAY - timedelta(days=1), fact_1="UNIQUEFACTONE")
        _puzzle("PELE", "Pelé", day=DAY)

    page = client.get("/footballe/1").get_data(as_text=True)
    assert "KLOSE" not in page and "Miroslav Klose" not in page and "UNIQUEFACTONE" not in page
    assert "/footballe/1/guess" in page  # guesses go to #1
    # Today's page has the previous button, and it's the only link to a past game.
    today = client.get("/footballe/").get_data(as_text=True)
    assert today.count('href="/footballe/1"') == 1 and "Yesterday&#39;s puzzle" in today

    state = client.post("/footballe/1/guess", json={"guess": "KLOSE"}).get_json()["state"]
    assert state["won"] and state["past"] and state["reveal"]["display"] == "Miroslav Klose"
    assert client.post("/footballe/1/guess", json={"guess": "KLOSE"}).status_code == 409

    # Today's game is untouched by the past one, and vice versa.
    assert _guess(client, "KAKA").get_json()["state"]["rows"][0]["guess"] == "KAKA"
    assert len(client.post("/footballe/1/guess", json={"guess": "KLOSE"}).get_json()["state"]["rows"]) == 1


def test_past_plays_count_in_totals(client, app_instance, today_is):
    with app_instance.app_context():
        past = _puzzle("KLOSE", "Miroslav Klose", day=DAY - timedelta(days=1))
        past_id = past.id
    client.post("/footballe/1/guess", json={"guess": "KLOSE"})
    with app_instance.app_context():
        row = FootballeStats.query.filter_by(puzzle_id=past_id).one()
        assert (row.started, row.won, row.lost, row.won_guesses) == (1, 1, 0, 1)


def test_today_and_future_numbers_cant_be_played_early(client, app_instance, today_is):
    with app_instance.app_context():
        _puzzle("KLOSE", "Miroslav Klose", day=DAY - timedelta(days=1))
        _puzzle("PELE", "Pelé", day=DAY)
        _puzzle("ZIDANE", "Zinedine Zidane", day=DAY + timedelta(days=3))
    response = client.get("/footballe/2")
    assert response.status_code == 302 and response.headers["Location"].endswith("/footballe/")
    assert client.get("/footballe/3").status_code == 404
    assert client.get("/footballe/0").status_code == 404
    assert client.post("/footballe/3/guess", json={"guess": "ZIDANE"}).status_code == 404


def test_only_recent_past_games_are_remembered(client, app_instance, today_is):
    from app.footballe import views
    count = views.PAST_GAMES_KEPT + 2
    with app_instance.app_context():
        for n in range(count):
            _puzzle("PELE", "Pelé", day=DAY - timedelta(days=count - n))
    for n in range(1, count + 1):
        client.post("/footballe/{:d}/guess".format(n), json={"guess": "KAKA"})
    with client.session_transaction() as saved:
        assert len(saved[views.PAST_KEY]) == views.PAST_GAMES_KEPT
    # The oldest game was dropped, so it starts over; the newest is still there.
    assert len(client.post("/footballe/1/guess", json={"guess": "KAKA"}).get_json()["state"]["rows"]) == 1
    assert len(client.post("/footballe/{:d}/guess".format(count), json={"guess": "KAKA"}).get_json()["state"]["rows"]) == 2


def test_archive_hides_answers_and_has_no_play_links(client, app_instance, today_is):
    with app_instance.app_context():
        _puzzle("KLOSE", "Miroslav Klose", day=DAY - timedelta(days=1))
    page = client.get("/footballe/archive").get_data(as_text=True)
    assert 'href="/footballe/1"' not in page
    assert page.index("<details") < page.index("Miroslav Klose")


def test_previous_button_says_yesterday_only_when_it_was(client, app_instance, today_is):
    with app_instance.app_context():
        _puzzle("KLOSE", "Miroslav Klose", day=DAY - timedelta(days=3))
        _puzzle("PELE", "Pelé", day=DAY - timedelta(days=2))
        _puzzle("KAKA", "Kaká", day=DAY)  # nothing ran yesterday
    today = client.get("/footballe/").get_data(as_text=True)
    assert "‹ Previous puzzle" in today and "Yesterday" not in today
    past = client.get("/footballe/2").get_data(as_text=True)
    assert "‹ Previous puzzle (#1)" in past and "Play today" in past
    assert "‹" not in client.get("/footballe/1").get_data(as_text=True)  # #1 has nothing before it


# ---- The rename from /daily ---------------------------------------------------

def test_old_daily_links_redirect_permanently(client, app_instance, today_is):
    with app_instance.app_context():
        _puzzle("KLOSE", "Miroslav Klose", day=DAY - timedelta(days=1))
        _puzzle("PELE", "Pelé", day=DAY)
    for old, new in (("/daily", "/footballe/"), ("/daily/", "/footballe/"), ("/daily/1", "/footballe/1"),
                     ("/daily/archive?page=2", "/footballe/archive?page=2")):
        response = client.get(old)
        assert response.status_code == 308 and response.headers["Location"].endswith(new)
    # A guess from a page opened before the rename still lands.
    response = client.post("/daily/guess", json={"guess": "PELE"}, follow_redirects=True)
    assert response.get_json()["state"]["won"]


def test_page_names_footballe_and_mentions_wordle_only_as_a_comparison(client, app_instance, today_is):
    with app_instance.app_context():
        _puzzle("PELE", "Pelé", day=DAY)
    page = client.get("/footballe/").get_data(as_text=True)
    assert "<title>Footballe" in page and "Tactification Daily" not in page
    assert page.count("Wordle") == 2  # meta description + the About line; never a name or title
    assert "Wordle" not in page[page.index("<title>"):page.index("</title>")]
