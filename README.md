# Theme Park Clock

Free, automatic, day-stamped dashboards of theme park queue times and weather.

- **Queue data:** Queue-Times.com (free, needs the "Powered by Queue-Times.com" credit, which is already on every page)
- **Forecasts:** each ride's recent queues, adjusted for weekday, school and public holidays, peak dates (`config.json`) and the weather forecast (`expected_factor` in `build.py`). How much rain, cold, wind and heat matter is learned from our own readings.
- **Weather:** MET Norway (free including commercial use, CC BY 4.0, credited on every page)
- **Runs on:** GitHub Actions (collects every 15 minutes) and GitHub Pages (hosts the site), both free

## What you get

- `docs/days/today.html` ("Today in full", every park on its own local day, with today's forecast only until it opens) and `docs/days/YYYY-MM-DD.html`: one short dashboard per day, limited to the country picked on the home page's map. Each park is a folded card with its status right now (today only), that day's opening hours, how busy it was, its average queue, average availability, number of rides that opened and busiest ride, best mix of availability and queue first, with its rank; opening it shows hour-by-hour heat maps of queues and ride availability (actual and forecast), temporary delays and weather, and every ride's own averages and heat maps, which are loaded from `docs/days/<day>/<country>.json` when the list is opened, in order of popularity, A to Z or by area (`docs/days/order/<country>.json`). Live queues and best times to ride are on the park's own page.
- `docs/days/forecast-YYYY-MM-DD.html`: the same page for each of the seven days after today, with our forecasts only. Parks closed that day, or without enough recent readings, say so. Once the day arrives the address leads to the today page.
- `docs/index.html`: a one-screen home dashboard: live summary tiles, a map of the UK and Europe (click a country to filter its parks), and a park list that can sort by busiest, A to Z or nearest (location stays in the visitor's browser), plus a last-14-days tab.
- `docs/parks/<park>.html`: one page per park with live ride queue times and its day-by-day history.
- `docs/availability/`: the same cards as the day pages (same code, `assets/days.js` with `AVAIL` set; forecast pages for the week ahead too), about ride availability only: actual, forecast and the last 7 days, highest first. What it measures, per day: park hours against the hours rides were actually running, split into breakdowns, unplanned all-day closures and late opening / early closing. Scheduled closures (winter, refurbishment) are left out. Add known closures by hand in `config.json` under `scheduled_closures`, for example `{"alton-towers": ["Nemesis Reborn"]}`.
- `docs/data/daily_summary.csv`: one row per park per day. Open it in a spreadsheet when writing a video script.

Every hour-by-hour heat map on the site is drawn by `assets/heat.js` and `assets/heat.css`: hours across, then queue actual and forecast, then availability actual and forecast, solid for actual and pale for forecast. Change the look there and it changes everywhere.

## One-time setup (about 15 minutes)

1. Create a free GitHub account if you don't have one, then create a **new public repository** (for example `park-dashboards`).
2. Upload everything in this folder to it, including the hidden `.github` folder.
3. Edit `config.json` and set `contact_for_met_norway` to your email address. MET Norway's terms require a contact in every request.
4. In the repository go to **Settings → Pages**: set Source to "Deploy from a branch", branch `main`, folder `/docs`, then Save.
5. Go to **Actions**, enable workflows if asked, open "Collect and build dashboards" and click **Run workflow** once to test it.

Your site will then be at `https://<your-username>.github.io/park-dashboards/`, and it updates itself every 15 minutes while parks are open.

The live site uses the custom domain **https://themeparkclock.co.uk** (`docs/CNAME`; DNS on Cloudflare). If you fork this without a custom domain, delete `docs/CNAME` and set `BASE` in `build.py` to `/<repo-name>/`.

## Choosing parks

Edit `config.json`:

- `parks`: named parks with a friendly label (Paris, Alton Towers, Thorpe Park, Chessington, LEGOLAND Windsor, Paultons, Pleasurewood Hills, Drayton Manor, Blackpool Pleasure Beach, Flamingo Land).
- `include_all_parks_in_countries`: automatically adds every other park Queue-Times covers in those countries (currently the whole UK).

If a named park isn't covered by Queue-Times, the run logs a warning and skips it. To see exactly what is covered, run `python list_parks.py` on your own computer.

## YouTube uploads
The nightly job leaves finished reels on the "reels" release, and `youtube.yml` uploads them to the channel as
**private**. The UK top parks reel turns public by itself at 5:30pm the evening before, the ride timeline at 7am on the day
and the UK availability reel at 9am on Saturdays (UK time). Watch or stop them in YouTube Studio before then. Any other reel is only uploaded on request and
stays private until it's made public there. It needs the repository secrets
`YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET` and `YOUTUBE_REFRESH_TOKEN`; without them it does nothing.
See `youtube_upload.py` for the details.

## Usage dashboard
`usage/` counts visits anonymously and shows Daz the totals at `/usage`, behind a password. See `usage/README.md`.

## Notes

- Nothing is recorded while a park is closed, so winter days for UK parks will show "closed / no data".
- Posted waits are what the parks publish, and they're often padded. The site says this in its footer.
- Data is stored in a SQLite database (`data/parks.db`), kept on the **database** release of the private repository `ThemeParkClock-Backups` rather than here, because the data sources' terms don't allow their data to be offered for download. The `BACKUP_TOKEN` secret gives the collector access (a fine-grained token with Contents: read and write on that repository; renew it before it expires). Each run downloads it, adds the new readings and uploads it again; `parks-backup.db.gz` is a copy from the start of each day. To look at the data, download `parks.db.gz` from that repository's Releases page, unzip it and open it in the free DB Browser for SQLite (the `queue_readings` and `weather_readings` views show one row per reading). `python db.py export <folder>` writes it back out as one CSV per day. See `db.py` for details.
- Popularity compares how many people are queuing (average wait × riders per hour) at attractions where the busiest rides' capacities are published, and average waits elsewhere. The capacities in `capacities.csv` were looked up once on Wikipedia (CC BY-SA 4.0, source page per ride) and are loaded into the database's `ride_capacity` table; edit the file to correct or add one.
- Weather is cached for at least 30 minutes per park and honours MET Norway's `Expires` header, as their terms ask.

## Short videos (YouTube Shorts / Facebook Reels)

`shorts.py` turns the database into vertical 1080 × 1920 chart videos for the "Inside the Attractions" channel, with a caption file beside each one. Needs matplotlib and ffmpeg. Example:

    python db.py pull
    python shorts.py ride --park disneyland-park-paris --ride "Peter Pan's Flight" \
        --ride-minutes 3 --out shorts/peter-pan.mp4
