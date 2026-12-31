CREATE TABLE checks (
  key TEXT PRIMARY KEY NOT NULL,
  delivery TEXT UNIQUE NOT NULL,
  deployment INTEGER UNIQUE NOT NULL,
  run INTEGER NOT NULL,
  environment TEXT NOT NULL,
  sha TEXT NOT NULL,
  version TEXT NOT NULL,
  received INTEGER NOT NULL,
  expires INTEGER NOT NULL,
  invalid INTEGER NOT NULL,
  state TEXT NOT NULL DEFAULT 'queued',
  lease INTEGER NOT NULL DEFAULT 0,
  tries INTEGER NOT NULL DEFAULT 0,
  decision TEXT,
  reason TEXT,
  updated INTEGER NOT NULL,
  UNIQUE(run, environment)
);
