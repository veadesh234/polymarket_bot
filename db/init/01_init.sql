-- Runs once on first container start (docker-entrypoint-initdb.d).
-- Enables TimescaleDB for the application database. Table creation and
-- hypertable promotion are handled by `python -m app.main init-db`.
CREATE EXTENSION IF NOT EXISTS timescaledb;
