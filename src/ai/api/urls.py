from django.urls import path

from ai.api.views import AgentQueryAPIView, AgentRequestStatusAPIView


urlpatterns = [
    path("agent/query", AgentQueryAPIView.as_view(), name="agent-query"),
    path("agent/requests/<str:request_id>", AgentRequestStatusAPIView.as_view(), name="agent-request-status"),
]