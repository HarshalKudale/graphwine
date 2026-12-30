"""Vue and Svelte components: markup and script as one function, router pages, Pinia, Nuxt and SvelteKit conventions.

Run: python tests/test_sfc.py
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_agent_paths import run, write  # noqa: E402

VUE = {
    "package.json": '{"name": "shop"}',
    "src/main.ts": "import { createApp } from 'vue'\nimport App from './App.vue'\ncreateApp(App).mount('#app')\n",
    "src/App.vue": "<template>\n  <!-- <Ghost/> -->\n  <router-view />\n  <SiteNav />\n</template>\n<script setup>\nimport SiteNav from './SiteNav.vue'\n</script>\n",
    "src/SiteNav.vue": "<template><p>don't {{ title() }}</p></template>\n<script setup>\nfunction title() { return 'x' }\n</script>\n",
    "src/router.ts": '''import Cart from '@/views/Cart.vue'
export const routes = [
  { path: '/cart', component: Cart, children: [{ path: ':id', component: () => import('@/views/Line.vue') }] },
  { path: '/basket', component: Cart },
]
''',
    "src/stores/cart.ts": '''import { defineStore } from 'pinia'
import { post } from '../http'
export const useCart = defineStore('cart', {
  state: () => ({ lines: [] }),
  actions: {
    async add(id) { await this.sync(id) },
    async sync(id) { await post('/cart', id) },
  },
})
export const useUser = defineStore('user', () => {
  function login() { refresh() }
  const refresh = () => post('/me', 1)
  return { login }
})
''',
    "src/http.ts": "export function post(url, body) { return fetch(url, { method: 'POST', body }) }\n",
    "src/views/Cart.vue": '''<template>
  <div v-if="ready(1)" @keydown.esc="close">
    <line-item
      v-for="l in lines()"
      :key="l.id" :label="money(l.price > 3 ? 1 : 2)"
      @remove="(id) => { drop(id) }"
      @click="add(l.id)" />
  </div>
</template>

<script setup lang="ts">
import { useCart } from '../stores/cart'
import LineItem from '../components/LineItem.vue'
import { useUser } from '../stores/cart'

const cart = useCart()
const user = useUser()
function ready(n: number) { return n > 0 }
function lines() { return cart.lines }
function money(n: number) { return n }
const drop = (id: number) => { user.login() }
const add = (id: number) => cart.add(id)
const close = () => {}
window.addEventListener('blur', onBlur)
function onBlur() {}
</script>

<style>
.a > .b { color: red }
</style>
''',
    "src/views/Line.vue": '''<script>
import LineItem from '../components/LineItem.vue'
export default {
  components: { LineItem },
  created() { this.load() },
  computed: { total() { return this.sum(1) } },
  methods: {
    load() { return this.sum(2) },
    sum: function (n) { return n },
  },
}
</script>
<template><LineItem @click="load" /></template>
''',
    "src/components/LineItem.vue": "<template><b><slot /></b></template>\n",
}
KIT = {
    "package.json": '{"name": "kit"}',
    "src/lib/Badge.svelte": "<b>hi</b>\n",
    "src/lib/api.js": "export async function save(x) {}\nexport function focus(node) {}\nexport function fmt(x) { return x }\n",
    "src/routes/(app)/post/[slug]/+page.svelte": '''<script>
  import Badge from '$lib/Badge.svelte';
  import { focus, fmt } from '$lib/api.js';
  let { data } = $props();
  function publish() {}
</script>

{#each data.items as item (item.id)}
  <Badge title="a {fmt(item)}" />
{/each}
<input use:focus onkeydown={(e) => { if (e.key > 1) { publish(); } }} />
''',
    "src/routes/(app)/post/[slug]/+page.server.js": '''import { save } from '$lib/api.js';
export async function load({ params }) { return {}; }
export const actions = {
  default: async () => { await save(1); },
  publish: async () => { await save(2); }
};
''',
    "src/routes/api/ping/+server.js": "export function GET() { return new Response('') }\n",
}
NUXT = {
    "nuxt.config.ts": "export default defineNuxtConfig({})\n",
    "app/pages/users/[id].vue": "<template><CardBody /><CardHead /></template>\n<script setup>\nconst u = useUser()\n</script>\n",
    "app/components/card/Body.vue": "<template><i/></template>\n",
    "app/components/card/CardHead.vue": "<template><i/></template>\n",
    "app/composables/user.ts": "export function useUser() { return 1 }\n",
    "server/api/users/[id].get.ts": "export default defineEventHandler((event) => { return useUser() })\n",
}


def repo(files):
    tmp = tempfile.TemporaryDirectory()
    write(tmp.name, "", files)
    run(tmp.name, "index", ".")
    return tmp


class SfcTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = [repo(VUE), repo(KIT), repo(NUXT)]
        cls.vue, cls.kit, cls.nuxt = [t.name for t in cls.tmp]

    @classmethod
    def tearDownClass(cls):
        for t in cls.tmp:
            t.cleanup()

    def has(self, out, *names):
        for n in names:
            self.assertIn(n, out)

    def test_markup_calls(self):
        out = run(self.vue, "callees", "Cart")
        self.has(out, "Cart.ready", ":2", "Cart.close", "LineItem", ":3", "Cart.lines", ":4", "Cart.money", ":5", "Cart.drop", ":6",
                 "Cart.add", ":7", "cart.useCart", ":16", "Cart.onBlur")
        out = run(self.vue, "callees", "App")
        self.assertIn("SiteNav", out)
        self.assertNotIn("Ghost", out)
        self.assertIn("SiteNav.title", run(self.vue, "callees", "SiteNav"))

    def test_pages_and_start(self):
        out = run(self.vue, "entries")
        self.has(out, "PAGE /cart, /basket", "PAGE /cart/{id}", "MAIN")
        self.assertIn("SiteNav", run(self.vue, "trace", "main.<module>"))

    def test_pinia(self):
        self.assertIn("Cart.add", run(self.vue, "callers", "CartStore.add"))
        self.assertIn("CartStore.sync", run(self.vue, "callees", "CartStore.add"))
        self.assertIn("HTTP POST /cart", run(self.vue, "trace", "CartStore.add"))
        self.assertIn("HTTP POST /me", run(self.vue, "trace", "Cart.drop"))

    def test_options_component(self):
        self.assertIn("Line.sum", run(self.vue, "callees", "Line.load"))
        out = run(self.vue, "callers", "Line.load")
        self.has(out, "Line.created", "Line.render", ":13")

    def test_sveltekit(self):
        out = run(self.kit, "entries")
        self.has(out, "PAGE /post/{slug}", "LOAD /post/{slug}", "POST /post/{slug} ", "POST /post/{slug}?/publish", "GET /api/ping")
        out = run(self.kit, "callees", "SlugPage")
        self.has(out, "Badge", ":9", "api.fmt", "api.focus", ":11", "SlugPage.publish")

    def test_nuxt(self):
        self.has(run(self.nuxt, "entries"), "PAGE /users/{id}", "GET /api/users/{id}")
        self.has(run(self.nuxt, "callees", "UsersId"), "Body", "CardHead", "user.useUser")


if __name__ == "__main__":
    unittest.main()
