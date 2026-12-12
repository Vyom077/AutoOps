# Databases and caches AutoOps understands

AutoOps recognises datastores by their image name (`postgres`, `mysql`, `mariadb`, `mongo`, `redis`,
`qdrant`) when you add a project, and gives each one health checks, a plain-language root cause,
and safe fixes. Anything else is still watched (crash, OOM, health, logs) and restarted with a human.

| Datastore | What AutoOps looks at (read-only) | Automatic-safe fix | Needs a human | Log signatures |
|---|---|---|---|---|
| **PostgreSQL** | connections by state vs `max_connections`, idle age | `kill_idle_pg_connections` (low risk) | restart | too many clients, cannot connect |
| **MySQL / MariaDB** | process list grouped by state, `max_connections`, slow statements | `kill_idle_mysql_connections` (low risk) | restart | `ERROR 1040 Too many connections`, can't connect, gone away |
| **MongoDB** | connections current/available, WiredTiger cache, operations running > 5 s | none | `kill_slow_mongo_operations` (medium: it interrupts user queries), restart | server selection / network errors, too many open files, pool exhausted |
| **Redis** | memory vs `maxmemory`, dominant key prefix | none | `flush_redis_keys` (by prefix, medium), restart | OOM, cannot connect |
| **Qdrant** | container state, health | none | restart | cannot connect |

```mermaid
flowchart LR
    A["Alert / log burst / crash"] --> B["Snapshot<br/>(docker exec, read-only)"]
    B --> C["Root cause<br/>resource_exhaustion / dependency_down"]
    C --> D{Datastore type}
    D -->|postgres / mysql| E["kill idle connections<br/>(threshold from the snapshot)"]
    D -->|mongo| F["kill long operations"]
    D -->|redis| G["flush the dominant key prefix"]
    E --> H["restart if not enough"]
    F --> H
    G --> H
```

## How it talks to the database

Everything runs **inside the database container** with `docker exec`, using the credentials that
container was started with (`MYSQL_ROOT_PASSWORD` / `MARIADB_ROOT_PASSWORD` or `MYSQL_USER` +
`MYSQL_PASSWORD`; `MONGO_INITDB_ROOT_USERNAME` + `MONGO_INITDB_ROOT_PASSWORD`; `POSTGRES_USER`).
**AutoOps never stores or sees a database password**, opens no extra network connection to your
database, and needs no extra user. The SQL / JavaScript is passed as an argument, never built into a
shell string.

Needs: the `mysql`/`mariadb` client (it ships in the official images), `mongosh` or `mongo` for
MongoDB. A database started *without* credentials in its environment (for example a hand-made
`mongod` with auth off) works for Mongo; for MySQL, give the container `MYSQL_ROOT_PASSWORD`.
If a snapshot cannot run (no client, wrong credentials) AutoOps says so in the investigation and
falls back to logs, container state and a human; it does not guess.

## Safety rules built in

- Killing idle connections never touches `system user`, `event_scheduler` or replication threads
  (MySQL), and the Mongo kill spares the `admin`, `local` and `config` databases (replication,
  sharding metadata).
- The Mongo kill threshold and the idle threshold are chosen from the live snapshot, shown in the
  dry-run text, and bounded; a human sees the exact action before it runs in Approval mode.
- The wizard's default policy: MySQL idle-kill is `auto`, Mongo kill and every datastore restart need
  a human. The readiness checklist warns if a datastore action that is not on the safe list is
  allowed without a human.
- **Observe** mode runs none of this: it only shows what would be proposed.

## Metrics (optional)

With Prometheus: `mysqld_exporter` (`mysql_up`, `mysql_global_status_threads_connected`,
`mysql_global_variables_max_connections`) and the MongoDB exporter (`mongodb_up`,
`mongodb_connections{state="current"|"available"}`) feed the metrics agent and the verifier.
Alert names AutoOps understands out of the box: `MySQLDown`, `MySQLConnectionsHigh`, `MongoDown`,
`MongoConnectionsHigh`, next to `PostgresDown`, `PostgresConnectionsHigh`, `RedisDown`,
`RedisMemoryHigh`. Without Prometheus none of this is needed.

## What is verified

Run for real against `mysql:8.4`, `mariadb:11` and `mongo:8` containers: the snapshots (idle
connections, `max_connections`, slow operations, cache), and both kill actions (5 idle connections
terminated on each MySQL / MariaDB; one `$where: sleep()` operation killed on Mongo, system
databases untouched). Rules, plans, the dry-run text and the wizard defaults are covered by
`tests/test_databases.py`. **Not yet run:** a full incident on a real MySQL/Mongo-backed app, and
replica sets / clusters (the snapshot reads the node the container runs).
