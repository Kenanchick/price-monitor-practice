import re
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util import Retry


@dataclass(frozen=True)
class Shop:
    name: str
    host: str
    product_path: str
    product_selector: str
    heading_selector: str


SHOPS = {
    "santeh_mos": Shop(
        "Сантехника Москва", "santeh-mos.ru",
        r"/catalog/smesiteli-lemark/[a-z0-9-]+/?",
        '.catalog-element[itemtype$="/Product"]', ".catalog-element h1",
    ),
    "missaqua": Shop(
        "Missaqua", "www.missaqua.ru", r"/item/[a-z0-9_-]+\.html",
        '.product_div[itemtype$="/Product"]', ".product_div h1",
    ),
    "rusalia": Shop(
        "Русалия", "rusalia.ru", r"/product_[a-z0-9_-]+\.html",
        '.catalog_detail[itemtype$="/Product"]', "#pagetitle",
    ),
}


class PriceError(Exception):
    pass


def validate_url(key, url):
    shop = SHOPS.get(key)
    if not shop:
        raise PriceError("Выберите магазин из списка.")
    try:
        parts = urlsplit(url)
        bare_host = shop.host.removeprefix("www.")
        valid = (
            len(url) <= 500
            and not any(char.isspace() for char in url)
            and parts.scheme == "https"
            and parts.netloc.lower() in {bare_host, f"www.{bare_host}"}
            and re.fullmatch(shop.product_path, parts.path)
        )
    except ValueError:
        valid = False
    if not valid:
        raise PriceError("Вставьте HTTPS-ссылку на карточку выбранного магазина.")
    return urlunsplit(("https", shop.host, parts.path, "", ""))


def _value(tag):
    return tag.get("content", tag.get_text(" ", strip=True)) if tag else ""


def extract_price(html, key, sku):
    shop = SHOPS[key]
    soup = BeautifulSoup(html, "html.parser")
    product = soup.select_one(shop.product_selector)
    title = soup.select_one(shop.heading_selector)
    if not product or not title:
        raise PriceError("На странице нет карточки товара.")

    marked_sku = _value(product.select_one('[itemprop="sku"]'))
    name = title.get_text(" ", strip=True)
    sku_pattern = rf"(?<![A-Z0-9_-]){re.escape(sku)}(?![A-Z0-9_/-])"
    if marked_sku.upper() != sku.upper() and not re.search(sku_pattern, name, re.IGNORECASE):
        raise PriceError("Артикул на странице не совпадает с указанным.")

    offer = product.select_one('[itemtype$="/Offer"]')
    if not offer:
        raise PriceError("На странице нет предложения с ценой.")
    currency = _value(offer.select_one('[itemprop="priceCurrency"]')).upper()
    if currency not in {"RUB", "RUR"}:
        raise PriceError("На странице не указана цена в рублях.")

    raw_price = _value(offer.select_one('[itemprop="price"]'))
    raw_price = raw_price.replace("\xa0", "").replace("\u202f", "").replace(" ", "").replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,9}(\.[0-9]{1,2})?", raw_price):
        raise PriceError("Не удалось прочитать цену.")
    price = int(Decimal(raw_price) * 100)
    if price <= 0:
        raise PriceError("На странице указана нулевая цена.")
    return price


def fetch_price(key, url, sku):
    current = validate_url(key, url)
    try:
        with requests.Session() as session:
            retry = Retry(total=1, connect=1, read=0, status=0, other=1)
            session.mount("https://", HTTPAdapter(max_retries=retry))
            session.headers["User-Agent"] = "PriceMonitorPractice/1.0"
            for _ in range(4):
                with session.get(current, timeout=(8, 12), allow_redirects=False, stream=True) as response:
                    if response.is_redirect:
                        target = urljoin(current, response.headers["Location"])
                        try:
                            current = validate_url(key, target)
                        except PriceError as exc:
                            raise PriceError("Магазин перенаправил за пределы карточки товара.") from exc
                        continue
                    if response.status_code != 200:
                        raise PriceError(f"Магазин вернул HTTP {response.status_code}.")
                    body = bytearray()
                    for chunk in response.iter_content(chunk_size=65_536):
                        body.extend(chunk)
                        if len(body) > 4_000_000:
                            raise PriceError("Страница превышает допустимый размер.")
                    return extract_price(bytes(body), key, sku)
    except requests.Timeout as exc:
        raise PriceError("Магазин не ответил вовремя.") from exc
    except requests.RequestException as exc:
        raise PriceError("Не удалось получить страницу магазина.") from exc
    raise PriceError("Слишком много перенаправлений.")
