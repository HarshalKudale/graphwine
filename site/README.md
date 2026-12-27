# graphwine website

Plain static HTML, CSS and JavaScript. No build step and nothing to install.

- `index.html` home page, `docs.html` install, setup and commands
- `demo/*.html` two maps made with `gw export` (macrozheng/mall's mall-admin, and spring-petclinic-microservices), Apache-2.0 code
- `assets/` stylesheet, script, favicon, the map screenshot and the social card (`og.png`)

Preview locally: `python3 -m http.server -d site 8000`, then open http://localhost:8000.

## Hosting

**GitHub Pages**: `.github/workflows/pages.yml` publishes this folder on every push to `main` that touches `site/`. Turn it on once in the repo's Settings > Pages > Build and deployment > Source: GitHub Actions. The site is then at https://harshalkudale.github.io/graphwine/.

**Cloudflare Pages**: create a Pages project from this repo with framework preset "None", no build command, and build output directory `site`. `_headers` sets cache and security headers there. If the site moves to another address, change the `https://harshalkudale.github.io/graphwine/` URLs in `index.html`, `docs.html`, `robots.txt` and `sitemap.xml` (canonical, Open Graph and sitemap links).

## Updating the examples

The terminal outputs on the home page are pasted from real runs of gw on mall and spring-petclinic-microservices after `gw setup` in each repo. When gw's output changes, rerun the command shown above each one and paste the new output (escape `<` and `>`). The demo maps are regenerated with:

    gw export site/demo/mall-admin.html path/to/mall/mall-admin --title mall-admin
    gw export site/demo/petclinic.html path/to/petclinic/spring-petclinic-{customers,visits,vets}-service path/to/petclinic/spring-petclinic-api-gateway --title spring-petclinic-microservices
