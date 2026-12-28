# Q-Park for Home Assistant

A Home Assistant custom integration that shows whether you have a running Q-Park street parking session, and lets you start, stop and extend one. It talks to the same backend as the Q-Park mobile app. Q-Park publishes no API for this, so the integration can break when the app's backend changes, and it is not affiliated with or endorsed by Q-Park.

## What you get

| Entity | Type | Meaning |
| --- | --- | --- |
| Active session | Binary sensor (running) | On while at least one session is running |
| Active session start / duration / estimated price | Sensor (timestamp, minutes, monetary) | When the active session started, how long it has run (updated with each poll) and its estimated price |
| Active session zone code | Sensor | The code of the zone of the active session (for example `5190`). It comes from Q-Park, or from your history or a zone search when Q-Park does not send it. The attributes hold the rest: `zone_name`, `zone_uid`, `address`, `city`, `license_plate` and `session_end`. The address and city come from the name of the payment point in the session (`Eindhoven - Winkelcentrum Woensel 290 A`), and for a garage from a zone lookup |
| Previous session start / duration / zone code / fee | Sensor | The same for the session that ended last. The fee is the price Q-Park charged, in its currency. The zone code sensor has the same attributes as for the active session. Read again when a session starts or ends |
| Zone code | Text | Type the code of the zone here (for example `5190`). The Start parking button parks in this zone. Leave it empty to use the zone saved in the options |
| License plate | Select (control) | The plate to park with, chosen from the plates registered in your Q-Park account. Automatic means the plate saved in the options, then the plate of your last session, then the default plate of the account. The `in_use` attribute shows which one is used |
| Payment method | Select (control) | The payment method to pay with, chosen from the active ones in your account (shown as the kind and the last four characters). Automatic works the same way as for the plate |
| Car tracker | Select (control) | The device tracker of your car. Pick it from the list. Leave it on Person who presses to search around the person only |
| Parking duration | Number (control) | Minutes the Start parking button parks for. Starts at the duration saved in the options, or 0. **0 means no end time**: the session runs until the latest end the zone allows (24 hours when the zone gives none), or until you stop it. A duration you set here is kept across restarts |
| Start parking | Button | Starts a session in the zone code above (or the saved zone), with the plate, payment method and duration above. Available when a zone, a plate and a payment method are known and no session runs. After one earlier session, the plate and payment method are known by themselves |
| Stop parking | Button | Stops the running session, available only while one runs |
| Find nearest zone | Button | Empties the Zone code box and the Nearby zone list, then looks up the street zones within 1 kilometre of the Car tracker (when it has a position) and of the person linked to the user who pressed the button, and fills the Nearby zone list with the closest 5, one per zone code. The closest is selected only when it is within 200 metres. A farther one stays on the list, and you pick it yourself; until then the Zone code box is empty, and Start parking uses the zone saved in the options, if there is one. A zone found this way can be started even when it is not in your history |
| Nearby zone | Select (control) | The closest zones from the last Find nearest zone press, shown as `<zone code> - <zone name>`, for example `5190 - Janskerkhof` (the address when a zone has no name). The attributes describe the chosen zone (`zone_code`, `zone_name`, `address`, `city`, `distance` in metres, `measured_from` the car or the person, `zone_uid`, `zone_provider`, `latitude`, `longitude`), and `zones` lists the same for every zone found within 1 kilometre (up to 50), also the ones that did not fit in the list of 5. Choosing one puts its code in the zone code box |
| Refresh now | Button | Reads Q-Park again at once (sessions, history, plates and payment methods), the same as the qpark.refresh_now action. After a start it also reads a few times by itself until the session shows up |

The active session sensors are unknown while no session runs. The previous session sensors are unknown until one has ended. The integration reads the running session every 5 minutes by default. Each read comes up to one minute earlier or later, at random, so many installations do not all call Q-Park at once. Change the interval (1 to 60 minutes) in the Configure dialog; a read is never closer than 30 seconds to the one before. The history for the last session is read when Home Assistant starts and whenever a session starts or ends, and the address of a zone is looked up once. The running session duration only moves when a read happens. Run `qpark.refresh_now` to read everything at once. Starting or stopping a session from Home Assistant also reads at once. Turn "Read Q-Park automatically" off in the Configure dialog to stop the timer: Q-Park is then read at setup, after a start or stop from Home Assistant, and when you run `qpark.refresh_now`. A session you start or stop in the Q-Park app then shows up only after a refresh.

## Installation

1. In HACS, add this repository as a custom repository of type Integration, then install Q-Park.
2. Restart Home Assistant.
3. Add the integration under Settings, Devices & services, Add integration, Q-Park.

To install without HACS, copy `custom_components/qpark` into the `custom_components` folder of your configuration.

## Setup

Setup asks for two things.

1. **The API key of the Q-Park app.** The Q-Park app sends one API Management subscription key (header `Ocp-Apim-Subscription-Key`) with every request. It is the same for every user and ships inside the app, so this repository does not include it. Read it from your own copy of the app with the helper script:

   1. Get the package of the Q-Park Android app as an `.xapk` or `.apk` file, for example with an app that exports the apps on your phone.
   2. Install Python 3.14 or newer and download [`scripts/find_api_key.py`](scripts/find_api_key.py) from this repository.
   3. Run `python find_api_key.py path/to/qpark.xapk`. The script prints the key, and copying the output into the setup dialog is all that is left to do. It only reads the file you give it and never contacts Q-Park. If it prints more than one key, try each one.

   The key sits in a compressed part of the app, so searching the package for text does not find it. The script unpacks that part first. The key of the test and acceptance servers in the same package is not used.
2. **Your Q-Park e-mail address and password.** Enter them in the same dialog. Home Assistant sends them to the Q-Park login once, the same way the app does, and gets login tokens back.

Home Assistant keeps a refresh token and never stores your password, and renews the access token by itself. If Q-Park rejects the refresh token, Home Assistant asks you to log in again. To log out, delete the integration. That removes the stored tokens from Home Assistant. The integration does not revoke the token at Q-Park, so log out of the app's account there too if you need that.

After setup you can set the zone code, plate, payment method and duration in the entities of the Q-Park device. In the Configure dialog, a duration of 0, or an empty one, also means no end time. The Configure dialog saves the same values as defaults. A value in an entity wins over the Configure dialog, and that wins over your last session.

## Actions

All actions take an optional `config_entry_id`, needed only when more than one Q-Park account is set up.

| Action | Fields | What it does |
| --- | --- | --- |
| `qpark.refresh_now` | none | Reads the active session and the previous session from Q-Park right now, without waiting for the next poll |
| `qpark.start_session_in_zone` | `zone_code`, optionally `license_plate`, `payment_setup_id`, `duration` or `end_time` | Starts a session in the zone with this code, with the plate, payment method and duration of the device as defaults. A `duration` of 0 means no end time |
| `qpark.start_session` | `zone_code` and/or `zone_uid`, `license_plate`, `payment_setup_id`, `duration` or `end_time`, and optionally `zone_country_code`, `zone_provider`, `parking_type`, `plate_country_code` | Starts a street parking session. A `duration` of 0 means no end time |
| `qpark.stop_session` | optional `session_id` | Stops the given session, or every running session |
| `qpark.set_end_time` | `duration` or `end_time`, optional `session_id` | Changes the planned end |
| `qpark.get_session_history` | optional `limit` (default 10) | Returns the ended sessions, newest first, with the zone code, plate, price and the payment method id to use in `start_session` |
| `qpark.find_nearby_zones` | `entity_id` (device tracker, person or zone) or `latitude` and `longitude`, optional `radius` (metres, default 300) and `limit` (default 10) | Returns the parking zones around that point, closest first, with the zone code to use in `start_session` |

Example:

```yaml
action: qpark.start_session
data:
  zone_code: "5190"
  license_plate: AB-123-C
  payment_setup_id: 00000000-0000-0000-0000-000000000000
  duration: 60
```

Two codes name a street zone. The zone code is the short number the app and the signs show (for example `5190`). The zone id is the internal one (for example `772.C34`). A zone code alone works for a zone you parked in before, because the integration reads the rest of the zone from your history. For a new zone, run `qpark.find_nearby_zones` with your car's device tracker (Developer tools, Actions, or a script that uses the response). It returns both for every zone, with the operator in `zone_provider`. Pass `zone_uid`, `zone_provider` and the `zone_code` to `start_session`.

A street zone has one or more payment points, each with its own code and a name such as `Utrecht - Keizerstraat 33BIS`. The nearby search lists every payment point as its own entry, and takes the city and the street address from that name.

Checked against the live backend: the zone search for Q-Park garages and for street zones, the active sessions call and the parking history. Not checked: starting and stopping a session. The address sensor depends on a zone lookup that returned no data for a garage, so it can stay unknown.

Run `qpark.get_session_history` to see the payment method id (`payment_setup_id`) of your earlier sessions, and the codes of the zones you parked in.

## Known limits

- Only street parking sessions (the app's mobile short term parking) can be started. Garage and season ticket sessions show up as running sessions but are not started or stopped here.
- The request and response shapes were read from the app, not from documentation. The start call has not been run against a real account yet, so treat the first start as a test and check the app.
- Starting a session can cost money. Automations that start sessions should be written with care.
- Reconfiguring the API key needs removing and adding the integration again.

## Troubleshooting

- **"The e-mail address, the password or the API key was not accepted"**: one of the three is wrong. Check that you can log in to the Q-Park app with the same e-mail address and password. If you log in to Q-Park with a social account, set a password for it first.
- **Unavailable entities**: the integration could not reach Q-Park. Check the Home Assistant log for the integration `qpark`.
- Download diagnostics from the integration page when you report a problem. Tokens, the API key and plates are redacted.

## Development

```bash
python -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/mypy
.venv/bin/pytest
python scripts/check_translations.py
```

The client in `custom_components/qpark/api.py` has no Home Assistant imports, so it can be used on its own.

## License

MIT, see `LICENSE`.

