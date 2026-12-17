import logging
from threading import Lock, Thread

from apscheduler.schedulers.background import BackgroundScheduler

from shops import PriceError, fetch_price


class Collector:
    def __init__(self, database, logger=None, fetch=fetch_price):
        self.database = database
        self.logger = logger or logging.getLogger(__name__)
        self.fetch = fetch
        self.lock = Lock()
        self.scheduler = BackgroundScheduler(timezone="UTC")

    def start_timer(self):
        self.set_schedule(self.database.interval_minutes())
        self.scheduler.start()

    def set_schedule(self, minutes):
        if minutes:
            self.scheduler.add_job(
                self.launch, "interval", minutes=minutes, args=("schedule",),
                id="collection", replace_existing=True, coalesce=True,
            )
        elif self.scheduler.get_job("collection"):
            self.scheduler.remove_job("collection")

    def launch(self, trigger):
        if not self.lock.acquire(blocking=False):
            return False
        try:
            targets = self.database.collection_targets()
            if not targets:
                self.lock.release()
                return False
            run_id = self.database.start_run(trigger)
            worker = Thread(target=self._collect, args=(run_id, targets))
            try:
                worker.start()
            except RuntimeError:
                self.database.finish_run(run_id, "aborted")
                raise
        except Exception:
            self.lock.release()
            raise
        return True

    def _collect(self, run_id, targets):
        self.logger.info("Запуск %s, карточек для проверки: %s", run_id, len(targets))
        status = "aborted"
        successes = 0
        failures = 0
        try:
            for offer in targets:
                try:
                    price = self.fetch(offer["store_key"], offer["url"], offer["sku"])
                except PriceError as exc:
                    self.database.record(run_id, offer["id"], error=str(exc))
                    failures += 1
                    self.logger.warning(
                        "Запуск %s | %s | %s | %s", run_id, offer["sku"], offer["store_key"], exc
                    )
                else:
                    self.database.record(run_id, offer["id"], price=price)
                    successes += 1
                    self.logger.info(
                        "Запуск %s | %s | %s | %s коп.", run_id, offer["sku"], offer["store_key"], price
                    )
            status = "completed"
        except Exception:
            self.logger.exception("Сбой запуска %s", run_id)
        finally:
            try:
                self.database.finish_run(run_id, status)
                self.logger.info(
                    "Запуск %s | %s | цен: %s | ошибок: %s", run_id, status, successes, failures
                )
            finally:
                self.lock.release()
