"""How gw trace and gw callers print: tests apart, where each function is, long trees cut by depth, --code; and the
writes that only show through a query builder, a derived builder, or SQL kept in a variable."""
import json
import os
import shutil
import tempfile
import unittest

from graphwine import build
from tests.test_find import gw
from tests.test_ruby import run

RUBY = {
    "Gemfile": "gem 'rails'\n",
    "config/routes.rb": "Rails.application.routes.draw do\n  post '/votes' => 'votes#create'\n  post '/ballots/:id/close' => 'ballots#close'\nend\n",
    "app/models/application_record.rb": "class ApplicationRecord < ActiveRecord::Base\nend\n",
    "app/models/vote.rb": """class Vote < ApplicationRecord
  def self.on(user)
    v = Vote.where(user_id: user).first_or_initialize
    v.save!
    v.recount
  end

  def recount
    query = <<~SQL
      UPDATE scores SET total = 1
      WHERE id = ?
    SQL
    row = Vote.connection.exec_query(query, "Recount", [id]).first
    Vote.connection.execute(<<~SQL)
      DELETE FROM stale_scores
    SQL
    row
  end
end
""",
    "app/controllers/votes_controller.rb": "class VotesController < ApplicationController\n  def create\n    Vote.on(1)\n  end\nend\n",
    "app/controllers/ballots_controller.rb": "class BallotsController < ApplicationController\n  def close\n    1\n  end\nend\n",
    "spec/models/vote_spec.rb": "describe Vote do\n" + "".join(f"  it 'case {i}' do\n    Vote.on({i})\n  end\n" for i in range(5)) + "end\n",
}
DEEP = "class Deep\n  def go\n" + "".join(f"    first_{i}\n" for i in range(9)) + "    the_last\n  end\n" + "".join(
    f"  def first_{i}\n" + "".join(f"    inner_{i}_{j}\n" for j in range(9)) + "  end\n" + "".join(f"  def inner_{i}_{j}\n    1\n  end\n" for j in range(9))
    for i in range(9)) + "  def the_last\n    1\n  end\nend\n"
RUST = {
    "Cargo.toml": '[package]\nname = "shop"\nversion = "0.1.0"\n',
    "src/main.rs": """struct Raw { id: i64 }
struct Order { id: i64 }

impl Raw {
    fn pack(&self) -> i64 { self.id }
}

impl Order {
    fn seal(&self) -> i64 { self.id }
}

fn place(order: Raw) -> i64 {
    let id = order.pack();
    let order = Order::builder().id(id).build();
    order.seal()
}

fn save() {
    let mut b = sqlx::QueryBuilder::new("insert or ignore into orders(id) ");
    b.build();
}

fn main() {
    place(Raw { id: 1 });
    save();
}
""",
}


def write(root, files):
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)


class TreeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rb, cls.rs = tempfile.mkdtemp(prefix="gw-tree-"), tempfile.mkdtemp(prefix="gw-tree-")
        write(cls.rb, dict(RUBY, **{"app/models/deep.rb": DEEP}))
        write(cls.rs, RUST)
        for r in (cls.rb, cls.rs):
            build.ensure(r)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.rb, ignore_errors=True)
        shutil.rmtree(cls.rs, ignore_errors=True)

    def test_callers_put_tests_apart(self):
        out = run(self.rb, "callers", "Vote.on")
        self.assertIn("app/controllers/votes_controller.rb:3", out)
        self.assertIn("5 tests in 1 file (gw tests Vote.on, or --all)", out)
        self.assertNotIn("case 1", out)
        self.assertIn("case 1", run(self.rb, "callers", "Vote.on", "--all"))
        self.assertEqual(6, len(json.loads(run(self.rb, "--json", "callers", "Vote.on"))["callers"]))

    def test_ruby_writes(self):
        out = run(self.rb, "trace", "POST /votes")
        for want in ("Vote.save!", "scores.update", "stale_scores.delete", "→ app/models/vote.rb:2", "→ vote.rb:8"):
            self.assertIn(want, out)

    def test_long_tree_is_cut_by_depth(self):
        out = run(self.rb, "trace", "Deep.go")
        self.assertIn("Deep.the_last", out)
        self.assertNotIn("inner_0_0", out)
        self.assertIn("cut at depth 1; + marks 9 functions", out)
        self.assertIn("inner_8_8", run(self.rb, "trace", "Deep.go", "--all"))

    def test_code(self):
        out = run(self.rb, "trace", "POST /votes", "--code")
        self.assertIn("// Vote.recount  app/models/vote.rb:8-", out)
        self.assertIn("4     v.save!", out)
        out = run(self.rb, "callers", "Vote.on", "--code")
        self.assertIn("3     Vote.on(1)", out)
        self.assertNotIn("Vote.on(2)", out)

    def test_routes_as_people_write_them(self):
        for ref in ("POST /ballots/{id}/close", "POST /ballots/:id/close", "post /ballots/:ballot_id/close", "/ballots/12/close", "/ballots/<int:id>/close", "/:id/close"):
            self.assertIn("BallotsController.close", run(self.rb, "trace", ref))
        code, out = gw(self.rb, "trace", "POST /ballots/:id/shut")
        self.assertNotEqual(0, code)
        self.assertIn("POST /ballots/{id}/close", out)

    def test_rust_builders(self):
        out = run(self.rs, "trace", "main")
        for want in ("Raw.pack", "Order.seal", "orders.insert"):
            self.assertIn(want, out)


if __name__ == "__main__":
    unittest.main()
