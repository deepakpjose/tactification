
from __future__ import print_function
import os.path
from random import sample
import requests
import threading
import logging
from queue import Queue
from urllib.parse import urlparse
from timeit import default_timer as timer
from concurrent import futures
from flask import render_template, url_for, send_from_directory, request, make_response, session, redirect, jsonify, Markup
from flask import send_from_directory
from app import app, db, tags as tag_cache
from app.models import Post, PostType, Trivia, PageVisit, Club, YoutubeFollowerStat, League, format_year_month
from . import main

mail_req_q = Queue()
mailbox_mails = list()


def _record_static_visit(page):
    visit = PageVisit.query.get(page)
    if visit is None:
        visit = PageVisit(page=page, count=1)
        db.session.add(visit)
    else:
        visit.count += 1
    db.session.commit()
    return visit.count

@main.route("/", methods=["GET", "POST"])
def index():
    app.logger.info('Hello tactification.com')
    visit_count = _record_static_visit("index")
    page = request.args.get('page', 1, type=int)
    pagination = Post.query.order_by(Post.timestamp.desc()) \
        .filter_by(post_type=PostType.POSTER) \
        .paginate(page=page, per_page=10, error_out=False)
    posts = pagination.items

    if not posts:
        return render_template("error.html", "Posters not present")

    trivias = (
        Trivia.query.order_by(Trivia.date.desc())
        .filter_by(post_type=PostType.TRIVIA)
        .limit(6)
        .all()
    )

    return render_template("index.html", posts=posts, pagination=pagination, trivias=trivias, visit_count=visit_count)

@main.route("/socialmedia", methods=["GET"])
def socialmedia():
    app.logger.info('Hello tactification.com/socialmedia')
    visit_count = _record_static_visit("socialmedia")

    months = (
        db.session.query(YoutubeFollowerStat.year, YoutubeFollowerStat.month)
        .distinct()
        .order_by(YoutubeFollowerStat.year.asc(), YoutubeFollowerStat.month.asc())
        .all()
    )
    month_labels = [format_year_month(year, month) for year, month in months]

    clubs_by_league = {league: [] for league in League.ORDER}

    if months:
        clubs = Club.query.order_by(Club.league, Club.name).all()
        stats = YoutubeFollowerStat.query.filter(
            YoutubeFollowerStat.club_id.in_([club.id for club in clubs])
        ).all()

        counts_by_club = {}
        for stat in stats:
            counts_by_club.setdefault(stat.club_id, {})[(stat.year, stat.month)] = stat.subscriber_count

        for club in clubs:
            counts = counts_by_club.get(club.id, {})
            row = [counts.get(ym) for ym in months]
            clubs_by_league.setdefault(club.league, []).append((club, row))

        def latest_count(row):
            for value in reversed(row):
                if value is not None:
                    return value
            return -1

        for league in clubs_by_league:
            clubs_by_league[league].sort(key=lambda pair: latest_count(pair[1]), reverse=True)

    return render_template(
        "socialmedia.html",
        league_labels=League.LABELS,
        league_order=League.ORDER,
        clubs_by_league=clubs_by_league,
        month_labels=month_labels,
        visit_count=visit_count,
    )

@main.route("/aboutme", methods=["GET"])
def aboutme():
    visit_count = _record_static_visit("aboutme")
    return render_template("about.html", visit_count=visit_count)

@main.route("/postindex", methods=["GET"])
def postindex():
    app.logger.info('Hello tactification.com/post')
    visit_count = _record_static_visit("postindex")
    posts = (
        Post.query.order_by(Post.timestamp.desc())
        .filter_by(post_type=PostType.POSTER)
        .all()
    )

    return render_template("postarchive.html", posts=posts, visit_count=visit_count)

@main.route("/triviasindex", methods=["GET"])
def triviasindex():
    app.logger.info('Hello tactification.com/trivias')
    visit_count = _record_static_visit("triviasindex")
    trivias = (
        Trivia.query.order_by(Trivia.date.desc())
        .filter_by(post_type=PostType.TRIVIA)
        .all()
    )

    return render_template("triviaarchive.html", posts=trivias, visit_count=visit_count)

@main.route("/post/<int:id>/<string:header>", methods=["GET", "POST"])
def post(id, header):
    if id < 0:
        return render_template("error.html", "Post not present")

    page = Post.query.get_or_404(id)
    if page is None:
        return render_template("error.html", "Post {:s} not present".format(id))

    related_ids = tag_cache.get_related_ids(page, 'post', limit=3)
    if len(related_ids) < 3:
        all_post_ids = [r[0] for r in db.session.query(Post.id).filter_by(post_type=PostType.POSTER).all()]
        exclude = set(related_ids) | {page.id}
        fill_candidates = [i for i in all_post_ids if i not in exclude]
        fill_count = 3 - len(related_ids)
        related_ids += sample(fill_candidates, min(fill_count, len(fill_candidates)))

    related_posts = Post.query.filter(Post.id.in_(related_ids)).all()
    order = {id_: idx for idx, id_ in enumerate(related_ids)}
    related_posts.sort(key=lambda p: order[p.id])

    page.visit_count += 1
    db.session.commit()

    #Making body markup safe using Markup class from flask.
    markup = Markup(page.body)
    return render_template("post.html", post=page, markup=markup, random_posts=related_posts)

@main.route("/trivia/<int:id>/<string:header>", methods=["GET", "POST"])
def trivia(id, header):
    if id < 0:
        return render_template("error.html", "Trivia not present")

    trivia_item = Trivia.query.get_or_404(id)
    if trivia_item is None:
        return render_template("error.html", "Trivia {:s} not present".format(id))

    # Making body markup safe using Markup class from flask.
    markup = Markup(trivia_item.body)

    related_ids = tag_cache.get_related_ids(trivia_item, 'trivia', limit=5)
    if len(related_ids) < 5:
        all_trivia_ids = [r[0] for r in db.session.query(Trivia.id).filter_by(post_type=PostType.TRIVIA).all()]
        exclude = set(related_ids) | {trivia_item.id}
        fill_candidates = [i for i in all_trivia_ids if i not in exclude]
        fill_count = 5 - len(related_ids)
        related_ids += sample(fill_candidates, min(fill_count, len(fill_candidates)))

    related_trivias = Trivia.query.filter(Trivia.id.in_(related_ids)).all()
    order = {id_: idx for idx, id_ in enumerate(related_ids)}
    related_trivias.sort(key=lambda t: order[t.id])

    trivia_item.visit_count += 1
    db.session.commit()

    return render_template("trivia.html", post=trivia_item,
                           markup=markup, random_posts=related_trivias)
    
@main.route("/download_file/<int:id>/<filename>", methods=["GET"])
def download_file(id, filename):
    directory = "{:s}".format(app.config["UPLOAD_FOLDER"])
    logging.info('path: {:s} filename: {:s}'.format(directory, filename))
    return send_from_directory(directory, filename)


@main.route("/sitemap")
@main.route("/sitemap/")
@main.route("/sitemap.xml")
def sitemap():
    """
    Route to dynamically generate a sitemap of your website/application.
    lastmod and priority tags omitted on static pages.
    lastmod included on dynamic content such as blog posts.
    """
    host_components = urlparse(request.host_url)
    host_base = host_components.scheme + "://" + host_components.netloc

    static_url_list = {"home": "main.index", "footballe": "footballe.play", "footballe_archive": "footballe.archive"}
    # Static routes with static content
    static_urls = list()
    for key, value in static_url_list.items():
        print("rule:", key, value)
        url = {"loc": "{}/{}".format(host_base, url_for(value))}
        static_urls.append(url)

    # Dynamic routes with dynamic content
    dynamic_urls = list()
    blog_posts = Post.query.all()
    for post in blog_posts:
        url_ext = url_for("main.post", id=post.id, header=post.header)

        url = {
            "loc": "{}/{}".format(host_base, url_ext),
            "lastmod": post.timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        dynamic_urls.append(url)

    xml_sitemap = render_template(
        "sitemap.xml",
        static_urls=static_urls,
        dynamic_urls=dynamic_urls,
        host_base=host_base,
    )
    response = make_response(xml_sitemap)
    response.headers["Content-Type"] = "application/xml"

    return response

@main.route("/tag/<string:tag>")
def tag(tag):
    tag = tag.lower()
    posts = tag_cache.get_posts_for_tag(tag)
    trivias = tag_cache.get_trivias_for_tag(tag)
    return render_template("tagpage.html", tag=tag, posts=posts, trivias=trivias)


@main.route("/tags/more")
def tags_more():
    remaining = [{'tag': t, 'count': c} for t, c in tag_cache.get_all_tags()[20:]]
    return jsonify(remaining)


@app.route('/robots.txt')
def robots():
    return send_from_directory(
        os.path.join(app.root_path, 'static'),
        'robots.txt',
        mimetype='text/plain')
