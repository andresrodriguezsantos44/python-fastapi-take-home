-- Names are unqualified on purpose: tests apply this file to a throwaway schema.

-- Valid records, one per person. The loader validates first; these constraints are the last
-- line of defense. Decimals have no fixed scale, so Postgres never rounds a value silently.
create table coffee_records (
  id integer primary key check (id > 0),
  age smallint not null check (age between 18 and 110),
  gender text not null check (gender in ('Male', 'Female', 'Other')),
  country text not null check (country <> '' and country = btrim(country)),
  coffee_intake numeric not null check (coffee_intake between 0 and 20),
  caffeine_mg numeric not null check (caffeine_mg between 0 and 2000),
  sleep_hours numeric not null check (sleep_hours between 1 and 20),
  sleep_quality text not null check (sleep_quality in ('Poor', 'Fair', 'Good', 'Excellent')),
  bmi numeric not null check (bmi between 10 and 80),
  heart_rate smallint not null check (heart_rate between 25 and 200),
  stress_level text not null check (stress_level in ('Low', 'Medium', 'High')),
  physical_activity_hours numeric not null check (physical_activity_hours between 0 and 80),
  health_issues text not null check (health_issues in ('None', 'Mild', 'Moderate', 'Severe')),
  occupation text not null
    check (occupation in ('Office', 'Healthcare', 'Service', 'Student', 'Other')),
  smoking boolean not null,
  alcohol_consumption boolean not null,
  -- Where the values came from: SHA-256 of the file and physical line number (header is 1).
  source_hash text not null check (source_hash ~ '^[0-9a-f]{64}$'),
  source_line bigint not null check (source_line > 1)
);

-- Only these two made realistic filters faster on a million rows; NOTES.md has the numbers.
create index coffee_records_age_idx on coffee_records (age);
create index coffee_records_coffee_intake_idx on coffee_records (coffee_intake);

-- Everything that was not loaded as it arrived, so no data is ever lost:
--   corrected   loaded after a format fix
--   invalid     rejected by validation
--   duplicate   identical to another row of the same file
--   superseded  same ID as a later row of the same file, with different values
--   blank       empty line
--   replaced    values of a loaded record that another file later overwrote
create table ingest_audit (
  source_hash text not null check (source_hash ~ '^[0-9a-f]{64}$'),
  source_line bigint not null check (source_line > 1),
  event text not null check (
    event in ('corrected', 'invalid', 'duplicate', 'superseded', 'blank', 'replaced')
  ),
  reason text not null check (reason <> ''),
  -- Bytes, not text: a damaged line may not be valid UTF-8.
  raw_line bytea,
  previous_values jsonb,
  recorded_at timestamptz not null default now(),
  primary key (source_hash, source_line, event),
  check ((raw_line is null) = (event in ('blank', 'replaced'))),
  check ((previous_values is null) = (event <> 'replaced'))
);
