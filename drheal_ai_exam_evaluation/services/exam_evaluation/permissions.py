"""Role and document permission enforcement for all AI Education operations."""

import frappe

TEACHER = "HR User"
REVIEWER = "HR Manager"
SYSTEM_MANAGER = "System Manager"


def require_user():
	"""Reject Guest and any unauthenticated session."""

	if frappe.session.user in ("Guest", None, ""):
		frappe.throw("Please log in first.", frappe.PermissionError)


def get_roles():
	return set(frappe.get_roles())


def require_roles(*roles):
	require_user()
	allowed = list(roles)
	if SYSTEM_MANAGER not in allowed:
		allowed.append(SYSTEM_MANAGER)
	frappe.only_for(allowed, message=True)


def require_teacher():
	require_roles(TEACHER, REVIEWER)


def require_reviewer():
	require_roles(REVIEWER)


def has_role(role):
	require_user()
	return role in get_roles() or SYSTEM_MANAGER in get_roles()


def check_doc(doc, permtype="read"):
	"""Check a specific Frappe document using normal document permissions."""

	require_user()
	if not doc or not doc.has_permission(permtype):
		frappe.throw(
			f"You do not have {permtype} permission on {doc.doctype if doc else 'this document'}.",
			frappe.PermissionError,
		)
	return doc


def check_doctype(doctype, permtype="read"):
	require_user()
	if not frappe.has_permission(doctype, permtype):
		frappe.throw(
			f"You do not have {permtype} permission on {doctype}.", frappe.PermissionError
		)
	return True


__all__ = [
	"REVIEWER",
	"SYSTEM_MANAGER",
	"TEACHER",
	"check_doc",
	"check_doctype",
	"get_roles",
	"has_role",
	"require_reviewer",
	"require_roles",
	"require_teacher",
	"require_user",
]
