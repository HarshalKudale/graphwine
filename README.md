# graphwine

[![Deploy](https://github.com/HarshalKudale/graphwine/actions/workflows/pages.yml/badge.svg)](https://github.com/HarshalKudale/graphwine/actions/workflows/pages.yml)
[![Stars](https://img.shields.io/github/stars/HarshalKudale/graphwine?style=flat)](https://github.com/HarshalKudale/graphwine/stargazers)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-buy_me_a_coffee-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/codewrath)
[![GitHub Sponsors](https://img.shields.io/badge/GitHub_Sponsors-sponsor-EA4AAA?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/HarshalKudale)

A 2D map of every function in a service, linked by call stacks, for agents and people.
graphwine walks every call chain from every entry point (HTTP routes, listeners, jobs, beans, main) and merges them into one graph, the "vine".
It sits next to grep, not in place of it. Agents keep using their own grep or rg for text; graphwine answers the graph questions grep needs several hops for: who calls this, what an endpoint reaches, what a change affects, which entry points lead to a line. Answers are a few hundred tokens with file and line.

Status: demo. Languages:
- Java and Spring Boot (Spring Data, MyBatis, Redis, RestTemplate, WebClient, Feign, Kafka, Rabbit, JMS, application events; composed annotations such as a custom `@AnonymousPostMapping`).
- TypeScript and JavaScript: NestJS, Express and Fastify routes, Bull jobs, event listeners, startup hooks, MCP tools; Prisma, TypeORM, Mongoose, Sequelize, Knex and raw SQL; Redis and cache-manager; fetch, axios, got and HttpService; Bull, Kafka, RabbitMQ and event emitters.
- Vue and Svelte: components with their markup, so child components and handlers are calls; `<script setup>` and options components, Pinia stores; Vue Router and React Router pages; Nuxt pages, server routes and auto-imports; SvelteKit pages, `load`, form actions and endpoints. A function returned by a composable is not linked where it is called, only the composable is. Pug templates are not read.
- Python: FastAPI, Flask, Django and Django REST framework routes with their router, blueprint and `include()` prefixes; class-based views; Celery, RQ and Dramatiq tasks; click and typer commands, console scripts, signals, middleware and `__main__`. `Depends(...)` is followed like a call. SQLAlchemy, SQLModel, Django ORM, pymongo and raw SQL; Redis and Django's cache; requests, httpx and aiohttp; Kafka, RabbitMQ and boto3. pytest fixtures and Django tests.
- Go: net/http, chi, gin, echo, gorilla/mux and fiber routes with their group, mount and middleware; interfaces matched by their methods, generics, closures; database/sql, sqlx, gorm and Redis; gRPC services, cobra commands, cron jobs.
- Kotlin: Spring as in Java (Java and Kotlin files call each other), and Ktor routes with nested prefixes; top-level and extension functions, scope functions, inferred types; Exposed tables; JUnit and Kotest.
- C#: ASP.NET controllers, minimal APIs with `MapGroup` prefixes, Razor Pages, SignalR hubs, hosted services, Azure functions; MediatR and MassTransit messages linked to their handlers; EF Core, Dapper, HttpClient; partial classes, LINQ, extension methods; xUnit, NUnit and MSTest. `.razor` and `.cshtml` markup is not read.
- PHP: Laravel routes with their groups, prefixes, resources and named routes; Eloquent models, relations, scopes and builders; jobs, events, listeners, form requests, commands and facades; Symfony route attributes, commands, messages and events; Doctrine; PHPUnit and Pest files run through `php artisan test`. Blade and Twig templates are not read.
- Rust: crates and workspaces, re-exports, `impl` blocks, traits, trait bounds and extension traits; types read through `Arc`, `Mutex`, `Option`, `Result` and extractors; axum routers with nesting, actix-web and Rocket route attributes and scopes, tonic services; sqlx queries; `cargo test` commands. Code that a macro generates is not seen.
- Ruby: Rails routes (namespaces, nested and singular resources, concerns, `draw`), `before_action`, associations, scopes, model callbacks, concerns, `delegate`, jobs, mailers and rake tasks; Sidekiq; Sinatra; RSpec and Minitest, with tests linked to the routes they request. Ruby declares no types, so what a call is made on is worked out from assignments, associations and names; calls that rest on a name are marked `?`. ERB and Haml templates are not read.

## Install and set up a repo

Once per machine (Python 3.9+ and git; use `python` instead of `python3` on Windows):

    python3 -m pip install --user "git+https://github.com/HarshalKudale/graphwine"
    gw skill install          # adds the /graphwine skill to Claude Code

To update later, run the same pip command with `--upgrade --force-reinstall` added.

If pip refuses with "externally-managed-environment" (Homebrew Python, Debian, Ubuntu), install into a virtual environment and put its `bin` folder on PATH:
`python3 -m venv ~/.graphwine-venv && ~/.graphwine-venv/bin/pip install "git+https://github.com/HarshalKudale/graphwine"`, then add `~/.graphwine-venv/bin` to PATH as below.

### If gw is not found

pip installs `gw` into a scripts folder and warns when that folder is not on PATH ("The script gw is installed in '...' which is not on PATH"). graphwine works without it, as `python3 -m graphwine ...` (for example `python3 -m graphwine skill install`), but the git hooks and Claude Code hooks call `gw`, so add the folder the warning names to PATH:

- macOS and Linux: the folder is usually `~/.local/bin` (Linux) or `~/Library/Python/3.X/bin` (macOS). Add it to your shell profile, then open a new terminal:
  `echo 'export PATH="$PATH:FOLDER"' >> ~/.zshrc` (or `~/.bashrc` for bash), with FOLDER replaced by the folder from the warning.
- Windows: the folder looks like `C:\Users\you\AppData\Roaming\Python\Python312\Scripts`, or with Python from the Microsoft Store, `C:\Users\you\AppData\Local\Packages\PythonSoftwareFoundation.Python.3.12_...\LocalCache\local-packages\Python312\Scripts`. These two PowerShell lines find the folder and add it to your PATH; then open a new terminal:

      $s = python -c "import sysconfig; print(sysconfig.get_path('scripts', 'nt_user'))"
      [Environment]::SetEnvironmentVariable('Path', [Environment]::GetEnvironmentVariable('Path', 'User') + ";$s", 'User')

  Or by hand: open Start, search "Edit environment variables for your account", select Path, choose Edit, then New, paste the folder from the warning and press OK.

Check with `gw --version`.

Then in any repo, type `/graphwine` in Claude Code, or run `gw setup` yourself (`gw setup --dry-run` shows the plan first). It:
- finds the backend services: Spring Boot apps (one index per app module, with the shared modules it depends on as libraries), Python services (a `manage.py`, or FastAPI, Flask, Celery and the like among the dependencies), Go and Rust programs, PHP apps (Laravel, Symfony, Slim), Ruby apps (Rails, Sinatra, Hanami, Grape), .NET solutions with a web or worker project, and Node servers (NestJS, Express, Fastify, Koa, Hono; in an Nx, pnpm or Turbo workspace, only the apps that start a server),
- indexes each one into `<service>/.graphwine/`, which git-ignores itself,
- writes a gw instruction block into CLAUDE.md (and AGENTS.md if present), between graphwine markers,
- adds the Claude Code hint hooks to `.claude/settings.local.json` (your own file, kept out of git),
- adds post-checkout, post-merge and post-rewrite git hooks that refresh the index in the background (skipped when the repo's hooks folder is committed and shared, such as a `.githooks` folder set as `core.hooksPath`).

`gw setup --remove` takes all of that out again (the index folders stay). To index by hand: `gw index path/to/service --lib path/to/shared-lib`.
graphwine needs only Python and the packages pip installs with it. It has no text search of its own: `gw find` looks only at the graph's names (functions, classes, routes, externals), and for text in files you use grep or rg as usual. To see where grep hits sit in the graph, pipe them in: `grep -rn TEXT src | gw at`.

## Uninstall

1. In each repo where you ran setup: `gw setup --remove`. It takes out the CLAUDE.md block, the Claude Code hooks and the git hooks.
2. `gw skill remove` takes out the /graphwine skill. If you ever ran `gw hook install --scope user`, also run `gw hook remove --scope user`.
3. `python3 -m pip uninstall graphwine` (`python -m pip uninstall graphwine` on Windows; if you used the virtual environment, delete `~/.graphwine-venv`).
4. Delete the index folders by hand. From a repo's root:
   - macOS and Linux: `find . -type d -name .graphwine -prune -exec rm -rf {} +`
   - Windows (PowerShell): `Get-ChildItem -Recurse -Directory -Force -Filter .graphwine | Remove-Item -Recurse -Force`

If `gw` is not on PATH, use `python3 -m graphwine` in its place for steps 1 and 2.

## How the index stays current

Every gw command checks each source file's size and modification time and re-parses only the files that changed, then relinks the graph from the cached per-file results (about 0.1 s when nothing changed, under a second for a few changed files on a 1,000-file service). So the index always matches the working tree you have checked out: two people, or two branches, each get the graph of their own code.
In Claude Code, the edit hook starts that work as soon as a file is edited, in the background, so it is usually done before the next question (on a 5,800-file C# repo the wait after an edit goes from about 10 s to 1 s). Only one refresh runs at a time: a question joins one that is up to date, and one that a newer edit has overtaken gives way. Run `gw setup` again to add it to an existing install.
The git hooks also only move that work earlier: after a pull, merge, rebase or branch switch, when many files change at once, they run the same incremental refresh in the background so the next question is fast. There is no pre-commit hook on purpose: a commit doesn't change the working tree, the index is not committed, and the next gw call already sees every edit, so a hook there would only slow commits down.

## Commands

    gw find NAME              functions, classes, routes and externals by name (exact, then prefix; not file contents)
    gw type CLASS             a class's fields (line, column), table, mappers, look-alike DTOs, APIs that take or return it
    gw field CLASS.f          every read and write of a field through getters, setters, records and builders, with code
    gw sites FN               every place to edit when FN changes: interface, implementations, call sites with code, tests
    gw config [key]           settings the code reads (env vars, Spring, Django, Laravel, .NET): what sets them, readers, endpoints; secrets stay hidden
    gw node FN                signature, does, takes, returns, throws, callers, calls, entry points
    gw src FN [FN ...]        just those functions' source (an interface method brings its implementations)
    gw ls CLASS|FILE          methods of a class or file (--public --fields --callers)
    gw callers FN             callers, on up to the entry points when that is short (-d N sets how far), with where each route or schedule is written;
                              plus same-name calls the graph could not type, plus other services calling it over HTTP
    gw callers FN --code      the same with the direct callers' source (around the call in a long one); gw trace takes it too and shows what writes first
    gw callers CLASS          who uses a class: calls to its methods, queries, new objects, subclasses (impact and tests take a class too)
    gw importers FILE|CLASS   files that import a file, module or class
    gw callees FN / trace FN  down to database, HTTP, queue and cache calls; trace goes on into the repo's other services over HTTP (--local stays)
    gw impact FN              entry points, paths and tests a change touches, with the command that runs those tests
    gw path A B               shortest call path
    gw tests FN               tests that reach a function, and the command that runs them (Maven, Gradle, Nx, Jest, Vitest)
    gw takes TYPE / returns TYPE
    gw touches db|redis|http|NAME   endpoints reaching a table, mapper or cache (--writes --reads)
    gw apis [text]            every HTTP API, with handler and body type
    gw ext                    every external system: databases, caches, HTTP clients, queues
    grep -rn TEXT . | gw at   the functions and entry points your grep or rg hits sit in (or gw at FILE:LINE ...)
    gw stack "TRACE"          map a pasted stack trace to code, conditions, catches and endpoints
    gw recursion [text]       recursive functions and call cycles: what stops each one, rough cost, risks
    gw entries, gw loose, gw changed [git range]
    gw serve                  the 2D map at 127.0.0.1:7878
    gw export out.html dirs   one static HTML map
    gw setup / gw skill       one-step repo setup, and the /graphwine skill for Claude Code
    gw hook                   just the Claude Code hint hooks (gw setup adds them)
    gw instructions           print the agent instruction block (for other agents)

Run gw from the repo root. File paths in its answers are relative to the folder you run it in, so they open as printed.
In a repo with several services (a Maven multi-module repo with several apps, an Nx workspace), gw run at the root asks every index:
a function only one service has is answered from that service, a list (apis, ext, find, entries) comes back per service under its name,
and code in a shared module answers once for all the services that use it. `-C DIR` asks one service.
A name that matches several overloads of one method (`RedisService.del`) answers for all of them.

Output marks: `?` guessed edge, `(if)` conditional call, `(impl)` interface dispatch, `↻` a call to itself (recursion). Add `--json` for machine output.

Between services: an HTTP call one service makes (a Feign client, RestTemplate, WebClient, fetch) is matched to the route in a sibling service's index
by the host it names (Feign client name, `http://customers-service`, `localhost:PORT`) and the path, with that service's context path
(from its application.yml, or the config server's `<name>.yml`) taken off. `gw trace` continues into the handler; `gw callers`, `gw impact` and `gw sites` on a route list the services that call it.

## Benchmark

See `bench/coding/README.md` for coding work (add a field, a request across services, a signature change, config keys, tests to run) on eladmin and piggymetrics, this version against the previous one with fresh agents: all answers correct in both, about a fifth less work per task and the biggest gains on config (6.5 tool calls against 11) and running tests (3.5 against 5).

See `bench/README.md`. On macrozheng/mall, 13 questions with repeat runs, every tool answered correctly.
graphwine used about half the tokens and half the tool calls of Graphify and of grep, and was best or level on every question.

See `bench/agent/README.md` for a check from an agent's side on eladmin, a repo graphwine had not seen: five questions, old and new graphwine, fresh agents.
The fixes made there (paths, several services, composed route annotations, Spring events, filters, shared-module tests) cut tool calls by about 30% and let every answer come from gw without grep to fill gaps.

See `bench/ts/README.md` for TypeScript. On the ghostfolio API (NestJS, 14 questions, two runs each), every graphwine answer was correct,
and graphwine used the fewest tokens, calls and time on every question: 141K tokens and 60 calls in total, against 214K and 95 for Graphify and 268K and 122 for grep.

See `bench/python/README.md` for Python. Graded by an independent analyser (jedi) on two projects not used while writing the support, graphwine has 99% and 96% of the call pairs, Graphify 90% and 91%; Graphify reads many more languages.

See `bench/go/README.md` for Go, `bench/kotlin-csharp/README.md` for Kotlin and C#, `bench/php/README.md` for PHP, `bench/ruby/README.md` for Ruby, `bench/rust/README.md` for Rust and `bench/vue/README.md` for Vue and Svelte. There is no independent referee in those, only the two graphs set against each other.

See `bench/speed.md` for speed and size on ten projects, one per language, and `bench/speed.py` to run it on your own.

See `bench/agents/README.md` for agents on Go, C#, Ruby, PHP, Rust and Vue. Every tool answered every question. On eight questions committed before any run, two runs each, graphwine was level with Graphify (4% fewer tokens in total, cheaper in 7 of 16 runs) and used 11% fewer than grep (cheaper in 13 of 16). These questions need more reading of code than the Java and TypeScript ones, where the lead was large.
On bitwarden/server (C#, 5,800 files, not used while writing the support) graphwine has 80,489 call edges and Graphify 51,840, of which graphwine has 98.7%; indexing took 15 s against 84 s.
On monicahq/monica (PHP, Laravel, 4,300 files) it is 40,356 against 19,790, all but 3 of Graphify's among them, in 6 s against 63 s.

Known gaps: `gw config` sees a setting only when its name is written out where it is read, and does not hide secrets in Spring config files; Python has no type checker behind it, so a call on an object whose type graphwine can't tell from annotations, constructors or imports is left out (or marked `?` when only one method has that name), and migrations are skipped; direct field access and Spring EL bean references (`@el.check`) are not tracked; recursion bounds and costs are read from the code's shape, so they are estimates; writes made by reflection are flagged, not resolved;
the unresolved-calls list under `gw callers` is noisy for common method names such as get (static calls on library classes, such as FileUtil.del, are left out); RedisTemplate setup calls are counted as Redis operations.
In a shared module, only the code the service reaches is kept, so a method no entry point reaches is not in that service's graph.
