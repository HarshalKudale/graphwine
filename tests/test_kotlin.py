"""Kotlin: Spring next to Java files, extension and top-level functions, scope functions, inferred types, Ktor routes."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_agent_paths import run, write  # noqa: E402

M = "src/main/kotlin/shop/"
SPRING = {
    "pom.xml": "<project><artifactId>shop</artifactId></project>",
    "src/main/java/shop/Audit.java": '''package shop;
public class Audit {
    public void log(String s) { }
    public void ping(Order o) { o.total(); TextKt.slug("x"); }
}
''',
    M + "Order.kt": '''package shop

@Entity
@Table(name = "orders")
class Order(@Id val id: Long, var state: String = "new", @Column(name = "zip_code") var zip: String?) {
    val lines: MutableList<Line> = mutableListOf()
    fun total(): Int = lines.sumOf { it.price() }
    companion object {
        fun empty(): Order = Order(0, zip = null)
    }
}

data class Line(val sku: String, val cents: Int) {
    fun price() = cents
}

interface OrderRepository : JpaRepository<Order, Long> {
    fun findByState(state: String): List<Order>
}
''',
    M + "Text.kt": '''package shop

const val BASE = "/api"

fun slug(s: String) = s.lowercase()

fun Order.label(): String = slug(state)

fun Order.describe(sep: String): String = label() + sep
''',
    M + "OrderController.kt": '''package shop

import org.springframework.web.bind.annotation.*

/** Orders over HTTP. */
@RestController
@RequestMapping("$BASE/orders")
class OrderController(private val repo: OrderRepository, private val audit: Audit?) {

    private val clock by lazy { Clock() }

    @GetMapping("/{id}")
    fun one(@PathVariable id: Long): String {
        val order = repo.findById(id).orElseThrow { NotFound("no order $id") }
        audit?.log("read ${order.label()}")
        order.lines.filter { it.cents > 0 }.forEach { line -> line.price() }
        return order.also { it.total() }.describe(", ")
    }

    @PostMapping
    fun create(@RequestBody o: Order) = clock.tick().let { repo.save(o) }

    @DeleteMapping("/{id}")
    fun drop(@PathVariable id: Long) {
        if (id > 0) Order.empty().apply { total() }
    }
}

class NotFound(m: String) : RuntimeException(m)

class Clock { fun tick(): Int { return 1 } }
''',
    "src/test/kotlin/shop/OrderTest.kt": '''package shop

class OrderTest(private val mockMvc: MockMvc) {
    @Test
    fun `reads one order`() {
        mockMvc.perform(get("/api/orders/3"))
    }

    @Test
    fun totals() { Order.empty().total() }
}
''',
}
KTOR = {
    "build.gradle.kts": "",
    "src/main/kotlin/Db.kt": "package app.db\n\nobject Db {\n    suspend fun <T> dbQuery(block: suspend () -> T): T = block()\n}\n",
    "src/main/kotlin/App.kt": '''import io.ktor.server.application.*
import io.ktor.server.routing.*

import app.db.Db.dbQuery

object Users : IntIdTable() {
    val name = varchar("name", 50)
}

fun main() {
    embeddedServer(Netty, port = 8080, module = Application::module).start()
}

fun Application.module() {
    val service = UserService()
    routing {
        get("/health") { call.respondText("ok") }
        route("/v1") {
            users(service)
        }
    }
}

fun Route.users(service: UserService) {
    route("/users") {
        get("{id}") { call.respond(service.one(1)) }
        post { service.add() }
    }
}

class UserService {
    private val client = HttpClient(CIO)
    fun one(id: Int) = Users.select { Users.name eq "x" }
    suspend fun add() { dbQuery { Users.insert { } }; client.post("https://mail.example.com/send") }
}
''',
}


class KotlinTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        for name, files in (("spring", SPRING), ("ktor", KTOR)):
            root = os.path.join(cls.tmp.name, name)
            write(root, "", files)
            setattr(cls, name, root)
            run(root, "index", ".")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_spring(self):
        out = run(self.spring, "entries")
        for want in ("GET /api/orders/{id}", "POST /api/orders", "DELETE /api/orders/{id}"):
            self.assertIn(want, out)
        out = run(self.spring, "trace", "GET /api/orders/{id}")
        for want in ("OrderRepository.findById", "Audit.log", "TextKt.label", "TextKt.slug", "Line.price", "Order.total", "TextKt.describe"):
            self.assertIn(want, out)
        self.assertIn("Clock.tick", run(self.spring, "trace", "POST /api/orders"))
        self.assertIn("Order.empty", run(self.spring, "trace", "DELETE /api/orders/{id}"))

    def test_java_and_kotlin_call_each_other(self):
        self.assertIn("Audit.ping", run(self.spring, "callers", "Order.total"))
        self.assertIn("Audit.ping", run(self.spring, "callers", "TextKt.slug"))
        self.assertIn("OrderController.one", run(self.spring, "callers", "Audit.log"))

    def test_fields_signatures_tests(self):
        out = run(self.spring, "type", "shop.Order")
        self.assertIn("[zip_code]", out)
        self.assertIn("orders", out)
        self.assertIn("one(id: Long): String", run(self.spring, "node", "OrderController.one"))
        out = run(self.spring, "tests", "OrderController.one")
        self.assertIn("reads one order", out)

    def test_ktor(self):
        out = run(self.ktor, "entries")
        for want in ("GET /health", "GET /v1/users/{id}", "POST /v1/users", "MAIN"):
            self.assertIn(want, out)
        self.assertIn("Users.select", run(self.ktor, "trace", "GET /v1/users/{id}"))
        out = run(self.ktor, "trace", "POST /v1/users")
        self.assertIn("Users.insert", out)
        self.assertIn("Db.dbQuery", out)
        self.assertIn("https://mail.example.com/send", out)


if __name__ == "__main__":
    unittest.main()
