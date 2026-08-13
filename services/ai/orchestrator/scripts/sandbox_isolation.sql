-- Database-enforced isolation for the generated-SQL sandbox.
--
-- Must be run by a SUPERUSER. It is deliberately NOT an Alembic migration: it creates a role and
-- alters function privileges, neither of which `hiva_orchestrator_app` may do, and a migration
-- that cannot run is worse than a script that says so.
--
-- The application refuses to execute sandbox queries unless this has been applied
-- (`dataset_sandbox.isolation_status`), so shipping the sandbox without its isolation fails
-- closed rather than silently running unprotected.
--
-- Idempotent: safe to re-run.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hiva_sandbox') THEN
        CREATE ROLE hiva_sandbox NOLOGIN;
    END IF;
END
$$;

-- The sandbox role may read exactly one table and nothing else. Every other table in the
-- database — phi_token_vault, workspaces, conversations, artifacts — is denied by absence of
-- grant, not by a blocklist in application code.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM hiva_sandbox;
GRANT SELECT ON public.structured_dataset_rows TO hiva_sandbox;

-- The app role must be able to assume it.
GRANT hiva_sandbox TO hiva_orchestrator_app;

ALTER TABLE public.structured_dataset_rows ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS app_full ON public.structured_dataset_rows;
CREATE POLICY app_full ON public.structured_dataset_rows
    TO hiva_orchestrator_app, hiva USING (true);

-- Rows of ONE dataset, named by a session variable the application sets before dropping into the
-- sandbox role. With no variable set the policy matches nothing, so the failure mode is an empty
-- result rather than the whole table.
DROP POLICY IF EXISTS sandbox_one_dataset ON public.structured_dataset_rows;
CREATE POLICY sandbox_one_dataset ON public.structured_dataset_rows FOR SELECT
    TO hiva_sandbox
    USING (dataset_id::text = current_setting('hiva.sandbox_dataset_id', true));

-- Without this the policy above is self-defeating: `SELECT ... WHERE set_config(
-- 'hiva.sandbox_dataset_id', '<another dataset>', true) IS NOT NULL` rewrites the scope mid-scan
-- and returns the whole table. Proven live, 2026-08-13 — it leaked 151,244 rows of another
-- dataset. It is a function call, so no keyword blocklist in application code would catch it.
REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean)
    TO hiva_orchestrator_app, hiva;

-- The whole table-reading FUNCTION surface. These take a table name or a query as *data*, so they
-- contain no FROM clause for a parser to inspect and their argument can be assembled with `||` to
-- defeat any name matching. An independent adversarial review (2026-08-13) used
-- `query_to_xml('SEL'||'ECT ... FR'||'OM public.structured_dataset'||'_rows ...')` to enumerate
-- every dataset in the database and read another tenant's raw PHI. Revoking EXECUTE is the only
-- durable answer: the function surface is open-ended and application-side pattern matching cannot
-- close it.
DO $revoke$
DECLARE fn text;
BEGIN
    FOR fn IN
        SELECT format('%s(%s)', p.proname, pg_get_function_identity_arguments(p.oid))
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'pg_catalog'
          AND (p.proname LIKE '%_to_xml%' OR p.proname LIKE '%_to_xmlschema')
    LOOP
        EXECUTE format('REVOKE EXECUTE ON FUNCTION pg_catalog.%s FROM PUBLIC', fn);
        EXECUTE format('GRANT EXECUTE ON FUNCTION pg_catalog.%s TO hiva_orchestrator_app, hiva', fn);
    END LOOP;
END
$revoke$;

-- Query cancellation and backend inspection: a sandbox query has no business reaching other
-- sessions.
REVOKE EXECUTE ON FUNCTION pg_catalog.pg_cancel_backend(integer) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION pg_catalog.pg_terminate_backend(integer, bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pg_catalog.pg_cancel_backend(integer) TO hiva_orchestrator_app, hiva;
GRANT EXECUTE ON FUNCTION pg_catalog.pg_terminate_backend(integer, bigint) TO hiva_orchestrator_app, hiva;

-- RECOMMENDED, not applied automatically: bounds temp-file spill for every connection the
-- application makes. Superuser-only and connection-wide, so it is a deliberate operator decision
-- rather than something the sandbox sets per statement (attempting that aborts the transaction).
--   ALTER ROLE hiva_orchestrator_app SET temp_file_limit = '512MB';
