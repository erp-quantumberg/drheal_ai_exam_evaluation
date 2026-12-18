"""PostgreSQL pgvector storage for native Course syllabus chunks."""

import json
import os
import re

import frappe
from frappe.utils import cint

from .llm import ProviderError, embedding_model_key, generate_embedding
from .settings import get_embedding_dimensions

TABLE_NAME = "quantumberg_course_syllabus_vectors"
SCHEMA_NAME = "public"


def _connection():
	dsn = frappe.conf.get("ai_education_pgvector_dsn") or os.environ.get(
		"AI_EDUCATION_PGVECTOR_DSN"
	)
	if not dsn:
		raise ProviderError(
			"Configure the existing PostgreSQL pgvector connection as "
			"ai_education_pgvector_dsn in site config or AI_EDUCATION_PGVECTOR_DSN in the environment."
		)
	try:
		import psycopg

		return psycopg.connect(dsn, connect_timeout=10)
	except ImportError as exc:
		raise ProviderError("psycopg is required by the configured pgvector integration.") from exc
	except Exception as exc:
		raise ProviderError(
			f"Could not connect to the configured pgvector database ({type(exc).__name__})."
		) from exc


def _vector_text(vector):
	return "[" + ",".join(str(float(value)) for value in vector) + "]"


def _table_name():
	dimensions = cint(get_embedding_dimensions())
	return TABLE_NAME if dimensions == 768 else f"{TABLE_NAME}_{dimensions}"


def _ensure_table(cursor, table_name):
	dimensions = cint(get_embedding_dimensions())
	if dimensions not in (128, 256, 512, 768, 1024, 1536, 2048, 3072):
		raise ProviderError("The configured embedding dimension is invalid for pgvector.")
	cursor.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
	if not cursor.fetchone():
		raise ProviderError(
			"pgvector is not installed in the configured PostgreSQL database. "
			"Install the vector extension before processing syllabuses."
		)
	cursor.execute(
		f"""
		CREATE TABLE IF NOT EXISTS {SCHEMA_NAME}.{table_name} (
			id BIGSERIAL PRIMARY KEY,
			course TEXT NOT NULL,
			syllabus_file TEXT NOT NULL,
			content_hash TEXT NOT NULL,
			chunk_index INTEGER NOT NULL,
			academic_year TEXT,
			program TEXT,
			chapter TEXT,
			topic TEXT,
			page_number INTEGER NOT NULL DEFAULT 1,
			content TEXT NOT NULL,
			embedding_model TEXT NOT NULL,
			embedding vector({dimensions}) NOT NULL,
			created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
			UNIQUE(course, syllabus_file, chunk_index)
		)
		"""
	)


def replace_course_chunks(course, syllabus_file, chunks, academic_context=None):
	"""Atomically replace chunks for one Course attachment; never touches other data."""

	connection = _connection()
	try:
		model_key = embedding_model_key()
		table_name = _table_name()
		with connection:
			with connection.cursor() as cursor:
				_ensure_table(cursor, table_name)
				cursor.execute(
					f"DELETE FROM {SCHEMA_NAME}.{table_name} WHERE course = %s",
					(course,),
				)
				for chunk in chunks:
					vector = generate_embedding(chunk["content"])
					cursor.execute(
						f"""
						INSERT INTO {SCHEMA_NAME}.{table_name}
							(course, syllabus_file, content_hash, chunk_index, academic_year,
							 program, chapter, topic, page_number, content, embedding_model, embedding)
						VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)
						""",
						(
							course,
							syllabus_file,
							chunk["content_hash"],
							chunk["chunk_index"],
							(academic_context or {}).get("academic_year"),
							(academic_context or {}).get("program"),
							chunk.get("chapter"),
							chunk.get("topic"),
							cint(chunk.get("page_number") or 1),
							chunk["content"],
							model_key,
							_vector_text(vector),
						),
					)
	except Exception:
		connection.rollback()
		raise
	finally:
		connection.close()
	return len(chunks)


def retrieve_course_chunks(course, query, limit=8):
	"""Return syllabus-grounded context ordered by cosine similarity."""

	query_vector = generate_embedding(query)
	model_key = embedding_model_key()
	table_name = _table_name()
	connection = _connection()
	try:
		with connection:
			with connection.cursor() as cursor:
				_ensure_table(cursor, table_name)
				cursor.execute(
					f"""
					SELECT id, chapter, topic, page_number, content,
						1 - (embedding <=> %s::vector) AS similarity
					FROM {SCHEMA_NAME}.{table_name}
					WHERE course = %s AND embedding_model = %s
					ORDER BY embedding <=> %s::vector
					LIMIT %s
					""",
					(
						_vector_text(query_vector),
						course,
						model_key,
						_vector_text(query_vector),
						max(1, min(cint(limit), 20)),
					),
				)
				rows = cursor.fetchall()
		return [
			{
				"chunk_id": row[0],
				"chapter": row[1],
				"topic": row[2],
				"page_number": row[3],
				"content": row[4],
				"similarity": round(float(row[5]), 4),
			}
			for row in rows
		]
	except Exception:
		connection.rollback()
		raise
	finally:
		connection.close()


def delete_course_chunks(course):
	"""Remove only this app's vector rows for a single Course."""

	connection = _connection()
	try:
		table_name = _table_name()
		with connection:
			with connection.cursor() as cursor:
				cursor.execute(
					f"DELETE FROM {SCHEMA_NAME}.{table_name} WHERE course = %s",
					(course,),
				)
	except Exception:
		connection.rollback()
		raise
	finally:
		connection.close()


def parse_chapter_topic(text, course_topics=None):
	"""Infer traceable headings from source text and known native Course topics."""

	lines = [line.strip(" \t#:-") for line in text.splitlines() if line.strip()]
	chapter = None
	topic = None
	for line in lines[:12]:
		match = re.match(r"(?i)^(?:chapter|unit|module)\s*[\w.-]*\s*[:.-]?\s*(.*)$", line)
		if match:
			chapter = line
			topic = match.group(1).strip() or None
			break
		if course_topics and line.casefold() in course_topics:
			topic = line
			break
	return chapter or (topic if topic else "General"), topic


def context_for_course(course):
	plans = frappe.get_all(
		"Drheal Assessment Plan",
		filters={"course": course},
		fields=["academic_year", "program"],
		limit_page_length=100,
	)
	years = sorted({row.academic_year for row in plans if row.academic_year})
	programs = sorted({row.program for row in plans if row.program})
	return {
		"academic_year": years[0] if len(years) == 1 else json.dumps(years),
		"program": programs[0] if len(programs) == 1 else json.dumps(programs),
	}
