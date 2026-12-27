# Coding tasks (December 27, 2026)

Q1 (eladmin, add a field): Add a new String field `remark` to departments (the Dept entity) so it is stored in the database, returned by the department APIs and changed by PUT /api/dept. Don't edit files. List every file and line you would change (entity, DTOs, mapper, the service code that copies fields on update, SQL schema), and which endpoints and tests are affected.

Q2 (piggymetrics, request across services): Trace a request to account-service's PUT /current (PUT /accounts/current through the gateway) across services: every service and handler it reaches, and every database it reads or writes, with file:line for each hop.

Q3 (eladmin, signature change): Change the 3-argument overload RedisUtils.set(String key, Object value, long time) so `time` becomes a java.time.Duration. List its declaration and every call site of that overload (not the 2- or 4-argument ones), in main code and tests, as file:line with the current code, and the endpoints or jobs that reach those call sites.

Q4 (eladmin, config): Which configuration keys control login rate limiting and single login? For each key, give where it is set (file:line and value, per profile file) and which functions and endpoints read it.

Q5 (eladmin, tests): You changed DeptServiceImpl.update. Which tests exercise it, and what is the exact command to run just those tests?
