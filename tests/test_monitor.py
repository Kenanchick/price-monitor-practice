import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app
from catalog import STARTER_CATALOG
from collector import Collector
from db import Database
from shops import PriceError, extract_price, fetch_price, validate_url


class PricePagesTest(unittest.TestCase):
    def setUp(self):
        self.html = """
        <div class="catalog-element" itemtype="https://schema.org/Product">
          <h1>Lemark Plus Grace LM1506C</h1>
          <div itemtype="https://schema.org/Offer">
            <meta itemprop="priceCurrency" content="RUB">
            <meta itemprop="price" content="4672.50">
          </div>
        </div>
        """

    def test_price_in_kopecks(self):
        self.assertEqual(extract_price(self.html, "santeh_mos", "LM1506C"), 467250)

    def test_price_for_another_article_is_rejected(self):
        with self.assertRaisesRegex(PriceError, "Артикул"):
            extract_price(self.html.replace("LM1506C", "LM1506C-White"), "santeh_mos", "LM1506C")

    def test_other_currency_is_rejected(self):
        with self.assertRaisesRegex(PriceError, "рублях"):
            extract_price(self.html.replace("RUB", "USD"), "santeh_mos", "LM1506C")

    def test_bad_store_links_are_rejected(self):
        for url in (
            "https://santeh-mos.ru.example/catalog/smesiteli-lemark/product/",
            "https://santeh-mos.ru@localhost/catalog/smesiteli-lemark/product/",
            "https://santeh-mos.ru/catalog/smesiteli-lemark/",
            "http://santeh-mos.ru/catalog/smesiteli-lemark/product/",
        ):
            with self.subTest(url=url), self.assertRaises(PriceError):
                validate_url("santeh_mos", url)

    def test_redirect_to_external_host_is_rejected(self):
        url = STARTER_CATALOG[0][2]["santeh_mos"]
        with patch("shops.requests.Session") as session_type:
            session = session_type.return_value.__enter__.return_value
            response = session.get.return_value.__enter__.return_value
            response.is_redirect = True
            response.headers = {"Location": "https://example.com/product"}
            with self.assertRaisesRegex(PriceError, "перенаправил"):
                fetch_price("santeh_mos", url, "LM1506C")
            session.get.assert_called_once()


class DatabaseAndCollectorTest(unittest.TestCase):
    def test_later_higher_price_and_failure_keep_historical_minimum(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Database(Path(folder) / "prices.sqlite3")
            database.initialize(STARTER_CATALOG[:1])
            prices = iter((500000, 480000, 600000, 510000, 560000, PriceError("HTTP 503")))

            def fetch(key, url, sku):
                result = next(prices)
                if isinstance(result, PriceError):
                    raise result
                return result

            collector = Collector(database, fetch=fetch)
            targets = database.collection_targets()
            for trigger in ("manual", "schedule"):
                collector.lock.acquire()
                collector._collect(database.start_run(trigger), targets)

            product = database.products()[0]
            self.assertEqual((product["price"], product["store_key"]), (480000, "missaqua"))
            offers = {offer["store_key"]: offer for offer in database.offers(product["id"])}
            self.assertEqual(offers["missaqua"]["price"], 560000)
            self.assertEqual(offers["rusalia"]["price"], 600000)
            self.assertEqual(offers["rusalia"]["error"], "HTTP 503")
            manual, scheduled = reversed(database.runs())
            self.assertEqual((manual["successes"], manual["failures"]), (3, 0))
            self.assertEqual((scheduled["successes"], scheduled["failures"]), (2, 1))
            self.assertEqual(len(database.history(product["id"])), 6)

    def test_schedule_and_catalog_survive_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Database(Path(folder) / "prices.sqlite3")
            database.initialize(STARTER_CATALOG)
            database.set_interval(5)
            database.start_run("manual")

            another_db = Database(database.path)
            another_db.initialize(STARTER_CATALOG)
            self.assertEqual(another_db.interval_minutes(), 5)
            self.assertEqual(len(another_db.collection_targets()), 9)
            self.assertEqual(another_db.runs()[0]["status"], "aborted")


class WebFormTest(unittest.TestCase):
    def test_create_product_from_web_form(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(folder, seed=False)
            try:
                client = app.test_client()
                client.get("/products/new")
                with client.session_transaction() as state:
                    token = state["csrf"]
                response = client.post("/products/new", data={
                    "csrf": token, "name": "Lemark Plus Grace", "sku": "lm1506c",
                    "santeh_mos": STARTER_CATALOG[0][2]["santeh_mos"],
                }, follow_redirects=True)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"LM1506C", response.data)
                self.assertEqual(len(app.extensions["price_database"].collection_targets()), 1)
            finally:
                for handler in app.extensions["price_collector"].logger.handlers:
                    handler.close()


if __name__ == "__main__":
    unittest.main()
