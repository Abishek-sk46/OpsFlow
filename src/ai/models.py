from django.db import models
from django.utils import timezone


class Request(models.Model):
    request_id = models.CharField(max_length=100, unique=True)
    user_id = models.CharField(max_length=100, null=True, blank=True)
    idempotency_key = models.CharField(
        max_length=128, null=True, blank=True, db_index=True
    )

    input_text = models.TextField()

    # pending → queued → processing → completed / failed
    status = models.CharField(max_length=20, default="pending")

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user_id", "idempotency_key"],
                condition=models.Q(idempotency_key__isnull=False),
                name="unique_user_idempotency_key",
            ),
        ]
        indexes = [
            models.Index(fields=["user_id", "created_at"]),
            models.Index(fields=["status"]),
        ]

    def __str__(self):
        return self.request_id


class Response(models.Model):
    request = models.OneToOneField(
        Request, on_delete=models.CASCADE, related_name="response"
    )

    # store structured output (better than plain text)
    output_data = models.JSONField(null=True, blank=True)

    status = models.CharField(max_length=20)  # success / failure

    # structured error (aligned with ErrorContract)
    error_code = models.CharField(max_length=100, null=True, blank=True)
    error_message = models.TextField(null=True, blank=True)

    metadata = models.JSONField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)


class ToolExecution(models.Model):
    request = models.ForeignKey(
        Request, on_delete=models.CASCADE, related_name="tool_executions"
    )

    tool_name = models.CharField(max_length=100)

    input_data = models.JSONField()
    output_data = models.JSONField(null=True, blank=True)

    status = models.CharField(max_length=20)  # success / failure

    # structured error
    error_code = models.CharField(max_length=100, null=True, blank=True)
    error_message = models.TextField(null=True, blank=True)

    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)