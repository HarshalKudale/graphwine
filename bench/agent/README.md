# graphwine from an agent's side (eladmin and mall, December 2026)

The question here was not "is gw faster than grep" but "where does an agent using gw still have to stop, guess or fall back to grep", on a repo graphwine had never seen.

## How it was run

- Repos: [elunez/eladmin](https://github.com/elunez/eladmin) (Spring Boot, one app module `eladmin-server` with four shared modules), and macrozheng/mall (four Spring Boot apps sharing `mall-common`).
- Each repo was set up with `gw setup` by the version under test, so each arm got its own CLAUDE.md block.
- Old arm: main at e9abfaa. New arm: this branch.
- Each run is a fresh agent (same model, Bash and Read only) at the repo root, told to read the graphwine block in CLAUDE.md and answer one question. Tokens and tool calls are the agent's own totals as the harness reports them.
- Every answer was checked by hand against the code.

Questions:

1. What does POST /auth/login read and write (repositories, Redis, events), and which class and repository persist the login log?
2. List every entry point that can delete Redis keys through `RedisUtils.del`.
3. Map the production stack trace in `q3-stack-trace.txt` (it has a Spring CGLIB proxy frame and a `java.base/` frame) to the failing line and the endpoint.
4. Quote the uniqueness checks in `UserServiceImpl.update`, list its repository calls, and the endpoints and tests a change affects.
5. (mall, four services) Which methods call `RedisService.del` (both overloads), in which services, and which endpoints reach them?

## Results

Average per question (old: 2 runs; new: 2 or 3 runs). Raw numbers in `runs.tsv`.

| Question | old tokens | old calls | new tokens | new calls |
|---|---|---|---|---|
| Q1 login reads/writes | 169,014 | 13.5 | 158,987 | 5.0 |
| Q2 entry points to del | 165,509 | 6.5 | 160,787 | 8.0 |
| Q3 stack trace | 154,002 | 4.5 | 153,442 | 4.0 |
| Q4 change impact | 153,393 | 4.5 | 153,078 | 4.0 |
| Q5 several services | 153,719 | 5.0 | 152,301 | 4.0 |
| Total | 795,637 | 34 | 778,594 | 25 |

About 150K tokens of every run is the agent's own starting context, so the totals move little; the tool calls show the work: 26% fewer.

Every answer in both arms ended up correct, but the old arm got there by grepping around gaps it reported in gw:

- Q1, Q2: `POST /auth/login` and `DELETE /auth/logout` were not routes (eladmin declares them with its own `@AnonymousPostMapping`, a composed `@RequestMapping`), so the login flow's calls into the shared modules were pruned and its trace stopped at "EVENT publish".
- Q2: `TokenFilter` (a `GenericFilterBean` in a shared module, called directly by a unit test) was not an entry point.
- Q4: `gw impact` reported 0 tests: the shared module's tests were dropped from the service's graph.

On the new branch the agents answered Q1, Q2 and Q4 from gw output and used grep only to double-check. One new-arm Q2 run made before the filter fix missed `TokenFilter`; that fix is in the branch and the run is listed in `runs.tsv` but not averaged.

## What changed because of this

- Paths are printed relative to where gw runs (they were relative to the service folder, so `src/...` or `../eladmin-common/...` from the repo root, which an agent can't open). JSON adds `path` next to `file`.
- With several indexes below the current folder, gw no longer stops with "pass -C": it asks each index and answers from the ones that have the name.
- Composed Spring annotations, `ApplicationEventPublisher.publishEvent` linked to `@EventListener`/`ApplicationListener`, `*FilterBean` filters, callbacks that tests call directly, shared-module tests, MapStruct mappers not counted as tables, constants and `@Value` in built URLs, CGLIB/proxy and `java.base/` stack frames.
