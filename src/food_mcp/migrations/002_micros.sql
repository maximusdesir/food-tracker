-- Optional portion weight and micronutrients. NULL means unknown; never defaulted.
ALTER TABLE meal_items ADD COLUMN grams REAL;
ALTER TABLE meal_items ADD COLUMN fiber_g REAL;
ALTER TABLE meal_items ADD COLUMN sat_fat_g REAL;
ALTER TABLE meal_items ADD COLUMN sodium_mg REAL;
ALTER TABLE meal_items ADD COLUMN potassium_mg REAL;
ALTER TABLE meal_items ADD COLUMN calcium_mg REAL;
ALTER TABLE meal_items ADD COLUMN iron_mg REAL;
ALTER TABLE meal_items ADD COLUMN magnesium_mg REAL;
ALTER TABLE meal_items ADD COLUMN vitamin_d_mcg REAL;

-- Micro targets are floors (get at least this much).
ALTER TABLE targets ADD COLUMN fiber_g REAL;
ALTER TABLE targets ADD COLUMN sodium_mg REAL;
ALTER TABLE targets ADD COLUMN potassium_mg REAL;
ALTER TABLE targets ADD COLUMN calcium_mg REAL;
ALTER TABLE targets ADD COLUMN iron_mg REAL;
ALTER TABLE targets ADD COLUMN magnesium_mg REAL;
ALTER TABLE targets ADD COLUMN vitamin_d_mcg REAL;
