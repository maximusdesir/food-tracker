-- Published dining-hall nutrition, imported from the user's browser. Reference data, not log
-- entries, so no soft delete. station is '' (never NULL) so the UNIQUE key works.
CREATE TABLE menu_items (
  id            INTEGER PRIMARY KEY,
  location      TEXT NOT NULL,
  menu_date     TEXT NOT NULL,
  meal          TEXT NOT NULL,
  station       TEXT NOT NULL DEFAULT '',
  name          TEXT NOT NULL,
  serving       TEXT,
  grams         REAL,
  kcal          REAL NOT NULL,
  protein_g     REAL NOT NULL,
  carbs_g       REAL NOT NULL,
  fat_g         REAL NOT NULL,
  fiber_g       REAL,
  sat_fat_g     REAL,
  sodium_mg     REAL,
  potassium_mg  REAL,
  calcium_mg    REAL,
  iron_mg       REAL,
  magnesium_mg  REAL,
  vitamin_d_mcg REAL,
  imported_at   TEXT NOT NULL,
  UNIQUE (location, menu_date, meal, station, name)
);

CREATE INDEX idx_menu_items_date ON menu_items(menu_date);
