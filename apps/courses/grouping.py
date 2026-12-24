"""
Student grouping for a course.

Two ways to create groups:
  - Random: lecturer gives index ranges and a group size. Students are
    shuffled and split into ceil(n / size) groups whose sizes are equal
    to within one, never larger than the group size.
  - Manual: lecturer pastes groups they already made. Each blank-line
    separated block is one group; an optional first line gives the name.

Pure functions (parse_group_input, parse_manual_groups, distribute,
group_sections) do no database access, so they can be tested directly.
"""

import math
import random
import re

from django.db import transaction

from . import excel_utils
from .models import GroupMembership, GroupScore, GroupSet

REG_PATTERN = r"[A-Z]{2,4}/[A-Z]{2,5}/\d{2}/\d{4}"
REG_RE = re.compile(rf"^{REG_PATTERN}$")
# A range is two full registration numbers joined by a hyphen (or dash).
RANGE_RE = re.compile(rf"({REG_PATTERN})\s*[-\u2013\u2014]\s*({REG_PATTERN})")

MAX_RANGE_SIZE = 500


# ── Parsing ──────────────────────────────────────────────────────────────

def parse_group_input(text, max_range_size=MAX_RANGE_SIZE):
    """
    Returns (members, errors) from pasted numbers and ranges.

    members: registration numbers in the order given, duplicates removed.
    errors:  problems to show the lecturer. Bad items are skipped; good
             items are still returned.
    """
    members = []
    errors = []
    seen = set()

    def add(reg_number):
        if reg_number not in seen:
            seen.add(reg_number)
            members.append(reg_number)

    def add_tokens(segment):
        for token in re.split(r"[\s,;]+", segment):
            if not token:
                continue
            if REG_RE.match(token):
                add(token)
            else:
                errors.append(
                    f"'{token}' is not a valid registration number. Use the format "
                    f"PS/CSC/22/0001, or a range such as PS/CSC/22/0001-PS/CSC/22/0020."
                )

    def add_range(start, end):
        prefix_start, num_start = start.rsplit("/", 1)
        prefix_end, num_end = end.rsplit("/", 1)
        label = f"{start} to {end}"

        if prefix_start != prefix_end:
            errors.append(
                f"Range {label}: both ends must share the same prefix "
                f"(faculty/department/year)."
            )
        elif int(num_start) > int(num_end):
            errors.append(f"Range {label}: the first number is larger than the last.")
        elif int(num_end) - int(num_start) + 1 > max_range_size:
            errors.append(f"Range {label}: too large (maximum {max_range_size} students per range).")
        else:
            width = len(num_start)
            for number in range(int(num_start), int(num_end) + 1):
                add(f"{prefix_start}/{number:0{width}d}")

    # Walk the text in order so the output keeps the order the lecturer typed.
    upper = text.upper()
    position = 0
    for match in RANGE_RE.finditer(upper):
        add_tokens(upper[position:match.start()])
        add_range(match.group(1), match.group(2))
        position = match.end()
    add_tokens(upper[position:])

    return members, list(dict.fromkeys(errors))


def parse_manual_groups(text, max_range_size=MAX_RANGE_SIZE):
    """
    Each blank-line separated block is one group. If a block's first line
    has no "/" in it, that line is the group's name (e.g. "Team Alpha").
    Everything else in the block is parsed like parse_group_input.

    Returns (groups, errors), where groups is a list of
    {"label": str or None, "members": [reg_numbers]}.
    """
    groups = []
    errors = []
    blocks = [b for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]

    for index, block in enumerate(blocks, start=1):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        label = None
        if lines and "/" not in lines[0]:
            label = lines[0]
            lines = lines[1:]

        members, block_errors = parse_group_input("\n".join(lines), max_range_size)
        errors.extend(f"Group block {index}: {e}" for e in block_errors)
        if not members:
            errors.append(f"Group block {index}: no registration numbers found in this block.")
            continue
        groups.append({"label": label, "members": members})

    return groups, list(dict.fromkeys(errors))


# ── Distribution ─────────────────────────────────────────────────────────

def distribute(members, num_groups, rng=None):
    """
    Randomly assign members to group numbers 1..num_groups, dealt
    round-robin after a shuffle, so sizes differ by at most one.
    Returns {reg_number: group_number}.
    """
    rng = rng or random.SystemRandom()
    shuffled = list(members)
    rng.shuffle(shuffled)
    return {reg: (index % num_groups) + 1 for index, reg in enumerate(shuffled)}


def distribute_by_size(members, group_size, rng=None):
    """
    Splits members into ceil(n / group_size) groups. Because the group
    count is rounded up, no group is larger than group_size.
    Returns (assignments, num_groups).
    """
    num_groups = math.ceil(len(members) / group_size)
    return distribute(members, num_groups, rng), num_groups


# ── Display shapes ───────────────────────────────────────────────────────

def group_sections(assignments, num_groups, roster_names, labels=None):
    """
    Turns {reg_number: group_number} into an ordered list for display:
    [{"number", "name", "members": [{"reg_number", "name"}, ...]}, ...]
    labels: optional {group_number: name}. Empty groups still appear.
    """
    labels = labels or {}
    buckets = {number: [] for number in range(1, num_groups + 1)}
    for reg_number, group_number in assignments.items():
        buckets.setdefault(int(group_number), []).append(reg_number)

    sections = []
    for number in sorted(buckets):
        members = [
            {"reg_number": reg, "name": roster_names.get(reg, "")}
            for reg in sorted(buckets[number])
        ]
        sections.append({
            "number": number,
            "name": labels.get(number) or f"Group {number}",
            "members": members,
        })
    return sections


def group_summary(course, batch):
    """
    For the upload page. Returns:
      group_map:       {reg_number: group name}
      reg_group_score: {reg_number: GroupScore} for this upload
      group_rows:      [{"number", "name", "count", "score", "max_score"}]
    """
    group_set = GroupSet.objects.filter(course=course).first()
    if group_set is None:
        return {}, {}, []

    memberships = list(group_set.memberships.all())
    scores = {gs.group_name: gs for gs in GroupScore.objects.filter(batch=batch)}

    group_map = {m.reg_number: m.group_name for m in memberships}
    reg_group_score = {
        m.reg_number: scores[m.group_name]
        for m in memberships
        if m.group_name in scores and not m.excluded
    }

    rows_by_name = {}
    for m in memberships:
        row = rows_by_name.setdefault(m.group_name, {
            "number": m.group_number, "name": m.group_name, "count": 0,
            "score": None, "max_score": None,
        })
        row["count"] += 1
    for name, row in rows_by_name.items():
        if name in scores:
            row["score"] = scores[name].score
            row["max_score"] = scores[name].max_score

    return group_map, reg_group_score, sorted(rows_by_name.values(), key=lambda r: r["number"])


def student_group_info(result):
    """For a student's own result: their group and this upload's group score."""
    membership = GroupMembership.objects.filter(
        group_set__course=result.course, reg_number=result.reg_number
    ).first()
    if membership is None:
        return None
    score = None if membership.excluded else GroupScore.objects.filter(
        batch=result.batch, group_name=membership.group_name
    ).first()
    return {
        "name": membership.group_name,
        "score": score.score if score else None,
        "max_score": score.max_score if score else None,
    }


def get_group_map(course):
    """{reg_number: group name} for the saved arrangement, or {} if none."""
    group_set = GroupSet.objects.filter(course=course).first()
    if group_set is None:
        return {}
    return {m.reg_number: m.group_name for m in group_set.memberships.all()}


# ── Saving ───────────────────────────────────────────────────────────────

def save_arrangement(course, user, *, mode, num_groups, group_size, assignments, labels):
    """
    Replaces the saved arrangement for this course.

    labels: {group_number: name} for manual groups that have a name.
    If the arrangement actually changed (someone is in a different group),
    existing group scores for this course are deleted. Exclusions are kept
    for students who stay in the same group. Returns (group_set, changed).
    """
    with transaction.atomic():
        existing = GroupSet.objects.filter(course=course).first()
        previous = {}
        if existing is not None:
            previous = {m.reg_number: (m.group_name, m.excluded) for m in existing.memberships.all()}
        old_map = {reg: name for reg, (name, _) in previous.items()}

        new_names = {
            reg: labels.get(int(number)) or f"Group {int(number)}"
            for reg, number in assignments.items()
        }

        def kept_exclusion(reg):
            prev = previous.get(reg)
            return bool(prev and prev[1] and prev[0] == new_names[reg])

        group_set, _ = GroupSet.objects.update_or_create(
            course=course,
            defaults={
                "mode": mode,
                "num_groups": num_groups,
                "group_size": group_size,
                "saved_by": user,
            },
        )
        group_set.memberships.all().delete()
        GroupMembership.objects.bulk_create([
            GroupMembership(
                group_set=group_set,
                reg_number=reg_number,
                group_number=int(number),
                group_label=labels.get(int(number), ""),
                excluded=kept_exclusion(reg_number),
            )
            for reg_number, number in assignments.items()
        ])

        changed = old_map != new_names
        if changed:
            GroupScore.objects.filter(batch__course=course).delete()

    return group_set, changed


# ── CA totals with the group score ───────────────────────────────────────

def course_ca_total(course):
    return float(course.ca_total_weight) if course.ca_total_weight else excel_utils.DEFAULT_CA_TOTAL


def group_contribution(course, batch, reg_number):
    """
    (score, max) that the group score adds for this student.
    Once the upload has a group maximum it always counts. A student with no
    group, a group with no score yet, or an excluded student scores 0 out of
    that maximum (the group score is treated as empty for them).
    """
    if not batch.group_max:
        return 0.0, 0.0
    score = 0.0
    membership = GroupMembership.objects.filter(
        group_set__course=course, reg_number=reg_number
    ).first()
    if membership is not None and not membership.excluded:
        entry = GroupScore.objects.filter(batch=batch, group_name=membership.group_name).first()
        if entry is not None and entry.score is not None:
            score = float(entry.score)
    return score, float(batch.group_max)


def compute_result_total(course, batch, reg_number, raw_total, raw_max):
    """
    Returns (total_score, ca_total).
    The group score is treated as one more assessment:
      total = (assessment marks + group score) / (assessment maximums + group maximum) * CA total
    """
    ca_total = course_ca_total(course)
    group_score, group_max = group_contribution(course, batch, reg_number)
    combined_raw = float(raw_total) + group_score
    combined_max = float(raw_max) + group_max
    total = round(combined_raw / combined_max * ca_total, 1) if combined_max else 0.0
    return total, ca_total


def refresh_batch_totals(batch):
    """Recalculates every stored total in one upload."""
    course = batch.course
    for result in batch.results.all():
        total, ca_total = compute_result_total(
            course, batch, result.reg_number, result.raw_total_score, result.raw_max_total
        )
        result.total_score = total
        result.max_total = ca_total
        result.save(update_fields=["total_score", "max_total"])


def refresh_course_totals(course):
    for batch in course.upload_batches.all():
        refresh_batch_totals(batch)
