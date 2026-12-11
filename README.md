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
- `decision_models.test`: runs made-up cases through your questions and
  says which answers came out as expected.
- `decision_models.pace`: says whether something may happen now, at most
  once per stretch of time for each label. It asks no model.

All actions return their answer to the automation that called them.

The models do not reason, so the integration can work out **facts** about an
entity before asking: which band a reading falls in, how it changed over a
window, how long a door has been open. See "Facts".

Some things it suits, with the kind of answer each takes:

| Question | Answer | What the model reads |
|---|---|---|
| Does this room need airing? | yes or no | CO2 with its band and trend, the time of day |
| Has the front door been left open by mistake? | yes or no | how long it has been open, who is home, motion in the hall |
| What should happen with the laundry? | a choice: hang out, wait, later | the washer's power with a band, its door, who is home |
| Which lighting fits the living room now? | a choice: bright, cosy, film, off | the player, the sun, motion |
| What happens to this alert? | a choice: now, hold, drop | the message, quiet hours, who is home |
| How urgent is watering the plants? | a score: not needed, in the next days, today | soil moisture with band and trend, the weather |
| How soon does this battery need replacing? | a score on four levels | its level and how fast it sinks |

Nothing in the integration is specific to one of these. The same facts,
clear cases, change detection, blueprints and decision entities work for
all three kinds of answer. Also: pulling an order number and a date out of a
message (`extract`).

This is an unofficial integration and is not affiliated with Cloudflare or
any other provider.

**Status:** early (0.6). The Cloudflare provider runs daily against the real
service, yes or no, choices and scores (a score comes back with its
distribution there). The System One provider has been run against a local Clef-flash
(the MLX build, behind a small server) as well as a stand-in. The
blueprints and the Decide action are covered by tests with use cases
from laundry to lighting, for yes or no, choices and scores; a set of such
made-up cases was also put to a real Clef-flash (26 of 29 as expected).

## What leaves your home

Only what you put in a call: the entities you name (each must be on the
allow-list in the integration's options), any context you add, and your
questions, to the provider you chose (a local server keeps it at home). For
an entity that is its name, area, state, unit and the minutes since it last
changed, plus the facts you asked for about it: its band, how it changed,
the attributes you named (see "Facts"). The history itself is never sent.

A call goes out when an automation calls an action and when a decision
entity you made sees its facts change. Nothing else is sent, apart from one
fixed test sentence when the integration starts (see "How data is
updated").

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

The other options are listed under "Options" below.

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
  notify: { type: noul, probability: 0.93, yes: true, certainty: 0.93, uncertain: false }
  urgency: { type: score, score: 1.8, level: 2, level_name: Now, certainty: 0.8, ... }
```

Every answer, whatever its kind, also carries `certainty`: the probability
of the verdict itself. For yes or no that is the probability of the side it
came down on, for a choice that of the chosen option, for a score that of
the level the score rounds to. A score also comes with `level` (the whole
level, from 0) and `level_name` (that level's text), so nothing that acts on
it has to round. A score is an average: 1.0 can mean "surely level 1" or
"half level 0, half level 2". The certainty tells the two apart when the
provider sends the score's distribution; without one it is left out.

`uncertain` is true when a yes/no probability is within the uncertain band of
0.5 (default 0.15, so between 0.35 and 0.65), or when the top option of a
choice, or the level a score rounds to, has less than 0.5 plus the band.
With four or more options that is strict; compare `certainty` with a
threshold of your own there. The models have no "I don't know"
answer, so treat uncertain answers as no answer. The flag is worked out by this
integration from the probabilities; the model itself does not report doubt.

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

## Getting good answers

These models do not reason. They read the input once and score the allowed
answers; nothing is written down in between, so there is no working out. They
cannot do arithmetic, compare two readings over time or follow a chain of
"if this, then that". What you send decides how good the answer is.

- **Send facts, worked out beforehand.** Anything that can be computed
  belongs in a fact (see "Facts") or a template, not in the question: the
  change over the last half hour ("CO2 trend: +120 ppm in 30 minutes, rising quickly"), a reading set
  against its limits ("CO2 level: stale, 1000 to 1400 ppm"), the part of the
  day ("It is 03:10, night: the people are asleep"). The model is good at
  weighing such facts together and poor at deriving them from raw numbers.
- **Do not write the conclusion into the context.** A sentence such as "so
  now is not a good moment" is simply repeated back with a high probability.
  The answer then shows your wording, not the model's view. Background
  knowledge and house rules ("nobody is woken at night for stale air") are
  fine; verdicts about the present case are not.
- **Ask narrow questions.** "Does the air need exchanging?" and "Do the
  conditions outdoors allow opening a window now?" each get a clean answer.
  "What is the best advice?" mixes the two and gets a muddled one. Give the
  options of a choice descriptions that do not overlap.
- **Keep rules out of the question.** A rule that always holds (never at
  night, never while nobody is home) is a clear case (see "Clear cases by
  rule") or a condition in your automation, not something to ask. Combine
  several answers in a template too; do not multiply their probabilities.
- **Avoid negated questions.** "Is it not too late to..." is answered less
  reliably than the plain form.
- **Look at the shape of a score.** A score is the average of its levels,
  weighted by probability. 1.0 on a scale of 0 to 2 can mean "surely the
  middle" or "half lowest, half highest"; `probabilities` tells them apart.
- **Expect the wording to matter.** Rewording a question can move a
  probability by ten to twenty points. Change one thing at a time, and try a
  new wording on made-up cases with a `label` of its own before relying on it.
- **A probability is not a promise.** The numbers are only meaningful over
  many calls, and the models stay confident on questions the input cannot
  answer. Compare the answers with what really happened before acting on
  them (see "Trying a decision before trusting it").

The next section shows how the integration works such facts out for you.

## Facts

A decision model cannot compare a reading with a limit, see a trend in
numbers or tell how long something has lasted. Ask for those as facts and the
integration works them out from Home Assistant's history:

```yaml
- action: decision_models.decide
  data:
    entities:
      - entity: sensor.bedroom_co2
        bands: {fresh: 800, acceptable: 1000, stale: 1400, very stale: null}
        change: [30, 60]        # minutes
        quickly: 100            # per the shortest window
      - entity: binary_sensor.bedroom_window
        in_state: true
      - sensor.outdoor_temperature          # no facts: just the reading
    questions:
      needs_air: "Does the air in this room need to be exchanged by airing?"
```

The model is then told, as sentences:

```text
Bedroom CO2: 1250 ppm, stale (1000 to 1400 ppm). Change: +150 ppm in the last
30 minutes, +250 ppm in the last hour: rising quickly.
Bedroom window: closed for 3 hours 10 minutes.
Outdoor temperature: 4.3 °C. Last changed 12 minutes ago.
```

| Fact | For | What is sent |
|---|---|---|
| `bands` | numbers | The band the reading is in, with its limits. Names with their upper limit; the highest one has `null`. They are ordered by their limits, however they are written. Rows as a form gives them work too: `[{name: fresh, up_to: 800}, {name: stale}]`. |
| `change` | numbers | The difference against the reading that many minutes ago, for up to three windows. |
| `quickly` | numbers | With it, the changes get a word: rising or falling quickly (at least this much over the shortest window), slowly, or steady. Without it only "rising", "falling" or "unchanged": what counts as quick differs per sensor and is yours to say. |
| `step` | numbers | Nothing is sent for it. It says how far the reading must move before the model is asked again (see "Asking only when something changed"). |
| `low_high` | numbers | Lowest and highest reading in that many minutes. |
| `in_state` | anything | How long the entity has been in its state. On/off sensors read as their kind: a door is "open", a lock "unlocked". |
| `attributes` | anything | Up to six attributes to send along, by name: `[current_temperature, hvac_action]` for a thermostat, `[media_content_type]` for a player, `[message, start_time]` for a calendar. Only the ones you name leave your home. |
| `changes` | anything | How often it changed in that many minutes; for on/off sensors, how often it came on. |
| `attribute` | an attribute | The row reads this attribute in place of the state, so it can have `bands`, `change`, `quickly`, `step` and `low_high` of its own. `unit` gives it a unit. See below. |

An attribute that is a reading in its own right, such as a thermostat's
current temperature, gets a row of its own next to the entity's:

```yaml
entities:
  - entity: climate.living_room
    attributes: [hvac_action]
  - entity: climate.living_room
    attribute: current_temperature
    unit: "°C"
    bands: {cold: 18, comfortable: 23, warm: null}
    change: [60]
    quickly: 1
```

```text
Thermostat: heat. Hvac action: heating.
Thermostat current temperature: 17.5 °C, cold (below 18 °C). Change: -1.5 °C
in the last hour: falling quickly.
```

How long an attribute has had its value is not known to Home Assistant, so
`in_state` does not apply to such a row. Bands stored with the entity in the
options are for its state and are not used for it.

Good to know:

- **States are sent as words.** `not_home` reads "away", `armed_away`
  "armed away", `below_horizon` "below horizon"; on/off sensors read as
  their kind (open, motion, charging, update available).
- **A timestamp or a date is sent as how far off it is**: "in 2 hours 15
  minutes (today 19:45)", "1 day 2 hours ago (yesterday 15:30)". That goes
  for any sensor with the device class timestamp or date, without asking.
- **Facts only.** Nothing here says what follows from a fact. That is the
  question's job.
- **A window can reach back 7 days at most.** A fact whose window the history
  does not reach is left out, never guessed. The history itself is never
  sent, only the summary you asked for.
- **Bands can be stored with the entity** in the integration's options
  ("What readings mean"), together with `quickly` and `step`. They then apply wherever
  the entity is sent, and a call can still give its own.
- **Named periods** (also in the options) are sent while they apply, for
  example `quiet hours (23:00 to 07:00)`. A clock time alone does not tell a
  model that people are asleep. Among sentences a period is sent as a
  sentence too ("Time of day: quiet hours (23:00 to 07:00)."); as a field
  of its own next to the sentences it outweighed the facts when we tried
  it. Name a period for what it means ("night, people are asleep").
- **Sentences or fields.** With facts, entities are written as sentences.
  `facts_as: fields` sends them as fields instead; in our own trials neither
  form was better throughout.
- **Entities with facts are still on the allow-list**, like any other.

### See what would be sent

```yaml
- action: decision_models.decide
  data:
    preview: true
    entities: [...]
    questions: {...}
```

returns the exact input under `state` and sends nothing. It does not count
against the day's allowance. Use it in Developer tools, Actions, while
writing a decision.

### What facts cannot do

They help a model weigh several things together. They do not turn a rule into
a judgement: "has the door been open for more than ten minutes?" is a
condition, and a model answers it worse than the condition does. Let rules
decide the clear cases (see "Clear cases by rule") and ask the model about
the rest.

## Asking only when something changed

An automation that asks every few minutes mostly asks the same question
about the same situation. With `only_when_changed: true` the integration
remembers what it last asked for this decision and asks again only when
what the facts *say* has changed:

```yaml
- action: decision_models.decide
  data:
    label: bedroom_air          # the name this decision is remembered under
    only_when_changed: true
    ask_again_after: 180        # optional: minutes after which to ask anyway
    entities:
      - entity: sensor.bedroom_co2
        bands: {fresh: 800, acceptable: 1000, stale: 1400, very stale: null}
        change: [30, 60]
        quickly: 100
      - entity: sensor.bedroom_humidity
        step: 5                 # asks again once it moved 5 % since last asked
    questions:
      needs_air: Does the air in this room need to be exchanged?
  response_variable: answer
```

A reading that moves from 681 to 682 ppm changes the text that would be
sent, but nothing a model could weigh. So a change is one of these:

| What | Counts as changed when |
|---|---|
| A number with `bands` | it is in another band |
| A number with `step` | it moved by at least the step since the reading last asked about |
| A number with neither | never: it is not watched. Nothing here guesses what a meaningful step is for your sensor. |
| A trend word | it differs, and `quickly` is given (without it the word is only a direction, which flips with every small move) |
| Any other state (open, closed, on, home, unavailable) | it differs |
| `changes` | the count differs |
| `in_state`, a timestamp or a date | how long, or how far off, passes into another bracket: under 5 minutes, to 15 minutes, to 1 hour, to 3 hours, to 12 hours, to a day, then per day. A door open for 4 minutes and one open for 3 hours are different facts; one open for 61 and for 62 minutes are not. |
| An attribute you send along (`attributes`) | its words differ. A number among them is not watched. |
| An attribute read as the reading (`attribute`) | as for any number: another band, a move by its step, another trend word |
| Named periods | another period is active |
| Context, questions, model, the list of entities | they differ at all |

The time that goes along with every call does not count, and neither does
"lowest and highest". If you build a context from templates, keep numbers
that jitter out of it, or every call counts as changed; put them in as
entities with bands or a step.

When nothing changed the action returns the last answer with
`skipped: true` and `asked_at`. Nothing is sent, nothing is counted against
the daily limit, and no `decision_models_result` event fires. When it does
ask, `asked_because` says why ("Bedroom CO2: stale (1000 to 1400 ppm) →
very stale (1400 ppm or more)"). A failed call is not remembered, so the
next call asks again. What was last asked is kept in memory only: after a
restart of Home Assistant the first call asks.

Without a `label` the decision is remembered under its entities and
questions.

With `preview: true` as well, the answer says `would_ask`, `because`, and
per entity what is `watching` ("band, trend", "step of 5 %", or "not
watched: a number needs bands or a step").

This pairs well with a trigger on the entities' own state changes instead
of a timer: the automation runs on every reading, and only the readings
that matter reach the model.

`step` can also be stored with the entity in the options, next to its bands.

Named periods of the day can be given per decision as well, with `periods:`
in the call (a list of `name`, `from`, `to`). They replace the ones stored
in the options for that call, so each decision can name the stretches of
the day that matter to it. A change of period counts as a change.

## Clear cases by rule

A decision that one or two limits settle is a rule, not a judgement. "The
air is fresh, so it needs no airing" should not cost a call, and it is the
kind of case a model can get wrong. Give `decide` the clear cases as
`rules`; they are answered from the same facts without asking, and only
what they leave open goes to the model:

```yaml
- action: decision_models.decide
  data:
    entities:
      - entity: sensor.bedroom_co2
        bands: {fresh: 800, acceptable: 1000, stale: 1400, very stale: null}
        change: [30]
        quickly: 100
    questions:
      needs_air: Does the air in this room need to be exchanged?
    rules:
      - name: fresh air
        when: {entity: sensor.bedroom_co2, band: fresh}
        answers: {needs_air: no}
      - name: very stale air
        when: {entity: sensor.bedroom_co2, band: very stale}
        answers: {needs_air: yes}
  response_variable: answer
```

Here the model is only asked while the reading is "acceptable" or "stale",
where the trend and the rest of the facts matter.

`when` is one condition or a list that must all hold:

| Condition | Holds when |
|---|---|
| `entity` with `band` | the reading is in that band (or one of a list); the entity needs `bands` |
| `entity` with `above` / `below` | the reading is above or below the number |
| `entity` with `state` | the state is that word ("open", "home", "armed away"); `armed_away` as Home Assistant stores it works too |
| `entity` with `for_at_least` | it has been in its state for at least that many minutes; with `state: open` and `for_at_least: 30`, a door open for half an hour |
| `entity` with `trend` | the trend word is that ("falling quickly"); needs `change` and `quickly` |
| `entity` with `attribute` | the condition is about that attribute, not the state. With a row that reads the attribute as the reading, `band`, `above`, `below`, `state` and `trend` all work. With the attribute only sent along (`attributes`), `state`, `above` and `below` do. |
| `period` | that named period of the day is active |

`answers` gives a yes/no question `yes` or `no`, a choice question one of
its options, a score question a level by its number or its text. A rule for a call with one
question can say `answer: no` instead of naming the question. Several
bands, states, trends or periods can also be one text with "or" between
them (`band: fresh or acceptable`). The first rule that holds
answers a question; later rules can answer others. A reading that is
missing settles nothing.

An answer from a rule looks like the model's, with `by_rule` naming the
rule and a certainty of 1, and the response says `decided_by`:
`rules`, `model`, or `model and rules`. When rules answer everything,
nothing is sent and nothing is counted. A rule that names an entity,
attribute, band, question or option the call does not have is refused with
the reason.

## Blueprints

The blueprints' forms work the same way as a decision's: facts, periods of
the day and settings are grouped in sections, entities and periods are
filled in row by row, and so are clear cases and further questions. No
box in these forms is written as YAML.

An automation made from a blueprint of version 0.4 keeps running as it is.
Opened in the new form, three things show wrongly until you fill them in
again: a clear case made before shows no answer chosen, a number under "Ask
again after" (it meant minutes, and still does) is shown as if it were
seconds, and questions written under "More questions" show as one empty
row.

![A blueprint's form](docs/blueprint.png)

![The same form further down: facts, clear cases, more questions](docs/blueprint-facts.png)

Four ready-made automations. Import them under Settings, Automations &
scenes, Blueprints, Import blueprint, with these addresses:

- **Shadow trial**
  `https://github.com/mjeckmans/ha-decision-models/blob/main/blueprints/automation/decision_models/shadow_trial.yaml`
  Asks a question whenever the watched entities change, and compares the
  answer with a reference entity you already trust: an existing rule, a
  switch or a dropdown someone operates, what really happened. The answer
  can be yes or no (the reference is on or off), a choice (the reference's
  state is the option's name) or a score (its state is the level's number
  or text). It acts on nothing. Every comparison fires the event
  `decision_models_shadow` (label, agree, model, reference, certainty,
  probability, by_rule; model and reference are words: yes or no, the
  option, the level), disagreements are written to the logbook, and two
  optional counter helpers keep score.
- **Ask, then act, with a fallback**
  `https://github.com/mjeckmans/ha-decision-models/blob/main/blueprints/automation/decision_models/ask_then_act.yaml`
  Runs your actions for a clear yes (probability at least the threshold) or
  a clear no (at most 100 minus the threshold). When the call fails or the
  answer is in between, the fallback you chose applies: nothing, as for
  yes, or as for no. Raise the threshold when a wrong action costs more.

- **Choose or score, then act**
  `https://github.com/mjeckmans/ha-decision-models/blob/main/blueprints/automation/decision_models/pick_then_act.yaml`
  For answers that are more than yes or no: one of several options you
  describe, or a level on a scale. Your actions run once per new answer
  and get it as variables (`choice`, or `level`, `level_name` and `score`;
  `certainty` in percent; `by_rule`), so a Choose action can do something
  different per option. The chosen option, or the level the score rounds
  to, needs the probability you set (50 % by default: among three or four
  options probabilities are lower than for a yes). Otherwise, and when the
  call fails, nothing happens, or the option you named as fallback is
  acted on. A score from a server that sends no probabilities with it is
  acted on as it is.

  ![The form for a choice](docs/blueprint-choice.png)

- **Alert triage**
  `https://github.com/mjeckmans/ha-decision-models/blob/main/blueprints/automation/decision_models/alert_triage.yaml`
  For a notification that is about to go out: tell now, hold until a time
  you choose, or drop. You give the trigger, the message and what "deliver"
  means (usually a notify action; the text is `{{ message }}`). Fixed rules
  such as quiet hours go in "Clear cases" (pick tell now, hold or drop as
  the answer) and are applied without the model.
  Holding or dropping needs the model to be sure enough; when it is not, or
  the call fails, the message is delivered. The model reads "What the
  alert is about" (facts, for example: CO2 has been above 1200 ppm for 15
  minutes), or the message text when that is empty; keep conclusions such
  as "time to air the room" out of it, since the model tends to repeat them.
  Holding always waits until "Hold until", so a hold by the model in the
  afternoon waits until the next morning. Switch off "The model may hold a
  message" to leave holding to clear cases (for example the night); a hold
  by the model then counts as "send now". A held message waits inside the automation. The
  integration also writes it down (in Home Assistant's storage, until it is
  delivered or ends), so it survives a restart: it then goes back to its
  automation at its time, or ten seconds after the start when its time
  passed while Home Assistant was down, and the logbook says "back after a
  restart". After a restart the trigger of the alert is gone, so write the
  message from readings, not from `trigger`; if it comes out empty, the
  text from when it was held is sent.
  Only one message waits at a time: when a newer one is held or delivered,
  the one waiting ends and the logbook says so. A dropped one leaves it
  alone. When a held message's time comes it is checked again, unless
  "Check a held message again before sending it" is switched off. With the
  check on, "It still matters when" is looked at (conditions, as
  in any automation; for example the reading is still above its limit):
  if they no longer hold, the message is not sent and the logbook says "no
  longer relevant"; left empty, it always goes out. Its text is written
  again at that moment, so a reading in it is current. With the check off,
  a held message always goes out, with the text from when it was held. After a delivery, the next message that would go out within the
  "Quiet time after a delivery" (30 minutes unless you change it, 0 for
  none) is not delivered and is written to the logbook. The quiet time uses
  the Pace action, so this blueprint needs version 0.6 or later of the
  integration. Each automation made from it has its own held message and
  its own quiet time.
  An alert usually fires once and not again while its cause lasts, so a
  message that was dropped, or not delivered because of the quiet time,
  would leave the rest of that stretch silent. With "Ask again after" set
  (minutes) and "It still matters when" filled in, the model is asked again
  after that time while the conditions hold, and again after each further
  drop; the logbook says "will ask again at", "asking again" or "over, not
  asked again". This is written down like a held message, so it survives a
  restart (with version 0.7 of the integration), and like one it gives way
  to a newer decision about the same alert.

The first three take the entities with their facts and optional clear
cases, ask only when what the facts say has changed, and so act or compare
once per new answer, not on every reading. They also look every quarter of
an hour, so a new period of the day takes effect while the entities are
quiet. All four take named periods of the day. The shadow trial can ask
more questions in the same call ("More questions"); their answers are in
the result event next to `answer`, and are not compared. Run a decision as
a shadow trial before you let it act.

## Decision entities

A decision can also live as an entity that holds the model's answer and
keeps it current, without an automation and a template sensor to catch the
answer. Under Settings, Devices & services, Decision Models, choose "Add
decision" on a provider:

![Decisions listed under their provider](docs/decisions.png)

The dialog has three steps. Nothing is sent or saved before the last one.

1. **The question.** A name, the kind of answer and the question. Yes or no
   gives a binary sensor and a second sensor with the probability in
   percent, for graphs. A choice gives a sensor with the chosen option. A
   score gives a sensor with a number.

   ![Step 1: the question](docs/decision-question.png)

2. **Answers and facts.** Only the fields that fit the kind of answer are
   shown: options for a choice (a name and what it means), levels for a
   score (lowest first), the two thresholds for yes or no, the lead another
   option needs for a choice.

   ![Step 2: answers and facts](docs/decision-form.png)

   - **Facts**: one row per entity to send, picked from the entities that
     may be sent. Each row is a small form: the entity, its bands as rows of
     a name and an upper limit, the windows to report change over, what
     counts as quick, the step, attributes to send along. A second row for
     the same entity can read one of its attributes in place of the state.
     Also the background text.

     ![One entity with its facts](docs/decision-entity.png)

   - **Periods of the day** as rows with a name and two times, and **Clear
     cases** as rows too: a name, one or more conditions that must all be
     true (an entity, or one of its attributes, with its band, a value
     above or below, a state, how long it has been in it, or a trend; or a
     period of the day), and the answer that then stands.
     Several bands, states or periods in one condition are written with
     "or" between them, for example: fresh or acceptable.

     ![A clear case](docs/decision-clear-case.png)

     ![One condition of a clear case](docs/decision-condition.png)

   - **Thresholds and timing**, folded away: "Yes from" and "No up to" in
     percent (for a choice: "Change to another option when it leads by"),
     when to ask again, the shortest time between calls, and what
     to show when a call fails.

     ![Step 2 for a choice, with thresholds and timing open](docs/decision-choice.png)

3. **Check.** The dialog shows the question, the kind of answer and the
   sentences the model would read right now, and says whether a clear case
   would answer. Save, or go back and change with everything kept as you
   filled it in.

   ![Step 3: check before saving](docs/decision-check.png)

If no entities may be sent yet, the dialog says so and points to the
provider's settings.

The model is asked when what the facts say has changed, exactly as with
"Asking only when something changed": another band, a number moved by its
step, another trend word or state, another period. The entity looks when
one of its entities changes (or one listed under "Also look when these
change") and every quarter of an hour; a look sends nothing unless
something changed. It also asks once after Home Assistant starts, again
when the last answer is older than "Ask again after" (a day by default),
and never more often than "Shortest time between calls". The action
`homeassistant.update_entity` asks at once.

For yes/no the binary sensor turns on at "Yes from" (65 %) and off at "No
up to" (35 %) and stays as it was in between, so it does not flip with
every small move. A choice is held steady in a similar way: the sensor
keeps its option until another one leads it by 10 points (your setting; 0
follows every answer), so two options the model rates almost alike do not
swap on every call. A clear case always switches it, and `latest_choice`
in the attributes says what the last answer picked. The attributes also
show the probability or probabilities, the certainty, a score's level,
whether the answer was uncertain, whether a rule or the model decided, when
it was asked, and the model.

A new decision starts as a **trial**: its entities carry "(trial)" in their
names and `trial: true` in their attributes, so nobody builds on them by
accident. Their entity ids do not change when you end the trial. When a
call fails the last answer stays (or the entities show as unavailable, your
choice) and the error is in the attributes.

Each decision is its own device with its entities. Its calls count towards
the provider's daily limit and fire `decision_models_result` events under
the decision's name as label, like any other call.

## Test cases

Rewording a question can move its answers a good deal, so keep a few made-up
cases with the answer you expect and run them after every change:

```yaml
- action: decision_models.test
  data:
    context: "A bedroom, used by two adults."
    questions:
      needs_air: "Does the air in this room need to be exchanged by airing?"
    cases:
      - name: stale and steady
        facts: ["Bedroom CO2: 1250 ppm, stale (1000 to 1400 ppm). Change: steady."]
        expect: { needs_air: yes }
      - name: stale but falling fast
        facts: ["Bedroom CO2: 1250 ppm, stale (1000 to 1400 ppm). Change: falling quickly."]
        expect: { needs_air: no }
      - name: at night
        time: "Friday 2026-12-04 03:10"
        periods: ["quiet hours (23:00 to 07:00)"]
        facts: ["Bedroom CO2: 1250 ppm, stale (1000 to 1400 ppm)."]
        expect: { needs_air: yes }
```

A case never reads an entity. It carries what the model is told in the same
places a real call uses: `facts`, `context`, `time` and `periods` (copy them
from a preview). `expect` takes yes or no, the name of an option, or for a
score a level or `{min: 1, max: 2}`.

The answer lists every case with what was expected and what came back, and
counts `passed` and `failed`. Each case is one call and counts against the
day's allowance.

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

`reference_date` only anchors dates that are written without a year
("3 March"). It does not turn "tomorrow" or "next Friday" into a date: such
words have come back as the reference date itself. Work relative dates out in
a template, or ask for the words as text and convert them yourself.

## Pace

Keeps things about the same subject apart: an automation asks before it
notifies and goes on only when it is allowed. Nothing is sent to a provider.

```yaml
- action: decision_models.pace
  data:
    label: bedroom_air
    minutes: 60
  response_variable: pace
- condition: "{{ pace.allowed }}"
```

Returns `allowed`, `minutes_since` (the last time this label was let
through, empty the first time) and `wait_minutes`. Being let through starts
the stretch again; a refusal does not. With `mark: false` it only looks.
Since 0.6.4 what it remembers is kept in Home Assistant's storage, so a
restart does not clear it (notes older than a year are dropped).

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
existing rule did. The shadow trial blueprint does exactly that. Every call fires a `decision_models_result` event, which
you can log or count. Home Assistant's recorder keeps events, so the event
carries only what was decided: the label, the model, whether it worked and a
decision's answers. It never carries the state that was sent, the reason a
call was asked again (that names readings), or what an extraction read from
a text; for an extraction only the names of the fields go along. The full
answer is in the action's own response. The sensor "Calls today" shows how
many calls were made.

## Options

| Option | Default | Meaning |
|---|---|---|
| Entities that may be sent | none | The allow-list. A call naming any other entity is refused. |
| Model | `clef-flash` on Cloudflare, otherwise the model given at setup | Used unless a decision or a call names another. |
| Readings | none | One row per entity: its bands, what counts as a quick change, and the step (see "Facts"). They apply wherever the entity is sent. |
| Periods of the day | none | Rows with a name and two times, for example quiet hours from 23:00 to 07:00. Sent to the model while they apply. |
| Calls per day | 500 | More calls that day fail with `daily_limit`. Counted per provider, reset at midnight. |
| Wait for an answer | 10 s | A slower call counts as failed. |
| Uncertain around 50 % | 15 % | A yes or no this close to 50 % is marked as uncertain (35 % to 65 %). |

Readings and periods are under "What readings mean"; the last three are
under "Limits", folded away.

To replace a token later, or change a server's address or model, use
Reconfigure on the integration. If the provider rejects the token, Home
Assistant asks for a new one by itself.

## How data is updated

Nothing is fetched on a schedule. The provider is contacted when an automation
calls an action, when a decision entity's facts say something new (see
"Decision entities"), and once when the integration starts, with a fixed one-line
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

No images or PDFs. A decision entity asks one question; hard conditions
("do not ask at all while ...") and a fallback entity are not built, use
rules and periods for now. Facts reach back 7 days at most and cover
numbers, states, timestamps, attributes and named periods. How long an
attribute has had its value is not known, so `in_state` and `for_at_least`
are for states only. What was last asked is kept in memory, so the first
call after a restart always asks. A message the alert triage holds and what
Pace remembers survive a restart (since 0.6.2 and 0.6.4). Google's and OpenAI's own decision APIs are not supported yet
(they are not System One servers). Extraction works with Cloudflare only.
English texts only. See also "Status" at the top.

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
