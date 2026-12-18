"""Configuration helpers for Quantumberg AI Education.

The API key is always read from the existing ``Drheal AI Provider Settings`` record.
This module deliberately does not define any new credentials field.
"""

import frappe
from frappe.utils import cint

EMBEDDING_MODEL = "gemini-embedding-001"
GENERATION_MODEL = "gemini-3.5-flash-lite"
GOOGLE_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
PROVIDER_NAME = "Google AI Studio"

DEFAULT_EMBEDDING_DIMENSIONS = 768
VALID_DIMENSIONS = (128, 256, 512, 768, 1024, 1536, 2048, 3072)
DEFAULT_CHUNK_TOKENS = 900
DEFAULT_CHUNK_OVERLAP = 120
DEFAULT_BATCH_SIZE = 8
DEFAULT_TIMEOUT = 60
DEFAULT_MAX_RETRIES = 3
DEFAULT_SIMILARITY_THRESHOLD = 0.30
DEFAULT_MAX_FILE_SIZE_MB = 20


def get_site_setting(key, default=None):
	"""Read an optional, non-secret setting from site configuration."""

	value = frappe.conf.get(f"ai_education_{key}")
	return default if value in (None, "") else value


def get_api_key():
	"""Return the Google AI Studio key from the existing provider settings.

	No new API key field is introduced by this module.
	"""

	providers = frappe.get_all(
		"Drheal AI Provider Settings",
		filters={"provider_name": PROVIDER_NAME, "enabled": 1},
		fields=["name"],
		order_by="default_provider desc, creation asc",
		limit_page_length=1,
	)
	if not providers:
		frappe.throw(
			f"Enable an existing '{PROVIDER_NAME}' record in Drheal AI Provider Settings first."
		)

	doc = frappe.get_doc("Drheal AI Provider Settings", providers[0].name)
	if not doc.has_permission("read"):
		frappe.throw("You do not have permission to access the AI provider settings.")

	api_key = doc.get_password("api_key")
	if not api_key:
		frappe.throw("Please configure the API key in Drheal AI Provider Settings.")
	return api_key


def get_embedding_model():
	return str(get_site_setting("embedding_model", EMBEDDING_MODEL))


def get_generation_model():
	return str(get_site_setting("generation_model", GENERATION_MODEL))


def get_embedding_dimensions():
	dimensions = cint(get_site_setting("embedding_dimensions", DEFAULT_EMBEDDING_DIMENSIONS))
	if dimensions not in VALID_DIMENSIONS:
		frappe.throw(
			"AI Education embedding dimensions must be one of: "
			+ ", ".join(str(value) for value in VALID_DIMENSIONS)
		)
	return dimensions


def get_chunk_token_target():
	return cint(get_site_setting("chunk_token_target", DEFAULT_CHUNK_TOKENS))


def get_chunk_overlap_tokens():
	return cint(get_site_setting("chunk_overlap_tokens", DEFAULT_CHUNK_OVERLAP))


def get_embedding_batch_size():
	return max(1, cint(get_site_setting("embedding_batch_size", DEFAULT_BATCH_SIZE)))


def get_request_timeout():
	return cint(get_site_setting("request_timeout", DEFAULT_TIMEOUT))


def get_max_retries():
	return max(0, cint(get_site_setting("max_retries", DEFAULT_MAX_RETRIES)))


def get_similarity_threshold():
	try:
		return float(get_site_setting("similarity_threshold", DEFAULT_SIMILARITY_THRESHOLD))
	except (TypeError, ValueError):
		return DEFAULT_SIMILARITY_THRESHOLD


def get_max_file_size_mb():
	return max(1, cint(get_site_setting("max_file_size_mb", DEFAULT_MAX_FILE_SIZE_MB)))
