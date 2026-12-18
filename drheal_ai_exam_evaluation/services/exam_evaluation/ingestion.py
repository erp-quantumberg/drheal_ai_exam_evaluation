"""Syllabus ingestion: extraction, chunking, Gemini embeddings and storage."""

import json

import frappe
from frappe.utils import now

from .documents import extract_document_text, split_document_into_chunks
from .gemini import GeminiError, generate_embeddings
from .settings import (
	get_embedding_batch_size,
	get_embedding_dimensions,
	get_embedding_model,
)


def generate_embedding(text, task_type="RETRIEVAL_DOCUMENT"):
	"""Single-chunk embedding helper (batched path is used by ingestion)."""

	from .gemini import generate_embedding as _generate_embedding

	return _generate_embedding(text, task_type=task_type)


def _validate_vector(vector):
	dimensions = get_embedding_dimensions()
	if not isinstance(vector, list) or len(vector) != dimensions:
		raise GeminiError(
			f"Embedding dimension mismatch: expected {dimensions}, received "
			f"{len(vector) if isinstance(vector, list) else 'invalid'}."
		)
	return vector


def store_syllabus_chunks(syllabus_name, chunks, embeddings=None, replace=True):
	"""Persist chunks and JSON embeddings in Frappe (no vector database)."""

	syllabus = frappe.get_doc("AI Education Syllabus", syllabus_name)
	if not syllabus.has_permission("write"):
		frappe.throw("You do not have permission to write syllabus chunks.", frappe.PermissionError)

	if embeddings is not None and len(embeddings) != len(chunks):
		raise GeminiError("Cannot store chunks: embedding count does not match chunk count.")

	if replace:
		frappe.db.delete("AI Education Syllabus Chunk", {"syllabus": syllabus_name})

	created = []
	model = get_embedding_model()
	for index, chunk in enumerate(chunks):
		vector = _validate_vector(embeddings[index]) if embeddings is not None else None
		doc = frappe.get_doc(
			{
				"doctype": "AI Education Syllabus Chunk",
				"syllabus": syllabus_name,
				"chunk_index": chunk.get("chunk_index", index + 1),
				"content": chunk["content"],
				"page_number": chunk.get("page_number", 1),
				"class_level": syllabus.class_level,
				"subject": syllabus.subject,
				"chapter": syllabus.chapter,
				"embedding_json": json.dumps(vector) if vector is not None else None,
				"embedding_model": model if vector is not None else None,
				"content_hash": chunk.get("content_hash"),
				"token_count": chunk.get("token_count", 0),
			}
		)
		doc.insert(ignore_permissions=True)
		created.append(doc.name)
	return created


def _set_status(syllabus_name, status, **values):
	values["processing_status"] = status
	frappe.db.set_value(
		"AI Education Syllabus", syllabus_name, values, update_modified=False
	)


def _log_failure(syllabus_name, exc):
	message = f"Syllabus {syllabus_name}: {type(exc).__name__}: {str(exc)[:1500]}"
	frappe.logger("drheal_ai_exam_evaluation_education").error({"event": "syllabus_ingestion_failed", "message": message})
	if not frappe.flags.in_test:
		frappe.log_error(title="AI Education Syllabus Processing Failed", message=message)
	return message


def process_syllabus(syllabus_name, force=False, is_background=False):
	"""Extract, embed and store a syllabus. Idempotent and safe to retry."""

	syllabus = frappe.get_doc("AI Education Syllabus", syllabus_name)
	status = syllabus.processing_status

	if status == "Processing" and not is_background:
		frappe.throw("This syllabus is already being processed.")
	if (
		status == "Completed"
		and not force
		and syllabus.total_chunks
		and frappe.db.count(
			"AI Education Syllabus Chunk", filters={"syllabus": syllabus_name}
		)
		>= syllabus.total_chunks
	):
		return {"status": "skipped", "reason": "already_processed", "syllabus": syllabus_name}

	_set_status(syllabus_name, "Processing", processing_error=None)
	if not is_background and not frappe.flags.in_test:
		frappe.db.commit()

	try:
		extracted = extract_document_text(file_url=syllabus.syllabus_file)
		chunks = split_document_into_chunks(extracted)
		if not chunks:
			raise GeminiError("No readable text was found in the uploaded syllabus.")

		import hashlib

		for chunk in chunks:
			chunk["content_hash"] = hashlib.sha256(chunk["content"].encode("utf-8")).hexdigest()

		embeddings = []
		batch_size = get_embedding_batch_size()
		for start in range(0, len(chunks), batch_size):
			batch = chunks[start : start + batch_size]
			embeddings.extend(
				generate_embeddings([chunk["content"] for chunk in batch], "RETRIEVAL_DOCUMENT")
			)
		for vector in embeddings:
			_validate_vector(vector)

		store_syllabus_chunks(syllabus_name, chunks, embeddings, replace=True)
		_set_status(
			syllabus_name,
			"Completed",
			processing_error=None,
			extracted_text=extracted["text"],
			total_chunks=len(chunks),
			processed_on=now(),
			content_hash=extracted["content_hash"],
			embedding_model=get_embedding_model(),
			source_file_name=extracted["file_name"],
		)
		return {
			"status": "completed",
			"syllabus": syllabus_name,
			"total_chunks": len(chunks),
		}
	except Exception as exc:
		if not frappe.flags.in_test:
			frappe.db.rollback()
		message = _log_failure(syllabus_name, exc)
		_set_status(syllabus_name, "Failed", processing_error=message)
		raise


def enqueue_syllabus_processing(syllabus_name, force=False):
	"""Queue ingestion on the long worker after checking document permissions."""

	syllabus = frappe.get_doc("AI Education Syllabus", syllabus_name)
	syllabus.check_permission("write")
	if syllabus.processing_status == "Processing":
		frappe.throw("This syllabus is already being processed.")

	_set_status(syllabus_name, "Queued", processing_error=None)
	frappe.enqueue(
		"drheal_ai_exam_evaluation.services.exam_evaluation.ingestion.process_syllabus",
		queue="long",
		timeout=1500,
		job_id=f"ai_edu_syllabus_{getattr(frappe.local, 'site', 'site')}_{syllabus_name}",
		deduplicate=True,
		syllabus_name=syllabus_name,
		force=force,
		is_background=True,
	)
	return {"status": "queued", "syllabus": syllabus_name}


def retry_syllabus_processing(syllabus_name):
	"""Retry a failed ingestion with a fresh run."""

	syllabus = frappe.get_doc("AI Education Syllabus", syllabus_name)
	syllabus.check_permission("write")
	if syllabus.processing_status not in ("Failed", "Draft"):
		frappe.throw("Only failed or draft syllabuses can be retried.")
	return enqueue_syllabus_processing(syllabus_name, force=True)


__all__ = [
	"enqueue_syllabus_processing",
	"extract_document_text",
	"generate_embedding",
	"process_syllabus",
	"retry_syllabus_processing",
	"split_document_into_chunks",
	"store_syllabus_chunks",
]
