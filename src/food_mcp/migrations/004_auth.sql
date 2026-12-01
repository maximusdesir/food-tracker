-- OAuth and dashboard sign-in state. Every secret column holds a SHA-256 hex hash, never the
-- raw value. Expiry columns are Unix epoch seconds.

CREATE TABLE oauth_clients (
  client_id    TEXT PRIMARY KEY,
  info_json    TEXT NOT NULL,
  created_at   TEXT NOT NULL
);

-- A login started at /authorize or /dash, waiting for Google to call back.
CREATE TABLE auth_pending (
  state_hash   TEXT PRIMARY KEY,
  kind         TEXT NOT NULL CHECK (kind IN ('mcp', 'dashboard')),
  params_json  TEXT NOT NULL,
  expires_at   INTEGER NOT NULL
);

CREATE TABLE oauth_codes (
  code_hash    TEXT PRIMARY KEY,
  client_id    TEXT NOT NULL,
  params_json  TEXT NOT NULL,
  expires_at   INTEGER NOT NULL
);

CREATE TABLE oauth_tokens (
  token_hash   TEXT PRIMARY KEY,
  kind         TEXT NOT NULL CHECK (kind IN ('access', 'refresh')),
  family       TEXT NOT NULL,         -- one grant: revoking it revokes access + refresh together
  client_id    TEXT NOT NULL,
  scopes       TEXT NOT NULL,         -- space-separated
  resource     TEXT,
  subject      TEXT NOT NULL,
  expires_at   INTEGER NOT NULL,
  revoked_at   TEXT
);
CREATE INDEX idx_oauth_tokens_family ON oauth_tokens(family);

CREATE TABLE sessions (
  token_hash   TEXT PRIMARY KEY,
  subject      TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  expires_at   INTEGER NOT NULL
);
