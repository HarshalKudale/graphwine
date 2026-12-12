# graphwine

A 2D map of every function in a service, linked by call stacks, for agents and people.
graphwine walks every call chain from every entry point (HTTP routes, listeners, jobs, beans, main) and merges them into one graph, the "vine".
Agents query it with short commands and get answers of a few hundred tokens with file and line, instead of grepping and opening whole files.

Status: demo. Languages:
- Java and Spring Boot (Spring Data, MyBatis, Redis, RestTemplate, WebClient, Feign, Kafka, Rabbit, JMS).
- TypeScript and JavaScript: NestJS, Express and Fastify routes, Bull jobs, event listeners, startup hooks, MCP tools; Prisma, TypeORM, Mongoose, Sequelize, Knex and raw SQL; Redis and cache-manager; fetch, axios, got and HttpService; Bull, Kafka, RabbitMQ and event emitters.

## Install and index

    pip install -e .
    gw index path/to/service --lib path/to/shared-lib   # once; later queries refresh changed files

## Commands

    gw find TEXT              functions, classes, routes
    gw node FN                signature, does, takes, returns, throws, callers, calls, entry points
    gw src FN                 just that function's source
    gw ls CLASS|FILE          methods of a class or file (--public --fields --callers)
    gw callers FN -d 3        callers up to entry points, cross-checked with rg
    gw callees FN / trace FN  down to database, HTTP, queue and cache calls
    gw impact FN              entry points, paths and tests a change touches
    gw path A B               shortest call path
    gw tests FN               tests that reach a function
    gw takes TYPE / returns TYPE
    gw touches db|redis|http|NAME   endpoints reaching a table, mapper or cache (--writes --reads)
    gw apis [text]            every HTTP API, with handler and body type
    gw ext                    every external system: databases, caches, HTTP clients, queues
    gw uses THING             where a type, field, constant or config key is used, with call sites and endpoints
    gw grep TEXT              text search answered per function and entry point
    gw stack "TRACE"          map a pasted stack trace to code, conditions, catches and endpoints
    gw recursion [text]       recursive functions and call cycles: what stops each one, rough cost, risks
    gw entries, gw loose, gw changed [git range]
    gw serve                  the 2D map at 127.0.0.1:7878
    gw export out.html dirs   one static HTML map
    gw hook                   optional Claude Code hook that suggests gw

Output marks: `?` guessed edge, `(if)` conditional call, `(impl)` interface dispatch, `↻` a call to itself (recursion). Add `--json` for machine output.

## Benchmark

See `bench/README.md`. On macrozheng/mall, 13 questions with repeat runs, every tool answered correctly.
graphwine used about half the tokens and half the tool calls of Graphify and of grep, and was best or level on every question.

See `bench/ts/README.md` for TypeScript. On the ghostfolio API (NestJS, 14 questions, two runs each), every graphwine answer was correct,
and graphwine used the fewest tokens, calls and time on every question: 141K tokens and 60 calls in total, against 214K and 95 for Graphify and 268K and 122 for grep.

Known gaps: Python is not supported yet; recursion bounds and costs are read from the code's shape, so they are estimates; writes made by reflection are flagged, not resolved;
the rg cross-check is noisy for common mapper method names; RedisTemplate setup calls are counted as Redis operations.
