"""Use the enabled default Drheal AI Provider Settings record for text and embeddings."""

import base64
import json
import math
import re
import time

import frappe
import requests

from .settings import (
	get_embedding_dimensions,
	get_embedding_model,
	get_max_retries,
	get_request_timeout,
)

PROVIDER_URLS = {
	"OpenAI": "https://api.openai.com/v1",
	"OpenRouter": "https://openrouter.ai/api/v1",
	"Groq": "https://api.groq.com/openai/v1",
}
GOOGLE_API_BASE = "https://generativelanguage.googleapis.com/v1beta"


@frappe.whitelist()
def get_provider_models(name):
	"""Fetch selectable generation models for a saved Provider Settings record."""
	if frappe.session.user in ("Guest", None, ""):
		frappe.throw("Please log in first.", frappe.PermissionError)
	doc = frappe.get_doc("Drheal AI Provider Settings", name)
	if not doc.has_permission("read"):
		frappe.throw("You do not have permission to access this provider.", frappe.PermissionError)
	api_key = doc.get_password("api_key")
	if not api_key:
		frappe.throw("Configure the API key before fetching models.")
	provider = doc.provider_name
	if provider == "Google AI Studio":
		url = f"{GOOGLE_API_BASE}/models"
		headers = {"x-goog-api-key": api_key}
	elif provider in PROVIDER_URLS:
		url = f"{(doc.api_base_url or PROVIDER_URLS[provider]).rstrip('/')}/models"
		headers = {"Authorization": f"Bearer {api_key}"}
		if provider == "OpenRouter":
			headers.update({"HTTP-Referer": frappe.utils.get_url(), "X-Title": "Drheal AI Exam Evaluation"})
	else:
		frappe.throw(f"{provider} does not provide a supported model list.")
	try:
		response = requests.get(url, headers=headers, timeout=get_request_timeout())
		detail = (response.text or "No response body")[:1000].replace(api_key, "[REDACTED]")
		if not response.ok:
			frappe.throw(f"Could not retrieve models from {provider} (HTTP {response.status_code}): {detail}")
		data = response.json()
	except requests.RequestException as exc:
		message = str(exc).replace(api_key, "[REDACTED]")
		frappe.throw(f"Could not connect to {provider}: {message[:400]}")
	except ValueError:
		frappe.throw(f"{provider} returned an invalid model list.")
	if provider == "Google AI Studio":
		records = data.get("models") if isinstance(data, dict) else None
		models = [
			record["name"].removeprefix("models/")
			for record in records or []
			if isinstance(record, dict) and isinstance(record.get("name"), str)
			and record.get("name") and "generateContent" in (record.get("supportedGenerationMethods") or [])
		]
	else:
		records = data.get("data") if isinstance(data, dict) else None
		models = [record["id"] for record in records or [] if isinstance(record, dict) and isinstance(record.get("id"), str) and record.get("id")]
	if not isinstance(records, list):
		frappe.throw(f"{provider} returned an invalid model list.")
	return {"models": sorted(set(models))}


class ProviderError(Exception):
	"""Raised when the configured AI provider cannot perform a requested operation."""


class ProviderQuotaError(ProviderError):
	"""Raised when the provider's request quota has been exhausted."""


def _sleep(seconds):
	if seconds > 0 and not frappe.flags.in_test:
		time.sleep(seconds)


def _retry_after(response):
	try:
		header_value = response.headers.get("Retry-After", "0")
	except (AttributeError, TypeError, ValueError):
		header_value = "0"
	try:
		header_delay = min(180.0, max(0.0, float(header_value)))
		if header_delay > 0:
			return header_delay
	except (TypeError, ValueError):
		pass
	body = getattr(response, "text", "") or ""
	match = re.search(r'"Retry-After"\s*:\s*"?(\d+(?:\.\d+)?)', body, re.IGNORECASE)
	if not match:
		match = re.search(r"try again in\s+(\d+(?:\.\d+)?)\s*s", body, re.IGNORECASE)
	return min(180.0, float(match.group(1))) if match else 0.0


def _provider():
	rows = frappe.get_all(
		"Drheal AI Provider Settings",
		filters={"enabled": 1},
		fields=["name"],
		order_by="default_provider desc, creation asc",
		limit_page_length=1,
	)
	if not rows:
		raise ProviderError("Enable a provider in Drheal AI Provider Settings before processing.")
	doc = frappe.get_doc("Drheal AI Provider Settings", rows[0].name)
	api_key = doc.get_password("api_key")
	if not api_key:
		raise ProviderError(f"Configure the API key for {doc.provider_name} in Drheal AI Provider Settings.")
	if doc.provider_name not in ("Google AI Studio", "OpenAI", "OpenRouter", "Groq"):
		raise ProviderError(
			f"{doc.provider_name} does not expose a supported text and embedding API for education evaluation."
		)
	return doc, api_key


def _post(url, api_key, payload, provider):
	headers = {"Content-Type": "application/json"}
	if provider == "Google AI Studio":
		headers["x-goog-api-key"] = api_key
	else:
		headers["Authorization"] = f"Bearer {api_key}"
	attempts = get_max_retries() + 1
	for attempt in range(attempts):
		try:
			response = requests.post(url, headers=headers, json=payload, timeout=get_request_timeout())
		except requests.RequestException as exc:
			message = str(exc).replace(api_key, "[REDACTED]")
			if attempt + 1 < attempts:
				frappe.logger("drheal_ai_exam_evaluation_education").warning(
					{"event": "ai_provider_transport_retry", "provider": provider, "attempt": attempt + 1}
				)
				_sleep(min(30.0, 2**attempt))
				continue
			raise ProviderError(f"Could not connect to {provider}: {message}") from exc

		if response.ok:
			try:
				return response.json()
			except ValueError as exc:
				raise ProviderError(f"{provider} returned invalid JSON.") from exc

		detail = (response.text or "No response body")[:1000].replace(api_key, "[REDACTED]")
		status = response.status_code
		detail_lower = detail.casefold()
		if provider == "OpenRouter" and status == 402:
			if "in_flight_budget_exhausted" in detail_lower:
				if attempt + 1 < attempts:
					delay = _retry_after(response) or 120.0
					frappe.logger("drheal_ai_exam_evaluation").warning(
						{
							"event": "openrouter_in_flight_budget_retry",
							"attempt": attempt + 1,
							"retry_after": delay,
						}
					)
					_sleep(delay)
					continue
				raise ProviderError(
					"OpenRouter is temporarily limiting concurrent requests. The retry window has passed; "
					"wait for other requests to finish, then retry this paper."
				)
			if "prompt tokens limit exceeded" in detail_lower:
				raise ProviderError(
					"OpenRouter rejected this request because its input prompt, including uploaded syllabus text or visuals, "
					"exceeds the tokens currently available on the account. The app uses compact topic outlines and smaller visuals; "
					"if it continues, use a shorter syllabus or add OpenRouter credits. Lowering completion tokens "
					"does not reduce prompt tokens."
				)
			raise ProviderError(
					"OpenRouter reports insufficient credits for this request. "
				f"Details: {detail}"
			)
		if status == 429 and (
			"quota exceeded" in detail_lower
			or "free_tier" in detail_lower
			or "resource_exhausted" in detail_lower
		):
			raise ProviderQuotaError(
				f"{provider} request quota is exhausted. Check provider billing and rate limits, "
				f"or configure a provider with available quota. Details: {detail}"
			)
		if (
			provider == "Groq"
			and status == 400
			and "messages[1].content must be a string" in detail.casefold()
		):
			raise ProviderError(
				"Groq rejected image input for the configured model. Set Model Name in AI Provider "
				"Settings to a Groq vision-capable model; text-only models cannot process scanned "
				"answer sheets."
			)
		if (status == 429 or 500 <= status < 600) and attempt + 1 < attempts:
			frappe.logger("drheal_ai_exam_evaluation_education").warning(
				{
					"event": "ai_provider_http_retry",
					"provider": provider,
					"status": status,
					"attempt": attempt + 1,
				}
			)
			_sleep(_retry_after(response) or min(30.0, 2**attempt))
			continue
		raise ProviderError(f"{provider} request failed (HTTP {status}): {detail}")


def _model(doc):
	model = str(doc.model_name or "").strip()
	if not model:
		raise ProviderError(f"Set the model name in Drheal AI Provider Settings for {doc.provider_name}.")
	return model


def embedding_model_key():
	doc, _api_key = _provider()
	if doc.provider_name == "Google AI Studio":
		model = frappe.conf.get("ai_education_embedding_model") or get_embedding_model()
		return f"{doc.provider_name}:{model}:{get_embedding_dimensions()}"
	model = str(frappe.conf.get("ai_education_embedding_model") or "").strip()
	if not model:
		raise ProviderError(
			"Set ai_education_embedding_model in site configuration for the selected OpenAI-compatible provider."
		)
	return f"{doc.provider_name}:{model}:{get_embedding_dimensions()}"


def _google_text_response(data):
	try:
		parts = data["candidates"][0]["content"]["parts"]
	except (KeyError, IndexError, TypeError) as exc:
		raise ProviderError("Google AI Studio returned no usable content.") from exc
	text = "".join(part.get("text", "") for part in parts if isinstance(part, dict)).strip()
	if not text:
		raise ProviderError("Google AI Studio returned an empty response.")
	return text


def _parse_json(text, provider):
	text = re.sub(r"^```(?:json)?\s*", "", text.strip())
	text = re.sub(r"\s*```$", "", text)
	try:
		response = json.loads(text)
	except ValueError as exc:
		raise ProviderError(f"{provider} returned invalid JSON: {text[:400]}") from exc
	if not isinstance(response, (dict, list)):
		raise ProviderError(f"{provider} JSON response must be an object or array.")
	return response


def generate_json(
	prompt,
	system_instruction,
	response_schema=None,
	parts=None,
	reasoning_effort=None,
	model=None,
):
	doc, api_key = _provider()
	model = str(model or _model(doc)).strip()
	if doc.provider_name == "Google AI Studio":
		config = {
			"responseMimeType": "application/json",
			"temperature": 0.1,
		}
		if response_schema:
			config["responseSchema"] = response_schema
		data = _post(
			f"{GOOGLE_API_BASE}/models/{model}:generateContent",
			api_key,
			{
				"contents": [{"role": "user", "parts": [{"text": prompt}, *(parts or [])]}],
				"systemInstruction": {"parts": [{"text": system_instruction}]},
				"generationConfig": config,
			},
			doc.provider_name,
		)
		return _parse_json(_google_text_response(data), doc.provider_name)

	base_url = (doc.api_base_url or PROVIDER_URLS[doc.provider_name]).rstrip("/")
	openai_parts = [{"type": "text", "text": prompt}]
	for part in parts or []:
		inline = part.get("inline_data") or part.get("inlineData") if isinstance(part, dict) else None
		if inline:
			openai_parts.append(
				{
					"type": "image_url",
					"image_url": {
						"url": (
							f"data:{inline.get('mime_type') or inline.get('mimeType') or 'image/png'};"
							f"base64,{inline.get('data')}"
						)
					},
				}
			)
		elif isinstance(part, dict) and isinstance(part.get("text"), str):
			openai_parts.append({"type": "text", "text": part["text"]})
	payload = {
		"model": model,
		"messages": [
			{
				"role": "system",
				"content": (
					f"{system_instruction}\nReturn valid JSON only."
					+ (
						f"\nFollow this JSON schema exactly: {json.dumps(response_schema)}"
						if response_schema
						else ""
					)
					if doc.provider_name == "Groq"
					else (
						f"{system_instruction}\nFollow this JSON schema exactly: "
						f"{json.dumps(response_schema)}"
						if response_schema
						else system_instruction
					)
				),
			},
			{"role": "user", "content": openai_parts if parts else prompt},
		],
		"response_format": {"type": "json_object"},
		"temperature": 0.1,
	}
	if reasoning_effort and doc.provider_name == "OpenRouter":
		payload["reasoning"] = {"effort": reasoning_effort}
	data = _post(f"{base_url}/chat/completions", api_key, payload, doc.provider_name)
	try:
		choice = data["choices"][0]
		text = choice["message"]["content"]
	except (KeyError, IndexError, TypeError) as exc:
		raise ProviderError(f"{doc.provider_name} returned no usable content.") from exc
	if isinstance(choice, dict) and choice.get("finish_reason") == "length":
		raise ProviderError(
			f"{doc.provider_name} stopped before completing the JSON response (finish reason: length)."
		)
	if not isinstance(text, str) or not text.strip():
		raise ProviderError(f"{doc.provider_name} returned empty content.")
	return _parse_json(text, doc.provider_name)


def generate_content(prompt, data_bytes=None, mime_type=None, model=None):
	doc, api_key = _provider()
	model = str(model or _model(doc)).strip()
	if doc.provider_name == "Google AI Studio":
		parts = [{"text": prompt}]
		if data_bytes is not None:
			parts.append(
				{
					"inline_data": {
						"mime_type": mime_type or "application/octet-stream",
						"data": base64.b64encode(data_bytes).decode("ascii"),
					}
				}
			)
		data = _post(
			f"{GOOGLE_API_BASE}/models/{model}:generateContent",
			api_key,
			{
				"contents": [{"role": "user", "parts": parts}],
			},
			doc.provider_name,
		)
		return _google_text_response(data)

	if data_bytes is not None and not (mime_type or "").startswith("image/"):
		raise ProviderError(
			"Scanned PDF OCR requires Google AI Studio or a rendered image page. "
			"Text-based PDFs work with all supported providers."
		)
	content = [{"type": "text", "text": prompt}]
	if data_bytes is not None:
		encoded = base64.b64encode(data_bytes).decode("ascii")
		content.append(
			{
				"type": "image_url",
				"image_url": {"url": f"data:{mime_type or 'image/png'};base64,{encoded}"},
			}
		)
	base_url = (doc.api_base_url or PROVIDER_URLS[doc.provider_name]).rstrip("/")
	payload = {
		"model": model,
		"messages": [
			{"role": "system", "content": "Transcribe only visible text. Do not solve questions."},
			{"role": "user", "content": content},
		],
		"temperature": 0,
	}
	data = _post(f"{base_url}/chat/completions", api_key, payload, doc.provider_name)
	try:
		result = data["choices"][0]["message"]["content"]
	except (KeyError, IndexError, TypeError) as exc:
		raise ProviderError(f"{doc.provider_name} returned no usable content.") from exc
	if not isinstance(result, str) or not result.strip():
		raise ProviderError(f"{doc.provider_name} returned empty content.")
	return result.strip()


def generate_embedding(text):
	doc, api_key = _provider()
	if doc.provider_name == "Google AI Studio":
		model = str(frappe.conf.get("ai_education_embedding_model") or get_embedding_model())
		data = _post(
			f"{GOOGLE_API_BASE}/models/{model}:embedContent",
			api_key,
			{
				"model": f"models/{model}",
				"content": {"parts": [{"text": text}]},
				"taskType": "RETRIEVAL_DOCUMENT",
				"outputDimensionality": get_embedding_dimensions(),
			},
			doc.provider_name,
		)
		try:
			vector = data["embedding"]["values"]
		except (KeyError, TypeError) as exc:
			raise ProviderError("Google AI Studio returned an invalid embedding.") from exc
	else:
		model = str(frappe.conf.get("ai_education_embedding_model") or "").strip()
		if not model:
			embedding_model_key()
		base_url = (doc.api_base_url or PROVIDER_URLS[doc.provider_name]).rstrip("/")
		data = _post(
			f"{base_url}/embeddings",
			api_key,
			{"model": model, "input": text},
			doc.provider_name,
		)
		try:
			vector = data["data"][0]["embedding"]
		except (KeyError, IndexError, TypeError) as exc:
			raise ProviderError(f"{doc.provider_name} returned an invalid embedding.") from exc

	if not isinstance(vector, list) or len(vector) != get_embedding_dimensions():
		raise ProviderError(
			f"Embedding dimension mismatch: expected {get_embedding_dimensions()}, "
			f"received {len(vector) if isinstance(vector, list) else 'invalid'}."
		)
	try:
		vector = [float(value) for value in vector]
	except (TypeError, ValueError) as exc:
		raise ProviderError("AI provider returned a non-numeric embedding.") from exc
	if not all(math.isfinite(value) for value in vector):
		raise ProviderError("AI provider returned a non-finite embedding.")
	return vector
