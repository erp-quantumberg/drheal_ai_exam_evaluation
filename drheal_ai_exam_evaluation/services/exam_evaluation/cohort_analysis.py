"""Cohort summaries derived only from approved native evaluations."""

import json
import math
import re
from collections import Counter, defaultdict

PASS_THRESHOLD_PERCENTAGE = 50.0


def analyze_results(results, subject=None, class_name=None):
    topic_employee_scores = defaultdict(lambda: defaultdict(list))
    question_results = defaultdict(lambda: {"employees": set(), "incorrect_employees": set()})
    misconceptions = Counter()
    employees_needing_support = []
    valid_employees = set()
    approved_employee_percentages = {}
    valid_evaluations = 0
    valid_percentages = []
    valid_marks = []
    valid_maximum_marks = []

    for row in results:
        if row.get("custom_ai_evaluation_status") != "Approved" or not row.get("custom_ai_evaluation_details"):
            continue
        try:
            details = json.loads(row.custom_ai_evaluation_details or "{}")
        except (TypeError, ValueError):
            continue
        questions = details.get("questions")
        if not isinstance(questions, list):
            continue
        valid_evaluations += 1
        employee = row.get("employee")
        employee_key = employee or row.get("name") or str(id(row))
        valid_employees.add(employee_key)
        percentage = float(row.get("custom_ai_percentage") or 0)
        approved_employee_percentages[employee_key] = percentage
        valid_percentages.append(percentage)
        valid_marks.append(float(row.get("custom_ai_marks") or 0))
        valid_maximum_marks.append(float(row.get("custom_ai_total_marks") or 0))
        if percentage < PASS_THRESHOLD_PERCENTAGE:
            employees_needing_support.append({
                "employee": employee,
                "employee_name": row.get("employee_name"),
                "percentage": percentage,
            })
        for item in questions:
            if not isinstance(item, dict):
                continue
            maximum = float(item.get("maximum_marks") or 0)
            if maximum <= 0:
                continue
            number = str(item.get("question_number") or "").strip()
            if not number:
                continue
            question_result = question_results[number]
            question_result["employees"].add(employee_key)
            fraction = float(item.get("awarded_marks") or 0) / maximum
            for evidence in item.get("syllabus_sources") or []:
                topic = str(evidence.get("topic") or evidence.get("chapter") or "Uncategorized").strip()
                topic_employee_scores[topic][employee or str(row.get("name") or id(row))].append(fraction)
            if fraction < 0.5:
                question_result["incorrect_employees"].add(employee_key)
            for misconception in item.get("misconceptions") or []:
                description = str(misconception).strip()[:240]
                if description:
                    misconceptions[description] += 1

    weak_topics = []
    for topic, by_employee in topic_employee_scores.items():
        employee_scores = [sum(scores) / len(scores) for scores in by_employee.values() if scores]
        if employee_scores and sum(employee_scores) / len(employee_scores) < 0.6:
            weak_topics.append({
                "topic": topic,
                "employees_struggling": sum(score < 0.6 for score in employee_scores),
                "average_score_percentage": round(sum(employee_scores) / len(employee_scores) * 100, 1),
                "recommendation": f"Review {topic} and provide targeted practice.",
            })
    common_question_min_employees = max(2, math.ceil(len(approved_employee_percentages) * 0.3))
    commonly_missed_questions = [
        {
            "question_number": number,
            "employees": len(stats["incorrect_employees"]),
            "evaluated_employees": len(stats["employees"]),
            "percentage": round(
                len(stats["incorrect_employees"]) / len(stats["employees"]) * 100, 1
            ) if stats["employees"] else 0,
        }
        for number, stats in question_results.items()
        if len(stats["incorrect_employees"]) >= common_question_min_employees
        and stats["employees"]
        and len(stats["incorrect_employees"]) / len(stats["employees"]) >= 0.3
    ]
    commonly_missed_questions.sort(
        key=lambda item: (
            -item["percentage"],
            -item["employees"],
            int(re.match(r"^\D*(\d+)", item["question_number"]).group(1))
            if re.match(r"^\D*(\d+)", item["question_number"])
            else float("inf"),
            item["question_number"],
        )
    )

    return {
        "class": class_name,
        "subject": subject,
        "total_employees": len(valid_employees),
        "approved_employees": len(approved_employee_percentages),
        "passed_employees": sum(
            percentage >= PASS_THRESHOLD_PERCENTAGE
            for percentage in approved_employee_percentages.values()
        ),
        "failed_employees": sum(
            percentage < PASS_THRESHOLD_PERCENTAGE
            for percentage in approved_employee_percentages.values()
        ),
        "pass_threshold_percentage": PASS_THRESHOLD_PERCENTAGE,
        "completed_evaluations": valid_evaluations,
        "average_class_marks": round(sum(valid_marks) / len(valid_marks), 2) if valid_marks else None,
        "average_maximum_marks": round(sum(valid_maximum_marks) / len(valid_maximum_marks), 2) if valid_maximum_marks else None,
        "average_class_percentage": round(sum(valid_percentages) / len(valid_percentages), 2) if valid_percentages else None,
        "weak_topics": sorted(weak_topics, key=lambda item: item["average_score_percentage"]),
        "topic_analysis_available": bool(topic_employee_scores),
        "common_question_min_employees": common_question_min_employees,
        "commonly_incorrect_questions": commonly_missed_questions,
        "common_misconceptions": [
            {"description": description, "count": count}
            for description, count in misconceptions.most_common(10)
        ],
        "employees_needing_support": employees_needing_support,
    }
