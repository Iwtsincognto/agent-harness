\getenv litellm_postgres_password LITELLM_POSTGRES_PASSWORD
\getenv core_postgres_password CORE_POSTGRES_PASSWORD

CREATE ROLE litellm LOGIN PASSWORD :'litellm_postgres_password';
CREATE ROLE agent_core LOGIN PASSWORD :'core_postgres_password';

CREATE DATABASE litellm OWNER litellm;
CREATE DATABASE agent_core OWNER agent_core;

REVOKE CONNECT ON DATABASE litellm FROM PUBLIC;
REVOKE CONNECT ON DATABASE agent_core FROM PUBLIC;

\connect agent_core
CREATE EXTENSION IF NOT EXISTS vector;
