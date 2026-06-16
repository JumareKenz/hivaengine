-- =============================================================================
-- HIVA Usage Analytics Report  (READ-ONLY)
-- =============================================================================
-- Answers "who is using it, what are they asking, how are they using it" for:
--   * Port 8400  Chatbot Platform   -> database: chatbot_platform
--   * Port 8001  Admin Chat (data)  -> database: hiva_db  (table query_audit_log)
--
-- DEPLOYMENT NOTE (verified 2026-05-31): production runs as NATIVE uvicorn
-- processes (venvs), NOT Docker. The database is a native PostgreSQL 16 on
-- localhost:5432.  DO NOT `docker-compose up` — it clashes on every port and
-- points at a stale/empty volume with different credentials.
--
-- HOW TO RUN
--   8400 section:  PGPASSWORD=hiva_secret psql -h 127.0.0.1 -U hiva \
--                    -d chatbot_platform -f scripts/usage_analytics_report.sql
--   8001 section:  run the marked block separately against -d hiva_db
--
-- All statements are SELECT-only. Adjust the interval in the \set below.
-- =============================================================================

\set window_days 90

-- #############################################################################
-- ##  SERVICE 8400 — CHATBOT PLATFORM   (run against -d chatbot_platform)    ##
-- #############################################################################

\echo '=== 8400.1  WHO + HOW MUCH: per chatbot, whole history ==='
SELECT cb.name                                             AS chatbot,
       o.name                                              AS org,
       count(DISTINCT c.id)                                AS conversations,
       count(DISTINCT c.external_user_id)                  AS unique_users,
       sum(c.message_count)                                AS turns_counter,
       min(c.created_at)::date                             AS first_seen,
       max(c.created_at)::date                             AS last_seen
FROM chatbots cb
JOIN organizations o ON o.id = cb.organization_id
LEFT JOIN conversations c ON c.chatbot_id = cb.id
GROUP BY cb.name, o.name
ORDER BY conversations DESC NULLS LAST;

\echo '=== 8400.2  HOW: channel mix ==='
SELECT coalesce(channel,'(unknown)') AS channel,
       count(*)                      AS conversations,
       round(100.0*count(*)/sum(count(*)) OVER (),1) AS pct
FROM conversations
GROUP BY channel ORDER BY conversations DESC;

\echo '=== 8400.3  HOW: engagement depth (turns per conversation) ==='
SELECT message_count AS turns, count(*) AS conversations
FROM conversations GROUP BY message_count ORDER BY message_count;

\echo '=== 8400.4  WHEN: monthly activity ==='
SELECT to_char(created_at,'YYYY-MM') AS month, count(*) AS conversations
FROM conversations GROUP BY 1 ORDER BY 1;

\echo '=== 8400.5  WHAT: top questions verbatim (needs message rows) ==='
SELECT lower(trim(m.content)) AS question, count(*) AS asked
FROM messages m
WHERE m.role='user' AND length(m.content) > 3
  AND m.created_at >= now() - (:window_days || ' days')::interval
GROUP BY lower(trim(m.content))
ORDER BY asked DESC LIMIT 50;

\echo '=== 8400.6  QUALITY: answer grounding / confidence distribution ==='
SELECT coalesce(confidence_level,'(none)') AS confidence,
       count(*) AS answers
FROM messages
WHERE role='assistant'
GROUP BY confidence_level ORDER BY answers DESC;

\echo '=== 8400.7  KNOWLEDGE GAPS: lowest-confidence user questions ==='
SELECT left(m.content,120) AS question, m.confidence_level, m.confidence_score
FROM messages m
WHERE m.role='assistant' AND m.confidence_level IN ('LOW','NONE')
ORDER BY m.created_at DESC LIMIT 50;

-- *** DATA-INTEGRITY CHECK — exposes the persistence gap ***
\echo '=== 8400.8  INTEGRITY: counter vs actual stored messages ==='
SELECT (SELECT sum(message_count) FROM conversations)        AS counter_says_msgs,
       (SELECT count(*)            FROM messages)            AS actually_stored,
       (SELECT count(DISTINCT conversation_id) FROM messages) AS convs_with_stored_msgs,
       (SELECT count(*) FROM conversations)                  AS total_convs;


-- #############################################################################
-- ##  SERVICE 8001 — ADMIN CHAT / CHAT-WITH-DATA  (run against -d hiva_db)   ##
-- ##  Run this block separately:  psql ... -d hiva_db                        ##
-- #############################################################################
--
-- \echo '=== 8001.1  WHO + HOW MUCH: queries per org ==='
-- SELECT org_id,
--        count(*)                              AS queries,
--        count(DISTINCT user_id)               AS users,
--        count(*) FILTER (WHERE was_blocked)   AS blocked,
--        round(avg(execution_ms))              AS avg_ms,
--        max(created_at)::date                 AS last_active
-- FROM public.query_audit_log
-- GROUP BY org_id ORDER BY queries DESC;
--
-- \echo '=== 8001.2  WHAT: every natural-language query asked ==='
-- SELECT created_at::date AS d, org_id,
--        nl_query,
--        row_count_returned AS rows,
--        was_blocked, block_reason
-- FROM public.query_audit_log
-- ORDER BY created_at DESC;
--
-- \echo '=== 8001.3  HOW: success vs blocked, empty results ==='
-- SELECT count(*)                                        AS total,
--        count(*) FILTER (WHERE was_blocked)            AS blocked,
--        count(*) FILTER (WHERE row_count_returned = 0) AS zero_row,
--        round(avg(execution_ms))                       AS avg_ms,
--        percentile_cont(0.95) WITHIN GROUP (ORDER BY execution_ms) AS p95_ms
-- FROM public.query_audit_log;
-- =============================================================================
