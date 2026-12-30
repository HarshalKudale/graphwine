"""Ruby: Rails routes, models, callbacks, jobs and mailers, Sinatra, RSpec and Minitest."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from graphwine import agent, ruby  # noqa: E402
from test_agent_paths import run, write  # noqa: E402

RAILS = {
    "Gemfile": 'source "https://rubygems.org"\ngem "rails", "~> 8.0"\n',
    "config/routes.rb": '''Rails.application.routes.draw do
  concern(:payable) { member { post :pay } }
  namespace :api do
    resources :orders, only: [:index, :show], concerns: :payable do
      resources :lines, only: :create
    end
    get "/ping", to: "health#ping", as: :ping
  end
  resource :profile, only: :show
  draw(:admin)
  root "home#index"
end
''',
    "config/routes/admin.rb": 'namespace :admin do\n  resources :people, only: [:edit, :update]\nend\n',
    "app/controllers/application_controller.rb": '''class ApplicationController < ActionController::Base
  before_action :authenticate
  def authenticate; current_user; end
  def current_user
    @current_user ||= User.find(session[:id])
  end
end
''',
    "app/controllers/api/orders_controller.rb": '''module Api
  class OrdersController < ApplicationController
    before_action :load_order, only: [:show, :pay]
    skip_before_action :authenticate, only: :index

    def index
      @orders = Order.open.where(x: 1)
      @orders.each { |o| o.total }
    end

    def show = render(json: @order.lines.map(&:price))

    def pay
      if @order.update(state: "paid")
        ReceiptJob.perform_later(@order.id)
        OrderMailer.paid(@order).deliver_later
      end
      current_user.greet
      PriceService.new.call(@order)
    end

    private

    def load_order
      @order = Order.find(params[:id])
    end
  end
end
''',
    "app/controllers/api/lines_controller.rb": "class Api::LinesController < ApplicationController\n  def create; end\nend\n",
    "app/controllers/api/health_controller.rb": "class Api::HealthController < ApplicationController\n  def ping; end\nend\n",
    "app/controllers/profiles_controller.rb": "class ProfilesController < ApplicationController\n  def show; end\nend\n",
    "app/controllers/admin/people_controller.rb": "class Admin::PeopleController < ApplicationController\n  def edit; end\n  def update; end\nend\n",
    "app/controllers/home_controller.rb": "class HomeController < ApplicationController\n  def index; end\nend\n",
    "app/models/application_record.rb": "class ApplicationRecord < ActiveRecord::Base\nend\n",
    "app/models/user.rb": "class User < ApplicationRecord\n  has_many :orders\n  def greet; end\n  def email_domain; end\nend\n",
    "app/models/order.rb": '''class Order < ApplicationRecord
  include Taggable
  belongs_to :user
  has_many :lines, class_name: "OrderLine"
  scope :open, -> { where(state: "open") }
  after_save :notify
  delegate :email_domain, to: :user

  def total = lines.sum(&:price)
  def notify; tag_all; email_domain; end
end
''',
    "app/models/concerns/taggable.rb": '''module Taggable
  extend ActiveSupport::Concern
  class_methods do
    def tagged; all; end
  end
  def tag_all; end
end
''',
    "app/models/order_line.rb": "class OrderLine < ApplicationRecord\n  def price; 1; end\nend\n",
    "app/jobs/receipt_job.rb": "class ReceiptJob < ApplicationJob\n  def perform(id)\n    order = Order.find(id)\n    order.total\n  end\nend\n",
    "app/mailers/order_mailer.rb": "class OrderMailer < ApplicationMailer\n  def paid(order); end\nend\n",
    "app/services/price_service.rb": '''class PriceService < BaseService
  def call(order)
    super
    Net::HTTP.get("https://tax.example.com/rate")
    Order.tagged
  end
end
''',
    "app/services/base_service.rb": "class BaseService\n  def call(*); end\nend\n",
    "db/migrate/20200101_create_orders.rb": "class CreateOrders < ActiveRecord::Migration[8.0]\n  def change; end\nend\n",
    "lib/tasks/orders.rake": 'namespace :orders do\n  desc "x"\n  task sweep: :environment do\n    Order.open.each(&:notify)\n  end\nend\n',
    "spec/requests/orders_spec.rb": '''RSpec.describe "Orders" do
  let(:order) { create(:order) }
  before { sign_in }

  def sign_in = order

  it "shows an order" do
    get "/api/orders/1"
  end

  it "pays" do
    post pay_api_order_path(order)
    expect(order.total).to eq 1
  end
end
''',
    "spec/models/user_spec.rb": 'RSpec.describe User do\n  it "greets" do\n    order\n    described_class.new.greet\n  end\nend\n',
    "test/models/line_test.rb": '''class LineTest < ActiveSupport::TestCase
  test "has a price" do
    OrderLine.new.price
  end
  def test_plain
    OrderLine.new.price
  end
end
''',
}
SINATRA = {
    "Gemfile": 'gem "sinatra"\n',
    "app.rb": 'require "sinatra/base"\nclass App < Sinatra::Base\n  get "/hi/:name" do\n    greet(params[:name])\n  end\n  def greet(name); end\nend\n',
}


class RubyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        for name, files in (("rails", RAILS), ("sinatra", SINATRA)):
            root = os.path.join(cls.tmp.name, name)
            write(root, "", files)
            setattr(cls, name, root)
            run(root, "index", ".")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_routes(self):
        out = run(self.rails, "entries")
        for want in ("GET /api/orders ", "GET /api/orders/{id}", "POST /api/orders/{id}/pay", "POST /api/orders/{order_id}/lines", "GET /api/ping", "GET /profile", "GET /admin/people/{id}/edit",
                     "PATCH|PUT /admin/people/{id}", "GET / ", "JOB ReceiptJob", "RAKE orders:sweep"):
            self.assertIn(want, out)

    def test_action(self):
        out = run(self.rails, "trace", "POST /api/orders/{id}/pay")
        for want in ("load_order", "authenticate", "Order.find", "Order.notify", "ReceiptJob.perform", "OrderMailer.paid", "User.greet", "PriceService.call", "BaseService.call", "Taggable.tag_all",
                     "User.email_domain", "Taggable.tagged", "https://tax.example.com/rate"):
            self.assertIn(want, out)

    def test_relations_and_filters(self):
        out = run(self.rails, "trace", "GET /api/orders")
        for want in ("Order.open", "Order.total", "OrderLine.price"):
            self.assertIn(want, out)
        self.assertNotIn("authenticate", out)
        self.assertIn("OrderLine.price", run(self.rails, "trace", "GET /api/orders/{id}"))

    def test_tests(self):
        out = run(self.rails, "tests", "Api::OrdersController.pay")
        self.assertIn("pays", out)
        self.assertIn("bundle exec rspec spec/requests/orders_spec.rb:11", out)
        self.assertIn("shows an order", run(self.rails, "tests", "Api.OrdersController.show"))
        out = run(self.rails, "tests", "OrderLine.price")
        self.assertIn("has a price", out)
        self.assertIn("test_has_a_price|test_plain", out)
        self.assertNotIn("user_spec", run(self.rails, "callers", "orders_spec.order"))  # another spec's let

    def test_sinatra_and_setup(self):
        self.assertIn("App.greet", run(self.sinatra, "trace", "GET /hi/{name}"))
        self.assertEqual("rails (Gemfile)", agent.detect_services(self.rails)[0][1])
        self.assertEqual("sinatra (Gemfile)", agent.detect_services(self.sinatra)[0][1])

    def test_singular(self):
        for many, one in (("statuses", "status"), ("categories", "category"), ("boxes", "box"), ("people", "person"), ("news", "news"), ("orders", "order"), ("addresses", "address")):
            self.assertEqual(one, ruby.singular(many))


if __name__ == "__main__":
    unittest.main()
