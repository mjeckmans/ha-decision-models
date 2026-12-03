# Decision Models for Home Assistant

[![Validate](https://github.com/mjeckmans/ha-decision-models/actions/workflows/validate.yml/badge.svg)](https://github.com/mjeckmans/ha-decision-models/actions/workflows/validate.yml)

Lets automations ask **decision models**: models that do not chat, but answer
typed questions in one pass, with probabilities, in a fraction of a second.

Providers:

- **Cloudflare Workers AI**: Clef and Clef-flash (decisions) and Clairic
  (extraction).
- **Any System One compatible server**: a server that answers at
  `/v1/systemone`, the request format Clef shares with Jev and others. That
  can be a hosted decision model or one on your own computer, for example
  Ollama (0.35 or later) running the open Clef-flash weights.

You can set up several and say per call which one to ask.

Actions:

- `decision_models.decide`: yes/no, choice and score questions about the
  state of some entities.
- `decision_models.extract`: typed values (text, number, date, duration,
  list, estimate...) pulled out of a piece of text.

Both actions return their answer to the automation that called them.

Some things it suits: deciding whether an alert is worth sending now or can
wait, whether it is a good moment to air a room given the air inside and the
weather outside, which of several topics deserve a mention in a morning
summary, or pulling an order number and a date out of a message.

This is an unofficial integration and is not affiliated with Cloudflare or
any other provider.

**Status:** early (0.1). The Cloudflare provider runs daily against the real
service. The System One provider has so far only been tested against a
stand-in built from the published API descriptions.

## What leaves your home

Only what you put in a call: the entities you name (each must be on the
allow-list in the integration's options), any context you add, and your
questions, to the provider you chose (a local server keeps it at home). For
an entity that is its name, area, state, unit and the minutes since it last
changed. Nothing is sent on its own; there is no polling.

The allow-list covers the entities you name. Text you write into `context`
is sent as it is, including anything a template in it reads from other
entities, so that part is yours to watch.

## Setup

Needs Home Assistant 2026.10 or later.

1. Install it, one of two ways, and restart Home Assistant:
   - In the Marketplace (formerly HACS), add
     `https://github.com/mjeckmans/ha-decision-models` as a custom repository
     of the type Integration, then install "Decision Models" from it.
   - Or copy the folder `custom_components/decision_models` from this
     repository into the `custom_components` folder of your Home Assistant
     configuration.
2. Settings, Devices & services, Add integration, "Decision Models", and pick
   the provider:
   - **Cloudflare Workers AI**: your account ID and an API token with the
     **Workers AI** permission.
   - **System One compatible server**: its address (for Ollama at home
     something like `http://192.168.1.20:11434`), the model's name there, and
     an API key if it needs one.

   One small test request checks the details.
3. Open the integration's options and pick the entities that may be sent. The
   list starts empty.

![Choosing the provider](docs/provider.png)

![Setting up Cloudflare](docs/setup.png)

![Setting up a System One compatible server](docs/server.png)

![The options, with the list of entities that may be sent](docs/options.png)

Options: the default decision model, calls allowed per day, how long to wait
for an answer, and the "uncertain band".

## Decide

```yaml
- action: decision_models.decide
  data:
    label: bedroom_air
    entities:
      - sensor.bedroom_co2
      - sensor.bedroom_humidity
    context: "It is a bedroom. People sleep here from about 23:00."
    questions:
      notify: "Is the air bad enough that someone should open a window now?"
      urgency:
        type: score
        instructions: "How urgent is airing the room?"
        criteria: ["Not needed", "Soon", "Now"]
  response_variable: air
- if: "{{ air.ok and air.answers.notify.yes and not air.answers.notify.uncertain }}"
  then:
    - action: notify.notify
      data:
        message: "Time to air the bedroom."
```

The same call in Developer tools, Actions, with the answer underneath, and an
automation that uses it (the screenshots use made-up sensors and a stand-in
for Cloudflare):

![The decide action and its response](docs/action.png)

![An automation using the action](docs/automation.png)

A question that is just a sentence is a yes/no question. The other types are
`choice` (with `criteria` as options, each with a description) and `score`
(with `criteria` as an ordered list).

The answer:

```yaml
ok: true
model: clef-flash
label: bedroom_air
latency_ms: 61
input_tokens: 148
answers:
  notify: { type: noul, probability: 0.93, yes: true, uncertain: false }
  urgency: { type: score, score: 1.8, confidence: 0.8, ... }
```

`uncertain` is true when a yes/no probability is within the uncertain band of
0.5 (default 0.15, so between 0.35 and 0.65), or when the top option of a
choice has less than 0.5 plus the band. The models have no "I don't know"
answer, so treat uncertain answers as no answer.

With more than one provider set up, name the one to ask with
`config_entry_id` ("Provider" in the action's form). `model` overrides the
default model for one call; a System One server takes whatever name it knows.

### A local model

A local server needs no key, and nothing leaves the house. Things to know:

- The server must be reachable from Home Assistant, so it has to listen on
  the network, not only on its own computer. A server such as Ollama has no
  login of its own: everyone on that network can then use it.
- The first call after a pause can take a while, because the model is loaded
  into memory first. Raise "Wait for an answer" in the options (up to 300 s).
- Home Assistant is told the model's name at setup; use Reconfigure to change
  the address, model or key.

## Extract

Extraction needs Cloudflare Workers AI; the System One API has no extraction.

```yaml
- action: decision_models.extract
  data:
    text: "{{ trigger.event.data.body }}"
    reference_date: "{{ now().date() }}"
    fields:
      delivery: datetime
      total: { type: number, decimals: 2, unit: EUR }
  response_variable: mail
```

Returns `values` (name to value, `null` when the text does not say) and the
model's full `answers` with confidences.

Known problem: with `reference_date` set, relative dates such as "tomorrow"
have come back as the reference date itself. Written-out dates are read
correctly. Do not rely on relative dates until this is understood.

## When a call fails

By default a failed call raises an error, like any other Home Assistant
action, and the automation stops there. Failures are a timeout, the provider
being unreachable or answering with an error, and the day's allowance being
used up.

To fall back to a rule of your own instead, set `on_error: return`. The call
then returns `ok: false` with an `error`, and the automation carries on:

```yaml
- action: decision_models.decide
  data:
    on_error: return
    entities: [sensor.bedroom_co2]
    questions:
      notify: "Is the air bad enough that someone should open a window now?"
  response_variable: air
- variables:
    notify: >-
      {{ air.answers.notify.yes if air.ok and not air.answers.notify.uncertain
         else states('sensor.bedroom_co2') | float(0) > 1200 }}
```

Calls that cannot be right always raise an error, before anything is sent: an
entity that is not on the allow-list, a malformed question, a model the
provider does not have, no provider set up.

## Trying a decision before trusting it

Call the action, do not act on the answer, and compare it with what your
existing rule did. Every call fires a `decision_models_result` event with the
label and the answers (never the state that was sent), which you can log or
count. The sensor "Calls today" shows how many calls were made.

## Options

| Option | Default | Meaning |
|---|---|---|
| Entities that may be sent | none | The allow-list. A call naming any other entity is refused. |
| Decision model | `clef-flash` on Cloudflare, otherwise the model given at setup | Used by `decide` unless a call names another. |
| Calls allowed per day | 500 | Further calls that day fail with `daily_limit`. Counted per provider, reset at midnight. |
| Wait for an answer | 10 s | A slower call counts as failed. |
| Uncertain band | 0.15 | How close to 0.5 a probability must be to count as uncertain. |

To replace a token later, or change a server's address or model, use
Reconfigure on the integration. If the provider rejects the token, Home
Assistant asks for a new one by itself.

## How data is updated

Nothing is fetched on a schedule. The provider is contacted when an automation
calls an action, and once when the integration starts, with a fixed one-line
test request that checks the login ("The light is on." and one question). The
"Calls today" sensor counts action calls, not that test request.

## Troubleshooting

- **"Not on the list of entities that may be sent"**: add the entity in the
  integration's options.
- **The integration shows "Failed to set up, will retry"**: the provider could
  not be reached at startup (for a local server: is that computer on?). Home
  Assistant retries by itself.
- **Every answer is uncertain**: give the model more to go on in `context`,
  and ask about one thing per question.
- **`daily_limit`**: an automation is calling more often than expected. Check
  its trigger, then raise the limit if the number is intended.
- Diagnostics (the integration's three-dot menu) contain the options and the
  call count. The account ID, server address and token are removed from them.

## Removing

Delete the integration under Settings, Devices & services. That also removes
its stored call count. Then remove the `custom_components/decision_models`
folder (or uninstall it in the Marketplace) and restart Home Assistant. Revoke
the API token at the provider if nothing else uses it.

## Limits of this version

No images or PDFs, no decision sensors. Google's and OpenAI's own decision
APIs are not supported yet (they are not System One servers). Extraction works
with Cloudflare only. English texts only. See also "Status" at the top.

## Development

```sh
uv venv --python 3.14 .venv
uv pip install pytest-homeassistant-custom-component
.venv/bin/python -m pytest --cov=custom_components.decision_models
ruff check . && ruff format --check .
```

The integration follows Home Assistant's integration quality scale where a
custom integration can: actions registered at setup, a connection test before
setup and before configuring, runtime data on the config entry,
re-authentication and reconfiguration, translated errors, diagnostics, and
Home Assistant's own web session. The provider adapters live in
`providers.py` inside the integration, not in a separate library; a new
provider is one more class there.

## Reporting a problem

Bugs and ideas: open an issue. For anything that could expose someone's data
or token, use "Report a vulnerability" under the repository's Security tab
instead of a public issue. Never paste a token or account ID into an issue;
the diagnostics download leaves them out.

## Licence

Apache License 2.0, see [LICENSE](LICENSE). Copyright 2026 Michaël Jeckmans.
