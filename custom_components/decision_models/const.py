"""Constants for the Decision Models integration."""

DOMAIN = "decision_models"

CONF_PROVIDER = "provider"
CONF_ACCOUNT_ID = "account_id"
CONF_BASE_URL = "base_url"
CONF_API_TOKEN = "api_token"  # noqa: S105 (the name of a setting, not a token)
CONF_MODEL = "model"
CONF_ALLOWED_ENTITIES = "allowed_entities"
CONF_DAILY_LIMIT = "daily_limit"
CONF_TIMEOUT = "timeout"
CONF_UNCERTAIN_BAND = "uncertain_band"
CONF_ENTITY_FACTS = "entity_facts"
CONF_PERIODS = "periods"

DEFAULT_DAILY_LIMIT = 500
DEFAULT_TIMEOUT = 10
DEFAULT_UNCERTAIN_BAND = 0.15

PROVIDER_CLOUDFLARE = "cloudflare"
PROVIDER_SYSTEM_ONE = "system_one"

MAX_QUESTIONS = 64

EVENT_RESULT = "decision_models_result"
SIGNAL_CALLS = "decision_models_calls_{}"

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_ENTITIES = "entities"
ATTR_CONTEXT = "context"
ATTR_QUESTIONS = "questions"
ATTR_LABEL = "label"
ATTR_TEXT = "text"
ATTR_FIELDS = "fields"
ATTR_REFERENCE_DATE = "reference_date"
ATTR_ON_ERROR = "on_error"
ATTR_FACTS_AS = "facts_as"
ATTR_PREVIEW = "preview"
ATTR_CASES = "cases"
ATTR_ONLY_WHEN_CHANGED = "only_when_changed"
ATTR_ASK_AGAIN_AFTER = "ask_again_after"
ATTR_RULES = "rules"

MAX_CASES = 50

ON_ERROR_RAISE = "raise"
ON_ERROR_RETURN = "return"

# The smallest possible question, used to check a login.
TEST_STATE = "The light is on."
TEST_QUESTIONS = {"on": {"type": "noul", "instructions": "Is the light on?"}}
VALIDATE_TIMEOUT = 15
# A local server may have to load the model into memory first.
VALIDATE_TIMEOUT_LOCAL = 120

# Decision entities: one decision is a subentry of its provider.
SUBENTRY_DECISION = "decision"
CONF_QUESTION = "question"
CONF_QUESTION_TYPE = "question_type"
CONF_CRITERIA = "criteria"
CONF_ENTITIES = "entities"
CONF_WATCH = "watch"
CONF_CONTEXT = "context"
CONF_RULES = "rules"
CONF_ASK_AGAIN_AFTER = "ask_again_after"
CONF_MIN_GAP = "min_gap"
CONF_ON_ABOVE = "on_above"
CONF_OFF_BELOW = "off_below"
CONF_SWITCH_MARGIN = "switch_margin"
CONF_ON_FAILURE = "on_failure"
CONF_TRIAL = "trial"
TYPE_NOUL = "noul"
TYPE_CHOICE = "choice"
TYPE_SCORE = "score"
ON_FAILURE_KEEP = "keep"
ON_FAILURE_UNAVAILABLE = "unavailable"
DEFAULT_ASK_AGAIN_AFTER = 1440
DEFAULT_MIN_GAP = 60
DEFAULT_ON_ABOVE = 0.65
DEFAULT_OFF_BELOW = 0.35
# A choice moves to another option only when that one leads by this much.
DEFAULT_SWITCH_MARGIN = 0.10
