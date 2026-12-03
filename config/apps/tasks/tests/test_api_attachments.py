import os

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from apps.audits.models import AuditLog
from apps.tasks.models import Attachment

from .base import PDF_BYTES, AttachmentAPITestCase, image_bytes


class UploadTests(AttachmentAPITestCase):
    def test_upload_an_image(self):
        response = self.upload(self.t_member, "My Photo.PNG", image_bytes("PNG", size=(640, 480)))

        self.assertEqual(response.status_code, 201, response.content)
        body = response.data
        self.assertEqual(body["name"], "My Photo.PNG")
        self.assertEqual(body["kind"], "image")
        self.assertEqual(body["content_type"], "image/png")
        self.assertEqual(body["task"], self.task.pk)
        self.assertEqual(body["uploaded_by"]["email"], self.t_member.email)
        self.assertNotIn("file", body)  # the stored path is never exposed
        self.assertTrue(body["download_url"].endswith(self.download_url(body["id"])))

        # Celery (eager) has processed it after the commit
        attachment = Attachment.objects.get(pk=body["id"])
        self.assertEqual(attachment.status, Attachment.Status.READY)
        self.assertEqual((attachment.width, attachment.height), (640, 480))
        self.assertEqual(attachment.organization_id, self.org.pk)
        self.assertEqual(attachment.size, len(image_bytes("PNG", size=(640, 480))))

    def test_response_is_sent_before_the_processing(self):
        # without running the on_commit callbacks the file is stored but still pending
        self.act_as(self.t_member)
        response = self.client.post(
            self.attachments_url(self.task.pk),
            {"file": SimpleUploadedFile("a.png", image_bytes())},
            format="multipart",
            HTTP_X_ORGANIZATION=str(self.org.pk),
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["status"], "pending")
        self.assertIsNone(response.data["thumbnail_url"])

    def test_stored_path_is_random_and_inside_the_tenant_folder(self):
        attachment = self.make_attachment("secret plan.pdf", content=PDF_BYTES)
        self.assertTrue(
            attachment.file.name.startswith(f"attachments/org_{self.org.pk}/task_{self.task.pk}/")
        )
        self.assertNotIn("secret", attachment.file.name)
        self.assertTrue(attachment.file.name.endswith(".pdf"))
        self.assertTrue(attachment.file.storage.exists(attachment.file.name))

    def test_same_name_twice_makes_two_files(self):
        first = self.make_attachment("a.png")
        second = self.make_attachment("a.png")
        self.assertNotEqual(first.file.name, second.file.name)

    def test_a_thumbnail_is_available_for_images(self):
        attachment = self.make_attachment("a.png")
        self.act_as(self.t_member)
        body = self.call("get", self.attachment_url(attachment.pk), self.org).data
        self.assertTrue(body["thumbnail_url"].endswith("?thumbnail=1"))

    def test_invalid_files_are_rejected_with_400(self):
        cases = (
            ("run.exe", b"MZ", "not allowed"),
            ("page.html", b"<script>alert(1)</script>", "not allowed"),
            ("fake.png", b"not an image", "does not match"),
            ("empty.txt", b"", "empty"),
            ("shell.php.png", image_bytes(), "forbidden"),
        )
        for name, content, message in cases:
            response = self.upload(self.t_member, name, content)
            self.assertEqual(response.status_code, 400, name)
            self.assertIn(message, " ".join(response.data["file"]).lower(), name)
        self.assertEqual(Attachment.objects.count(), 0)

    @override_settings(ATTACHMENT_MAX_SIZE=100)
    def test_big_file_is_rejected(self):
        response = self.upload(self.t_member, "big.txt", b"x" * 101)
        self.assertEqual(response.status_code, 400)
        self.assertIn("too big", response.data["file"][0].lower())

    def test_the_file_field_is_required(self):
        self.act_as(self.t_member)
        response = self.client.post(
            self.attachments_url(self.task.pk), {}, format="multipart", HTTP_X_ORGANIZATION=str(self.org.pk)
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("file", response.data)

    @override_settings(ATTACHMENT_MAX_PER_TASK=2)
    def test_limit_per_task(self):
        self.make_attachment("1.png")
        self.make_attachment("2.png")
        response = self.upload(self.t_member, "3.png")
        self.assertEqual(response.status_code, 400)
        self.assertIn("at most 2", response.data["file"][0])
        # another task has its own limit
        other = self.make_task("Other")
        self.assertEqual(self.upload(self.t_member, "3.png", task=other).status_code, 201)

    def test_json_body_is_not_accepted(self):
        self.act_as(self.t_member)
        response = self.call("post", self.attachments_url(self.task.pk), self.org, {"file": "x"})
        self.assertEqual(response.status_code, 415)


class ListAndRetrieveTests(AttachmentAPITestCase):
    def setUp(self):
        super().setUp()
        self.image = self.make_attachment("logo.png")
        self.pdf = self.make_attachment("spec.pdf", content=PDF_BYTES)
        self.other_task = self.make_task("Other")
        self.make_attachment("elsewhere.png", task=self.other_task)

    def list(self, query="", user=None):
        self.act_as(user or self.t_viewer)
        return self.call("get", self.attachments_url(self.task.pk) + query, self.org)

    def test_list_has_only_the_attachments_of_the_task(self):
        response = self.list()
        self.assertEqual(response.status_code, 200)
        self.assertEqual([a["name"] for a in response.data], ["logo.png", "spec.pdf"])

    def test_filters_search_ordering_and_pagination(self):
        self.assertEqual([a["name"] for a in self.list("?kind=image").data], ["logo.png"])
        self.assertEqual([a["name"] for a in self.list("?kind=file").data], ["spec.pdf"])
        self.assertEqual([a["name"] for a in self.list("?status=ready").data], ["logo.png", "spec.pdf"])
        self.assertEqual([a["name"] for a in self.list("?q=spec").data], ["spec.pdf"])
        self.assertEqual(self.list("?kind=video").status_code, 400)
        self.assertEqual(self.list("?ordering=-size").data[0]["name"], "logo.png")
        page = self.list("?limit=1").data
        self.assertEqual((page["count"], len(page["results"])), (2, 1))

    def count_list_queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.list().status_code, 200)
        return len(queries)

    def test_listing_does_not_query_per_attachment(self):
        few = self.count_list_queries()
        for i in range(5):
            self.make_attachment(f"extra{i}.png")
        self.assertEqual(self.count_list_queries(), few)

    def test_retrieve(self):
        self.act_as(self.t_viewer)
        response = self.call("get", self.attachment_url(self.pdf.pk), self.org)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["name"], "spec.pdf")
        self.assertEqual(response.data["status"], "ready")
        self.assertEqual(len(response.data["checksum"]), 64)

    def test_unknown_attachment_and_unknown_task(self):
        self.act_as(self.t_viewer)
        self.assertEqual(self.call("get", self.attachment_url(999999), self.org).status_code, 404)
        self.assertEqual(self.call("get", self.attachments_url(999999), self.org).status_code, 404)

    def test_put_and_patch_are_not_allowed(self):
        self.act_as(self.t_owner)
        for method in ("put", "patch"):
            response = self.call(method, self.attachment_url(self.pdf.pk), self.org, {})
            self.assertEqual(response.status_code, 405, method)


class DownloadTests(AttachmentAPITestCase):
    def test_download_sends_the_bytes_as_an_attachment(self):
        attachment = self.make_attachment("گزارش.pdf", content=PDF_BYTES)
        self.act_as(self.t_viewer)
        response = self.call("get", self.download_url(attachment.pk), self.org)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), PDF_BYTES)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response["Content-Disposition"].startswith("attachment"))
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

    def test_thumbnail_is_shown_inline(self):
        attachment = self.make_attachment("a.png")
        self.act_as(self.t_viewer)
        response = self.call("get", self.download_url(attachment.pk) + "?thumbnail=1", self.org)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/webp")
        self.assertTrue(response["Content-Disposition"].startswith("inline"))

    def test_thumbnail_of_a_pdf_falls_back_to_the_file(self):
        attachment = self.make_attachment("a.pdf", content=PDF_BYTES)
        self.act_as(self.t_viewer)
        response = self.call("get", self.download_url(attachment.pk) + "?thumbnail=1", self.org)
        self.assertEqual(response["Content-Type"], "application/pdf")

    def test_failed_and_missing_files_are_404(self):
        attachment = self.make_attachment("a.pdf", content=PDF_BYTES)
        self.act_as(self.t_viewer)
        attachment.file.storage.delete(attachment.file.name)
        self.assertEqual(self.call("get", self.download_url(attachment.pk), self.org).status_code, 404)
        Attachment.objects.filter(pk=attachment.pk).update(status=Attachment.Status.FAILED)
        self.assertEqual(self.call("get", self.download_url(attachment.pk), self.org).status_code, 404)

    @override_settings(USE_S3=True)
    def test_s3_download_redirects_to_a_signed_url(self):
        from unittest import mock

        attachment = self.make_attachment("report.pdf", content=PDF_BYTES)
        self.act_as(self.t_viewer)
        with mock.patch(
            "django.core.files.storage.FileSystemStorage.url", return_value="https://s3.example/signed"
        ) as url:
            response = self.call("get", self.download_url(attachment.pk), self.org)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "https://s3.example/signed")
        parameters = url.call_args.kwargs["parameters"]
        self.assertEqual(parameters["ResponseContentType"], "application/pdf")
        self.assertIn("attachment", parameters["ResponseContentDisposition"])
        self.assertIn("report.pdf", parameters["ResponseContentDisposition"])


class PermissionTests(AttachmentAPITestCase):
    def setUp(self):
        super().setUp()
        self.attachment = self.make_attachment("a.png", user=self.t_member)

    def status(self, user, method, url):
        self.act_as(user)
        return self.call(method, url, self.org).status_code

    def test_everybody_in_the_team_can_read(self):
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.org_owner, self.org_admin):
            for url in (
                self.attachments_url(self.task.pk),
                self.attachment_url(self.attachment.pk),
                self.download_url(self.attachment.pk),
            ):
                self.assertEqual(self.status(user, "get", url), 200, (user.email, url))

    def test_upload_matrix(self):
        allowed = {
            self.t_owner: 201, self.t_admin: 201, self.t_member: 201,
            self.org_owner: 201, self.org_admin: 201, self.t_viewer: 403,
        }  # fmt: skip
        for user, expected in allowed.items():
            self.assertEqual(self.upload(user, "x.png").status_code, expected, user.email)

    def test_member_of_the_company_in_no_team_sees_nothing(self):
        # the task of a team one does not belong to does not exist for that person: 404
        for url in (
            self.attachments_url(self.task.pk),
            self.attachment_url(self.attachment.pk),
            self.download_url(self.attachment.pk),
        ):
            self.assertEqual(self.status(self.plain, "get", url), 404, url)
        self.assertEqual(self.status(self.plain, "delete", self.attachment_url(self.attachment.pk)), 404)
        self.assertEqual(self.upload(self.plain, "x.png").status_code, 404)

    def test_outsider_is_refused_by_the_tenant_check(self):
        for url in (
            self.attachments_url(self.task.pk),
            self.attachment_url(self.attachment.pk),
            self.download_url(self.attachment.pk),
        ):
            self.assertEqual(self.status(self.outsider, "get", url), 403, url)
        self.assertEqual(self.upload(self.outsider, "x.png").status_code, 403)

    def test_anonymous_user_gets_401(self):
        for url in (self.attachment_url(self.attachment.pk), self.download_url(self.attachment.pk)):
            self.assertEqual(self.status(None, "get", url), 401, url)
        self.assertEqual(self.upload(None, "x.png").status_code, 401)

    def test_delete_matrix(self):
        # the member who uploaded the file may delete it, another member may not
        other_member_file = self.make_attachment("b.png", user=self.t_admin)
        self.assertEqual(self.status(self.t_member, "delete", self.attachment_url(other_member_file.pk)), 403)
        self.assertEqual(self.status(self.t_viewer, "delete", self.attachment_url(self.attachment.pk)), 403)
        self.assertEqual(self.status(self.t_member, "delete", self.attachment_url(self.attachment.pk)), 204)
        self.assertEqual(self.status(self.t_admin, "delete", self.attachment_url(other_member_file.pk)), 204)

    def test_owners_and_admins_delete_any_file(self):
        for user in (self.t_owner, self.t_admin, self.org_owner, self.org_admin):
            attachment = self.make_attachment("c.png", user=self.t_member)
            self.assertEqual(self.status(user, "delete", self.attachment_url(attachment.pk)), 204, user.email)


class DeleteTests(AttachmentAPITestCase):
    def test_delete_removes_the_row_and_the_stored_files(self):
        attachment = self.make_attachment("a.png")
        storage, names = attachment.file.storage, [attachment.file.name, attachment.thumbnail.name]
        self.assertTrue(all(storage.exists(name) for name in names))

        self.act_as(self.t_member)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.call("delete", self.attachment_url(attachment.pk), self.org)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Attachment.objects.filter(pk=attachment.pk).exists())
        self.assertFalse(any(storage.exists(name) for name in names))

    def test_deleting_the_task_removes_its_files(self):
        attachment = self.make_attachment("a.pdf", content=PDF_BYTES)
        storage, name = attachment.file.storage, attachment.file.name
        with self.captureOnCommitCallbacks(execute=True):
            self.task.delete()
        self.assertFalse(Attachment.objects.exists())
        self.assertFalse(storage.exists(name))

    def test_files_stay_if_the_transaction_is_not_committed(self):
        attachment = self.make_attachment("a.pdf", content=PDF_BYTES)
        storage, name = attachment.file.storage, attachment.file.name
        with self.captureOnCommitCallbacks(execute=False):
            attachment.delete()
        self.assertTrue(storage.exists(name))

    def test_a_storage_error_does_not_break_the_delete(self):
        from unittest import mock

        attachment = self.make_attachment("a.pdf", content=PDF_BYTES)
        with mock.patch(
            "django.core.files.storage.FileSystemStorage.delete", side_effect=OSError("down")
        ):
            with self.captureOnCommitCallbacks(execute=True):
                attachment.delete()
        self.assertFalse(Attachment.objects.exists())


class TenantIsolationTests(AttachmentAPITestCase):
    def setUp(self):
        super().setUp()
        self.mine = self.make_attachment("mine.png")
        self.make_other_company()

    def test_the_other_company_has_a_separate_folder(self):
        self.assertIn(f"org_{self.org_b.pk}/", self.attachment_b.file.name)
        self.assertNotEqual(
            os.path.dirname(self.mine.file.name), os.path.dirname(self.attachment_b.file.name)
        )

    def test_nothing_of_another_tenant_is_visible_with_my_header(self):
        self.act_as(self.org_owner)
        for url in (
            self.attachments_url(self.task_b.pk),
            self.attachment_url(self.attachment_b.pk),
            self.download_url(self.attachment_b.pk),
        ):
            self.assertEqual(self.call("get", url, self.org).status_code, 404, url)
        self.assertEqual(self.call("delete", self.attachment_url(self.attachment_b.pk), self.org).status_code, 404)
        self.assertEqual(self.upload(self.org_owner, "x.png", task=self.task_b).status_code, 404)
        self.assertTrue(Attachment.objects.filter(pk=self.attachment_b.pk).exists())

    def test_a_user_of_one_company_cannot_use_the_header_of_the_other(self):
        self.act_as(self.b_owner)
        response = self.call("get", self.attachment_url(self.attachment_b.pk), self.org)
        self.assertEqual(response.status_code, 403)

    def test_own_tenant_still_works(self):
        self.act_as(self.b_owner)
        response = self.call("get", self.attachment_url(self.attachment_b.pk), self.org_b)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["name"], "secret.png")


class AuditTests(AttachmentAPITestCase):
    def test_upload_and_delete_are_in_the_history_of_the_task(self):
        attachment = self.make_attachment("a.png", user=self.t_member)
        self.act_as(self.t_member)
        self.call("delete", self.attachment_url(attachment.pk), self.org)

        entries = AuditLog.objects.filter(related_task_id=self.task.pk, content_type__model="attachment")
        self.assertEqual(
            list(entries.order_by("id").values_list("action", "object_repr")),
            [("created", "a.png"), ("deleted", "a.png")],
        )
        self.assertEqual(entries.first().actor_id, self.t_member.pk)

        self.act_as(self.t_viewer)
        history = self.call("get", reverse_activity(self.task.pk), self.org)
        self.assertEqual(history.status_code, 200)
        self.assertIn("attachment", {item["model"] for item in history.data})


def reverse_activity(task_id):
    from django.urls import reverse

    return reverse("audits:task-activity", args=[task_id])
