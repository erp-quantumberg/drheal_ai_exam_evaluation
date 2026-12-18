"""Thin Gemini REST client used by the AI Education module.

Uses the same Google AI Studio API key and authentication header as the
existing provider Test Connection feature. All network calls are mocked in the
automated tests.
"""

import base64
import json
import re
import time

import requests
import frappe

from .settings import (
	GOOGLE_API_BASE,
	get_api_key,
	get_embedding_dimensions,
	get_embedding_model,
	get_generation_model,
	get_max_retries,
	get_request_timeout,
)


class GeminiError(Exception):
	"""Raised for a Gemini API, transport, or response validation failure."""


def _log(kind, message, **details):
	payload = {"event": kind, "message": message}
	payload.update(details)
	frappe.logger("drheal_ai_exam_evaluation_education").info(payload)


def _sleep(seconds):
	# Never slow down the test suite with intentional backoff sleeps.
	if seconds <= 0 or frappe.flags.in_test:
		return
	time.sleep(seconds)


def _retry_after(response):
	try:
		return min(30.0, max(0.0, float(response.headers.get("Retry-After", "0"))))
	except (TypeError, ValueError):
		return 0.0


def _post(path, payload, timeout=None):
	api_key = get_api_key()
	url = f"{GOOGLE_API_BASE}/{path.lstrip('/')}"
	attempts = get_max_retries() + 1
	last_error = None

	for attempt in range(attempts):
		try:
			response = requests.post(
				url,
				headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
				json=payload,
				timeout=timeout or get_request_timeout(),
			)
		except requests.RequestException as exc:
			last_error = str(exc).replace(api_key, "[REDACTED]")
			_log("gemini_transport_error", last_error, attempt=attempt + 1, url=url)
			if attempt + 1 < attempts:
				_sleep(2**attempt)
				continue
			raise GeminiError(f"Could not connect to Gemini: {last_error}") from exc

		if response.ok:
			try:
				return response.json()
			except ValueError as exc:
				raise GeminiError("Gemini returned an invalid JSON response.") from exc

		detail = (response.text or "No response body")[:1200].replace(api_key, "[REDACTED]")
		status = response.status_code
		retryable = status == 429 or 500 <= status < 600
		_log("gemini_http_error", detail, status=status, attempt=attempt + 1, url=url)

		if retryable and attempt + 1 < attempts:
			_sleep(_retry_after(response) or 2**attempt)
			continue

		raise GeminiError(f"Gemini request failed (HTTP {status}): {detail}")

	if last_error:  # pragma: no cover - defensive
		raise GeminiError(f"Could not connect to Gemini: {last_error}")
	raise GeminiError("Gemini request failed.")  # pragma: no cover - defensive


def _response_text(data):
	try:
		parts = data["candidates"][0]["content"]["parts"]
	except (KeyError, IndexError, TypeError) as exc:
		raise GeminiError("Gemini returned no usable content.") from exc

	text = "".join(part.get("text", "") for part in parts if isinstance(part, dict)).strip()
	if not text:
		raise GeminiError("Gemini returned an empty response.")
	return text


def generate_content(prompt, parts=None, system_instruction=None, generation_config=None, model=None):
	"""Call ``generateContent`` with text and optional inline-data parts."""

	payload = {
		"contents": [{"role": "user", "parts": [{"text": prompt}, *(parts or [])]}],
	}
	if system_instruction:
		payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}
	if generation_config:
		payload["generationConfig"] = generation_config

	data = _post(f"models/{model or get_generation_model()}:generateContent", payload)
	return _response_text(data)


def generate_json(prompt, system_instruction=None, parts=None, response_schema=None, model=None):
	"""Call Gemini and parse a JSON object or array from the response."""

	config = {
		"responseMimeType": "application/json",
		"temperature": 0.2,
	}
	if response_schema:
		config["responseSchema"] = response_schema

	payload = {
		"contents": [{"role": "user", "parts": [{"text": prompt}, *(parts or [])]}],
		"generationConfig": config,
	}
	if system_instruction:
		payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}

	data = _post(f"models/{model or get_generation_model()}:generateContent", payload)
	text = _response_text(data)
	text = re.sub(r"^```(?:json)?\s*", "", text).strip()
	text = re.sub(r"\s*```$", "", text).strip()

	try:
		result = json.loads(text)
	except ValueError as exc:
		raise GeminiError(f"Gemini returned invalid JSON: {text[:500]}") from exc
	if not isinstance(result, (dict, list)):
		raise GeminiError("Gemini JSON response must be an object or an array.")
	return result


def _embedding_request(text, task_type):
	return {
		"model": f"models/{get_embedding_model()}",
		"content": {"parts": [{"text": text}]},
		"taskType": task_type,
		"outputDimensionality": get_embedding_dimensions(),
	}


def _extract_vector(item):
	try:
		values = item["embedding"]["values"]
	except (KeyError, TypeError) as exc:
		raise GeminiError("Gemini returned an embedding without values.") from exc
	if not isinstance(values, list) or not values:
		raise GeminiError("Gemini returned an empty embedding vector.")
	return [float(value) for value in values]


def generate_embedding(text, task_type="RETRIEVAL_DOCUMENT"):
	"""Generate one embedding using ``gemini-embedding-001``."""

	if not isinstance(text, str) or not text.strip():
		raise GeminiError("Cannot embed empty text.")

	data = _post(f"models/{get_embedding_model()}:embedContent", _embedding_request(text, task_type))
	try:
		return _extract_vector(data["embedding"])
	except KeyError as exc:
		raise GeminiError("Gemini returned an unexpected embedding response.") from exc


def generate_embeddings(texts, task_type="RETRIEVAL_DOCUMENT"):
	"""Generate embeddings in one batched request."""

	texts = list(texts)
	if not texts:
		return []
	if any(not isinstance(text, str) or not text.strip() for text in texts):
		raise GeminiError("Cannot embed empty text in a batch.")

	data = _post(
		f"models/{get_embedding_model()}:batchEmbedContents",
		{"requests": [_embedding_request(text, task_type) for text in texts]},
	)
	embeddings = data.get("embeddings")
	if not isinstance(embeddings, list) or len(embeddings) != len(texts):
		raise GeminiError("Gemini batch embedding response count does not match the request.")
	return [_extract_vector(item) for item in embeddings]


def inline_part(data, mime_type, instruction=None):
	"""Build one inline-data part for multimodal OCR."""

	if isinstance(data, str):
		data = base64.b64decode(data)
	if not isinstance(data, (bytes, bytearray)):
		raise GeminiError("Inline file data must be bytes.")
	parts = []
	if instruction:
		parts.append({"text": instruction})
	parts.append(
		{"inline_data": {"mime_type": mime_type, "data": base64.b64encode(bytes(data)).decode()}}
	)
	return parts
