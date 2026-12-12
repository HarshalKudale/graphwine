# Questions (ghostfolio API, NestJS + Prisma)

Q1. Which functions directly call AccountBalanceService.createOrUpdateAccountBalance, and which entry points (HTTP routes, MCP tools, jobs, events) reach it?
Q2. Describe everything that happens when POST /api/v1/accounts is called: functions, database reads and writes, events, cache and queue work, guards and interceptors.
Q3. If TagService.validateTagIds changes, which call sites and which entry points are affected?
Q4. List the public methods of ActivitiesService with their parameter and return types.
Q5. Give the shortest call path from the HTTP route DELETE /api/v1/activities/:id to PortfolioSnapshotService.addJobToQueue.
Q6. What does ActivitiesService.createActivity take, return and write (database tables, queues, events)? Note any write that only happens under a condition.
Q7. Which entry points can write (create, update, upsert or delete) rows of the Account table, directly or through nested Prisma writes?
Q8. Which entry points delete cache keys or flush the cache? Leave out portfolio snapshot cleanup.
Q9. Where is the configuration value CACHE_QUOTES_TTL defined (with its default), where is it read, and what is it used for?
Q10. Where is ExchangeRateDataService.currencyPairs written and read, and which entry points trigger the writes?
Q11. Production logged the stack trace in q11-stack-trace.txt. Which request was it, what failed and why, and what had already happened before the failure?
Q12. How many HTTP API routes does the API have? For PUT /api/v1/accounts/:id, which body type does it take and which of its fields are required or optional?
Q13. The logs show "No exchange rate has been found for EURCHF at 2024-03-01. Please complement market data for USDEUR and USDCHF." Where is this produced, under what condition, is it thrown, and which callers lead to it?
Q14. Which external services does the API call over HTTP (host and calling class)? For CoinGecko, which methods call it and on which paths?
Q15. Which functions in the API are recursive (call themselves, directly or through other functions)? For each, what stops the recursion, roughly how costly is it, and is any of them risky?
