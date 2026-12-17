import atexit
import hmac
import logging
import os
import re
import sqlite3
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from secrets import token_urlsafe
from zoneinfo import ZoneInfo

from flask import Flask, abort, flash, redirect, render_template, request, session, url_for

from catalog import STARTER_CATALOG
from collector import Collector
from db import Database
from shops import SHOPS, PriceError, validate_url


LOCAL_TIME = ZoneInfo("Asia/Yekaterinburg")
PAGE_SIZE = 25


def format_datetime(value):
    if not value:
        return "—"
    return datetime.fromisoformat(value).astimezone(LOCAL_TIME).strftime("%d.%m.%Y %H:%M:%S")


def format_price(kopecks):
    if kopecks is None:
        return "—"
    rubles, cents = divmod(kopecks, 100)
    return f"{rubles:,}".replace(",", " ") + f",{cents:02d} ₽"


def create_app(data_dir=None, *, start_scheduler=False, seed=True):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.urandom(32),
        MAX_CONTENT_LENGTH=64_000,
        TRUSTED_HOSTS=["127.0.0.1", "localhost"],
    )
    path = Path(data_dir or os.environ.get("PRICE_MONITOR_DATA") or app.instance_path)
    database = Database(path / "prices.sqlite3")
    database.initialize(STARTER_CATALOG if seed else ())

    logger = logging.Logger("collector")
    file_handler = RotatingFileHandler(
        path / "collector.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8"
    )
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(file_handler)

    collector = Collector(database, logger)
    app.extensions.update(price_database=database, price_collector=collector)
    if start_scheduler:
        collector.start_timer()
        atexit.register(collector.scheduler.shutdown)

    app.jinja_env.filters.update(moment=format_datetime, money=format_price)

    def form_token():
        if "csrf" not in session:
            session["csrf"] = token_urlsafe()
        return session["csrf"]

    app.jinja_env.globals.update(form_token=form_token, shops=SHOPS)

    @app.before_request
    def validate_form_token():
        if request.method == "POST":
            expected = session.get("csrf")
            supplied = request.form.get("csrf", "")
            if not expected or not hmac.compare_digest(expected.encode(), supplied.encode()):
                abort(400, "Обновите страницу и отправьте форму ещё раз.")

    @app.get("/")
    def index():
        recent = database.runs(limit=1)
        return render_template(
            "index.html", products=database.products(), latest=recent[0] if recent else None
        )

    @app.route("/products/new", methods=["GET", "POST"])
    def new_product():
        if request.method == "GET":
            return render_template("product_new.html")

        name = request.form.get("name", "").strip()
        sku = request.form.get("sku", "").strip().upper()
        offers = {}
        try:
            if not name or len(name) > 120 or not re.fullmatch(r"[A-Z0-9][A-Z0-9._/-]{0,39}", sku):
                raise ValueError("Укажите название и артикул из карточки товара.")
            for key, shop in SHOPS.items():
                url = request.form.get(key, "").strip()
                if url:
                    try:
                        offers[key] = validate_url(key, url)
                    except PriceError as exc:
                        raise ValueError(f"{shop.name}. {exc}") from exc
            if not offers:
                raise ValueError("Укажите ссылку хотя бы на один магазин.")
            product_id = database.add_product(name, sku, offers)
        except (ValueError, sqlite3.IntegrityError) as exc:
            message = str(exc) if isinstance(exc, ValueError) else "Товар с этим артикулом или ссылкой уже есть."
            flash(message, "error")
            return render_template("product_new.html"), 400

        flash("Товар добавлен.")
        return redirect(url_for("product", product_id=product_id), code=303)

    @app.get("/products/<int:product_id>")
    def product(product_id):
        item = database.product(product_id)
        if not item:
            abort(404)
        offers = database.offers(product_id)
        used_shops = {row["store_key"] for row in offers}
        remaining = {key: shop for key, shop in SHOPS.items() if key not in used_shops}
        page = max(1, min(1_000_000_000, request.args.get("page", 1, type=int)))
        history = database.history(item["id"], PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)
        return render_template(
            "product.html", item=item, offers=offers, remaining=remaining,
            history=history[:PAGE_SIZE], has_next=len(history) > PAGE_SIZE, page=page,
        )

    @app.post("/products/<int:product_id>/offers")
    def add_offer(product_id):
        if not database.product(product_id):
            abort(404)
        key = request.form.get("store", "")
        try:
            url = validate_url(key, request.form.get("url", "").strip())
            database.add_offer(product_id, key, url)
        except PriceError as exc:
            flash(str(exc), "error")
        except sqlite3.IntegrityError:
            flash("Этот магазин или ссылка уже добавлены.", "error")
        else:
            flash("Ссылка добавлена.")
        return redirect(url_for("product", product_id=product_id), code=303)

    @app.post("/collect")
    def collect():
        if collector.launch("manual"):
            flash("Сбор цен запущен.")
        else:
            flash("Другой сбор уже выполняется или в каталоге пока нет ссылок.", "error")
        return redirect(url_for("index"), code=303)

    @app.route("/schedule", methods=["GET", "POST"])
    def schedule():
        if request.method == "POST":
            minutes = request.form.get("interval", type=int)
            if minutes is None or not 0 <= minutes <= 1440:
                flash("Введите число от 0 до 1440.", "error")
                return render_template("schedule.html", interval=database.interval_minutes()), 400
            database.set_interval(minutes)
            collector.set_schedule(minutes)
            flash("Расписание сохранено." if minutes else "Автоматический сбор отключён.")
            return redirect(url_for("schedule"), code=303)
        return render_template("schedule.html", interval=database.interval_minutes())

    @app.get("/runs")
    def runs():
        page = max(1, min(1_000_000_000, request.args.get("page", 1, type=int)))
        rows = database.runs(PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)
        errors = {row["id"]: database.errors(row["id"]) for row in rows[:PAGE_SIZE] if row["failures"]}
        return render_template(
            "runs.html", rows=rows[:PAGE_SIZE], errors=errors,
            has_next=len(rows) > PAGE_SIZE, page=page,
        )

    return app


if __name__ == "__main__":
    create_app(start_scheduler=True).run(host="127.0.0.1", port=8001)
