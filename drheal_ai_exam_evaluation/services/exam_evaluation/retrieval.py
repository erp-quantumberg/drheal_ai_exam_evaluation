"""Semantic retrieval over embeddings stored in Frappe MariaDB."""

import json
import math

import frappe

from .gemini import GeminiError, generate_embedding
from .settings import get_embedding_dimensions, get_embedding_model, get_similarity_threshold


def generate_query_embedding(query):
	"""Embed a search query with the retrieval-query task type."""

	return generate_embedding(query, task_type="RETRIEVAL_QUERY")


def cosine_similarity(left, right):
	"""Pure-Python cosine similarity with dimension validation."""

	if not isinstance(left, (list, tuple)) or not isinstance(right, (list, tuple)):
		raise GeminiError("Cosine similarity requires two numeric vectors.")
	if len(left) != len(right) or not left:
		raise GeminiError(f"Vector length mismatch: {len(left)} vs {len(right)}.")

	dot = sum(float(a) * float(b) for a, b in zip(left, right))
	norm_left = math.sqrt(sum(float(a) ** 2 for a in left))
	norm_right = math.sqrt(sum(float(b) ** 2 for b in right))
	if not norm_left or not norm_right:
		return 0.0
	return dot / (norm_left * norm_right)


def as_list(value):
	if value in (None, ""):
		return []
	if isinstance(value, (list, tuple)):
		return [str(item).strip() for item in value if str(item).strip()]
	return [part.strip() for part in str(value).replace("\n", ",").split(",") if part.strip()]


def filter_chunks_by_class(chunks, class_level):
	if class_level in (None, ""):
		return list(chunks)
	return [
		chunk
		for chunk in chunks
		if str(chunk.get("class_level")) == str(class_level)
	]


def filter_chunks_by_subject(chunks, subject):
	if not subject:
		return list(chunks)
	needle = str(subject).strip().casefold()
	return [
		chunk
		for chunk in chunks
		if needle in str(chunk.get("subject") or "").casefold()
	]


def filter_chunks_by_chapter(chunks, chapters):
	wanted = [item.casefold() for item in as_list(chapters)]
	if not wanted:
		return list(chunks)
	matched = []
	for chunk in chunks:
		chapter = str(chunk.get("chapter") or "").casefold()
		if any(item in chapter or chapter in item for item in wanted):
			matched.append(chunk)
	return matched


def _parse_chunk(row):
	try:
		vector = json.loads(row.embedding_json) if row.embedding_json else None
	except (TypeError, ValueError):
		return None
	if not isinstance(vector, list) or len(vector) != get_embedding_dimensions():
		return None
	if row.embedding_model != get_embedding_model():
		return None
	return {
		"name": row.name,
		"syllabus": row.syllabus,
		"syllabus_title": frappe.db.get_value("AI Education Syllabus", row.syllabus, "title"),
		"chunk_index": row.chunk_index,
		"content": row.content,
		"page_number": row.page_number,
		"class_level": row.class_level,
		"subject": row.subject,
		"chapter": row.chapter,
		"embedding": vector,
	}


def retrieve_relevant_chunks(
	query,
	class_level=None,
	subject=None,
	chapters=None,
	limit=5,
	threshold=None,
	embedding=None,
):
	"""Return the best syllabus chunks that clear the configured threshold."""

	if not query and embedding is None:
		frappe.throw("A search query is required for syllabus retrieval.")

	query_vector = embedding if embedding is not None else generate_query_embedding(query)
	if not isinstance(query_vector, list) or len(query_vector) != get_embedding_dimensions():
		raise GeminiError("Query embedding uses a different model or dimension than stored chunks.")

	rows = frappe.get_all(
		"AI Education Syllabus Chunk",
		filters={"embedding_model": get_embedding_model()},
		fields=[
			"name",
			"syllabus",
			"chunk_index",
			"content",
			"page_number",
			"class_level",
			"subject",
			"chapter",
			"embedding_json",
			"embedding_model",
		],
		limit_page_length=2000,
	)
	chunks = [item for row in rows if (item := _parse_chunk(row)) is not None]
	chunks = filter_chunks_by_class(chunks, class_level)
	chunks = filter_chunks_by_subject(chunks, subject)
	chunks = filter_chunks_by_chapter(chunks, chapters)

	minimum = get_similarity_threshold() if threshold is None else float(threshold)
	results = []
	for chunk in chunks:
		score = cosine_similarity(query_vector, chunk.pop("embedding"))
		if score >= minimum:
			chunk["similarity"] = round(score, 4)
			results.append(chunk)

	results.sort(key=lambda item: item["similarity"], reverse=True)
	return results[:max(1, int(limit))]


__all__ = [
	"cosine_similarity",
	"filter_chunks_by_chapter",
	"filter_chunks_by_class",
	"filter_chunks_by_subject",
	"generate_query_embedding",
	"retrieve_relevant_chunks",
]
