"""
Public routes for the Footballe puzzle.

  GET  /footballe/               the game page
  POST /footballe/guess          the page's JavaScript sends each guess here
  GET  /footballe/<n>            play past puzzle #n (today's number redirects to /footballe/)
  POST /footballe/<n>/guess      guesses for a past puzzle
  GET  /footballe/archive        past puzzles, newest first, answers hidden until clicked

The answer never leaves the server until the game is over. The browser only
ever receives `public_state()`: the colours of each guess, whichever facts are
unlocked, and the full reveal once the game ends.

A player's guesses are kept in Flask's session cookie. Flask signs that cookie
with SECRET_KEY, so a player can't edit it to fake earlier guesses, and a page
refresh carries on where they left off. It lasts until the browser closes;
clearing cookies starts the day's puzzle over, as in other daily word games.

Past puzzles are played the same way and count towards the admin totals,
but their guesses are kept apart from today's. Only the most recent PAST_GAMES_KEPT are remembered, because the
whole session has to fit in one cookie (about 4 KB).
"""
from datetime import timedelta

from flask import abort, jsonify, redirect, render_template, request, session, url_for

from app.main.views import _record_static_visit
from app.models import FactPuzzle
from . import footballe, game, schedule, stats

ARCHIVE_PER_PAGE = 10

SESSION_KEY = "footballe_puzzle"
PAST_KEY = "footballe_past"
PAST_GAMES_KEPT = 12


def _is_today(puzzle):
    return puzzle.day == schedule.today()


def _saved_guesses(puzzle):
    """This player's guesses for `puzzle`, or [] if they haven't played it."""
    if not _is_today(puzzle):
        return list((session.get(PAST_KEY) or {}).get(puzzle.day.isoformat(), []))
    saved = session.get(SESSION_KEY) or {}
    if saved.get("day") != puzzle.day.isoformat():
        return []
    return list(saved.get("guesses", []))


def _save_guesses(puzzle, guesses):
    if _is_today(puzzle):
        # Only today's guesses are kept; yesterday's are simply overwritten.
        session[SESSION_KEY] = {"day": puzzle.day.isoformat(), "guesses": guesses}
        return
    # Past games: re-insert so the one just played is newest, then drop the
    # oldest beyond the limit.
    past = dict(session.get(PAST_KEY) or {})
    past.pop(puzzle.day.isoformat(), None)
    past[puzzle.day.isoformat()] = guesses
    session[PAST_KEY] = dict(list(past.items())[-PAST_GAMES_KEPT:])


def public_state(puzzle, guesses):
    """
    Everything the page needs to draw the game, and nothing that gives away
    the answer early. The page redraws itself entirely from this after each
    guess, so the server is the only place the rules are applied.
    """
    answer = puzzle.answer
    over = game.is_over(guesses, answer)
    state = {
        "number": schedule.puzzle_number(puzzle),
        "length": len(answer),
        "max_guesses": game.max_guesses(answer),
        "topic": puzzle.topic,
        # Only the facts unlocked so far are sent.
        "facts": puzzle.facts()[:game.facts_unlocked(len(guesses), answer, over)],
        "fact_unlock_after": list(game.fact_unlock_after(answer)),
        "rows": [{"guess": g, "marks": game.score(g, answer)} for g in guesses],
        "over": over,
        "won": over and guesses[-1] == answer,
        "past": not _is_today(puzzle),
        "day_label": puzzle.day.strftime("%a %d %b %Y"),
    }
    if over:
        state["reveal"] = {
            "display": puzzle.display,
            "facts": puzzle.facts(),
            "sources": puzzle.source_list(),
        }
    return state


def _prev_label(puzzle, prev_number):
    """
    Wording for the previous-puzzle button. On today's page it says
    "Yesterday's puzzle" when that's literally true; a day with no puzzle
    in between (an empty queue) makes it "Previous puzzle" instead.
    """
    if prev_number is None:
        return None
    if _is_today(puzzle):
        previous = schedule.puzzle_by_number(prev_number)
        if previous is not None and previous.day == puzzle.day - timedelta(days=1):
            return "Yesterday's puzzle"
        return "Previous puzzle"
    return "Previous puzzle (#{:d})".format(prev_number)


def _render_game(puzzle):
    state = public_state(puzzle, _saved_guesses(puzzle)) if puzzle else None
    number = state["number"] if state else None
    prev_number = number - 1 if number and number > 1 else None
    return render_template(
        "footballe/play.html", state=state,
        guess_url=url_for("footballe.guess_past", number=number) if state and state["past"] else url_for("footballe.guess"),
        # Always today's page: the previous button is the only way into past games.
        share_url=url_for("footballe.play", _external=True),
        # The previous-puzzle button under the header: the only way into past puzzles.
        prev_number=prev_number,
        prev_label=_prev_label(puzzle, prev_number),
        visit_count=_record_static_visit("daily"),
    )


@footballe.route("/", methods=["GET"])
def play():
    return _render_game(schedule.puzzle_for(schedule.today()))


@footballe.route("/<int:number>", methods=["GET"])
def play_past(number):
    puzzle = schedule.puzzle_by_number(number)
    if puzzle is None:
        abort(404)
    if _is_today(puzzle):
        return redirect(url_for("footballe.play"))
    return _render_game(puzzle)


def _take_guess(puzzle):
    guesses = _saved_guesses(puzzle)
    if game.is_over(guesses, puzzle.answer):
        message = ("You've finished today's puzzle. A new one is up at midnight UTC." if _is_today(puzzle)
                   else "You've finished this puzzle.")
        return jsonify(error=message, state=public_state(puzzle, guesses)), 409

    payload = request.get_json(silent=True)
    raw = payload.get("guess") if isinstance(payload, dict) else None
    # Anything but text (a number, a list...) counts as an empty guess, which
    # check_guess refuses like any other wrong-length guess.
    attempt = game.normalise(raw if isinstance(raw, str) else "")
    error = game.check_guess(attempt, puzzle.answer)
    if error:
        # A guess that can't be played isn't counted.
        return jsonify(error=error, state=public_state(puzzle, guesses)), 400

    guesses.append(attempt)
    _save_guesses(puzzle, guesses)
    # Totals for the admin page, counting past-puzzle games too. Each is
    # counted once per game: the first valid guess starts it, and any guess
    # after the end is refused above.
    if len(guesses) == 1:
        stats.record_start(puzzle)
    if game.is_over(guesses, puzzle.answer):
        stats.record_finish(puzzle, won=guesses[-1] == puzzle.answer, guesses=len(guesses))
    return jsonify(state=public_state(puzzle, guesses))


@footballe.route("/guess", methods=["POST"])
def guess():
    puzzle = schedule.puzzle_for(schedule.today())
    if puzzle is None:
        return jsonify(error="There's no puzzle today. Check back tomorrow."), 404
    return _take_guess(puzzle)


@footballe.route("/<int:number>/guess", methods=["POST"])
def guess_past(number):
    puzzle = schedule.puzzle_by_number(number)
    if puzzle is None:
        return jsonify(error="That puzzle hasn't run yet."), 404
    return _take_guess(puzzle)


@footballe.route("/archive", methods=["GET"])
def archive():
    """
    Every puzzle that has already run, newest first, 10 to a page. Today's
    puzzle is left out until tomorrow so the archive can't spoil it.
    """
    page = request.args.get("page", 1, type=int)
    pagination = (FactPuzzle.query
                  .filter(FactPuzzle.approved.is_(True), FactPuzzle.day.isnot(None),
                          FactPuzzle.day < schedule.today())
                  .order_by(FactPuzzle.day.desc())
                  .paginate(page=page, per_page=ARCHIVE_PER_PAGE, error_out=False))
    # Puzzle numbers count up from the first day, so on a newest-first list
    # they count down from the total. Same numbers as schedule.puzzle_number().
    first = pagination.total - (pagination.page - 1) * ARCHIVE_PER_PAGE
    puzzles = [(first - i, puzzle) for i, puzzle in enumerate(pagination.items)]
    return render_template("footballe/archive.html", puzzles=puzzles, pagination=pagination)
