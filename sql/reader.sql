-- The read-only ClickHouse account for the API. Run it as a user that may manage access. It gets
-- the SHA-256 of the password, never the password. docs/api.md has the steps:
--
--   hf --param_password_sha256="$hash" < sql/reader.sql        (hf: see docs/external.md)
--
-- Running it again sets the password and the limits; the account keeps working meanwhile.
-- It needs heavyflow.flows_classified.
SELECT throwIf(NOT match({password_sha256:String}, '^[0-9a-f]{64}$') OR {password_sha256:String} = lower(hex(SHA256(''))),
    'password_sha256 must be the SHA-256 of a password that is not empty') FORMAT Null;

-- readonly = 2 refuses every write and lets the API send its own, stricter limits with each
-- query. It cannot be switched off from inside a session. MAX is what no query can exceed.
CREATE SETTINGS PROFILE IF NOT EXISTS heavyflow_reader;
ALTER SETTINGS PROFILE heavyflow_reader SETTINGS
    readonly = 2,
    max_execution_time = 15 MIN 1 MAX 60,
    max_memory_usage = 800000000 MIN 1 MAX 1500000000,
    max_result_rows = 20000 MIN 1 MAX 100000,
    max_result_bytes = 32000000 MIN 1 MAX 200000000,
    result_overflow_mode = 'throw' CONST,
    timeout_overflow_mode = 'throw' CONST,
    max_threads = 2 MIN 1 MAX 2,
    max_concurrent_queries_for_user = 8 CONST;

CREATE USER IF NOT EXISTS heavyflow_reader IDENTIFIED WITH sha256_hash BY {password_sha256:String};
ALTER USER heavyflow_reader IDENTIFIED WITH sha256_hash BY {password_sha256:String} SETTINGS PROFILE 'heavyflow_reader';

GRANT SELECT ON heavyflow.endpoint_hourly TO heavyflow_reader;
GRANT SELECT ON heavyflow.zone_hourly TO heavyflow_reader;
GRANT SELECT ON heavyflow.exporter_hourly TO heavyflow_reader;
GRANT SELECT ON heavyflow.flows_counted TO heavyflow_reader;
GRANT SELECT ON heavyflow.flows_classified TO heavyflow_reader;
-- The view reads this table with the caller's rights.
GRANT SELECT ON default.flows TO heavyflow_reader;
-- Provider names, from Akvorado's dictionary. This looks up one AS number at a time; SELECT is
-- not needed and not given. It may be granted before the dictionary exists.
GRANT dictGet ON default.asns TO heavyflow_reader;
