import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self, catalog=()):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        first_run = not self.path.exists()
        schema = Path(__file__).with_name("schema.sql")
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            if first_run:
                connection.executescript(schema.read_text(encoding="utf-8"))
                for name, sku, offers in catalog:
                    self._add_product(connection, name, sku, offers)
            else:
                connection.executescript(schema.read_text(encoding="utf-8"))
            connection.execute(
                "UPDATE runs SET status = 'aborted', finished_at = ? WHERE status = 'running'",
                (now(),),
            )

    @staticmethod
    def _add_product(connection, name, sku, offers):
        product_id = connection.execute(
            "INSERT INTO products (name, sku) VALUES (?, ?)", (name, sku)
        ).lastrowid
        connection.executemany(
            "INSERT INTO offers (product_id, store_key, url) VALUES (?, ?, ?)",
            ((product_id, key, url) for key, url in offers.items()),
        )
        return product_id

    def add_product(self, name, sku, offers):
        with self.connect() as connection:
            return self._add_product(connection, name, sku, offers)

    def add_offer(self, product_id, key, url):
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO offers (product_id, store_key, url) VALUES (?, ?, ?)",
                (product_id, key, url),
            )

    def products(self):
        with self.connect() as connection:
            return connection.execute(
                """
                WITH ranked_prices AS (
                    SELECT f.product_id, f.store_key, o.price, o.collected_at,
                           ROW_NUMBER() OVER (
                               PARTITION BY f.product_id ORDER BY o.price, o.id DESC
                           ) AS price_rank
                    FROM observations o
                    JOIN offers f ON f.id = o.offer_id
                    WHERE o.price IS NOT NULL
                )
                SELECT p.*, r.price, r.store_key, r.collected_at,
                       (SELECT COUNT(*) FROM offers WHERE product_id = p.id) AS offer_count
                FROM products p
                LEFT JOIN ranked_prices r ON r.product_id = p.id AND r.price_rank = 1
                ORDER BY p.id
                """
            ).fetchall()

    def product(self, product_id):
        with self.connect() as connection:
            return connection.execute(
                "SELECT * FROM products WHERE id = ?", (product_id,)
            ).fetchone()

    def offers(self, product_id):
        with self.connect() as connection:
            return connection.execute(
                """
                SELECT f.*, price.price, price.collected_at AS price_at,
                       latest.error, latest.collected_at AS checked_at
                FROM offers f
                LEFT JOIN observations price ON price.id = (
                    SELECT id FROM observations
                    WHERE offer_id = f.id AND price IS NOT NULL ORDER BY id DESC LIMIT 1
                )
                LEFT JOIN observations latest ON latest.id = (
                    SELECT id FROM observations WHERE offer_id = f.id ORDER BY id DESC LIMIT 1
                )
                WHERE f.product_id = ?
                ORDER BY price.price IS NULL, price.price, f.id
                """,
                (product_id,),
            ).fetchall()

    def collection_targets(self):
        with self.connect() as connection:
            return connection.execute(
                """
                SELECT f.*, p.sku FROM offers f
                JOIN products p ON p.id = f.product_id ORDER BY p.id, f.id
                """
            ).fetchall()

    def history(self, product_id, limit=30, offset=0):
        with self.connect() as connection:
            return connection.execute(
                """
                SELECT o.*, f.store_key
                FROM observations o
                JOIN offers f ON f.id = o.offer_id
                WHERE f.product_id = ?
                ORDER BY o.id DESC LIMIT ? OFFSET ?
                """,
                (product_id, limit, offset),
            ).fetchall()

    def runs(self, limit=20, offset=0):
        with self.connect() as connection:
            return connection.execute(
                """
                SELECT r.*, COUNT(o.price) AS successes, COUNT(o.error) AS failures
                FROM runs r LEFT JOIN observations o ON o.run_id = r.id
                GROUP BY r.id ORDER BY r.id DESC LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()

    def errors(self, run_id):
        with self.connect() as connection:
            return connection.execute(
                """
                SELECT o.*, p.name, f.store_key FROM observations o
                JOIN offers f ON f.id = o.offer_id
                JOIN products p ON p.id = f.product_id
                WHERE o.run_id = ? AND o.error IS NOT NULL ORDER BY o.id
                """,
                (run_id,),
            ).fetchall()

    def interval_minutes(self):
        with self.connect() as connection:
            return connection.execute(
                "SELECT interval_minutes FROM settings WHERE id = 1"
            ).fetchone()[0]

    def set_interval(self, minutes):
        with self.connect() as connection:
            connection.execute(
                "UPDATE settings SET interval_minutes = ? WHERE id = 1", (minutes,)
            )

    def start_run(self, trigger):
        with self.connect() as connection:
            return connection.execute(
                "INSERT INTO runs (trigger, started_at, status) VALUES (?, ?, 'running')",
                (trigger, now()),
            ).lastrowid

    def record(self, run_id, offer_id, *, price=None, error=None):
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO observations (run_id, offer_id, collected_at, price, error)
                VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, offer_id, now(), price, error),
            )

    def finish_run(self, run_id, status):
        with self.connect() as connection:
            connection.execute(
                "UPDATE runs SET finished_at = ?, status = ? WHERE id = ?",
                (now(), status, run_id),
            )
