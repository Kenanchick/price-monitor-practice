CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    sku TEXT NOT NULL COLLATE NOCASE UNIQUE
);

CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    store_key TEXT NOT NULL,
    url TEXT NOT NULL,
    UNIQUE (product_id, store_key),
    UNIQUE (store_key, url)
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    trigger TEXT NOT NULL CHECK (trigger IN ('manual', 'schedule')),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'aborted'))
);

CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    offer_id INTEGER NOT NULL REFERENCES offers(id),
    collected_at TEXT NOT NULL,
    price INTEGER,
    error TEXT,
    CHECK (
        (price IS NOT NULL AND price > 0 AND error IS NULL)
        OR (price IS NULL AND error IS NOT NULL)
    ),
    UNIQUE (run_id, offer_id)
);

CREATE INDEX IF NOT EXISTS observations_offer_id ON observations (offer_id, id DESC);

CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    interval_minutes INTEGER NOT NULL CHECK (interval_minutes BETWEEN 0 AND 1440)
);

INSERT OR IGNORE INTO settings (id, interval_minutes) VALUES (1, 0);
