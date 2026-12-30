"""Node.js rule pack (NestJS, Express, Fastify, Koa and the usual libraries): what the framework calls
(entry points) and what leaves the service (databases, caches, queues, HTTP, language models)."""
import re

NEST_VERBS = {"Get": "GET", "Post": "POST", "Put": "PUT", "Delete": "DELETE", "Patch": "PATCH", "All": "ANY",
              "Options": "OPTIONS", "Head": "HEAD", "Search": "SEARCH"}
LIFECYCLE = {"onModuleInit", "onApplicationBootstrap", "onModuleDestroy", "beforeApplicationShutdown", "onApplicationShutdown"}
CALLBACKS = {"CanActivate": ("GUARD", "canActivate"), "NestInterceptor": ("INTERCEPTOR", "intercept"),
             "NestMiddleware": ("MIDDLEWARE", "use"), "ExceptionFilter": ("FILTER", "catch"),
             "PipeTransform": ("PIPE", "transform"), "BaseExceptionFilter": ("FILTER", "catch"),
             "AuthGuard": ("GUARD", "canActivate"), "PassportStrategy": ("STRATEGY", "validate"),
             "ThrottlerGuard": ("GUARD", "canActivate"), "WorkerHost": ("QUEUE", "process"),
             "ExpressAdapter": ("MIDDLEWARE", ""), "OnModuleInit": ("INIT", "onModuleInit"),
             "NestModule": ("INIT", "configure")}

PRISMA_READ = {"findUnique", "findUniqueOrThrow", "findFirst", "findFirstOrThrow", "findMany", "count", "aggregate", "groupBy"}
PRISMA_WRITE = {"create", "createMany", "createManyAndReturn", "update", "updateMany", "updateManyAndReturn", "upsert", "delete", "deleteMany"}
PRISMA_OPS = PRISMA_READ | PRISMA_WRITE
PRISMA_RAW = {"$queryRaw", "$queryRawUnsafe", "$executeRaw", "$executeRawUnsafe", "$transaction", "$runCommandRaw"}
TYPEORM_OPS = {"find", "findOne", "findOneBy", "findBy", "findAndCount", "findAndCountBy", "findOneOrFail", "findOneByOrFail",
               "findByIds", "count", "countBy", "exist", "exists", "existsBy", "sum", "average", "minimum", "maximum",
               "save", "insert", "update", "upsert", "delete", "remove", "softDelete", "softRemove", "restore", "increment",
               "decrement", "query", "createQueryBuilder", "clear", "preload", "merge"}
MONGOOSE_OPS = {"find", "findOne", "findById", "findByIdAndUpdate", "findByIdAndDelete", "findByIdAndRemove",
                "findOneAndUpdate", "findOneAndDelete", "findOneAndRemove", "findOneAndReplace", "create", "insertMany",
                "updateOne", "updateMany", "replaceOne", "deleteOne", "deleteMany", "countDocuments",
                "estimatedDocumentCount", "exists", "aggregate", "distinct", "bulkWrite", "where", "paginate", "remove"}
SEQUELIZE_OPS = {"findAll", "findOne", "findByPk", "findOrCreate", "findAndCountAll", "findCreateFind", "create", "bulkCreate",
                 "update", "destroy", "upsert", "count", "max", "min", "sum", "increment", "decrement", "truncate", "restore"}
MONGO_OPS = {"find", "findOne", "insertOne", "insertMany", "updateOne", "updateMany", "replaceOne", "deleteOne", "deleteMany",
             "aggregate", "countDocuments", "distinct", "findOneAndUpdate", "findOneAndDelete", "bulkWrite", "createIndex"}
QUERY_END = {"then", "first", "select", "insert", "update", "del", "delete", "returning", "pluck", "count", "execute",
             "executeTakeFirst", "executeTakeFirstOrThrow", "where", "values", "set", "from", "into", "orderBy", "limit"}
KYSELY = {"selectFrom": "select", "insertInto": "insert", "updateTable": "update", "deleteFrom": "delete", "replaceInto": "insert"}
REDIS_OPS = {"get", "set", "del", "mget", "mset", "hget", "hset", "hgetall", "hdel", "hmset", "hmget", "incr", "incrby", "decr",
             "expire", "ttl", "keys", "scan", "exists", "setex", "setnx", "lpush", "rpush", "lpop", "rpop", "lrange", "sadd",
             "srem", "smembers", "zadd", "zrange", "zrem", "zrangebyscore", "publish", "subscribe", "unlink", "getdel",
             "getex", "pexpire", "eval", "multi", "pipeline", "json", "flushall", "flushdb", "reset", "wrap", "mdel",
             "hSet", "hGet", "hGetAll", "hDel", "sAdd", "sMembers", "zAdd", "zRange", "lPush", "rPush", "setEx", "setNX",
             "incrBy", "mGet", "mSet", "getDel", "store", "clear"}
REDIS_TYPES = {"Redis", "Cluster", "RedisClientType", "RedisClient", "RedisClusterType", "Cache", "Keyv", "RedisService"}
REDIS_SPECS = re.compile(r"^(ioredis|redis|@redis/|cache-manager|@nestjs/cache-manager|keyv|@keyv/|@liaoliaots/nestjs-redis|@nestjs-modules/ioredis|@upstash/redis)")
QUEUE_TYPES = {"Queue": ("bull", {"add", "addBulk"}), "FlowProducer": ("bull", {"add", "addBulk"}),
               "ClientProxy": ("msg", {"emit", "send"}), "ClientKafka": ("kafka", {"emit", "send"}),
               "ClientRMQ": ("rabbit", {"emit", "send"}), "Producer": ("kafka", {"send", "sendBatch"}),
               "Channel": ("rabbit", {"sendToQueue", "publish"}), "ConfirmChannel": ("rabbit", {"sendToQueue", "publish"}),
               "AmqpConnection": ("rabbit", {"publish", "request"}), "SQSClient": ("sqs", {"send"}),
               "SNSClient": ("sns", {"send"}), "PubSub": ("pubsub", {"publish", "topic"}), "Topic": ("pubsub", {"publish", "publishMessage"})}
EVENT_TYPES = {"EventEmitter2", "EventEmitter", "EventBus"}
HTTP_METHODS = {"get": "GET", "post": "POST", "put": "PUT", "delete": "DELETE", "patch": "PATCH", "head": "HEAD",
                "options": "OPTIONS", "request": "HTTP", "fetch": "HTTP"}
HTTP_TYPES = {"HttpService", "AxiosInstance", "AxiosStatic", "Axios", "Got", "KyInstance", "HttpClient", "Dispatcher", "Pool"}
HTTP_SPECS = re.compile(r"^(axios|got|node-fetch|cross-fetch|undici|ky|superagent|needle|request|@nestjs/axios|isomorphic-fetch|ofetch)$")
LLM_FUNCS = {"generateText", "streamText", "generateObject", "streamObject", "embed", "embedMany"}
LLM_SPECS = re.compile(r"^(ai|@ai-sdk/|openai|@anthropic-ai/sdk|@google/generative-ai|@google/genai|@langchain/|langchain|cohere-ai|@mistralai/)")
SQL_START = re.compile(r"^\s*(select|insert|update|delete|with|merge|replace)\b", re.I)


def first(v):
    if isinstance(v, list):
        return first(v[0]) if v else ""
    if isinstance(v, dict):
        return first(v.get("path") or v.get("value") or "")
    return v if isinstance(v, str) else ""


def join(*parts):
    segs = [str(p).strip("/") for p in parts if p and str(p).strip("/")]
    return "/" + "/".join(segs) if segs else "/"


def nest_version(v):
    if isinstance(v, list):
        v = v[0] if v else ""
    if isinstance(v, dict):
        v = v.get("value", "")
    v = str(v or "")
    return ("v" + v) if v and not v.startswith("{") and "NEUTRAL" not in v else ""


def entry_for(t, m, conf, consts=None):
    """Returns (kind, label) if the framework calls this method, else None. conf: app-wide prefix and URI version."""
    an = {a[0]: a[1] for a in m["annots"]}
    cls = {a[0]: a[1] for a in t["annots"]}
    rend = (lambda s: consts(s) if consts else s)
    if "Controller" in cls:
        for a, verb in NEST_VERBS.items():
            if a in an:
                c = cls["Controller"]
                base = first(c.get("path") or c.get("value"))
                ver = nest_version(an.get("Version", {}).get("value") if "Version" in an else (c.get("version") or conf.get("version")))
                p = first(an[a].get("value") or an[a].get("path"))
                return "http", f"{verb} {join(conf.get('prefix', ''), ver, rend(base), rend(p))}"
    for a, kind in (("MessagePattern", "MSG"), ("EventPattern", "EVENT")):
        if a in an:
            v = an[a].get("value")
            return ("queue" if kind == "MSG" else "event"), f"{kind} {rend(first(v) or (v if isinstance(v, str) else '') or str(v or m['name']))}"
    if "Processor" in cls:
        q = rend(first(cls["Processor"].get("value") or cls["Processor"].get("name")))
        if "Process" in an:
            job = rend(first(an["Process"].get("name") or an["Process"].get("value")))
            return "queue", f"BULL {q}" + (f" job {job}" if job else "")
        if m["name"] == "process" and "WorkerHost" in "".join(t["extends"]):
            return "queue", f"BULL {q}"
    if "OnQueueEvent" in an or "OnWorkerEvent" in an:
        return "queue", f"BULL event {first((an.get('OnQueueEvent') or an.get('OnWorkerEvent')).get('value'))}"
    if "Cron" in an:
        return "sched", f"SCHED cron={rend(first(an['Cron'].get('value')))}"
    if "Interval" in an:
        return "sched", f"SCHED every {first(an['Interval'].get('arg1') or an['Interval'].get('value'))}ms"
    if "Timeout" in an and "Processor" not in cls:
        return "sched", f"SCHED once after {first(an['Timeout'].get('arg1') or an['Timeout'].get('value'))}ms"
    if "OnEvent" in an:
        return "event", f"EVENT {rend(first(an['OnEvent'].get('value')))}"
    if "SubscribeMessage" in an:
        return "ws", f"WS {rend(first(an['SubscribeMessage'].get('value')))}"
    if "Resolver" in cls:
        for a in ("Query", "Mutation", "Subscription", "ResolveField"):
            if a in an:
                return "graphql", f"GRAPHQL {a} {first(an[a].get('name')) or m['name']}"
    if "Tool" in an or "McpTool" in an:
        return "tool", f"TOOL {first((an.get('Tool') or an.get('McpTool')).get('name')) or m['name']}"
    if m["name"] in LIFECYCLE and t["kind"] == "class":
        return "init", "INIT"
    return None


def callback_for(t, m, ext_supers):
    """Framework hooks: a guard's canActivate, an interceptor's intercept, a strategy's validate ..."""
    for s in ext_supers:
        b = re.sub(r"\(.*", "", s).split(".")[-1]
        hit = CALLBACKS.get(b)
        if hit and (not hit[1] or hit[1] == m["name"]):
            what = hit[0]
            if what == "INIT":
                return "init", "INIT"
            if what == "QUEUE":
                continue
            return "callback", f"{what} {t['name']}" + (" (every request)" if what in ("GUARD", "INTERCEPTOR", "MIDDLEWARE") else "")
    return None


def db_table(name):
    """prisma accessor 'accountBalance' -> 'AccountBalance'."""
    return name[:1].upper() + name[1:] if name else name


def sql_op(sql):
    """(table, verb) of a statement: what it does after its WITH clauses."""
    s = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S)
    v = s.split()[0].lower()
    if v == "with":
        ctes = {x.lower() for x in re.findall(r"(?:\bwith(?:\s+recursive)?|,)\s+([\w\"]+)\s*(?:\([^)]*\)\s*)?as\s+(?:not\s+materialized\s+|materialized\s+)?\(", s, re.I)}
        d, flat = 0, ""
        for ch in s:
            d += (ch == "(") - (ch == ")")
            flat += ch if d == 0 else " "
        m = re.search(r"\b(select|insert|update|delete)\b", flat, re.I)
        v = m.group(1).lower() if m else "select"
        body = flat[m.start():] if m else s
        t = sql_table(body)
        if t.lower() in ctes or t == "sql":
            t = next((x for x in re.findall(r"\b(?:from|into|update|join)\s+[\"`]?([\w.]+)", s, re.I) if x.lower() not in ctes), t)
        return t, v
    return sql_table(s), v


def sql_table(sql):
    m = re.search(r"\b(?:from|into|update|join)\s+[\"`]?([\w.]+)", sql, re.I)
    return m.group(1) if m else "sql"
