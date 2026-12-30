"""Python services: FastAPI with SQLAlchemy and Celery, Flask, Django with class-based views, and what an agent asks of them.

Run: python tests/test_python.py
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_agent_paths import run, write  # noqa: E402

FASTAPI = {
    "pyproject.toml": '[project]\nname = "shop-api"\ndependencies = ["fastapi", "sqlalchemy"]\n\n[tool.pytest.ini_options]\n\n[project.scripts]\nshop = "app.cli:main"\n',
    "app/__init__.py": "",
    "app/config.py": 'class Settings:\n    API: str = "/api/v1"\n    STOCK_URL: str = "http://stock:8000"\n\n\nsettings = Settings()\n',
    "app/main.py": '''from fastapi import FastAPI
from app.config import settings
from app.routes import orders

app = FastAPI()
app.include_router(orders.router, prefix=settings.API)


@app.on_event("startup")
def warm():
    pass
''',
    "app/db.py": '''from typing import Annotated
from fastapi import Depends
from sqlalchemy.orm import Session


def get_db():
    yield Session()


def current_user(db: Session = Depends(get_db)):
    return db


SessionDep = Annotated[Session, Depends(get_db)]
''',
    "app/models.py": '''from sqlalchemy.orm import DeclarativeBase, Mapped


class Base(DeclarativeBase):
    pass


class Order(Base):
    __tablename__ = "shop_order"
    id: Mapped[int]
    status: Mapped[str]

    @property
    def open(self) -> bool:
        return self.status == "open"
''',
    "app/service.py": '''import httpx
import redis
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.config import settings
from app.models import Order
from app.tasks import send_mail

cache = redis.Redis()


class OrderService:
    def __init__(self, db: Session):
        self.db = db

    def find(self, order_id: int) -> Order | None:
        return self.db.get(Order, order_id)

    def search(self):
        return self.db.execute(select(Order)).scalars().all()

    def close(self, order_id: int):
        order = self.find(order_id)
        if order is None:
            raise ValueError("no such order")
        if order.open:
            order.status = "closed"
            self.db.add(order)
        cache.set("k", 1)
        httpx.post(f"{settings.STOCK_URL}/release/{order_id}")
        send_mail.delay(order_id)
        return order
''',
    "app/tasks.py": '''from celery import Celery

celery = Celery("shop")


@celery.task
def send_mail(order_id):
    render(order_id)


def render(order_id):
    return order_id
''',
    "app/routes/__init__.py": "",
    "app/routes/orders.py": '''from fastapi import APIRouter, Depends
from app.db import SessionDep, current_user
from app.service import OrderService

router = APIRouter(prefix="/orders", dependencies=[Depends(current_user)])


@router.get("/{order_id}")
def read(order_id: int, db: SessionDep):
    return OrderService(db).find(order_id)


@router.get("/me")
def mine(db: SessionDep):
    return OrderService(db).search()


@router.post("/{order_id}/close")
async def close(order_id: int, db: SessionDep):
    service = OrderService(db)
    return service.close(order_id)
''',
    "app/cli.py": 'def main():\n    render()\n\n\ndef render():\n    from app.tasks import render\n    render(1)\n',
    "ui/package.json": '{"dependencies": {"vue": "3"}}',
    "ui/src/store.js": "export function browserOnly() {}\n",
    "app/revisions/1.py": 'revision = "1"\ndown_revision = None\n\n\ndef upgrade():\n    pass\n',
    "tests/conftest.py": 'import pytest\nfrom app.service import OrderService\n\n\n@pytest.fixture\ndef service():\n    return OrderService(None)\n\n\n@pytest.fixture\ndef closed(service):\n    return service.close(1)\n',
    "tests/test_orders.py": '''def test_read(client):
    client.get("/api/v1/orders/5")


def test_mine(client):
    client.get("/api/v1/orders/me")


class Fake:
    def __init__(self):
        self.x = 1


def test_fake():
    assert Fake().x


class TestClose:
    def test_closed(self, closed):
        assert closed
''',
    "venv/pyvenv.cfg": "",
    "venv/lib/junk.py": "def junk():\n    pass\n",
    "alembic/versions/1_x.py": "def upgrade():\n    pass\n",
}

DJANGO = {
    "manage.py": "import sys\n",
    "site1/__init__.py": "",
    "site1/urls.py": '''from django.urls import include, path

urlpatterns = [path("blog/", include("blog.urls")), path("shop/", include("shop.urls"))]
''',
    "blog/__init__.py": "",
    "shop/urls.py": 'from django.urls import path, re_path\nfrom shop import views\n\napp_name = "shop"\nurlpatterns = [path("", views.front, name="list")]\n',
    "shop/views.py": "def front(request):\n    pass\n\n\ndef page(request, url):\n    pass\n",
    "docs/urls.py": 'from django.urls import re_path\nfrom shop import views\n\nurlpatterns = [re_path("^(?P<url>.*)$", views.page)]\n',
    "site1/settings.py": 'ROOT_URLCONF = "site1.urls"\n',
    "blog/urls.py": '''from django.urls import path, re_path
from django.views.generic import TemplateView
from blog import views

app_name = "blog"
urlpatterns = [
    path("", views.PostList.as_view(), name="list"),
    path("<int:pk>/", views.detail, name="detail"),
    path("about/", TemplateView.as_view(template_name="a.html")),
    re_path(r"^y/(?P<year>[0-9]{4})/$", views.Year.as_view()),
]
''',
    "blog/models.py": '''from django.db import models
from django.db.models.signals import post_save


class PostQuerySet(models.QuerySet):
    def live(self):
        return self.filter(live=True)

    def newest(self):
        return self.live().order_by("-id")


class Post(models.Model):
    title = models.CharField(max_length=9)
    objects = PostQuerySet.as_manager()

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)


def saved(sender, **kwargs):
    pass


post_save.connect(saved, sender=Post)
''',
    "blog/views.py": '''from django.shortcuts import get_object_or_404
from django.views import View
from django.views.generic import ListView
from blog.models import Post


class PostList(ListView):
    model = Post

    def get_queryset(self):
        return Post.objects.newest().filter(id=1).live()


class Year(View):
    def get(self, request, year):
        return Post.objects.filter(year=year)


def detail(request, pk):
    post = get_object_or_404(Post, pk=pk)
    post.save()
''',
    "blog/tests.py": '''from django.test import TestCase
from django.urls import reverse


class BlogTests(TestCase):
    def test_detail(self):
        self.client.get(reverse("blog:detail", args=[1]))

    def test_list(self):
        url = reverse("blog:list")
        self.client.get(url)

    def test_front(self):
        self.client.get("/shop/")

    def test_library_view(self):
        self.client.get("/blog/about/")

    def test_docs(self):
        self.client.get("/anything/", HTTP_HOST="docs.example.com")
''',
}

FLASK = {
    "requirements.txt": "Flask==3.0\n",
    "shop/__init__.py": '''from flask import Flask


def create_app():
    app = Flask(__name__)
    from shop.items import bp as items_bp
    app.register_blueprint(items_bp, url_prefix="/items")
    return app
''',
    "shop/items/__init__.py": 'from flask import Blueprint\n\nbp = Blueprint("items", __name__)\n\nfrom shop.items import routes\n',
    "shop/items/routes.py": '''from shop.items import bp


@bp.route("/", methods=["GET", "POST"])
@bp.route("/index", methods=["GET", "POST"])
def index():
    return helper()


@bp.get("/<int:item_id>")
def one(item_id):
    return helper()


def helper():
    if True:
        return 1


def on_a():
    pass


def on_b():
    pass


def on_c():
    pass


def wire(app):
    on_c, other = app.both()
    app.command("/a", middleware=[on_a])(on_b)
    return [on_c]
''',
}


class Python(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        for name, files in (("api", FASTAPI), ("dj", DJANGO), ("fl", FLASK)):
            root = os.path.join(cls.tmp.name, name)
            write(root, "", files)
            setattr(cls, name, root)
            run(root, "index", ".")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    # ---- FastAPI ----
    def test_routes_carry_every_prefix(self):
        out = run(self.api, "entries")
        for lab in ("GET /api/v1/orders/{order_id}", "GET /api/v1/orders/me", "POST /api/v1/orders/{order_id}/close", "CELERY send_mail", "CLI shop", "INIT startup"):
            self.assertIn(lab, out)
        self.assertNotIn("junk", run(self.api, "loose", "--all"))      # virtual environments are not the project
        self.assertNotIn("upgrade", run(self.api, "loose", "--all"))   # nor are migrations
        self.assertNotIn("browserOnly", run(self.api, "loose", "--all"))  # nor a browser app next to it
        self.assertIn("cli.render", run(self.api, "callers", "tasks.render"))  # a function's own import beats the module's name

    def test_trace_goes_through_dependencies_services_and_jobs(self):
        out = run(self.api, "trace", "POST /api/v1/orders/{order_id}/close")
        for s in ("db.current_user", "db.get_db", "OrderService.close", "OrderService.find", "Order.open", "Order.get", "Order.add",
                  "REDIS set", "http://stock:8000/release/", "tasks.send_mail", "tasks.render"):
            self.assertIn(s, out)

    def test_conditional_marks(self):
        out = run(self.api, "node", "OrderService.close")
        self.assertRegex(out, r"Order\.add \w+ \[db\] \(if\)")
        self.assertNotRegex(out, r"Order\.open \w+ \(if\)")  # the condition itself always runs

    def test_test_requests_reach_the_most_literal_route(self):
        self.assertIn("test_orders.test_mine", run(self.api, "tests", "orders.mine"))
        self.assertNotIn("test_mine", run(self.api, "tests", "orders.read"))

    def test_fixtures_link_tests_and_give_a_pytest_command(self):
        out = run(self.api, "tests", "OrderService.close")
        self.assertIn("pytest tests/test_orders.py::TestClose::test_closed", out)
        self.assertNotIn("conftest", out)
        self.assertIn("test_fake", run(self.api, "callers", "Fake"))

    def test_type_and_field(self):
        out = run(self.api, "type", "Order")
        self.assertIn("table shop_order", out)
        out = run(self.api, "field", "Order.status")
        self.assertIn("service.py:27", out)

    def test_importers_and_class_uses(self):
        out = run(self.api, "importers", "app/service.py")
        self.assertIn("app/routes/orders.py:3  OrderService", out)
        self.assertIn("app/db.py", run(self.api, "importers", "app.db"))
        out = run(self.api, "callers", "Order")
        self.assertRegex(out, r"OrderService\.close .*\.open :26")
        out = run(self.api, "callers", "OrderService")
        self.assertRegex(out, r"orders\.close .*new :20, \.close :21")
        self.assertIn("test_closed", run(self.api, "tests", "OrderService"))
        self.assertIn("POST /api/v1/orders/{order_id}/close", run(self.api, "impact", "OrderService"))

    def test_file_outline_groups_methods_by_class(self):
        out = run(self.dj, "ls", "blog/models.py").splitlines()
        heads = [i for i, x in enumerate(out) if x.startswith("class PostQuerySet")]
        self.assertIn("live()", out[heads[0] + 1])

    def test_traceback(self):
        tb = ('Traceback (most recent call last):\n  File "/srv/app/routes/orders.py", line 21, in close\n    return service.close(order_id)\n'
              '  File "/srv/app/service.py", line 23, in close\n    raise ValueError("no such order")\nValueError: no such order\n')
        out = run(self.api, "stack", "-", stdin=tb)
        self.assertIn("ValueError: no such order", out)
        self.assertLess(out.index("OrderService.close"), out.index("orders.close"))  # where it was raised comes first
        self.assertIn("POST /api/v1/orders/{order_id}/close", out)

    # ---- Django ----
    def test_django_urls_views_and_managers(self):
        out = run(self.dj, "entries")
        for lab in ("ANY /blog/ ", "ANY /blog/{pk}/", "GET /blog/y/{year}/", "EVENT post_save from Post"):
            self.assertIn(lab, out)
        out = run(self.dj, "trace", "ANY /blog/")
        self.assertIn("PostList.get_queryset", out)
        self.assertIn("PostQuerySet.live", out)
        self.assertIn("Post.filter", out)
        out = run(self.dj, "trace", "views.detail")
        self.assertIn("Post.get", out)
        self.assertIn("Post.save", out)

    def test_django_reverse_and_runner(self):
        out = run(self.dj, "tests", "views.detail")
        self.assertIn("python manage.py test blog.tests.BlogTests.test_detail", out)

    def test_django_requests_reach_the_right_view(self):
        front = run(self.dj, "tests", "views.front")
        self.assertIn("test_front", front)
        self.assertNotIn("test_list", front)       # blog:list is not shop:list
        page = run(self.dj, "tests", "views.page")
        self.assertIn("test_docs", page)           # another site's urls.py, asked for by host
        self.assertNotIn("test_library_view", page)  # a path the main site serves itself
        self.assertIn("test_list", run(self.dj, "tests", "PostQuerySet.live"))
        self.assertIn("PostList.get_queryset", run(self.dj, "callers", "PostQuerySet.live"))  # through a chain
        self.assertIn(".objects.live", run(self.dj, "callers", "Post"))

    # ---- Flask ----
    def test_flask_several_routes_on_one_handler(self):
        self.assertIn("GET|POST /items/, /items/index", run(self.fl, "entries"))
        for asked in ("POST /items/index", "GET /items", "/items/index"):
            self.assertIn("routes.index", run(self.fl, "trace", asked))
        self.assertIn("GET /items/{item_id}", run(self.fl, "entries"))

    def test_functions_used_as_values(self):
        self.assertIn("routes.wire", run(self.fl, "callers", "routes.on_a"))
        self.assertIn("routes.wire", run(self.fl, "callers", "routes.on_b"))
        self.assertIn("none in the graph", run(self.fl, "callers", "routes.on_c"))  # a local variable of that name

    def test_json(self):
        self.assertTrue(json.loads(run(self.fl, "--json", "callers", "routes.helper")))

    def test_setup_finds_the_service(self):
        for root in (self.api, self.dj, self.fl):
            self.assertIn("index 1 service", run(root, "setup", "--dry-run"))


if __name__ == "__main__":
    unittest.main()
