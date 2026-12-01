CREATE TABLE meals (
  id            INTEGER PRIMARY KEY,
  request_id    TEXT UNIQUE,
  eaten_at      TEXT NOT NULL,
  meal_type     TEXT CHECK (meal_type IN ('breakfast','lunch','dinner','snack','shake')),
  source        TEXT CHECK (source IN ('photo','menu','manual','template')),
  confidence    TEXT CHECK (confidence IN ('low','medium','high')),
  notes         TEXT,
  created_at    TEXT NOT NULL DEFAULT (datetime('now')),
  deleted_at    TEXT
);

CREATE TABLE meal_items (
  id         INTEGER PRIMARY KEY,
  meal_id    INTEGER NOT NULL REFERENCES meals(id),
  name       TEXT NOT NULL,
  quantity   TEXT,
  kcal       REAL NOT NULL,
  protein_g  REAL NOT NULL,
  carbs_g    REAL NOT NULL,
  fat_g      REAL NOT NULL
);

CREATE TABLE water (
  id          INTEGER PRIMARY KEY,
  request_id  TEXT UNIQUE,
  logged_at   TEXT NOT NULL,
  fl_oz       REAL NOT NULL,
  deleted_at  TEXT
);

CREATE TABLE templates (
  id          INTEGER PRIMARY KEY,
  name        TEXT UNIQUE NOT NULL,
  items_json  TEXT NOT NULL,
  created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE targets (
  id             INTEGER PRIMARY KEY,
  effective_from TEXT NOT NULL,
  kcal           REAL NOT NULL,
  protein_g      REAL NOT NULL,
  carbs_g        REAL,
  fat_g          REAL,
  water_fl_oz    REAL
);

CREATE INDEX idx_meals_eaten_at ON meals(eaten_at);
CREATE INDEX idx_meal_items_meal_id ON meal_items(meal_id);
CREATE INDEX idx_water_logged_at ON water(logged_at);
CREATE INDEX idx_targets_effective_from ON targets(effective_from);
