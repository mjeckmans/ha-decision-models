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
