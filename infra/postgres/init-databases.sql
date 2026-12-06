\getenv litellm_postgres_password LITELLM_POSTGRES_PASSWORD
\getenv core_postgres_password CORE_POSTGRES_PASSWORD
\getenv mcp_postgres_password MCP_POSTGRES_PASSWORD

CREATE ROLE litellm LOGIN PASSWORD :'litellm_postgres_password';
CREATE ROLE agent_core LOGIN PASSWORD :'core_postgres_password';
CREATE ROLE mcp_server LOGIN PASSWORD :'mcp_postgres_password';

CREATE DATABASE litellm OWNER litellm;
CREATE DATABASE agent_core OWNER agent_core;
CREATE DATABASE mcp_server OWNER mcp_server;

REVOKE CONNECT ON DATABASE litellm FROM PUBLIC;
REVOKE CONNECT ON DATABASE agent_core FROM PUBLIC;
REVOKE CONNECT ON DATABASE mcp_server FROM PUBLIC;

\connect agent_core
CREATE EXTENSION IF NOT EXISTS vector;
