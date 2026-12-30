"""What an agent sees when it runs gw from a repo root: paths it can open, and answers without -C when the repo has
several services. Also: composed route annotations, Spring events, MapStruct, constants in URLs, proxy stack frames.

Run: python tests/test_agent_paths.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join("src", "main", "java", "com", "x")

COMMON = {  # a shared module both services use, as in a Maven multi-module repo
    "Consts.java": """package com.x;
public final class Consts {
    public static final String BASE = "/api/v2";
    public static final String USERS = BASE + "/users";
}
""",
    "Anon.java": """package com.x;
import java.lang.annotation.*;
import org.springframework.core.annotation.AliasFor;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestMethod;
@Target(ElementType.METHOD)
@Retention(RetentionPolicy.RUNTIME)
@RequestMapping(method = RequestMethod.POST)
public @interface Anon {
    @AliasFor(annotation = RequestMapping.class)
    String[] value() default {};
}
""",
    "Cache.java": """package com.x;
public class Cache {
    public void del(String key) { }
    public void del(java.util.List<String> keys) { }
}
""",
}

COMMON["TokenFilter.java"] = """package com.x;
import org.springframework.web.filter.GenericFilterBean;
public class TokenFilter extends GenericFilterBean {
    private final Cache cache = new Cache();
    @Override
    public void doFilter(Object req, Object res, Object chain) { cache.del("session"); }
}
"""

COMMON_TESTS = {"CacheTest.java": """package com.x;
import org.junit.jupiter.api.Test;
public class CacheTest {
    @Test
    public void filterDropsSession() { new TokenFilter().doFilter(null, null, null); }
}
"""}

APP = {
    "AuthController.java": """package com.x;
import org.springframework.web.bind.annotation.*;
import org.springframework.context.ApplicationEventPublisher;
@RestController
@RequestMapping("/auth")
public class AuthController {
    private final ApplicationEventPublisher publisher;
    private final Cache cache;
    private final UserMapper userMapper;
    private final Remote remote;
    public AuthController(ApplicationEventPublisher p, Cache c, UserMapper m, Remote r) { publisher = p; cache = c; userMapper = m; remote = r; }
    @Anon("/login")
    public String login(String name) {
        cache.del(name);
        publisher.publishEvent(new LoggedIn(name));
        remote.users();
        return userMapper.toDto(name);
    }
    @GetMapping("/bulk")
    public void bulk(java.util.List<String> names) { cache.del(names); FileUtil.del(names); }
}
""",
    "LoggedIn.java": """package com.x;
public class LoggedIn { public LoggedIn(String n) { } }
""",
    "AuditListener.java": """package com.x;
import org.springframework.context.event.EventListener;
import org.springframework.stereotype.Component;
@Component
public class AuditListener {
    private final AuditRepository repo;
    public AuditListener(AuditRepository r) { repo = r; }
    @EventListener
    public void onLogin(LoggedIn e) { repo.save(e); }
}
""",
    "AuditRepository.java": """package com.x;
import org.springframework.data.jpa.repository.JpaRepository;
public interface AuditRepository extends JpaRepository<LoggedIn, Long> { }
""",
    "UserMapper.java": """package com.x;
import org.mapstruct.Mapper;
@Mapper(componentModel = "spring")
public interface UserMapper { String toDto(String s); }
""",
    "Remote.java": """package com.x;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.web.client.RestTemplate;
@Service
public class Remote {
    private final RestTemplate rest = new RestTemplate();
    @Value("${users.base-url}")
    private String baseUrl;
    public String users() {
        rest.getForObject(baseUrl + Consts.USERS, String.class);
        return rest.getForObject(Consts.USERS + "/me", String.class);
    }
}
""",
    "App.java": """package com.x;
import org.springframework.boot.autoconfigure.SpringBootApplication;
@SpringBootApplication
public class App { public static void main(String[] a) { } }
""",
}

OTHER = {
    "Jobs.java": """package com.y;
import org.springframework.scheduling.annotation.Scheduled;
public class Jobs {
    @Scheduled(fixedRate = 1000)
    public void tick() { }
}
""",
}


def run(cwd, *args, stdin=None, ok=True):
    env = dict(os.environ, PYTHONPATH=HERE + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-m", "graphwine", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", env=env, input=stdin)
    if ok and r.returncode:
        raise AssertionError(r.stdout + r.stderr)
    return r.stdout


def write(root, rel, files):
    for name, text in files.items():
        p = os.path.join(root, rel, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)


class AgentAtRepoRoot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = cls.root = cls.tmp.name
        write(root, os.path.join("common", J), COMMON)
        write(root, os.path.join("app", J), APP)
        write(root, os.path.join("other", J.replace("x", "y")), OTHER)
        write(root, os.path.join("common", "src", "test", "java", "com", "x"), COMMON_TESTS)
        write(root, os.path.join("app", "src", "test", "java", "com", "x"), {"LoginTest.java": """package com.x;
import org.junit.jupiter.api.Test;
public class LoginTest {
    @Test
    public void loginWorks() { new AuthController(null, null, null, null).login("a"); }
    @Test
    public void loginFails() { new AuthController(null, null, null, null).login("b"); }
}
"""})
        run(root, "index", "app", "--lib", "common")
        run(root, "index", "other")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_paths_open_from_repo_root(self):
        out = run(self.root, "node", "Cache.del")
        self.assertIn("common/src/main/java/com/x/Cache.java:", out)
        self.assertNotIn("../common", out)
        for line in out.splitlines():
            if ".java:" in line and "/" in line.split()[0]:
                self.assertTrue(os.path.exists(os.path.join(self.root, line.split()[0].rsplit(":", 1)[0])), line)
        d = json.loads(run(self.root, "--json", "node", "AuthController.login"))
        self.assertEqual(d[0]["path"], "app/src/main/java/com/x/AuthController.java")
        self.assertTrue(os.path.exists(os.path.join(self.root, d[0]["path"])))

    def test_paths_from_inside_service(self):
        out = run(os.path.join(self.root, "app"), "node", "Cache.del")
        self.assertIn("../common/src/main/java/com/x/Cache.java:", out)

    def test_no_C_needed_with_several_indexes(self):
        out = run(self.root, "callers", "AuthController.login")
        self.assertTrue(out.startswith("[app]"), out)
        out = run(self.root, "node", "Jobs.tick")
        self.assertTrue(out.startswith("[other]"), out)
        both = run(self.root, "entries")
        self.assertIn("[app]", both)
        self.assertIn("[other]", both)
        miss = run(self.root, "node", "NoSuch", ok=False)
        self.assertIn("not in any of the 2 indexes", miss)
        d = json.loads(run(self.root, "--json", "stats"))
        self.assertEqual(sorted(x["index"] for x in d["indexes"]), ["app", "other"])

    def test_grep_hits_from_root(self):
        out = run(self.root, "at", stdin="app/src/main/java/com/x/Remote.java:12:        rest.getForObject(baseUrl + Consts.USERS, String.class);\n")
        self.assertIn("Remote.users", out)
        self.assertIn("[app]", out)

    def test_overloads_answer_together(self):
        out = run(self.root, "callers", "Cache.del")
        self.assertIn("del(String key)", out)
        self.assertIn("List<String> keys)", out)
        self.assertIn("AuthController.login", out)
        self.assertIn("AuthController.bulk", out)
        src = run(self.root, "src", "Cache.del", "Remote.users")
        self.assertEqual(src.count("// common/src/main/java/com/x/Cache.java"), 2)
        self.assertIn("// app/src/main/java/com/x/Remote.java", src)

    def test_static_library_calls_not_listed_as_unresolved(self):
        out = run(self.root, "callers", "Cache.del")
        self.assertNotIn("FileUtil.del", out)

    def test_composed_mapping_annotation_is_a_route(self):
        out = run(self.root, "apis")
        self.assertIn("POST /auth/login", out)

    def test_event_reaches_listener(self):
        out = run(self.root, "trace", "POST /auth/login")
        self.assertIn("EVENT LoggedIn", out)
        self.assertIn("AuditListener.onLogin", out)
        self.assertIn("AuditRepository.save", out)
        ent = run(self.root, "entries")
        self.assertIn("EVENT LoggedIn", ent)  # still its own entry point

    def test_filter_in_shared_module_called_by_a_test_is_still_an_entry(self):
        out = run(self.root, "entries")
        self.assertIn("FILTER TokenFilter (every request)", out)

    def test_shared_module_tests_count(self):
        out = run(self.root, "tests", "TokenFilter.doFilter")
        self.assertIn("CacheTest.filterDropsSession", out)

    def test_mapstruct_is_not_a_table(self):
        out = run(self.root, "ext")
        self.assertNotIn("UserMapper", out)
        self.assertIn("AuditRepository", out)

    def test_constants_and_value_in_urls(self):
        out = run(self.root, "ext", "http")
        self.assertIn("${users.base-url}/api/v2/users", out)
        self.assertIn("/api/v2/users/me", out)
        self.assertNotIn("{Consts.USERS}", out)

    def test_find_counts_tests_instead_of_listing(self):
        out = run(self.root, "find", "login")
        self.assertIn("AuthController.login", out)
        self.assertNotIn("loginWorks", out)
        self.assertIn("+3 tests (gw find login --kind test", out)  # the test class and its two methods
        self.assertIn("loginWorks", run(self.root, "find", "login", "--kind", "test"))

    def test_stack_skips_proxy_frames(self):
        trace = "\n".join([
            "java.lang.IllegalStateException: boom",
            "\tat com.x.Remote.users(Remote.java:12)",
            "\tat com.x.Remote$$SpringCGLIB$$0.users(<generated>)",
            "\tat com.x.AuthController.login(AuthController.java:16)",
            "\tat java.base/jdk.internal.reflect.DirectMethodHandleAccessor.invoke(DirectMethodHandleAccessor.java:103)",
        ])
        out = run(os.path.join(self.root, "app"), "stack", trace)
        self.assertNotIn(":0", out)
        self.assertNotIn("jdk.internal", out)
        self.assertIn("AuthController.login", out)
        self.assertIn("POST /auth/login", out)


if __name__ == "__main__":
    unittest.main()
