# graphwine for coding work (December 27, 2026)

The earlier benchmarks asked lookup questions. This one asks the questions an agent has while it codes: what to change to add a field, where a request goes across services, every call site of one overload before a signature change, which config keys drive a feature, and how to run the tests that cover an edit.

## How it was run

- Repos: elunez/eladmin (Spring Boot, one app module, four shared modules) and sqshq/piggymetrics (Spring Cloud, Feign clients, config server). Both were set up with `gw setup` by the version under test, so each arm got its own CLAUDE.md block.
- Old arm: main at 6a31467. New arm: this branch.
- Each run is a fresh agent (same model, Bash and Read only, no edits), started at the repo root and told to read CLAUDE.md and answer one task. Tokens and tool calls are the agent's own totals as the harness reports them. Questions are in `questions.md`, raw numbers in `runs.tsv`.
- Every answer was checked against the code by hand. All runs in the averages were correct in both arms.
- Two new-arm runs were made before two gaps they exposed were fixed (Mockito `verify(mock).set(..)` calls missing from `gw sites`, and the test command missing `-DskipTests=false` for a pom that skips tests by default). They are in `runs.tsv` as pre-fix and not averaged.

## Results

Average per task (2 runs per arm).

| Task | old tokens | old calls | new tokens | new calls |
|---|---|---|---|---|
| Q1 add a field (eladmin) | 149,878 | 9.5 | 142,482 | 10 |
| Q2 request across services (piggymetrics) | 138,853 | 8.5 | 139,513 | 9 |
| Q3 call sites of one overload (eladmin) | 148,180 | 9.5 | 145,651 | 12.5 |
| Q4 config keys and readers (eladmin) | 151,606 | 11 | 139,296 | 6.5 |
| Q5 tests and the command to run them (eladmin) | 128,523 | 5 | 126,386 | 3.5 |
| Total | 717,040 | 43.5 | 693,328 | 41.5 |

About 122K tokens of every run is the agent's own starting context (a 3-call run costs 126K), so the totals move little. Taking that out, the work itself went from about 107K tokens to about 83K (roughly a fifth less).

What the numbers say, task by task:
- Q4 is the clear win: `gw config login` gives every key with its value per profile file, the reading functions and the endpoints in one call, where the old arm grepped YAML and properties classes (6.5 calls against 11).
- Q5: `gw tests` now ends with the command to run them, so the agent stopped reading pom.xml (3.5 calls against 5). The old arm found eladmin's `skipTests=true` by reading the pom; the new command now adds `-DskipTests=false` itself, and names up to 8 test methods.
- Q1: `gw type Dept` and `gw field` gave the entity, DTOs, mapper and the update lines straight away; about 5% fewer tokens, same calls, same answer.
- Q2: `gw trace` now follows the Feign call into statistics-service, but the task also asked for the gateway route and auth hops, which agents read from config files in both arms, so the totals are level. The old arm's answers noted gw labelled the Feign PUT as ANY; that is fixed.
- Q3: one new-arm run spent 17 calls hand-tracing a Spring EL path (`@PreAuthorize("@el.check(..)")`) that gw doesn't link; the other took 8. Both found the 4 main and 7 test call sites, overloads separated by gw.

## Not covered

- TypeScript: `gw type`, `gw field` and `gw config` are Java only for now; cross-service links and test commands work for TS too (Jest, Vitest, Nx and the repo's own npm scripts).
- Spring EL bean references (`@el.check(..)` in `@PreAuthorize`) are not linked to the bean.
- Field reads and writes are seen through getters, setters, record accessors and builders; direct field access (`this.name = x`) is not tracked.
