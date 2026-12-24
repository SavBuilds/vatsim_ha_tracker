# VATSIM ATC Tracker for Home Assistant

Know when ATC comes online along your route before you call them. This integration follows your VATSIM pilot connection and gives Home Assistant your position, the controller covering you, the sector you are about to enter and when, your filed route as a line on a map, the ATIS at your departure or arrival, and the boundaries of every controller online right now.

It is a custom integration: one install, one setup dialog that asks for your VATSIM CID, no extra Python packages and no add-on.

Needs Home Assistant 2026.10 or later.

**Status: beta (2.0.0b24).** Version 2 is a rewrite of this project as a Home Assistant integration. The tracking logic is the same as version 1, the AppDaemon app, and was compared against it on live data. The Home Assistant side is new. Expect rough edges and please report them.

---

## What you get

**Pilot connection**
- Detects when your CID connects and disconnects, debounced so one missed poll is not a disconnect.
- Your aircraft as a device tracker (callsign, altitude, groundspeed, heading), so any map card can follow it.
- A session track: the breadcrumb trail of the current connection, broken cleanly if you respawn somewhere else.
- Your last position, kept across restarts, so the map is not blank between flights.

**ATC coverage**
- Whether the airspace you are in is controlled, and by whom (callsign and frequency).
- Centre and FSS boundaries come from the VAT-Spy Client Data Update Project, downloaded by the integration. Approach and departure boundaries are optional and come from a SimAware TRACON Project file you supply. Tower, ground and delivery do not count for coverage; they count only for whether the ATIS airport has ATC (below).
- A map layer of every online controller's boundary, plus the sector you are in and the next one.
- Above 18,000 ft, approach and departure sectors are ignored, so cruise is not cluttered with terminal coverage below you.

**Lookahead**
- Projects your track forward (10 minutes by default) and predicts the next controlled sector, with an ETA and a distance.
- Holds the prediction when it would be noise: below 30 kt, with a heading still changing, or with too little history. The sensor says why it skipped.

**Route**
- Draws your filed flight plan as a line, resolved against navigation data you supply: fixes, navaids, airways and oceanic lat/lon points. SID and STAR names and anything it cannot place are skipped and counted, never guessed.
- Expands North Atlantic Tracks from natTrak.

**Airport ATIS**
- On the ground at your filed departure: the departure ATIS. Airborne and within 100 nm of your arrival: the arrival ATIS. Or type any airport into the ATIS airport box to pin it, connected or not.
- When the airport has no ATIS online, its METAR, with the flight category.
- When the airport has no ATC online, the frequency to use: the CTAF VATSIM lists for it, the same one your pilot client's `.ctaf` command gives, or UNICOM 122.800 (Code of Conduct B5) where VATSIM lists none. It comes from VATSIM's own airport data (the AIP at my.vatsim.net), looked up once per airport and kept for six hours. Until the first answer arrives, or while lookups fail, the card says the CTAF is not known rather than guessing. Within 10 nm of that airport with nobody covering you, the dashboard's active frequency shows the CTAF instead of 122.800, or says it is not known yet. "No ATC" means no delivery, ground or tower for the airport, and no approach or centre whose area covers it; an approach controller is found by area only when a SimAware file is set, otherwise only when its callsign names the airport.

**Health**
- One diagnostic sensor reports feed age, the state of boundaries, navigation data and NAT tracks, the navigation data cycle and its expiry, and the last errors. Everything fails soft and says so there.
- Problems you should know about are raised as **Repairs** (Settings > System > Repairs) with no setup: the feed cannot be reached or has gone stale, the tracker has stopped, sector boundaries, approach boundaries or navigation data did not load, navigation data has expired, METAR lookups keep failing, an alert could not be delivered, VATSIM's airport list did not load, CTAF lookups keep failing. Each one says what to check and clears itself when the problem is gone.

**Alerts**
- Pushed and spoken, with no YAML: a controller came online covering you, the next controller ahead changed, the ATIS letter changed, your top of descent is near. See "Alerts" below.

**Top of descent**
- An estimate of where to start down to your filed arrival, and a warning a few minutes before it (5 by default). Neither VATSIM nor the simulator publishes a top of descent, so it is worked out from the feed with the 3 to 1 rule. See "Top of descent" below.

---

## Install

**With HACS (or the Home Assistant Marketplace, where your version has it)**

1. Add this repository as a custom repository of type **Integration**: `https://github.com/SavBuilds/vatsim_ha_tracker`
2. Install **VATSIM ATC Tracker** and restart Home Assistant.

**By hand**

1. Copy the folder `custom_components/vatsim_atc` into your Home Assistant `config/custom_components/` folder.
2. Restart Home Assistant.

**Then set it up**

Settings > Devices & services > Add integration > **VATSIM ATC Tracker**, and enter your VATSIM CID. That is the only required setting. No VATSIM login or API key is used.

Within about 20 seconds the device "VATSIM Tracker" shows a feed health of `healthy`.

---

## Optional data

Both are set under the integration's **Configure** button. Paths are as Home Assistant sees them, so a folder on your config share is `/config/...`.

**Navigation data** (for the route line and NAT tracks). The integration reads X-Plane 12 format files: `earth_fix.dat`, `earth_nav.dat`, `earth_awy.dat`, `earth_aptmeta.dat`. This repository ships none.

- Navigraph subscribers: in Navigraph FMS Data Manager, add an X-Plane 12 entry with a manual path pointing at a folder on your Home Assistant config share, for example `vatsim/navdata`. Run it again each AIRAC cycle; the integration notices changed files within the hour.
- Otherwise: copy the same four files from your own X-Plane 12 installation.
- Then set the navigation data folder to, for example, `/config/vatsim/navdata`.

**Approach and departure boundaries.** Build one file from the SimAware TRACON Project on any PC with Python and git. The build script is in this repository, not in what HACS installs, so clone both, side by side:

```
git clone https://github.com/SavBuilds/vatsim_ha_tracker
git clone https://github.com/vatsimnetwork/simaware-tracon-project
python vatsim_ha_tracker/tools/build_simaware.py simaware-tracon-project TRACONBoundaries.geojson
```

Copy `TRACONBoundaries.geojson` to your config share, for example `vatsim/simaware/`, and set the SimAware path to `/config/vatsim/simaware/TRACONBoundaries.geojson`.

The other two options are the lookahead time in minutes and whether to show a METAR when an airport has no ATIS.

---

## Entities

All belong to the device **VATSIM Tracker**. The ids below are the defaults.

| Entity | State | Useful attributes |
|---|---|---|
| `binary_sensor.vatsim_tracker_pilot_connected` | on while your CID is connected | `presence_state` |
| `device_tracker.vatsim_tracker_aircraft` | position | `callsign`, `altitude_ft`, `groundspeed_kt`, `heading_deg`, `session_active`, `last_seen_ts` |
| `binary_sensor.vatsim_tracker_atc_coverage` | on while a controller covers you | `controller_callsign`, `controller_name` (for example Miami Center), `frequency`, `polygon_id`, `boundary_geojson` |
| `sensor.vatsim_tracker_next_sector` | result of the lookahead | `result_kind`, `next_controller_callsign`, `next_controller_name`, `next_frequency`, `eta_text`, `eta_minutes`, `eta_distance_nm`, `next_boundary_geojson` |
| `sensor.vatsim_tracker_destination` | which airport the ATIS card shows | `atis_online`, `atis_code`, `atis_frequency`, `range_nm`, `session`, the METAR fields, and `airport_atc` (`online`, `offline`, `unknown`), `airport_atc_callsign`, `advisory_frequency`, `advisory_source` (`vatsim_ctaf`, `vatsim_unicom`, `unknown`), `ctaf_frequency` and `ctaf_station` (what VATSIM lists, whatever the ATC state), `advisory_in_use` (`on` within 10 nm of the airport when it has no ATC) |
| `sensor.vatsim_tracker_top_of_descent` | `inactive`, `not_level`, `no_distance`, `cruise`, `approaching`, `descend_now`, `descending` | `arrival`, `cruise_level_ft`, `distance_to_tod_nm`, `minutes_to_tod`, `descent_distance_nm`, `remaining_nm`, `distance_basis` (`route` or `direct`), `wind_factor`, `lead_minutes`, `field_elevation_ft`, `field_elevation_assumed`, `flight_ended` (true once the flight is over) |
| `sensor.vatsim_tracker_flight_route` | state of the route line | `departure`, `arrival`, `resolved_waypoint_count`, `unresolved_token_count`, `route_geojson` |
| `sensor.vatsim_tracker_session_track` | state of the track | `point_count`, `track_geojson` |
| `sensor.vatsim_tracker_online_atc_boundaries` | number of controllers drawn | `all_boundaries_geojson` |
| `sensor.vatsim_tracker_feed_health` (diagnostic) | `healthy`, `degraded` or `unavailable` | `geometry_status`, `navdata_status`, `navdata_cycle`, `navdata_valid_until`, `nat_track_status`, `feed_age_seconds`, `feed_fetch_aim_seconds` (how long after each feed update the next fetch is timed), and the last errors |
| `text.vatsim_tracker_atis_airport` (configuration) | the pinned airport, blank for automatic | |

Things worth knowing when you write automations:

- **Entities are unavailable until first published**, and for up to a minute while the integration reloads with navigation data. A template trigger copes with that; a numeric state trigger set up too early may not.
- **The map layers are not recorded.** The GeoJSON attributes and the track's `points` are large and are kept out of the database by the integration.
- **Attribute types are real**: booleans are booleans and a zero is present.

---

## Dashboard

`dashboard/vatsim_dashboard.yaml` is a ready-made dashboard: status, active and next frequency, ATIS, a session map with the route, the track and the online boundaries.

1. Install three cards (HACS or the Marketplace): [button-card](https://github.com/custom-cards/button-card), [Mushroom](https://github.com/piitaya/lovelace-mushroom), [map-card](https://github.com/nathan-gs/ha-map-card). Hard-refresh the browser.
2. Settings > Dashboards > Add dashboard > New dashboard from scratch.
3. Open it, choose Edit, then the three dots > Raw configuration editor, replace everything with the file's contents, and save.

The second view, **Alerts**, shows the alert mode, the switch for each alert and the test button. They exist on every install.

The dashboard in this release does not yet draw the METAR on the ATIS card; the attributes are there if you want to add it.

---

## Alerts

Alerts are part of the integration. There is nothing to copy and no YAML to edit.

- **What is announced:** a controller came online covering you (after 20 seconds, so one who logs straight off again is not announced), the next controller ahead on your track changed, the ATIS letter at the airport on the ATIS card changed, your top of descent is within the warning time (or you are already past it when the cruise level is first seen). Controllers are named the way you would hear them where the data allows: speech says "Miami Center", and pushes show "Miami Center (MIA_06_CTR)". The names come from the VAT-Spy and SimAware data the integration already reads; where a country gives no word for its centres, "Center" is used, and without a name the callsign alone is used. Announcements are sent one at a time: one that arrives while another is being sent waits, and is checked again (its switch, the mode, and for an ATIS change whether you are still connected) before it goes. At most one of each kind waits, and a newer one replaces it, so after a delay you hear the latest next controller, not every one in between. "Sent" means Home Assistant's calls have returned: a text-to-speech call returns once the speaker has been told to play, so a speaker can still cut off one announcement with the next. A push or speech call that has not answered in a minute is given up and reported as a repair, so one stuck speaker does not hold up the rest. Giving up only ends the wait: a call Home Assistant has already handed on (to a speaker, or to a notify service that works in the background) can still play or arrive after that, over the next announcement.
- **Out of the box** alerts are pushed as a notice in the Home Assistant sidebar.
- **To send them to your phone or to speakers:** Settings > Devices & services > VATSIM ATC Tracker > Configure > Alerts. Choose where pushes go, which speakers, the text-to-speech engine, and optionally an entity that holds speech while it is on (pushes still go, and say speech was held).
- **Day to day,** on the VATSIM Tracker device: **Alert mode** (Disabled, Push and speakers, Push only, Speakers only), a switch for each of the four alerts, a switch for each speaker you chose, and **Test alert**, which sends a push and speech through everything you set, without a flight.
- **Top of descent warning time** is set under Configure > Alerts, 1 to 15 minutes.
- **Problems are pushed too,** once when a repair is raised and whatever the alert mode, so switching alerts off never hides a fault. It counts as pushed as soon as one target has taken it, even if sending to the rest is cut short: with repair pushes off, or a push no target took, it is pushed the next time it is raised. A repair still raised after a reload or restart is not pushed again. It is pushed again when it comes back after the integration has seen it fixed (data that loaded, a download that worked, or for a failed alert delivery a push that reached every target and, if you chose speakers, speech that reached every speaker, all without a failure), whether or not the repair was showing in between; one never seen either way is forgotten after six hours. Turn repair pushes off under Configure > Alerts if something else already tells you about repairs.

**Upgrading from 2.0.0b10 or earlier with the alerts package installed:**

1. Update and restart once with the package still in place. On that first start the integration copies the package's alert mode and its three alert switches into its own controls. It does this only for controls that have never been saved, so it never overrides a choice made on the new controls.
2. Under Configure > Alerts, choose your push targets, speakers, text-to-speech engine and hold entity. Speaker choices cannot be copied: the package named its speaker switches by room, the integration names them by media player. Each speaker you choose gets a switch that starts on; switch off the ones you had off.
3. Delete `packages/vatsim.yaml` and `packages/vatsim_user.yaml` from your configuration folder and restart. Until then every alert arrives twice.
4. A dashboard made from an earlier dashboard file still points at the package's helpers (`input_select.vatsim_alert_mode`, the `input_boolean.vatsim_*` switches), which are gone now. Replace its contents with this release's file as in **Dashboard** above, or point its cards at the new controls on the VATSIM Tracker device. Check any automation, script or button that called `script.vatsim_announce` or `script.vatsim_cycle_alert_mode` as well: those scripts went with the package.

---

## Top of descent

Neither the VATSIM feed nor the simulator gives a top of descent, so the integration estimates one from what the feed does give: your altitude, groundspeed, filed true airspeed and filed arrival.

- **Distance needed to descend:** 3 nm per 1,000 ft to lose, times a wind factor, plus 10 nm to slow down below 10,000 ft. From FL350 to a sea-level field in still air that is 3 x 35 + 10 = 115 nm.
- **Wind factor:** groundspeed over filed true airspeed, held between 0.7 and 1.4. The feed has no wind data; winds usually weaken lower down, so this overstates the effect by a few miles.
- **Distance to go:** along your filed route while you are within 30 nm of it and heading along it (within 45 degrees of the leg's course where you are, for two feed updates in a row, so a turn does not count), when navigation data is set and the route resolves to the arrival airport. Otherwise straight line to the airport, which is never longer than the route. A straight line errs early; the route can err late if you are given a shortcut while still on the route's heading, so treat the warning as a reminder, not a figure to fly.
- **Field elevation** is not known yet and is taken as 0 ft, which also errs early: 3 nm per 1,000 ft of elevation.
- **Cruise level** is where your altitude holds steady (within 200 ft over four feed updates, about 45 s) at or above 10,000 ft, not the filed altitude, so a level you were given instead of the one you filed is what counts. A climb slower than about 260 ft/min (200 ft in 45 s) can still read as level for a moment.
- **What it says:** "Calculated top of descent coming up.", or "At calculated top of descent." when you are already past it. No time, distance or airport code: the estimate is not exact enough to quote, and speech would spell the code letter by letter. The figures are on the sensor.
- **One warning per cruise level and arrival.** A step climb of 2,000 ft or more, or a new arrival, gives a new one. A level-off in the descent does not. Below 10,000 ft no cruise level is taken, so short low flights get no warning.
- **The flight ends** when you disconnect, or after three feed updates below 40 kt (landed, or at the gate), wherever that is. The next flight gets its own warning.
- After a restart of Home Assistant in flight, the warning can be given once more; a reload of the integration does not repeat it.

This is a cross-check for when you are away from the panel, not a replacement for your aircraft's own descent planning.

---

## Troubleshooting

- **A repair named "VATSIM ..." appeared.** Open it: it says what is wrong and what to check, and it disappears by itself once fixed. Each is raised after a delay, so a slow start or one missed download raises nothing: feed not reachable since start 10 minutes; feed not updating 3 minutes while you are connected and 15 otherwise; tracker stopped 5 minutes; processing, boundary, approach boundary, navigation data and airport list failures 5 minutes after the failure, or 30 minutes for a first load that is still running; CTAF lookups 15 minutes; expired navigation data on the second day after the cycle's last day. The delays are counted from when the integration first notices the condition, and it checks every 30 seconds, so a repair can appear up to a minute later than these figures. Reloading the integration clears its repairs, and any that still apply come back after the same delay: something that reloads it every few minutes, such as a "self-healing" automation, keeps the ones that have a delay from ever appearing.
- **Feed health is not `healthy`.** Open the entity: the attributes name what is wrong and carry the last error text.
- **No route line.** `navdata_status` on the feed health sensor says whether navigation data is `active`, `disabled` (no folder set), `configured_but_empty` (the folder holds none of the four files) or `expired`.
- **An approach controller alone reads as uncontrolled.** `app_dep_status` is not `active`: no SimAware file is set, or it could not be read.
- **A push to a phone did not arrive but no repair appeared.** A legacy `notify.mobile_app_<device>` action logs a phone it cannot reach and returns normally, so the integration cannot see the failure. Check Settings > System > Logs for `mobile_app`.
- **Logs.** Settings > System > Logs, search `vatsim_atc`. For detail, set the integration's log level to debug from its three-dot menu.

---

## Data and privacy

- **What it fetches**, every 15 seconds while Home Assistant runs, timed to just after each update of the public VATSIM data feed and never more often than VATSIM asks: the feed itself. Periodically: the VAT-Spy boundary files and natTrak. On demand: a METAR from VATSIM, falling back to aviationweather.gov, and the CTAF for the airport on the ATIS card from VATSIM's airport data (my.vatsim.net), which sees only that airport's code. Each request carries a User-Agent naming this project. Nothing is sent anywhere else.
- **What it stores**: your CID in the integration's configuration, and your aircraft's last position, callsign and CID in a file under `.storage`. The aircraft tracker's state, including callsign and position, goes into your Home Assistant database like any other entity.
- **Your CID and callsign appear in entity attributes.** Remove them before sharing a screenshot. On VATSIM a callsign, a date and a route are enough to identify the account that flew it.
- VAT-Spy and SimAware boundaries are CC BY-SA 4.0. If you publish a map drawn from them, credit those projects. See `THIRD_PARTY_NOTICES.md`.

---

## Development

The tracking logic is in `custom_components/vatsim_atc/core/engine.py` and has no Home Assistant imports. `host.py` runs it on Home Assistant's event loop: the engine's work happens on one worker thread and never on the loop.

```
python -B -m unittest discover -s tests
```

needs nothing installed. The tests for the Home Assistant side use stand-ins (`tests/ha_stubs.py`), which check the integration against itself, not against Home Assistant.

---

## Coming from version 1 (the AppDaemon app)

Version 1 is still available on the `appdaemon` branch and as the `v1.0.0-rc2` pre-release. It is no longer developed.

Version 2 needs no AppDaemon, no Python packages and no `apps.yaml`. To move over:

1. Install and set up the integration as above. It runs beside the AppDaemon app; the two do not interfere.
2. The entity ids changed: `sensor.vatsim_feed_health` is now `sensor.vatsim_tracker_feed_health`, and likewise for the other eight. `input_text.vatsim_atis_airport` is now `text.vatsim_tracker_atis_airport`. Delete `packages/vatsim.yaml` and `packages/vatsim_user.yaml` (alerts are now set under the integration's Configure button) and replace the dashboard with the file from this version.
3. Paths change from the AppDaemon container's view (`/homeassistant/vatsim/navdata`) to Home Assistant's (`/config/vatsim/navdata`).
4. Attributes now have real types. A template written for the old quirk, where `true` arrived as a string and `false` or `0` was missing, should be checked.
5. Once a flight looks right, stop the AppDaemon add-on.

---

## Licence

MIT, see `LICENSE`. Not affiliated with or endorsed by VATSIM, Navigraph, Laminar Research or SimAware.
