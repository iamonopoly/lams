import math
import random
from collections import Counter
from io import BytesIO

import openpyxl
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import StudentProfile, User
from apps.courses import excel_utils
from apps.courses.grouping import (
    distribute_by_size,
    group_sections,
    parse_group_input,
    parse_manual_groups,
)
from apps.courses.models import (
    Course, CourseRoster, GroupMembership, GroupScore, GroupSet, Result, UploadBatch,
)


def make_lecturer(email="lec@school.edu"):
    return User.objects.create_user(
        email=email, password="pw-12345", full_name="Lec", role=User.Role.LECTURER, is_active=True
    )


class ParseTests(TestCase):
    def test_range_expands_inclusive(self):
        members, errors = parse_group_input("PS/CSC/25/0001 - PS/CSC/25/0004")
        self.assertEqual(errors, [])
        self.assertEqual(members, ["PS/CSC/25/0001", "PS/CSC/25/0002", "PS/CSC/25/0003", "PS/CSC/25/0004"])

    def test_two_departments_and_individuals_in_order(self):
        text = "PS/CSC/25/0001 - PS/CSC/25/0002, ps/itc/25/0009 - ps/itc/25/0010\nAR/INS/25/0040"
        members, errors = parse_group_input(text)
        self.assertEqual(errors, [])
        self.assertEqual(members, [
            "PS/CSC/25/0001", "PS/CSC/25/0002", "PS/ITC/25/0009", "PS/ITC/25/0010", "AR/INS/25/0040",
        ])

    def test_bad_range_and_token_reported(self):
        members, errors = parse_group_input("PS/CSC/25/0009-PS/CSC/25/0001 banana")
        self.assertEqual(members, [])
        self.assertTrue(any("first number is larger" in e for e in errors))
        self.assertTrue(any("'BANANA'" in e for e in errors))

    def test_manual_blocks_become_groups_with_optional_names(self):
        text = (
            "Team Alpha\nAR/INS/25/0001\nAR/INS/25/0002\n\n"
            "AR/INS/25/0006\nAR/INS/25/0007\n\n"
            "AR/INS/25/0011"
        )
        groups, errors = parse_manual_groups(text)
        self.assertEqual(errors, [])
        self.assertEqual([g["label"] for g in groups], ["Team Alpha", None, None])
        self.assertEqual(groups[0]["members"], ["AR/INS/25/0001", "AR/INS/25/0002"])
        self.assertEqual(len(groups[2]["members"]), 1)


class DistributionTests(TestCase):
    def test_no_group_bigger_than_size_and_sizes_balanced(self):
        members = [f"PS/CSC/25/{i:04d}" for i in range(1, 38)]  # 37 students
        for size in (1, 2, 3, 5, 8, 37):
            assignment, num_groups = distribute_by_size(members, size, rng=random.Random(size))
            self.assertEqual(num_groups, math.ceil(37 / size))
            self.assertEqual(set(assignment), set(members))
            counts = Counter(assignment.values())
            self.assertLessEqual(max(counts.values()), size)
            self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)

    def test_no_arbitrary_group_limit(self):
        members = [f"PS/CSC/25/{i:04d}" for i in range(1, 501)]
        _, num_groups = distribute_by_size(members, 2)
        self.assertEqual(num_groups, 250)

    def test_labels_used_for_names(self):
        sections = group_sections({"PS/CSC/25/0001": 1}, 2, {}, labels={1: "Team Alpha"})
        self.assertEqual([s["name"] for s in sections], ["Team Alpha", "Group 2"])


class ExcelTests(TestCase):
    def setUp(self):
        self.lecturer = make_lecturer()
        self.course = Course.objects.create(code="CSC101", title="Intro", semester="S1", owner=self.lecturer, ca_total_weight=40)
        self.regs = ["PS/CSC/25/0001", "PS/CSC/25/0002"]
        for reg in self.regs:
            CourseRoster.objects.create(course=self.course, reg_number=reg, name=f"Name {reg[-1]}")
        self.batch = UploadBatch.objects.create(
            course=self.course, uploaded_by=self.lecturer, original_filename="x.xlsx",
            assessment_columns=[["Quiz", "10"], ["Test", None]],
        )
        for reg in self.regs:
            Result.objects.create(
                batch=self.batch, course=self.course, reg_number=reg, name=f"Name {reg[-1]}",
                scores={"Quiz": 7.0, "Test": None}, raw_total_score=7, raw_max_total=10,
                total_score=28, max_total=40,
            )

    def test_group_column_after_reg_no_and_reupload_ignores_it(self):
        wb = excel_utils.generate_batch_export(self.batch, group_map={"PS/CSC/25/0001": "Team Alpha", "PS/CSC/25/0002": "Group 2"})
        self.assertEqual([c.value for c in wb.active[1]][:3], ["Reg No", "Group", "Name"])
        buf = BytesIO(); wb.save(buf); buf.seek(0)
        columns, rows, errors, rejected = excel_utils.parse_result_file(buf, known_reg_numbers=set(self.regs), ca_total=40)
        self.assertFalse(rejected, errors)
        self.assertEqual(errors, [])
        self.assertEqual([name for name, _ in columns], ["Quiz", "Test"])
        self.assertEqual(rows[0]["scores"]["Quiz"], 7.0)


class GroupViewTests(TestCase):
    def setUp(self):
        self.lecturer = make_lecturer()
        self.course = Course.objects.create(code="CSC101", title="Intro", semester="S1", owner=self.lecturer)
        for i in range(1, 11):
            CourseRoster.objects.create(course=self.course, reg_number=f"PS/CSC/25/{i:04d}", name=f"Student {i}")
        self.url = reverse("course_groups", args=[self.course.id])
        self.client.force_login(self.lecturer)

    def _post(self, data):
        return self.client.post(self.url, data, follow=True)

    def _act(self, action):
        return self._post({"action": action})

    def _saved(self):
        return dict(GroupMembership.objects.values_list("reg_number", "group_number"))

    def test_random_by_group_size_creates_draft_only(self):
        self._post({"action": "generate_random", "random_input": "PS/CSC/25/0001-PS/CSC/25/0010", "group_size": 4})
        self.assertEqual(GroupSet.objects.count(), 0)
        self._act("save")
        self.assertEqual(GroupSet.objects.get().num_groups, 3)  # ceil(10 / 4)
        self.assertEqual(GroupMembership.objects.count(), 10)

    def test_manual_paste_keeps_names_and_membership(self):
        self._post({"action": "generate_manual", "manual_input": (
            "Team Alpha\nPS/CSC/25/0001\nPS/CSC/25/0002\n\nPS/CSC/25/0003\nPS/CSC/25/0004"
        )})
        self._act("save")
        names = {m.reg_number: m.group_name for m in GroupMembership.objects.all()}
        self.assertEqual(names["PS/CSC/25/0001"], "Team Alpha")
        self.assertEqual(names["PS/CSC/25/0003"], "Group 2")

    def test_student_in_two_manual_groups_is_rejected(self):
        response = self._post({"action": "generate_manual", "manual_input": "PS/CSC/25/0001\n\nPS/CSC/25/0001"})
        self.assertContains(response, "more than one group")
        self._act("save")
        self.assertEqual(GroupSet.objects.count(), 0)

    def test_saved_groups_do_not_reshuffle_on_revisit(self):
        self._post({"action": "generate_random", "random_input": "PS/CSC/25/0001-PS/CSC/25/0010", "group_size": 2})
        self._act("save")
        before = self._saved()
        self.client.get(self.url)
        self.assertEqual(self._saved(), before)

    def test_regenerate_is_preview_until_saved(self):
        self._post({"action": "generate_random", "random_input": "PS/CSC/25/0001-PS/CSC/25/0010", "group_size": 2})
        self._act("save")
        before = self._saved()
        self._act("regenerate")
        self.assertEqual(self._saved(), before)

    def test_manual_groups_cannot_be_regenerated(self):
        self._post({"action": "generate_manual", "manual_input": "PS/CSC/25/0001\nPS/CSC/25/0002"})
        self._act("save")
        response = self._act("regenerate")
        self.assertContains(response, "be regenerated")

    def test_export_has_group_name_and_members(self):
        self._post({"action": "generate_manual", "manual_input": "Team Alpha\nPS/CSC/25/0001\nPS/CSC/25/0002"})
        self._act("save")
        response = self.client.get(reverse("group_export", args=[self.course.id]))
        wb = openpyxl.load_workbook(BytesIO(b"".join(response.streaming_content)))
        rows = list(wb.active.iter_rows(values_only=True))
        self.assertEqual(rows[0], ("Group", "Reg No", "Name"))
        self.assertEqual({r[0] for r in rows[1:]}, {"Team Alpha"})

    def test_other_lecturer_is_blocked(self):
        self.client.force_login(make_lecturer("other@school.edu"))
        self.assertEqual(self.client.get(self.url).status_code, 403)


class GroupScoreFlowTests(TestCase):
    def setUp(self):
        self.lecturer = make_lecturer()
        self.course = Course.objects.create(code="CSC101", title="Intro", semester="S1", owner=self.lecturer, ca_total_weight=40)
        self.batch = UploadBatch.objects.create(
            course=self.course, uploaded_by=self.lecturer, original_filename="x.xlsx",
            assessment_columns=[["Quiz", 10]], is_active=True,
        )
        self.student_user = User.objects.create_user(
            email="s@school.edu", password="pw-12345", full_name="Ama", role=User.Role.STUDENT, is_active=True
        )
        StudentProfile.objects.create(user=self.student_user, reg_number="PS/CSC/25/0001")
        for reg in ["PS/CSC/25/0001", "PS/CSC/25/0002"]:
            CourseRoster.objects.create(course=self.course, reg_number=reg, name=reg[-1])
            Result.objects.create(
                batch=self.batch, course=self.course, reg_number=reg, name=reg[-1],
                scores={"Quiz": 5.0}, raw_total_score=5, raw_max_total=10, total_score=20, max_total=40,
            )
        self.client.force_login(self.lecturer)
        groups_url = reverse("course_groups", args=[self.course.id])
        self.client.post(groups_url, {"action": "generate_manual", "manual_input": "Team Alpha\nPS/CSC/25/0001\nPS/CSC/25/0002"})
        self.client.post(groups_url, {"action": "save"})
        self.score_url = reverse("group_scores_save", args=[self.course.id, self.batch.id])

    def test_upload_page_shows_group_score_column_with_maximum(self):
        self.client.post(self.score_url, {"group_max": "20", "score_1": "18"})
        page = self.client.get(reverse("batch_detail", args=[self.course.id, self.batch.id]))
        self.assertContains(page, "Group score")
        self.assertContains(page, "/20")

    def test_students_see_only_the_total(self):
        self.client.post(self.score_url, {"group_max": "20", "score_1": "18"})
        self.client.force_login(self.student_user)
        result = Result.objects.get(reg_number="PS/CSC/25/0001")
        detail = self.client.get(reverse("my_result_detail", args=[result.id]))
        self.assertNotContains(detail, "group score")
        self.assertContains(detail, "Team Alpha")

    def test_changing_groups_clears_scores(self):
        self.client.post(self.score_url, {"group_max": "20", "score_1": "18"})
        groups_url = reverse("course_groups", args=[self.course.id])
        self.client.post(groups_url, {"action": "generate_manual", "manual_input": "Team Beta\nPS/CSC/25/0001"})
        self.client.post(groups_url, {"action": "save"})
        self.assertFalse(GroupScore.objects.exists())


class PageSmokeTests(TestCase):
    def setUp(self):
        self.lecturer = make_lecturer()
        self.course = Course.objects.create(code="CSC101", title="Intro", semester="S1", owner=self.lecturer, ca_total_weight=40)
        self.batch = UploadBatch.objects.create(
            course=self.course, uploaded_by=self.lecturer, original_filename="x.xlsx",
            assessment_columns=[["Quiz", "10"]], is_active=True,
        )
        self.student = User.objects.create_user(
            email="s@school.edu", password="pw-12345", full_name="Ama", role=User.Role.STUDENT, is_active=True
        )
        StudentProfile.objects.create(user=self.student, reg_number="PS/CSC/25/0001")
        CourseRoster.objects.create(course=self.course, reg_number="PS/CSC/25/0001", name="Ama")
        self.result = Result.objects.create(
            batch=self.batch, course=self.course, reg_number="PS/CSC/25/0001", name="Ama",
            scores={"Quiz": 5.0}, raw_total_score=5, raw_max_total=10, total_score=20, max_total=40,
        )
        GroupSet.objects.create(course=self.course, mode="manual", num_groups=1, saved_by=self.lecturer)
        GroupMembership.objects.create(
            group_set=GroupSet.objects.get(course=self.course), reg_number="PS/CSC/25/0001",
            group_number=1, group_label="Team Alpha",
        )
        GroupScore.objects.create(batch=self.batch, group_name="Team Alpha", score=18, max_score=20)

    def test_lecturer_roster_and_group_index_render(self):
        self.client.force_login(self.lecturer)
        roster = self.client.get(reverse("roster_list", args=[self.course.id]))
        self.assertEqual(roster.status_code, 200)
        self.assertContains(roster, "Team Alpha")
        self.assertEqual(self.client.get(reverse("group_management")).status_code, 200)

    def test_student_pages_show_group(self):
        self.client.force_login(self.student)
        listing = self.client.get(reverse("my_results"))
        self.assertContains(listing, "Team Alpha")
        all_results = self.client.get(reverse("all_my_results"))
        self.assertEqual(all_results.status_code, 200)
        self.assertContains(all_results, "Team Alpha")


class GroupTotalTests(TestCase):
    """Quiz 1 /10, Quiz 2 /50, group score /20. CA out of 40."""

    def setUp(self):
        self.lecturer = make_lecturer()
        self.course = Course.objects.create(
            code="CSC101", title="Intro", semester="S1", owner=self.lecturer, ca_total_weight=40
        )
        self.batch = UploadBatch.objects.create(
            course=self.course, uploaded_by=self.lecturer, original_filename="x.xlsx",
            assessment_columns=[["Quiz 1", 10], ["Quiz 2", 50]], is_active=True,
        )
        CourseRoster.objects.create(course=self.course, reg_number="PS/CSC/25/0001", name="A")
        self.result = Result.objects.create(
            batch=self.batch, course=self.course, reg_number="PS/CSC/25/0001", name="A",
            scores={"Quiz 1": 8, "Quiz 2": 34}, raw_total_score=42, raw_max_total=60,
            total_score=28, max_total=40,
        )
        self.client.force_login(self.lecturer)
        groups_url = reverse("course_groups", args=[self.course.id])
        self.client.post(groups_url, {"action": "generate_manual", "manual_input": "Team Alpha\nPS/CSC/25/0001"})
        self.client.post(groups_url, {"action": "save"})
        self.score_url = reverse("group_scores_save", args=[self.course.id, self.batch.id])

    def test_group_score_is_one_more_assessment(self):
        # (8 + 34 + 18) / (10 + 50 + 20) * 40 = 30
        self.client.post(self.score_url, {"group_max": "20", "score_1": "18"})
        self.result.refresh_from_db()
        self.assertEqual(float(self.result.total_score), 30.0)
        self.assertEqual(float(self.result.max_total), 40.0)

    def test_without_group_score_total_is_unchanged(self):
        self.client.post(self.score_url, {"group_max": "", "score_1": ""})
        self.result.refresh_from_db()
        self.assertEqual(float(self.result.total_score), 28.0)  # 42 / 60 * 40

    def test_group_not_yet_scored_counts_as_zero(self):
        self.client.post(self.score_url, {"group_max": "20", "score_1": ""})
        self.result.refresh_from_db()
        self.assertEqual(float(self.result.total_score), 21.0)

    def test_manual_edit_includes_group_score(self):
        self.client.post(self.score_url, {"group_max": "20", "score_1": "18"})
        edit_url = reverse("result_edit", args=[self.course.id, self.batch.id, self.result.id])
        self.client.post(edit_url, {"score_0": "10", "score_1": "50"})
        self.result.refresh_from_db()
        # (10 + 50 + 18) / (60 + 20) * 40 = 39.0
        self.assertEqual(float(self.result.total_score), 39.0)

    def test_changing_groups_removes_group_score_from_total(self):
        self.client.post(self.score_url, {"group_max": "20", "score_1": "18"})
        groups_url = reverse("course_groups", args=[self.course.id])
        self.client.post(groups_url, {"action": "generate_manual", "manual_input": "Team Beta\nPS/CSC/25/0001"})
        self.client.post(groups_url, {"action": "save"})
        self.result.refresh_from_db()
        self.assertEqual(float(self.result.total_score), 21.0)  # score cleared, maximum still set: counts as 0


class GroupScorePageLinkTests(TestCase):
    def setUp(self):
        self.lecturer = make_lecturer()
        self.course = Course.objects.create(code="CSC101", title="Intro", semester="S1", owner=self.lecturer)
        self.batch = UploadBatch.objects.create(
            course=self.course, uploaded_by=self.lecturer, original_filename="x.xlsx",
            assessment_columns=[["Quiz", 10]], is_active=True,
        )
        CourseRoster.objects.create(course=self.course, reg_number="PS/CSC/25/0001", name="A")
        self.client.force_login(self.lecturer)
        groups_url = reverse("course_groups", args=[self.course.id])
        self.client.post(groups_url, {"action": "generate_manual", "manual_input": "Team Alpha\nPS/CSC/25/0001"})
        self.client.post(groups_url, {"action": "save"})
        self.page_url = reverse("group_scores_page", args=[self.course.id, self.batch.id])

    def test_upload_page_has_add_group_score_button(self):
        page = self.client.get(reverse("batch_detail", args=[self.course.id, self.batch.id]))
        self.assertContains(page, "Add group score")
        self.assertContains(page, self.page_url)
        self.assertNotContains(page, "Save group scores")

    def test_group_scores_page_lists_groups(self):
        page = self.client.get(self.page_url)
        self.assertContains(page, "Group scores for this upload")
        self.assertContains(page, "Team Alpha")

    def test_saving_returns_to_group_scores_page(self):
        response = self.client.post(
            reverse("group_scores_save", args=[self.course.id, self.batch.id]),
            {"group_max": "20", "score_1": "18"},
        )
        self.assertRedirects(response, self.page_url)



class PartialGroupScoreTests(TestCase):
    """Students without a group, or whose group has no score yet, get a normal CA."""

    def setUp(self):
        self.lecturer = make_lecturer()
        self.course = Course.objects.create(code="CSC101", title="Intro", semester="S1", owner=self.lecturer, ca_total_weight=40)
        self.batch = UploadBatch.objects.create(
            course=self.course, uploaded_by=self.lecturer, original_filename="x.xlsx",
            assessment_columns=[["Quiz 1", 10], ["Quiz 2", 50]], is_active=True,
        )
        for reg in ["PS/CSC/25/0001", "PS/CSC/25/0002"]:
            CourseRoster.objects.create(course=self.course, reg_number=reg, name=reg[-1])
            Result.objects.create(
                batch=self.batch, course=self.course, reg_number=reg, name=reg[-1],
                scores={"Quiz 1": 8, "Quiz 2": 34}, raw_total_score=42, raw_max_total=60,
                total_score=28, max_total=40,
            )
        self.client.force_login(self.lecturer)
        groups_url = reverse("course_groups", args=[self.course.id])
        # only student 0001 is in a group; 0002 is in no group
        self.client.post(groups_url, {"action": "generate_manual", "manual_input": "Team Alpha\nPS/CSC/25/0001"})
        self.client.post(groups_url, {"action": "save"})
        self.score_url = reverse("group_scores_save", args=[self.course.id, self.batch.id])

    def test_student_outside_any_group_scores_zero_for_group(self):
        self.client.post(self.score_url, {"group_max": "20", "score_1": "18"})
        outsider = Result.objects.get(reg_number="PS/CSC/25/0002")
        self.assertEqual(float(outsider.total_score), 21.0)  # (8+34+0)/(60+20)*40

    def test_group_without_score_scores_zero_for_group(self):
        self.client.post(self.score_url, {"group_max": "20", "score_1": ""})
        member = Result.objects.get(reg_number="PS/CSC/25/0001")
        self.assertEqual(float(member.total_score), 21.0)

    def test_save_is_accepted_with_missing_scores(self):
        response = self.client.post(self.score_url, {"group_max": "20", "score_1": ""})
        self.assertEqual(response.status_code, 302)


class StudentGroupScoreBreakdownTests(TestCase):
    def setUp(self):
        self.lecturer = make_lecturer()
        self.course = Course.objects.create(code="CSC101", title="Intro", semester="S1", owner=self.lecturer, ca_total_weight=40)
        self.batch = UploadBatch.objects.create(
            course=self.course, uploaded_by=self.lecturer, original_filename="x.xlsx",
            assessment_columns=[["Quiz 1", 10], ["Quiz 2", 50]], is_active=True,
        )
        self.student_user = User.objects.create_user(
            email="s@school.edu", password="pw-12345", full_name="Ama", role=User.Role.STUDENT, is_active=True
        )
        StudentProfile.objects.create(user=self.student_user, reg_number="PS/CSC/25/0001")
        CourseRoster.objects.create(course=self.course, reg_number="PS/CSC/25/0001", name="Ama")
        self.result = Result.objects.create(
            batch=self.batch, course=self.course, reg_number="PS/CSC/25/0001", name="Ama",
            scores={"Quiz 1": 8, "Quiz 2": 34}, raw_total_score=42, raw_max_total=60,
            total_score=30, max_total=40,
        )
        self.client.force_login(self.lecturer)
        groups_url = reverse("course_groups", args=[self.course.id])
        self.client.post(groups_url, {"action": "generate_manual", "manual_input": "Team Alpha\nPS/CSC/25/0001"})
        self.client.post(groups_url, {"action": "save"})
        self.client.post(reverse("group_scores_save", args=[self.course.id, self.batch.id]),
                         {"group_max": "20", "score_1": "18"})

    def test_student_sees_group_score_column_in_breakdown(self):
        self.client.force_login(self.student_user)
        page = self.client.get(reverse("my_result_detail", args=[self.result.id]))
        self.assertContains(page, "Group score")
        self.assertContains(page, "/20")
        self.assertContains(page, "<td>18</td>")

    def test_raw_marks_include_group_score(self):
        self.client.force_login(self.student_user)
        page = self.client.get(reverse("my_result_detail", args=[self.result.id]))
        # raw (8 + 34 + 18) out of (10 + 50 + 20)
        self.assertContains(page, "60.00")
        self.assertContains(page, "80.00")



class StudentDashboardTests(TestCase):
    def setUp(self):
        lecturer = make_lecturer()
        course = Course.objects.create(code="CSC101", title="Intro", semester="S1", owner=lecturer, ca_total_weight=40)
        batch = UploadBatch.objects.create(
            course=course, uploaded_by=lecturer, original_filename="x.xlsx",
            assessment_columns=[["Quiz", 10]], is_active=True,
        )
        self.student = User.objects.create_user(
            email="s@school.edu", password="pw-12345", full_name="Ama", role=User.Role.STUDENT, is_active=True
        )
        StudentProfile.objects.create(user=self.student, reg_number="PS/CSC/25/0001")
        self.result = Result.objects.create(
            batch=batch, course=course, reg_number="PS/CSC/25/0001", name="Ama",
            scores={"Quiz": 8}, raw_total_score=8, raw_max_total=10, total_score=32, max_total=40,
        )
        self.client.force_login(self.student)

    def test_dashboard_has_single_results_section(self):
        page = self.client.get(reverse("student_dashboard"))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Quick actions")
        self.assertNotContains(page, "Recent results")
        self.assertContains(page, "Your results")
        self.assertContains(page, reverse("my_result_detail", args=[self.result.id]))
        self.assertContains(page, reverse("thread_detail", args=[self.result.id]))
