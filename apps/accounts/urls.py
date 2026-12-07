from django.urls import path

from .views import RoleAwarePasswordResetConfirmView
from django.contrib.auth import views as auth_views

from . import views

# Note: student_login, student_register, lecturer_login, and
# lecturer_register are deliberately NOT here — they're registered
# directly in config/urls.py so they can live at root ("/", "/register/")
# and under the "/lams/lecturer/" prefix respectively, instead of both
# being nested under "/accounts/".
urlpatterns = [
    # Password reset is shared by students, lecturers, and administrators.
    path(
        "password-reset/",
        auth_views.PasswordResetView.as_view(
            template_name="registration/password_reset_form.html",
            email_template_name="registration/emails/password_reset_email.txt",
            subject_template_name="registration/emails/password_reset_subject.txt",
        ),
        name="password_reset",
    ),
    path(
        "password-reset/done/",
        auth_views.PasswordResetDoneView.as_view(
            template_name="registration/password_reset_done.html"
        ),
        name="password_reset_done",
    ),
    path(
        "reset/<uidb64>/<token>/",
        RoleAwarePasswordResetConfirmView.as_view(
            template_name="registration/password_reset_confirm.html",
            success_url="/accounts/reset/complete/",
        ),
        name="password_reset_confirm",
    ),
    path(
        "reset/complete/",
        auth_views.PasswordResetCompleteView.as_view(
            template_name="registration/password_reset_complete.html"
        ),
        name="password_reset_complete",
    ),
    path("register/check-email/", views.check_email, name="check_email"),
    path(
        "activate/lecturer/<uidb64>/<token>/",
        views.activate_lecturer,
        name="activate_lecturer",
    ),
    path(
        "activate/student/<uidb64>/<token>/",
        views.student_set_password,
        name="student_set_password",
    ),
    path("logout/", views.logout_view, name="logout"),
    path("dashboard/", views.dashboard_redirect, name="dashboard"),
    path("dashboard/student/", views.student_dashboard, name="student_dashboard"),
    path("dashboard/lecturer/", views.lecturer_dashboard, name="lecturer_dashboard"),
    path("session-keepalive/", views.session_keepalive, name="session_keepalive"),

    path("admin-panel/", views.admin_user_list, name="admin_user_list"),
    path("admin-panel/<int:user_id>/edit/", views.admin_user_edit, name="admin_user_edit"),
    path("admin-panel/<int:user_id>/delete/", views.admin_user_delete, name="admin_user_delete"),

    path("admin-panel/courses/<int:course_id>/students/", views.admin_course_students, name="admin_course_students"),
]