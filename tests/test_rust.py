"""Rust: crates and modules, impls and traits, axum, actix, tonic-style services, sqlx."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from graphwine import agent  # noqa: E402
from test_agent_paths import run, write  # noqa: E402

FILES = {
    # the array before `name` is what broke crate names once
    "Cargo.toml": '[package]\nauthors = ["a", "b"]\nname = "my-shop"\nversion = "0.1.0"\n\n[dependencies]\naxum = "0.8"\n',
    "src/lib.rs": '''pub mod api;
mod store;
pub mod util;
mod pair;
pub use store::{Order, Store};
''',
    "src/main.rs": '''use my_shop::{api, Store};

#[tokio::main]
async fn main() {
    let store = Store::new();
    api::serve(store).await;
}
''',
    "src/api/mod.rs": '''use std::sync::Arc;
use axum::{extract::{Path, State}, routing::{get, post}, Json, Router};
use crate::store::{Kind, Order, Repo, Store};
use crate::util::{Loud as _, slug};

pub async fn serve(store: Store) {
    let app = Router::new().nest("/api", routes()).with_state(Arc::new(store));
}

fn routes() -> Router<Arc<Store>> {
    Router::new()
        .route("/orders/{id}", get(show).delete(remove))
        .route("/orders", post(create))
        .route("/ping", get(|| async { slug("Pong") }))
}

async fn show(State(store): State<Arc<Store>>, Path(id): Path<i64>) -> Result<Json<Order>, Error> {
    let order = store.find(id).ok_or(Error::Missing)?;
    if let Some(line) = order.lines.first() {
        line.price();
    }
    let sum: i64 = order.lines.iter().map(|l| l.weight()).sum();
    println!("{}", order.total());
    Ok(Json(order))
}

async fn remove(State(store): State<Arc<Store>>) { store.wipe().await; }

async fn create(State(store): State<Arc<Store>>, Json(body): Json<Order>) -> Json<Order> {
    match body.kind {
        Kind::Paid(ref line) => line.price(),
        _ => 0,
    };
    vec![1].loud();
    save(&*store, body);
    todo!()
}

fn save<R: Repo>(repo: &R, o: Order) { repo.put(o); }
fn quiet(slug: &str) { save_as(slug); }
fn save_as(s: &str) {}
''',
    "src/store.rs": '''use sqlx::PgPool;

pub struct Line;
impl Line {
    pub fn price(&self) -> i64 { 1 }
    pub fn weight(&self) -> i64 { 2 }
}
pub enum Kind { Paid(Line), Open }
pub struct Order { pub lines: Vec<Line>, pub kind: Kind }
impl Order { pub fn total(&self) -> i64 { 0 } }

pub trait Repo { fn put(&self, o: Order); }

pub struct Store { pool: PgPool }
impl Store {
    pub fn new() -> Self { Self { pool: connect() } }
    pub fn find(&self, id: i64) -> Option<Order> { None }
    pub async fn wipe(&self) {
        sqlx::query!("DELETE FROM orders WHERE id = $1", 1).execute(&self.pool).await;
    }
}
impl Repo for Store { fn put(&self, o: Order) { o.total(); } }
fn connect() -> PgPool { todo!() }

#[cfg(test)]
mod tests {
    use super::*;
    fn sample() -> Store { Store::new() }
    #[test]
    fn finds_nothing() { assert!(sample().find(1).is_none()); }
}
''',
    "src/util.rs": '''pub fn slug(s: &str) -> String { s.to_lowercase() }
pub trait Loud { fn loud(&self); }
impl<T> Loud for Vec<T> { fn loud(&self) {} }
pub(crate) mod fake {
    pub struct Clock;
    impl Clock { pub fn tick() {} }
}
''',
    "tests/shop.rs": '''#[path = "common/kit.rs"]
mod kit;
use my_shop::Store;

#[test]
fn wipes() { kit::block_on(Store::new().wipe()); }
''',
    "src/pair.rs": '''use crate::store::{Line, Order, Store};
use crate::util::fake::Clock;

pub struct Pool;
impl Pool {
    fn open() -> Result<(Self, Vec<(Line, i64)>), Error> { todo!() }
    fn close(&self) {}
}
async fn serve() -> (Store, tempfile::TempDir) { todo!() }

async fn both() {
    let (mut store, _dir) = serve().await;
    store.wipe().await;
    let (pool, rows) = Pool::open().unwrap();
    pool.close();
    for (line, n) in rows {
        line.weight();
    }
    let pair = serve().await;
    pair.0.find(2);
    Clock::tick();
}
''',
    "tests/common/kit.rs": "pub fn block_on<F>(f: F) {}\n",
    "target/debug/gen.rs": "fn generated() {}\n",
}
ACTIX = {
    "Cargo.toml": '[package]\nname = "act"\n',
    "src/main.rs": '''use actix_web::{get, web, App, HttpServer};

#[get("/{id}")]
async fn one(id: web::Path<i32>) -> String { helper() }
async fn all() -> String { helper() }
fn helper() -> String { String::new() }
fn config(cfg: &mut web::ServiceConfig) {
    cfg.service(web::scope("/items").service(one).route("", web::get().to(all)));
}
fn main() { HttpServer::new(|| App::new().configure(config)); }
''',
}


class RustTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root, cls.actix = os.path.join(cls.tmp.name, "shop"), os.path.join(cls.tmp.name, "act")
        for r, files in ((cls.root, FILES), (cls.actix, ACTIX)):
            write(r, "", files)
            run(r, "index", ".")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_axum_routes(self):
        out = run(self.root, "entries")
        for want in ("GET /api/orders/{id}", "DELETE /api/orders/{id}", "POST /api/orders", "GET /api/ping", "MAIN"):
            self.assertIn(want, out)

    def test_types_flow_through_wrappers(self):
        out = run(self.root, "trace", "GET /api/orders/{id}")
        for want in ("Store.find", "Line.price", "Line.weight", "Order.total"):
            self.assertIn(want, out)

    def test_traits_bounds_and_enums(self):
        out = run(self.root, "trace", "POST /api/orders")
        for want in ("Line.price", "Store.put", "Order.total", ".loud"):
            self.assertIn(want, out)

    def test_crate_name_reexport_and_sql(self):
        self.assertIn("api.serve", run(self.root, "trace", "main.main"))
        self.assertIn("main.main", run(self.root, "callers", "Store::new"))
        self.assertIn("orders", run(self.root, "trace", "DELETE /api/orders/{id}"))
        self.assertNotIn("quiet", run(self.root, "callers", "slug"))  # a parameter named like a function
        self.assertNotIn("gen.rs", run(self.root, "find", "generated"))

    def test_tuples_and_inline_modules(self):
        out = run(self.root, "callees", "both")
        for name in ("Store.wipe", "Pool.open", "Pool.close", "Line.weight", "Store.find", "Clock.tick"):
            self.assertIn(name, out)

    def test_tests(self):
        out = run(self.root, "tests", "Store.find")
        self.assertIn("finds_nothing", out)
        self.assertIn("cargo test -- finds_nothing", out)
        self.assertIn("cargo test --test shop -- wipes", run(self.root, "tests", "Store.wipe"))
        self.assertIn("wipes", run(self.root, "callers", "block_on"))

    def test_actix(self):
        out = run(self.actix, "entries")
        self.assertIn("GET /items/{id}", out)
        self.assertRegex(out, r"GET /items\s")

    def test_setup_sees_the_service(self):
        write(self.root, "", {"src/main.rs": FILES["src/main.rs"]})
        self.assertEqual("Rust program (Cargo.toml)", agent.detect_services(self.root)[0][1])


if __name__ == "__main__":
    unittest.main()
