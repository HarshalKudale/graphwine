"""Spring wiring (@Bean factories, WebMvcConfigurer and other config overrides) is not an entry point;
controllers, listeners, schedules, filters and real framework callbacks still are.

Run: python tests/test_entries.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

PKG = os.path.join("src", "main", "java", "com", "x")

FILES = {
    "WebConfig.java": """package com.x;
import java.util.List;
import org.springframework.context.annotation.*;
import org.springframework.http.converter.HttpMessageConverter;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.web.servlet.config.annotation.*;
import com.fasterxml.jackson.databind.ObjectMapper;
@Configuration
public class WebConfig implements WebMvcConfigurer {
    @Bean
    public MappingJackson2HttpMessageConverter jacksonHttpMessageConverter(ObjectMapper om) {
        MappingJackson2HttpMessageConverter c = new MappingJackson2HttpMessageConverter(om);
        c.setPrettyPrint(Helper.pretty());
        return c;
    }
    @Bean
    public ObjectMapper objectMapper() { return Helper.mapper(); }
    @Override
    public void configureMessageConverters(List<HttpMessageConverter<?>> converters) {
        converters.add(jacksonHttpMessageConverter(objectMapper()));
    }
    @Override
    public void addInterceptors(InterceptorRegistry registry) {
        registry.addInterceptor(new AuthInterceptor());
    }
    @Scheduled(cron = "0 0 * * * *")
    public void nightly() { Helper.pretty(); }
}
""",
    "Helper.java": """package com.x;
import com.fasterxml.jackson.databind.ObjectMapper;
public class Helper {
    public static boolean pretty() { return Boolean.getBoolean("pretty"); }
    public static ObjectMapper mapper() { return new ObjectMapper(); }
}
""",
    "AuthInterceptor.java": """package com.x;
import org.springframework.web.servlet.HandlerInterceptor;
public class AuthInterceptor implements HandlerInterceptor {
    @Override
    public boolean preHandle(Object req, Object res, Object h) {
        return Helper.pretty();
    }
}
""",
    "SpringUtil.java": """package com.x;
import org.springframework.context.*;
import org.springframework.stereotype.Component;
@Component
public class SpringUtil implements ApplicationContextAware {
    private static ApplicationContext ctx;
    @Override
    public void setApplicationContext(ApplicationContext c) { ctx = c; Helper.pretty(); }
}
""",
    "Warmup.java": """package com.x;
import org.springframework.beans.factory.InitializingBean;
import org.springframework.boot.CommandLineRunner;
import org.springframework.stereotype.Component;
@Component
public class Warmup implements InitializingBean, CommandLineRunner {
    @Override
    public void afterPropertiesSet() { Helper.mapper(); }
    @Override
    public void run(String... args) { Helper.pretty(); }
}
""",
    "Denied.java": """package com.x;
import org.springframework.security.web.access.AccessDeniedHandler;
import org.springframework.stereotype.Component;
@Component
public class Denied implements AccessDeniedHandler {
    @Override
    public void handle(Object req, Object res, Object ex) { Helper.pretty(); }
    @Override
    public boolean isEnabled() {
        return true;
    }
}
""",
    "OrderController.java": """package com.x;
import org.springframework.web.bind.annotation.*;
@RestController
@RequestMapping("/orders")
public class OrderController {
    @GetMapping("/{id}")
    public String get(@PathVariable String id) { return String.valueOf(Helper.pretty()); }
    @org.springframework.kafka.annotation.KafkaListener(topics = "orders")
    public void onOrder(String m) { Helper.pretty(); }
    @org.springframework.context.event.EventListener
    public void onEvent(OrderPlaced e) { Helper.pretty(); }
}
""",
    "OrderPlaced.java": "package com.x;\npublic class OrderPlaced {}\n",
}


def gw(root, *args):
    r = subprocess.run([sys.executable, "-m", "graphwine", "-C", root, *args], capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise AssertionError(r.stdout + r.stderr)
    return r.stdout


class SpringEntries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = cls.root = cls.tmp.name
        for name, text in FILES.items():
            p = os.path.join(root, PKG, name)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(text)
        gw(root, "index", root)
        cls.entries = {e["label"]: e for e in json.loads(gw(root, "--json", "entries", "--all"))}
        cls.labels = "\n".join(cls.entries)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_real_entries_found(self):
        for want in ("GET /orders/{id}", "KAFKA orders", "EVENT OrderPlaced", "SCHED cron=", "RUNNER",
                     "INTERCEPTOR AuthInterceptor", "CALLBACK Denied.handle"):
            self.assertIn(want, self.labels)

    def test_after_properties_set_is_startup_work(self):
        self.assertEqual(sum(1 for l in self.entries if l == "INIT"), 1)

    def test_wiring_is_not_an_entry(self):
        for name in ("jacksonHttpMessageConverter", "objectMapper", "configureMessageConverters", "addInterceptors",
                     "setApplicationContext", "isEnabled"):
            self.assertNotIn(name, self.labels)
        self.assertNotIn("BEAN", self.labels)

    def test_beans_marked_and_not_loose(self):
        card = gw(self.root, "node", "WebConfig.jacksonHttpMessageConverter")
        self.assertIn("Spring @Bean factory", card)
        card = gw(self.root, "node", "WebConfig.configureMessageConverters")
        self.assertIn("Spring configuration", card)
        loose = gw(self.root, "loose", "--all")
        for name in ("jacksonHttpMessageConverter", "configureMessageConverters", "setApplicationContext"):
            self.assertNotIn(name, loose)
        self.assertIn("Spring config", gw(self.root, "stats"))


if __name__ == "__main__":
    unittest.main()
