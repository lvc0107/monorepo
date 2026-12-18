# Synchronous and asynchronous execution in an app instance

## Processes and the GIL in a synchronous instance

```mermaid
flowchart LR
    subgraph APP_SYNC["One synchronous instance in one CPython process"]
        GIL_SYNC["One GIL shared by all<br/>threads in the process"]
        subgraph THREADS["Request handler threads"]
            T1["Thread 1<br/>Request A"]
            T2["Thread 2<br/>Request B"]
        end
        GIL_SYNC -. "allows one thread at a time<br/>to execute bytecode" .-> T1
        GIL_SYNC -. "allows one thread at a time<br/>to execute bytecode" .-> T2
    end

    T1 -->|"synchronous call waits"| DB_SYNC[("Database")]
    DB_SYNC -->|"response"| T1
    T2 -->|"another connection or query"| DB_SYNC
```

In traditional CPython, all threads in a process share a single global
interpreter lock (GIL). Only one thread at a time can execute Python bytecode.
During synchronous I/O, the calling thread waits for a response. CPython
typically releases the GIL during the wait so other threads can run.
The database coordinates transactions independently of the GIL.

## The event loop and the GIL in one instance

```mermaid
flowchart LR
    subgraph APP["One instance in one Python process"]
        GIL["CPython GIL<br/>One thread executes bytecode<br/>at a time"]
        subgraph THREAD["Thread running asyncio"]
            LOOP["asyncio event loop"]
            A["Coroutine A"]
            B["Coroutine B"]
            C["Coroutine C"]
            LOOP --> A
            LOOP --> B
            LOOP --> C
        end
        GIL -. "limits Python execution" .-> THREAD
    end

    A -->|"await suspends the task for I/O"| IO["Pending I/O operation"]
    IO -->|"response ready"| LOOP
    LOOP -->|"while A waits"| B
```

In traditional CPython, the GIL limits Python bytecode execution to one
thread at a time per process. The `asyncio` event loop schedules coroutines
within its thread. When a coroutine suspends at `await` for pending I/O,
the loop can run another coroutine. This allows concurrent progress during
waits while Python bytecode execution on the thread remains sequential.

The GIL governs Python execution across threads. The event loop chooses
which coroutine runs next. This diagram assumes one instance in one process.

**Threads and coroutines.** The operating system schedules threads within
a process. A coroutine is an asynchronous unit of work that `asyncio` can
schedule as a task. Here, several coroutines take turns on a single event
loop thread as they wait for I/O.

## Parallelism with Gunicorn and Uvicorn workers

```mermaid
flowchart TB
    CLIENTS["HTTP requests"] --> MASTER["Gunicorn master<br/>distributes requests"]

    subgraph W1["Uvicorn worker 1 (separate process)"]
        GIL1["GIL 1"]
        LOOP1["asyncio event loop"]
        POOL1["Connection pool"]
        GIL1 --- LOOP1
        LOOP1 --> POOL1
    end

    subgraph W2["Uvicorn worker 2 (separate process)"]
        GIL2["GIL 2"]
        LOOP2["asyncio event loop"]
        POOL2["Connection pool"]
        GIL2 --- LOOP2
        LOOP2 --> POOL2
    end

    subgraph W3["Uvicorn worker 3 (separate process)"]
        GIL3["GIL 3"]
        LOOP3["asyncio event loop"]
        POOL3["Connection pool"]
        GIL3 --- LOOP3
        LOOP3 --> POOL3
    end

    MASTER --> W1
    MASTER --> W2
    MASTER --> W3
    POOL1 --> DB[("Shared PostgreSQL server")]
    POOL2 --> DB
    POOL3 --> DB
```

Gunicorn starts and supervises several worker processes. Each worker runs
the ASGI app with Uvicorn and has its own GIL, event loop and connection
pool. The operating system can schedule workers on different CPU cores for
parallel execution. Within each worker, the event loop can interleave
coroutines as they wait for I/O. All pools connect to the same PostgreSQL
server, which coordinates transactions and locks.

To start three workers using the Uvicorn worker installed in this project, run

```bash
uv run gunicorn api:app --workers 3 --worker-class uvicorn_worker.UvicornWorker
```

Use this command as an alternative to the Uvicorn server started by `build.sh`. Running both
servers on the same port at the same time causes a port conflict.

## Database access from multiple asynchronous instances

```mermaid
flowchart LR
    subgraph A1["App instance 1"]
        E1["Event loop 1"]
        T1["Other tasks<br/>without database access"]
        P1["Pool 1<br/>3 connections"]
        E1 --> T1
        E1 --> P1
    end

    subgraph A2["App instance 2"]
        E2["Event loop 2"]
        T2["Other tasks<br/>without database access"]
        P2["Pool 2<br/>3 connections"]
        E2 --> T2
        E2 --> P2
    end

    subgraph A3["App instance 3"]
        E3["Event loop 3"]
        T3["Other tasks<br/>without database access"]
        P3["Pool 3<br/>3 connections"]
        E3 --> T3
        E3 --> P3
    end

    P1 --> C1["Connection 1"]
    P1 --> C2["Connection 2"]
    P1 --> C3["Connection 3"]
    P2 --> C4["Connection 1"]
    P2 --> C5["Connection 2"]
    P2 --> C6["Connection 3"]
    P3 --> C7["Connection 1"]
    P3 --> C8["Connection 2"]
    P3 --> C9["Connection 3"]

    C1 --> DB[("Database engine<br/>Manages transactions,<br/>isolation and locks")]
    C2 --> DB
    C3 --> DB
    C4 --> DB
    C5 --> DB
    C6 --> DB
    C7 --> DB
    C8 --> DB
    C9 --> DB
```

In this example, each instance has its own event loop and a pool of three
connections. While a task waits for a database response, the event loop can
run other tasks, including those that need no database access.

The database engine coordinates concurrent operations across all connections.
It implements transactions, enforces the configured isolation level and
acquires and releases locks as needed. Event loops and pools submit
operations and wait for the engine to grant locks and return results.

All instances connect to the same PostgreSQL server and database.
PostgreSQL holds the row locks acquired by `SELECT ... FOR UPDATE` until
the transaction ends.

### When transactions on different rows can conflict

Transactions on different rows usually proceed in parallel. Several
conditions can still cause waits or conflicts.

- **Schema changes.** `ALTER TABLE` often requires a strong table lock.
  It may wait for existing queries or transactions to finish and delay
  new operations in turn. Migrations can temporarily affect traffic.
- **Unique constraints.** Two transactions might insert different IDs with
  the same value in a `UNIQUE` column, such as an email address. PostgreSQL
  coordinates the unique index check. One transaction may wait for the other
  and then receive a duplicate key error.
- **Explicit table locks.** Depending on the lock mode, `LOCK TABLE ...`
  can block operations on different rows.
- **Deadlocks.** One transaction locks row 1 and requests row 2 while another
  locks row 2 and requests row 1. Each waits for the other. PostgreSQL detects
  the deadlock and aborts one transaction. The app should be able to retry it
  when appropriate.
- **Rules spanning multiple rows.** Conflicts can arise without waiting for
  locks. At common isolation levels, two transactions can read the same total,
  update different rows and together exceed a capacity limit. Protect the rule
  by locking a shared row representing the resource, using a database constraint
  or considering `SERIALIZABLE` isolation with retries for serialization failures.

Foreign keys can also introduce locks when inserting a reference or updating
the referenced row. The effect depends on the operation and lock mode.
Inserts referencing the same parent row can often proceed concurrently.

## Architecture with Redis as a shared cache

```mermaid
flowchart LR
    subgraph A1["App instance 1"]
        E1["Event loop 1"]
        P1["PostgreSQL pool 1"]
        E1 --> P1
        E1 --> R
    end

    subgraph A2["App instance 2"]
        E2["Event loop 2"]
        P2["PostgreSQL pool 2"]
        E2 --> P2
        E2 --> R
    end

    subgraph A3["App instance 3"]
        E3["Event loop 3"]
        P3["PostgreSQL pool 3"]
        E3 --> P3
        E3 --> R
    end

    R[("Shared Redis instance<br/>Optional cache")]

    P1 --> DB[("Shared PostgreSQL database<br/>Source of truth<br/>Transactions and locks")]
    P2 --> DB
    P3 --> DB

    E1 -. "Invalidate or update the key<br/>after commit" .-> R
    E2 -. "Invalidate or update the key<br/>after commit" .-> R
    E3 -. "Invalidate or update the key<br/>after commit" .-> R
```

### Reading and writing with the cache-aside pattern

```mermaid
flowchart TD
    REQ["Request to read a product"] --> LOOKUP["Look up the key in Redis"]
    LOOKUP --> HIT{"Cached?"}
    HIT -->|"Yes (cache hit)"| RETURN["Return cached data"]
    HIT -->|"No (cache miss)"| QUERY["Read from PostgreSQL"]
    QUERY --> FILL["Store the result in Redis<br/>with an expiration time"]
    FILL --> RESPONSE["Return the result"]

    WRITE["Request to change a product"] --> TX["Update PostgreSQL<br/>within a transaction"]
    TX --> COMMIT{"Did the commit succeed?"}
    COMMIT -->|"No"| ERROR["Return an error<br/>Leave the cache unchanged"]
    COMMIT -->|"Yes"| INVALIDATE["Invalidate or update<br/>the Redis key"]
    INVALIDATE --> OK["Return the result"]
```

Redis can reduce latency and repeated PostgreSQL reads, especially for
frequently requested data that changes rarely. Multiple instances can reuse
the same cached value. Writes still require PostgreSQL transactions and
locks, so caching alone does not guarantee faster writes. PostgreSQL remains
the source of truth. With cache-aside, the app checks Redis first, queries
PostgreSQL on a miss and invalidates or updates the key after a committed write.

### Redis risks and mitigations

| Risk | What can happen | Typical mitigation |
|---|---|---|
| Stale data | A key retains the value from before a write. | Invalidate or update the key only after PostgreSQL commits. Set a time to live (TTL) to limit how long the entry persists. |
| Cache and database diverge | PostgreSQL commits a write but Redis invalidation fails. | Use TTLs, retries and monitoring. For stronger consistency, consider a durable pattern such as a transactional outbox. |
| Cache stampede | Many requests miss the same key and query PostgreSQL at once. | Coalesce requests per key, add jitter to expiration times or use a short lock with a timeout. |
| Redis outage | Cached reads fail or service degrades. | Set a short timeout and fall back to PostgreSQL with concurrency limits to prevent overload. |
| Eviction or memory exhaustion | Redis evicts keys or rejects writes. | Plan capacity, configure memory limits, eviction policies and TTLs, monitor metrics and handle cache misses. |
| Incorrect distributed locking | A Redis lock expires or is released while work continues. | Protect inventory updates with PostgreSQL transactions and `FOR UPDATE` even when using Redis locks. |

Product caching is optional. Each instance should still check and update
stock in PostgreSQL within a transaction. Invalidating after commit reduces
stale reads, though a short window of inconsistency may remain. Choose the
TTL, invalidation strategy and retry policy according to how much staleness
the app can tolerate.
