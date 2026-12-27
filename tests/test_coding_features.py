"""Features for coding work, not only lookups: data types and their fields (gw type, gw field), every place to edit
when a function changes (gw sites), calls between services followed into the service that answers (gw trace, callers,
impact), the command that runs the tests gw names, and Spring config keys with their values and readers (gw config).

Run: python tests/test_coding_features.py
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_agent_paths import run, write  # noqa: E402

J = os.path.join("src", "main", "java", "com", "shop")
T = os.path.join("src", "test", "java", "com", "shop")
POM = "<project><modelVersion>4.0.0</modelVersion><artifactId>{}</artifactId></project>\n"

MODEL = {
    "BaseEntity.java": """package com.shop;
import lombok.Data;
@Data
public class BaseEntity {
    @Column(name = "create_time")
    private java.sql.Timestamp createTime;
}
""",
    "Order.java": """package com.shop;
import lombok.Getter;
import lombok.Setter;
import lombok.Builder;
@Entity
@Getter
@Setter
@Builder
@Table(name = "shop_order")
public class Order extends BaseEntity {
    private Long id;
    @Column(name = "order_status")
    private Integer status;
    private String note;
}
""",
    "OrderDto.java": """package com.shop;
import lombok.Data;
@Data
public class OrderDto {
    private Long id;
    private Integer status;
    private String note;
}
""",
    "OrderMapper.java": """package com.shop;
public interface OrderMapper extends BaseMapper<OrderDto, Order> { }
""",
    "Point.java": """package com.shop;
public record Point(int x, int y) { }
""",
}

ORDERS = {
    "OrdersApp.java": """package com.shop;
@SpringBootApplication
public class OrdersApp { public static void main(String[] a) { } }
""",
    "OrderRepository.java": """package com.shop;
public interface OrderRepository extends JpaRepository<Order, Long> { }
""",
    "StockClient.java": """package com.shop;
@FeignClient(name = "stock-service", path = "/stock")
public interface StockClient {
    @RequestMapping(method = RequestMethod.PUT, value = "/items/{id}")
    void reserve(@PathVariable("id") Long id, Order order);
}
""",
    "OrderService.java": """package com.shop;
public interface OrderService {
    void update(Order order, String note);
}
""",
    "OrderServiceImpl.java": """package com.shop;
@Service
public class OrderServiceImpl implements OrderService {
    private final OrderRepository repo;
    private final StockClient stock;
    @Value("${shop.max-items:10}")
    private int maxItems;
    public OrderServiceImpl(OrderRepository repo, StockClient stock) { this.repo = repo; this.stock = stock; }
    @Override
    public void update(Order order, String note) {
        Order o = repo.findById(order.getId()).orElse(null);
        o.setStatus(order.getStatus());
        o.setNote(note);
        if (o.getNote().length() > maxItems) { return; }
        repo.save(o);
        stock.reserve(o.getId(), o);
    }
    public Order make(Long id) {
        return Order.builder().id(id).status(1).build();
    }
    public int across(Point p) { return p.x(); }
}
""",
    "ShopProperties.java": """package com.shop;
@Data
@ConfigurationProperties(prefix = "shop")
public class ShopProperties {
    private boolean singleLogin = false;
    private Limits limits = new Limits();
    @Data
    public static class Limits { private int perDay = 5; }
}
""",
    "OrderController.java": """package com.shop;
@RestController
@RequestMapping("/orders")
public class OrderController {
    private final OrderService service;
    private final ShopProperties props;
    public OrderController(OrderService service, ShopProperties props) { this.service = service; this.props = props; }
    @PutMapping("/{id}")
    public void update(@PathVariable Long id, @RequestBody Order order) {
        if (props.isSingleLogin() && props.getLimits().getPerDay() > 1) { }
        service.update(order, "x");
    }
    @PostMapping
    public Order create(@RequestBody Long id) {
        return ((OrderServiceImpl) service).make(id);
    }
}
""",
}

ORDERS_TESTS = {
    "OrderServiceImplTest.java": """package com.shop;
import org.junit.jupiter.api.Test;
public class OrderServiceImplTest {
    @Test
    public void updatesNote() { new OrderServiceImpl(null, null).update(null, "n"); }
    @Test
    public void verifiesMock() {
        OrderService svc = org.mockito.Mockito.mock(OrderService.class);
        verify(svc, never()).update(any(), anyString());
        doNothing().when(svc).update(null, "z");
    }
}
""",
}

STOCK = {
    "StockApp.java": """package com.shop;
@SpringBootApplication
public class StockApp { public static void main(String[] a) { } }
""",
    "ItemRepository.java": """package com.shop;
public interface ItemRepository extends JpaRepository<Item, Long> { }
""",
    "Item.java": """package com.shop;
@Data
public class Item { private Long id; private int left; }
""",
    "StockController.java": """package com.shop;
@RestController
@RequestMapping("/items")
public class StockController {
    private final ItemRepository items;
    public StockController(ItemRepository items) { this.items = items; }
    @PutMapping("/{id}")
    public void reserve(@PathVariable Long id) { items.save(items.findById(id).orElse(null)); }
    @GetMapping("/{id}")
    public Item get(@PathVariable Long id) { return items.findById(id).orElse(null); }
}
""",
}


class CodingFeatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = cls.root = cls.tmp.name
        os.makedirs(os.path.join(root, ".git"))
        write(root, "", {"pom.xml": POM.format("shop").replace("</project>", "<properties><skipTests>true</skipTests></properties></project>"), "orders/pom.xml": POM.format("orders"), "model/pom.xml": POM.format("model"),
                         "stock/pom.xml": POM.format("stock")})
        write(root, os.path.join("model", J), MODEL)
        write(root, os.path.join("orders", J), ORDERS)
        write(root, os.path.join("orders", T), ORDERS_TESTS)
        write(root, os.path.join("stock", J), STOCK)
        write(root, os.path.join("orders", "src", "main", "resources"), {
            "application.yml": "spring:\n  application:\n    name: orders-service\nshop:\n  single-login: true\n  limits:\n    per-day: 3\n",
            "application-prod.yml": "shop:\n  max-items: 50\n"})
        write(root, os.path.join("stock", "src", "main", "resources"), {
            "application.yml": "spring:\n  application:\n    name: stock-service\nserver:\n  servlet:\n    context-path: /stock\n"})
        run(root, "index", "orders", "--lib", "model")
        run(root, "index", "stock", "--lib", "model")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    # ---- types and fields ----
    def test_entity_in_shared_module_is_found(self):
        out = run(self.root, "-C", "orders", "find", "Order")
        self.assertIn("class Order ", out)

    def test_type_card(self):
        out = run(self.root, "-C", "orders", "type", "Order")
        self.assertIn("table shop_order", out)
        self.assertIn("Integer status [order_status]", out)
        self.assertIn("from BaseEntity", out)            # inherited fields
        self.assertIn("createTime [create_time]", out)
        self.assertIn("stored by: OrderRepository", out)
        self.assertIn("converted by: OrderMapper", out)
        self.assertIn("same fields in: OrderDto", out)
        self.assertIn("PUT /orders/{id}", out)           # an API that takes it

    def test_field_reads_and_writes_through_lombok(self):
        out = run(self.root, "-C", "orders", "field", "Order.note")
        self.assertRegex(out, r"writes 1:\n  \S*OrderServiceImpl.java:\d+  OrderServiceImpl.update  o.setNote\(note\);  <PUT /orders/\{id\}>")
        self.assertIn("o.getNote().length()", out)
        self.assertIn("same field in: OrderDto.note", out)
        self.assertIn("grep -rnw -e note .", out)

    def test_builder_and_record_accessors(self):
        out = run(self.root, "-C", "orders", "field", "Order.status")
        self.assertIn("Order.builder().id(id).status(1).build()", out)   # builder write
        self.assertIn("column order_status", out)
        out = run(self.root, "-C", "orders", "field", "Point.x")
        self.assertIn("return p.x();", out)

    def test_ls_fields_works_for_shared_module_entity(self):
        out = run(self.root, "-C", "orders", "ls", "OrderDto", "--fields")
        self.assertIn("String note", out)

    # ---- edit sites ----
    def test_sites_lists_declarations_and_call_code(self):
        out = run(self.root, "-C", "orders", "sites", "OrderService.update")
        self.assertIn("[interface]", out)
        self.assertIn("OrderServiceImpl.update", out)
        self.assertRegex(out, r"OrderController.java:\d+  OrderController.update  service.update\(order, \"x\"\);  <PUT /orders/\{id\}>")
        self.assertIn("in tests (3", out)       # a direct call, plus verify(mock).update(..) and doNothing().when(mock).update(..)
        self.assertIn("verify(svc, never()).update(any(), anyString());", out)

    # ---- across services ----
    def test_feign_request_mapping_method_and_path(self):
        out = run(self.root, "-C", "orders", "ext", "http")
        self.assertIn("PUT stock-service/stock/items/{id}", out)

    def test_trace_follows_http_into_the_other_service(self):
        out = run(self.root, "-C", "orders", "trace", "PUT /orders/{id}")
        self.assertIn("→ [stock] PUT /items/{id}  StockController.reserve", out)
        self.assertIn("ItemRepository.save", out)
        self.assertNotIn("GET /items/{id}", out)
        out = run(self.root, "-C", "orders", "trace", "PUT /orders/{id}", "--local")
        self.assertNotIn("StockController", out)

    def test_route_callers_include_other_services(self):
        out = run(self.root, "-C", "stock", "impact", "StockController.reserve")
        self.assertIn("called over HTTP from other services (1)", out)
        self.assertIn("[orders] OrderServiceImpl.update", out)
        self.assertIn("<PUT /orders/{id}>", out)
        out = run(self.root, "-C", "stock", "callers", "StockController.get")
        self.assertNotIn("over HTTP", out)
        doc = json.loads(run(self.root, "-C", "stock", "--json", "callers", "StockController.reserve"))
        self.assertEqual(doc["remote_callers"][0]["service"], "orders")

    # ---- tests and how to run them ----
    def test_tests_print_a_run_command(self):
        out = run(self.root, "-C", "orders", "tests", "OrderServiceImpl.update")
        self.assertIn("run: mvn -q -pl orders -am test -DskipTests=false -Dtest='OrderServiceImplTest#updatesNote+verifiesMock' -Dsurefire.failIfNoSpecifiedTests=false", out)

    # ---- config ----
    def test_config_keys_values_and_readers(self):
        out = run(self.root, "-C", "orders", "config")
        self.assertIn("shop.single-login  application.yml:5 = true", out)
        self.assertIn("read by OrderController.update", out)
        self.assertIn("shop.limits.per-day  application.yml:7 = 3", out)
        self.assertIn("shop.max-items (default 10)  application-prod.yml:2 = 50", out)
        self.assertIn("read by OrderServiceImpl.update", out)
        out = run(self.root, "-C", "orders", "config", "per-day")
        self.assertNotIn("single-login", out)


if __name__ == "__main__":
    unittest.main()
