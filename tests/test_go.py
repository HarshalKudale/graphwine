"""Go: packages across files, structural interfaces, router prefixes, what leaves the service, tests, panics."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_agent_paths import run, write  # noqa: E402
from graphwine import agent  # noqa: E402

SRC = {
    "go.mod": "module example.com/shop/v2\n\ngo 1.22\n",
    "cmd/api/main.go": '''package main

import (
	"net/http"

	"example.com/shop/v2/internal/store"
	web "example.com/shop/v2/internal/web"
)

func main() {
	st := store.New(nil)
	http.ListenAndServe(":80", web.Router(st))
}
''',
    "internal/store/store.go": '''package store

import (
	"context"
	"database/sql"
)

// Store keeps orders.
type Store struct {
	Base
	db *sql.DB
}

type Base struct{ name string }

func (b *Base) Label() string { return b.name }

type Order struct {
	ID    int    `db:"id"`
	Total int    `db:"total_cents"`
}

type Finder interface {
	Find(ctx context.Context, id int) (*Order, error)
}

func New(db *sql.DB) *Store { return &Store{db: db} }

const findSQL = "SELECT id FROM orders WHERE id = $1"
''',
    "internal/store/order.go": '''package store

import "context"

// Find loads one order.
func (s *Store) Find(ctx context.Context, id int) (*Order, error) {
	o := &Order{}
	err := s.db.QueryRowContext(ctx, findSQL, id).Scan(&o.ID)
	if err != nil {
		return nil, err
	}
	return o, nil
}

func (s *Store) Archive(ctx context.Context) error {
	_, err := s.db.ExecContext(ctx, `WITH old AS (SELECT id FROM orders) DELETE FROM carts USING old`)
	return err
}

func Map[T, U any](xs []T, f func(T) U) []U { return nil }

func (o *Order) Pay() { o.Total = 0 }

func PayAll(xs []*Order) {
	for _, o := range Map(xs, func(o *Order) *Order { return o }) {
		o.Pay()
	}
}
''',
    "internal/web/router.go": '''package web

import (
	"net/http"

	"example.com/shop/v2/internal/store"
	"github.com/go-chi/chi/v5"
	"github.com/spf13/cobra"
)

type Handler struct {
	finder store.Finder
	st     *store.Store
}

func Router(st *store.Store) http.Handler {
	h := &Handler{finder: st, st: st}
	r := chi.NewRouter()
	r.Use(logging)
	r.Route("/orders", func(r chi.Router) {
		r.With(auth).Get("/{id:[0-9]+}", h.get)
		r.Post("/", h.create)
		register(r, h)
	})
	r.Mount("/admin", admin(h))
	r.Get("/ping", func(w http.ResponseWriter, r *http.Request) { h.st.Label() })
	return r
}

func register(r chi.Router, h *Handler) {
	r.Delete("/{id}", h.remove())
}

func admin(h *Handler) chi.Router {
	r := chi.NewRouter()
	r.Get("/stats", h.stats)
	return r
}

func logging(next http.Handler) http.Handler { return next }

func auth(next http.Handler) http.Handler { return next }

var job = &cobra.Command{Use: "sweep [days]", RunE: sweep}

func sweep(cmd *cobra.Command, args []string) error { return nil }
''',
    "internal/web/handlers.go": '''package web

import (
	"net/http"

	"example.com/shop/v2/internal/store"
)

func (h *Handler) get(w http.ResponseWriter, r *http.Request) {
	o, err := h.finder.Find(r.Context(), 1)
	if err != nil {
		return
	}
	go notify(o)
	if store := pick(); store != nil {
		store.Close()
	}
}

func notify(o *store.Order) { http.Post("https://hooks.example.com/"+kind, "", nil) }

const kind = "paid"

func (h *Handler) create(w http.ResponseWriter, r *http.Request) { h.st.Archive(r.Context()) }

func (h *Handler) remove() http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) { h.st.Archive(r.Context()) }
}

func (h *Handler) stats(w http.ResponseWriter, r *http.Request) {}

type closer struct{}

func pick() *closer { return nil }

func (c *closer) Close() {}
''',
    "internal/web/handlers_test.go": '''//go:build integration

package web

import (
	"net/http/httptest"
	"testing"
)

type fakeFinder struct{}

func (fakeFinder) Find(a, b int) {}

func TestGet(t *testing.T) {
	t.Run("ok", func(t *testing.T) {
		req := httptest.NewRequest("GET", "/orders/7", nil)
		_ = req
	})
}
''',
    "vendor/modules.txt": "",
    "vendor/x/x.go": "package x\n\nfunc Vendored() {}\n",
    "api/shop.pb.go": "package api\n\nfunc Generated() {}\n",
    "assets/app.js": "function browser() {}\n",
}


class GoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = cls.tmp.name
        write(cls.root, "", SRC)
        run(cls.root, "index", ".")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_routes_with_prefixes(self):
        out = run(self.root, "entries")
        for want in ("GET /orders/{id}", "POST /orders/", "DELETE /orders/{id}", "GET /admin/stats", "GET /ping", "MAIN cmd/api", "CLI sweep"):
            self.assertIn(want, out)
        self.assertIn("nothing in the graph", run(self.root, "find", "Vendored", ok=False))
        self.assertIn("nothing in the graph", run(self.root, "find", "Generated", ok=False))
        self.assertIn("nothing in the graph", run(self.root, "find", "browser", ok=False))

    def test_trace_goes_through_the_interface(self):
        out = run(self.root, "trace", "GET /orders/{id}")
        self.assertIn("web.auth", out)
        self.assertIn("web.logging", out)
        self.assertIn("Finder.Find ⇒ Store.Find", out)
        self.assertIn("orders.select", out)
        self.assertIn("https://hooks.example.com/paid", out)
        self.assertIn("closer.Close", out)       # a local that hides the package name `store`
        self.assertIn("carts.delete", run(self.root, "trace", "POST /orders"))  # the verb after WITH

    def test_embedding_generics_and_fields(self):
        self.assertIn("Router.func", run(self.root, "callers", "Base.Label"))
        self.assertIn("store.PayAll", run(self.root, "callers", "Order.Pay"))
        out = run(self.root, "type", "Order")
        self.assertIn("Total int [total_cents]", out)
        self.assertIn("Order.Pay", run(self.root, "field", "Order.Total"))

    def test_tests(self):
        out = run(self.root, "tests", "Handler.get")
        self.assertIn("TestGet", out)
        self.assertIn("go test -tags integration -run '^(TestGet)$' ./internal/web", out)

    def test_panic(self):
        trace = ("panic: boom\n\ngoroutine 1 [running]:\nexample.com/shop/v2/internal/store.(*Store).Find(0x0, 0x1)\n"
                 "\t/src/internal/store/order.go:8 +0x1d\nexample.com/shop/v2/internal/web.(*Handler).get(0x0)\n\t/src/internal/web/handlers.go:10 +0x2\n"
                 "net/http.HandlerFunc.ServeHTTP(0x1)\n\t/usr/lib/go/src/net/http/server.go:2141 +0x29\n")
        out = run(self.root, "stack", trace)
        self.assertIn("panic: boom", out)
        self.assertIn("Store.Find", out)
        self.assertIn("GET /orders/{id}", out)

    def test_importers_and_setup(self):
        out = run(self.root, "importers", "internal/store/store.go")
        self.assertIn("internal/web/router.go", out)
        self.assertIn("cmd/api/main.go", out)
        self.assertEqual([(self.root, "Go program (go.mod)", [])], agent.detect_services(self.root))

    def test_other_routers_and_databases(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, "", {
                "go.mod": "module ex.com/m\n\ngo 1.22\n",
                "e.go": '''package main

import (
	"github.com/labstack/echo/v4"
	"github.com/jmoiron/sqlx"
	"gorm.io/gorm"
)

type API struct {
	db *sqlx.DB
	orm *gorm.DB
}

type User struct{ ID int }

func (a *API) list(c echo.Context) error {
	var us []User
	return a.db.Select(&us, "SELECT * FROM users")
}

func (a *API) add(c echo.Context) error { return a.orm.Create(&User{}).Error }

func main() {
	a := &API{}
	e := echo.New()
	g := e.Group("/api")
	g.GET("/users", a.list)
	g.POST("/users", a.add)
}
''',
                "f/f.go": '''package f

import (
	"net/http"

	"github.com/gofiber/fiber/v2"
	"github.com/gorilla/mux"
)

func ping(c *fiber.Ctx) error { return nil }

func show(w http.ResponseWriter, r *http.Request) {}

func Fiber() {
	app := fiber.New()
	v := app.Group("/f")
	v.Get("/ping", ping)
}

func Mux() {
	r := mux.NewRouter()
	s := r.PathPrefix("/m").Subrouter()
	s.HandleFunc("/show/{id}", show).Methods("GET")
}
'''})
            run(root, "index", ".")
            out = run(root, "entries")
            for want in ("GET /api/users", "POST /api/users", "GET /f/ping", "GET /m/show/{id}"):
                self.assertIn(want, out)
            self.assertIn("users", run(root, "trace", "GET /api/users").split("reaches db")[-1])
            self.assertIn("User.Create", run(root, "trace", "POST /api/users"))


if __name__ == "__main__":
    unittest.main()
