from dataclasses import asdict

from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from rest_framework import status
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from ai.api.serializers import AgentQuerySerializer
from ai.core.contracts import RequestContract
from ai.core.error_codes import VALIDATION_ERROR
from ai.core.logger import log_event
from ai.core.tracing import TraceContext, generate_request_id
from ai.supervisor.main import run_supervisor
from ai.models import Request  # ✅ NEW IMPORT

class AgentQueryAPIView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "agent_query"

    def post(self, request):
        request_id = generate_request_id()
        trace = TraceContext(request_id=request_id)

        log_event(
            event="request_received",
            layer="api",
            request_id=request_id,
        )
        trace.add_step(layer="api", event="request_received")

        serializer = AgentQuerySerializer(data=request.data)

        if not serializer.is_valid():
            log_event(
                event="validation_failed",
                layer="api",
                request_id=request_id,
                errors=serializer.errors,
            )
            trace.add_step(
                layer="api",
                event="validation_failed",
                errors=serializer.errors,
            )

            return Response(
                {
                    "status": "failure",
                    "selected_agent": None,
                    "result": None,
                    "error": {
                        "code": VALIDATION_ERROR,
                        "message": "Invalid request body",
                        "details": serializer.errors,
                    },
                    "meta": trace.to_dict(),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        validated_data = serializer.validated_data
        raw_idempotency_key = request.headers.get("Idempotency-Key")
        idempotency_key = (
            raw_idempotency_key.strip() if raw_idempotency_key is not None else None
        ) or None

        if idempotency_key and len(idempotency_key) > 128:
            log_event(
                event="validation_failed",
                layer="api",
                request_id=request_id,
                error="Idempotency-Key exceeds 128 characters",
            )
            trace.add_step(
                layer="api",
                event="validation_failed",
                error="Idempotency-Key exceeds 128 characters",
            )
            return Response(
                {
                    "status": "failure",
                    "selected_agent": None,
                    "result": None,
                    "error": {
                        "code": VALIDATION_ERROR,
                        "message": "Idempotency-Key header must be 128 characters or fewer",
                        "details": {"idempotency_key": ["Ensure this value has at most 128 characters."]},
                    },
                    "meta": trace.to_dict(),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        user_id = request.user.id
        db_user_id = str(request.user.id)

        try:
            with transaction.atomic():
                db_request = Request.objects.create(
                    request_id=request_id,
                    user_id=db_user_id,
                    idempotency_key=idempotency_key,
                    input_text=validated_data["message"],
                    status="pending",
                )
        except IntegrityError:
            if not idempotency_key:
                raise

            existing = Request.objects.select_related("response").get(
                user_id=db_user_id,
                idempotency_key=idempotency_key,
            )
            try:
                existing_response = existing.response
            except ObjectDoesNotExist:
                existing_response = None

            log_event(
                event="idempotent_replay",
                layer="api",
                request_id=existing.request_id,
                idempotency_key=idempotency_key,
                status=existing.status,
            )

            replay_headers = {"X-Idempotent-Replay": "true"}

            if existing.status in {"queued", "processing", "pending"}:
                return Response(
                    {
                        "status": "accepted",
                        "selected_agent": None,
                        "result": {
                            "request_id": existing.request_id,
                            "status": existing.status,
                            "message": "Request is being processed asynchronously",
                        },
                        "error": None,
                        "meta": (
                            existing_response.metadata
                            if existing_response and existing_response.metadata
                            else {"async": True, "request_id": existing.request_id}
                        ),
                    },
                    status=status.HTTP_202_ACCEPTED,
                    headers=replay_headers,
                )

            if existing.status == "failed":
                return Response(
                    {
                        "status": "failure",
                        "selected_agent": None,
                        "result": None,
                        "error": {
                            "code": (
                                existing_response.error_code
                                if existing_response and existing_response.error_code
                                else "INTERNAL_ERROR"
                            ),
                            "message": (
                                existing_response.error_message
                                if existing_response and existing_response.error_message
                                else "Request failed"
                            ),
                            "details": {},
                        },
                        "meta": (
                            existing_response.metadata
                            if existing_response and existing_response.metadata
                            else {"request_id": existing.request_id}
                        ),
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                    headers=replay_headers,
                )

            output_data = existing_response.output_data if existing_response else None
            selected_agent = (
                output_data.get("agent") if isinstance(output_data, dict) else None
            )
            return Response(
                {
                    "status": "success",
                    "selected_agent": selected_agent,
                    "result": output_data,
                    "error": None,
                    "meta": (
                        existing_response.metadata
                        if existing_response and existing_response.metadata
                        else {"request_id": existing.request_id}
                    ),
                },
                status=status.HTTP_200_OK,
                headers=replay_headers,
            )

        request_contract = RequestContract(
            user_id=user_id,
            message=validated_data["message"],
            context=validated_data.get("context", {}),
            constraints=validated_data.get("constraints", {}),
            agent=validated_data.get("agent"),
            idempotency_key=idempotency_key,
        )

        log_event(
            event="supervisor_called",
            layer="api",
            request_id=request_id,
        )
        trace.add_step(layer="api", event="supervisor_called")

        supervisor_result = run_supervisor(
            request_contract,
            request_id=request_id,
            trace=trace,
        )

        response_data = asdict(supervisor_result)

        log_event(
            event="response_returned",
            layer="api",
            request_id=request_id,
            status=response_data.get("status"),
        )
        trace.add_step(
            layer="api",
            event="response_returned",
            status=response_data.get("status"),
        )

        response_data["meta"] = {
            **response_data.get("meta", {}),
            **trace.to_dict(),
        }

        if response_data.get("status") == "accepted":
            return Response(response_data, status=status.HTTP_202_ACCEPTED)

        elif response_data.get("status") == "failure":
            return Response(response_data, status=status.HTTP_400_BAD_REQUEST)

        return Response(response_data, status=status.HTTP_200_OK)


class AgentRequestStatusAPIView(APIView):
    def get(self, request, request_id):
        try:
            request_obj = Request.objects.select_related("response").get(
                request_id=request_id,
                user_id=str(request.user.id),
            )
        except Request.DoesNotExist:
            return Response(
                {"error": "Request not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            response_obj = request_obj.response
        except ObjectDoesNotExist:
            response_obj = None

        return Response(
            {
                "request_id": request_obj.request_id,
                "status": request_obj.status,
                "output_data": response_obj.output_data if response_obj else None,
                "error_code": response_obj.error_code if response_obj else None,
                "error_message": response_obj.error_message if response_obj else None,
                "metadata": response_obj.metadata if response_obj else None,
                "created_at": request_obj.created_at,
            },
            status=status.HTTP_200_OK,
        )

