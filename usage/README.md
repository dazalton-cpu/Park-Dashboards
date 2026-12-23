# Anonymous usage counts

`themeparkclock.co.uk/usage` is Daz's private dashboard; both the page and its figures need the password. Everything else on the site is
still static pages on GitHub.

- `assets/usage.js` is on every page. It sends plain tallies ("Alton Towers page opened") to `/usage/count`. No cookies, no visitor or
  device ID. `assets/usage_features.json` lists the features it recognises, with their names on the dashboard. **A new button or card
  worth counting needs a line there.**
- `usage/src/worker.js` is a Cloudflare Worker that adds one to a running total per UK day, and serves the dashboard after sign-in.
  Totals live in its own small database (a SQLite Durable Object). IP addresses and browser details are never stored or logged.
- `.github/workflows/usage.yml` publishes it whenever these files change. It needs the repository secrets `CLOUDFLARE_API_TOKEN`
  ("Edit Cloudflare Workers" template) and `ANALYST_PASSWORD` (12 characters or more). To change the password, update the secret and run
  the workflow; every device is then signed out.
- Free plan: 100,000 requests and 100,000 database writes a day. Past that, counting stops until midnight UTC; nothing is charged and the
  site itself is unaffected.
- Keep `privacy.html` (`privacy_page()` in `build.py`) true if what is counted changes.

Try it locally: `cd usage && npx wrangler dev --var TEST:1 --var ANALYST_PASSWORD:something-long`.
