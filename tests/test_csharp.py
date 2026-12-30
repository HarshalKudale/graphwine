"""C#: controllers, minimal APIs, Razor Pages, mediator handlers, EF Core, partial classes, extension methods."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_agent_paths import run, write  # noqa: E402

FILES = {
    "Shop.sln": "",
    "src/Api/Api.csproj": '<Project Sdk="Microsoft.NET.Sdk.Web"></Project>',
    "src/Api/Program.cs": '''using Shop.Api;

var builder = WebApplication.CreateBuilder(args);
builder.Services.AddScoped<IPricer, Pricer>();
var app = builder.Build();
var v1 = app.MapGroup("/v1").RequireAuthorization();
v1.MapGet("/ping/{id:int}", (int id, IPricer pricer) => pricer.Price(id));
v1.MapStock();
app.Run();
''',
    "src/Api/Stock.cs": '''namespace Shop.Api;

public static class StockEndpoints
{
    public static void MapStock(this IEndpointRouteBuilder routes)
    {
        var g = routes.MapGroup("stock");
        g.MapPost("/", Add);
    }

    static async Task<IResult> Add(Order o, ShopDb db)
    {
        db.Orders.Add(o);
        await db.SaveChangesAsync();
        return Results.Ok(o.Label("x"));
    }

    public static string Label(this Order o, string sep) => o.Name + sep;
}
''',
    "src/Api/OrdersController.cs": '''using MediatR;
using Shop.Core;

namespace Shop.Api;

/// <summary>Orders.</summary>
[ApiController]
[Route("api/[controller]")]
public partial class OrdersController(IMediator mediator, ILogger<OrdersController> log) : ControllerBase
{
    [HttpGet("{id:int}")]
    public async Task<ActionResult<Order>> Get(int id)
    {
        var order = await mediator.Send(new GetOrder(id));
        if (order is null) return Fail();
        foreach (var l in order.Lines) l.Total();
        order.Lines.Where(x => x.Qty > 0).Select(x => x.Item).ToList().ForEach(i => i.Touch());
        return order;
    }
}
''',
    "src/Api/OrdersController.Helpers.cs": '''namespace Shop.Api;

public partial class OrdersController
{
    private ActionResult Fail() { log.LogWarning("missing"); return NotFound(); }
}
''',
    "src/Api/Pages/Cart/Index.cshtml.cs": '''namespace Shop.Api.Pages.Cart;

public class IndexModel : PageModel
{
    private readonly IPricer _pricer;
    public IndexModel(IPricer pricer) { _pricer = pricer; }
    public void OnGet(int id) { _pricer?.Price(id); }
}
''',
    "src/Core/Core.cs": '''namespace Shop.Core;

public record GetOrder(int Id) : IRequest<Order?>;

public class GetOrderHandler : IRequestHandler<GetOrder, Order?>
{
    private readonly ShopDb _db;
    public GetOrderHandler(ShopDb db) => _db = db;
    public async Task<Order?> Handle(GetOrder q, CancellationToken ct)
        => await _db.Orders.Include(o => o.Lines).FirstOrDefaultAsync(o => o.Id == q.Id, ct);
}

public class ShopDb : DbContext { public DbSet<Order> Orders => Set<Order>(); }

public class Order
{
    public int Id { get; set; }
    public string Name { get; init; } = "";
    public List<Line> Lines { get; } = new();
}

public class Line
{
    public int Qty; public Item Item { get; set; }
    public int Total() => Qty * 2;
}

public class Item { public void Touch() { } }

public interface IPricer { int Price(int id); }

public class Pricer(HttpClient http) : IPricer
{
    public int Price(int id) { http.GetAsync($"https://prices.example.com/{id}"); return new Order { Name = "n" }.Id; }
}
''',
    "src/Api/GlobalUsings.cs": "global using Shop.Core;\n",
    "tests/Api.Tests/Api.Tests.csproj": "<Project></Project>",
    "tests/Api.Tests/OrderTests.cs": '''namespace Shop.Tests;

public class OrderTests
{
    [Fact]
    public async Task Reads() { var r = await _client.GetAsync("/api/orders/3"); }

    [Fact]
    public void Totals() { new Line().Total(); }
}
''',
}


class CSharpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = cls.tmp.name
        write(cls.root, "", FILES)
        run(cls.root, "index", ".")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_routes(self):
        out = run(self.root, "entries")
        for want in ("GET /api/Orders/{id}", "GET /v1/ping/{id}", "POST /v1/stock", "GET /Cart", "MAIN"):
            self.assertIn(want, out)

    def test_controller_to_mediator_to_database(self):
        out = run(self.root, "trace", "GET /api/Orders/{id}")
        for want in ("GetOrderHandler.Handle", "DB Order", "OrdersController.Fail", "Line.Total", "Item.Touch"):
            self.assertIn(want, out.replace("Order.Query", "DB Order"))

    def test_minimal_api(self):
        out = run(self.root, "trace", "POST /v1/stock")
        for want in ("Order.Add", "ShopDb.SaveChanges", "StockEndpoints.Label"):
            self.assertIn(want, out)
        out = run(self.root, "trace", "GET /v1/ping/{id}")
        self.assertIn("Pricer.Price", out)
        self.assertIn("https://prices.example.com/{id}", out)

    def test_callers_fields_tests_importers(self):
        self.assertIn("IndexModel.OnGet", run(self.root, "callers", "IPricer.Price"))
        self.assertIn("Pricer.Price", run(self.root, "field", "Order.Name"))
        self.assertIn("Task<ActionResult<Order>> Get(int id)", run(self.root, "node", "OrdersController.Get"))
        out = run(self.root, "tests", "Line.Total")
        self.assertIn("OrderTests.Totals", out)
        self.assertIn("dotnet test", out)
        self.assertIn("Reads", run(self.root, "tests", "OrdersController.Get"))
        self.assertIn("Stock.cs", run(self.root, "importers", "Order"))


if __name__ == "__main__":
    unittest.main()
