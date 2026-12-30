"""PHP: Laravel routes, Eloquent, jobs, events and form requests; Symfony attributes and Doctrine."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from graphwine import agent  # noqa: E402
from test_agent_paths import run, write  # noqa: E402

LARAVEL = {
    "composer.json": '{"require": {"laravel/framework": "^11"}}',
    "artisan": "#!/usr/bin/env php\n",
    "routes/api.php": '''<?php
use App\\Http\\Controllers\\{OrderController, PhotoController};
use Illuminate\\Support\\Facades\\Route;

Route::middleware('auth')->prefix('v1')->name('v1.')->group(function () {
    Route::get('orders/{order}', [OrderController::class, 'show'])->name('orders.show');
    Route::controller(OrderController::class)->group(function () {
        Route::post('orders', 'store');
    });
    Route::apiResource('photos', PhotoController::class)->only(['index', 'destroy']);
    Route::get('ping', fn () => slug('pong'));
});
''',
    "app/helpers.php": "<?php\nfunction slug(string $s): string { return strtolower($s); }\n",
    "app/Models/Order.php": '''<?php
namespace App\\Models;

use Illuminate\\Database\\Eloquent\\Model;

/** @property string $state */
class Order extends Model
{
    public function lines() { return $this->hasMany(Line::class); }
    public function scopeOpen($q) { return $q->where('state', 'open'); }
    public function total(): int { return $this->lines->sum(fn ($l) => $l->price()); }
}
''',
    "app/Models/Line.php": '''<?php
namespace App\\Models;

use Illuminate\\Database\\Eloquent\\Model;

class Line extends Model { public function price(): int { return 1; } }
''',
    "app/Http/Requests/StoreOrder.php": '''<?php
namespace App\\Http\\Requests;

use Illuminate\\Foundation\\Http\\FormRequest as Base;

class StoreOrder extends Base { public function rules(): array { return []; } }
''',
    "app/Http/Controllers/OrderController.php": '''<?php
namespace App\\Http\\Controllers;

use App\\Events\\OrderPaid;
use App\\Http\\Requests\\StoreOrder;
use App\\Jobs\\SendReceipt;
use App\\Models\\Order;
use Illuminate\\Support\\Facades\\Http;

class OrderController extends Controller
{
    public function __construct(private readonly Pricer $pricer) {}

    public function show(Order $order)
    {
        foreach ($order->lines as $line) { $line->price(); }
        $open = Order::query()->where('id', 1)->open()->first();
        return $open?->total() + $this->pricer->price($order);
    }

    public function store(StoreOrder $request)
    {
        $order = Order::create($request->validated());
        SendReceipt::dispatch($order);
        event(new OrderPaid($order));
        Http::withToken('x')->post("https://mail.example.com/{$order->id}");
    }
}
''',
    "app/Http/Controllers/Pricer.php": "<?php\nnamespace App\\Http\\Controllers;\nuse App\\Models\\Order;\ninterface Pricer { public function price(Order $o): int; }\n"
                                       "class FlatPricer implements Pricer { public function price(Order $o): int { return 2; } }\n",
    "app/Http/Controllers/PhotoController.php": "<?php\nnamespace App\\Http\\Controllers;\nclass PhotoController extends Controller {\n"
                                                "    public function index() {}\n    public function destroy($id) {}\n}\n",
    "app/Jobs/SendReceipt.php": "<?php\nnamespace App\\Jobs;\nclass SendReceipt implements ShouldQueue {\n    public function handle(): void { slug('x'); }\n}\n",
    "app/Events/OrderPaid.php": "<?php\nnamespace App\\Events;\nclass OrderPaid { public function __construct(public $order) {} }\n",
    "app/Listeners/Ship.php": "<?php\nnamespace App\\Listeners;\nuse App\\Events\\OrderPaid;\nclass Ship { public function handle(OrderPaid $e): void {} }\n",
    "vendor/x/y.php": "<?php\nclass Vendored { function z() {} }\n",
    "tests/Feature/OrderTest.php": '''<?php
namespace Tests\\Feature;

class OrderTest extends TestCase
{
    public function test_shows_an_order() { $this->getJson(route('v1.orders.show', 1))->assertOk(); }
    /** @test */
    public function it_stores() { $this->postJson('/api/v1/orders', []); }
}
''',
}
SYMFONY = {
    "composer.json": '{"require": {"symfony/framework-bundle": "^7"}}',
    "src/Controller/BlogController.php": '''<?php
namespace App\\Controller;

use App\\Entity\\Post;
use App\\Repository\\PostRepository;

#[Route('/blog')]
final class BlogController extends AbstractController
{
    #[Route('/{slug:post}', name: 'post', methods: ['GET'])]
    public function show(string $slug, PostRepository $posts, EntityManagerInterface $em): Response
    {
        $post = $posts->findOneBy(['slug' => $slug]);
        $post->touch();
        $em->persist($post);
        return $posts->latest();
    }
}
''',
    "src/Entity/Post.php": "<?php\nnamespace App\\Entity;\nclass Post { public function touch(): void {} }\n",
    "src/Repository/PostRepository.php": '''<?php
namespace App\\Repository;

use App\\Entity\\Post;

/** @extends ServiceEntityRepository<Post> */
class PostRepository extends ServiceEntityRepository
{
    public function latest(): array { return $this->createQueryBuilder('p')->getQuery()->getResult(); }
}
''',
}


class PhpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        for name, files in (("laravel", LARAVEL), ("symfony", SYMFONY)):
            root = os.path.join(cls.tmp.name, name)
            write(root, "", files)
            setattr(cls, name, root)
            run(root, "index", ".")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_laravel_routes(self):
        out = run(self.laravel, "entries")
        for want in ("GET /api/v1/orders/{order}", "POST /api/v1/orders", "GET /api/v1/photos", "DELETE /api/v1/photos/{photo}", "GET /api/v1/ping", "JOB SendReceipt",
                     "EVENT OrderPaid"):
            self.assertIn(want, out)
        self.assertNotIn("GET /api/v1/photos/{photo}", out)

    def test_eloquent(self):
        out = run(self.laravel, "trace", "GET /api/v1/orders/{order}")
        for want in ("Line.price", "Order.scopeOpen", "Order.first", "Order.total", "FlatPricer.price"):
            self.assertIn(want, out)

    def test_jobs_events_requests(self):
        out = run(self.laravel, "trace", "POST /api/v1/orders")
        for want in ("Order.create", "SendReceipt.handle", "Ship.handle", "StoreOrder.rules", "https://mail.example.com/{order.id}"):
            self.assertIn(want, out)

    def test_tests_find_and_setup(self):
        out = run(self.laravel, "tests", "OrderController.show")
        self.assertIn("test_shows_an_order", out)
        self.assertIn("php artisan test tests/Feature/OrderTest.php", out)
        self.assertIn("it_stores", run(self.laravel, "tests", "OrderController.store"))
        self.assertNotIn("y.php", run(self.laravel, "find", "Vendored"))
        self.assertEqual("laravel/framework (composer.json)", agent.detect_services(self.laravel)[0][1])

    def test_stack_trace(self):
        out = run(self.laravel, "stack", "PHP Fatal error:  Uncaught Exception: boom in /srv/app/Models/Line.php:6\nStack trace:\n"
                                         "#0 /srv/app/Http/Controllers/OrderController.php(16): App\\Models\\Line->price()\n#1 {main}\n")
        self.assertIn("OrderController.show", out)

    def test_symfony(self):
        self.assertIn("GET /blog/{slug}", run(self.symfony, "entries"))
        out = run(self.symfony, "trace", "GET /blog/{slug}")
        for want in ("Post.touch", "Post.findOneBy", "Post.persist", "PostRepository.latest", "Post.query"):
            self.assertIn(want, out)


if __name__ == "__main__":
    unittest.main()
