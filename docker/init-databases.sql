-- Runs once, when the Postgres volume is first created.
-- platform: our tables (schemas telecom and support) and DBOS's (schema dbos)
-- provider: the mock payment provider's own data, kept apart because it stands in for another company's system
-- *_test:   the same, for pytest
CREATE DATABASE platform;
CREATE DATABASE platform_test;
CREATE DATABASE provider;
CREATE DATABASE provider_test;
