"""Spring Boot rule pack: what the framework calls (entry points) and what leaves the service (externals)."""
import re

MAPPINGS = {"GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT", "DeleteMapping": "DELETE",
            "PatchMapping": "PATCH", "RequestMapping": None}
REPO_BASES = re.compile(r"^(Jpa|Crud|PagingAndSorting|ListCrud|ListPagingAndSorting|Mongo|Reactive\w*|R2dbc|"
                        r"Elasticsearch|Neo4j|Cassandra|Couchbase|Redis|Keyvalue|QuerydslPredicateExecutor|JpaSpecificationExecutor|)Repository$"
                        r"|^QuerydslPredicateExecutor$|^JpaSpecificationExecutor$|^BaseMapper$|^IService$")
READ = re.compile(r"^(find|get|read|query|search|stream|count|exists|select|load|fetch|list)")
WRITE = re.compile(r"^(save|insert|update|delete|remove|persist|merge|flush|create|upsert|batch)")
HTTP_VERBS = {"get": "GET", "post": "POST", "put": "PUT", "delete": "DELETE", "patch": "PATCH"}
REST_TEMPLATE = {"getForObject": "GET", "getForEntity": "GET", "postForObject": "POST", "postForEntity": "POST",
                 "postForLocation": "POST", "put": "PUT", "delete": "DELETE", "patchForObject": "PATCH",
                 "exchange": "HTTP", "execute": "HTTP"}
QUEUE_SENDERS = {"KafkaTemplate": ("kafka", {"send", "sendDefault"}),
                 "RabbitTemplate": ("rabbit", {"convertAndSend", "send", "convertSendAndReceive"}),
                 "AmqpTemplate": ("rabbit", {"convertAndSend", "send"}),
                 "JmsTemplate": ("jms", {"convertAndSend", "send"}),
                 "StreamBridge": ("stream", {"send"}),
                 "ApplicationEventPublisher": ("event", {"publishEvent"})}
WEB_CLIENTS = {"WebClient", "RestClient", "WebClient.Builder", "RestClient.Builder", "Builder"}
REDIS = {"RedisTemplate", "StringRedisTemplate", "ReactiveRedisTemplate", "ReactiveStringRedisTemplate"}
TEST_ANNOTS = {"Test", "ParameterizedTest", "RepeatedTest", "TestFactory", "TestTemplate"}
CONTROLLERS = {"RestController", "Controller"}


def first(v):
    if isinstance(v, list):
        return v[0] if v else ""
    return v or ""


def entry_for(t, m, class_annots):
    """Returns (kind, label) if the framework calls this method, else None."""
    an = {a[0]: a[1] for a in m["annots"]}
    cls = {a[0]: a[1] for a in class_annots}
    for a, verb in MAPPINGS.items():
        if a in an:
            args = an[a]
            p = first(args.get("value") or args.get("path"))
            base = first((cls.get("RequestMapping") or {}).get("value") or (cls.get("RequestMapping") or {}).get("path"))
            if verb is None:
                meth = first(args.get("method")) or "ANY"
                verb = str(meth).split(".")[-1]
            path = ("/" + "/".join(s.strip("/") for s in (base, p) if s and s.strip("/"))) or "/"
            return "http", f"{verb} {path}"
    if "FeignClient" in cls:
        return None
    for a, kind, keys in (("KafkaListener", "kafka", ("topics", "value", "topicPattern")),
                          ("RabbitListener", "rabbit", ("queues", "value")),
                          ("JmsListener", "jms", ("destination",)),
                          ("SqsListener", "sqs", ("value", "queueNames"))):
        if a in an:
            args = an[a]
            dest = next((first(args[k]) for k in keys if args.get(k)), m["name"])
            return "queue", f"{kind.upper()} {dest}"
    if "Scheduled" in an:
        args = an["Scheduled"]
        when = next((f"{k}={first(args[k])}" for k in ("cron", "fixedRate", "fixedDelay", "fixedRateString", "fixedDelayString") if args.get(k)), "")
        return "sched", f"SCHED {when}".strip()
    if "EventListener" in an or "TransactionalEventListener" in an:
        args = an.get("EventListener") or an.get("TransactionalEventListener") or {}
        ev = first(args.get("classes") or args.get("value")) or (m["params"][0][0] if m["params"] else "event")
        return "event", f"EVENT {str(ev).replace('.class', '')}"
    if "Tool" in an:
        return "tool", f"TOOL {first(an['Tool'].get('name')) or m['name']}"
    if m["name"] == "main" and "static" in m["mods"] and len(m["params"]) == 1:
        return "main", "MAIN"
    if "PostConstruct" in an:
        return "init", "INIT"
    return None


# Spring wiring: the container calls these once while it starts (or stops), to build or configure beans.
# They are not where a request, message or job starts, so they are not entry points.
CONFIG_CLASS = {"Configuration", "AutoConfiguration", "TestConfiguration", "SpringBootApplication", "EnableAutoConfiguration",
                "EnableWebMvc", "EnableWebFlux", "EnableWebSecurity", "EnableWebFluxSecurity", "EnableMethodSecurity",
                "EnableGlobalMethodSecurity", "EnableCaching", "EnableAsync", "EnableScheduling", "EnableTransactionManagement"}
CONFIG_SUPER = re.compile(r"(Configurer|ConfigurerAdapter|ConfigurationSupport|Customizer|Aware|PostProcessor|Initializer|"
                          r"ImportSelector|ImportBeanDefinitionRegistrar|Condition|FactoryBean|DisposableBean)$")
SETUP_METHODS = {("ConstraintValidator", "initialize")}


def config_role(t, m, ext_supers, override):
    """'bean' for a @Bean factory method, 'config' for Spring wiring the container calls at startup, else None."""
    if any(a[0] == "Bean" for a in m["annots"]):
        return "bean"
    if not override:
        return None
    bases = {re.sub(r"[<(].*", "", s).split(".")[-1] for s in ext_supers}
    if any((b, m["name"]) in SETUP_METHODS for b in bases):
        return "config"
    if {a[0] for a in t["annots"]} & CONFIG_CLASS and not any(b.endswith("Filter") for b in bases):
        return "config"
    if any(CONFIG_SUPER.search(b) for b in bases):
        return "config"
    return None


def is_repo_iface(t, ext_supers):
    an = {a[0] for a in t["annots"]}
    if t["kind"] != "interface":
        return False
    if an & {"Repository", "Mapper", "RepositoryDefinition"}:
        return True
    return any(REPO_BASES.match(s) for s in ext_supers)


def is_mapstruct(t):
    """A MapStruct @Mapper converts objects in memory; it is not a MyBatis mapper and touches no table."""
    if t.get("lang") == "ts":
        return False
    if any(i.startswith("org.mapstruct") for i in t.get("imports", ())):
        return True
    m = next((a for a in t["annots"] if a[0] == "Mapper"), None)
    return bool(m and set(m[1] or {}) & {"componentModel", "uses", "unmappedTargetPolicy", "config", "imports", "injectionStrategy"})


def db_verb(name):
    name = name.lstrip("$")
    if name in ("add", "aadd", "asave", "adelete", "acreate", "get_or_create", "update_or_create", "bulk_create", "bulk_update"):
        return "writes"
    if name in ("filter", "exclude", "all", "values", "values_list", "annotate", "order_by", "last", "latest", "earliest", "in_bulk", "only",
                "aget", "afirst", "scalar", "get_or_404", "first_or_404", "raw", "refresh_from_db", "paginate"):
        return "reads"
    if re.search(r"And(Update|Delete|Remove|Replace)$", name) or re.match(r"^(destroy|bulk|increment|decrement|truncate|restore|"
                                                                            r"replace|executeRaw|softDelete|softRemove|del$|set$|values$|connectOrCreate)", name):
        return "writes"
    if re.match(r"^(aggregate|groupBy|distinct|queryRaw|first$|pluck|where$|countDocuments|estimated|exist|sum$|average|"
                r"minimum|maximum|max$|min$|select)", name):
        return "reads"
    if READ.match(name):
        return "reads"
    if WRITE.match(name):
        return "writes"
    return "uses"
