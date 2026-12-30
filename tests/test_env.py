"""gw config outside Spring: environment variables, framework settings, and never a secret's value.

Run: python tests/test_env.py
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_agent_paths import run, write  # noqa: E402

FILES = {
    ".env": "STRIPE_SECRET=sk-live-LEAK1\nREGION=LEAK2\n",
    ".env.example": "STRIPE_SECRET=LEAK3\nREGION=eu-west-1\n",
    "compose.yml": "services:\n  web:\n    environment:\n      REGION: eu-central-1\n      DB_PASSWORD: LEAK4\n      BROKER: amqp://user:LEAK5@mq/\n",
    "app/main.py": '''import os
from fastapi import FastAPI
from app.conf import settings

app = FastAPI()

@app.get("/region")
def region():
    # os.getenv("COMMENTED")
    return os.getenv("REGION", "nowhere") + settings.database_name

def pay():
    return os.environ["STRIPE_SECRET"], os.getenv("BROKER"), os.getenv("DB_PASSWORD", "LEAK6")
''',
    "app/conf.py": '''from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    model_config = {"env_prefix": "SHOP_"}
    database_name: str = "shop"
    token_ttl: int = 60

settings = Settings()
''',
    "app/settings.py": 'SECRET_KEY = os.getenv("SECRET_KEY", "LEAK7")\nPAGE_SIZE = 20\n',
    "app/views.py": "from django.conf import settings\n\ndef page():\n    return settings.PAGE_SIZE, settings.SECRET_KEY\n",
    "web/a.ts": "export function url() { return process.env.API_BASE || 'http://localhost'; }\nexport function two() { const { ONE, TWO: t } = process.env; return ONE; }\n",
    "lib/a.rb": "class A\n  def go\n    ENV.fetch('RB_MODE', 'fast')\n  end\nend\n",
    "go.mod": "module x\n",
    "cmd/a.go": 'package main\n\nimport "os"\n\nfunc main() { os.Getenv("GO_PORT") }\n',
    "Cargo.toml": '[package]\nname = "x"\n',
    "src/main.rs": 'fn main() { std::env::var("RS_LOG"); }\n',
    "cs/A.csproj": "<Project/>",
    "cs/A.cs": 'class Mailer { void Go(IConfiguration configuration) { var x = configuration["Mail:Host"]; var y = configuration.GetConnectionString("Main"); } }\n',
    "cs/appsettings.json": '{\n  // comment\n  "Mail": { "Host": "smtp" },\n  "ConnectionStrings": {\n    "Main": "Password=LEAK8"\n  }\n}\n',
}


class EnvTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = cls.tmp.name
        write(cls.root, "", FILES)
        run(cls.root, "index", ".")
        cls.out = run(cls.root, "config", "--all")
        cls.rows = {r["key"]: r for r in json.loads(run(cls.root, "--json", "config", "--all"))}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_no_secret_is_ever_printed(self):
        for text in (self.out, json.dumps(self.rows), run(self.root, "config", "secret")):
            self.assertNotIn("LEAK", text)
        self.assertIn("(value hidden)", self.out)

    def test_every_language(self):
        reads = {k: [x["fn"] for x in r["reads"]] for k, r in self.rows.items()}
        for key, fn in (("REGION", "main.region"), ("API_BASE", "url"), ("ONE", "two"), ("TWO", "two"), ("RB_MODE", "A.go"),
                        ("GO_PORT", "main"), ("RS_LOG", "main"), ("Mail:Host", "Mailer.Go"), ("PAGE_SIZE", "views.page")):
            self.assertTrue(any(fn in x for x in reads[key]), (key, reads[key]))
        self.assertNotIn("COMMENTED", reads)

    def test_values_defaults_and_entries(self):
        r = self.rows["REGION"]
        self.assertEqual({(v["file"], v["value"]) for v in r["values"]},
                         {(".env", "(value hidden)"), (".env.example", "eu-west-1"), ("compose.yml", "eu-central-1")})
        self.assertEqual((r["default"], r["entries"]), ("nowhere", ["GET /region"]))
        self.assertEqual(self.rows["PAGE_SIZE"]["values"][0]["value"], "20")
        self.assertEqual((self.rows["Mail:Host"]["values"][0]["value"], self.rows["Mail:Host"]["values"][0]["line"]), ("smtp", 3))

    def test_pydantic_settings(self):
        self.assertEqual(self.rows["SHOP_DATABASE_NAME"]["default"], "shop")
        self.assertEqual(self.rows["SHOP_TOKEN_TTL"]["default"], "60")
        self.assertTrue(any("region" in x["fn"] for x in self.rows["SHOP_DATABASE_NAME"]["reads"]))


if __name__ == "__main__":
    unittest.main()
